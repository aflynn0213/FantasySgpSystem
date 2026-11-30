"""Opt-in real PostgreSQL coverage; never uses DATABASE_URL or production data."""
import os
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from sqlalchemy import create_engine, event, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

import publication.db_store as db


@pytest.fixture
def postgres():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable PostgreSQL database")
    parsed = make_url(url)
    if parsed.drivername != "postgresql+pg8000":
        pytest.fail("TEST_DATABASE_URL must use postgresql+pg8000")
    schema = "test_publication_" + uuid.uuid4().hex
    admin = engine = None
    schema_created = False
    setup_error = None
    try:
        admin = create_engine(url)
        engine = create_engine(url)
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        schema_created = True

        @event.listens_for(engine, "connect")
        def set_schema(connection, _):
            cursor = connection.cursor()
            cursor.execute(f'SET search_path TO "{schema}"')
            cursor.close()
            connection.commit()

        db.metadata.create_all(engine)
        yield engine
    except BaseException as exc:
        setup_error = exc
        raise
    finally:
        def drop_schema():
            with admin.begin() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))

        cleanup = []
        if engine is not None:
            cleanup.append(engine.dispose)
        if schema_created:
            cleanup.append(drop_schema)
        if admin is not None:
            cleanup.append(admin.dispose)
        errors = []
        for action in cleanup:
            try:
                action()
            except Exception as exc:
                errors.append(exc)
        if errors:
            if setup_error is not None:
                setup_error.add_note("PostgreSQL fixture cleanup also failed: " +
                                     ", ".join(type(exc).__name__ for exc in errors))
            else:
                raise ExceptionGroup("PostgreSQL fixture cleanup failed", errors)


@pytest.mark.parametrize("failure_stage", ["admin_engine", "test_engine", "schema", "tables"])
def test_postgres_fixture_preserves_setup_error(monkeypatch, failure_stage):
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+pg8000://test:test@localhost/test")
    admin, engine = MagicMock(), MagicMock()
    original = RuntimeError("setup failed")
    engines = [admin, engine]
    if failure_stage == "admin_engine":
        engines = [original]
    elif failure_stage == "test_engine":
        engines = [admin, original]
    elif failure_stage == "schema":
        admin.begin.return_value.__enter__.return_value.execute.side_effect = original
    admin.dispose.side_effect = OSError("cleanup failed")
    engine.dispose.side_effect = OSError("cleanup failed")
    with patch(__name__ + ".create_engine", side_effect=engines), \
            patch.object(event, "listens_for", return_value=lambda function: function), \
            patch.object(db.metadata, "create_all", side_effect=original):
        fixture = postgres.__wrapped__()
        with pytest.raises(RuntimeError) as caught:
            next(fixture)
    assert caught.value is original
    if failure_stage != "admin_engine":
        admin.dispose.assert_called_once()
        assert "cleanup also failed" in original.__notes__[0]
    if failure_stage in {"schema", "tables"}:
        engine.dispose.assert_called_once()
    # A failed CREATE must not trigger a second connection/drop attempt.
    assert admin.begin.call_count == (2 if failure_stage == "tables" else
                                      1 if failure_stage == "schema" else 0)


def test_postgres_fixture_reports_teardown_failure(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+pg8000://test:test@localhost/test")
    admin, engine = MagicMock(), MagicMock()
    cleanup_error = OSError("drop failed")
    admin.begin.return_value.__enter__.return_value.execute.side_effect = [None, cleanup_error]
    with patch(__name__ + ".create_engine", side_effect=[admin, engine]), \
            patch.object(event, "listens_for", return_value=lambda function: function), \
            patch.object(db.metadata, "create_all"):
        fixture = postgres.__wrapped__()
        assert next(fixture) is engine
        with pytest.raises(ExceptionGroup) as caught:
            next(fixture)
    assert caught.value.exceptions == (cleanup_error,)
    engine.dispose.assert_called_once()
    admin.dispose.assert_called_once()


@pytest.fixture
def publication(tmp_path):
    path = tmp_path / "players.xlsx"
    pd.DataFrame({"PlayerId": [1, 2], "Name": ["Alice", "Al%bert"],
                  "HR": [10, 20]}).to_excel(path, index=False)
    return path, dict(season=2026, projection_system="atc", period="preseason")


def test_postgres_jsonb_indexes_and_queries(postgres, publication):
    path, context = publication
    run_id = db.ingest_file(postgres, path, "projections/players.xlsx", **context)
    assert db.verify_file(postgres, run_id, path) == 2
    dataset = db.list_datasets(postgres)[0]
    page, count = db.query_rows(postgres, dataset["id"], name_prefix="al%")
    assert count == 1 and page.iloc[0]["Name"] == "Al%bert"
    page, count = db.query_rows(postgres, dataset["id"], player_id="1")
    assert count == 1 and page.iloc[0]["HR"] == 10
    page, count = db.query_rows(postgres, dataset["id"], limit=1, offset=1)
    assert count == 2 and page.iloc[0]["Name"] == "Al%bert"
    with postgres.connect() as conn:
        assert conn.scalar(text("SELECT pg_typeof(values_json)::text FROM publication_rows LIMIT 1")) == "jsonb"
        indexes = dict(conn.execute(text(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema()"
        )).all())
        assert "text_pattern_ops" in indexes["ix_rows_dataset_name"]
        assert "player_id" in indexes["ix_rows_dataset_player"]
        assert "UNIQUE" in indexes["ix_rows_dataset_ordinal"]


def test_postgres_failed_and_interrupted_runs_never_replace_success(postgres, publication):
    path, context = publication
    source = "projections/players.xlsx"
    first = db.ingest_file(postgres, path, source, **context)
    with pytest.raises(OSError, match="upload failed"):
        db.ingest_file(postgres, path, source, **context,
                       before_success=lambda: (_ for _ in ()).throw(OSError("upload failed")))
    with postgres.begin() as conn:
        conn.execute(insert(db.runs).values(run_id=str(uuid.uuid4()), source_path=source,
                     **context, status="running", started_at=datetime.now(timezone.utc)))
        assert sorted(conn.execute(select(db.runs.c.status)).scalars()) == ["failed", "running", "successful"]
        assert len(conn.execute(select(db.datasets)).all()) == 1
        assert len(conn.execute(select(db.rows)).all()) == 2
    assert db.latest_successful_run(postgres, source, **context)["run_id"] == first
    second = db.ingest_file(postgres, path, source, **context)
    assert second != first
    assert db.latest_successful_run(postgres, source, **context)["run_id"] == second
    assert db.latest_successful_run(postgres, source, **dict(context, season=2025)) is None


def test_database_url_connects_with_supported_driver(postgres, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    engine = db.get_engine()
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT 1")) == 1
        assert engine.dialect.driver == "pg8000"
    finally:
        engine.dispose()


def test_database_constraint_failure_rolls_back_rows(postgres, publication, monkeypatch):
    path, context = publication
    source = "projections/players.xlsx"
    first = db.ingest_file(postgres, path, source, **context)
    records = db._records

    def duplicate_ordinal(frame):
        for record in records(frame):
            yield dict(record, ordinal=0)

    monkeypatch.setattr(db, "_records", duplicate_ordinal)
    with pytest.raises(IntegrityError):
        db.ingest_file(postgres, path, source, **context)
    with postgres.connect() as conn:
        assert len(conn.execute(select(db.rows)).all()) == 2
        assert len(conn.execute(select(db.datasets)).all()) == 1
        assert sorted(conn.execute(select(db.runs.c.status)).scalars()) == ["failed", "successful"]
    assert db.latest_successful_run(postgres, source, **context)["run_id"] == first


def test_cloud_sql_socket_configuration(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for key, value in {"INSTANCE_CONNECTION_NAME": "project:region:instance",
                       "DB_USER": "test", "DB_PASSWORD": "test", "DB_NAME": "test"}.items():
        monkeypatch.setenv(key, value)
    with patch.object(db, "create_engine") as create:
        db.get_engine()
    url = create.call_args.args[0]
    assert url.drivername == "postgresql+pg8000"
    assert url.query["unix_sock"] == "/cloudsql/project:region:instance/.s.PGSQL.5432"
    assert url.username == "test" and url.database == "test"
