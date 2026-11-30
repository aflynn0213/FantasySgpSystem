from datetime import datetime, timezone

import pandas as pd
import pytest
from sqlalchemy import create_engine, update

import publication.db_store as db
from test_postgres_integration import postgres


@pytest.fixture(params=["sqlite", "postgres"])
def read_engine(request):
    if request.param == "postgres":
        yield request.getfixturevalue("postgres")
    else:
        engine = create_engine("sqlite://")
        db.metadata.create_all(engine)
        try:
            yield engine
        finally:
            engine.dispose()


def test_discovery_uses_latest_successful_run_per_context(read_engine, tmp_path):
    path = tmp_path / "players.xlsx"
    context = dict(season=2026, projection_system="atc", period="preseason")
    source = "projections/players.xlsx"
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame({"Name": ["Alice"]}).to_excel(writer, sheet_name="Players", index=False)
        pd.DataFrame({"Name": ["Old"]}).to_excel(writer, sheet_name="Removed", index=False)
    old = db.ingest_file(read_engine, path, source, **context)
    pd.DataFrame({"Name": ["New"]}).to_excel(path, sheet_name="Players", index=False)
    new = db.ingest_file(read_engine, path, source, **context)
    other = db.ingest_file(read_engine, path, source, **dict(context, season=2025))
    incomplete = db.ingest_file(read_engine, path, source, **context)
    failed = db.ingest_file(read_engine, path, source, **context)
    with read_engine.begin() as conn:
        conn.execute(update(db.runs).where(db.runs.c.run_id == old).values(
            finished_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
        conn.execute(update(db.runs).where(db.runs.c.run_id == incomplete).values(status="running"))
        conn.execute(update(db.runs).where(db.runs.c.run_id == failed).values(status="failed"))
    current = db.list_datasets(read_engine)
    assert {item["run_id"] for item in current} == {new, other}
    assert {item["sheet_name"] for item in current} == {"Players"}
    assert {item["run_id"] for item in db.list_datasets(read_engine, source_path=source, **context)} == {new}
    assert db.list_datasets(read_engine, period="inseason") == []
    assert db.list_datasets(read_engine, projection_system="oopsy") == []
    assert db.list_datasets(read_engine, prefix="projections/%") == []
    assert len(db.list_datasets(read_engine, prefix="projections/")) == 2
    assert {item["run_id"] for item in db.list_datasets(read_engine, latest_only=False)} == {old, new, other}
