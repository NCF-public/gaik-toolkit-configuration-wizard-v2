"""What an agent in a pod of its own may reach, and through what.

Rendered as ``deploy.sh`` renders the manifests. Whether a cluster enforces the
rules is checked in the installation (deploy/INSTALL.md, step 11).
"""

import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

DEPLOY_DIR = Path(__file__).resolve().parents[1] / "deploy"
OPENSHIFT_DIR = DEPLOY_DIR / "openshift"
PRIVATE = {
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "169.254.0.0/16",
    "127.0.0.0/8",
}


@pytest.fixture(params=["", "s4"], ids=["staging", "second"])
def instance(request) -> str:
    return request.param


@pytest.fixture
def name(instance: str) -> str:
    return f"wizard-v2-{instance}" if instance else "wizard-v2"


def render(manifest: str, instance: str) -> dict[str, dict]:
    out = subprocess.run(
        ["bash", str(OPENSHIFT_DIR / "deploy.sh"), "render", manifest],
        capture_output=True,
        text=True,
        check=True,
        env={"PROJECT": "proj", "INSTANCE": instance, "PATH": "/usr/bin:/bin"},
    )
    return {doc["kind"]: doc for doc in yaml.safe_load_all(out.stdout) if doc}


def looks_up_names(policy: dict) -> bool:
    return any("namespaceSelector" in p for r in policy["spec"]["egress"] for p in r["to"])


def peers(policy: dict) -> tuple[dict[str, set[int]], list[tuple[dict, set[int]]]]:
    """The pods (by app) and the address blocks a policy lets out to, with the ports."""
    pods, blocks = {}, []
    for rule in policy["spec"]["egress"]:
        ports = {p["port"] for p in rule["ports"]}
        for peer in rule["to"]:
            if "ipBlock" in peer:
                blocks.append((peer["ipBlock"], ports))
            elif "namespaceSelector" in peer:
                assert ports <= {53, 5353}, peer
            else:
                pods[peer["podSelector"]["matchLabels"]["app"]] = ports
    return pods, blocks


def test_an_agent_reaches_the_api_and_the_proxy_and_no_address(instance, name) -> None:
    policy = render("networkpolicy-agent.yaml", instance)["NetworkPolicy"]
    assert set(policy["spec"]["policyTypes"]) == {"Ingress", "Egress"}
    pods, blocks = peers(policy)
    assert pods == {f"{name}-api": {8100}, f"{name}-egress-proxy": {3128}}
    assert blocks == []
    # The api looks up the addresses it needs (agent_pod.close_names).
    assert not looks_up_names(policy)


def test_the_proxy_serves_its_own_stacks_agents_and_reaches_public_https(instance, name) -> None:
    docs = render("egress-proxy.yaml", instance)
    policy = docs["NetworkPolicy"]
    pod = docs["Deployment"]["spec"]["template"]
    assert policy["spec"]["podSelector"]["matchLabels"].items() <= pod["metadata"]["labels"].items()
    ((caller,),) = [rule["from"] for rule in policy["spec"]["ingress"]]
    assert caller["podSelector"]["matchLabels"] == {
        "app": "wizard-v2-agent",
        "wizard-v2/instance": name,
    }
    pods, blocks = peers(policy)
    assert pods == {}
    ((block, ports),) = blocks
    assert ports == {443} and set(block["except"]) == PRIVATE


def test_the_open_way_is_a_policy_of_its_own(instance, name) -> None:
    """Applying it widens; it never replaces the strict policy."""
    strict = render("networkpolicy-agent.yaml", instance)["NetworkPolicy"]
    public = render("networkpolicy-agent-public.yaml", instance)["NetworkPolicy"]
    assert public["metadata"]["name"] != strict["metadata"]["name"]
    assert public["spec"]["podSelector"] == strict["spec"]["podSelector"]
    assert public["spec"]["policyTypes"] == ["Egress"]
    assert looks_up_names(public)
    pods, ((block, ports),) = peers(public)
    assert pods == {} and ports == {443} and set(block["except"]) == PRIVATE


def test_the_proxy_allows_tunnels_to_listed_hosts_only() -> None:
    conf = (DEPLOY_DIR / "egress-proxy" / "squid.conf").read_text()
    rules = re.findall(r"^http_access .*$", conf, re.MULTILINE)
    assert rules == ["http_access allow CONNECT https listed_hosts", "http_access deny all"]
    assert re.search(r"^acl https port 443$", conf, re.MULTILINE)
