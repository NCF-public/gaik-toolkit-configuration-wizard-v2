"""MLflow runs without its server-side jobs, in compose and on Kubernetes alike.

With them on, `mlflow server` starts a job runner and seven queue consumers next to its workers, for
jobs this stack never submits: sessions are scored by the stack's own CronJob. On Rahti those eight
processes took the container over its memory limit, and every restart left a job queue behind in the
pod's /dev/shm until it was full. The setting test always runs; the stack test is skipped when MLflow
is not running, and the overlay test without a tool to render with.
"""

import json
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

MLFLOW = "http://127.0.0.1:5000"

DEPLOY = Path(__file__).resolve().parents[4] / "deploy"
SETTING = "MLFLOW_SERVER_ENABLE_JOB_EXECUTION"


def _compose_environment() -> dict:
    compose = yaml.safe_load((DEPLOY / "compose" / "docker-compose.yml").read_text())
    return compose["services"]["mlflow"].get("environment", {})


def _kubernetes_environment() -> dict:
    documents = yaml.safe_load_all((DEPLOY / "k8s" / "stack" / "base" / "mlflow.yaml").read_text())
    deployment = next(d for d in documents if d and d["kind"] == "Deployment")
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    return {entry["name"]: entry.get("value") for entry in container["env"]}


def test_server_side_jobs_are_switched_off_in_compose_and_on_kubernetes():
    # A string, not a YAML boolean: Kubernetes refuses a boolean as an env value, and MLflow reads
    # the word.
    assert _compose_environment().get(SETTING) == "false"
    assert _kubernetes_environment().get(SETTING) == "false"


RENDER_TOOL = shutil.which("kubectl") or shutil.which("oc")


@pytest.mark.skipif(not RENDER_TOOL, reason="neither kubectl nor oc to render the overlays with")
@pytest.mark.parametrize("overlay", ["local", "rahti"])
def test_the_setting_is_still_there_in_the_rendered_overlay(overlay):
    # The base is not what runs: an overlay's patch could replace the container's env.
    rendered = subprocess.run(
        [RENDER_TOOL, "kustomize", "--load-restrictor", "LoadRestrictionsNone", str(DEPLOY / "k8s" / "stack" / "overlays" / overlay)],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    (deployment,) = [
        d for d in yaml.safe_load_all(rendered) if d and d["kind"] == "Deployment" and d["metadata"]["name"] == "mlflow"
    ]
    (container,) = [c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "mlflow"]
    assert {"name": SETTING, "value": "false"} in container["env"]


def _mlflow_up() -> bool:
    try:
        urllib.request.urlopen(f"{MLFLOW}/health", timeout=3)
    except Exception:  # noqa: BLE001
        return False
    return True


@pytest.mark.skipif(not _mlflow_up(), reason="MLflow not running")
def test_the_running_mlflow_refuses_a_job():
    # No parameters, so a server that has jobs on answers with the missing ones and starts nothing
    # either. A server that has them off names the setting that would turn them on; the test goes by
    # that name, not by the rest of MLflow's wording. It shows that MLflow's workers got the setting:
    # in the MLflow of the image (3.17.2) the server reads the same variable before it starts its job
    # processes.
    job = {"job_name": "invoke_scorer", "params": {}}
    request = urllib.request.Request(
        f"{MLFLOW}/ajax-api/3.0/jobs/", data=json.dumps(job).encode(), headers={"Content-Type": "application/json"}
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=10)
    assert SETTING in json.load(refused.value)["detail"]
