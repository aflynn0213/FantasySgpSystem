import pandas as pd

from Sgp.processor.SgpProcessor import SgpProcessor
import utils.common_utils as common_utils
import utils.processor_exporter as exporter_module
import utils.roster_allocation as roster_module
from utils.processor_exporter import ProcessorExporter


def test_hitter_sgp_totals_and_export_use_configured_categories(tmp_path, monkeypatch):
    config = {
        "categories": {
            "hitters": {
                "counting": ["HR", "SB"],
                "rate": [["OPS", "PA"]],
            },
            "pitchers": {
                "counting": ["SV_HLD"],
                "rate": [["FIP", "IP"]],
            },
        }
    }
    monkeypatch.setattr(common_utils, "load_config", lambda: config)
    monkeypatch.setattr(exporter_module, "get_repo_root", lambda: str(tmp_path))
    monkeypatch.setattr(exporter_module, "publish_dataset", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(roster_module, "get_pitcher_counts", lambda: (0, 0, 0))

    processor = SgpProcessor.__new__(SgpProcessor)
    processor.weeks = 13
    processor.exporter = ProcessorExporter()
    hitter_input = pd.DataFrame(
        {
            "ADP": [250.0],
            "SGP_OPS": [3.0],
            "SGP_SB": [2.0],
            "SGP_HR": [1.0],
        },
        index=pd.MultiIndex.from_tuples(
            [("Hitter", "1")], names=["Name", "PlayerId"]
        ),
    )

    hitters = processor.prepare_data(hitter_input, "Hitter", sb_included=False)
    assert hitters.loc[0, "Total_SGP"] == 4.0
    assert hitters.loc[0, "Total_SGP_wSB"] == 6.0
    hitters_with_sb = processor.prepare_data(
        hitter_input, "Hitter", sb_included=True
    )
    assert hitters_with_sb.loc[0, "Total_SGP"] == 6.0

    processor.hitters_df = hitters.assign(PA=600, RL=0.0, VAR=4.0)
    pitcher_input = pd.DataFrame(
        {"SGP_FIP": [2.0, 4.0], "SGP_SV_HLD": [1.0, 3.0], "GS": [10, 0]},
        index=pd.MultiIndex.from_tuples(
            [("Starter", "2"), ("Reliever", "3")], names=["Name", "PlayerId"]
        ),
    )
    pitchers = processor.prepare_data(pitcher_input, "Pitcher")
    assert pitchers.set_index("Name").loc["Starter", "Total_SGP"] == 3.0
    assert pitchers.set_index("Name").loc["Reliever", "Total_SGP"] == 7.0
    processor.pitchers_df = pitchers.assign(IP=100)
    processor.combined_df = pd.DataFrame(
        {"Name": ["Hitter"], "PlayerId": ["1"], "Total_SGP": [4.0]}
    )
    processor.suffix = "test"

    filename = processor.export_sgp(sb=False)
    exported = pd.read_excel(tmp_path / "results" / filename, sheet_name="Hitters")

    assert ["SGP_HR", "SGP_SB", "SGP_OPS"] == [
        column for column in exported.columns if column.startswith("SGP_")
    ]
    exported_pitchers = pd.read_excel(
        tmp_path / "results" / filename, sheet_name="Pitchers"
    )
    assert ["SGP_SV_HLD", "SGP_FIP"] == [
        column for column in exported_pitchers.columns if column.startswith("SGP_")
    ]
