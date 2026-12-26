"""Starts a session's agent in a pod of its own (``WIZARD_AGENT_IMAGE``).

``wizard-agent-cli``, which the Agent SDK runs in the api container as the agent's
CLI, comes here instead of the agent container's socket. It creates a Job from
``deploy/openshift/agent-job.yaml``, waits until its pod listens and connects to
it; the frames on the connection are those of ``agent_bridge``. The pod mounts
the session's own folder and its agent's state folder, and no other session's.

One connection is one pod: the bridge in it takes a single caller that knows the
token and ends with it, so an agent the api ends, or loses, takes its pod along.
The pod itself is given only the token's digest.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import secrets
import socket
import time
from pathlib import Path
from typing import Any

import yaml

IMAGE_ENV = "WIZARD_AGENT_IMAGE"
#: The value of it that stands for the image the api itself runs, so that an
#: update of the api updates its agents too.
API_IMAGE = "api"
#: The proxy through which the agents' pods reach the model provider, for example
#: ``http://wizard-v2-egress-proxy:3128`` (egress-proxy.yaml). It decides which hosts.
PROXY_ENV = "WIZARD_AGENT_PROXY"
#: Hosts the agents connect to without the proxy, separated by commas: a model server
#: in the installation's own network. A network policy has to allow them too.
NO_PROXY_ENV = "WIZARD_AGENT_NO_PROXY"
#: What the CLIs and the agent's scripts read a proxy from.
PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
NO_PROXY_NAMES = ("NO_PROXY", "no_proxy")
MANIFEST_ENV = "WIZARD_AGENT_MANIFEST"
#: Set by the api for each agent (``agent_service``): the two folders of the
#: sessions volume its pod mounts.
SESSION_DIR_ENV = "WIZARD_AGENT_SESSION_DIR"
STATE_DIR_ENV = "WIZARD_AGENT_STATE_DIR"
TOKEN_DIGEST_ENV = "WIZARD_AGENT_BRIDGE_TOKEN_SHA256"
PORT = 8200
VOLUME = "session-output"
CONTAINER = "agent"
#: How long the pod may take to run and listen. Under the SDK's own limit for the
#: CLI's first answer (60 s), so the reason reaches the api's log.
START_TIMEOUT_S = 50
_NAMESPACE_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")


class AgentPodError(RuntimeError):
    """The agent's pod could not be started."""


def image() -> str | None:
    """The image of the agents' pods; None when agents do not have pods of their own."""
    return os.getenv(IMAGE_ENV, "").strip() or None


def manifest_path() -> Path:
    explicit = os.getenv(MANIFEST_ENV, "").strip()
    if explicit:
        return Path(explicit)
    installed = Path("/manifests/agent-job.yaml")
    if installed.is_file():
        return installed
    return Path(__file__).resolve().parents[2] / "deploy" / "openshift" / "agent-job.yaml"


def proxy() -> str | None:
    """The agents' proxy, or None. A value that is not a proxy's address is an error:
    ignored, it would leave the agents without the proxy and nobody would know."""
    raw = os.getenv(PROXY_ENV, "").strip()
    if not raw:
        return None
    if not re.fullmatch(r"http://[A-Za-z0-9.-]+:[0-9]{1,5}", raw):
        raise AgentPodError(f"{PROXY_ENV} is not http://<host>:<port>")
    return raw


def _proxy_env(address: str, instance: str) -> list[dict[str, str]]:
    # The api is asked directly, by OpenCode's guard.
    own = [host.strip() for host in os.getenv(NO_PROXY_ENV, "").split(",") if host.strip()]
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host) for host in own):
        raise AgentPodError(f"{NO_PROXY_ENV} is not a list of whole host names")
    direct = ",".join([f"{instance}-api", "localhost", "127.0.0.1", *own])
    return [
        {"name": PROXY_ENV, "value": address},
        *({"name": name, "value": address} for name in PROXY_NAMES),
        *({"name": name, "value": direct} for name in NO_PROXY_NAMES),
    ]


def _sub_path(folder: str, root: Path) -> str:
    """``folder`` as a path inside the volume; refused unless it is strictly inside."""
    path = Path(folder)
    if not folder or not path.is_absolute() or ".." in path.parts:
        raise AgentPodError("the agent's folder is not an absolute path")
    try:
        inside = path.resolve().relative_to(root.resolve())
    except ValueError:
        raise AgentPodError("the agent's folder is outside the sessions volume") from None
    # The volume itself, or a folder that holds other sessions' folders, is never
    # an agent's: a session's is <user>/<session>, a state folder <kind>/.../<session>.
    if len(inside.parts) < 2:
        raise AgentPodError("the agent's folder is not one session's")
    return inside.as_posix()


def render(
    run_id: str, token: str, session_dir: str, state_dir: str, own_image: str | None = None
) -> dict[str, Any]:
    """The Job for one agent. ``own_image`` is the api's own, for ``API_IMAGE``."""
    pod_image = own_image if image() == API_IMAGE else image()
    if not pod_image or "PLACEHOLDER" in pod_image:
        raise AgentPodError(f"{IMAGE_ENV} does not name an image")
    if not re.fullmatch(r"[a-z0-9-]{1,30}", run_id):
        raise AgentPodError("not a run id")
    instance = os.getenv("WIZARD_INSTANCE_NAME", "").strip() or "wizard-v2"
    text = manifest_path().read_text(encoding="utf-8")
    for placeholder, value in (
        ("RUN_ID_PLACEHOLDER", run_id),
        ("IMAGE_PLACEHOLDER", pod_image),
        ("NAME_PLACEHOLDER", instance),
    ):
        text = text.replace(placeholder, value)
    job = yaml.safe_load(text)
    spec = job["spec"]["template"]["spec"]
    container = next(c for c in spec["containers"] if c["name"] == CONTAINER)

    root = Path(os.getenv("WIZARD_SESSION_OUTPUT_ROOT", "").strip() or "/data/sessions")
    container.setdefault("volumeMounts", []).extend(
        {"name": VOLUME, "mountPath": folder, "subPath": _sub_path(folder, root)}
        for folder in (session_dir, state_dir)
    )
    container.setdefault("env", []).append(
        {"name": TOKEN_DIGEST_ENV, "value": hashlib.sha256(token.encode()).hexdigest()}
    )
    if address := proxy():
        container["env"].extend(_proxy_env(address, instance))
    # Both sides write the session's files: the pod runs as the user the api runs as.
    # The api itself never runs as root (its manifest), and neither may the agent.
    if os.getuid() != 0:
        spec["securityContext"]["runAsUser"] = os.getuid()
        spec["securityContext"]["runAsGroup"] = os.getgid()
    return job


def _namespace() -> str:
    explicit = os.getenv("WIZARD_SANDBOX_NAMESPACE", "").strip()
    if explicit:
        return explicit
    if _NAMESPACE_FILE.is_file():
        return _NAMESPACE_FILE.read_text(encoding="utf-8").strip()
    raise AgentPodError("no namespace: the api does not run in a cluster")


def _clients() -> tuple[Any, Any]:
    try:
        from kubernetes import client, config
    except ImportError as exc:
        raise AgentPodError("the kubernetes client is not installed") from exc
    try:
        config.load_incluster_config()
    except config.ConfigException as exc:
        raise AgentPodError("the api has no cluster credentials") from exc
    return client.BatchV1Api(), client.CoreV1Api()


def _own_pod(core: Any, namespace: str) -> Any:
    """The pod this api runs in: its name is the container's host name."""
    try:
        return core.read_namespaced_pod(
            name=socket.gethostname(), namespace=namespace, _request_timeout=10
        ).spec
    except Exception as exc:  # noqa: BLE001 - the cluster's answer stays out of the chat
        raise AgentPodError(f"the api's own pod could not be read ({type(exc).__name__})") from exc


def _own_image(spec: Any) -> str | None:
    instance = os.getenv("WIZARD_INSTANCE_NAME", "").strip() or "wizard-v2"
    return next((c.image for c in spec.containers if c.name == f"{instance}-api"), None)


def _waiting_for(pod: Any) -> str:
    """Why a pod does not run yet, in the cluster's own word (``ImagePullBackOff``)."""
    status = getattr(pod, "status", None)
    for container in getattr(status, "container_statuses", None) or []:
        waiting = getattr(getattr(container, "state", None), "waiting", None)
        if getattr(waiting, "reason", None):
            return waiting.reason
    for condition in getattr(status, "conditions", None) or []:
        if getattr(condition, "status", None) == "False" and getattr(condition, "reason", None):
            return condition.reason
    return getattr(status, "phase", None) or "no pod yet"


async def connect(
    env: dict[str, str], clients: tuple[Any, Any] | None = None
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Start the agent's pod and return a connection to its bridge, token given."""
    token = secrets.token_hex(32)
    run_id = f"{int(time.time())}-{secrets.token_hex(4)}"
    namespace = _namespace()
    batch, core = clients or await asyncio.to_thread(_clients)
    folders = env.get(SESSION_DIR_ENV, ""), env.get(STATE_DIR_ENV, "")
    if image() == API_IMAGE:
        own = await asyncio.to_thread(_own_pod, core, namespace)
        job = render(run_id, token, *folders, own_image=_own_image(own))
        if own.image_pull_secrets:
            job["spec"]["template"]["spec"]["imagePullSecrets"] = [
                {"name": s.name} for s in own.image_pull_secrets
            ]
    else:
        job = render(run_id, token, *folders)
    name = job["metadata"]["name"]
    try:
        await asyncio.to_thread(
            batch.create_namespaced_job, namespace=namespace, body=job, _request_timeout=20
        )
    except Exception as exc:  # noqa: BLE001 - the cluster's answer stays out of the chat
        raise AgentPodError(f"the cluster refused the agent's pod ({type(exc).__name__})") from exc

    deadline = time.monotonic() + START_TIMEOUT_S
    why = "no pod yet"
    try:
        while time.monotonic() < deadline:
            pods = await asyncio.to_thread(
                core.list_namespaced_pod,
                namespace=namespace,
                label_selector=f"job-name={name}",
                _request_timeout=10,
            )
            pod = pods.items[0] if pods.items else None
            if pod is not None:
                phase = getattr(pod.status, "phase", None)
                if phase in ("Failed", "Succeeded"):
                    raise AgentPodError("the agent's pod ended before it was used")
                if phase == "Running" and pod.status.pod_ip:
                    why = "it does not accept connections"
                    with contextlib.suppress(OSError, TimeoutError):
                        reader, writer = await asyncio.wait_for(
                            asyncio.open_connection(pod.status.pod_ip, PORT), timeout=3
                        )
                        keep_alive(writer)
                        writer.write(token.encode())
                        await writer.drain()
                        return reader, writer
                else:
                    why = _waiting_for(pod)
            await asyncio.sleep(0.3)
        raise AgentPodError(f"the agent's pod did not start in {START_TIMEOUT_S} s: {why}")
    except BaseException:
        with contextlib.suppress(Exception):
            batch.delete_namespaced_job(
                name=name,
                namespace=namespace,
                propagation_policy="Background",
                _request_timeout=10,
            )
        raise


def keep_alive(writer: asyncio.StreamWriter) -> None:
    """Notice within minutes that the other side is gone without a word (a lost node)."""
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for option, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 15), ("TCP_KEEPCNT", 4)):
        if hasattr(socket, option):
            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)
