#!/usr/bin/env bash
# The keys of the wizard installs, for their way in to the collector (port 4323): one key for each
# install, in the Secret aiops-otlp-wizard-installs that create-secrets.sh makes. The collector stores
# what arrives with a key under that install's name (deployment.environment.name).
#
#   oc project gaik-aiops
#   ./wizard-install-keys.sh list            # the installs' names, no keys
#   ./wizard-install-keys.sh add NAME        # a new install with a new key
#   ./wizard-install-keys.sh rotate NAME     # a new key in place of the old one
#   ./wizard-install-keys.sh remove NAME     # the install's key stops working
#   ./wizard-install-keys.sh header NAME | <what stores it>
#                                            # the value of the install's OTEL_EXPORTER_OTLP_HEADERS
#
# With SECRET=aiops-session-history in front it does the same for the keys the installs read their
# sessions' history with, which the deployment session-history reads.
#
# The collector reads the keys when it starts: after add, rotate and remove, restart it and wait until
# the new pod is ready (oc rollout restart, then oc rollout status). Until then the old keys still work. A key goes only through pipes: it is never written to
# disk (no here-strings, which older bash keeps in temporary files) or put on a command line, and header refuses to show it on a terminal.
set -euo pipefail

NAMESPACE="${NAMESPACE:-gaik-aiops}"
SECRET="${SECRET:-aiops-otlp-wizard-installs}"
case "$SECRET" in
  aiops-otlp-wizard-installs) reader=otel-collector ;;
  aiops-session-history) reader=session-history ;;
  *) echo "SECRET is aiops-otlp-wizard-installs or aiops-session-history" >&2; exit 2 ;;
esac

usage() { echo "usage: $0 list | add NAME | rotate NAME | remove NAME | header NAME" >&2; exit 2; }

action="${1:-}"
name="${2:-}"
case "$action" in
  list) [ $# = 1 ] || usage ;;
  add | rotate | remove | header) [ $# = 2 ] || usage ;;
  *) usage ;;
esac
# The name becomes the environment on every chart, and ":" ends it in the Secret's line.
if [ "$action" != list ] && ! [[ "$name" =~ ^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$ ]]; then
  echo "an install's name is at most 40 lower-case letters, digits and hyphens, for example: staging" >&2
  exit 2
fi
# Every trace that came without a name is stored under this one.
if [ "$action" = add ] && [ "$name" = unknown ]; then
  echo "unknown is the name of what no install sent: choose another" >&2
  exit 2
fi
if [ "$action" = header ] && [ -t 1 ]; then
  echo "header writes a key: pipe it to what stores it, do not show it on a terminal" >&2
  exit 1
fi

current="$(oc project -q)"
if [ "$current" != "$NAMESPACE" ]; then
  echo "oc is on project '$current', not '$NAMESPACE'. Run: oc project $NAMESPACE" >&2
  exit 1
fi

# The version comes along so that a change someone else makes meanwhile is not overwritten: oc replace
# then refuses.
read -r version encoded < <(
  oc get secret "$SECRET" -n "$NAMESPACE" -o jsonpath='{.metadata.resourceVersion} {.data.installs}{"\n"}'
) || true
if [ -z "${encoded:-}" ]; then
  echo "the Secret $SECRET is missing or could not be read: run create-secrets.sh first" >&2
  exit 1
fi
installs="$(printf '%s' "$encoded" | openssl base64 -d -A)"

key=""
others=""
while IFS=: read -r n k; do
  [ -n "$n" ] || continue
  if [ "$action" = list ]; then echo "$n"; fi
  if [ "$n" = "$name" ]; then key="$k"; else others+="$n:$k"$'\n'; fi
done < <(printf '%s\n' "$installs")
if [ "$action" = list ]; then exit 0; fi

if [ "$action" = add ] && [ -n "$key" ]; then
  echo "$name has a key already; rotate gives it a new one" >&2
  exit 1
fi
if [ "$action" != add ] && [ -z "$key" ]; then
  echo "there is no install named $name" >&2
  exit 1
fi

if [ "$action" = header ]; then
  # A header variable's value is percent-encoded: the space, and the +, / and = of base64.
  value="$(printf '%s:%s' "$name" "$key" | openssl base64 -A)"
  value="${value//+/%2B}"; value="${value//\//%2F}"; value="${value//=/%3D}"
  printf 'Authorization=Basic%%20%s' "$value"
  exit 0
fi

case "$action" in
  add | rotate) others+="$name:$(openssl rand -hex 32)"$'\n' ;;
esac
if [ -z "$others" ]; then
  echo "$name is the last install, and this script leaves at least one: add another first" >&2
  exit 1
fi
# In an assignment, where a failure stops the script: it would otherwise empty the Secret.
encoded="$(printf '%s' "$others" | openssl base64 -A)"
printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: %s\n  resourceVersion: "%s"\n  labels: {app.kubernetes.io/part-of: gaik-aiops}\ntype: Opaque\ndata:\n  installs: %s\n' \
  "$SECRET" "$version" "$encoded" | oc replace -n "$NAMESPACE" -f - >/dev/null
echo "$action $name: saved. It takes effect, and an old key stops working, when the new pod of $reader is ready:"
echo "  oc rollout restart deployment/$reader -n $NAMESPACE && oc rollout status deployment/$reader -n $NAMESPACE"
