import os
import uuid

import pytest
from sqlalchemy import create_engine, event, inspect, insert, select, text

import publication.db_store as db
from publication.publication_migrations import runner


@pytest.fixture(params=["sqlite", "postgresql"])
def engine(request, tmp_path):
    if request.param == "sqlite":
        engine = create_engine("sqlite://")
        try:
            yield engine
        finally:
            engine.dispose()
        return
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL for PostgreSQL migration validation")
    admin = create_engine(url)
    schema = "test_migration_" + uuid.uuid4().hex
    engine = create_engine(url)
    try:
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))

        @event.listens_for(engine, "connect")
        def set_schema(connection, _):
            cursor = connection.cursor()
            cursor.execute(f'SET search_path TO "{schema}"')
            cursor.close()
            connection.commit()

        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_runtime_refuses_empty_schema(engine):
    with pytest.raises(RuntimeError, match="current version: none; expected version: 1.*publication_cli.py migrate"):
        db.initialize(engine)
    assert inspect(engine).get_table_names() == []


def test_migrate_is_repeatable_and_supports_publication(engine, tmp_path):
    runner.migrate(engine)
    runner.migrate(engine)
    db.initialize(engine)
    path = tmp_path / "players.csv"
    path.write_text("PlayerId,Name\n1,Alice\n")
    run = db.ingest_file(engine, path, "projections/players.csv",
                         season=2026, projection_system="atc", period="preseason")
    assert db.verify_file(engine, run, path) == 1
    with engine.connect() as conn:
        assert conn.execute(select(runner.versions)).all() == [(1, "initial")]
    indexes = {index["name"] for index in inspect(engine).get_indexes("publication_rows")}
    assert indexes == {"ix_rows_dataset_ordinal", "ix_rows_dataset_player", "ix_rows_dataset_name"}


def test_unknown_version_rejected(engine):
    runner.migrate(engine)
    with engine.begin() as conn:
        conn.execute(insert(runner.versions).values(version=99, name="future"))
    with pytest.raises(RuntimeError, match="Unknown"):
        db.initialize(engine)
    with pytest.raises(RuntimeError, match="Unknown"):
        runner.migrate(engine)


def test_unversioned_schema_is_not_silently_adopted(engine):
    db.metadata.create_all(engine)
    with pytest.raises(RuntimeError, match="Unversioned"):
        runner.migrate(engine)
    assert "publication_runs" in inspect(engine).get_table_names()


def test_postgres_failed_migration_rolls_back_ddl_and_history(engine, monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("Transactional DDL is a PostgreSQL guarantee")
    runner.migrate(engine)

    def fail(connection):
        connection.execute(text("CREATE TABLE migration_should_roll_back (id integer)"))
        raise RuntimeError("migration failed")

    monkeypatch.setattr(runner, "MIGRATIONS", runner.MIGRATIONS + ((2, "failure", fail),))
    with pytest.raises(RuntimeError, match="migration failed"):
        runner.migrate(engine)
    assert "migration_should_roll_back" not in inspect(engine).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(select(runner.versions)).all() == [(1, "initial")]
