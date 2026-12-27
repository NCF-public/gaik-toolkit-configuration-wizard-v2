"""On a cluster no application can send to the collector without a token.

The receiver without a token (ports 4317 and 4318) listens inside the collector's own pod, and nothing in
the manifests opens it. The overlay test is skipped without a tool to render with; test.sh tries the ports
themselves on a cluster.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[4] / "deploy"
OVERLAYS = DEPLOY / "k8s" / "stack" / "overlays"
VARIABLE = "OTLP_NO_TOKEN_HOST"
NO_TOKEN_PORTS = {4317, 4318}

RENDER_TOOL = shutil.which("kubectl") or shutil.which("oc")


def _check_receivers(receivers: dict) -> None:
    for name, receiver in receivers.items():
        for protocol, settings in (receiver or {}).get("protocols", {}).items():
            if name == "otlp":
                # The default holds only while the variable is unset: an empty one opens the port.
                assert re.fullmatch(r"\$\{env:OTLP_NO_TOKEN_HOST:-127\.0\.0\.1\}:431[78]", settings["endpoint"])
            else:
                assert settings.get("auth", {}).get("authenticator"), f"{name} ({protocol}) asks for no token"


def test_the_receiver_without_a_token_listens_in_its_own_container_by_default():
    config = yaml.safe_load((DEPLOY / "compose" / "otel-collector.yaml").read_text())
    assert set(config["receivers"]["otlp"]["protocols"]) == {"grpc", "http"}
    _check_receivers(config["receivers"])


@pytest.mark.skipif(not RENDER_TOOL, reason="neither kubectl nor oc to render the overlays with")
@pytest.mark.parametrize("overlay", ["local", "rahti"])
def test_nothing_in_the_rendered_overlay_opens_the_ports_without_a_token(overlay):
    rendered = subprocess.run(
        [RENDER_TOOL, "kustomize", "--load-restrictor", "LoadRestrictionsNone", str(OVERLAYS / overlay)],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    documents = [d for d in yaml.safe_load_all(rendered) if d]

    (deployment,) = [
        d for d in documents if d["kind"] == "Deployment" and d["metadata"]["name"] == "otel-collector"
    ]
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    # Set to any value, an empty one too, the variable can open the ports. envFrom could bring it in unseen.
    assert VARIABLE not in {entry["name"] for entry in container["env"]}
    assert "envFrom" not in container
    assert not NO_TOKEN_PORTS & {port["containerPort"] for port in container["ports"]}

    services = [d for d in documents if d["kind"] == "Service" and d["metadata"]["name"] == "otel-collector"]
    assert len(services) == 1
    for port in services[0]["spec"]["ports"]:
        assert not NO_TOKEN_PORTS & {port["port"], port.get("targetPort")}

    # The configuration files the pod reads: an overlay's own file is merged over the shared one.
    configs = [
        yaml.safe_load(text)
        for d in documents
        if d["kind"] == "ConfigMap" and d["metadata"]["name"].startswith("otel-collector")
        for text in d["data"].values()
    ]
    assert len(configs) == {"local": 1, "rahti": 2}[overlay]
    for config in configs:
        _check_receivers(config["receivers"])
