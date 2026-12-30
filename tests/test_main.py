"""Regression coverage for the CLI's import and execution boundaries."""

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

import main as app
from processing.run_config import RunConfig
from utils import common_utils as common
from openpyxl import Workbook


ROOT = Path(app.__file__).resolve().parent


def test_repo_root_does_not_depend_on_git_or_current_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RUNNING_IN_DOCKER", raising=False)

    assert Path(common.get_repo_root()) == ROOT


@pytest.mark.parametrize("docker", [False, True])
def test_fresh_import_has_no_process_or_config_side_effects(tmp_path, docker):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env.pop("RUNNING_IN_DOCKER", None)
    if docker:
        env["RUNNING_IN_DOCKER"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", """
from pathlib import Path
from unittest.mock import patch
from utils import common_utils

before = Path.cwd()
assert common_utils._config_cache is None
with patch('os.chdir', side_effect=AssertionError('import changed cwd')), \
     patch('subprocess.check_output', side_effect=AssertionError('import ran git')), \
     patch.object(common_utils, 'load_config', side_effect=AssertionError('import loaded config')):
    import main
assert Path.cwd() == before
assert common_utils._config_cache is None
assert not hasattr(main, 'cfg')
"""],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["categories", "points"])
@pytest.mark.parametrize("weeks", [None, 8])
def test_cli_resolves_application_paths_and_injects_config(monkeypatch, tmp_path, mode, weeks):
    monkeypatch.chdir(tmp_path)
    cfg = {"defaults": {"weeks_in_season": 24}}
    load_config = Mock(return_value=cfg)
    monkeypatch.setattr(app, "load_config", load_config)
    monkeypatch.setattr(
        app,
        "run_processing",
        lambda config, root, calculate, config_loader: calculate(
            config, config_loader(root / "config.yml"), root
        ),
    )
    calls = []

    def build(*args):
        assert Path.cwd() == ROOT
        calls.append(args)

    builder = "build_and_run_points" if mode == "points" else "build_and_run"
    monkeypatch.setattr(app, builder, build)
    argv = ["-b", "atc_pre", "-p", "oopsy_pre", "-a", "atc", "-sb", "-m", mode]
    if weeks is not None:
        argv.extend(["-wk", str(weeks)])
    app.main(argv)

    load_config.assert_called_once_with(ROOT / "config.yml")
    assert calls == [("atc_pre", "oopsy_pre", True, "atc", weeks or 24, ROOT, cfg)]
    assert calls[0][-1] is cfg
    assert Path.cwd() == tmp_path


def test_cli_restores_directory_on_failure(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app, "load_config", Mock(return_value={"defaults": {}}))
    monkeypatch.setattr(
        app,
        "run_processing",
        lambda config, root, calculate, config_loader: calculate(
            config, config_loader(root / "config.yml"), root
        ),
    )
    monkeypatch.setattr(app, "build_and_run", Mock(side_effect=RuntimeError("builder failed")))
    with pytest.raises(RuntimeError, match="builder failed"):
        app.main(["-b", "atc_pre", "-p", "atc_pre"])
    assert Path.cwd() == tmp_path


def test_cli_accepts_serialized_run_configuration(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = {"defaults": {"weeks_in_season": 20}}
    monkeypatch.setattr(app, "load_config", Mock(return_value=cfg))
    builder = Mock()
    monkeypatch.setattr(app, "build_and_run", builder)
    run_config = RunConfig(
        "pre", "atc", "oopsy", weeks_completed=9, refresh_projections=True
    )
    run_calls = []

    def run(config, root, calculate, config_loader):
        run_calls.append(config)
        return calculate(config, config_loader(root / "config.yml"), root)

    monkeypatch.setattr(app, "run_processing", run)

    app.main(["--run-config-json", run_config.to_json()])

    assert run_calls == [run_config]
    assert builder.call_args.args == (
        "atc_pre", "oopsy_pre", False, None, 9, ROOT, cfg
    )
    assert Path.cwd() == tmp_path


def test_help_does_not_load_config_or_change_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    load_config = Mock(side_effect=AssertionError("help loaded config"))
    monkeypatch.setattr(app, "load_config", load_config)
    with pytest.raises(SystemExit) as error:
        app.main(["--help"])
    assert error.value.code == 0
    load_config.assert_not_called()
    assert Path.cwd() == tmp_path


@pytest.mark.parametrize("mode", ["categories", "points"])
@pytest.mark.parametrize("separate_files", [False, True])
def test_builders_use_injected_configuration(
    monkeypatch, tmp_path, mode, separate_files, capsys
):
    cfg = {
        "league_params": {
            "source": "parameters",
            "workbook_path": "custom/history.xlsx",
            "parameters_sheet": "Custom",
        },
        "export": {"separate_files": separate_files},
        "defaults": {"num_teams": 3, "num_starters": 2, "num_relievers": 1},
        "points": {"hitters": {"HR": 7}},
        "use_gcs": False,
    }
    previous_config = {"use_gcs": True}
    monkeypatch.setattr(common, "_config_cache", previous_config)
    collaborators = {}
    for name in (
        "ExcelProjectionLoader", "ExcelLeagueHistLoader",
        "SeasonWorkbookLeagueHistLoader", "SgpParams", "TeamProcessor",
        "SgpCalculator", "SgpHitters", "SgpPitchers", "SgpProcessor",
        "PointsHitters", "PointsPitchers", "PointsProcessor", "export_sgp", "export_points",
    ):
        collaborators[name] = Mock()
        monkeypatch.setattr(app, name, collaborators[name])
    monkeypatch.setattr(app, "load_config", Mock(side_effect=AssertionError("builder loaded config")))

    def check_downstream_config(*args, **kwargs):
        assert common.load_config() is cfg
        assert common.get_pitcher_counts() == (3, 2, 1)
        assert common.parse_hitter_points_config() == {"HR": 7.0}
        assert common.is_gcs_enabled() is False
        return Mock()

    # Check configuration during construction, combined export, and optional exports.
    collaborators["ExcelProjectionLoader"].side_effect = check_downstream_config
    collaborators["SgpParams"].return_value.replacement_levels = {"HR": 18.5}
    collaborators["SgpParams"].return_value.cat_stds = {"HR": 7.1}
    processor = collaborators["PointsProcessor" if mode == "points" else "SgpProcessor"]
    getattr(processor.return_value, "export_points" if mode == "points" else "export_sgp").side_effect = check_downstream_config
    collaborators["export_points" if mode == "points" else "export_sgp"].side_effect = check_downstream_config

    builder = app.build_and_run_points if mode == "points" else app.build_and_run
    builder("atc_pre", "oopsy_pre", True, "atc", 26, tmp_path, cfg)

    output = capsys.readouterr().out
    if mode == "categories":
        assert "[LEAGUE PARAMETERS] Loader:" in output
        assert "HR: replacement=18.5000000000, sgp_std=7.1000000000" in output
    else:
        assert "[LEAGUE PARAMETERS]" not in output

    collaborators["ExcelProjectionLoader"].assert_called_once_with(base_dir=tmp_path, weeks=26)
    if mode == "categories":
        collaborators["ExcelLeagueHistLoader"].assert_called_once_with(
            workbook_path=os.path.join(tmp_path, "custom/history.xlsx"), sheet_name="Custom",
        )
    exporter = collaborators["export_points" if mode == "points" else "export_sgp"]
    assert exporter.call_count == (3 if separate_files else 0)
    assert common.load_config() is previous_config


def test_season_sheet_history_source_uses_configured_weights_and_roster_divisors(
    monkeypatch, tmp_path
):
    cfg = {
        "league_params": {
            "source": "season_sheets",
            "workbook_path": "included/history.xlsx",
            "season_weights": {2026: 5, 2025: 4},
        },
        "defaults": {
            "num_teams": 12,
            "num_bats": 13,
            "num_starters": 8,
            "num_relievers": 4,
        },
        "categories": {
            "hitters": {"counting": ["R", "HR"], "rate": [["OBP", "PA_SH"]]},
            "pitchers": {
                "counting": ["SO", "QS", "SV_HLD"],
                "rate": [["ERA", "IP"]],
            },
        },
    }
    loader = Mock()
    constructor = Mock(return_value=loader)
    monkeypatch.setattr(app, "SeasonWorkbookLeagueHistLoader", constructor)

    result = app._create_league_history_loader(tmp_path, cfg)

    assert result is loader
    constructor.assert_called_once_with(
        workbook_path=os.path.join(tmp_path, "included/history.xlsx"),
        season_weights={2026: 5, 2025: 4},
        lower_is_better=("ERA", "WHIP"),
        category_divisors={
            "R": 13,
            "HR": 13,
            "SO": 12,
            "QS": 8,
            "SV_HLD": 4,
        },
        expected_team_count=12,
        expected_categories={"R", "HR", "OBP", "SO", "QS", "SV_HLD", "ERA"},
    )


def test_auto_history_source_selects_calculation_for_year_sheets(
    monkeypatch, tmp_path
):
    history_path = tmp_path / "seasons.xlsx"
    workbook = Workbook()
    workbook.active.title = "2024"
    workbook.save(history_path)
    cfg = {
        "league_params": {
            "source": "auto",
            "workbook_path": "seasons.xlsx",
        },
        "defaults": {"num_teams": 12},
        "categories": {
            "hitters": {"counting": ["R"], "rate": []},
            "pitchers": {"counting": ["SO"], "rate": []},
        },
    }
    constructor = Mock()
    monkeypatch.setattr(app, "SeasonWorkbookLeagueHistLoader", constructor)

    app._create_league_history_loader(tmp_path, cfg)

    constructor.assert_called_once()


def test_auto_history_source_preserves_legacy_parameters_workbooks(
    monkeypatch, tmp_path
):
    history_path = tmp_path / "legacy.xlsx"
    workbook = Workbook()
    workbook.active.title = "Parameters"
    workbook.save(history_path)
    cfg = {
        "league_params": {
            "source": "auto",
            "workbook_path": "legacy.xlsx",
        },
    }
    constructor = Mock()
    monkeypatch.setattr(app, "ExcelLeagueHistLoader", constructor)

    app._create_league_history_loader(tmp_path, cfg)

    constructor.assert_called_once_with(
        workbook_path=os.path.join(tmp_path, "legacy.xlsx"),
        sheet_name="Parameters",
    )


@pytest.mark.parametrize("builder", [app.build_and_run, app.build_and_run_points])
def test_builder_restores_config_after_failure(monkeypatch, tmp_path, builder):
    previous_config = {"use_gcs": True}
    monkeypatch.setattr(common, "_config_cache", previous_config)

    def fail(**kwargs):
        assert common.load_config() == {}
        raise RuntimeError("loader failed")

    monkeypatch.setattr(app, "ExcelProjectionLoader", fail)
    with pytest.raises(RuntimeError, match="loader failed"):
        builder("atc_pre", "atc_pre", False, None, 26, tmp_path, {})
    assert common.load_config() is previous_config


def test_main_reads_application_config_despite_previous_cache(monkeypatch, tmp_path):
    (tmp_path / "config.yml").write_text("defaults:\n  weeks_in_season: 19\n")
    monkeypatch.setattr(app, "__file__", str(tmp_path / "main.py"))
    previous_config = {"defaults": {"weeks_in_season": 99}}
    monkeypatch.setattr(common, "_config_cache", previous_config)
    build = Mock()
    monkeypatch.setattr(app, "build_and_run", build)
    monkeypatch.setattr(
        app,
        "run_processing",
        lambda config, root, calculate, config_loader: calculate(
            config, config_loader(root / "config.yml"), root
        ),
    )

    app.main(["-b", "atc_pre", "-p", "atc_pre"])

    assert build.call_args.args[4] == 19
    assert build.call_args.args[-1] == {"defaults": {"weeks_in_season": 19}}
    assert common.load_config() is previous_config
