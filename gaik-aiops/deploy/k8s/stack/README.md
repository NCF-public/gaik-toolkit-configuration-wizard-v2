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
  Other namespaces reach only the collector's OTLP ports (4317, 4318, and 4321, the wizard API's own
  way in, which asks for its token on top), and only when labelled `gaik-aiops/producer=true`.
  Port 4322, the toolkit's own way in, is left out on purpose: toolkit runs come from outside the
  cluster, so on Rahti only the router reaches it (`overlays/rahti/otlp-toolkit.yaml`).
- **A Secret for each token, made first:** the collector reads the wizard API's token from the Secret
  `aiops-otlp-wizard-api` and the toolkit's from `aiops-otlp-toolkit`, and its pod does not start
  while either is missing. Create a new one (`overlays/rahti/create-secrets.sh`) before applying a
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

## Not yet covered

- The collector's OTLP Route for producers in other projects (M2)
- OpenBao on Kubernetes; the pseudonymisation key comes from a Secret here
- A purge CronJob for `collection.purge_expired()`
- MLflow runs two workers within a 2 GiB limit. Without the job processes the rest add up to about
  0.9 GiB at rest, going by their sizes on Rahti before the change; the container has not been read
  after it, nor with many users at once
