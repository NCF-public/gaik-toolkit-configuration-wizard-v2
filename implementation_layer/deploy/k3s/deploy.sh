#!/bin/bash
# Installs the Solution Wizard v2 on a single-node k3s cluster, with the agent and the PoC test runs
# on Amazon Bedrock. It reuses the OpenShift manifests in ../openshift unchanged: they are rendered
# here (names, images) and patched for what k3s does not do by itself. Run on the k3s node after
# build-images.sh, with the same version:
#   implementation_layer/deploy/k3s/deploy.sh [version]
# Settings (environment, all optional):
#   WIZARD_NAMESPACE  default wizard
#   AWS_REGION        default eu-north-1; the Bedrock region, also written into litellm.yaml
#   AGENT_MODEL       default eu.anthropic.claude-sonnet-4-6 (the agent)
#   SMALL_MODEL       default eu.anthropic.claude-haiku-4-5-20251001-v1:0 (the agent's small model)
#   POC_MODEL         default claude-haiku: the gateway model the PoC test runs use
#                     (claude-haiku or claude-sonnet, see litellm.yaml)
#   BEDROCK_GUARDRAIL_ID, BEDROCK_GUARDRAIL_VERSION
#                     optional: the gateway checks every PoC run's request and answer with this
#                     Bedrock guardrail (aws/guardrail.json); unset, it uses none
# Secrets are made on the first run only and never printed. The development sign-in passwords are
# written to ~/wizard-dev-users.txt (mode 600) on the node.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OS="$HERE/../openshift"
V="${1:-$(git -C "$HERE" describe --tags --always)}"
NS="${WIZARD_NAMESPACE:-wizard}"
NAME=wizard-v2
REGION="${AWS_REGION:-eu-north-1}"
AGENT_MODEL="${AGENT_MODEL:-eu.anthropic.claude-sonnet-4-6}"
SMALL_MODEL="${SMALL_MODEL:-eu.anthropic.claude-haiku-4-5-20251001-v1:0}"
POC_MODEL="${POC_MODEL:-claude-haiku}"
GUARDRAIL_ID="${BEDROCK_GUARDRAIL_ID:-}"
GUARDRAIL_VERSION="${BEDROCK_GUARDRAIL_VERSION:-DRAFT}"
KC="sudo k3s kubectl"
K="$KC -n $NS"

# The OpenShift manifests name the project's internal registry; the images were imported locally
# under wizard.invalid/, a registry name that never resolves (build-images.sh). Every container that
# runs one of them gets imagePullPolicy Never, so a node that lacks the image says so and pulls
# nothing. The PoC runs' Job is made by the API without a pull policy; its image name alone keeps
# a pull from going anywhere.
IMG=wizard.invalid/wizard
REG="image-registry.apps.2.rahti.csc.fi/local/$NAME-\([a-z-]*\):latest"
render() {
  sed -e "s/PROJECT_PLACEHOLDER/local/g" -e "s/NAME_PLACEHOLDER/$NAME/g" -e "s/RETENTION_DAYS_PLACEHOLDER/90/g" \
      -e "s#^\( *\)image: $REG\$#\1image: $IMG-\2:$V\n\1imagePullPolicy: Never#" \
      -e "s#$REG#$IMG-\1:$V#g" "$1"
}

$KC create namespace "$NS" --dry-run=client -o yaml | $KC apply -f - >/dev/null

if ! $K get secret "$NAME-db" >/dev/null 2>&1; then
  umask 077
  P=$(openssl rand -hex 24); P1=$(openssl rand -hex 12); P2=$(openssl rand -hex 12)
  $K create secret generic "$NAME-db" --from-literal=database-user=wizard --from-literal=database-password="$P" \
     --from-literal=database-name=wizard_v2 \
     --from-literal=database-url="postgresql+psycopg://wizard:$P@$NAME-db:5432/wizard_v2" >/dev/null
  $K create secret generic "$NAME-web" --from-literal=NEXT_SERVER_ACTIONS_ENCRYPTION_KEY="$(openssl rand -base64 32)" \
     --from-literal=WIZARD_DEV_USERS="dev@gaik.local:$P1,dev2@gaik.local:$P2" >/dev/null
  $K create secret generic "$NAME-token" --from-literal=WIZARD_API_TOKEN="$(openssl rand -hex 32)" >/dev/null
  printf 'dev@gaik.local %s\ndev2@gaik.local %s\n' "$P1" "$P2" > ~/wizard-dev-users.txt
fi

# The PoC test runs speak the Azure OpenAI API (gaik's azure provider) and read AZURE_* from the
# Secret gaik-demo-api-keys. Here they reach the in-cluster gateway (litellm.yaml), which calls
# Bedrock with the node's instance role; a run holds only the gateway's key. The gateway serves the
# one model POC_MODEL names and no other, so that key reaches that model only. It has no database,
# so it keeps no keys of its own and no spend limit: the day's cost alarm
# (aws/token-cost-alarm.json) and wizard-power.sh, which blocks model calls, bound the spend.
grep -q "^      - model_name: $POC_MODEL\$" "$HERE/litellm.yaml" || {
  echo "POC_MODEL=$POC_MODEL is not a model in litellm.yaml" >&2; exit 1; }
$K get secret wizard-litellm >/dev/null 2>&1 || \
  $K create secret generic wizard-litellm --from-literal=master-key="sk-$(openssl rand -hex 24)" >/dev/null
LK=$($K get secret wizard-litellm -o jsonpath='{.data.master-key}' | base64 -d)
$K create secret generic gaik-demo-api-keys \
   --from-literal=ANTHROPIC_DEFAULT_SONNET_MODEL="$AGENT_MODEL" \
   --from-literal=AZURE_API_KEY="$LK" \
   --from-literal=AZURE_ENDPOINT="http://wizard-litellm.$NS.svc.cluster.local:4000" \
   --from-literal=AZURE_API_VERSION=2025-03-01-preview \
   --from-literal=AZURE_DEPLOYMENT="$POC_MODEL" \
   --dry-run=client -o yaml | $K apply -f - >/dev/null
unset LK
if [ -n "$GUARDRAIL_ID" ]; then
  GR=(-e "s/^#GR /    /" -e "s/__GR_ID__/$GUARDRAIL_ID/" -e "s/__GR_VERSION__/$GUARDRAIL_VERSION/")
else
  GR=(-e "/^#GR /d")
fi
# Only POC_MODEL's entry of model_list is kept.
awk -v keep="$POC_MODEL" '
  /^      - model_name: / { inlist = 1; on = ($3 == keep) }
  inlist && !/^      - model_name: / && !/^        / { inlist = 0 }
  !inlist || on
' "$HERE/litellm.yaml" | sed -e "s/eu-north-1/$REGION/g" "${GR[@]}" | $K apply -f - >/dev/null

for m in pvc-sessions.yaml postgres.yaml services.yaml rbac.yaml deployment-scanner.yaml \
         deployment-api.yaml deployment-web.yaml networkpolicy-sandbox.yaml cronjob-session-retention.yaml; do
  render "$OS/$m" | $K apply -f - >/dev/null
done

# OpenShift gives a pod a non-root uid of its own; k3s does not, so the pods set one.
for d in "$NAME-api" "$NAME-scanner"; do
  $K patch deploy "$d" --type=merge \
     -p '{"spec":{"template":{"spec":{"securityContext":{"runAsUser":1001,"runAsGroup":1001,"fsGroup":1001}}}}}' >/dev/null
done
$K patch cronjob "$NAME-session-retention" --type=merge \
   -p '{"spec":{"jobTemplate":{"spec":{"template":{"spec":{"securityContext":{"runAsUser":1001,"runAsGroup":1001,"fsGroup":1001}}}}}}}' >/dev/null

# The agent on Bedrock: Claude Code reads these, and the AWS SDK takes the node's instance role
# from the metadata service (IMDSv2, hop limit 2), so no key is stored anywhere.
BEDROCK=(HOME=/tmp CLAUDE_CODE_USE_BEDROCK=1 "AWS_REGION=$REGION"
         "ANTHROPIC_MODEL=$AGENT_MODEL" "ANTHROPIC_DEFAULT_HAIKU_MODEL=$SMALL_MODEL")
$K set env "deploy/$NAME-api" -c "$NAME-api" "${BEDROCK[@]}" \
   "WIZARD_POC_RUNNER_IMAGE=$IMG-poc-runner:$V" >/dev/null
$K set env "deploy/$NAME-api" -c agent "${BEDROCK[@]}" >/dev/null

# One small node: the API pod's CPU requests (1 CPU in all for Rahti's shared nodes) would leave no room for the
# sign-in proxy, Keycloak and the PoC runs; it stays allowed to use up to its limit.
$K patch deploy "$NAME-api" --type=strategic -p "{\"spec\":{\"template\":{\"spec\":{\"containers\":[
   {\"name\":\"$NAME-api\",\"resources\":{\"requests\":{\"cpu\":\"250m\"}}},
   {\"name\":\"agent\",\"resources\":{\"requests\":{\"cpu\":\"250m\"}}}]}}}}" >/dev/null

# The first start migrates the database before it answers: give it time before the liveness probe.
$K patch deploy "$NAME-api" --type=json \
   -p '[{"op":"replace","path":"/spec/template/spec/containers/0/livenessProbe/initialDelaySeconds","value":90}]' >/dev/null

# k3s serves Ingresses with Traefik. The site is served on 443 only (Traefik's self-signed
# certificate), so the sign-in and the session never travel unencrypted on port 80.
cat <<I | $K apply -f - >/dev/null
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: $NAME-web
  annotations:
    traefik.ingress.kubernetes.io/router.entrypoints: websecure
    traefik.ingress.kubernetes.io/router.tls: "true"
spec:
  rules:
    - http:
        paths:
          - {path: /, pathType: Prefix, backend: {service: {name: $NAME-web, port: {number: 3000}}}}
I

# Behind Keycloak (keycloak.sh signin), the web app keeps its sign-in settings.
if $K get deploy "$NAME-signin" >/dev/null 2>&1; then "$HERE/keycloak.sh" signin-env; fi

$K rollout status "deploy/$NAME-api" --timeout=10m
$K rollout status "deploy/$NAME-web" --timeout=5m
echo "installed $V in namespace $NS"
