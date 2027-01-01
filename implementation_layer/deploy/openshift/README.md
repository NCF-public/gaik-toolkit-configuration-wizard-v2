# GAIK Solution Wizard V2 — Rahti 2 deployment (staging)

OpenShift/Rahti 2 manifests + deploy script for the V2 stack. On another Kubernetes
cluster, install with [INSTALL.md](../INSTALL.md), which uses the same manifests.

- **wizard-v2-web** — `solution_wizard_v2` (Next.js), public HTTPS route.
- **wizard-v2-api** — `wizard_api` (FastAPI) + live V1 agent, ClusterIP only.
- **wizard-v2-db** — Postgres (`pgvector/pgvector:pg17-trixie`) with a PVC.
- PVCs for the DB and for generated session output.

Modelled on `implementation_layer/toolkit_demo_app/openshift/` (same registry,
buildx schema2 requirement, SSE route annotations).

> **Target: a separate staging project.** The manifests omit `namespace:` on
> purpose — `oc project` / `oc apply -n <project>` decides placement, and
> `deploy.sh` substitutes the project into the image references. The staging
> project must be created and access granted (CSC / infra) before deploying.

## Architecture

```
Internet ──HTTPS──▶ Route (wizard-v2-web)
                       │
                       ▼
                  wizard-v2-web (Next.js :3000)
                       │  server-side proxy, WIZARD_API_URL
                       ▼
                  wizard-v2-api (FastAPI :8100) ──▶ wizard-v2-db (:5432, PVC)
                       │                          └▶ /data/sessions (PVC)
                       ▼
              Claude Agent SDK → Azure Foundry (secret gaik-demo-api-keys)
```

## One-time setup

```bash
oc login https://api.2.rahti.csc.fi:6443
export PROJECT=<your-staging-project>
oc project "$PROJECT"
```

Fill in secrets (all real values live here, never in tracked YAML):

```bash
cd implementation_layer/deploy/openshift
cp secrets.yaml.example secrets.yaml     # secrets.yaml is gitignored
# edit secrets.yaml: DB creds/url, service token, NEXT_SERVER_ACTIONS_ENCRYPTION_KEY
./deploy.sh secrets                      # apply BEFORE the manifests
```

> **No secrets in git.** Only `secrets.yaml.example` (placeholders) is tracked.
> `postgres.yaml` contains no password field — the `wizard-v2-db` Secret comes
> from `secrets.yaml`. The DB pod stays pending until that Secret is applied.
>
> Model-provider keys (Foundry for the agent, Azure OpenAI for sandbox runs)
> come from the **project-wide** Secret `gaik-demo-api-keys`, shared with the
> demo app. It is not part of `secrets.yaml`; `deployment-api.yaml` and
> `sandbox-job.yaml` read it as `optional: true`. Sandbox runs can read their
> Azure settings from another Secret with the same keys, for example one with a
> spending cap: set `WIZARD_POC_RUNNER_SECRET=<secret name>` on the api
> Deployment. The api and the agent keep the shared Secret. Setting it to a
> Secret with its own capped key also turns on code editing in the PoC tab's
> editor: user-written code (`.py`, `requirements.txt`) and `config.yaml` run
> only with a separate runner key, so with the shared Secret those files stay
> read-only.
>
> **Test runs in the monitoring stack.** A test run can send gaik's spans (which
> module and component ran, the model, tokens, cost and duration; gaik sends no
> text, and it is the stack's way in, not the relay, that drops anything else a
> run's code sends) to the AIOps stack's toolkit way in, where they show in MLflow's `gaik-toolkit`
> experiment under the sender name `wizard-poc-run`, with a digest of the run id and the
> blueprint version. It does so only for a session whose user allowed storing its
> data, and never for the preflight. To turn it on, copy the toolkit's token into a
> Secret of this project and set two variables on the api Deployment:
>
> ```bash
> oc create secret generic aiops-otlp-toolkit --from-literal=token=<the toolkit's token>
> oc set env deployment/wizard-v2-api WIZARD_POC_OTLP_ENDPOINT=https://otlp-toolkit-gaik-aiops.2.rahtiapp.fi
> # Only if the Secret has another name:
> oc set env deployment/wizard-v2-api WIZARD_POC_OTLP_SECRET=<secret name>
> ```
>
> Unset, runs send nothing. The address is an `https://` host on port 443, the
> only port the sandbox's network policy lets a run's pod out on. Monitoring
> never stops a run: with the address or the Secret's name mistyped, or the
> address on another port, the run starts and sends nothing, and the api's log
> says which (`starts unmonitored`).
>
> The run's code never holds the token. A monitored run's pod gets a second
> container, `span-relay`, which holds the token, listens on the pod's loopback
> address and passes the run's spans on; the run container gets only that
> address. The relay sets the run id, the blueprint version, the environment and
> the sender's name on every span itself, over whatever the run's code put
> there, and passes on at most 300 requests, 16 MiB or 2,000 spans of one run;
> from the first request that does not fit, nothing more of the run is passed
> on. Bytes are counted as they are passed on, with the relay's labels in them.
> One request is read up to 256 KiB and 16 resources (gaik sends a few KiB and
> one), and a sender has fifteen seconds for its headers and fifteen for its
> body. A request that is larger, cannot be read, holds no spans or is
> compressed is dropped, and so is any field of a request that the relay does
> not know. The count is the run's: the relay keeps it in a small volume of its
> own, so a relay that the pod starts again goes on from it (`started again` in
> its log) and says once more what the relays before it said, and a count it
> cannot keep passes nothing on.
>
> With the Secret missing, or the stack refusing or out of reach, the relay drops
> the spans and the user's run shows nothing of it. It says so in its own log
> (`oc logs <pod> -c span-relay`), which can be read only while the pod is there:
> an ordinary run's Job is removed as soon as its result is saved. So the api
> copies the relay's lines into its own log, where they stay
> (`oc logs deployment/wizard-v2-api | grep "span relay"`), wherever it reads a
> finished run or removes its Job: at the end of the run's stream, when a case's
> run is settled, when the run is read for the agent, and when a run or a
> session's runs are deleted. Each read gives up after five seconds, and a run
> whose relay could not be read is tried again at the next of these. A run that
> none of them touch (its tab was closed and the session was left alone until
> the Job was reaped, an hour after it ended) leaves no line.
>
> The relay is an init container that restarts (a sidecar), which needs
> Kubernetes 1.29 or later with sidecar containers on. The api reads the
> cluster's version and asks the cluster, with a dry run that makes nothing,
> whether it keeps the relay's restart setting; on a cluster that does not, or
> that gives no answer (it is asked again after five minutes), it leaves the
> relay out and the run starts unmonitored, with a line in the api's log. It asks for 50m CPU and 48Mi
> (limits 250m and 96Mi) beside each monitored run, which counts against the
> project's quota and fits its limit range (at least 50m of CPU, a limit of at
> most eight times the request). The
> toolkit's way in keeps only gaik's own names and values of a fixed shape from
> any sender. The run's environment name comes from the api's own
> `OTEL_RESOURCE_ATTRIBUTES`. The runner needs gaik 0.14 or later with `gaik[otel]`.

## Deploy

```bash
export NEXT_PUBLIC_SUPABASE_URL=...        # baked into the web build
export NEXT_PUBLIC_SUPABASE_ANON_KEY=...
export NEXT_PUBLIC_DEV_AUTH=false          # true = built-in dev login only

./deploy.sh all        # manifests → poc-runner → api → web
# or step by step:
./deploy.sh manifests
./deploy.sh api
./deploy.sh web
./deploy.sh poc-runner
./deploy.sh verify
```

### Images by digest

Every Deployment names its image by digest (`...-api@sha256:...`), and so does the
api's `WIZARD_POC_RUNNER_IMAGE`. A `:latest` reference would start whatever was
pushed last each time a pod restarts (a node drain, an eviction, an
out-of-memory kill), which on a shared project can be another stack's untested
build.

- `./deploy.sh api`, `web` and `scanner` build, push, and pin the Deployment to
  the new build's digest. `poc-runner` pins the api's runner to the new image,
  which restarts the api once; `all` does that in the api's own rollout.
- `./deploy.sh pin` pins a stack to what its pods run now and the runner to the
  digest its tag names now. No new image starts, but a Deployment that still
  names `:latest` restarts once on the same image, which ends the replies in
  progress: run it when nobody is using the stack. `./deploy.sh verify` lists
  the images and says when one is not pinned.
- `./deploy.sh pin <tag>` moves the api and the web app to an image stream tag,
  for example a `pre-<version>-<date>` tag to roll back, or `latest` after an
  image was built in the cluster with `oc start-build`. A pinned Deployment does
  not take a new build on `oc rollout restart`: pin it instead.
- `./deploy.sh manifests` keeps the digests a live Deployment names.

With Supabase auth (`NEXT_PUBLIC_DEV_AUTH=false`), go through the
[Supabase sign-in checklist](#supabase-sign-in-checklist) before rolling out a release.

`deploy.sh` builds single-arch `linux/amd64` Docker schema2 images straight to
the registry (`--output type=registry,oci-mediatypes=false`) via a
`docker-container` buildx builder — the same dance the demo app needs because
Rahti's registry rejects Docker's default OCI manifest output.

The public URL is auto-assigned (`route.yaml` omits `spec.host`):

```bash
oc get route wizard-v2-web -n "$PROJECT" -o jsonpath='{.spec.host}'
```

## What the api may do in the cluster (rbac.yaml)

`rbac.yaml` gives each instance's api its own ServiceAccount (`wizard-v2[-s4]-api`)
and a Role limited to what the sandbox runner does: create and read Jobs, read
pods and pod logs. No `secrets`. `deploy.sh manifests` applies it first. Before
this the api ran as the namespace's default account, which either could not
create Jobs at all or, where that account had been given `edit`, could read every
Secret in the project.

## The agent's own container (deployment-api.yaml)

The api pod has two containers. The api keeps the database address, the service
token and the cluster token. The `agent` container runs the wizard's agent CLI
and every command the agent runs; it has the model settings and the sessions
volume, and nothing else. The api's SDK starts `wizard-agent-cli`, which asks
`wizard-agent-bridge` in the agent container over a socket on a shared
in-memory volume to start the CLI there, and relays its pipes
(`wizard_api/agent_bridge.py`). The tool hook and the wizard's own tools still
run in the api. Without `WIZARD_AGENT_BRIDGE_SOCKET` the api starts the CLI
itself, as before, which is how local development runs.

### A pod per session instead

With `WIZARD_AGENT_IMAGE` on the api, each session's agent gets a pod of its own from
`agent-job.yaml` (`wizard_api/agent_pod.py`). It mounts the session's folder and the
agent's state folder, and no other session's; its network rules are in
`networkpolicy-agent.yaml`. `api` as the value stands for the image the api runs.
The api starts it as a Job, which its Role allows already. The volume can stay
ReadWriteOnce: the pods run on the api's node, so that node needs room for them (each
asks for 150m and 384Mi, and may use 1 processor and 1.5Gi). An agent starts some
seconds later than in the container.

```bash
render() { sed -e "s/NAME_PLACEHOLDER/wizard-v2-s4/g" "$1"; }
render networkpolicy-agent.yaml | oc apply -n "$PROJECT" -f -
render networkpolicy-agent-public.yaml | oc apply -n "$PROJECT" -f -   # not with the proxy below
render networkpolicy-app.yaml | oc apply -n "$PROJECT" -f -     # only where it is in use
oc set env deployment/wizard-v2-s4-api -n "$PROJECT" -c wizard-v2-s4-api WIZARD_AGENT_IMAGE=api
# Back to the container: conversations started since continue from the stored messages.
oc set env deployment/wizard-v2-s4-api -n "$PROJECT" -c wizard-v2-s4-api WIZARD_AGENT_IMAGE-
```

`WIZARD_AGENT_IMAGE` goes before `WIZARD_AGENT_BRIDGE_SOCKET`, so the `agent` container
can stay for the trial. It is then unused; remove it once the pods stay in use.

### The agents' way out

`networkpolicy-agent.yaml` lets the agents' pods reach no public address. They get to the
model provider in one of two ways. `deploy.sh manifests` and `all` stop when an instance with
agent pods has neither:

- **Through the proxy** (`egress-proxy.yaml`, image `../egress-proxy/`), which opens
  connections only to the hosts in the ConfigMap `<name>-egress-hosts`. The api needs
  `WIZARD_AGENT_PROXY=http://<name>-egress-proxy:3128`. This is what the
  [installation guide](../INSTALL.md) does; `deploy.sh` does not install it.
- **Directly**, to every public address on 443: `networkpolicy-agent-public.yaml`. Delete
  it when the proxy is in use: policies add up, and an agent that has the proxy does not
  start while a public address is open to it.

### The cluster token

The ServiceAccount token is no longer mounted into every container
(`automountServiceAccountToken: false`); the api container gets it through the
`cluster-token` volume at the path the Kubernetes client reads.

A live Deployment is not given the manifest (see Deploy). Patch it instead:
`scripts/agent-container-patch.py` prints a strategic-merge patch that adds the
agent container, the two volumes, the api's socket variable and mounts and the
new memory split, and leaves every other variable on the Deployment alone:

```bash
INSTANCE=s4 PROJECT="$PROJECT" python3 scripts/agent-container-patch.py > agent-patch.json
oc patch deployment/wizard-v2-s4-api -n "$PROJECT" --type=strategic --patch-file agent-patch.json
```

Memory moves with the agent: the api container is limited to 1.5 GiB and the
agent container to 3 GiB, where each live session's CLI now runs. Check both on
s4 with several sessions open before staging.

## What a sandbox run may reach (networkpolicy-sandbox.yaml)

A sandbox run executes code the agent generated, so its pod gets only DNS, its
own stack's api on 8100 (the package fetch) and TCP 443 to public addresses
(the model provider). Private, link-local (cloud metadata) and loopback ranges
are excluded, and nothing may connect to a run. The policy selects runs by the
`wizard-v2/instance` label `sandbox-job.yaml` sets, so runs created by an api
image older than that label are not covered: roll out the api after applying
the policy.

Check it against a local cluster before applying it to a shared project:

```bash
KUBE_CONTEXT=colima-k8s ./scripts/test-sandbox-egress.sh
```

NetworkPolicy works on addresses: any public host on 443 stays reachable.
Limiting runs to the provider's domain needs an egress firewall or a proxy.

Roll back: delete the policy and runs reach what they did before. The api does
not need a rollout; the instance label does nothing without the policy.

```bash
oc -n "$PROJECT" delete networkpolicy "$NAME-poc-run"   # e.g. wizard-v2-poc-run
```

## Network policies of the stack's own pods (networkpolicy-app.yaml)

Without a policy, any pod in the shared project can connect to the api, the
database, the web app, the sign-in proxy and the scanner: the other stack's
pods, its sandbox runs, anything deployed beside them. These policies let each
pod accept only its own stack's callers:

| Pod | Accepts | Port |
|---|---|---|
| api | the web app, the sandbox runs, the session removal job | 8100 |
| database | the api, the session removal and backup jobs | 5432 |
| web | the OpenShift router, the sign-in proxy | 3000 |
| sign-in proxy | the OpenShift router | 4180 |
| scanner | the api | 3310 |

The agent runs in the api's pod with shell tools, so the api's outgoing
connections are limited too: DNS, its own database and scanner, the cluster
API (it starts the sandbox runs; allowed on 6443, the port of the API's
endpoints) and TCP 443 to public addresses (model providers, the telemetry
collector's public address). Other stacks, Keycloak and the cloud metadata
address are not reachable from it. Only where the api checks users' own tokens
(`user-tokens`) does `networkpolicy-user-tokens.yaml` open Keycloak's port 8080 to it. An
agent in the api's pod can open the same connection, so give the agents pods of their own
there. As with the sandbox runs, any public host on
443 stays reachable; limiting that needs an egress proxy.

The organisation's own Whisper server (Settings, "Transcription") is reached from the
api only. One at an internal address, or on another port than 443, needs a policy of
its own beside these, for that address and port. Name its host in
`WIZARD_TRANSCRIPTION_HOSTS` too when the address is internal or the server uses
plain `http`:

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: wizard-v2-api-transcription
spec:
  podSelector:
    matchLabels:
      app: wizard-v2-api          # wizard-v2-<INSTANCE>-api
  policyTypes: [Egress]
  egress:
    - to:
        - ipBlock:
            cidr: 10.0.0.20/32    # the server's address
      ports:
        - {protocol: TCP, port: 8443}
```

Probes, `oc exec` and `oc port-forward` go through the node and keep working.

Policies add up, and a project's own policies count too. A project-wide policy
that admits every pod of the project (`podSelector: {}` in its `from`, as
Rahti's default `deny-other-namespaces-access` does) keeps the ingress rules
above from closing anything inside the project: they take effect only when
that policy is narrowed, which is the project owner's decision. The api's
egress rules take effect either way, since such defaults have none.
`oc get networkpolicy` shows them.

`manifests` and `all` leave the policies out: one that misses a caller cuts the
stack off. Install them on s4 first:

```bash
PROJECT=gaik INSTANCE=s4 ./deploy.sh netpol       # check, apply, check again
PROJECT=gaik INSTANCE=s4 ./deploy.sh netpol-off   # remove them
```

`netpol` checks the connections from inside the api and web pods and the
public address before applying, applies the policies, and checks again. When an
allowed connection fails afterwards it removes the policies and stops. A
connection that should be closed but is still open is reported, and the
policies stay. After it, run a sandbox test run and a sign-in.

Check them against a local cluster first:

```bash
KUBE_CONTEXT=colima-k8s ./scripts/test-app-network.sh
```

## Two instances in one project

Every resource name is built from `NAME_PLACEHOLDER`, which `deploy.sh`
substitutes with `wizard-v2` (the staging stack) or `wizard-v2-<INSTANCE>`.
That covers the Deployments, Services, Route, PVCs, the db/web/token Secrets,
the container names and the **image repositories** — two stacks sharing one
`:latest` tag would otherwise pull each other's build on the next restart.
What stays shared is the project-wide `gaik-demo-api-keys` Secret and the
Supabase project.

To run a second code line (say sprint4) next to staging, with its own database,
session storage, images and URL:

```bash
export PROJECT=<the same project>
export INSTANCE=s4                         # lowercase letters, digits, dashes

# once: its own secrets (fresh password + token; the same secrets.yaml copy
# works, deploy.sh substitutes the instance into the names and the DB host)
./deploy.sh secrets

# from the branch to deploy (deploy.sh refuses an unpushed commit):
./deploy.sh all
./deploy.sh verify                         # route: wizard-v2-s4-web-<project>.2.rahtiapp.fi
```

`./deploy.sh render <manifest>` prints any manifest exactly as it would be
applied, without a cluster; `implementation_layer/unit_tests/test_deploy_instances.py`
renders every manifest for both instances and fails on any name that is not
instance-scoped.

Before the first second instance: add its route host to the Supabase project's
redirect URLs, and check the project quota has room for another Postgres, api
and web pod plus sandbox Jobs (`oc describe quota -n "$PROJECT"`).

**Known gap (#91 follow-up):** `sandbox-job.yaml` is rendered by the api at run
time, not by `deploy.sh`, and still names `wizard-v2-api` and `wizard-v2-token`
outright. A second instance's sandbox Jobs would fetch the PoC package from the
staging api. The api now exports `WIZARD_INSTANCE_NAME` so the sandbox runner
can render its own prefix into the Job.

From CI (`.github/workflows/wizard-v2-deploy.yml`): *Run workflow* from the branch
to deploy, with the `instance` input set. A `wizard-v2*` tag deploys nothing. The
live deployments carry settings the manifests lack, so a release reaches staging
target by target: build the api and web images from the tag, then pin each
deployment to its build (`./deploy.sh pin latest` after `oc start-build`). Do not run `deploy.sh all` against a live stack.

## Sign-in through Keycloak (signin-proxy.yaml)

Instead of the dev accounts, a stack can sign its users in at the GAIK Keycloak
(`../keycloak`, its README says how to bring it up, add accounts and add
Google). `PROJECT=<project> INSTANCE=<name> ./deploy.sh signin` runs an
oauth2-proxy in front of the web app, points the stack's Route at it and sets
the web app's `WIZARD_AUTH_MODE=proxy` and `WIZARD_OIDC_*`; `signin-off` undoes
it. The web app does not take the proxy's word for who the user is: it checks the
forwarded access token itself (`lib/proxy-auth.ts`). The privacy notice (`/privacy`) and
the security contact open without signing in; a stack that already runs the proxy gets
this by running `signin` again.

`./deploy.sh user-tokens` has the api check the same token on every call
(`wizard_api/user_token.py`), so that the service token alone acts for nobody. Update
both images first. The api gets the `WIZARD_OIDC_*` settings the running web app has, so
run the command again after changing one there, such as the admin group. Where the stack has
its network policies, the command also opens the api's way to Keycloak's public keys
(`networkpolicy-user-tokens.yaml`). `user-tokens-off` takes the check and that rule away,
and `signin-off` does so too: after a later `signin`, run `user-tokens` again.

## Sign-in through the GAIK demo's Supabase

A stack whose users make their accounts in the GAIK demo signs them in through
the demo's Supabase project instead (`solution_wizard_v2/README.md`,
"Supabase sign-in"). The mode is chosen at run time, so the stack's usual
web image serves it. To move a stack from the Keycloak sign-in to it, first stop the web app
and put the sessions back under the addresses
([the steps](../../wizard_api/README.md#before-a-change-of-sign-in-service)): every user gets
a new account and would otherwise see none of their sessions. Then:

1. Put the project's URL and **public** key in a Secret of the stack's own (the
   demo's secret key never goes to the wizard):

   ```bash
   oc create secret generic "$NAME-supabase" -n "$PROJECT" \
     --from-literal=WIZARD_SUPABASE_URL='<project URL>' \
     --from-literal=WIZARD_SUPABASE_KEY='<public key>'
   ```

2. In the demo's Supabase project, add `https://$WEB_HOST/` to the redirect
   URLs, and check that *Confirm email* is on and the `access_requests` rules
   are applied (`toolkit_demo_app/docs/AUTH_FLOW.md`).
3. Take the Keycloak proxy away: `PROJECT=<project> INSTANCE=<name> ./deploy.sh signin-off`.
   The Route leads to the web app again and its `WIZARD_OIDC_*` settings go.
4. Set the mode and read the Secret:

   ```bash
   oc set env "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" --from="secret/$NAME-supabase"
   oc set env "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" \
     WIZARD_AUTH_MODE=supabase WIZARD_SUPABASE_ACCESS=access_requests WIZARD_DEV_USERS-
   ```

5. Check: an approved demo account gets in, one still waiting is told so (unless
   `WIZARD_SUPABASE_PENDING_HOURS` is set), and the sign-in page links to the demo's
   sign-up.

Back to Keycloak: `oc set env "deployment/$WEB_DEPLOYMENT" WIZARD_AUTH_MODE-`,
`./deploy.sh signin`, and `./deploy.sh user-tokens` if the api checked the users' tokens
before. Stop the web app and put the sessions back under the addresses first on this way
too: a session belongs to the account, not to the address.

## Encryption at rest

What an installation has to encrypt on any platform, and where the keys belong:
[ENCRYPTION.md](../ENCRYPTION.md). The other security settings:
[SECURITY-SETUP.md](../SECURITY-SETUP.md). This section has the commands for OpenShift.

The api stores the conversations and blueprints encrypted in the database
(`wizard_api/data_crypto.py`), with keys from the Secret `<name>-data-key`
(`WIZARD_DATA_KEYS`: the api container, and the retention job, which reads the same rows). Before it serves it runs
`python -m wizard_api.data_crypto start`, which brings every stored value onto
the current key and logs which key is in use.

```bash
PROJECT=gaik INSTANCE=s4 ./deploy.sh data-key new|rotate|retire|status
```

`new`, `rotate` and `retire` also point an installed retention job
(`<name>-session-retention`) at the Secret: the job reads the same rows in a pod
of its own, and one installed before the key has no reference to it.

`data-key` is the only thing that writes the Secret: it is not in
`secrets.yaml.example`, and `./deploy.sh secrets` refuses a `secrets.yaml` that
names it. The Secret is the only copy of the keys in the cluster, and without
them nothing stored can be read. After every `new` and `rotate`, store a copy of
`WIZARD_DATA_KEYS` outside the cluster, in the password store the team keeps its
other deployment secrets in, and check that copy before `retire`.

The key covers conversations, blueprints, users' e-mail addresses, the provider keys saved
in the settings, and refused files that wait for an admin's review. The database's other
columns, uploads, generated packages, the results of test runs and Keycloak's database are
protected by the encryption of the volumes they are on
([what is encrypted by what](../ENCRYPTION.md#what-is-encrypted-by-what)). The storage
class decides that, not these manifests, so check with the platform's operator that its
volumes are encrypted ([Encrypt the storage](../ENCRYPTION.md#1-encrypt-the-storage)).

### When the Secret is gone

Without the Secret the api refuses to start once encrypted rows are stored: it
never reads them as empty. Put the keys back from the copy, without printing
them or putting them on a command line, then point the api and the retention job
at the Secret again and check:

```bash
d="$(mktemp -d)"; chmod 700 "$d"
( umask 077; IFS= read -rs v; printf '%s' "$v" > "$d/WIZARD_DATA_KEYS" )   # paste the copy, then Enter
oc create secret generic <name>-data-key -n <project> --from-file="$d/WIZARD_DATA_KEYS"
rm -rf "$d"
oc set env deployment/<name>-api -n <project> --containers=<name>-api --from=secret/<name>-data-key
oc set env cronjob/<name>-session-retention -n <project> --from=secret/<name>-data-key   # where the job is installed
oc rollout restart deployment/<name>-api -n <project>
oc rollout status deployment/<name>-api -n <project>
PROJECT=<project> INSTANCE=<instance> ./deploy.sh data-key status   # "0 values not on it"
```

The value is the whole `WIZARD_DATA_KEYS` as stored, every `<id>:<key>` entry
in order. `oc create` fails if the Secret is there after all, and unlike
`oc apply` it keeps no second copy of the keys in the Secret's annotations.
Both manifests already name the Secret, so `oc set env` usually changes
nothing and the restart is what starts the api on the restored Secret; wait for
the rollout before the status check, which runs in the api's pod.

A database restored into another project or cluster (see "Database backups")
needs the same keys there, set the same way before its api starts. Never run
`data-key new` against a database that already holds encrypted rows: a new key
reads none of them, and the api refuses to start.

The keys belong to the GAIK team; how to change them, and how to go back to an
api from before this, is in the operations guide the team was given.

## Database backups

Every night at 02:20 (Helsinki) the CronJob `<name>-db-backup` (`db-backup.yaml`)
dumps the wizard's database (`pg_dump -Fc`) into memory, checks it with
`pg_restore --list`, encrypts it for an OpenPGP public key and only then writes
it to the volume `<name>-db-backup` as `wizard-<date>.dump.gpg`. Before each run,
dumps 14 days old or older are deleted, except the 3 newest. The public key is
in the Secret `<name>-backup-key`; the private key is never in the project, so a
copy of the volume or a read of the project's Secrets reads no dump. Without the
Secret the job fails rather than write a plain dump.

```bash
PROJECT=gaik INSTANCE=s4 ./deploy.sh backup-key backup-public.asc   # set or replace the public key
PROJECT=gaik INSTANCE=s4 ./deploy.sh backup                         # install the CronJob and take a backup now
PROJECT=gaik INSTANCE=s4 ./deploy.sh backups                        # the latest run, the key used and the dumps kept
```

`manifests` and `all` leave the backup out; it is installed per instance with
`backup`, s4 first. The key belongs to the GAIK team: making the key pair and
keeping the private key are in the operations guide the team was given.
`backup-key` refuses a file with a private key in it and a key that cannot
encrypt, and prints the fingerprint it sets.

What a backup does not cover:

- The sessions volume (uploads, PoC packages, the agent's transcripts). It is
  ReadWriteOnce and mounted by the api, so it needs another method.
- The loss of the whole project: the volume is in the same project as the
  database.
- A session removed by its user or by the 90-day retention stays in the dumps
  until they are deleted, at most 14 days later (longer while fewer than 4 dumps
  are kept). A failed night keeps the dumps until the next run that succeeds in
  pruning: check `backups` after a failure.
- Where conversations are stored encrypted (`WIZARD_DATA_KEYS`), a restored dump
  is readable only with the data keys of its day: keep them with the private key.

### Restore drill

Restore into a throwaway database in a pod of its own, never into the live one.
The dump is decrypted on the computer that holds the private key and goes to the
pod through a pipe, so the plain dump is written nowhere. Start the pod when no
`<name>-db-backup-*` pod is running (a backup Job holds the volume while it runs):

```bash
N=wizard-v2-s4
oc run $N-restore-drill -n gaik --restart=Never --image=docker.io/pgvector/pgvector:pg17-trixie \
  --overrides='{"spec":{"volumes":[{"name":"b","persistentVolumeClaim":{"claimName":"'$N'-db-backup","readOnly":true}}],
    "containers":[{"name":"drill","image":"docker.io/pgvector/pgvector:pg17-trixie",
    "env":[{"name":"POSTGRES_HOST_AUTH_METHOD","value":"trust"},{"name":"PGDATA","value":"/tmp/pgdata"}],
    "volumeMounts":[{"name":"b","mountPath":"/backup","readOnly":true}]}]}}'
oc wait -n gaik pod/$N-restore-drill --for=condition=Ready
oc exec -n gaik $N-restore-drill -- ls -l /backup
set -o pipefail
oc exec -n gaik $N-restore-drill -- cat /backup/wizard-<date>.dump.gpg \
  | gpg --decrypt \
  | oc exec -i -n gaik $N-restore-drill -- pg_restore -U postgres -d postgres --no-owner --exit-on-error
oc exec -n gaik $N-restore-drill -- psql -U postgres -Atc \
  'select count(*) from wizard_sessions; select count(*) from blueprint_versions'
oc delete -n gaik pod/$N-restore-drill
```

Compare the counts with the live database's. The pod has no Service, so only
`oc exec` reaches it, and its data goes with it.

## Maintenance break

The web app can close the service for a break and show a maintenance page
(`solution_wizard_v2/lib/maintenance.ts`). It is switched with `oc set env` on
the **web** deployment only. Never `oc apply` the manifests for it: the live
deployment carries settings they lack. Each `oc set env` rolls out a new web
pod, about half a minute.

| Var | Value |
|-----|-------|
| `WIZARD_MAINTENANCE` | `planned`: nothing is refused, every page shows a banner about the coming break. `on`: every page answers with the maintenance page (Finnish first, English below) and every API call with `503`, `Retry-After` and `x-wizard-maintenance: on`; an open page shows a notice with a reload button on its next API refusal, keeping unsent text in place. Unset or anything else: off |
| `WIZARD_MAINTENANCE_START` | optional, ISO 8601 (`2026-12-04T16:00:00Z`): when a planned break begins, for the banner |
| `WIZARD_MAINTENANCE_UNTIL` | optional, ISO 8601: when the break is expected to end, for the page, the banner and `Retry-After` (5 minutes without it) |
| `WIZARD_MAINTENANCE_MESSAGE` | optional: one line of your own on the page and the banner, plain text, at most 500 characters |
| `WIZARD_MAINTENANCE_ALLOW` | optional: signed-in addresses that still get in while the mode is `on`, comma-separated, to check the service before it opens |

The sign-in pages and `/privacy` stay open while the mode is on, so an address on
the list can sign in. The web pod's probes are TCP checks and do not see the
mode. Behind the Keycloak sign-in (`signin-proxy.yaml`) a visitor who is signed
out meets the Keycloak sign-in before the maintenance page.

A running agent turn goes on in the api pod and is saved; the mode refuses only
new requests, and the browser's stream ends when the web pod is replaced.
So, for a break that restarts the api or the database:

```bash
WEB_DEPLOYMENT=wizard-v2-web   # wizard-v2-<instance>-web for a second stack
# 1. Some hours before: the banner.
oc set env "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" WIZARD_MAINTENANCE=planned \
  WIZARD_MAINTENANCE_START=2026-12-04T16:00:00Z WIZARD_MAINTENANCE_UNTIL=2026-12-04T18:00:00Z
# 2. At the start: close, with yourself on the list.
oc set env "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" WIZARD_MAINTENANCE=on \
  WIZARD_MAINTENANCE_ALLOW='<your sign-in address>'
# 3. Give the turns already running a few minutes to end (the api log), then
#    do the work, and check the service signed in as the address on the list.
# 4. Open again.
oc set env "deployment/$WEB_DEPLOYMENT" -n "$PROJECT" WIZARD_MAINTENANCE- \
  WIZARD_MAINTENANCE_START- WIZARD_MAINTENANCE_UNTIL- WIZARD_MAINTENANCE_MESSAGE- WIZARD_MAINTENANCE_ALLOW-
```

What the mode cannot cover: while the web pod itself is down or being
replaced, nothing answers, and the Rahti router shows its own error page.

## Environment variables

**wizard-v2-api** (runtime):

| Var | Source | Notes |
|-----|--------|-------|
| `WIZARD_INSTANCE_NAME` | deployment | resource-name prefix of this stack (`wizard-v2` or `wizard-v2-<instance>`) |
| `WIZARD_DATABASE_URL` | secret `wizard-v2-db` / `database-url` | `postgresql+psycopg://…@wizard-v2-db:5432/wizard_v2` |
| `WIZARD_SESSION_OUTPUT_ROOT` | deployment | `/data/sessions` (PVC) |
| `WIZARD_MAX_CASES_PER_SESSION` | deployment | cases one session may open; default `100` |
| `WIZARD_MAX_SESSION_INPUT_MB` | deployment | input of one session's open cases and its PoC test files together; default `1024`. Size it to the sessions PVC, which every session shares |
| `WIZARD_SESSION_MAX_COST_USD`, `WIZARD_USER_MAX_COST_USD`, `WIZARD_DEPLOYMENT_MAX_COST_USD`, `WIZARD_MAX_SESSIONS_PER_USER`, `WIZARD_COST_WARN_RATIO`, `WIZARD_CAP_RESET`, `WIZARD_CAP_RESET_WEEKDAY`, `WIZARD_CAP_RESET_DAY` | deployment (`oc set env`) | usage caps, on by default (5.4 / 10.8 / 2000 USD, 3 sessions, 0.8); `0` turns a cap off. See the API README, "Usage caps" |
| `WIZARD_ADVANCED_SESSION_MAX_COST_USD`, `WIZARD_ADVANCED_USER_MAX_COST_USD` | deployment (`oc set env`) | the Advanced tier's caps, 21.6 / 54 USD unless set |
| `WIZARD_GATE_APPROVAL`, `WIZARD_ALLOWED_MODELS`, `WIZARD_NORMAL_MODELS`, `WIZARD_EFFORT_MODELS`, `WIZARD_OWN_KEYS`, `WIZARD_WEB_SEARCH`, `WIZARD_DEFAULT_TIER`, `WIZARD_LOCKED_SETTINGS`, `WIZARD_TRANSCRIPTION_HOSTS` | deployment (`oc set env`) | defaults and bounds of what an admin changes in the interface. See the API README, "Usage tiers and settings" |
| `WIZARD_USD_EUR_RATE` | deployment (`oc set env`) | euros per US dollar for the cost on traces (`gaik.cost.eur`), a fixed rate changed by hand; unset leaves traces in USD. See the API README, "Telemetry for the WP5 stack" |
| `WIZARD_AIOPS_RECORD_TEXT` | deployment (`oc set env`) | `1` also sends the text of chat messages and replies on a turn's spans, for sessions whose user allowed storing under the question that names the text; unset, no text is sent. See the API README, "Message and reply text on a turn's spans" |
| `WIZARD_AIOPS_RECORD_THINKING` | deployment (`oc set env`) | `1` beside `WIZARD_AIOPS_RECORD_TEXT=1` also sends the model's reasoning (from most models a summary), for sessions whose user allowed storing under the question that names it; needs a web app and a collector of the same version. See the API README, "The model's reasoning" |
| `WIZARD_AIOPS_RECORD_FILE_CONTENT` | deployment (`oc set env`) | `1` beside `WIZARD_AIOPS_RECORD_TEXT=1` also sends the content of a session's text files, the PoC's answers and a reviewer's decisions, for sessions whose user allowed storing under the question that names the files; needs a web app and a collector of the same version. See the API README, "A session's files" |
| `WIZARD_HISTORY_URL`, `WIZARD_HISTORY_HEADERS` | deployment and secret | the monitoring stack's history service (`https://session-history-gaik-aiops.2.rahtiapp.fi`) and this install's key for it, for the api container only; the agent then reads its own session's history before it proposes improvements. Unset, nothing is read. See the API README, "Reading it back", and `gaik-aiops/deploy/k8s/stack/README.md`, "The session history" |
| `WIZARD_API_TOKEN` | secret `wizard-v2-token` | service token, same value on web (#135) |
| `WIZARD_DATA_KEYS` | secret `wizard-v2-data-key` | keys for encryption at rest ("Encryption at rest") |
| `WIZARD_DATA_WRITE_PLAIN` | deployment (unset) | see the operations guide |
| `CLAUDE_CODE_USE_FOUNDRY` | secret `gaik-demo-api-keys` | `1` in prod |
| `ANTHROPIC_FOUNDRY_API_KEY` | secret `gaik-demo-api-keys` | Azure Foundry key |
| `ANTHROPIC_FOUNDRY_RESOURCE` | secret `gaik-demo-api-keys` | `haagahelia-poc-gaik` |
| `ANTHROPIC_DEFAULT_SONNET_MODEL` | secret `gaik-demo-api-keys` | e.g. `claude-sonnet-5-6` |
| `AZURE_API_KEY` | secret `gaik-demo-api-keys` | Azure OpenAI key for the agent's own tool calls (Phase 4 `generate_schema.py` → GAIK SchemaGenerator) |
| `AZURE_ENDPOINT` | secret `gaik-demo-api-keys` | `https://<resource>.openai.azure.com/` |
| `AZURE_API_VERSION` | secret `gaik-demo-api-keys` | optional, gaik default otherwise |
| `AZURE_DEPLOYMENT` | secret `gaik-demo-api-keys` | optional, gaik default deployment otherwise |

Without the Foundry secret the pod still starts (`optional: true`), but the
agent chat endpoint won't work. Without the `AZURE_*` values the chat works but
the agent stops at Phase 4: `generate_schema.py` needs them (and the `gaik`
package the api image installs) to generate the extraction schema.

**wizard-v2-web**: `WIZARD_API_URL` (runtime, → `http://wizard-v2-api:8100`),
`WIZARD_AGENT_CHAT=true` (live agent, not mock), `WIZARD_API_TOKEN` and
`NEXT_SERVER_ACTIONS_ENCRYPTION_KEY` (runtime secrets). `NEXT_PUBLIC_DEV_AUTH`
is a **build-time** arg. Supabase sign-in through the GAIK demo's project is
chosen at run time: `WIZARD_AUTH_MODE=supabase`, `WIZARD_SUPABASE_URL` and
`WIZARD_SUPABASE_KEY` (the public key only), and who gets in: a confirmed address
listed in `WIZARD_ALLOWED_EMAILS`, or, with `WIZARD_SUPABASE_ACCESS=access_requests`,
one whose row in the demo's `access_requests` is approved
(solution_wizard_v2/README.md, "Supabase sign-in"). Without either nobody
gets in, since anyone can create an account in the project with its public key.
`WIZARD_SUPABASE_PENDING_HOURS=<hours>` (at most 720) also lets in a row still
`pending`, that long after sign-up: for an event, set it with `oc set env` and unset
it afterwards. While it is set, open sign-up is open access. First turn *Confirm
email* on and give test runs a capped key of their own (`WIZARD_POC_RUNNER_SECRET`,
above): the usage caps count the chat, not the runs. Several accounts are bounded by
`WIZARD_DEPLOYMENT_MAX_COST_USD` only, and reaching it stops the chat for everyone.
The older build-time pair `NEXT_PUBLIC_SUPABASE_URL` / `NEXT_PUBLIC_SUPABASE_ANON_KEY`
is still read when the run-time one is unset.
The maintenance mode is `WIZARD_MAINTENANCE` and its four companions (runtime,
`oc set env`, see "Maintenance break").
`GAIK_DEMO_URL` (runtime, optional) is where the sign-in page and the account
menu link back to the GAIK demos; it defaults to `https://gaik-demo.2.rahtiapp.fi`,
and an empty value hides the link.

### Supabase sign-in checklist

Go through this before rolling out a release that contains #43, and when a new
stack or a new Supabase project is set up.

The web app lets a Supabase user in only when Supabase has confirmed their
address **and** it is listed in `WIZARD_ALLOWED_EMAILS` or, with
`WIZARD_SUPABASE_ACCESS=access_requests`, the demo has approved their row. With
neither, nobody gets in. With `access_requests` the demo's own approval is the
gate, so its sign-up may stay open (for an event, only while it runs); the steps
below on sign-up apply to the list. `WIZARD_SUPABASE_PENDING_HOURS` opens that gate
to accounts not approved yet (above).

1. **Set `WIZARD_ALLOWED_EMAILS` on the live web Deployment first.** It is in no
   manifest. Set it with `oc set env` before the rollout, so the new pods start
   with it:

   ```bash
   oc set env deployment/wizard-v2-web -n "$PROJECT" \
     WIZARD_ALLOWED_EMAILS='<comma-separated addresses>'
   ```

   For a second instance, the Deployment is `wizard-v2-<instance>-web`. Never
   `oc apply` the deployment manifests to do this. The live Deployments carry
   env vars the manifests lack, and applying them drops those. On a live stack,
   roll out with `./deploy.sh web` (and `api`, `poc-runner`), which builds the
   image and restarts the Deployment. Do not use `./deploy.sh manifests` or
   `all`, which apply `deployment-*.yaml`.
2. **In the Supabase project:**
   - Turn off public sign-up: *Authentication → Sign In / Providers → Allow new
     users to sign up* off.
   - Keep *Confirm email* on.
   - Keep *Secure email change* on.
   - Create accounts by invitation, or create them by hand with *Auto Confirm
     User*.

   Without these settings, someone can register a listed address that has no
   account yet, and then get in as that user.
3. **After the rollout**, check with a listed account that sign-in works. Check
   with an unlisted one that it is refused.

## Notes / open items

- **Health**: api uses `GET /health`; web has no `/api/health` route yet, so its
  probes are `tcpSocket:3000`. Add a real health route later for deeper checks.
- **Single replica**: `wizard-v2-api` is `Recreate` + RWO PVC + per-session live
  agent state — do not scale beyond 1 replica without moving session output to
  RWX/S3 (Allas) and externalising agent state.
- **Migrations** run on api startup (`alembic upgrade head`); the pod restarts
  until the DB is reachable.
- **Test gate on deploy** — the workflow's `require-green-ci` job refuses a
  commit whose four Solution Wizard V2 checks (`wizard-api`,
  `solution-wizard`, `solution-wizard-v2`, `deploy-manifests`) are not all
  green, or that CI never ran. `deploy-manifests` is the job that runs the
  sandbox Job manifest and deploy-script tests, so a manifest change cannot be
  deployed past a red test. Push the branch and let CI finish before tagging or dispatching.
  `deploy.sh` run by hand has no such gate.
- **RAHTI_TOKEN expiry** — the Rahti `oc login` / registry token (CSC
  service-account token, not stored in this repo) is **~1 year** long. Record
  its expiry date here and renew before then, or deploys silently stop working:
  - RAHTI_TOKEN expires: `TODO — fill from CSC` (created ~09/2026).
