"""What the collector refuses from a sender whose key is right: names that belong to others, and too much.

The first tests read the configuration. The last one sends to the compose stack, and is skipped without it.
"""

import json
import re
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from base64 import b64encode
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[5]
DEPLOY = ROOT / "gaik-aiops" / "deploy"
STACK = DEPLOY / "k8s" / "stack"
CONFIG = yaml.safe_load((DEPLOY / "compose" / "otel-collector.yaml").read_text())
INGRESS = yaml.safe_load((STACK / "overlays" / "rahti" / "otlp-ingress-collector.yaml").read_text())
OPS_METRICS = ROOT / "implementation_layer" / "wizard_api" / "wizard_api" / "ops_metrics.py"
PROM = "http://127.0.0.1:9090"
NO_WORD = 'IsMatch(name, "^([^A-Za-z0-9]|(total|ratio)([^A-Za-z0-9]|$$))*$$")'
COLLECTORS_OWN = ('IsMatch(name, "^([^A-Za-z0-9]|(total|ratio)[^A-Za-z0-9])*'
                  '(up[^A-Za-z0-9]*$$|otelcol([^A-Za-z0-9]|$$))")')


def _matches(rule: str, name: str) -> bool:
    return bool(re.search(re.fullmatch(r'IsMatch\(name, "(.+)"\)', rule).group(1).replace("$$", "$"), name))


def test_every_metrics_pipeline_refuses_what_belongs_to_prometheus_rules():
    assert CONFIG["processors"]["filter/metrics"] == {
        "error_mode": "propagate",
        "metrics": {"metric": ['IsMatch(name, ":") or IsMatch(unit, ":")', NO_WORD, COLLECTORS_OWN,
                               "type == METRIC_DATA_TYPE_EXPONENTIAL_HISTOGRAM"]}}
    pipelines = {**CONFIG["service"]["pipelines"], **INGRESS["service"]["pipelines"]}
    metrics = {k: p["processors"] for k, p in pipelines.items() if k.split("/")[0] == "metrics"}
    assert set(metrics) == {"metrics", "metrics/wizard-installs", "metrics/ingress"}
    for key, processors in metrics.items():
        assert processors[0] == "memory_limiter" and "filter/metrics" in processors, key
    assert "filter/wizard-metrics" in metrics["metrics/wizard-installs"]


def test_a_name_is_judged_as_prometheus_stores_it():
    """Prometheus leaves out signs at the beginning, and puts the words total and ratio at the end."""
    for name in ("", "_", "total", "ratio", ".total.", "total.ratio", "total total"):
        assert _matches(NO_WORD, name), name
    for name in ("up", ".up", "total.up", "up_", "otelcol", "otelcol_exporter_queue_size", "total.otelcol.x"):
        assert _matches(COLLECTORS_OWN, name), name
    for name in ("wizard.up", "upload.count", "up.time", "total.count", "totals", "otelcollector.x", "http.up"):
        assert not _matches(NO_WORD, name) and not _matches(COLLECTORS_OWN, name), name


def test_an_install_can_send_every_metric_the_wizard_api_has_and_no_others():
    [rule] = CONFIG["processors"]["filter/wizard-metrics"]["metrics"]["metric"]
    pattern = re.fullmatch(r'not IsMatch\(name, "(.+)"\)', rule).group(1).replace("$$", "$").replace("\\\\", "\\")
    names = set(re.findall(r'^\s+\(?"([a-z_]+\.[a-z_.]+)",', OPS_METRICS.read_text(), re.M))
    assert {"wizard.up", "wizard.refusals", "wizard.sessions.volume.used"} <= names
    for name in (*names, "http.server.request.duration", "http.server.active_requests"):
        assert re.search(pattern, name), name
    for name in ("gaik:threshold:x", "gaik.log.records", "up", "wizard", "wizard.a:b", "traces.span.metrics.calls"):
        assert not re.search(pattern, name), name


def test_the_shared_way_in_takes_nothing_under_the_wizard_apis_name():
    pipelines = INGRESS["service"]["pipelines"]
    assert {k: p["receivers"] for k, p in pipelines.items()} == {
        k: ["otlp/ingress"] for k in ("logs/ingress", "traces/in-ingress", "metrics/ingress")}
    for key, pipeline in pipelines.items():
        assert pipeline["processors"][:3] == ["memory_limiter", "transform/ingress", "filter/ingress"], key
    # After that it goes the way everything without a pipeline of its own does.
    for own, shared in (("logs/ingress", "logs"), ("traces/in-ingress", "traces/in"), ("metrics/ingress", "metrics")):
        assert pipelines[own]["processors"][3:] == CONFIG["service"]["pipelines"][shared]["processors"][1:]
        assert pipelines[own]["exporters"] == CONFIG["service"]["pipelines"][shared]["exporters"]
    # MLflow takes a root span's traceTag attributes over the resource's.
    naming = INGRESS["processors"]["transform/ingress"]
    assert naming["trace_statements"][1:] == [
        {"context": "span", "statements": [r'delete_matching_keys(span.attributes, "^mlflow\\.traceTag\\.")']}]
    assert naming["trace_statements"][0] == naming["log_statements"][0] == naming["metric_statements"][0]
    dropped = 'resource.attributes["service.name"] == "wizard-v2-api"'
    refused = INGRESS["processors"]["filter/ingress"]
    assert refused["logs"]["log_record"] == refused["traces"]["span"] == [dropped]
    [by_service, by_name] = refused["metrics"]["metric"]
    assert by_service == dropped
    for name in ("wizard.up", "wizard_up", ".wizard.up", " wizard/up", "wizard", "total.wizard.turns", "ratio_wizard"):
        assert _matches(by_name, name), name
    for name in ("wizards.count", "my.wizard.up", "http.server.request.duration", "totalwizard.x"):
        assert not _matches(by_name, name), name


def test_the_go_memory_limit_is_below_the_containers():
    [collector] = [m for m in yaml.safe_load_all((STACK / "base" / "otel-collector.yaml").read_text())
                   if m["kind"] == "Deployment" and m["metadata"]["name"] == "otel-collector"]
    [container] = collector["spec"]["template"]["spec"]["containers"]
    [soft] = [int(e["value"].removesuffix("MiB")) for e in container["env"] if e["name"] == "GOMEMLIMIT"]
    assert container["resources"]["limits"]["memory"] == "2Gi"
    hard = 2048
    limiter = CONFIG["processors"]["memory_limiter"]
    assert hard * limiter["limit_percentage"] / 100 < soft <= hard * 0.85
    # Between the two points the collector refuses and frees nothing by itself, so they are close together.
    assert 0 < limiter["spike_limit_percentage"] <= 5


def test_the_cluster_test_stops_when_a_namespace_is_there_already(tmp_path):
    """Nothing but the question is asked of the cluster, and nothing is built."""
    if not shutil.which("sh"):
        pytest.skip("sh is needed")
    for tool in ("kubectl", "docker"):
        (tmp_path / tool).write_text(f'#!/bin/sh\necho "{tool} $*" >> {tmp_path}/calls\necho namespace/gaik-aiops\n')
        (tmp_path / tool).chmod(0o755)
    done = subprocess.run(["sh", str(STACK / "test.sh")], env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 1 and "Nothing was changed" in done.stdout
    [call] = (tmp_path / "calls").read_text().splitlines()
    assert " get namespace gaik-aiops " in call


def test_the_cluster_test_reaches_every_way_in_that_the_stack_tests_send_to():
    ports = {r["protocols"]["http"]["endpoint"].rsplit(":", 1)[1] for r in CONFIG["receivers"].values()}
    assert ports == {"4318", "4321", "4322", "4323"}
    script = (STACK / "test.sh").read_text()
    assert set(re.findall(r"deploy/otel-collector:(\d+):\1\b", script)) == ports


def _post(metrics: list[dict]) -> int:
    body = {"resourceMetrics": [{"resource": {"attributes": []}, "scopeMetrics": [{"metrics": metrics}]}]}
    key = b64encode(b"local:wizard-install-local-only").decode()
    request = urllib.request.Request(
        "http://127.0.0.1:4323/v1/metrics", json.dumps(body).encode(),
        {"Content-Type": "application/json", "Authorization": f"Basic {key}"})
    with urllib.request.urlopen(request, timeout=5) as answer:
        return answer.status


def _series(selector: str) -> list[dict]:
    with urllib.request.urlopen(f"{PROM}/api/v1/query?query={urllib.request.quote(selector)}", timeout=5) as answer:
        return json.load(answer)["data"]["result"]


def _stack_up() -> bool:
    try:
        urllib.request.urlopen(f"{PROM}/-/ready", timeout=2)
        return _post([]) == 200
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _stack_up(), reason="compose stack not running")
def test_a_refused_metric_does_not_take_the_others_with_it():
    mark, now = secrets.token_hex(4), str(time.time_ns())
    point = {"timeUnixNano": now, "startTimeUnixNano": now, "asInt": "1"}
    exponential = {"timeUnixNano": now, "startTimeUnixNano": now, "count": "1", "sum": 1, "scale": 0, "zeroCount": "0",
                   "positive": {"offset": 0, "bucketCounts": ["1"]}}
    _post([
        {"name": f"gaik:test:{mark}", "gauge": {"dataPoints": [point]}},
        {"name": f"wizard.unit_{mark}", "unit": "a:b", "gauge": {"dataPoints": [point]}},
        {"name": "_", "unit": f"wizard_{mark}", "gauge": {"dataPoints": [point]}},
        {"name": "total", "unit": f"wizard_{mark}",
         "sum": {"aggregationTemporality": 2, "isMonotonic": True, "dataPoints": [point]}},
        {"name": f"other.{mark}", "gauge": {"dataPoints": [point]}},
        {"name": f"wizard.exp_{mark}", "exponentialHistogram": {"aggregationTemporality": 2, "dataPoints": [exponential]}},
        {"name": f"wizard.kept_{mark}", "gauge": {"dataPoints": [point]}},
    ])
    deadline = time.time() + 30
    while not (found := _series(f'{{__name__=~".*{mark}.*"}}')) and time.time() < deadline:
        time.sleep(1)
    assert {s["metric"]["__name__"] for s in found} == {f"wizard_kept_{mark}"}
