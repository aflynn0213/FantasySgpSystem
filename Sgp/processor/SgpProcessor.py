import pandas as pd
import numpy as np

from utils.common_utils import (
    parse_hitter_config_categories,
    parse_pitcher_config_categories,
)
from utils.processor_exporter import ProcessorExporter
from utils.roster_allocation import (
    RosterAllocator,
    calculate_pitcher_replacement_level,
    merge_auction_eligibility,
)

class SgpProcessor:
    @staticmethod
    def _get_hitter_sgp_columns():
        counting_stats, rate_stats = parse_hitter_config_categories()
        categories = counting_stats + [category for category, _ in rate_stats]
        return [f"SGP_{category}" for category in categories]

    @staticmethod
    def _get_pitcher_sgp_columns():
        counting_stats, rate_stats = parse_pitcher_config_categories()
        categories = counting_stats + [category for category, _ in rate_stats]
        return [f"SGP_{category}" for category in categories]

    def __init__(self, sgp_hitters, sgp_pitchers, ip_adj=None):

        print("Initializing SGP Processor...")
        self.weeks = sgp_hitters.weeks
        temp_hitters = sgp_hitters.sgp_df.copy()
        temp_pitchers = sgp_pitchers.sgp_df.copy()
        temp_auc_hit = sgp_hitters.auc_calc.copy()
        ip_adj_part = f"_ip{ip_adj}" if ip_adj else ""
        self.suffix = f"{sgp_hitters.proj}_{sgp_pitchers.proj}{ip_adj_part}"
        print(temp_pitchers)
        self.roster_allocator = RosterAllocator.from_config()
        self.exporter = ProcessorExporter()
         
        print("Preparing hitter data...")
        self.hitters_df = self.prepare_data(temp_hitters, 'Hitter', sgp_hitters.sb_included, temp_auc_hit)
        print("Preparing pitcher data...")
        self.pitchers_df = self.prepare_data(temp_pitchers, 'Pitcher')
        
        cols_in_hitters_df = ['Name', 'PlayerId', 'Total_SGP', 'RL', 'VAR']
        sorter = 'VAR'
        if self.weeks < 26:
            cols_in_hitters_df = cols_in_hitters_df[:3]
            sorter = 'Total_SGP'
        print("Combining data for final rankings...")
        self.combined_df = pd.concat([
            self.hitters_df[cols_in_hitters_df],
            self.pitchers_df[['Name', 'PlayerId', 'Total_SGP', 'RL', 'VAR']]
        ]).groupby(['Name', 'PlayerId'], as_index=False).sum().sort_values(by=sorter, ascending=False)

        # ADP must be merged back after groupby (summing it would be meaningless)
        adp_source = pd.concat([
            self.hitters_df[['Name', 'PlayerId', 'ADP']] if 'ADP' in self.hitters_df.columns else pd.DataFrame(columns=['Name', 'PlayerId', 'ADP']),
            self.pitchers_df[['Name', 'PlayerId', 'ADP']] if 'ADP' in self.pitchers_df.columns else pd.DataFrame(columns=['Name', 'PlayerId', 'ADP']),
        ]).drop_duplicates('PlayerId')
        if not adp_source.empty and 'ADP' in adp_source.columns:
            self.combined_df = self.combined_df.merge(adp_source[['PlayerId', 'ADP']], on='PlayerId', how='left')

        print("SGP Data Prepared!")
    
    def prepare_data(self, df, player_type, sb_included=False, auc_calc = None):
        df = df.reset_index()
        if (player_type=='Hitter'):
            sgp_columns = self._get_hitter_sgp_columns()
            total_columns = [column for column in sgp_columns if sb_included or column != "SGP_SB"]

            df['Total_SGP'] = df[total_columns].sum(axis=1)
            df['Total_SGP_wSB'] = df[sgp_columns].sum(axis=1)
            
            df = df.sort_values(by="Total_SGP", ascending=False).reset_index()
            
            if self.weeks == 26:
                # The auction calculator defines the league-specific hitter
                # universe for full-season replacement-level calculations,
                # including starts-at-position eligibility rules.
                # Projection-only players are excluded from that universe.
                df = merge_auction_eligibility(df, auc_calc)
                self.exporter.export_player_snapshot(
                    df, "temp_players.xlsx", "debug/temp_players.xlsx"
                )

                print("Computing replacement level (RL)...")
                df = self.compute_replacement_level(df)
            
        else:
            df['Total_SGP'] = df[self._get_pitcher_sgp_columns()].sum(axis=1)
            df['Starter'] = np.where(df['GS'] > 5, 1, 0)
            df['POS'] = np.where(df['GS'] > 5, 'SP', 'RP')
            
            df = df.sort_values(by="Total_SGP", ascending=False).reset_index()
            
            print("Computing replacement level for pitchers...")
            df = calculate_pitcher_replacement_level(df, "Total_SGP")
        
        print(f"[✔] {player_type} data preparation complete!")
        return df

    def compute_replacement_level(self, df):
        """Delegate hitter replacement levels and debug output to collaborators."""
        df, rostered_df = self.roster_allocator.calculate_replacement_level(
            df, "Total_SGP"
        )
        self.exporter.export_roster_debug(
            df, rostered_df, "rostered.xlsx", "debug/rostered.xlsx"
        )
        return df
    
    def export_sgp(self, sb):
        print("Exporting SGP Results...")

        sb_string = "_sb_included" if sb else ""
        base_name = f"SGP_Results_{self.suffix}{sb_string}.xlsx"

        hit_cols = ['Name', 'PlayerId', 'PA', *self._get_hitter_sgp_columns(), 'Total_SGP_wSB', 'Total_SGP', 'RL', 'VAR']
        pit_cols = ['Name', 'PlayerId', 'POS', 'GS', 'IP', *self._get_pitcher_sgp_columns(), 'Total_SGP', 'RL', 'VAR']

        # Insert optional columns right after PlayerId when present
        if 'ADP' in self.hitters_df.columns:
            hit_cols.insert(2, 'ADP')
        if 'ADP' in self.pitchers_df.columns:
            pit_cols.insert(2, 'ADP')
        if 'ELIG' in self.hitters_df.columns:
            hit_cols.insert(hit_cols.index('PA'), 'ELIG')

        return self.exporter.export_results(
            base_name,
            [
                ("Hitters", self.hitters_df, hit_cols, "Hitters SGP"),
                ("Pitchers", self.pitchers_df, pit_cols, "Pitchers SGP"),
            ],
            "Pitchers",
            self.combined_df,
            f"results/{base_name}",
        )
