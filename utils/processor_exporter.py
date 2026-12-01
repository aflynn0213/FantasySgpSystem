import os

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill

from utils.common_utils import (
    get_repo_root,
    is_gcs_enabled,
    publish_dataset,
    upload_to_bucket,
    validate_export_columns,
)


class ProcessorExporter:
    """Own workbook writing, formatting, debug exports, and publication."""

    def export_results(
        self,
        base_name,
        sheets,
        pitcher_sheet,
        combined_sheet,
        publication_path,
    ):
        results_folder = os.path.join(get_repo_root(), "results")
        os.makedirs(results_folder, exist_ok=True)
        file_path = os.path.join(results_folder, base_name)

        for sheet_name, dataframe, columns, label in sheets:
            validate_export_columns(dataframe, columns, label)

        with pd.ExcelWriter(file_path) as writer:
            for sheet_name, dataframe, columns, _ in sheets:
                dataframe[columns].to_excel(writer, sheet_name=sheet_name, index=False)
            combined_sheet.to_excel(writer, sheet_name="Combined", index=False)

        workbook = load_workbook(file_path)
        pitcher_rows = {
            (row[0], row[1])
            for row in workbook[pitcher_sheet].iter_rows(
                min_row=2, values_only=True
            )
        }
        blue_underlined = Font(color="0000FF", underline="single", bold=True)
        for row in workbook["Combined"].iter_rows(
            min_row=2, max_row=workbook["Combined"].max_row
        ):
            if (row[0].value, row[1].value) in pitcher_rows:
                for cell in row:
                    cell.font = blue_underlined
        workbook.save(file_path)

        publish_dataset(file_path, publication_path)
        print(f"Exported results to {file_path}")
        return base_name

    def export_player_snapshot(self, dataframe, filename, bucket_path):
        file_path = os.path.join(get_repo_root(), filename)
        dataframe.to_excel(file_path)
        if is_gcs_enabled():
            upload_to_bucket(file_path, bucket_path)
        return file_path

    def export_roster_debug(self, dataframe, rostered_df, filename, bucket_path):
        file_path = os.path.join(get_repo_root(), filename)
        rostered_ids = set(rostered_df["PlayerId"].astype(str))
        debug_df = dataframe.merge(
            rostered_df[["PlayerId", "ASSIGNED_POS"]].drop_duplicates("PlayerId"),
            on="PlayerId",
            how="left",
        )

        with pd.ExcelWriter(file_path, engine="openpyxl") as writer:
            debug_df.to_excel(writer, sheet_name="Players", index=False)
            worksheet = writer.sheets["Players"]
            green_fill = PatternFill(
                start_color="C6EFCE", end_color="C6EFCE", fill_type="solid"
            )
            player_id_column = [
                cell.value for cell in worksheet[1]
            ].index("PlayerId") + 1
            for row in worksheet.iter_rows(min_row=2, max_row=worksheet.max_row):
                if str(row[player_id_column - 1].value) in rostered_ids:
                    for cell in row:
                        cell.fill = green_fill

            fill_df = pd.get_dummies(rostered_df["ASSIGNED_POS"]).cumsum()
            fill_df.insert(0, "Name", rostered_df["Name"].values)
            fill_df.insert(1, "ASSIGNED_POS", rostered_df["ASSIGNED_POS"].values)
            fill_df.insert(2, "ELIG", rostered_df["ELIG"].values)
            fill_df.to_excel(writer, sheet_name="Bucket Counts", index=False)

        if is_gcs_enabled():
            upload_to_bucket(file_path, bucket_path)
        return file_path
