from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

from UI import job_launcher
from UI.job_launcher import (
    ProcessingOptions,
    launch_processing_job,
    wait_for_processing_job,
)


class FakeRunJobRequest:
    class Overrides:
        class ContainerOverride:
            def __init__(self, args):
                self.args = args

        def __init__(self, container_overrides):
            self.container_overrides = container_overrides

    def __init__(self, name, overrides):
        self.name = name
        self.overrides = overrides


class FakeJobsClient:
    def __init__(self):
        self.requests = []

    def run_job(self, request):
        self.requests.append(request)
        return "operation"


def test_processing_options_validate_and_build_one_job_configuration():
    options = ProcessingOptions(
        mode="points",
        hitter_projection="eoy",
        pitcher_projection="oopsy_ros",
        ip_adjustment="steamer_pre",
        include_stolen_bases=True,
        weeks_completed=8,
    )

    options.validate()

    assert options.to_cli_args() == [
        "main.py",
        "--hitter_proj",
        "eoy",
        "--pitcher_proj",
        "oopsy_ros",
        "--weeks_completed",
        "8",
        "--mode",
        "points",
        "--ip_adj",
        "steamer_pre",
        "--sb_included",
    ]


@pytest.mark.parametrize(
    "options, message",
    [
        (
            ProcessingOptions("invalid", "atc_pre", "atc_pre", None, False, 8),
            "Choose either categories",
        ),
        (
            ProcessingOptions("categories", "", "atc_pre", None, False, 8),
            "Hitter projection",
        ),
        (
            ProcessingOptions("categories", "atc_pre", "atc_pre", None, False, 27),
            "Weeks completed",
        ),
        (
            ProcessingOptions(
                "categories", "atc_pre", "atc_pre", "../secret", False, 8
            ),
            "IP adjustment",
        ),
    ],
)
def test_processing_options_reject_invalid_values(options, message):
    with pytest.raises(ValueError, match=message):
        options.validate()


def test_launch_submits_options_as_one_execution_override():
    client = FakeJobsClient()
    run_v2 = SimpleNamespace(RunJobRequest=FakeRunJobRequest)
    options = ProcessingOptions(
        "categories", "atc_pre", "oopsy_pre", None, False, 26
    )

    operation = launch_processing_job(
        options,
        client=client,
        run_v2=run_v2,
        project_id="fantasy-project",
        region="us-central1",
        job_name="sgp-processing-job",
    )

    assert operation == "operation"
    assert len(client.requests) == 1
    request = client.requests[0]
    assert request.name == (
        "projects/fantasy-project/locations/us-central1/jobs/sgp-processing-job"
    )
    assert request.overrides.container_overrides[0].args == options.to_cli_args()


def test_launch_rejects_invalid_options_without_calling_cloud_run():
    client = FakeJobsClient()
    run_v2 = SimpleNamespace(RunJobRequest=FakeRunJobRequest)
    options = ProcessingOptions("invalid", "atc_pre", "atc_pre", None, False, 26)

    with pytest.raises(ValueError, match="Choose either categories"):
        launch_processing_job(
            options,
            client=client,
            run_v2=run_v2,
            project_id="fantasy-project",
        )

    assert client.requests == []


def test_streamlit_only_launches_after_form_submission(monkeypatch):
    execution = SimpleNamespace(failed_count=0, log_uri="")
    launch = Mock(return_value="operation")
    monkeypatch.setattr(job_launcher, "launch_processing_job", launch)
    monkeypatch.setattr(job_launcher, "wait_for_processing_job", lambda _op: execution)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()

    next(widget for widget in app.radio if widget.label == "Workflow").set_value(
        "Run processing"
    ).run()
    assert not launch.called

    next(widget for widget in app.selectbox if widget.label == "Scoring mode").select(
        "points"
    )
    assert not launch.called

    next(widget for widget in app.button if widget.label == "Run processing").click().run()
    launch.assert_called_once()
    assert launch.call_args.args[0].mode == "points"
    assert not app.exception


def test_wait_for_job_reports_processing_failure_with_logs():
    execution = SimpleNamespace(failed_count=1, log_uri="https://logs.example/run")

    class Operation:
        def done(self):
            return True

        def result(self):
            return execution

    with pytest.raises(RuntimeError, match="https://logs.example/run"):
        wait_for_processing_job(Operation(), poll_interval=0)


def test_wait_for_job_returns_successful_execution():
    execution = SimpleNamespace(failed_count=0, log_uri="")

    class Operation:
        def done(self):
            return True

        def result(self):
            return execution

    assert wait_for_processing_job(Operation(), poll_interval=0) is execution
