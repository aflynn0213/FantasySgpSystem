"""Cloud Run launch and execution-status helpers."""
import os
import time

from processing.run_config import RunConfig


def job_args(config):
    if not isinstance(config, RunConfig):
        raise TypeError("config must be a RunConfig.")
    return ["main.py", "--run-config-json", config.to_json()]


def launch_processing_job(
    config,
    *,
    client=None,
    run_v2=None,
    project_id=None,
    region=None,
    job_name=None,
):
    """Start one isolated Cloud Run execution with its own CLI options."""
    if not isinstance(config, RunConfig):
        raise TypeError("config must be a RunConfig.")
    config.validate()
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
                    args=job_args(config)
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
