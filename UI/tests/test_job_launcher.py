from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

from UI import job_launcher
from UI.job_launcher import launch_processing_job, wait_for_processing_job
from processing.run_config import RunConfig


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


def test_run_config_serializes_as_one_job_argument():
    config = RunConfig(
        period="ros",
        hitter_system="batx",
        pitcher_system="oopsy",
        mode="points",
        ip_adjustment="atc",
        include_stolen_bases=True,
        weeks_completed=8,
    )
    assert job_launcher.job_args(config) == [
        "main.py",
        "--run-config-json",
        config.to_json(),
    ]


def test_run_config_rejects_invalid_values():
    with pytest.raises(ValueError, match="Mode must"):
        RunConfig("pre", "atc", "atc", mode="invalid").validate()
    with pytest.raises(ValueError, match="Hitter system"):
        RunConfig("pre", "invalid", "atc").validate()
    with pytest.raises(ValueError, match="Weeks completed"):
        RunConfig("pre", "atc", "atc", weeks_completed=27).validate()
    with pytest.raises(ValueError, match="IP adjustment"):
        RunConfig("pre", "atc", "atc", ip_adjustment="../secret").validate()


def test_launch_submits_serialized_config_as_one_execution_override():
    client = FakeJobsClient()
    run_v2 = SimpleNamespace(RunJobRequest=FakeRunJobRequest)
    config = RunConfig(
        "pre", "atc", "oopsy", weeks_completed=26, refresh_projections=True
    )

    operation = launch_processing_job(
        config,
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
    assert request.overrides.container_overrides[0].args == job_launcher.job_args(config)


def test_launch_rejects_invalid_config_without_calling_cloud_run():
    client = FakeJobsClient()
    run_v2 = SimpleNamespace(RunJobRequest=FakeRunJobRequest)
    config = RunConfig("pre", "invalid", "atc")

    with pytest.raises(ValueError, match="Hitter system"):
        launch_processing_job(
            config,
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
    fake_storage = SimpleNamespace(
        Client=lambda: SimpleNamespace(
            bucket=lambda _name: SimpleNamespace(
                blob=lambda _name: SimpleNamespace(exists=lambda: False)
            )
        )
    )
    monkeypatch.setattr("google.cloud.storage.Client", fake_storage.Client)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()

    next(widget for widget in app.radio if widget.label == "Workflow").set_value(
        "Run processing"
    ).run()
    assert not launch.called

    next(
        widget for widget in app.selectbox if widget.label == "Projection period"
    ).select("ros").run()
    next(
        widget
        for widget in app.selectbox
        if widget.label == "Hitter projection system"
    ).select("batx").run()
    next(
        widget
        for widget in app.selectbox
        if widget.label == "Pitcher projection system"
    ).select("oopsy").run()
    next(
        widget
        for widget in app.selectbox
        if widget.label == "Optional pitcher IP adjustment"
    ).select("atc").run()
    next(
        widget for widget in app.radio if widget.label == "Projection inputs"
    ).set_value("Refresh selected workbooks").run()

    next(widget for widget in app.selectbox if widget.label == "Scoring mode").select(
        "points"
    )
    assert not launch.called

    next(widget for widget in app.button if widget.label == "Run processing").click().run()
    launch.assert_called_once()
    assert launch.call_args.args[0].mode == "points"
    assert launch.call_args.args[0].period == "ros"
    assert launch.call_args.args[0].hitter_system == "batx"
    assert launch.call_args.args[0].pitcher_system == "oopsy"
    assert launch.call_args.args[0].ip_adjustment == "atc"
    assert launch.call_args.args[0].refresh_projections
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
