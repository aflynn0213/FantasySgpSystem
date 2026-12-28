"""Offline tests for unified FanGraphs download selection and execution."""
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pandas as pd
import pytest
import requests

from update_scripts import get_projections_stats as download
from utils import common_utils


@pytest.fixture
def cfg():
    return {"downloads": {"stats_season": 2026, "projection_season": 2027},
            "defaults": {"num_teams": 10, "num_starters": 7, "num_relievers": 3},
            "auction_calculator": {"dollars": 300}, "use_gcs": False}


def test_dataset_seasons_and_league_settings(cfg):
    datasets = download.build_datasets(cfg, "preseason") + download.build_datasets(cfg, "eoy")
    assert len(datasets) == 8
    assert len({item.path for item in datasets}) == 8
    for item in datasets:
        query = parse_qs(urlsplit(item.url).query)
        if item.kind == "stats":
            assert query["season"] == query["season1"] == ["2026"]
            assert item.season == 2026
        if item.kind == "auction":
            assert query["teams"] == ["10"]
            assert query["dollars"] == ["300"]
            if item.path.endswith("_eoy.xlsx"):
                assert query["proj"] == ["2026"]
        if item.kind == "projection":
            assert item.season == 2027
    assert {item.path for item in datasets if item.kind == "stats"} == {
        "stats/fangraphs_hitting_stats.xlsx", "stats/fangraphs_pitching_stats.xlsx"}


def test_season_overrides_and_projection_slug_aliases(cfg):
    cfg["downloads"]["projection_systems"] = {"hitting": {"batx": "thebatx"}, "pitching": {"batx": "thebat"}}
    datasets = download.build_datasets(cfg, "preseason", projection_season=2028) + download.build_datasets(cfg, "eoy", stats_season=2025)
    assert datasets[0].path == "projections/fangraphs_hitting_batx.xlsx"
    assert parse_qs(urlsplit(datasets[0].url).query)["type"] == ["thebatx"]
    assert datasets[0].season == 2028
    assert datasets[-1].season == 2025
    assert parse_qs(urlsplit(datasets[-1].url).query)["proj"] == ["2025"]


@pytest.mark.parametrize("year", [None, True, "2026", 0])
def test_invalid_season_rejected(cfg, year):
    cfg["downloads"]["stats_season"] = year
    with pytest.raises(ValueError, match="stats_season"):
        download.build_datasets(cfg, "eoy")


@pytest.mark.parametrize("wrapper", [None, "data", "rows", "players"])
def test_normalizes_api_rows(wrapper):
    rows = [{"PlayerName": "Player", "playerid": "001", "HR": 5}]
    frame = download.normalize_rows({wrapper: rows} if wrapper else rows)
    assert frame.iloc[0]["Name"] == "Player"
    assert frame.iloc[0]["PlayerId"] == "001"


@pytest.mark.parametrize("payload", [[], {"data": []}, [{"Name": "Missing ID"}]])
def test_rejects_invalid_api_data(payload):
    with pytest.raises(ValueError):
        download.normalize_rows(payload)


@pytest.mark.parametrize("api_fails", [False, True])
@pytest.mark.parametrize("group", ["preseason", "eoy"])
def test_api_fallback_and_publication(monkeypatch, tmp_path, cfg, api_fails, group):
    item = download.build_datasets(cfg, group)[0]
    frame = valid_frame(item)
    api = Mock(return_value=frame, side_effect=requests.HTTPError() if api_fails else None)
    csv = Mock(return_value=frame)
    publish = Mock()
    monkeypatch.setattr(download, "projection_frame" if group == "preseason" else "stats_frame", api)
    monkeypatch.setattr(download, "csv_frame", csv)
    monkeypatch.setattr(download, "publish_dataset", publish)
    download.download_dataset(item, tmp_path, tmp_path, Mock())
    assert csv.call_count == int(api_fails)
    assert (tmp_path / item.path).exists()
    publish.assert_called_once_with(str(tmp_path / item.path), item.path,
        season=item.season, projection_system=item.projection_system, period=item.period)


def test_publication_failure_does_not_repeat_download(monkeypatch, tmp_path, cfg):
    item = download.build_datasets(cfg, "preseason")[0]
    api = Mock(return_value=valid_frame(item))
    csv = Mock()
    monkeypatch.setattr(download, "projection_frame", api)
    monkeypatch.setattr(download, "csv_frame", csv)
    monkeypatch.setattr(download, "publish_dataset", Mock(side_effect=RuntimeError("publish failed")))
    with pytest.raises(RuntimeError, match="publish failed"):
        download.download_dataset(item, tmp_path, tmp_path, Mock())
    csv.assert_not_called()
    api.assert_called_once()


def test_failed_download_preserves_existing_workbook(monkeypatch, tmp_path, cfg):
    item = download.build_datasets(cfg, "eoy")[0]
    target = tmp_path / item.path
    target.parent.mkdir()
    target.write_bytes(b"previous workbook")
    monkeypatch.setattr(download, "stats_frame", Mock(side_effect=ValueError("API failed")))
    monkeypatch.setattr(download, "csv_frame", Mock(side_effect=TimeoutError()))
    publish = Mock()
    monkeypatch.setattr(download, "publish_dataset", publish)
    with pytest.raises(TimeoutError):
        download.download_dataset(item, tmp_path, tmp_path, Mock())
    assert target.read_bytes() == b"previous workbook"
    publish.assert_not_called()


def test_main_does_not_create_browser_when_api_path_succeeds(monkeypatch, cfg):
    previous = {"use_gcs": True}
    monkeypatch.setattr(common_utils, "_config_cache", previous)
    monkeypatch.setattr(download, "load_config", lambda path: cfg)
    create_driver = Mock()
    login = Mock()
    monkeypatch.setattr(download, "create_driver", create_driver)
    monkeypatch.setattr(download, "login_to_fangraphs", login)
    monkeypatch.setattr(download, "download_dataset", Mock())

    download.main(["--mode", "eoy"])

    create_driver.assert_not_called()
    login.assert_not_called()
    assert common_utils.load_config() is previous


def test_main_quits_browser_and_restores_config_after_csv_fallback(monkeypatch, cfg):
    driver = Mock()
    previous = {"use_gcs": True}
    monkeypatch.setattr(common_utils, "_config_cache", previous)
    monkeypatch.setattr(download, "load_config", lambda path: cfg)
    monkeypatch.setenv("FANGRAPHS_USERNAME", "test")
    monkeypatch.setenv("FANGRAPHS_PASSWORD", "test")
    monkeypatch.setattr(download, "create_driver", Mock(return_value=driver))
    monkeypatch.setattr(download, "login_to_fangraphs", Mock())

    def fail(dataset, root, download_folder, get_driver):
        assert common_utils.load_config() is cfg
        assert get_driver() is driver
        raise RuntimeError("download failed")

    monkeypatch.setattr(download, "download_dataset", fail)
    with pytest.raises(RuntimeError, match="download failed"):
        download.main(["--mode", "eoy"])
    driver.quit.assert_called_once()
    assert common_utils.load_config() is previous


def test_dry_run_from_another_directory_needs_no_credentials(tmp_path):
    env = os.environ.copy()
    env.pop("FANGRAPHS_USERNAME", None)
    env.pop("FANGRAPHS_PASSWORD", None)
    result = subprocess.run([sys.executable, str(Path(download.__file__).resolve()),
                             "--mode", "eoy", "--stats-season", "2024", "--dry-run"],
                            cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert "season=2024" in result.stdout
    assert "projections/fangraphs" not in result.stdout
    assert list(tmp_path.iterdir()) == []


def stats_row(player_id, stat="bat", season=2026):
    row = {"Name": '<a href="player">HTML name</a>', "PlayerName": "Plain Name",
           "Team": '<a href="team">HTML team</a>', "TeamName": "SEA",
           "playerid": player_id, "Season": season}
    fields = ("PA", "AB", "SH", "R", "HR", "RBI", "SB", "OBP", "SLG") if stat == "bat" else (
        "GS", "IP", "QS", "SV", "HLD", "SO", "BB", "ER", "H", "TBF")
    row.update(dict.fromkeys(fields, 1))
    return row


@pytest.mark.parametrize("stat,minimum", [("bat", 100), ("pit", 40)])
def test_stats_pagination_and_names(monkeypatch, stat, minimum):
    calls = []

    def request(page_url, api_url, params):
        calls.append(dict(params))
        page = params["pagenum"]
        rows = [stats_row(1, stat), stats_row(2, stat)] if page == 1 else [stats_row(3, stat)]
        return {"data": rows, "totalCount": 3}

    monkeypatch.setattr(download, "request_json", request)
    frame = download.stats_frame(download.build_stats_url(stat, 2026, minimum), page_size=2)
    assert frame["PlayerId"].tolist() == ["1", "2", "3"]
    assert frame["Name"].tolist() == ["Plain Name"] * 3
    assert frame["Team"].tolist() == ["SEA"] * 3
    assert [call["pagenum"] for call in calls] == [1, 2]
    assert all(call["qual"] == str(minimum) and call["season"] == call["season1"] == "2026" for call in calls)


@pytest.mark.parametrize("second", [
    {"data": [], "totalCount": 2},
    {"data": [stats_row(2)], "totalCount": 3},
])
def test_stats_rejects_partial_or_inconsistent_pages(monkeypatch, second):
    monkeypatch.setattr(download, "request_json", Mock(side_effect=[
        {"data": [stats_row(1)], "totalCount": 2}, second]))
    with pytest.raises(ValueError):
        download.stats_frame(download.build_stats_url("bat", 2026, 100), page_size=1)


def test_stats_rejects_missing_scoring_columns(monkeypatch, cfg):
    row = stats_row(1)
    del row["SH"]
    monkeypatch.setattr(download, "request_json", Mock(return_value={"data": [row], "totalCount": 1}))
    with pytest.raises(ValueError, match="SH"):
        download.validate_dataset(
            download.stats_frame(download.build_stats_url("bat", 2026, 100)),
            download.build_datasets(cfg, "eoy")[0])


@pytest.mark.parametrize("mode", ["preseason", "inseason", "eoy"])
@pytest.mark.parametrize("role", ["hitting", "pitching"])
@pytest.mark.parametrize("failure", [None, "http", "schema"])
def test_auction_api_and_fallback(monkeypatch, tmp_path, cfg, mode, role, failure):
    item = next(item for item in download.build_datasets(cfg, mode, stats_season=2027)
                if item.kind == "auction" and role in item.path)
    playing_time = "PA" if role == "hitting" else "IP"
    row = {"PlayerName": "Plain Name", "Name": '<a href="player">HTML</a>',
           "playerid": "001", "POS": "OF" if role == "hitting" else "SP", playing_time: 100}
    if failure == "schema":
        del row["POS"]
    request = Mock(return_value={"data": [row]}, side_effect=requests.HTTPError() if failure == "http" else None)
    monkeypatch.setattr(download, "request_json", request)
    csv = Mock(return_value=pd.DataFrame({"Name": ["CSV Name"], "PlayerId": ["001"], "POS": ["OF"], playing_time: [100]}))
    monkeypatch.setattr(download, "csv_frame", csv)
    publish = Mock()
    monkeypatch.setattr(download, "publish_dataset", publish)
    driver = Mock()
    get_driver = Mock(return_value=driver)
    download.download_dataset(item, tmp_path, tmp_path, get_driver)
    if failure is not None:
        csv.assert_called_once_with(driver, item.url, tmp_path)
        assert urlsplit(item.url).path == "/fantasy-tools/auction-calculator"
    else:
        csv.assert_not_called()
    params = request.call_args.args[2]
    query = {k:v[0] for k,v in parse_qs(urlsplit(item.url).query, keep_blank_values=True).items()}
    query.pop("view")
    assert params == query
    assert request.call_args.args[1] == "https://www.fangraphs.com/api/fantasy/auction-calculator/data"
    assert params["possrc"] == "games"
    assert params["dc"] == "0"
    assert params["adp"] == "1000"
    assert params["adptf"] == "30"
    assert params["aav"] == "avg_salary"
    assert params["tiersd"] == "0.15"
    assert params["type"] == ("bat" if role == "hitting" else "pit")
    frame = pd.read_excel(tmp_path / item.path, dtype={"PlayerId": str})
    assert frame.iloc[0]["Name"] == ("Plain Name" if failure is None else "CSV Name")
    assert frame.iloc[0]["PlayerId"] == "001"
    publish.assert_called_once_with(str(tmp_path / item.path), item.path,
        season=item.season, projection_system=item.projection_system, period=item.period)


def test_auction_publication_failure_does_not_trigger_fallback(monkeypatch, tmp_path, cfg):
    item = next(item for item in download.build_datasets(cfg, "preseason") if item.kind == "auction")
    monkeypatch.setattr(download, "auction_frame", Mock(return_value=valid_frame(item)))
    csv = Mock()
    monkeypatch.setattr(download, "csv_frame", csv)
    monkeypatch.setattr(download, "publish_dataset", Mock(side_effect=RuntimeError("publish failed")))
    with pytest.raises(RuntimeError, match="publish failed"):
        download.download_dataset(item, tmp_path, tmp_path, Mock())
    csv.assert_not_called()


@pytest.mark.parametrize("rows", [[], [{"Name": "A", "PlayerId": "1", "POS": "OF"}]])
def test_auction_rejects_invalid_payload(monkeypatch, cfg, rows):
    monkeypatch.setattr(download, "request_json", Mock(return_value={"data": rows}))
    with pytest.raises(ValueError):
        download.validate_dataset(
            download.auction_frame(download.build_auction_url("oopsy", "bat", cfg)),
            next(item for item in download.build_datasets(cfg, "preseason") if item.kind == "auction"))


@pytest.mark.parametrize("mode,count", [("preseason", 4), ("inseason", 6), ("eoy", 4)])
def test_modes_select_only_their_workflow(cfg, mode, count):
    datasets = download.build_datasets(cfg, mode, stats_season=2027)
    assert len(datasets) == count
    assert len({item.path for item in datasets}) == count
    if mode == "preseason":
        assert all(item.period == "preseason" for item in datasets)
        assert all(item.kind != "stats" for item in datasets)
    elif mode == "eoy":
        assert all(item.period == "eoy" for item in datasets)
        assert all(item.kind != "projection" for item in datasets)
    else:
        paths = {item.path for item in datasets}
        assert paths == {
            "stats/fangraphs_hitting_stats.xlsx", "stats/fangraphs_pitching_stats.xlsx",
            "ros/fangraphs_hitting_batx_ros.xlsx", "ros/fangraphs_pitching_oopsy_ros.xlsx",
            "auction_calculator_exports/auc_calc_hitting_batx_ros.xlsx",
            "auction_calculator_exports/auc_calc_pitching_oopsy_ros.xlsx",
        }
        for item in datasets:
            assert item.season == 2027
            if item.kind == "stats":
                assert item.period == "td"
            else:
                assert item.period == "ros"
                query = parse_qs(urlsplit(item.url).query)
                slug = query["proj" if item.kind == "auction" else "type"][0]
                assert slug == ("rthebatx" if "hitting" in item.path else "roopsydc")


def test_inseason_rejects_mixed_seasons(cfg):
    with pytest.raises(ValueError, match="matching stats and projection seasons"):
        download.build_datasets(cfg, "inseason")


def test_ros_systems_are_configurable(cfg):
    cfg["downloads"]["ros_systems"] = {"hitting": {"atc": "ratcdc"}, "pitching": {"atc": "ratcdc"}}
    datasets = download.build_datasets(cfg, "inseason", stats_season=2027)
    projections = [item for item in datasets if item.kind == "projection"]
    assert {item.path for item in projections} == {
        "ros/fangraphs_hitting_atc_ros.xlsx", "ros/fangraphs_pitching_atc_ros.xlsx"}
    assert all(parse_qs(urlsplit(item.url).query)["type"] == ["ratcdc"] for item in projections)


def test_cli_requires_mode_before_loading_config(monkeypatch):
    load = Mock(side_effect=AssertionError("must select a mode first"))
    monkeypatch.setattr(download, "load_config", load)
    with pytest.raises(SystemExit) as error:
        download.main([])
    assert error.value.code == 2
    load.assert_not_called()


@pytest.mark.parametrize("module,mode", [("refresh_projections", "preseason"), ("update_stats", "inseason")])
def test_compatibility_entry_points_select_modes(monkeypatch, module, mode):
    from importlib import import_module
    wrapper = import_module(f"update_scripts.{module}")
    run = Mock()
    monkeypatch.setattr(wrapper, "download_main", run)
    wrapper.main(["--dry-run"])
    run.assert_called_once_with(["--mode", mode, "--dry-run"])


@pytest.mark.parametrize("mode,kind", [("preseason", "projection"), ("inseason", "projection"), ("eoy", "stats"), ("preseason", "auction")])
@pytest.mark.parametrize("failure", ["http", "timeout", "html", "invalid_json"])
def test_http_failures_use_csv_fallback_only_after_direct_api_request(monkeypatch, tmp_path, cfg, mode, kind, failure):
    item = next(item for item in download.build_datasets(cfg, mode, stats_season=2027) if item.kind == kind)
    response = Mock(headers={"Content-Type": "application/json"})
    if failure == "http":
        response.raise_for_status.side_effect = requests.HTTPError("403")
    elif failure == "html":
        response.headers["Content-Type"] = "text/html"
    elif failure == "invalid_json":
        response.json.side_effect = requests.exceptions.JSONDecodeError("invalid", "<html>", 0)
    get = Mock(return_value=response)
    if failure == "timeout":
        get.side_effect = requests.Timeout()
    monkeypatch.setattr(download.requests, "get", get)
    driver = Mock()
    fallback = valid_frame(item)
    fallback["Name"] = "Fallback"
    csv = Mock(return_value=fallback)
    monkeypatch.setattr(download, "csv_frame", csv)
    publish = Mock()
    monkeypatch.setattr(download, "publish_dataset", publish)

    get_driver = Mock(return_value=driver)
    download.download_dataset(item, tmp_path, tmp_path, get_driver)

    get_driver.assert_called_once_with()
    driver.get.assert_not_called()
    assert get.call_args.kwargs["headers"]["Referer"] == item.url
    csv.assert_called_once_with(driver, item.url, tmp_path)
    assert not urlsplit(item.url).path.startswith("/api/")
    assert pd.read_excel(tmp_path / item.path).iloc[0]["Name"] == "Fallback"
    publish.assert_called_once()


@pytest.mark.parametrize(("status_code", "message"), [
    (403, "FanGraphs/Cloudflare rejected the API request"),
    (500, "FanGraphs API returned HTTP 500"),
])
def test_request_json_uses_direct_request_and_reports_http_status(monkeypatch, capsys, status_code, message):
    response = Mock(status_code=status_code, headers={"Content-Type": "application/json"})
    response.raise_for_status.side_effect = requests.HTTPError()
    get = Mock(return_value=response)
    monkeypatch.setattr(download.requests, "get", get)

    with pytest.raises(requests.HTTPError, match=message):
        download.request_json("https://www.fangraphs.com/projections", "https://api.example/data", {})

    get.assert_called_once()
    assert get.call_args.args[0] == "https://api.example/data"
    assert "Fetching JSON request from: https://api.example/data" in capsys.readouterr().out


def test_csv_export_ignores_old_files_and_waits_for_completion(monkeypatch, tmp_path):
    from selenium.webdriver.support import ui
    (tmp_path / "old.csv").write_text("Name,PlayerId\nWrong,9\n")
    partial = tmp_path / "new.csv.crdownload"
    completed = tmp_path / "new.csv"
    driver = Mock()
    button = Mock()
    monkeypatch.setattr(ui, "WebDriverWait", Mock(return_value=Mock(until=Mock(return_value=button))))
    driver.execute_script.side_effect = lambda *args: partial.write_text("Name,PlayerId\nCorrect,001\n")
    sleep = Mock(side_effect=lambda seconds: partial.rename(completed))
    monkeypatch.setattr(download.time, "sleep", sleep)
    url = "https://www.fangraphs.com/fantasy-tools/auction-calculator?type=bat&proj=oopsy"

    frame = download.csv_frame(driver, url, tmp_path)

    driver.get.assert_called_once_with(url)
    driver.execute_script.assert_called_once_with("arguments[0].click();", button)
    sleep.assert_called_once()
    assert frame.iloc[0]["Name"] == "Correct"
    assert frame.iloc[0]["PlayerId"] == "001"


def test_csv_timeout_does_not_reuse_old_export(monkeypatch, tmp_path):
    from selenium.webdriver.support import ui
    (tmp_path / "old.csv").write_text("Name,PlayerId\nWrong,9\n")
    driver = Mock()
    monkeypatch.setattr(ui, "WebDriverWait", Mock(return_value=Mock(until=Mock(return_value=Mock()))))
    monkeypatch.setattr(download.time, "monotonic", Mock(side_effect=[0, 0, 91]))
    monkeypatch.setattr(download.time, "sleep", Mock())
    with pytest.raises(TimeoutError, match="No new completed"):
        download.csv_frame(driver, "https://www.fangraphs.com/projections?type=oopsy&stats=bat", tmp_path)


# Representative valid exports, independent of the validator's implementation.
def valid_frame(item):
    row = {"Name": "Player", "PlayerId": "001"}
    if item.kind == "auction":
        row.update(POS="OF" if "hitting" in item.path else "SP", PA=100, IP=50)
    elif item.kind in {"stats", "projection"}:
        row.update(PA=100, AB=90, SH=0, R=10, HR=2, RBI=8, SB=1, OBP=.3, SLG=.4,
                   GS=10, IP=50, QS=3, SV=0, HLD=0, SO=40, BB=10, ER=20, H=45, TBF=200)
    return pd.DataFrame([row])


@pytest.mark.parametrize("kind,role", [(kind, role) for kind in ("auction", "stats", "projection") for role in ("hitting", "pitching")])
@pytest.mark.parametrize("invalid_csv", [False, True])
def test_shared_validation_controls_fallback_and_preserves_workbook(monkeypatch, tmp_path, cfg, kind, role, invalid_csv):
    mode = "eoy" if kind == "stats" else "preseason"
    item = next(item for item in download.build_datasets(cfg, mode) if item.kind == kind and role in item.path)
    valid = valid_frame(item)
    column = "POS" if kind == "auction" else ("PA" if role == "hitting" else "IP") if kind == "stats" else "PlayerId"
    invalid = valid.drop(columns=[column])
    monkeypatch.setattr(download, {"auction": "auction_frame", "stats": "stats_frame", "projection": "projection_frame"}[kind], Mock(return_value=invalid))
    csv = Mock(return_value=invalid if invalid_csv else valid)
    monkeypatch.setattr(download, "csv_frame", csv)
    publish = Mock()
    monkeypatch.setattr(download, "publish_dataset", publish)
    path = tmp_path / item.path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"previous workbook")
    driver = Mock()
    if invalid_csv:
        with pytest.raises(ValueError, match=column):
            download.download_dataset(item, tmp_path, tmp_path, lambda: driver)
        assert path.read_bytes() == b"previous workbook"
        assert not path.with_suffix(".tmp.xlsx").exists()
        publish.assert_not_called()
    else:
        download.download_dataset(item, tmp_path, tmp_path, lambda: driver)
        assert pd.read_excel(path).iloc[0]["Name"] == "Player"
        publish.assert_called_once()
    csv.assert_called_once_with(driver, item.url, tmp_path)


@pytest.mark.parametrize("kind", ["projection", "stats", "auction"])
@pytest.mark.parametrize("source", ["api", "csv"])
def test_download_preserves_rows_with_missing_values(monkeypatch, tmp_path, cfg, capsys, kind, source):
    item = next(item for item in download.build_datasets(cfg, "eoy" if kind == "stats" else "preseason") if item.kind == kind)
    good = valid_frame(item)
    good["Team"] = None
    good["ADP"] = None
    rows = [good]
    for column, value in [("Name", None), ("Name", "  "), ("PlayerId", None), ("PlayerId", " ")]:
        bad = good.copy()
        bad["PlayerId"] = "sa3062961"
        bad[column] = value
        rows.append(bad)
    dirty = pd.concat(rows, ignore_index=True)
    fetch = Mock(return_value=dirty, side_effect=requests.HTTPError() if source == "csv" else None)
    monkeypatch.setattr(download, {"projection":"projection_frame", "stats":"stats_frame", "auction":"auction_frame"}[kind], fetch)
    csv = Mock(return_value=dirty)
    monkeypatch.setattr(download, "csv_frame", csv)
    publish = Mock()
    monkeypatch.setattr(download, "publish_dataset", publish)
    download.download_dataset(item, tmp_path, tmp_path, Mock())
    saved = pd.read_excel(tmp_path / item.path, dtype={"PlayerId": str})
    assert len(saved) == 5
    pd.testing.assert_frame_equal(saved.isna(), dirty.isna())
    pd.testing.assert_frame_equal(
        saved.astype(object).fillna(""), dirty.astype(object).fillna(""), check_dtype=False)
    assert saved.iloc[0]["PlayerId"] == "001"
    assert pd.isna(saved.iloc[0]["Team"])
    assert pd.isna(saved.iloc[0]["ADP"])
    assert csv.call_count == int(source == "csv")
    publish.assert_called_once()
    warning = capsys.readouterr().out
    assert "dropped" not in warning


def test_normalization_preserves_null_ids(cfg):
    item = download.build_datasets(cfg, "preseason")[0]
    fields = valid_frame(item).drop(columns=["Name", "PlayerId"]).iloc[0].to_dict()
    frame = download.normalize_rows([
        {"PlayerName":"No ID", "playerid":None, **fields},
        {"PlayerName":"Good", "playerid":"001", **fields},
    ])
    assert pd.isna(frame.iloc[0]["PlayerId"])
    cleaned = download.validate_dataset(frame, item)
    assert cleaned is frame
    assert len(cleaned) == 2
    assert cleaned.iloc[1]["PlayerId"] == "001"


def test_stats_pagination_preserves_missing_values(monkeypatch, cfg):
    unnamed = stats_row(2)
    unnamed["PlayerName"] = None
    no_id = stats_row(None)
    request = Mock(side_effect=[
        {"data":[stats_row(1), unnamed], "totalCount":4},
        {"data":[no_id, stats_row(3)], "totalCount":4},
    ])
    monkeypatch.setattr(download, "request_json", request)
    item = download.build_datasets(cfg, "eoy")[0]
    frame = download.stats_frame(item.url, page_size=2)
    cleaned = download.validate_dataset(frame, item)
    assert request.call_count == 2
    assert cleaned is frame
    assert len(cleaned) == 4
    assert cleaned["PlayerId"].dropna().tolist() == ["1", "2", "3"]
    assert pd.isna(cleaned.iloc[1]["Name"])
    assert pd.isna(cleaned.iloc[2]["PlayerId"])


def test_empty_fallback_preserves_previous_workbook(monkeypatch, tmp_path, cfg):
    item = download.build_datasets(cfg, "preseason")[0]
    path = tmp_path / item.path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"previous workbook")
    invalid = pd.DataFrame(columns=["Name", "PlayerId"])
    monkeypatch.setattr(download, "projection_frame", Mock(return_value=invalid))
    csv = Mock(return_value=invalid)
    monkeypatch.setattr(download, "csv_frame", csv)
    publish = Mock()
    monkeypatch.setattr(download, "publish_dataset", publish)
    with pytest.raises(ValueError, match="no player rows"):
        download.download_dataset(item, tmp_path, tmp_path, Mock())
    csv.assert_called_once()
    assert path.read_bytes() == b"previous workbook"
    assert not path.with_suffix(".tmp.xlsx").exists()
    publish.assert_not_called()


@pytest.mark.parametrize("kind", ["projection", "stats", "auction"])
def test_validator_preserves_all_null_and_duplicate_rows(cfg, kind):
    item = next(item for item in download.build_datasets(cfg, "eoy" if kind == "stats" else "preseason") if item.kind == kind)
    frame = valid_frame(item)
    frame.loc[0, :] = None
    frame = pd.concat([frame, frame], ignore_index=True)
    assert download.validate_dataset(frame, item) is frame
    assert len(frame) == 2
    assert frame.isna().all().all()


def test_stats_pagination_preserves_duplicate_ids_and_season_values(monkeypatch, cfg):
    request = Mock(side_effect=[
        {"data": [stats_row(1)], "totalCount": 2},
        {"data": [stats_row(1, season=2025)], "totalCount": 2},
    ])
    monkeypatch.setattr(download, "request_json", request)
    item = download.build_datasets(cfg, "eoy")[0]
    frame = download.stats_frame(item.url, page_size=1)
    assert download.validate_dataset(frame, item) is frame
    assert frame["PlayerId"].tolist() == ["1", "1"]
    assert frame["Season"].tolist() == [2026, 2025]
    assert request.call_count == 2
