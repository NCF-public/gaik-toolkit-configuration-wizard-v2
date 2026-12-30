# The stack on Kubernetes / OpenShift

Kustomize manifests for the collection and observability stack: Postgres, the collection sink, MLflow,
the OpenTelemetry Collector (with an init container that creates one MLflow experiment per
application), Prometheus, Alertmanager and Grafana. The collector, Prometheus, Grafana and SQL
configuration is read from `deploy/compose` and `shared/collection`, so compose and Kubernetes run the
same configuration.

| Path | What |
|---|---|
| `base/` | Workloads, Services, PVCs and NetworkPolicies, environment-neutral (no namespace, no secrets) |
| `overlays/local/` | Local k3s: namespace, locally built images, local-only secrets, an OpenShift-like UID |
| `overlays/rahti/` | Rahti: its own project, images built on Rahti, Routes for Grafana and MLflow (behind basic auth), secrets created on Rahti |
| `test.sh` | Deploys to k3s, checks the network policies, runs the stack tests through port-forwards |

## How long traces are kept

The CronJob `trace-retention` (`base/trace-retention.yaml`) deletes every night the traces in MLflow's
`wizard-v2-api` experiment that started more than `TRACE_RETENTION_DAYS` ago, 90 by default, at 02:30
Helsinki time: a trace can hold the text of chat messages and replies, and once the wizard has removed a
session its traces can no longer be found by the session's id. The age is the trace's own, not the
session's. The wizard removes a session 90 days after its last change and keeps a session an operator
protects; such a session, or one still in use after 90 days, loses its older traces while it stays, and
its session scores are then counted from the traces left. The job runs `base/trace_retention.py` with the MLflow image's Python and needs no secret.
To see what it would delete, run the script with `--dry-run` against a port-forward to MLflow. Set the
days and the experiments (`TRACE_RETENTION_EXPERIMENTS`, comma-separated) on the CronJob to change them;
a session the user removes in the wizard keeps its traces in MLflow until this job deletes them.

## Run locally (k3s)

The local k3s profile is described in `deploy/k8s/README.md`. Stop the compose stack first, because the
port-forwards use the same local ports, then:

```bash
deploy/k8s/stack/test.sh
```

It builds the sink and MLflow images inside the k3s VM, applies `overlays/local`, waits for every
workload, probes the network policies from an allowed and a disallowed namespace, and runs the stack
tests. `--keep` leaves the stack running.

Render without applying:

```bash
kubectl kustomize --load-restrictor LoadRestrictionsNone deploy/k8s/stack/overlays/local
```

The load restrictor is needed because the configuration files live outside the kustomization root.
Always pass `--context` explicitly; never apply with whatever context happens to be current.

## Built for OpenShift

- **Arbitrary UID:** every container runs under any UID in group 0. The local overlay sets UID
  1000680000 and group 0, as OpenShift's restricted SCC does. Postgres uses the Software Collections
  image, which is made for this; the MLflow image prepares its writable directories for group 0.
- **Locked-down containers:** `runAsNonRoot`, no privilege escalation, all capabilities dropped,
  `RuntimeDefault` seccomp, and requests and limits on every container.
- **Network policies:** ingress is denied unless allowed. Pods in the namespace talk to each other.
  Other namespaces reach only the collector's port 4323, the wizard API's way in, which asks
  for a key, and only when labelled `gaik-aiops/producer=true`.
  The way in without a token (4317 and 4318) is for the local compose stack. Here it listens inside the
  collector's pod only, so no application can send by it; the test scripts reach it with
  `oc port-forward deploy/otel-collector 4318:4318`, which needs a login to the project.
  **Before updating a stack whose collector Service still has ports 4317 and 4318,** move every application that sends to 4317 or 4318
  inside the cluster to a way in with a token: after the update those ports refuse it and its data is
  lost. The base has one for the wizard API and one for the toolkit; for other applications the Rahti
  overlay adds the shared way in, port 4320 (`overlays/rahti/otlp-ingress.yaml`,
  `otlp-ingress-collector.yaml` and `patch-otlp-ingress.yaml`). Another cluster needs the same in its overlay.
  An application in another project uses port 4320 by its public address: the network policies let only
  the router and the stack's own pods reach that port.
  The ways in with a token take OTLP/HTTP only. An application that sends OTLP/gRPC to 4317 has to change
  its exporter to HTTP too (`OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`).
  Port 4322, the toolkit's own way in, is left out on purpose: toolkit runs come from outside the
  cluster, so on Rahti only the router reaches it (`overlays/rahti/otlp-toolkit.yaml`).
- **A Secret for each token, made first:** the collector reads the wizard installs' keys from the Secret
  `aiops-otlp-wizard-installs` and the toolkit's token from `aiops-otlp-toolkit`, and its pod does not start while one is missing. Create a new one (`overlays/rahti/create-secrets.sh`) before applying a
  collector that asks for it.
- **No public endpoints in the base:** MLflow has no sign-in of its own and gets no Route there.
  Routes, TLS and the sign-in in front of MLflow belong in the environment overlay (`overlays/rahti`).
- **MLflow without its server-side jobs:** `MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false`, in compose
  too. With them on, `mlflow server` starts a job runner and seven queue consumers, about 200 MiB each,
  for the judges and prompt optimisation that are started from its UI and for its periodic jobs
  (online scoring with registered scorers, trace archival). The stack uses none of them:
  sessions are scored by its own CronJob (`wp5-a1/session_scores`). Those actions in the UI now answer
  with an error that names the setting. On Rahti those processes took the
  container over its memory limit, and each restart left a job queue in the pod's 64 MiB `/dev/shm`,
  which outlives the container, until it was full and the consumers failed in a loop (issue 461). A
  stack deployed before this gets it with
  `oc -n gaik-aiops set env deployment/mlflow MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false`: the new pod
  starts with an empty `/dev/shm`. Before turning the jobs on, size the memory limit for the eight processes
  and give the job queue another home (`MLFLOW_SERVER_JOB_HUEY_REDIS_URL`): in `/dev/shm` every
  container start in the same pod leaves one more queue behind, whatever the memory limit.

## The wizard API's own way in

The collector keeps the text of chat messages and replies only from spans that come in by the wizard
API's own way in: the OTLP/HTTP receiver on port 4323 (`otlp/wizard-installs`). It asks each install of the
wizard API (`s4`, `staging`) for a key of its own. The collector knows the install
by its key and writes that install's name, and `wizard-v2-api` as the service, on everything the key
brings, whatever the data says. It also replaces each trace id by a hash of the install's name and the id,
the same in traces and logs, so the id in MLflow is not the one the install itself shows.

From every other way in that text is dropped, and the shared one (port 4320) takes nothing from a wizard API
at all, and nothing under the toolkit's name (`gaik-toolkit`), which has port 4322. That one also
replaces each trace id by a hash of it, the same in traces and logs, so a trace sent there is not found in
MLflow by the id its sender shows. On Rahti, `overlays/rahti/otlp-wizard-installs.yaml` adds a Route and a
router NetworkPolicy for port 4323 only.

## A key for each wizard install

The keys are lines `<name>:<key>` in the Secret `aiops-otlp-wizard-installs`, made by
`overlays/rahti/create-secrets.sh` with a line for `s4` and one for `staging`.
`overlays/rahti/wizard-install-keys.sh` lists, adds, rotates and removes installs. The name is what the
alerts and dashboards show, so give an install the name it has had. An install that sent no name before, or
another one, gets the sessions that are open during its move split in two in the scores. Only the api
container of that install may hold its key.

To connect an install:

1. **The key first.** `overlays/rahti/create-secrets.sh` creates the Secret when it is missing. Without it a
   new collector pod does not start. Add an install with `wizard-install-keys.sh add`, then restart the collector (below).
2. Put the install's header in a Secret in its own project. This stores nothing when the
   header could not be read, and the same command puts a rotated key in place of the old one:

   ```bash
   header="$(overlays/rahti/wizard-install-keys.sh header staging)" && [ -n "$header" ] &&
     printf '%s' "$header" |
     oc create secret generic <name> -n <project> --from-file=OTEL_EXPORTER_OTLP_HEADERS=/dev/stdin \
       --dry-run=client -o yaml |
     oc apply --server-side --force-conflicts -n <project> -f -
   unset header
   ```

   Point `OTEL_EXPORTER_OTLP_ENDPOINT` at `https://otlp-wizard-installs-gaik-aiops.2.rahtiapp.fi` in the
   same change, on the api container only. Check in Grafana that the install sends under its name.
3. **Check the storage.** Neither MLflow nor Postgres encrypts what it stores, and the wizard's data key
   does not cover text once it is here. Before any text is recorded, make sure that the volumes of
   both are on encrypted storage:
   [ENCRYPTION.md](../../../../implementation_layer/deploy/ENCRYPTION.md#the-monitoring-stack).
4. **Turn text on** with `WIZARD_AIOPS_RECORD_TEXT=1` on that api container, on a test instance first.
   `WIZARD_AIOPS_RECORD_THINKING=1` beside it adds the model's reasoning or its summaries, and
   `WIZARD_AIOPS_RECORD_FILE_CONTENT=1` the names and content of a session's files. Roll out the web app
   first: an older one asks with a wording under which no text is stored at all. To store no text, set
   `WIZARD_AIOPS_RECORD_TEXT=0`; the install stays on this way in.

**Before updating a stack whose collector Service still has port 4321,** move every install that sends to it.
On that port all installs had one token, and the data's own word said which one sent. This version has closed
it: from its rollout on, what an install sends there is refused and lost. The same goes for an install that
sends to port 4320, which drops everything a wizard API sends and still answers 200, so the install
notices nothing. Look at `OTEL_EXPORTER_OTLP_ENDPOINT` on the api container of every install.

1. When the running collector has no port 4321, first update it to a version that has that port and still takes
   a wizard API's data on the older ones (commit `0c31660a4` is one), and move every install to port 4321:
   the token is in that version's Secret `aiops-otlp-wizard-api`.
2. When it has no port 4323, then update it to a version that has both ports (commit `34bdfb7c` is one). Make
   the Secrets first, and build and roll out the sink too (`oc start-build aiops-sink --follow`): an older sink
   stores what comes in by port 4323 without the install's name.
3. Connect each install to port 4323 as above, one at a time, with a **new** Secret. The old one is the way
   back while port 4321 is open.
4. Roll out this version, and check that every install still arrives.
5. When it has run without trouble, delete by hand what applying it leaves in the cluster: the Route
   `otlp-wizard-api`, the NetworkPolicy `allow-router-to-otlp-wizard-api` and last the Secret
   `aiops-otlp-wizard-api`.

To go back after step 4, roll the collector back to the version with both ports, not to an earlier one: a
collector without port 4323 loses what the installs send there. That version needs the Secret
`aiops-otlp-wizard-api` to start. When it is deleted already, make a new one first with that version's
`create-secrets.sh`.

After `add`, `rotate` or `remove`, restart the collector and wait for the new pod, because it reads the keys when it starts:

```bash
oc rollout restart deployment/otel-collector -n gaik-aiops &&
  oc rollout status deployment/otel-collector -n gaik-aiops
```

The old key works until the new pod is ready. From then on the install's data is lost until it has the new
header, so store that (step 2) and restart its api container right away. Before you do, check with the old
header, which the install's Secret still has, that the old key is refused. The answer has to be 401:

```bash
oc get secret <name> -n <project> -o go-template='{{.data.OTEL_EXPORTER_OTLP_HEADERS | base64decode}}' |
  sed 's/^Authorization=/Authorization: /; s/%20/ /; s/%2B/+/g; s/%2F/\//g; s/%3D/=/g' |
  curl -sS -o /dev/null -w '%{http_code}\n' -H @- -H 'Content-Type: application/json' \
    -d '{"resourceLogs":[]}' https://otlp-wizard-installs-gaik-aiops.2.rahtiapp.fi/v1/logs
```

From an install the collector takes only the wizard API's own metrics (`filter/wizard-metrics` in
`deploy/compose/otel-collector.yaml`). When the API gets a metric whose name does not start with `wizard.` or
`http.server.`, add it there first.

## When a sender's clock is wrong

From any way in, the collector leaves out a metric's points that are more than 5 minutes old or more than
1 minute ahead (`filter/metrics` in `deploy/compose/otel-collector.yaml`), without an error to the sender. When an
application's metrics are missing and its logs arrive, look at the clock of the machine it runs on. The limits
go with `out_of_order_time_window` in `deploy/compose/prometheus/prometheus.yml`: together they stay below it.

## When the collector is near its memory limit

It then answers 503, to every sender, until it has caught up. The wizard API tries again for 2 seconds at most
(more with `OTEL_EXPORTER_OTLP_TIMEOUT`), so what it sends during a longer refusal is lost, audit events
included. The collector counts it, in Prometheus:
`sum by (receiver) (increase(otelcol_receiver_refused_log_records_total[1h]))`.
The limits are `memory_limiter` in `deploy/compose/otel-collector.yaml` and `GOMEMLIMIT` in
`base/otel-collector.yaml`, which goes with the container's memory limit: change the two together.

## The session history

The wizard proposes a better blueprint from what happened to the last one, and that is in MLflow, which
no other project reaches. `base/session-history.yaml` is a small service that answers one question, about
one session: `POST /v1/history` with a test run of the session
([what it answers](../../../wp5-a1/session_scores/README.md#a-sessions-history-for-the-wizard)). It runs the
`session-scores` image, keeps nothing and writes nothing.

Each install has a key of its own for it, in the Secret `aiops-session-history` (`create-secrets.sh`),
and gets only the sessions stored under its name. It is not the key the install sends with. On Rahti the
installs use the Route in `overlays/rahti/session-history.yaml`. To take it into use:

1. Finish [the move to a key for each install](#a-key-for-each-wizard-install) first: this version of the
   collector is rolled out, every install sends to port 4323, and port 4320 is closed to senders. The service goes by the
   name a session was stored under, and only port 4323 checks that name. An application that still uses
   port 4320 needs another way in before that. Give no install its history key before this is done.
2. Build the image, which has the service: `oc start-build aiops-session-scores --follow`. An image from
   before it does not start the service.
3. Create the Secret with `overlays/rahti/create-secrets.sh`, then apply the overlay. Without the Secret the
   pod does not start; nothing else waits for it.
4. Put the install's header in a **new** Secret in its own project. Do not use the name of the Secret with
   the header it sends with: this command would write over that key.

   ```bash
   header="$(SECRET=aiops-session-history overlays/rahti/wizard-install-keys.sh header <install>)" &&
     [ -n "$header" ] &&
     printf '%s' "$header" |
     oc create secret generic <install>-session-history -n <project> \
       --from-file=WIZARD_HISTORY_HEADERS=/dev/stdin --dry-run=client -o yaml |
     oc apply --server-side -n <project> -f -
   unset header
   ```

5. On that install's api container only, set `WIZARD_HISTORY_HEADERS` from that Secret and
   `WIZARD_HISTORY_URL=https://session-history-gaik-aiops.2.rahtiapp.fi`. Without both, its wizard reads no
   history and works as before.

The service has no way in from other namespaces but the Route, and its pod reaches only MLflow and DNS
(`base/networkpolicy.yaml`).

After `add`, `rotate` or `remove`, restart `deployment/session-history`. To close the way in, delete the Route.

## Removing one session's traces

For a user's request to have what was stored of a session removed, `overlays/rahti/remove_session_traces.py`
finds the session's traces in MLflow by the session's pseudonym and deletes them with `--apply`. It
needs the session's id and the pseudonym key (the Secret `aiops-pseudonym`), read from the environment
so that the key is neither typed nor printed, and MLflow reached through a port-forward: the public
address refuses deletes. Without `--apply` it only lists the traces. It prints ids and times, never the
text of a message.

The id is needed: once the session is removed in the wizard, by its user or by the 90-day clean-up, its
traces can no longer be found this way.

The script removes traces only; a rating's comment goes with them (it is the feedback on the session's
first trace). The session's blueprint version runs, which the `session-scores` job writes, stay: they
hold numbers and thumbs, no comment text, and are found by the tag `gaik.session.id` with the session's
pseudonym, which the script prints.

## Changing Secrets

`create-secrets.sh` never replaces a Secret. The database passwords are set when Postgres first starts,
so changing `aiops-db` afterwards also needs `ALTER ROLE` in Postgres. A new pseudonym key gives every
user a new pseudonym and cuts the link to earlier events; change it only on purpose. A new
`aiops-otlp-ingress` or `aiops-otlp-toolkit` token needs the same value in each producer's Secret,
and a restart of the collector and of each producer. One wizard install's key is changed with
`wizard-install-keys.sh rotate` ("A key for each wizard install").

## Not yet covered

- OpenBao on Kubernetes; the pseudonymisation key comes from a Secret here
- MLflow runs two workers within a 4 GiB limit. Without the job processes the rest add up to about
  0.9 GiB at rest, going by their sizes on Rahti before the change; the container has not been read
  after it, nor with many users at once
