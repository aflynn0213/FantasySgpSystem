from unittest.mock import Mock

import pytest

from utils import common_utils


def test_publisher_uploads_to_gcs_when_enabled(monkeypatch, tmp_path):
    config = {"use_gcs": True}
    upload = Mock()
    monkeypatch.setattr(common_utils, "load_config", lambda: config)
    monkeypatch.setattr(common_utils, "upload_to_bucket", upload)

    result = common_utils.publish_dataset(
        tmp_path / "players.xlsx", r"results\players.xlsx", "test-bucket"
    )

    assert result == {"gcs": "successful"}
    upload.assert_called_once_with(
        tmp_path / "players.xlsx", "results/players.xlsx", "test-bucket"
    )


def test_publisher_skips_gcs_when_disabled(monkeypatch, tmp_path):
    monkeypatch.setattr(common_utils, "load_config", lambda: {"use_gcs": False})
    upload = Mock()
    monkeypatch.setattr(common_utils, "upload_to_bucket", upload)

    result = common_utils.publish_dataset(tmp_path / "players.xlsx", "results/players.xlsx")

    assert result == {"gcs": "skipped"}
    upload.assert_not_called()


def test_publisher_surfaces_gcs_upload_failure(monkeypatch, tmp_path):
    error = OSError("GCS unavailable")
    monkeypatch.setattr(common_utils, "load_config", lambda: {"use_gcs": True})
    monkeypatch.setattr(common_utils, "upload_to_bucket", Mock(side_effect=error))

    with pytest.raises(OSError) as caught:
        common_utils.publish_dataset(tmp_path / "players.xlsx", "results/players.xlsx")

    assert caught.value is error
