#!/bin/sh
# Deploys the stack to the local k3s cluster with an OpenShift-like arbitrary UID, checks the network
# policies, and runs the stack tests against it through port-forwards.
# Usage: test.sh [--keep]   (default deletes the namespaces afterwards)
# It stops without changing anything when one of the namespaces exists already.
# The compose stack must be stopped first: the port-forwards use the same local ports.
set -u
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
ctx=${KUBE_CONTEXT:-colima-k8s}
k() { kubectl --context "$ctx" "$@"; }
fail=0

# This deploys a test version over the stack's namespace and deletes the namespace at the end, so it never
# starts on a cluster that has one already: that could be a stack in use.
existing=$(k get namespace gaik-aiops aiops-producer-test aiops-outsider-test --ignore-not-found -o name) || exit 1
if [ -n "$existing" ]; then
  echo "On '$ctx' there is already:" $existing
  echo "Nothing was changed. If it is left from an earlier test run (--keep), delete it by hand first."
  exit 1
fi

echo "== images (built inside the k3s VM)"
docker --context "$ctx" build -q -t gaik-aiops/collection-sink:local "$root/shared/collection/sink" >/dev/null || exit 1
docker --context "$ctx" build -q -t gaik-aiops/mlflow:local "$root/deploy/compose/mlflow" >/dev/null || exit 1
docker --context "$ctx" build -q -t gaik-aiops/session-scores:local "$root/wp5-a1/session_scores" >/dev/null || exit 1

echo "== apply"
kubectl kustomize --load-restrictor LoadRestrictionsNone "$here/overlays/local" | k apply -f - >/dev/null || exit 1
k apply -f "$here/overlays/local/test-namespaces.yaml" >/dev/null || exit 1
k -n gaik-aiops rollout status statefulset/postgres --timeout=300s >/dev/null || exit 1
for d in sink mlflow session-history otel-collector prometheus alertmanager grafana grafana-setup; do
  k -n gaik-aiops rollout status "deploy/$d" --timeout=300s >/dev/null || { echo "FAIL  $d did not become ready"; exit 1; }
done
echo "ok    all workloads ready as UID $(k -n gaik-aiops get pod postgres-0 -o jsonpath='{.spec.securityContext.runAsUser}')"

echo "== network policies"
# New pods reach the policy rules a few seconds after they start, hence the sleep.
probe() {  # namespace url expected
  code=$(k -n "$1" run "np-$(date +%s)-$$" --rm -i --restart=Never --image=curlimages/curl:8.11.1 \
    --image-pull-policy=IfNotPresent --quiet --command -- \
    sh -c "sleep 10; curl -s -o /dev/null -m 5 -w '%{http_code}' $2" 2>/dev/null | head -c 3)
  # No code at all means that the test pod never ran, which proves neither.
  if { [ "$3" = allow ] && [ -n "$code" ] && [ "$code" != 000 ]; } || { [ "$3" = deny ] && [ "$code" = 000 ]; }; then
    echo "ok    $3  $1 -> ${2##*//}"
  else
    echo "FAIL  expected $3, got ${code:-nothing}: $1 -> ${2##*//}"; fail=1
  fi
}
post="-X POST -H 'Content-Type: application/json' -d '{}'"
otlp="$post http://otel-collector.gaik-aiops.svc:4321/v1/traces"
probe aiops-producer-test "$otlp" allow
probe aiops-producer-test "$post http://otel-collector.gaik-aiops.svc:4323/v1/traces" allow
# The way in without a token answers inside the collector's pod only, not even to the stack's own pods.
collector_ip=$(k -n gaik-aiops get pod -l app.kubernetes.io/name=otel-collector -o jsonpath='{.items[0].status.podIP}')
probe gaik-aiops "$post http://$collector_ip:4321/v1/traces" allow
probe gaik-aiops "$post http://$collector_ip:4318/v1/traces" deny
# gRPC speaks HTTP/2 only: without this option an open port would look closed.
probe gaik-aiops "--http2-prior-knowledge $post http://$collector_ip:4317/" deny
history="$post http://session-history.gaik-aiops.svc:4330/v1/history"
# From other namespaces only the environment's https address leads to it.
probe gaik-aiops "$history" allow
probe aiops-producer-test "$history" deny
probe aiops-outsider-test "$history" deny
probe aiops-producer-test "http://mlflow.gaik-aiops.svc:5000/health" deny
probe aiops-producer-test "http://sink.gaik-aiops.svc:4319/healthz" deny
probe aiops-outsider-test "$otlp" deny
probe aiops-outsider-test "$post http://otel-collector.gaik-aiops.svc:4323/v1/traces" deny
probe gaik-aiops "http://sink:4319/healthz" allow

echo "== stack tests through port-forwards"
pids=""
for m in svc/postgres:55432:5432 deploy/otel-collector:4318:4318 deploy/otel-collector:4321:4321 \
         deploy/otel-collector:4322:4322 deploy/otel-collector:4323:4323 svc/mlflow:5000:5000 svc/prometheus:9090:9090 \
         svc/alertmanager:9093:9093 svc/grafana:3000:3000; do
  target=${m%%:*}; ports=${m#*:}
  k -n gaik-aiops port-forward "$target" "$ports" >/dev/null 2>&1 &
  pids="$pids $!"
done
for url in http://127.0.0.1:5000/health http://127.0.0.1:3000/api/health http://127.0.0.1:9090/-/ready; do
  i=0; until curl -sf -o /dev/null "$url"; do i=$((i+1)); [ "$i" -gt 30 ] && break; sleep 2; done
done
out=$(mktemp)
if (cd "$root/shared/collection/sink" && uv run --quiet --python 3.12 --extra dev pytest -q -rs) >"$out" 2>&1; then
  if grep -q SKIPPED "$out"; then cat "$out"; echo "FAIL  stack tests were skipped"; fail=1; else echo "ok    $(tail -1 "$out")"; fi
else
  cat "$out"; echo "FAIL  stack tests"; fail=1
fi
rm -f "$out"
kill $pids 2>/dev/null

if [ "${1:-}" != --keep ]; then
  k delete -f "$here/overlays/local/test-namespaces.yaml" --wait=false >/dev/null
  k delete namespace gaik-aiops --wait=false >/dev/null
fi
[ "$fail" = 0 ] && echo "all checks passed" || echo "some checks failed"
exit "$fail"
