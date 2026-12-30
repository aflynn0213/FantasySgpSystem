"""Resolve, inspect, and stage the workbooks needed by a processing run."""

from pathlib import Path


OUTPUT_BUCKET = "fantasysgpsystem-outputs"


def required_input_blobs(config):
    """Return local-file/GCS-blob pairs consumed by the projection loader."""
    inputs = []
    for player_type, projection in (
        ("hitting", config.hitter_projection),
        ("pitching", config.pitcher_projection),
    ):
        if config.period in {"pre", "td"}:
            base, _ = projection.rsplit("_", 1)
            inputs.extend(
                [
                    (f"projections/fangraphs_{player_type}_{base}.xlsx",
                     f"projections/fangraphs_{player_type}_{base}.xlsx"),
                    (f"auction_calculator_exports/auc_calc_{player_type}_{base}.xlsx",
                     f"auction_calculator_exports/auc_calc_{player_type}_{base}.xlsx"),
                ]
            )
        elif config.period == "ros":
            base, _ = projection.rsplit("_", 1)
            inputs.extend(
                [
                    (f"ros/fangraphs_{player_type}_{base}_ros.xlsx",
                     f"ros/fangraphs_{player_type}_{base}_ros.xlsx"),
                    (f"auction_calculator_exports/auc_calc_{player_type}_{projection}.xlsx",
                     f"auction_calculator_exports/auc_calc_{player_type}_{projection}.xlsx"),
                ]
            )
        else:
            stats = f"stats/fangraphs_{player_type}_stats.xlsx"
            auction = f"auction_calculator_exports/auc_calc_{player_type}_eoy.xlsx"
            inputs.extend([(stats, stats), (auction, auction)])

    if config.period in {"td", "eoy"}:
        for player_type in ("hitting", "pitching"):
            path = f"stats/fangraphs_{player_type}_stats.xlsx"
            inputs.append((path, path))
    if config.ip_adjustment:
        path = f"projections/fangraphs_pitching_{config.ip_adjustment}.xlsx"
        inputs.append((path, path))
        if config.period == "pre" and config.mode == "categories":
            path = f"auction_calculator_exports/auc_calc_pitching_{config.ip_adjustment}.xlsx"
            inputs.append((path, path))

    return list(dict.fromkeys(inputs))


def get_input_metadata(config, client=None):
    """Return GCS update times for the selected run's input workbooks."""
    if client is None:
        from google.cloud import storage

        client = storage.Client()
    bucket = client.bucket(OUTPUT_BUCKET)
    metadata = []
    for _, blob_name in required_input_blobs(config):
        blob = bucket.blob(blob_name)
        if blob.exists():
            blob.reload()
            updated = blob.updated
        else:
            updated = None
        metadata.append({"blob_name": blob_name, "updated": updated})
    return metadata


def stage_existing_inputs(config, repo_root, cfg, client=None):
    """Download only missing inputs from GCS; never modify config.yml."""
    root = Path(repo_root)
    missing = [
        (root / local_path, blob_name)
        for local_path, blob_name in required_input_blobs(config)
        if not (root / local_path).is_file()
    ]
    if not missing:
        return
    if not cfg.get("use_gcs", False):
        paths = ", ".join(str(path) for path, _ in missing)
        raise FileNotFoundError(
            f"Selected input workbooks are missing and GCS is disabled: {paths}"
        )
    if client is None:
        from google.cloud import storage

        client = storage.Client()
    bucket = client.bucket(OUTPUT_BUCKET)
    for local_path, blob_name in missing:
        blob = bucket.blob(blob_name)
        if not blob.exists():
            raise FileNotFoundError(
                f"Missing input workbook gs://{OUTPUT_BUCKET}/{blob_name}. "
                "Refresh projections or upload this workbook first."
            )
        local_path.parent.mkdir(parents=True, exist_ok=True)
        blob.download_to_filename(str(local_path))
