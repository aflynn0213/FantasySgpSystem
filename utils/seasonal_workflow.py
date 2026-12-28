"""Plan and run preseason or season-aware in-season fantasy workflows."""

from dataclasses import dataclass
from datetime import date, datetime
from itertools import product
from pathlib import Path
import os
import subprocess
import sys

from utils.common_utils import load_config


ROOT = Path(__file__).resolve().parents[1]
_SEASON_LENGTH_WEEKS = 26


@dataclass(frozen=True)
class JobPlan:
    route: str
    commands: tuple[tuple[str, ...], ...]
    weeks_completed: int | None = None


def _config_date(value, setting):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                f"downloads.{setting} must be an ISO date (YYYY-MM-DD)"
            ) from exc
    raise ValueError(f"downloads.{setting} must be an ISO date (YYYY-MM-DD)")


def _season_settings(config):
    downloads = config.get("downloads", {})
    start = _config_date(downloads.get("season_start"), "season_start")
    end = _config_date(downloads.get("season_end"), "season_end")
    stats_season = downloads.get("stats_season")
    projection_season = downloads.get("projection_season")

    if (
        not isinstance(projection_season, int)
        or isinstance(projection_season, bool)
        or not 1871 <= projection_season <= 9999
    ):
        raise ValueError("downloads.projection_season must be a valid year")
    if end < start:
        raise ValueError("downloads.season_end must not be before season_start")
    if start.year != end.year or start.year != projection_season:
        raise ValueError(
            "season_start and season_end must be in downloads.projection_season"
        )
    if (
        not isinstance(stats_season, int)
        or isinstance(stats_season, bool)
        or stats_season not in (projection_season - 1, projection_season)
    ):
        raise ValueError(
            "downloads.stats_season must be the year before projection_season"
        )
    return downloads, start, end


def _season_route(today, configured_start, configured_end):
    season_start = date(
        today.year, configured_start.month, configured_start.day
    )
    season_end = date(today.year, configured_end.month, configured_end.day)
    if season_start <= today <= season_end:
        return True, today.year, today.year, season_start

    upcoming_season = today.year if today < season_start else today.year + 1
    return False, upcoming_season - 1, upcoming_season, season_start


def _system_names(downloads, setting, role):
    systems = downloads.get(setting, {})
    configured = systems.get(role) if isinstance(systems, dict) else None
    if not isinstance(configured, dict) or not configured:
        raise ValueError(f"downloads.{setting}.{role} must define at least one system")
    names = list(configured)
    if any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError(f"downloads.{setting}.{role} contains an invalid system name")
    return names


def _calculation_commands(downloads, setting, period, weeks):
    hitters = _system_names(downloads, setting, "hitting")
    pitchers = _system_names(downloads, setting, "pitching")
    commands = []
    for hitter, pitcher in product(hitters, pitchers):
        command = [
            sys.executable,
            "main.py",
            "-b",
            f"{hitter}_{period}",
            "-p",
            f"{pitcher}_{period}",
        ]
        if weeks is not None:
            command.extend(["-wk", str(weeks)])
        commands.append(tuple(command))
    return commands


def _download_command(mode, **seasons):
    command = [
        sys.executable,
        "update_scripts/get_projections_stats.py",
        "--mode",
        mode,
    ]
    for argument, year in seasons.items():
        command.extend([f"--{argument.replace('_', '-')}", str(year)])
    return tuple(command)


def _weeks_for(today, season_start, override):
    if override is not None:
        if isinstance(override, bool) or not 1 <= override <= _SEASON_LENGTH_WEEKS:
            raise ValueError("WEEKS_COMPLETED must be an integer from 1 through 26")
        return override
    elapsed_days = (today - season_start).days
    return min(_SEASON_LENGTH_WEEKS, max(1, elapsed_days // 7))


def plan_job(job, config, today=None, weeks_completed=None):
    if job not in {"preseason", "inseason"}:
        raise ValueError("job must be 'preseason' or 'inseason'")

    downloads, configured_start, configured_end = _season_settings(config)
    today = today or date.today()
    active, stats_season, projection_season, season_start = _season_route(
        today, configured_start, configured_end
    )

    if job == "preseason":
        commands = [
            _download_command(
                "preseason", projection_season=projection_season
            ),
            *_calculation_commands(
                downloads, "projection_systems", "pre", None
            ),
        ]
        return JobPlan("preseason", tuple(commands))

    if not active:
        commands = [
            _download_command("eoy", stats_season=stats_season),
            _download_command("preseason", projection_season=projection_season),
            (
                sys.executable,
                "main.py",
                "-b",
                "eoy_eoy",
                "-p",
                "eoy_eoy",
                "-wk",
                str(_SEASON_LENGTH_WEEKS),
            ),
            *_calculation_commands(
                downloads, "projection_systems", "pre", None
            ),
        ]
        route = "offseason (previous-season EOY and upcoming preseason)"
        return JobPlan(route, tuple(commands))

    weeks = _weeks_for(today, season_start, weeks_completed)
    commands = [
        _download_command(
            "inseason",
            stats_season=projection_season,
            projection_season=projection_season,
        ),
        *_calculation_commands(downloads, "projection_systems", "td", weeks),
        *(_calculation_commands(downloads, "ros_systems", "ros", weeks)
          if weeks < _SEASON_LENGTH_WEEKS else []),
    ]
    return JobPlan("in-season (to-date and rest-of-season)", tuple(commands), weeks)


def run_job(job, config_path=None, today=None, weeks_completed=None, dry_run=False):
    config = load_config(config_path or ROOT / "config.yml")
    plan = plan_job(job, config, today=today, weeks_completed=weeks_completed)
    print(f"Workflow: {plan.route}")
    for command in plan.commands:
        print("Running:", " ".join(command))
        if not dry_run:
            subprocess.run(command, cwd=ROOT, check=True)
    return plan


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=("preseason", "inseason"))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--today", type=date.fromisoformat, help=argparse.SUPPRESS)
    parser.add_argument("--weeks-completed", type=int)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    weeks = args.weeks_completed
    if weeks is None and "WEEKS_COMPLETED" in os.environ:
        try:
            weeks = int(os.environ["WEEKS_COMPLETED"])
        except ValueError:
            parser.error("WEEKS_COMPLETED must be an integer from 1 through 26")
    try:
        run_job(
            args.job,
            config_path=args.config,
            today=args.today,
            weeks_completed=weeks,
            dry_run=args.dry_run,
        )
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
