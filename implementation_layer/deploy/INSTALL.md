# Installing Solution Wizard V2

This guide installs Solution Wizard V2 for real users on any Kubernetes cluster, with
Keycloak as the sign-in service. It goes from an empty namespace to the first user. It
describes what to do, not how any existing installation is set up.

- **On OpenShift**, use the scripts in [openshift/](openshift/README.md) and
  [keycloak/](keycloak/README.md) instead. Their addresses and image registry are those of
  CSC's Rahti; change them for another cluster. The scripts leave some things of this guide
  to you ([what to add](#on-openshift-after-the-scripts)).
- **On AWS**, follow this guide. [On AWS](#on-aws) tells what to prepare there.
- **On one's own computer**, to try the wizard or to develop it, use Docker Compose:
  [LOCAL-INSTALL.md](LOCAL-INSTALL.md). It has built-in accounts and is not a base for an
  installation with real users.

Two guides go with this one, and the steps below point to them where they are needed:
[ENCRYPTION.md](ENCRYPTION.md) and [SECURITY-SETUP.md](SECURITY-SETUP.md). When the wizard
is in use, [OPERATIONS.md](OPERATIONS.md) tells how to keep it running.

## Choose the level

Each level is an installation of its own. Start from the smallest one that does what you need.

| Level | What you get | Model | Memory to give it | In use, measured | Guide |
|---|---|---|---|---|---|
| 1. Monitoring only | Dashboards, alerts and recorded runs, with Keycloak | None | 4 GB for Docker | 2 GB | [Monitoring stack](../../gaik-aiops/LOCAL-INSTALL.md) |
| 2. Wizard on one computer | The wizard with built-in accounts. No test runs, no malware scanner | In the cloud | 4 GB for Docker | 0.2 GB, about 0.2 GB for each running agent, and over 3 GB during the build | [Local wizard](LOCAL-INSTALL.md) |
| 3. Levels 1 and 2 together | Both, side by side | In the cloud | 8 GB for Docker | 2.4 GB, and the agents | [Local wizard](LOCAL-INSTALL.md#together-with-the-monitoring-stack) |
| 4. Full installation | For real users: Keycloak, malware scanner, agents in pods of their own, test runs, monitoring | In the cloud | 16 GB for the cluster | 3.1 GB at rest and 3.5 GB in one use case with its test runs, without the monitoring. The scanner alone has taken 2.1 GB at its peak | This guide |
| 5. Full installation with a model of your own | The same, and no text goes to a cloud model | On your own computer or server | Level 4, and the model's own memory outside the cluster | Muse Glimmer 1.5 30B at 4 bits, with a context of 262,144 tokens: 50 GB, of which the model is 21 GB and most of the rest its context cache. A computer with 96 GB ran it beside the cluster, and is the smallest we suggest for both. | This guide and [A model server of your own](#a-model-server-of-your-own) |

The figures are for one user. Follow the memory in use as more users join. Kubernetes reserves
memory too: 3.4 GiB for the wizard and 1.4 GiB for the monitoring, and then for each
agent and test run ([what you need](#before-you-start)). When the reservations fill the cluster, new
agents and test runs wait, although memory is free.

## What you install

```text
browser ──HTTPS──> ingress ──> oauth2-proxy ──> web app ──> API + agent ──> model provider
                      │         (sign-in)                       │
                      └──────> Keycloak                         ├──> database
                                 └──> its database              ├──> malware scanner
                                                                └──> test runs (Jobs)
```

| Part | Image | Stores data |
|---|---|---|
| Web app | built from `solution_wizard_v2/` | No |
| API | built from `wizard_api/` | Session files, on a volume |
| Egress proxy, the agents' only way out | built from `deploy/egress-proxy/` | No |
| Agents, a pod for each live session | the API's image | No, they use their own session's files |
| Test runs, one Kubernetes Job each | built from `deploy/poc-runner/` | No |
| Malware scanner (ClamAV) | built from `deploy/scanner/` | No |
| Database (Postgres) | public image | Yes, on a volume |
| Keycloak and its Postgres | public images | Yes, on a volume |
| Sign-in proxy (oauth2-proxy) | public image | No |

The optional monitoring stack has a guide of its own:
[gaik-aiops](../../gaik-aiops/deploy/k8s/stack/README.md).

## Before you start

**Decide:**

- Two addresses, one for the wizard and one for the sign-in service, for example
  `wizard.example.org` and `login.example.org`, and a certificate that browsers trust.
- Who are the wizard's admins, at least two, and who approves accounts.
- Where the keys and passwords are kept outside the installation.
- The model provider, and that its terms suit your data
  ([costs and the model provider](SECURITY-SETUP.md#6-costs-and-the-model-provider)).

**You need:**

- A Kubernetes cluster with an ingress controller, encrypted storage
  ([why](ENCRYPTION.md#1-encrypt-the-storage)) and a network plugin that enforces network
  policies. Without the last one no test run starts: each run checks it first.
- An address for the cluster's own API that is private, or on another port than 443. The
  test runs may connect to public addresses on port 443, and each run first waits until it
  cannot reach that API. If the API answers on a public address on port 443, as in some
  managed clusters, no test run starts. Turn on the cluster's private API address then.
- About 1.25 processors and 3.4 GiB of memory that the parts reserve together, and room above
  that: each live agent reserves 0.15 processors and 384 MiB and may use 1 processor and
  1.5 GiB, and each test run 1 processor and 1 GiB. The agents run on the API's node, so
  that node needs the room for them (at most 20 at once, `WIZARD_MAX_LIVE_AGENTS`).
- A container registry that the cluster can pull from.
- On your own computer: `kubectl`, `docker` with Buildx (`docker buildx version` prints its
  version), `git`, `openssl`, `gpg`, `python3` and a `bash` shell. macOS has no `gpg` of its own.
- From Azure: a Foundry resource with a Claude Sonnet deployment for the agent, and an
  Azure OpenAI deployment for schema generation and the test runs. For models that run in your
  own network, read [A model server of your own](#a-model-server-of-your-own) too.

**Another sign-in service.** Keycloak is the default here, because it runs in your own
installation and its set-up below requires a second factor of everyone. Supabase is the
other choice ([comparison](SECURITY-SETUP.md#1-sign-in)). With it:

- Step 2: build the web app with your project's address and public key, as
  `--build-arg NEXT_PUBLIC_SUPABASE_URL=...` and `NEXT_PUBLIC_SUPABASE_ANON_KEY=...`.
- Step 3: leave out the two Keycloak Secrets. The certificate needs the wizard's address only.
- Step 5: skip it.
- Step 6: skip the sign-in proxy and start the web app, with the settings given there for
  Supabase.
- Step 7: leave out the two policies of Keycloak.
- Step 8: the address leads to the Service `wizard-v2-web`, port 3000.
- Step 9: create and approve the accounts in Supabase.

## 1. Get the code and set the values

Use a released version (a tag that starts with `wizard-v2-`), not a branch.

```bash
git clone --branch <release tag> https://github.com/NCF-public/gaik-toolkit-configuration-wizard-v2.git
cd gaik-toolkit-configuration-wizard-v2/implementation_layer/deploy
```

Run everything below in this folder, in one `bash` session. In a new session, set these
again. Replace the example values:

```bash
export NS=wizard                                # the namespace
export REGISTRY=registry.example.org/wizard     # where your images go
export VERSION=1.0.0                            # your label for this build
export WEB_HOST=wizard.example.org
export KC_HOST=login.example.org
export INGRESS_NS=ingress                       # the namespace of the ingress controller
export INGRESS_CIDR=10.42.0.0/16                # the addresses its pods get
export INGRESS_CLASS=nginx                      # kubectl get ingressclass

k() { kubectl -n "$NS" "$@"; }

# The manifests in openshift/ with your names and images in them.
render() {
  sed -e "s#image-registry.apps.2.rahti.csc.fi/PROJECT_PLACEHOLDER/NAME_PLACEHOLDER-\([a-z-]*\):latest#$REGISTRY/wizard-v2-\1:$VERSION#g" \
      -e "s/NAME_PLACEHOLDER/wizard-v2/g" -e "s/RETENTION_DAYS_PLACEHOLDER/90/g" "openshift/$1"
}

# OpenShift gives each pod a user that is not root. Elsewhere the pod has to name one.
as_user() {  # <kind/name> <uid>
  k patch "$1" --type=merge -p "{\"spec\":{\"template\":{\"spec\":{\"securityContext\":{\"runAsUser\":$2,\"runAsGroup\":$2,\"fsGroup\":$2}}}}}"
}
cronjob_as_user() {  # <name> <uid>
  k patch "cronjob/$1" --type=merge -p "{\"spec\":{\"jobTemplate\":{\"spec\":{\"template\":{\"spec\":{\"securityContext\":{\"runAsUser\":$2,\"runAsGroup\":$2,\"fsGroup\":$2}}}}}}}"
}
```

`INGRESS_CIDR` matters for security: the sign-in proxy believes what callers from these
addresses say about the user's own address. Give the ingress controller's range and nothing
wider than the cluster's pods.

## 2. Build the images

The web app has a privacy notice, and parts of its text are fixed in the code. It says that
the application and its data, and the monitoring, run on CSC's Rahti service in Finland.
Before you build, correct where they run, in both languages, in
[privacy-notice.ts](../solution_wizard_v2/lib/privacy-notice.ts), and have the person who
answers for data protection read the whole notice. Until that is done, leave out the three
`WIZARD_PRIVACY_` settings of step 6: the notice then says that it is a draft.

```bash
docker build --platform linux/amd64 --target production --build-arg APP_VERSION="$VERSION" \
  -t "$REGISTRY/wizard-v2-api:$VERSION" -f ../wizard_api/Dockerfile ..
docker build --platform linux/amd64 --build-arg NEXT_PUBLIC_APP_VERSION="$VERSION" \
  -t "$REGISTRY/wizard-v2-web:$VERSION" ../solution_wizard_v2
docker build --platform linux/amd64 -t "$REGISTRY/wizard-v2-poc-runner:$VERSION" poc-runner
docker build --platform linux/amd64 -t "$REGISTRY/wizard-v2-scanner:$VERSION" scanner
docker build --platform linux/amd64 -t "$REGISTRY/wizard-v2-egress-proxy:$VERSION" egress-proxy
for i in api web poc-runner scanner egress-proxy; do docker push "$REGISTRY/wizard-v2-$i:$VERSION"; done
```

- Use `linux/arm64` for a cluster with ARM nodes.
- Do not set `NEXT_PUBLIC_DEV_AUTH`. It turns on a development sign-in, and is fixed in the
  image when it is built.
- If the registry needs a sign-in, give the namespace a pull secret
  ([Kubernetes documentation](https://kubernetes.io/docs/tasks/configure-pod-container/pull-image-private-registry/)).

## 3. Make the secrets

The commands write the values into files that only you can read, and print nothing.

```bash
kubectl create namespace "$NS"
umask 077
mkdir ~/wizard-secrets
S=~/wizard-secrets

DB_PASSWORD=$(openssl rand -hex 24)
cat > $S/db.env <<END
database-user=wizard
database-password=$DB_PASSWORD
database-name=wizard_v2
database-url=postgresql+psycopg://wizard:$DB_PASSWORD@wizard-v2-db:5432/wizard_v2
END
unset DB_PASSWORD
echo "WIZARD_API_TOKEN=$(openssl rand -hex 32)" > $S/token.env
echo "WIZARD_DATA_KEYS=k$(date +%Y%m%d):$(openssl rand -base64 32)" > $S/data-key.env
cat > $S/web.env <<END
NEXT_SERVER_ACTIONS_ENCRYPTION_KEY=$(openssl rand -base64 32)
WIZARD_PSEUDONYM_KEY=$(openssl rand -base64 32)
END
printf 'database-user=keycloak\ndatabase-password=%s\n' "$(openssl rand -hex 24)" > $S/keycloak-db.env
printf 'username=admin\npassword=%s\n' "$(openssl rand -hex 24)" > $S/keycloak-admin.env
```

Write the model provider's settings into two files with an editor. `models.env` is for the
API and the agent:

```text
CLAUDE_CODE_USE_FOUNDRY=1
ANTHROPIC_FOUNDRY_API_KEY=<key>
ANTHROPIC_FOUNDRY_RESOURCE=<the resource's name, not its address>
ANTHROPIC_DEFAULT_SONNET_MODEL=<the name of the Claude Sonnet deployment>
AZURE_API_KEY=<key>
AZURE_ENDPOINT=https://<resource>.openai.azure.com/
AZURE_API_VERSION=<version>
AZURE_DEPLOYMENT=<the name of the deployment>
```

With a key straight from Anthropic, see [below](#a-key-straight-from-anthropic).

`runner.env` has only the four `AZURE_` lines, with a **key of its own that has a spending
cap at the provider**. The test runs use it, and users can write code that runs with it
([why](SECURITY-SETUP.md#4-the-agent-and-the-test-runs)).

Then give the files to the cluster:

```bash
for s in db token data-key web; do k create secret generic "wizard-v2-$s" --from-env-file="$S/$s.env"; done
for s in db admin; do k create secret generic "gaik-keycloak-$s" --from-env-file="$S/keycloak-$s.env"; done
k create secret generic gaik-demo-api-keys --from-env-file="$S/models.env"
k create secret generic wizard-v2-poc-runner --from-env-file="$S/runner.env"
```

Give the cluster the certificate too, for both addresses. If the cluster makes certificates
by itself (for example with cert-manager), let it write them to the Secret `wizard-v2-tls`
instead:

```bash
k create secret tls wizard-v2-tls --cert=<fullchain.pem> --key=<privkey.pem>
```

The name `gaik-demo-api-keys` is fixed in the manifests; it has nothing to do with the demo
in your installation.

**Store `data-key.env` and `web.env` now**, in the organisation's password manager where two
people can reach them. Without the data key nobody can read the encrypted data, and
`WIZARD_PSEUDONYM_KEY` must never change
([ENCRYPTION.md](ENCRYPTION.md#3-store-a-copy-of-both-keys)). Store the Keycloak admin's
password too. Then delete the folder.

## 4. Start the database, the scanner and the API

The network policies of the test runs and the agents come first, so that none is ever
without them.

The agents reach the internet only through a proxy, and the proxy only the hosts on a list.
List the hosts that the agents need, one per line. With the settings of step 3 these are
the two of the model provider:

```bash
cat > ~/egress-hosts <<END
<ANTHROPIC_FOUNDRY_RESOURCE>.services.ai.azure.com
<resource>.openai.azure.com
END
k create configmap wizard-v2-egress-hosts --from-file=hosts="$HOME/egress-hosts"
```

Write whole names. `.azure.com` would let through every customer of Azure.

```bash
for m in networkpolicy-sandbox networkpolicy-agent egress-proxy rbac postgres pvc-sessions pvc-upload-review services deployment-scanner deployment-api; do
  render $m.yaml | k apply -f -
done
as_user deployment/wizard-v2-scanner 1001
as_user deployment/wizard-v2-egress-proxy 1001
as_user deployment/wizard-v2-api 1001
# Each session's agent gets a pod of its own, so the shared agent container goes.
k patch deployment/wizard-v2-api \
  -p '{"spec":{"template":{"spec":{"containers":[{"name":"agent","$patch":"delete"}]}}}}'
k set env deployment/wizard-v2-api -c wizard-v2-api \
  WIZARD_REQUIRE_USER_HEADER=1 WIZARD_MALWARE_SCAN=required \
  WIZARD_AGENT_IMAGE=api WIZARD_AGENT_BRIDGE_SOCKET- \
  WIZARD_AGENT_PROXY=http://wizard-v2-egress-proxy:3128 WIZARD_OWN_KEYS=0 \
  WIZARD_POC_RUNNER_SECRET=wizard-v2-poc-runner WIZARD_MAX_CHAT_TURNS_PER_MINUTE=10
k rollout status deployment/wizard-v2-db --timeout=5m
k rollout status deployment/wizard-v2-scanner --timeout=10m
k rollout status deployment/wizard-v2-egress-proxy --timeout=5m
k rollout status deployment/wizard-v2-api --timeout=10m
```

Turn on the content check of uploaded files, too. It needs an Azure AI Content Safety
resource, and the files are sent to it ([CONTENT-CHECK.md](openshift/CONTENT-CHECK.md)). Write
its key to a file with an editor, without a line break at the end, and delete the file
afterwards. The volume is for files that wait for an admin's review:

```bash
k create secret generic wizard-v2-content-safety --from-file=key=<the file>
k set env deployment/wizard-v2-api -c wizard-v2-api \
  --from=secret/wizard-v2-content-safety --prefix=WIZARD_CONTENT_SAFETY_ --keys=key
k set env deployment/wizard-v2-api -c wizard-v2-api \
  WIZARD_CONTENT_SAFETY_ENDPOINT=https://<name>.cognitiveservices.azure.com
k rollout status deployment/wizard-v2-api --timeout=10m
```

Without it the wizard works, but the content of files is not checked.

`WIZARD_OWN_KEYS=0` turns off users' own model keys, because their providers are not on the
list. To allow them, add the providers' hosts and `models.dev`, where the prices for the
spending limits come from, to the list and leave the setting out. An
administrator who changes the model provider in the settings needs its host on the list too.
[How to change the list](SECURITY-SETUP.md#the-agents-way-out).

The volumes use the cluster's default storage class. If that one is not encrypted, add
`storageClassName` to the volume claims before you apply them.

Check that the data is encrypted and that the API asks for its token:

```bash
k logs deployment/wizard-v2-api -c wizard-v2-api | grep -i 'data at rest'
k logs deployment/wizard-v2-api -c wizard-v2-api | grep -c 'authentication is DISABLED'   # 0
```

The caps on spending have default values. Check that they fit
([costs](SECURITY-SETUP.md#6-costs-and-the-model-provider)).

## 5. Start Keycloak

Keycloak, with its realm and its pages:

```bash
t=keycloak/theme/gaik/login; m=keycloak/theme/gaik/email
k create configmap gaik-keycloak-realm --from-file=keycloak/realm-gaik.json
k create configmap gaik-keycloak-theme --from-file=$t/theme.properties --from-file=$t/footer.ftl \
  --from-file=$t/resources/css/gaik.css --from-file=$t/resources/img/gaik-wordmark.svg \
  --from-file=$t/messages/messages_fi.properties --from-file=$t/messages/messages_en.properties \
  --from-file=email-theme.properties=$m/theme.properties \
  --from-file=email-messages_fi.properties=$m/messages/messages_fi.properties \
  --from-file=email-messages_en.properties=$m/messages/messages_en.properties

# The manifest without its last part, an OpenShift Route.
sed -e '/apiVersion: route.openshift.io/,$d' \
    -e "s#https://gaik-keycloak-PROJECT_PLACEHOLDER.2.rahtiapp.fi#https://$KC_HOST#" \
    -e "s#https://wizard-v2-web-PROJECT_PLACEHOLDER.2.rahtiapp.fi#https://$WEB_HOST#" keycloak/keycloak.yaml | k apply -f -
k set env deployment/gaik-keycloak KC_HOSTNAME_ADMIN=http://localhost:8080
k rollout status deployment/gaik-keycloak-db --timeout=5m
k rollout status deployment/gaik-keycloak --timeout=10m
```

Publish only the paths that signing in needs. The admin console and the main admin's sign-in
(`/realms/master/`) stay inside:

```bash
k apply -f - <<END
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: gaik-keycloak
spec:
  ingressClassName: $INGRESS_CLASS
  tls:
    - hosts: [$KC_HOST]
      secretName: wizard-v2-tls
  rules:
    - host: $KC_HOST
      http:
        paths:
          - {path: /realms/gaik/, pathType: Prefix, backend: {service: {name: gaik-keycloak, port: {number: 8080}}}}
          - {path: /resources/, pathType: Prefix, backend: {service: {name: gaik-keycloak, port: {number: 8080}}}}
END
curl -s "https://$KC_HOST/realms/gaik/.well-known/openid-configuration" | head -c 80; echo
curl -s -o /dev/null -w '%{http_code}\n' "https://$KC_HOST/admin/"         # 404
curl -s -o /dev/null -w '%{http_code}\n' "https://$KC_HOST/realms/master/"  # 404
```

The first line has to begin with `{"issuer":"https://` and your sign-in address. **The
sign-in proxy reads the same address from inside the cluster**, so it has to work there too,
with a certificate the proxy trusts. Where it does not, see step 6.

Set up the groups, the second factor and the sign-in events, and register the wizard. The
script is written for OpenShift's `oc`; these commands of it work with `kubectl` too. Let
`kubectl` stand in for `oc`, also if you have `oc`: it may be signed in to another cluster.

```bash
mkdir -p ~/oc-shim && printf '#!/bin/sh\nexec kubectl "$@"\n' > ~/oc-shim/oc && chmod +x ~/oc-shim/oc
export PATH="$HOME/oc-shim:$PATH"
command -v oc                                   # has to end with oc-shim/oc
kubectl config current-context && k get deployment gaik-keycloak   # this installation's cluster

PROJECT=$NS keycloak/deploy.sh setup
PROJECT=$NS keycloak/deploy.sh add-client wizard-v2 "https://$WEB_HOST"
```

Use `setup`, `add-client`, `mail`, `invite`, `remind`, `add-users`, `approve`, `join`, `users`,
`backup-key` and `backup` this way. `up` is for OpenShift only.

**The admin console** opens on your own computer at `http://localhost:8080/admin/` while this
runs:

```bash
k port-forward service/gaik-keycloak 8080:8080
```

The first admin (Secret `gaik-keycloak-admin`) has no second factor, because the script signs in
as it. Use it once in the console: add an account of its own for each person who maintains
Keycloak, with a password and the role `admin` (realm `master`, *Users*). Each sets up an
authenticator app at the first sign-in. After that, leave the first admin to the script. Do not
add an authenticator app to it: the script could not sign in any more.

Approvers use `http://localhost:8080/admin/gaik/console/` and their own account in realm `gaik`.
Those who cannot use `kubectl` need an address of their own for the console, open only from the
organisation's network. Set it as `KC_HOSTNAME_ADMIN`, publish `/admin/`, `/realms/` and
`/resources/` there, and run `setup` again.

## 6. Start the sign-in proxy and the web app

**The sign-in proxy** starts only if it reaches the sign-in address from inside the cluster.
Check that first:

```bash
k exec deployment/wizard-v2-api -c wizard-v2-api -- python -c "
import urllib.request
print(urllib.request.urlopen('https://$KC_HOST/realms/gaik/.well-known/openid-configuration', timeout=10).status)"
```

If this does not print `200`, leave out the first `rollout status` below, which would wait five
minutes for nothing, and run the command after this block at once. That is so when the
certificate is your own, or when the name is not in the DNS yet: the check then ends in a long
Python error.

```bash
OUT="https://$KC_HOST/realms/gaik/protocol/openid-connect/logout?client_id=wizard-v2\&amp;post_logout_redirect_uri=https%3A%2F%2F$WEB_HOST%2F"
sed "s#SIGN_OUT_URL_PLACEHOLDER#$OUT#g" openshift/signin-templates/error.html \
  | k create configmap wizard-v2-signin-templates --from-file=error.html=/dev/stdin \
      --dry-run=client -o yaml | k apply -f -
render signin-proxy.yaml | sed \
  -e "s#--trusted-proxy-ip=.*#--trusted-proxy-ip=$INGRESS_CIDR#" \
  -e "s#--redirect-url=.*#--redirect-url=https://$WEB_HOST/oauth2/callback#" \
  -e "s#--oidc-issuer-url=.*#--oidc-issuer-url=https://$KC_HOST/realms/gaik#" | k apply -f -
k rollout status deployment/wizard-v2-signin --timeout=5m
```

If the proxy cannot use the sign-in address from inside the cluster, let it talk to
Keycloak's Service instead. The browser still uses the public address:

```bash
KC=realms/gaik/protocol/openid-connect
k set env deployment/wizard-v2-signin OAUTH2_PROXY_SKIP_OIDC_DISCOVERY=true \
  "OAUTH2_PROXY_LOGIN_URL=https://$KC_HOST/$KC/auth" \
  "OAUTH2_PROXY_REDEEM_URL=http://gaik-keycloak:8080/$KC/token" \
  "OAUTH2_PROXY_OIDC_JWKS_URL=http://gaik-keycloak:8080/$KC/certs"
```

**The web app:**

```bash
render deployment-web.yaml | k apply -f -
k set env deployment/wizard-v2-web --from=secret/wizard-v2-web --keys=WIZARD_PSEUDONYM_KEY
k set env deployment/wizard-v2-web WIZARD_AUTH_MODE=proxy \
  "WIZARD_OIDC_ISSUER=https://$KC_HOST/realms/gaik" \
  WIZARD_OIDC_JWKS_URL=http://gaik-keycloak:8080/realms/gaik/protocol/openid-connect/certs \
  WIZARD_OIDC_CLIENT_ID=wizard-v2 WIZARD_OIDC_GROUP=wizard-user WIZARD_TRUSTED_PROXY_HOPS=2 \
  GAIK_DEMO_URL=
k rollout status deployment/wizard-v2-web --timeout=5m
```

**The API** checks each user's own sign-in token too, so that a call has to come with the
sign-in of the user it names. It gets the same settings, and the web app's key, from which it
works out whose sessions the token opens:

```bash
k set env deployment/wizard-v2-api -c wizard-v2-api \
  --from=secret/wizard-v2-web --keys=WIZARD_PSEUDONYM_KEY
k set env deployment/wizard-v2-api -c wizard-v2-api WIZARD_AUTH_MODE=proxy \
  "WIZARD_OIDC_ISSUER=https://$KC_HOST/realms/gaik" \
  WIZARD_OIDC_JWKS_URL=http://gaik-keycloak:8080/realms/gaik/protocol/openid-connect/certs \
  WIZARD_OIDC_CLIENT_ID=wizard-v2 WIZARD_OIDC_GROUP=wizard-user
# With WIZARD_OIDC_ADMIN or WIZARD_OIDC_ADMIN_CLAIM on the web app, give the API the same.
k rollout status deployment/wizard-v2-api --timeout=10m
k logs deployment/wizard-v2-api -c wizard-v2-api | grep "sign-in tokens"   # are checked
```

When the privacy notice is corrected (step 2), add these. They take its draft note away:

```bash
k set env deployment/wizard-v2-web \
  "WIZARD_PRIVACY_CONTROLLER=<organisation>" "WIZARD_PRIVACY_CONTACT=<e-mail address>" \
  "WIZARD_PRIVACY_LEGAL_BASIS=<legal basis>" \
  "WIZARD_PRIVACY_DPO=<data protection officer's e-mail address>"   # leave out if you have none
```

**With Supabase**, the same `render` and `WIZARD_PSEUDONYM_KEY` lines, and then these in place
of the Keycloak settings. The API's check of the token is for Keycloak only, so leave its
settings out. The other ways to let accounts in are in
[the web app's README](../solution_wizard_v2/README.md#supabase-sign-in-gaik-demo-accounts):

```bash
k set env deployment/wizard-v2-web WIZARD_AUTH_MODE=supabase WIZARD_TRUSTED_PROXY_HOPS=1 \
  WIZARD_ALLOWED_EMAILS=ada@example.org,bob@example.org WIZARD_ADMIN_EMAILS=ada@example.org \
  GAIK_DEMO_URL=
```

`WIZARD_TRUSTED_PROXY_HOPS` is the number of proxies in front of the web app that add to
`X-Forwarded-For`: the ingress and the sign-in proxy, or the ingress alone with Supabase. Add one for each load balancer in front
that does so too.

## 7. Close the network

Do this before the wizard has a public address. The rules let only the parts that need each
other connect ([the table](SECURITY-SETUP.md#3-network)).

```bash
# The rules know the ingress controller by this label.
kubectl label namespace "$INGRESS_NS" policy-group.network.openshift.io/ingress=""

# The API starts the test runs through the cluster's own API: open it at its own addresses only.
SLICES="-n default -l kubernetes.io/service-name=kubernetes"
CLUSTER_PORT=$(kubectl get endpointslices $SLICES -o jsonpath='{.items[0].ports[0].port}')
CLUSTER_API=$(kubectl get endpointslices $SLICES \
  -o jsonpath='{range .items[*].endpoints[*]}{"{ipBlock: {cidr: "}{.addresses[0]}{"/32}}, "}{end}')
render networkpolicy-app.yaml | sed "s#{protocol: TCP, port: 6443}#{protocol: TCP, port: $CLUSTER_PORT}\\
          to: [$CLUSTER_API]#" > ~/wizard-network.yaml
grep -A1 "port: $CLUSTER_PORT}" ~/wizard-network.yaml       # the port, then the addresses
k apply -f ~/wizard-network.yaml
render networkpolicy-user-tokens.yaml | k apply -f -        # the API reads Keycloak's public keys

k apply -f - <<END
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: gaik-keycloak
spec:
  podSelector: {matchLabels: {app: gaik-keycloak}}
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector: {matchLabels: {policy-group.network.openshift.io/ingress: ""}}
        - podSelector: {matchLabels: {app: wizard-v2-signin}}
        - podSelector: {matchLabels: {app: wizard-v2-web}}
        - podSelector: {matchLabels: {app: wizard-v2-api}}
        - podSelector: {matchLabels: {app: gaik-keycloak-prune-pending}}
      ports: [{protocol: TCP, port: 8080}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: gaik-keycloak-db
spec:
  podSelector: {matchLabels: {app: gaik-keycloak-db}}
  policyTypes: [Ingress]
  ingress:
    - from:
        - podSelector: {matchLabels: {app: gaik-keycloak}}
        - podSelector: {matchLabels: {app: gaik-keycloak-backup}}
      ports: [{protocol: TCP, port: 5432}]
END
```

Repeat the first part when the addresses of the cluster's own API change, for example when a
control plane node is replaced. Without its address no test run starts.

With the Cilium network plugin, a rule with addresses does not cover the cluster's own nodes by
default, so where the API runs on them this rule does not open it. Include `nodes` in
Cilium's `policyCIDRMatchMode`, or allow its `kube-apiserver` entity with a Cilium policy
([Cilium's documentation](https://docs.cilium.io/en/latest/network/kubernetes/policy/)).

If the ingress controller runs on the nodes' own network, the label does not cover it. Allow
the nodes' addresses with an `ipBlock` in the rules for `wizard-v2-signin` and
`gaik-keycloak`, on their one port. Another application that signs in through the same
Keycloak needs a line of its own in the rule for `gaik-keycloak`.

Check that a pod that has no part in signing in does not reach Keycloak, and that signing in
still works:

```bash
for port in 8080 9000; do
  k exec deployment/wizard-v2-db -- timeout 4 bash -c "</dev/tcp/gaik-keycloak/$port" 2>/dev/null \
    && echo "$port OPEN: the policies are not in force" || echo "$port closed"
done
```

Check from the web app's pod that the database is out of reach. Step 11 checks the agent's:

```bash
k exec deployment/wizard-v2-web -- node -e '
const s = require("net").connect(5432, "wizard-v2-db");
s.setTimeout(4000, () => { console.log("closed"); process.exit(); });
s.on("connect", () => { console.log("OPEN: the policies are not in force"); process.exit(1); });
s.on("error", () => { console.log("closed"); process.exit(); });'
```

## 8. Publish the wizard

```bash
k apply -f - <<END
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: wizard-v2
spec:
  ingressClassName: $INGRESS_CLASS
  tls:
    - hosts: [$WEB_HOST]
      secretName: wizard-v2-tls
  rules:
    - host: $WEB_HOST
      http:
        paths:
          - {path: /, pathType: Prefix, backend: {service: {name: wizard-v2-signin, port: {number: 4180}}}}
END
```

With Keycloak the address leads to the sign-in proxy (`wizard-v2-signin`), never straight to
the web app. With Supabase it leads to `wizard-v2-web`, port 3000, which signs users in itself.

Set these in the ingress controller. Their names depend on the controller:

| Setting | Value | Otherwise |
|---|---|---|
| Time limit for an answer | 15 minutes | A long reply of the agent is cut off |
| Buffering of answers | Off | A reply appears all at once at the end |
| Largest request | 50 MB | Files cannot be uploaded |
| Plain HTTP | Redirected to HTTPS | The sign-in does not work, or travels unencrypted |
| `Strict-Transport-Security` | `max-age=31536000` | Browsers may try plain HTTP first |
| Size of the headers | At least 16 KB | An error 502 after signing in: the session's cookies are large |
| `X-Forwarded-For` | Set by the controller, and what the browser sent is dropped | A user can hide their address from the limits |
| `X-Forwarded-Uri` | What the browser sent is dropped | The sign-in proxy reads its list of open pages from it, and only the web app checks the sign-in |

## 9. Add the first users

Write the accounts into a file, one a line, and create them:

```bash
printf '%s\n' ada@example.org bob@example.org > users.txt
PROJECT=$NS keycloak/deploy.sh add-users users.txt
PROJECT=$NS keycloak/deploy.sh join ada@example.org wizard-admin
PROJECT=$NS keycloak/deploy.sh join bob@example.org wizard-admin
```

The first passwords are in a file next to `users.txt`. Give each one to its owner over
another channel than the address, then delete the file. At the first sign-in the user changes
the password and sets up an authenticator app.

With a mail server, `invite` in place of `add-users` mails each user a link to set the password
with, and no passwords are handed over ([keycloak/README.md](keycloak/README.md#mail)).

- `wizard-user` may use the wizard. `wizard-admin` also manages its users, models and limits;
  an admin needs both groups.
- Approving, closing and removing accounts:
  [keycloak/README.md](keycloak/README.md#accounts).

## 10. Schedule the removal of old sessions and the backups

Sessions are kept until this job runs. It removes those unchanged for 90 days, every night:

```bash
render cronjob-session-retention.yaml | k apply -f -
cronjob_as_user wizard-v2-session-retention 1001
k create job retention-test --from=cronjob/wizard-v2-session-retention
k wait job/retention-test --for=condition=complete --timeout=5m && k logs job/retention-test -c purge
```

The backups are encrypted for a public key. Make the key pair on a computer outside the
installation and keep the private key there
([ENCRYPTION.md](ENCRYPTION.md#5-encrypt-the-backups)). Then:

```bash
k create secret generic wizard-v2-backup-key --from-file=public-key.asc=backup-public.asc
render db-backup.yaml | k apply -f -
cronjob_as_user wizard-v2-db-backup 999
k create job backup-test --from=cronjob/wizard-v2-db-backup
k wait job/backup-test --for=condition=complete --timeout=10m && k logs job/backup-test

PROJECT=$NS keycloak/deploy.sh backup-key backup-public.asc
PROJECT=$NS keycloak/deploy.sh backup
```

- **Copy the backups outside the cluster.** The volumes they are written to are in the same
  namespace as the databases.
- The session files (uploads, generated packages) are not in a database backup. Back up the
  volume `wizard-v2-sessions` with the storage's own snapshots, but not
  `wizard-v2-upload-review` ([why](ENCRYPTION.md#5-encrypt-the-backups)).
- Restore one backup as a test before the first user
  ([an example](openshift/README.md#restore-drill)).

## 11. Check the installation

1. Sign in as an ordinary user, start a session and write a message. An answer has to come,
   a piece at a time.
2. While that session is open, look at its agent's pod. It has to see one session's folder,
   and reach neither the database nor the internet past the proxy:

   ```bash
   A=$(k get pods -l app=wizard-v2-agent --field-selector=status.phase=Running -o name | head -1)
   # The pod cannot look up names, so it is given addresses. 1.1.1.1 is any public one.
   DB=$(k get service wizard-v2-db -o jsonpath='{.spec.clusterIP}')
   k exec "$A" -- sh -c 'find /data/sessions -mindepth 2 -maxdepth 2 -not -path "*/.claude-agent/*"'
   k exec "$A" -- python -c '
   import socket, sys, urllib.request
   for name, address, port in (("database", sys.argv[1], 5432), ("internet", "1.1.1.1", 443)):
       try:
           socket.create_connection((address, port), 4); print(name, "OPEN: the policies are not in force")
       except OSError:
           print(name, "closed")
   try:
       urllib.request.urlopen("https://example.com", timeout=10); print("OPEN: the proxy lets every host through")
   except OSError as e:
       print("proxy:", e)' "$DB"
   k logs deployment/wizard-v2-egress-proxy | tail -5
   ```

   Expected: the session's folder, `closed` twice, and `proxy:` with `403 Forbidden`. The log
   has the model provider's host with `TCP_TUNNEL` and `example.com` with `TCP_DENIED`.
3. Take a session to a test run in the PoC tab. This checks the images, the rights, the
   network rules and the runner's key at once.
4. Go through [the security checks](SECURITY-SETUP.md#9-check-the-result) and
   [the encryption checks](ENCRYPTION.md#6-check-the-result).
5. Go through [the checklist](SECURITY-SETUP.md#checklist) for what is left: agreements,
   alerts, logs and what users are told.

## Updating

Read the release's notes, take a backup, and tell the users: the API is down while it
changes, and running replies end.

```bash
git fetch --tags && git checkout <new release tag>
export VERSION=<new label>                      # then build and push the images: step 2
k set image deployment/wizard-v2-api "*=$REGISTRY/wizard-v2-api:$VERSION"
k set env deployment/wizard-v2-api -c wizard-v2-api "WIZARD_POC_RUNNER_IMAGE=$REGISTRY/wizard-v2-poc-runner:$VERSION"
k rollout status deployment/wizard-v2-api --timeout=10m
k set image deployment/wizard-v2-web "*=$REGISTRY/wizard-v2-web:$VERSION"
k set image deployment/wizard-v2-scanner "*=$REGISTRY/wizard-v2-scanner:$VERSION"
k set image deployment/wizard-v2-egress-proxy "*=$REGISTRY/wizard-v2-egress-proxy:$VERSION"
k set image cronjob/wizard-v2-session-retention "*=$REGISTRY/wizard-v2-api:$VERSION"
```

- The API updates its database by itself when it starts. An older version may not work with
  the updated database, so going back means restoring the backup.
- Compare the manifests of the two versions
  (`git diff <old tag> <new tag> -- openshift keycloak`) and carry over what has changed:
  settings, volumes, permissions and network rules. The commands above change only the images.
- From version 0.12.0 the wizard's database image is named by its Debian release
  (`pg17-trixie`). A database created before 8 December 2026 needs its text indexes rebuilt
  when it first starts on that image: the comment at the top of `openshift/postgres.yaml`
  says how. Keycloak's database needs the same.
- If the web app has no `WIZARD_PSEUDONYM_KEY` yet, set it before you update, to the value
  `NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` has now. With any other value every user's sessions
  disappear from their list ([ENCRYPTION.md](ENCRYPTION.md)). Never replace a key already set.
- If the API has no volume for files that wait for a review, add it
  ([CONTENT-CHECK.md](openshift/CONTENT-CHECK.md#deploy)).
- A Whisper server of your own is now added in the interface, under Settings, and its users
  choose it in the PoC tab. One that is only named in `LOCAL_TRANSCRIBER_API_BASE` in your
  copy of `sandbox-job.yaml` is no longer used, and a test run with a recording does not
  start. [What the server needs](SECURITY-SETUP.md#3-network).
- If Keycloak's public address publishes `/realms/` as a whole, run `keycloak/deploy.sh setup`
  again, narrow the path to `/realms/gaik/` as in [step 5](#5-start-keycloak), and give the
  people who maintain Keycloak accounts of their own, as the step says. `setup` also asks the
  accounts that are already in realm `master` to set up an authenticator app at their next
  sign-in, except the first admin. A script of your own that signs in there with a password
  stops working: give it a client of its own.
- **Sessions now belong to the account in the sign-in service, not to its e-mail address.**
  They move by themselves: the first account that signs in with an address after the update
  gets the sessions, limits and rights saved under that address. Before the update:
  - If an address has been given to another person, delete the earlier person's sessions
    first ([how](../wizard_api/README.md#deleting-a-session)), and remove that person from
    the admin's list of users. Do the same after the update when someone leaves who has not
    signed in since: until then their data waits under the address.
  - With Keycloak, check that the access token has the claim `sub`. The client scope `basic`
    puts it there, and it is on by default. Without it nobody can sign in, and the web app's
    log says so. To check, open the wizard's client in Keycloak's admin console, then
    *Client scopes*, *Evaluate*, choose a user and look for `sub` in *Generated access token*.

  Update the API before the web app, as above. A user who keeps a provider key of their own
  in the browser enters it once more.
- **When you change the sign-in service** (from Supabase to Keycloak, for example), never do
  it together with an update: update first with the sign-in you have, check that users see
  their sessions, and take a new backup. Every user gets a new account.
  Stop the web app, put the sessions back under the addresses, and start the web app with
  the new sign-in, all before the first sign-in with the new service:
  [the steps](../wizard_api/README.md#before-a-change-of-sign-in-service), also for an address that several
  accounts have used and for when this was forgotten.
- The API's check of each user's sign-in token is a setting of its own. In an installation from
  before it, update the web app and the API first, add `wizard-v2-api` to Keycloak's network
  rule and apply `networkpolicy-user-tokens.yaml` (step 7), and then turn it on (step 6). A copy
  of `sandbox-job.yaml` of your own needs the new `X-Wizard-Call-Ticket` line too, or no test
  run gets its package.
- Use a new `VERSION` for every build. Under a label already in use, a node may go on running
  the old image. An image's digest (`...@sha256:...`) in place of the label is stricter still:
  it can never name another image.

## A key straight from Anthropic

The steps above use Claude through Azure. The agent can use Anthropic's own API instead. The
manifests have no place for that key, so:

1. Leave the `CLAUDE_CODE_USE_FOUNDRY` line and the `ANTHROPIC_` lines out of `models.env`. Keep
   the `AZURE_` lines: schema generation and the test runs use them.
2. Put the key in a Secret of its own as `ANTHROPIC_API_KEY`, and give it to the API from there
   (`k set env deployment/wizard-v2-api -c wizard-v2-api --from=secret/<name>`). The API passes it
   on to the agents. Choose the model with `ANTHROPIC_MODEL`.
3. On the proxy's list, put `api.anthropic.com` in place of the Foundry address.
4. Use a key of an organisation or workspace made for this installation, with a spending limit
   there. The agent also follows the settings that the key's organisation has set for Claude Code.

Try a conversation and a test run before the first user.

## A model server of your own

The steps above use Azure. A server in your own network also works when it offers the
Anthropic API to the agent and the OpenAI API to the test runs, but it takes more settings:

1. **The network, after step 7.** The proxy and the rules let through public addresses only.
   Allow the server's one address and port to the agents, the test runs and the API. Applied
   before step 7, this policy would cut off everything else from the API.

   ```bash
   k apply -f - <<END
   apiVersion: networking.k8s.io/v1
   kind: NetworkPolicy
   metadata:
     name: wizard-v2-model-server
   spec:
     podSelector:
       matchExpressions:
         - {key: app, operator: In, values: [wizard-v2-agent, wizard-v2-poc-run, wizard-v2-api]}
     policyTypes: [Egress]
     egress:
       - to: [{ipBlock: {cidr: <the server's address>/32}}]
         ports: [{protocol: TCP, port: <its port>}]
   END
   ```

   For a server that runs in the cluster, name its pods in place of the `ipBlock`.
2. **The API and the agents.** Give the API the server's address and its model
   (`ANTHROPIC_BASE_URL`, `ANTHROPIC_MODEL`) in place of the Foundry settings. Take the
   Foundry settings away, `CLAUDE_CODE_USE_FOUNDRY` above all: while it is there, the agent
   ignores your server's address, and the chat waits without an error. If the Secret
   `gaik-demo-api-keys` already has them, delete it, make it again without them and restart
   the API, because `kubectl apply` can leave the old keys in it. Always set
   `ANTHROPIC_AUTH_TOKEN` too: the agent does not call a server without a key. If the server
   does not check it, any value will do. Then name the server's host in
   `WIZARD_AGENT_NO_PROXY`, so that the agents go to it directly. The API looks its address
   up when an agent starts. The wizard can count an estimated cost for your own model too, so set
   its spending limits to suit you, or turn them off with `0`
   (`WIZARD_SESSION_MAX_COST_USD`, `WIZARD_USER_MAX_COST_USD`, `WIZARD_DEPLOYMENT_MAX_COST_USD`).
   Give the model server a long context: conversations have grown past 200,000 tokens.
3. **The programs in the pods.** Schema generation and the test runs read their settings from
   the Job manifests, which have the Azure names only. Put your copies of
   [agent-job.yaml](openshift/agent-job.yaml) and
   [sandbox-job.yaml](openshift/sandbox-job.yaml), with your server's settings added, in a
   ConfigMap, mount it in the API and name the files in `WIZARD_AGENT_MANIFEST` and
   `WIZARD_SANDBOX_MANIFEST`. Compare the copies with the originals at every update.
4. **The use case.** Tell the wizard that the server is your own and what its host is called.
   The blueprint has to list the host in `models.local_endpoints`. Otherwise a test run of a
   use case that keeps its data in-house stops with `allows no external model API`.

## On AWS

The installation is the same on AWS: follow this guide from step 1. Only what lies under it differs.
Before the first user, go through [the checks of step 11](#11-check-the-installation), as anywhere else.

| This guide needs | On AWS |
|---|---|
| A Kubernetes cluster | EKS, or a virtual machine with k3s |
| Network policies that are enforced | k3s enforces them. On EKS, turn them on in the VPC CNI add-on, or use another network plugin that has them |
| A private address for the cluster's API | On EKS, turn on the private endpoint. k3s uses port 6443, which is fine as it is |
| Encrypted storage | EBS volumes with encryption on: in the storage class on EKS, on the machine's disk with k3s |
| A container registry | ECR, or any other that the cluster can pull from |
| A certificate | From cert-manager or your organisation, as elsewhere |

If you open the security group only to your own addresses, the cluster cannot reach its own public
address either, and the sign-in proxy does not start (step 6). Let in the cluster's own public
address on port 443 too.

Require IMDSv2 on the machines and set its hop limit to 1, so that no pod gets the machine's own
AWS rights.

**The model.** Use the same choices as elsewhere: Claude through Azure, a
[key straight from Anthropic](#a-key-straight-from-anthropic) or a
[model server of your own](#a-model-server-of-your-own). None of them needs anything from AWS.

**Amazon Bedrock** takes more work than these. Consider it when your organisation requires that the
model is used through AWS, and try a conversation and a test run on it before you decide.

- *It needs a gateway.* The agents' pods get no AWS credentials or region, so
  `CLAUDE_CODE_USE_BEDROCK=1` alone does not work. Run a gateway, for example LiteLLM, that offers the
  Anthropic API to the agent and the OpenAI API to the test runs, and calls Bedrock with its own
  rights. For the wizard it is [a model server of your own](#a-model-server-of-your-own). Give the
  AWS rights to the gateway only, and let them cover only the models you use.
- *Updates can break it.* Claude Code sends the gateway new request headers and fields, and gateways
  and Bedrock have refused or dropped some of them after an update. Fix the gateway's version, and
  try a conversation, a test run and prompt caching at every update of the wizard or the gateway.
- *Check the model first.* An account can lack the newest Claude models although Bedrock lists them:
  their quota is then 0, and a request to raise it can be turned down. Every call fails, either with
  `is not available for this account` or with `429` and `Too many tokens`. Make one call to the
  exact model before you install anything.
- *Access to the models.* Anthropic's models need a use case form once for each account, and
  the right to subscribe in AWS Marketplace.
- *Name the exact model.* Set `ANTHROPIC_MODEL` and `ANTHROPIC_DEFAULT_HAIKU_MODEL` to models that the
  gateway serves. New models can come to Bedrock later than to Anthropic's own API, and not to every region.
- *Where the text goes.* A model name that starts with `eu.` keeps the processing in the EU, but it
  can move between AWS regions there. One that starts with `global.` may be processed anywhere in the world.
- *What is missing.* Claude Code's web search does not work on Bedrock. Transcription in the test
  runs needs another service, unless your gateway offers one.
- *Request settings.* Newer Claude models on Bedrock refuse `temperature` and `top_p` in the same
  request. Let the gateway drop one of them.

More: [Claude Code on Amazon Bedrock](https://code.claude.com/docs/en/amazon-bedrock) and
[Bedrock's regions within a geography](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html).

## On OpenShift, after the scripts

The scripts in [openshift/](openshift/README.md) and [keycloak/](keycloak/README.md) install
the same parts, but leave these to you. Set them before the first user:

- `PROJECT=<project> openshift/deploy.sh user-tokens`: the API checks each user's own sign-in
  token. After `signin`, and with Keycloak only.
- On the API: `WIZARD_REQUIRE_USER_HEADER=1`, `WIZARD_MAX_CHAT_TURNS_PER_MINUTE` (step 4 has
  10), and `WIZARD_POC_RUNNER_SECRET`, the name of a Secret with a capped key for the test runs
  (step 3).
- The agents' own pods and their way out: `WIZARD_AGENT_IMAGE=api` with the proxy
  ([openshift/README.md](openshift/README.md#the-agents-way-out)).
- On the web app: `WIZARD_PSEUDONYM_KEY` (step 3), and what step 2 says of the privacy notice.
- The network policies: `./deploy.sh netpol`, and the policies for Keycloak and its database
  from step 7. The namespace label is there already.
- Keycloak's address: the Route in `keycloak.yaml` publishes every path, the admin console too.
  Publish only `/realms/gaik` and `/resources`, with a Route for each path, and give the console an
  address of its own that is open only from the organisation's network (`KC_HOSTNAME_ADMIN`).
  Then run `keycloak/deploy.sh setup` again, or the console cannot be signed in to: it moves the
  sign-in of those who maintain Keycloak to the console's address.

Then go through [the checklist](SECURITY-SETUP.md#checklist).

## When something is wrong

| What you see | Reason | What to do |
|---|---|---|
| A pod says `container has runAsNonRoot and image will run as root` | The pod names no user | `as_user` in step 4 |
| The sign-in proxy restarts, and its log says `failed to discover OIDC configuration` | It does not reach the sign-in address from inside the cluster, or does not trust the certificate | Check the address, the certificate and the DNS of the cluster, or use the second command of step 6 |
| After signing in: the account awaits approval | The account is not in `wizard-user` | `PROJECT=$NS keycloak/deploy.sh approve <address>` |
| Sign-in goes round and round, or the wizard answers 401 | The web app does not accept the token | `WIZARD_OIDC_ISSUER` has to be exactly the `issuer` of step 5, and `WIZARD_OIDC_CLIENT_ID` the client of the proxy |
| Signed in, but every page fails, and the API's log says `refused a call without its user's sign-in` | The API does not accept the user's token; the line's `reason` says why | `user_token_missing`: the web app is older than the API, so update it. `user_mismatch`: the API's `WIZARD_PSEUDONYM_KEY` is not the web app's. `user_token_key_unknown`: the API does not reach Keycloak (step 7). Otherwise compare its `WIZARD_OIDC_` settings with the web app's |
| The chat answers with an error, and the API's log says `Not logged in` or names the model | The Foundry settings or the deployment's name | Correct the Secret `gaik-demo-api-keys` and restart the API |
| An upload answers `scanner_unavailable` | The scanner is down or still starting | `k logs deployment/wizard-v2-scanner` |
| An upload answers `content_check_unavailable` | The content check's service does not answer, or its key or address is wrong | `k logs deployment/wizard-v2-api -c wizard-v2-api` |
| A test run ends with `the run's network policy is not in force` | The cluster does not enforce network policies, or is slow to. Or its own API has a public address on port 443, which the test runs may reach | [SANDBOX.md](openshift/SANDBOX.md). In the latter case, give the cluster's API a private address |
| The chat answers that the agent is not available, and the API's log says `the agent's network rules are not in force` | As with the test run above: `networkpolicy-agent.yaml` is missing or not enforced | Apply it (step 4), or see the row above |
| The API restarts once when it starts, and its log says that the database refused the connection | Some clusters, such as k3s, take a moment to let a new pod through the network policies | Nothing, if the next start works |
| No test run starts | The API does not reach the cluster's own API | The port and the addresses in step 7, and with Cilium what the step says of it |
