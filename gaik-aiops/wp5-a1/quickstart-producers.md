# Quickstart: send traces to the stack

For anyone writing instrumentation (hooks in toolkit components, an application's own spans). The
producer side of the contract is OpenTelemetry over OTLP/HTTP to the collector, nothing else: no storage
product in the producer, no direct calls to MLflow, Postgres or Prometheus.

## 1. Start the stack

Installing Docker on each system, the memory it needs and sign-in with Keycloak:
[LOCAL-INSTALL.md](../LOCAL-INSTALL.md). The stack alone, without Keycloak:

```bash
docker compose -f deploy/compose/docker-compose.yml up -d --build --wait
```

| Service | Address | What for |
|---|---|---|
| Collector (OTLP/HTTP) | `http://127.0.0.1:4318` | Where producers send |
| Collector, the wizard API's own way in | `http://127.0.0.1:4321` | Where the wizard API sends, with its token (below) |
| Collector, the wizard installs' way in | `http://127.0.0.1:4323` | The same with a key for each install: the collector sets the install's name |
| Collector, the toolkit's own way in | `http://127.0.0.1:4322` | Where a run of the gaik library sends, with the toolkit's token (below) |
| MLflow | `http://127.0.0.1:5000` | Traces, later evaluations and feedback |
| Grafana | `http://127.0.0.1:3000` (`admin` / `admin-local-only`) | Service health, alerts |
| Prometheus | `http://127.0.0.1:9090` | Metrics derived from spans and logs |

## 2. Send an example

```bash
uv run wp5-a1/examples/send_llm_call.py
```

It sends a component run (parent span) with one model call (child span). Open MLflow, experiment
*example-producer*, and the trace is there with its tokens and cost, the identity replaced by `enduser.pseudo.id`
and the prompt gone.

## 3. Point your own code at it

Standard OpenTelemetry environment variables, no GAIK-specific switch needed:

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
export OTEL_SERVICE_NAME=my-component
```

Each application gets its own MLflow experiment, named after `OTEL_SERVICE_NAME`, when the name is
listed in `MLFLOW_EXPERIMENTS` (see `deploy/compose/docker-compose.yml`); anything else lands in
*Default*. To add one:

```bash
MLFLOW_EXPERIMENTS=wizard-v2-api,wizard-v2-web,gaik-poc,gaik-toolkit,example-producer,my-component docker compose -f deploy/compose/docker-compose.yml up -d --wait
```

An application that runs in more than one environment names it, and all of them share the
experiment. MLflow keeps it as a tag of each trace (search ``tags.`deployment.environment.name` =
'staging'``), and the Grafana dashboards and alerts split by it:

```bash
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=staging
```

## What the collector does to every span

Before any destination sees it, by whichever way in it came (`deploy/compose/otel-collector.yaml`,
`transform/privacy` and, for the last two names, `transform/text-drop`):

- `enduser.id` becomes `enduser.pseudo.id` (keyed hash); the raw value is deleted
- `client.address` is masked to /24 (IPv4) or /48 (IPv6)
- `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.prompt*`, `gen_ai.completion*`,
  `mlflow.spanInputs` and `mlflow.spanOutputs` are dropped

So producers send the identity as it is and keep content off by default; the collector is the second
line of defence, not the only one.

One producer is excepted from one rule: `mlflow.spanInputs` and `mlflow.spanOutputs` pass from
`wizard-v2-api`, on its chat turn span, its chat request span and its `wizard.thinking` spans only. The
wizard API sends them, the text of a chat message and its reply and the model's reasoning or
a summary of it, only for a session whose user allowed storing that text. Its `gen_ai.*` content attributes are dropped like
everyone's.

The collector does not take a producer's word for being the wizard API: `service.name` is whatever
the sender writes. The wizard API has a way in of its own, port 4321, which asks for a token no
other producer is given. What comes in there goes through a pipeline of its own, the only one that
keeps the two attributes; what comes in anywhere else has them dropped from every span, whatever the
data says about itself (`transform/text-wizard-api` and `transform/text-drop`). So the same spans
sent to port 4318 under the name `wizard-v2-api` lose their text. A wizard API run against the
compose stack sends to its own way in with the stack's local-only token:

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4321
export OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20wizard-api-local-only
```

Another producer that is to store content needs the same decision by its users, and a way in, a
token and an entry pipeline of its own, like the wizard API's.

## Runs of the GAIK toolkit

The gaik library (0.14.0 or later, with the extra `gaik[otel]`) sends a span for every model call
its components make, and one trace for each run of a software module (`RAGWorkflow`, `ReportWriter`,
`AudioToStructuredData`, `DocumentsToStructuredData`, `MultiSourceReportGenerator`). It sends them
wherever the standard variables point, and stays off while they are unset. For the compose stack,
with its local-only token:

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4322
export OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20toolkit-local-only
```

That is the toolkit's own way in, port 4322. It asks for the toolkit's token, which is handed to
the people who run the toolkit and to the relay beside the wizard's test runs (a run's own code
never holds it), and it takes traces only. A test run
of a wizard session whose user allowed storing its data sends here as `wizard-poc-run`, with the
run id and the session's blueprint version (`WIZARD_POC_OTLP_ENDPOINT`, in
`implementation_layer/deploy/openshift/README.md`). Of what comes in
there (`filter/toolkit`, `transform/toolkit`, `transform/session`):

- only gaik's own spans are taken: a module's run and a model call, which say which of the two
  they are (`gaik.event.class`). The other spans of the application that used the toolkit (its HTTP
  requests, its database calls) are left out, here and in the span metrics, and so is a span that
  links to another; an application that wants its own spans stored sends them by the shared way in,
  under its own name;
- a run is stored under the service name `gaik-toolkit`, in the MLflow experiment of that name,
  whatever `OTEL_SERVICE_NAME` says. The name the sender gave is kept as
  `gaik.producer.service_name`. So the wizard's traffic and the toolkit's are apart in MLflow and
  in Grafana, and a holder of the toolkit's token cannot store a run as the wizard's. The shared way
  in drops what is sent there under this name;
- of what the sender says about itself four facts are kept: `service.version`,
  `deployment.environment.name`, `gaik.run.id` and `gaik.config.blueprint_version`. The rest goes,
  under whatever name: the machine, its user, the process, the command line, the SDK;
- a span keeps the names gaik 0.14 sends, each one listed in the collector's configuration, and no
  other: a name that only begins with `gaik.` is not kept, and neither is one of MLflow's own
  (`mlflow.traceTag.*`). The names are gaik's for the module, the component, the versions, the
  lengths and the cost, the `gen_ai.*` names for the operation, the provider, the model, the
  request's settings and the token usage, and `error.type`. **A name a later gaik adds is dropped
  until it is listed there**;
- a kept value is kept only in the shape gaik gives it: a number where gaik sends a number, and
  elsewhere one word of at most 100 letters, digits and `. _ : / + -`. A sentence, a list or a
  value with a space or an `@` in it is removed with its name, and so is a sender's name of that
  kind. A span's name is written by the collector from those values, its status keeps the code
  without the note, and its events are dropped; gaik sends neither a note nor an event. So text
  does not come in by this way in. What a word of that shape can still hold is a short code, which
  a sender who meant to could use as an identifier: do not put one in a module's, a component's or
  a model's name;
- a module's run is the top of its stored trace, also when the application made it inside a span of
  its own, and a component used by itself is the top of its own;
- the trace id is replaced by a hash of it. A toolkit run can therefore never be added to another
  producer's trace, and it is **not found by the application's trace id**: find it by its module,
  its sender and its time (the table below). The spans of one run still share one id. Two module
  runs that an application makes inside one trace of its own are stored as one trace with two tops.

What is left then goes through the same steps as every span (below).

A module's run is one trace, named `<module>.<operation>`, with the module as the tag
`gaik.module.name`; each model call under it names its component (`gaik.component.name`), the
provider, the model, the tokens and an estimated cost. A component used by itself, outside a
module, is a trace of its own with the tag `gaik.component.name`:

| To find | Filter in the experiment `gaik-toolkit` |
|---|---|
| One module's runs | ``tags.`gaik.module.name` = 'RAGWorkflow'`` |
| One component's own calls | ``tags.`gaik.component.name` = 'DataExtractor'`` |
| The runs of one application | ``tags.`gaik.producer.service_name` = 'my-app'`` |

Grafana counts the same runs by module on the *Toolkit modules* dashboard.

## Names

- OTel GenAI semantic conventions where they exist: `gen_ai.operation.name`, `gen_ai.system`,
  `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`
- `gaik.*` for the rest: `gaik.event.class` (`llm_call`, `evaluation`, `feedback`), `gaik.component`,
  `gaik.run.id`, `gaik.config.blueprint_version`, `gaik.cost.eur`

On a trace's root span (the one with no parent), `gaik.config.blueprint_version` also becomes an MLflow
trace tag of the same name (`transform/session` in the collector), so the trace search compares
versions: ``tags.`gaik.config.blueprint_version` = '2'``. A trace whose root span does not name it has no
tag, even when spans under the root do. The number is the producer's version row (for the wizard, the
session's active version), not an identity of the content: two numbers can hold the same configuration,
and one number can cover changes that made no new version.

The wizard's sessions get four more tags the same way, so MLflow compares them by wizard version,
model, reasoning level and environment:

| Tag | From | Example filter |
|---|---|---|
| `service.version` | resource attribute (the wizard's `APP_VERSION`) | ``tags.`service.version` = 'wizard-v2-0.5.2'`` |
| `deployment.environment.name` | resource attribute | ``tags.`deployment.environment.name` = 's4'`` |
| `gaik.agent.model` | root span attribute | ``tags.`gaik.agent.model` = 'claude-sonnet-5-5'`` |
| `gaik.agent.reasoning` | root span attribute (`default` when the agent was given no level) | ``tags.`gaik.agent.reasoning` = 'high'`` |

The version is what the deploy script's `git describe` gives: the release tag on a release build
(`wizard-v2-0.5.2`, or `wizard-v2-0.5.2-3-g<sha>` for commits after it) and the short commit SHA on a
build from `develop`.

MLflow makes every resource attribute a trace tag by itself; the two `gaik.agent.*` attributes have a
rule in `transform/session`, like the blueprint version.

MLflow lists the requests of a session by their text, the root span's `mlflow.spanInputs` and
`mlflow.spanOutputs`, and only a chat turn of the wizard has text: every other request would be a
blank row. A root span that comes in by the wizard API's own way in, under its own service name, can
name what its request did in `gaik.request.name`, a short fixed name such as
`Test file uploaded`, and `transform/session` shows it as the trace's request, with `Done`, `Refused`
(a 4xx answer) or `Failed` (5xx) as its response, both as a message of the system, since nobody wrote
them. Only a name is shown: letters, spaces and commas, at
most 60 characters. Anything else in `gaik.request.name` stays an ordinary attribute, and a span that has
text keeps its text. The name is chosen in code from what the request is (the wizard API: its method
and route), never from what someone wrote, uploaded or named. From any other way in, or under another
service name, `gaik.request.name` is removed where the trace comes in, like a chat message's text.

The `gaik.*` names are a **draft** until the event schema v1 is agreed; the example and this list change
with it.

## Check your change

```bash
cd shared/collection/sink && uv run --python 3.12 --extra dev pytest -q
```

The stack tests run against the compose stack and are skipped when it is not running. CI runs the same
tests against a fresh stack on every pull request.
