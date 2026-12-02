import pandas as pd
import pytest
from openpyxl import load_workbook

from Points.PointsProcessor import PointsProcessor
from utils.processor_exporter import ProcessorExporter
from utils.roster_allocation import (
    RosterAllocator,
    calculate_pitcher_replacement_level,
    merge_auction_eligibility,
)
import utils.processor_exporter as exporter_module
import utils.roster_allocation as roster_module


@pytest.mark.parametrize("score_column", ["Total_SGP", "Total_PTS"])
def test_shared_replacement_levels_use_configured_score_column(score_column, capsys):
    allocator = RosterAllocator(
        sufficient_pos_counts={"UTIL": 0},
        position_mapping={},
        ind_slot_limits={"1B": 1},
        comp_slot_limits={},
        position_priority=["1B"],
    )
    players = pd.DataFrame(
        {
            "Name": ["Top", "Replacement", "Next"],
            "PlayerId": ["top", "replacement", "next"],
            "ELIG": ["1B", "1B", "1B"],
            score_column: [10.0, 8.0, 7.0],
        }
    )

    ranked, rostered = allocator.calculate_replacement_level(players, score_column)

    assert rostered["PlayerId"].tolist() == ["top"]
    assert ranked["RL"].tolist() == [9.0, 9.0, 9.0]
    assert ranked["VAR"].tolist() == [1.0, -1.0, -2.0]
    score_label = score_column.replace("Total_", "")
    output = capsys.readouterr().out
    assert f"Worst rostered 1B: Top ({score_label}: 10.0)" in output
    assert f"Best non-rostered 1B: Replacement ({score_label}: 8.0)" in output
    assert "DH RL penalized to: 9.0" in output


def test_roster_allocator_prefers_open_individual_slot_over_flex():
    allocator = RosterAllocator(
        sufficient_pos_counts={"UTIL": 1},
        position_mapping={"1B": "CI", "2B": "MI"},
        ind_slot_limits={"1B": 1, "2B": 1},
        comp_slot_limits={"CI": 1, "MI": 1},
        position_priority=["1B", "2B"],
    )
    players = pd.DataFrame(
        {
            "Name": ["Two B", "Utility candidate"],
            "PlayerId": ["two-b", "multi"],
            "ELIG": ["2B", "1B/2B"],
            "Total_SGP": [10.0, 9.0],
        }
    )

    rostered = allocator.allocate(players, "Total_SGP")

    assignments = dict(zip(rostered["PlayerId"], rostered["ASSIGNED_POS"]))
    assert assignments == {"two-b": "2B", "multi": "1B"}


def test_roster_allocator_uses_first_available_flex_by_priority():
    allocator = RosterAllocator(
        sufficient_pos_counts={"UTIL": 0},
        position_mapping={"1B": "CI", "2B": "MI"},
        ind_slot_limits={"1B": 1, "2B": 1},
        comp_slot_limits={"CI": 1, "MI": 1},
        position_priority=["2B", "1B"],
    )
    players = pd.DataFrame(
        {
            "Name": ["First B", "Second B", "Multi"],
            "PlayerId": ["first-b", "second-b", "multi"],
            "ELIG": ["1B", "2B", "1B/2B"],
            "Total_SGP": [12.0, 11.0, 10.0],
        }
    )

    rostered = allocator.allocate(players, "Total_SGP")

    multi_row = rostered.loc[rostered["PlayerId"] == "multi"].iloc[0]
    assert multi_row["ASSIGNED_POS"] == "2B(MI flex)"


def test_roster_allocator_falls_back_to_util_after_flex_slots_exhaust():
    allocator = RosterAllocator(
        sufficient_pos_counts={"UTIL": 1},
        position_mapping={"1B": "CI", "2B": "MI"},
        ind_slot_limits={"1B": 1, "2B": 1},
        comp_slot_limits={"CI": 0, "MI": 0},
        position_priority=["1B", "2B"],
    )
    players = pd.DataFrame(
        {
            "Name": ["First", "Second", "Utility"],
            "PlayerId": ["first", "second", "utility"],
            "ELIG": ["1B", "2B", "1B/2B"],
            "Total_SGP": [12.0, 11.0, 10.0],
        }
    )

    rostered = allocator.allocate(players, "Total_SGP")

    utility_row = rostered.loc[rostered["PlayerId"] == "utility"].iloc[0]
    assert utility_row["ASSIGNED_POS"] == "UTIL"


def test_roster_allocator_skips_dh_only_and_uses_other_eligibility():
    allocator = RosterAllocator(
        sufficient_pos_counts={"UTIL": 1},
        position_mapping={"1B": "CI", "DH": "UTIL"},
        ind_slot_limits={"1B": 1, "DH": 0},
        comp_slot_limits={"CI": 0},
        position_priority=["1B", "DH"],
    )
    players = pd.DataFrame(
        {
            "Name": ["DH only", "1B/DH", "1B filler"],
            "PlayerId": ["dh", "multi", "filler"],
            "ELIG": ["DH", "1B/DH", "1B"],
            "Total_SGP": [12.0, 11.0, 10.0],
        }
    )

    rostered = allocator.allocate(players, "Total_SGP")

    assignments = dict(zip(rostered["PlayerId"], rostered["ASSIGNED_POS"]))
    assert assignments["dh"] == "UTIL"
    assert assignments["multi"] == "1B"
    assert "filler" not in assignments


def test_auction_eligibility_join_excludes_projection_only_players():
    players = pd.DataFrame({"PlayerId": ["listed", "projection-only"]})
    auction = pd.DataFrame({"PlayerId": ["listed"], "POS": ["1B/OF"]})

    result = merge_auction_eligibility(players, auction)

    assert result.to_dict("records") == [
        {"PlayerId": "listed", "ELIG": "1B/OF"}
    ]


def test_auction_eligibility_join_fails_when_no_player_ids_match():
    players = pd.DataFrame({"PlayerId": ["projection-only"]})
    auction = pd.DataFrame({"PlayerId": ["auction-only"], "POS": ["1B/OF"]})

    with pytest.raises(ValueError, match="No PlayerId values matched"):
        merge_auction_eligibility(players, auction)


def test_points_processor_uses_shared_auction_eligibility_policy():
    class SnapshotExporter:
        def export_player_snapshot(self, dataframe, *_args):
            self.snapshot = dataframe.copy()

    processor = PointsProcessor.__new__(PointsProcessor)
    processor.weeks = 26
    processor.exporter = SnapshotExporter()
    processor.compute_replacement_level = lambda dataframe: dataframe
    points = pd.DataFrame(
        {"PTS_HR": [2.0, 1.0]},
        index=pd.MultiIndex.from_tuples(
            [("Listed", "1"), ("Projection only", "2")],
            names=["Name", "PlayerId"],
        ),
    )
    auction = pd.DataFrame({"PlayerId": ["1"], "POS": ["1B/OF"]})

    result = processor.prepare_data(points, "Hitter", auc_calc=auction)

    assert result[["PlayerId", "ELIG"]].to_dict("records") == [
        {"PlayerId": "1", "ELIG": "1B/OF"}
    ]


def test_pitcher_replacement_levels_use_configured_score_column(monkeypatch):
    monkeypatch.setattr(roster_module, "get_pitcher_counts", lambda: (1, 1, 1))
    pitchers = pd.DataFrame(
        {
            "Starter": [1, 1, 0, 0],
            "Total_SGP": [10.0, 8.0, 5.0, 3.0],
            "Total_PTS": [100.0, 80.0, 50.0, 30.0],
        }
    )

    result = calculate_pitcher_replacement_level(pitchers, "Total_PTS")

    assert result["RL"].tolist() == [80.0, 80.0, 30.0, 30.0]
    assert result["VAR"].tolist() == [20.0, 0.0, 20.0, 0.0]


def test_processor_exporter_writes_formats_and_publishes_workbook(
    tmp_path, monkeypatch
):
    published = []
    monkeypatch.setattr(exporter_module, "get_repo_root", lambda: str(tmp_path))
    monkeypatch.setattr(
        exporter_module,
        "publish_dataset",
        lambda *args: published.append(args),
    )
    exporter = ProcessorExporter()
    hitters = pd.DataFrame({"Name": ["Hitter"], "PlayerId": ["h1"]})
    pitchers = pd.DataFrame({"Name": ["Pitcher"], "PlayerId": ["p1"]})
    combined = pd.DataFrame(
        {
            "Name": ["Hitter", "Pitcher"],
            "PlayerId": ["h1", "p1"],
            "Total": [1.0, 2.0],
        }
    )

    filename = exporter.export_results(
        "results.xlsx",
        [
            ("Hitters", hitters, ["Name", "PlayerId"], "Hitters"),
            ("Pitchers", pitchers, ["Name", "PlayerId"], "Pitchers"),
        ],
        "Pitchers",
        combined,
        "results/results.xlsx",
    )

    output = tmp_path / "results" / filename
    workbook = load_workbook(output)
    pitcher_row = workbook["Combined"][3]
    assert workbook.sheetnames == ["Hitters", "Pitchers", "Combined"]
    assert all(cell.font.bold and cell.font.underline == "single" for cell in pitcher_row)
    assert published == [(str(output), "results/results.xlsx")]
