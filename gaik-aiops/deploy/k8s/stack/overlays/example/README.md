# Example overlay: another Kubernetes cluster

A starting point for running the stack outside the two environments this repository was tested in
(`overlays/local` on k3s, `overlays/rahti` on OpenShift). Copy the directory, replace every value marked
`CHANGE`, create the Secrets, then render and apply.

## What the cluster must provide

| Need | Why |
|---|---|
| Kubernetes 1.27 or newer with a default StorageClass (ReadWriteOnce) | Postgres 10 GiB, Prometheus 10 GiB, MLflow 5 GiB, Grafana 1 GiB |
| A CNI that enforces NetworkPolicy | The base denies ingress by default; without enforcement nothing is isolated |
| An ingress controller with TLS | Grafana is the only public endpoint |
| A registry the cluster can pull from | For the three images this repository builds |
| An OIDC identity provider (optional, recommended) | Grafana sign-in; see `../rahti/patch-grafana-oidc.yaml` for a working example |

## Images

Three images are built from this repository; the others are public upstream images named in the base.

| Image | Build context |
|---|---|
| `gaik-aiops/mlflow` | `gaik-aiops/deploy/compose/mlflow` |
| `gaik-aiops/collection-sink` | `gaik-aiops/shared/collection/sink` |
| `gaik-aiops/session-scores` | `gaik-aiops/wp5-a1/session_scores` |

Build and push them to your registry, then set `newName` and the tag or digest in `kustomization.yaml`.
`../rahti/kustomization.yaml` shows how to pin the upstream images by digest from registries other than
Docker Hub.

## Secrets

Create these in the namespace before the first apply. Generate every value; none is in git.

```bash
NS=gaik-aiops   # CHANGE
pw() { openssl rand -base64 24; }
kubectl -n "$NS" create secret generic aiops-db \
  --from-literal=owner-password="$(pw)" --from-literal=admin-password="$(pw)" \
  --from-literal=writer-password="$(pw)" --from-literal=reader-password="$(pw)" \
  --from-literal=mlflow-password="$(pw)"
kubectl -n "$NS" create secret generic aiops-pseudonym --from-literal=key="$(openssl rand -hex 32)"
kubectl -n "$NS" create secret generic aiops-grafana --from-literal=admin-password="$(pw)"
```

The pseudonymisation key decides which pseudonym each user and session gets: keep it, and back it up
with the database, or earlier pseudonyms no longer match.

## Render and apply

```bash
kubectl kustomize --load-restrictor LoadRestrictionsNone deploy/k8s/stack/overlays/example > /tmp/aiops.yaml
grep -n CHANGE /tmp/aiops.yaml   # must print nothing
kubectl --context <your-context> apply -f /tmp/aiops.yaml
```

## Producers

Applications send OpenTelemetry over OTLP to the collector's Service, ports 4317 and 4318. A producer in
another namespace needs the label `gaik-aiops/producer=true` on its namespace (the base's NetworkPolicy).
A producer outside the cluster needs a token-checked way in; `../rahti/otlp-ingress.yaml` and its README
show one.

## Not covered by this example

- Sign-in in front of MLflow (it stays internal here)
- Backups of the Postgres and MLflow volumes
- An Alertmanager receiver (`deploy/compose/alertmanager/alertmanager.yml`)
