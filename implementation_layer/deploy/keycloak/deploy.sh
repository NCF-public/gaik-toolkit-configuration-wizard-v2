#!/bin/bash
# =============================================================================
# GAIK Keycloak on Rahti: one sign-in for the GAIK apps (README.md here).
#
#   PROJECT=<project> ./deploy.sh up                     Keycloak + its database, realm gaik
#   PROJECT=<project> ./deploy.sh setup                  after up: groups claim, approvers, nightly clean-up
#   PROJECT=<project> ./deploy.sh theme                  update the sign-in pages' look, then restart Keycloak
#   PROJECT=<project> ./deploy.sh add-client <id> <url> [callback]
#                                                         register an app; Secret <id>-signin (in SECRET_NAMESPACE).
#                                                         The callback is a path, or a whole https address elsewhere
#   PROJECT=<project> ./deploy.sh add-google             "Sign in with Google" (GOOGLE_CLIENT_ID/SECRET from env)
#   PROJECT=<project> ./deploy.sh mail <from> <host> [port]
#                                                         the mail server for invitations and reset links
#   PROJECT=<project> ./deploy.sh invite <email|file> [--no-mail]
#                                                         accounts whose owner sets the password from a mailed link
#   PROJECT=<project> ./deploy.sh remind [days] [--dry-run]
#                                                         a new link to those mailed over [7] days ago and not in yet
#   PROJECT=<project> ./deploy.sh add-users <file>       accounts with a temporary password, one "email[,group]" per line
#   PROJECT=<project> ./deploy.sh approve <email>        pending -> wizard-user, and a mail about it
#   PROJECT=<project> ./deploy.sh join <email> <group>   add an account to one more group
#   PROJECT=<project> ./deploy.sh users                  list accounts and their groups
#   PROJECT=<project> ./deploy.sh prune-pending [days] [--dry-run]
#                                                         delete unapproved accounts now (nightly: 30 days)
#   PROJECT=<project> ./deploy.sh backup-key <file>      the public key the backups are encrypted for (Secret)
#   PROJECT=<project> ./deploy.sh backup                 nightly database backup (keycloak-backup.yaml); one now
#   PROJECT=<project> ./deploy.sh backups                the latest backup run and the dumps kept
#
# Secrets are generated here and never printed. Temporary passwords from
# add-users go to a file only the operator can read, not to the terminal.
# =============================================================================
set -euo pipefail

PROJECT="${PROJECT:?set PROJECT to the Rahti project, e.g. gaik}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REALM=gaik
KC=deployment/gaik-keycloak
KEYCLOAK_HOST="gaik-keycloak-${PROJECT}.2.rahtiapp.fi"
# How long the links in the mails work. The invitation's days are in its text too
# (theme/gaik/email).
INVITE_DAYS=14; VERIFY_DAYS=3; RESET_DAYS=1
# The app an invitation leads to once the password is set (add-client's id).
SIGNIN_CLIENT="${SIGNIN_CLIENT:-wizard-v2}"
# The groups whose members always sign in with a second factor.
ADMIN_GROUPS=(admin wizard-admin aiops-admin)
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'

random_secret() { python3 -c 'import base64,secrets;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'; }

ensure_secret() {  # <name> <key>=<value>...; created once, left alone afterwards
    local name="$1"; shift
    if oc get secret "$name" -n "$PROJECT" >/dev/null 2>&1; then return; fi
    local args=() kv
    for kv in "$@"; do args+=("--from-literal=$kv"); done
    oc create secret generic "$name" -n "$PROJECT" "${args[@]}" >/dev/null
    echo "Secret $name created."
}

# kcadm inside the Keycloak pod, signed in as the bootstrap admin from the pod's
# own environment, so no password passes through this script or its arguments.
# kcadm reads a password from stdin when it has one, so the sign-in gets
# /dev/null and the script after it keeps its stdin (a secret, a JSON body).
# The master admin signs in with a password grant, so it must not get a second
# factor; it is protected by its long random password and brute-force detection.
# Each call keeps its sign-in in a file of its own and removes it: two calls in one
# pipeline run at the same time, and with a shared file one reads what the other is
# still writing.
KC_SIGNIN='cfg=/tmp/kcadm.$$.config; k=/opt/keycloak/bin/kcadm.sh
trap "rm -f $cfg" EXIT
KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" "$k" config credentials --config "$cfg" --server http://localhost:8080 \
    --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" </dev/null >/dev/null 2>&1 \
    || { echo "kcadm sign-in failed (was the bootstrap admin password changed? see README)" >&2; exit 1; }'

kcadm() {
    oc exec -n "$PROJECT" "$KC" -- sh -c "$KC_SIGNIN"'
        "$k" "$@" --config "$cfg"' kcadm "$@"
}

# A short script run in the pod after the same sign-in ($k is kcadm.sh, $cfg its
# config). It gets this script's stdin and its arguments as $1...: a secret goes
# on stdin, other values as arguments, never spliced into the script text.
kcadm_script() {  # <script> [args...]
    local script="$1"; shift
    oc exec -i -n "$PROJECT" "$KC" -- sh -c "$KC_SIGNIN
$script" kcadm "$@"
}

# Is <line> one of the lines of <list>? The list is read into a variable first: at the
# end of a pipeline grep -q stops at its match, the command before it fails on the
# closed pipe, and with pipefail a line that is there looks like one that is not.
has_line() { grep -qxF -- "$2" <<<"$1"; }  # <list> <line>

up() {
    ensure_secret gaik-keycloak-db database-user=keycloak "database-password=$(random_secret)"
    ensure_secret gaik-keycloak-admin username=admin "password=$(random_secret)"
    oc create configmap gaik-keycloak-realm -n "$PROJECT" \
        --from-file=realm-gaik.json="$SCRIPT_DIR/realm-gaik.json" --dry-run=client -o yaml | oc apply -n "$PROJECT" -f -
    theme
    sed -e "s/PROJECT_PLACEHOLDER/$PROJECT/g" "$SCRIPT_DIR/keycloak.yaml" | oc apply -n "$PROJECT" -f -
    oc rollout status deployment/gaik-keycloak-db -n "$PROJECT" --timeout=300s
    oc rollout status deployment/gaik-keycloak -n "$PROJECT" --timeout=600s
    echo -e "${GREEN}Keycloak is up: https://$KEYCLOAK_HOST (admin password: Secret gaik-keycloak-admin)${NC}"
}

theme() {  # the sign-in pages' GAIK look (theme/gaik); keycloak.yaml maps the files
    local t="$SCRIPT_DIR/theme/gaik/login" version props
    # Keycloak serves theme files under an address that does not change with
    # their content, and a browser keeps what it fetched. The stylesheet's
    # address therefore carries a digest of its content (?v=...), so a changed
    # stylesheet is a new address and every browser fetches it at once.
    version=$(shasum -a 256 "$t/resources/css/gaik.css" | cut -c1-12)
    props="$(mktemp)"
    sed -e "s#css/gaik.css#css/gaik.css?v=$version#" "$t/theme.properties" > "$props"
    oc create configmap gaik-keycloak-theme -n "$PROJECT" \
        --from-file=theme.properties="$props" \
        --from-file=footer.ftl="$t/footer.ftl" \
        --from-file=gaik.css="$t/resources/css/gaik.css" \
        --from-file=gaik-wordmark.svg="$t/resources/img/gaik-wordmark.svg" \
        --from-file=messages_fi.properties="$t/messages/messages_fi.properties" \
        --from-file=messages_en.properties="$t/messages/messages_en.properties" \
        --from-file=email-theme.properties="$t/../email/theme.properties" \
        --from-file=email-messages_fi.properties="$t/../email/messages/messages_fi.properties" \
        --from-file=email-messages_en.properties="$t/../email/messages/messages_en.properties" \
        --dry-run=client -o yaml | oc apply -n "$PROJECT" -f -
    rm -f "$props"
}

setup() {
    # The groups claim (lib/proxy-auth.ts and oauth2-proxy --allowed-group read
    # it). Made here, not in the realm import: a realm file that lists client
    # scopes replaces Keycloak's default ones.
    local scopes
    scopes=$(kcadm get client-scopes -r "$REALM" --fields name --format csv --noquotes)
    if has_line "$scopes" groups; then
        echo "Client scope groups exists."
    else
        local id
        id=$(kcadm create client-scopes -r "$REALM" -i -s name=groups -s protocol=openid-connect \
            -s 'attributes."include.in.token.scope"=true' -s 'attributes."display.on.consent.screen"=false')
        kcadm create "client-scopes/$id/protocol-mappers/models" -r "$REALM" \
            -s name=groups -s protocol=openid-connect -s protocolMapper=oidc-group-membership-mapper \
            -s 'config."claim.name"=groups' -s 'config."full.path"=false' \
            -s 'config."access.token.claim"=true' -s 'config."id.token.claim"=true' \
            -s 'config."userinfo.token.claim"=true' >/dev/null
        kcadm update "realms/$REALM/default-default-client-scopes/$id" -r "$REALM" >/dev/null
        echo "Client scope groups created and made a default scope."
    fi
    # The apps need only the e-mail address. Keycloak's default user profile asks
    # every user for a first and last name at sign-in; collecting them would be
    # personal data with no use here, so the names are made optional.
    kcadm get users/profile -r "$REALM" | python3 -c '
import json, sys
profile = json.load(sys.stdin)
for attr in profile.get("attributes", []):
    if attr.get("name") in ("firstName", "lastName"):
        attr.pop("required", None)
# When the last invitation went out (seconds), for deploy.sh remind. Admins only.
if not any(a.get("name") == "invited" for a in profile.get("attributes", [])):
    profile.setdefault("attributes", []).append(
        {"name": "invited", "displayName": "Invited", "permissions": {"view": ["admin"], "edit": ["admin"]}})
print(json.dumps(profile))' | kcadm_script '
        cat > /tmp/profile-optional.json
        "$k" update users/profile --config "$cfg" -r "$1" -f /tmp/profile-optional.json >/dev/null
        rm -f /tmp/profile-optional.json' "$REALM"
    echo "First and last name are optional."

    # Sign-ins, failed sign-ins and second-factor changes, kept 30 days: who
    # signed in when, for the audit trail (the apps behind the proxy see no
    # sign-in of their own).
    kcadm update "realms/$REALM" -s eventsEnabled=true -s eventsExpiration=2592000 \
        -s 'enabledEventTypes=["LOGIN","LOGIN_ERROR","LOGOUT","UPDATE_PASSWORD","RESET_PASSWORD","VERIFY_EMAIL","UPDATE_TOTP","REMOVE_TOTP","IDENTITY_PROVIDER_FIRST_LOGIN"]'
    echo "Sign-in events are recorded (30 days)."

    # A second factor: an authenticator app (TOTP). For everyone, unless this
    # installation has chosen SECOND_FACTOR=admins; the choice is kept in the realm, so
    # a later run without the variable does not change it. Every new account then sets
    # one up at its first sign-in, and existing accounts without one get the same step.
    local factor="${SECOND_FACTOR:-$(second_factor)}"
    case "$factor" in all|admins) ;; *) echo -e "${RED}SECOND_FACTOR is all or admins${NC}"; exit 1 ;; esac
    if [ "$factor" = all ]; then
        kcadm update authentication/required-actions/CONFIGURE_TOTP -r "$REALM" -s enabled=true -s defaultAction=true
        require_totp_for_existing "$REALM"
        echo "Every account signs in with a second factor."
    else
        kcadm update authentication/required-actions/CONFIGURE_TOTP -r "$REALM" -s enabled=true -s defaultAction=false
        drop_totp_request
    fi
    kcadm update "realms/$REALM" -s "attributes.gaikSecondFactor=$factor"

    # The master realm (the bootstrap admin) slows down guessing as well.
    kcadm update realms/master -s bruteForceProtected=true -s failureFactor=5 -s waitIncrementSeconds=60 \
        -s maxFailureWaitSeconds=900
    echo "Brute-force detection is on in realm master."
    # The same second factor in realm master, for new accounts and for those that are
    # there. Only the bootstrap admin is left without one: this script signs in as it.
    local first_admin
    first_admin=$(oc exec -n "$PROJECT" "$KC" -- printenv KC_BOOTSTRAP_ADMIN_USERNAME)
    kcadm update authentication/required-actions/CONFIGURE_TOTP -r master -s enabled=true -s defaultAction=true
    require_totp_for_existing master "${first_admin:?the pod names no first admin}"
    echo "Every account in realm master but the first admin signs in with a second factor."
    # Where the console has an address of its own, realm master signs in there too,
    # so the public address need not publish /realms/master/.
    # Empty clears the address, when the console has none any more.
    kcadm_script '
        "$k" update realms/master --config "$cfg" -s "attributes.frontendUrl=${KC_HOSTNAME_ADMIN:-}" || exit 1
        if [ -n "${KC_HOSTNAME_ADMIN:-}" ]; then
            echo "Realm master signs in at the admin console'"'"'s own address."
        else
            echo "Realm master signs in at the public address: KC_HOSTNAME_ADMIN is not set (see README)."
        fi' </dev/null

    # Groups added after a realm was first imported (the import runs once).
    local g
    for g in pending wizard-user wizard-admin demo-user admin aiops-admin aiops-viewer; do
        if [ -z "$(group_id "$g")" ]; then
            kcadm create groups -r "$REALM" -s name="$g" >/dev/null
            echo "Group $g created."
        fi
    done

    # Needs the groups. A member of the admin groups cannot sign in without a second factor.
    signin_flow "$factor"
    echo "Members of ${ADMIN_GROUPS[*]} always sign in with a second factor$([ "$factor" = all ] || echo '; for others it is optional')."

    # Approvers: members of the realm's group admin may view and manage users
    # (approve, disable, delete) in realm gaik and nowhere else, in the console
    # at /admin/gaik/console with their own account. The master admin is then
    # needed only to repair Keycloak itself.
    kcadm add-roles -r "$REALM" --gname admin --cclientid realm-management \
        --rolename view-users --rolename manage-users --rolename query-users --rolename query-groups
    echo "Group admin may view and manage users of realm $REALM."
    # Who changed what in the realm, kept 90 days; without the changed objects'
    # contents, which would copy personal data into the log.
    kcadm update "realms/$REALM" -s adminEventsEnabled=true -s adminEventsDetailsEnabled=false \
        -s 'attributes."adminEventsExpiration"=7776000'
    echo "Admin events are recorded (90 days)."

    # The nightly clean-up's own client: a service account that may only view
    # and manage users here (keycloak-maintenance.yaml).
    local maintenance
    maintenance=$(kcadm get clients -r "$REALM" -q clientId=gaik-maintenance --fields id --format csv --noquotes)
    if [ -z "$maintenance" ]; then
        kcadm create clients -r "$REALM" -s clientId=gaik-maintenance -s enabled=true -s protocol=openid-connect \
            -s publicClient=false -s serviceAccountsEnabled=true -s standardFlowEnabled=false \
            -s directAccessGrantsEnabled=false -s implicitFlowEnabled=false >/dev/null
        echo "Client gaik-maintenance created."
    fi
    kcadm add-roles -r "$REALM" --uusername service-account-gaik-maintenance --cclientid realm-management \
        --rolename view-users --rolename manage-users --rolename query-groups
    # Keycloak put the service account in the default group pending; it is not
    # a person waiting for approval.
    local sa pending
    sa=$(kcadm get users -r "$REALM" -q username=service-account-gaik-maintenance -q exact=true --fields id --format csv --noquotes | head -1)
    pending=$(group_id pending)
    if [ -n "$sa" ] && [ -n "$pending" ]; then
        kcadm delete "users/$sa/groups/$pending" -r "$REALM" >/dev/null 2>&1 || true
    fi
    if ! oc get secret gaik-keycloak-maintenance -n "$PROJECT" >/dev/null 2>&1; then
        local id secret
        id=$(kcadm get clients -r "$REALM" -q clientId=gaik-maintenance --fields id --format csv --noquotes)
        secret=$(kcadm get "clients/$id/client-secret" -r "$REALM" --fields value --format csv --noquotes)
        oc create secret generic gaik-keycloak-maintenance -n "$PROJECT" --from-literal=client-secret="$secret" >/dev/null
        unset secret
        echo "Secret gaik-keycloak-maintenance created."
    fi
    local keep
    keep="$(keep_verified)"
    oc create configmap gaik-keycloak-scripts -n "$PROJECT" --from-literal=keep-verified="$keep" \
        --from-file=prune-pending.sh="$SCRIPT_DIR/prune-pending.sh" --dry-run=client -o yaml | oc apply -n "$PROJECT" -f -
    oc apply -n "$PROJECT" -f "$SCRIPT_DIR/keycloak-maintenance.yaml"
    echo "Nightly clean-up of pending accounts older than 30 days is scheduled$([ "$keep" = off ] || echo '; those with a confirmed address stay')."
}

require_totp_for_existing() {  # <realm> [username to leave out]
    # Accounts that have no authenticator app and are not yet asked to set one up.
    local realm="$1" id actions types
    kcadm get users -r "$realm" -q max=10000 --fields id,username,requiredActions | python3 -c '
import json, sys
# Keycloak keeps usernames in lower case, whatever the Secret has.
left_out = sys.argv[1].lower()
for u in json.load(sys.stdin):
    if u["username"].startswith("service-account-") or u["username"].lower() == left_out:
        continue
    if "CONFIGURE_TOTP" not in (u.get("requiredActions") or []):
        print(u["id"], json.dumps((u.get("requiredActions") or []) + ["CONFIGURE_TOTP"]))' "${2:-}" |
    while read -r id actions; do
        types=$(kcadm get "users/$id/credentials" -r "$realm" --fields type --format csv --noquotes)
        has_line "$types" otp && continue
        kcadm update "users/$id" -r "$realm" -s "requiredActions=$actions"
    done
}

second_factor() {  # all (the default) or admins
    kcadm get "realms/$REALM" | python3 -c '
import json, sys
print((json.load(sys.stdin).get("attributes") or {}).get("gaikSecondFactor") or "all")'
}

drop_totp_request() {
    # Accounts asked to set up an app before this installation made it optional, and
    # which have not done so yet. The admin groups are asked by the sign-in flow.
    local id actions
    kcadm get users -r "$REALM" -q max=10000 --fields id,requiredActions | python3 -c '
import json, sys
for u in json.load(sys.stdin):
    actions = u.get("requiredActions") or []
    if "CONFIGURE_TOTP" in actions:
        print(u["id"], json.dumps([a for a in actions if a != "CONFIGURE_TOTP"]))' |
    while read -r id actions; do
        kcadm update "users/$id" -r "$REALM" -s "requiredActions=$actions"
    done
}

flow_execution() {  # <flow> <display name> <JSON of what to change>
    local execution
    execution=$(kcadm get "authentication/flows/${1// /%20}/executions" -r "$REALM" | python3 -c '
import json, sys
found = [e for e in json.load(sys.stdin) if e.get("displayName") == sys.argv[1]]
if len(found) != 1:
    sys.exit(f"{len(found)} steps named {sys.argv[1]} in the sign-in flow")
print(json.dumps({**found[0], **json.loads(sys.argv[2])}))' "$2" "$3")
    kcadm update "authentication/flows/${1// /%20}/executions" -r "$REALM" -b "$execution" >/dev/null
}

signin_flow() {  # <all or admins>
    # Keycloak's own browser flow asks for a second factor only from those who have one.
    # This copy of it also asks the members of the admin groups, who then set one up, and
    # takes a recovery code in place of the app. Bound last, so a run that stopped halfway
    # leaves the sign-in as it was, and the next run starts the copy over.
    local flow="gaik browser" sub="gaik admin second factor" bound flows id role g step client
    kcadm update authentication/required-actions/CONFIGURE_RECOVERY_AUTHN_CODES -r "$REALM" -s enabled=true
    kcadm update authentication/required-actions/CONFIGURE_TOTP/config -r "$REALM" \
        -b '{"config":{"add-recovery-codes":"true"}}' >/dev/null
    role=$(kcadm get roles -r "$REALM" --fields name --format csv --noquotes)
    has_line "$role" mfa-required || kcadm create roles -r "$REALM" -s name=mfa-required \
        -s 'description=Signs in only with a second factor' >/dev/null
    for g in "${ADMIN_GROUPS[@]}"; do
        kcadm add-roles -r "$REALM" --gname "$g" --rolename mfa-required
    done
    # Every account has the realm's default role, so with "all" the flow also asks those
    # whose app was removed after they had set it up.
    if [ "$1" = all ]; then
        kcadm add-roles -r "$REALM" --rname "default-roles-$REALM" --rolename mfa-required
    else
        kcadm remove-roles -r "$REALM" --rname "default-roles-$REALM" --rolename mfa-required
    fi
    # People sign in to this realm on its pages only, where this flow runs. (kcadm in
    # this script signs in to realm master.)
    client=$(kcadm get clients -r "$REALM" -q clientId=admin-cli --fields id --format csv --noquotes)
    [ -z "$client" ] || kcadm update "clients/$client" -r "$REALM" -s directAccessGrantsEnabled=false
    bound=$(kcadm get "realms/$REALM" --fields browserFlow --format csv --noquotes)
    [ "$bound" = "$flow" ] && return
    flows=$(kcadm get authentication/flows -r "$REALM" --fields id,alias --format csv --noquotes)
    id=$(awk -F, -v f="$flow" '$2==f{print $1}' <<<"$flows")
    [ -z "$id" ] || kcadm delete "authentication/flows/$id" -r "$REALM" >/dev/null
    kcadm create authentication/flows/browser/copy -r "$REALM" -s newName="$flow" >/dev/null
    flow_execution "$flow" "Recovery Authentication Code Form" '{"requirement":"ALTERNATIVE"}'
    kcadm create "authentication/flows/gaik%20browser%20forms/executions/flow" -r "$REALM" \
        -s alias="$sub" -s type=basic-flow -s provider=registration-page-form \
        -s description="Asks the admin groups for a second factor they do not have yet" >/dev/null
    for step in conditional-user-role conditional-sub-flow-executed auth-otp-form; do
        kcadm create "authentication/flows/gaik%20admin%20second%20factor/executions/execution" -r "$REALM" \
            -s provider="$step" >/dev/null
    done
    flow_config "$sub" conditional-user-role '{"alias":"gaik admin role","config":{"condUserRole":"mfa-required"}}'
    # Not asked twice: the part before this one has asked those who have a second factor.
    flow_config "$sub" conditional-sub-flow-executed \
        '{"alias":"gaik second factor not asked","config":{"flow_to_check":"gaik browser Browser - Conditional 2FA","check_result":"not-executed"}}'
    for step in "Condition - user role" "Condition - sub-flow executed" "OTP Form"; do
        flow_execution "$sub" "$step" '{"requirement":"REQUIRED"}'
    done
    flow_execution "$flow" "$sub" '{"requirement":"CONDITIONAL"}'
    kcadm update "realms/$REALM" -s browserFlow="$flow"
}

flow_config() {  # <flow> <provider> <JSON>
    local id
    id=$(kcadm get "authentication/flows/${1// /%20}/executions" -r "$REALM" --fields id,providerId \
        --format csv --noquotes | awk -F, -v p="$2" '$2==p{print $1}')
    kcadm create "authentication/executions/$id/config" -r "$REALM" -b "$3" >/dev/null
}

# Whether the clean-up leaves accounts with a confirmed address: KEEP_VERIFIED, or
# without it what an earlier setup chose, so that running setup again does not start
# deleting them.
keep_verified() {
    local keep="${KEEP_VERIFIED:-}"
    if [ -z "$keep" ]; then
        keep="$(oc get configmap gaik-keycloak-scripts -n "$PROJECT" --ignore-not-found \
            -o jsonpath='{.data.keep-verified}')" || return 1
    fi
    case "${keep:=off}" in
        on|off) echo "$keep" ;;
        *) echo -e "${RED}KEEP_VERIFIED is on or off.${NC}" >&2; return 1 ;;
    esac
}

prune_pending() {  # [days] [--dry-run]: the nightly clean-up, run now
    local keep
    keep="$(keep_verified)"
    oc exec -i -n "$PROJECT" "$KC" -- sh -c 'cat > /tmp/prune-pending.sh' < "$SCRIPT_DIR/prune-pending.sh"
    oc exec -n "$PROJECT" "$KC" -- env KEEP_VERIFIED="$keep" bash /tmp/prune-pending.sh "${1:-30}" ${2:+"$2"}
}

backup_key() {  # <public key file>: the OpenPGP public key the dumps are encrypted for
    # Only the public key goes to the project. Replacing it changes the key for
    # the next dumps; the earlier ones still need the earlier private key.
    local file="${1:?public key file (gpg --export --armor)}"
    [ -f "$file" ] || { echo -e "${RED}No file $file${NC}"; exit 1; }
    if grep -q 'PRIVATE KEY' "$file"; then
        echo -e "${RED}$file holds a private key; give the public key only.${NC}"; exit 1
    fi
    command -v gpg >/dev/null || { echo -e "${RED}gpg is needed to check the key${NC}"; exit 1; }
    local home; home="$(mktemp -d)"
    if ! GNUPGHOME="$home" gpg --batch --with-colons --show-keys "$file" 2>/dev/null \
        | awk -F: '$1=="pub" && $12 ~ /E/ {ok=1} END {exit !ok}'; then
        rm -rf "$home"; echo -e "${RED}$file has no usable encryption key${NC}"; exit 1
    fi
    echo "Backups will be encrypted for:"
    GNUPGHOME="$home" gpg --batch --show-keys --with-fingerprint "$file" 2>/dev/null | sed 's/^/  /'
    rm -rf "$home"
    oc create secret generic gaik-keycloak-backup-key -n "$PROJECT" \
        --from-file=public-key.asc="$file" --dry-run=client -o yaml | oc apply -n "$PROJECT" -f - >/dev/null
    echo -e "${GREEN}Secret gaik-keycloak-backup-key set; the next backup uses this key.${NC}"
}

backup() {  # install the nightly backup and take one now
    if ! oc get secret gaik-keycloak-backup-key -n "$PROJECT" >/dev/null 2>&1; then
        echo -e "${RED}No Secret gaik-keycloak-backup-key: run ./deploy.sh backup-key <public key file> first.${NC}"
        exit 1
    fi
    oc apply -n "$PROJECT" -f "$SCRIPT_DIR/keycloak-backup.yaml"
    local job="gaik-keycloak-backup-manual-$(date +%Y%m%d%H%M%S)"
    oc create job -n "$PROJECT" "$job" --from=cronjob/gaik-keycloak-backup
    if oc wait -n "$PROJECT" "job/$job" --for=condition=complete --timeout=600s; then
        oc logs -n "$PROJECT" "job/$job"
        echo -e "${GREEN}Backup taken; nightly at 02:45 Helsinki time.${NC}"
    else
        oc logs -n "$PROJECT" "job/$job" || true
        echo -e "${RED}Backup failed.${NC}"; exit 1
    fi
}

backups() {  # the latest backup run: its log lists the dumps kept
    local job
    job="$(oc get jobs -n "$PROJECT" --sort-by=.metadata.creationTimestamp -o name \
        | grep '/gaik-keycloak-backup-' | tail -1 || true)"
    [ -n "$job" ] || { echo "No backup has run yet."; exit 1; }
    oc get -n "$PROJECT" "$job"
    oc logs -n "$PROJECT" "$job"
}

add_client() {  # <client-id> <app-url> [callback, default /oauth2/callback]
    # A whole https address as the callback is for an app whose sign-in another service
    # takes care of (the demo's Supabase): the sign-in returns there and the sign-out to
    # the app. Such a service may not use PKCE, so the client does not demand it.
    # The Secret <client-id>-signin goes to SECRET_NAMESPACE (default PROJECT):
    # an app in another Rahti project (the AIOps stack) reads it there.
    local client="${1:?client id}" url="${2:?app URL}" callback="${3:-/oauth2/callback}"
    local ns="${SECRET_NAMESPACE:-$PROJECT}"
    url="${url%/}"
    local id secret redirect="$url$callback" pkce=(-s 'attributes."pkce.code.challenge.method"=S256')
    case "$callback" in
        https://*) redirect="$callback"; pkce=() ;;
        /*) ;;
        *) echo -e "${RED}The callback is a path or a whole https address.${NC}"; exit 1 ;;
    esac
    id=$(kcadm get clients -r "$REALM" -q clientId="$client" --fields id --format csv --noquotes)
    if [ -n "$id" ]; then
        echo "Client $client exists in realm $REALM."
        # Where the page after an invitation leads; clients made earlier have none.
        if [ -z "$(kcadm get "clients/$id" -r "$REALM" --fields baseUrl --format csv --noquotes)" ]; then
            kcadm update "clients/$id" -r "$REALM" -s "baseUrl=$url"
        fi
    else
        kcadm create clients -r "$REALM" -s clientId="$client" -s enabled=true -s protocol=openid-connect \
            -s publicClient=false -s standardFlowEnabled=true -s directAccessGrantsEnabled=false \
            -s serviceAccountsEnabled=false -s implicitFlowEnabled=false -s "baseUrl=$url" \
            -s "redirectUris=[\"$redirect\"]" -s "webOrigins=[\"$url\"]" \
            -s "attributes.\"post.logout.redirect.uris\"=$url/*" \
            ${pkce[@]+"${pkce[@]}"} >/dev/null
        echo "Client $client created (redirect $redirect)."
    fi
    id=$(kcadm get clients -r "$REALM" -q clientId="$client" --fields id --format csv --noquotes)
    secret=$(kcadm get "clients/$id/client-secret" -r "$REALM" --fields value --format csv --noquotes)
    if oc get secret "$client-signin" -n "$ns" >/dev/null 2>&1; then
        echo "Secret $client-signin exists in $ns; left as it is."
    else
        oc create secret generic "$client-signin" -n "$ns" --from-literal=client-id="$client" \
            --from-literal=client-secret="$secret" --from-literal=cookie-secret="$(random_secret)" >/dev/null
        echo "Secret $client-signin created in $ns."
    fi
    unset secret
}

add_google() {
    : "${GOOGLE_CLIENT_ID:?set GOOGLE_CLIENT_ID (Google Cloud OAuth client, see README)}"
    : "${GOOGLE_CLIENT_SECRET:?set GOOGLE_CLIENT_SECRET}"
    local providers
    providers=$(kcadm get identity-provider/instances -r "$REALM" --fields alias --format csv --noquotes)
    if has_line "$providers" google; then
        echo "Identity provider google exists; change it in the admin console."
        return
    fi
    google_otp_flow
    # The secret goes to the pod on stdin, the client id as an argument; neither
    # is spliced into the script.
    printf '%s' "$GOOGLE_CLIENT_SECRET" | kcadm_script '
        secret=$(cat)
        "$k" create identity-provider/instances --config "$cfg" -r "$1" \
            -s alias=google -s providerId=google -s enabled=true -s trustEmail=true \
            -s firstBrokerLoginFlowAlias="first broker login" -s postBrokerLoginFlowAlias="gaik post broker otp" \
            -s config.clientId="$2" -s config.clientSecret="$secret" \
            -s config.syncMode=IMPORT -s config.defaultScope="openid email profile" >/dev/null' "$REALM" "$GOOGLE_CLIENT_ID"
    echo -e "${GREEN}Google sign-in added. Redirect URI for the Google client:${NC}"
    echo "  https://$KEYCLOAK_HOST/realms/$REALM/broker/google/endpoint"
}

google_otp_flow() {
    # A sign-in through Google skips Keycloak's own browser flow, and with it the
    # second factor. This flow runs after every Google sign-in and asks for the
    # authenticator app (setting one up the first time).
    local alias="gaik post broker otp" flows
    flows=$(kcadm get authentication/flows -r "$REALM" --fields alias --format csv --noquotes)
    if ! has_line "$flows" "$alias"; then
        kcadm create authentication/flows -r "$REALM" -s alias="$alias" -s providerId=basic-flow \
            -s topLevel=true -s builtIn=false -s description="Second factor after an identity provider" >/dev/null
        kcadm create "authentication/flows/gaik%20post%20broker%20otp/executions/execution" -r "$REALM" \
            -s provider=auth-otp-form >/dev/null
        local eid
        eid=$(kcadm get "authentication/flows/gaik%20post%20broker%20otp/executions" -r "$REALM" --fields id --format csv --noquotes | head -1)
        kcadm update "authentication/flows/gaik%20post%20broker%20otp/executions" -r "$REALM" \
            -b "{\"id\":\"$eid\",\"requirement\":\"REQUIRED\"}" >/dev/null
        echo "Flow '$alias' created."
    fi
}

user_id() { kcadm get users -r "$REALM" -q email="$1" -q exact=true --fields id --format csv --noquotes | head -1; }
group_id() { kcadm get groups -r "$REALM" -q search="$1" --fields id,name --format csv --noquotes | awk -F, -v g="$1" '$2==g{print $1}' | head -1; }

move_from_pending() {  # <user id> <group>: into the group, out of pending
    local gid pending
    gid=$(group_id "$2"); [ -n "$gid" ] || return 1
    kcadm update "users/$1/groups/$gid" -r "$REALM" -s realm="$REALM" -s userId="$1" -s groupId="$gid" -n >/dev/null
    pending=$(group_id pending)
    if [ -n "$pending" ] && [ "$2" != pending ]; then
        kcadm delete "users/$1/groups/$pending" -r "$REALM" >/dev/null 2>&1 || true
    fi
}

first_actions() {  # what a new account does at its first sign-in
    if [ "$(second_factor)" = all ]; then
        echo '["UPDATE_PASSWORD","CONFIGURE_TOTP"]'
    else
        echo '["UPDATE_PASSWORD"]'
    fi
}

mail() {  # <from> <host> [port]: the mail server; SMTP_USER and SMTP_PASSWORD from env
    local from="${1:?the address the mails come from}" host="${2:?mail server}" port="${3:-25}"
    if ! oc exec -n "$PROJECT" "$KC" -- test -f /opt/keycloak/themes/gaik/email/theme.properties; then
        echo -e "${RED}Keycloak does not have the mails' texts yet: update it first (README, Mail).${NC}"; exit 1
    fi
    # The password goes on stdin and into a Secret, never into an argument or on the screen.
    local server
    server=$(MAIL_FROM="$from" MAIL_HOST="$host" MAIL_PORT="$port" python3 -c '
import json, os
e = os.environ
server = {"from": e["MAIL_FROM"], "fromDisplayName": "GAIK", "host": e["MAIL_HOST"], "port": e["MAIL_PORT"],
          "starttls": e.get("SMTP_STARTTLS", "true"), "ssl": "false", "auth": "false"}
if e.get("SMTP_USER"):
    server.update(auth="true", user=e["SMTP_USER"], password=e.get("SMTP_PASSWORD", ""))
print(json.dumps(server))')
    printf '%s' "$server" | python3 -c '
import json, sys
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "gaik-keycloak-mail"},
                  "stringData": {"server.json": sys.stdin.read()}}))' | oc apply -n "$PROJECT" -f - >/dev/null
    printf '{"smtpServer": %s}' "$server" | kcadm_script '
        umask 077; cat > /tmp/mail.$$.json
        "$k" update "realms/$1" --config "$cfg" -f /tmp/mail.$$.json; rc=$?
        rm -f /tmp/mail.$$.json; exit $rc' "$REALM"
    unset server
    # A reset link proves the mailbox, not the second factor: after a reset the user signs in
    # as usual, with the app they have, and the link does not replace the app.
    flow_execution "reset credentials" "Reset - Conditional OTP" '{"requirement":"DISABLED"}'
    if [ -z "$(kcadm get "authentication/flows/reset%20credentials/executions" -r "$REALM" \
        --fields authenticationConfig --format csv --noquotes | tr -d '[:space:]')" ]; then
        flow_config "reset credentials" reset-credential-email '{"alias":"gaik reset","config":{"force-login":"true"}}'
    fi
    kcadm update "realms/$REALM" -s emailTheme=gaik -s verifyEmail=true -s resetPasswordAllowed=true \
        -s actionTokenGeneratedByAdminLifespan=$((INVITE_DAYS * 86400)) \
        -s "attributes.\"actionTokenGeneratedByUserLifespan.verify-email\"=$((VERIFY_DAYS * 86400))" \
        -s "attributes.\"actionTokenGeneratedByUserLifespan.reset-credentials\"=$((RESET_DAYS * 86400))"
    echo -e "${GREEN}Keycloak sends its mails from $from through $host:$port.${NC}"
}

tell_approved() {  # <email>: Keycloak sends no mail of its own about a group
    # From a pod of its own: the mail server may take mail from the cluster only.
    { oc get secret gaik-keycloak-mail -n "$PROJECT" -o jsonpath='{.data.server\.json}' | python3 -c '
import base64, sys
print(base64.b64decode(sys.stdin.read()).decode())'
      echo "$1"; app_url; } | oc run "gaik-keycloak-mail-$(date +%H%M%S)" -n "$PROJECT" --rm -i --quiet --restart=Never \
        --image=python:3.11-slim --labels=app=gaik-keycloak-mail --command -- python -c "$(cat "$SCRIPT_DIR/tell-approved.py")"
}

app_url() {
    kcadm get clients -r "$REALM" -q clientId="$SIGNIN_CLIENT" --fields baseUrl --format csv --noquotes
}

needs_mail_and_app() {
    if ! oc get secret gaik-keycloak-mail -n "$PROJECT" >/dev/null 2>&1; then
        echo -e "${RED}No mail server is set: run ./deploy.sh mail first.${NC}"; exit 1
    fi
    # Not grep -q: it stops reading early, and pipefail then takes the match for a failure.
    if ! kcadm get users/profile -r "$REALM" | grep '"invited"' >/dev/null; then
        echo -e "${RED}The realm does not record invitations yet: run ./deploy.sh setup first.${NC}"; exit 1
    fi
    if [ -z "$(app_url)" ]; then
        echo -e "${RED}Client $SIGNIN_CLIENT has no address: run ./deploy.sh add-client, or set SIGNIN_CLIENT.${NC}"; exit 1
    fi
}

send_link() {  # <user id>: the invitation, whose link sets the password and proves the address
    # VERIFY_EMAIL is named too: without it Keycloak stops at a page that sends a second mail.
    kcadm update "users/$1/execute-actions-email" -r "$REALM" -q client_id="$SIGNIN_CLIENT" \
        -q lifespan=$((INVITE_DAYS * 86400)) -b '["VERIFY_EMAIL","UPDATE_PASSWORD"]' >/dev/null || return 1
    # The mail is on its way: a failure here only makes remind count from the time before.
    kcadm update "users/$1" -r "$REALM" -s "attributes.invited=[\"$(date +%s)\"]" >/dev/null || true
}

not_in_yet() {  # accounts whose owner has not set a password: "<id> <email> <days since the last mail, or ->"
    # An account from add-users has its temporary password. Whether the address is verified
    # says nothing here: opening the link does that, before the password is set.
    local id email days types
    kcadm get users -r "$REALM" -q max=10000 --fields 'id,email,requiredActions,attributes(*)' | python3 -c '
import json, sys, time
for u in json.load(sys.stdin):
    if u.get("email") and "UPDATE_PASSWORD" in (u.get("requiredActions") or []):
        sent = ((u.get("attributes") or {}).get("invited") or [None])[0]
        print(u["id"], u["email"], int((time.time() - int(sent)) // 86400) if sent else "-")' |
    while read -r id email days; do
        types=$(kcadm get "users/$id/credentials" -r "$REALM" --fields type --format csv --noquotes)
        has_line "$types" password || echo "$id $email $days"
    done
}

invite() {  # <email|file> [--no-mail]: one address, or a file of "email[,group]" lines (default wizard-user)
    local what="${1:?email address or a file of email[,group] lines}" mail=1
    case "${2:-}" in '') ;; --no-mail) mail=0 ;; *) echo -e "${RED}Unknown option $2${NC}"; exit 1 ;; esac
    local lines="$what"
    if [ -f "$what" ]; then
        lines=$(cat "$what")
    elif [[ "$what" != *@*.* ]]; then
        echo -e "${RED}No file $what, and it is not an email address${NC}"; exit 1
    fi
    [ "$mail" = 0 ] || needs_mail_and_app
    local line email group uid actions waiting accounts groups pending unapproved seen="" made=0 sent=0 failed=0
    # Read once: each call to Keycloak takes seconds, and the list can be long.
    actions=$(first_actions); waiting=$(not_in_yet)
    accounts=$(kcadm get users -r "$REALM" -q max=10000 --fields id,email --format csv --noquotes)
    groups=$(kcadm get groups -r "$REALM" -q max=1000 --fields id,name --format csv --noquotes)
    pending=$(awk -F, '$2=="pending"{print $1}' <<<"$groups")
    unapproved=$(kcadm get "groups/$pending/members" -r "$REALM" -q max=10000 --fields id,emailVerified --format csv --noquotes)
    while IFS= read -r line; do
        line="${line%%#*}"; line="$(echo "$line" | tr -d '[:space:]')"
        [ -z "$line" ] && continue
        email="$(echo "${line%%,*}" | tr '[:upper:]' '[:lower:]')"
        has_line "$seen" "$email" && continue  # listed twice
        seen+=$'\n'"$email"
        group="wizard-user"; [[ "$line" == *,* ]] && group="${line#*,}"
        uid=$(awk -F, -v e="$email" '$2==e{print $1}' <<<"$accounts")
        if ! awk -F, -v g="$group" '$2==g{f=1} END{exit !f}' <<<"$groups"; then
            echo -e "${YELLOW}$email: no group $group; not invited.${NC}"; failed=$((failed + 1)); continue
        fi
        if [ -z "$uid" ]; then
            # The address is not marked as verified: the link does it, when its owner opens it.
            if ! uid=$(kcadm create users -r "$REALM" -i -s username="$email" -s email="$email" -s emailVerified=false \
                -s enabled=true -s "requiredActions=$actions" -s "groups=[\"/$group\"]"); then
                echo -e "${YELLOW}$email: the account was not made.${NC}"; failed=$((failed + 1)); continue
            fi
            # Keycloak also puts every new account in the default group.
            [ "$group" = pending ] || kcadm delete "users/$uid/groups/$pending" -r "$REALM" >/dev/null
            made=$((made + 1)); echo "$email: account made ($group)."
        elif ! has_line "$(cut -d' ' -f1 <<<"$waiting")" "$uid"; then
            # Someone who signed up and waits for approval: the invitation is that approval.
            if [ "$group" != pending ] && has_line "$unapproved" "$uid,true"; then
                move_from_pending "$uid" "$group"
                echo "$email had signed up already: approved ($group)."
                if [ "$mail" = 1 ] && ! tell_approved "$email" </dev/null; then
                    echo -e "${YELLOW}$email: the mail about it was not sent; tell them yourself.${NC}"
                fi
            elif has_line "$unapproved" "$uid,false"; then
                # Nobody has shown yet that the address is theirs.
                echo -e "${YELLOW}$email has signed up but not verified the address; not approved.${NC}"
                failed=$((failed + 1))
            else
                echo "$email has an account in use; left as it is."
            fi
            continue
        elif [ "$group" != pending ] && grep -q "^$uid," <<<"$unapproved"; then
            move_from_pending "$uid" "$group"
        fi
        [ "$mail" = 1 ] || continue
        if send_link "$uid"; then
            sent=$((sent + 1)); echo "$email: invitation sent."
        else
            failed=$((failed + 1)); echo -e "${YELLOW}$email: the invitation was not sent.${NC}"
        fi
    done <<<"$lines"
    echo -e "${GREEN}$made account(s) made, $sent invitation(s) sent, $failed failed.${NC}"
    [ "$failed" = 0 ]
}

remind() {  # [days] [--dry-run]
    local days="${1:-7}" dry="${2:-}" waiting id email since sent=0 failed=0
    [ "$days" = --dry-run ] && { days=7; dry=--dry-run; }
    case "$days" in *[!0-9]*) echo -e "${RED}days must be a whole number${NC}"; exit 1 ;; esac
    case "$dry" in ''|--dry-run) ;; *) echo -e "${RED}Unknown option $dry${NC}"; exit 1 ;; esac
    [ -n "$dry" ] || needs_mail_and_app
    waiting=$(not_in_yet)
    while read -r id email since; do
        [ -n "$id" ] && [ "$since" != - ] && [ "$since" -ge "$days" ] || continue
        if [ -n "$dry" ]; then
            echo "would remind $email (last mail $since days ago)"
        elif send_link "$id"; then
            sent=$((sent + 1)); echo "$email: reminded (last mail $since days ago)."
        else
            failed=$((failed + 1)); echo -e "${YELLOW}$email: the reminder was not sent.${NC}"
        fi
    done <<<"$waiting"
    [ -n "$dry" ] || echo -e "${GREEN}$sent reminder(s) sent, $failed failed.${NC}"
    [ "$failed" = 0 ]
}

add_users() {  # <file>: one "email[,group]" per line (group defaults to wizard-user)
    local file="${1:?file of email[,group] lines}"
    local out
    out="$(dirname "$file")/$(basename "$file" .txt)-passwords-$(date +%Y%m%d-%H%M%S).csv"
    ( umask 077; : > "$out" )
    local line email group uid gid pw actions n=0
    actions=$(first_actions)
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%%#*}"; line="$(echo "$line" | tr -d '[:space:]')"
        [ -z "$line" ] && continue
        email="$(echo "${line%%,*}" | tr '[:upper:]' '[:lower:]')"
        group="wizard-user"; [[ "$line" == *,* ]] && group="${line#*,}"
        uid=$(user_id "$email")
        if [ -n "$uid" ]; then
            echo "$email exists; skipped."
            continue
        fi
        # A new password, and an authenticator app where everyone has one, at the first sign-in.
        kcadm create users -r "$REALM" -s username="$email" -s email="$email" -s emailVerified=true \
            -s enabled=true -s "requiredActions=$actions" >/dev/null
        uid=$(user_id "$email")
        pw=$(random_secret | cut -c1-20)
        printf '%s' "$pw" | kcadm_script '
            pw=$(cat)
            "$k" set-password --config "$cfg" -r "$1" --userid "$2" --new-password "$pw" --temporary' "$REALM" "$uid"
        move_from_pending "$uid" "$group" || echo -e "${YELLOW}$email: group $group not found; left in pending.${NC}"
        echo "$email,$pw" >> "$out"
        n=$((n + 1))
        echo "$email added ($group)."
    done < "$file"
    unset pw
    echo -e "${GREEN}$n account(s) added. Temporary passwords (changed at first sign-in): $out${NC}"
}

approve() {  # <email>: pending -> wizard-user
    local email uid
    email="$(echo "${1:?email}" | tr '[:upper:]' '[:lower:]')"
    uid=$(user_id "$email"); [ -n "$uid" ] || { echo -e "${RED}No account $email${NC}"; exit 1; }
    move_from_pending "$uid" wizard-user
    echo -e "${GREEN}$email approved (wizard-user).${NC}"
    if ! oc get secret gaik-keycloak-mail -n "$PROJECT" >/dev/null 2>&1; then
        echo "No mail server is set (./deploy.sh mail), so tell them yourself."
    elif tell_approved "$email"; then
        echo "A mail about it was sent to $email."
    else
        echo -e "${YELLOW}The mail about it was not sent; tell them yourself.${NC}"
    fi
}

join_group() {  # <email> <group>: add an account to one more group
    local email uid gid
    email="$(echo "${1:?email}" | tr '[:upper:]' '[:lower:]')"
    uid=$(user_id "$email"); [ -n "$uid" ] || { echo -e "${RED}No account $email${NC}"; exit 1; }
    gid=$(group_id "${2:?group}"); [ -n "$gid" ] || { echo -e "${RED}No group $2${NC}"; exit 1; }
    kcadm update "users/$uid/groups/$gid" -r "$REALM" -s realm="$REALM" -s userId="$uid" -s groupId="$gid" -n >/dev/null
    echo "$email joined $2."
}

users() {
    local row id email
    kcadm get users -r "$REALM" --fields id,email --format csv --noquotes | while IFS=, read -r id email; do
        echo "$email: $(kcadm get "users/$id/groups" -r "$REALM" --fields name --format csv --noquotes | tr '\n' ' ')"
    done
}

case "${1:-}" in
    up)         up ;;
    setup)      setup ;;
    theme)      theme; oc rollout restart deployment/gaik-keycloak -n "$PROJECT" ;;
    add-client) add_client "${2:-}" "${3:-}" "${4:-}" ;;
    add-google) add_google ;;
    mail)       mail "${2:-}" "${3:-}" "${4:-}" ;;
    invite)     invite "${2:-}" "${3:-}" ;;
    remind)     remind "${2:-7}" "${3:-}" ;;
    add-users)  add_users "${2:-}" ;;
    approve)    approve "${2:-}" ;;
    join)       join_group "${2:-}" "${3:-}" ;;
    users)      users ;;
    prune-pending) prune_pending "${2:-30}" "${3:-}" ;;
    backup-key) backup_key "${2:-}" ;;
    backup)     backup ;;
    backups)    backups ;;
    *) sed -n '2,/^# ====/p' "$0"; exit 1 ;;
esac
