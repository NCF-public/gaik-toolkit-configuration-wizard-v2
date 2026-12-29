"""Traces reach MLflow through the collector, pseudonymised, in the right experiment and session.

Content is dropped on the way, except the wizard API's span inputs and outputs: the text of a chat
message and its reply, which it sends only for a session whose user allowed storing it.

Sends one synthetic llm_call span to the collector's OTLP/HTTP endpoint and reads it back from MLflow.
Skipped when the stack (collector and MLflow) is not reachable.
"""

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

COLLECTOR = "http://127.0.0.1:4318"
# The wizard API's own way in, and the token it asks for (the compose stack's local-only value).
WIZARD_API_WAY_IN = "http://127.0.0.1:4321"
WIZARD_API_TOKEN = os.environ.get("OTLP_WIZARD_API_TOKEN", "wizard-api-local-only")
# The wizard installs' way in, and the one install the compose stack knows, <name>:<key>.
WIZARD_INSTALLS_WAY_IN = "http://127.0.0.1:4323"
WIZARD_INSTALL = os.environ.get("OTLP_WIZARD_INSTALLS", "local:wizard-install-local-only")
# The toolkit's own way in, and its token (the compose stack's local-only value).
TOOLKIT_WAY_IN = "http://127.0.0.1:4322"
TOOLKIT_TOKEN = os.environ.get("OTLP_TOOLKIT_TOKEN", "toolkit-local-only")
MLFLOW = "http://127.0.0.1:5000"
PROM = "http://127.0.0.1:9090"
EXPERIMENT = os.environ.get("MLFLOW_TRACES_EXPERIMENT_ID", "0")


def _get(url: str):
    with urllib.request.urlopen(url, timeout=5) as resp:
        return json.load(resp)


def _up() -> bool:
    try:
        urllib.request.urlopen(f"{MLFLOW}/health", timeout=3)
        urllib.request.urlopen(urllib.request.Request(f"{COLLECTOR}/v1/traces", data=b"{}",
                                                      headers={"Content-Type": "application/json"}), timeout=3)
    except Exception:  # noqa: BLE001
        return False
    return True


pytestmark = pytest.mark.skipif(not _up(), reason="collector or MLflow not running")


def _attr(key: str, value):
    kind = "intValue" if isinstance(value, int) else "stringValue"
    return {"key": key, "value": {kind: str(value) if kind == "intValue" else value}}


def _send_span(service: str, *extra: dict, environment: str | None = None) -> str:
    """Send one span and return its MLflow trace id (MLflow keeps the OTel trace id)."""
    trace_id = secrets.token_hex(16)
    now = time.time_ns()
    span = {
        "traceId": trace_id,
        "spanId": secrets.token_hex(8),
        "name": "chat synthetic-model",
        "kind": 3,
        "startTimeUnixNano": str(now - 1_000_000_000),
        "endTimeUnixNano": str(now),
        "attributes": [
            _attr("gaik.event.class", "llm_call"),
            _attr("gen_ai.request.model", "synthetic-model"),
            _attr("gen_ai.usage.input_tokens", 2104),
            _attr("enduser.id", "someone@example.com"),
            _attr("client.address", "192.0.2.147"),
            _attr("gen_ai.input.messages", "prompt text that must not be stored"),
            _attr("gen_ai.output.messages", "response text that must not be stored"),
            _attr("mlflow.spanInputs", "span input that must not be stored"),
            _attr("mlflow.spanOutputs", "span output that must not be stored"),
            *extra,
        ],
    }
    _post_spans(service, [span], environment=environment)
    return f"tr-{trace_id}"


def _post_spans(service: str | None, spans: list[dict], *more_resource: dict,
                environment: str | None = None, own_way_in: bool = False, toolkit: bool = False) -> None:
    """Send the spans in one request: they reach MLflow, or are left out, together.

    own_way_in sends them as the wizard API does, to its own receiver with its token, and toolkit as
    a toolkit run does, to the toolkit's receiver with its token; otherwise they go to the receiver
    every producer shares. A service of None names none.
    """
    resource = [*([_attr("service.name", service)] if service else []), *more_resource]
    if environment:
        resource.append(_attr("deployment.environment.name", environment))
    body = {"resourceSpans": [{
        "resource": {"attributes": resource},
        "scopeSpans": [{"scope": {"name": "test"}, "spans": spans}],
    }]}
    headers = {"Content-Type": "application/json"}
    way_in = COLLECTOR
    if own_way_in:
        way_in, headers["Authorization"] = WIZARD_API_WAY_IN, f"Bearer {WIZARD_API_TOKEN}"
    elif toolkit:
        way_in, headers["Authorization"] = TOOLKIT_WAY_IN, f"Bearer {TOOLKIT_TOKEN}"
    req = urllib.request.Request(f"{way_in}/v1/traces", data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200


def _post_as_install(spans: list[dict]) -> None:
    """Send the spans as the compose stack's one wizard install does, with its own key."""
    body = {"resourceSpans": [{"resource": {"attributes": [_attr("service.name", "wizard-v2-api")]},
                               "scopeSpans": [{"scope": {"name": "test"}, "spans": spans}]}]}
    credentials = base64.b64encode(WIZARD_INSTALL.encode()).decode()
    req = urllib.request.Request(f"{WIZARD_INSTALLS_WAY_IN}/v1/traces", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Basic {credentials}"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200


def _find_trace(trace_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return _get(f"{MLFLOW}/api/3.0/mlflow/traces/get?trace_id={trace_id}")["trace"]
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        time.sleep(1)
    raise AssertionError(f"trace {trace_id} did not reach MLflow")


def _experiment_of(trace: dict) -> str:
    return trace["trace_info"]["trace_location"]["mlflow_experiment"]["experiment_id"]


def _experiment_id(name: str) -> str:
    query = urllib.parse.urlencode({"experiment_name": name})
    return _get(f"{MLFLOW}/api/2.0/mlflow/experiments/get-by-name?{query}")["experiment"]["experiment_id"]


@pytest.fixture(scope="module")
def stored_trace() -> dict:
    # An unlisted service: goes to the Default experiment.
    return _find_trace(_send_span(f"synthetic-{secrets.token_hex(4)}"))


@pytest.fixture(scope="module")
def stored_span(stored_trace) -> dict:
    [span] = stored_trace["spans"]
    return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}


def test_trace_reaches_mlflow_with_its_measures(stored_span):
    assert stored_span["gaik.event.class"] == "llm_call"
    assert stored_span["gen_ai.request.model"] == "synthetic-model"
    assert int(stored_span["gen_ai.usage.input_tokens"]) == 2104


def test_identity_is_replaced_by_a_pseudonym(stored_span):
    assert "enduser.id" not in stored_span
    assert len(stored_span["enduser.pseudo.id"]) == 64
    assert "someone@example.com" not in json.dumps(stored_span)


def test_client_address_is_masked(stored_span):
    assert stored_span["client.address"] == "192.0.2.0"


def test_prompt_and_response_content_is_dropped(stored_span):
    assert "gen_ai.input.messages" not in stored_span
    assert "gen_ai.output.messages" not in stored_span
    assert "mlflow.spanInputs" not in stored_span
    assert "mlflow.spanOutputs" not in stored_span
    assert "must not be stored" not in json.dumps(stored_span)


def test_content_is_dropped_from_the_trace_too(stored_trace):
    # MLflow shows a trace's request and response in its list: neither is filled from dropped content.
    assert "must not be stored" not in json.dumps(stored_trace)


def _conversation(role: str, text: str) -> str:
    """One chat message as the wizard API writes a span's input or output."""
    return json.dumps({"messages": [{"role": role, "content": text}]}, ensure_ascii=False)


def _wizard_chat_trace(*extra: dict) -> tuple[str, list[dict]]:
    """A chat request as the wizard API sends it: the request's spans and its wizard.turn, with text."""
    trace_id, spans = _request_trace("POST /sessions/{session_id}/chat", "/sessions/{session_id}/chat",
                                     "wizard_api.routers.sessions.chat")
    root = spans[0]
    turn = {**root, "spanId": secrets.token_hex(8), "parentSpanId": root["spanId"], "name": "wizard.turn",
            "kind": 1, "attributes": []}
    for span in (root, turn):
        span["attributes"] += [
            _attr("mlflow.spanInputs", _conversation("user", "What is on the café’s invoice?\nThanks.")),
            _attr("mlflow.spanOutputs", _conversation("assistant", "Three lines, 12,50 € in all.")),
            *extra,
        ]
    return trace_id, [*spans, turn]


def _span_attributes(trace: dict, name: str) -> dict:
    [span] = [s for s in trace["spans"] if s["name"] == name]
    return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}


def test_the_wizard_apis_message_and_reply_text_reach_mlflow():
    trace_id, spans = _wizard_chat_trace()
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    trace = _find_trace(trace_id)
    # The trace's request and response, which MLflow reads from the root span, as the text was written.
    assert trace["trace_info"]["request_preview"] == "What is on the café’s invoice?\nThanks."
    assert trace["trace_info"]["response_preview"] == "Three lines, 12,50 € in all."
    for name in ("POST /sessions/{session_id}/chat", "wizard.turn"):
        # MLflow hands the conversation back as a structure, not as the string that was sent.
        attributes = {key: json.dumps(value, ensure_ascii=False)
                      for key, value in _span_attributes(trace, name).items()}
        assert "What is on the café’s invoice?" in attributes["mlflow.spanInputs"]
        assert "Three lines, 12,50 € in all." in attributes["mlflow.spanOutputs"]


def _with_reasoning(spans: list[dict]) -> list[dict]:
    """The chat's spans and a summary of the model's reasoning under its turn, as the wizard API sends one."""
    [turn] = [s for s in spans if s["name"] == "wizard.turn"]
    return [*spans, {**turn, "spanId": secrets.token_hex(8), "parentSpanId": turn["spanId"], "name": "wizard.thinking",
                     "attributes": [_attr("mlflow.spanOutputs", _conversation("assistant", "Weighing the invoice’s totals."))]}]


def test_a_summary_of_the_models_reasoning_reaches_mlflow_on_a_span_of_its_own():
    trace_id, spans = _wizard_chat_trace()
    _post_spans("wizard-v2-api", _with_reasoning(spans), own_way_in=True)
    trace = _find_trace(trace_id)
    thinking = json.dumps(_span_attributes(trace, "wizard.thinking")["mlflow.spanOutputs"], ensure_ascii=False)
    assert "Weighing the invoice’s totals." in thinking
    # The trace's response is still the reply.
    assert trace["trace_info"]["response_preview"] == "Three lines, 12,50 € in all."


@pytest.mark.parametrize("service,own_way_in", [("wizard-v2-api", False), ("other-app", True)])
def test_a_summary_of_reasoning_that_is_not_the_wizard_apis_is_dropped(service, own_way_in):
    trace_id, spans = _wizard_chat_trace()
    _post_spans(service, _with_reasoning(spans), own_way_in=own_way_in)
    trace = _find_trace(trace_id)
    assert "Weighing" not in json.dumps(trace, ensure_ascii=False)
    assert "mlflow.spanOutputs" not in _span_attributes(trace, "wizard.thinking")


def test_an_install_cannot_add_to_a_trace_that_came_in_another_way():
    trace_id, spans = _wizard_chat_trace()
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    before = _find_trace(trace_id)
    # The same trace id, sent with an install's own key: a trace of that install's, beside the first.
    [turn] = [s for s in spans if s["name"] == "wizard.turn"]
    _post_as_install([{**turn, "spanId": secrets.token_hex(8), "parentSpanId": "", "name": "added later"}])
    install = WIZARD_INSTALL.split(":")[0]
    own = hashlib.sha256(f"wizard-install:{install}:{trace_id.removeprefix('tr-')}".encode()).hexdigest()[:32]
    added = _find_trace(f"tr-{own}")
    assert added["trace_info"]["tags"]["deployment.environment.name"] == install
    after = _find_trace(trace_id)
    names = [[s["name"] for s in t["spans"]] for t in (before, after)]
    assert names[0] == names[1] and "added later" not in names[1]


def test_the_same_text_from_another_producer_is_dropped():
    trace_id, spans = _wizard_chat_trace()
    _post_spans(f"synthetic-{secrets.token_hex(4)}", spans)
    trace = _find_trace(trace_id)
    assert "invoice" not in json.dumps(trace, ensure_ascii=False).lower()
    assert "request_preview" not in trace["trace_info"]
    assert "response_preview" not in trace["trace_info"]


def test_text_from_a_sender_that_only_says_it_is_the_wizard_api_is_dropped():
    # The service name is the sender's own word. The same spans under the same name, sent the way every
    # producer can send, lose their text.
    trace_id, spans = _wizard_chat_trace()
    _post_spans("wizard-v2-api", spans)
    trace = _find_trace(trace_id)
    assert "invoice" not in json.dumps(trace, ensure_ascii=False).lower()
    assert "request_preview" not in trace["trace_info"]
    assert "response_preview" not in trace["trace_info"]
    for name in ("POST /sessions/{session_id}/chat", "wizard.turn"):
        attributes = _span_attributes(trace, name)
        assert "mlflow.spanInputs" not in attributes and "mlflow.spanOutputs" not in attributes


@pytest.mark.parametrize("authorization", [None, "Bearer not-the-token", WIZARD_API_TOKEN],
                         ids=["no token", "another token", "the token without its scheme"])
@pytest.mark.parametrize("signal", ["traces", "logs", "metrics"])
def test_the_wizard_apis_own_way_in_refuses_a_request_without_its_token(signal, authorization):
    headers = {"Content-Type": "application/json"}
    if authorization:
        headers["Authorization"] = authorization
    req = urllib.request.Request(f"{WIZARD_API_WAY_IN}/v1/{signal}", data=b"{}", headers=headers)
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(req, timeout=5)
    assert refused.value.code == 401


def _refusal(url: str, authorization: str | None) -> int:
    headers = {"Content-Type": "application/json"}
    if authorization:
        headers["Authorization"] = authorization
    req = urllib.request.Request(url, data=b"{}", headers=headers)
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(req, timeout=5)
    return refused.value.code


@pytest.mark.parametrize("authorization", [None, "Bearer not-the-token", TOOLKIT_TOKEN, f"Bearer {WIZARD_API_TOKEN}"],
                         ids=["no token", "another token", "the token without its scheme", "the wizard API's token"])
def test_the_toolkits_own_way_in_refuses_a_request_without_its_token(authorization):
    assert _refusal(f"{TOOLKIT_WAY_IN}/v1/traces", authorization) == 401


@pytest.mark.parametrize("signal", ["logs", "metrics"])
def test_the_toolkits_own_way_in_takes_no_logs_or_metrics(signal):
    # The toolkit sends traces. With its token too, the receiver has no address for anything else.
    assert _refusal(f"{TOOLKIT_WAY_IN}/v1/{signal}", f"Bearer {TOOLKIT_TOKEN}") == 404


@pytest.mark.parametrize("signal", ["traces", "logs", "metrics"])
def test_the_toolkits_token_does_not_open_the_wizard_apis_own_way_in(signal):
    assert _refusal(f"{WIZARD_API_WAY_IN}/v1/{signal}", f"Bearer {TOOLKIT_TOKEN}") == 401


SENDER = "gaik.producer.service_name"


def _toolkit_tags(service: str | None, *more_resource: dict) -> dict:
    """The tags of a module run's trace; MLflow makes resource attributes tags."""
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    _post_spans(service, spans, *more_resource, toolkit=True)
    return _find_trace(trace_id)["trace_info"].get("tags", {})


def test_a_toolkit_run_is_stored_as_the_toolkits_with_the_name_it_gave_beside():
    tags = _toolkit_tags("my-invoice-app")
    assert tags["service.name"] == "gaik-toolkit"
    assert tags[SENDER] == "my-invoice-app"


def test_a_toolkit_run_that_names_no_service_is_the_toolkits_too():
    tags = _toolkit_tags(None)
    assert tags["service.name"] == "gaik-toolkit"
    assert SENDER not in tags


# The service name is the sender's word, and so is how often and where a request writes it.
NAMED = {
    "the wizard API's name": [("service.name", "wizard-v2-api")],
    "the name twice": [("service.name", "wizard-v2-api")] * 2,
    "the name after the toolkit's": [("service.name", "gaik-toolkit"), ("service.name", "wizard-v2-api")],
    "the kept name written by the sender": [(SENDER, "wizard-v2-api"), ("service.name", "wizard-v2-api"),
                                            (SENDER, "wizard-v2-api")],
}


@pytest.mark.parametrize("resource", NAMED.values(), ids=NAMED.keys())
def test_a_toolkit_run_cannot_be_stored_as_the_wizard_apis(resource):
    tags = _toolkit_tags(None, *(_attr(key, value) for key, value in resource))
    assert tags["service.name"] == "gaik-toolkit"
    # A name it gave is kept only under the attribute that says whose word it is: the first one it
    # wrote, so not always the wizard API's.
    assert {key for key, value in tags.items() if value == "wizard-v2-api"} <= {SENDER}


def test_a_toolkit_run_is_not_in_the_wizard_apis_experiment():
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    _post_spans("wizard-v2-api", spans, toolkit=True)
    assert _experiment_of(_find_trace(trace_id)) != _experiment_id("wizard-v2-api")


@pytest.mark.parametrize("service", ["my-invoice-app", "wizard-v2-api", None],
                         ids=["a name of its own", "the wizard API's name", "no name"])
def test_a_toolkit_run_gets_the_toolkits_experiment(service):
    # gaik-toolkit is in the default MLFLOW_EXPERIMENTS list (deploy/compose/docker-compose.yml).
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    _post_spans(service, spans, toolkit=True)
    assert _experiment_of(_find_trace(trace_id)) == _experiment_id("gaik-toolkit")


def _toolkit_trace(trace_id: str) -> str:
    """The MLflow id of a trace that came in by the toolkit's way in under this OTel trace id."""
    return "tr-" + hashlib.sha256(f"gaik-toolkit:{trace_id}".encode()).hexdigest()[:32]


def _module_run(module: str, operation: str, component: str) -> tuple[str, list[dict]]:
    """A module's run as gaik sends it: the run's span, and under it one model call by a component.

    With the id MLflow keeps it under once it is sent by the toolkit's way in.
    """
    trace_id, run_id = secrets.token_hex(16), secrets.token_hex(8)
    now = time.time_ns()
    common = {"traceId": trace_id, "startTimeUnixNano": str(now - 2_000_000_000), "endTimeUnixNano": str(now)}
    run = {**common, "spanId": run_id, "name": f"{module}.{operation}", "kind": 1, "attributes": [
        _attr("gaik.event.class", "module_run"), _attr("gaik.module.name", module),
        _attr("gaik.module.operation", operation), _attr("gaik.module.version", "0.14.0")]}
    call = {**common, "spanId": secrets.token_hex(8), "parentSpanId": run_id, "name": "chat synthetic-model",
            "kind": 3, "attributes": [
                _attr("gaik.event.class", "llm_call"), _attr("gaik.module.name", module),
                _attr("gaik.component.name", component), _attr("gen_ai.operation.name", "chat"),
                _attr("gen_ai.request.model", "synthetic-model"),
                _attr("gen_ai.usage.input_tokens", 2104), _attr("gaik.input.length", 5120)]}
    return _toolkit_trace(trace_id), [run, call]


def test_a_module_run_is_one_trace_named_and_tagged_by_its_module():
    # WP5 M3: a run is found by its module, and each model call in it names the component that made it.
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    _post_spans("my-invoice-app", spans, toolkit=True)
    trace = _find_trace(trace_id)
    assert trace["trace_info"].get("tags", {})["gaik.module.name"] == "RAGWorkflow"
    assert {s["name"] for s in trace["spans"]} == {"RAGWorkflow.ask", "chat synthetic-model"}
    call = _span_attributes(trace, "chat synthetic-model")
    assert call["gaik.module.name"] == "RAGWorkflow" and call["gaik.component.name"] == "AnswerGenerator"
    # MLflow reads the tag attribute on the root span only, so the call under it is not given one.
    assert not [key for key in call if key.startswith("mlflow.traceTag.")]
    # The component is a tag of a trace it is the root of, not of a module's run.
    assert "gaik.component.name" not in trace["trace_info"]["tags"]


def test_a_component_used_by_itself_tags_its_trace():
    _, [_, call] = _module_run("unused", "run", "DataExtractor")
    call.pop("parentSpanId")
    call["attributes"] = [a for a in call["attributes"] if a["key"] != "gaik.module.name"]
    _post_spans(None, [call], toolkit=True)
    tags = _find_trace(_toolkit_trace(call["traceId"]))["trace_info"].get("tags", {})
    assert tags["gaik.component.name"] == "DataExtractor"
    assert "gaik.module.name" not in tags


def test_the_trace_search_tells_modules_apart():
    run = secrets.token_hex(4)
    sent = {}
    for module in ("RAGWorkflow", "ReportWriter"):
        sent[module], spans = _module_run(module, "run", "AnswerGenerator")
        _post_spans(None, spans, _attr("gaik.run.id", run), toolkit=True)
        _find_trace(sent[module])
    experiment = _experiment_id("gaik-toolkit")
    assert _traces_matching(experiment, f"tags.`gaik.run.id` = '{run}'") == set(sent.values())
    assert _traces_matching(experiment, f"tags.`gaik.run.id` = '{run}' AND tags.`gaik.module.name` = 'ReportWriter'") \
        == {sent["ReportWriter"]}


# What a sender's own instrumentation can put on a span beside gaik's names: text and identities under
# the names the privacy rules know, and under names they do not.
NOT_GAIKS = [
    ("enduser.id", "someone@example.com"), ("client.address", "192.0.2.147"),
    ("gen_ai.input.messages", "prompt text that must not be stored"),
    ("gen_ai.prompt.0.content", "prompt text that must not be stored"),
    ("gen_ai.system_instructions", "prompt text that must not be stored"),
    ("mlflow.spanInputs", "span input that must not be stored"),
    ("mlflow.spanOutputs", "span output that must not be stored"),
    ("input.value", "span input that must not be stored"), ("output.value", "span output that must not be stored"),
    ("traceloop.entity.input", "span input that must not be stored"),
    ("user.id", "someone@example.com"), ("user.email", "someone@example.com"),
    ("host.name", "someone@example.com"), ("note", "free text that must not be stored"),
]


def test_a_toolkit_run_keeps_no_text_and_no_raw_identity():
    # WP5 M3: a stored module trace holds no prompt text and no raw personal identifier. gaik sends
    # neither; of what a run carries beside gaik's own names, nothing is kept, on a span or its events.
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    for span in spans:
        span["attributes"] += [_attr(key, value) for key, value in NOT_GAIKS]
        span["events"] = [{"timeUnixNano": span["endTimeUnixNano"], "name": "note",
                           "attributes": [_attr(key, value) for key, value in NOT_GAIKS]}]
    _post_spans("my-invoice-app", spans, toolkit=True)
    trace = _find_trace(trace_id)
    stored = json.dumps(trace)
    assert "must not be stored" not in stored and "someone@example.com" not in stored
    assert "192.0.2.147" not in stored
    assert "request_preview" not in trace["trace_info"] and "response_preview" not in trace["trace_info"]
    # What a run is read for is still there, and nothing else is.
    call = _span_attributes(trace, "chat synthetic-model")
    assert int(call["gen_ai.usage.input_tokens"]) == 2104 and int(call["gaik.input.length"]) == 5120
    assert not [key for key in call if not key.startswith(("gaik.", "gen_ai.", "mlflow."))]


def _number(key: str, value: float):
    return {"key": key, "value": {"doubleValue": value}}


def test_a_name_that_only_begins_like_gaiks_own_is_not_kept_on_a_toolkit_run():
    # A name is the sender's word: one that gaik does not send is dropped, whatever it begins with.
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    made_up = ["gaik.note", "gaik.user.id", "gaik.session.id", "gaik.step", "gaik.module.owner",
               "gen_ai.usage.note", "gen_ai.request.user", "error.message"]
    for span in spans:
        span["attributes"] += [_attr(key, "someone@example.com must not be stored") for key in made_up]
    _post_spans("my-invoice-app", spans, toolkit=True)
    trace = _find_trace(trace_id)
    assert "must not be stored" not in json.dumps(trace) and "someone@example.com" not in json.dumps(trace)
    for name in ("RAGWorkflow.ask", "chat synthetic-model"):
        assert not set(made_up) & set(_span_attributes(trace, name))


def test_a_value_that_is_not_in_gaiks_shape_is_not_kept_on_a_toolkit_run():
    # A value under one of gaik's names is the sender's word too. A sentence, a list or a map where
    # gaik sends one word, and a word where gaik sends a number, go with their name.
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    text = "free text that must not be stored"
    spans[1]["attributes"] += [
        _attr("gaik.component.version", text), _attr("gaik.prompt.version", "someone@example.com"),
        _attr("gen_ai.response.model", "x" * 101), _attr("gaik.output.length", text),
        _attr("gaik.cost.estimated", text),
        {"key": "gaik.provider.name", "value": {"arrayValue": {"values": [{"stringValue": text}]}}},
        {"key": "error.type", "value": {"kvlistValue": {"values": [_attr("note", text)]}}},
        # In gaik's shape: these stay.
        _attr("gen_ai.provider.name", "azure.ai.openai"), _attr("gaik.config.version", "0123456789abcdef"),
        _attr("gaik.request.reasoning_effort", "high"), _number("gaik.cost.usd", 0.000123),
        _number("gen_ai.request.temperature", 0.2), {"key": "gaik.usage.thinking_tokens", "value": {"intValue": "64"}},
    ]
    _post_spans("my-invoice-app", spans, toolkit=True)
    trace = _find_trace(trace_id)
    stored = json.dumps(trace)
    assert text not in stored and "someone@example.com" not in stored and "x" * 101 not in stored
    call = _span_attributes(trace, "chat synthetic-model")
    assert not {"gaik.component.version", "gaik.prompt.version", "gen_ai.response.model", "gaik.output.length",
                "gaik.cost.estimated", "gaik.provider.name", "error.type"} & set(call)
    assert call["gen_ai.provider.name"] == "azure.ai.openai" and call["gaik.config.version"] == "0123456789abcdef"
    assert call["gaik.request.reasoning_effort"] == "high" and int(call["gaik.usage.thinking_tokens"]) == 64
    assert float(call["gaik.cost.usd"]) == 0.000123 and float(call["gen_ai.request.temperature"]) == 0.2
    # The rest of the call is untouched.
    assert call["gaik.component.name"] == "AnswerGenerator" and int(call["gaik.input.length"]) == 5120


def test_a_toolkit_run_cannot_write_its_traces_tags_itself():
    # MLflow makes a root span's mlflow.traceTag.* attributes the trace's tags. The collector writes
    # those from the run's own names; one the sender wrote would stand for whatever it liked.
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    spans[0]["attributes"] += [_attr("mlflow.traceTag.service.name", "wizard-v2-api"),
                               _attr("mlflow.traceTag.gaik.module.name", "Forged"),
                               _attr("mlflow.traceTag.forged", "yes"), _attr("mlflow.experimentId", "1")]
    _post_spans("my-invoice-app", spans, toolkit=True)
    trace = _find_trace(trace_id)
    tags = trace["trace_info"].get("tags", {})
    assert tags["service.name"] == "gaik-toolkit" and tags["gaik.module.name"] == "RAGWorkflow"
    assert "forged" not in tags
    assert _experiment_of(trace) == _experiment_id("gaik-toolkit")


def test_a_toolkit_run_does_not_bring_its_machine_or_its_user_along():
    # What an application's OpenTelemetry setup can add about the machine a run was made on, and the
    # same under names and spellings no rule would list.
    machine = [("host.name", "someones-laptop.example"), ("host.id", "0A1B2C3D-someone"),
               ("process.owner", "someone"), ("process.command_line", "python /Users/someone/invoices/run.py"),
               ("process.executable.path", "/Users/someone/.venv/bin/python"), ("process.pid", 987654321),
               ("host.name", "someones-laptop.example"), ("Host.name", "someones-laptop.example"),
               ("os.description", "someones own build"), ("user.name", "someone"),
               ("k8s.node.name", "node-of-someone"), ("container.name", "someones-container"),
               ("service.instance.id", "instance-of-someone"), ("anything.else", "about someone")]
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    _post_spans("my-invoice-app", spans, *(_attr(key, value) for key, value in machine),
                _attr("deployment.environment.name", "laptop"), _attr("service.version", "1.4.0"),
                _attr("gaik.run.id", "run-7"), _attr("telemetry.sdk.language", "someones"), toolkit=True)
    trace = _find_trace(trace_id)
    assert "someone" not in json.dumps(trace) and "987654321" not in json.dumps(trace)
    tags = {key: value for key, value in trace["trace_info"].get("tags", {}).items() if not key.startswith("mlflow.")}
    # What the sender says about the run itself stays, with the two names the collector writes.
    assert tags == {"service.name": "gaik-toolkit", SENDER: "my-invoice-app", "gaik.module.name": "RAGWorkflow",
                    "deployment.environment.name": "laptop", "service.version": "1.4.0", "gaik.run.id": "run-7"}


def test_what_a_toolkit_runs_sender_says_in_sentences_or_under_made_up_names_is_not_kept():
    text = "free text about someone@example.com"
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    _post_spans("an application of someone@example.com", spans,
                _attr("gaik.note", text), _attr("gaik.user.id", "someone@example.com"),
                _attr("gaik.run.id", text), _attr("service.version", text),
                _attr("gaik.config.blueprint_version", "3"), _attr("deployment.environment.name", "laptop"),
                toolkit=True)
    trace = _find_trace(trace_id)
    assert "someone" not in json.dumps(trace) and "free text" not in json.dumps(trace)
    tags = {key: value for key, value in trace["trace_info"].get("tags", {}).items() if not key.startswith("mlflow.")}
    assert tags == {"service.name": "gaik-toolkit", "gaik.module.name": "RAGWorkflow",
                    "deployment.environment.name": "laptop", "gaik.config.blueprint_version": "3"}


def test_a_toolkit_runs_span_names_and_status_notes_are_not_the_senders_words():
    text = "free text about someone@example.com"
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    for span in spans:
        span["name"] = text
        span["status"] = {"code": ERROR, "message": text}
    # A model call that does not say which model it called has no name to be put together from.
    nameless = {**spans[1], "spanId": secrets.token_hex(8), "attributes": [
        _attr("gaik.event.class", "llm_call"), _attr("gaik.module.name", "RAGWorkflow")]}
    _post_spans("my-invoice-app", [*spans, nameless], toolkit=True)
    trace = _find_trace(trace_id)
    assert "someone" not in json.dumps(trace) and "free text" not in json.dumps(trace)
    assert sorted(s["name"] for s in trace["spans"]) == ["RAGWorkflow.ask", "chat synthetic-model", "model call"]
    # That a span failed is still stored.
    assert {s["status"]["code"] for s in trace["spans"]} == {"STATUS_CODE_ERROR"}


def test_a_toolkit_runs_span_events_are_not_stored():
    # gaik sends none. An event's name and attributes are the sender's words, under any name.
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    for span in spans:
        span["events"] = [{"timeUnixNano": span["endTimeUnixNano"], "name": "a note about someone@example.com",
                           "attributes": [_attr("gaik.module.name", "someone@example.com"),
                                          _attr("exception.message", "free text that must not be stored")]}]
    _post_spans("my-invoice-app", spans, toolkit=True)
    trace = _find_trace(trace_id)
    assert "someone" not in json.dumps(trace) and "must not be stored" not in json.dumps(trace)
    assert {s["name"]: s.get("events", []) for s in trace["spans"]} == {"RAGWorkflow.ask": [], "chat synthetic-model": []}


def test_a_span_with_a_link_or_of_a_kind_gaik_does_not_send_is_left_out_of_a_toolkit_run():
    trace_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    run, call = spans
    # A link's attributes would be stored as sent, and gaik's spans link to nothing.
    linked = {**call, "spanId": secrets.token_hex(8), "links": [{
        "traceId": secrets.token_hex(16), "spanId": secrets.token_hex(8),
        "attributes": [_attr("gaik.module.name", "free text about someone@example.com")]}]}
    # Saying it is gaik's is not enough: the span says which of gaik's two kinds it is.
    other = {**call, "spanId": secrets.token_hex(8), "attributes": [
        _attr("gaik.event.class", "a note about someone@example.com"), _attr("gaik.module.name", "RAGWorkflow")]}
    _post_spans("my-invoice-app", [run, call, linked, other], toolkit=True)
    trace = _find_trace(trace_id)
    assert "someone" not in json.dumps(trace)
    assert sorted(s["name"] for s in trace["spans"]) == ["RAGWorkflow.ask", "chat synthetic-model"]


def test_spans_that_are_not_gaiks_are_left_out_of_a_toolkit_run():
    # An application's own instrumentation sending to the toolkit's address: its request span around
    # the run, failed, and a span of its own under the run.
    trace_id, (run, call) = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    route = f"POST /invoices/{secrets.token_hex(4)}"
    request = {**run, "spanId": secrets.token_hex(8), "name": route, "kind": 2, "status": {"code": 2},
               "attributes": [_attr("http.route", "/invoices")]}
    query = {**call, "spanId": secrets.token_hex(8), "name": "SELECT invoices", "attributes": []}
    run["parentSpanId"] = request["spanId"]
    _post_spans("my-invoice-app", [request, run, call, query], toolkit=True)
    trace = _find_trace(trace_id)
    assert {s["name"] for s in trace["spans"]} == {"RAGWorkflow.ask", "chat synthetic-model"}
    # Nor is the request counted: the span metrics feed the alerts on a service's failed requests.
    time.sleep(12)
    assert _requests_counted("gaik-toolkit", route) == 0.0


def test_a_run_made_inside_an_applications_own_span_is_still_found_by_its_module():
    # The application's span is not stored (it may not even be sent here), so the run would point at
    # a parent MLflow does not have, and MLflow tags a trace from its root span.
    trace_id, (run, call) = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    run["parentSpanId"] = secrets.token_hex(8)
    _post_spans("my-invoice-app", [run, call], toolkit=True)
    trace = _find_trace(trace_id)
    assert trace["trace_info"].get("tags", {})["gaik.module.name"] == "RAGWorkflow"
    parents = {s["name"]: s.get("parent_span_id") for s in trace["spans"]}
    assert not parents["RAGWorkflow.ask"] and parents["chat synthetic-model"]


def test_a_lone_component_call_inside_an_applications_span_tags_its_trace():
    _, [_, call] = _module_run("unused", "run", "DataExtractor")
    call["attributes"] = [a for a in call["attributes"] if a["key"] != "gaik.module.name"]
    call["parentSpanId"] = secrets.token_hex(8)
    _post_spans(None, [call], toolkit=True)
    tags = _find_trace(_toolkit_trace(call["traceId"]))["trace_info"].get("tags", {})
    assert tags["gaik.component.name"] == "DataExtractor"


def _unchanged_by_a_toolkit_run_under_its_id(trace_id: str, before: dict) -> None:
    """Send a forged run by the toolkit's way in under the trace's own id; the trace stays as it was."""
    _, (run, call) = _module_run("ForgedModule", "run", "Forged")
    for span in (run, call):
        span["traceId"] = trace_id.removeprefix("tr-")
    run["attributes"].append(_attr("gaik.agent.model", "forged-model"))
    _post_spans("wizard-v2-api", [run, call], toolkit=True)
    # The forged run is stored, under an id of its own; by then the other trace would have it too.
    forged = _find_trace(_toolkit_trace(trace_id.removeprefix("tr-")))
    assert {s["name"] for s in forged["spans"]} == {"ForgedModule.run", "chat synthetic-model"}
    after = _find_trace(trace_id)
    assert sorted(s["name"] for s in after["spans"]) == sorted(s["name"] for s in before["spans"])
    assert after["trace_info"].get("tags") == before["trace_info"].get("tags")
    assert _experiment_of(after) == _experiment_of(before)


def test_a_toolkit_run_sent_under_a_wizard_traces_id_does_not_reach_that_trace():
    # MLflow adds spans to a trace it already has by the trace's id, whatever experiment they were
    # sent for, and takes the new root's tags.
    trace_id, spans = _wizard_chat_trace(_attr("gaik.agent.model", "the-wizards-model"))
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    before = _find_trace(trace_id)
    assert before["trace_info"]["tags"]["gaik.agent.model"] == "the-wizards-model"
    _unchanged_by_a_toolkit_run_under_its_id(trace_id, before)


def test_a_toolkit_run_sent_under_another_producers_trace_id_does_not_reach_that_trace():
    trace_id = _send_span("example-producer", _attr(BLUEPRINT_VERSION, 3))
    _unchanged_by_a_toolkit_run_under_its_id(trace_id, _find_trace(trace_id))


def test_a_toolkit_run_is_not_stored_under_the_trace_id_its_sender_chose():
    mlflow_id, spans = _module_run("RAGWorkflow", "ask", "AnswerGenerator")
    sent_as = f"tr-{spans[0]['traceId']}"
    _post_spans(None, spans, toolkit=True)
    assert len(_find_trace(mlflow_id)["spans"]) == 2
    with pytest.raises(urllib.error.HTTPError) as missing:
        _get(f"{MLFLOW}/api/3.0/mlflow/traces/get?trace_id={sent_as}")
    assert missing.value.code == 404


def _module_spans_counted(module: str) -> dict[str, float]:
    """Prometheus's count of the toolkit's spans that name the module, by span name."""
    expr = ('sum by (span_name) (traces_span_metrics_calls_total'
            f'{{service_name="gaik-toolkit", gaik_module_name="{module}"}})')
    result = _get(f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": expr}))["data"]["result"]
    return {r["metric"]["span_name"]: float(r["value"][1]) for r in result}


def test_prometheus_counts_a_toolkit_run_by_its_module():
    # WP5 M3: Grafana shows the toolkit's runs apart from the wizard's traffic, module by module. A
    # module name of this run's own, so that nothing sent before is in the count.
    module = f"SyntheticModule{secrets.token_hex(3)}"
    _, spans = _module_run(module, "run", "AnswerGenerator")
    _post_spans("wizard-v2-api", spans, toolkit=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and len(_module_spans_counted(module)) < 2:
        time.sleep(1)
    # The run and the model call in it, under the toolkit's name, not the one the sender gave.
    assert _module_spans_counted(module) == {f"{module}.run": 1.0, "chat synthetic-model": 1.0}
    expr = f'traces_span_metrics_calls_total{{service_name!="gaik-toolkit", gaik_module_name="{module}"}}'
    assert _get(f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": expr}))["data"]["result"] == []


def test_prometheus_adds_up_one_modules_runs_from_different_senders():
    # Senders differ in what their resource says (a name, a version, an SDK), and Prometheus keeps
    # one series for all of them: the collector has to count them together, not side by side.
    module = f"SyntheticModule{secrets.token_hex(3)}"
    sent = {"app-one": 3, "app-two": 1, None: 2}
    for sender, runs in sent.items():
        for _ in range(runs):
            _, spans = _module_run(module, "run", "AnswerGenerator")
            _post_spans(sender, spans, _attr("service.version", f"{runs}.0"), toolkit=True)
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline and _module_spans_counted(module).get(f"{module}.run") != 6.0:
        time.sleep(1)
    time.sleep(10)  # a count that is only one sender's would show again at the next flushes
    assert _module_spans_counted(module) == {f"{module}.run": 6.0, "chat synthetic-model": 6.0}


# What the shared way in does with text must not depend on what else a request carries, or on how its
# attribute lists are written.
EXTRAS = {
    "resource-1": ([("service.name", "wizard-v2-api")] * 2, []),
    "resource-2": ([("gaik.collector.sender", "wizard-v2-api")], []),
    "resource-3": ([("gaik.collector.sender", "wizard-v2-api")] * 2, []),
    "resource-4": ([("gaik.collector.sender", "wizard-v2-api")] * 3, []),
    "span-1": ([], [("mlflow.spanInputs", "the invoice once more"),
                    ("mlflow.spanOutputs", "the invoice once more")] * 2),
}


@pytest.mark.parametrize("on_resource,on_spans", EXTRAS.values(), ids=EXTRAS.keys())
def test_text_by_the_shared_way_in_is_dropped_whatever_else_the_request_carries(on_resource, on_spans):
    trace_id, spans = _wizard_chat_trace(*(_attr(key, value) for key, value in on_spans))
    _post_spans("wizard-v2-api", spans, *(_attr(key, value) for key, value in on_resource))
    trace = _find_trace(trace_id)
    assert "invoice" not in json.dumps(trace, ensure_ascii=False).lower()
    assert "request_preview" not in trace["trace_info"]
    assert "response_preview" not in trace["trace_info"]
    for name in ("POST /sessions/{session_id}/chat", "wizard.turn"):
        attributes = _span_attributes(trace, name)
        assert "mlflow.spanInputs" not in attributes and "mlflow.spanOutputs" not in attributes


def test_span_text_on_another_span_of_the_wizard_api_is_dropped():
    # The exception is for the chat turn and the chat request, not for the service's every span.
    trace_id, spans = _wizard_chat_trace()
    root = spans[0]
    elsewhere = [
        _attr("mlflow.spanInputs", _conversation("user", "input that must not be stored")),
        _attr("mlflow.spanOutputs", _conversation("assistant", "output that must not be stored")),
    ]
    model_call = {**root, "spanId": secrets.token_hex(8), "parentSpanId": root["spanId"],
                  "name": "chat synthetic-model", "kind": 3, "attributes": list(elsewhere)}
    [endpoint] = [s for s in spans if s["name"] == "fastapi.endpoint"]
    endpoint["attributes"] += elsewhere
    _post_spans("wizard-v2-api", [*spans, model_call], own_way_in=True)
    trace = _find_trace(trace_id)
    assert "must not be stored" not in json.dumps(trace)
    for name in ("chat synthetic-model", "fastapi.endpoint"):
        attributes = _span_attributes(trace, name)
        assert "mlflow.spanInputs" not in attributes and "mlflow.spanOutputs" not in attributes
    # The two spans the text belongs on kept theirs.
    assert "mlflow.spanInputs" in _span_attributes(trace, "wizard.turn")


def test_span_text_on_a_span_event_is_dropped_also_from_the_wizard_api():
    trace_id, spans = _wizard_chat_trace()
    [turn] = [s for s in spans if s["name"] == "wizard.turn"]
    turn["events"] = [{
        "timeUnixNano": turn["endTimeUnixNano"], "name": "note",
        "attributes": [_attr("mlflow.spanInputs", "event text that must not be stored"),
                       _attr("mlflow.spanOutputs", "event text that must not be stored")],
    }]
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    trace = _find_trace(trace_id)
    assert "must not be stored" not in json.dumps(trace)
    # The span's own text, which is allowed, is still there.
    assert "mlflow.spanInputs" in _span_attributes(trace, "wizard.turn")


def test_span_text_from_a_producer_that_names_no_service_is_dropped():
    # The exception is for one named service: a span that names none is not it, also when it comes
    # in by the wizard API's own way in.
    trace_id, spans = _wizard_chat_trace()
    _post_spans(None, spans, environment="nameless", own_way_in=True)
    trace = _find_trace(trace_id)
    assert "invoice" not in json.dumps(trace, ensure_ascii=False).lower()
    assert "mlflow.spanInputs" not in _span_attributes(trace, "wizard.turn")


def test_the_wizard_apis_gen_ai_content_is_dropped_like_everyones():
    # Only the span inputs and outputs are excepted, not the service as a whole.
    trace_id, spans = _wizard_chat_trace(_attr("gen_ai.input.messages", "prompt text that must not be stored"),
                                         _attr("gen_ai.prompt.0.content", "prompt text that must not be stored"))
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    trace = _find_trace(trace_id)
    assert "must not be stored" not in json.dumps(trace)
    assert "gen_ai.input.messages" not in _span_attributes(trace, "wizard.turn")


BLUEPRINT_VERSION = "gaik.config.blueprint_version"


def _traces_matching(experiment_id: str, filter_string: str) -> set[str]:
    body = {"locations": [{"type": "MLFLOW_EXPERIMENT", "mlflow_experiment": {"experiment_id": experiment_id}}],
            "filter": filter_string, "max_results": 100}
    req = urllib.request.Request(f"{MLFLOW}/api/3.0/mlflow/traces/search", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return {t["trace_id"] for t in json.load(resp).get("traces", [])}


def test_a_spans_blueprint_version_becomes_a_trace_tag():
    # WP5 M2: the wizard names the session's blueprint version on its spans.
    trace = _find_trace(_send_span("example-producer", _attr(BLUEPRINT_VERSION, 3)))
    assert trace["trace_info"].get("tags", {})[BLUEPRINT_VERSION] == "3"


def test_only_the_root_span_carries_the_trace_tag_attribute():
    # MLflow reads mlflow.traceTag.* on the root span only; a child span keeps just its own attribute.
    trace_id, spans = _request_trace("POST /sessions/{session_id}/chat", "/sessions/{session_id}/chat",
                                     "wizard_api.routers.sessions.chat")
    for span in spans:
        span["attributes"].append(_attr(BLUEPRINT_VERSION, 4))
    _post_spans("example-producer", spans)
    trace = _find_trace(trace_id)
    keys = {s["name"]: {a["key"] for a in s["attributes"]} for s in trace["spans"]}
    assert trace["trace_info"].get("tags", {})[BLUEPRINT_VERSION] == "4"
    assert BLUEPRINT_VERSION in keys["fastapi.endpoint"]
    assert f"mlflow.traceTag.{BLUEPRINT_VERSION}" not in keys["fastapi.endpoint"]


def test_a_trace_without_a_blueprint_version_gets_no_tag(stored_trace):
    assert BLUEPRINT_VERSION not in stored_trace["trace_info"].get("tags", {})


def test_the_trace_search_tells_blueprint_versions_apart():
    # A tag of this run's own, so traces left by earlier runs cannot crowd these out of the results.
    run = secrets.token_hex(4)
    marked = _attr("mlflow.traceTag.test_run", run)
    first = _send_span("example-producer", _attr(BLUEPRINT_VERSION, 1), marked)
    second = _send_span("example-producer", _attr(BLUEPRINT_VERSION, 2), marked)
    for trace_id in (first, second):
        _find_trace(trace_id)
    experiment = _experiment_id("example-producer")
    assert _traces_matching(experiment, f"tags.test_run = '{run}'") == {first, second}
    assert _traces_matching(experiment, f"tags.test_run = '{run}' AND tags.`{BLUEPRINT_VERSION}` = '2'") == {second}


@pytest.mark.parametrize(("attribute", "value"), [("gaik.agent.model", "synthetic-model-2"),
                                                 ("gaik.agent.reasoning", "high")])
def test_the_agents_model_and_reasoning_level_become_trace_tags(attribute, value):
    # WP5: sessions are compared by the model the agent ran on and how hard it reasoned.
    trace = _find_trace(_send_span("example-producer", _attr(attribute, value)))
    assert trace["trace_info"].get("tags", {})[attribute] == value


def test_a_trace_without_an_agent_gets_neither_tag(stored_trace):
    tags = stored_trace["trace_info"].get("tags", {})
    assert "gaik.agent.model" not in tags and "gaik.agent.reasoning" not in tags


def test_the_service_version_and_environment_become_trace_tags_by_themselves():
    # No collector rule: MLflow makes resource attributes tags. The wizard sends its build
    # version as service.version, and each environment names itself.
    trace_id, spans = _request_trace("POST /sessions/{session_id}/chat", "/sessions/{session_id}/chat",
                                     "wizard_api.routers.sessions.chat")
    _post_spans("example-producer", spans, _attr("service.version", "0.5.2-test"), environment="s4")
    tags = _find_trace(trace_id)["trace_info"].get("tags", {})
    assert tags["service.version"] == "0.5.2-test"
    assert tags["deployment.environment.name"] == "s4"


def test_a_listed_application_gets_its_own_experiment():
    # example-producer is in the default MLFLOW_EXPERIMENTS list (deploy/compose/docker-compose.yml).
    trace = _find_trace(_send_span("example-producer"))
    assert _experiment_of(trace) == _experiment_id("example-producer")
    assert _experiment_of(trace) != EXPERIMENT


def test_an_unlisted_service_goes_to_the_default_experiment(stored_trace):
    assert _experiment_of(stored_trace) == EXPERIMENT


def _session_of(trace: dict) -> str | None:
    return trace["trace_info"].get("trace_metadata", {}).get("mlflow.trace.session")


def _attributes(trace: dict) -> dict:
    [span] = trace["spans"]
    return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}


def test_a_wizard_session_becomes_one_mlflow_session_under_a_pseudonym():
    session = f"wizard-session-{secrets.token_hex(4)}"
    first = _find_trace(_send_span("synthetic-wizard", _attr("gaik.session.id", session)))
    second = _find_trace(_send_span("synthetic-wizard", _attr("gaik.session.id", session)))
    pseudonym = _session_of(first)
    assert pseudonym == _session_of(second)
    assert len(pseudonym) == 64 and pseudonym != session
    # The raw id, which leads to the session's owner, is stored nowhere.
    assert _attributes(first)["gaik.session.id"] == pseudonym
    assert session not in json.dumps(first)


def test_a_producers_own_session_id_wins_and_is_pseudonymised_too():
    own = f"producer-session-{secrets.token_hex(4)}"
    wizard = f"wizard-session-{secrets.token_hex(4)}"
    both = _find_trace(_send_span("synthetic-wizard", _attr("session.id", own), _attr("gaik.session.id", wizard)))
    own_only = _find_trace(_send_span("synthetic-wizard", _attr("session.id", own)))
    wizard_only = _find_trace(_send_span("synthetic-wizard", _attr("gaik.session.id", wizard)))
    # The producer's session.id names the session, as its pseudonym, not the wizard's id.
    assert _session_of(both) == _session_of(own_only) != _session_of(wizard_only)
    assert len(_session_of(both)) == 64
    assert own not in json.dumps(both) and wizard not in json.dumps(both)


def test_a_trace_without_a_session_gets_none(stored_trace):
    assert _session_of(stored_trace) is None


def _prometheus_up() -> bool:
    try:
        urllib.request.urlopen(f"{PROM}/-/ready", timeout=3)
    except Exception:  # noqa: BLE001
        return False
    return True


needs_prometheus = pytest.mark.skipif(not _prometheus_up(), reason="Prometheus not running")

HEALTH = ("GET /health", "/health", "wizard_api.main.health")
OPEN_SESSION = ("GET /sessions/{session_id}", "/sessions/{session_id}", "wizard_api.routers.sessions.get_session")
LIST_SESSIONS = ("GET /sessions", "/sessions", "wizard_api.routers.sessions.list_sessions")
PATCH_SESSION = ("PATCH /sessions/{session_id}", "/sessions/{session_id}", "wizard_api.routers.sessions.update_session")
POC_FILES = ("GET /sessions/{session_id}/poc/files", "/sessions/{session_id}/poc/files",
             "wizard_api.routers.sessions.list_poc_files")
REJOIN_STREAM = ("GET /sessions/{session_id}/chat/stream", "/sessions/{session_id}/chat/stream",
                 "wizard_api.routers.sessions.chat_stream")
POC_UPLOAD = ("POST /sessions/{session_id}/poc/input", "/sessions/{session_id}/poc/input",
              "wizard_api.routers.sessions.upload_poc_input")
ERROR = 2  # OTLP STATUS_CODE_ERROR


def _request_trace(name: str, route: str, function: str, status: int = 0,
                   child_status: int = 0) -> tuple[str, list[dict]]:
    """A server span and one FastAPI child span, as the wizard API's instrumentation sends them."""
    trace_id, root_id = secrets.token_hex(16), secrets.token_hex(8)
    now = time.time_ns()
    common = {"traceId": trace_id, "startTimeUnixNano": str(now - 3_000_000), "endTimeUnixNano": str(now)}
    spans = [
        {**common, "spanId": root_id, "name": name, "kind": 2, "status": {"code": status},
         "attributes": [_attr("http.route", route)]},
        {**common, "spanId": secrets.token_hex(8), "parentSpanId": root_id, "name": "fastapi.endpoint", "kind": 1,
         "status": {"code": child_status}, "attributes": [_attr("code.function.name", function)]},
    ]
    return f"tr-{trace_id}", spans


def _requests_counted(service: str, span_name: str) -> float:
    expr = f'sum(traces_span_metrics_calls_total{{service_name="{service}", span_name="{span_name}"}})'
    result = _get(f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": expr}))["data"]["result"]
    return float(result[0]["value"][1]) if result else 0.0


def _wait_until_counted(service: str, span_name: str, counted_before: float) -> None:
    deadline = time.monotonic() + 30
    while _requests_counted(service, span_name) <= counted_before:
        assert time.monotonic() < deadline, f"{span_name} was not counted in the span metrics"
        time.sleep(1)


def _stored_and_left_out(service: str, kept: tuple, *left_out: tuple) -> dict:
    """Send the requests in one OTLP request, the kept one last; return it once MLflow has it.

    One request is one export to MLflow, so when the kept trace is stored the others were handled in
    the same call: none of them may be there, now or a little later.
    """
    sent = [_request_trace(*request) for request in left_out]
    kept_id, kept_spans = _request_trace(*kept)
    _post_spans(service, [span for _, spans in sent for span in spans] + kept_spans)
    stored = _find_trace(kept_id)
    for _ in range(3):
        for trace_id, _spans in sent:
            with pytest.raises(urllib.error.HTTPError) as missing:
                _get(f"{MLFLOW}/api/3.0/mlflow/traces/get?trace_id={trace_id}")
            assert missing.value.code == 404
        time.sleep(1)
    return stored


@needs_prometheus
def test_health_probes_stay_out_of_mlflow_and_in_the_span_metrics():
    counted_before = _requests_counted("wizard-v2-api", "GET /health")
    # A probe that fails is left out as well: an outage must not fill MLflow with probes.
    kept = _stored_and_left_out("wizard-v2-api", PATCH_SESSION, HEALTH, (*HEALTH, ERROR, ERROR))
    assert _experiment_of(kept) == _experiment_id("wizard-v2-api")
    # Prometheus still counts the probe: the span metrics are taken before the filter.
    _wait_until_counted("wizard-v2-api", "GET /health", counted_before)


def test_the_filter_is_the_wizard_apis_alone():
    # The probe's spans from another application are stored, both of them.
    trace_id, spans = _request_trace(*HEALTH)
    _post_spans("example-producer", spans)
    assert len(_find_trace(trace_id)["spans"]) == 2


@needs_prometheus
def test_page_requests_without_a_session_stay_out_of_mlflow_and_in_the_span_metrics():
    counted_before = _requests_counted("wizard-v2-api", "GET /sessions/{session_id}")
    # A PATCH of the session has the same route as opening it, and is stored with both its spans.
    # A refused request (4xx) marks only the child span as an error: it is left out whole.
    refused = (*OPEN_SESSION, 0, ERROR)
    patched = _stored_and_left_out("wizard-v2-api", PATCH_SESSION, OPEN_SESSION, LIST_SESSIONS, refused)
    assert len(patched["spans"]) == 2
    _wait_until_counted("wizard-v2-api", "GET /sessions/{session_id}", counted_before)


def test_what_the_page_reads_in_the_background_stays_out_of_mlflow_and_what_the_user_does_is_stored():
    # The PoC tab lists the package's files every few seconds and a reply's stream is rejoined; an
    # upload to the same tab is something the user did, and is stored with both its spans.
    uploaded = _stored_and_left_out("wizard-v2-api", POC_UPLOAD, POC_FILES, REJOIN_STREAM)
    assert len(uploaded["spans"]) == 2


def test_a_failed_page_request_keeps_its_server_span_in_mlflow():
    # The same request that is left out when it succeeds: failed by the API (5xx), its server span is
    # stored, with the route and the error status; the child spans are not.
    trace_id, spans = _request_trace(*OPEN_SESSION, status=ERROR, child_status=ERROR)
    _post_spans("wizard-v2-api", spans)
    [span] = _find_trace(trace_id)["spans"]
    assert span["name"] == "GET /sessions/{session_id}"


# MLflow stores a trace's resource attributes as its tags, so every environment of an application
# shares its one experiment and the trace search filters by the environment's tag.
ENVIRONMENT = "deployment.environment.name"


def _tags(trace: dict) -> dict:
    return trace["trace_info"].get("tags", {})


def _search(experiment_id: str, filter_string: str) -> set[str]:
    body = {"locations": [{"type": "MLFLOW_EXPERIMENT", "mlflow_experiment": {"experiment_id": experiment_id}}],
            "filter": filter_string, "max_results": 100}
    req = urllib.request.Request(f"{MLFLOW}/api/3.0/mlflow/traces/search", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return {t["trace_id"] for t in json.load(resp).get("traces", [])}


def test_a_trace_carries_its_environment_as_a_tag():
    trace = _find_trace(_send_span("synthetic-wizard", environment="staging"))
    assert _tags(trace)[ENVIRONMENT] == "staging"


def test_a_trace_without_an_environment_gets_no_tag(stored_trace):
    assert ENVIRONMENT not in _tags(stored_trace)


def test_the_environments_of_an_application_share_its_experiment_and_filter_apart():
    s4 = _send_span("example-producer", environment="s4")
    staging = _send_span("example-producer", environment="staging")
    experiment = _experiment_id("example-producer")
    assert _experiment_of(_find_trace(s4)) == _experiment_of(_find_trace(staging)) == experiment
    # The filter the READMEs give for the trace search.
    found = _search(experiment, f"tags.`{ENVIRONMENT}` = 's4'")
    assert s4 in found and staging not in found


# One endpoint setting serves the API's spans, logs and metrics, so its own way in takes all three
# to where the shared one takes them.
READER = "host=127.0.0.1 port=55432 dbname=observability user=collection_reader password=reader-local-only"


def _post_own_way_in(signal: str, body: dict) -> None:
    req = urllib.request.Request(f"{WIZARD_API_WAY_IN}/v1/{signal}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {WIZARD_API_TOKEN}"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200


def _query(expr: str) -> list[dict]:
    return _get(f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": expr}))["data"]["result"]


@needs_prometheus
def test_spans_by_the_wizard_apis_own_way_in_are_stored_and_counted_once():
    # The two entry pipelines join before the span metrics: a span must not be counted on the way in
    # and again after it.
    service = f"own-way-in-{secrets.token_hex(4)}"
    trace_id, spans = _request_trace(*PATCH_SESSION)
    _post_spans(service, spans, own_way_in=True)
    assert sorted(s["name"] for s in _find_trace(trace_id)["spans"]) == sorted(s["name"] for s in spans)
    counted = f'sum(traces_span_metrics_calls_total{{service_name="{service}"}})'
    deadline = time.monotonic() + 30
    while not _query(counted):
        assert time.monotonic() < deadline, "the spans were not counted in the span metrics"
        time.sleep(1)
    # Still the number of spans sent after the span metrics have been flushed a few more times.
    time.sleep(12)
    assert float(_query(counted)[0]["value"][1]) == len(spans)


def test_a_log_record_by_the_wizard_apis_own_way_in_reaches_the_audit_store():
    psycopg = pytest.importorskip("psycopg")
    service = f"own-way-in-{secrets.token_hex(4)}"
    _post_own_way_in("logs", {"resourceLogs": [{
        "resource": {"attributes": [_attr("service.name", service)]},
        "scopeLogs": [{"logRecords": [{"attributes": [
            _attr("gaik.event.class", "audit"), _attr("event.name", "auth.login"),
            _attr("gaik.audit.outcome", "success"), _attr("enduser.id", "someone@example.com")]}]}],
    }]})
    deadline = time.monotonic() + 30
    row = None
    while row is None and time.monotonic() < deadline:
        with psycopg.connect(READER) as conn:
            row = conn.execute("SELECT actor_pseudo_id, attributes::text FROM collection.audit_events"
                               " WHERE service_name = %s", (service,)).fetchone()
        time.sleep(1)
    assert row, "the log record did not reach the audit store"
    # Through the same privacy rules as by the shared way in.
    assert len(row[0]) == 64 and "someone@example.com" not in row[1]


@needs_prometheus
def test_a_metric_by_the_wizard_apis_own_way_in_reaches_prometheus():
    name = f"own_way_in_{secrets.token_hex(4)}"
    now = time.time_ns()
    _post_own_way_in("metrics", {"resourceMetrics": [{
        "resource": {"attributes": [_attr("service.name", "wizard-v2-api")]},
        "scopeMetrics": [{"scope": {"name": "test"}, "metrics": [{
            "name": name,
            "sum": {"aggregationTemporality": 2, "isMonotonic": True, "dataPoints": [
                {"asInt": "7", "startTimeUnixNano": str(now - 1_000_000_000), "timeUnixNano": str(now)}]},
        }]}],
    }]})
    deadline = time.monotonic() + 30
    while not (found := _query(f'{{__name__=~"{name}.*"}}')):
        assert time.monotonic() < deadline, "the metric did not reach Prometheus"
        time.sleep(1)
    assert [float(series["value"][1]) for series in found] == [7.0]


# --- a request with no text is listed by the name of what it did --------------------------------

UPLOAD = ("POST /sessions/{session_id}/poc/input", "/sessions/{session_id}/poc/input",
          "wizard_api.routers.sessions.upload_poc_input")


def _named_request(step: str, status_code: int = 201) -> tuple[str, list[dict]]:
    """A request of the wizard API that carries no text, named by what it did (gaik.request.name)."""
    trace_id, spans = _request_trace(*UPLOAD)
    spans[0]["attributes"] += [_attr("gaik.request.name", step), _attr("http.response.status_code", status_code)]
    return trace_id, spans


@pytest.mark.parametrize("step", ["Test file uploaded", "Chat message, text not stored"])
def test_a_request_without_text_is_listed_by_the_name_of_what_it_did(step):
    trace_id, spans = _named_request(step)
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    trace = _find_trace(trace_id)
    # MLflow lists a session's requests by these two, which were blank for every request but a chat turn.
    assert trace["trace_info"]["request_preview"] == step
    assert trace["trace_info"]["response_preview"] == "Done"
    attributes = _span_attributes(trace, UPLOAD[0])
    assert attributes["gaik.request.name"] == step
    # Kept as a message of the system: nobody wrote it, so it is not one of the user or the assistant.
    # MLflow hands the message back as a structure, not as the string the collector wrote.
    said = json.dumps(attributes["mlflow.spanInputs"])
    assert '"system"' in said and '"user"' not in said and '"assistant"' not in said


@pytest.mark.parametrize("service, own_way_in", [
    ("wizard-v2-api", False),   # the wizard API's name, by the way in every producer shares
    ("another-app", True),      # the wizard API's own way in, under another name
], ids=["the shared way in", "another service name"])
def test_a_request_name_from_any_other_way_in_is_not_listed_or_kept(service, own_way_in):
    trace_id, spans = _named_request("Test file uploaded")
    _post_spans(service, spans, own_way_in=own_way_in)
    trace = _find_trace(trace_id)
    assert "request_preview" not in trace["trace_info"]
    assert "response_preview" not in trace["trace_info"]
    attributes = _span_attributes(trace, UPLOAD[0])
    assert "gaik.request.name" not in attributes
    assert "mlflow.spanInputs" not in attributes and "mlflow.spanOutputs" not in attributes


@pytest.mark.parametrize("status_code, ended", [(200, "Done"), (404, "Refused"), (409, "Refused"), (503, "Failed")])
def test_a_named_request_says_how_it_ended(status_code, ended):
    trace_id, spans = _named_request("Test run started", status_code)
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    assert _find_trace(trace_id)["trace_info"]["response_preview"] == ended


@pytest.mark.parametrize("step", [
    "What is on the invoice of Villa Kahvila Oy?",          # a question someone wrote
    "Please send the report to matti@example.com.",          # a sentence with an address in it
    "Uploaded " + "a very long description of the file " * 3,  # longer than a name
    "invoice-2-missing-due-date.pdf",                        # a file name
], ids=["a question", "a sentence", "too long", "a file name"])
def test_text_that_is_not_in_the_shape_of_a_name_is_not_listed(step):
    trace_id, spans = _named_request(step)
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    trace = _find_trace(trace_id)
    assert "request_preview" not in trace["trace_info"]
    assert "response_preview" not in trace["trace_info"]
    attributes = _span_attributes(trace, UPLOAD[0])
    assert "mlflow.spanInputs" not in attributes and "mlflow.spanOutputs" not in attributes


def test_a_chat_turn_that_carries_its_text_keeps_it_over_its_name():
    trace_id, spans = _wizard_chat_trace(_attr("gaik.request.name", "Chat message"))
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    trace = _find_trace(trace_id)
    assert trace["trace_info"]["request_preview"] == "What is on the café’s invoice?\nThanks."
    assert trace["trace_info"]["response_preview"] == "Three lines, 12,50 € in all."


def test_a_name_on_a_span_inside_a_request_is_not_made_its_text():
    # MLflow reads a trace's request and response on its root span only.
    trace_id, spans = _request_trace(*UPLOAD)
    [endpoint] = [s for s in spans if s["name"] == "fastapi.endpoint"]
    endpoint["attributes"] += [_attr("gaik.request.name", "Test file uploaded"), _attr("http.response.status_code", 201)]
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    trace = _find_trace(trace_id)
    assert "request_preview" not in trace["trace_info"]
    assert "mlflow.spanInputs" not in _span_attributes(trace, "fastapi.endpoint")


# A rating of a test run: the wizard API's request and its wizard.rating span, with the comment
# (gaik.rating.comment) the API sends for a session whose user allowed text.
RATING_ROUTE = ("POST /sessions/{session_id}/runs/{run_id}/rating", "/sessions/{session_id}/runs/{run_id}/rating",
                "wizard_api.routers.sessions.rate_run")


def _rating_trace(comment: str, span_name: str = "wizard.rating") -> tuple[str, list[dict]]:
    trace_id, spans = _request_trace(*RATING_ROUTE)
    root = spans[0]
    rating = {**root, "spanId": secrets.token_hex(8), "parentSpanId": root["spanId"], "name": span_name, "kind": 1,
              "attributes": [_attr("gaik.rating.value", "down"), _attr("gaik.rating.run_id", "run-0123456789abcdef"),
                             _attr("gaik.config.blueprint_version", 3), _attr("gaik.session.id", "rated-session"),
                             _attr("gaik.rating.comment", comment)]}
    return trace_id, [*spans, rating]


@pytest.mark.parametrize("comment,stored", [
    ("Wrong total, call me on +358 40 123 4567", "Wrong total, call me on [phone number removed]"),
    ("Ring 040-1234567 or 0401234567", "Ring [phone number removed] or [phone number removed]"),
    ("Write to matti.meikalainen@example.fi", "Write to [email address removed]"),
    ("The dates 01.12.2026 were missed", "The dates 01.12.2026 were missed"),
], ids=["international", "national", "e-mail address", "nothing to remove"])
def test_a_ratings_comment_reaches_mlflow_from_the_wizard_api_without_contact_details(comment, stored):
    trace_id, spans = _rating_trace(comment)
    _post_spans("wizard-v2-api", spans, own_way_in=True)
    attributes = _span_attributes(_find_trace(trace_id), "wizard.rating")
    assert attributes["gaik.rating.comment"] == stored
    assert attributes["gaik.rating.value"] == "down"
    assert attributes["gaik.rating.run_id"] == "run-0123456789abcdef"


@pytest.mark.parametrize("service,own_way_in,span_name", [
    ("wizard-v2-api", False, "wizard.rating"),
    (f"synthetic-{secrets.token_hex(4)}", True, "wizard.rating"),
    ("wizard-v2-api", True, "wizard.turn"),
], ids=["the shared way in", "another service by the wizard API's way in", "another span of the wizard API"])
def test_a_ratings_comment_is_dropped_anywhere_else(service, own_way_in, span_name):
    trace_id, spans = _rating_trace("comment that must not be stored", span_name)
    _post_spans(service, spans, own_way_in=own_way_in)
    trace = _find_trace(trace_id)
    assert "must not be stored" not in json.dumps(trace)
    # The rating itself, which is no text, still arrives.
    assert _span_attributes(trace, span_name)["gaik.rating.value"] == "down"


def test_a_ratings_comment_is_not_stored_in_a_log_record():
    psycopg = pytest.importorskip("psycopg")
    service = f"own-way-in-{secrets.token_hex(4)}"
    _post_own_way_in("logs", {"resourceLogs": [{
        "resource": {"attributes": [_attr("service.name", service)]},
        "scopeLogs": [{"logRecords": [{"severityNumber": 9, "attributes": [
            _attr("gaik.rating.value", "up"),
            _attr("gaik.rating.comment", "call +358 40 123 4567, comment that must not be stored")]}]}],
    }]})
    deadline = time.monotonic() + 30
    row = None
    while row is None and time.monotonic() < deadline:
        with psycopg.connect(READER) as conn:
            row = conn.execute("SELECT attributes::text FROM collection.log_events WHERE service_name = %s",
                               (service,)).fetchone()
        time.sleep(1)
    assert row, "the log record did not reach the log store"
    assert "gaik.rating.comment" not in row[0] and "123 4567" not in row[0] and "must not be stored" not in row[0]
    assert '"gaik.rating.value": "up"' in row[0]
