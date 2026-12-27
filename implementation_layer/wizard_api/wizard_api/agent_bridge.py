"""Runs the wizard's agent CLI in its own container, next to the api.

The Claude Agent SDK starts the CLI as a subprocess and talks to it over stdin
and stdout; the tool hook, the wizard's own tools and the control protocol all
travel on those pipes. When ``WIZARD_AGENT_BRIDGE_SOCKET`` is set, the SDK is
given ``wizard-agent-cli`` as its CLI instead. That small client passes its
arguments, working directory and a short list of variables over a Unix socket
to ``wizard-agent-bridge`` in the agent container, which starts the real CLI
there and relays its pipes back. The agent and every command it runs then live
in a container that has the model settings and the sessions volume, and not the
api's database address, service token or cluster credentials.

    wizard-agent-bridge [--socket PATH]      # the agent container's command
    wizard-agent-cli <CLI arguments>         # what the SDK runs in the api container

The request names which CLI to start (``cli``): Claude Code, or OpenCode for an
agent on a user's own key of another provider (``services/opencode_agent.py``).
The client reads it from ``WIZARD_AGENT_CLI_KIND``.

Frames on the socket after the request: one byte for the kind, four bytes of
length, the payload. From the client: ``i`` stdin bytes, ``e`` end of stdin,
``s`` a signal name. From the bridge: ``o`` stdout, ``r`` stderr, ``x`` the exit
code, ``f`` why the CLI could not be started.

With ``WIZARD_AGENT_IMAGE`` each agent has a pod of its own instead
(``agent_pod``): the client starts the pod and connects over TCP, and gives a
token before the request. The bridge then runs with ``--listen PORT``, serves
that one connection and ends with it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import shutil
import signal
import struct
import sys
import time
from pathlib import Path

from wizard_api import agent_pod

SOCKET_ENV = "WIZARD_AGENT_BRIDGE_SOCKET"
CLI_ENV = "WIZARD_AGENT_CLI"
OPENCODE_CLI_ENV = "WIZARD_OPENCODE_CLI"
KIND_ENV = "WIZARD_AGENT_CLI_KIND"
ROOTS_ENV = "WIZARD_AGENT_ROOTS"
DEFAULT_SOCKET = "/run/wizard-agent/agent.sock"

CLAUDE = "claude"
OPENCODE = "opencode"
KINDS = frozenset({CLAUDE, OPENCODE})

#: Variables the api may hand to the CLI. Everything else the CLI sees comes from
#: the agent container's own environment.
PASSED_PREFIXES = ("CLAUDE_", "ANTHROPIC_")
PASSED_NAMES = frozenset(
    {"API_TIMEOUT_MS", "DISABLE_TELEMETRY", "MAX_THINKING_TOKENS", "TRACEPARENT", "TRACESTATE"}
)

#: Settings that would send a provider's requests, and the user's key with them,
#: elsewhere than the provider's own API. The api empties them for OpenCode.
OPENCODE_BLANKED = (
    "ANTHROPIC_BASE_URL",
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "OPENAI_ORGANIZATION",
    "OPENAI_PROJECT",
    "AZURE_BASE_URL",
    "AZURE_RESOURCE_NAME",
    "GOOGLE_GENERATIVE_AI_BASE_URL",
    "GOOGLE_VERTEX_BASE_URL",
    "OPENROUTER_BASE_URL",
    "MISTRAL_BASE_URL",
    "GROQ_BASE_URL",
    "XAI_BASE_URL",
    "DEEPSEEK_BASE_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "NODE_EXTRA_CA_CERTS",
)
#: What OpenCode is given besides those: its settings and folders, the guard's
#: address and token, and the api's tracing settings (emptied).
OPENCODE_PREFIXES = ("OPENCODE_", "XDG_", "OTEL_")
OPENCODE_NAMES = frozenset(
    {
        "HOME",
        "WIZARD_AGENT_GUARD_URL",
        "WIZARD_AGENT_TOOLS_URL",
        "WIZARD_AGENT_TOKEN",
        *OPENCODE_BLANKED,
    }
)

_HEADER = struct.Struct("!cI")
_MAX_REQUEST = 1 << 20
#: The token an agent's own pod is called with: this many characters, sent first.
_TOKEN_LENGTH = 64
#: How long a caller may take to give it, and how long a pod waits for its caller.
_TOKEN_TIMEOUT_S = 10
_CALLER_TIMEOUT_S = 120
_PUBLIC_PORT = 443
_SIGNALS = {"TERM": signal.SIGTERM, "INT": signal.SIGINT, "KILL": signal.SIGKILL}


def without_emptied(env: dict[str, str]) -> dict[str, str]:
    """OpenCode's environment with every emptied name removed.

    The api empties a name to override the agent container's value, but OpenCode's
    providers read an empty base URL or key as one ("" is a URL to them), so for
    OpenCode an empty name is no name at all.
    """
    return {key: value for key, value in env.items() if value != ""}


def passed_env(env: dict[str, str], kind: str = CLAUDE) -> dict[str, str]:
    """The part of the api's environment the bridge lets through to the CLI.

    OpenCode's own names pass only to OpenCode: Claude Code is not given a home
    folder or another agent's settings.
    """
    opencode = kind == OPENCODE
    return {
        key: value
        for key, value in env.items()
        if key.startswith(PASSED_PREFIXES)
        or key in PASSED_NAMES
        or (opencode and (key.startswith(OPENCODE_PREFIXES) or key in OPENCODE_NAMES))
    }


def cli_path(kind: str = CLAUDE) -> str:
    """The real agent CLI in this container: the one the SDK bundles, unless set;
    for OpenCode its binary (``WIZARD_OPENCODE_CLI``, else ``opencode`` on PATH)."""
    if kind == OPENCODE:
        return os.getenv(OPENCODE_CLI_ENV, "").strip() or shutil.which("opencode") or "opencode"
    explicit = os.getenv(CLI_ENV, "").strip()
    if explicit:
        return explicit
    try:
        import claude_agent_sdk

        bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
        if bundled.is_file():
            return str(bundled)
    except ImportError:
        pass
    return shutil.which("claude") or "claude"


def allowed_roots() -> list[Path]:
    """Folders the CLI may be started in: the wizard and the sessions volume."""
    raw = os.getenv(ROOTS_ENV, "").strip()
    if raw:
        parts = raw.split(os.pathsep)
    else:
        parts = [
            os.getenv("WIZARD_DIR", "").strip() or "/solution_wizard",
            os.getenv("WIZARD_SESSION_OUTPUT_ROOT", ""),
        ]
    return [Path(p).resolve() for p in parts if p.strip()]


def _inside(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


async def _send(writer: asyncio.StreamWriter, kind: bytes, payload: bytes = b"") -> None:
    writer.write(_HEADER.pack(kind, len(payload)) + payload)
    await writer.drain()


async def _receive(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    kind, size = _HEADER.unpack(await reader.readexactly(_HEADER.size))
    return kind, await reader.readexactly(size) if size else b""


# --------------------------------------------------------------------------- bridge


def _check_request(request: object) -> tuple[str, list[str], str, dict[str, str]]:
    if not isinstance(request, dict):
        raise ValueError("the request is not an object")
    kind = request.get("cli", CLAUDE)
    if kind not in KINDS:
        raise ValueError("cli must be claude or opencode")
    argv = request.get("argv")
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise ValueError("argv must be a list of strings")
    cwd = request.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        raise ValueError("cwd is missing")
    folder = Path(cwd).resolve()
    if not _inside(folder, allowed_roots()):
        raise ValueError("the working folder is outside the wizard and the sessions volume")
    env = request.get("env") or {}
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise ValueError("env must map strings to strings")
    cli_env = {**os.environ, **passed_env(env, kind), "PWD": str(folder)}
    if os.getenv(agent_pod.PROXY_ENV):
        # The pod's own way out goes before a proxy the api itself uses.
        ways_out = (*agent_pod.PROXY_NAMES, *agent_pod.NO_PROXY_NAMES)
        cli_env.update({name: os.environ[name] for name in ways_out if name in os.environ})
        cli_env.pop("ALL_PROXY", None)
        cli_env.pop("all_proxy", None)
    return kind, argv, str(folder), without_emptied(cli_env) if kind == OPENCODE else cli_env


async def _relay_out(stream: asyncio.StreamReader, kind: bytes, writer, lock) -> None:
    while chunk := await stream.read(65536):
        async with lock:
            await _send(writer, kind, chunk)


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    lock = asyncio.Lock()
    process = None
    try:
        size = struct.unpack("!I", await reader.readexactly(4))[0]
        if size > _MAX_REQUEST:
            raise ValueError("the request is too large")
        kind, argv, cwd, env = _check_request(json.loads(await reader.readexactly(size)))
        process = await asyncio.create_subprocess_exec(
            cli_path(kind),
            *argv,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except (ValueError, OSError, asyncio.IncompleteReadError, json.JSONDecodeError) as exc:
        await _send(writer, b"f", str(exc).encode())
        writer.close()
        return

    async def relay_in() -> None:
        try:
            while True:
                kind, payload = await _receive(reader)
                if kind == b"i" and process.stdin:
                    process.stdin.write(payload)
                    await process.stdin.drain()
                elif kind == b"e" and process.stdin:
                    process.stdin.close()
                elif kind == b"s" and payload.decode() in _SIGNALS:
                    process.send_signal(_SIGNALS[payload.decode()])
        except (asyncio.IncompleteReadError, ConnectionError, BrokenPipeError):
            # The client is gone (the api ended the agent, or died): so is the CLI.
            if process.returncode is None:
                process.kill()

    inbound = asyncio.create_task(relay_in())
    await asyncio.gather(
        _relay_out(process.stdout, b"o", writer, lock),
        _relay_out(process.stderr, b"r", writer, lock),
        return_exceptions=True,
    )
    code = await process.wait()
    inbound.cancel()
    try:
        async with lock:
            await _send(writer, b"x", str(code).encode())
        writer.close()
    except ConnectionError:
        pass


async def serve(socket_path: str) -> None:
    path = Path(socket_path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    # Owner only, from the moment it exists: the containers of one pod run as the
    # same user, so the api's client can connect and nobody else can.
    previous = os.umask(0o177)
    try:
        server = await asyncio.start_unix_server(_handle, path=str(path))
    finally:
        os.umask(previous)
    async with server:
        await server.serve_forever()


async def network_closed(timeout_s: float = agent_pod.NETWORK_TIMEOUT_S) -> bool:
    """Wait until the pod's network rules are in force; False when they never are.

    As a test run does (``check-network`` in sandbox-job.yaml): the cluster's own API
    is open to a pod without rules and closed by networkpolicy-agent.yaml. Rules can
    take a moment to reach a new pod, and nobody would notice that they are missing.
    With the proxy in use a public address has to be closed too: rules add up, so one
    more policy could let the agent past the proxy.
    """
    host = os.getenv("KUBERNETES_SERVICE_HOST", "")
    if not host:
        return False  # not in a cluster, so no rules to wait for either
    targets = [(host, int(os.getenv("KUBERNETES_SERVICE_PORT", "443")))]
    if public := os.getenv(agent_pod.CLOSED_ENV, "").strip():
        targets.append((public, _PUBLIC_PORT))
    deadline = time.monotonic() + timeout_s
    closed = 0
    while closed < 2:
        reached = await asyncio.gather(*(_reaches(*target) for target in targets))
        closed = 0 if any(reached) else closed + 1
        if not closed and time.monotonic() > deadline:
            if not reached[0]:
                print(
                    "a public address is open past the proxy (networkpolicy-agent-public.yaml?):",
                    file=sys.stderr,
                )
            return False
        await asyncio.sleep(0.2)
    return True


async def _reaches(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 1)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


async def serve_one(port: int, host: str = "0.0.0.0") -> bool:  # noqa: S104 - the pod's own address
    """Serve the one caller that knows the token, then return; False when none came.

    A connection without the token is closed and counts for nothing, so it can
    neither use the agent nor take the place of the api's.
    """
    digest = os.environ.pop(agent_pod.TOKEN_DIGEST_ENV, "")
    if not digest:
        raise SystemExit(f"{agent_pod.TOKEN_DIGEST_ENV} is not set")
    taken = asyncio.Event()
    ended = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            token = await asyncio.wait_for(reader.readexactly(_TOKEN_LENGTH), _TOKEN_TIMEOUT_S)
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError):
            token = b""
        known = hmac.compare_digest(hashlib.sha256(token).hexdigest(), digest)
        if not known or taken.is_set():
            writer.close()
            return
        taken.set()
        agent_pod.keep_alive(writer)
        try:
            await _handle(reader, writer)
        finally:
            ended.set()

    server = await asyncio.start_server(handle, host, port)
    try:
        await asyncio.wait_for(taken.wait(), _CALLER_TIMEOUT_S)
    except TimeoutError:
        return False
    finally:
        server.close()
    await ended.wait()
    return True


def server_main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    socket_path = os.getenv(SOCKET_ENV, DEFAULT_SOCKET)
    if args[:1] == ["--listen"] and len(args) > 1:
        # Before anyone can connect, so before the agent and its commands run.
        if not asyncio.run(network_closed()):
            sys.exit("the agent's network rules are not in force: the agent was not started")
        if not asyncio.run(serve_one(int(args[1]))):
            sys.exit("agent bridge: nobody connected")
        return
    if args[:1] == ["--socket"] and len(args) > 1:
        socket_path = args[1]
    asyncio.run(serve(socket_path))


# --------------------------------------------------------------------------- client


async def _client(argv: list[str]) -> int:
    if agent_pod.image():
        reader, writer = await agent_pod.connect(dict(os.environ))
    else:
        socket_path = os.getenv(SOCKET_ENV, DEFAULT_SOCKET)
        reader, writer = await asyncio.open_unix_connection(socket_path)
    kind = os.getenv(KIND_ENV, "").strip() or CLAUDE
    request = json.dumps(
        {"cli": kind, "argv": argv, "cwd": os.getcwd(), "env": passed_env(dict(os.environ), kind)}
    ).encode()
    writer.write(struct.pack("!I", len(request)) + request)
    await writer.drain()

    loop = asyncio.get_running_loop()
    lock = asyncio.Lock()

    def forward(name: str) -> None:
        async def send() -> None:
            async with lock:
                await _send(writer, b"s", name.encode())

        loop.create_task(send())

    for name in ("TERM", "INT"):
        loop.add_signal_handler(_SIGNALS[name], forward, name)

    stdin = asyncio.StreamReader()
    try:
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(stdin), sys.stdin)
    except (ValueError, OSError):
        stdin.feed_eof()  # not a pipe (a version check, say): nothing to relay

    async def relay_stdin() -> None:
        while chunk := await stdin.read(65536):
            async with lock:
                await _send(writer, b"i", chunk)
        async with lock:
            await _send(writer, b"e")

    inbound = asyncio.create_task(relay_stdin())
    out, err = sys.stdout.buffer, sys.stderr.buffer
    try:
        while True:
            kind, payload = await _receive(reader)
            if kind == b"o":
                out.write(payload)
                out.flush()
            elif kind == b"r":
                err.write(payload)
                err.flush()
            elif kind == b"x":
                return int(payload or b"1")
            elif kind == b"f":
                err.write(b"agent bridge: " + payload + b"\n")
                err.flush()
                return 127
    except asyncio.IncompleteReadError:
        err.write(b"agent bridge: the connection to the agent container closed\n")
        return 1
    finally:
        inbound.cancel()
        writer.close()


def client_main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if agent_pod.image() and args in (["-v"], ["--version"]):
        # The SDK asks before each agent. The pod runs this image, so the CLI here
        # has the answer, and no pod is started for it.
        os.execv(cli_path(), ["claude", *args])
    try:
        code = asyncio.run(_client(args))
    except agent_pod.AgentPodError as exc:
        sys.stderr.write(f"agent bridge: {exc}\n")
        sys.stderr.flush()
        # The SDK stops reading once this process has ended: let the reason through.
        time.sleep(0.5)
        code = 127
    except (FileNotFoundError, ConnectionRefusedError) as exc:
        sys.stderr.write(f"agent bridge: the agent container is not reachable ({exc})\n")
        code = 127
    sys.exit(code)


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        server_main(sys.argv[2:])
    else:
        client_main()
