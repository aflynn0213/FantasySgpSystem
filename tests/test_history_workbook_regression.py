from pathlib import Path

import pytest
import yaml

import main as app
from Sgp.loaders.ExcelLeagueHistLoader import ExcelLeagueHistLoader
from Sgp.loaders.SeasonWorkbookLeagueHistLoader import SeasonWorkbookLeagueHistLoader
from Sgp.params.SgpParams import SgpParams


ROOT = Path(__file__).resolve().parents[1]
LEGACY_WORKBOOK = ROOT / "included" / "leaguehistory.xlsx"
SEASON_WORKBOOK = ROOT / "included" / "leaguehistory_v2.xlsx"
EXPECTED_PARAMETERS = {
    "R": (70.24391026, 15.64621212),
    "HR": (18.31282051, 7.618560606),
    "RBI": (66.65737179, 16.4405303),
    "SB": (6.918589744, 11.34924242),
    "OBP": (0.318629583, 0.001720303),
    "SLG": (0.410228333, 0.003496439),
    "SO": (93.66840278, 60.7655303),
    "QS": (8.804166667, 4.971212121),
    "ERA": (4.198970833, -0.064516288),
    "WHIP": (1.274604167, -0.010770076),
    "K/BB": (2.736341667, 0.073508333),
    "SV_HLD": (14.13020833, 6.673484848),
}


def test_season_workbook_calculation_matches_legacy_parameters():
    if not SEASON_WORKBOOK.exists():
        pytest.skip(
            "Local leaguehistory_v2.xlsx is not checked in; "
            "run this regression test where the workbook is available"
        )

    cfg = yaml.safe_load((ROOT / "config.yml").read_text(encoding="utf-8"))
    cfg["league_params"]["workbook_path"] = str(
        SEASON_WORKBOOK.relative_to(ROOT)
    )
    loader = app._create_league_history_loader(ROOT, cfg)
    assert isinstance(loader, SeasonWorkbookLeagueHistLoader)
    calculated = loader.load()
    params = SgpParams()
    params.process_parameters_map(calculated)
    legacy = ExcelLeagueHistLoader(LEGACY_WORKBOOK).load()

    assert loader.season_weights_used == {
        2021: 1.0,
        2022: 1.0,
        2023: 2.0,
        2024: 3.0,
        2025: 4.0,
        2026: 5.0,
    }
    assert calculated.keys() == legacy.keys() == EXPECTED_PARAMETERS.keys()
    for category, (expected_replacement, expected_std) in EXPECTED_PARAMETERS.items():
        replacement = params.replacement_levels[category]
        std = params.cat_stds[category]
        legacy_replacement, legacy_std = legacy[category]
        assert replacement == pytest.approx(
            legacy_replacement, rel=1e-12, abs=1e-12
        )
        assert std == pytest.approx(legacy_std, rel=1e-12, abs=1e-12)
        assert replacement == pytest.approx(
            expected_replacement, rel=1e-10, abs=1e-8
        )
        assert std == pytest.approx(expected_std, rel=1e-10, abs=1e-8)
