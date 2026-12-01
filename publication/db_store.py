"""Versioned PostgreSQL publication of spreadsheet exports."""

import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from sqlalchemy import (
    Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table,
    Text, create_engine, delete, func, insert, select, update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import URL
from sqlalchemy.types import JSON


metadata = MetaData()
runs = Table(
    "publication_runs", metadata,
    Column("run_id", String(36), primary_key=True),
    Column("source_path", String(512), nullable=False),
    Column("season", Integer, nullable=False),
    Column("projection_system", String(128), nullable=False),
    Column("period", String(128), nullable=False),
    Column("status", String(16), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("row_count", Integer),
    Column("error", Text),
    Index("ix_publication_latest", "source_path", "season", "projection_system", "period", "status", "finished_at"),
)
datasets = Table(
    "publication_datasets", metadata,
    Column("id", Integer, primary_key=True),
    Column("run_id", String(36), ForeignKey("publication_runs.run_id"), nullable=False),
    Column("source_path", String(512), nullable=False),
    Column("sheet_name", String(128), nullable=False),
    Column("row_count", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("uq_publication_sheet", "run_id", "sheet_name", unique=True),
)
rows = Table(
    "publication_rows", metadata,
    Column("id", Integer, primary_key=True),
    Column("dataset_id", Integer, ForeignKey("publication_datasets.id", ondelete="CASCADE"), nullable=False),
    Column("ordinal", Integer, nullable=False),
    Column("player_id", String(128)),
    Column("name", String(512)),
    Column("name_search", String(512)),
    Column("values_json", JSON().with_variant(JSONB(), "postgresql"), nullable=False),
    Index("ix_rows_dataset_ordinal", "dataset_id", "ordinal", unique=True),
    Index("ix_rows_dataset_player", "dataset_id", "player_id"),
    Index("ix_rows_dataset_name", "dataset_id", "name_search", postgresql_ops={"name_search": "text_pattern_ops"}),
)

MIRRORED_PREFIXES = (
    "projections/", "stats/", "ros/", "eoy/",
    "auction_calculator_exports/", "results/",
)


def configured() -> bool:
    return bool(os.getenv("DATABASE_URL") or os.getenv("INSTANCE_CONNECTION_NAME"))


def get_engine():
    """Use DATABASE_URL locally, or a Cloud SQL Unix socket in Cloud Run."""
    url = os.getenv("DATABASE_URL")
    if not url:
        instance = os.environ["INSTANCE_CONNECTION_NAME"]
        url = URL.create(
            "postgresql+pg8000", username=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"], database=os.environ["DB_NAME"],
            query={"unix_sock": f"/cloudsql/{instance}/.s.PGSQL.5432"},
        )
    return create_engine(url, pool_pre_ping=True, pool_size=3, max_overflow=2)


def initialize(engine):
    """Require an explicitly migrated schema; never alter it at runtime."""
    from publication.publication_migrations.runner import check_schema
    check_schema(engine)


def _scalar(value):
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.isoformat()
    return value


def _records(frame):
    # Duplicate column labels occur in some source spreadsheets. Preserve the
    # displayed columns without silently overwriting a JSON key.
    if not frame.columns.is_unique:
        raise ValueError("Spreadsheet contains duplicate column names")
    for ordinal, record in enumerate(frame.to_dict("records")):
        values = {str(key): _scalar(value) for key, value in record.items()}
        player_id = values.get("PlayerId")
        name = values.get("Name")
        yield {
            "ordinal": ordinal,
            "player_id": str(player_id) if player_id is not None else None,
            "name": str(name) if name is not None else None,
            "name_search": str(name).casefold() if name is not None else None,
            "values_json": values,
        }


def read_sheets(local_path):
    path = Path(local_path)
    if path.suffix.lower() == ".csv":
        return {"Sheet1": pd.read_csv(path)}
    if path.suffix.lower() == ".xlsx":
        return pd.read_excel(path, sheet_name=None)
    raise ValueError(f"Unsupported dataset type: {path.suffix}")


def ingest_file(engine, local_path, source_path, *, season, projection_system, period,
                before_success=None):
    """Append an immutable file run; failed runs never replace successful runs.

    before_success publishes the archival file before committing database success.
    GCS and SQL cannot be atomic: callers must surface partial publication errors.
    """
    source_path = source_path.replace("\\", "/")
    if not source_path.startswith(MIRRORED_PREFIXES):
        raise ValueError(f"Unsupported dataset path: {source_path}")
    if not isinstance(season, int) or isinstance(season, bool) or not projection_system or not period:
        raise ValueError("season (integer), projection_system and period are required")
    run_id = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(insert(runs).values(
            run_id=run_id, source_path=source_path, season=season,
            projection_system=projection_system, period=period, status="running",
            started_at=datetime.now(timezone.utc)))
    try:
        sheets = read_sheets(local_path)
        total = 0
        with engine.begin() as conn:
            for sheet_name, frame in sheets.items():
                records = list(_records(frame))
                total += len(records)
                dataset_id = conn.execute(insert(datasets).values(
                    run_id=run_id, source_path=source_path, sheet_name=sheet_name,
                    row_count=len(records), updated_at=datetime.now(timezone.utc)
                )).inserted_primary_key[0]
                for start in range(0, len(records), 500):
                    conn.execute(insert(rows), [dict(dataset_id=dataset_id, **r)
                                                for r in records[start:start + 500]])
            if before_success:
                before_success()
            conn.execute(update(runs).where(runs.c.run_id == run_id).values(
                status="successful", row_count=total, finished_at=datetime.now(timezone.utc)))
    except Exception as exc:
        try:
            with engine.begin() as conn:
                conn.execute(update(runs).where(runs.c.run_id == run_id).values(
                    status="failed", error=type(exc).__name__, finished_at=datetime.now(timezone.utc)))
        except Exception:
            # A database outage must not replace the original ingestion failure.
            # This run may remain running and is excluded from successful reads.
            exc.add_note("Could not record failed publication status; run may remain running.")
        raise
    return run_id


def latest_successful_run(engine, source_path, *, season, projection_system, period):
    statement = select(runs).where(
        runs.c.source_path == source_path, runs.c.season == season,
        runs.c.projection_system == projection_system, runs.c.period == period,
        runs.c.status == "successful"
    ).order_by(runs.c.finished_at.desc(), runs.c.run_id.desc()).limit(1)
    with engine.connect() as conn:
        row = conn.execute(statement).mappings().first()
        return dict(row) if row else None


def verify_file(engine, run_id, local_path):
    """Compare sheet counts and full normalized row content, raising on mismatch."""
    sheets = read_sheets(local_path)
    with engine.connect() as conn:
        run = conn.execute(select(runs).where(runs.c.run_id == run_id)).mappings().one()
        if run["status"] != "successful":
            raise ValueError("Run is not successful")
        stored = conn.execute(select(datasets).where(datasets.c.run_id == run_id)).mappings().all()
        if {d["sheet_name"] for d in stored} != set(sheets):
            raise ValueError("Sheet mismatch")
        total = 0
        for dataset in stored:
            expected = [r["values_json"] for r in _records(sheets[dataset["sheet_name"]])]
            actual = conn.execute(select(rows.c.values_json).where(
                rows.c.dataset_id == dataset["id"]).order_by(rows.c.ordinal)).scalars().all()
            if expected != actual or len(actual) != dataset["row_count"]:
                raise ValueError(f"Row mismatch: {dataset['sheet_name']}")
            total += len(actual)
        if total != run["row_count"]:
            raise ValueError("Run row count mismatch")
    return total


def list_datasets(engine, prefix="", *, season=None, projection_system=None,
                  period=None, source_path=None, latest_only=True):
    """List successful publications, latest per source/context by default.

    Rank runs before joining sheets so removed sheets cannot appear as current.
    """
    conditions = [runs.c.status == "successful"]
    if prefix:
        conditions.append(runs.c.source_path.startswith(prefix, autoescape=True))
    for column, value in ((runs.c.season, season), (runs.c.projection_system, projection_system),
                          (runs.c.period, period), (runs.c.source_path, source_path)):
        if value is not None:
            conditions.append(column == value)
    ranked = select(
        runs.c.run_id, runs.c.season, runs.c.projection_system, runs.c.period, runs.c.finished_at,
        func.row_number().over(
            partition_by=[runs.c.source_path, runs.c.season, runs.c.projection_system, runs.c.period],
            order_by=[runs.c.finished_at.desc(), runs.c.run_id.desc()],
        ).label("rank"),
    ).where(*conditions).subquery()
    statement = select(datasets, ranked.c.season, ranked.c.projection_system,
                       ranked.c.period, ranked.c.finished_at).join(
        ranked, datasets.c.run_id == ranked.c.run_id)
    if latest_only:
        statement = statement.where(ranked.c.rank == 1)
    statement = statement.order_by(datasets.c.source_path, ranked.c.season.desc(),
                                   ranked.c.projection_system, ranked.c.period,
                                   ranked.c.finished_at.desc(), datasets.c.sheet_name)
    with engine.connect() as conn:
        return [dict(row._mapping) for row in conn.execute(statement)]


def query_rows(engine, dataset_id, player_id="", name_prefix="", limit=100, offset=0):
    """Fetch one page, using dataset/player/name indexes when filtered."""
    if not 1 <= limit <= 1000 or offset < 0:
        raise ValueError("Invalid page size or offset")
    conditions = [rows.c.dataset_id == dataset_id]
    if player_id:
        conditions.append(rows.c.player_id == player_id.strip())
    if name_prefix:
        # Escape LIKE metacharacters so the prefix index can be used literally.
        prefix = name_prefix.strip().casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conditions.append(rows.c.name_search.like(prefix + "%", escape="\\"))
    statement = select(rows.c.values_json).where(*conditions).order_by(rows.c.ordinal).limit(limit).offset(offset)
    count_statement = select(func.count()).select_from(rows).where(*conditions)
    with engine.connect() as conn:
        total = conn.scalar(count_statement)
        page = [row[0] for row in conn.execute(statement)]
    return pd.DataFrame(page), total
