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
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import time
import urllib.parse
import urllib.request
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
#: Set in a pod that has the proxy: a public address that its network rules have to close.
CLOSED_ENV = "WIZARD_AGENT_CLOSED_ADDRESS"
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
#: How long the pod waits for its network rules before it gives up. Under the limit
#: above, so that its own words are what the log gets.
NETWORK_TIMEOUT_S = 35
_CREDENTIALS = Path("/var/run/secrets/kubernetes.io/serviceaccount")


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


def _direct_hosts(instance: str) -> list[str]:
    """The hosts an agent connects to without the proxy: the api, which OpenCode's
    guard asks, and the installation's own model servers."""
    own = [host.strip() for host in os.getenv(NO_PROXY_ENV, "").split(",") if host.strip()]
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host) for host in own):
        raise AgentPodError(f"{NO_PROXY_ENV} is not a list of whole host names")
    return [f"{instance}-api", *own]


def _addresses(host: str, port: int = 443) -> list[str]:
    found = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    return list(dict.fromkeys(entry[4][0] for entry in found))


def _public_address(direct: list[str]) -> str | None:
    """A public address the agents' rules have to close: the model provider's own, else
    Anthropic's. None where no public name can be looked up, as in a closed network.
    The hosts in ``direct`` are open on purpose."""
    resource = os.getenv("ANTHROPIC_FOUNDRY_RESOURCE", "").strip()
    hosts = [
        urllib.parse.urlsplit(os.getenv("ANTHROPIC_BASE_URL", "").strip()).hostname,
        f"{resource}.services.ai.azure.com" if resource else None,
        "api.anthropic.com",
    ]
    for host in hosts:
        if not host or host in direct:
            continue
        with contextlib.suppress(OSError, UnicodeError):
            for address in _addresses(host):
                if ipaddress.ip_address(address).is_global:
                    return address
    return None


def close_names(job: dict[str, Any]) -> None:
    """Give a pod that has the proxy the few addresses it needs, and no name service.

    Its network rules close the name service too, so the api looks the names up. All
    other names are the proxy's to look up, and it does so only for the listed hosts.
    """
    address = proxy()
    if not address:
        return
    instance = os.getenv("WIZARD_INSTANCE_NAME", "").strip() or "wizard-v2"
    spec = job["spec"]["template"]["spec"]
    direct = _direct_hosts(instance)
    aliases = []
    for host in [urllib.parse.urlsplit(address).hostname or "", *direct]:
        with contextlib.suppress(ValueError):
            ipaddress.ip_address(host)
            continue  # an address already
        try:
            aliases.append({"ip": _addresses(host)[0], "hostnames": [host]})
        except (OSError, UnicodeError) as exc:
            raise AgentPodError(f"the address of {host} was not found") from exc
    spec["hostAliases"] = aliases
    # A name that is not among them fails at once instead of after a wait.
    spec["dnsPolicy"] = "None"
    spec["dnsConfig"] = {"nameservers": ["127.0.0.1"]}
    if public := _public_address(direct):
        container = next(c for c in spec["containers"] if c["name"] == CONTAINER)
        container["env"].append({"name": CLOSED_ENV, "value": public})


def _proxy_env(address: str, instance: str) -> list[dict[str, str]]:
    api, *own = _direct_hosts(instance)
    direct = ",".join([api, "localhost", "127.0.0.1", *own])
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
    if (_CREDENTIALS / "namespace").is_file():
        return (_CREDENTIALS / "namespace").read_text(encoding="utf-8").strip()
    raise AgentPodError("no namespace: the api does not run in a cluster")


class Cluster:
    """The few calls an agent's pod takes, to the cluster's own API.

    Not the kubernetes package: ``wizard-agent-cli`` runs for as long as its agent,
    once for each, and that package alone takes some 150 MB of the api's memory.
    """

    def __init__(self, namespace: str) -> None:
        host = os.getenv("KUBERNETES_SERVICE_HOST", "")
        port = os.getenv("KUBERNETES_SERVICE_PORT", "443")
        if not host or not (_CREDENTIALS / "token").is_file():
            raise AgentPodError("the api has no cluster credentials")
        address = f"[{host}]" if ":" in host else host
        self.base = f"https://{address}:{port}"
        self.namespace = namespace
        context = ssl.create_default_context(cafile=str(_CREDENTIALS / "ca.crt"))
        # Straight there, whatever proxy the api uses for the model provider.
        self._open = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
        ).open

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - https, to the cluster's own API
            self.base + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                # Read each time: the platform replaces it while the api runs.
                "Authorization": f"Bearer {(_CREDENTIALS / 'token').read_text().strip()}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        with self._open(request, timeout=20) as answer:
            return json.loads(answer.read())

    def create_job(self, job: dict[str, Any]) -> None:
        self._call("POST", f"/apis/batch/v1/namespaces/{self.namespace}/jobs", job)

    def delete_job(self, name: str) -> None:
        self._call(
            "DELETE",
            f"/apis/batch/v1/namespaces/{self.namespace}/jobs/{name}",
            {"propagationPolicy": "Background"},
        )

    def job_pod(self, name: str) -> dict[str, Any] | None:
        query = urllib.parse.urlencode({"labelSelector": f"job-name={name}"})
        pods = self._call("GET", f"/api/v1/namespaces/{self.namespace}/pods?{query}")
        return next(iter(pods.get("items") or []), None)

    def own_pod(self) -> dict[str, Any]:
        """The pod this api runs in: its name is the container's host name."""
        name = urllib.parse.quote(socket.gethostname(), safe="")
        return self._call("GET", f"/api/v1/namespaces/{self.namespace}/pods/{name}")


def _why(exc: Exception) -> str:
    """What the cluster's API answered, without its text, which stays out of the chat."""
    code = getattr(exc, "code", None)
    return f"{type(exc).__name__} {code}" if code else type(exc).__name__


def _own_image(spec: dict[str, Any]) -> str | None:
    instance = os.getenv("WIZARD_INSTANCE_NAME", "").strip() or "wizard-v2"
    return next((c["image"] for c in spec["containers"] if c["name"] == f"{instance}-api"), None)


def _waiting_for(pod: dict[str, Any]) -> str:
    """Why a pod does not run yet, in the cluster's own word (``ImagePullBackOff``)."""
    status = pod.get("status") or {}
    for container in status.get("containerStatuses") or []:
        reason = ((container.get("state") or {}).get("waiting") or {}).get("reason")
        if reason:
            return reason
    for condition in status.get("conditions") or []:
        if condition.get("status") == "False" and condition.get("reason"):
            return condition["reason"]
    return status.get("phase") or "no pod yet"


def _last_words(pod: dict[str, Any]) -> str:
    """What the bridge said when it ended before anyone called it, on one line."""
    for container in (pod.get("status") or {}).get("containerStatuses") or []:
        message = ((container.get("state") or {}).get("terminated") or {}).get("message")
        if message:
            return " ".join(message.split())[-200:]
    return "the agent's pod ended before it was used"


async def connect(
    env: dict[str, str], cluster: Any = None
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Start the agent's pod and return a connection to its bridge, token given."""
    token = secrets.token_hex(32)
    run_id = f"{int(time.time())}-{secrets.token_hex(4)}"
    cluster = cluster or Cluster(_namespace())
    folders = env.get(SESSION_DIR_ENV, ""), env.get(STATE_DIR_ENV, "")
    if image() == API_IMAGE:
        try:
            own = (await asyncio.to_thread(cluster.own_pod))["spec"]
        except Exception as exc:  # noqa: BLE001 - see _why
            raise AgentPodError(f"the api's own pod could not be read ({_why(exc)})") from exc
        job = render(run_id, token, *folders, own_image=_own_image(own))
        if own.get("imagePullSecrets"):
            job["spec"]["template"]["spec"]["imagePullSecrets"] = own["imagePullSecrets"]
    else:
        job = render(run_id, token, *folders)
    await asyncio.to_thread(close_names, job)
    name = job["metadata"]["name"]
    try:
        await asyncio.to_thread(cluster.create_job, job)
    except Exception as exc:  # noqa: BLE001 - see _why
        raise AgentPodError(f"the cluster refused the agent's pod ({_why(exc)})") from exc

    deadline = time.monotonic() + START_TIMEOUT_S
    why = "no pod yet"
    try:
        while time.monotonic() < deadline:
            pod = await asyncio.to_thread(cluster.job_pod, name)
            if pod is not None:
                status = pod.get("status") or {}
                phase = status.get("phase")
                if phase in ("Failed", "Succeeded"):
                    raise AgentPodError(_last_words(pod))
                if phase == "Running" and status.get("podIP"):
                    why = "it does not accept connections"
                    with contextlib.suppress(OSError, TimeoutError):
                        reader, writer = await asyncio.wait_for(
                            asyncio.open_connection(status["podIP"], PORT), timeout=3
                        )
                        keep_alive(writer)
                        writer.write(token.encode())
                        await writer.drain()
                        return reader, writer
                else:
                    why = _waiting_for(pod)
            await asyncio.sleep(0.3)
        raise AgentPodError(f"the agent's pod did not start in {START_TIMEOUT_S} s: {why}")
    except BaseException as exc:
        with contextlib.suppress(Exception):
            cluster.delete_job(name)
        if isinstance(exc, OSError):
            raise AgentPodError(f"the agent's pod could not be followed ({_why(exc)})") from exc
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
