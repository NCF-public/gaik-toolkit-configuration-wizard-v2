#!/usr/bin/env bash
# Creates the stack's Secrets in the Rahti project, once. Every value is generated here and goes to
# Rahti through a pipe: nothing is printed, written to disk (no here-documents, which older bash keeps
# in temporary files) or put on a command line (printf is a shell builtin).
#
# An existing Secret is never replaced. Postgres takes its passwords when it first starts, and a new
# pseudonym key would give every user a new pseudonym. To rotate one, see deploy/k8s/stack/README.md
# ("Changing Secrets").
#
#   oc project gaik-aiops
#   deploy/k8s/stack/overlays/rahti/create-secrets.sh
set -euo pipefail

NAMESPACE="${NAMESPACE:-gaik-aiops}"

current="$(oc project -q)"
if [ "$current" != "$NAMESPACE" ]; then
  echo "oc is on project '$current', not '$NAMESPACE'. Run: oc project $NAMESPACE" >&2
  exit 1
fi

rand() { openssl rand -hex 24; }

# create NAME: reads the Secret's stringData lines (  key: "value") on stdin.
create() {
  local name="$1" data
  data="$(cat)"
  if oc get secret "$name" -n "$NAMESPACE" >/dev/null 2>&1; then
    echo "kept    $name (it exists)"
    return
  fi
  printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: %s\n  labels: {app.kubernetes.io/part-of: gaik-aiops}\ntype: Opaque\nstringData:\n%s\n' \
    "$name" "$data" | oc create -n "$NAMESPACE" -f - >/dev/null
  echo "created $name"
}

# Each value is made in an assignment of its own: there a failure stops the script, while inside printf's
# arguments it would go unnoticed and leave an empty password or key.
owner="$(rand)"
admin="$(rand)"
writer="$(rand)"
reader="$(rand)"
mlflow="$(rand)"
printf '  owner-password: "%s"\n  admin-password: "%s"\n  writer-password: "%s"\n  reader-password: "%s"\n  mlflow-password: "%s"\n' \
  "$owner" "$admin" "$writer" "$reader" "$mlflow" | create aiops-db

value="$(openssl rand -hex 32)"
printf '  key: "%s"\n' "$value" | create aiops-pseudonym

value="$(rand)"
printf '  admin-password: "%s"\n' "$value" | create aiops-grafana

# The bearer token for the OTLP way in from other projects (otlp-ingress.yaml). The producer's own
# project gets the same value in a Secret of its own (the maintainers' Rahti deployment guide).
value="$(openssl rand -hex 32)"
printf '  token: "%s"\n' "$value" | create aiops-otlp-ingress

# The wizard API's own token, for its own way in (port 4321): what arrives with it is the wizard API's,
# whatever name the data carries, so no other producer gets this value. The order of the switch-over
# is in deploy/k8s/stack/README.md ("The wizard API's own way in").
value="$(openssl rand -hex 32)"
printf '  token: "%s"\n' "$value" | create aiops-otlp-wizard-api

# The wizard installs' keys, for their way in (port 4323): one line for each install, <name>:<key>. The
# collector stores what arrives with a key under that line's name. wizard-install-keys.sh adds, changes
# and removes installs later.
s4="$(openssl rand -hex 32)"
staging="$(openssl rand -hex 32)"
printf '  installs: "s4:%s\\nstaging:%s\\n"\n' "$s4" "$staging" | create aiops-otlp-wizard-installs

# The wizard installs' keys for reading their own sessions' history (session-history.yaml), in the same
# form and with other keys: the key an install sends with does not let anyone read.
s4="$(openssl rand -hex 32)"
staging="$(openssl rand -hex 32)"
printf '  installs: "s4:%s\\nstaging:%s\\n"\n' "$s4" "$staging" | create aiops-session-history

# The toolkit's token, for its own way in (port 4322): handed to the people who run GAIK toolkit
# modules against this stack, and to nobody's deployment. It lets in traces only.
value="$(openssl rand -hex 32)"
printf '  token: "%s"\n' "$value" | create aiops-otlp-toolkit

# Sign-in for people goes through the GAIK Keycloak: its deploy.sh add-client makes the Secrets
# aiops-grafana-signin and aiops-mlflow-signin here (the maintainers' Rahti deployment guide).
for s in aiops-grafana-signin aiops-mlflow-signin; do
  oc get secret "$s" -n "$NAMESPACE" >/dev/null 2>&1 || echo "missing $s: register the client in Keycloak (the Rahti deployment guide)"
done

echo
echo "Grafana's local admin, for grafana-setup's API calls; read it in your own terminal:"
echo "  oc extract secret/aiops-grafana --keys=admin-password --to=-          # Grafana user: admin"
echo "The sign-in page has no form for it; the Rahti deployment guide says how to get in when Keycloak is down."
