from contextlib import contextmanager
from unittest.mock import patch

import pandas as pd
import pytest
from sqlalchemy import create_engine, select

import publication.db_store as db
from publication.publication_migrations.runner import migrate
from utils import common_utils as common


@pytest.fixture
def setup_publication(tmp_path):
    path = tmp_path / "players.csv"
    pd.DataFrame({"PlayerId": [1], "Name": ["Alice"]}).to_csv(path, index=False)
    engine = create_engine("sqlite://")
    migrate(engine)
    db.initialize(engine)
    config = {"use_gcs": True, "write_database": True,
              "publication": dict(season=2026, projection_system="atc", period="preseason")}
    with patch.object(common, "load_config", return_value=config), \
            patch.object(db, "get_engine", return_value=engine), \
            patch.object(engine, "dispose"):
        yield path, engine, config
    engine.dispose()


def test_gcs_failure_still_publishes_database_and_retry_only_gcs(setup_publication):
    path, engine, config = setup_publication
    error = OSError("GCS unavailable")
    with patch.object(common, "upload_to_bucket", side_effect=error):
        with pytest.raises(common.PublicationError) as caught:
            common.publish_dataset(path, "projections/players.csv")
    assert caught.value.errors == {"gcs": error}
    assert caught.value.result["database"] == "successful"
    assert caught.value.result["gcs"] == "failed"
    run_id = caught.value.result["run_id"]
    config["write_database"] = False
    with patch.object(common, "upload_to_bucket"), patch.object(db, "get_engine") as get:
        assert common.publish_dataset(path, "projections/players.csv")["gcs"] == "successful"
        get.assert_not_called()
    with engine.connect() as conn:
        assert conn.execute(select(db.runs.c.run_id)).scalars().all() == [run_id]


def test_database_outage_does_not_prevent_gcs(setup_publication):
    path, _, _ = setup_publication
    error = OSError("database unavailable")
    with patch.object(common, "upload_to_bucket") as upload, \
            patch.object(db, "get_engine", side_effect=error):
        with pytest.raises(common.PublicationError) as caught:
            common.publish_dataset(path, "projections/players.csv")
    upload.assert_called_once()
    assert caught.value.result == {"gcs": "successful", "database": "failed", "run_id": None}
    assert caught.value.__cause__ is error


def test_both_failures_are_available(setup_publication):
    path, _, _ = setup_publication
    with patch.object(common, "upload_to_bucket", side_effect=OSError("GCS")), \
            patch.object(db, "get_engine", side_effect=OSError("database")):
        with pytest.raises(common.PublicationError) as caught:
            common.publish_dataset(path, "projections/players.csv")
    assert set(caught.value.errors) == {"gcs", "database"}
    assert caught.value.result["gcs"] == caught.value.result["database"] == "failed"


def test_upload_happens_outside_database_transaction(setup_publication):
    path, engine, _ = setup_publication
    active = []
    begin = engine.begin

    @contextmanager
    def track_transaction():
        with begin() as conn:
            active.append(True)
            try:
                yield conn
            finally:
                active.pop()

    def upload(*args):
        assert not active

    with patch.object(engine, "begin", side_effect=track_transaction), \
            patch.object(common, "upload_to_bucket", side_effect=upload) as mocked:
        result = common.publish_dataset(path, "projections/players.csv")
    mocked.assert_called_once()
    assert result["gcs"] == result["database"] == "successful"


def test_failed_status_write_preserves_original_error(setup_publication):
    path, engine, config = setup_publication
    original = ValueError("bad source")
    begin = engine.begin
    calls = 0

    def fail_status_write():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise OSError("database went away")
        return begin()

    with patch.object(db, "read_sheets", side_effect=original), \
            patch.object(engine, "begin", side_effect=fail_status_write):
        with pytest.raises(ValueError) as caught:
            db.ingest_file(engine, path, "projections/players.csv", **config["publication"])
    assert caught.value is original
    assert "Could not record" in caught.value.__notes__[0]
    assert db.latest_successful_run(engine, "projections/players.csv", **config["publication"]) is None
