"""Orchestrate points scoring, rankings, and league-specific dollar values.

Roster allocation, replacement levels, and workbook side effects are delegated
to shared processor components.
"""
import pandas as pd
import numpy as np

from utils.common_utils import get_auction_dollars_spread, get_pitcher_counts
from utils.processor_exporter import ProcessorExporter
from utils.roster_allocation import (
    RosterAllocator,
    calculate_pitcher_replacement_level,
    merge_auction_eligibility,
)


class PointsProcessor:
    """Orchestrates end-to-end points-league ranking.

    Args:
        points_hitters:  Initialized PointsHitters instance.
        points_pitchers: Initialized PointsPitchers instance.
        ip_adj:          Optional IP-adjustment system name; appended to the output filename.
    """

    def __init__(self, points_hitters, points_pitchers, ip_adj=None) -> None:
        print("Initializing PointsProcessor...")
        self.weeks = points_hitters.weeks
        temp_hitters = points_hitters.points_df.copy()
        temp_pitchers = points_pitchers.points_df.copy()
        temp_auc_hit = points_hitters.auc_calc.copy()
        ip_adj_part = f"_ip{ip_adj}" if ip_adj else ""
        self.suffix = f"{points_hitters.proj}_{points_pitchers.proj}{ip_adj_part}"

        self.roster_allocator = RosterAllocator.from_config()
        self.exporter = ProcessorExporter()

        print("Preparing hitter points data...")
        self.hitters_df = self.prepare_data(
            temp_hitters, "Hitter", points_hitters.sb_included, temp_auc_hit
        )
        print("Preparing pitcher points data...")
        self.pitchers_df = self.prepare_data(temp_pitchers, "Pitcher")

        self.hitters_df.sort_values(by="VAR", ascending=False, inplace=True)
        self.pitchers_df.sort_values(by="VAR", ascending=False, inplace=True)

        self.hitters_df, self.pitchers_df = self.prepare_dollar_values(self.hitters_df, self.pitchers_df)

        cols_in_combined_df = ["Name", "PlayerId", "Total_PTS", "RL", "VAR", "$"]
        sorter = "$"
        if self.weeks < 26:
            cols_in_combined_df = cols_in_combined_df[:3] + cols_in_combined_df[4:]
            sorter = "Total_PTS"
        
        print("Combining data for final points rankings...")
        self.combined_df = (
            pd.concat(
                [
                    self.hitters_df[cols_in_combined_df],
                    self.pitchers_df[cols_in_combined_df],
                ]
            )
            .groupby(["Name", "PlayerId"], as_index=False)
            .sum()
            .sort_values(by=sorter, ascending=False)
        )

        # ADP must be merged back after groupby (summing it would be meaningless)
        adp_source = pd.concat([
            self.hitters_df[["Name", "PlayerId", "ADP"]] if "ADP" in self.hitters_df.columns else pd.DataFrame(columns=["Name", "PlayerId", "ADP"]),
            self.pitchers_df[["Name", "PlayerId", "ADP"]] if "ADP" in self.pitchers_df.columns else pd.DataFrame(columns=["Name", "PlayerId", "ADP"]),
        ]).drop_duplicates("PlayerId")
        if not adp_source.empty and "ADP" in adp_source.columns:
            self.combined_df = self.combined_df.merge(adp_source[["PlayerId", "ADP"]], on="PlayerId", how="left")

        print("Points data prepared!")

    def prepare_dollar_values(self, hitters, pitchers):
        hitter_rostered_sum = hitters[hitters["VAR"] > 0]["VAR"].sum()
        pitcher_rostered_sum = pitchers[pitchers["VAR"] > 0]["VAR"].sum()
        print(hitter_rostered_sum, pitcher_rostered_sum)
        total_rostered_sum = hitter_rostered_sum + pitcher_rostered_sum

        teams, starters, relievers = get_pitcher_counts()
        dollars, split = get_auction_dollars_spread()
        split /= 100

        league_dollars = teams * dollars
        print("League dollars:", league_dollars)
        hitter_subset = league_dollars * split
        pitcher_subset = league_dollars - hitter_subset
        hitter_dollar_by_points = float(hitter_subset) / hitter_rostered_sum
        pitcher_dollar_by_points = float(pitcher_subset) / pitcher_rostered_sum
        print("hitter_dollar_by_points:", hitter_dollar_by_points)
        print("pitcher_dollar_by_points:", pitcher_dollar_by_points)

        hitters["$"] = hitters["VAR"] * hitter_dollar_by_points
        pitchers["$"] = pitchers["VAR"] * pitcher_dollar_by_points
        
        return hitters,pitchers

    # ------------------------------------------------------------------
    # Data preparation
    # ------------------------------------------------------------------

    def prepare_data(self, df, player_type, sb_included=False, auc_calc=None):
        df = df.reset_index()

        # Identify PTS_* score columns dynamically
        pts_cols = [c for c in df.columns if c.startswith("PTS_")]

        if player_type == "Hitter":
            # Optionally exclude SB from total
            active_pts = pts_cols if sb_included else [c for c in pts_cols if c != "PTS_SB"]

            df["Total_PTS"] = df[active_pts].sum(axis=1)
            df["Total_PTS_wSB"] = df[pts_cols].sum(axis=1)

            df = df.sort_values(by="Total_PTS", ascending=False).reset_index(drop=True)

            if self.weeks == 26:
                df = merge_auction_eligibility(df, auc_calc)
                self.exporter.export_player_snapshot(
                    df, "temp_players_pts.xlsx", "debug/temp_players_pts.xlsx"
                )

                print("Computing replacement level (RL) for points hitters...")
                df = self.compute_replacement_level(df)

        else:  # Pitcher
            df["Total_PTS"] = df[pts_cols].sum(axis=1)
            df["Starter"] = np.where(df["GS"] > 5, 1, 0)
            df["POS"] = np.where(df["GS"] > 5, "SP", "RP")

            df = df.sort_values(by="Total_PTS", ascending=False).reset_index(drop=True)

            print("Computing replacement level for points pitchers...")
            df = calculate_pitcher_replacement_level(df, "Total_PTS")

        print(f"[✔] {player_type} points data preparation complete!")
        return df

    def compute_replacement_level(self, df):
        """Delegate points replacement levels and debug output to collaborators."""
        df, rostered_df = self.roster_allocator.calculate_replacement_level(
            df, "Total_PTS"
        )
        self.exporter.export_roster_debug(
            df, rostered_df, "rostered_pts.xlsx", "debug/rostered_pts.xlsx"
        )
        return df

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def export_points(self, sb: bool) -> str:
        """Write a combined Excel workbook with Hitters / Pitchers / Combined sheets."""
        print("Exporting Points Results...")

        sb_string = "_sb_included" if sb else ""
        base_name = f"Points_Results_{self.suffix}{sb_string}.xlsx"

        # Dynamic PTS_ columns for each tab
        hit_pts_cols = [c for c in self.hitters_df.columns if c.startswith("PTS_")]
        pit_pts_cols = [c for c in self.pitchers_df.columns if c.startswith("PTS_")]

        hit_export = ["Name", "PlayerId", "PA"] + hit_pts_cols + ["Total_PTS_wSB", "Total_PTS", "RL", "VAR"]
        pit_export = ["Name", "PlayerId", "POS", "GS", "IP"] + pit_pts_cols + ["Total_PTS", "RL", "VAR"]

        # Insert optional columns right after PlayerId when present
        if "ADP" in self.hitters_df.columns:
            hit_export.insert(2, "ADP")
        if "ADP" in self.pitchers_df.columns:
            pit_export.insert(2, "ADP")
        if "ELIG" in self.hitters_df.columns:
            hit_export.insert(hit_export.index("PA"), "ELIG")

        # Drop cols that don't exist yet (in-season shortcut)
        hit_export = [c for c in hit_export if c in self.hitters_df.columns]
        pit_export = [c for c in pit_export if c in self.pitchers_df.columns]

        return self.exporter.export_results(
            base_name,
            [
                ("Hitters", self.hitters_df, hit_export, "Hitters Points"),
                ("Pitchers", self.pitchers_df, pit_export, "Pitchers Points"),
            ],
            "Pitchers",
            self.combined_df,
            f"results/{base_name}",
        )
