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
in the Secret `aiops-otlp-wizard-api`. Everything sent to the shared way in arrives as before, with that
text dropped. On Rahti, `overlays/rahti/otlp-wizard-api.yaml` adds a Route and a router NetworkPolicy
for that port only.

Switch over in this order:

1. **The Secret first.** `overlays/rahti/create-secrets.sh` creates `aiops-otlp-wizard-api` when it is
   missing. The collector Deployment reads it (`base/otel-collector.yaml`): without it the new pod does
   not start, and the old pod keeps running the old configuration.
2. **Roll out the collector** with the new configuration and check that the new pod is ready.
   When the running collector's Service still has ports 4317 and 4318, first do step 3 for every instance
   that sends to them, and move the other applications too ("Network policies" above): this rollout closes
   those ports. The running collector needs port 4321 for that. One without it is first updated to a version
   that has both (commit `0c31660a4` is one).
3. **Move one wizard API instance at a time** to its own way in: copy the token, without printing it,
   into a Secret in that instance's project as `OTEL_EXPORTER_OTLP_HEADERS`
   (`Authorization=Bearer%20<token>`), and point `OTEL_EXPORTER_OTLP_ENDPOINT` at the way in's address.
   Set both on the api container only. Until an instance is moved, its message text is dropped.
4. **Check the storage.** Neither MLflow nor Postgres encrypts what it stores, and the wizard's data key
   does not cover text once it is here. Before any text is recorded, make sure that the volumes of
   both are on encrypted storage:
   [ENCRYPTION.md](../../../../implementation_layer/deploy/ENCRYPTION.md#the-monitoring-stack).
5. **Turn text on** with `WIZARD_AIOPS_RECORD_TEXT=1` on that api container, on a test instance first.
   `WIZARD_AIOPS_RECORD_THINKING=1` beside it adds summaries of the model's reasoning, and
   `WIZARD_AIOPS_RECORD_FILE_CONTENT=1` the names and content of a session's files. Roll out the
   collector and the web app first. An older collector removes the summaries' text, and one from before
   15 Dec 2026 has no rule for file text, so it does not limit that text to the wizard API's own way in.
   An older web app asks with a wording under which no text is stored at all.

To go back, point the instance at the shared way in (port 4320, which only the Rahti overlay has) and its
earlier Secret again, then roll out the collector. Without that overlay there is no other way in to go
back to: leave the instance on this one, and turn text off with `WIZARD_AIOPS_RECORD_TEXT=0`. The Secret, the Route and the NetworkPolicy stay until they are deleted by hand.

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
alerts and dashboards show, so give an install the name it has had.

1. Create the Secret, then roll out the collector. Port 4321 works as before.
2. Move one install at a time. Put its header in a Secret in its own project, through a pipe:

   ```bash
   overlays/rahti/wizard-install-keys.sh header staging |
     oc create secret generic <name> -n <project> --from-file=OTEL_EXPORTER_OTLP_HEADERS=/dev/stdin
   ```

   Point `OTEL_EXPORTER_OTLP_ENDPOINT` at `https://otlp-wizard-installs-gaik-aiops.2.rahtiapp.fi` in the
   same change, on the api container only. The two go together: neither port takes the other's key.
3. Check in Grafana that the install still sends under its name.
4. When every install is moved, port 4321 and its token can be taken away.

After `add`, `rotate` or `remove` the collector has to be restarted: it reads the keys when it starts.
A rotated key stops working at that restart, so until the install has the new header its data is lost.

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
- MLflow runs two workers within a 2 GiB limit. Without the job processes the rest add up to about
  0.9 GiB at rest, going by their sizes on Rahti before the change; the container has not been read
  after it, nor with many users at once
