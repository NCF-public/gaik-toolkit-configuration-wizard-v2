#!/bin/bash
# Keycloak sign-in for the k3s install: its own Keycloak (realm gaik, as on Rahti) and the oauth2-proxy
# in front of the web app, from the manifests in ../keycloak and ../openshift, rendered for k3s. The
# Rahti files are only read. Run on the node after deploy.sh:
#   implementation_layer/deploy/k3s/keycloak.sh install     Keycloak, its database, the realm and the GAIK look
#   implementation_layer/deploy/k3s/keycloak.sh signin      the wizard's client, the proxy, the Ingresses, the web app's env
#   implementation_layer/deploy/k3s/keycloak.sh users N     N test accounts (tester1..N@gaik.local; the realm signs in by e-mail) in wizard-user, a password to change
#   implementation_layer/deploy/k3s/keycloak.sh setup       names optional, sign-in events (install runs it); KC_REQUIRE_TOTP=1 adds a second factor
#   implementation_layer/deploy/k3s/keycloak.sh signin-env  the web app's env again (deploy.sh calls it)
# Addresses: WEB_HOST and KC_HOST, by default <ip>.sslip.io and kc.<ip>.sslip.io for the node's public
# address. TLS is Traefik's own certificate until a real one is set up (README.md, "Sign-in").
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
KCDIR="$HERE/../keycloak"; OS="$HERE/../openshift"
NS="${WIZARD_NAMESPACE:-wizard}"; NAME=wizard-v2
K="sudo k3s kubectl -n $NS"
IP="${PUBLIC_IP:-$(curl -s https://checkip.amazonaws.com)}"
DASHED="${IP//./-}"
WEB_HOST="${WEB_HOST:-$DASHED.sslip.io}"
KC_HOST="${KC_HOST:-kc.$DASHED.sslip.io}"
ISSUER="https://$KC_HOST/realms/gaik"
INTERNAL="http://gaik-keycloak:8080/realms/gaik/protocol/openid-connect"

secret() { openssl rand -hex 24; }

kcadm() {  # runs kcadm in the Keycloak pod, signed in as the bootstrap admin
  $K exec deploy/gaik-keycloak -c keycloak -- bash -c '
    /opt/keycloak/bin/kcadm.sh config credentials --config /tmp/kcadm.config --server http://localhost:8080 \
      --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1
    /opt/keycloak/bin/kcadm.sh "$@" --config /tmp/kcadm.config' kcadm "$@"
}

install() {
  $K get secret gaik-keycloak-db >/dev/null 2>&1 || $K create secret generic gaik-keycloak-db \
    --from-literal=database-user=keycloak --from-literal=database-password="$(secret)" >/dev/null
  $K get secret gaik-keycloak-admin >/dev/null 2>&1 || $K create secret generic gaik-keycloak-admin \
    --from-literal=username=kcadmin --from-literal=password="$(secret)" >/dev/null
  $K create configmap gaik-keycloak-realm --from-file=realm-gaik.json="$KCDIR/realm-gaik.json" \
    --dry-run=client -o yaml | $K apply -f - >/dev/null
  local t="$KCDIR/theme/gaik/login"
  $K create configmap gaik-keycloak-theme --from-file=theme.properties="$t/theme.properties" \
    --from-file=gaik.css="$t/resources/css/gaik.css" --from-file=gaik-wordmark.svg="$t/resources/img/gaik-wordmark.svg" \
    --from-file=messages_fi.properties="$t/messages/messages_fi.properties" \
    --from-file=messages_en.properties="$t/messages/messages_en.properties" --dry-run=client -o yaml | $K apply -f - >/dev/null
  # The Rahti manifest without its Route (k3s has none; the Ingress below takes its place), with
  # this install's address.
  awk '/^  - apiVersion:/{if (blk !~ /kind: Route/) printf "%s", blk; blk=""} {blk=blk $0 "\n"} END{if (blk !~ /kind: Route/) printf "%s", blk}' \
      "$KCDIR/keycloak.yaml" | sed -e "s#https://gaik-keycloak-PROJECT_PLACEHOLDER.2.rahtiapp.fi#https://$KC_HOST#" \
    | $K apply -f - >/dev/null
  ingress gaik-keycloak "$KC_HOST" gaik-keycloak 8080
  $K rollout status deploy/gaik-keycloak-db --timeout=5m
  $K rollout status deploy/gaik-keycloak --timeout=10m
  realm_setup
  echo "Keycloak: https://$KC_HOST (admin console /admin; the admin is in the Secret gaik-keycloak-admin)"
}

realm_setup() {  # as ../keycloak/deploy.sh setup: optional names, sign-in events; a second factor on request
  kcadm get users/profile -r gaik > /tmp/kc-profile.json
  python3 - /tmp/kc-profile.json <<'PY'
import json, sys
p = json.load(open(sys.argv[1]))
for a in p.get("attributes", []):
    if a.get("name") in ("firstName", "lastName"):
        a.pop("required", None)
json.dump(p, open(sys.argv[1], "w"))
PY
  $K exec -i deploy/gaik-keycloak -c keycloak -- bash -c 'cat > /tmp/profile.json' < /tmp/kc-profile.json
  rm -f /tmp/kc-profile.json
  kcadm update users/profile -r gaik -f /tmp/profile.json >/dev/null
  kcadm update realms/gaik -s eventsEnabled=true -s eventsExpiration=2592000 \
    -s 'enabledEventTypes=["LOGIN","LOGIN_ERROR","LOGOUT","UPDATE_PASSWORD","UPDATE_TOTP","REMOVE_TOTP"]' >/dev/null
  kcadm update realms/master -s bruteForceProtected=true -s failureFactor=5 -s waitIncrementSeconds=60 \
    -s maxFailureWaitSeconds=900 >/dev/null
  if [ "${KC_REQUIRE_TOTP:-0}" = 1 ]; then
    kcadm update authentication/required-actions/CONFIGURE_TOTP -r gaik -s enabled=true -s defaultAction=true >/dev/null
    echo "New accounts set up an authenticator app at their first sign-in."
  fi
  echo "Names optional, sign-in events kept 30 days."
}

ingress() {  # name host service port; served on 443 only, never on port 80
  cat <<I | $K apply -f - >/dev/null
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: $1
  annotations:
    traefik.ingress.kubernetes.io/router.entrypoints: websecure
    traefik.ingress.kubernetes.io/router.tls: "true"
spec:
  rules:
    - host: $2
      http:
        paths:
          - {path: /, pathType: Prefix, backend: {service: {name: $3, port: {number: $4}}}}
I
}

signin_env() {
  $K set env deploy/$NAME-web WIZARD_AUTH_MODE=proxy "WIZARD_OIDC_ISSUER=$ISSUER" \
    "WIZARD_OIDC_JWKS_URL=$INTERNAL/certs" "WIZARD_OIDC_CLIENT_ID=$NAME" WIZARD_OIDC_GROUP=wizard-user \
    WIZARD_TRUSTED_PROXY_HOPS=2 WIZARD_DEV_USERS- >/dev/null
}

groups_scope() {  # the groups claim the proxy and the web app read; as ../keycloak/deploy.sh setup makes it
  local id
  id=$(kcadm get client-scopes -r gaik --fields id,name --format csv --noquotes | tr -d '\r' | awk -F, '$2=="groups"{print $1}')
  if [ -z "$id" ]; then
    id=$(kcadm create client-scopes -r gaik -i -s name=groups -s protocol=openid-connect \
      -s 'attributes."include.in.token.scope"=true' -s 'attributes."display.on.consent.screen"=false' | tr -d '\r')
    kcadm create "client-scopes/$id/protocol-mappers/models" -r gaik -s name=groups -s protocol=openid-connect \
      -s protocolMapper=oidc-group-membership-mapper -s 'config."claim.name"=groups' -s 'config."full.path"=false' \
      -s 'config."access.token.claim"=true' -s 'config."id.token.claim"=true' -s 'config."userinfo.token.claim"=true' >/dev/null
    kcadm update "realms/gaik/default-default-client-scopes/$id" -r gaik >/dev/null
  fi
  local cid; cid=$(kcadm get clients -r gaik -q clientId=$NAME --fields id --format csv --noquotes | tr -d '\r')
  [ -n "$cid" ] && kcadm update "clients/$cid/default-client-scopes/$id" -r gaik >/dev/null 2>&1 || true
}

signin() {
  local url="https://$WEB_HOST"
  if ! kcadm get clients -r gaik -q clientId=$NAME --fields id --format csv --noquotes | grep -q .; then
    kcadm create clients -r gaik -s clientId=$NAME -s enabled=true -s protocol=openid-connect \
      -s publicClient=false -s standardFlowEnabled=true -s directAccessGrantsEnabled=false \
      -s serviceAccountsEnabled=false -s implicitFlowEnabled=false \
      -s "redirectUris=[\"$url/oauth2/callback\"]" -s "webOrigins=[\"$url\"]" \
      -s "attributes.\"post.logout.redirect.uris\"=$url/*" -s 'attributes."pkce.code.challenge.method"=S256' >/dev/null
  fi
  groups_scope
  if ! $K get secret $NAME-signin >/dev/null 2>&1; then
    local id cs
    id=$(kcadm get clients -r gaik -q clientId=$NAME --fields id --format csv --noquotes | tr -d '\r')
    cs=$(kcadm get "clients/$id/client-secret" -r gaik --fields value --format csv --noquotes | tr -d '\r')
    $K create secret generic $NAME-signin --from-literal=client-id=$NAME --from-literal=client-secret="$cs" \
      --from-literal=cookie-secret="$(openssl rand -hex 16)" >/dev/null
    unset cs
  fi
  local out="https://$KC_HOST/realms/gaik/protocol/openid-connect/logout?client_id=$NAME\&amp;post_logout_redirect_uri=https%3A%2F%2F$WEB_HOST%2F"
  sed -e "s#SIGN_OUT_URL_PLACEHOLDER#$out#g" "$OS/signin-templates/error.html" \
    | $K create configmap $NAME-signin-templates --from-file=error.html=/dev/stdin --dry-run=client -o yaml | $K apply -f - >/dev/null
  # The Rahti proxy with this install's addresses. oauth2-proxy talks to Keycloak inside the cluster
  # (no discovery through the public address); the browser goes to Keycloak's public address.
  sed -e "s/NAME_PLACEHOLDER/$NAME/g" \
      -e "s#--trusted-proxy-ip=10.128.0.0/14#--trusted-proxy-ip=10.42.0.0/16#" \
      -e "s#--redirect-url=.*#--redirect-url=$url/oauth2/callback#" \
      -e "s#--oidc-issuer-url=.*#--oidc-issuer-url=$ISSUER\n                - --skip-oidc-discovery=true\n                - --login-url=$ISSUER/protocol/openid-connect/auth\n                - --redeem-url=$INTERNAL/token\n                - --oidc-jwks-url=$INTERNAL/certs\n                - --profile-url=$INTERNAL/userinfo#" \
      "$OS/signin-proxy.yaml" | $K apply -f - >/dev/null
  $K rollout restart deploy/$NAME-signin >/dev/null
  $K rollout status deploy/$NAME-signin --timeout=5m
  # The web app is reached only through the proxy, at its own address.
  $K delete ingress $NAME-web --ignore-not-found >/dev/null
  ingress $NAME-signin "$WEB_HOST" $NAME-signin 4180
  signin_env
  $K rollout status deploy/$NAME-web --timeout=5m
  echo "Sign-in through Keycloak: $url"
}

users() {
  local n="${1:-3}" i pw f=~/wizard-kc-users.txt
  umask 077; : > "$f"
  for i in $(seq 1 "$n"); do
    pw=$(openssl rand -hex 10)
    kcadm create users -r gaik -s username=tester$i -s enabled=true -s emailVerified=true \
      -s email=tester$i@gaik.local -s 'requiredActions=["UPDATE_PASSWORD"]' >/dev/null 2>&1 || true
    local id; id=$(kcadm get users -r gaik -q email=tester$i@gaik.local --fields id --format csv --noquotes | tr -d '\r')
    kcadm set-password -r gaik --userid "$id" --new-password "$pw" --temporary >/dev/null
    local g; g=$(kcadm get groups -r gaik -q search=wizard-user --fields id --format csv --noquotes | head -1 | tr -d '\r')
    kcadm update "users/$id/groups/$g" -r gaik -s realm=gaik -s userId="$id" -s groupId="$g" -n >/dev/null
    local p; p=$(kcadm get groups -r gaik -q search=pending --fields id --format csv --noquotes | head -1 | tr -d '\r')
    kcadm delete "users/$id/groups/$p" -r gaik >/dev/null 2>&1 || true
    printf 'tester%s@gaik.local %s\n' "$i" "$pw" >> "$f"
  done
  echo "$n accounts in wizard-user; their first passwords are in $f (each is changed at the first sign-in)"
}

case "${1:-}" in
  install) install ;;
  signin) signin ;;
  signin-env) signin_env ;;
  setup) realm_setup ;;
  users) users "${2:-3}" ;;
  *) sed -n '2,12p' "$0"; exit 1 ;;
esac
