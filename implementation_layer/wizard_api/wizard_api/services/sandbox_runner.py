"""Run a generated PoC package in an isolated sandbox Job (#91).

The manifest stays the single source of truth for what a run is allowed to do:
this renders `deploy/openshift/sandbox-job.yaml` exactly as
`scripts/submit-sandbox-job.sh` does, then submits it through the Kubernetes API
rather than shelling out to `oc`. The api container has no `oc` binary, and
following a pod's log needs the API anyway, so the script stays for hand-runs
and this is the path the UI uses.

The Kubernetes client is optional, like the Claude SDK in agent_service: the
module imports and its pure parts are testable without a cluster, and the parts
that need one raise a clear error instead of failing at import.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:  # pragma: no cover - exercised only where the cluster client is installed
    from kubernetes import client as k8s_client
    from kubernetes import config as k8s_config

    _K8S_AVAILABLE = True
except ImportError:  # pragma: no cover - the common case in unit tests
    k8s_client = k8s_config = None  # type: ignore[assignment]
    _K8S_AVAILABLE = False

import httpx
import yaml

from wizard_api.config import get_service_token
from wizard_api.telemetry import run_ref

_HERE = Path(__file__).resolve()
_MANIFEST_RELATIVE = Path("deploy") / "openshift" / "sandbox-job.yaml"


def resolve_manifest() -> Path | None:
    """Locate sandbox-job.yaml (env override wins).

    Not a fixed number of `parents[...]`: in a checkout this file sits four
    levels below implementation_layer, and in the image it sits at
    /app/wizard_api/services, where that same arithmetic lands on "/" — the
    mistake #180 was about, in a different file. Each candidate is checked for
    existence instead, and a deployment that has the manifest somewhere else
    sets the variable.
    """
    env = os.getenv("WIZARD_SANDBOX_MANIFEST", "").strip()
    if env:
        return Path(env)

    def ancestor(levels: int, *parts: str | Path) -> Path | None:
        """`_HERE` has fewer ancestors in the image than in a checkout, and
        indexing past the root raises rather than returning nothing."""
        parents = _HERE.parents
        if levels >= len(parents):
            return None
        return parents[levels].joinpath(*parts)

    candidates = (
        # Installed image: the Dockerfile copies the manifest beside the app.
        Path("/manifests/sandbox-job.yaml"),
        # Checkout: …/wizard_api/wizard_api/services → implementation_layer.
        ancestor(3, _MANIFEST_RELATIVE),
        # Editable install from the repo root.
        ancestor(4, "implementation_layer", _MANIFEST_RELATIVE),
    )
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            return candidate
    return None


JOB_NAME_PREFIX = "wizard-v2-poc-run-"

#: How long the run container may take to start once its pod exists: the init
#: container's package fetch plus, on a node that has not seen it yet, the pull
#: of the runner image (hundreds of MB). Separate from the 120 s wait for the pod
#: itself, which it used to share. The Job's own activeDeadlineSeconds bounds the
#: run proper.
CONTAINER_START_TIMEOUT_SECONDS = 300
RUN_CONTAINER = "poc-run"

#: The manifest ships a registry placeholder so the file is not tied to one
#: OpenShift project. Submitting it would create a Job that dies on
#: ImagePullBackOff, so it is refused before anything is created — the same
#: check the shell script makes.
_IMAGE_PLACEHOLDER = "PROJECT_PLACEHOLDER"


#: Label the manifest puts on every Job (and its pod) naming the session it runs.
SESSION_LABEL = "wizard-v2/session-id"

#: Label naming what kind of run a Job is. Absent means a real run of the package;
#: ``check`` is the preflight (#252), which calls no model and must never be
#: recorded as the successful run that opens the deployable download.
RUN_KIND_LABEL = "wizard-v2/run-kind"
CHECK_KIND = "check"

#: Run kind of a case run: the package on one case's inputs, not on its own
#: sample input. Like the preflight, never the run that opens the deployable.
CASE_KIND = "case"

#: Label naming the case a run belongs to. A case run fetches the package with
#: that case's own inputs in place of ``sample_input/`` (case_service).
CASE_LABEL = "wizard-v2/case-id"

#: Labels the API adds to the Job itself, so that it can count the runs of its
#: own stack (staging and s4 share one project) and of one user, and find a
#: preflight of the same package again. The user is a digest: a label value
#: cannot hold an email address.
APP_LABEL = "app"
APP_NAME = "wizard-v2-poc-run"
INSTANCE_LABEL = "wizard-v2/instance"
USER_LABEL = "wizard-v2/user"
VERSION_LABEL = "wizard-v2/package-version"
#: A digest of the runner image the Job runs, so a preflight is reused only on
#: the image it passed on. Image references do not fit a label value as such.
IMAGE_LABEL = "wizard-v2/runner-image"
_LABEL_VALUE = re.compile(r"^[a-z0-9]{1,63}$")
CHECK_DEADLINE_SECONDS = 180

logger = logging.getLogger(__name__)

#: Held around count-then-create, and around reuse-or-create of a preflight. The
#: api runs as one replica (the sessions volume is RWO) and FastAPI runs its sync
#: route handlers in a thread pool, so parallel requests of this one process are
#: what could both pass the count before either Job exists. Re-entrant because
#: ``start_check`` creates its Job through ``create_run``.
_CREATE_LOCK = threading.RLock()


class SandboxNotConfiguredError(RuntimeError):
    """Raised when the cluster client or the runner image is missing."""


class RunLimitError(RuntimeError):
    """This stack, or this user, already has as many runs going as it may.

    Every run and preflight is a Job that reserves CPU and memory from the
    project's shared quota, which the apps in the project need for their own
    rollouts. The caller is told to try again once a run has finished.
    """

    retry_after_s = 30


class RunNotFoundError(LookupError):
    """The run does not exist, or belongs to another session.

    One error for both, like the 404 for a session that is not the caller's:
    a caller must not be able to tell a stranger's run from a missing one.
    """


#: The socket of the sidecar that holds the cluster token (``wizard_api.sandbox_gate``).
#: A socket in a volume of these two containers, not a port: the agent container
#: shares the pod's network. Unset: this process talks to the cluster itself.
GATE_SOCKET_ENV = "WIZARD_SANDBOX_GATE_SOCKET"
GATE_TOKEN_HEADER = "X-Wizard-Service-Token"
#: How the gate says which of the runner's errors it met. The api raises the same
#: one, so a route answers alike with and without a gate.
GATE_STATUS: dict[type[Exception], int] = {
    RunNotFoundError: 404,
    ValueError: 409,
    RunLimitError: 429,
    SandboxNotConfiguredError: 503,
}
#: What makes a Job. When one of these loses its answer, the Job may be there.
GATE_CREATES = ("create_run", "start_check")
#: Under ``case_service.CLAIM_MAX_AGE``: the api must not hold a case past its claim.
#: The gate is told when the api gives up, and makes no Job after that (``give_up_at``).
GATE_TIMEOUT_S = 100
#: A log stream may be silent for as long as its run works: the waits for the pod
#: and its container, then the run's own ten minutes.
GATE_STREAM_TIMEOUT_S = 1200


class SandboxGateError(RuntimeError):
    """The gate answered something that is none of the runner's own errors."""


class SandboxGateDownError(SandboxNotConfiguredError):
    """The gate does not answer now, for example while it starts again.

    To a route it is a sandbox that is not available. It does not say that this
    deployment has none: whoever goes on without a sandbox must not go on here.
    """


class _Gate:
    """The api's side of ``wizard_api.sandbox_gate``."""

    def __init__(self, socket: str) -> None:
        self._socket = socket

    def _client(self, timeout: float) -> httpx.Client:
        return httpx.Client(
            base_url="http://sandbox-gate",
            transport=httpx.HTTPTransport(uds=self._socket),
            headers={GATE_TOKEN_HEADER: get_service_token() or ""},
            timeout=httpx.Timeout(timeout, connect=5),
        )

    @staticmethod
    def _raise_for(response: httpx.Response, *, names_run: bool = False) -> None:
        if response.status_code == 200:
            return
        try:
            detail = str(response.json()["detail"])
        except (ValueError, KeyError, TypeError):
            detail = ""
        for error, status in GATE_STATUS.items():
            if response.status_code == status:
                raise error(detail)
        if response.status_code == 422:
            # An id of another shape than a run's or a session's. A run id comes
            # from the caller's address, and one that names no run is not found.
            raise (
                RunNotFoundError("not a run")
                if names_run
                else ValueError("the sandbox gate refused the request's values")
            )
        raise SandboxGateError(f"the sandbox gate answered {response.status_code}: {detail}")

    def ask(self, what: str, **fields: Any) -> Any:
        try:
            with self._client(GATE_TIMEOUT_S) as client:
                response = client.post(f"/{what}", json=fields)
        except httpx.TransportError as exc:
            if what in GATE_CREATES and not isinstance(
                exc, (httpx.ConnectError, httpx.ConnectTimeout)
            ):
                # Not "no sandbox": the caller removes a Job that may have been made.
                raise SandboxGateError("the sandbox gate's answer was lost") from exc
            raise SandboxGateDownError("the sandbox gate does not answer") from exc
        self._raise_for(response, names_run="run_id" in fields and what != "create_run")
        return response.json()["result"]

    def lines(self, what: str, **fields: Any) -> Iterator[str]:
        try:
            with (
                self._client(GATE_STREAM_TIMEOUT_S) as client,
                client.stream("POST", f"/{what}", json=fields) as response,
            ):
                if response.status_code != 200:
                    response.read()
                self._raise_for(response, names_run=True)
                yield from _lines(response.iter_bytes())
        except httpx.TransportError as exc:
            raise SandboxGateDownError("the sandbox gate does not answer") from exc


def kubernetes_available() -> bool:
    return _K8S_AVAILABLE


_warned_unpinned_runner: set[str] = set()


def runner_image() -> str | None:
    image = os.getenv("WIZARD_POC_RUNNER_IMAGE", "").strip()
    if image and "@sha256:" not in image and image not in _warned_unpinned_runner:
        # A tag can name another image tomorrow; deploy.sh pins it by digest.
        _warned_unpinned_runner.add(image)
        logger.warning(
            "WIZARD_POC_RUNNER_IMAGE names a tag, not a digest: runs use whatever "
            "that tag names when they start (deploy.sh pin fixes it)"
        )
    return image or None


DEFAULT_RUNNER_SECRET = "gaik-demo-api-keys"
RUNNER_SECRET_ENV = "WIZARD_POC_RUNNER_SECRET"
_SECRET_NAME = re.compile(r"^[a-z0-9]([-a-z0-9]{0,251}[a-z0-9])?$")


def runner_secret() -> str:
    """The Secret a run reads its model settings from (AZURE_API_KEY and the rest).

    The project's shared ``gaik-demo-api-keys`` unless ``WIZARD_POC_RUNNER_SECRET``
    names another one, for example one holding a key with its own spending cap.
    The api and the agent keep the shared key; only the runs change. A name that
    is not a Kubernetes Secret name is refused rather than ignored.
    """
    name = os.getenv(RUNNER_SECRET_ENV, "").strip()
    if not name:
        return DEFAULT_RUNNER_SECRET
    if not _SECRET_NAME.match(name):
        raise SandboxNotConfiguredError(f"{RUNNER_SECRET_ENV} is not a Secret name")
    return name


def runs_use_shared_key() -> bool:
    """Whether the test runs read their model settings from the project's shared Secret.

    While they do, code a user writes in the PoC tab's editor is not saved
    (``poc_service.package_file_read_only``): user-written code runs only with
    a runner key of its own. A ``WIZARD_POC_RUNNER_SECRET`` that is not a
    Secret name counts as the shared one; no run starts with it either.
    """
    try:
        return runner_secret() == DEFAULT_RUNNER_SECRET
    except SandboxNotConfiguredError:
        return True


#: Where a run sends gaik's spans: the monitoring stack's toolkit way in
#: (``gaik-aiops``, port 4322 behind its Route). Unset, a run sends nothing.
POC_OTLP_ENDPOINT_ENV = "WIZARD_POC_OTLP_ENDPOINT"
#: The Secret, in the runs' namespace, whose ``token`` key holds the toolkit's token.
POC_OTLP_SECRET_ENV = "WIZARD_POC_OTLP_SECRET"
DEFAULT_POC_OTLP_SECRET = "aiops-otlp-toolkit"
#: The name a run sends as its own. The toolkit's way in stores every run as
#: ``gaik-toolkit`` and keeps this beside it (``gaik.producer.service_name``),
#: so the wizard's test runs can be told apart from other toolkit runs.
POC_SERVICE_NAME = "wizard-poc-run"
#: The second container of a monitored run's pod: it holds the toolkit's token
#: and passes the run's spans on (``span_relay_script``).
RELAY_CONTAINER = "span-relay"
#: The relay's own volume and where it mounts it: the count of what the run has
#: passed on is kept there, so a relay the pod starts again goes on from it. No
#: other container of the pod mounts it.
RELAY_STATE_VOLUME = "span-relay-state"
RELAY_STATE_PATH = "/relay-state"
#: The Kubernetes from which an init container may restart, which is what keeps
#: the relay running beside the run. An older cluster, or a newer one with
#: sidecar containers switched off, drops that setting without an error and runs
#: the relay as an ordinary init container: it never ends, and the run would
#: wait for it until its deadline.
RELAY_KUBERNETES = (1, 29)
#: Whether this cluster keeps the relay running, once it has said so (``_relay_can_run``).
_RELAY_CAN_RUN: bool | None = None
#: A cluster that did not answer is asked again only after this long, and until
#: this moment (``time.monotonic``); runs start unmonitored meanwhile.
RELAY_ASK_AGAIN_S = 300
_RELAY_ASK_AFTER = 0.0
#: How long the api waits for each of the two answers, before a run is made.
RELAY_ASK_TIMEOUT_S = 5
#: A line of the relay's own log, as its script writes them: fixed words, a
#: status code or an exception's name. Only such lines are copied to the api's log.
_RELAY_LINE = re.compile(r"^span relay: [A-Za-z0-9 ,:.'-]{1,120}$")
#: The runs whose relay lines are in the api's log already (``log_relay_notes``):
#: a run is read at the end of its stream and again when its Job is removed.
_RELAY_NOTED: dict[str, None] = {}
_RELAY_NOTED_MAX = 500
#: Runs are read from request threads side by side.
_RELAY_NOTED_LOCK = threading.Lock()
#: How long the api waits for the cluster when it reads a relay's log.
RELAY_NOTES_TIMEOUT_S = 5
#: An ``https://`` host on port 443, named or not: the sandbox's network policy
#: lets a run's pod out on TCP 443 only, so another port would be accepted here
#: and every span then dropped at the pod's edge.
_OTLP_ENDPOINT = re.compile(r"^https://[A-Za-z0-9.-]+(:443)?/?$")
#: The shape the toolkit's way in keeps a resource attribute's value in
#: (``transform/toolkit`` in gaik-aiops' collector): a value of another shape is
#: removed there, so it is not sent.
_OTLP_WORD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,99}$")


def poc_otlp_endpoint() -> str | None:
    """The toolkit's way in that a run sends to, or None when runs send nothing.

    Only an ``https://`` address with a host, on port 443: the relay beside the
    run (``_send_spans``) sends the toolkit's token there, the pod's network
    policy lets it out on that port only, and the run container itself gets the
    relay's loopback address, never this one.
    """
    value = os.getenv(POC_OTLP_ENDPOINT_ENV, "").strip()
    if not value:
        return None
    if not _OTLP_ENDPOINT.match(value):
        raise SandboxNotConfiguredError(
            f"{POC_OTLP_ENDPOINT_ENV} is not an https:// address on port 443"
        )
    return value.rstrip("/")


def poc_otlp_secret() -> str:
    """The Secret the relay beside a run reads the toolkit's token from (key ``token``).

    The run container never refers to it.
    """
    name = os.getenv(POC_OTLP_SECRET_ENV, "").strip()
    if not name:
        return DEFAULT_POC_OTLP_SECRET
    if not _SECRET_NAME.match(name):
        raise SandboxNotConfiguredError(f"{POC_OTLP_SECRET_ENV} is not a Secret name")
    return name


def deployment_environment() -> str | None:
    """``deployment.environment.name`` from the api's own ``OTEL_RESOURCE_ATTRIBUTES``.

    A run is then filed under the same environment (s4, staging) as the session
    that started it.
    """
    for item in os.getenv("OTEL_RESOURCE_ATTRIBUTES", "").split(","):
        key, _, value = item.partition("=")
        if key.strip() == "deployment.environment.name" and _OTLP_WORD.match(value.strip()):
            return value.strip()
    return None


def instance_name() -> str:
    """Resource-name prefix of this stack (``wizard-v2`` or ``wizard-v2-<instance>``).

    deploy.sh sets it on the api Deployment; the Job addresses its own stack's api
    Service and token Secret with it.
    """
    return os.getenv("WIZARD_INSTANCE_NAME", "").strip() or "wizard-v2"


def sandbox_namespace() -> str | None:
    """The project the Jobs go into. In-cluster this is the pod's own namespace."""
    explicit = os.getenv("WIZARD_SANDBOX_NAMESPACE", "").strip()
    if explicit:
        return explicit
    token_ns = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")
    if token_ns.is_file():
        return token_ns.read_text(encoding="utf-8").strip() or None
    return None


#: Seconds the cluster gets to accept a new Job.
CREATE_TIMEOUT_S = 30


def new_run_id(now: datetime | None = None) -> str:
    """A DNS-1123-safe run id, matching submit-sandbox-job.sh: the start time and
    eight random hex digits.

    Nothing of the session id is in it: a run id leaves the pod on spans and in
    log lines, where the session id may only appear pseudonymised. The Job's
    labels tie it to its session.
    """
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%d%H%M%S")
    return f"{stamp}-{secrets.token_hex(4)}"


def user_label(user_id: str) -> str:
    """The value of ``USER_LABEL`` for one user: a short digest of the id."""
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]


def image_label(image: str) -> str:
    """The value of ``IMAGE_LABEL`` for one runner image reference."""
    return hashlib.sha256(image.encode("utf-8")).hexdigest()[:16]


def _manifest_image(manifest: dict[str, Any]) -> str | None:
    """The image the rendered Job runs the package in."""
    for container in manifest["spec"]["template"]["spec"].get("containers") or []:
        if container.get("name") == RUN_CONTAINER:
            return container.get("image")
    return None


def _int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default


def max_active_runs() -> int:
    """Runs and preflights of this stack that may be unfinished at once."""
    return _int_env("WIZARD_MAX_ACTIVE_RUNS", 4)


def max_active_runs_per_user() -> int:
    """Runs and preflights of one user that may be unfinished at once."""
    return _int_env("WIZARD_MAX_ACTIVE_RUNS_PER_USER", 2)


def job_name(run_id: str) -> str:
    return f"{JOB_NAME_PREFIX}{run_id}"


def render_job_manifest(
    session_id: str,
    run_id: str,
    image: str,
    template: Path | None = None,
    kind: str | None = None,
    case_id: str | None = None,
    user_id: str | None = None,
    version: str | None = None,
    monitored: bool = False,
    blueprint_version: str | None = None,
) -> dict[str, Any]:
    """The Job for one run, rendered from the manifest the reviewer approved.

    Substitution is textual and identical to the shell script's `sed`, so the
    two paths cannot drift into producing different Jobs from the same file.

    ``monitored`` sends gaik's spans of the run to the toolkit's way in, when
    one is configured: for a session whose user allowed storing its data. A
    preflight calls no model and is never monitored.
    """
    path = template or resolve_manifest()
    if path is None or not path.is_file():
        raise SandboxNotConfiguredError(
            "sandbox Job manifest not found — set WIZARD_SANDBOX_MANIFEST to "
            "deploy/openshift/sandbox-job.yaml"
        )
    if _IMAGE_PLACEHOLDER in image:
        raise SandboxNotConfiguredError(
            "the runner image still carries the registry placeholder; set "
            "WIZARD_POC_RUNNER_IMAGE to the image you built"
        )

    text = path.read_text(encoding="utf-8")
    for placeholder, value in (
        ("SESSION_ID_PLACEHOLDER", session_id),
        ("RUN_ID_PLACEHOLDER", run_id),
        ("IMAGE_PLACEHOLDER", image),
        ("NAME_PLACEHOLDER", instance_name()),
    ):
        text = text.replace(placeholder, value)
    manifest = yaml.safe_load(text)
    labels = manifest["metadata"].setdefault("labels", {})
    labels[INSTANCE_LABEL] = instance_name()
    labels[IMAGE_LABEL] = image_label(_manifest_image(manifest) or image)
    if user_id:
        labels[USER_LABEL] = user_label(user_id)
    if version:
        if not _LABEL_VALUE.match(version):
            raise ValueError("not a package version")
        labels[VERSION_LABEL] = version
    if kind == CHECK_KIND:
        _make_preflight(manifest)
    if case_id:
        _make_case_run(manifest, case_id)
    if user_id:
        _set_user(manifest, user_id)
    _use_runner_secret(manifest, runner_secret())
    if monitored and kind != CHECK_KIND:
        _send_spans(manifest, run_id, blueprint_version)
    return manifest


def _send_spans(manifest: dict[str, Any], run_id: str, blueprint_version: str | None) -> None:
    """Have gaik in the run container send its spans, through a relay that holds the token.

    gaik (0.14 with ``gaik[otel]``) sends one trace per module run and a span per
    model call: names, models, tokens, cost and duration, and no text. Nothing
    on this side keeps text out, though. A run's code can send the relay spans
    of its own; the relay sets the run's labels and limits how much passes, and
    does not read what a span holds. The stack's way in does that for every
    sender: it keeps gaik's own names, and values of a fixed shape, and drops
    the rest.

    The run's code is written by the agent from a user's description, so the toolkit's
    token is kept out of its reach: the run container gets only the relay's
    address on the pod's loopback, and a second container (``span_relay_script``)
    holds the token, as a Secret reference, and passes the spans on to the
    toolkit's way in. Containers of a pod share its network and nothing else.

    The relay is an init container that restarts (a sidecar, Kubernetes 1.29 and
    later): it is up before the run starts, is stopped when the run ends, and its
    own exit never decides the pod's. It answers the run with 200 whatever became
    of the spans, so a missing Secret, a refusal or an unreachable stack shows in
    the relay's log and never in the user's run. The run id and the blueprint
    version go as resource attributes, the two the toolkit's way in keeps besides
    the environment and the version, so a run is found by them in MLflow. The
    run container gets them for gaik, and the relay gets them too and sets them
    itself on every span it passes on, so the run's code cannot change them.

    The relay also gets a volume of its own (``RELAY_STATE_VOLUME``), where it
    keeps the count of what the run has passed on: the pod starts a relay that
    ended again, and the run's limit must not start from nothing with it.
    """
    from wizard_api.services.span_relay_script import RELAY_PATH, RELAY_PORT, RELAY_SCRIPT

    try:
        endpoint = poc_otlp_endpoint()
        secret = poc_otlp_secret()
    except SandboxNotConfiguredError as exc:
        # Monitoring never stops a run: a mistyped address or Secret name would
        # otherwise fail the runs of the users who allowed storing, and only theirs.
        logger.warning("run %s starts unmonitored: %s", run_id, exc)
        return
    if endpoint is None:
        return
    spec = manifest["spec"]["template"]["spec"]
    run = next((c for c in spec.get("containers") or [] if c.get("name") == RUN_CONTAINER), None)
    if run is None or not run.get("image"):
        return
    if spec.get("shareProcessNamespace"):
        # With one process namespace the run could read the relay's environment.
        logger.warning("run %s starts unmonitored: its pod shares a process namespace", run_id)
        return
    # The digest the wizard's own spans name the run by (``gaik.sandbox.run_id``),
    # so the two are matched; the run's id itself stays in the cluster.
    attributes = [f"gaik.run.id={run_ref(run_id)}"]
    if blueprint_version and _OTLP_WORD.match(blueprint_version):
        attributes.append(f"gaik.config.blueprint_version={blueprint_version}")
    environment = deployment_environment()
    if environment:
        attributes.append(f"deployment.environment.name={environment}")
    added = [
        {"name": "OTEL_EXPORTER_OTLP_ENDPOINT", "value": f"http://127.0.0.1:{RELAY_PORT}"},
        {"name": "OTEL_SERVICE_NAME", "value": POC_SERVICE_NAME},
        {"name": "OTEL_RESOURCE_ATTRIBUTES", "value": ",".join(attributes)},
    ]
    # Nothing of the token in the run container, whatever the manifest had there.
    dropped = {entry["name"] for entry in added} | {"OTEL_EXPORTER_OTLP_HEADERS", "GAIK_OTLP_TOKEN"}
    run["env"] = [e for e in run.get("env") or [] if e.get("name") not in dropped] + added
    relay = {
        "name": RELAY_CONTAINER,
        "image": run["image"],
        "restartPolicy": "Always",
        # Not the image's working directory, where the run's own files are in
        # the run container: the relay starts where there is nothing of a run.
        "workingDir": "/",
        "command": ["python", "-c", RELAY_SCRIPT],
        "env": [
            {
                "name": "GAIK_OTLP_TOKEN",
                "valueFrom": {"secretKeyRef": {"name": secret, "key": "token", "optional": True}},
            },
            {"name": "SPAN_RELAY_TARGET", "value": endpoint + RELAY_PATH},
            {"name": "SPAN_RELAY_PORT", "value": str(RELAY_PORT)},
            {"name": "SPAN_RELAY_STATE", "value": RELAY_STATE_PATH},
            # The relay puts these on every span it passes on, over whatever the
            # run's own code set: the run cannot file its spans as another run's.
            {
                "name": "SPAN_RELAY_LABELS",
                "value": ",".join([f"service.name={POC_SERVICE_NAME}", *attributes]),
            },
        ],
        "volumeMounts": [{"name": RELAY_STATE_VOLUME, "mountPath": RELAY_STATE_PATH}],
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        # Inside the Rahti project's limit range: a container asks for at least
        # 50m of CPU, and its limit is at most eight times what it asks for. A
        # pod with a container outside the range is refused, and the run with it.
        "resources": {
            "requests": {"cpu": "50m", "memory": "48Mi"},
            "limits": {"cpu": "250m", "memory": "96Mi"},
        },
    }
    others = [c for c in spec.get("initContainers") or [] if c.get("name") != RELAY_CONTAINER]
    spec["initContainers"] = [*others, relay]
    # In memory and a few bytes: three numbers, gone with the pod like the rest.
    volumes = [v for v in spec.get("volumes") or [] if v.get("name") != RELAY_STATE_VOLUME]
    state = {"name": RELAY_STATE_VOLUME, "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"}}
    spec["volumes"] = [*volumes, state]
    # Whatever the manifest had: no other container reaches the relay's count.
    for container in [*others, *(spec.get("containers") or [])]:
        mounts = container.get("volumeMounts")
        if mounts:
            container["volumeMounts"] = [m for m in mounts if m.get("name") != RELAY_STATE_VOLUME]


def _use_runner_secret(manifest: dict[str, Any], secret: str) -> None:
    """Point the run container's model settings at ``secret``.

    Only references to the shared model-key Secret change; the package fetch
    keeps its own token Secret. Done on the parsed manifest, like ``_set_user``.
    """
    if secret == DEFAULT_RUNNER_SECRET:
        return
    for container in manifest["spec"]["template"]["spec"].get("containers") or []:
        for entry in container.get("env") or []:
            ref = (entry.get("valueFrom") or {}).get("secretKeyRef")
            if ref and ref.get("name") == DEFAULT_RUNNER_SECRET:
                ref["name"] = secret


def _labels(job: Any) -> dict[str, str]:
    return getattr(getattr(job, "metadata", None), "labels", None) or {}


def _unfinished(job: Any) -> bool:
    """A Job that still holds its share of the quota: not finished, not being deleted."""
    if getattr(getattr(job, "metadata", None), "deletion_timestamp", None):
        return False
    return not status_from_job("", job).finished


def _set_user(manifest: dict[str, Any], user_id: str) -> None:
    """Tell the package fetch which user it acts for (``X-Wizard-User-Id``).

    Set on the parsed manifest as an environment variable, never pasted into its
    text: the id then reaches the shell only as the value of ``$WIZARD_USER_ID``
    inside double quotes, so it cannot become YAML or a command.
    """
    if not user_id.strip() or any(c in user_id for c in "\r\n\x00"):
        raise ValueError("not a user id")
    for container in manifest["spec"]["template"]["spec"].get("initContainers") or []:
        if container.get("name") == "fetch-poc":
            env = [e for e in container.setdefault("env", []) if e.get("name") != "WIZARD_USER_ID"]
            env.append({"name": "WIZARD_USER_ID", "value": user_id})
            container["env"] = env


def _make_case_run(manifest: dict[str, Any], case_id: str) -> None:
    """Point the package fetch at one case's inputs, and label the Job with the case.

    The rest of the Job is the reviewed manifest unchanged: same image, limits
    and run command. The fetch URL gains ``?case=<id>``, which the package
    download answers with that case's inputs as ``sample_input/``.
    """
    if not re.fullmatch(r"[0-9a-f-]{36}", case_id):
        raise ValueError(f"not a case id: {case_id!r}")
    for meta in (manifest["metadata"], manifest["spec"]["template"].setdefault("metadata", {})):
        labels = meta.setdefault("labels", {})
        labels[CASE_LABEL] = case_id
        labels[RUN_KIND_LABEL] = CASE_KIND
    rewritten = 0
    for container in manifest["spec"]["template"]["spec"].get("initContainers") or []:
        command = container.get("command") or []
        for i, part in enumerate(command):
            if isinstance(part, str) and '/poc"' in part:
                command[i] = part.replace('/poc"', f'/poc?case={case_id}"')
                rewritten += 1
    if rewritten != 1:
        raise SandboxNotConfiguredError(
            "the sandbox manifest's package fetch was not found; a case run cannot "
            "be pointed at its inputs"
        )


def _make_preflight(manifest: dict[str, Any]) -> None:
    """Turn a run Job into the preflight: same fetch, same image, same sandbox
    limits, but the container runs the check script instead of ``run_poc.py``."""
    from wizard_api.services.preflight_script import PREFLIGHT_SCRIPT

    manifest["metadata"].setdefault("labels", {})[RUN_KIND_LABEL] = CHECK_KIND
    spec = manifest["spec"]
    spec["activeDeadlineSeconds"] = CHECK_DEADLINE_SECONDS
    template = spec["template"]
    template.setdefault("metadata", {}).setdefault("labels", {})[RUN_KIND_LABEL] = CHECK_KIND
    for container in template["spec"]["containers"]:
        if container.get("name") == RUN_CONTAINER:
            container["command"] = ["python", "-c", PREFLIGHT_SCRIPT]
            container.pop("args", None)
            _drop_model_credentials(container)


#: A model setting a preflight is given as a placeholder: the package's own code
#: runs in it before any gate, and it calls no model, so it gets no key.
_CREDENTIAL_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSW", re.I)
PREFLIGHT_KEY_PLACEHOLDER = "preflight-without-key"


def _drop_model_credentials(container: dict[str, Any]) -> None:
    """Give the run container's credentials a placeholder instead of the Secret.

    Endpoints and model names stay, so the stages' configs build as in a run.
    """
    for entry in container.get("env") or []:
        ref = (entry.get("valueFrom") or {}).get("secretKeyRef")
        if ref is not None and _CREDENTIAL_ENV.search(str(entry.get("name") or "")):
            entry.pop("valueFrom")
            entry["value"] = PREFLIGHT_KEY_PLACEHOLDER


@dataclass(frozen=True)
class RunStatus:
    """Where a run got to. `phase` is what the UI shows."""

    run_id: str
    phase: str  # pending | running | succeeded | failed | timeout | unknown
    exit_code: int | None = None
    message: str | None = None

    @property
    def finished(self) -> bool:
        return self.phase in {"succeeded", "failed", "timeout"}


def status_from_job(run_id: str, job: Any) -> RunStatus:
    """Read a Job's status the way the user needs to hear it.

    A Job that hit `activeDeadlineSeconds` reports failure with a distinct
    reason, and "your run was cut off at ten minutes" is a different thing to
    tell someone than "your PoC failed", so the two are not collapsed.
    """
    status = getattr(job, "status", None)
    if status is None:
        return RunStatus(run_id, "unknown")

    for condition in getattr(status, "conditions", None) or []:
        if getattr(condition, "type", None) == "Failed":
            reason = getattr(condition, "reason", "") or ""
            if reason == "DeadlineExceeded":
                return RunStatus(
                    run_id,
                    "timeout",
                    message="the run passed its ten-minute limit and was stopped",
                )
            return RunStatus(run_id, "failed", message=getattr(condition, "message", None))

    if getattr(status, "succeeded", None):
        return RunStatus(run_id, "succeeded", exit_code=0)
    if getattr(status, "failed", None):
        return RunStatus(run_id, "failed")
    if getattr(status, "active", None):
        return RunStatus(run_id, "running")
    return RunStatus(run_id, "pending")


def _run_container_state(pod: Any) -> str:
    """``started`` (running or already finished), ``never`` (the pod failed
    before the run container could start), or ``waiting``."""
    status = getattr(pod, "status", None)
    for container in getattr(status, "container_statuses", None) or []:
        if getattr(container, "name", None) != RUN_CONTAINER:
            continue
        state = getattr(container, "state", None)
        if getattr(state, "running", None) or getattr(state, "terminated", None):
            return "started"
    if getattr(status, "phase", None) == "Failed":
        return "never"
    return "waiting"


def _lines(chunks) -> Iterator[str]:
    """Whole log lines from a stream of chunks that split wherever they like.

    A chunk ends where the network read ended, not at a newline, and may even
    cut a multi-byte character. Splitting each chunk on its own turned one long
    line into two: the exception line a failed run ends with came out as
    "ValueError" and the rest of it as a separate line, so the reason the PoC
    tab showed was the bare exception name.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pending = ""
    for chunk in chunks:
        text = decoder.decode(chunk) if isinstance(chunk, bytes) else chunk
        pending += text
        *complete, pending = pending.split("\n")
        for line in complete:
            yield line.rstrip("\r")
    pending += decoder.decode(b"", final=True)
    if pending:
        yield pending.rstrip("\r")


class SandboxRunner:
    """Creates sandbox Jobs and follows their output.

    `client` is injectable so the tests can drive the whole lifecycle without a
    cluster; in production it is built from the in-cluster service account, in the
    sandbox gate. The api's own runner asks that gate instead (``GATE_SOCKET_ENV``).
    """

    def __init__(
        self,
        *,
        namespace: str | None = None,
        image: str | None = None,
        batch: Any = None,
        core: Any = None,
        template: Path | None = None,
        version: Any = None,
        gate_socket: str | None = None,
        give_up_at: float | None = None,
    ) -> None:
        # A runner given clients of its own talks to those.
        if gate_socket is None and batch is None and core is None:
            gate_socket = os.getenv(GATE_SOCKET_ENV, "").strip()
        self._gate = _Gate(gate_socket) if gate_socket else None
        # When whoever asked stops waiting (``time.time``): no Job is made after it.
        self._give_up_at = give_up_at
        self.namespace = namespace or sandbox_namespace()
        self.image = image or runner_image()
        self.template = template
        self._batch = batch
        self._core = core
        self._version = version

    # -- wiring ---------------------------------------------------------------

    def _require_config(self) -> None:
        if self.namespace is None:
            raise SandboxNotConfiguredError(
                "no sandbox namespace — set WIZARD_SANDBOX_NAMESPACE, or run in-cluster"
            )
        if not self.image:
            raise SandboxNotConfiguredError(
                "no runner image — set WIZARD_POC_RUNNER_IMAGE to the image built by "
                "deploy.sh poc-runner"
            )

    def _load_clients(self) -> None:
        if self._batch is not None and self._core is not None:
            return
        if not _K8S_AVAILABLE:
            raise SandboxNotConfiguredError(
                "the kubernetes client is not installed (pip install 'wizard-api[sandbox]')"
            )
        try:
            k8s_config.load_incluster_config()
        except Exception:  # noqa: BLE001 - falls back to a developer kubeconfig
            k8s_config.load_kube_config()
        self._batch = self._batch or k8s_client.BatchV1Api()
        self._core = self._core or k8s_client.CoreV1Api()

    def _relay_can_run(self, manifest: dict[str, Any]) -> bool:
        """Whether this cluster keeps the relay running beside a run.

        Yes only once the cluster has said so (``_ask_about_relay``); its answer
        is kept for good. While it has not answered, runs start unmonitored,
        which is the safe side: a relay the cluster does not keep running never
        ends, and the run would wait for it. A cluster that did not answer is
        asked again after ``RELAY_ASK_AGAIN_S``, not by every run.
        """
        global _RELAY_CAN_RUN, _RELAY_ASK_AFTER
        if _RELAY_CAN_RUN is not None:
            return _RELAY_CAN_RUN
        if time.monotonic() < _RELAY_ASK_AFTER:
            return False
        answer = self._ask_about_relay(manifest)
        if answer is None:
            _RELAY_ASK_AFTER = time.monotonic() + RELAY_ASK_AGAIN_S
            return False
        _RELAY_CAN_RUN = answer
        return answer

    def _ask_about_relay(self, manifest: dict[str, Any]) -> bool | None:
        """The cluster's own answer; None when it gave none.

        Two readings. The cluster's version (``RELAY_KUBERNETES``), and what the
        cluster keeps of ``manifest``, a monitored run's Job, when asked to make
        it as a trial that makes nothing (``_relay_is_kept``): the version alone
        does not say whether sidecar containers are switched on.
        """
        try:
            api = self._version or k8s_client.VersionApi()
            info = api.get_code(_request_timeout=RELAY_ASK_TIMEOUT_S)
            found = tuple(
                int(re.sub(r"\D", "", str(part)) or 0) for part in (info.major, info.minor)
            )
        except Exception as exc:  # noqa: BLE001 - monitoring never stops a run
            logger.warning("the cluster's version could not be read: %s", type(exc).__name__)
            return None
        if found < RELAY_KUBERNETES:
            return False
        return self._relay_is_kept(manifest)

    def _relay_is_kept(self, manifest: dict[str, Any]) -> bool | None:
        """Whether the cluster keeps the relay's restart setting; None when it did not say.

        Asked with a dry run: the cluster answers with the Job as it would store
        it and stores nothing. Read from the answer's own JSON, not through the
        client's classes, which would drop a field they do not know.
        """
        try:
            answer = self._batch.create_namespaced_job(
                namespace=self.namespace,
                body=manifest,
                dry_run="All",
                _preload_content=False,
                _request_timeout=RELAY_ASK_TIMEOUT_S,
            )
            stored = json.loads(answer.data)
            inits = stored["spec"]["template"]["spec"].get("initContainers") or []
            relay = next(c for c in inits if c.get("name") == RELAY_CONTAINER)
        except Exception as exc:  # noqa: BLE001 - monitoring never stops a run
            logger.warning(
                "the cluster could not be asked whether it keeps the relay: %s", type(exc).__name__
            )
            return None
        return relay.get("restartPolicy") == "Always"

    # -- lifecycle ------------------------------------------------------------

    def create_run(
        self,
        session_id: str,
        *,
        run_id: str | None = None,
        kind: str | None = None,
        case_id: str | None = None,
        user_id: str | None = None,
        version: str | None = None,
        monitored: bool = False,
        blueprint_version: str | None = None,
    ) -> str:
        """Submit one run and return its id. The Job fetches the package itself.

        ``kind="check"`` submits the preflight instead of a run of the package;
        ``case_id`` runs the package on that case's inputs; ``version`` labels a
        preflight with the package version it checks. ``monitored`` sends the
        run's gaik spans to the toolkit's way in (``render_job_manifest``).

        Raises ``RunLimitError`` when this stack or this user already has
        ``max_active_runs`` / ``max_active_runs_per_user`` runs unfinished.
        """
        if self._gate:
            return self._gate.ask(
                "create_run",
                session_id=session_id,
                run_id=run_id,
                kind=kind,
                case_id=case_id,
                user_id=user_id,
                version=version,
                monitored=monitored,
                blueprint_version=blueprint_version,
                **self._asked_by(),
            )
        self._require_config()
        self._load_clients()
        rid = run_id or new_run_id()
        if kind == CHECK_KIND and not rid.endswith("-chk"):
            rid = f"{rid}-chk"

        def render(monitored: bool) -> dict[str, Any]:
            return render_job_manifest(
                session_id,
                rid,
                self.image,
                self.template,
                kind,
                case_id=case_id,
                user_id=user_id,
                version=version,
                monitored=monitored,
                blueprint_version=blueprint_version,
            )

        manifest = render(monitored)
        inits = manifest["spec"]["template"]["spec"].get("initContainers") or []
        if any(c.get("name") == RELAY_CONTAINER for c in inits) and not self._relay_can_run(
            manifest
        ):
            logger.warning(
                "run %s starts unmonitored: the relay needs Kubernetes %d.%d or later"
                " with sidecar containers on, and this cluster has not said it has them",
                rid,
                *RELAY_KUBERNETES,
            )
            manifest = render(False)
        # Count and create as one step: two requests that both counted before
        # either Job existed would both get one (8 of 8 did in a test).
        with _CREATE_LOCK:
            self._check_capacity(user_id, session_id=session_id, kind=kind)
            if self._give_up_at and time.time() + CREATE_TIMEOUT_S > self._give_up_at:
                # Its cleanup may have run already and found no Job to remove.
                raise SandboxGateDownError("the cluster was too slow to answer; try again")
            # Bounded well under case_service.CLAIM_MAX_AGE: a case's claim may only
            # go stale once the request that took it has given up on its Job.
            self._batch.create_namespaced_job(
                namespace=self.namespace, body=manifest, _request_timeout=CREATE_TIMEOUT_S
            )
        return rid

    @property
    def through_gate(self) -> bool:
        return self._gate is not None

    def _asked_by(self) -> dict[str, Any]:
        """What the gate is told of the api beside the run itself.

        Which image and Secret the api believes a run gets: it decides by them, for
        example whether a user's own code may run, so the gate refuses when its own
        differ. And when the api stops waiting.
        """
        return {
            "expects_image": self.image,
            "expects_secret": runner_secret(),
            "give_up_at": time.time() + GATE_TIMEOUT_S,
        }

    def start_check(self, session_id: str, version: str, *, user_id: str | None = None) -> dict:
        """Reuse this version's preflight, or start one after removing superseded ones.

        Returns ``run_id``, ``phase`` and ``reused``. Under the creation lock, so
        two page loads of the same version get the same Job, and starting a
        preflight first deletes this session's unfinished preflights of any other
        package version or runner image: nothing reads their result any more,
        and each would hold one of the user's run slots for up to
        ``CHECK_DEADLINE_SECONDS``.
        """
        if self._gate:
            return self._gate.ask(
                "start_check",
                session_id=session_id,
                version=version,
                user_id=user_id,
                **self._asked_by(),
            )
        with _CREATE_LOCK:
            existing = self.reusable_check(session_id, version)
            if existing is not None:
                try:
                    return {
                        "run_id": existing,
                        "phase": self.status(existing).phase,
                        "reused": True,
                    }
                except RunNotFoundError:
                    # Reaped between the listing and the read: there is nothing to reuse.
                    pass
            self._delete_superseded_checks(session_id, version)
            run_id = self.create_run(session_id, kind=CHECK_KIND, user_id=user_id, version=version)
        return {"run_id": run_id, "phase": "pending", "reused": False}

    def _current_image_label(self, session_id: str) -> str:
        """``IMAGE_LABEL`` of the Job a preflight would get now, from the rendered manifest."""
        manifest = render_job_manifest(
            session_id, "probe-chk", self.image, self.template, CHECK_KIND
        )
        return manifest["metadata"]["labels"][IMAGE_LABEL]

    def _delete_superseded_checks(self, session_id: str, version: str) -> None:
        image = self._current_image_label(session_id)
        jobs = self._jobs(**{SESSION_LABEL: session_id, RUN_KIND_LABEL: CHECK_KIND})
        for job in jobs:
            labels = _labels(job)
            current = labels.get(VERSION_LABEL) == version and labels.get(IMAGE_LABEL) == image
            if current or not _unfinished(job):
                continue
            name = job.metadata.name
            try:
                self._batch.delete_namespaced_job(
                    name=name, namespace=self.namespace, propagation_policy="Background"
                )
            except Exception as exc:  # noqa: BLE001 - gone already, or the deadline ends it
                if getattr(exc, "status", None) != 404:
                    logger.warning("could not delete a superseded preflight %s: %s", name, exc)

    def active_jobs(self) -> int:
        """How many of this stack's Jobs are unfinished, preflights included."""
        if self._gate:
            return self._gate.ask("active_jobs")
        self._require_config()
        self._load_clients()
        return sum(1 for j in self._jobs() if _unfinished(j))

    def _jobs(self, **labels: str) -> list[Any]:
        selector = ",".join(
            f"{k}={v}"
            for k, v in {APP_LABEL: APP_NAME, INSTANCE_LABEL: instance_name(), **labels}.items()
        )
        return self._batch.list_namespaced_job(
            namespace=self.namespace, label_selector=selector, _request_timeout=CREATE_TIMEOUT_S
        ).items

    def _check_capacity(
        self, user_id: str | None, *, session_id: str | None = None, kind: str | None = None
    ) -> None:
        """Refuse a new Job while too many of this stack's are unfinished.

        Counted from the cluster, so a restart cannot forget a run. A Job from
        before these labels is not counted; it is gone within its ten-minute
        deadline.

        The stack-wide count includes every unfinished Job, preflights too,
        because each holds quota. For the user's own count, a run or case run
        of a session does not count that session's own preflight: the preflight
        checks the package the user is about to run, there is at most one per
        session (``start_check`` deletes superseded ones), and it ends within
        ``CHECK_DEADLINE_SECONDS``. Without this, a preflight and one run elsewhere
        were enough to refuse the user's Run.
        """
        active = [j for j in self._jobs() if _unfinished(j)]
        if len(active) >= max_active_runs():
            raise RunLimitError("the sandbox is busy; try again in a minute")
        if user_id:
            mine = user_label(user_id)

            def counts(job: Any) -> bool:
                labels = _labels(job)
                if labels.get(USER_LABEL) != mine:
                    return False
                own_check = (
                    kind != CHECK_KIND
                    and session_id is not None
                    and labels.get(SESSION_LABEL) == session_id
                    and labels.get(RUN_KIND_LABEL) == CHECK_KIND
                )
                return not own_check

            if sum(1 for j in active if counts(j)) >= max_active_runs_per_user():
                raise RunLimitError(
                    "you already have as many runs going as you may; wait for one to finish"
                )

    def reusable_check(self, session_id: str, version: str) -> str | None:
        """The newest preflight of this package version that has not failed, if any.

        Opening the PoC tab asks for a preflight on every page load; while a
        Job of the same version is going or has passed (finished Jobs stay for
        an hour), that one answers instead of a new Job. Only a Job of the
        runner image a new preflight would use counts: one that passed on the
        image before a rollout says nothing about the image runs now use.
        """
        if not _LABEL_VALUE.match(version):
            return None
        self._require_config()
        self._load_clients()
        jobs = self._jobs(
            **{
                SESSION_LABEL: session_id,
                RUN_KIND_LABEL: CHECK_KIND,
                VERSION_LABEL: version,
                IMAGE_LABEL: self._current_image_label(session_id),
            }
        )
        usable = [
            j
            for j in jobs
            if not getattr(j.metadata, "deletion_timestamp", None)
            and status_from_job("", j).phase not in {"failed", "timeout"}
        ]
        if not usable:
            return None
        newest = max(usable, key=lambda j: str(getattr(j.metadata, "creation_timestamp", "")))
        return newest.metadata.name.removeprefix(JOB_NAME_PREFIX)

    def status(self, run_id: str, *, session_id: str | None = None) -> RunStatus:
        """Where a run got to. With ``session_id``, only if that session started it."""
        if self._gate:
            return RunStatus(**self._gate.ask("status", run_id=run_id, session_id=session_id))
        self._require_config()
        self._load_clients()
        job = self._read_job(run_id)
        if session_id is not None:
            self._require_run_of(job, run_id, session_id)
        return status_from_job(run_id, job)

    def final_status(
        self, run_id: str, *, wait_seconds: float = 30.0, poll_seconds: float = 1.0
    ) -> RunStatus:
        """The status once the Job has settled, for the end of a log stream.

        The log of a finished run ends the moment its container exits; the Job's
        own ``status`` follows a second or two later, once the controller has
        seen the pod finish. Reading it right at the end of the log returned
        ``running`` for a run that had succeeded: the stream's closing frame said
        the run was still going, and ``last_successful_run`` was never recorded,
        so the deployable package never opened from a live run (it did when the
        stream was attached afterwards). Wait, bounded, for a terminal phase.
        """
        deadline = time.monotonic() + wait_seconds
        while True:
            status = self.status(run_id)
            if status.finished or time.monotonic() >= deadline:
                return status
            time.sleep(poll_seconds)

    def check_run_of_session(self, run_id: str, session_id: str) -> None:
        """Raise ``RunNotFoundError`` unless ``session_id`` started this run (B3, #143).

        The Job carries the session in its ``wizard-v2/session-id`` label, set
        from the manifest at creation. Without this check a run id is just a
        string the caller chose: a successful run of one session could be
        recorded as the successful run of another, which is what opens the
        deployable download.
        """
        self.status(run_id, session_id=session_id)

    def run_kind(self, run_id: str) -> str | None:
        """``check`` for a preflight, ``case`` for a case run, None for a run of the package."""
        if self._gate:
            return self._gate.ask("run_kind", run_id=run_id)
        self._require_config()
        self._load_clients()
        metadata = getattr(self._read_job(run_id), "metadata", None)
        return (getattr(metadata, "labels", None) or {}).get(RUN_KIND_LABEL)

    def check_version(self, run_id: str) -> str | None:
        """The package version a preflight looked at, which may no longer be the current one."""
        if self._gate:
            return self._gate.ask("check_version", run_id=run_id)
        self._require_config()
        self._load_clients()
        metadata = getattr(self._read_job(run_id), "metadata", None)
        return (getattr(metadata, "labels", None) or {}).get(VERSION_LABEL)

    def _read_job(self, run_id: str, **options: Any) -> Any:
        try:
            return self._batch.read_namespaced_job_status(
                name=job_name(run_id), namespace=self.namespace, **options
            )
        except Exception as exc:  # noqa: BLE001 - only the 404 is interpreted here
            if getattr(exc, "status", None) == 404:
                raise RunNotFoundError(run_id) from exc
            raise

    @staticmethod
    def _require_run_of(job: Any, run_id: str, session_id: str) -> None:
        metadata = getattr(job, "metadata", None)
        labels = getattr(metadata, "labels", None) or {}
        if labels.get(SESSION_LABEL) != session_id:
            raise RunNotFoundError(run_id)

    def _run_pod(self, run_id: str) -> str | None:
        pods = self._core.list_namespaced_pod(
            namespace=self.namespace, label_selector=f"job-name={job_name(run_id)}"
        )
        items = getattr(pods, "items", None) or []
        return getattr(items[0].metadata, "name", None) if items else None

    def stream_logs(self, run_id: str, *, poll_seconds: float = 1.0) -> Iterator[str]:
        """Yield log lines as the run produces them.

        The acceptance criterion is that output arrives *during* the run, not at
        the end, so this follows the pod's log rather than reading it once the
        Job is done. A pod takes a moment to be scheduled, so the wait for one
        is part of the stream instead of an error.
        """
        if self._gate:
            yield from self._gate.lines("stream_logs", run_id=run_id)
            return
        self._require_config()
        self._load_clients()

        pod = None
        deadline = time.monotonic() + 120
        while pod is None and time.monotonic() < deadline:
            pod = self._run_pod(run_id)
            if pod is None:
                time.sleep(poll_seconds)
        if pod is None:
            raise SandboxNotConfiguredError(f"no pod appeared for run {run_id}")
        self._wait_for_run_container(
            pod, run_id, poll_seconds, time.monotonic() + CONTAINER_START_TIMEOUT_SECONDS
        )

        stream = self._core.read_namespaced_pod_log(
            name=pod,
            namespace=self.namespace,
            container=RUN_CONTAINER,
            follow=True,
            _preload_content=False,
        )
        yield from _lines(stream.stream())

    def _wait_for_run_container(
        self, pod: str, run_id: str, poll_seconds: float, deadline: float
    ) -> None:
        """Hold the stream until the run container exists as a process.

        A pod is listed as soon as it is scheduled, but its log can be read only
        once the init container (the package fetch) has finished and ``poc-run``
        has started; before that the cluster answers 400 ``PodInitializing``.
        The UI opens the stream the moment a run is created, so it always landed
        in that window, got the error, and never reached the status check that
        records a successful run (#143) — the Job completed, the session never
        learned it. The wait belongs to the stream, like the wait for the pod.
        """
        while True:
            state = _run_container_state(self._core.read_namespaced_pod(pod, self.namespace))
            if state == "started":
                return
            if state == "never":
                raise SandboxNotConfiguredError(
                    f"run {run_id} did not start: its package fetch step failed"
                )
            if time.monotonic() >= deadline:
                raise SandboxNotConfiguredError(
                    f"the run container of {run_id} did not start in time"
                )
            time.sleep(poll_seconds)

    def relay_notes(self, run_id: str) -> list[str] | None:
        """What a monitored run's relay said about its deliveries; empty when all went well.

        The relay is the only one who knows that its spans were refused, had no
        token or went nowhere, and its log goes with the pod: an ordinary run's
        Job is removed as soon as the session holds its result. The caller puts
        these lines into the api's own log before that. A run without a relay,
        or without a pod, has none, and no log is asked for. None when the
        cluster could not be read: the lines may still be there to read later.

        Both reads give up after ``RELAY_NOTES_TIMEOUT_S``: they sit on the
        paths that settle a case and delete a run, which must not wait on them.
        """
        if self._gate:
            return self._gate.ask("relay_notes", run_id=run_id)
        self._require_config()
        self._load_clients()
        try:
            pods = self._core.list_namespaced_pod(
                namespace=self.namespace,
                label_selector=f"job-name={job_name(run_id)}",
                _request_timeout=RELAY_NOTES_TIMEOUT_S,
            )
            pod = (getattr(pods, "items", None) or [None])[0]
            inits = getattr(getattr(pod, "spec", None), "init_containers", None) or []
            if not any(getattr(c, "name", None) == RELAY_CONTAINER for c in inits):
                return []
            text = self._core.read_namespaced_pod_log(
                name=pod.metadata.name,
                namespace=self.namespace,
                container=RELAY_CONTAINER,
                tail_lines=40,
                limit_bytes=8192,
                _request_timeout=RELAY_NOTES_TIMEOUT_S,
            )
        except Exception:  # noqa: BLE001 - monitoring never fails a run
            return None
        lines = [line.strip() for line in str(text or "").splitlines()]
        return list(dict.fromkeys(line for line in lines if _RELAY_LINE.match(line)))[:10]

    def log_relay_notes(self, run_id: str) -> None:
        """Put what a run's relay said into the api's log, once for a run. Never raises.

        Called wherever the api reads a finished run or removes its Job: at the
        end of the run's stream, when a case's run is settled, when the run is
        read for the agent, and before the Job is deleted. A Job that none of
        these touch, and that its TTL reaps an hour after it ended, leaves no line.
        """
        with _RELAY_NOTED_LOCK:
            if run_id in _RELAY_NOTED:
                return
        try:
            notes = self.relay_notes(run_id)
        except Exception:  # noqa: BLE001 - monitoring never changes what a run does
            return
        if notes is None:
            # Not read: the next place that reads or removes this run tries again.
            return
        with _RELAY_NOTED_LOCK:
            if run_id in _RELAY_NOTED:
                return
            _RELAY_NOTED[run_id] = None
            while len(_RELAY_NOTED) > _RELAY_NOTED_MAX:
                _RELAY_NOTED.pop(next(iter(_RELAY_NOTED)))
        for note in notes:
            logger.warning("run %s: %s", run_id, note)

    def read_log(self, run_id: str) -> str:
        """The run container's whole log, once the run has finished.

        A case reads its result from it: the run prints its output files between
        the output markers. Read while the Job still exists (it is reaped an hour
        after it ends), which the case UI does as soon as the run settles.
        """
        if self._gate:
            return self._gate.ask("read_log", run_id=run_id)
        self._require_config()
        self._load_clients()
        pod = self._run_pod(run_id)
        if pod is None:
            raise RunNotFoundError(run_id)
        # Unpreloaded: the client's own decoding returns the log as the repr of
        # a string (newlines as "\\n"), and the output files could not be found.
        response = self._core.read_namespaced_pod_log(
            name=pod, namespace=self.namespace, container=RUN_CONTAINER, _preload_content=False
        )
        data = getattr(response, "data", response)
        return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)

    def session_run_ids(self, session_id: str) -> list[str]:
        """The run ids of every Job of a session, running or finished."""
        if self._gate:
            return self._gate.ask("session_run_ids", session_id=session_id)
        self._require_config()
        self._load_clients()
        return [
            str(job.metadata.name).removeprefix(JOB_NAME_PREFIX)
            for job in self._jobs(**{SESSION_LABEL: session_id})
        ]

    def delete_session_runs(self, session_id: str) -> None:
        """Remove every Job of a session, running or finished, with its pods and logs."""
        if self._gate:
            for run_id in self.session_run_ids(session_id):
                self.log_relay_notes(run_id)
            self._gate.ask("delete_session_runs", session_id=session_id)
            return
        self._require_config()
        self._load_clients()
        for job in self._jobs(**{SESSION_LABEL: session_id}):
            # The relay's log goes with the Job's pod: its lines are copied first.
            self.log_relay_notes(str(job.metadata.name).removeprefix(JOB_NAME_PREFIX))
            try:
                self._batch.delete_namespaced_job(
                    name=job.metadata.name,
                    namespace=self.namespace,
                    propagation_policy="Background",
                )
            except Exception as exc:  # noqa: BLE001 - only "already gone" is fine here
                if getattr(exc, "status", None) != 404:
                    raise

    def delete_run(self, run_id: str) -> None:
        """Remove a Job early. Finished Jobs reap themselves via ttlSecondsAfterFinished.

        What the run's relay said is put into the api's log first: the relay's
        own log goes with the pod.
        """
        if self._gate:
            self.log_relay_notes(run_id)
            self._gate.ask("delete_run", run_id=run_id)
            return
        self._require_config()
        self._load_clients()
        self.log_relay_notes(run_id)
        self._batch.delete_namespaced_job(
            name=job_name(run_id), namespace=self.namespace, propagation_policy="Background"
        )
