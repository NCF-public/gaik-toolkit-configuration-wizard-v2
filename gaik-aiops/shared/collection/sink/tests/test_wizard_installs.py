"""Each wizard install sends with a key of its own, and the collector writes the install's name.

The tests read the configuration, and run the script that keeps the keys against a stand-in for oc.
"""

import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[4] / "deploy"
STACK = DEPLOY / "k8s" / "stack"
RAHTI = STACK / "overlays" / "rahti"
RECEIVER = "otlp/wizard-installs"
NAMING = ["transform/wizard-install", "resource/wizard-install"]
IDS = "transform/wizard-install-ids"
CONFIG = yaml.safe_load((DEPLOY / "compose" / "otel-collector.yaml").read_text())


def test_the_way_in_asks_for_an_installs_name_and_key():
    receiver = CONFIG["receivers"][RECEIVER]["protocols"]
    assert list(receiver) == ["http"]
    assert receiver["http"]["auth"] == {"authenticator": "basicauth/wizard-installs"}
    assert CONFIG["extensions"]["basicauth/wizard-installs"] == {
        "htpasswd": {"inline": "${env:OTLP_WIZARD_INSTALLS}\n"}}
    assert "basicauth/wizard-installs" in CONFIG["service"]["extensions"]
    # Nobody else's way in takes these keys.
    assert [k for k, r in CONFIG["receivers"].items() if "basicauth" in json.dumps(r)] == [RECEIVER]


def test_everything_from_an_install_is_named_before_anything_else_reads_it():
    pipelines = CONFIG["service"]["pipelines"]
    takers = {key: p for key, p in pipelines.items() if RECEIVER in p["receivers"]}
    assert set(takers) == {"logs/wizard-installs", "traces/in-wizard-installs", "metrics/wizard-installs"}
    for key, pipeline in takers.items():
        assert pipeline["receivers"] == [RECEIVER], key
        # A metric has no trace id; a trace and a log record get theirs right after the name it is made from.
        first = NAMING if key == "metrics/wizard-installs" else ["transform/text", *NAMING, IDS]
        first = ["memory_limiter", *first]
        assert pipeline["processors"][:len(first)] == first, key
    # Then the wizard API's text is kept where it belongs, and a rating's comment is checked again.
    assert takers["traces/in-wizard-installs"]["processors"][5:] == [
        "transform/text-wizard-api", "transform/rating-comment"]
    for kind in ("logs", "metrics"):
        # An install's metrics are also held to a list of names of their own (test_collector_guards.py).
        own = (*NAMING, IDS, "filter/wizard-metrics")
        after = [p for p in takers[f"{kind}/wizard-installs"]["processors"] if p not in own]
        assert after == pipelines[kind]["processors"]
        assert takers[f"{kind}/wizard-installs"]["exporters"] == pipelines[kind]["exporters"]
    # And no other way in gets an install's name.
    assert not [k for k, p in pipelines.items() if k not in takers and {*NAMING, IDS} & set(p.get("processors", []))]


def test_the_name_comes_from_the_key_and_the_senders_own_is_taken_off():
    assert CONFIG["processors"]["resource/wizard-install"] == {"attributes": [
        {"key": "deployment.environment.name", "from_context": "auth.username", "action": "upsert"}]}
    naming = CONFIG["processors"]["transform/wizard-install"]
    assert naming["error_mode"] == "propagate"
    patterns = set()
    for signal in ("log_statements", "trace_statements", "metric_statements"):
        delete, name = naming[signal][0]["statements"]
        assert naming[signal][0]["context"] == "resource"
        assert name == 'set(resource.attributes["service.name"], "wizard-v2-api")'
        patterns.add(re.fullmatch(r'delete_matching_keys\(resource\.attributes, "(.+)"\)', delete).group(1))
    # Prometheus takes a data point's attribute over the resource's, so the same names go there too.
    [points] = naming["metric_statements"][1:]
    assert points["context"] == "datapoint"
    patterns.add(re.fullmatch(r'delete_matching_keys\(datapoint\.attributes, "(.+)"\)', *points["statements"]).group(1))
    # The sink stores a log record's own attributes too.
    [records] = naming["log_statements"][1:]
    assert records["context"] == "log"
    patterns.add(re.fullmatch(r'delete_matching_keys\(log\.attributes, "(.+)"\)', *records["statements"]).group(1))
    # MLflow takes a root span's traceTag attributes over the resource's.
    assert naming["trace_statements"][1:] == [
        {"context": "span", "statements": [r'delete_matching_keys(span.attributes, "^mlflow\\.traceTag\\.")']}]
    [pattern] = patterns
    pattern = pattern.replace("$$", "$")
    for taken in ("service.name", "service_name", "service-name", "deployment.environment.name",
                  "deployment_environment_name", "deployment..environment/name", "deployment.environment"):
        assert re.search(pattern, taken), taken
    for kept in ("service.version", "service.instance.id", "deployment.environment.names", "http.route"):
        assert not re.search(pattern, kept), kept


def test_an_installs_trace_ids_are_its_own_in_traces_and_in_logs_alike():
    ids = CONFIG["processors"][IDS]
    assert ids["error_mode"] == "propagate"
    made = {}
    for signal, context in (("trace_statements", "span"), ("log_statements", "log")):
        [group] = ids[signal]
        assert group["context"] == context
        [statement] = group["statements"]
        made[context] = statement.split(" where ")[0].replace(f"{context}.", "record.")
    assert made["span"] == made["log"]
    assert 'Concat(["wizard-install", resource.attributes["deployment.environment.name"], ' in made["span"]


def test_the_public_address_reaches_this_receiver_and_nothing_else():
    route, policy = yaml.safe_load_all((RAHTI / "otlp-wizard-installs.yaml").read_text())
    [service] = [m for m in yaml.safe_load_all((STACK / "base" / "otel-collector.yaml").read_text())
                 if m["kind"] == "Service"]
    port = int(CONFIG["receivers"][RECEIVER]["protocols"]["http"]["endpoint"].rsplit(":", 1)[1])
    assert {p["name"]: p["targetPort"] for p in service["spec"]["ports"]}[route["spec"]["port"]["targetPort"]] == port
    assert route["spec"]["tls"] == {"termination": "edge", "insecureEdgeTerminationPolicy": "None"}
    [rule] = policy["spec"]["ingress"]
    assert rule == {
        "from": [{"namespaceSelector": {"matchLabels": {"policy-group.network.openshift.io/ingress": ""}}}],
        "ports": [{"protocol": "TCP", "port": port}]}
    assert "otlp-wizard-installs.yaml" in yaml.safe_load((RAHTI / "kustomization.yaml").read_text())["resources"]


# Holds one Secret's lines in a file, as oc would on the server, and refuses an outdated replace.
OC = """#!/usr/bin/env bash
set -eu
case "$1" in
  project) echo gaik-aiops ;;
  get) [ -s "$STORE" ] || exit 1; echo "$(cat "$STORE.version") $(cat "$STORE")" ;;
  replace)
    manifest="$(cat)"
    case "$manifest" in *"resourceVersion: \\"$(cat "$STORE.version")\\""*) ;; *) exit 1 ;; esac
    printf '%s' "$manifest" | sed -n 's/^  installs: //p' | tr -d '\\n' > "$STORE"
    echo 8 > "$STORE.version" ;;
  create) cat >> "$STORE.created" ;;
  *) exit 9 ;;
esac
"""


@pytest.fixture
def keys(tmp_path):
    if not shutil.which("bash") or not shutil.which("openssl"):
        pytest.skip("bash and openssl are needed")
    (tmp_path / "oc").write_text(OC)
    (tmp_path / "oc").chmod(0o755)
    store = tmp_path / "store"
    (tmp_path / "store.version").write_text("7\n")

    def run(*args, script="wizard-install-keys.sh", **more):
        env = {**os.environ, **more, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STORE": str(store), "NAMESPACE": "gaik-aiops"}
        return subprocess.run(["bash", str(RAHTI / script), *args],
                              env=env, capture_output=True, text=True, timeout=30)

    run.bin = tmp_path
    run.write = lambda text: store.write_text(base64.b64encode(text.encode()).decode())
    run.read = lambda: dict(line.split(":") for line in base64.b64decode(store.read_text()).decode().splitlines())
    run.write("s4:aaa\nstaging:bbb\n")
    return run


def test_an_install_is_added_changed_and_removed_without_touching_the_others(keys):
    added = keys("add", "hackathon-azure")
    assert added.returncode == 0, added.stderr
    after = keys.read()
    assert {**after, "hackathon-azure": ""} == {"s4": "aaa", "staging": "bbb", "hackathon-azure": ""}
    assert re.fullmatch("[0-9a-f]{64}", after["hackathon-azure"])
    assert after["hackathon-azure"] not in added.stdout + added.stderr
    assert keys("list").stdout.split() == ["s4", "staging", "hackathon-azure"]
    assert keys("rotate", "staging").returncode == 0
    assert keys.read()["staging"] != "bbb" and keys.read()["s4"] == "aaa"
    assert keys("remove", "staging").returncode == 0
    assert set(keys.read()) == {"s4", "hackathon-azure"}


def test_the_header_is_what_the_collector_asks_for(keys):
    # A key whose base64 has all three characters that a header variable needs encoded.
    keys.write("s4:?>?>~~?\n")
    out = keys("header", "s4").stdout
    assert not set("+/ ") & set(out) and out.count("=") == 1
    name, _, value = out.partition("=")
    assert name == "Authorization"
    scheme, credentials = unquote(value).split(" ")
    assert scheme == "Basic" and base64.b64decode(credentials) == b"s4:?>?>~~?"


@pytest.mark.parametrize("args", [("add", "s4"), ("rotate", "nobody"), ("remove", "nobody"), ("header", "nobody"),
                                  ("add", "a:b"), ("add", "Upper"), ("add", ""), ("add", "unknown"), ("add",), ("other", "s4"), ()])
def test_a_wrong_request_changes_nothing(keys, args):
    before = keys.read()
    result = keys(*args)
    assert result.returncode != 0 and result.stderr and not result.stdout
    assert keys.read() == before


def test_the_history_keys_are_kept_by_the_same_script(keys):
    changed = keys("rotate", "s4", SECRET="aiops-session-history")
    assert changed.returncode == 0, changed.stderr
    assert "deployment/session-history" in changed.stdout and "otel-collector" not in changed.stdout
    other = keys("rotate", "s4", SECRET="aiops-db")
    assert other.returncode != 0 and not other.stdout


def test_the_history_service_has_its_own_key_and_public_address():
    [service, deployment] = yaml.safe_load_all((STACK / "base" / "session-history.yaml").read_text())
    [port] = service["spec"]["ports"]
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    secrets = [e["valueFrom"]["secretKeyRef"]["name"] for e in container["env"] if "valueFrom" in e]
    assert secrets == ["aiops-session-history"]
    assert container["ports"] == [{"containerPort": port["targetPort"]}]
    route, policy = yaml.safe_load_all((RAHTI / "session-history.yaml").read_text())
    assert route["spec"]["port"]["targetPort"] == port["name"]
    assert route["spec"]["tls"] == {"termination": "edge", "insecureEdgeTerminationPolicy": "None"}
    assert policy["spec"]["podSelector"]["matchLabels"] == service["spec"]["selector"]
    assert policy["spec"]["ingress"][0]["ports"] == [{"protocol": "TCP", "port": port["targetPort"]}]


def test_the_last_install_is_not_removed(keys):
    keys.write("s4:aaa\n")
    assert keys("remove", "s4").returncode != 0
    assert keys.read() == {"s4": "aaa"}


def _failing_openssl(folder: Path, when: str) -> None:
    """An openssl that fails when the shell condition holds; $calls counts the calls, this one included."""
    stand_in = folder / "openssl"
    stand_in.write_text(f"""#!/bin/sh
echo call >> {folder}/calls
calls=$(wc -l < {folder}/calls)
if {when}; then exit 1; fi
exec {shutil.which("openssl")} "$@"
""")
    stand_in.chmod(0o755)


@pytest.mark.parametrize("action,name", [("add", "new"), ("rotate", "s4")])
@pytest.mark.parametrize("failing", ["rand -hex 32", "base64 -A"])
def test_a_key_that_could_not_be_made_changes_nothing(keys, action, name, failing):
    before = keys.read()
    _failing_openssl(keys.bin, f'[ "$*" = "{failing}" ]')
    assert keys(action, name).returncode != 0
    assert keys.read() == before


def test_no_secret_is_created_with_an_empty_value(keys):
    (keys.bin / "store").write_text("")  # No Secret is there yet.
    created = keys.bin / "store.created"
    assert keys(script="create-secrets.sh").returncode == 0
    assert "aiops-otlp-wizard-installs" in created.read_text()
    calls = (len(re.findall(r'"[0-9a-f]{48,}"', created.read_text())) + 2)  # The installs' line holds two.
    for call in range(1, calls + 1):
        created.write_text("")
        (keys.bin / "calls").write_text("")
        _failing_openssl(keys.bin, f'[ "$calls" -eq {call} ]')
        assert keys(script="create-secrets.sh").returncode != 0, call
        assert not re.search(r'""|:\\n', created.read_text()), call
