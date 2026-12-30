"""One pseudonym per user across destinations, and the two collector configs kept in step.

The collector pseudonymises once, before branching, so an audit row in Postgres and a trace in MLflow
carry the same pseudonym for the same identity. The stack test is skipped when the stack is
not running; the config test always runs.
"""

import json
import re
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path

import psycopg
import pytest
import yaml

OTLP = "http://127.0.0.1:4318"
MLFLOW = "http://127.0.0.1:5000"
READER = "host=127.0.0.1 port=55432 dbname=observability user=collection_reader password=reader-local-only"
COMPOSE = Path(__file__).resolve().parents[4] / "deploy" / "compose"


def _privacy_statements(path: Path, key_source: str) -> list[str]:
    text = path.read_text()
    block = text[text.index("  transform/privacy:"):]
    # Up to the next processor, whose name may hold a hyphen.
    block = block[: re.search(r"\n  [a-z][\w/-]*:\n", block[1:]).start() + 1]
    lines = [line.strip() for line in block.splitlines() if line.strip().startswith(("- set", "- delete", "- replace"))]
    return [line.replace(key_source, "<key>") for line in lines]


def test_the_openbao_overlay_differs_from_the_base_only_in_the_key_source():
    base = _privacy_statements(COMPOSE / "otel-collector.yaml", "${env:PSEUDONYM_KEY}")
    vault = _privacy_statements(COMPOSE / "openbao" / "otel-collector.openbao.yaml", "${file:/run/bao/pseudonym_key}")
    assert base and base == vault


TEXT = r'delete_matching_keys(span.attributes, "^mlflow\\.span(Inputs|Outputs)$$")'
REQUEST_NAME = r'delete_matching_keys(span.attributes, "^gaik\\.request\\.name$$")'
WIZARD_API = ' where resource.attributes["service.name"] != "wizard-v2-api"'
FILE_TEXT = r'delete_matching_keys(span.attributes, "^gaik\\.file\\.(content|name)$$")'
WIZARD_API_FILE_SPAN = ' where resource.attributes["service.name"] != "wizard-v2-api" or span.name != "wizard.file"'
RATING_COMMENT = r'delete_matching_keys(span.attributes, "^gaik\\.rating\\.comment$$")'
WIZARD_API_RATING_SPAN = ' where resource.attributes["service.name"] != "wizard-v2-api" or span.name != "wizard.rating"'
WIZARD_API_SPANS = (' where resource.attributes["service.name"] != "wizard-v2-api"'
                    ' or (span.name != "wizard.turn" and span.name != "wizard.thinking"'
                    ' and span.name != "POST /sessions/{session_id}/chat")')


def test_content_is_dropped_for_every_producer_but_the_wizard_apis_span_inputs_and_outputs():
    statements = _privacy_statements(COMPOSE / "otel-collector.yaml", "${env:PSEUDONYM_KEY}")
    content = [s for s in statements if s.startswith("- delete_matching_keys(")]
    # The gen_ai content rules have no exception, on spans and on span events.
    for context in ("span", "spanevent"):
        for pattern in (r'"^gen_ai\\.(input|output)\\.messages$$"', r'"^gen_ai\\.(prompt|completion)"'):
            assert f"- delete_matching_keys({context}.attributes, {pattern})" in content, (context, pattern)
    # On span events nothing is excepted, the wizard API's span inputs and outputs neither.
    assert r'- delete_matching_keys(spanevent.attributes, "^mlflow\\.span(Inputs|Outputs)$$")' in content
    # No privacy rule has an exception. Span inputs and outputs on a span are decided where a trace
    # comes in: dropped by the shared ways in, kept by the wizard API's own on its chat and reasoning spans.
    assert [s for s in content if " where " in s] == []
    processors = yaml.safe_load((COMPOSE / "otel-collector.yaml").read_text())["processors"]
    for name, statements in (("transform/text-drop", [TEXT, REQUEST_NAME, FILE_TEXT, RATING_COMMENT]),
                             ("transform/text-wizard-api", [TEXT + WIZARD_API_SPANS, REQUEST_NAME + WIZARD_API,
                                                            FILE_TEXT + WIZARD_API_FILE_SPAN,
                                                            RATING_COMMENT + WIZARD_API_RATING_SPAN])):
        assert processors[name] == {
            "error_mode": "propagate",
            "trace_statements": [{"context": "span", "statements": statements}],
        }, name


def test_the_session_id_is_pseudonymised_before_it_names_the_mlflow_session():
    base = (COMPOSE / "otel-collector.yaml").read_text()
    statements = _privacy_statements(COMPOSE / "otel-collector.yaml", "${env:PSEUDONYM_KEY}")
    # Every name MLflow reads a session from, on spans and on logs.
    for context in ("span", "log"):
        for name in ("gaik.session.id", "session.id", "gen_ai.conversation.id"):
            # Hashed apart, every occurrence of the raw value removed, the hash written back once.
            pattern = name.replace(".", r"\\.")
            steps = [
                f'- set({context}.cache["{name}"], SHA256(Concat(["<key>", "session:", {context}.attributes["{name}"]], "")))'
                f' where {context}.attributes["{name}"] != nil',
                f'- delete_matching_keys({context}.attributes, "^{pattern}$$")',
                f'- set({context}.attributes["{name}"], {context}.cache["{name}"]) where {context}.cache["{name}"] != nil',
            ]
            first = statements.index(steps[0])
            assert statements[first:first + 3] == steps, (context, name)
    # The copy to session.id runs after the privacy processor, so it copies the pseudonym.
    assert "processors: [transform/privacy, transform/session, batch/sender]" in base
    # The overlay overrides transform/privacy only; the session rule lives in the base config.
    assert "transform/session" not in (COMPOSE / "openbao" / "otel-collector.openbao.yaml").read_text()


RAHTI_INGRESS = COMPOSE.parent / "k8s" / "stack" / "overlays" / "rahti" / "otlp-ingress-collector.yaml"
OVERLAYS = (COMPOSE / "openbao" / "otel-collector.openbao.yaml", RAHTI_INGRESS)


def _merged(*paths: Path) -> dict:
    """The files as the collector reads them one after another: maps merge, lists are replaced."""
    def merge(under: dict, over: dict) -> dict:
        out = dict(under)
        for key, value in over.items():
            out[key] = merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
        return out

    config: dict = {}
    for path in paths:
        config = merge(config, yaml.safe_load(path.read_text()))
    return config


def _configs() -> list[tuple[str, dict]]:
    base = COMPOSE / "otel-collector.yaml"
    return [("base", _merged(base)), *((overlay.name, _merged(base, overlay)) for overlay in OVERLAYS)]

def _text_statements(config: dict) -> dict[str, list[str]]:
    """Every statement on a span's inputs and outputs, by the processor that holds it, whatever its name."""
    found: dict[str, list[str]] = {}
    for name, processor in config["processors"].items():
        for group in (processor or {}).get("trace_statements", []):
            for statement in group["statements"] if group.get("context") == "span" else []:
                if "Inputs" in statement or "Outputs" in statement:
                    found.setdefault(name, []).append(statement)
    return found


# A message of the system as a statement writes it, a string of JSON: before and after its content.
SYSTEM_SAYS = r'"{\"messages\":[{\"role\":\"system\",\"content\":\"'
SAID = r'\"}]}"'
NAMED = (' where IsRootSpan() and span.attributes["mlflow.span%s"] == nil'
         ' and IsMatch(span.attributes["gaik.request.name"], "^[A-Za-z][A-Za-z ,]{1,59}$$")')
STATUS = 'span.attributes["http.response.status_code"]'
# What a request did, where it has no text: a name of letters, spaces and commas, and one of three words.
# None of them copies a span's text, and none writes over text that is there.
SHOWN_REQUEST_NAME = [
    f'set(span.attributes["mlflow.spanInputs"], Concat([{SYSTEM_SAYS}", span.attributes["gaik.request.name"], "{SAID}], ""))'
    + NAMED % "Inputs",
    *(f'set(span.attributes["mlflow.spanOutputs"], {SYSTEM_SAYS}{word}{SAID})' + NAMED % "Outputs"
      + f" and {STATUS} != nil and {ended}"
      for word, ended in (("Done", f"{STATUS} < 400"),
                          ("Refused", f"{STATUS} >= 400 and {STATUS} < 500"),
                          ("Failed", f"{STATUS} >= 500"))),
]


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_only_the_wizard_apis_own_way_in_keeps_text(name, config):
    pipelines = config["service"]["pipelines"]
    # Two processors take text off a span's inputs and outputs, and one of them has an exception. A third
    # writes there, only where there is nothing, and only the name of what the request did. And what lists and
    # maps under these names become when they are laid out flat is removed (test_collector_guards.py).
    [flat] = [s for s in config["processors"]["transform/text"]["trace_statements"][2]["statements"]
              if s.startswith("delete_matching_keys(span.attributes, ")]
    assert _text_statements(config) == {
        "transform/text": [flat],
        "transform/text-drop": [TEXT],
        "transform/text-wizard-api": [TEXT + WIZARD_API_SPANS],
        "transform/session": SHOWN_REQUEST_NAME,
    }
    # The traces pipeline takes only what an entry pipeline has been through.
    assert pipelines["traces"]["receivers"] == ["forward/traces"]
    entries = {key: p for key, p in pipelines.items() if "forward/traces" in p.get("exporters", [])}
    # Rahti's shared way in has a pipeline of its own too.
    shared = {"traces/in-ingress"} & set(entries)
    assert shared == ({"traces/in-ingress"} if name == RAHTI_INGRESS.name else set())
    assert set(entries) - shared == {
        "traces/in", "traces/in-wizard-api", "traces/in-wizard-installs", "traces/in-toolkit"}
    # The pipelines with the exception have the wizard API's two token-checked receivers, one each; every
    # other way in drops.
    keeping = {"traces/in-wizard-api": "otlp/wizard-api", "traces/in-wizard-installs": "otlp/wizard-installs"}
    for key, receiver in keeping.items():
        assert entries[key]["receivers"] == [receiver]
        assert "transform/text-wizard-api" in entries[key]["processors"]
        assert receiver not in entries["traces/in"]["receivers"]
    assert "transform/text-drop" in entries["traces/in"]["processors"]
    for key in ("traces/in-toolkit", *shared):
        assert "transform/text-drop" in entries[key]["processors"]
    assert not [key for key, p in pipelines.items()
                if key not in keeping and "transform/text-wizard-api" in p.get("processors", [])]
    # Nothing takes spans around the two: no other pipeline of traces has a receiver of its own.
    receivers = set(config["receivers"])
    assert not [key for key, p in pipelines.items()
                if key.startswith("traces") and key not in entries and receivers & set(p["receivers"])]


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_the_wizard_apis_own_way_in_asks_for_its_own_token(name, config):
    receiver = config["receivers"]["otlp/wizard-api"]["protocols"]
    assert list(receiver) == ["http"]
    authenticator = receiver["http"]["auth"]["authenticator"]
    assert config["extensions"][authenticator] == {"scheme": "Bearer", "token": "${env:OTLP_WIZARD_API_TOKEN}"}
    assert authenticator in config["service"]["extensions"]
    # No other receiver is behind that authenticator, and nothing else in the configuration reads the
    # variable its token comes from.
    others = [key for key, r in config["receivers"].items() if key != "otlp/wizard-api"
              and authenticator in json.dumps(r)]
    assert others == []
    rest = {**config, "extensions": {k: v for k, v in config["extensions"].items() if k != authenticator}}
    assert "OTLP_WIZARD_API_TOKEN" not in json.dumps(rest)
    # Every token-checked receiver has a token source of its own.
    tokens = [e["token"] for k, e in config["extensions"].items() if k.startswith("bearertokenauth")]
    assert len(tokens) == len(set(tokens))


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_the_toolkits_own_way_in_asks_for_its_own_token_and_takes_traces_only(name, config):
    receiver = config["receivers"]["otlp/toolkit"]["protocols"]
    assert list(receiver) == ["http"]
    authenticator = receiver["http"]["auth"]["authenticator"]
    assert config["extensions"][authenticator] == {"scheme": "Bearer", "token": "${env:OTLP_TOOLKIT_TOKEN}"}
    assert authenticator in config["service"]["extensions"]
    # No other receiver is behind that authenticator, and nothing else reads the token's variable.
    others = [key for key, r in config["receivers"].items() if key != "otlp/toolkit"
              and authenticator in json.dumps(r)]
    assert others == []
    rest = {**config, "extensions": {k: v for k, v in config["extensions"].items() if k != authenticator}}
    assert "OTLP_TOOLKIT_TOKEN" not in json.dumps(rest)
    # The receiver is in one pipeline, its own, alone: it serves traces and neither logs nor metrics,
    # and the toolkit's token opens no pipeline that another way in feeds.
    takers = {key: p["receivers"] for key, p in config["service"]["pipelines"].items()
              if "otlp/toolkit" in p["receivers"]}
    assert takers == {"traces/in-toolkit": ["otlp/toolkit"]}


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_the_toolkits_own_steps_run_on_its_own_way_in_and_in_this_order(name, config):
    pipelines = config["service"]["pipelines"]
    # Other spans are left out first, text goes, then names, the top of the trace and its id are set.
    assert pipelines["traces/in-toolkit"]["processors"] == [
        "memory_limiter", "transform/text", "filter/toolkit", "transform/text-drop", "transform/toolkit"]
    # A step that fails stops the batch: a span is never passed on half-treated.
    assert config["processors"]["filter/toolkit"]["error_mode"] == "propagate"
    assert config["processors"]["transform/toolkit"]["error_mode"] == "propagate"
    # No other way in loses its spans or its names to the toolkit's steps.
    assert not [key for key, p in pipelines.items() if key != "traces/in-toolkit"
                and {"filter/toolkit", "transform/toolkit"} & set(p.get("processors", []))]


# What gaik 0.14 puts on a span (gaik/observability/tracing.py), by the shape of its value.
GAIK_WORDS = {
    "gaik.module.name", "gaik.module.operation", "gaik.module.version", "gaik.provider.name",
    "gaik.component.name", "gaik.component.version", "gaik.prompt.version", "gaik.config.version",
    "gaik.request.reasoning_effort", "gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.request.model",
    "gen_ai.response.model", "error.type",
}
GAIK_NUMBERS = {
    "gaik.input.length", "gaik.output.length", "gaik.usage.thinking_tokens", "gaik.cost.usd",
    "gen_ai.request.temperature", "gen_ai.request.top_p", "gen_ai.request.top_k", "gen_ai.request.max_tokens",
    "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.cache_creation.input_tokens",
}
SENDER_WORDS = {"service.version", "deployment.environment.name", "gaik.run.id", "gaik.config.blueprint_version"}
WORD = "^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,99}$"
NUMBER = r"^[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$"
NOT_GAIKS_NAMES = ["gaik.note", "gaik.step", "gaik.session.id", "gaik.user.id", "gaik.module.name.note",
                   "xgaik.module.name", "gen_ai.usage.note", "gen_ai.input.messages", "error.message",
                   "mlflow.traceTag.gaik.module.name", "gaik.", "gaik.module"]


def _toolkit_statements(config: dict, context: str) -> list[str]:
    [group] = [g for g in config["processors"]["transform/toolkit"]["trace_statements"] if g["context"] == context]
    # The collector reads $$ as a dollar sign.
    return [s.replace("$$", "$") for s in group["statements"]]


def _kept_and_checked(statements: list[str], on: str) -> tuple[str, dict[str, str]]:
    [keep] = [s for s in statements if s.startswith("keep_matching_keys(")]
    pattern = re.fullmatch(rf'keep_matching_keys\({re.escape(on)}, "(.+)"\)', keep).group(1).replace("\\\\", "\\")
    checks = [re.fullmatch(rf'delete_key\({re.escape(on)}, "([^"]+)"\) where not IsMatch\({re.escape(on)}\["([^"]+)"\], "(.+)"\)', s)
              for s in statements if s.startswith("delete_key(")]
    assert all(checks) and all(c.group(1) == c.group(2) for c in checks)
    shapes = {c.group(1): c.group(3).replace("\\\\", "\\") for c in checks}
    assert len(shapes) == len(checks)
    return pattern, shapes


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_a_toolkit_span_keeps_gaiks_listed_names_and_checks_the_value_of_each(name, config):
    pattern, shapes = _kept_and_checked(_toolkit_statements(config, "span"), "span.attributes")
    listed = GAIK_WORDS | GAIK_NUMBERS | {"gaik.cost.estimated", "gaik.event.class"}
    assert all(re.fullmatch(pattern, key) for key in listed)
    assert not [key for key in NOT_GAIKS_NAMES if re.fullmatch(pattern, key)]
    # No part of the pattern takes whatever follows.
    assert ".*" not in pattern and ".+" not in pattern and "[^" not in pattern
    # Every kept name's value is checked, but the kind's, which the way in has compared already.
    assert shapes == {**dict.fromkeys(GAIK_WORDS, WORD), **dict.fromkeys(GAIK_NUMBERS, NUMBER),
                      "gaik.cost.estimated": "^(true|false)$"}
    taken = config["processors"]["filter/toolkit"]["traces"]
    assert 'attributes["gaik.event.class"] != "module_run" and attributes["gaik.event.class"] != "llm_call"' in taken["span"]
    # A word holds no space, so no sentence, and is short.
    assert re.fullmatch(WORD, "anthropic.claude-sonnet-4-5:0") and re.fullmatch(WORD, "publishers/google/models/gemini")
    assert not re.fullmatch(WORD, "two words") and not re.fullmatch(WORD, "someone@example.com")
    assert not re.fullmatch(WORD, "x" * 101) and not re.fullmatch(WORD, "line\nbreak")


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_a_toolkit_runs_sender_keeps_four_listed_facts_and_each_is_one_word(name, config):
    statements = _toolkit_statements(config, "resource")
    pattern, shapes = _kept_and_checked(statements, "resource.attributes")
    assert all(re.fullmatch(pattern, key) for key in SENDER_WORDS)
    assert not [key for key in [*NOT_GAIKS_NAMES, "host.name", "service.instance.id", "gaik.run.id.note"]
                if re.fullmatch(pattern, key)]
    assert ".*" not in pattern and ".+" not in pattern
    assert shapes == dict.fromkeys(SENDER_WORDS, WORD)
    # The sender's own name is kept beside the toolkit's only when it is one word as well.
    assert statements[0] == ('set(resource.cache["sender"], resource.attributes["service.name"]) '
                             f'where IsMatch(resource.attributes["service.name"], "{WORD}")')


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_a_toolkit_run_brings_no_events_links_or_words_of_its_own_beside_its_attributes(name, config):
    taken = config["processors"]["filter/toolkit"]["traces"]
    assert taken["spanevent"] == ["true"] and "Len(links) > 0" in taken["span"]
    span = _toolkit_statements(config, "span")
    assert 'set(span.status.message, "")' in span
    # The name is set for both kinds before it is put together from the checked values.
    named = [s for s in span if s.startswith("set(span.name, ")]
    assert named[0] == 'set(span.name, "module run") where span.attributes["gaik.event.class"] == "module_run"'
    assert named[1] == 'set(span.name, "model call") where span.attributes["gaik.event.class"] == "llm_call"'
    assert len(named) == 4 and all("Concat([span.attributes[" in s for s in named[2:])
    # Values are checked before anything is written from them.
    last_check = max(i for i, s in enumerate(span) if s.startswith("delete_key("))
    assert last_check < span.index(named[0])


def test_the_name_toolkit_runs_are_stored_under_has_an_experiment_in_both_stacks():
    # The collector routes a trace to the experiment named after its service; a name that is not
    # listed lands in Default. Compose and Kubernetes each have a list.
    base = yaml.safe_load((COMPOSE / "otel-collector.yaml").read_text())
    [named] = [s for group in base["processors"]["transform/toolkit"]["trace_statements"]
               for s in group["statements"] if s.startswith('set(resource.attributes["service.name"]')]
    name = re.fullmatch(r'set\(resource\.attributes\["service\.name"\], "([^"]+)"\)', named).group(1)
    compose = yaml.safe_load((COMPOSE / "docker-compose.yml").read_text())
    listed = compose["services"]["mlflow-setup"]["environment"]["MLFLOW_EXPERIMENTS"]
    assert name in re.fullmatch(r"\$\{MLFLOW_EXPERIMENTS:-(.+)\}", listed).group(1).split(",")
    kustomization = yaml.safe_load((COMPOSE.parent / "k8s" / "stack" / "base" / "kustomization.yaml").read_text())
    [generator] = [g for g in kustomization["configMapGenerator"] if g["name"] == "mlflow-experiments"]
    [literal] = generator["literals"]
    assert name in literal.removeprefix("MLFLOW_EXPERIMENTS=").split(",")


def test_the_toolkits_public_address_reaches_the_toolkits_receiver_and_nothing_else():
    stack = COMPOSE.parent / "k8s" / "stack"
    route, policy = yaml.safe_load_all((stack / "overlays" / "rahti" / "otlp-toolkit.yaml").read_text())
    [service] = [m for m in yaml.safe_load_all((stack / "base" / "otel-collector.yaml").read_text())
                 if m["kind"] == "Service"]
    ports = {p["name"]: p["targetPort"] for p in service["spec"]["ports"]}
    receiver = yaml.safe_load((COMPOSE / "otel-collector.yaml").read_text())["receivers"]["otlp/toolkit"]
    port = int(receiver["protocols"]["http"]["endpoint"].rsplit(":", 1)[1])
    assert route["spec"]["to"]["name"] == service["metadata"]["name"]
    assert ports[route["spec"]["port"]["targetPort"]] == port
    # Plain HTTP is refused: a redirect would come after the token was sent in clear.
    assert route["spec"]["tls"] == {"termination": "edge", "insecureEdgeTerminationPolicy": "None"}
    # The policy opens that one port of the collector, to the router and to nobody else.
    assert policy["spec"]["podSelector"] == {"matchLabels": {"app.kubernetes.io/name": "otel-collector"}}
    assert policy["spec"]["policyTypes"] == ["Ingress"]
    [rule] = policy["spec"]["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": port}]
    assert rule["from"] == [
        {"namespaceSelector": {"matchLabels": {"policy-group.network.openshift.io/ingress": ""}}}]
    # No policy of the base opens it to the namespaces that send by the shared way in.
    base = [m for m in yaml.safe_load_all((stack / "base" / "networkpolicy.yaml").read_text()) if m]
    opened = [p["port"] for m in base for r in m["spec"].get("ingress", []) for p in r.get("ports", [])]
    assert port not in opened
    kustomization = yaml.safe_load((stack / "overlays" / "rahti" / "kustomization.yaml").read_text())
    assert "otlp-toolkit.yaml" in kustomization["resources"]


def test_the_tokens_on_rahti_come_from_a_secret_each():
    # The variables are filled from Secrets by the manifests: the wizard API's and the toolkit's in the
    # base, the shared way in's in the Rahti overlay. One Secret behind two would make them one token.
    stack = COMPOSE.parent / "k8s" / "stack"
    manifests = [*yaml.safe_load_all((stack / "base" / "otel-collector.yaml").read_text()),
                 *yaml.safe_load_all((stack / "overlays" / "rahti" / "patch-otlp-ingress.yaml").read_text())]
    sources = {}
    for manifest in manifests:
        if manifest["kind"] != "Deployment":
            continue
        for container in manifest["spec"]["template"]["spec"]["containers"]:
            for variable in container.get("env", []):
                if variable["name"].startswith("OTLP_") and variable["name"].endswith("_TOKEN"):
                    ref = variable["valueFrom"]["secretKeyRef"]
                    sources[variable["name"]] = (ref["name"], ref["key"])
                if variable["name"] == "OTLP_WIZARD_INSTALLS":
                    ref = variable["valueFrom"]["secretKeyRef"]
                    sources[variable["name"]] = (ref["name"], ref["key"])
    assert set(sources) == {"OTLP_WIZARD_API_TOKEN", "OTLP_TOOLKIT_TOKEN", "OTLP_INGRESS_TOKEN", "OTLP_WIZARD_INSTALLS"}
    assert len({name for name, _ in sources.values()}) == len(sources)


def test_a_file_merged_over_the_base_keeps_its_receivers_and_extensions():
    # Lists are replaced, so a file that names a pipeline's receivers or the extensions names the base's too.
    base = yaml.safe_load((COMPOSE / "otel-collector.yaml").read_text())["service"]
    for overlay in OVERLAYS:
        service = yaml.safe_load(overlay.read_text())["service"]
        assert set(base["extensions"]) <= set(service.get("extensions", base["extensions"])), overlay.name
        for key, pipeline in service["pipelines"].items():
            if key in base["pipelines"] and "receivers" in pipeline:
                assert set(base["pipelines"][key]["receivers"]) <= set(pipeline["receivers"]), (overlay.name, key)


def _post(path: str, body: dict) -> None:
    req = urllib.request.Request(f"{OTLP}{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200


def _s(key: str, value: str) -> dict:
    return {"key": key, "value": {"stringValue": value}}


def _up() -> bool:
    try:
        with psycopg.connect(READER, connect_timeout=2):
            pass
        urllib.request.urlopen(f"{MLFLOW}/health", timeout=2)
    except Exception:  # noqa: BLE001
        return False
    return True


@pytest.mark.skipif(not _up(), reason="compose stack not running")
def test_an_audit_row_and_a_trace_share_the_pseudonym():
    identity = f"user-{secrets.token_hex(6)}@example.com"
    trace_id = secrets.token_hex(16)
    resource = {"attributes": [_s("service.name", "pseudonym-test")]}
    _post("/v1/logs", {"resourceLogs": [{"resource": resource, "scopeLogs": [{"logRecords": [{
        "traceId": trace_id,
        "attributes": [_s("gaik.event.class", "audit"), _s("event.name", "auth.login"),
                       _s("gaik.audit.outcome", "success"), _s("enduser.id", identity)],
    }]}]}]})
    now = time.time_ns()
    _post("/v1/traces", {"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": [{
        "traceId": trace_id, "spanId": secrets.token_hex(8), "name": "chat", "kind": 3,
        "startTimeUnixNano": str(now - 1_000_000), "endTimeUnixNano": str(now),
        "attributes": [_s("gaik.event.class", "llm_call"), _s("enduser.id", identity)],
    }]}]}]})

    deadline = time.monotonic() + 30
    audit = span = None
    while time.monotonic() < deadline and not (audit and span):
        with psycopg.connect(READER) as conn:
            row = conn.execute("SELECT actor_pseudo_id FROM collection.audit_events WHERE trace_id = %s",
                               (trace_id,)).fetchone()
        audit = row[0] if row else None
        try:
            trace = json.load(urllib.request.urlopen(f"{MLFLOW}/api/3.0/mlflow/traces/get?trace_id=tr-{trace_id}",
                                                     timeout=5))["trace"]
            attrs = {a["key"]: next(iter(a["value"].values())) for a in trace["spans"][0]["attributes"]}
            span = attrs.get("enduser.pseudo.id")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        time.sleep(1)

    assert audit and span, f"audit={audit!r} span={span!r}"
    assert audit == span
    assert identity not in audit


@pytest.mark.skipif(not _up(), reason="compose stack not running")
def test_no_raw_identity_field_is_stored_however_a_record_lists_it():
    # None of the raw values may be stored, in whatever way a record lists its fields.
    trace_id = secrets.token_hex(16)
    service = f"pseudonym-test-{secrets.token_hex(4)}"
    resource = {"attributes": [_s("service.name", service)]}
    raw = ("first@example.com", "second@example.com", "192.0.2.10", "192.0.2.77", "session-one", "session-two")
    twice = [_s("enduser.id", raw[0]), _s("enduser.id", raw[1]),
             _s("client.address", raw[2]), _s("client.address", raw[3]),
             _s("gaik.session.id", raw[4]), _s("gaik.session.id", raw[5])]
    _post("/v1/logs", {"resourceLogs": [{"resource": resource, "scopeLogs": [{"logRecords": [{
        "traceId": trace_id,
        "attributes": [_s("gaik.event.class", "audit"), _s("event.name", "auth.login"),
                       _s("gaik.audit.outcome", "success"), *twice],
    }]}]}]})
    now = time.time_ns()
    _post("/v1/traces", {"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": [{
        "traceId": trace_id, "spanId": secrets.token_hex(8), "name": "chat", "kind": 3,
        "startTimeUnixNano": str(now - 1_000_000), "endTimeUnixNano": str(now),
        "attributes": [_s("gaik.event.class", "llm_call"), *twice],
    }]}]}]})

    deadline = time.monotonic() + 30
    row = trace = None
    while time.monotonic() < deadline and not (row and trace):
        with psycopg.connect(READER) as conn:
            row = conn.execute("SELECT actor_pseudo_id, client_address::text, attributes::text"
                               " FROM collection.audit_events WHERE trace_id = %s", (trace_id,)).fetchone()
        try:
            trace = json.load(urllib.request.urlopen(f"{MLFLOW}/api/3.0/mlflow/traces/get?trace_id=tr-{trace_id}",
                                                     timeout=5))["trace"]
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        time.sleep(1)

    assert row and trace, f"row={row!r} trace={bool(trace)}"
    stored = json.dumps(trace) + " ".join(str(value) for value in row)
    assert [value for value in raw if value in stored] == []
    # What is kept is the pseudonym and the masked address, once.
    attributes = [a["key"] for a in trace["spans"][0]["attributes"]]
    for key in ("enduser.pseudo.id", "client.address", "gaik.session.id"):
        assert attributes.count(key) == 1, key
    assert "enduser.id" not in attributes
    assert "192.0.2.0" in stored and len(row[0]) == 64


def _routes_module():
    """deploy/compose/mlflow/setup_experiments.py, without the mlflow package it imports."""
    import importlib.util
    import sys
    import types

    sys.modules.setdefault("mlflow", types.SimpleNamespace(MlflowClient=object))
    spec = importlib.util.spec_from_file_location("setup_experiments", COMPOSE / "mlflow" / "setup_experiments.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_mlflow_routes_keep_the_base_traces_processors():
    # The routes fragment is merged over the base config and the collector replaces lists:
    # naming receivers or processors there would drop transform/session (or a later rule).
    traces = _routes_module().routes({"wizard-v2-api": "1"})["service"]["pipelines"]["traces"]
    assert traces == {"exporters": ["spanmetrics", "routing/mlflow"]}


def _wizard_filter() -> tuple[dict, list[str]]:
    """The routes fragment for two applications, and the wizard API's filter conditions in it."""
    fragment = _routes_module().routes({"wizard-v2-api": "1", "gaik-poc": "2"})
    [(name, mlflow_filter)] = fragment["processors"].items()
    assert name == "filter/mlflow-wizard-v2-api" and mlflow_filter["error_mode"] == "ignore"
    return fragment, mlflow_filter["traces"]["span"]


UNLESS_FAILED = " and status.code != STATUS_CODE_ERROR"


def test_the_wizard_apis_filter_is_on_its_own_pipeline_to_mlflow_only():
    fragment, _ = _wizard_filter()
    pipelines = fragment["service"]["pipelines"]
    assert pipelines["traces/mlflow-wizard-v2-api"] == {
        "receivers": ["routing/mlflow"],
        "processors": ["filter/mlflow-wizard-v2-api"],
        "exporters": ["otlphttp/mlflow-wizard-v2-api"],
    }
    # Other applications and the Default experiment get every span.
    assert "processors" not in pipelines["traces/mlflow-gaik-poc"]
    assert "processors" not in pipelines["traces/mlflow-default"]
    assert "processors" not in _routes_module().routes({"gaik-poc": "2"})


def test_health_probe_spans_are_left_out_of_mlflow_also_when_the_probe_fails():
    # The GET /health server span, and FastAPI's child spans under it by the endpoint function.
    _, conditions = _wizard_filter()
    assert 'attributes["http.route"] == "/health"' in conditions
    assert 'attributes["code.function.name"] == "wizard_api.main.health"' in conditions


PAGE_REQUESTS = (
    ("GET /sessions", "sessions.list_sessions"),
    ("GET /sessions/{session_id}", "sessions.get_session"),
    ("POST /sessions", "sessions.create_session"),
    ("POST /owners/claim", "owners.claim_legacy_sessions"),
)


def test_page_requests_without_a_session_are_left_out_of_mlflow():
    _, conditions = _wizard_filter()
    for span_name, function in PAGE_REQUESTS:
        assert f'name == "{span_name}"{UNLESS_FAILED}' in conditions
        assert f'attributes["code.function.name"] == "wizard_api.routers.{function}"' in conditions
    # A PATCH of the session is a step of it and is not named, and no condition goes by the route
    # that the PATCH shares with opening a session.
    assert not [c for c in conditions if "PATCH" in c or "update_session" in c]
    assert not [c for c in conditions if '"/sessions' in c]


# What the web app reads in the background while a session is open. Each passes the ownership check,
# so it carries the session and would be a row inside it.
BACKGROUND_READS = (
    ("GET /sessions/{session_id}/poc", "sessions.download_poc"),
    ("GET /sessions/{session_id}/poc/files", "sessions.list_poc_files"),
    ("GET /sessions/{session_id}/poc/file", "sessions.read_poc_file"),
    ("GET /sessions/{session_id}/poc/input", "sessions.list_poc_inputs"),
    ("GET /sessions/{session_id}/chat/stream", "sessions.chat_stream"),
)


def test_a_sessions_background_reads_are_left_out_of_mlflow_and_what_the_user_does_is_not():
    _, conditions = _wizard_filter()
    for span_name, function in BACKGROUND_READS:
        assert f'name == "{span_name}"{UNLESS_FAILED}' in conditions
        assert f'attributes["code.function.name"] == "wizard_api.routers.{function}"' in conditions
    # Only reads are named: the chat turn, an upload, a check, a run and a saved file are stored.
    named = [c for c in conditions if c.startswith("name == ")]
    assert not [c for c in named if not c.startswith(('name == "GET ', 'name == "POST /sessions"', 'name == "POST /owners/claim"'))]
    # Of the chat routes only the rejoined stream is named, not the turn.
    assert [c for c in conditions if "chat" in c] == [
        f'name == "GET /sessions/{{session_id}}/chat/stream"{UNLESS_FAILED}',
        'attributes["code.function.name"] == "wizard_api.routers.sessions.chat_stream"',
    ]


def test_only_the_server_span_of_a_failed_request_is_kept():
    # Kept: the server span with an error status (a 5xx). Its child spans go whatever their status,
    # so a refused request, where only a child span is marked as an error, leaves nothing root-less.
    _, conditions = _wizard_filter()
    kept_when_failed = [c for c in conditions if "status.code" in c]
    assert kept_when_failed == [
        f'name == "{span_name}"{UNLESS_FAILED}' for span_name, _ in PAGE_REQUESTS + BACKGROUND_READS
    ]


def test_no_config_filters_spans_before_the_span_metrics():
    # The span metrics branch off the traces pipeline. Its processors are the base config's, and no
    # file merged over it (the collector replaces lists) names others, so Prometheus counts every span.
    base = yaml.safe_load((COMPOSE / "otel-collector.yaml").read_text())
    processors = base["service"]["pipelines"]["traces"]["processors"]
    assert processors and not [name for name in processors if name.startswith("filter")]
    rahti_ingress = COMPOSE.parent / "k8s" / "stack" / "overlays" / "rahti" / "otlp-ingress-collector.yaml"
    for overlay in (COMPOSE / "openbao" / "otel-collector.openbao.yaml", rahti_ingress):
        traces = yaml.safe_load(overlay.read_text())["service"]["pipelines"].get("traces", {})
        assert "processors" not in traces and "exporters" not in traces, overlay.name
    assert "processors" not in _wizard_filter()[0]["service"]["pipelines"]["traces"]


def test_a_filtered_application_that_is_not_listed_is_named():
    # Without a pipeline of its own the application has no filter: setup_experiments.py warns about it.
    module = _routes_module()
    assert module.unfiltered(["wizard-v2-api", "gaik-poc"]) == []
    assert module.unfiltered(["gaik-poc"]) == ["wizard-v2-api"]
    assert module.unfiltered([]) == ["wizard-v2-api"]


# A rating's comment (gaik.rating.comment): the wizard API puts it on its wizard.rating span, cleaned,
# for a session whose user allowed text. It is kept by that way in on that span alone, checked again
# there, and dropped from every other way in, span, span event and log record.
RATING_SCRUB = "transform/rating-comment"
LOG_RATING_COMMENT = r'delete_matching_keys(log.attributes, "^gaik\\.rating\\.comment$$")'
EVENT_RATING_COMMENT = r'delete_matching_keys(spanevent.attributes, "^gaik\\.rating\\.comment$$")'


def _rating_comment_statements(config: dict) -> dict[str, list[tuple[str, str]]]:
    """Every statement that names the comment, as (context, statement), by the processor that holds it."""
    found: dict[str, list[tuple[str, str]]] = {}
    for name, processor in config["processors"].items():
        groups = [*(processor or {}).get("trace_statements", []), *(processor or {}).get("log_statements", [])]
        for group in groups:
            for statement in group["statements"]:
                if "gaik.rating.comment" in statement or r"gaik\\.rating\\.comment" in statement:
                    found.setdefault(name, []).append((group["context"], statement))
    return found


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_a_ratings_comment_is_kept_by_the_wizard_apis_own_way_in_on_its_rating_span_alone(name, config):
    found = _rating_comment_statements(config)
    assert set(found) == {"transform/text-drop", "transform/text-wizard-api", "transform/privacy", RATING_SCRUB}
    # Dropped by the shared ways in without exception; by the wizard API's own unless it is its rating span.
    assert found["transform/text-drop"] == [("span", RATING_COMMENT)]
    assert found["transform/text-wizard-api"] == [("span", RATING_COMMENT + WIZARD_API_RATING_SPAN)]
    pipelines = config["service"]["pipelines"]
    assert "transform/text-drop" in pipelines["traces/in"]["processors"]
    assert "transform/text-drop" in pipelines["traces/in-toolkit"]["processors"]
    assert "transform/text-wizard-api" in pipelines["traces/in-wizard-api"]["processors"]


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_a_ratings_comment_never_reaches_a_log_record_or_a_span_event(name, config):
    # No exception, whatever the way in: the rule has no condition.
    assert sorted(_rating_comment_statements(config)["transform/privacy"]) == [
        ("log", LOG_RATING_COMMENT), ("spanevent", EVENT_RATING_COMMENT)]
    pipelines = config["service"]["pipelines"]
    logs = {key: p for key, p in pipelines.items() if key.split("/")[0] == "logs"}
    assert "logs" in logs
    for key, pipeline in logs.items():
        assert "transform/privacy" in pipeline["processors"], key
    # Span events are dropped in the pipeline every way in for traces joins.
    assert "transform/privacy" in pipelines["traces"]["processors"]


@pytest.mark.parametrize("name,config", _configs(), ids=[name for name, _ in _configs()])
def test_a_ratings_comment_is_checked_again_after_it_is_kept_and_nowhere_else(name, config):
    pipelines = config["service"]["pipelines"]
    keeping = ["traces/in-wizard-api", "traces/in-wizard-installs"]
    for key in keeping:
        processors = pipelines[key]["processors"]
        assert processors.index("transform/text-wizard-api") < processors.index(RATING_SCRUB)
    assert [key for key, p in pipelines.items() if RATING_SCRUB in p.get("processors", [])] == keeping
    # A statement that fails refuses the data instead of passing an unchecked comment on.
    assert config["processors"][RATING_SCRUB]["error_mode"] == "propagate"


def _as_python(pattern: str) -> str:
    """An RE2 pattern of the scrub as Python's re reads it: \\pL and \\pN as letters and digits."""
    out, in_class = [], False
    for part in re.split(r"(\\p[LN]|\\.|\[|\])", pattern):
        if part in (r"\pL", r"\pN"):
            letters_or_digits = r"^\W\d_" if part == r"\pL" else r"0-9"
            if in_class:
                # Inside a class only a range can stand for them: the test's text is Latin.
                part = "A-Za-zÀ-ÿ" if part == r"\pL" else "0-9"
            else:
                part = f"[{letters_or_digits}]"
        elif part == "[":
            in_class = True
        elif part == "]":
            in_class = False
        out.append(part)
    return "".join(out)


def _scrub(text: str) -> str:
    """The comment as the scrub on the wizard API's own way in leaves it, its statements in order."""
    base = yaml.safe_load((COMPOSE / "otel-collector.yaml").read_text())
    [group] = base["processors"][RATING_SCRUB]["trace_statements"]
    replaced = 0
    for statement in group["statements"]:
        found = re.fullmatch(r'replace_pattern\(span\.attributes\["gaik\.rating\.comment"\], "(.+)", "(.+)"\)'
                             r' where span\.attributes\["gaik\.rating\.comment"\] != nil', statement)
        if found is None:
            continue
        # The collector reads $$ as a dollar sign, and OTTL a string's \\ as a backslash.
        pattern = found.group(1).replace("$$", "$").replace("\\\\", "\\")
        with_ = found.group(2).replace("$${1}", r"\g<1>")
        text = re.sub(_as_python(pattern), with_, text)
        replaced += 1
    assert replaced == 3, "an e-mail rule and two phone rules"
    return text


PHONE, EMAIL = "[phone number removed]", "[email address removed]"


@pytest.mark.parametrize("comment,scrubbed", [
    ("Call +358 40 123 4567 about this", f"Call {PHONE} about this"),
    ("my number is 040-1234567.", f"my number is {PHONE}."),
    ("0401234567", PHONE),
    ("Mail matti.meikalainen@example.fi or ring (09) 123 4567",
     f"Mail {EMAIL} or ring ({PHONE}"),
    ("+358 (0)40 123 4567, ask for Anna", f"{PHONE}, ask for Anna"),
    ("matti+358401234567", f"matti{PHONE}"),
], ids=["international with spaces", "national with a hyphen", "national in one run", "e-mail address",
        "the national 0 in brackets", "right after a word"])
def test_a_ratings_comment_loses_its_phone_numbers_and_e_mail_addresses(comment, scrubbed):
    assert _scrub(comment) == scrubbed


@pytest.mark.parametrize("comment", [
    "Good result, the totals 12,50 € and 1 234,00 € were right",
    "dates 2026-01-12 and 01.12.2026, open 08.00-16.00, rate 0.25",
    "order PO-0045001234 and #0045001234, ticket 123456789",
    "only six digits: 040 123",
    f"cleaned by the API already: {PHONE} and {EMAIL}",
])
def test_a_ratings_comment_keeps_what_is_no_contact_detail(comment):
    assert _scrub(comment) == comment
