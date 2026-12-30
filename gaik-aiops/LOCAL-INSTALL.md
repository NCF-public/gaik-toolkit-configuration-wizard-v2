# Run the monitoring stack on your own computer

This guide starts the whole stack (OpenTelemetry collector, MLflow, Grafana, Prometheus, Postgres)
with Keycloak as its sign-in service. The commands are the same on Windows, macOS and Linux, because
everything runs in Docker containers.

It is for trying the stack and for development. The passwords below are in the repository, and the
pages answer only on your own computer. For real use, see the
[Kubernetes guide](deploy/k8s/stack/README.md). How this compares with the wizard's installations, and
the memory each needs: [the levels](../implementation_layer/deploy/INSTALL.md#choose-the-level).

## What you need

| | |
|---|---|
| Memory | At least 4 GB for Docker. The stack uses about 2 GB, of which MLflow takes 0.9 GB and Keycloak 0.5 GB |
| Disk | About 10 GB free, for the images and the data |
| Docker | With Docker Compose 2.24 or later (`docker compose version`) and Buildx (`docker buildx version`). Docker Desktop has both |
| Git | To get the code |

Install Docker for your system:

| System | Install |
|---|---|
| Windows 10 or 11 | [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) with the WSL 2 backend, its default. Nothing else has to be installed in WSL |
| macOS | [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/), or [Colima](https://github.com/abiosoft/colima) with `docker`, `docker-compose` and `docker-buildx` from Homebrew; `brew info` of the last two tells how to make them plugins of `docker`. With Colima, give it memory (`colima start --memory 4`) and keep the code under your home folder |
| Linux | [Docker Engine](https://docs.docker.com/engine/install/) with its Compose and Buildx plugins |

Docker Desktop needs a paid subscription in larger organisations: check its terms.

## 1. Get the code

```bash
git clone https://github.com/NCF-public/gaik-toolkit-configuration-wizard-v2.git
cd gaik-toolkit-configuration-wizard-v2/gaik-aiops
```

On Windows, if Git says `Filename too long`, run `git config --global core.longpaths true` and clone
again.

Run every command below in the `gaik-aiops` folder.

## 2. Start the stack

The stack needs these ports free: 3000, 4317, 4318, 4322, 4323, 5000, 8180, 9090, 9093 and 55432.
See what uses a port, here 4318:

| System | Command |
|---|---|
| Windows | `netstat -ano \| findstr :4318` |
| macOS | `lsof -nP -iTCP:4318 -sTCP:LISTEN` |
| Linux | `ss -ltn \| grep :4318` |

No output means that the port is free. On a Mac, port 5000 shows the system's own `ControlCenter`,
which does no harm. If another program has a port, close it or [use other ports](#use-other-ports).

```bash
docker compose -f deploy/compose/docker-compose.yml -f deploy/compose/identity.yml up -d --build --wait
```

The first start downloads and builds the images and can take 10 minutes or more. The command returns when
every part is ready.

Without Keycloak, leave out `-f deploy/compose/identity.yml`. You then sign in to Grafana with its
own account, and the stack uses about 0.5 GB less memory.

## 3. Open the pages

| Page | Address | Sign in |
|---|---|---|
| Grafana, dashboards and alerts | http://localhost:3000 | **Organisation login**, with a test user below, or `admin` / `admin-local-only` |
| MLflow, the recorded runs | http://127.0.0.1:5000 | None |
| Keycloak, accounts and roles | http://localhost:8180 | `kcadmin` / `kcadmin-local-only` |
| Prometheus, metrics | http://localhost:9090 | None |

Use `127.0.0.1` for MLflow: on a Mac, `localhost:5000` can reach the system's AirPlay receiver
instead.

Test users for the organisation login. The password is the name followed by `-local-only`, for
example `viewer-local-only`:

| User | Sees in Grafana |
|---|---|
| `viewer`, `expert`, `approver` | The monitoring dashboards |
| `security-admin` | The same, and the audit log in the organisation *Security* |
| `norole` | Nothing: the sign-in is refused |

## 4. Check that it works

Send one made-up record. Nothing is sent to a model. This needs
[uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv run wp5-a1/examples/send_llm_call.py
```

The command prints `sent to http://127.0.0.1:4318 as example-producer`. In about 15 seconds the
record is in MLflow, in the experiment `example-producer`.

If you changed the port 4318, name the new one first in `OTEL_EXPORTER_OTLP_ENDPOINT`, or the record
goes to whatever listens on 4318: `export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:14318`, in
PowerShell `$env:OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:14318"`.

To send records from your own program, go on with the
[quickstart](wp5-a1/quickstart-producers.md#3-point-your-own-code-at-it).

## Stop, start again, remove

Stop the stack. The recorded data stays, and the command of step 2 starts it again:

```bash
docker compose -f deploy/compose/docker-compose.yml -f deploy/compose/identity.yml down
```

Remove the recorded data as well. This cannot be undone:

```bash
docker compose -f deploy/compose/docker-compose.yml -f deploy/compose/identity.yml down -v
```

Keycloak keeps nothing between starts: the test users come back as they were, and accounts you added
are gone.

## Use other ports

Put the ports to change in a file named `.env` in the folder `deploy/compose`, and run the start
command again:

```text
OTLP_GRPC_HOST_PORT=14317
OTLP_HTTP_HOST_PORT=14318
PROMETHEUS_HOST_PORT=19090
ALERTMANAGER_HOST_PORT=19093
STACK_POSTGRES_HOST_PORT=55433
```

The ports of Grafana, MLflow and Keycloak are fixed, because their sign-in and address checks name
them. So are 4322 and 4323.

## When something is wrong

| What you see | What to do |
|---|---|
| `port is already allocated` or `address already in use` | Another program uses the port: [use other ports](#use-other-ports). The wizard's local installation also uses 3000: [run both](../implementation_layer/deploy/LOCAL-INSTALL.md#together-with-the-monitoring-stack) |
| `Cannot connect to the Docker daemon` | Start Docker Desktop or Colima |
| `403` on the MLflow page on a Mac | Open http://127.0.0.1:5000, not `localhost` |
| `unknown tag !reset` or a similar error about `identity.yml` | Update Docker Compose to 2.24 or later |
| A part stops or restarts | Give Docker more memory, then read the part's log: `docker compose -f deploy/compose/docker-compose.yml logs mlflow` |
