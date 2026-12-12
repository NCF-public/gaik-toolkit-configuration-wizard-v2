#!/usr/bin/env bash
# Checks networkpolicy-app.yaml against a local Kubernetes cluster.
#
#   KUBE_CONTEXT=colima-k8s ./test-app-network.sh [--keep]
#
# Creates a throwaway namespace with stand-ins for this stack's api, database,
# web app, sign-in proxy and scanner, for a second stack's api and for Keycloak,
# applies the policies as deploy.sh renders them (with the sandbox run's
# policy), and probes from pods that carry the callers' labels: the api, the
# web app, the sign-in proxy, a sandbox run, the session removal job, a pod of
# the other stack, an unrelated pod and the OpenShift router (a pod in a
# namespace with the router's label). Every check must pass; removing the
# policies makes the denied ones succeed, so the result depends on them.
#
# The context is required and must not be a shared cluster: the script creates
# and deletes two namespaces.
set -euo pipefail

CTX="${KUBE_CONTEXT:?set KUBE_CONTEXT to a local cluster, e.g. colima-k8s}"
NS="${NAMESPACE:-wizard-app-net-test}"
ROUTER_NS="$NS-router"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
STANDIN=busybox:1.36
PROBE=curlimages/curl:8.11.1

k() { kubectl --context "$CTX" -n "$NS" "$@"; }

# The sandbox run's labels, taken from the rendered Job rather than repeated here.
run_labels="$(DRY_RUN=1 INSTANCE= "$HERE/scripts/submit-sandbox-job.sh" app-net-test-session "$PROBE" |
  sed -n '/^  template:/,/^    spec:/p' | grep -E '^        [a-z]' | sed -e 's/^ *//' -e 's/: /=/' | paste -sd, -)"
case "$run_labels" in *wizard-v2/instance=wizard-v2*) ;; *) echo "could not read the run labels: $run_labels" >&2; exit 1 ;; esac

kubectl --context "$CTX" create namespace "$NS" >/dev/null
kubectl --context "$CTX" create namespace "$ROUTER_NS" >/dev/null
kubectl --context "$CTX" label namespace "$ROUTER_NS" policy-group.network.openshift.io/ingress= >/dev/null
for n in "$NS" "$ROUTER_NS"; do
  kubectl --context "$CTX" label namespace "$n" pod-security.kubernetes.io/enforce=restricted >/dev/null
done
KEEP="${1:-}"
trap '[ "$KEEP" = "--keep" ] || kubectl --context "$CTX" delete namespace "$NS" "$ROUTER_NS" --wait=false >/dev/null' EXIT

POD_SECURITY='"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":10001,"seccompProfile":{"type":"RuntimeDefault"}}'
CONTAINER_SECURITY='"securityContext":{"allowPrivilegeEscalation":false,"readOnlyRootFilesystem":true,"capabilities":{"drop":["ALL"]}}'

# A stand-in listens on the real port: a policy matches the pod port, not the
# Service port. Its Service selects it by a label of its own, so a probe that
# carries the same app label is never behind the Service.
standin() {  # standin <name> <port>
  k apply -f - >/dev/null <<EOF
apiVersion: apps/v1
kind: Deployment
metadata: {name: $1}
spec:
  replicas: 1
  selector: {matchLabels: {app: $1, standin: "yes"}}
  template:
    metadata: {labels: {app: $1, standin: "yes"}}
    spec:
      automountServiceAccountToken: false
      securityContext: {runAsNonRoot: true, runAsUser: 10001, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: web
          image: $STANDIN
          command: [httpd, -f, -p, "$2", -h, /tmp]
          securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
---
apiVersion: v1
kind: Service
metadata: {name: $1}
spec:
  selector: {app: $1, standin: "yes"}
  ports: [{port: $2, targetPort: $2}]
EOF
}

probe() {  # probe <name> <labels> [namespace]
  kubectl --context "$CTX" -n "${3:-$NS}" run "$1" --image="$PROBE" --labels="$2" --restart=Never --command \
    --overrides='{"spec":{'"$POD_SECURITY"',"containers":[{"name":"probe","image":"'"$PROBE"'","command":["sleep","900"],'"$CONTAINER_SECURITY"'}]}}' \
    -- sleep 900 >/dev/null
}

standin wizard-v2-api 8100
standin wizard-v2-db 5432
standin wizard-v2-web 3000
standin wizard-v2-signin 4180
standin wizard-v2-scanner 3310
standin wizard-v2-s4-api 8100
standin gaik-keycloak 8080

# The policy allows the cluster API on 6443, its endpoints' port on OpenShift.
# A local cluster may serve it on another port (colima's k3s picks one), so the
# rendered policy names that port instead; the rule is otherwise the same.
api_port="$(kubectl --context "$CTX" get endpointslice -n default -l kubernetes.io/service-name=kubernetes \
  -o jsonpath='{.items[0].ports[0].port}')"
[ -n "$api_port" ] || { echo "could not read the cluster API's port" >&2; exit 1; }
[ "$api_port" = 6443 ] || echo "note: the cluster API's endpoints listen on $api_port here; testing with that port for 6443"
PROJECT=test INSTANCE= bash "$HERE/deploy.sh" render networkpolicy-app.yaml |
  sed "s/{protocol: TCP, port: 6443}/{protocol: TCP, port: $api_port}/" | k apply -f - >/dev/null
PROJECT=test INSTANCE= bash "$HERE/deploy.sh" render networkpolicy-sandbox.yaml | k apply -f - >/dev/null

probe as-api app=wizard-v2-api
probe as-web app=wizard-v2-web
probe as-signin app=wizard-v2-signin
probe as-run "$run_labels"
probe as-retention app=wizard-v2-session-retention
probe as-other app=wizard-v2-s4-api
probe as-unrelated app=something-else
probe as-router app=router "$ROUTER_NS"

k rollout status deploy/wizard-v2-api deploy/wizard-v2-db deploy/wizard-v2-web deploy/wizard-v2-signin \
  deploy/wizard-v2-scanner deploy/wizard-v2-s4-api deploy/gaik-keycloak --timeout=180s >/dev/null
k wait --for=condition=Ready pod --all --timeout=180s >/dev/null
kubectl --context "$CTX" -n "$ROUTER_NS" wait --for=condition=Ready pod/as-router --timeout=180s >/dev/null

fail=0
# The network plugin programs the rules for a new pod a few seconds after it is
# Ready, so each check is retried until it settles.
expect() {  # expect <allow|deny> <from pod> <description> <url>
  local ns="$NS" got
  [ "$2" = as-router ] && ns="$ROUTER_NS"
  for _ in 1 2 3 4 5; do
    if kubectl --context "$CTX" -n "$ns" exec "$2" -- curl -sk -o /dev/null --connect-timeout 3 --max-time 6 "$4" 2>/dev/null; then got=allow; else got=deny; fi
    [ "$got" = "$1" ] && break
    sleep 2
  done
  if [ "$got" = "$1" ]; then echo "ok    $1  $2: $3"; else echo "FAIL  expected $1, got $got: $2: $3"; fail=1; fi
}

S="$NS.svc.cluster.local"

# The api pod, where the agent runs: what the api needs and nothing else.
expect allow as-api "its database"                 "http://wizard-v2-db.$S:5432/"
expect allow as-api "its scanner"                  "http://wizard-v2-scanner.$S:3310/"
expect allow as-api "Kubernetes API server"        "https://kubernetes.default.svc.cluster.local/"
expect allow as-api "public HTTPS (port 443)"      "https://example.com/"
expect deny  as-api "the other stack's api"        "http://wizard-v2-s4-api.$S:8100/"
expect deny  as-api "Keycloak"                     "http://gaik-keycloak.$S:8080/"
expect deny  as-api "its own web app"              "http://wizard-v2-web.$S:3000/"
expect deny  as-api "cloud metadata address"       "http://169.254.169.254/"
expect deny  as-api "public HTTP (port 80)"        "http://example.com/"

# Each pod's callers.
expect allow as-web       "web app -> api"         "http://wizard-v2-api.$S:8100/"
expect allow as-run       "sandbox run -> api"     "http://wizard-v2-api.$S:8100/"
expect allow as-retention "session removal -> db"  "http://wizard-v2-db.$S:5432/"
expect allow as-retention "session removal -> api" "http://wizard-v2-api.$S:8100/"
expect allow as-signin    "sign-in proxy -> web"   "http://wizard-v2-web.$S:3000/"
expect allow as-router    "router -> web"          "http://wizard-v2-web.$S:3000/"
expect allow as-router    "router -> sign-in"      "http://wizard-v2-signin.$S:4180/"

# Nobody else.
for from in as-other as-unrelated; do
  expect deny $from "-> api"     "http://wizard-v2-api.$S:8100/"
  expect deny $from "-> db"      "http://wizard-v2-db.$S:5432/"
  expect deny $from "-> web"     "http://wizard-v2-web.$S:3000/"
  expect deny $from "-> sign-in" "http://wizard-v2-signin.$S:4180/"
  expect deny $from "-> scanner" "http://wizard-v2-scanner.$S:3310/"
done
expect deny as-router "router -> api"          "http://wizard-v2-api.$S:8100/"
expect deny as-router "router -> db"           "http://wizard-v2-db.$S:5432/"
expect deny as-web    "web app -> db"          "http://wizard-v2-db.$S:5432/"
expect deny as-run    "sandbox run -> db"      "http://wizard-v2-db.$S:5432/"

exit $fail
