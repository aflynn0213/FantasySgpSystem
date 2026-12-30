from pathlib import Path
from unittest.mock import MagicMock

import pytest
import streamlit as st
from google.cloud import storage
from streamlit.testing.v1 import AppTest


APP = Path(__file__).resolve().parents[1] / "app.py"


@pytest.fixture(autouse=True)
def clear_streamlit_cache():
    st.cache_data.clear()


def test_archive_view_lists_and_displays_csv(monkeypatch):
    client = MagicMock()
    blob = MagicMock()
    blob.name = "stats/archive.csv"
    client.list_blobs.return_value = [blob]
    client.bucket.return_value.blob.return_value.download_as_bytes.return_value = (
        b"Name,HR\nAlice,10\n"
    )
    monkeypatch.setattr(storage, "Client", lambda: client)

    app = AppTest.from_file(str(APP), default_timeout=10).run()

    assert not app.exception
    assert app.dataframe[0].value.iloc[0]["Name"] == "Alice"
    assert app.dataframe[0].value.iloc[0]["HR"] == 10
    client.list_blobs.assert_called_once()


def test_archive_view_reports_empty_folder(monkeypatch):
    client = MagicMock()
    client.list_blobs.return_value = []
    monkeypatch.setattr(storage, "Client", lambda: client)

    app = AppTest.from_file(str(APP), default_timeout=10).run()

    assert not app.exception
    assert "No files found" in app.info[0].value


def test_archive_view_reports_storage_failure(monkeypatch):
    client = MagicMock()
    client.list_blobs.side_effect = OSError("storage unavailable")
    monkeypatch.setattr(storage, "Client", lambda: client)

    app = AppTest.from_file(str(APP), default_timeout=10).run()

    assert not app.exception
    assert "Could not load the archive" in app.error[0].value
