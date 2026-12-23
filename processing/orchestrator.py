"""Shared processing workflow for CLI, Cloud Run, and legacy wrappers."""

from pathlib import Path

from processing.input_store import stage_existing_inputs
from processing.run_config import RunConfig
from utils.common_utils import load_config


def refresh_selected_inputs(config, repo_root, cfg):
    from update_scripts.refresh_excel_projections import refresh_for_run

    return refresh_for_run(config, repo_root, cfg)


def run_processing(
    config,
    repo_root,
    calculate,
    *,
    config_loader=load_config,
    refresh_inputs=refresh_selected_inputs,
    stage_inputs=stage_existing_inputs,
):
    """Validate, acquire selected inputs, then calculate and publish once."""
    if not isinstance(config, RunConfig):
        raise TypeError("config must be a RunConfig.")
    config.validate()
    root = Path(repo_root)
    cfg = config_loader(root / "config.yml")

    if config.refresh_projections:
        print("[RUN] Refreshing selected projection inputs...")
        refresh_inputs(config, root, cfg)
    else:
        print("[RUN] Using existing projection inputs...")
        stage_inputs(config, root, cfg)

    print("[RUN] Calculating and publishing results...")
    return calculate(config, cfg, root)
