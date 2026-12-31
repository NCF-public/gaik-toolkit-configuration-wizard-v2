#!/bin/bash
# =============================================================================
# GAIK Solution Wizard V2 — Rahti 2 (staging) deployment script
# =============================================================================
#
# Builds the wizard_api + solution_wizard_v2 images, pushes them to the CSC
# Rahti 2 registry, and rolls out the Deployments.
#
# USAGE:
#   cd implementation_layer/deploy/openshift
#   chmod +x deploy.sh
#   export PROJECT=<your-staging-project>          # required
#   export INSTANCE=                               # empty = the staging stack
#   export NEXT_PUBLIC_SUPABASE_URL=...            # web build (unless dev-auth)
#   export NEXT_PUBLIC_SUPABASE_ANON_KEY=...       # web build (unless dev-auth)
#   export NEXT_PUBLIC_DEV_AUTH=false              # or true for the dev login
#
#   ./deploy.sh secrets     # apply the untracked secrets.yaml for this instance
#   ./deploy.sh manifests   # apply db, PVCs, services, route, deployments
#   ./deploy.sh api         # build + push + roll out the backend
#   ./deploy.sh web         # build + push + roll out the frontend
#   ./deploy.sh poc-runner  # build + push the sandbox PoC run image, point the api at it
#   ./deploy.sh all         # manifests, then poc-runner, api and web
#   ./deploy.sh pin [tag]   # pin the stack's images by digest to what runs now
#   ./deploy.sh data-key new|rotate|retire|status
#                           # encryption at rest: make, change, retire the old, show
#   ./deploy.sh verify      # show route, env, recent api logs
#   ./deploy.sh render <f>  # print a manifest as it would be applied (no oc)
#
# INSTANCES:
#   Every resource is named after $NAME = wizard-v2[-$INSTANCE]: the
#   Deployments, Services, Route, PVCs, the db/token/web Secrets and the image
#   repositories. With INSTANCE empty the names are the historical ones
#   (wizard-v2-api, ...), so existing deployments are untouched. With
#   INSTANCE=s4 a second, independent stack (wizard-v2-s4-*) lives in the SAME
#   project, with its own database, session storage, images and public URL
#   (wizard-v2-s4-web-<project>.2.rahtiapp.fi). Only the project-wide
#   gaik-demo-api-keys Secret (model provider keys) is shared between instances.
#
# PREREQUISITES:
#   1. oc CLI + Docker with buildx.
#   2. oc login https://api.2.rahti.csc.fi:6443
#   3. oc project "$PROJECT"
#   4. Fill secrets: cp secrets.yaml.example secrets.yaml (edit) &&
#      ./deploy.sh secrets ; the file keeps NAME_PLACEHOLDER so the same copy
#      serves every instance.
# =============================================================================
set -euo pipefail

REGISTRY="image-registry.apps.2.rahti.csc.fi"
PROJECT="${PROJECT:-}"
INSTANCE="${INSTANCE:-}"
# Resource-name prefix. Kubernetes names are DNS labels, so the instance part
# is limited to lowercase letters, digits and dashes; the check is below.
NAME="wizard-v2${INSTANCE:+-$INSTANCE}"
API_DEPLOYMENT="$NAME-api"
WEB_DEPLOYMENT="$NAME-web"
# Not a Deployment: sandbox-job.yaml names this image per run (#89), so there is
# nothing to roll out -- pushing a new tag is the whole deploy.
POC_RUNNER_IMAGE="$NAME-poc-runner"
SCANNER_DEPLOYMENT="$NAME-scanner"
BUILDX_BUILDER="${BUILDX_BUILDER:-gaik-rahti}"
NL="
"
# Set by deploy_poc_runner: the runner image it pushed, by digest.
NEW_RUNNER_REF=""

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
IMPL_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"          # implementation_layer/
WEB_DIR="$IMPL_DIR/solution_wizard_v2"

# Baked into both images at build time so a running pod can report exactly
# what it's running (GET /health on the api, the login page footer on the
# web app) without needing GitHub or oc access. Names the nearest wizard
# release tag (wizard-v2-0.5.2, or wizard-v2-0.5.2-3-g<sha> three commits
# later) and falls back to a bare short SHA when no such tag is reachable, as
# on develop. Only wizard-v2-* tags count: the fork also carries upstream's
# gaik tags (v0.x), and the API sends this value as the wizard version that
# sessions are compared by.
APP_VERSION="$(cd "$IMPL_DIR/.." && git describe --tags --match 'wizard-v2-*' --always --dirty 2>/dev/null || echo unknown)"
REPO_ROOT="$(cd "$IMPL_DIR/.." && pwd)"

# The manifests deploy.sh applies, in dependency order. Every one of them goes
# through render_manifest, so a name that is not NAME_PLACEHOLDER-based would
# silently belong to every instance at once.
MANIFESTS=(rbac.yaml networkpolicy-sandbox.yaml networkpolicy-agent.yaml postgres.yaml pvc-sessions.yaml pvc-upload-review.yaml services.yaml route.yaml deployment-scanner.yaml deployment-api.yaml deployment-web.yaml)

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'

print_usage() {
    echo "Usage: PROJECT=<project> [INSTANCE=<name>] ./deploy.sh [secrets|manifests|api|web|poc-runner|scanner|retention|netpol|netpol-off|backup-key <file>|backup|backups|all|pin [tag]|signin|signin-off|user-tokens|user-tokens-off|data-key new|rotate|retire|status|verify|render <file>]"
    echo ""
    echo "  secrets    Apply secrets.yaml (untracked) for this instance"
    echo "  manifests  Apply db + PVCs + services + route + deployments"
    echo "  api        Build, push and roll out $API_DEPLOYMENT"
    echo "  web        Build, push and roll out $WEB_DEPLOYMENT"
    echo "  poc-runner Build and push $POC_RUNNER_IMAGE and point the api at it (restarts the api)"
    echo "  scanner    Build and push $SCANNER_DEPLOYMENT, apply and roll it out (upload malware check)"
    echo "  retention  Show a dry run, then on yes apply the nightly removal of sessions past the api's retention period"
    echo "  netpol     Apply the network policies of api, web, db, sign-in and scanner, check the"
    echo "             connections from inside the pods, and remove them again if an allowed one fails"
    echo "  netpol-off Remove those network policies"
    echo "  backup-key <file>  Set the OpenPGP public key the database backups are encrypted for ($NAME-backup-key)"
    echo "  backup     Install the nightly encrypted database backup ($NAME-db-backup) and take one now"
    echo "  backups    The latest backup run and the dumps kept"
    echo "  all        manifests, then poc-runner, api and web (retention, netpol and backup are installed on their own)"
    echo "  pin [tag]  Pin every image of this stack by digest to what runs now (or api and web to <tag>)"
    echo "  signin     Put the Keycloak sign-in proxy in front of $WEB_DEPLOYMENT (signin-proxy.yaml)"
    echo "  signin-off Point the Route straight at $WEB_DEPLOYMENT again, back to its own sign-in"
    echo "  user-tokens     Have $API_DEPLOYMENT check each user's own Keycloak token (after signin, with both images updated)"
    echo "  user-tokens-off Take that check away again"
    echo "  data-key new|rotate|retire|status"
    echo "             Encryption at rest of the database's user content ($NAME-data-key)"
    echo "  verify     Show route, images, api env and recent api logs"
    echo "  render <f> Print manifest <f> with project and instance substituted"
    echo ""
    echo "  INSTANCE empty -> the staging stack (wizard-v2-*)."
    echo "  INSTANCE=s4    -> a second stack (wizard-v2-s4-*) in the same project."
}

require_project() {
    if [ -z "$PROJECT" ]; then
        echo -e "${RED}Error: PROJECT env var is required (export PROJECT=<staging-project>)${NC}"
        exit 1
    fi
}

require_valid_instance() {
    # Empty is the staging stack. Anything else becomes part of DNS-1123 names
    # (Services, the Route host), so it must be a lowercase label fragment.
    if [ -n "$INSTANCE" ] && ! [[ "$INSTANCE" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]]; then
        echo -e "${RED}Error: INSTANCE='$INSTANCE' is not a valid name fragment (lowercase letters, digits, dashes; e.g. s4)${NC}"
        exit 1
    fi
}

check_oc_login() {
    if ! oc whoami &> /dev/null; then
        echo -e "${RED}Error: not logged in to OpenShift${NC}"
        echo "Run: oc login https://api.2.rahti.csc.fi:6443"
        exit 1
    fi
    echo -e "${GREEN}Logged in as: $(oc whoami) — project: $PROJECT — instance: $NAME${NC}"
}

# The deployed images carry APP_VERSION from `git describe`, and the login page
# shows it. That only means something if the commit exists somewhere other than
# the machine that built it: a customer test once reported build ce53774, which
# is in no branch of this repository, so nobody could tell what had been running.
# `--dirty` does not catch that case — the tree was clean, the commit was simply
# never pushed.
require_pushed_commit() {
    local head dirty remote_refs
    head="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"
    if [ -z "$head" ]; then
        echo -e "${RED}Error: not a git checkout — refusing to build an image nobody can trace${NC}"
        exit 1
    fi

    dirty="$(git -C "$REPO_ROOT" status --porcelain 2>/dev/null)"
    if [ -n "$dirty" ]; then
        echo -e "${RED}Error: the working tree has uncommitted changes.${NC}"
        echo "  The image would be built from something that exists only here."
        echo "  Commit and push first, or stash."
        exit 1
    fi

    git -C "$REPO_ROOT" fetch --quiet origin 2>/dev/null || true
    remote_refs="$(git -C "$REPO_ROOT" branch -r --contains "$head" 2>/dev/null)"
    if [ -z "$remote_refs" ]; then
        echo -e "${RED}Error: HEAD ($(git -C "$REPO_ROOT" rev-parse --short HEAD)) is not on any remote branch.${NC}"
        echo "  The login page would report a version nobody else can resolve,"
        echo "  which is exactly what happened with ce53774."
        echo "  Push the branch first."
        exit 1
    fi

    echo -e "${GREEN}Building $APP_VERSION from a pushed commit${NC}"
}

check_docker() {
    if ! docker info &> /dev/null; then
        echo -e "${RED}Error: Docker is not running${NC}"; exit 1
    fi
}

ensure_registry_login() {
    echo -e "${YELLOW}Authenticating Docker against $REGISTRY...${NC}"
    if ! oc whoami -t | docker login -u "$(oc whoami)" --password-stdin "$REGISTRY" &> /dev/null; then
        echo -e "${RED}Error: failed to log Docker into the Rahti registry${NC}"
        echo "  oc whoami -t | docker login -u \"\$(oc whoami)\" --password-stdin $REGISTRY"
        exit 1
    fi
}

ensure_buildx_builder() {
    # Rahti's registry rejects Docker's default OCI manifest output. A
    # docker-container buildx builder lets us push Docker schema2 directly.
    if ! docker buildx inspect "$BUILDX_BUILDER" &> /dev/null; then
        echo -e "${YELLOW}Creating buildx builder $BUILDX_BUILDER...${NC}"
        docker buildx create --name "$BUILDX_BUILDER" --driver docker-container --use > /dev/null
    else
        docker buildx use "$BUILDX_BUILDER" > /dev/null
    fi
    docker buildx inspect --bootstrap > /dev/null
}

render_manifest() {
    # Substitute the image-registry project and the instance name prefix.
    # The same two placeholders appear in secrets.yaml(.example). $2 is the
    # period `retention` read from the api; `render` prints the default.
    sed -e "s/PROJECT_PLACEHOLDER/$PROJECT/g" -e "s/NAME_PLACEHOLDER/$NAME/g" \
        -e "s/RETENTION_DAYS_PLACEHOLDER/${2:-90}/g" "$1"
}

apply_manifest() {
    render_manifest "$SCRIPT_DIR/$1" "${2:-}" | oc apply -n "$PROJECT" -f -
}

# --- Images by digest ---------------------------------------------------------
# A Deployment names its image by digest, never by :latest. With :latest, any
# pod restart (a node drain, an eviction, an out-of-memory kill) starts whatever
# was pushed last, which may be an s4 build that was never tested on this stack.
# A digest keeps the pod on the image that was rolled out until the next deploy.

# The digest an image stream tag of this project points at.
image_digest() {  # <repository> <tag>
    local digest
    digest="$(oc get istag "$1:$2" -n "$PROJECT" -o jsonpath='{.image.metadata.name}' 2>/dev/null || true)"
    case "$digest" in
        sha256:*) echo "$digest" ;;
        *) echo -e "${RED}Error: no image $1:$2 in project $PROJECT${NC}" >&2; return 1 ;;
    esac
}

# registry/project/repository:tag (or @digest) -> repository
image_repository() {
    local ref="${1%@*}"
    ref="${ref##*/}"
    echo "${ref%%:*}"
}

# registry/project/repository:tag -> tag (latest when there is none)
image_tag() {
    local ref="${1##*/}"
    case "$ref" in *@*) return 1 ;; *:*) echo "${ref##*:}" ;; *) echo latest ;; esac
}

pinned_ref() {  # <repository> <digest>
    echo "$REGISTRY/$PROJECT/$1@$2"
}

# The digest the running pods of a Deployment started from, for one container.
# Pods that disagree (a rollout still going) are refused rather than guessed.
running_digest() {  # <deployment> <container>
    local ids
    ids="$(oc get pods -n "$PROJECT" -l "app=$1" --field-selector=status.phase=Running \
        -o jsonpath="{range .items[*]}{.status.containerStatuses[?(@.name==\"$2\")].imageID}{\"\\n\"}{end}" \
        2>/dev/null | grep . | sed 's/.*@//' | sort -u || true)"
    case "$ids" in
        *"$NL"*|"") ;;      # several images, or none
        sha256:*) echo "$ids"; return 0 ;;
    esac
    if [ -z "$ids" ]; then
        echo -e "${RED}Error: no running pod of deployment/$1 with container $2${NC}" >&2
    else
        echo -e "${RED}Error: the pods of deployment/$1 run different images; wait for its rollout${NC}" >&2
    fi
    return 1
}

# The repository a Deployment's container names now (its own, or another
# stack's when it was set by hand).
current_repository() {  # <deployment> <container>
    local image
    image="$(oc get "deployment/$1" -n "$PROJECT" \
        -o jsonpath="{.spec.template.spec.containers[?(@.name==\"$2\")].image}" 2>/dev/null || true)"
    [ -n "$image" ] || { echo -e "${RED}Error: deployment/$1 has no container $2${NC}" >&2; return 1; }
    image_repository "$image"
}

# A digest a Deployment can be pinned to: a digest, and in that image stream,
# or the next pod cannot pull it.
pinnable() {  # <deployment> <repository> <digest>
    case "$3" in sha256:*) ;; *) echo -e "${RED}Error: no digest to pin deployment/$1 to${NC}" >&2; return 1 ;; esac
    oc get isimage "$2@$3" -n "$PROJECT" >/dev/null 2>&1 \
        || { echo -e "${RED}Error: $2@$3 is not in project $PROJECT${NC}" >&2; return 1; }
}

# Points every container of a Deployment at one digest and waits for the
# rollout. A digest it already runs changes nothing. The api's
# WIZARD_POC_RUNNER_IMAGE can be pinned in the same rollout (one restart).
pin_deployment() {  # <deployment> <repository> <digest> [runner image ref]
    local d="$1" repo="$2" ref runner="${4:-}"
    pinnable "$d" "$repo" "$3" || return 1
    ref="$(pinned_ref "$repo" "$3")"
    echo -e "${YELLOW}Pinning deployment/$d to $ref${NC}"
    oc rollout pause "deployment/$d" -n "$PROJECT" >/dev/null
    # An interrupted deploy must not leave the Deployment paused.
    trap 'oc rollout resume "deployment/'"$d"'" -n "'"$PROJECT"'" >/dev/null 2>&1; exit 130' INT TERM
    if ! { oc set image "deployment/$d" -n "$PROJECT" "*=$ref" >/dev/null \
        && { [ -z "$runner" ] || oc set env "deployment/$d" -n "$PROJECT" -c "$d" \
            "WIZARD_POC_RUNNER_IMAGE=$runner" >/dev/null; }; }; then
        oc rollout resume "deployment/$d" -n "$PROJECT" >/dev/null
        trap - INT TERM
        echo -e "${RED}Error: could not pin deployment/$d${NC}" >&2
        return 1
    fi
    oc rollout resume "deployment/$d" -n "$PROJECT" >/dev/null
    trap - INT TERM
    oc rollout status "deployment/$d" -n "$PROJECT" --timeout=300s
}

# The sandbox runner image the api names now, by digest: the repository it
# names (which may be another stack's, see README), at the tag it names.
runner_by_digest() {
    local current repo tag digest
    current="$(oc get "deployment/$API_DEPLOYMENT" -n "$PROJECT" \
        -o jsonpath="{.spec.template.spec.containers[?(@.name==\"$API_DEPLOYMENT\")].env[?(@.name==\"WIZARD_POC_RUNNER_IMAGE\")].value}" 2>/dev/null || true)"
    [ -n "$current" ] || current="$REGISTRY/$PROJECT/$POC_RUNNER_IMAGE:latest"
    repo="$(image_repository "$current")"
    if ! tag="$(image_tag "$current")"; then
        echo "$current"     # already a digest
        return 0
    fi
    digest="$(image_digest "$repo" "$tag")" || return 1
    pinned_ref "$repo" "$digest"
}

deployment_exists() {
    oc get "deployment/$1" -n "$PROJECT" >/dev/null 2>&1
}

# Applying a deployment manifest (which names :latest) keeps the digests the
# live Deployment names: the manifest's own image and the api's runner are
# replaced by the live values. Text substitution, so the Service beside the
# Deployment in the same file passes through untouched.
live_value() {  # <deployment> <jsonpath>
    oc get "deployment/$1" -n "$PROJECT" -o jsonpath="$2" 2>/dev/null || true
}

keep_live_images() {  # <deployment>; manifest on stdin, manifest on stdout
    local d="$1" image runner script=()
    image="$(live_value "$d" "{.spec.template.spec.containers[0].image}")"
    case "$image" in
        *@sha256:*) script+=(-e "s|$REGISTRY/$PROJECT/$d:latest|$image|g") ;;
    esac
    if [ "$d" = "$API_DEPLOYMENT" ]; then
        runner="$(live_value "$d" "{.spec.template.spec.containers[?(@.name==\"$d\")].env[?(@.name==\"WIZARD_POC_RUNNER_IMAGE\")].value}")"
        case "$runner" in
            *@sha256:*) script+=(-e "s|$REGISTRY/$PROJECT/$POC_RUNNER_IMAGE:latest|$runner|g") ;;
        esac
    fi
    if [ ${#script[@]} -eq 0 ]; then cat; else sed "${script[@]}"; fi
}

# Pins each Deployment of this stack to the image its running pod started from,
# and the sandbox runner to the digest its tag names now. Nothing new is pulled:
# what runs now is what keeps running after a restart. With a tag, the api and
# the web app go to that image stream tag instead (a rollback, for example
# pre-<version>-<date>); the runner and the scanner stay where they are.
pin_stack() {  # [tag]
    # Every digest is looked up and checked before any Deployment changes, so a
    # missing tag or a pod mid-rollout stops the script with the stack as it was.
    local tag="${1:-}" runner api_repo api_digest web_repo web_digest scan_repo="" scan_digest=""
    runner="$(runner_by_digest)" || exit 1
    api_repo="$(current_repository "$API_DEPLOYMENT" "$API_DEPLOYMENT")" || exit 1
    web_repo="$(current_repository "$WEB_DEPLOYMENT" "$WEB_DEPLOYMENT")" || exit 1
    if [ -n "$tag" ]; then
        api_digest="$(image_digest "$api_repo" "$tag")" || exit 1
        web_digest="$(image_digest "$web_repo" "$tag")" || exit 1
    else
        api_digest="$(running_digest "$API_DEPLOYMENT" "$API_DEPLOYMENT")" || exit 1
        web_digest="$(running_digest "$WEB_DEPLOYMENT" "$WEB_DEPLOYMENT")" || exit 1
    fi
    pinnable "$API_DEPLOYMENT" "$api_repo" "$api_digest" || exit 1
    pinnable "$WEB_DEPLOYMENT" "$web_repo" "$web_digest" || exit 1
    if deployment_exists "$SCANNER_DEPLOYMENT"; then
        scan_repo="$(current_repository "$SCANNER_DEPLOYMENT" clamd)" || exit 1
        scan_digest="$(running_digest "$SCANNER_DEPLOYMENT" clamd)" || exit 1
        pinnable "$SCANNER_DEPLOYMENT" "$scan_repo" "$scan_digest" || exit 1
    fi
    pin_deployment "$API_DEPLOYMENT" "$api_repo" "$api_digest" "$runner" || exit 1
    pin_deployment "$WEB_DEPLOYMENT" "$web_repo" "$web_digest" || exit 1
    if [ -n "$scan_repo" ]; then
        pin_deployment "$SCANNER_DEPLOYMENT" "$scan_repo" "$scan_digest" || exit 1
    fi
    show_images
}

show_images() {
    local d line unpinned=0
    echo -e "${YELLOW}Images:${NC}"
    for d in "$API_DEPLOYMENT" "$WEB_DEPLOYMENT" "$SCANNER_DEPLOYMENT"; do
        deployment_exists "$d" || continue
        while IFS= read -r line; do
            echo "  $d/$line"
            case "$line" in *@sha256:*) ;; *) unpinned=1 ;; esac
        done < <(oc get "deployment/$d" -n "$PROJECT" \
            -o jsonpath='{range .spec.template.spec.containers[*]}{.name}={.image}{"\n"}{end}')
    done
    line="$(oc get "deployment/$API_DEPLOYMENT" -n "$PROJECT" \
        -o jsonpath="{.spec.template.spec.containers[?(@.name==\"$API_DEPLOYMENT\")].env[?(@.name==\"WIZARD_POC_RUNNER_IMAGE\")].value}" 2>/dev/null || true)"
    echo "  sandbox runner=${line:-(not set)}"
    case "$line" in *@sha256:*) ;; *) unpinned=1 ;; esac
    if [ "$unpinned" = 1 ]; then
        echo -e "${RED}  Not every image is pinned by digest: run ./deploy.sh pin${NC}"
    fi
}

deploy_secrets() {
    local f="$SCRIPT_DIR/secrets.yaml"
    if [ ! -f "$f" ]; then
        echo -e "${RED}Error: $f not found (cp secrets.yaml.example secrets.yaml and fill it in)${NC}"
        exit 1
    fi
    # The data key has one writer, `data-key`. Applied from this file it would
    # go back to whatever the file holds, and the api could no longer read what
    # it stored with the key in use.
    if grep -Eq '^[[:space:]]*name:[[:space:]]*["'"'"']?[A-Za-z0-9_-]*-data-key["'"'"']?[[:space:]]*(#.*)?$' "$f"; then
        echo -e "${RED}Error: $f holds the data-key Secret. Take it out of the file; ./deploy.sh data-key owns it.${NC}"
        exit 1
    fi
    echo -e "${YELLOW}Applying secrets for $NAME to project $PROJECT...${NC}"
    apply_manifest secrets.yaml
    echo -e "${GREEN}Secrets applied.${NC}"
}

# networkpolicy-agent.yaml closes public addresses. Agents in pods of their own that
# have neither the proxy nor networkpolicy-agent-public.yaml would then start but not
# reach the model, and nothing here would say so.
require_agents_way_out() {
    local env="{.spec.template.spec.containers[?(@.name==\"$API_DEPLOYMENT\")].env"
    [ -n "$(live_value "$API_DEPLOYMENT" "$env[?(@.name==\"WIZARD_AGENT_IMAGE\")].value}")" ] || return 0
    [ -z "$(live_value "$API_DEPLOYMENT" "$env[?(@.name==\"WIZARD_AGENT_PROXY\")].value}")" ] || return 0
    [ -z "$(oc get networkpolicy "$NAME-agent-public" -n "$PROJECT" --ignore-not-found -o name)" ] || return 0
    echo -e "${RED}The agents of $NAME have pods of their own but no way to the model provider under these network rules.${NC}" >&2
    echo "Nothing was applied. First set up the proxy, or apply networkpolicy-agent-public.yaml: README.md, \"The agents' way out\"." >&2
    exit 1
}

deploy_manifests() {
    echo -e "${YELLOW}Applying manifests for $NAME to project $PROJECT...${NC}"
    local m signin=0
    # A stack whose sign-in goes through Keycloak keeps it: its Route stays on the
    # proxy, and the web app's sign-in settings, which deployment-web.yaml lacks,
    # are set again after it is applied.
    signin_enabled && signin=1
    for m in "${MANIFESTS[@]}"; do
        if [ "$m" = route.yaml ] && [ "$signin" = 1 ]; then m=route-signin.yaml; fi
        if [ "$m" = deployment-web.yaml ] && [ "$signin" = 1 ]; then
            # The web app's manifest with the sign-in settings already in it, so
            # it rolls out once and never runs with the dev login behind the proxy.
            local env=() line
            while IFS= read -r line; do env+=("$line"); done < <(signin_env)  # no mapfile in macOS bash 3.2
            render_manifest "$SCRIPT_DIR/$m" | oc set env --local -f - "${env[@]}" -o yaml \
                | keep_live_images "$WEB_DEPLOYMENT" | oc apply -n "$PROJECT" -f -
            continue
        fi
        case "$m" in
            deployment-api.yaml) render_manifest "$SCRIPT_DIR/$m" | keep_live_images "$API_DEPLOYMENT" | oc apply -n "$PROJECT" -f - ; continue ;;
            deployment-web.yaml) render_manifest "$SCRIPT_DIR/$m" | keep_live_images "$WEB_DEPLOYMENT" | oc apply -n "$PROJECT" -f - ; continue ;;
            deployment-scanner.yaml) render_manifest "$SCRIPT_DIR/$m" | keep_live_images "$SCANNER_DEPLOYMENT" | oc apply -n "$PROJECT" -f - ; continue ;;
        esac
        apply_manifest "$m"
    done
    echo -e "${GREEN}Manifests applied. (Ensure ./deploy.sh secrets has run for this instance.)${NC}"
}

deploy_api() {
    ensure_registry_login
    ensure_buildx_builder
    # Build context is implementation_layer/ because the Dockerfile COPYs both
    # wizard_api/ and solution_wizard/ (BPMN generation).
    echo -e "${YELLOW}Building and pushing $API_DEPLOYMENT ($APP_VERSION)...${NC}"
    docker buildx build \
        --platform linux/amd64 \
        --provenance=false \
        --target production \
        --output type=registry,oci-mediatypes=false \
        --build-arg "APP_VERSION=${APP_VERSION}" \
        -t "$REGISTRY/$PROJECT/$API_DEPLOYMENT:latest" \
        -t "$REGISTRY/$PROJECT/$API_DEPLOYMENT:$APP_VERSION" \
        -f "$IMPL_DIR/wizard_api/Dockerfile" \
        "$IMPL_DIR"
    # The new build by its digest, and in the same rollout the runner: the one
    # `all` has just pushed, or else the digest the api's runner tag names now.
    local digest runner="${NEW_RUNNER_REF:-}"
    digest="$(image_digest "$API_DEPLOYMENT" "$APP_VERSION")" || exit 1
    if [ -z "$runner" ] && ! runner="$(runner_by_digest)"; then
        echo -e "${YELLOW}The sandbox runner is left as it is: build it with ./deploy.sh poc-runner${NC}"
        runner=""
    fi
    pin_deployment "$API_DEPLOYMENT" "$API_DEPLOYMENT" "$digest" "$runner"
    echo -e "${GREEN}$API_DEPLOYMENT deployed${NC}"
}

deploy_poc_runner() {
    ensure_registry_login
    ensure_buildx_builder
    # Build context is the poc-runner dir alone: the image installs gaik from
    # PyPI at a pinned version, so it needs no source from this repo.
    echo -e "${YELLOW}Building and pushing $POC_RUNNER_IMAGE ($APP_VERSION)...${NC}"
    docker buildx build \
        --platform linux/amd64 \
        --provenance=false \
        --output type=registry,oci-mediatypes=false \
        -t "$REGISTRY/$PROJECT/$POC_RUNNER_IMAGE:latest" \
        -t "$REGISTRY/$PROJECT/$POC_RUNNER_IMAGE:$APP_VERSION" \
        "$IMPL_DIR/deploy/poc-runner"
    local digest
    digest="$(image_digest "$POC_RUNNER_IMAGE" "$APP_VERSION")" || exit 1
    NEW_RUNNER_REF="$(pinned_ref "$POC_RUNNER_IMAGE" "$digest")"
    echo -e "${GREEN}$POC_RUNNER_IMAGE pushed: $NEW_RUNNER_REF${NC}"
    # `all` pins it with the api's own rollout; on its own, the api restarts
    # once to take the new runner.
    if [ "${1:-}" != nopin ] && deployment_exists "$API_DEPLOYMENT"; then
        local repo
        repo="$(current_repository "$API_DEPLOYMENT" "$API_DEPLOYMENT")" || exit 1
        digest="$(running_digest "$API_DEPLOYMENT" "$API_DEPLOYMENT")" || exit 1
        pin_deployment "$API_DEPLOYMENT" "$repo" "$digest" "$NEW_RUNNER_REF"
    fi
}

deploy_scanner() {
    ensure_registry_login
    ensure_buildx_builder
    # The build downloads the current ClamAV signatures into the image, so a
    # new pod scans before its first update; rebuild now and then to keep that
    # starting point fresh.
    echo -e "${YELLOW}Building and pushing $SCANNER_DEPLOYMENT ($APP_VERSION)...${NC}"
    docker buildx build \
        --platform linux/amd64 \
        --provenance=false \
        --output type=registry,oci-mediatypes=false \
        -t "$REGISTRY/$PROJECT/$SCANNER_DEPLOYMENT:latest" \
        -t "$REGISTRY/$PROJECT/$SCANNER_DEPLOYMENT:$APP_VERSION" \
        "$IMPL_DIR/deploy/scanner"
    # Its own manifest only: applying it touches no other deployment.
    render_manifest "$SCRIPT_DIR/deployment-scanner.yaml" | keep_live_images "$SCANNER_DEPLOYMENT" \
        | oc apply -n "$PROJECT" -f -
    local digest
    digest="$(image_digest "$SCANNER_DEPLOYMENT" "$APP_VERSION")" || exit 1
    pin_deployment "$SCANNER_DEPLOYMENT" "$SCANNER_DEPLOYMENT" "$digest"
    echo -e "${GREEN}$SCANNER_DEPLOYMENT deployed. Point the api at it (once):"
    echo -e "  oc set env deployment/$API_DEPLOYMENT -c $API_DEPLOYMENT WIZARD_MALWARE_SCANNER=$SCANNER_DEPLOYMENT:3310${NC}"
}

deploy_retention() {
    # Its own manifest only, like the scanner: applying it touches no deployment.
    # The job deletes sessions for good, so this shows what its first run would
    # remove and asks before installing it. Sessions to keep (a regression set, say)
    # are marked protected first. `all` leaves it out for the same reason.
    # The job runs in a pod of its own, without the api's environment, so the api's
    # period is read once and given to both the dry run and the job.
    local days=""
    days="$(oc exec -n "$PROJECT" "deployment/$API_DEPLOYMENT" -c "$API_DEPLOYMENT" -- \
        python -c 'from wizard_api.session_admin import retention_days; print(retention_days())')" \
        || days=""
    if ! [[ "$days" =~ ^[0-9]+$ ]]; then
        echo -e "${RED}The api's retention period could not be read; nothing installed.${NC}"
        exit 1
    fi
    echo -e "${YELLOW}Sessions unchanged for $days days, which the nightly removal would delete now (dry run):${NC}"
    oc exec -n "$PROJECT" "deployment/$API_DEPLOYMENT" -c "$API_DEPLOYMENT" -- \
        python -m wizard_api.session_admin purge --older-than "$days" \
        || { echo -e "${RED}Dry run failed; nothing installed.${NC}"; exit 1; }
    if [[ "$days" != "90" ]]; then
        echo -e "${YELLOW}The privacy notice and the help page say 90 days: change them to match.${NC}"
    fi
    local answer=""
    read -r -p "Install $NAME-session-retention, which deletes sessions unchanged for $days days every night at 02:40? [y/N] " answer || true
    if [[ "$answer" != "y" && "$answer" != "Y" ]]; then
        echo "Not installed."
        return
    fi
    apply_manifest cronjob-session-retention.yaml "$days"
    echo -e "${GREEN}$NAME-session-retention installed.${NC}"
}

# --- Database backups ---------------------------------------------------------
# Like retention, its own manifest only: `manifests` and `all` leave it out, and
# applying it touches no deployment. README.md, "Database backups".
BACKUP_KEY_SECRET="$NAME-backup-key"
BACKUP_JOB="$NAME-db-backup"

backup_key() {  # <public key file>: the OpenPGP public key the dumps are encrypted for
    # Only the public key goes to the project. Replacing it changes the key for
    # the next dumps; the earlier ones still need the earlier private key.
    local file="${1:-}"
    [ -n "$file" ] || { echo -e "${RED}Give the public key file: ./deploy.sh backup-key <file>${NC}"; exit 1; }
    [ -f "$file" ] || { echo -e "${RED}No file $file${NC}"; exit 1; }
    if grep -q 'PRIVATE KEY' "$file"; then
        echo -e "${RED}$file holds a private key; give the public key only.${NC}"; exit 1
    fi
    command -v gpg >/dev/null || { echo -e "${RED}gpg is needed to check the key${NC}"; exit 1; }
    local home keys; home="$(mktemp -d)"
    keys="$(GNUPGHOME="$home" gpg --batch --with-colons --show-keys "$file" 2>/dev/null || true)"
    # A binary (not armored) private key has no PRIVATE KEY header: gpg lists it as sec.
    if grep -q '^sec:' <<<"$keys"; then
        rm -rf "$home"; echo -e "${RED}$file holds a private key; give the public key only.${NC}"; exit 1
    fi
    if ! awk -F: '$1=="pub" && $12 ~ /E/ {ok=1} END {exit !ok}' <<<"$keys"; then
        rm -rf "$home"; echo -e "${RED}$file has no usable encryption key${NC}"; exit 1
    fi
    echo "Backups of $NAME will be encrypted for:"
    GNUPGHOME="$home" gpg --batch --show-keys --with-fingerprint "$file" 2>/dev/null | sed 's/^/  /'
    rm -rf "$home"
    oc create secret generic "$BACKUP_KEY_SECRET" -n "$PROJECT" \
        --from-file=public-key.asc="$file" --dry-run=client -o yaml | oc apply -n "$PROJECT" -f - >/dev/null
    echo -e "${GREEN}Secret $BACKUP_KEY_SECRET set; the next backup uses this key.${NC}"
}

deploy_backup() {  # install the nightly backup and take one now
    if ! oc get secret "$BACKUP_KEY_SECRET" -n "$PROJECT" >/dev/null 2>&1; then
        echo -e "${RED}No Secret $BACKUP_KEY_SECRET: run ./deploy.sh backup-key <public key file> first.${NC}"
        exit 1
    fi
    apply_manifest db-backup.yaml
    local job; job="$BACKUP_JOB-manual-$(date +%Y%m%d%H%M%S)"
    oc create job -n "$PROJECT" "$job" --from="cronjob/$BACKUP_JOB"
    # Wait until the job completes or fails, for as long as its deadline
    # (activeDeadlineSeconds 1200) and a minute for the pod to start.
    local state="" waited=0
    while :; do
        state="$(oc get job -n "$PROJECT" "$job" \
            -o jsonpath='{.status.conditions[?(@.status=="True")].type}' 2>/dev/null || true)"
        case " $state " in *" Complete "*|*" Failed "*) break ;; esac
        (( waited >= 1260 )) && break
        sleep 10; waited=$((waited + 10))
    done
    if [[ " $state " == *" Complete "* ]]; then
        oc logs -n "$PROJECT" "job/$job"
        echo -e "${GREEN}Backup taken; nightly at 02:20 Helsinki time.${NC}"
    else
        oc logs -n "$PROJECT" "job/$job" || true
        echo -e "${RED}Backup failed.${NC}"; exit 1
    fi
}

show_backups() {  # the latest backup run: its log lists the dumps kept
    local job
    job="$(oc get jobs -n "$PROJECT" --sort-by=.metadata.creationTimestamp -o name \
        | grep "/$BACKUP_JOB-" | tail -1 || true)"
    [ -n "$job" ] || { echo "No backup of $NAME has run yet."; exit 1; }
    oc get -n "$PROJECT" "$job"
    oc logs -n "$PROJECT" "$job"
}

deploy_web() {
    ensure_registry_login
    ensure_buildx_builder
    # NEXT_PUBLIC_* must be baked in at build time — pass them as build args.
    echo -e "${YELLOW}Building and pushing $WEB_DEPLOYMENT ($APP_VERSION)...${NC}"
    docker buildx build \
        --platform linux/amd64 \
        --provenance=false \
        --output type=registry,oci-mediatypes=false \
        --build-arg "NEXT_PUBLIC_SUPABASE_URL=${NEXT_PUBLIC_SUPABASE_URL:-}" \
        --build-arg "NEXT_PUBLIC_SUPABASE_ANON_KEY=${NEXT_PUBLIC_SUPABASE_ANON_KEY:-}" \
        --build-arg "NEXT_PUBLIC_DEV_AUTH=${NEXT_PUBLIC_DEV_AUTH:-false}" \
        --build-arg "NEXT_PUBLIC_APP_VERSION=${APP_VERSION}" \
        -t "$REGISTRY/$PROJECT/$WEB_DEPLOYMENT:latest" \
        -t "$REGISTRY/$PROJECT/$WEB_DEPLOYMENT:$APP_VERSION" \
        -f "$WEB_DIR/Dockerfile" \
        "$WEB_DIR"
    local digest
    digest="$(image_digest "$WEB_DEPLOYMENT" "$APP_VERSION")" || exit 1
    pin_deployment "$WEB_DEPLOYMENT" "$WEB_DEPLOYMENT" "$digest"
    echo -e "${GREEN}$WEB_DEPLOYMENT deployed${NC}"
}

# --- Sign-in through Keycloak (deploy/keycloak, signin-proxy.yaml) ----------
SIGNIN_DEPLOYMENT="$NAME-signin"
KEYCLOAK_HOST="gaik-keycloak-${PROJECT}.2.rahtiapp.fi"
WEB_HOST="${WEB_DEPLOYMENT}-${PROJECT}.2.rahtiapp.fi"

signin_enabled() {
    oc get deployment "$SIGNIN_DEPLOYMENT" -n "$PROJECT" >/dev/null 2>&1
}

signin_env() {
    # The web app checks the forwarded token itself (lib/proxy-auth.ts). The
    # keys come from Keycloak's Service; the issuer is its public address.
    # The sign-in proxy is one more hop in X-Forwarded-For after the router.
    # Sign-out goes to the proxy's /oauth2/sign_out, which also ends the
    # Keycloak session (--backend-logout-url in signin-proxy.yaml). The dev
    # account list has no use behind the proxy and is removed.
    printf '%s\n' \
        WIZARD_AUTH_MODE=proxy \
        "WIZARD_OIDC_ISSUER=https://$KEYCLOAK_HOST/realms/gaik" \
        "WIZARD_OIDC_JWKS_URL=http://gaik-keycloak:8080/realms/gaik/protocol/openid-connect/certs" \
        "WIZARD_OIDC_CLIENT_ID=$NAME" \
        WIZARD_OIDC_GROUP=wizard-user \
        WIZARD_TRUSTED_PROXY_HOPS=2 \
        WIZARD_DEV_USERS-
}

set_signin_env() {
    local env=() line
    while IFS= read -r line; do env+=("$line"); done < <(signin_env)  # no mapfile in macOS bash 3.2
    oc set env "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" "${env[@]}" >/dev/null
}

deploy_signin() {
    if ! oc get secret "$SIGNIN_DEPLOYMENT" -n "$PROJECT" >/dev/null 2>&1; then
        echo -e "${RED}Error: Secret $SIGNIN_DEPLOYMENT is missing. Register the stack in Keycloak first:${NC}"
        echo "  PROJECT=$PROJECT ../keycloak/deploy.sh add-client $NAME https://$WEB_HOST"
        exit 1
    fi
    # The proxy's pages (signin-templates/). A user the proxy turned away has no
    # proxy session to end, so the waiting page signs out at Keycloak itself.
    local sign_out="https://$KEYCLOAK_HOST/realms/gaik/protocol/openid-connect/logout?client_id=$NAME\&amp;post_logout_redirect_uri=https%3A%2F%2F$WEB_HOST%2F"
    sed -e "s#SIGN_OUT_URL_PLACEHOLDER#$sign_out#g" "$SCRIPT_DIR/signin-templates/error.html" \
        | oc create configmap "$SIGNIN_DEPLOYMENT-templates" -n "$PROJECT" --from-file=error.html=/dev/stdin \
            --dry-run=client -o yaml | oc apply -n "$PROJECT" -f -
    # Proxy first, then the Route, then the web app: at no point does the Route
    # lead to a web app that expects a proxy that is not there.
    apply_manifest signin-proxy.yaml
    # oauth2-proxy reads its pages when it starts: a changed page needs a restart.
    oc rollout restart "deployment/$SIGNIN_DEPLOYMENT" -n "$PROJECT" >/dev/null
    oc rollout status "deployment/$SIGNIN_DEPLOYMENT" -n "$PROJECT" --timeout=300s
    apply_manifest route-signin.yaml
    set_signin_env
    oc rollout status "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" --timeout=300s
    echo -e "${GREEN}Sign-in for $NAME now goes through Keycloak: https://$WEB_HOST${NC}"
    echo -e "${YELLOW}Run ./deploy.sh user-tokens next, also after a change of these settings: $API_DEPLOYMENT checks the users' own tokens only after it.${NC}"
}

# --- Network policies of the stack's own pods (networkpolicy-app.yaml) ---------
# Installed on their own, s4 first: a policy that misses a caller cuts the stack
# off. `netpol` checks the connections from inside the pods before and after
# applying and removes the policies again when an allowed one fails.

# The rule for users' tokens first: alone it would leave the api no other way out.
NETPOL_NAMES=(user-tokens api db web signin scanner)

# Run inside the api container. Each argument is label=host:port:allow|deny,
# or provider:allow, which takes the model provider's host from the pod's own
# environment and never prints it. Prints one line a target; exits 1 when an
# allowed target is not reachable, 2 when a denied one is.
NETPOL_PROBE='
import os, socket, sys, urllib.parse
def provider():
    url = os.environ.get("AZURE_ENDPOINT") or ""
    host = urllib.parse.urlparse(url).hostname
    if not host and os.environ.get("ANTHROPIC_FOUNDRY_RESOURCE"):
        host = os.environ["ANTHROPIC_FOUNDRY_RESOURCE"] + ".services.ai.azure.com"
    return host
code = 0
for arg in sys.argv[1:]:
    label, target = arg.split("=", 1)
    if target == "provider:allow":
        host, port, want = provider(), 443, "allow"
    else:
        host, port, want = target.rsplit(":", 2)
        port = int(port)
    if not host:
        print("  skip  " + label + ": not configured"); continue
    try:
        socket.getaddrinfo(host, port)
    except OSError:
        print("  skip  " + label + ": no such address here"); continue
    try:
        socket.create_connection((host, port), timeout=4).close(); got = "allow"
    except OSError:
        got = "deny"
    ok = got == want
    state = "reachable" if got == "allow" else "blocked"
    print(("  ok    " if ok else "  FAIL  ") + label + ": " + state)
    if not ok:
        code = max(code, 1 if want == "allow" else 2)
sys.exit(code)
'

netpol_probe_api() {
    local targets=(
        "database=$NAME-db:5432:allow"
        "scanner=$SCANNER_DEPLOYMENT:3310:allow"
        "cluster API=kubernetes.default.svc:443:allow"
        "model provider=provider:allow"
        "metadata address=169.254.169.254:80:deny"
    ) svc
    # Another stack's api in the same project, which this api must not reach.
    while IFS= read -r svc; do
        svc="${svc#service/}"
        if [[ "$svc" == wizard-v2*-api && "$svc" != "$API_DEPLOYMENT" ]]; then
            targets+=("another stack's api=$svc:8100:deny")
            break
        fi
    done < <(oc get svc -n "$PROJECT" -o name 2>/dev/null)
    oc exec -n "$PROJECT" "deployment/$API_DEPLOYMENT" -c "$API_DEPLOYMENT" -- \
        python3 -c "$NETPOL_PROBE" "${targets[@]}"
}

netpol_probe_web() {
    # The web app's own pod reaching its api, the one caller the api accepts.
    oc exec -n "$PROJECT" "deployment/$WEB_DEPLOYMENT" -- node -e "
        const s = require('net').connect(8100, '$API_DEPLOYMENT');
        s.setTimeout(4000);
        s.on('connect', () => { console.log('  ok    web app -> api: reachable'); s.destroy(); });
        s.on('timeout', () => { console.log('  FAIL  web app -> api: blocked'); process.exit(1); });
        s.on('error', () => { console.log('  FAIL  web app -> api: blocked'); process.exit(1); });"
}

netpol_probe_route() {
    local status
    status="$(curl -s -o /dev/null -m 15 -w '%{http_code}' "https://$WEB_HOST/" || true)"
    if [[ "$status" =~ ^[234] ]]; then
        echo "  ok    router -> web: HTTP $status"
    else
        echo "  FAIL  router -> web: HTTP ${status:-none}"; return 1
    fi
}

netpol_probe() {
    local failed=0 status=0
    netpol_probe_api || status=$?
    # 2: only a connection the policies will close is open, as expected before.
    [ "$status" -ne 0 ] && [ "$status" -ne 2 ] && failed=1
    netpol_probe_web || failed=1
    netpol_probe_route || failed=1
    return $failed
}

remove_netpol() {
    local n names=()
    for n in "${NETPOL_NAMES[@]}"; do names+=("networkpolicy/$NAME-$n"); done
    oc delete "${names[@]}" -n "$PROJECT" --ignore-not-found
}

deploy_netpol() {
    echo -e "${YELLOW}Network policies in $PROJECT now:${NC}"
    oc get networkpolicy -n "$PROJECT"
    echo -e "${YELLOW}Connections before (a denied one reachable here is what the policies close):${NC}"
    if ! netpol_probe; then
        echo -e "${RED}An allowed connection fails already; nothing applied.${NC}"
        exit 1
    fi
    apply_manifest networkpolicy-app.yaml
    if api_checks_tokens; then apply_manifest networkpolicy-user-tokens.yaml; fi
    sleep 5
    echo -e "${YELLOW}Connections with the policies:${NC}"
    local status=0
    netpol_probe_api || status=$?
    if [ "$status" -ne 0 ] && [ "$status" -ne 2 ]; then
        # The network plugin may still be programming the rules: once more.
        sleep 10; status=0
        echo -e "${YELLOW}Once more:${NC}"
        netpol_probe_api || status=$?
    fi
    if [ "$status" -ne 0 ] && [ "$status" -ne 2 ]; then
        echo -e "${RED}An allowed connection of the api fails; removing the policies.${NC}"
        remove_netpol; exit 1
    fi
    if ! netpol_probe_web || ! netpol_probe_route; then
        echo -e "${RED}The web app lost a connection; removing the policies.${NC}"
        remove_netpol; exit 1
    fi
    if [ "$status" -ne 0 ]; then
        echo -e "${YELLOW}Applied, but a connection they should close is still open: the cluster may not enforce egress policies.${NC}"
    fi
    echo -e "${GREEN}Network policies of $NAME applied. Run a sandbox test run and a sign-in before calling it done.${NC}"
}

# --- The api checks each user's own token (wizard_api/user_token.py) ----------

# What the api reads of the sign-in (wizard_api/user_token.py).
USER_TOKEN_SETTINGS=(WIZARD_OIDC_ISSUER WIZARD_OIDC_JWKS_URL WIZARD_OIDC_CLIENT_ID
    WIZARD_OIDC_GROUP WIZARD_OIDC_ADMIN WIZARD_OIDC_ADMIN_CLAIM)
USER_TOKEN_PROBE='
import sys, urllib.request
import wizard_api.user_token
urllib.request.urlopen(sys.argv[1], timeout=5)'

api_checks_tokens() {
    [ "$(oc get "deployment/$API_DEPLOYMENT" -n "$PROJECT" -o \
        jsonpath="{.spec.template.spec.containers[?(@.name==\"$API_DEPLOYMENT\")].env[?(@.name==\"WIZARD_AUTH_MODE\")].value}")" = proxy ]
}

deploy_user_tokens() {
    if ! signin_enabled; then
        echo -e "${RED}Error: $NAME does not sign its users in through Keycloak; run ./deploy.sh signin first.${NC}"
        exit 1
    fi
    # The key the web app makes the owner ids with: its name there, and the Secret and the
    # entry it is read from, which can have another name.
    local key secret="" entry="" line
    for key in WIZARD_PSEUDONYM_KEY NEXT_SERVER_ACTIONS_ENCRYPTION_KEY; do
        line="$(oc get "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" -o \
            jsonpath="{range .spec.template.spec.containers[0].env[?(@.name==\"$key\")]}{.valueFrom.secretKeyRef.name} {.valueFrom.secretKeyRef.key}{end}")"
        [ -n "$line" ] || continue
        read -r secret entry <<<"$line"
        break
    done
    if [ -z "$secret" ] || [ -z "$entry" ]; then
        echo -e "${RED}Error: $WEB_DEPLOYMENT does not read its owner key from a Secret. Nothing changed.${NC}"
        exit 1
    fi
    # The settings the running web app has, wherever they come from: with another
    # group or admin setting than the web app's, the api would refuse its calls.
    # One the web app does not have is removed from the api.
    local web_env setting value mode="" issuer="" client="" jwks="" env=(WIZARD_AUTH_MODE=proxy)
    if ! web_env="$(oc exec -n "$PROJECT" "deployment/$WEB_DEPLOYMENT" -- node -e '
        for (const [k, v] of Object.entries(process.env))
            if (k === "WIZARD_AUTH_MODE" || k.startsWith("WIZARD_OIDC_")) console.log(k + "=" + v.trim());')"; then
        echo -e "${RED}Error: the settings of $WEB_DEPLOYMENT could not be read. Nothing changed.${NC}"
        exit 1
    fi
    for setting in WIZARD_AUTH_MODE "${USER_TOKEN_SETTINGS[@]}"; do
        value="$(sed -n "s/^$setting=//p" <<<"$web_env")"
        case "$setting" in
            WIZARD_AUTH_MODE) mode="$value"; continue ;;
            WIZARD_OIDC_ISSUER) issuer="${value%/}" ;;
            WIZARD_OIDC_CLIENT_ID) client="$value" ;;
            WIZARD_OIDC_JWKS_URL) jwks="$value" ;;
        esac
        if [ -n "$value" ]; then env+=("$setting=$value"); else env+=("$setting-"); fi
    done
    if [ "$mode" != proxy ] || [ -z "$issuer" ] || [ -z "$client" ]; then
        echo -e "${RED}Error: $WEB_DEPLOYMENT does not have the Keycloak sign-in's settings; run ./deploy.sh signin first. Nothing changed.${NC}"
        exit 1
    fi
    # The way to the keys, where the api's outgoing connections are limited.
    local opened=""
    if oc get "networkpolicy/$NAME-api" -n "$PROJECT" >/dev/null 2>&1; then
        oc get "networkpolicy/$NAME-user-tokens" -n "$PROJECT" >/dev/null 2>&1 || opened=1
        apply_manifest networkpolicy-user-tokens.yaml
    fi
    # Without the keys nobody would get in, so the way to them is tried first.
    # A new rule can take a moment.
    local try reached=""
    for try in 1 2 3; do
        if oc exec -n "$PROJECT" "deployment/$API_DEPLOYMENT" -c "$API_DEPLOYMENT" -- \
            python3 -c "$USER_TOKEN_PROBE" "${jwks:-$issuer/protocol/openid-connect/certs}"; then
            reached=1; break
        fi
        [ -n "$opened" ] && [ "$try" -lt 3 ] || break
        sleep 5
    done
    if [ -z "$reached" ]; then
        if [ -n "$opened" ]; then
            oc delete "networkpolicy/$NAME-user-tokens" -n "$PROJECT" --ignore-not-found >/dev/null
        fi
        echo -e "${RED}Error: $API_DEPLOYMENT has no such check yet, or does not reach Keycloak. Update its image, and check that Keycloak's own network rule admits it. Nothing changed.${NC}"
        exit 1
    fi
    # A patch: `oc set env --from` cannot pick one entry of a Secret or name it otherwise.
    oc patch "deployment/$API_DEPLOYMENT" -n "$PROJECT" --type=strategic -p \
        "{\"spec\":{\"template\":{\"spec\":{\"containers\":[{\"name\":\"$API_DEPLOYMENT\",\"env\":[{\"name\":\"$key\",\"valueFrom\":{\"secretKeyRef\":{\"name\":\"$secret\",\"key\":\"$entry\"}}}]}]}}}}" >/dev/null
    oc set env "deployment/$API_DEPLOYMENT" -c "$API_DEPLOYMENT" -n "$PROJECT" "${env[@]}" >/dev/null
    oc rollout status "deployment/$API_DEPLOYMENT" -n "$PROJECT" --timeout=600s
    echo -e "${GREEN}$API_DEPLOYMENT checks each user's own token. Sign in as a user and as an admin and open a session; if that fails, run ./deploy.sh user-tokens-off.${NC}"
}

remove_user_tokens() {
    oc set env "deployment/$API_DEPLOYMENT" -c "$API_DEPLOYMENT" -n "$PROJECT" WIZARD_AUTH_MODE- \
        "${USER_TOKEN_SETTINGS[@]/%/-}" \
        WIZARD_PSEUDONYM_KEY- NEXT_SERVER_ACTIONS_ENCRYPTION_KEY- >/dev/null
    oc rollout status "deployment/$API_DEPLOYMENT" -n "$PROJECT" --timeout=600s
    oc delete "networkpolicy/$NAME-user-tokens" -n "$PROJECT" --ignore-not-found >/dev/null
}

remove_signin() {
    # The api first: its check knows no other sign-in than the proxy's.
    remove_user_tokens
    apply_manifest route.yaml
    oc set env "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" WIZARD_AUTH_MODE- WIZARD_OIDC_ISSUER- \
        WIZARD_OIDC_JWKS_URL- WIZARD_OIDC_CLIENT_ID- WIZARD_OIDC_GROUP- WIZARD_OIDC_LOGOUT_URL- \
        WIZARD_TRUSTED_PROXY_HOPS=1 >/dev/null
    oc rollout status "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" --timeout=300s
    # Removed, not scaled down: `manifests` keys on the proxy's Deployment.
    # The Secret and the Keycloak client stay, so `signin` can turn it on again.
    oc delete deployment,service "$SIGNIN_DEPLOYMENT" -n "$PROJECT" --ignore-not-found >/dev/null
    oc delete configmap "$SIGNIN_DEPLOYMENT-templates" -n "$PROJECT" --ignore-not-found >/dev/null
    echo -e "${GREEN}$NAME uses its own sign-in again; $SIGNIN_DEPLOYMENT removed.${NC}"
}

verify() {
    echo -e "${YELLOW}Route:${NC}";    oc get route "$WEB_DEPLOYMENT" -n "$PROJECT"
    show_images
    echo -e "${YELLOW}API env:${NC}";  oc set env deployment/$API_DEPLOYMENT --list -n "$PROJECT"
    echo -e "${YELLOW}API version (baked into the image, GET /health):${NC}"
    oc exec "deployment/$API_DEPLOYMENT" -n "$PROJECT" -- \
        python3 -c "import urllib.request,sys; sys.stdout.write(urllib.request.urlopen('http://localhost:8100/health').read().decode())" \
        2>/dev/null || echo "  (could not reach /health inside the pod)"
    echo -e "${YELLOW}API logs:${NC}"; oc logs deployment/$API_DEPLOYMENT -n "$PROJECT" --tail=40 || true
}

# --- Encryption at rest (README "Encryption at rest") -------------------------
# The keys live in the Secret $NAME-data-key (WIZARD_DATA_KEYS). They are read
# and written here without being printed and without going on a command line
# (a file only this user can read, removed at once); only their ids are shown.
DATA_KEY_SECRET="$NAME-data-key"

data_key_value() {  # prints the keys; exits on any error other than "not found"
    local out err errfile
    # oc's warnings go to stderr, kept apart so they never become part of the value.
    errfile="$(mktemp)"
    if ! out="$(oc get secret "$DATA_KEY_SECRET" -n "$PROJECT" -o jsonpath='{.data.WIZARD_DATA_KEYS}' 2>"$errfile")"; then
        err="$(cat "$errfile")"; rm -f "$errfile"
        case "$err" in
            *NotFound*|*"not found"*) return 0 ;;
            *) echo -e "${RED}Could not read $DATA_KEY_SECRET: $err${NC}" >&2; exit 1 ;;
        esac
    fi
    rm -f "$errfile"
    if [ -z "$out" ]; then
        echo -e "${RED}$DATA_KEY_SECRET exists without WIZARD_DATA_KEYS; fix it by hand.${NC}" >&2
        exit 1
    fi
    echo "$out" | base64 -d
}

data_key_ids() { tr ',' '\n' | sed 's/:.*//; s/^ *//' | paste -sd' ' -; }

data_key_write() {  # <value>: create or replace the Secret, never on a command line
    local dir
    dir="$(mktemp -d)"; chmod 700 "$dir"
    # Runs in a subshell so that the key file goes also when an oc call fails.
    (
        trap 'rm -rf "$dir"' EXIT
        umask 077; printf '%s' "$1" > "$dir/WIZARD_DATA_KEYS"
        if oc get secret "$DATA_KEY_SECRET" -n "$PROJECT" >/dev/null 2>&1; then
            oc create secret generic "$DATA_KEY_SECRET" -n "$PROJECT" --from-file="$dir/WIZARD_DATA_KEYS" \
                --dry-run=client -o yaml | oc replace -n "$PROJECT" -f - >/dev/null
        else
            oc create secret generic "$DATA_KEY_SECRET" -n "$PROJECT" --from-file="$dir/WIZARD_DATA_KEYS" >/dev/null
        fi
    )
}

data_key_new_entry() {  # <current keys>: a fresh "<id>:<key>" whose id is not among them
    local id
    id="k$(date +%Y%m%d%H%M%S)"
    if printf '%s' "$1" | data_key_ids | tr ' ' '\n' | grep -qx "$id"; then
        echo -e "${RED}Key id $id is in use; wait a second and run it again.${NC}" >&2; exit 1
    fi
    printf '%s:%s' "$id" "$(openssl rand -base64 32)"
}

data_key_status() {
    oc exec -n "$PROJECT" "deployment/$API_DEPLOYMENT" -c "$API_DEPLOYMENT" -- \
        python -m wizard_api.data_crypto status
}

data_key_wait() {  # the api re-encrypts at start, then serves
    oc rollout status "deployment/$API_DEPLOYMENT" -n "$PROJECT" --timeout=600s
    data_key_status
}

data_key_to_retention() {
    # The retention job reads the same rows as the api, in a pod of its own. One
    # installed before the instance had a key has no reference to the Secret, and
    # nothing else gives it one: without this its purge stops at the first
    # encrypted row and removes nothing. A job installed later has the reference
    # in its manifest. The job reads the Secret at each run, so a later change of
    # the keys needs nothing here.
    local job="cronjob/$NAME-session-retention"
    oc get "$job" -n "$PROJECT" >/dev/null 2>&1 || return 0
    oc set env "$job" -n "$PROJECT" --from="secret/$DATA_KEY_SECRET" >/dev/null
    echo -e "${GREEN}$NAME-session-retention reads the key too, from its next run.${NC}"
}

data_key() {  # new | rotate | retire | status
    local current entry
    current="$(data_key_value)"
    case "${1:-status}" in
        new)
            if [ -n "$current" ]; then
                echo -e "${RED}$DATA_KEY_SECRET already holds keys ($(printf '%s' "$current" | data_key_ids)); use rotate.${NC}"
                exit 1
            fi
            entry="$(data_key_new_entry "")"
            data_key_write "$entry"
            # Points a live api at the Secret without applying its manifest; the
            # change itself restarts the api.
            oc set env "deployment/$API_DEPLOYMENT" -n "$PROJECT" --containers="$API_DEPLOYMENT" \
                --from="secret/$DATA_KEY_SECRET" >/dev/null
            data_key_to_retention
            echo -e "${GREEN}Key ${entry%%:*} made; the api encrypts with it from this start.${NC}"
            echo -e "${YELLOW}The Secret is the only copy of the key: store a copy outside the cluster now (README, Encryption at rest).${NC}"
            data_key_wait ;;
        rotate)
            [ -n "$current" ] || { echo -e "${RED}No keys yet: data-key new${NC}"; exit 1; }
            entry="$(data_key_new_entry "$current")"
            data_key_write "$entry,$current"
            data_key_to_retention
            echo -e "${GREEN}Key ${entry%%:*} put first; keys now: $(data_key_value | data_key_ids).${NC}"
            echo -e "${YELLOW}The Secret is the only copy of the key: store a copy outside the cluster now (README, Encryption at rest).${NC}"
            oc rollout restart "deployment/$API_DEPLOYMENT" -n "$PROJECT" >/dev/null
            data_key_wait ;;
        retire)
            [ -n "$current" ] || { echo -e "${RED}No keys.${NC}"; exit 1; }
            local first report
            first="$(printf '%s' "$current" | data_key_ids | cut -d' ' -f1)"
            report="$(data_key_status)"
            echo "$report"
            # The running api must already encrypt with the Secret's first key
            # (it was restarted after the change) and have nothing left on any other.
            if ! echo "$report" | grep -q "^data at rest encrypted with key $first; 0 values not on it\$"; then
                echo -e "${RED}The api does not yet encrypt everything with $first; restart it first. The old keys stay.${NC}"
                exit 1
            fi
            data_key_write "${current%%,*}"
            data_key_to_retention
            echo -e "${GREEN}Only $(data_key_value | data_key_ids) is kept.${NC}"
            oc rollout restart "deployment/$API_DEPLOYMENT" -n "$PROJECT" >/dev/null
            data_key_wait ;;
        status) data_key_status ;;
        *) print_usage; exit 1 ;;
    esac
}

[ $# -eq 0 ] && { print_usage; exit 1; }
require_project
require_valid_instance

# `render` needs no cluster: it is what the manifest tests and a curious
# operator use to see exactly what `manifests` / `secrets` would apply.
if [ "$1" = "render" ]; then
    [ $# -eq 2 ] || { print_usage; exit 1; }
    render_manifest "$SCRIPT_DIR/$2"
    exit 0
fi

check_oc_login

case "$1" in
    secrets)    deploy_secrets ;;
    manifests)  require_agents_way_out; deploy_manifests ;;
    api)        check_docker; require_pushed_commit; deploy_api ;;
    web)        check_docker; require_pushed_commit; deploy_web ;;
    poc-runner) check_docker; require_pushed_commit; deploy_poc_runner ;;
    scanner)    check_docker; require_pushed_commit; deploy_scanner ;;
    retention)  deploy_retention ;;
    netpol)     deploy_netpol ;;
    netpol-off) remove_netpol; echo -e "${GREEN}Network policies of $NAME removed.${NC}" ;;
    backup-key) [ $# -eq 2 ] || { print_usage; exit 1; }; backup_key "$2" ;;
    backup)     deploy_backup ;;
    backups)    show_backups ;;
    all)        check_docker; require_pushed_commit; require_agents_way_out; deploy_scanner; deploy_manifests; deploy_poc_runner nopin; deploy_api; deploy_web ;;
    pin)        [ $# -le 2 ] || { print_usage; exit 1; }; pin_stack "${2:-}" ;;
    signin)     deploy_signin ;;
    signin-off) remove_signin ;;
    user-tokens)     deploy_user_tokens ;;
    user-tokens-off) remove_user_tokens ;;
    data-key)   data_key "${2:-status}" ;;
    verify)     verify ;;
    *)          print_usage; exit 1 ;;
esac

echo -e "${GREEN}Done!${NC}"
