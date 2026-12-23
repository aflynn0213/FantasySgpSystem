"""Validation and Cloud Run launch helpers for interactive processing runs."""

from dataclasses import dataclass
import os
import re
import time
from typing import Optional


_PROJECTION_NAME = re.compile(
    r"(?:eoy|[A-Za-z0-9][A-Za-z0-9-]*_(?:pre|td|ros|eoy))\Z",
    re.IGNORECASE,
)
_MAX_WEEKS = 26


@dataclass(frozen=True)
class ProcessingOptions:
    mode: str
    hitter_projection: str
    pitcher_projection: str
    ip_adjustment: Optional[str]
    include_stolen_bases: bool
    weeks_completed: int

    def validate(self):
        if self.mode not in {"categories", "points"}:
            raise ValueError("Choose either categories (SGP) or points processing.")
        for label, value in (
            ("Hitter projection", self.hitter_projection),
            ("Pitcher projection", self.pitcher_projection),
        ):
            if not isinstance(value, str) or not _PROJECTION_NAME.fullmatch(value.strip()):
                raise ValueError(
                    f"{label} must use a supported name such as 'atc_pre' or 'batx_ros'."
                )
        if self.ip_adjustment and not _PROJECTION_NAME.fullmatch(
            self.ip_adjustment.strip()
        ):
            raise ValueError(
                "IP adjustment must use a projection name such as 'steamer_pre'."
            )
        if (
            isinstance(self.weeks_completed, bool)
            or not isinstance(self.weeks_completed, int)
            or not 0 <= self.weeks_completed <= _MAX_WEEKS
        ):
            raise ValueError(f"Weeks completed must be between 0 and {_MAX_WEEKS}.")

    def to_cli_args(self):
        self.validate()
        args = [
            "main.py",
            "--hitter_proj",
            self.hitter_projection.strip(),
            "--pitcher_proj",
            self.pitcher_projection.strip(),
            "--weeks_completed",
            str(self.weeks_completed),
            "--mode",
            self.mode,
        ]
        if self.ip_adjustment and self.ip_adjustment.strip():
            args.extend(["--ip_adj", self.ip_adjustment.strip()])
        if self.include_stolen_bases:
            args.append("--sb_included")
        return args


def launch_processing_job(
    options,
    *,
    client=None,
    run_v2=None,
    project_id=None,
    region=None,
    job_name=None,
):
    """Start one isolated Cloud Run execution with its own CLI options."""
    options.validate()
    project_id = project_id or os.environ.get("SGP_PROCESSING_JOB_PROJECT")
    region = region or os.environ.get("SGP_PROCESSING_JOB_REGION", "us-central1")
    job_name = job_name or os.environ.get(
        "SGP_PROCESSING_JOB_NAME", "sgp-processing-job"
    )
    if not project_id:
        raise RuntimeError(
            "Processing job project is not configured. Set "
            "SGP_PROCESSING_JOB_PROJECT on the Streamlit service."
        )

    if run_v2 is None:
        from google.cloud import run_v2
    if client is None:
        client = run_v2.JobsClient()

    request = run_v2.RunJobRequest(
        name=f"projects/{project_id}/locations/{region}/jobs/{job_name}",
        overrides=run_v2.RunJobRequest.Overrides(
            container_overrides=[
                run_v2.RunJobRequest.Overrides.ContainerOverride(
                    args=options.to_cli_args()
                )
            ]
        ),
    )
    return client.run_job(request=request)


def wait_for_processing_job(operation, poll_interval=2):
    """Wait for execution completion and raise if the task failed."""
    while not operation.done():
        time.sleep(poll_interval)

    execution = operation.result()
    failed_count = getattr(execution, "failed_count", 0)
    if failed_count:
        log_uri = getattr(execution, "log_uri", "")
        log_message = f" Review execution logs: {log_uri}" if log_uri else ""
        raise RuntimeError(
            f"Processing job failed ({failed_count} task(s) failed).{log_message}"
        )
    return execution
