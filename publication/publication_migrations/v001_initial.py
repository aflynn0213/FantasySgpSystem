"""Frozen initial publication schema. Never edit an applied migration."""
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


def upgrade(connection):
    metadata.create_all(connection, checkfirst=False)
