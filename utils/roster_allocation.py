import pandas as pd

from utils.common_utils import (
    build_config_hitter_counts,
    get_pitcher_counts,
    get_position_priority,
)


def merge_auction_eligibility(players, auction_calculator):
    """Use auction-calculator players as the full-season hitter universe."""
    auction = auction_calculator.rename(columns={"POS": "ELIG"})
    merged = players.merge(auction[["PlayerId", "ELIG"]], on="PlayerId", how="inner")
    if merged.empty:
        raise ValueError(
            "No PlayerId values matched between projection and auction-calculator data."
        )
    return merged


def calculate_pitcher_replacement_level(df, score_column):
    """Apply configured starter and reliever replacement levels."""
    num_teams, num_starters, num_relievers = get_pitcher_counts()
    starter_level = df[df["Starter"] == 1][score_column].iloc[
        num_teams * num_starters
    ]
    reliever_level = df[df["Starter"] == 0][score_column].iloc[
        num_teams * num_relievers
    ]
    df["RL"] = df.apply(
        lambda row: starter_level if row["Starter"] == 1 else reliever_level,
        axis=1,
    )
    df["VAR"] = df[score_column] - df["RL"]
    return df


class RosterAllocator:
    """Assign hitter roster slots and calculate position replacement levels."""

    def __init__(
        self,
        sufficient_pos_counts,
        position_mapping,
        ind_slot_limits,
        comp_slot_limits,
        position_priority,
    ):
        self.sufficient_pos_counts = sufficient_pos_counts
        self.position_mapping = position_mapping
        self.ind_slot_limits = ind_slot_limits
        self.comp_slot_limits = comp_slot_limits
        self.position_priority = position_priority

    @classmethod
    def from_config(cls):
        sufficient_pos_counts, position_mapping, ind_slot_limits, comp_slot_limits = (
            build_config_hitter_counts()
        )
        return cls(
            sufficient_pos_counts,
            position_mapping,
            ind_slot_limits,
            comp_slot_limits,
            get_position_priority(),
        )

    def allocate(self, df, score_column):
        individual_positions = list(self.ind_slot_limits)
        composite_positions = list(self.comp_slot_limits)
        individual_to_composite = {
            individual: group
            for individual, group in self.position_mapping.items()
            if group in self.comp_slot_limits
        }
        individual_counts = {position: 0 for position in individual_positions}
        composite_counts = {position: 0 for position in composite_positions}
        util_limit = self.sufficient_pos_counts.get("UTIL", 0)
        util_count = 0
        priority_rank = {
            position: index for index, position in enumerate(self.position_priority)
        }
        rostered = []

        ranked_df = df.sort_values(by=score_column, ascending=False).reset_index(drop=True)
        for _, row in ranked_df.iterrows():
            eligible = [
                position.strip()
                for position in str(row["ELIG"]).split("/")
                if position.strip() in self.ind_slot_limits
            ]
            eligible.sort(key=lambda position: priority_rank.get(position, 99))
            assigned = False

            for position in eligible:
                if individual_counts[position] < self.ind_slot_limits[position]:
                    individual_counts[position] += 1
                    assigned_row = row.copy()
                    assigned_row["ASSIGNED_POS"] = position
                    rostered.append(assigned_row)
                    assigned = True
                    break

            if not assigned:
                for position in eligible:
                    composite = individual_to_composite.get(position)
                    if composite and composite_counts[composite] < self.comp_slot_limits[composite]:
                        composite_counts[composite] += 1
                        assigned_row = row.copy()
                        assigned_row["ASSIGNED_POS"] = f"{position}({composite} flex)"
                        rostered.append(assigned_row)
                        assigned = True
                        break

            if not assigned and util_count < util_limit:
                util_count += 1
                assigned_row = row.copy()
                assigned_row["ASSIGNED_POS"] = "UTIL"
                rostered.append(assigned_row)

            individual_full = all(
                individual_counts[position] >= self.ind_slot_limits[position]
                for position in individual_positions
                if self.ind_slot_limits[position] > 0
            )
            composite_full = all(
                composite_counts[position] >= self.comp_slot_limits[position]
                for position in composite_positions
            )
            if individual_full and composite_full and util_count >= util_limit:
                break

        return (
            pd.DataFrame(rostered)
            .sort_values(by=score_column, ascending=False)
            .reset_index(drop=True)
        )

    def calculate_replacement_level(self, df, score_column):
        score_label = score_column.replace("Total_", "")
        print("Identifying rostered universe...")
        rostered_df = self.allocate(df, score_column)
        print(f"Rostered universe identified ({len(rostered_df)} players).")
        rostered_ids = rostered_df["PlayerId"]
        worst_rostered = {}

        print("Finding worst rostered player per position...")
        for position in ["1B", "3B", "2B", "SS", "C", "OF"]:
            at_position = rostered_df[
                rostered_df["ASSIGNED_POS"].str.startswith(position, na=False)
                | (
                    (rostered_df["ASSIGNED_POS"] == "UTIL")
                    & rostered_df["ELIG"].str.contains(position, na=False)
                )
            ]
            if at_position.empty:
                print(f"[WARN] No rostered players found for {position}")
                continue
            worst_player = at_position.nsmallest(1, score_column)
            worst_rostered[position] = worst_player[score_column].values[0]
            print(
                f"[DEBUG] Worst rostered {position}: "
                f"{worst_player['Name'].values[0]} "
                f"({score_label}: {worst_rostered[position]})"
            )

        print("Finding best non-rostered player per position...")
        best_replacements = {}
        for position in worst_rostered:
            eligible_non_rostered = df[
                ~df["PlayerId"].isin(rostered_ids)
                & df["ELIG"].str.contains(position, na=False)
            ]
            best_player = eligible_non_rostered.nlargest(1, score_column)
            best_replacements[position] = (
                best_player[score_column].values[0]
                if not best_player.empty
                else float("-inf")
            )
            if not best_player.empty:
                print(
                    f"[DEBUG] Best non-rostered {position}: "
                    f"{best_player['Name'].values[0]} "
                    f"({score_label}: {best_replacements[position]})"
                )

        print("Computing replacement levels...")
        replacement_levels = {
            position: (best_replacements[position] + worst_rostered[position]) / 2
            if worst_rostered[position] != float("inf")
            and best_replacements[position] != float("-inf")
            else float("inf")
            for position in worst_rostered
        }
        max_worst = max(
            (value for value in worst_rostered.values() if value != float("inf")),
            default=float("inf"),
        )
        max_best = max(
            (value for value in best_replacements.values() if value != float("-inf")),
            default=float("-inf"),
        )
        replacement_levels["DH"] = (max_best + max_worst) / 2
        print(
            f"[DEBUG] DH RL penalized to: {replacement_levels['DH']} "
            "(Max of all worst and best non-rostered)"
        )

        result = df.copy()
        result["RL"] = result["ELIG"].apply(
            lambda eligible: min(
                replacement_levels.get(position, float("inf"))
                for position in eligible.split("/")
            )
        )
        result["VAR"] = result[score_column] - result["RL"]
        print("Replacement level calculation complete!")
        return result, rostered_df
