"""What the collector refuses from a sender whose key is right: names that belong to others, and too much.

The first tests read the configuration. The last one sends to the compose stack, and is skipped without it.
"""

import hashlib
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
                  '(up[^A-Za-z0-9]*$$|(otelcol|ALERTS)([^A-Za-z0-9]|$$))")')


def _matches(rule: str, name: str) -> bool:
    return bool(re.search(re.fullmatch(r'IsMatch\(name, "(.+)"\)', rule).group(1).replace("$$", "$"), name))


def test_every_metrics_pipeline_refuses_what_belongs_to_prometheus_rules():
    assert CONFIG["processors"]["filter/metrics"] == {
        "error_mode": "propagate",
        "metrics": {"metric": ['IsMatch(name, ":") or IsMatch(unit, ":")', NO_WORD, COLLECTORS_OWN,
                               "type == METRIC_DATA_TYPE_EXPONENTIAL_HISTOGRAM"],
                    "datapoint": ['time < Now() - Duration("5m") or time > Now() + Duration("1m")']}}
    pipelines = {**CONFIG["service"]["pipelines"], **INGRESS["service"]["pipelines"]}
    metrics = {k: p["processors"] for k, p in pipelines.items() if k.split("/")[0] == "metrics"}
    assert set(metrics) == {"metrics", "metrics/wizard-installs", "metrics/ingress"}
    for key, processors in metrics.items():
        assert processors[0] == "memory_limiter", key
        at = processors.index("transform/metrics")
        assert processors[at:] == ["transform/metrics", "filter/metrics", "deltatocumulative"], key
    assert "filter/wizard-metrics" in metrics["metrics/wizard-installs"]


def _text_only(attributes: str, part: str) -> str:
    return rf'replace_all_patterns({attributes}, "{part}", "\\x{{FFFD}}", "?")'


def test_spans_and_log_records_are_made_text_before_anything_counts_them():
    rules = CONFIG["processors"]["transform/text"]
    assert rules["error_mode"] == "propagate"
    for signal, contexts in (("trace_statements", ["resource", "scope", "span", "spanevent"]),
                             ("log_statements", ["resource", "scope", "log"])):
        assert [g["context"] for g in rules[signal]] == contexts
        for group in rules[signal]:
            on_attributes = [s for s in group["statements"] if f"{group['context']}.attributes" in s]
            assert on_attributes[0].startswith(f"flatten({group['context']}.attributes) where "), group
            for part in ("key", "value"):
                assert _text_only(f"{group['context']}.attributes", part) in group["statements"], (signal, group)
    openbao = yaml.safe_load((DEPLOY / "compose" / "openbao" / "otel-collector.openbao.yaml").read_text())
    pipelines = {k: p for c in (CONFIG, INGRESS, openbao) for k, p in c["service"]["pipelines"].items()}
    counted = {k: p["processors"] for k, p in pipelines.items() if {"count", "spanmetrics"} & set(p.get("exporters", []))}
    assert set(counted) == {"logs", "logs/wizard-installs", "logs/ingress", "logs/openbao", "traces"}
    # It can change an attribute's name, so it comes before every rule that goes by one: first at each way in.
    ways = {k: p["processors"] for k, p in pipelines.items() if k.startswith(("logs", "traces/in")) and k != "logs/openbao"}
    assert len(ways) == 8
    for key, processors in ways.items():
        assert processors[:2] == ["memory_limiter", "transform/text"], key


def test_a_list_laid_out_flat_does_not_get_past_the_rules_that_go_by_name():
    """enduser.id as a list becomes enduser.id.0, which no later rule would drop or hash."""
    rules = CONFIG["processors"]["transform/text"]
    groups = [g for signal in ("trace_statements", "log_statements") for g in rules[signal]
              if g["context"] in ("span", "spanevent", "log")]
    assert len(groups) == 3
    # Every whole name that a later step drops or hashes, read from those steps themselves.
    later = json.dumps([CONFIG["processors"][p] for p in ("transform/privacy", "transform/text-drop")])
    names = {n for found in re.findall(r'attributes, \\"\^([^"]+?)\$\$\\"\)', later) for n in _spelled_out(found)}
    assert {"enduser.id", "mlflow.spanInputs", "gen_ai.output.messages", "gaik.file.name"} <= names
    for group in groups:
        attributes = f"{group['context']}.attributes"
        at = next(i for i, s in enumerate(group["statements"]) if s.startswith(f"flatten({attributes})"))
        taken = re.fullmatch(rf'delete_matching_keys\({attributes}, "(.+)"\)', group["statements"][at + 1]).group(1)
        taken = taken.replace("\\\\", "\\")
        for name in names:
            assert re.search(taken, f"{name}.0") and not re.search(taken, name), (group["context"], name)


def _spelled_out(pattern: str) -> list[str]:
    """The names a pattern such as gaik\\.file\\.(content|name) stands for."""
    pattern = re.sub(r"\\+\.", ".", pattern)
    choice = re.search(r"\(([^()]*)\)", pattern)
    if not choice:
        return [pattern]
    return [n for c in choice.group(1).split("|") for n in _spelled_out(pattern[:choice.start()] + c + pattern[choice.end():])]


def test_a_label_prometheus_sets_itself_is_taken_off():
    rules = CONFIG["processors"]["transform/metrics"]
    assert rules["error_mode"] == "propagate"
    [resource, points] = rules["metric_statements"]
    assert resource["context"] == "resource" and points["context"] == "datapoint"
    assert resource["statements"] == ['delete_matching_keys(resource.attributes, "^$$")',
                                      _text_only("resource.attributes", "value")]
    # A label that Prometheus writes on one kind of metric tells the series of the others apart.
    [statement, *of_one_kind, text] = points["statements"]
    assert of_one_kind == [
        'delete_matching_keys(datapoint.attributes, "^le$$") where metric.type == METRIC_DATA_TYPE_HISTOGRAM',
        'delete_matching_keys(datapoint.attributes, "^quantile$$") where metric.type == METRIC_DATA_TYPE_SUMMARY']
    assert text == _text_only("datapoint.attributes", "value")
    pattern = re.fullmatch(r'delete_matching_keys\(datapoint\.attributes, "(.+)"\)', statement).group(1).replace("$$", "$")
    for taken in ("", "__name__", "..name..", "-_name_-"):
        assert re.search(pattern, taken), taken
    for kept in ("le", "quantile", "name", "_name_", "a__name__", "http.route", "gaik.event.class"):
        assert not re.search(pattern, kept), kept


def test_points_that_are_let_in_fit_in_the_time_prometheus_takes():
    window = yaml.safe_load((DEPLOY / "compose" / "prometheus" / "prometheus.yml").read_text())
    window = int(window["storage"]["tsdb"]["out_of_order_time_window"].removesuffix("m"))
    [rule] = CONFIG["processors"]["filter/metrics"]["metrics"]["datapoint"]
    behind, ahead = (int(m) for m in re.findall(r'Duration\("(\d+)m"\)', rule))
    # The newest point let in and the oldest one, and time for the oldest to wait in the queue.
    assert behind + ahead < window


def test_a_name_is_judged_as_prometheus_stores_it():
    """Prometheus leaves out signs at the beginning, and puts the words total and ratio at the end."""
    for name in ("", "_", "total", "ratio", ".total.", "total.ratio", "total total"):
        assert _matches(NO_WORD, name), name
    for name in ("up", ".up", "total.up", "up_", "otelcol", "otelcol_exporter_queue_size", "total.otelcol.x", "ALERTS",
                 "ALERTS_FOR_STATE", ".ALERTS"):
        assert _matches(COLLECTORS_OWN, name), name
    for name in ("wizard.up", "upload.count", "up.time", "total.count", "totals", "otelcollector.x", "http.up", "alerts",
                 "ALERTSx"):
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


def test_the_shared_way_in_takes_nothing_under_the_wizard_apis_or_the_toolkits_name():
    pipelines = INGRESS["service"]["pipelines"]
    assert {k: p["receivers"] for k, p in pipelines.items()} == {
        k: ["otlp/ingress"] for k in ("logs/ingress", "traces/in-ingress", "metrics/ingress")}
    for key, pipeline in pipelines.items():
        own_steps = [p for p in pipeline["processors"] if p != "transform/text"]
        assert own_steps[:3] == ["memory_limiter", "transform/ingress", "filter/ingress"], key
    # After that it goes the way everything without a pipeline of its own does.
    for own, shared in (("logs/ingress", "logs"), ("traces/in-ingress", "traces/in"), ("metrics/ingress", "metrics")):
        added = ("transform/ingress", "filter/ingress")
        assert [p for p in pipelines[own]["processors"] if p not in added] == CONFIG["service"]["pipelines"][shared]["processors"]
        assert pipelines[own]["exporters"] == CONFIG["service"]["pipelines"][shared]["exporters"]
    # MLflow takes a root span's traceTag attributes over the resource's.
    naming = INGRESS["processors"]["transform/ingress"]
    [spans] = naming["trace_statements"][1:]
    assert spans["context"] == "span"
    assert spans["statements"][0] == r'delete_matching_keys(span.attributes, "^mlflow\\.traceTag\\.")'
    # MLflow keeps a trace by its id alone, so an id from here is made one of this way in's own, and a log
    # record's in the same way.
    [records] = naming["log_statements"][1:]
    assert records["context"] == "log"
    own_name, log_id = records["statements"]
    taken = re.fullmatch(r'delete_matching_keys\(log.attributes, "(.+)"\)', own_name).group(1).replace("$$", "$")
    for key in ("service.name", "service_name", "deployment.environment.name", "deployment.environment"):
        assert re.search(taken, key), key
    assert not re.search(taken, "service.version")
    [span_id] = spans["statements"][1:]
    assert span_id == ('set(span.trace_id.string, Substring(SHA256(Concat(["shared-way-in", span.trace_id.string], ":")), '
                       '0, 32))')
    assert log_id.split(" where ")[0] == span_id.replace("span.", "log.")
    assert naming["trace_statements"][0] == naming["log_statements"][0] == naming["metric_statements"][0]
    dropped = " or ".join(f'resource.attributes["service.name"] == "{n}"' for n in ("wizard-v2-api", "gaik-toolkit"))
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
    assert " get namespace gaik-aiops aiops-producer-test aiops-outsider-test " in call


def test_no_sender_shares_a_batch_with_another_key():
    """MLflow and Prometheus take a request whole or not at all, so senders are kept apart."""
    pipelines = {**CONFIG["service"]["pipelines"], **INGRESS["service"]["pipelines"]}
    assert CONFIG["processors"]["batch/sender"] == {"metadata_keys": ["authorization"]}
    batching = {k: [p for p in v["processors"] if p.split("/")[0] == "batch"] for k, v in pipelines.items()}
    assert batching["traces"] == ["batch/sender"]
    assert not [k for k, found in batching.items() if found and k.startswith(("metrics", "traces/"))]
    # A receiver that asks for a key has to pass it on, or the batches cannot be told apart.
    for name, receiver in {**CONFIG["receivers"], **INGRESS["receivers"]}.items():
        http = receiver["protocols"]["http"]
        assert http.get("include_metadata", False) == ("auth" in http), name


def test_a_quiet_series_is_forgotten_only_after_the_dashboards_day():
    kept = CONFIG["connectors"]["spanmetrics"]["metrics_expiration"]
    assert 24 < int(kept.removesuffix("h")) <= 48


def test_the_cluster_test_reaches_every_way_in_that_the_stack_tests_send_to():
    ports = {r["protocols"]["http"]["endpoint"].rsplit(":", 1)[1] for r in CONFIG["receivers"].values()}
    assert ports == {"4318", "4321", "4322", "4323"}
    script = (STACK / "test.sh").read_text()
    assert set(re.findall(r"deploy/otel-collector:(\d+):\1\b", script)) == ports


CUT, NOT_TEXT = "cut-in-half", b"cut\xe2\x82"


def _post(metrics: list[dict]) -> int:
    return _send("metrics", {"resourceMetrics": [
        {"resource": {"attributes": []}, "scopeMetrics": [{"metrics": metrics}]}]})


def _send(kind: str, body: dict, port: int = 4323) -> int:
    key = f"Basic {b64encode(b'local:wizard-install-local-only').decode()}" if port == 4323 else ""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/{kind}", json.dumps(body).encode().replace(CUT.encode(), NOT_TEXT),
        {"Content-Type": "application/json", "Authorization": key})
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


@pytest.mark.skipif(not _stack_up(), reason="compose stack not running")
def test_an_odd_point_does_not_hold_up_the_others():
    mark, now = secrets.token_hex(4), time.time_ns()

    def point(minutes: float = 0, *labels: str) -> dict:
        at = str(now + int(minutes * 60e9))
        return {"timeUnixNano": at, "startTimeUnixNano": at,
                "attributes": [{"key": k, "value": {"stringValue": "x"}} for k in labels]}

    def histogram(name: str, *labels: str) -> dict:
        counts = {"count": "1", "sum": 1, "bucketCounts": ["1", "0"], "explicitBounds": [1]}
        return {"name": f"wizard.{name}_{mark}",
                "histogram": {"aggregationTemporality": 2, "dataPoints": [{**point(0, *labels), **counts}]}}

    def gauge(name: str, minutes: float = 0, *labels: str) -> dict:
        return {"name": f"wizard.{name}_{mark}", "gauge": {"dataPoints": [{**point(minutes, *labels), "asInt": "1"}]}}

    _post([histogram("le", "le"), histogram("name", "__name__", "kept"), gauge("empty", 0, "", "kept"),
           gauge("old", -8), gauge("ahead", 3), gauge("late", -4), gauge("good")])
    names = {f"wizard_{n}_{mark}" for n in ("empty", "late", "good")}
    names |= {f"wizard_{n}_{mark}_{part}" for n in ("le", "name") for part in ("bucket", "count", "sum")}
    deadline = time.time() + 30
    while time.time() < deadline:
        found = _series(f'{{__name__=~"wizard_.*{mark}.*"}}[20m]')
        if {s["metric"]["__name__"] for s in found} >= names:
            break
        time.sleep(1)
    assert {s["metric"]["__name__"] for s in found} == names
    for series in found:
        labels = series["metric"]
        assert ("le" in labels) == labels["__name__"].endswith("_bucket"), labels
        assert labels.get("le") != "x" and ("kept" in labels) == ("_name_" in labels["__name__"] or "empty" in labels["__name__"])


@pytest.mark.skipif(not _stack_up(), reason="compose stack not running")
def test_series_told_apart_by_a_label_named_le_are_all_kept():
    mark, now = secrets.token_hex(4), str(time.time_ns())
    _post([{"name": f"wizard.sizes_{mark}", "gauge": {"dataPoints": [
        {"timeUnixNano": now, "asInt": value, "attributes": [{"key": "le", "value": {"stringValue": value}}]}
        for value in ("1", "5")]}}])
    deadline = time.time() + 30
    while len(found := _series(f"wizard_sizes_{mark}")) < 2 and time.time() < deadline:
        time.sleep(1)
    assert {s["metric"]["le"]: s["value"][1] for s in found} == {"1": "1", "5": "5"}


@pytest.mark.skipif(not _stack_up(), reason="compose stack not running")
def test_a_value_that_is_not_text_does_not_hold_up_the_others():
    mark, now = secrets.token_hex(4), time.time_ns()
    odd = [{"key": "mark", "value": {"stringValue": mark}}, {"key": "odd", "value": {"stringValue": CUT}},
           {"key": "list", "value": {"arrayValue": {"values": [{"stringValue": CUT}]}}}]
    times = {"startTimeUnixNano": str(now - 10**8), "endTimeUnixNano": str(now)}
    trace = secrets.token_hex(16)
    _send("traces", {"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": [
        {"traceId": secrets.token_hex(16), "spanId": secrets.token_hex(8), "name": f"{mark} {CUT}", "attributes": odd, **times},
        {"traceId": trace, "spanId": secrets.token_hex(8), "name": f"{mark} good", **times}]}]}]})
    _post([{"name": f"wizard.odd_{mark}", "gauge": {"dataPoints": [
              {"timeUnixNano": str(now), "asInt": "1", "attributes": odd[:2]}]}},
           {"name": f"wizard.good_{mark}", "gauge": {"dataPoints": [{"timeUnixNano": str(now), "asInt": "1"}]}}])
    names = {f"wizard_odd_{mark}", f"wizard_good_{mark}"}
    deadline = time.time() + 30
    while time.time() < deadline:
        found = _series(f'{{__name__=~"wizard_.*_{mark}"}}')
        spans = _series(f'{{__name__=~"traces_span_metrics_calls.*", span_name=~"{mark}.*"}}')
        if {s["metric"]["__name__"] for s in found} == names and len(spans) == 2:
            break
        time.sleep(1)
    assert {s["metric"]["__name__"]: s["metric"].get("odd") for s in found} == {
        f"wizard_odd_{mark}": "cut??", f"wizard_good_{mark}": None}
    assert {s["metric"]["span_name"] for s in spans} == {f"{mark} cut??", f"{mark} good"}
    # The span sent along with it is stored in MLflow too, under the install's own id.
    own = hashlib.sha256(f"wizard-install:local:{trace}".encode()).hexdigest()[:32]
    while True:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:5000/api/3.0/mlflow/traces/get?trace_id=tr-{own}", timeout=5)
            break
        except urllib.error.HTTPError:
            assert time.time() < deadline + 15, "the good trace did not reach MLflow"
            time.sleep(1)


@pytest.mark.skipif(not _stack_up(), reason="compose stack not running")
def test_two_values_for_one_time_do_not_hold_up_another_sender():
    mark = secrets.token_hex(4)

    def gauge(name: str, value: str, now: str) -> dict:
        return {"name": name, "gauge": {"dataPoints": [{"timeUnixNano": now, "asInt": value}]}}

    names = {f"other_{mark}_{n}" for n in range(5)}
    for n in range(5):
        now = str(time.time_ns())
        for value in ("1", "2"):
            try:
                _post([gauge(f"wizard.twice_{mark}_{n}", value, now)])
            except urllib.error.HTTPError as refused:  # the sender itself may be told
                assert refused.code < 500 or refused.code == 503
        body = {"resourceMetrics": [{"resource": {"attributes": []}, "scopeMetrics": [
            {"metrics": [gauge(f"other.{mark}_{n}", "1", now)]}]}]}
        assert _send("metrics", body, port=4318) == 200
    deadline = time.time() + 30
    while time.time() < deadline:
        found = {s["metric"]["__name__"] for s in _series(f'{{__name__=~"other_{mark}.*"}}')}
        if found == names:
            break
        time.sleep(1)
    assert found == names
