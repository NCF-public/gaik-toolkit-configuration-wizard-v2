"""SandboxRunner: create a run, follow it, report where it got to (#91).

The Kubernetes client is faked so the whole lifecycle is exercised without a
cluster — what matters here is that the Job we submit is the one the reviewed
manifest describes, that output arrives during the run rather than at the end,
and that a run cut off at the deadline is not reported as a plain failure.
"""

import json
import re
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import yaml
from wizard_api.services import sandbox_runner
from wizard_api.services.sandbox_runner import (
    CHECK_DEADLINE_SECONDS,
    CHECK_KIND,
    CONTAINER_START_TIMEOUT_SECONDS,
    JOB_NAME_PREFIX,
    RELAY_CONTAINER,
    RUN_CONTAINER,
    RUN_KIND_LABEL,
    SESSION_LABEL,
    RunNotFoundError,
    RunNotStartedError,
    SandboxNotConfiguredError,
    SandboxRunner,
    job_name,
    new_run_id,
    render_job_manifest,
    runs_use_shared_key,
    status_from_job,
)
from wizard_api.telemetry import run_ref

IMAGE = "registry.example/gaik/wizard-v2-poc-runner:latest"
SESSION = "0b5b7b2b-a9ce-4896-b224-8d73614a9bb7"


# ---------------------------------------------------------------------------
# Run ids and names
# ---------------------------------------------------------------------------


def test_a_run_id_holds_nothing_of_the_sessions_id():
    """The id is stored in the monitoring stack, which knows the session by a pseudonym only."""
    letters = SESSION.replace("-", "")
    ids = [new_run_id() for _ in range(50)]

    for rid in ids:
        tail = rid.split("-", 1)[1]
        assert tail != letters[-8:]
        assert tail not in letters
    assert len(set(ids)) == 50  # two runs of one session in the same second get two names


def test_a_monitored_run_sends_the_stack_no_piece_of_the_sessions_id(toolkit_way_in):
    batch = FakeBatch()

    _runner(batch=batch).create_run(SESSION, monitored=True, blueprint_version="2")

    manifest = batch.created[0]["body"]
    sent = (
        _run_env(manifest)["OTEL_RESOURCE_ATTRIBUTES"]["value"]
        + {e["name"]: e for e in _relay(manifest)["env"]}["SPAN_RELAY_LABELS"]["value"]
    )
    assert SESSION not in sent
    assert SESSION.replace("-", "")[-8:] not in sent


def test_the_run_id_is_a_legal_job_name_component():
    rid = new_run_id(now=datetime(2026, 9, 29, 8, 30, 0, tzinfo=UTC))

    assert re.fullmatch(r"20260929083000-[0-9a-f]{8}", rid)
    assert job_name(rid).startswith(JOB_NAME_PREFIX)
    # DNS-1123 label: lowercase alphanumerics and dashes only.
    assert all(c.islower() or c.isdigit() or c == "-" for c in job_name(rid))


# ---------------------------------------------------------------------------
# The manifest we submit is the manifest that was reviewed
# ---------------------------------------------------------------------------


def test_the_rendered_job_keeps_the_isolation_the_manifest_sets():
    manifest = render_job_manifest(SESSION, "run-1", IMAGE)

    spec = manifest["spec"]
    assert spec["activeDeadlineSeconds"] == 600
    assert spec["backoffLimit"] == 0
    pod = spec["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    # Scratch space only — no hostPath, no PVC.
    for volume in pod["volumes"]:
        assert set(volume) <= {"name", "emptyDir"}


def test_the_rendered_job_names_the_session_the_run_and_the_image():
    manifest = render_job_manifest(SESSION, "run-1", IMAGE)

    assert manifest["metadata"]["name"] == "wizard-v2-poc-run-run-1"
    assert manifest["metadata"]["labels"]["wizard-v2/session-id"] == SESSION
    images = {c["image"] for c in manifest["spec"]["template"]["spec"]["containers"]}
    images |= {c["image"] for c in manifest["spec"]["template"]["spec"]["initContainers"]}
    assert images == {IMAGE}


def _fetch_env(manifest):
    init = manifest["spec"]["template"]["spec"]["initContainers"][0]
    return {e["name"]: e for e in init["env"]}


def test_the_job_of_the_staging_stack_addresses_the_staging_api(monkeypatch):
    monkeypatch.delenv("WIZARD_INSTANCE_NAME", raising=False)
    env = _fetch_env(render_job_manifest(SESSION, "r1", IMAGE))

    assert env["WIZARD_API_URL"]["value"] == "http://wizard-v2-api:8100"
    assert env["WIZARD_API_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == "wizard-v2-token"


def test_the_job_of_a_second_stack_addresses_its_own_api_and_token(monkeypatch):
    """A Job from the s4 stack that fetched from wizard-v2-api would run the
    staging stack's session (or none), with the staging token."""
    monkeypatch.setenv("WIZARD_INSTANCE_NAME", "wizard-v2-s4")
    env = _fetch_env(render_job_manifest(SESSION, "r1", IMAGE))

    assert env["WIZARD_API_URL"]["value"] == "http://wizard-v2-s4-api:8100"
    assert env["WIZARD_API_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == "wizard-v2-s4-token"


def test_an_image_still_carrying_the_registry_placeholder_is_refused():
    """Submitting it would create a Job that dies on ImagePullBackOff — the
    same check the shell script makes, before anything exists in the cluster."""
    with pytest.raises(SandboxNotConfiguredError, match="placeholder"):
        render_job_manifest(SESSION, "run-1", "image-registry/PROJECT_PLACEHOLDER/runner:latest")


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def _job(**status):
    return SimpleNamespace(status=SimpleNamespace(**status))


def test_a_finished_run_is_succeeded():
    assert status_from_job("r", _job(succeeded=1, conditions=[])).phase == "succeeded"


def test_a_running_run_is_running():
    assert status_from_job("r", _job(active=1, conditions=[])).phase == "running"


def test_a_run_that_has_not_started_is_pending():
    assert status_from_job("r", _job(conditions=[])).phase == "pending"


def test_a_deadline_is_reported_as_a_timeout_not_a_failure():
    """ "Your run was cut off at ten minutes" is a different thing to tell
    someone than "your PoC failed"."""
    job = _job(
        failed=1,
        conditions=[SimpleNamespace(type="Failed", reason="DeadlineExceeded", message="…")],
    )

    status = status_from_job("r", job)

    assert status.phase == "timeout"
    assert "ten-minute" in status.message


def _stopped_at_the_limit(ended_at=None, condition="Failed"):
    ended = SimpleNamespace(
        type=condition, reason="DeadlineExceeded", message="…", last_transition_time=ended_at
    )
    return _job(failed=1, conditions=[ended])


@pytest.fixture
def last_seen(monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(sandbox_runner, "_last_seen", seen)
    return seen


@pytest.mark.parametrize("started", [False, True])
def test_the_limit_is_known_while_the_pod_is_still_being_stopped(last_seen, started):
    """The Job says ``FailureTarget`` first, and ``Failed`` once its pod is gone. A run
    someone follows is read in between, and that answer is saved as its last."""
    last_seen["run-1"] = (started, datetime.now(UTC).timestamp())
    batch = FakeBatch()
    batch.read_namespaced_job_status = lambda name, namespace: _stopped_at_the_limit(
        datetime.now(UTC), condition="FailureTarget"
    )

    status = _runner(batch, FakeCore([])).final_status("run-1")

    assert status.phase == "timeout"
    assert ("passed its ten-minute limit" if started else "never started") in status.message


def test_a_run_that_waited_until_its_limit_is_told_as_never_started(last_seen):
    core = FakeCore([], pods=[_pod(started=False, phase="Pending")])
    assert _runner(core=core).status("run-1").phase == "pending"

    status = status_from_job("run-1", _stopped_at_the_limit(datetime.now(UTC)))

    assert status.phase == "timeout"
    assert "never started" in status.message


def test_a_run_that_started_is_told_as_stopped_at_its_limit(last_seen):
    core = FakeCore([], pods=[_pod(started=False, phase="Pending"), _pod()])
    runner = _runner(core=core)
    assert [runner.status("run-1").phase for _ in range(3)] == ["pending", "running", "running"]
    assert core.pod_reads == 2  # not asked again once it has started

    message = status_from_job("run-1", _stopped_at_the_limit(datetime.now(UTC))).message

    assert "passed its ten-minute limit" in message


@pytest.mark.parametrize("seen_waiting", [False, True])
def test_a_run_not_seen_near_its_end_is_not_said_to_have_never_started(last_seen, seen_waiting):
    now = datetime.now(UTC)
    if seen_waiting:
        last_seen["run-1"] = (False, (now - timedelta(minutes=5)).timestamp())

    message = status_from_job("run-1", _stopped_at_the_limit(now)).message

    assert "never" not in message
    assert "includes the time it waited" in message


def test_a_pod_that_cannot_be_read_leaves_the_jobs_own_word(last_seen):
    core = FakeCore([])
    core.read_namespaced_pod = lambda name, namespace: 1 / 0

    assert _runner(core=core).status("run-1").phase == "running"
    assert last_seen == {}


def test_a_real_failure_keeps_its_message():
    job = _job(
        failed=1,
        conditions=[SimpleNamespace(type="Failed", reason="BackoffLimitExceeded", message="boom")],
    )

    status = status_from_job("r", job)

    assert status.phase == "failed"
    assert status.message == "boom"


def test_finished_covers_every_terminal_phase():
    assert status_from_job("r", _job(succeeded=1, conditions=[])).finished
    assert not status_from_job("r", _job(active=1, conditions=[])).finished


# ---------------------------------------------------------------------------
# The lifecycle, against a fake cluster
# ---------------------------------------------------------------------------


class FakeBatch:
    def __init__(self, job=None, existing=None, sidecars=True, trial_error=None):
        self.created: list[dict] = []
        self.deleted: list[str] = []
        self._job = job or _job(active=1, conditions=[])
        # Jobs already in the project, as list_namespaced_job returns them.
        self.existing: list = list(existing or [])
        # Whether the cluster keeps an init container's restart setting, and the
        # Jobs it was asked to make as a trial (a dry run), which it never makes.
        self.sidecars, self.trial_error = sidecars, trial_error
        self.trials: list[dict] = []

    def create_namespaced_job(
        self, namespace, body, _request_timeout=None, dry_run=None, _preload_content=True
    ):
        if dry_run:
            self.trials.append(body)
            if self.trial_error:
                raise self.trial_error
            stored = json.loads(json.dumps(body))
            if not self.sidecars:
                for container in stored["spec"]["template"]["spec"].get("initContainers") or []:
                    container.pop("restartPolicy", None)
            return SimpleNamespace(data=json.dumps(stored).encode())
        self.created.append({"namespace": namespace, "body": body, "timeout": _request_timeout})

    def list_namespaced_job(self, namespace, label_selector, _request_timeout=None):
        wanted = dict(pair.split("=", 1) for pair in label_selector.split(","))
        items = [j for j in self.existing if wanted.items() <= j.metadata.labels.items()]
        return SimpleNamespace(items=items)

    def read_namespaced_job_status(self, name, namespace):
        return self._job

    def delete_namespaced_job(self, name, namespace, propagation_policy):
        self.deleted.append(name)


class FakeLogStream:
    def __init__(self, chunks):
        self._chunks = chunks

    def stream(self):
        yield from self._chunks


def _pod(started=True, phase="Running"):
    """A pod whose run container is (or is not yet) a process."""
    state = SimpleNamespace(running=SimpleNamespace() if started else None, terminated=None)
    return SimpleNamespace(
        status=SimpleNamespace(
            phase=phase,
            container_statuses=[SimpleNamespace(name=RUN_CONTAINER, state=state)],
        )
    )


class FakeCore:
    def __init__(self, chunks, pod_after=0, pods=None):
        self._chunks = chunks
        self._calls = 0
        self._pod_after = pod_after
        self._pods = list(pods) if pods is not None else None
        self.pod_reads = 0
        self.log_args: dict = {}

    def read_namespaced_pod(self, name, namespace):
        self.pod_reads += 1
        if self._pods is None:
            return _pod()
        return self._pods.pop(0) if len(self._pods) > 1 else self._pods[0]

    def list_namespaced_pod(self, namespace, label_selector, _request_timeout=None):
        self._calls += 1
        if self._calls <= self._pod_after:
            return SimpleNamespace(items=[])
        return SimpleNamespace(items=[SimpleNamespace(metadata=SimpleNamespace(name="pod-1"))])

    def read_namespaced_pod_log(self, **kwargs):
        self.log_args = kwargs
        return FakeLogStream(self._chunks)


class FakeVersion:
    """The cluster's version as the API gives it: two strings, the minor sometimes with a plus."""

    def __init__(self, major="1", minor="35", error=None):
        self.major, self.minor, self.error, self.asked = major, minor, error, 0

    def get_code(self, **kwargs):
        self.asked += 1
        if self.error:
            raise self.error
        return SimpleNamespace(major=self.major, minor=self.minor)


def _runner(batch=None, core=None, version=None):
    return SandboxRunner(
        namespace="gaik-staging",
        image=IMAGE,
        batch=batch or FakeBatch(),
        core=core or FakeCore([]),
        version=version or FakeVersion(),
    )


def test_creating_a_run_submits_the_job_and_returns_its_id():
    batch = FakeBatch()

    run_id = _runner(batch=batch).create_run(SESSION)

    assert batch.created[0]["namespace"] == "gaik-staging"
    assert batch.created[0]["body"]["metadata"]["name"] == job_name(run_id)


def test_creating_a_job_gives_up_well_before_a_case_claim_goes_stale():
    from wizard_api.services.case_service import CLAIM_MAX_AGE
    from wizard_api.services.sandbox_runner import CREATE_TIMEOUT_S

    batch = FakeBatch()
    _runner(batch=batch).create_run(SESSION)

    assert batch.created[0]["timeout"] == CREATE_TIMEOUT_S
    assert CREATE_TIMEOUT_S * 2 <= CLAIM_MAX_AGE.total_seconds()


def test_logs_arrive_line_by_line_while_the_run_is_going():
    """The acceptance criterion: incrementally, not only at completion."""
    core = FakeCore([b"loading pipeline\n", b"extracting\nwriting output\n"])

    lines = list(_runner(core=core).stream_logs("run-1"))

    assert lines == ["loading pipeline", "extracting", "writing output"]
    assert core.log_args["follow"] is True
    assert core.log_args["container"] == RUN_CONTAINER


def test_a_line_split_across_chunks_comes_out_whole():
    """A failed run's last line, cut by the network read, is still one line."""
    core = FakeCore(
        [
            b"Traceback (most recent call last):\nValueError",
            b": Section 'kpi_overview' has 23 units\nP\xc3",
            b"\xa4\xc3\xa4ttyi",
        ]
    )

    lines = list(_runner(core=core).stream_logs("run-1"))

    assert lines == [
        "Traceback (most recent call last):",
        "ValueError: Section 'kpi_overview' has 23 units",
        "Päättyi",
    ]


def test_the_stream_waits_for_the_pod_to_be_scheduled():
    """A pod takes a moment to appear; that is not an error."""
    core = FakeCore([b"ready\n"], pod_after=2)

    lines = list(_runner(core=core).stream_logs("run-1", poll_seconds=0))

    assert lines == ["ready"]


def _labelled_job(session_id, **status):
    job = _job(**status)
    job.metadata = SimpleNamespace(labels={SESSION_LABEL: session_id})
    return job


def test_a_run_is_reported_to_the_session_that_started_it():
    runner = _runner(batch=FakeBatch(_labelled_job(SESSION, succeeded=1, conditions=[])))

    runner.check_run_of_session("run-1", SESSION)
    assert runner.status("run-1", session_id=SESSION).phase == "succeeded"


def test_another_sessions_run_is_not_found_rather_than_forbidden():
    """B3 (#143): a run id is a string the caller chose; the Job's label decides."""
    runner = _runner(batch=FakeBatch(_labelled_job("some-other-session", succeeded=1)))

    with pytest.raises(RunNotFoundError):
        runner.check_run_of_session("run-1", SESSION)
    with pytest.raises(RunNotFoundError):
        runner.status("run-1", session_id=SESSION)


def test_a_job_without_the_session_label_is_not_any_sessions_run():
    runner = _runner(batch=FakeBatch(_job(succeeded=1)))  # no metadata at all

    with pytest.raises(RunNotFoundError):
        runner.check_run_of_session("run-1", SESSION)


def test_a_run_whose_job_is_gone_is_not_found():
    class Gone(FakeBatch):
        def read_namespaced_job_status(self, name, namespace):
            err = RuntimeError("not found")
            err.status = 404
            raise err

    with pytest.raises(RunNotFoundError):
        _runner(batch=Gone()).check_run_of_session("run-1", SESSION)


def test_a_cluster_error_other_than_404_is_not_turned_into_not_found():
    class Broken(FakeBatch):
        def read_namespaced_job_status(self, name, namespace):
            err = RuntimeError("boom")
            err.status = 500
            raise err

    with pytest.raises(RuntimeError, match="boom"):
        _runner(batch=Broken()).check_run_of_session("run-1", SESSION)


def test_the_status_without_a_session_stays_unchecked_for_hand_runs():
    assert _runner().status("run-1").phase == "running"


def test_the_stream_waits_for_the_run_container_not_only_the_pod():
    """The pod is listed while its init container still runs; reading the log
    then is a 400 PodInitializing and ended the stream before the run was
    recorded as succeeded (#143)."""
    core = FakeCore([b"ready\n"], pods=[_pod(started=False), _pod(started=False), _pod()])

    lines = list(_runner(core=core).stream_logs("run-1", poll_seconds=0))

    assert lines == ["ready"]
    assert core.pod_reads == 3
    assert core.log_args  # the log was read only after the container started


def test_a_run_that_already_finished_can_still_be_followed():
    state = SimpleNamespace(running=None, terminated=SimpleNamespace(exit_code=0))
    pod = SimpleNamespace(
        status=SimpleNamespace(
            phase="Succeeded", container_statuses=[SimpleNamespace(name=RUN_CONTAINER, state=state)]
        )
    )
    core = FakeCore([b"done\n"], pods=[pod])

    assert list(_runner(core=core).stream_logs("run-1", poll_seconds=0)) == ["done"]


def test_a_pod_that_failed_before_the_run_container_started_is_named():
    core = FakeCore([], pods=[_pod(started=False, phase="Failed")])

    with pytest.raises(RunNotStartedError, match="run-1 did not start"):
        list(_runner(core=core).stream_logs("run-1", poll_seconds=0))
    assert core.log_args == {}


def test_the_step_that_kept_a_run_from_starting_is_named():
    def step(name, exit_code):
        ended = SimpleNamespace(exit_code=exit_code)
        return SimpleNamespace(name=name, state=SimpleNamespace(terminated=ended))

    pod = _pod(started=False, phase="Failed")
    pod.status.init_container_statuses = [step("fetch-poc", 0), step("check-network", 1)]

    why = _runner(core=FakeCore([], pods=[pod])).why_not_started("run-1")
    assert why == "run run-1 did not start: check-network failed"
    assert _runner(core=FakeCore([], pods=[_pod()])).why_not_started("run-1") is None


class _SettlingBatch(FakeBatch):
    """A Job whose status moves on between reads, as it does right after a pod exits."""

    def __init__(self, jobs):
        super().__init__()
        self._jobs = list(jobs)
        self.reads = 0

    def read_namespaced_job_status(self, name, namespace):
        self.reads += 1
        return self._jobs.pop(0) if len(self._jobs) > 1 else self._jobs[0]


def test_the_final_status_waits_for_the_job_to_settle_after_the_log_ends():
    """The log ends when the container exits; the Job's status follows a moment
    later. Read at once, a succeeded run was reported as still running, and the
    successful run was never recorded."""
    batch = _SettlingBatch([_job(active=1), _job(active=1), _job(succeeded=1, conditions=[])])

    status = _runner(batch=batch).final_status("run-1", poll_seconds=0)

    assert status.phase == "succeeded"
    assert batch.reads == 3


def test_the_final_status_does_not_wait_for_a_run_that_is_already_finished():
    batch = _SettlingBatch([_job(failed=1, conditions=[])])

    assert _runner(batch=batch).final_status("run-1", poll_seconds=0).phase == "failed"
    assert batch.reads == 1


def test_the_final_status_gives_up_after_its_wait_and_reports_what_it_saw():
    batch = _SettlingBatch([_job(active=1)])

    status = _runner(batch=batch).final_status("run-1", wait_seconds=0, poll_seconds=0)

    assert status.phase == "running"
    assert batch.reads == 1


def test_the_container_gets_its_own_longer_wait_than_the_pod():
    """An image pull on a cold node takes longer than the 120 s the pod wait
    allows; sharing that deadline reported a slow start as a failed run."""
    assert CONTAINER_START_TIMEOUT_SECONDS >= 300


def test_a_container_that_never_starts_is_named_after_its_wait(monkeypatch):
    import wizard_api.services.sandbox_runner as sr

    monkeypatch.setattr(sr, "CONTAINER_START_TIMEOUT_SECONDS", 0)
    core = FakeCore([b"never\n"], pods=[_pod(started=False)])

    with pytest.raises(SandboxNotConfiguredError, match="did not start in time"):
        list(_runner(core=core).stream_logs("run-1", poll_seconds=0))
    assert core.log_args == {}


def test_deleting_a_run_removes_its_job():
    batch = FakeBatch()

    _runner(batch=batch).delete_run("run-1")

    assert batch.deleted == [job_name("run-1")]


# ---------------------------------------------------------------------------
# Refusing to run half-configured
# ---------------------------------------------------------------------------


def test_a_missing_namespace_is_named_rather_than_guessed():
    runner = SandboxRunner(namespace=None, image=IMAGE, batch=FakeBatch(), core=FakeCore([]))

    with pytest.raises(SandboxNotConfiguredError, match="namespace"):
        runner.create_run(SESSION)


def test_a_missing_runner_image_is_named_rather_than_guessed():
    runner = SandboxRunner(namespace="x", image=None, batch=FakeBatch(), core=FakeCore([]))

    with pytest.raises(SandboxNotConfiguredError, match="runner image"):
        runner.create_run(SESSION)


# ---------------------------------------------------------------------------
# Finding the manifest (the #180 mistake, in a different file)
# ---------------------------------------------------------------------------


def test_the_manifest_is_found_in_a_checkout():
    from wizard_api.services.sandbox_runner import resolve_manifest

    found = resolve_manifest()

    assert found is not None
    assert found.name == "sandbox-job.yaml"


def test_an_explicit_manifest_path_wins(monkeypatch, tmp_path):
    from wizard_api.services.sandbox_runner import resolve_manifest

    elsewhere = tmp_path / "sandbox-job.yaml"
    elsewhere.write_text("kind: Job\n")
    monkeypatch.setenv("WIZARD_SANDBOX_MANIFEST", str(elsewhere))

    assert resolve_manifest() == elsewhere


def test_a_missing_manifest_names_the_variable_to_set(monkeypatch, tmp_path):
    """Path arithmetic from the module lands on "/" in the image — the mistake
    #180 was about. A deployment that keeps the manifest elsewhere says so."""
    from wizard_api.services import sandbox_runner

    monkeypatch.setenv("WIZARD_SANDBOX_MANIFEST", str(tmp_path / "nope.yaml"))

    with pytest.raises(SandboxNotConfiguredError, match="WIZARD_SANDBOX_MANIFEST"):
        sandbox_runner.render_job_manifest(SESSION, "run-1", IMAGE)


# ---------------------------------------------------------------------------
# The preflight (#252): same Job, same limits, a different command
# ---------------------------------------------------------------------------


def test_a_real_run_carries_no_run_kind_and_runs_the_entrypoint():
    manifest = render_job_manifest(SESSION, "run-1", IMAGE)

    assert RUN_KIND_LABEL not in manifest["metadata"]["labels"]
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    assert "python run_poc.py" in container["args"][0]


def test_the_preflight_runs_the_check_script_not_the_package():
    manifest = render_job_manifest(SESSION, "run-1-chk", IMAGE, kind=CHECK_KIND)

    assert manifest["metadata"]["labels"][RUN_KIND_LABEL] == CHECK_KIND
    assert manifest["spec"]["template"]["metadata"]["labels"][RUN_KIND_LABEL] == CHECK_KIND
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    assert container["command"][:2] == ["python", "-c"]
    assert "PREFLIGHT" in container["command"][2]
    assert "args" not in container


def test_the_preflight_keeps_the_sandbox_limits_and_a_shorter_deadline():
    manifest = render_job_manifest(SESSION, "run-1-chk", IMAGE, kind=CHECK_KIND)

    spec = manifest["spec"]
    assert spec["activeDeadlineSeconds"] == CHECK_DEADLINE_SECONDS < 600
    assert spec["backoffLimit"] == 0
    pod = spec["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    container = pod["containers"][0]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    # the fetch step is untouched: the check reads the same package a run does
    assert pod["initContainers"][0]["name"] == "fetch-poc"


def _run_env_of(container):
    return {e["name"]: e for e in container.get("env") or []}


def _run_env(manifest):
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e for e in container.get("env") or []}


def test_the_preflight_gets_no_model_key_but_keeps_the_endpoint():
    """The package's code runs in it before any gate, and it calls no model."""
    run = _run_env(render_job_manifest(SESSION, "run-1", IMAGE))
    check = _run_env(render_job_manifest(SESSION, "run-1-chk", IMAGE, kind=CHECK_KIND))

    assert "secretKeyRef" in run["AZURE_API_KEY"]["valueFrom"]
    assert "valueFrom" not in check["AZURE_API_KEY"]
    assert check["AZURE_API_KEY"]["value"] == sandbox_runner.PREFLIGHT_KEY_PLACEHOLDER
    assert check["AZURE_ENDPOINT"] == run["AZURE_ENDPOINT"]
    assert not any(
        "secretKeyRef" in (e.get("valueFrom") or {})
        for name, e in check.items()
        if sandbox_runner._CREDENTIAL_ENV.search(name)
    )


def test_creating_a_preflight_names_it_apart_and_labels_it():
    batch = FakeBatch()
    rid = _runner(batch=batch).create_run(SESSION, kind=CHECK_KIND)

    assert rid.endswith("-chk")
    body = batch.created[0]["body"]
    assert body["metadata"]["name"] == job_name(rid)
    assert body["metadata"]["labels"][RUN_KIND_LABEL] == CHECK_KIND


def test_the_run_kind_of_a_job_is_read_from_its_label():
    check = SimpleNamespace(
        metadata=SimpleNamespace(labels={SESSION_LABEL: SESSION, RUN_KIND_LABEL: CHECK_KIND}),
        status=SimpleNamespace(),
    )
    real = _labelled_job(SESSION, succeeded=1)

    assert _runner(batch=FakeBatch(check)).run_kind("r-chk") == CHECK_KIND
    assert _runner(batch=FakeBatch(real)).run_kind("r") is None


def test_the_package_fetch_names_the_sessions_owner():
    # With WIZARD_REQUIRE_USER_HEADER set the api serves a session only to its
    # owner, so the run's fetch says who that is.
    manifest = render_job_manifest(SESSION, "r1", IMAGE, user_id="dev@gaik.local")
    fetch = next(
        c
        for c in manifest["spec"]["template"]["spec"]["initContainers"]
        if c["name"] == "fetch-poc"
    )

    assert _fetch_env(manifest)["WIZARD_USER_ID"]["value"] == "dev@gaik.local"
    assert '-H "X-Wizard-User-Id: ${WIZARD_USER_ID:-}"' in fetch["command"][-1]


def test_a_user_id_stays_a_value_and_never_becomes_yaml_or_shell():
    tricky = "a\"; echo other $(date) `date` 'b"
    manifest = render_job_manifest(SESSION, "r1", IMAGE, user_id=tricky)
    fetch = next(
        c
        for c in manifest["spec"]["template"]["spec"]["initContainers"]
        if c["name"] == "fetch-poc"
    )

    assert _fetch_env(manifest)["WIZARD_USER_ID"]["value"] == tricky
    assert "echo other" not in fetch["command"][-1]
    with pytest.raises(ValueError):
        render_job_manifest(SESSION, "r1", IMAGE, user_id="a\nX-Other: 1")


def test_a_case_run_keeps_the_owner_and_its_case():
    case = "3f1c2a4e-5b6d-4e7f-8a9b-0c1d2e3f4a5b"
    manifest = render_job_manifest(SESSION, "r1", IMAGE, case_id=case, user_id="u1")

    assert _fetch_env(manifest)["WIZARD_USER_ID"]["value"] == "u1"
    assert any(
        f"/poc?case={case}" in part
        for c in manifest["spec"]["template"]["spec"]["initContainers"]
        for part in c["command"]
    )


# ---------------------------------------------------------------------------
# How many runs may be going at once
# ---------------------------------------------------------------------------
# Each run and preflight reserves 1 CPU and 1 GiB from the project quota that
# the project's other apps also deploy from.


def _active_job(user="someone@example.org", instance="wizard-v2", **labels):
    from wizard_api.services.sandbox_runner import INSTANCE_LABEL, USER_LABEL, user_label

    metadata = SimpleNamespace(
        name="wizard-v2-poc-run-x",
        labels={
            "app": "wizard-v2-poc-run",
            INSTANCE_LABEL: instance,
            USER_LABEL: user_label(user),
            **labels,
        },
        creation_timestamp="2026-11-04T10:00:00Z",
    )
    return SimpleNamespace(metadata=metadata, status=SimpleNamespace(active=1, conditions=[]))


def test_a_new_job_carries_its_stack_and_a_digest_of_its_user():
    from wizard_api.services.sandbox_runner import INSTANCE_LABEL, USER_LABEL, user_label

    batch = FakeBatch()
    _runner(batch=batch).create_run(SESSION, user_id="ann@example.org")

    labels = batch.created[0]["body"]["metadata"]["labels"]
    assert labels[INSTANCE_LABEL] == "wizard-v2"
    assert labels[USER_LABEL] == user_label("ann@example.org")
    assert "@" not in labels[USER_LABEL]


def test_no_new_job_while_the_stack_has_as_many_going_as_it_may(monkeypatch):
    from wizard_api.services.sandbox_runner import RunLimitError

    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS", "2")
    batch = FakeBatch(existing=[_active_job("a@x.org"), _active_job("b@x.org")])

    with pytest.raises(RunLimitError):
        _runner(batch=batch).create_run(SESSION, user_id="c@x.org")
    assert batch.created == []


def test_no_new_job_while_the_user_has_as_many_going_as_they_may(monkeypatch):
    from wizard_api.services.sandbox_runner import RunLimitError

    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS_PER_USER", "1")
    batch = FakeBatch(existing=[_active_job("ann@example.org")])

    with pytest.raises(RunLimitError):
        _runner(batch=batch).create_run(SESSION, user_id="ann@example.org")
    _runner(batch=batch).create_run(SESSION, user_id="bob@example.org")
    assert len(batch.created) == 1


def test_finished_jobs_and_other_stacks_do_not_count(monkeypatch):
    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS", "1")
    done = _active_job()
    done.status = SimpleNamespace(succeeded=1, conditions=[])
    batch = FakeBatch(existing=[done, _active_job(instance="wizard-v2-s4")])

    _runner(batch=batch).create_run(SESSION, user_id="ann@example.org")

    assert len(batch.created) == 1


def test_the_ops_gauge_counts_unfinished_jobs_with_the_clients_it_loads(monkeypatch):
    # The gauge builds its own runner, as the API does: no clients are passed in,
    # so the count must load them first instead of calling a client that is None.
    from wizard_api import ops_metrics
    from wizard_api.services import sandbox_runner

    done = _active_job()
    done.status = SimpleNamespace(succeeded=1, conditions=[])
    batch = FakeBatch(existing=[_active_job("a@x.org"), _active_job("b@x.org"), done])

    def load(runner):
        runner._batch, runner._core = batch, FakeCore([])

    monkeypatch.setenv("WIZARD_SANDBOX_NAMESPACE", "gaik-staging")
    monkeypatch.setenv("WIZARD_POC_RUNNER_IMAGE", IMAGE)
    monkeypatch.setattr(sandbox_runner, "_K8S_AVAILABLE", True)
    monkeypatch.setattr(sandbox_runner.SandboxRunner, "_load_clients", load)

    assert ops_metrics._sandbox_active() == {"active": 2.0}


def _check_job(version, image=IMAGE, name="20261104100000-abc-chk", user=None, **status):
    from wizard_api.services.sandbox_runner import (
        CHECK_KIND,
        IMAGE_LABEL,
        RUN_KIND_LABEL,
        VERSION_LABEL,
        image_label,
    )

    job = _active_job(
        *([user] if user else []),
        **{
            SESSION_LABEL: SESSION,
            RUN_KIND_LABEL: CHECK_KIND,
            VERSION_LABEL: version,
            IMAGE_LABEL: image_label(image),
        },
    )
    job.metadata.name = JOB_NAME_PREFIX + name
    job.status = SimpleNamespace(conditions=[], **status)
    return job


def test_a_preflight_of_the_same_package_is_reused_while_it_is_going_or_passed():
    for status in ({"active": 1}, {"succeeded": 1}):
        runner = _runner(batch=FakeBatch(existing=[_check_job("0123abcd", **status)]))
        assert runner.reusable_check(SESSION, "0123abcd") == "20261104100000-abc-chk"
        assert runner.reusable_check(SESSION, "ffff0000") is None


def test_a_failed_preflight_is_not_reused():
    failed = _check_job("0123abcd")
    failed.status = SimpleNamespace(
        conditions=[SimpleNamespace(type="Failed", reason="BackoffLimitExceeded", message="x")]
    )

    assert _runner(batch=FakeBatch(existing=[failed])).reusable_check(SESSION, "0123abcd") is None


def test_a_preflight_is_labelled_with_the_version_it_checks():
    from wizard_api.services.sandbox_runner import CHECK_KIND, VERSION_LABEL

    batch = FakeBatch()
    _runner(batch=batch).create_run(SESSION, kind=CHECK_KIND, version="0123abcd")

    assert batch.created[0]["body"]["metadata"]["labels"][VERSION_LABEL] == "0123abcd"
    with pytest.raises(ValueError):
        _runner(batch=FakeBatch()).create_run(SESSION, kind=CHECK_KIND, version="x y")


# ---------------------------------------------------------------------------
# The limits under concurrent requests, and preflight reuse
# ---------------------------------------------------------------------------


class ClusterBatch(FakeBatch):
    """A fake cluster whose created Jobs are listed afterwards, with list latency.

    The latency widens the window between counting and creating, the window that
    let parallel requests of one user each get a Job.
    """

    def __init__(self, existing=None, list_latency=0.02, missing=()):
        super().__init__(existing=existing)
        self._list_latency = list_latency
        self._missing = set(missing)
        import threading

        self._lock = threading.Lock()

    def create_namespaced_job(self, namespace, body, _request_timeout=None):
        job = SimpleNamespace(
            metadata=SimpleNamespace(
                name=body["metadata"]["name"],
                labels=dict(body["metadata"]["labels"]),
                creation_timestamp=datetime.now(UTC).isoformat(),
            ),
            status=SimpleNamespace(active=1, conditions=[]),
        )
        with self._lock:
            super().create_namespaced_job(namespace, body, _request_timeout)
            self.existing.append(job)

    def list_namespaced_job(self, namespace, label_selector, _request_timeout=None):
        import time

        with self._lock:
            snapshot = list(self.existing)
        time.sleep(self._list_latency)
        wanted = dict(pair.split("=", 1) for pair in label_selector.split(","))
        return SimpleNamespace(
            items=[j for j in snapshot if wanted.items() <= j.metadata.labels.items()]
        )

    def read_namespaced_job_status(self, name, namespace):
        if name in self._missing:
            raise JobNotFoundError()
        for job in self.existing:
            if job.metadata.name == name:
                return job
        raise JobNotFoundError()

    def delete_namespaced_job(self, name, namespace, propagation_policy):
        with self._lock:
            super().delete_namespaced_job(name, namespace, propagation_policy)
            self.existing = [j for j in self.existing if j.metadata.name != name]


class JobNotFoundError(Exception):
    """What the client raises for a Job that is gone."""

    status = 404


def _parallel(n, fn):
    from concurrent.futures import ThreadPoolExecutor

    from wizard_api.services.sandbox_runner import RunLimitError

    def attempt(i):
        try:
            return fn(i)
        except RunLimitError:
            return "busy"

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(attempt, range(n)))


def test_parallel_runs_of_one_user_stay_within_the_users_limit(monkeypatch):
    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS_PER_USER", "2")
    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS", "10")
    batch = ClusterBatch()
    runner = _runner(batch=batch)

    results = _parallel(
        8, lambda i: runner.create_run(SESSION, run_id=f"r{i}", user_id="ann@x.org")
    )

    assert len(batch.created) == 2
    assert results.count("busy") == 6


def test_parallel_runs_of_many_users_stay_within_the_stacks_limit(monkeypatch):
    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS", "3")
    batch = ClusterBatch()

    def run(i):
        return _runner(batch=batch).create_run(SESSION, run_id=f"r{i}", user_id=f"u{i}@x.org")

    _parallel(8, run)

    assert len(batch.created) == 3


def test_two_simultaneous_preflights_of_one_version_share_one_job():
    batch = ClusterBatch()
    runner = _runner(batch=batch)

    results = _parallel(
        4, lambda i: runner.start_check(SESSION, "0123abcd", user_id="ann@x.org")["run_id"]
    )

    assert len(batch.created) == 1
    assert len(set(results)) == 1


def test_starting_a_preflight_deletes_the_sessions_older_unfinished_ones():
    old = _check_job("aaaa0000", name="20261104100000-old-chk", active=1)
    stale_image = _check_job(
        "0123abcd", image="registry.example/old:1", name="20261104100001-img-chk", active=1
    )
    passed_old = _check_job("bbbb0000", name="20261104100002-done-chk", succeeded=1)
    batch = ClusterBatch(existing=[old, stale_image, passed_old])

    started = _runner(batch=batch).start_check(SESSION, "0123abcd", user_id="ann@x.org")

    assert started["reused"] is False
    assert sorted(batch.deleted) == [
        job_name("20261104100000-old-chk"),
        job_name("20261104100001-img-chk"),
    ]
    assert len(batch.created) == 1


def test_a_superseded_preflight_does_not_cost_the_user_a_slot(monkeypatch):
    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS_PER_USER", "1")
    batch = ClusterBatch(existing=[_check_job("aaaa0000", user="ann@x.org", active=1)])

    _runner(batch=batch).start_check(SESSION, "0123abcd", user_id="ann@x.org")

    assert len(batch.created) == 1


def test_a_sessions_own_preflight_does_not_count_against_its_run(monkeypatch):
    from wizard_api.services.sandbox_runner import RunLimitError

    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS_PER_USER", "1")
    batch = ClusterBatch(existing=[_check_job("0123abcd", user="ann@x.org", active=1)])

    _runner(batch=batch).create_run(SESSION, user_id="ann@x.org")
    assert len(batch.created) == 1
    # Another session's run of the same user: that preflight and this run count.
    with pytest.raises(RunLimitError):
        _runner(batch=batch).create_run("other-session-0001", user_id="ann@x.org")


def test_a_preflight_reaped_between_listing_and_reading_is_not_reused():
    gone = _check_job("0123abcd", active=1)
    batch = ClusterBatch(existing=[gone], missing={gone.metadata.name})

    started = _runner(batch=batch).start_check(SESSION, "0123abcd", user_id="ann@x.org")

    assert started["reused"] is False
    assert len(batch.created) == 1


def test_a_preflight_that_passed_on_another_runner_image_is_not_reused():
    passed = _check_job("0123abcd", image="registry.example/old:1", succeeded=1)
    runner = _runner(batch=FakeBatch(existing=[passed]))

    assert runner.reusable_check(SESSION, "0123abcd") is None
    assert _runner(batch=FakeBatch(existing=[_check_job("0123abcd", succeeded=1)])).reusable_check(
        SESSION, "0123abcd"
    )


def test_a_job_is_labelled_with_the_image_of_its_rendered_manifest():
    from wizard_api.services.sandbox_runner import IMAGE_LABEL, image_label

    manifest = render_job_manifest(SESSION, "r1-chk", IMAGE, kind=CHECK_KIND)

    assert manifest["metadata"]["labels"][IMAGE_LABEL] == image_label(IMAGE)
    assert len(image_label(IMAGE)) <= 63


def test_the_busy_messages_name_no_counts(monkeypatch):
    from wizard_api.services.sandbox_runner import RunLimitError

    monkeypatch.setenv("WIZARD_MAX_ACTIVE_RUNS", "1")
    batch = FakeBatch(existing=[_active_job("a@x.org")])
    with pytest.raises(RunLimitError) as exc:
        _runner(batch=batch).create_run(SESSION, user_id="c@x.org")

    assert not any(ch.isdigit() for ch in str(exc.value))


def _secret_refs(manifest: dict) -> dict[str, set[str]]:
    """Secret names each container's env reads, by container name."""
    spec = manifest["spec"]["template"]["spec"]
    refs: dict[str, set[str]] = {}
    for container in (spec.get("initContainers") or []) + spec["containers"]:
        for entry in container.get("env") or []:
            ref = (entry.get("valueFrom") or {}).get("secretKeyRef")
            if ref:
                refs.setdefault(container["name"], set()).add(ref["name"])
    return refs


def test_a_run_reads_the_shared_model_key_unless_another_secret_is_set(monkeypatch):
    monkeypatch.delenv("WIZARD_POC_RUNNER_SECRET", raising=False)
    assert _secret_refs(render_job_manifest(SESSION, "r1", IMAGE))[RUN_CONTAINER] == {
        "gaik-demo-api-keys"
    }


def test_a_run_reads_its_model_settings_from_the_secret_the_setting_names(monkeypatch):
    monkeypatch.setenv("WIZARD_POC_RUNNER_SECRET", "wizard-v2-poc-run-keys")
    for manifest in (
        render_job_manifest(SESSION, "r1", IMAGE),
        render_job_manifest(SESSION, "r1-chk", IMAGE, kind=CHECK_KIND),
    ):
        refs = _secret_refs(manifest)
        assert refs[RUN_CONTAINER] == {"wizard-v2-poc-run-keys"}
        # The package fetch keeps the stack's own token Secret.
        assert refs["fetch-poc"] == {"wizard-v2-token"}


@pytest.mark.parametrize(
    ("value", "shared"),
    [
        (None, True),
        ("", True),
        ("gaik-demo-api-keys", True),
        ("Not_A_Secret_Name", True),  # no run starts with it, and code edits wait
        ("wizard-v2-poc-run-keys", False),
    ],
)
def test_the_runs_use_the_shared_key_unless_the_setting_names_another_secret(
    monkeypatch, value, shared
):
    if value is None:
        monkeypatch.delenv("WIZARD_POC_RUNNER_SECRET", raising=False)
    else:
        monkeypatch.setenv("WIZARD_POC_RUNNER_SECRET", value)

    assert runs_use_shared_key() is shared


@pytest.mark.parametrize("name", ["Has_Upper", "-leading", "a/b", "x" * 300])
def test_a_runner_secret_that_is_not_a_secret_name_is_refused(monkeypatch, name):
    monkeypatch.setenv("WIZARD_POC_RUNNER_SECRET", name)
    with pytest.raises(SandboxNotConfiguredError, match="WIZARD_POC_RUNNER_SECRET"):
        render_job_manifest(SESSION, "r1", IMAGE)


def test_a_runner_image_named_by_tag_is_reported_once(monkeypatch, caplog):
    from wizard_api.services import sandbox_runner

    monkeypatch.setattr(sandbox_runner, "_warned_unpinned_runner", set())
    tagged = "registry.example/proj/runner:latest"
    monkeypatch.setenv("WIZARD_POC_RUNNER_IMAGE", tagged)
    with caplog.at_level("WARNING", logger=sandbox_runner.__name__):
        assert sandbox_runner.runner_image() == tagged
        assert sandbox_runner.runner_image() == tagged
    assert [r.message for r in caplog.records].count(
        "WIZARD_POC_RUNNER_IMAGE names a tag, not a digest: runs use whatever "
        "that tag names when they start (deploy.sh pin fixes it)"
    ) == 1

    caplog.clear()
    pinned = "registry.example/proj/runner@sha256:" + "0" * 64
    monkeypatch.setenv("WIZARD_POC_RUNNER_IMAGE", pinned)
    with caplog.at_level("WARNING", logger=sandbox_runner.__name__):
        assert sandbox_runner.runner_image() == pinned
    assert not caplog.records


# ---------------------------------------------------------------------------
# Where a run sends gaik's spans
# ---------------------------------------------------------------------------


def test_runs_send_nothing_while_no_address_is_set(monkeypatch):
    monkeypatch.delenv("WIZARD_POC_OTLP_ENDPOINT", raising=False)
    assert sandbox_runner.poc_otlp_endpoint() is None


def test_the_address_runs_send_to_is_read_without_its_trailing_slash(monkeypatch):
    monkeypatch.setenv("WIZARD_POC_OTLP_ENDPOINT", "https://otlp-toolkit.example.org/")
    assert sandbox_runner.poc_otlp_endpoint() == "https://otlp-toolkit.example.org"


@pytest.mark.parametrize(
    "value",
    [
        "http://otlp-toolkit.example.org",  # a run sends its token there: TLS only
        "https://otlp.example.org/v1/traces",  # gaik adds the path itself
        "https://otlp.example.org,OTEL_X=y",
        "https://otlp.example.org\nOTEL_X=y",
        "otlp.example.org",
        "https://otlp.example.org:4318",  # the pod's network policy lets out 443 only
        "https://otlp.example.org:8443/",
        "https://otlp.example.org:4430",
        "https://otlp.example.org:",
    ],
)
def test_an_address_that_is_not_a_plain_https_host_is_refused(monkeypatch, value):
    monkeypatch.setenv("WIZARD_POC_OTLP_ENDPOINT", value)
    with pytest.raises(SandboxNotConfiguredError, match="WIZARD_POC_OTLP_ENDPOINT"):
        sandbox_runner.poc_otlp_endpoint()


@pytest.mark.parametrize("value", ["https://otlp.example.org:443", "https://otlp.example.org:443/"])
def test_an_address_that_names_port_443_is_taken(monkeypatch, value):
    monkeypatch.setenv("WIZARD_POC_OTLP_ENDPOINT", value)
    assert sandbox_runner.poc_otlp_endpoint() == "https://otlp.example.org:443"


def test_the_only_port_an_address_may_name_is_one_the_network_policy_lets_out():
    """The check and the policy are two files: this holds them together."""
    path = sandbox_runner.resolve_manifest().parent / "networkpolicy-sandbox.yaml"
    policy = yaml.safe_load(path.read_text(encoding="utf-8"))
    public = [
        port["port"]
        for rule in policy["spec"]["egress"]
        if any("ipBlock" in to for to in rule.get("to") or [])
        for port in rule["ports"]
        if port["protocol"] == "TCP"
    ]

    assert public == [443]


def test_the_token_comes_from_the_toolkit_secret_unless_another_is_named(monkeypatch):
    monkeypatch.delenv("WIZARD_POC_OTLP_SECRET", raising=False)
    assert sandbox_runner.poc_otlp_secret() == "aiops-otlp-toolkit"
    monkeypatch.setenv("WIZARD_POC_OTLP_SECRET", "wizard-v2-otlp-toolkit")
    assert sandbox_runner.poc_otlp_secret() == "wizard-v2-otlp-toolkit"
    monkeypatch.setenv("WIZARD_POC_OTLP_SECRET", "Not_A_Secret")
    with pytest.raises(SandboxNotConfiguredError, match="WIZARD_POC_OTLP_SECRET"):
        sandbox_runner.poc_otlp_secret()


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        ("deployment.environment.name=s4", "s4"),
        ("service.version=1.2, deployment.environment.name = staging ", "staging"),
        ("service.version=1.2", None),
        ("deployment.environment.name=two words", None),
        # The collector keeps a value only when it starts with a letter or a digit.
        ("deployment.environment.name=-test", None),
        ("deployment.environment.name=" + "a" * 100, "a" * 100),
        ("deployment.environment.name=" + "a" * 101, None),
        ("", None),
    ],
)
def test_a_run_is_filed_under_the_apis_own_environment(monkeypatch, attributes, expected):
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", attributes)
    assert sandbox_runner.deployment_environment() == expected


def _run_env(manifest):
    for container in manifest["spec"]["template"]["spec"]["containers"]:
        if container["name"] == RUN_CONTAINER:
            return {e["name"]: e for e in container.get("env") or []}
    raise AssertionError("no run container")


@pytest.fixture
def toolkit_way_in(monkeypatch):
    monkeypatch.setattr(sandbox_runner, "_RELAY_CAN_RUN", None)
    monkeypatch.setattr(sandbox_runner, "_RELAY_ASK_AFTER", 0.0)
    monkeypatch.setenv("WIZARD_POC_OTLP_ENDPOINT", "https://otlp-toolkit.example.org")
    monkeypatch.delenv("WIZARD_POC_OTLP_SECRET", raising=False)
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "deployment.environment.name=s4")


def _relay(manifest):
    for container in manifest["spec"]["template"]["spec"].get("initContainers") or []:
        if container["name"] == RELAY_CONTAINER:
            return container
    return None


def _run_container(manifest):
    for container in manifest["spec"]["template"]["spec"]["containers"]:
        if container["name"] == RUN_CONTAINER:
            return container
    raise AssertionError("no run container")


def test_a_monitored_run_sends_gaiks_spans_to_the_relay_in_its_pod(toolkit_way_in):
    env = _run_env(render_job_manifest(SESSION, "r1", IMAGE, monitored=True, blueprint_version="3"))

    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"]["value"] == "http://127.0.0.1:4318"
    assert env["OTEL_SERVICE_NAME"]["value"] == "wizard-poc-run"
    assert env["OTEL_RESOURCE_ATTRIBUTES"]["value"] == (
        f"gaik.run.id={run_ref('r1')},gaik.config.blueprint_version=3,deployment.environment.name=s4"
    )


def test_nothing_of_the_token_is_in_the_run_container(toolkit_way_in):
    """The run's code is the agent's: the token and the stack's address stay out of it."""
    plain = _run_container(render_job_manifest(SESSION, "r1", IMAGE))
    run = _run_container(render_job_manifest(SESSION, "r1", IMAGE, monitored=True))

    assert "GAIK_OTLP_TOKEN" not in _run_env_of(run)
    assert "OTEL_EXPORTER_OTLP_HEADERS" not in _run_env_of(run)
    text = json.dumps(run)
    assert "aiops-otlp-toolkit" not in text
    assert "otlp-toolkit.example.org" not in text
    # The run itself is the manifest's: same command, same script, same limits.
    for key in ("command", "args", "resources", "securityContext", "volumeMounts"):
        assert run[key] == plain[key]


def test_a_token_variable_the_manifest_had_is_taken_out_of_a_monitored_run(
    toolkit_way_in, tmp_path
):
    template = yaml.safe_load(sandbox_runner.resolve_manifest().read_text(encoding="utf-8"))
    for container in template["spec"]["template"]["spec"]["containers"]:
        container["env"].append({"name": "GAIK_OTLP_TOKEN", "value": "left-behind"})
        container["env"].append({"name": "OTEL_EXPORTER_OTLP_HEADERS", "value": "Authorization=x"})
    path = tmp_path / "sandbox-job.yaml"
    path.write_text(yaml.safe_dump(template), encoding="utf-8")

    env = _run_env(render_job_manifest(SESSION, "r1", IMAGE, template=path, monitored=True))

    assert "GAIK_OTLP_TOKEN" not in env
    assert "OTEL_EXPORTER_OTLP_HEADERS" not in env


def test_the_relay_is_given_the_runs_labels_to_set_itself(toolkit_way_in):
    """The run container's copy is for gaik; the relay's is the one that counts."""
    manifest = render_job_manifest(SESSION, "r1", IMAGE, monitored=True, blueprint_version="3")
    env = {e["name"]: e for e in _relay(manifest)["env"]}

    assert env["SPAN_RELAY_LABELS"]["value"] == (
        f"service.name=wizard-poc-run,gaik.run.id={run_ref('r1')},"
        "gaik.config.blueprint_version=3,deployment.environment.name=s4"
    )


def test_the_relay_gets_no_label_for_a_version_of_another_shape(toolkit_way_in):
    manifest = render_job_manifest(SESSION, "r1", IMAGE, monitored=True, blueprint_version="v 3")
    env = {e["name"]: e for e in _relay(manifest)["env"]}

    assert "blueprint_version" not in env["SPAN_RELAY_LABELS"]["value"]


def test_the_relay_holds_the_token_as_a_secret_reference_and_never_as_a_value(toolkit_way_in):
    manifest = render_job_manifest(SESSION, "r1", IMAGE, monitored=True)
    relay = _relay(manifest)
    env = {e["name"]: e for e in relay["env"]}

    assert env["GAIK_OTLP_TOKEN"]["valueFrom"]["secretKeyRef"] == {
        "name": "aiops-otlp-toolkit",
        "key": "token",
        # Without the Secret the run still starts; the relay drops its spans.
        "optional": True,
    }
    assert "value" not in env["GAIK_OTLP_TOKEN"]
    assert env["SPAN_RELAY_TARGET"]["value"] == "https://otlp-toolkit.example.org/v1/traces"
    assert env["SPAN_RELAY_PORT"]["value"] == "4318"


def test_the_relay_is_a_sidecar_of_the_runs_pod_with_the_sandboxs_limits(toolkit_way_in):
    manifest = render_job_manifest(SESSION, "r1", IMAGE, monitored=True)
    spec = manifest["spec"]["template"]["spec"]
    relay = _relay(manifest)

    # After the package fetch and the network check, and restarting: up before the
    # run, stopped with it, and its exit never decides the pod's.
    names = [c["name"] for c in spec["initContainers"]]
    assert names == ["fetch-poc", "check-network", RELAY_CONTAINER]
    assert relay["restartPolicy"] == "Always"
    assert relay["image"] == _run_container(manifest)["image"] == IMAGE
    assert relay["command"][:2] == ["python", "-c"]
    # Python looks for modules where it starts: not among a run's files.
    assert relay["workingDir"] == "/"
    # Kubernetes would fill in a $(NAME) in the command from the environment.
    assert "$(" not in relay["command"][2]
    assert relay["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert set(relay["resources"]["limits"]) == {"cpu", "memory"}
    assert set(relay["resources"]["requests"]) == {"cpu", "memory"}
    # It shares the pod's network with the run and nothing else: its one volume is its own.
    assert relay["volumeMounts"] == [{"name": "span-relay-state", "mountPath": "/relay-state"}]
    assert not spec.get("shareProcessNamespace")


def test_the_relay_keeps_the_runs_count_in_a_volume_no_other_container_mounts(toolkit_way_in):
    """The pod starts a relay that ended again, and the run's limit must not start over."""
    manifest = render_job_manifest(SESSION, "r1", IMAGE, monitored=True)
    spec = manifest["spec"]["template"]["spec"]
    relay = _relay(manifest)
    env = {e["name"]: e.get("value") for e in relay["env"]}

    assert env["SPAN_RELAY_STATE"] == relay["volumeMounts"][0]["mountPath"]
    assert [v for v in spec["volumes"] if v["name"] == "span-relay-state"] == [
        {"name": "span-relay-state", "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"}}
    ]
    for container in [*spec["initContainers"], *spec["containers"]]:
        if container["name"] != RELAY_CONTAINER:
            mounted = [m["name"] for m in container.get("volumeMounts") or []]
            assert "span-relay-state" not in mounted, container["name"]


def test_a_mount_of_the_relays_volume_the_manifest_had_is_taken_out_of_the_run(
    toolkit_way_in, tmp_path
):
    """With it the run's code could write the count of what it has passed on."""
    template = yaml.safe_load(sandbox_runner.resolve_manifest().read_text(encoding="utf-8"))
    spec = template["spec"]["template"]["spec"]
    spec["volumes"].append({"name": "span-relay-state", "emptyDir": {}})
    for container in [*spec["initContainers"], *spec["containers"]]:
        container.setdefault("volumeMounts", []).append(
            {"name": "span-relay-state", "mountPath": "/count"}
        )
    path = tmp_path / "job.yaml"
    path.write_text(yaml.safe_dump(template), encoding="utf-8")

    manifest = render_job_manifest(SESSION, "r1", IMAGE, path, monitored=True)
    rendered = manifest["spec"]["template"]["spec"]

    assert [v["name"] for v in rendered["volumes"]].count("span-relay-state") == 1
    for container in [*rendered["initContainers"], *rendered["containers"]]:
        mounted = [m["name"] for m in container.get("volumeMounts") or []]
        assert ("span-relay-state" in mounted) == (container["name"] == RELAY_CONTAINER)


def test_a_run_that_sends_nothing_has_no_relay_volume(toolkit_way_in):
    spec = render_job_manifest(SESSION, "r1", IMAGE)["spec"]["template"]["spec"]

    assert "span-relay-state" not in [v["name"] for v in spec["volumes"]]


def _millicores(quantity: str) -> int:
    return int(quantity[:-1]) if quantity.endswith("m") else int(float(quantity) * 1000)


def _mebibytes(quantity: str) -> int:
    units = {"Mi": 1, "Gi": 1024}
    return int(quantity[:-2]) * units[quantity[-2:]]


def test_every_container_of_a_monitored_run_fits_the_projects_limit_range(toolkit_way_in):
    """Rahti refuses a pod with a container outside the project's limit range.

    The range of the wizard's project: at least 50m of CPU and 8Mi of memory per
    container, and a CPU limit of at most eight times the request.
    """
    spec = render_job_manifest(SESSION, "r1", IMAGE, monitored=True)["spec"]["template"]["spec"]
    containers = [*spec["initContainers"], *spec["containers"]]

    assert RELAY_CONTAINER in [c["name"] for c in containers]
    for container in containers:
        asked = container["resources"]["requests"]
        limit = container["resources"]["limits"]
        assert _millicores(asked["cpu"]) >= 50, container["name"]
        assert _millicores(limit["cpu"]) <= 8 * _millicores(asked["cpu"]), container["name"]
        assert _mebibytes(asked["memory"]) >= 8, container["name"]
        assert _mebibytes(limit["memory"]) >= _mebibytes(asked["memory"]), container["name"]


def test_the_relay_asks_for_little_beside_the_run(toolkit_way_in):
    """It counts against the project's quota beside every monitored run."""
    relay = _relay(render_job_manifest(SESSION, "r1", IMAGE, monitored=True))

    assert relay["resources"] == {
        "requests": {"cpu": "50m", "memory": "48Mi"},
        "limits": {"cpu": "250m", "memory": "96Mi"},
    }


def test_a_pod_that_shares_its_processes_is_not_monitored(toolkit_way_in, tmp_path, caplog):
    """In one process namespace the run could read the relay's environment."""
    template = yaml.safe_load(sandbox_runner.resolve_manifest().read_text(encoding="utf-8"))
    template["spec"]["template"]["spec"]["shareProcessNamespace"] = True
    path = tmp_path / "sandbox-job.yaml"
    path.write_text(yaml.safe_dump(template), encoding="utf-8")

    with caplog.at_level("WARNING", logger=sandbox_runner.__name__):
        manifest = render_job_manifest(SESSION, "r1", IMAGE, template=path, monitored=True)

    assert _relay(manifest) is None
    assert not [name for name in _run_env(manifest) if name.startswith(("OTEL_", "GAIK_OTLP"))]
    assert "process namespace" in caplog.text


def test_a_run_of_a_session_that_is_not_stored_sends_nothing(toolkit_way_in):
    manifest = render_job_manifest(SESSION, "r1", IMAGE)
    env = _run_env(manifest)

    assert not [name for name in env if name.startswith(("OTEL_", "GAIK_OTLP"))]
    assert _relay(manifest) is None


def test_no_run_sends_anything_while_no_way_in_is_set(monkeypatch):
    monkeypatch.delenv("WIZARD_POC_OTLP_ENDPOINT", raising=False)
    manifest = render_job_manifest(SESSION, "r1", IMAGE, monitored=True)
    env = _run_env(manifest)

    assert not [name for name in env if name.startswith(("OTEL_", "GAIK_OTLP"))]
    assert _relay(manifest) is None


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("WIZARD_POC_OTLP_ENDPOINT", "http://otlp-toolkit.example.org"),
        ("WIZARD_POC_OTLP_ENDPOINT", "https://otlp.example.org/v1/traces"),
        ("WIZARD_POC_OTLP_ENDPOINT", "https://otlp.example.org:4318"),
        ("WIZARD_POC_OTLP_SECRET", "Not_A_Secret"),
    ],
)
def test_a_mistyped_monitoring_setting_starts_the_run_unmonitored(
    toolkit_way_in, monkeypatch, caplog, variable, value
):
    """Monitoring never stops a run: the run starts, sends nothing, and the log says why."""
    monkeypatch.setenv(variable, value)

    with caplog.at_level("WARNING", logger=sandbox_runner.__name__):
        manifest = render_job_manifest(SESSION, "r1", IMAGE, monitored=True)
    env = _run_env(manifest)

    assert _relay(manifest) is None
    assert not [name for name in env if name.startswith(("OTEL_", "GAIK_OTLP"))]
    assert env["WIZARD_RUN_ID"]["value"] == "r1"
    assert variable in caplog.text and "r1" in caplog.text


def test_a_preflight_is_never_monitored(toolkit_way_in):
    manifest = render_job_manifest(SESSION, "r1-chk", IMAGE, kind=CHECK_KIND, monitored=True)
    env = _run_env(manifest)

    assert not [name for name in env if name.startswith(("OTEL_", "GAIK_OTLP"))]
    assert _relay(manifest) is None


def test_a_case_run_is_monitored_like_a_run(toolkit_way_in):
    case = "6f1c1f0e-3b5a-4c47-9a39-1c2b8f7e9d10"
    env = _run_env(render_job_manifest(SESSION, "r1", IMAGE, case_id=case, monitored=True))

    assert env["OTEL_RESOURCE_ATTRIBUTES"]["value"].startswith(f"gaik.run.id={run_ref('r1')}")


@pytest.mark.parametrize("version", ["v 3,x=y", ".3", "-3"])
def test_a_blueprint_version_of_another_shape_is_left_out(toolkit_way_in, version):
    env = _run_env(
        render_job_manifest(SESSION, "r1", IMAGE, monitored=True, blueprint_version=version)
    )

    assert env["OTEL_RESOURCE_ATTRIBUTES"]["value"] == (
        f"gaik.run.id={run_ref('r1')},deployment.environment.name=s4"
    )


def test_the_run_keeps_its_model_settings_beside_the_monitoring(toolkit_way_in):
    env = _run_env(render_job_manifest(SESSION, "r1", IMAGE, monitored=True))

    assert env["AZURE_API_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "gaik-demo-api-keys"
    assert env["WIZARD_RUN_ID"]["value"] == "r1"


def test_creating_a_monitored_run_submits_a_job_that_sends_its_spans(toolkit_way_in):
    batch = FakeBatch()

    run_id = _runner(batch=batch).create_run(SESSION, monitored=True, blueprint_version="2")

    env = _run_env(batch.created[0]["body"])
    assert env["OTEL_RESOURCE_ATTRIBUTES"]["value"].startswith(
        f"gaik.run.id={run_ref(run_id)},gaik.config.blueprint_version=2"
    )


@pytest.mark.parametrize(("major", "minor"), [("1", "28"), ("1", "28+"), ("0", "99")])
def test_a_cluster_too_old_for_the_relay_gets_the_run_without_it(
    toolkit_way_in, caplog, major, minor
):
    """There the relay would never end and the run would wait for it until its deadline."""
    batch = FakeBatch()

    with caplog.at_level("WARNING"):
        run_id = _runner(batch=batch, version=FakeVersion(major, minor)).create_run(
            SESSION, monitored=True, blueprint_version="2"
        )

    manifest = batch.created[0]["body"]
    assert _relay(manifest) is None
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in _run_env(manifest)
    assert f"run {run_id} starts unmonitored: the relay needs Kubernetes 1.29" in caplog.text


@pytest.mark.parametrize(("major", "minor"), [("1", "29"), ("1", "35+"), ("2", "0")])
def test_a_cluster_new_enough_gets_the_relay(toolkit_way_in, major, minor):
    batch = FakeBatch()

    _runner(batch=batch, version=FakeVersion(major, minor)).create_run(SESSION, monitored=True)

    assert _relay(batch.created[0]["body"])["restartPolicy"] == "Always"


def test_a_version_that_cannot_be_read_starts_runs_unmonitored_until_it_is_asked_again(
    toolkit_way_in, monkeypatch, caplog
):
    batch = FakeBatch()
    unreadable = FakeVersion(error=RuntimeError("forbidden"))

    with caplog.at_level("WARNING"):
        _runner(batch=batch, version=unreadable).create_run(SESSION, monitored=True)
        _runner(batch=batch, version=unreadable).create_run(SESSION, monitored=True)
    # Five minutes later.
    monkeypatch.setattr(sandbox_runner, "_RELAY_ASK_AFTER", 0.0)
    _runner(batch=batch, version=FakeVersion()).create_run(SESSION, monitored=True)

    assert [_relay(one["body"]) is None for one in batch.created] == [True, True, False]
    # Not by every run: the second one did not ask.
    assert unreadable.asked == 1
    assert caplog.text.count("the cluster's version could not be read: RuntimeError") == 1
    assert caplog.text.count("this cluster has not said it has them") == 2


def test_the_clusters_version_is_read_once_for_all_runs(toolkit_way_in):
    version = FakeVersion()

    for _ in range(3):
        _runner(version=version).create_run(SESSION, monitored=True)

    assert version.asked == 1


def test_a_cluster_with_sidecars_switched_off_gets_the_run_without_the_relay(
    toolkit_way_in, caplog
):
    """New enough by its version, and still the relay would never end there."""
    batch = FakeBatch(sidecars=False)

    with caplog.at_level("WARNING"):
        run_id = _runner(batch=batch, version=FakeVersion("1", "31")).create_run(
            SESSION, monitored=True, blueprint_version="2"
        )

    manifest = batch.created[0]["body"]
    assert _relay(manifest) is None
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in _run_env(manifest)
    assert "span-relay-state" not in [
        v["name"] for v in manifest["spec"]["template"]["spec"]["volumes"]
    ]
    assert f"run {run_id} starts unmonitored: the relay needs Kubernetes 1.29" in caplog.text
    assert "sidecar containers" in caplog.text


def test_the_cluster_is_asked_with_the_runs_own_job_and_makes_nothing_of_it(toolkit_way_in):
    batch = FakeBatch()

    run_id = _runner(batch=batch).create_run(SESSION, monitored=True)

    assert [t["metadata"]["name"] for t in batch.trials] == [job_name(run_id)]
    assert _relay(batch.trials[0])["restartPolicy"] == "Always"
    assert len(batch.created) == 1


def test_the_cluster_is_asked_once_for_all_runs(toolkit_way_in):
    batch, version = FakeBatch(), FakeVersion()

    for _ in range(3):
        _runner(batch=batch, version=version).create_run(SESSION, monitored=True)

    assert (len(batch.trials), version.asked, len(batch.created)) == (1, 1, 3)


def test_a_cluster_too_old_by_its_version_is_not_asked_for_a_trial(toolkit_way_in):
    batch = FakeBatch()

    _runner(batch=batch, version=FakeVersion("1", "28")).create_run(SESSION, monitored=True)

    assert batch.trials == []


def test_a_trial_that_cannot_be_made_starts_runs_unmonitored_until_it_is_tried_again(
    toolkit_way_in, monkeypatch, caplog
):
    """Unmonitored is the safe side: a relay the cluster does not keep running never ends."""
    refusing = FakeBatch(trial_error=RuntimeError("forbidden"))
    version = FakeVersion()

    with caplog.at_level("WARNING"):
        for _ in range(3):
            _runner(batch=refusing, version=version).create_run(SESSION, monitored=True)
    # Five minutes later the cluster answers.
    monkeypatch.setattr(sandbox_runner, "_RELAY_ASK_AFTER", 0.0)
    answering = FakeBatch()
    _runner(batch=answering, version=version).create_run(SESSION, monitored=True)

    assert [_relay(one["body"]) for one in refusing.created] == [None] * 3
    assert (len(refusing.trials), version.asked) == (1, 2)
    assert caplog.text.count("could not be asked whether it keeps the relay: RuntimeError") == 1
    assert _relay(answering.created[0]["body"]) is not None


def test_the_cluster_is_asked_again_only_after_five_minutes(toolkit_way_in, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(sandbox_runner.time, "monotonic", lambda: now[0])
    refusing = FakeBatch(trial_error=RuntimeError("forbidden"))

    def run() -> int:
        _runner(batch=refusing).create_run(SESSION, monitored=True)
        return len(refusing.trials)

    assert run() == 1
    now[0] += 299
    assert run() == 1
    now[0] += 2
    assert run() == 2


def test_an_answer_the_api_cannot_read_starts_the_run_unmonitored(toolkit_way_in):
    """It says nothing about sidecars either way, and nothing is not a yes."""

    class Unreadable(FakeBatch):
        def create_namespaced_job(self, namespace, body, **kwargs):
            if kwargs.get("dry_run"):
                return SimpleNamespace(data=b"not json")
            return super().create_namespaced_job(namespace, body, **kwargs)

    batch = Unreadable()

    _runner(batch=batch).create_run(SESSION, monitored=True)

    assert _relay(batch.created[0]["body"]) is None


def test_the_cluster_is_given_five_seconds_for_each_answer(toolkit_way_in):
    """Both are asked before a run is made, and a case's claim waits on that."""
    asked: dict = {}

    class Version(FakeVersion):
        def get_code(self, **kwargs):
            asked["version"] = kwargs
            return super().get_code(**kwargs)

    class Batch(FakeBatch):
        def create_namespaced_job(self, namespace, body, **kwargs):
            if kwargs.get("dry_run"):
                asked["trial"] = kwargs
            return super().create_namespaced_job(namespace, body, **kwargs)

    _runner(batch=Batch(), version=Version()).create_run(SESSION, monitored=True)

    assert asked["version"]["_request_timeout"] == 5
    assert asked["trial"]["_request_timeout"] == 5


def test_no_trial_is_made_for_a_run_that_sends_nothing(toolkit_way_in, monkeypatch):
    batch = FakeBatch()

    _runner(batch=batch).create_run(SESSION)
    _runner(batch=batch).create_run(SESSION, kind=CHECK_KIND, monitored=True)
    monkeypatch.setenv("WIZARD_POC_OTLP_ENDPOINT", "https://otlp.example.org:4318")
    _runner(batch=batch).create_run(SESSION, monitored=True)
    monkeypatch.delenv("WIZARD_POC_OTLP_ENDPOINT")
    _runner(batch=batch).create_run(SESSION, monitored=True)

    assert batch.trials == []
    assert len(batch.created) == 4


def test_the_clusters_version_is_not_asked_for_a_run_that_sends_nothing(
    toolkit_way_in, monkeypatch
):
    version = FakeVersion()

    _runner(version=version).create_run(SESSION)
    _runner(version=version).create_run(SESSION, kind=CHECK_KIND, monitored=True)
    monkeypatch.delenv("WIZARD_POC_OTLP_ENDPOINT")
    _runner(version=version).create_run(SESSION, monitored=True)

    assert version.asked == 0


class RelayCore:
    """A cluster whose run pod has, or lacks, a relay with this log."""

    def __init__(self, log="", relay=True, error=None, list_error=None):
        self.log, self.relay, self.error, self.list_error = log, relay, error, list_error
        self.log_args: dict | None = None
        self.list_timeout = None

    def list_namespaced_pod(self, namespace, label_selector, _request_timeout=None):
        self.list_timeout = _request_timeout
        if self.list_error:
            raise self.list_error
        inits = [SimpleNamespace(name="fetch-poc")]
        if self.relay:
            inits.append(SimpleNamespace(name=RELAY_CONTAINER))
        pod = SimpleNamespace(
            metadata=SimpleNamespace(name="pod-1"), spec=SimpleNamespace(init_containers=inits)
        )
        return SimpleNamespace(items=[pod])

    def read_namespaced_pod_log(self, **kwargs):
        self.log_args = kwargs
        if self.error:
            raise self.error
        return self.log


def test_what_the_relay_could_not_deliver_is_read_from_its_own_container():
    core = RelayCore(
        "span relay: not delivered: the stack answered 401\n"
        "span relay: not delivered: the stack answered 401\n"
        "span relay: this run's limit is reached, the rest of its spans are dropped\n"
    )

    notes = _runner(core=core).relay_notes("run-1")

    assert notes == [
        "span relay: not delivered: the stack answered 401",
        "span relay: this run's limit is reached, the rest of its spans are dropped",
    ]
    assert core.log_args["container"] == RELAY_CONTAINER
    assert core.log_args["name"] == "pod-1"


def test_every_line_the_relay_script_can_write_is_kept():
    """The shape the notes are held to takes all of the script's own lines."""
    from wizard_api.services.span_relay_script import RELAY_SCRIPT

    said = re.findall(r'say(?:_once)?\("([^"%]+)', RELAY_SCRIPT)
    assert len(said) >= 6
    for words in said:
        line = f"span relay: {words}".rstrip() + " ConnectionRefusedError"
        assert _runner(core=RelayCore(line)).relay_notes("run-1") == [line], words


def test_a_line_of_another_shape_is_not_copied_from_the_relays_log():
    core = RelayCore(
        "Traceback (most recent call last):\n"
        "span relay: not delivered: <script>alert(1)</script>\n"
        "span relay: " + "x" * 200 + "\n"
        "span relay: no token, spans are dropped\n"
    )

    assert _runner(core=core).relay_notes("run-1") == ["span relay: no token, spans are dropped"]


def test_a_run_without_a_relay_has_no_notes_and_its_log_is_not_asked_for():
    core = RelayCore("span relay: no token, spans are dropped", relay=False)

    assert _runner(core=core).relay_notes("run-1") == []
    assert core.log_args is None


@pytest.mark.parametrize("where", ["error", "list_error"])
def test_a_relay_log_that_cannot_be_read_is_told_apart_from_one_that_says_nothing(where):
    """None, not an empty list: the lines may still be there to read later."""
    core = RelayCore(**{where: RuntimeError("the cluster is away")})

    assert _runner(core=core).relay_notes("run-1") is None
    assert _runner(core=RelayCore("")).relay_notes("run-1") == []


def test_reading_a_relays_log_gives_up_after_a_few_seconds():
    """The reads sit on the paths that settle a case and delete a run."""
    core = RelayCore("span relay: no token, spans are dropped")

    _runner(core=core).relay_notes("run-1")

    assert core.list_timeout == sandbox_runner.RELAY_NOTES_TIMEOUT_S == 5
    assert core.log_args["_request_timeout"] == 5


def test_up_to_ten_different_lines_of_a_relay_are_copied():
    log = "".join(f"span relay: not delivered: the stack answered {500 + n}\n" for n in range(14))

    assert len(_runner(core=RelayCore(log)).relay_notes("run-1")) == 10


@pytest.fixture
def nothing_noted(monkeypatch):
    monkeypatch.setattr(sandbox_runner, "_RELAY_NOTED", {})


def test_what_the_relay_said_is_logged_once_however_often_the_run_is_read(nothing_noted, caplog):
    """A run is read at the end of its stream, for the agent, and when its Job is removed."""
    runner = _runner(core=RelayCore("span relay: no token, spans are dropped"))

    with caplog.at_level("WARNING"):
        for _ in range(3):
            runner.log_relay_notes("run-1")
        runner.log_relay_notes("run-2")

    assert caplog.text.count("run run-1: span relay: no token, spans are dropped") == 1
    assert caplog.text.count("run run-2: span relay: no token, spans are dropped") == 1


def test_a_relay_that_cannot_be_read_never_stops_the_caller(nothing_noted, caplog):
    runner = _runner(core=RelayCore(error=RuntimeError("gone")))
    unconfigured = SandboxRunner(namespace=None, image=None)

    with caplog.at_level("WARNING"):
        runner.log_relay_notes("run-1")
        unconfigured.log_relay_notes("run-2")

    assert "span relay" not in caplog.text


def test_a_run_whose_relay_could_not_be_read_is_read_again_the_next_time(nothing_noted, caplog):
    """It is not marked as noted, so the place that reads it next tries again."""
    core = RelayCore("span relay: no token, spans are dropped", error=RuntimeError("away"))
    runner = _runner(core=core)

    with caplog.at_level("WARNING"):
        runner.log_relay_notes("run-1")
        assert "span relay" not in caplog.text
        core.error = None
        runner.log_relay_notes("run-1")
        runner.log_relay_notes("run-1")

    assert caplog.text.count("run run-1: span relay: no token, spans are dropped") == 1


def test_runs_noted_side_by_side_are_each_logged_once(nothing_noted, caplog):
    runner = _runner(core=RelayCore("span relay: no token, spans are dropped"))

    with caplog.at_level("WARNING"):
        threads = [
            threading.Thread(target=runner.log_relay_notes, args=(f"run-{n % 5}",))
            for n in range(40)
        ]
        for one in threads:
            one.start()
        for one in threads:
            one.join()

    for n in range(5):
        assert caplog.text.count(f"run run-{n}: span relay: no token") == 1


def test_only_the_newest_runs_are_remembered_as_noted(nothing_noted, monkeypatch):
    monkeypatch.setattr(sandbox_runner, "_RELAY_NOTED_MAX", 3)
    runner = _runner(core=RelayCore())

    for number in range(5):
        runner.log_relay_notes(f"run-{number}")

    assert list(sandbox_runner._RELAY_NOTED) == ["run-2", "run-3", "run-4"]


class _Ordered:
    """A cluster that keeps the order in which a relay's log was read and Jobs were deleted."""

    def __init__(self, jobs=()):
        self.events: list[str] = []
        self.core = RelayCore("span relay: not delivered: the stack answered 401")
        self.batch = FakeBatch(existing=list(jobs))
        read, delete = self.core.read_namespaced_pod_log, self.batch.delete_namespaced_job
        self.core.read_namespaced_pod_log = lambda **k: self.events.append("log") or read(**k)
        self.batch.delete_namespaced_job = lambda **k: (
            self.events.append("delete " + k["name"]) or delete(**k)
        )


def test_removing_a_run_copies_what_its_relay_said_first(nothing_noted, caplog):
    """The relay's own log goes with the pod, and the pod goes with the Job."""
    cluster = _Ordered()

    with caplog.at_level("WARNING"):
        _runner(batch=cluster.batch, core=cluster.core).delete_run("run-1")

    assert cluster.events == ["log", f"delete {job_name('run-1')}"]
    assert "run run-1: span relay: not delivered: the stack answered 401" in caplog.text


def test_removing_a_sessions_runs_copies_what_each_relay_said_first(nothing_noted, caplog):
    labels = {
        sandbox_runner.APP_LABEL: sandbox_runner.APP_NAME,
        sandbox_runner.INSTANCE_LABEL: sandbox_runner.instance_name(),
        sandbox_runner.SESSION_LABEL: SESSION,
    }
    jobs = [
        SimpleNamespace(metadata=SimpleNamespace(name=job_name(run), labels=labels))
        for run in ("run-1", "run-2")
    ]
    cluster = _Ordered(jobs)

    with caplog.at_level("WARNING"):
        _runner(batch=cluster.batch, core=cluster.core).delete_session_runs(SESSION)

    assert cluster.events == [
        "log",
        f"delete {job_name('run-1')}",
        "log",
        f"delete {job_name('run-2')}",
    ]
    for run in ("run-1", "run-2"):
        assert f"run {run}: span relay: not delivered: the stack answered 401" in caplog.text


def test_the_api_logs_what_the_relay_said_and_survives_a_runner_without_one(nothing_noted, caplog):
    from wizard_api.routers.sessions import _note_relay

    with caplog.at_level("WARNING"):
        _note_relay(_runner(core=RelayCore("span relay: no token, spans are dropped")), "run-7")
        _note_relay(object(), "run-8")

    assert "run run-7: span relay: no token, spans are dropped" in caplog.text
    assert "run-8" not in caplog.text


def test_a_run_is_created_unmonitored_unless_asked(toolkit_way_in):
    batch = FakeBatch()

    _runner(batch=batch).create_run(SESSION)

    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in _run_env(batch.created[0]["body"])
