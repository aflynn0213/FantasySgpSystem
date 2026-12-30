from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from processing.input_store import (
    get_input_metadata,
    required_input_blobs,
    stage_existing_inputs,
)
from processing.orchestrator import run_processing
from processing.run_config import RunConfig


def test_run_config_round_trips_validated_per_run_json():
    config = RunConfig(
        "ros",
        "batx",
        "oopsy",
        mode="points",
        include_stolen_bases=True,
        weeks_completed=8,
        refresh_projections=True,
    )

    decoded = RunConfig.from_json(config.to_json())

    assert decoded == config
    assert decoded.hitter_projection == "batx_ros"
    assert decoded.pitcher_projection == "oopsy_ros"


def test_run_config_rejects_malformed_and_incomplete_json():
    with pytest.raises(ValueError, match="valid JSON"):
        RunConfig.from_json("{")
    with pytest.raises(ValueError, match="Incomplete"):
        RunConfig.from_json('{"period":"pre"}')
    with pytest.raises(ValueError, match="Unknown"):
        RunConfig.from_json(
            '{"period":"pre","hitter_system":"atc","pitcher_system":"atc","extra":1}'
        )


def test_required_inputs_match_selected_period_and_are_deduplicated():
    config = RunConfig("td", "atc", "atc")

    paths = [local for local, _ in required_input_blobs(config)]

    assert paths.count("stats/fangraphs_hitting_stats.xlsx") == 1
    assert paths.count("stats/fangraphs_pitching_stats.xlsx") == 1
    assert "projections/fangraphs_hitting_atc.xlsx" in paths
    assert "auction_calculator_exports/auc_calc_pitching_atc.xlsx" in paths


def test_stage_existing_inputs_downloads_missing_files_only(tmp_path):
    config = RunConfig("pre", "atc", "oopsy")
    existing = tmp_path / "projections" / "fangraphs_hitting_atc.xlsx"
    existing.parent.mkdir()
    existing.write_bytes(b"already here")
    downloaded = []

    class Blob:
        def __init__(self, name):
            self.name = name

        def exists(self):
            return True

        def download_to_filename(self, filename):
            Path(filename).write_bytes(self.name.encode())
            downloaded.append(self.name)

    client = SimpleNamespace(
        bucket=lambda _name: SimpleNamespace(blob=lambda name: Blob(name))
    )

    stage_existing_inputs(config, tmp_path, {"use_gcs": True}, client=client)

    assert existing.read_bytes() == b"already here"
    assert len(downloaded) == len(required_input_blobs(config)) - 1


def test_stage_existing_inputs_reports_missing_files_when_gcs_is_disabled(tmp_path):
    with pytest.raises(FileNotFoundError, match="GCS is disabled"):
        stage_existing_inputs(
            RunConfig("pre", "atc", "oopsy"), tmp_path, {"use_gcs": False}
        )


def test_input_metadata_reports_updated_timestamp_for_each_required_blob():
    updated = object()

    class Blob:
        def __init__(self, name):
            self.name = name
            self.updated = updated

        def exists(self):
            return self.name == "projections/fangraphs_hitting_atc.xlsx"

        def reload(self):
            pass

    client = SimpleNamespace(
        bucket=lambda _name: SimpleNamespace(blob=lambda name: Blob(name))
    )
    metadata = get_input_metadata(
        RunConfig("pre", "atc", "atc"), client=client
    )

    assert metadata[0]["updated"] is updated
    assert metadata[1]["updated"] is None


def test_orchestrator_validates_before_loading_config_or_acquiring_inputs(tmp_path):
    events = []

    with pytest.raises(ValueError, match="Hitter system"):
        run_processing(
            RunConfig("pre", "invalid", "atc"),
            tmp_path,
            lambda *_: events.append("calculate"),
            config_loader=lambda *_: events.append("load"),
            stage_inputs=lambda *_: events.append("stage"),
        )

    assert events == []


def test_orchestrator_refreshes_before_calculation(tmp_path):
    config = RunConfig("pre", "atc", "oopsy", refresh_projections=True)
    events = []
    cfg = {"use_gcs": False}

    result = run_processing(
        config,
        tmp_path,
        lambda run, loaded_cfg, root: events.append(
            ("calculate", run, loaded_cfg, root)
        )
        or "result",
        config_loader=lambda path: events.append(("load", path)) or cfg,
        refresh_inputs=lambda run, root, loaded_cfg: events.append(
            ("refresh", run, root, loaded_cfg)
        ),
    )

    assert result == "result"
    assert [event[0] for event in events] == ["load", "refresh", "calculate"]


def test_refresh_tasks_match_ros_loader_paths_and_include_ip_adjustment():
    from update_scripts.get_projections_stats import build_selected_datasets

    config = RunConfig(
        "ros", "batx", "oopsy", ip_adjustment="atc_pre"
    )
    cfg = {"downloads": {"projection_season": 2027}}
    tasks = build_selected_datasets(config, cfg)
    by_blob = {task.path: task for task in tasks}

    assert "ros/fangraphs_hitting_batx_ros.xlsx" in by_blob
    assert "auction_calculator_exports/auc_calc_pitching_oopsy_ros.xlsx" in by_blob
    assert "projections/fangraphs_pitching_atc_pre.xlsx" in by_blob
    assert "type=rthebatx" in by_blob["ros/fangraphs_hitting_batx_ros.xlsx"].url


def test_refresh_rejects_unsupported_ip_adjustment_system():
    config = RunConfig("pre", "atc", "oopsy", ip_adjustment="steamer_pre")

    with pytest.raises(ValueError, match="supported projection system"):
        config.validate()


def test_eoy_refresh_tasks_use_loader_paths_and_configured_season():
    from update_scripts.get_projections_stats import build_selected_datasets

    tasks = build_selected_datasets(
        RunConfig("eoy", "eoy", "eoy"),
        {"downloads": {"stats_season": 2027, "stats_min_pa": 42}},
    )
    by_blob = {task.path: task for task in tasks}

    assert set(by_blob) == {
        "stats/fangraphs_hitting_stats.xlsx",
        "stats/fangraphs_pitching_stats.xlsx",
        "auction_calculator_exports/auc_calc_hitting_eoy.xlsx",
        "auction_calculator_exports/auc_calc_pitching_eoy.xlsx",
    }
    stats_query = parse_qs(urlsplit(by_blob["stats/fangraphs_hitting_stats.xlsx"].url).query)
    assert stats_query["season"] == ["2027"]
    assert stats_query["season1"] == ["2027"]
    assert stats_query["qual"] == ["42"]


@pytest.mark.parametrize(
    "config",
    [
        RunConfig("pre", "atc", "oopsy"),
        RunConfig("td", "atc", "oopsy"),
        RunConfig("ros", "batx", "oopsy"),
        RunConfig("eoy", "eoy", "eoy"),
        RunConfig("pre", "atc", "oopsy", ip_adjustment="batx"),
        RunConfig("pre", "atc", "oopsy", ip_adjustment="oopsy"),
        RunConfig("ros", "batx", "oopsy", ip_adjustment="atc_ros"),
    ],
)
def test_selected_refresh_covers_exact_inputs(config):
    from update_scripts.get_projections_stats import build_selected_datasets

    cfg = {"downloads": {"stats_season": 2026, "projection_season": 2027}}
    datasets = build_selected_datasets(config, cfg)
    assert {item.path for item in datasets} == {
        path for path, _ in required_input_blobs(config)
    }
    assert len(datasets) == len({item.path for item in datasets})
    for item in datasets:
        if item.kind == "stats":
            assert item.season == (2026 if config.period == "eoy" else 2027)
            assert item.period == config.period


def test_selected_refresh_uses_configured_slug_and_shared_downloader(monkeypatch, tmp_path):
    from update_scripts import get_projections_stats as download

    config = RunConfig("pre", "batx", "oopsy", refresh_projections=True)
    cfg = {"downloads": {
        "projection_season": 2027,
        "projection_systems": {"hitting": {"batx": "custom-slug"}},
    }}
    calls = []
    monkeypatch.setattr(
        download, "download_dataset",
        lambda item, root, folder, driver: calls.append((item, root)),
    )

    result = run_processing(
        config, tmp_path, lambda *_: "calculated", config_loader=lambda _: cfg
    )

    assert result == "calculated"
    assert len(calls) == 4
    hitter = next(item for item, _ in calls if item.path == "projections/fangraphs_hitting_batx.xlsx")
    assert parse_qs(urlsplit(hitter.url).query)["type"] == ["custom-slug"]
    assert all(root == tmp_path for _, root in calls)
