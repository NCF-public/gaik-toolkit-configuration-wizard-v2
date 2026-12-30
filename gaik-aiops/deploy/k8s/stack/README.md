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
  Other namespaces reach only the collector's ports 4321 and 4323, the wizard API's ways in, which ask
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
- **A Secret for each token, made first:** the collector reads the wizard API's token from the Secret
  `aiops-otlp-wizard-api`, the wizard installs' keys from `aiops-otlp-wizard-installs` and the toolkit's
  from `aiops-otlp-toolkit`, and its pod does not start while one is missing. Create a new one (`overlays/rahti/create-secrets.sh`) before applying a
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
API's own way in: the OTLP/HTTP receiver on port 4321 (`otlp/wizard-api`), behind its own bearer token
in the Secret `aiops-otlp-wizard-api`. From every other way in that
text is dropped, and the shared one (port 4320) takes nothing from a wizard API at all, and nothing under
the toolkit's name (`gaik-toolkit`), which has port 4322. That one also
replaces each trace id by a hash of it, the same in traces and logs, so a trace sent there is not found in
MLflow by the id its sender shows. On Rahti, `overlays/rahti/otlp-wizard-api.yaml` adds a Route and a router NetworkPolicy
for that port only.

Switch over in this order:

1. **The Secret first.** `overlays/rahti/create-secrets.sh` creates `aiops-otlp-wizard-api` when it is
   missing. The collector Deployment reads it (`base/otel-collector.yaml`): without it the new pod does
   not start, and the old pod keeps running the old configuration.
2. **Roll out the collector** with the new configuration and check that the new pod is ready.
   When the running collector's Service still has ports 4317 and 4318, first do step 3 for every instance
   that sends to them, and move the other applications too ("Network policies" above): this rollout closes
   those ports. The running collector needs port 4321 for that. One without it is first updated to a version
   that has both (commit `0c31660a4` is one). An instance that sends to port 4320 is moved first in the same
   way: after this rollout that port drops everything a wizard API sends.
3. **Move one wizard API instance at a time** to its own way in: copy the token, without printing it,
   into a Secret in that instance's project as `OTEL_EXPORTER_OTLP_HEADERS`
   (`Authorization=Bearer%20<token>`), and point `OTEL_EXPORTER_OTLP_ENDPOINT` at the way in's address.
   Set both on the api container only. Until an instance is moved, its message text is dropped, and once
   the collector is rolled out (step 2), everything from an instance that still sends to port 4320.
4. **Check the storage.** Neither MLflow nor Postgres encrypts what it stores, and the wizard's data key
   does not cover text once it is here. Before any text is recorded, make sure that the volumes of
   both are on encrypted storage:
   [ENCRYPTION.md](../../../../implementation_layer/deploy/ENCRYPTION.md#the-monitoring-stack).
5. **Turn text on** with `WIZARD_AIOPS_RECORD_TEXT=1` on that api container, on a test instance first.
   `WIZARD_AIOPS_RECORD_THINKING=1` beside it adds the model's reasoning or its summaries, and
   `WIZARD_AIOPS_RECORD_FILE_CONTENT=1` the names and content of a session's files. Roll out the
   collector and the web app first. An older collector removes the summaries' text, and one from before
   15 Dec 2026 has no rule for file text, so it does not limit that text to the wizard API's own way in.
   An older web app asks with a wording under which no text is stored at all.

There is no way back to the shared way in: port 4320 drops what comes under the wizard API's name, and
metrics whose names start with `wizard`, without an error to the sender. So before a collector with that rule
is rolled out, every wizard API has to be on a way in of its own. To store no text, leave the instance on
this way in and set `WIZARD_AIOPS_RECORD_TEXT=0`.

Only the wizard API may hold this token: the collector takes what arrives with it as the wizard API's,
whatever name the data carries. Keep it in a Secret that only the api container reads.

## A key for each wizard install

Every install of the wizard API that uses port 4321 has the same token, and the collector takes the
install's name (`deployment.environment.name`: `s4`, `staging`) from the data. Port 4323
(`otlp/wizard-installs`) asks each install for a key of its own instead. The collector knows the install
by its key and writes that install's name, and `wizard-v2-api` as the service, on everything the key
brings, whatever the data says. It also replaces each trace id by a hash of the install's name and the id,
the same in traces and logs, so the id in MLflow is not the one the install itself shows. The rest is the same as on port 4321, the text that is kept included.

The keys are lines `<name>:<key>` in the Secret `aiops-otlp-wizard-installs`, made by
`overlays/rahti/create-secrets.sh` with a line for `s4` and one for `staging`.
`overlays/rahti/wizard-install-keys.sh` lists, adds, rotates and removes installs. The name is what the
alerts and dashboards show, so give an install the name it has had. An install that sent no name before, or
another one, gets the sessions that are open during its move split in two in the scores.

1. **Before the collector is rolled out, no install may send to port 4320.** From that rollout on the port
   drops everything a wizard API sends, and still answers 200, so the install notices nothing. Look at
   `OTEL_EXPORTER_OTLP_ENDPOINT` on the api container of every install, staging included. Move one that points
   at the shared way in to port 4321 first (step 3 of "The wizard API's own way in" above), and check in
   Grafana that its data arrives. When the running collector has no port 4321 yet, first update it to a version
   that has the port and still takes a wizard API's data on port 4320 (step 2 there names one).
2. Create the Secret, then roll out the collector and the sink. Port 4321 works as before; port 4320 takes
   nothing from a wizard API any more.
3. Move one install at a time. Put its header in a Secret in its own project. This stores nothing when the
   header could not be read, and the same command puts a rotated key in place of the old one:

   ```bash
   header="$(overlays/rahti/wizard-install-keys.sh header staging)" && [ -n "$header" ] &&
     printf '%s' "$header" |
     oc create secret generic <name> -n <project> --from-file=OTEL_EXPORTER_OTLP_HEADERS=/dev/stdin \
       --dry-run=client -o yaml |
     oc apply --server-side --force-conflicts -n <project> -f -
   unset header
   ```

   Use a new Secret for this, and keep the one with the header for port 4321 until step 5: it is the way back.

   Point `OTEL_EXPORTER_OTLP_ENDPOINT` at `https://otlp-wizard-installs-gaik-aiops.2.rahtiapp.fi` in the
   same change, on the api container only. The two go together: neither port takes the other's key.
4. Check in Grafana that the install still sends under its name.
5. When every install is moved, close port 4321. The move is not finished before that: until then whoever holds
   the shared token can still send under any install's name. These go in one change, since the collector does
   not start with a pipeline or an extension that names a missing part:
   - `deploy/compose/otel-collector.yaml`: the receiver `otlp/wizard-api`, the extension
     `bearertokenauth/wizard-api` and its place in `service.extensions`, the pipeline `traces/in-wizard-api`,
     and the receiver's place in the pipelines `logs` and `metrics`
   - `deploy/compose/docker-compose.yml`: the port and `OTLP_WIZARD_API_TOKEN`
   - `base/otel-collector.yaml`: the Service's port, the container's port and `OTLP_WIZARD_API_TOKEN`. The
     readiness probe is on port 4323 already
   - `base/networkpolicy.yaml`: port 4321
   - `overlays/rahti/otlp-wizard-api.yaml` and its line in `kustomization.yaml`, and the Secret in
     `overlays/rahti/create-secrets.sh` and `overlays/local/kustomization.yaml`
   - `test.sh`, the tests and the guides that send to port 4321

   Then roll out the collector, and delete by hand what applying leaves in the cluster: the Route, the
   NetworkPolicy and last the Secret `aiops-otlp-wizard-api`.

**To go back** before step 5, first point the install at port 4321's address again with its earlier header, and
check that its data arrives. Only then roll the collector back: an earlier collector has no port 4323, and what
is sent there is lost.

After `add`, `rotate` or `remove`, restart the collector and wait for the new pod, because it reads the keys when it starts:

```bash
oc rollout restart deployment/otel-collector -n gaik-aiops &&
  oc rollout status deployment/otel-collector -n gaik-aiops
```

The old key works until the new pod is ready. From then on the install's data is lost until it has the new
header, so store that (step 3) and restart its api container right away. Before you do, check with the old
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

1. Finish [the move to a key for each install](#a-key-for-each-wizard-install) first, its step 5 included:
   every install sends to port 4323, and ports 4321 and 4320 are closed to senders. The service goes by the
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
`aiops-otlp-ingress` or `aiops-otlp-wizard-api` token needs the same value in each producer's Secret,
and a restart of the collector and of each producer. One wizard install's key is changed with
`wizard-install-keys.sh rotate` ("A key for each wizard install").

## Not yet covered

- OpenBao on Kubernetes; the pseudonymisation key comes from a Secret here
- MLflow runs two workers within a 4 GiB limit. Without the job processes the rest add up to about
  0.9 GiB at rest, going by their sizes on Rahti before the change; the container has not been read
  after it, nor with many users at once
