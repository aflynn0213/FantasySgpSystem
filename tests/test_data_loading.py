from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook

from Sgp.loaders.ExcelLeagueHistLoader import ExcelLeagueHistLoader
from Sgp.loaders.ExcelProjectionLoader import ExcelProjectionLoader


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
