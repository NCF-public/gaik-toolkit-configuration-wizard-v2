#!/usr/bin/env python3
"""Print a strategic-merge patch that moves a running api's cluster token into its sandbox gate.

    oc get deployment/wizard-v2-s4-api -n <project> -o json \\
        | INSTANCE=s4 PROJECT=<project> python3 sandbox-gate-patch.py > patch.json
    oc patch deployment/wizard-v2-s4-api -n <project> --type=strategic --patch-file patch.json

The live Deployment is read from stdin: the gate starts from the image the api runs
now, and gets the run settings that `oc set env` has put on the api and the manifest
lacks. Only those settings are copied, by name (``RUN_SETTINGS``), and nothing else
of the live Deployment is printed. The patch merges by name, so the rest stays as it is.

Use it once the api's image holds ``wizard_api.sandbox_gate``.
"""

import json
import os
import sys
from pathlib import Path

import yaml

MANIFEST = Path(__file__).resolve().parents[1] / "deployment-api.yaml"
GATE = "sandbox-gate"
TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount"
#: What services/sandbox_runner.py reads when it makes or counts a run.
RUN_SETTINGS = (
    "OTEL_RESOURCE_ATTRIBUTES",
    "WIZARD_MAX_ACTIVE_RUNS",
    "WIZARD_MAX_ACTIVE_RUNS_PER_USER",
    "WIZARD_POC_OTLP_ENDPOINT",
    "WIZARD_POC_OTLP_SECRET",
    "WIZARD_POC_RUNNER_IMAGE",
    "WIZARD_POC_RUNNER_SECRET",
    "WIZARD_SANDBOX_MANIFEST",
    "WIZARD_SANDBOX_NAMESPACE",
)

name = "wizard-v2" + (f"-{os.environ['INSTANCE']}" if os.environ.get("INSTANCE") else "")
project = os.environ.get("PROJECT", "")
if not project:
    sys.exit("set PROJECT to the OpenShift project")
text = (
    MANIFEST.read_text().replace("NAME_PLACEHOLDER", name).replace("PROJECT_PLACEHOLDER", project)
)
pod = yaml.safe_load(text)["spec"]["template"]["spec"]
containers = {c["name"]: c for c in pod["containers"]}
api, gate = containers[f"{name}-api"], containers[GATE]

live = json.load(sys.stdin)
if live["metadata"]["name"] != f"{name}-api":
    sys.exit(f"stdin holds {live['metadata']['name']}, not {name}-api: check INSTANCE")
running = next(
    c for c in live["spec"]["template"]["spec"]["containers"] if c["name"] == f"{name}-api"
)
gate["image"] = running["image"]
env = {e["name"]: e for e in gate["env"]}
env.update({e["name"]: e for e in running.get("env") or [] if e["name"] in RUN_SETTINGS})
gate["env"] = list(env.values())

api_patch = {
    "name": api["name"],
    "env": [e for e in api["env"] if e["name"] == "WIZARD_SANDBOX_GATE_URL"],
}
if any(m["mountPath"] == TOKEN_PATH for m in running.get("volumeMounts") or []):
    api_patch["volumeMounts"] = [{"mountPath": TOKEN_PATH, "$patch": "delete"}]

patch = {
    "spec": {
        "template": {
            "spec": {
                "automountServiceAccountToken": False,
                "containers": [api_patch, gate],
                "volumes": [v for v in pod["volumes"] if v["name"] == "cluster-token"],
            }
        }
    }
}
json.dump(patch, sys.stdout, indent=2)
print()
