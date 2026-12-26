"""An agent in a pod of its own: what the pod mounts, who may use it, when it ends."""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from wizard_api import agent_bridge, agent_pod, config
from wizard_api.services import agent_service, opencode_agent

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "openshift"
TOKEN = "a" * 64


@pytest.fixture
def pods(monkeypatch, tmp_path):
    monkeypatch.setenv(agent_pod.IMAGE_ENV, "registry.example/wizard-v2-api@sha256:1")
    monkeypatch.setenv(agent_pod.MANIFEST_ENV, str(DEPLOY / "agent-job.yaml"))
    monkeypatch.setenv("WIZARD_SESSION_OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setenv("WIZARD_INSTANCE_NAME", "wizard-v2-x")
    monkeypatch.setenv("WIZARD_SANDBOX_NAMESPACE", "wizard")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return tmp_path


def _render(root, session="ada/s1", state=".claude-agent/sessions/s1"):
    return agent_pod.render("r1", TOKEN, str(root / session), str(root / state))


def _container(job):
    (container,) = job["spec"]["template"]["spec"]["containers"]
    return container


def test_the_pod_mounts_the_sessions_own_two_folders_and_nothing_else(pods):
    job = _render(pods)
    assert _container(job)["volumeMounts"] == [
        {"name": "tmp", "mountPath": "/tmp"},
        {"name": "session-output", "mountPath": str(pods / "ada/s1"), "subPath": "ada/s1"},
        {
            "name": "session-output",
            "mountPath": str(pods / ".claude-agent/sessions/s1"),
            "subPath": ".claude-agent/sessions/s1",
        },
    ]
    assert _container(job)["securityContext"]["readOnlyRootFilesystem"] is True
    # Beside the scratch folder, the sessions' volume is the only one.
    scratch, sessions = job["spec"]["template"]["spec"]["volumes"]
    assert "emptyDir" in scratch and "persistentVolumeClaim" in sessions


@pytest.mark.parametrize("folder", ["", "relative/s1", "/", "/etc/x", "{root}", "{root}/ada"])
def test_a_folder_that_is_not_one_sessions_is_refused(pods, folder):
    good = str(pods / "ada/s1")
    bad = folder.format(root=pods)
    for pair in ((bad, good), (good, bad)):
        with pytest.raises(agent_pod.AgentPodError):
            agent_pod.render("r1", TOKEN, *pair)


def test_a_folder_that_climbs_or_links_out_is_refused(pods):
    (pods / "ada").mkdir()
    (pods / "ada" / "link").symlink_to("/etc")
    for bad in (f"{pods}/ada/../../x/y", f"{pods}/ada/link"):
        with pytest.raises(agent_pod.AgentPodError):
            agent_pod.render("r1", TOKEN, bad, str(pods / "a/b"))


def test_the_pod_has_the_model_settings_and_none_of_the_apis_secrets(pods):
    job = _render(pods)
    spec = job["spec"]["template"]["spec"]
    container = _container(job)
    names = {e["name"] for e in container["env"]}
    api = yaml.safe_load((DEPLOY / "deployment-api.yaml").read_text())
    (agent,) = [c for c in api["spec"]["template"]["spec"]["containers"] if c["name"] == "agent"]
    # The same as the agent container gets, and the digest of its token.
    assert names == {e["name"] for e in agent["env"]} | {agent_pod.TOKEN_DIGEST_ENV}
    assert TOKEN not in json.dumps(job)
    assert spec["automountServiceAccountToken"] is False
    assert spec["securityContext"]["runAsNonRoot"] is True
    assert spec["securityContext"]["runAsUser"] == os.getuid()
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["resources"]["limits"]["memory"]


def test_the_network_policy_selects_the_pod_and_admits_only_the_api():
    text = (DEPLOY / "networkpolicy-agent.yaml").read_text()
    policy = yaml.safe_load(text.replace("NAME_PLACEHOLDER", "wizard-v2-x"))["spec"]
    job = yaml.safe_load(
        (DEPLOY / "agent-job.yaml").read_text().replace("NAME_PLACEHOLDER", "wizard-v2-x")
    )
    labels = job["spec"]["template"]["metadata"]["labels"]
    assert policy["podSelector"]["matchLabels"].items() <= labels.items()
    assert policy["policyTypes"] == ["Ingress", "Egress"]
    api = {"podSelector": {"matchLabels": {"app": "wizard-v2-x-api"}}}
    assert policy["ingress"] == [
        {"from": [api], "ports": [{"protocol": "TCP", "port": agent_pod.PORT}]}
    ]
    ports = [{p["port"] for p in rule["ports"]} for rule in policy["egress"]]
    assert ports == [{53, 5353}, {8100}, {3128}]
    app = (DEPLOY / "networkpolicy-app.yaml").read_text().replace("NAME_PLACEHOLDER", "wizard-v2-x")
    (api_policy,) = [
        i for i in yaml.safe_load(app)["items"] if i["metadata"]["name"] == "wizard-v2-x-api"
    ]
    peers = [{"podSelector": {"matchLabels": policy["podSelector"]["matchLabels"]}}]
    assert peers[0] in api_policy["spec"]["ingress"][0]["from"]
    assert {"to": peers, "ports": [{"protocol": "TCP", "port": agent_pod.PORT}]} in api_policy[
        "spec"
    ]["egress"]


# -- the bridge in the pod ---------------------------------------------------------


def _free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def listening(monkeypatch):
    import hashlib

    root = Path(tempfile.mkdtemp(prefix="wap"))
    cli = root / "cli"
    cli.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        f"print('{agent_pod.TOKEN_DIGEST_ENV}' in os.environ, flush=True)\n"
        "for line in sys.stdin:\n    print(line.strip().upper(), flush=True)\n"
    )
    cli.chmod(0o755)
    monkeypatch.setenv(agent_bridge.CLI_ENV, str(cli))
    monkeypatch.setenv(agent_bridge.ROOTS_ENV, str(root))
    monkeypatch.setenv(agent_pod.TOKEN_DIGEST_ENV, hashlib.sha256(TOKEN.encode()).hexdigest())
    return root, _free_port()


async def _call(port, token):
    for _ in range(100):
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            break
        except OSError:
            await asyncio.sleep(0.02)
    writer.write(token.encode())
    await writer.drain()
    return reader, writer


async def _request(writer, root):
    import struct

    body = json.dumps({"cli": "claude", "argv": [], "cwd": str(root), "env": {}}).encode()
    writer.write(struct.pack("!I", len(body)) + body)
    await writer.drain()


def test_the_pod_serves_only_the_caller_with_the_token_and_ends_with_it(listening):
    root, port = listening

    async def scenario():
        server = asyncio.create_task(agent_bridge.serve_one(port, "127.0.0.1"))
        # A wrong token is closed without a word, and does not use up the pod.
        reader, _ = await _call(port, "b" * 64)
        assert await asyncio.wait_for(reader.read(), 5) == b""
        reader, writer = await _call(port, TOKEN)
        await _request(writer, root)
        # The CLI does not see the digest.
        assert await agent_bridge._receive(reader) == (b"o", b"False\n")
        await agent_bridge._send(writer, b"i", b"hello\n")
        assert await agent_bridge._receive(reader) == (b"o", b"HELLO\n")
        # A second caller gets nothing, with the token or without.
        with pytest.raises(OSError):
            late, _ = await asyncio.open_connection("127.0.0.1", port)
            if await late.read() == b"":
                raise ConnectionRefusedError
        # The api is gone: so are the CLI and the pod.
        writer.close()
        assert await asyncio.wait_for(server, 5) is True

    asyncio.run(scenario())


def test_a_pod_nobody_uses_ends(listening, monkeypatch):
    _, port = listening
    monkeypatch.setattr(agent_bridge, "_CALLER_TIMEOUT_S", 0.1)
    assert asyncio.run(agent_bridge.serve_one(port, "127.0.0.1")) is False


# -- the api's side ----------------------------------------------------------------


class _Cluster:
    def __init__(self, phase="Pending", ip=None, reason=None):
        self.created, self.deleted = [], []
        state = SimpleNamespace(waiting=SimpleNamespace(reason=reason))
        self.pod = SimpleNamespace(
            status=SimpleNamespace(
                phase=phase, pod_ip=ip, container_statuses=[SimpleNamespace(state=state)]
            )
        )

    def create_namespaced_job(self, *, namespace, body, **_):
        self.created.append((namespace, body))

    def list_namespaced_pod(self, *, namespace, label_selector, **_):
        return SimpleNamespace(items=[self.pod])

    def delete_namespaced_job(self, *, name, **_):
        self.deleted.append(name)


def _env(root):
    return {
        agent_pod.SESSION_DIR_ENV: str(root / "ada/s1"),
        agent_pod.STATE_DIR_ENV: str(root / ".claude-agent/sessions/s1"),
    }


def test_the_api_connects_with_the_token_whose_digest_the_pod_got(pods, monkeypatch):
    import hashlib

    async def scenario():
        got = asyncio.get_running_loop().create_future()

        async def handle(reader, writer):
            got.set_result(await reader.readexactly(64))
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        monkeypatch.setattr(agent_pod, "PORT", server.sockets[0].getsockname()[1])
        cluster = _Cluster(phase="Running", ip="127.0.0.1")
        await agent_pod.connect(_env(pods), (cluster, cluster))
        token = await asyncio.wait_for(got, 5)
        ((namespace, job),) = cluster.created
        env = {e["name"]: e.get("value") for e in _container(job)["env"]}
        assert namespace == "wizard"
        assert env[agent_pod.TOKEN_DIGEST_ENV] == hashlib.sha256(token).hexdigest()
        assert cluster.deleted == []
        server.close()

    asyncio.run(scenario())


def test_the_agent_can_follow_the_image_of_the_api(pods, monkeypatch):
    monkeypatch.setenv(agent_pod.IMAGE_ENV, "api")
    monkeypatch.setattr(agent_pod, "START_TIMEOUT_S", 0.1)
    cluster = _Cluster()
    cluster.read_namespaced_pod = lambda **_: SimpleNamespace(
        spec=SimpleNamespace(
            containers=[
                SimpleNamespace(name="sidecar", image="other"),
                SimpleNamespace(name="wizard-v2-x-api", image="registry/api:7"),
            ],
            image_pull_secrets=[SimpleNamespace(name="pull")],
        )
    )
    with pytest.raises(agent_pod.AgentPodError):
        asyncio.run(agent_pod.connect(_env(pods), (cluster, cluster)))
    ((_, job),) = cluster.created
    assert _container(job)["image"] == "registry/api:7"
    assert job["spec"]["template"]["spec"]["imagePullSecrets"] == [{"name": "pull"}]


def test_a_pod_that_does_not_start_is_removed_and_the_reason_kept(pods, monkeypatch):
    monkeypatch.setattr(agent_pod, "START_TIMEOUT_S", 0.5)
    cluster = _Cluster(reason="ImagePullBackOff")
    with pytest.raises(agent_pod.AgentPodError, match="ImagePullBackOff"):
        asyncio.run(agent_pod.connect(_env(pods), (cluster, cluster)))
    assert cluster.deleted == [cluster.created[0][1]["metadata"]["name"]]


def test_each_session_has_a_state_folder_of_its_own(pods):
    out = pods / "ada" / "s1"
    env = agent_service._pod_folders("s1", out)
    own = pods / ".claude-agent" / "sessions" / "s1"
    assert env == {
        "CLAUDE_CONFIG_DIR": str(own),
        agent_pod.SESSION_DIR_ENV: str(out),
        agent_pod.STATE_DIR_ENV: str(own),
    }
    assert agent_service._pod_folders("s2", out)["CLAUDE_CONFIG_DIR"] != str(own)
    assert not {agent_pod.SESSION_DIR_ENV, agent_pod.STATE_DIR_ENV} & set(
        agent_bridge.passed_env(env)
    )


def test_an_earlier_conversation_follows_its_session_into_its_folder(pods, monkeypatch):
    old = pods / ".claude-agent" / "projects" / "-wizard" / "c1.jsonl"
    old.parent.mkdir(parents=True)
    old.write_text("{}\n")
    assert agent_service.transcript_exists("c1") is True
    agent_service._pod_folders("s1", pods / "ada/s1", "c1")
    moved = pods / ".claude-agent" / "sessions" / "s1" / "projects" / "-wizard" / "c1.jsonl"
    assert moved.is_file() and not old.exists()
    assert agent_service.transcript_files("c1") == [moved]
    # Back in the shared container the agent would not find it: not resumed there.
    monkeypatch.delenv(agent_pod.IMAGE_ENV)
    assert agent_service.transcript_exists("c1") is False


def test_opencode_asks_the_api_through_its_service(pods, monkeypatch):
    monkeypatch.delenv("WIZARD_AGENT_CALLBACK_URL", raising=False)
    assert opencode_agent.callback_url() == "http://wizard-v2-x-api:8100"
    monkeypatch.delenv(agent_pod.IMAGE_ENV)
    assert opencode_agent.callback_url() == "http://127.0.0.1:8100"
    assert config.agent_has_own_pod() is False


def test_only_the_bridges_own_lines_are_logged(caplog):
    with caplog.at_level("WARNING"):
        agent_service._log_bridge_line("agent bridge: the agent's pod did not start: Unschedulable")
        agent_service._log_bridge_line("the user's text, from the CLI")
    assert [r.message for r in caplog.records] == [
        "agent bridge: the agent's pod did not start: Unschedulable"
    ]


def test_an_agent_whose_pod_does_not_start_is_said_to_be_unavailable(pods, monkeypatch):
    class _Client:
        def __init__(self, options):
            pass

        async def connect(self):
            raise RuntimeError("Command failed with exit code 127")

        async def disconnect(self):
            pass

    (pods / "SKILL.md").write_text("x")
    monkeypatch.setenv("WIZARD_DIR", str(pods))
    monkeypatch.setattr(agent_service, "ClaudeSDKClient", _Client)
    monkeypatch.setattr(agent_service, "_build_options", lambda *a, **k: None)
    with pytest.raises(agent_service.AgentNotConfiguredError, match="could not be started"):
        asyncio.run(
            agent_service._start_session("s1", str(pods / "ada/s1"), "en", None, None, "ada")
        )


def test_the_pod_goes_out_through_the_proxy(pods, monkeypatch):
    address = "http://wizard-v2-x-egress-proxy:3128"
    monkeypatch.setenv(agent_pod.PROXY_ENV, address)
    env = {e["name"]: e.get("value") for e in _container(_render(pods))["env"]}
    assert env["HTTPS_PROXY"] == env["https_proxy"] == env["HTTP_PROXY"] == address
    # OpenCode's guard asks the api, which the proxy does not serve.
    assert "wizard-v2-x-api" in env["NO_PROXY"].split(",")


def test_without_a_proxy_the_pod_is_told_of_none(pods):
    names = {e["name"] for e in _container(_render(pods))["env"]}
    assert not names & {agent_pod.PROXY_ENV, *agent_pod.PROXY_NAMES, *agent_pod.NO_PROXY_NAMES}


@pytest.mark.parametrize("value", ["proxy:3128", "https://proxy:3128", "http://u:p@proxy:3128"])
def test_a_proxy_that_cannot_be_used_stops_the_agent(pods, monkeypatch, value):
    monkeypatch.setenv(agent_pod.PROXY_ENV, value)
    with pytest.raises(agent_pod.AgentPodError, match=agent_pod.PROXY_ENV):
        _render(pods)


def test_the_pods_proxy_goes_before_the_apis(tmp_path, monkeypatch):
    monkeypatch.setenv("WIZARD_SESSION_OUTPUT_ROOT", str(tmp_path))
    request = {
        "cli": "opencode",
        "argv": [],
        "cwd": str(tmp_path),
        "env": {"HTTPS_PROXY": "http://other:1", "ALL_PROXY": "http://other:1"},
    }
    assert agent_bridge._check_request(request)[3]["HTTPS_PROXY"] == "http://other:1"
    monkeypatch.setenv(agent_pod.PROXY_ENV, "http://proxy:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
    env = agent_bridge._check_request(request)[3]
    assert env["HTTPS_PROXY"] == "http://proxy:3128"
    assert "ALL_PROXY" not in env


@pytest.mark.parametrize("session_id", ["", ".", "..", "../s2", "/etc"])
def test_an_id_that_names_another_folder_has_no_state_folder(pods, session_id):
    with pytest.raises(ValueError, match="session's id"):
        agent_service.own_state_dir(session_id)


def test_a_model_server_of_ones_own_is_reached_without_the_proxy(pods, monkeypatch):
    monkeypatch.setenv(agent_pod.PROXY_ENV, "http://proxy:3128")
    monkeypatch.setenv(agent_pod.NO_PROXY_ENV, "models.example.internal, 10.1.2.3")
    env = {e["name"]: e.get("value") for e in _container(_render(pods))["env"]}
    assert env["NO_PROXY"].split(",")[-2:] == ["models.example.internal", "10.1.2.3"]
    assert env["no_proxy"] == env["NO_PROXY"]


@pytest.mark.parametrize("value", ["*", ".example.org", "http://models:8000"])
def test_only_whole_names_go_past_the_proxy(pods, monkeypatch, value):
    monkeypatch.setenv(agent_pod.PROXY_ENV, "http://proxy:3128")
    monkeypatch.setenv(agent_pod.NO_PROXY_ENV, value)
    with pytest.raises(agent_pod.AgentPodError, match=agent_pod.NO_PROXY_ENV):
        _render(pods)
