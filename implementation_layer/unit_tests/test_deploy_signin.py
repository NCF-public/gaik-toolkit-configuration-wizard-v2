"""Sign-in through Keycloak: the proxy, its Route and Keycloak fit together.

``deploy.sh signin`` puts oauth2-proxy (``signin-proxy.yaml``) in front of a
stack's web app and points the stack's Route at it (``route-signin.yaml``); the
web app then checks the forwarded token (``lib/proxy-auth.ts``). Keycloak itself
is ``deploy/keycloak``. A wrong name or address in any of these lets nobody in,
or leads one stack's sign-in to another stack, and only shows on the cluster.
These tests render the files the way the scripts apply them.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

DEPLOY_DIR = Path(__file__).resolve().parents[1] / "deploy"
OPENSHIFT_DEPLOY = DEPLOY_DIR / "openshift" / "deploy.sh"
KEYCLOAK_DIR = DEPLOY_DIR / "keycloak"
PROJECT = "proj"


def render(manifest: str, instance: str) -> list[dict]:
    result = subprocess.run(
        ["bash", str(OPENSHIFT_DEPLOY), "render", manifest],
        capture_output=True,
        text=True,
        env={"PROJECT": PROJECT, "INSTANCE": instance, "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 0, result.stderr
    assert "PLACEHOLDER" not in result.stdout
    docs: list[dict] = []
    for doc in yaml.safe_load_all(result.stdout):
        if doc:
            docs.extend(doc["items"] if doc.get("kind") == "List" else [doc])
    return docs


def keycloak_docs() -> list[dict]:
    text = (KEYCLOAK_DIR / "keycloak.yaml").read_text().replace("PROJECT_PLACEHOLDER", PROJECT)
    assert "PLACEHOLDER" not in text
    return yaml.safe_load(text)["items"]


def one(docs: list[dict], kind: str, name: str) -> dict:
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def args_of(container: dict) -> dict[str, str]:
    return dict(a[2:].split("=", 1) for a in container["args"] if a.startswith("--") and "=" in a)


@pytest.fixture(params=["", "kc"], ids=["staging", "second"])
def instance(request) -> str:
    return request.param


@pytest.fixture
def name(instance: str) -> str:
    return "wizard-v2" if not instance else f"wizard-v2-{instance}"


def test_the_signin_route_keeps_the_stacks_route_and_leads_to_its_proxy(
    instance: str, name: str
) -> None:
    plain = one(render("route.yaml", instance), "Route", f"{name}-web")
    signin = one(render("route-signin.yaml", instance), "Route", f"{name}-web")
    # Same Route object (name, host, annotations), so applying it switches the
    # stack's address over instead of creating a second one.
    assert signin["metadata"] == plain["metadata"]
    assert signin["spec"]["tls"] == plain["spec"]["tls"]
    assert signin["spec"]["to"]["name"] == f"{name}-signin"
    proxy = render("signin-proxy.yaml", instance)
    service = one(proxy, "Service", f"{name}-signin")
    assert signin["spec"]["port"]["targetPort"] == service["spec"]["ports"][0]["targetPort"]


def test_the_route_lets_only_the_address_decide_which_pages_are_open(
    instance: str, name: str
) -> None:
    route = one(render("route-signin.yaml", instance), "Route", f"{name}-web")
    assert {"name": "X-Forwarded-Uri", "action": {"type": "Delete"}} in route["spec"][
        "httpHeaders"
    ]["actions"]["request"]


def test_every_sign_in_page_links_to_the_privacy_notice() -> None:
    login = KEYCLOAK_DIR / "theme" / "gaik" / "login"
    env = one(keycloak_docs(), "Deployment", "gaik-keycloak")["spec"]["template"]["spec"][
        "containers"
    ][0]["env"]
    url = next(e["value"] for e in env if e["name"] == "GAIK_PRIVACY_URL")
    assert url == f"https://wizard-v2-web-{PROJECT}.2.rahtiapp.fi/privacy"
    assert "gaikPrivacyUrl=${env.GAIK_PRIVACY_URL:}" in (login / "theme.properties").read_text()
    footer = (login / "footer.ftl").read_text()
    assert "properties.gaikPrivacyUrl" in footer and 'msg("gaikPrivacy")' in footer
    for locale in ("fi", "en"):
        assert "gaikPrivacy=" in (login / "messages" / f"messages_{locale}.properties").read_text()


def test_the_proxy_forwards_to_this_stacks_web_app_only(instance: str, name: str) -> None:
    deployment = one(render("signin-proxy.yaml", instance), "Deployment", f"{name}-signin")
    args = args_of(deployment["spec"]["template"]["spec"]["containers"][0])
    assert args["upstream"] == f"http://{name}-web:3000"
    assert args["cookie-name"] == f"_{name}_signin"


def test_the_proxy_admits_only_approved_users_and_forwards_their_token(
    instance: str, name: str
) -> None:
    container = one(render("signin-proxy.yaml", instance), "Deployment", f"{name}-signin")["spec"][
        "template"
    ]["spec"]["containers"][0]
    args = args_of(container)
    assert args["allowed-group"] == "wizard-user"
    assert args["pass-access-token"] == "true"
    assert args["cookie-secure"] == "true"
    assert args["code-challenge-method"] == "S256"
    # The access token lives 15 minutes (realm-gaik.json); the proxy renews it
    # before the web app would see an expired one.
    assert args["cookie-refresh"].endswith("m") and int(args["cookie-refresh"][:-1]) < 15
    secrets = {e["name"]: e["valueFrom"]["secretKeyRef"]["name"] for e in container["env"]}
    assert set(secrets.values()) == {f"{name}-signin"}


def test_the_privacy_notice_opens_without_signing_in_and_nothing_else_does() -> None:
    container = one(render("signin-proxy.yaml", ""), "Deployment", "wizard-v2-signin")["spec"][
        "template"
    ]["spec"]["containers"][0]
    rules = [a.split("=", 1)[1] for a in container["args"] if a.startswith("--skip-auth-route=")]

    def is_open(method: str, path: str) -> bool:
        # As oauth2-proxy reads a rule: "METHOD=regex", or a regex for any method.
        for rule in rules:
            wanted, _, regex = rule.rpartition("=")
            if wanted in ("", method) and re.search(regex, path):
                return True
        return False

    assert is_open("GET", "/privacy")
    assert is_open("POST", "/privacy")  # the language switch
    for path in (
        "/.well-known/security.txt",
        "/_next/static/chunks/08--u0ek3kpfp.js",
        "/_next/static/media/font-s.p.0a1b.woff2",
        "/flags/fi.svg",
        "/icon.svg",
    ):
        assert is_open("GET", path), path
        assert not is_open("POST", path), path
    for path in (
        "/",
        "/privacy/other",
        "/privacy-policy",
        "/settings",
        "/sessions/1",
        "/api/sessions",
        "/api/privacy",
        "/_next/static/../../api/sessions",
        "/_next/static/chunks/../../../api/sessions",
        "/_next/image",
        "/flags/../api/sessions.svg",
    ):
        assert not is_open("GET", path), path


def _csrf_args(args: list[str]) -> dict[str, str]:
    return dict(a[2:].split("=", 1) for a in args if a.startswith("--cookie-csrf"))


def test_a_sign_in_page_left_open_or_a_second_tab_does_not_fail_the_first_try(
    instance: str, name: str
) -> None:
    """With one shared CSRF cookie kept 15 minutes, the first try failed now and then."""
    stack = one(render("signin-proxy.yaml", instance), "Deployment", f"{name}-signin")
    mlflow = one(aiops_docs("mlflow-signin.yaml"), "Deployment", "mlflow-signin")
    for deployment in (stack, mlflow):
        args = _csrf_args(deployment["spec"]["template"]["spec"]["containers"][0]["args"])
        assert args["cookie-csrf-per-request"] == "true"
        # A limit keeps many started sign-ins from growing the request headers.
        assert 1 <= int(args["cookie-csrf-per-request-limit"]) <= 20
        # Longer than Keycloak's login form (30 minutes by default) plus a second factor.
        assert args["cookie-csrf-expire"].endswith("m")
        assert int(args["cookie-csrf-expire"][:-1]) >= 45


def test_grafanas_sign_in_state_outlasts_a_sign_in_page_left_open() -> None:
    """Grafana keeps its sign-in state 10 minutes by default; the first try failed after that."""
    patch = aiops_docs("patch-grafana-oidc.yaml")[0]
    env = {
        e["name"]: e.get("value") for e in patch["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert int(env["GF_AUTH_OAUTH_STATE_COOKIE_MAX_AGE"]) >= 45 * 60


def test_the_proxy_waits_as_long_as_the_route_for_a_streamed_reply(
    instance: str, name: str
) -> None:
    route = one(render("route-signin.yaml", instance), "Route", f"{name}-web")
    container = one(render("signin-proxy.yaml", instance), "Deployment", f"{name}-signin")["spec"][
        "template"
    ]["spec"]["containers"][0]
    assert (
        args_of(container)["upstream-timeout"]
        == route["metadata"]["annotations"]["haproxy.router.openshift.io/timeout"]
    )


def test_the_proxy_and_the_web_app_name_the_keycloak_that_issues_the_tokens(
    instance: str, name: str
) -> None:
    keycloak = one(keycloak_docs(), "Deployment", "gaik-keycloak")["spec"]["template"]["spec"][
        "containers"
    ][0]
    kc_host = next(e["value"] for e in keycloak["env"] if e["name"] == "KC_HOSTNAME")
    issuer = f"{kc_host}/realms/gaik"
    container = one(render("signin-proxy.yaml", instance), "Deployment", f"{name}-signin")["spec"][
        "template"
    ]["spec"]["containers"][0]
    assert args_of(container)["oidc-issuer-url"] == issuer
    # deploy.sh sets the web app's issuer from the same host.
    script = OPENSHIFT_DEPLOY.read_text()
    assert 'KEYCLOAK_HOST="gaik-keycloak-${PROJECT}.2.rahtiapp.fi"' in script
    assert kc_host == f"https://gaik-keycloak-{PROJECT}.2.rahtiapp.fi"
    assert '"WIZARD_OIDC_CLIENT_ID=$NAME"' in script


def test_images_are_pinned() -> None:
    images = [
        c["image"]
        for d in keycloak_docs() + render("signin-proxy.yaml", "kc")
        if d["kind"] == "Deployment"
        for c in d["spec"]["template"]["spec"]["containers"]
    ]
    for image in images:
        assert re.search(r":[\w.-]+$", image) and not image.endswith(":latest"), image


def test_keycloak_publishes_only_its_http_port() -> None:
    route = one(keycloak_docs(), "Route", "gaik-keycloak")
    assert route["spec"]["port"]["targetPort"] == "http"
    assert route["spec"]["tls"]["insecureEdgeTerminationPolicy"] == "Redirect"


def test_the_realm_lets_nobody_in_before_an_admin_approves() -> None:
    realm = json.loads((KEYCLOAK_DIR / "realm-gaik.json").read_text())
    assert realm["registrationAllowed"] is False
    assert realm["defaultGroups"] == ["/pending"]
    assert {g["name"] for g in realm["groups"]} >= {"pending", "wizard-user", "admin"}
    assert realm["bruteForceProtected"] is True
    assert realm["accessTokenLifespan"] == 15 * 60
    # A realm file that lists client scopes replaces Keycloak's default ones
    # (profile, email ...); the groups scope is added by deploy.sh setup.
    assert "clientScopes" not in realm and "defaultDefaultClientScopes" not in realm


def test_the_keycloak_script_prints_no_secret() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    # Secrets reach the pod on stdin or from its own environment, never as an
    # echoed value. The one exception is add-users writing temporary passwords
    # to its owner-only file ("$out", made under umask 077), not the terminal.
    assert '( umask 077; : > "$out" )' in script
    for line in script.splitlines():
        if re.search(r"\becho\b", line) and re.search(
            r"\$\{?(secret|pw|GOOGLE_CLIENT_SECRET)\b", line
        ):
            assert line.rstrip().endswith('>> "$out"'), line


def test_keycloak_mounts_every_file_of_the_gaik_theme() -> None:
    keycloak = one(keycloak_docs(), "Deployment", "gaik-keycloak")["spec"]["template"]["spec"]
    items = next(v for v in keycloak["volumes"] if v["name"] == "theme")["configMap"]["items"]
    theme_dir = KEYCLOAK_DIR / "theme" / "gaik"
    files = {str(p.relative_to(theme_dir)) for p in theme_dir.rglob("*") if p.is_file()}
    assert {i["path"] for i in items} == files
    # deploy.sh theme makes a key for each item.
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    for item in items:
        assert f"--from-file={item['key']}=" in script
    realm = json.loads((KEYCLOAK_DIR / "realm-gaik.json").read_text())
    assert realm["loginTheme"] == "gaik"
    assert "parent=keycloak.v2" in (theme_dir / "login" / "theme.properties").read_text()


def test_the_proxy_shows_the_gaik_page_from_this_stacks_templates(instance: str, name: str) -> None:
    deployment = one(render("signin-proxy.yaml", instance), "Deployment", f"{name}-signin")
    spec = deployment["spec"]["template"]["spec"]
    container = spec["containers"][0]
    assert args_of(container)["custom-templates-dir"] == "/templates"
    volume = next(v for v in spec["volumes"] if v["name"] == "templates")
    assert volume["configMap"]["name"] == f"{name}-signin-templates"
    assert any(m["mountPath"] == "/templates" for m in container["volumeMounts"])


def test_the_waiting_page_signs_out_at_keycloak() -> None:
    page = (DEPLOY_DIR / "openshift" / "signin-templates" / "error.html").read_text()
    # A user the proxy turned away has no proxy session; only Keycloak's own
    # logout lets them try another account. deploy.sh fills the address in.
    assert 'href="SIGN_OUT_URL_PLACEHOLDER"' in page
    assert "{{ if and (eq .StatusCode 403)" in page
    script = OPENSHIFT_DEPLOY.read_text()
    assert "SIGN_OUT_URL_PLACEHOLDER" in script and "$SIGNIN_DEPLOYMENT-templates" in script
    # The page loads nothing from elsewhere.
    assert not re.search(r"""(src|href)=["']https?://""", page)
    assert "@import" not in page and "<script" not in page


def test_the_nightly_clean_up_runs_as_the_maintenance_client() -> None:
    cron = yaml.safe_load((KEYCLOAK_DIR / "keycloak-maintenance.yaml").read_text())
    assert cron["kind"] == "CronJob" and cron["spec"]["concurrencyPolicy"] == "Forbid"
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert container["command"][-2:] == ["/scripts/prune-pending.sh", "30"]
    env = {e["name"]: e for e in container["env"]}
    assert env["KC_CLIENT_ID"]["value"] == "gaik-maintenance"
    # kcadm reads the secret from KC_CLI_CLIENT_SECRET; it is never an argument.
    assert (
        env["KC_CLI_CLIENT_SECRET"]["valueFrom"]["secretKeyRef"]["name"]
        == "gaik-keycloak-maintenance"
    )
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    keycloak_image = one(keycloak_docs(), "Deployment", "gaik-keycloak")["spec"]["template"][
        "spec"
    ]["containers"][0]["image"]
    assert container["image"] == keycloak_image


def test_the_nightly_backup_dumps_the_keycloak_database_with_its_own_image() -> None:
    docs = yaml.safe_load((KEYCLOAK_DIR / "keycloak-backup.yaml").read_text())["items"]
    cron = one(docs, "CronJob", "gaik-keycloak-backup")
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    container = pod["containers"][0]
    script = container["command"][-1]
    assert "pg_dump -h gaik-keycloak-db -d keycloak -Fc" in script
    # A dump counts only after it reads back. Old ones are pruned before the
    # dump, so a full volume does not fail every night, and the newest stay.
    assert script.index("pg_restore --list") < script.index('mv "$f.part" "$f"')
    assert script.index("--list-only --decrypt") < script.index('mv "$f.part" "$f"')
    assert script.index("-mtime +13 -delete") < script.index("pg_dump")
    assert script.index("pg_isready") < script.index("pg_dump")
    assert "keep=3" in script
    # The password comes from the database's Secret, never from an argument.
    env = {e["name"]: e for e in container["env"]}
    assert env["PGPASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == "gaik-keycloak-db"
    assert "PGPASSWORD" not in script
    assert container["resources"]["limits"] and container["resources"]["requests"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    db_image = one(keycloak_docs(), "Deployment", "gaik-keycloak-db")["spec"]["template"]["spec"][
        "containers"
    ][0]["image"]
    assert container["image"] == db_image
    claim = pod["volumes"][0]["persistentVolumeClaim"]["claimName"]
    assert claim == "gaik-keycloak-backup"
    assert one(docs, "PersistentVolumeClaim", claim)


def test_a_backup_reaches_its_volume_only_encrypted_for_the_public_key() -> None:
    docs = yaml.safe_load((KEYCLOAK_DIR / "keycloak-backup.yaml").read_text())["items"]
    pod = one(docs, "CronJob", "gaik-keycloak-backup")["spec"]["jobTemplate"]["spec"]["template"][
        "spec"
    ]
    container = pod["containers"][0]
    script = container["command"][-1]
    volumes = {v["name"]: v for v in pod["volumes"]}
    mounts = {m["mountPath"]: m["name"] for m in container["volumeMounts"]}
    # The plain dump is written to memory only; the volume gets the encrypted file.
    assert volumes[mounts["/work"]]["emptyDir"]["medium"] == "Memory"
    assert "plain=/work/keycloak.dump" in script
    assert 'pg_dump -h gaik-keycloak-db -d keycloak -Fc -f "$plain"' in script
    assert '--recipient-file "$key" --encrypt -o "$f.part" "$plain"' in script
    assert 'f="/backup/keycloak-$(date +%Y%m%d-%H%M%S).dump.gpg"' in script
    assert script.index("--encrypt") < script.index('rm -f "$plain"') < script.index("mv ")
    # Only the public key is mounted, from its own Secret; without a key that
    # can encrypt, the job stops before it dumps anything.
    key = volumes[mounts["/key"]]["secret"]
    assert key["secretName"] == "gaik-keycloak-backup-key"
    assert [i["key"] for i in key["items"]] == ["public-key.asc"]
    assert script.index("no usable encryption key") < script.index("pg_dump")
    assert "--import" not in script and "secret-key" not in script
    # Plain dumps from before encryption go only after an encrypted one is kept.
    assert script.index('mv "$f.part" "$f"') < script.index("rm -f /backup/keycloak-*.dump\n")
    # The memory limit leaves room for the dump held in memory.
    assert volumes[mounts["/work"]]["emptyDir"]["sizeLimit"] == "384Mi"
    assert container["resources"]["limits"]["memory"] == "768Mi"


def test_the_backup_key_command_takes_a_public_key_only() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    body = script[script.index("backup_key() {") : script.index("\nbackup() {")]
    assert "PRIVATE KEY" in body
    assert "--from-file=public-key.asc=" in body and "gaik-keycloak-backup-key" in body
    assert "$12 ~ /E/" in body
    backup = script[script.index("\nbackup() {") : script.index("\nbackups() {")]
    assert backup.index("gaik-keycloak-backup-key") < backup.index("oc apply")


def test_the_clean_up_deletes_only_pending_people_never_a_service_account() -> None:
    script = (KEYCLOAK_DIR / "prune-pending.sh").read_text()
    assert "service-account-*) continue" in script
    assert "--secret" not in script and "--password" not in script
    # Logs ids and counts, not addresses.
    assert "email" not in script.replace("emailVerified", "")
    # The Keycloak image has no awk.
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    assert not any(re.search(r"\bawk\b", line) for line in code)


DAY = 86400
WAITING = {"old-unconfirmed": (40, "false"), "old-confirmed": (40, "true"), "old-unknown": (40, "")}
WAITING |= {"new-unconfirmed": (5, "false"), "service-account-x": (40, "false")}


@pytest.mark.parametrize(
    ("setting", "gone"),
    [
        (None, {"old-unconfirmed", "old-confirmed", "old-unknown"}),
        ("off", {"old-unconfirmed", "old-confirmed", "old-unknown"}),
        ("on", {"old-unconfirmed"}),
        ("yes", None),
    ],
)
def test_the_clean_up_can_leave_accounts_with_a_confirmed_address(
    tmp_path: Path, setting: str | None, gone: set[str] | None
) -> None:
    """An app with its own approval (the demo) leaves its users in ``pending``."""
    now = time.time()
    rows = [f"{n},{n},{int((now - d * DAY) * 1000)},{v}" for n, (d, v) in WAITING.items()]
    (tmp_path / "members").write_text("\n".join(rows) + "\n")
    kcadm = tmp_path / "kcadm.sh"
    kcadm.write_text(
        f"""#!/bin/bash
case "$1 $2" in
    "get groups") echo "id-pending,pending" ;;
    "get groups/id-pending/members") cat {tmp_path}/members ;;
    delete*) echo "${{2#users/}}" >> {tmp_path}/deleted ;;
esac
"""
    )
    kcadm.chmod(0o755)
    script = (KEYCLOAK_DIR / "prune-pending.sh").read_text()
    env = {**os.environ, "KC_CLIENT_ID": "gaik-maintenance"}
    env.pop("KEEP_VERIFIED", None)
    if setting:
        env["KEEP_VERIFIED"] = setting
    done = subprocess.run(
        ["bash", "-c", script.replace("/opt/keycloak/bin/kcadm.sh", str(kcadm)), "prune", "30"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    deleted = tmp_path / "deleted"
    assert (done.returncode == 0) == (gone is not None), done.stderr
    assert (set(deleted.read_text().split()) if deleted.exists() else set()) == (gone or set())


def test_approvers_get_user_management_in_this_realm_only() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    grant = script.split("--gname admin --cclientid realm-management", 1)[1].split("\n\n", 1)[0]
    roles = set(re.findall(r"--rolename ([\w-]+)", grant))
    assert roles == {"view-users", "manage-users", "query-users", "query-groups"}
    assert "manage-realm" not in script and "realm-admin" not in script
    assert "adminEventsEnabled=true" in script and "adminEventsDetailsEnabled=false" in script
    # Admin passwords reach kcadm through KC_CLI_PASSWORD, not its arguments.
    assert '--password "$KC_BOOTSTRAP_ADMIN_PASSWORD"' not in script


# --- The AIOps stack (gaik-aiops, its own Rahti project) signs in at the same Keycloak ---

AIOPS_RAHTI = (
    DEPLOY_DIR.parents[1] / "gaik-aiops" / "deploy" / "k8s" / "stack" / "overlays" / "rahti"
)
KEYCLOAK_PUBLIC = "https://gaik-keycloak-gaik.2.rahtiapp.fi"


def aiops_docs(name: str) -> list[dict]:
    return [d for d in yaml.safe_load_all((AIOPS_RAHTI / name).read_text()) if d]


def test_mlflows_route_leads_to_the_sign_in_and_only_the_sign_in_is_open_to_the_router() -> None:
    route = one(aiops_docs("routes.yaml"), "Route", "mlflow")
    assert route["spec"]["to"]["name"] == "mlflow-signin"
    assert route["spec"]["port"]["targetPort"] == 4180
    policies = aiops_docs("networkpolicy-router.yaml")
    selected = {p["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] for p in policies}
    assert selected == {"grafana", "mlflow-signin"}
    kustomization = (AIOPS_RAHTI / "kustomization.yaml").read_text()
    assert (
        "- mlflow-signin.yaml" in kustomization
        and "- path: patch-grafana-oidc.yaml" in kustomization
    )


def test_mlflows_sign_in_admits_the_aiops_groups_at_the_gaik_keycloak() -> None:
    deployment = one(aiops_docs("mlflow-signin.yaml"), "Deployment", "mlflow-signin")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    args = container["args"]
    assert f"--oidc-issuer-url={KEYCLOAK_PUBLIC}/realms/gaik" in args
    assert "--upstream=http://mlflow-auth:8080" in args
    assert sorted(a for a in args if a.startswith("--allowed-group=")) == [
        "--allowed-group=aiops-admin",
        "--allowed-group=aiops-viewer",
    ]
    assert {e["valueFrom"]["secretKeyRef"]["name"] for e in container["env"]} == {
        "aiops-mlflow-signin"
    }
    keycloak = one(keycloak_docs(), "Deployment", "gaik-keycloak")["spec"]["template"]["spec"][
        "containers"
    ][0]
    kc_host = next(e["value"] for e in keycloak["env"] if e["name"] == "KC_HOSTNAME")
    assert kc_host.replace(PROJECT, "gaik") == KEYCLOAK_PUBLIC


def test_mlflow_still_cannot_delete_and_gets_none_of_the_sign_ins_headers() -> None:
    conf = (AIOPS_RAHTI / "mlflow-auth-nginx.conf").read_text()
    assert "auth_basic" not in conf
    assert "/delete[^/]*$" in conf and "$request_method = DELETE" in conf
    for header in (
        "Authorization",
        "X-Forwarded-Access-Token",
        "X-Forwarded-Email",
        "X-Forwarded-Groups",
        "Cookie",
    ):
        assert f'proxy_set_header {header} "";' in conf
    assert "htpasswd" not in (AIOPS_RAHTI / "mlflow-auth.yaml").read_text()


def test_grafana_maps_the_aiops_groups_and_refuses_everyone_else() -> None:
    patch = aiops_docs("patch-grafana-oidc.yaml")[0]
    env = {e["name"]: e for e in patch["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["GF_AUTH_GENERIC_OAUTH_ROLE_ATTRIBUTE_STRICT"]["value"] == "true"
    # Viewer for both groups only; the mapping raises aiops-admin in Main Org. alone.
    assert env["GF_AUTH_GENERIC_OAUTH_ROLE_ATTRIBUTE_PATH"]["value"].endswith("&& 'Viewer'")
    assert env["GF_AUTH_GENERIC_OAUTH_ORG_MAPPING"]["value"] == (
        "aiops-admin:1:Admin,aiops-admin:Security:Viewer,aiops-viewer:1:Viewer"
    )
    assert env["GF_AUTH_GENERIC_OAUTH_ALLOW_ASSIGN_GRAFANA_ADMIN"]["value"] == "false"
    for key in ("CLIENT_ID", "CLIENT_SECRET"):
        ref = env[f"GF_AUTH_GENERIC_OAUTH_{key}"]["valueFrom"]["secretKeyRef"]
        assert ref["name"] == "aiops-grafana-signin"
    for key in ("AUTH_URL", "TOKEN_URL", "API_URL"):
        assert env[f"GF_AUTH_GENERIC_OAUTH_{key}"]["value"].startswith(
            f"{KEYCLOAK_PUBLIC}/realms/gaik/"
        )
    realm = json.loads((KEYCLOAK_DIR / "realm-gaik.json").read_text())
    assert {"aiops-admin", "aiops-viewer"} <= {g["name"] for g in realm["groups"]}


def test_grafanas_sign_in_page_offers_only_sign_in_with_gaik() -> None:
    patch = aiops_docs("patch-grafana-oidc.yaml")[0]
    env = {e["name"]: e for e in patch["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["GF_AUTH_DISABLE_LOGIN_FORM"]["value"] == "true"
    # The local admin then has no sign-in page; the patch says how to get in without Keycloak
    # (the Rahti guide that said it lives outside the repository since wizard-v2-0.9.3).
    patch_text = (AIOPS_RAHTI / "patch-grafana-oidc.yaml").read_text()
    assert "GF_AUTH_DISABLE_LOGIN_FORM=false" in patch_text


def test_cpu_limits_stay_within_rahtis_ratio() -> None:
    # Rahti's LimitRange refuses a container whose CPU limit is more than 8 times its request (the
    # Keycloak database's pod was refused at 10). The AIOps project asks for 5 at most.
    def millicores(value: str) -> float:
        return float(value[:-1]) if value.endswith("m") else float(value) * 1000

    containers = [
        c
        for d in keycloak_docs()
        + render("signin-proxy.yaml", "kc")
        + aiops_docs("mlflow-signin.yaml")
        if d["kind"] == "Deployment"
        for c in d["spec"]["template"]["spec"]["containers"]
    ]
    cron = yaml.safe_load((KEYCLOAK_DIR / "keycloak-maintenance.yaml").read_text())
    containers += cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    for c in containers:
        r = c["resources"]
        assert (
            millicores(r["limits"]["cpu"]) <= 5 * millicores(r["requests"]["cpu"])
            or c["name"] == "keycloak"
        ), c["name"]
        assert millicores(r["limits"]["cpu"]) <= 8 * millicores(r["requests"]["cpu"]), c["name"]


def test_a_theme_change_reaches_browsers_within_the_hour() -> None:
    keycloak = one(keycloak_docs(), "Deployment", "gaik-keycloak")["spec"]["template"]["spec"][
        "containers"
    ][0]
    env = {e["name"]: e.get("value") for e in keycloak["env"]}
    assert env["KC_SPI_THEME__STATIC_MAX_AGE"] == "3600"


def test_the_proxies_fix_their_callback_and_trust_forwarded_headers_from_the_cluster_only(
    instance: str, name: str
) -> None:
    wizard = one(render("signin-proxy.yaml", instance), "Deployment", f"{name}-signin")
    mlflow = one(aiops_docs("mlflow-signin.yaml"), "Deployment", "mlflow-signin")
    expected = {
        id(wizard): f"https://{name}-web-{PROJECT}.2.rahtiapp.fi/oauth2/callback",
        id(mlflow): "https://mlflow-gaik-aiops.2.rahtiapp.fi/oauth2/callback",
    }
    for deployment in (wizard, mlflow):
        args = args_of(deployment["spec"]["template"]["spec"]["containers"][0])
        assert args["redirect-url"] == expected[id(deployment)]
        assert args["trusted-proxy-ip"] == "10.128.0.0/14"
    route = one(render("route-signin.yaml", instance), "Route", f"{name}-web")
    assert "host" not in route["spec"]  # the host Rahti assigns is the one the callback names


def test_mlflows_waiting_page_is_the_wizards_with_mlflows_sign_out() -> None:
    shared = (DEPLOY_DIR / "openshift" / "signin-templates" / "error.html").read_text()
    sign_out = (
        f"{KEYCLOAK_PUBLIC}/realms/gaik/protocol/openid-connect/logout?client_id=aiops-mlflow"
        "&amp;post_logout_redirect_uri=https%3A%2F%2Fmlflow-gaik-aiops.2.rahtiapp.fi%2F"
    )
    assert (AIOPS_RAHTI / "mlflow-signin-error.html").read_text() == shared.replace(
        "SIGN_OUT_URL_PLACEHOLDER", sign_out
    )
    container = one(aiops_docs("mlflow-signin.yaml"), "Deployment", "mlflow-signin")["spec"][
        "template"
    ]["spec"]["containers"][0]
    assert "--custom-templates-dir=/templates" in container["args"]
    assert "mlflow-signin-templates" in (AIOPS_RAHTI / "kustomization.yaml").read_text()


def test_a_sign_in_stacks_web_app_is_applied_with_its_sign_in_settings() -> None:
    script = OPENSHIFT_DEPLOY.read_text()
    # One rollout, never in dev-login mode behind the proxy, without the dev account list.
    assert 'oc set env --local -f - "${env[@]}" -o yaml' in script
    assert "WIZARD_DEV_USERS-" in script
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    assert not any(
        re.search(r"^\s*mapfile\b|[;&|]\s*mapfile\b|\bmapfile -t", line) for line in code
    )


def test_keycloak_asks_everyone_for_a_second_factor_and_records_sign_ins() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    assert (
        "authentication/required-actions/CONFIGURE_TOTP" in script
        and "defaultAction=true" in script
    )
    assert """echo '["UPDATE_PASSWORD","CONFIGURE_TOTP"]'""" in script
    assert "require_totp_for_existing" in script
    # A Google sign-in skips the browser flow; the post-broker flow asks for the second factor.
    assert 'postBrokerLoginFlowAlias="gaik post broker otp"' in script and "auth-otp-form" in script
    assert "eventsEnabled=true" in script and "eventsExpiration=2592000" in script
    assert "realms/master -s bruteForceProtected=true" in script


def test_keycloaks_maintainers_sign_in_at_the_consoles_own_address() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    assert "CONFIGURE_TOTP -r master -s enabled=true -s defaultAction=true" in script
    # Set on every run, so an address that was taken away is cleared as well.
    assert '"attributes.frontendUrl=${KC_HOSTNAME_ADMIN:-}"' in script


# Stands in for oc: answers the script's kcadm reads and writes down every call. A list
# comes in two parts with a pause between them, as it can from a real pod.
FAKE_OC = """#!{python}
import json, os, sys, time
args = sys.argv[1:]
script = "exec" in args and "-i" in args[: args.index("--")]
if script or args[:1] == ["apply"] and args[-1] == "-":
    sys.stdin.read()
if "printenv" in args:
    print("Admin")
if args[:3] == ["get", "secret", "gaik-keycloak-mail"]:
    sys.exit(0 if os.environ.get("MAIL") else 1)
if args[:3] == ["get", "configmap", "gaik-keycloak-scripts"]:
    print(os.environ.get("KEPT_VERIFIED", ""), end="")
if args[:3] == ["create", "configmap", "gaik-keycloak-scripts"]:
    with open(os.environ["CALLS"], "a") as log:
        log.write(json.dumps(["scripts", *args]) + "\\n")
if "kcadm" not in args or script:
    sys.exit()
call = args[args.index("kcadm") + 1 :]
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps(call) + "\\n")
realm = call[call.index("-r") + 1] if "-r" in call else ""
if call[:2] == ["create", "users"]:
    print("id-new")
if call[0] != "get":
    sys.exit()
def two_parts(first, rest):
    print(first, flush=True)
    time.sleep(0.2)
    print(rest, flush=True)
def user(name, *actions):
    return {{"id": "id-" + name, "username": name, "requiredActions": list(actions)}}
def invited(name, days, **more):
    sent = {{}} if days is None else {{"invited": [str(int(time.time() - days * 86400 - 60))]}}
    return {{**user(name, "UPDATE_PASSWORD"), "email": name + "@example.org", "attributes": sent, **more}}
PEOPLE = [invited("waiting", 8), invited("waiting-new", 1), invited("waiting-unsent", None),
          invited("with-password", 9), invited("in-use", 9, requiredActions=[]),
          invited("signed-up", None, requiredActions=[]),
          invited("unverified", None, requiredActions=[])]
env_mail = os.environ.get("MAIL")
if call[1] == "realms/gaik" and "browserFlow" in call:
    print("gaik browser")
elif call[1] == "realms/gaik":
    print(json.dumps({{"attributes": {{"gaikSecondFactor": os.environ.get("KEPT")}}}}))
elif call[1] == "roles":
    print("mfa-required")
elif call[1] == "groups" and "max=1000" in call:
    two_parts("id-pending,pending", "id-wizard-user,wizard-user")
elif call[1] == "users" and "id,email" in call:
    for one in PEOPLE:
        print(one["id"] + "," + one["email"])
elif call[1] == "users" and "id,email,requiredActions,attributes(*)" in call:
    print(json.dumps(PEOPLE))
elif call[1] == "groups/id-pending/members":
    two_parts("id-signed-up,true", "id-unverified,false")
elif call[1] == "clients" and "baseUrl" in call:
    print("https://app.example.org")
elif call[1] == "client-scopes":
    two_parts("groups", "email")
elif call[1] == "clients":
    print("" if os.environ.get("NO_CLIENT") else "id-client")
elif call[1] == "users/profile":
    print('{{"attributes": [{{"name": "invited"}}]}}' if env_mail else "{{}}")
elif call[1].endswith("/credentials"):
    if "id-waiting" not in call[1] and "id-new" not in call[1]:
        two_parts("otp" if "with-app" in call[1] else "password", "password")
elif call[1] == "groups":
    print("id-group," + call[call.index("-q") + 1].split("=")[1])
elif call[1] == "users" and "max=10000" in call:
    print(json.dumps([
        user("admin"), user(realm + "-without"), user(realm + "-with-app"),
        user(realm + "-asked", "CONFIGURE_TOTP"), user("service-account-x"),
    ]))
elif call[1] == "users":
    print("id-service-account")
"""


def keycloak_calls(tmp_path: Path, *command: str, status: int = 0, **env: str) -> list[list[str]]:
    """What ``deploy.sh <command>`` asks of a Keycloak that is set up already."""
    fake = tmp_path / "oc"
    fake.write_text(FAKE_OC.format(python=sys.executable))
    fake.chmod(0o755)
    log = tmp_path / "calls"
    done = subprocess.run(
        ["bash", str(KEYCLOAK_DIR / "deploy.sh"), *command],
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "PROJECT": PROJECT,
            "CALLS": str(log),
            **env,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == status, done.stdout + done.stderr
    return [json.loads(line) for line in log.read_text().splitlines()]


def test_setup_runs_again_without_creating_what_is_there(tmp_path: Path) -> None:
    calls = keycloak_calls(tmp_path, "setup")
    assert [call for call in calls if call[0] == "create"] == []


@pytest.mark.parametrize(
    ("env", "kept"),
    [
        ({}, "off"),
        ({"KEEP_VERIFIED": "on"}, "on"),
        # Set up again without the setting, the earlier choice stays.
        ({"KEPT_VERIFIED": "on"}, "on"),
        ({"KEPT_VERIFIED": "on", "KEEP_VERIFIED": "off"}, "off"),
    ],
)
def test_setup_keeps_the_choice_about_confirmed_addresses(
    tmp_path: Path, env: dict[str, str], kept: str
) -> None:
    calls = keycloak_calls(tmp_path, "setup", **env)
    (scripts,) = [call for call in calls if call[0] == "scripts"]
    assert f"--from-literal=keep-verified={kept}" in scripts
    cron = yaml.safe_load((KEYCLOAK_DIR / "keycloak-maintenance.yaml").read_text())
    container = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    (setting,) = [e for e in container["env"] if e["name"] == "KEEP_VERIFIED"]
    assert setting["valueFrom"]["configMapKeyRef"]["key"] == "keep-verified"


@pytest.mark.parametrize(
    ("callback", "redirect", "pkce"),
    [
        ([], "https://demo.example.org/oauth2/callback", True),
        (["https://auth.example.org/callback"], "https://auth.example.org/callback", False),
    ],
)
def test_an_app_can_sign_in_through_another_service(
    tmp_path: Path, callback: list[str], redirect: str, pkce: bool
) -> None:
    command = ("add-client", "gaik-demo", "https://demo.example.org/", *callback)
    (made,) = [c for c in keycloak_calls(tmp_path, *command, NO_CLIENT="1") if c[0] == "create"]
    assert f'redirectUris=["{redirect}"]' in made
    # Signing out returns to the app in both cases.
    assert 'attributes."post.logout.redirect.uris"=https://demo.example.org/*' in made
    assert any("pkce" in part for part in made) is pkce


def test_a_callback_without_https_is_refused(tmp_path: Path) -> None:
    (tmp_path / "calls").touch()
    command = ("add-client", "gaik-demo", "https://demo.example.org", "http://auth.example.org/cb")
    assert keycloak_calls(tmp_path, *command, status=1) == []


def test_setup_asks_existing_accounts_for_a_second_factor_but_not_the_first_admin(
    tmp_path: Path,
) -> None:
    calls = keycloak_calls(tmp_path, "setup")
    asked = {
        (call[call.index("-r") + 1], call[1])
        for call in calls
        if call[0] == "update" and call[-1] == 'requiredActions=["CONFIGURE_TOTP"]'
    }
    # Another realm's account named admin is a person like any other.
    assert asked == {
        ("gaik", "users/id-admin"),
        ("gaik", "users/id-gaik-without"),
        ("master", "users/id-master-without"),
    }


def _second_factor_calls(calls: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    default = [
        call[-1]
        for call in calls
        if call[1] == "authentication/required-actions/CONFIGURE_TOTP" and "gaik" in call
    ]
    people = [call for call in calls if call[0] == "update" and call[1].startswith("users/")]
    return default, [call for call in people if "gaik" in call]


def test_a_second_factor_for_admins_only_is_a_choice_that_setup_keeps(tmp_path: Path) -> None:
    for env in ({"SECOND_FACTOR": "admins"}, {"KEPT": "admins"}):
        folder = tmp_path / "-".join(env)
        folder.mkdir()
        calls = keycloak_calls(folder, "setup", **env)
        default, people = _second_factor_calls(calls)
        assert default == ["defaultAction=false"]
        # Only the account that was asked and has not set one up is changed.
        assert [(call[1], call[-1]) for call in people] == [
            ("users/id-gaik-asked", "requiredActions=[]")
        ]
        assert ["attributes.gaikSecondFactor=admins"] == [
            arg for call in calls for arg in call if arg.startswith("attributes.gaikSecondFactor")
        ]
    # Going back to everyone takes the variable; without either it is everyone.
    folder = tmp_path / "back"
    folder.mkdir()
    default, _ = _second_factor_calls(
        keycloak_calls(folder, "setup", SECOND_FACTOR="all", KEPT="admins")
    )
    assert default == ["defaultAction=true"]


def test_the_admin_groups_always_need_a_second_factor(tmp_path: Path) -> None:
    for choice in ("all", "admins"):
        folder = tmp_path / choice
        folder.mkdir()
        calls = keycloak_calls(folder, "setup", SECOND_FACTOR=choice)
        groups = {
            call[call.index("--gname") + 1]
            for call in calls
            if "--gname" in call and "mfa-required" in call
        }
        assert groups == {"admin", "wizard-admin", "aiops-admin"}
    # The sign-in asks a member of them who has none; it is in use only once it is whole.
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    flow = script.split("signin_flow() {", 1)[1].split("\n}\n", 1)[0]
    assert '"condUserRole":"mfa-required"' in flow and '"check_result":"not-executed"' in flow
    assert flow.rstrip().endswith('kcadm update "realms/$REALM" -s browserFlow="$flow"')


def _links(calls: list[list[str]]) -> list[str]:
    return [
        call[1].split("/")[1]
        for call in calls
        if call[0] == "update" and call[1].endswith("/execute-actions-email")
    ]


def test_an_invitation_makes_an_approved_account_whose_address_the_link_proves(
    tmp_path: Path,
) -> None:
    people = tmp_path / "people.txt"
    people.write_text(
        "Ada@Example.org\nada@example.org # twice\nwaiting@example.org\n\n"
        "in-use@example.org\nwith-password@example.org\nunverified@example.org"
    )
    # One of them has signed up without showing that the address is theirs.
    calls = keycloak_calls(tmp_path, "invite", str(people), MAIL="1", status=1)
    (made,) = [call for call in calls if call[0] == "create"]
    assert {
        "email=ada@example.org",
        "emailVerified=false",
        'requiredActions=["UPDATE_PASSWORD","CONFIGURE_TOTP"]',
        'groups=["/wizard-user"]',
    } <= set(made)
    # Every new account lands in pending as well, where the clean-up would delete it.
    assert [call[1] for call in calls if call[0] == "delete"] == ["users/id-new/groups/id-pending"]
    # An account in use gets no link that sets its password.
    assert _links(calls) == ["id-new", "id-waiting"]
    link = next(call for call in calls if call[1] == "users/id-new/execute-actions-email")
    assert "client_id=wizard-v2" in link and "lifespan=1209600" in link
    assert link[-1] == '["VERIFY_EMAIL","UPDATE_PASSWORD"]'


def test_an_invitation_approves_someone_who_has_signed_up(tmp_path: Path) -> None:
    calls = keycloak_calls(tmp_path, "invite", "signed-up@example.org", MAIL="1")
    assert [call for call in calls if call[0] == "create"] == []
    assert "users/id-signed-up/groups/id-group" in [call[1] for call in calls]
    # They have a password already, so no link that sets one.
    assert _links(calls) == []


def test_people_get_a_token_only_through_the_sign_in_pages(tmp_path: Path) -> None:
    calls = keycloak_calls(tmp_path, "setup")
    assert [
        "update",
        "clients/id-client",
        "-r",
        "gaik",
        "-s",
        "directAccessGrantsEnabled=false",
    ] in [call[:6] for call in calls]


def test_the_default_role_needs_a_second_factor_only_when_everyone_does(tmp_path: Path) -> None:
    for choice, verb in (("all", "add-roles"), ("admins", "remove-roles")):
        folder = tmp_path / choice
        folder.mkdir()
        calls = keycloak_calls(folder, "setup", SECOND_FACTOR=choice)
        assert [call[0] for call in calls if "default-roles-gaik" in call] == [verb]


def test_accounts_can_be_made_without_a_mail(tmp_path: Path) -> None:
    calls = keycloak_calls(tmp_path, "invite", "ada@example.org", "--no-mail")
    assert [call[1] for call in calls if call[0] == "create"] == ["users"]
    assert _links(calls) == []


def test_a_reminder_goes_to_those_who_have_waited_and_have_no_password(tmp_path: Path) -> None:
    assert _links(keycloak_calls(tmp_path, "remind", MAIL="1")) == ["id-waiting"]
    dry = tmp_path / "dry"
    dry.mkdir()
    assert _links(keycloak_calls(dry, "remind", "--dry-run")) == []


def test_the_invitation_says_how_long_its_link_works() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    days = re.search(r"^INVITE_DAYS=(\d+);", script, re.M).group(1)
    for language in ("fi", "en"):
        file = KEYCLOAK_DIR / "theme" / "gaik" / "email" / "messages"
        text = (file / f"messages_{language}.properties").read_text()
        messages = dict(
            line.split("=", 1) for line in text.splitlines() if line and not line.startswith("#")
        )
        assert set(messages) == {
            "executeActionsSubject",
            "executeActionsBody",
            "executeActionsBodyHtml",
        }
        # Keycloak takes an apostrophe for a quote and then leaves {0}, the link, as it is.
        assert not any("'" in message for message in messages.values())
        for body in ("executeActionsBody", "executeActionsBodyHtml"):
            assert messages[body].count("{0}") == 2  # in both languages
            assert f"{days} päivää" in messages[body] and f"{days} days" in messages[body]


def test_a_password_reset_does_not_replace_the_second_factor() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    body = script.split("\nmail() {", 1)[1].split("\n}\n", 1)[0]
    assert '"Reset - Conditional OTP" \'{"requirement":"DISABLED"}\'' in body
    assert '"force-login":"true"' in body
    # Turned on only after both.
    assert body.index("force-login") < body.index("resetPasswordAllowed=true")


def test_the_mail_about_an_approval_keeps_the_mail_servers_password_out_of_arguments() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    pod = script.split("oc run ", 1)[1].split("\n}\n", 1)[0]
    assert "server" not in pod and "password" not in pod.lower()
    assert "sys.stdin.read()" in (KEYCLOAK_DIR / "tell-approved.py").read_text()


def test_the_keycloak_script_reads_a_list_before_it_looks_for_a_line() -> None:
    # With pipefail, grep -q at the end of a pipeline can miss a line that is there.
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    assert [line for line in code if re.search(r"\|\s*grep -\w*q", line)] == []


def test_the_guide_publishes_only_the_wizards_realm() -> None:
    guide = (DEPLOY_DIR / "INSTALL.md").read_text()
    step = guide.split("## 5. Start Keycloak", 1)[1].split("\n## ", 1)[0]
    ingress = yaml.safe_load(step.split("k apply -f - <<END\n", 1)[1].split("\nEND\n", 1)[0])
    paths = [p["path"] for rule in ingress["spec"]["rules"] for p in rule["http"]["paths"]]
    assert paths == ["/realms/gaik/", "/resources/"]
    # setup reads the console's address from the deployment, so it is set first.
    assert step.index("KC_HOSTNAME_ADMIN=") < step.index("deploy.sh setup")
    # The same order on OpenShift, where the address is set by hand after the scripts.
    openshift = guide.split("## On OpenShift, after the scripts", 1)[1].split("\n## ", 1)[0]
    assert openshift.index("KC_HOSTNAME_ADMIN") < openshift.index("deploy.sh setup")


def test_the_keycloak_script_signs_in_once_and_keeps_the_scripts_stdin() -> None:
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    assert script.count("KC_CLI_PASSWORD=") == 1
    # kcadm reads a password from stdin when it has one; the sign-in must not eat
    # the secret or JSON meant for the script after it.
    signin = script.split("KC_SIGNIN='", 1)[1].split("'\n", 1)[0]
    assert "</dev/null" in signin
    # Calls in one pipeline run at the same time: each has a file of its own for
    # its sign-in, and removes it (an exec would skip the trap).
    assert "cfg=/tmp/kcadm.$$.config" in signin
    assert 'trap "rm -f $cfg" EXIT' in signin
    assert 'exec "$k"' not in script
    # The Google client id is an argument, not spliced into the pod's script.
    assert "'\"$GOOGLE_CLIENT_ID\"'" not in script


def test_a_changed_stylesheet_gets_a_new_address() -> None:
    # Keycloak's theme file addresses do not change with their content, and a browser that fetched
    # the old stylesheet kept it (the sign-in card stayed squeezed after the fix). deploy.sh theme puts a
    # digest of the stylesheet in its address.
    script = (KEYCLOAK_DIR / "deploy.sh").read_text()
    theme_fn = script.split("theme() {", 1)[1].split("\n}\n", 1)[0]
    assert 'shasum -a 256 "$t/resources/css/gaik.css"' in theme_fn
    assert "s#css/gaik.css#css/gaik.css?v=$version#" in theme_fn
    assert '--from-file=theme.properties="$props"' in theme_fn
    props = (KEYCLOAK_DIR / "theme" / "gaik" / "login" / "theme.properties").read_text()
    assert "css/gaik.css" in props


def test_the_waiting_page_is_shown_only_for_an_account_outside_the_group() -> None:
    page = (DEPLOY_DIR / "openshift" / "signin-templates" / "error.html").read_text()
    # oauth2-proxy's 403 for an account outside --allowed-group carries its default message; a sign-in
    # that lost its CSRF cookie is a 403 too, and must not read as "awaiting approval".
    refused = (
        '(eq .StatusCode 403) (eq .Message "You do not have permission to access this resource.")'
    )
    assert page.count(refused) == 2  # title and body
    assert "{{ else if eq .StatusCode 403 }}" in page
    assert (
        "oc rollout restart"
        in OPENSHIFT_DEPLOY.read_text().split("deploy_signin() {", 1)[1].split("\n}\n", 1)[0]
    )
