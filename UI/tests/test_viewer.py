from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
from sqlalchemy import create_engine
from streamlit.testing.v1 import AppTest

import publication.db_store as db
from UI import database

APP = Path(__file__).resolve().parents[1] / "app.py"


def widget(elements, label):
    return next(element for element in elements if element.label == label)


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "viewer.db"))
    db.metadata.create_all(engine)
    path = tmp_path / "players.csv"
    pd.DataFrame({"PlayerId": range(60), "Name": [f"Player {i}" for i in range(60)]}).to_csv(path, index=False)
    db.ingest_file(engine, path, "projections/players.csv", season=2026,
                   projection_system="atc", period="preseason")
    monkeypatch.setattr(db, "configured", lambda: True)
    monkeypatch.setattr(database, "get_read_engine", lambda: engine)
    try:
        yield AppTest.from_file(str(APP), default_timeout=10), engine
    finally:
        engine.dispose()


def test_pagination_filters_and_reset(viewer):
    app, _ = viewer
    app.run()
    assert not app.exception
    widget(app.selectbox, "Rows per page").select(25).run()
    assert len(app.dataframe[0].value) == 25
    assert widget(app.button, "Previous page").disabled
    widget(app.button, "Next page").click().run()
    assert app.dataframe[0].value.iloc[0]["PlayerId"] == 25
    widget(app.button, "Next page").click().run()
    assert len(app.dataframe[0].value) == 10
    assert widget(app.button, "Next page").disabled
    widget(app.text_input, "Player ID").input(" 3 ").run()
    assert app.session_state.publication_page == 0
    assert app.dataframe[0].value["PlayerId"].tolist() == [3]
    widget(app.text_input, "Player ID").input("").run()
    widget(app.text_input, "Player name starts with").input("PLAYER 5").run()
    assert len(app.dataframe[0].value) == 11
    widget(app.text_input, "Player name starts with").input("missing").run()
    assert "No players match" in app.info[0].value
    assert not app.exception


@pytest.mark.parametrize("stage,message", [
    ("connection", "Could not connect"), ("datasets", "Could not load published datasets"),
    ("rows", "Could not load rows"),
])
def test_errors_are_clear_and_hide_credentials(viewer, monkeypatch, stage, message):
    app, _ = viewer
    failure = MagicMock(side_effect=RuntimeError("postgresql://user:SECRET@host/db"))
    if stage == "connection":
        monkeypatch.setattr(database, "get_read_engine", failure)
    else:
        monkeypatch.setattr(db, "list_datasets" if stage == "datasets" else "query_rows", failure)
    app.run()
    assert not app.exception
    assert message in app.error[0].value
    assert "SECRET" not in app.error[0].value


def test_unconfigured_and_empty_states(viewer, monkeypatch):
    app, _ = viewer
    monkeypatch.setattr(db, "configured", lambda: False)
    app.run()
    assert "not configured" in app.info[0].value
    monkeypatch.setattr(db, "configured", lambda: True)
    monkeypatch.setattr(db, "list_datasets", lambda engine: [])
    app.run()
    assert "No successful publications" in app.info[0].value
    assert not app.exception


def test_context_filters_select_matching_dataset(viewer, tmp_path):
    app, engine = viewer
    path = tmp_path / "other.csv"
    pd.DataFrame({"Name": ["Other"]}).to_csv(path, index=False)
    db.ingest_file(engine, path, "stats/other.csv", season=2025,
                   projection_system="actual", period="inseason")
    app.run()
    widget(app.selectbox, "Season").select(2025).run()
    assert app.dataframe[0].value["Name"].tolist() == ["Other"]
    assert not app.exception


def test_empty_dataset(viewer, monkeypatch):
    app, _ = viewer
    monkeypatch.setattr(db, "query_rows", lambda *args, **kwargs: (pd.DataFrame(), 0))
    app.run()
    assert "contains no rows" in app.info[0].value


def test_archive_remains_available(viewer, monkeypatch):
    from google.cloud import storage
    client = MagicMock()
    blob = MagicMock()
    blob.name = "stats/archive.csv"
    client.list_blobs.return_value = [blob]
    client.bucket.return_value.blob.return_value.download_as_bytes.return_value = b"Name,HR\nAlice,10\n"
    monkeypatch.setattr(storage, "Client", lambda: client)
    app, _ = viewer
    app.run()
    widget(app.radio, "Data source").set_value("GCS archive").run()
    assert not app.exception
    assert app.dataframe[0].value.iloc[0]["Name"] == "Alice"


def test_read_engine_checks_connection_without_schema_writes(monkeypatch):
    engine = MagicMock()
    monkeypatch.setattr(db, "get_engine", lambda: engine)
    database.get_read_engine.clear()
    try:
        assert database.get_read_engine() is engine
        assert database.get_read_engine() is engine
        engine.connect.assert_called_once()
        assert str(engine.connect.return_value.__enter__.return_value.execute.call_args.args[0]) == "SELECT 1"
    finally:
        database.get_read_engine.clear()
