from pathlib import Path

import pandas as pd
import pytest

from utils import inseason_export_sgp


def test_export_sgp_writes_expected_sheet_and_filename(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(inseason_export_sgp, "get_repo_root", lambda: str(tmp_path))
    monkeypatch.setattr(inseason_export_sgp, "publish_dataset", lambda *_args, **_kwargs: None)
    data = pd.DataFrame(
        {
            "Name": ["Player"],
            "PlayerId": ["1"],
            "PA": [600],
            "SGP_R": [1.2],
            "SGP_HR": [2.3],
            "SGP_RBI": [1.1],
            "SGP_SB": [0.4],
            "SGP_OBP": [1.0],
            "SGP_SLG": [0.8],
            "Total_SGP_wSB": [6.8],
            "Total_SGP": [6.8],
        }
    )

    filename = inseason_export_sgp.export_sgp(data, True, "atc", "hitting")

    output = tmp_path / "results" / filename
    assert filename == "SGP_Results_atc_hitting_sb_included.xlsx"
    exported = pd.read_excel(output, sheet_name="hitting")
    assert exported.loc[0, "Name"] == "Player"
    assert exported.loc[0, "Total_SGP"] == pytest.approx(6.8)


def test_export_sgp_rejects_missing_required_columns(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(inseason_export_sgp, "get_repo_root", lambda: str(tmp_path))

    with pytest.raises(ValueError, match="Missing From DataFrame"):
        inseason_export_sgp.export_sgp(
            pd.DataFrame({"Name": ["Player"], "PlayerId": ["1"]}),
            False,
            "atc",
            "hitting",
        )
