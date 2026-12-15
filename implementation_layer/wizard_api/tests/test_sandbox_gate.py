"""The sandbox gate: the api asks it for runs and holds no cluster token itself.

The gate is served over a real socket and the api's runner talks to it, with only
the cluster faked.
"""

import json
import logging
import re
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from wizard_api import config, sandbox_gate
from wizard_api.services import sandbox_runner
from wizard_api.services.sandbox_runner import (
    GATE_TOKEN_HEADER,
    INSTANCE_LABEL,
    JOB_NAME_PREFIX,
    RUN_KIND_LABEL,
    SESSION_LABEL,
    RunLimitError,
    RunNotFoundError,
    SandboxNotConfiguredError,
    SandboxRunner,
    new_run_id,
)

TOKEN = "gate-test-token"
IMAGE = "registry.example/gaik/runner@sha256:" + "a" * 64
SESSION = "0b5b7b2b-a9ce-4896-b224-8d73614a9bb7"
OTHER_SESSION = "1c5b7b2b-a9ce-4896-b224-8d73614a9bb8"
CASE = "2d5b7b2b-a9ce-4896-b224-8d73614a9bb9"


class Gone(Exception):
    status = 404


class FakeCluster:
    """Both Kubernetes clients over one dict of Jobs."""

    def __init__(self):
        self.jobs = {}
        self.log = [b"first line\nsecond ", "line ä\n".encode()]
        self.relay = False

    # batch
    def create_namespaced_job(self, *, namespace, body, **_):
        self.jobs[body["metadata"]["name"]] = SimpleNamespace(
            metadata=SimpleNamespace(
                name=body["metadata"]["name"],
                labels=body["metadata"]["labels"],
                creation_timestamp="2026-12-15",
                deletion_timestamp=None,
            ),
            status=SimpleNamespace(conditions=None, succeeded=None, failed=None, active=1),
            body=body,
        )

    def read_namespaced_job_status(self, *, name, namespace):
        if name not in self.jobs:
            raise Gone
        return self.jobs[name]

    def list_namespaced_job(self, *, namespace, label_selector, **_):
        wanted = dict(part.split("=", 1) for part in label_selector.split(","))
        return SimpleNamespace(
            items=[j for j in self.jobs.values() if wanted.items() <= j.metadata.labels.items()]
        )

    def delete_namespaced_job(self, *, name, namespace, propagation_policy):
        if name not in self.jobs:
            raise Gone
        del self.jobs[name]

    # core
    def _pod(self, name):
        inits = [SimpleNamespace(name=sandbox_runner.RELAY_CONTAINER)] if self.relay else []
        state = SimpleNamespace(running=True, terminated=None)
        return SimpleNamespace(
            metadata=SimpleNamespace(name=name),
            spec=SimpleNamespace(init_containers=inits),
            status=SimpleNamespace(
                phase="Running",
                container_statuses=[
                    SimpleNamespace(name=sandbox_runner.RUN_CONTAINER, state=state)
                ],
            ),
        )

    def list_namespaced_pod(self, *, namespace, label_selector, **_):
        return SimpleNamespace(items=[self._pod(label_selector.removeprefix("job-name="))])

    def read_namespaced_pod(self, name, namespace):
        return self._pod(name)

    def read_namespaced_pod_log(self, *, container, follow=False, **_):
        if container == sandbox_runner.RELAY_CONTAINER:
            return "span relay: 3 deliveries refused\n"
        if follow:
            return SimpleNamespace(stream=lambda: iter(self.log))
        return SimpleNamespace(data=b"".join(self.log))


@pytest.fixture
def cluster(monkeypatch):
    fake = FakeCluster()
    monkeypatch.setenv("WIZARD_API_TOKEN", TOKEN)
    monkeypatch.setenv("WIZARD_SANDBOX_NAMESPACE", "gaik")
    monkeypatch.setenv("WIZARD_POC_RUNNER_IMAGE", IMAGE)
    monkeypatch.delenv(sandbox_runner.GATE_URL_ENV, raising=False)

    def load(self):
        self._batch = self._core = fake

    monkeypatch.setattr(SandboxRunner, "_load_clients", load)
    sandbox_runner._RELAY_NOTED.clear()
    yield fake
    config.forget_consumed_secret("WIZARD_API_TOKEN")


@pytest.fixture
def gate(cluster):
    """The gate's address, served as the sidecar serves it."""
    server = uvicorn.Server(
        uvicorn.Config(sandbox_gate.app, host="127.0.0.1", port=0, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def api(gate, monkeypatch):
    """The api's runner: the address of the gate, and no way to the cluster."""
    monkeypatch.setenv(sandbox_runner.GATE_URL_ENV, gate)
    runner = SandboxRunner()

    def refuse():
        raise AssertionError("the api went to the cluster itself")

    runner._load_clients = refuse
    return runner


def _job(cluster, run_id):
    return cluster.jobs[JOB_NAME_PREFIX + run_id]


# --- the runner through the gate -----------------------------------------------


def test_a_run_goes_its_whole_way_through_the_gate(api, cluster):
    run_id = api.create_run(SESSION, user_id="käyttäjä@example.org")

    assert api.status(run_id, session_id=SESSION).phase == "running"
    assert api.active_jobs() == 1
    assert api.run_kind(run_id) is None
    assert list(api.stream_logs(run_id)) == ["first line", "second line ä"]
    _job(cluster, run_id).status.succeeded = 1
    final = api.final_status(run_id)
    assert (final.phase, final.exit_code, final.finished) == ("succeeded", 0, True)
    assert api.read_log(run_id) == "first line\nsecond line ä\n"
    api.delete_run(run_id)
    assert cluster.jobs == {}


def test_the_gate_makes_the_same_job_as_a_runner_with_the_token(api, cluster, monkeypatch):
    run_id = new_run_id()
    api.create_run(SESSION, run_id=run_id, case_id=CASE, user_id="u")
    through_gate = _job(cluster, run_id).body
    cluster.jobs.clear()

    SandboxRunner(gate_url="").create_run(SESSION, run_id=run_id, case_id=CASE, user_id="u")

    assert through_gate == _job(cluster, run_id).body


def test_a_preflight_is_started_reused_and_named(api, cluster):
    first = api.start_check(SESSION, "abc123", user_id="u")
    again = api.start_check(SESSION, "abc123", user_id="u")

    assert again["run_id"] == first["run_id"] and again["reused"] is True
    assert api.run_kind(first["run_id"]) == "check"
    assert api.check_version(first["run_id"]) == "abc123"


def test_a_sessions_runs_go_and_the_others_stay(api, cluster):
    mine = api.create_run(SESSION)
    theirs = api.create_run(OTHER_SESSION)

    assert api.session_run_ids(SESSION) == [mine]
    api.delete_session_runs(SESSION)

    assert list(cluster.jobs) == [JOB_NAME_PREFIX + theirs]


@pytest.mark.parametrize("remove", ["run", "session"])
def test_what_the_relay_said_is_in_the_apis_log_once(api, cluster, caplog, remove):
    run_id = api.create_run(SESSION)
    cluster.relay = True

    with caplog.at_level(logging.WARNING, logger=sandbox_runner.logger.name):
        if remove == "run":
            api.delete_run(run_id)
        else:
            api.delete_session_runs(SESSION)

    assert [r.getMessage() for r in caplog.records].count(
        f"run {run_id}: span relay: 3 deliveries refused"
    ) == 1


# --- the runner's errors come through as themselves -----------------------------


def test_a_run_of_another_session_and_a_missing_run_are_not_found(api, cluster):
    run_id = api.create_run(SESSION)

    for ask in (
        lambda: api.status(run_id, session_id=OTHER_SESSION),
        lambda: api.status(new_run_id()),
        lambda: api.status("../../secrets"),
        lambda: list(api.stream_logs("no-run")),
        lambda: api.read_log(new_run_id()),
        lambda: api.delete_run(new_run_id()),
    ):
        with pytest.raises(RunNotFoundError):
            ask()


def test_the_run_limit_is_counted_at_the_gate(api, cluster, monkeypatch):
    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS_PER_USER", "1")
    api.create_run(SESSION, user_id="u")

    with pytest.raises(RunLimitError, match="as many runs"):
        api.create_run(OTHER_SESSION, user_id="u")


def test_a_gate_without_a_runner_image_says_so(api, cluster, monkeypatch):
    monkeypatch.delenv("WIZARD_POC_RUNNER_IMAGE")

    with pytest.raises(SandboxNotConfiguredError, match="no runner image"):
        api.create_run(SESSION)


def test_a_value_the_runner_refuses_is_a_value_error(api, cluster):
    with pytest.raises(ValueError, match="not a package version"):
        api.create_run(SESSION, kind="check", version="Not A Version")


def test_a_gate_that_does_not_answer_is_a_sandbox_that_is_not_there(cluster, monkeypatch):
    runner = SandboxRunner(gate_url="http://127.0.0.1:9")

    with pytest.raises(SandboxNotConfiguredError, match="does not answer"):
        runner.create_run(SESSION)
    with pytest.raises(SandboxNotConfiguredError, match="does not answer"):
        list(runner.stream_logs(new_run_id()))


def test_a_stream_that_breaks_off_is_an_error_not_an_end(api, cluster):
    run_id = api.create_run(SESSION)

    def breaks():
        yield b"first line\n"
        raise OSError("the cluster went away")

    cluster.log = breaks()

    with pytest.raises(httpx.HTTPError):
        list(api.stream_logs(run_id))


# --- what the gate refuses -------------------------------------------------------


OPERATIONS = sorted(r.path for r in sandbox_gate.app.routes)


def test_every_operation_asks_for_the_service_token(cluster):
    client = TestClient(sandbox_gate.app)
    assert len(OPERATIONS) == 12

    for path in OPERATIONS:
        assert client.post(path, json={}).status_code == 401, path
        wrong = client.post(path, json={}, headers={GATE_TOKEN_HEADER: "wrong"})
        assert wrong.status_code == 401, path


def test_without_a_token_of_its_own_the_gate_refuses_everyone(cluster, monkeypatch):
    monkeypatch.delenv("WIZARD_API_TOKEN")
    config.forget_consumed_secret("WIZARD_API_TOKEN")
    client = TestClient(sandbox_gate.app)

    assert client.post("/active_jobs", json={}).status_code == 401
    empty = client.post("/active_jobs", json={}, headers={GATE_TOKEN_HEADER: ""})
    assert empty.status_code == 401


@pytest.mark.parametrize(
    "field",
    [
        {"session_id": f"{SESSION}\n  hostNetwork: true"},
        {"session_id": "not-a-session"},
        {"run_id": "20261215120000-abcdef12\nspec: {}"},
        {"run_id": "x"},
        {"case_id": "../other"},
        {"kind": "anything"},
        {"image": "registry.example/another:latest"},
        {"namespace": "kube-system"},
        {"manifest": {"spec": {}}},
    ],
    ids=lambda f: json.dumps(f)[:40],
)
def test_a_request_names_a_run_and_nothing_of_its_job(cluster, field):
    client = TestClient(sandbox_gate.app, headers={GATE_TOKEN_HEADER: TOKEN})

    answer = client.post("/create_run", json={"session_id": SESSION, **field})

    assert answer.status_code == 422
    assert cluster.jobs == {}


def test_another_stacks_run_is_neither_read_nor_removed(api, cluster):
    run_id = api.create_run(SESSION)
    _job(cluster, run_id).metadata.labels[INSTANCE_LABEL] = "wizard-v2-other"

    for ask in (
        lambda: api.status(run_id),
        lambda: api.run_kind(run_id),
        lambda: api.read_log(run_id),
        lambda: list(api.stream_logs(run_id)),
        lambda: api.delete_run(run_id),
    ):
        with pytest.raises(RunNotFoundError):
            ask()
    api.delete_session_runs(SESSION)
    assert len(cluster.jobs) == 1


def test_the_gate_never_asks_another_gate(api, cluster):
    """The api's address is in the gate's environment too when it is set for every container."""
    run_id = api.create_run(SESSION)

    assert _job(cluster, run_id).metadata.labels[SESSION_LABEL] == SESSION
    assert RUN_KIND_LABEL not in _job(cluster, run_id).metadata.labels


def test_new_run_ids_are_ones_the_gate_takes():
    pattern = sandbox_gate.RunId.__metadata__[0].metadata[0].pattern
    for run_id in (new_run_id(), f"{new_run_id()}-chk"):
        assert re.match(pattern, run_id)
