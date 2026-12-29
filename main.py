import argparse
import os
from pathlib import Path

from openpyxl import load_workbook

from Sgp.loaders.ExcelProjectionLoader import ExcelProjectionLoader
from Sgp.loaders.ExcelLeagueHistLoader import ExcelLeagueHistLoader
from Sgp.loaders.SeasonWorkbookLeagueHistLoader import SeasonWorkbookLeagueHistLoader
from Sgp.params.SgpParams import SgpParams
from Sgp.processor.TeamProcessor import TeamProcessor
from Sgp.processor.SgpProcessor import SgpProcessor
from Sgp.calc.SgpCalculator import SgpCalculator
from Sgp.SgpHitters import SgpHitters
from Sgp.SgpPitchers import SgpPitchers
from Points.PointsHitters import PointsHitters
from Points.PointsPitchers import PointsPitchers
from Points.PointsProcessor import PointsProcessor
from utils.inseason_export_sgp import export_sgp, export_points
from utils.common_utils import load_config, use_config
from processing.orchestrator import run_processing
from processing.run_config import RunConfig


def _projection_period(projection):
    return "eoy" if projection == "eoy" else projection.rsplit("_", 1)[1]



def _league_history_category_divisors(cfg, overrides=None):
    defaults = cfg.get("defaults", {})
    num_bats = defaults.get("num_bats", 1)
    num_starters = defaults.get("num_starters", 0)
    num_relievers = defaults.get("num_relievers", 0)
    pitcher_count = num_starters + num_relievers

    categories = cfg.get("categories", {})
    hitter_counting = categories.get("hitters", {}).get("counting", [])
    pitcher_counting = categories.get("pitchers", {}).get("counting", [])
    divisors = {category: num_bats for category in hitter_counting}
    for category in pitcher_counting:
        normalized = str(category).strip().upper()
        if normalized == "QS":
            divisors[category] = num_starters
        elif normalized in {"SV_HLD", "SVHD", "SV/HLD"}:
            divisors[category] = num_relievers
        else:
            divisors[category] = pitcher_count

    divisors.update(overrides or {})
    return divisors


def _create_league_history_loader(repo_root, cfg):
    league_params = cfg.get("league_params", {})
    workbook_path = os.path.join(repo_root, league_params["workbook_path"])
    source = league_params.get("source", "parameters")
    parameters_sheet = league_params.get("parameters_sheet", "Parameters")

    if source == "auto":
        workbook = load_workbook(workbook_path, data_only=True, read_only=True)
        try:
            has_parameters = parameters_sheet in workbook.sheetnames
            has_season_sheets = any(
                sheet.title.isdigit() for sheet in workbook.worksheets
            )
        finally:
            workbook.close()
        if has_parameters and has_season_sheets:
            raise ValueError(
                "Workbook contains both a parameters sheet and season sheets; "
                "set league_params.source explicitly"
            )
        if has_parameters:
            source = "parameters"
        elif has_season_sheets:
            source = "season_sheets"
        else:
            raise ValueError(
                f"Workbook {workbook_path} has neither a parameters sheet "
                "nor sheets named by season year"
            )

    if source == "parameters":
        return ExcelLeagueHistLoader(
            workbook_path=workbook_path,
            sheet_name=parameters_sheet,
        )
    if source == "season_sheets":
        return SeasonWorkbookLeagueHistLoader(
            workbook_path=workbook_path,
            season_weights=league_params.get("season_weights"),
            lower_is_better=league_params.get("lower_is_better", ("ERA", "WHIP")),
            category_divisors=_league_history_category_divisors(
                cfg, league_params.get("category_divisors")
            ),
            expected_team_count=cfg.get("defaults", {}).get("num_teams"),
            expected_categories={
                category for role in ("hitters", "pitchers") 
                for category in (
                    cfg["categories"][role]["counting"] + 
                    [cat for cat,_ in cfg["categories"][role]["rate"]]
                )
            }
        )
    raise ValueError(
        "league_params.source must be 'auto', 'parameters', or 'season_sheets'"
    )


def build_and_run(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg):
    """Run categories with the same config for all downstream consumers."""
    with use_config(cfg):
        return _build_and_run(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg)


def _build_and_run(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg):
    # Prepare loaders
    proj_loader = ExcelProjectionLoader(base_dir=repo_root, weeks=weeks)
    league_loader = _create_league_history_loader(repo_root, cfg)
    
    # Load projection data
    hit_data = proj_loader.load(hitter_proj, "hitting")
    pit_data = proj_loader.load(pitcher_proj, "pitching",ip_adj)
    
    params = SgpParams()

    # Load legacy parameters or calculate them from season sheets.
    league_loader.load()
    params.process_parameters_map(league_loader.data)
    print(f"[LEAGUE PARAMETERS] Loader: {type(league_loader).__name__}")
    season_weights = getattr(league_loader, "season_weights_used", None)
    if isinstance(season_weights, dict):
        print(
            f"[LEAGUE PARAMETERS] Season weights: "
            f"{season_weights}"
        )
    for category, replacement in params.replacement_levels.items():
        std = params.cat_stds[category]
        print(
            f"[LEAGUE PARAMETERS] {category}: "
            f"replacement={replacement:.10f}, sgp_std={std:.10f}"
        )

    # Build team processors and calculators (pass replacement/stds to calculators)
    team_processor_hit = TeamProcessor(hit_data, params)
    team_processor_pit = TeamProcessor(pit_data, params)

    hit_calc = SgpCalculator(data=hit_data,
                             params=params,
                             teamProcessor=team_processor_hit,
                             role="hitting")

    pit_calc = SgpCalculator(data=pit_data,
                             params=params,
                             teamProcessor=team_processor_pit,
                             role="pitching")

    # Sgp Objects
    hitters = SgpHitters(data=hit_data,
                         params=params,
                         sgp_calculator=hit_calc,
                         sb_included=sb_included)

    pitchers = SgpPitchers(data=pit_data,
                           params=params,
                           sgp_calculator=pit_calc,
                           ip_adj=ip_adj)

    processor = SgpProcessor(hitters, pitchers, ip_adj=ip_adj)
    file_name = processor.export_sgp(sb_included)
    print(f"[FINISHED] Exported SGP Results to {file_name}")

    if cfg.get("export", {}).get("separate_files", False):
        file_name_hit = export_sgp(
            processor.hitters_df, sb_included, _projection_period(hitter_proj), "hitting"
        )
        file_name_pit = export_sgp(
            processor.pitchers_df, False, _projection_period(pitcher_proj), "pitching"
        )
        file_name_combined = export_sgp(processor.combined_df, sb_included, processor.suffix, "combined")

        print(f"[FINISHED] Exported SGP Hitter Results to {file_name_hit}")
        print(f"[FINISHED] Exported SGP Pitcher Results to {file_name_pit}")
        print(f"[FINISHED] Exported SGP Combined Results to {file_name_combined}")


def build_and_run_points(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg):
    """Run points with the same config for all downstream consumers."""
    with use_config(cfg):
        return _build_and_run_points(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg)


def _build_and_run_points(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg):
    """Points-league parallel of build_and_run.  No league-history Excel needed."""
    proj_loader = ExcelProjectionLoader(base_dir=repo_root, weeks=weeks)

    hit_data = proj_loader.load(hitter_proj, "hitting")
    pit_data = proj_loader.load(pitcher_proj, "pitching", ip_adj)

    hitters = PointsHitters(data=hit_data, sb_included=sb_included)
    pitchers = PointsPitchers(data=pit_data, ip_adj=ip_adj)

    processor = PointsProcessor(hitters, pitchers, ip_adj=ip_adj)
    file_name = processor.export_points(sb_included)
    print(f"[FINISHED] Exported Points Results to {file_name}")

    if cfg.get("export", {}).get("separate_files", False):
        file_name_hit = export_points(
            processor.hitters_df, sb_included, _projection_period(hitter_proj), "hitting"
        )
        file_name_pit = export_points(
            processor.pitchers_df, False, _projection_period(pitcher_proj), "pitching"
        )
        file_name_combined = export_points(processor.combined_df, sb_included, processor.suffix, "combined")

        print(f"[FINISHED] Exported Points Hitter Results to {file_name_hit}")
        print(f"[FINISHED] Exported Points Pitcher Results to {file_name_pit}")
        print(f"[FINISHED] Exported Points Combined Results to {file_name_combined}")


def build_parser():
    parser = argparse.ArgumentParser(
        description="SGP / Points Processing Engine for Fantasy Baseball Projections"
    )
    parser.add_argument("--run-config-json", help="Validated JSON configuration for one run.")
    parser.add_argument("--period", choices=["pre", "td", "ros", "eoy"])
    parser.add_argument("--hitter-system")
    parser.add_argument("--pitcher-system")
    parser.add_argument("--refresh-projections", action="store_true")
    parser.add_argument("-b", "--hitter_proj", type=str, help="Legacy projection, e.g. atc_pre")
    parser.add_argument("-p", "--pitcher_proj", type=str, help="Legacy projection, e.g. atc_pre")
    parser.add_argument(
        "-a",
        "--ip_adj",
        type=str,
        default=None,
        help="Optional projection system for pitcher IP adjustment",
    )
    parser.add_argument(
        "-sb", "--sb_included", action="store_true", default=False,
        help="Include SB in totals",
    )
    parser.add_argument(
        "-wk", "--weeks_completed", type=int, default=None,
        help="Number of weeks completed in season",
    )
    parser.add_argument(
        "-m", "--mode",
        type=str,
        default="categories",
        choices=["categories", "points"],
        help="Scoring mode: 'categories' (default, SGP) or 'points' (weighted-sum points league)",
    )
    return parser


def run_config_from_args(args):
    if args.run_config_json:
        return RunConfig.from_json(args.run_config_json)
    if args.period or args.hitter_system or args.pitcher_system:
        config = RunConfig(
            period=args.period,
            hitter_system=args.hitter_system,
            pitcher_system=args.pitcher_system,
            mode=args.mode,
            include_stolen_bases=args.sb_included,
            ip_adjustment=args.ip_adj,
            weeks_completed=args.weeks_completed,
            refresh_projections=args.refresh_projections,
        )
        config.validate()
        return config
    return RunConfig.from_legacy_args(
        args.hitter_proj,
        args.pitcher_proj,
        mode=args.mode,
        include_stolen_bases=args.sb_included,
        ip_adjustment=args.ip_adj,
        weeks_completed=args.weeks_completed,
        refresh_projections=args.refresh_projections,
    )


def main(argv=None):
    """Run a validated configuration through the shared processing workflow."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        run_config = run_config_from_args(args)
    except ValueError as exc:
        parser.error(str(exc))

    repo_root = Path(__file__).resolve().parent
    previous_directory = Path.cwd()

    def calculate(config, cfg, root):
        weeks = config.weeks_completed
        if weeks is None:
            weeks = cfg.get("defaults", {}).get("weeks_in_season", 26)
        if config.mode == "points":
            return build_and_run_points(
                config.hitter_projection,
                config.pitcher_projection,
                config.include_stolen_bases,
                config.ip_adjustment,
                weeks,
                root,
                cfg,
            )
        return build_and_run(
            config.hitter_projection,
            config.pitcher_projection,
            config.include_stolen_bases,
            config.ip_adjustment,
            weeks,
            root,
            cfg,
        )

    try:
        os.chdir(repo_root)
        return run_processing(
            run_config,
            repo_root,
            calculate,
            config_loader=load_config,
        )
    finally:
        os.chdir(previous_directory)


if __name__ == "__main__":
    main()
