import argparse
import os
from pathlib import Path

from Sgp.loaders.ExcelProjectionLoader import ExcelProjectionLoader
from Sgp.loaders.ExcelLeagueHistLoader import ExcelLeagueHistLoader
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

def build_and_run(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg):
    """Run categories with the same config for all downstream consumers."""
    with use_config(cfg):
        return _build_and_run(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg)


def _build_and_run(hitter_proj, pitcher_proj, sb_included, ip_adj, weeks, repo_root, cfg):
    # Prepare loaders
    proj_loader = ExcelProjectionLoader(base_dir=repo_root, weeks=weeks)
    league_loader = ExcelLeagueHistLoader(workbook_path=os.path.join(repo_root, cfg["league_params"]["workbook_path"]),
                                          sheet_name=cfg["league_params"].get("parameters_sheet", "Parameters"))
    
    # Load projection data
    hit_data = proj_loader.load(hitter_proj, "hitting")
    pit_data = proj_loader.load(pitcher_proj, "pitching",ip_adj)
    
    params = SgpParams()

    # Load league parameters (Parameters sheet -> mapping -> repl/std dicts)
    league_loader.load()
    params.process_parameters_map(league_loader.data)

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
        file_name_hit = export_sgp(processor.hitters_df, sb_included, hitter_proj.split('_')[1], "hitting")
        file_name_pit = export_sgp(processor.pitchers_df, False, pitcher_proj.split('_')[1], "pitching")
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
        file_name_hit = export_points(processor.hitters_df, sb_included, hitter_proj.split("_")[1], "hitting")
        file_name_pit = export_points(processor.pitchers_df, False, pitcher_proj.split("_")[1], "pitching")
        file_name_combined = export_points(processor.combined_df, sb_included, processor.suffix, "combined")

        print(f"[FINISHED] Exported Points Hitter Results to {file_name_hit}")
        print(f"[FINISHED] Exported Points Pitcher Results to {file_name_pit}")
        print(f"[FINISHED] Exported Points Combined Results to {file_name_combined}")


def main(argv=None):
    """Run the CLI with application-relative paths and explicit builder config."""
    parser = argparse.ArgumentParser(description="SGP / Points Processing Engine for Fantasy Baseball Projections")
    parser.add_argument("-b", "--hitter_proj", type=str, required=True, help="e.g., atc_pre")
    parser.add_argument("-p", "--pitcher_proj", type=str, required=True, help="e.g., atc_pre")
    parser.add_argument("-a", "--ip_adj", type=str, default=None, help="(Optional) Projection system to use for IP adjustment for pitchers")
    parser.add_argument("-sb", "--sb_included", action="store_true", default=False, help="Include SB in totals")
    parser.add_argument("-wk", "--weeks_completed", type=int, default=None, help="Number of weeks completed in season (optional)")
    parser.add_argument(
        "-m", "--mode",
        type=str,
        default="categories",
        choices=["categories", "points"],
        help="Scoring mode: 'categories' (default, SGP) or 'points' (weighted-sum points league)",
    )

    args = parser.parse_args(argv)
    print(f"Running with hitter_proj={args.hitter_proj}, pitcher_proj={args.pitcher_proj}, sb_included={args.sb_included}, ip_adj={args.ip_adj}, weeks_completed={args.weeks_completed}, mode={args.mode}")
    
    repo_root = Path(__file__).resolve().parent
    cfg = load_config(repo_root / "config.yml")

    # if user did not pass weeks, derive from proj suffix (pre => 26)
    weeks = args.weeks_completed
    if weeks is None:
        #default to _pre or full season projections
        weeks = cfg["defaults"].get("weeks_in_season", 26)

    # Legacy readers and exporters still use paths relative to the application.
    # Scope that working directory to execution, including when a builder fails.
    previous_directory = Path.cwd()
    try:
        os.chdir(repo_root)
        if args.mode == "points":
            build_and_run_points(args.hitter_proj, args.pitcher_proj, args.sb_included, args.ip_adj, weeks, repo_root, cfg)
        else:
            build_and_run(args.hitter_proj, args.pitcher_proj, args.sb_included, args.ip_adj, weeks, repo_root, cfg)
    finally:
        os.chdir(previous_directory)


if __name__ == "__main__":
    main()
