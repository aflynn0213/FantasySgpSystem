from datetime import date
from itertools import product
import subprocess
from unittest.mock import Mock

import pytest

from utils import seasonal_workflow
from utils.seasonal_workflow import plan_job


@pytest.fixture
def config():
    return {
        "downloads": {
            "stats_season": 2026,
            "projection_season": 2027,
            "season_start": "2027-03-29",
            "season_end": "2027-09-26",
            "projection_systems": {
                "hitting": {"atc": "atc", "oopsy": "oopsy"},
                "pitching": {"oopsy": "oopsy"},
            },
            "ros_systems": {
                "hitting": {"batx": "rthebatx"},
                "pitching": {"oopsy": "roopsydc"},
            },
        }
    }


def _calculation_pairs(commands):
    return {
        (command[command.index("-b") + 1], command[command.index("-p") + 1])
        for command in commands
        if "-b" in command
    }


def test_inseason_job_uses_previous_year_eoy_and_preseason_before_start(config):
    plan = plan_job("inseason", config, today=date(2027, 3, 28))

    assert plan.route.startswith("offseason")
    assert plan.weeks_completed is None
    assert plan.commands[0][-2:] == ("--stats-season", "2026")
    assert plan.commands[1][-2:] == ("--projection-season", "2027")
    assert plan.commands[2][1:] == (
        "main.py", "-b", "eoy_eoy", "-p", "eoy_eoy", "-wk", "26"
    )
    assert _calculation_pairs(plan.commands[3:]) == {
        (f"{hitter}_pre", f"{pitcher}_pre")
        for hitter, pitcher in product(("atc", "oopsy"), ("oopsy",))
    }


@pytest.mark.parametrize(
    "today,override,expected_weeks,expected_ros",
    [
        (date(2027, 3, 29), None, 1, 1),
        (date(2027, 4, 11), None, 1, 1),
        (date(2027, 4, 12), None, 2, 1),
        (date(2027, 9, 19), None, 24, 1),
        (date(2027, 9, 20), None, 25, 1),
        (date(2027, 9, 26), None, 25, 1),
        (date(2027, 4, 10), 25, 25, 1),
        (date(2027, 4, 10), 26, 26, 0),
    ],
)
def test_inseason_job_uses_td_and_ros_inside_season(
    config, today, override, expected_weeks, expected_ros
):
    plan = plan_job("inseason", config, today=today, weeks_completed=override)

    assert plan.route.startswith("in-season")
    assert plan.weeks_completed == expected_weeks
    assert plan.commands[0][-4:] == (
        "--stats-season", "2027", "--projection-season", "2027"
    )
    td_commands = [
        command for command in plan.commands
        if "-b" in command and command[command.index("-b") + 1].endswith("_td")
    ]
    ros_commands = [
        command for command in plan.commands
        if "-b" in command and command[command.index("-b") + 1].endswith("_ros")
    ]
    assert len(td_commands) == 2
    assert len(ros_commands) == expected_ros
    assert all(
        command[-2:] == ("-wk", str(plan.weeks_completed))
        for command in td_commands + ros_commands
    )


def test_inseason_job_returns_to_offseason_after_season(config):
    plan = plan_job("inseason", config, today=date(2027, 9, 27))

    assert plan.route.startswith("offseason")
    assert plan.commands[0][-2:] == ("--stats-season", "2027")
    assert plan.commands[1][-2:] == ("--projection-season", "2028")


def test_inseason_job_advances_to_next_season_after_current_year(config):
    plan = plan_job("inseason", config, today=date(2028, 4, 2))

    assert plan.route.startswith("in-season")
    assert plan.weeks_completed == 1
    assert plan.commands[0][-4:] == (
        "--stats-season", "2028", "--projection-season", "2028"
    )


def test_preseason_job_calculates_all_configured_projection_pairs(config):
    plan = plan_job("preseason", config)

    assert plan.route == "preseason"
    assert plan.commands[0][-2:] == ("--projection-season", "2027")
    assert _calculation_pairs(plan.commands[1:]) == {
        (f"{hitter}_pre", f"{pitcher}_pre")
        for hitter, pitcher in product(("atc", "oopsy"), ("oopsy",))
    }


@pytest.mark.parametrize(
    "start,end,match",
    [
        ("2028-03-29", "2028-09-26", "must be in downloads.projection_season"),
        ("2027-03-29", "2027-03-28", "must not be before"),
    ],
)
def test_invalid_season_window_rejected(config, start, end, match):
    config["downloads"]["season_start"] = start
    config["downloads"]["season_end"] = end

    with pytest.raises(ValueError, match=match):
        plan_job("inseason", config, today=date(2027, 3, 20))


@pytest.mark.parametrize("weeks", [0, 27])
def test_invalid_week_override_rejected_during_season(config, weeks):
    with pytest.raises(ValueError, match="WEEKS_COMPLETED"):
        plan_job("inseason", config, today=date(2027, 4, 10), weeks_completed=weeks)


def test_run_job_stops_after_first_failed_command(monkeypatch, config):
    monkeypatch.setattr(seasonal_workflow, "load_config", lambda _: config)
    run = Mock(side_effect=subprocess.CalledProcessError(1, ["failed"]))
    monkeypatch.setattr(seasonal_workflow.subprocess, "run", run)

    with pytest.raises(subprocess.CalledProcessError):
        seasonal_workflow.run_job(
            "inseason",
            today=date(2027, 4, 10),
        )

    run.assert_called_once()
    assert run.call_args.kwargs["check"] is True
