"""The nightly removal of old MLflow traces (deploy/k8s/stack/base/trace_retention.py).

MLflow is stood in for: these tests check what the job asks of it, not MLflow itself. The job was
run against MLflow 3.17.2, the stack's version, when it was written.
"""

import importlib.util
import urllib.error
from pathlib import Path

import pytest

JOB = Path(__file__).resolve().parents[4] / "deploy/k8s/stack/base/trace_retention.py"
DAY_MS = 24 * 60 * 60 * 1000


def _job():
    spec = importlib.util.spec_from_file_location("trace_retention", JOB)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _MLflow:
    """Answers the job's requests; ``older`` traces per experiment id are older than the cutoff."""

    def __init__(self, experiments, older):
        self.experiments, self.older, self.calls = experiments, dict(older), []

    def __call__(self, mlflow, path, body=None):
        self.calls.append((path, body))
        if path.startswith("/api/2.0/mlflow/experiments/get-by-name"):
            name = path.split("experiment_name=", 1)[1]
            if name not in self.experiments:
                raise urllib.error.HTTPError(path, 404, "not found", {}, None)
            return {"experiment": {"experiment_id": self.experiments[name]}}
        if path == "/api/3.0/mlflow/traces/delete-traces":
            taken = min(body["max_traces"], self.older.get(body["experiment_id"], 0))
            self.older[body["experiment_id"]] -= taken
            return {"traces_deleted": taken}
        if path == "/api/3.0/mlflow/traces/search":
            experiment = body["locations"][0]["mlflow_experiment"]["experiment_id"]
            return {"traces": [{}] * self.older.get(experiment, 0)}
        raise AssertionError(path)


@pytest.fixture
def job(monkeypatch):
    module = _job()
    monkeypatch.setenv("MLFLOW_URL", "http://mlflow:5000")
    monkeypatch.delenv("TRACE_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("TRACE_RETENTION_EXPERIMENTS", raising=False)
    return module


def test_by_default_it_deletes_the_wizard_apis_traces_older_than_90_days(job, monkeypatch, capsys):
    mlflow = _MLflow({"wizard-v2-api": "1", "gaik-poc": "2"}, {"1": 2500, "2": 7})
    monkeypatch.setattr(job, "_request", mlflow)
    monkeypatch.setattr(job.time, "time", lambda: 1_000_000_000.0)

    assert job.main([]) == 0

    deletes = [body for path, body in mlflow.calls if path.endswith("delete-traces")]
    assert {d["experiment_id"] for d in deletes} == {"1"}  # another experiment is left alone
    assert {d["max_timestamp_millis"] for d in deletes} == {1_000_000_000_000 - 90 * DAY_MS}
    assert mlflow.older["1"] == 0 and len(deletes) == 3  # in batches, until a batch is not full
    assert "deleted 2500 trace(s) older than 90 days" in capsys.readouterr().out


def test_a_dry_run_counts_and_deletes_nothing(job, monkeypatch, capsys):
    mlflow = _MLflow({"wizard-v2-api": "1"}, {"1": 4})
    monkeypatch.setattr(job, "_request", mlflow)

    assert job.main(["--dry-run"]) == 0

    assert not [path for path, _ in mlflow.calls if path.endswith("delete-traces")]
    assert "4 trace(s) older than 90 days" in capsys.readouterr().out


def test_the_days_and_experiments_come_from_the_environment(job, monkeypatch, capsys):
    mlflow = _MLflow({"a": "1", "b": "2"}, {"1": 1, "2": 1})
    monkeypatch.setattr(job, "_request", mlflow)
    monkeypatch.setattr(job.time, "time", lambda: 1_000_000_000.0)
    monkeypatch.setenv("TRACE_RETENTION_DAYS", "30")
    monkeypatch.setenv("TRACE_RETENTION_EXPERIMENTS", "a, missing ,b")

    assert job.main([]) == 0

    deletes = [body for path, body in mlflow.calls if path.endswith("delete-traces")]
    assert [d["experiment_id"] for d in deletes] == ["1", "2"]
    assert deletes[0]["max_timestamp_millis"] == 1_000_000_000_000 - 30 * DAY_MS
    assert "missing: no such experiment, skipped" in capsys.readouterr().out


@pytest.mark.parametrize("days", ["0", "-5", "ninety", ""])
def test_a_retention_that_is_no_whole_number_of_days_deletes_nothing(job, monkeypatch, days):
    monkeypatch.setattr(job, "_request", lambda *args: pytest.fail("MLflow was called"))
    monkeypatch.setenv("TRACE_RETENTION_DAYS", days)

    assert job.main([]) == 2
