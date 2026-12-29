from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook

from Sgp.loaders.ExcelLeagueHistLoader import ExcelLeagueHistLoader
from Sgp.loaders.ExcelProjectionLoader import ExcelProjectionLoader
from Sgp.loaders.SeasonWorkbookLeagueHistLoader import SeasonWorkbookLeagueHistLoader


@pytest.mark.parametrize(
    ("season_count", "expected_weights"),
    [
        (3, {2021: 1.0, 2022: 2.0, 2023: 3.0}),
        (5, {2021: 1.0, 2022: 2.0, 2023: 3.0, 2024: 4.0, 2025: 5.0}),
        (
            6,
            {
                2021: 1.0,
                2022: 1.0,
                2023: 2.0,
                2024: 3.0,
                2025: 4.0,
                2026: 5.0,
            },
        ),
        (
            8,
            {
                2021: 1.0,
                2022: 1.0,
                2023: 1.0,
                2024: 1.0,
                2025: 2.0,
                2026: 3.0,
                2027: 4.0,
                2028: 5.0,
            },
        ),
    ],
)
def test_season_workbook_weights_follow_number_of_year_sheets(
    tmp_path: Path, season_count, expected_weights
):
    workbook = tmp_path / "seasons.xlsx"
    wb = Workbook()
    for offset in range(season_count):
        sheet = wb.active if offset == 0 else wb.create_sheet()
        sheet.title = str(2021 + offset)
        sheet.append(["R"])
        for value in (4, 3, 2, 1):
            sheet.append([value])
    wb.save(workbook)

    loader = SeasonWorkbookLeagueHistLoader(workbook)
    loader.load()

    assert loader.season_weights_used == expected_weights


def test_league_history_loader_converts_values_and_skips_blank_rows(tmp_path: Path):
    workbook = tmp_path / "history.xlsx"
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Parameters"
    sheet.append([" HR ", "10", 2])
    sheet.append([None, 0, 0])
    sheet.append(["OBP", "", "not a number"])
    wb.save(workbook)

    data = ExcelLeagueHistLoader(workbook).load()

    assert data == {"HR": (10.0, 2.0), "OBP": (None, None)}


def test_league_history_loader_rejects_unknown_sheet(tmp_path: Path):
    workbook = tmp_path / "history.xlsx"
    Workbook().save(workbook)

    with pytest.raises(ValueError, match="Sheet Parameters not found"):
        ExcelLeagueHistLoader(workbook).load()


def test_season_workbook_loader_sorts_categories_and_calculates_parameters(tmp_path: Path):
    workbook = tmp_path / "seasons.xlsx"
    wb = Workbook()
    first = wb.active
    first.title = "2024"
    first.append(["R", "ERA", "K", "SVHD"])
    first.append([100, 4.0, 100, 40])
    first.append([300, 2.0, 300, 20])
    first.append([200, 3.0, 200, 30])
    first.append([400, 5.0, 400, 10])
    second = wb.create_sheet("2025")
    second.append(["R", "ERA", "K", "SVHD"])
    second.append([200, 6.0, 200, 80])
    second.append([600, 4.0, 600, 20])
    second.append([100, 3.0, 100, 60])
    second.append([400, 2.0, 400, 40])
    wb.save(workbook)

    loader = SeasonWorkbookLeagueHistLoader(
        workbook,
        season_weights={2024: 1, 2025: 2},
        category_divisors={"R": 2, "SO": 2, "SV_HLD": 2},
        expected_team_count=4,
        expected_categories={"r", "era", "so", "SV/HLD"},
    )

    params = loader.load()

    assert params["R"] == pytest.approx((50 / 3, 500 / 3))
    assert params["ERA"] == pytest.approx((5, -1))
    assert params["SO"] == pytest.approx((50 / 3, 500 / 3))
    assert params["SV_HLD"] == pytest.approx((25 / 3, 50 / 3))
    assert loader.average_standings["R"] == pytest.approx(
        [1600 / 3, 1100 / 3, 200, 100]
    )
    assert loader.average_standings["ERA"] == pytest.approx([2, 3, 4, 17 / 3])


@pytest.mark.parametrize(
    ("headers", "expected_categories", "missing", "unexpected"),
    [
        (["R"], {"R", "HR"}, "['HR']", "[]"),
        (["R", "HR"], {"R"}, "[]", "['HR']"),
    ],
)
def test_season_workbook_loader_rejects_categories_not_in_config(
    tmp_path: Path, headers, expected_categories, missing, unexpected
):
    workbook = tmp_path / "seasons.xlsx"
    wb = Workbook()
    sheet = wb.active
    sheet.title = "2024"
    sheet.append(headers)
    for value in (10, 8, 6, 4):
        sheet.append([value] * len(headers))
    wb.save(workbook)

    with pytest.raises(ValueError) as exc_info:
        SeasonWorkbookLeagueHistLoader(
            workbook, expected_categories=expected_categories
        ).load()

    assert f"missing {missing}" in str(exc_info.value)
    assert f"unexpected {unexpected}" in str(exc_info.value)
    assert "Season sheet 2024" in str(exc_info.value)


def test_season_workbook_loader_rejects_mismatched_season_categories(tmp_path: Path):
    workbook = tmp_path / "seasons.xlsx"
    wb = Workbook()
    first = wb.active
    first.title = "2024"
    first.append(["R", "HR"])
    first.append([10, 2])
    first.append([8, 1])
    first.append([6, 0])
    first.append([4, 0])
    second = wb.create_sheet("2025")
    second.append(["R", "RBI"])
    second.append([10, 2])
    second.append([8, 1])
    second.append([6, 0])
    second.append([4, 0])
    wb.save(workbook)

    with pytest.raises(ValueError, match="different categories"):
        SeasonWorkbookLeagueHistLoader(
            workbook, expected_categories={"R", "HR"}
        ).load()


def test_season_workbook_loader_rejects_weights_not_matching_sheets(tmp_path: Path):
    workbook = tmp_path / "seasons.xlsx"
    wb = Workbook()
    sheet = wb.active
    sheet.title = "2024"
    sheet.append(["R"])
    sheet.append([10])
    sheet.append([8])
    sheet.append([6])
    sheet.append([4])
    wb.save(workbook)

    with pytest.raises(ValueError, match="Season weights do not match"):
        SeasonWorkbookLeagueHistLoader(workbook, season_weights={2023: 1}).load()


def test_projection_loader_reads_preseason_workbooks_and_normalizes_ids(tmp_path: Path):
    projections = tmp_path / "projections"
    auction = tmp_path / "auction_calculator_exports"
    projections.mkdir()
    auction.mkdir()
    pd.DataFrame({"Name": ["A"], "PlayerId": [123], "R": [10]}).to_excel(
        projections / "fangraphs_hitting_atc.xlsx", index=False
    )
    pd.DataFrame({"PlayerId": [123], "PA": [600]}).to_excel(
        auction / "auc_calc_hitting_atc.xlsx", index=False
    )

    data = ExcelProjectionLoader(base_dir=tmp_path).load("atc_pre", "hitting")

    assert data["weeks"] == 26
    assert data["period"] == "pre"
    assert data["stats"]["PlayerId"].tolist() == ["123"]
    assert data["auc_calc"]["PA"].tolist() == [600]


def test_projection_loader_accepts_end_of_year_projection(tmp_path: Path):
    stats = tmp_path / "stats"
    auction = tmp_path / "auction_calculator_exports"
    stats.mkdir()
    auction.mkdir()
    pd.DataFrame({"Name": ["A"], "PlayerId": [123], "R": [10]}).to_excel(
        stats / "fangraphs_hitting_stats.xlsx", index=False
    )
    pd.DataFrame({"PlayerId": [123], "PA": [600]}).to_excel(
        auction / "auc_calc_hitting_eoy.xlsx", index=False
    )

    data = ExcelProjectionLoader(base_dir=tmp_path).load("eoy", "hitting")

    assert data["projection"] == "eoy"
    assert data["period"] == "eoy"
    assert data["stats"]["PlayerId"].tolist() == ["123"]


def test_projection_loader_rejects_invalid_period(tmp_path: Path):
    with pytest.raises(KeyError, match="Unrecognized period 'mid'"):
        ExcelProjectionLoader(base_dir=tmp_path).load("atc_mid", "hitting")
