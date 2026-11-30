"""Explicit, transactional migrations with a strictly ordered version history."""
from sqlalchemy import Column, Integer, MetaData, String, Table, inspect, insert, select, text

from . import v001_initial

versions = Table(
    "publication_schema_versions", MetaData(),
    Column("version", Integer, primary_key=True),
    Column("name", String(128), nullable=False),
)
MIGRATIONS = ((1, "initial", v001_initial.upgrade),)


def _history(connection):
    if not inspect(connection).has_table(versions.name):
        return []
    return [tuple(row) for row in connection.execute(
        select(versions.c.version, versions.c.name).order_by(versions.c.version))]


def _validate(history):
    expected = [(version, name) for version, name, _ in MIGRATIONS]
    if history != expected[:len(history)] or len(history) > len(expected):
        raise RuntimeError(
            f"Unknown publication schema history ({_version_details(history, expected)}); "
            f"observed history: {history!r}; expected history: {expected!r}. "
            "Use the matching application release")
    return expected


def _version_details(history, expected):
    current = history[-1][0] if history else "none"
    required = expected[-1][0] if expected else "none"
    return f"current version: {current}; expected version: {required}"


def check_schema(engine):
    """Validate migration history and return a version summary without schema writes."""
    with engine.connect() as connection:
        history = _history(connection)
        expected = _validate(history)
        if history != expected:
            raise RuntimeError(
                f"Publication schema is not current ({_version_details(history, expected)}); "
                "run python publication/publication_cli.py migrate")
        return _version_details(history, expected)


def migrate(engine):
    """Apply pending migrations atomically on PostgreSQL, serialized per database.

    Existing unversioned publication tables are deliberately not stamped or
    guessed. Migrate into an empty schema and backfill verified source files.
    """
    if engine.dialect.name not in {"postgresql", "sqlite"}:
        raise ValueError("Publication migrations support PostgreSQL and SQLite only")
    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(734920531)"))
        history = _history(connection)
        _validate(history)
        if not history:
            existing = set(inspect(connection).get_table_names())
            if existing.intersection(v001_initial.metadata.tables):
                raise RuntimeError("Unversioned publication tables exist; migrate an empty schema and backfill. "
                                   "Existing data has not been modified.")
        versions.create(connection, checkfirst=True)
        for version, name, upgrade in MIGRATIONS[len(history):]:
            upgrade(connection)
            connection.execute(insert(versions).values(version=version, name=name))
