"""Two stacks in one Rahti project: every manifest deploy.sh applies is instance-scoped.

``deploy.sh`` substitutes ``NAME_PLACEHOLDER`` with ``wizard-v2`` (the staging
stack) or ``wizard-v2-<instance>``. A name that is not built from the
placeholder is shared by every instance in the project — a second stack would
then adopt the staging stack's pods, database, storage, token or image — and
nothing else would notice. These tests render the manifests exactly the way
``deploy.sh manifests`` and ``deploy.sh secrets`` apply them (``deploy.sh
render`` needs no cluster).
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

OPENSHIFT_DIR = Path(__file__).resolve().parents[1] / "deploy" / "openshift"
DEPLOY = OPENSHIFT_DIR / "deploy.sh"
PROJECT = "proj"
STAGING = ""
SECOND = "s4"

# What deploy.sh applies (in order) plus the secrets file it applies on demand.
MANIFESTS = [
    "rbac.yaml",
    "networkpolicy-sandbox.yaml",
    "postgres.yaml",
    "pvc-sessions.yaml",
    "services.yaml",
    "route.yaml",
    "deployment-api.yaml",
    "deployment-web.yaml",
    "secrets.yaml.example",
]

# The names the staging stack has always had. Rendering with INSTANCE empty
# must reproduce them exactly, or an existing deployment would be duplicated
# instead of updated.
STAGING_RESOURCES = {
    ("ServiceAccount", "wizard-v2-api"),
    ("Role", "wizard-v2-api-sandbox"),
    ("RoleBinding", "wizard-v2-api-sandbox"),
    ("NetworkPolicy", "wizard-v2-poc-run"),
    ("PersistentVolumeClaim", "wizard-v2-db-data"),
    ("Deployment", "wizard-v2-db"),
    ("Service", "wizard-v2-db"),
    ("PersistentVolumeClaim", "wizard-v2-sessions"),
    ("Service", "wizard-v2-web"),
    ("Service", "wizard-v2-api"),
    ("Route", "wizard-v2-web"),
    ("Deployment", "wizard-v2-api"),
    ("Deployment", "wizard-v2-web"),
    ("Secret", "wizard-v2-db"),
    ("Secret", "wizard-v2-web"),
    ("Secret", "wizard-v2-token"),
}


def run_deploy(*args: str, instance: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(DEPLOY), *args],
        capture_output=True,
        text=True,
        env={"PROJECT": PROJECT, "INSTANCE": instance, "PATH": "/usr/bin:/bin"},
    )


def render(manifest: str, instance: str) -> str:
    result = run_deploy("render", manifest, instance=instance)
    assert result.returncode == 0, result.stderr
    return result.stdout


def documents(instance: str) -> list[dict]:
    """Every Kubernetes object the instance consists of, Lists flattened."""
    docs: list[dict] = []
    for manifest in MANIFESTS:
        for doc in yaml.safe_load_all(render(manifest, instance)):
            if doc is None:
                continue
            docs.extend(doc["items"] if doc.get("kind") == "List" else [doc])
    return docs


def named(docs: list[dict]) -> set[tuple[str, str]]:
    return {(d["kind"], d["metadata"]["name"]) for d in docs}


def one(docs: list[dict], kind: str, name: str) -> dict:
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def env_of(container: dict) -> dict[str, dict]:
    return {e["name"]: e for e in container["env"]}


def secret_ref(env_entry: dict) -> str:
    return env_entry["valueFrom"]["secretKeyRef"]["name"]


@pytest.fixture(scope="module", params=[STAGING, SECOND], ids=["staging", "second"])
def instance(request) -> str:
    return request.param


@pytest.fixture(scope="module")
def name(instance: str) -> str:
    return "wizard-v2" if instance == STAGING else f"wizard-v2-{instance}"


@pytest.fixture(scope="module")
def docs(instance: str) -> list[dict]:
    return documents(instance)


def test_rendering_leaves_no_placeholders(instance: str) -> None:
    for manifest in MANIFESTS:
        assert "PLACEHOLDER" not in render(manifest, instance), manifest


def test_the_staging_stack_keeps_its_historical_names() -> None:
    assert named(documents(STAGING)) == STAGING_RESOURCES


def test_a_second_instance_is_the_same_stack_under_its_own_prefix() -> None:
    expected = {
        (kind, n.replace("wizard-v2-", f"wizard-v2-{SECOND}-", 1)) for kind, n in STAGING_RESOURCES
    }
    assert named(documents(SECOND)) == expected


def test_a_second_instance_references_nothing_of_the_staging_stack() -> None:
    """The failure this guards against: a name written out in full instead of
    from the placeholder. Comments are dropped by the YAML round-trip, so only
    values count."""
    rendered = yaml.safe_dump_all(documents(SECOND))
    staging_only = re.compile(
        r"(?<![\w-])wizard-v2-(api|web|db|db-data|sessions|token|poc-runner)(?![\w-])"
    )
    assert not staging_only.findall(rendered), staging_only.findall(rendered)


def test_deployments_select_their_own_pods(docs: list[dict]) -> None:
    for d in (d for d in docs if d["kind"] == "Deployment"):
        selector = d["spec"]["selector"]["matchLabels"]
        labels = d["spec"]["template"]["metadata"]["labels"]
        assert selector.items() <= labels.items(), d["metadata"]["name"]


def test_services_select_pods_of_this_instance(docs: list[dict]) -> None:
    pod_labels = [
        d["spec"]["template"]["metadata"]["labels"] for d in docs if d["kind"] == "Deployment"
    ]
    for s in (d for d in docs if d["kind"] == "Service"):
        selector = s["spec"]["selector"]
        assert any(selector.items() <= labels.items() for labels in pod_labels), s["metadata"][
            "name"
        ]


def test_the_route_reaches_this_instances_web(docs: list[dict], name: str) -> None:
    route = one(docs, "Route", f"{name}-web")
    assert route["spec"]["to"]["name"] == f"{name}-web"
    assert route["spec"]["to"]["name"] == one(docs, "Service", f"{name}-web")["metadata"]["name"]
    # No fixed host: OpenShift derives <route>-<project>.…, which is what
    # gives each instance its own URL.
    assert "host" not in route["spec"]


def test_the_web_app_talks_to_this_instances_api(docs: list[dict], name: str) -> None:
    web = one(docs, "Deployment", f"{name}-web")["spec"]["template"]["spec"]["containers"][0]
    env = env_of(web)
    assert env["WIZARD_API_URL"]["value"] == f"http://{name}-api:8100"
    assert secret_ref(env["WIZARD_API_TOKEN"]) == f"{name}-token"
    assert secret_ref(env["NEXT_SERVER_ACTIONS_ENCRYPTION_KEY"]) == f"{name}-web"


def test_the_api_uses_this_instances_database_token_and_storage(
    docs: list[dict], name: str
) -> None:
    api = one(docs, "Deployment", f"{name}-api")["spec"]["template"]["spec"]
    env = env_of(api["containers"][0])
    assert secret_ref(env["WIZARD_DATABASE_URL"]) == f"{name}-db"
    assert secret_ref(env["WIZARD_API_TOKEN"]) == f"{name}-token"
    assert env["WIZARD_INSTANCE_NAME"]["value"] == name
    claims = {
        v["persistentVolumeClaim"]["claimName"]
        for v in api["volumes"]
        if "persistentVolumeClaim" in v
    }
    assert claims == {f"{name}-sessions"}
    # The agent container (T9) runs this instance's image too, not another stack's.
    assert {c["image"] for c in api["containers"]} == {api["containers"][0]["image"]}

    db = one(docs, "Deployment", f"{name}-db")["spec"]["template"]["spec"]
    assert {v["persistentVolumeClaim"]["claimName"] for v in db["volumes"]} == {f"{name}-db-data"}
    for var in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        assert secret_ref(env_of(db["containers"][0])[var]) == f"{name}-db"


def test_the_api_runs_sandbox_jobs_in_this_instances_runner_image(
    docs: list[dict], name: str
) -> None:
    """Otherwise an s4 run executes in staging's runner, with staging's gaik version."""
    api = one(docs, "Deployment", f"{name}-api")["spec"]["template"]["spec"]["containers"][0]
    image = env_of(api)["WIZARD_POC_RUNNER_IMAGE"]["value"]
    assert image.endswith(f"/{name}-poc-runner:latest")
    assert "PLACEHOLDER" not in image


def test_the_secrets_file_serves_this_instance(docs: list[dict], name: str) -> None:
    db_secret = one(docs, "Secret", f"{name}-db")
    assert f"@{name}-db:5432/" in db_secret["stringData"]["database-url"]
    assert one(docs, "Secret", f"{name}-token")["stringData"]["WIZARD_API_TOKEN"]
    assert one(docs, "Secret", f"{name}-web")["stringData"]["NEXT_SERVER_ACTIONS_ENCRYPTION_KEY"]


def test_model_provider_keys_stay_project_wide(docs: list[dict], name: str) -> None:
    """gaik-demo-api-keys is shared with the demo app and every instance; the
    secrets file must not redefine it, or `oc apply` would replace the keys the
    other consumers rely on."""
    api = one(docs, "Deployment", f"{name}-api")["spec"]["template"]["spec"]["containers"][0]
    env = env_of(api)
    for var in (
        "CLAUDE_CODE_USE_FOUNDRY",
        "ANTHROPIC_FOUNDRY_API_KEY",
        "ANTHROPIC_FOUNDRY_RESOURCE",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        # The agent's Phase 4 schema generation calls Azure OpenAI from the
        # api container; without these the wizard stops before any PoC.
        "AZURE_API_KEY",
        "AZURE_ENDPOINT",
        "AZURE_API_VERSION",
        "AZURE_DEPLOYMENT",
    ):
        assert secret_ref(env[var]) == "gaik-demo-api-keys", var
        assert env[var]["valueFrom"]["secretKeyRef"].get("optional") is True, var
    assert ("Secret", "gaik-demo-api-keys") not in named(docs)


def test_no_container_of_the_api_runs_as_root(docs: list[dict], name: str) -> None:
    """Both containers refuse a root uid and gain no privileges, as the scanner does."""
    api = one(docs, "Deployment", f"{name}-api")["spec"]["template"]["spec"]
    assert api["securityContext"]["runAsNonRoot"] is True
    assert api["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert {c["name"] for c in api["containers"]} == {f"{name}-api", "agent"}
    for container in api["containers"]:
        ctx = container["securityContext"]
        assert ctx["runAsNonRoot"] is True, container["name"]
        assert ctx["allowPrivilegeEscalation"] is False, container["name"]
        assert ctx["capabilities"]["drop"] == ["ALL"], container["name"]


def test_only_the_api_container_gets_the_keys_for_encryption_at_rest(
    docs: list[dict], name: str
) -> None:
    """The keys come from this instance's own Secret, and the agent's container,
    where commands the model chose run, never sees them."""
    api = one(docs, "Deployment", f"{name}-api")["spec"]["template"]["spec"]
    containers = {c["name"]: c for c in api["containers"]}
    env = {e["name"]: e for e in containers[f"{name}-api"]["env"]}
    ref = env["WIZARD_DATA_KEYS"]["valueFrom"]["secretKeyRef"]
    assert ref["name"] == f"{name}-data-key" and ref["key"] == "WIZARD_DATA_KEYS"
    assert ref.get("optional") is True
    agent = containers["agent"]
    assert "WIZARD_DATA_KEYS" not in {e["name"] for e in agent.get("env", [])}
    assert not any(
        source.get("secretRef", {}).get("name") == f"{name}-data-key"
        for source in agent.get("envFrom", [])
    )


def test_the_api_runs_as_its_own_service_account_with_only_the_sandbox_rights(
    docs: list[dict], name: str
) -> None:
    """Jobs, pods and pod logs; no secrets. Without rbac.yaml the api ran as the
    namespace default account and either could not create Jobs or, where that
    account had been given `edit`, could read every Secret in the project."""
    api = one(docs, "Deployment", f"{name}-api")["spec"]["template"]["spec"]
    assert api["serviceAccountName"] == f"{name}-api"
    one(docs, "ServiceAccount", f"{name}-api")
    binding = one(docs, "RoleBinding", f"{name}-api-sandbox")
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": f"{name}-api"}]
    assert binding["roleRef"]["name"] == f"{name}-api-sandbox"
    role = one(docs, "Role", f"{name}-api-sandbox")
    resources = {r for rule in role["rules"] for r in rule["resources"]}
    # jobs/status is its own resource for RBAC: read_namespaced_job_status
    # is Forbidden without it even when `jobs` may be read.
    assert resources == {"jobs", "jobs/status", "pods", "pods/log"}
    assert "secrets" not in resources


def test_images_are_per_instance(docs: list[dict], name: str) -> None:
    for component in ("api", "web"):
        container = one(docs, "Deployment", f"{name}-{component}")["spec"]["template"]["spec"][
            "containers"
        ][0]
        assert (
            container["image"]
            == f"image-registry.apps.2.rahti.csc.fi/{PROJECT}/{name}-{component}:latest"
        )


@pytest.mark.parametrize("bad", ["S4", "s4_x", "-s4", "s4-", "sprint 4"])
def test_an_instance_name_that_is_not_a_dns_label_is_refused(bad: str) -> None:
    result = run_deploy("render", "services.yaml", instance=bad)
    assert result.returncode != 0
    assert "INSTANCE" in result.stdout + result.stderr


def test_render_needs_no_cluster_but_still_needs_a_project() -> None:
    result = subprocess.run(
        ["bash", str(DEPLOY), "render", "services.yaml"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert result.returncode != 0
    assert "PROJECT" in result.stdout + result.stderr


# ---------------------------------------------------------------------------
# The toolkit version is pinned in two images and must be the same in both
# ---------------------------------------------------------------------------

IMPL_DIR = OPENSHIFT_DIR.parents[1]


def _gaik_version_pin(dockerfile: Path) -> str:
    match = re.search(r"^ARG GAIK_VERSION=(\S+)$", dockerfile.read_text(), re.M)
    assert match, f"{dockerfile} has no ARG GAIK_VERSION pin"
    return match.group(1)


def test_the_api_and_the_runner_pin_the_same_gaik_version() -> None:
    """The api generates the extraction schema with gaik (Phase 4) and the
    runner executes the PoC with gaik; two versions would mean a schema the
    run does not read the same way. Bump both with the registry sync."""
    api = _gaik_version_pin(IMPL_DIR / "wizard_api" / "Dockerfile")
    runner = _gaik_version_pin(IMPL_DIR / "deploy" / "poc-runner" / "Dockerfile")
    assert api == runner, f"wizard_api pins gaik {api}, poc-runner pins {runner}"


def test_the_images_pin_the_gaik_version_the_guidance_is_validated_for() -> None:
    """The agent writes PoCs to the guidance synced against
    gaik_validated_version.txt; an older image lacks options the guidance
    uses (RunSettings(citations=...) is 0.8.3+) and those runs fail."""
    validated_file = IMPL_DIR / "solution_wizard" / "gaik_validated_version.txt"
    validated = validated_file.read_text().strip()
    api = _gaik_version_pin(IMPL_DIR / "wizard_api" / "Dockerfile")
    assert api == validated, f"images pin gaik {api}, the guidance is validated for {validated}"


def _gaik_extras(dockerfile: Path) -> set[str]:
    match = re.search(r'^ARG GAIK_EXTRAS="([^"]+)"$', dockerfile.read_text(), re.M)
    assert match, f"{dockerfile} has no ARG GAIK_EXTRAS"
    return {e.strip() for e in match.group(1).split(",") if e.strip()}


def test_the_api_and_the_runner_install_the_same_gaik_extras() -> None:
    """The agent imports the components it designs with inside the api image
    (#256); a run executes them in the runner. An extra present in one and not
    the other means a call the agent could not check, or a run that cannot
    import what the agent checked."""
    api = _gaik_extras(IMPL_DIR / "wizard_api" / "Dockerfile")
    runner = _gaik_extras(IMPL_DIR / "deploy" / "poc-runner" / "Dockerfile")
    assert api == runner, f"only api: {sorted(api - runner)}, only runner: {sorted(runner - api)}"


def _package_pins_beside_gaik(dockerfile: Path) -> dict[str, str]:
    """The packages installed beside gaik, by name, each with its exact version."""
    pip_line = r'^RUN pip install --no-cache-dir "gaik\[[^"]+\]==[^"]+" (.+)$'
    match = re.search(pip_line, dockerfile.read_text(), re.M)
    assert match, f"{dockerfile} has no gaik pip install line"
    pins: dict[str, str] = {}
    for spec in match.group(1).split():
        pin = re.fullmatch(
            r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.+!-]*)", spec.strip('"')
        )
        assert pin, f"{dockerfile.parent.name}/Dockerfile installs {spec} without one exact version"
        pins[pin.group(1).lower()] = pin.group(2)
    return pins


def _packages_beside_gaik(dockerfile: Path) -> set[str]:
    return set(_package_pins_beside_gaik(dockerfile))


def test_the_api_and_the_runner_install_the_same_packages_beside_gaik() -> None:
    """The package check looks up a PoC's imports in the api image as a stand-in
    for the runner. A package only the runner has (reportlab before this test)
    holds a PoC back as "not ready" although its run would import it."""
    api = _packages_beside_gaik(IMPL_DIR / "wizard_api" / "Dockerfile")
    runner = _packages_beside_gaik(IMPL_DIR / "deploy" / "poc-runner" / "Dockerfile")
    assert api == runner, f"only api: {sorted(api - runner)}, only runner: {sorted(runner - api)}"


def test_the_api_and_the_runner_pin_the_same_versions_beside_gaik() -> None:
    """Unpinned, the two images resolved these packages at their own build times
    and could drift apart, so the api's package check judged a PoC against other
    versions than its run used. Each is pinned to one exact version, the same in
    both images; bump them together."""
    api = _package_pins_beside_gaik(IMPL_DIR / "wizard_api" / "Dockerfile")
    runner = _package_pins_beside_gaik(IMPL_DIR / "deploy" / "poc-runner" / "Dockerfile")
    differ = {
        name: (api[name], runner[name])
        for name in sorted(set(api) & set(runner))
        if api[name] != runner[name]
    }
    assert not differ, f"api and runner pin different versions (api, runner): {differ}"


def test_the_runner_has_reportlab_for_the_scaffolded_pdf_report() -> None:
    """A PoC whose output types include pdf imports pdf_report.py, which imports
    reportlab. The runner printed "PDF report generation failed: No module named
    'reportlab'" on every such run (s4, 5 Oct 2026). It is installed and the build's
    smoke test imports it, so a missing one fails the build instead of the run."""
    dockerfile = (IMPL_DIR / "deploy" / "poc-runner" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"pip install[^\n]*\breportlab\b", dockerfile)
    smoke = dockerfile.split("importlib.import_module", 1)[0]
    assert '"reportlab"' in smoke


def test_the_runner_and_the_api_both_install_and_smoke_import_pandas() -> None:
    """Agent-written PoCs that compute figures from a spreadsheet import pandas, and
    no gaik extra in 0.8.2 provides it. The package check looks imports up in the
    api image because it mirrors the runner, so both need it, and both builds import
    it so that a missing one fails the build instead of a run."""
    for path in (
        IMPL_DIR / "deploy" / "poc-runner" / "Dockerfile",
        IMPL_DIR / "wizard_api" / "Dockerfile",
    ):
        dockerfile = path.read_text(encoding="utf-8")
        assert re.search(r"pip install[^\n]*\"?pandas", dockerfile), path.name
        smoke = dockerfile.split("importlib.import_module", 1)[0]
        assert '"pandas"' in smoke, path.name


def test_a_routine_deploy_does_not_install_the_retention_job() -> None:
    """The job deletes sessions for good: `all` leaves it out, and `retention` asks after a dry run."""
    script = DEPLOY.read_text()
    all_line = next(line for line in script.splitlines() if line.strip().startswith("all)"))
    body = script.split("deploy_retention() {", 1)[1].split("\n}\n", 1)[0]

    assert "deploy_retention" not in all_line
    assert "session_admin purge" in body and "--apply" not in body
    assert body.index("read -r") < body.index("apply_manifest cronjob-session-retention.yaml")


# A cluster whose api keeps sessions for 180 days; `apply` keeps what it was given.
FAKE_OC_180 = """#!/bin/bash
case "$1" in
    whoami) echo tester ;;
    exec)
        echo "$*" >> "$FAKE_OC_LOG"
        case "$*" in *retention_days*) echo "$FAKE_OC_DAYS" ;; esac ;;
    apply) cat > "$FAKE_OC_LOG.applied" ;;
esac
"""


def retention(tmp_path: Path, days: str, answer: str) -> tuple[subprocess.CompletedProcess, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    oc = bin_dir / "oc"
    oc.write_text(FAKE_OC_180)
    oc.chmod(0o755)
    log = tmp_path / "oc.log"
    result = subprocess.run(
        ["bash", str(DEPLOY), "retention"],
        capture_output=True,
        text=True,
        input=answer + "\n",
        env={
            "PROJECT": PROJECT,
            "INSTANCE": SECOND,
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "FAKE_OC_LOG": str(log),
            "FAKE_OC_DAYS": days,
        },
    )
    return result, log.read_text() if log.exists() else ""


def test_the_retention_job_keeps_the_period_its_dry_run_showed(tmp_path: Path) -> None:
    """The job's pod lacks the api's environment: without the value it removed at 90 days."""
    result, calls = retention(tmp_path, days="180", answer="y")

    assert result.returncode == 0, result.stderr
    assert "session_admin purge --older-than 180" in calls
    job = yaml.safe_load((tmp_path / "oc.log.applied").read_text())
    container = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["WIZARD_SESSION_RETENTION_DAYS"] == "180"
    assert "180 days" in result.stdout
    assert "privacy notice" in result.stdout


@pytest.mark.parametrize("days", ["", "Traceback (most recent call last):"])
def test_no_retention_job_without_a_readable_period(tmp_path: Path, days: str) -> None:
    result, calls = retention(tmp_path, days=days, answer="y")

    assert result.returncode != 0
    assert "session_admin purge" not in calls
    assert not (tmp_path / "oc.log.applied").exists()


@pytest.mark.parametrize("instance", [STAGING, SECOND])
def test_the_retention_job_removes_old_sessions_through_its_own_api(instance) -> None:
    """The privacy notice's 90-day removal runs nightly, against the instance's own api."""
    job = yaml.safe_load(render("cronjob-session-retention.yaml", instance))
    name = "wizard-v2" + (f"-{instance}" if instance else "")
    pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = {e["name"]: e for e in container["env"]}

    assert job["kind"] == "CronJob" and job["metadata"]["name"] == f"{name}-session-retention"
    assert job["spec"]["concurrencyPolicy"] == "Forbid"
    assert container["command"][-3:] == ["wizard_api.session_admin", "purge", "--apply"]
    assert container["image"].endswith(f"/{PROJECT}/{name}-api:latest")
    assert env["WIZARD_API_LOCAL_URL"]["value"] == f"http://{name}-api:8100"
    assert env["WIZARD_SESSION_RETENTION_DAYS"]["value"] == "90"
    assert env["WIZARD_DATABASE_URL"]["valueFrom"]["secretKeyRef"]["name"] == f"{name}-db"
    assert env["WIZARD_API_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == f"{name}-token"
    assert pod["automountServiceAccountToken"] is False
    assert container["resources"]["limits"]


# --- The data key has one writer ------------------------------------------------
# A copy of the deploy folder, so that a secrets.yaml can be put beside deploy.sh,
# and an `oc` that records its calls and keeps what it is given.
FAKE_OC_SECRETS = """#!/bin/bash
echo "$*" >> "$FAKE_OC_LOG"
case "$1" in
    whoami) echo tester ;;
    apply) cat > "$FAKE_OC_LOG.applied" ;;
    get)
        case "$*" in
            *cronjob/*)
                [ -n "${FAKE_OC_RETENTION:-}" ] && exit 0
                echo 'Error from server (NotFound): cronjobs.batch not found' >&2
                exit 1 ;;
        esac
        if [ ! -f "$FAKE_OC_LOG.secret" ]; then
            echo 'Error from server (NotFound): secrets not found' >&2
            exit 1
        fi
        case "$*" in *jsonpath*) base64 < "$FAKE_OC_LOG.secret" | tr -d '\\n' ;; esac ;;
    create)
        [ -z "${FAKE_OC_FAIL_CREATE:-}" ] || exit 1
        for arg in "$@"; do
            case "$arg" in --from-file=*) cat "${arg#--from-file=}" > "$FAKE_OC_LOG.secret" ;; esac
        done ;;
    exec) echo "data at rest encrypted with key k1; 0 values not on it" ;;
esac
"""


def deploy_copy(tmp_path: Path, *args: str, secrets: str | None = None, **env: str):
    folder = tmp_path / "impl" / "deploy" / "openshift"
    folder.mkdir(parents=True)
    shutil.copy(DEPLOY, folder / "deploy.sh")
    if secrets is not None:
        (folder / "secrets.yaml").write_text(secrets)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    oc = bin_dir / "oc"
    oc.write_text(FAKE_OC_SECRETS)
    oc.chmod(0o755)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    log = tmp_path / "oc.log"
    result = subprocess.run(
        ["bash", str(folder / "deploy.sh"), *args],
        capture_output=True,
        text=True,
        env={
            "PROJECT": PROJECT,
            "INSTANCE": SECOND,
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "TMPDIR": str(scratch),
            "FAKE_OC_LOG": str(log),
            **env,
        },
    )
    return result, log, scratch


def test_the_secrets_example_holds_no_data_key() -> None:
    names = {doc["metadata"]["name"] for doc in documents(STAGING) if doc["kind"] == "Secret"}

    assert names == {"wizard-v2-db", "wizard-v2-web", "wizard-v2-token"}


def test_applying_the_secrets_file_leaves_the_data_key_alone(tmp_path: Path) -> None:
    result, log, _ = deploy_copy(
        tmp_path, "secrets", secrets=(OPENSHIFT_DIR / "secrets.yaml.example").read_text()
    )

    assert result.returncode == 0, result.stdout + result.stderr
    applied = [doc for doc in yaml.safe_load_all(Path(f"{log}.applied").read_text()) if doc]
    items = [item for doc in applied for item in doc.get("items", [doc])]
    assert items and not any(item["metadata"]["name"].endswith("-data-key") for item in items)


@pytest.mark.parametrize(
    "line", ["name: NAME_PLACEHOLDER-data-key", '  name: "wizard-v2-s4-data-key"  # old']
)
def test_a_secrets_file_that_names_the_data_key_is_not_applied(tmp_path: Path, line: str) -> None:
    """Applied again after a rotation it would put an old key over the one in use."""
    old_file = (
        (OPENSHIFT_DIR / "secrets.yaml.example").read_text()
        + "\n  - apiVersion: v1\n    kind: Secret\n    metadata:\n      "
        + line
        + '\n    stringData:\n      WIZARD_DATA_KEYS: "k1:placeholder"\n'
    )
    result, log, _ = deploy_copy(tmp_path, "secrets", secrets=old_file)

    assert result.returncode != 0
    assert "data-key" in result.stdout
    assert not Path(f"{log}.applied").exists()


def test_a_new_data_key_reaches_the_secret_without_a_command_line_or_a_left_file(
    tmp_path: Path,
) -> None:
    result, log, scratch = deploy_copy(tmp_path, "data-key", "new")

    assert result.returncode == 0, result.stdout + result.stderr
    key_id, _, key = Path(f"{log}.secret").read_text().partition(":")
    assert re.fullmatch(r"k\d{14}", key_id) and len(key) == 44
    assert key not in log.read_text() and key not in result.stdout + result.stderr
    assert list(scratch.iterdir()) == []
    assert "outside the cluster" in result.stdout


def test_a_data_key_that_could_not_be_stored_leaves_no_file(tmp_path: Path) -> None:
    result, log, scratch = deploy_copy(tmp_path, "data-key", "new", FAKE_OC_FAIL_CREATE="1")

    assert result.returncode != 0
    assert not Path(f"{log}.secret").exists()
    assert list(scratch.iterdir()) == []


def test_a_second_new_data_key_is_refused(tmp_path: Path) -> None:
    (tmp_path / "oc.log.secret").write_text("k1:" + "A" * 43 + "=")
    result, log, _ = deploy_copy(tmp_path, "data-key", "new")

    assert result.returncode != 0 and "use rotate" in result.stdout
    assert "create" not in log.read_text()


@pytest.mark.parametrize("command", ["new", "rotate", "retire"])
def test_an_installed_retention_job_gets_the_key_when_the_api_does(tmp_path: Path, command) -> None:
    """A job installed before the key has no reference to the Secret in its manifest."""
    if command != "new":
        (tmp_path / "oc.log.secret").write_text("k1:" + "A" * 43 + "=")
    result, log, _ = deploy_copy(tmp_path, "data-key", command, FAKE_OC_RETENTION="1")
    job = f"cronjob/wizard-v2-{SECOND}-session-retention"
    secret = f"secret/wizard-v2-{SECOND}-data-key"

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"set env {job} -n {PROJECT} --from={secret}" in log.read_text()
    assert "session-retention reads the key too" in result.stdout


def test_an_instance_without_the_retention_job_gets_none_from_a_new_key(tmp_path: Path) -> None:
    result, log, _ = deploy_copy(tmp_path, "data-key", "new")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "set env cronjob/" not in log.read_text()
    assert "session-retention" not in result.stdout


@pytest.mark.parametrize("instance", [STAGING, SECOND])
def test_the_retention_job_can_read_the_rows_it_removes(instance) -> None:
    """The purge reads session rows, which are encrypted once the instance has a data key."""
    job = yaml.safe_load(render("cronjob-session-retention.yaml", instance))
    api = yaml.safe_load(render("deployment-api.yaml", instance))
    name = "wizard-v2" + (f"-{instance}" if instance else "")

    def data_key(pod: dict, container: str) -> dict | None:
        [found] = [c for c in pod["containers"] if c["name"] == container]
        env = {e["name"]: e for e in found.get("env", [])}
        return env.get("WIZARD_DATA_KEYS", {}).get("valueFrom", {}).get("secretKeyRef")

    of_job = data_key(job["spec"]["jobTemplate"]["spec"]["template"]["spec"], "purge")
    of_api = data_key(api["spec"]["template"]["spec"], f"{name}-api")

    assert of_job == of_api
    assert of_job == {"name": f"{name}-data-key", "key": "WIZARD_DATA_KEYS", "optional": True}


def _millicores(cpu: str) -> int:
    return int(cpu[:-1]) if cpu.endswith("m") else int(float(cpu) * 1000)


def test_the_retention_job_asks_for_cpu_the_cluster_admits() -> None:
    """Rahti's limit range refuses a container whose cpu limit is over 8 times its request."""
    job = yaml.safe_load(render("cronjob-session-retention.yaml", SECOND))
    resources = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["resources"]
    request = _millicores(resources["requests"]["cpu"])
    limit = _millicores(resources["limits"]["cpu"])

    assert request >= 50
    assert limit <= 8 * request
