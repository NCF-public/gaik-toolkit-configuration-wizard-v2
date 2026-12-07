"""MLflow runs without its server-side jobs, in compose and on Kubernetes alike.

With them on, `mlflow server` starts a job runner and seven queue consumers next to its workers, for
jobs this stack never submits: sessions are scored by the stack's own CronJob. On Rahti those eight
processes took the container over its memory limit, and every restart left a job queue behind in the
pod's /dev/shm until it was full. The setting test always runs.
"""

from pathlib import Path

import yaml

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
