# AIOps monitoring

The monitoring stack shows whether the wizard works, what it costs and how sessions succeed. It is optional: without it nothing is sent, and the wizard works the same.

## How the data moves

```mermaid
flowchart TB
  wizard["Wizard API"] --> collector["OpenTelemetry Collector"]
  collector --> prometheus["Prometheus: metrics"]
  collector --> store[("Log and audit store")]
  collector --> mlflow["MLflow: traces"]
  prometheus --> grafana["Grafana: dashboards"]
  store --> grafana
  prometheus --> alerts["Alertmanager: alerts"]
```

The wizard sends its data to the collector only. In traces and logs, the collector replaces user and session identifiers with keyed hashes and partly masks network addresses before the data is stored. Metrics do not go through this step: the number of created sessions is counted by user, under the identifier the wizard uses instead of the e-mail address. The same identifier is shown in the alert about many sessions in a short time.

## What can be followed

| Subject | Examples | Where |
|---|---|---|
| Health | request rate, errors, latency, stuck replies | Grafana |
| Capacity | agents and sandbox runs against their limits, storage, database size | Grafana |
| Cost | total spend and users near their cap | Grafana |
| Cost in detail | cost of replies, sessions and models | MLflow |
| Quality | finished sessions, passed PoC runs, rejected gates | MLflow |
| PoC quality | share of the PoC's answers a reviewer approved unchanged, and of their fields | MLflow |
| Security | refused requests, gates, deletions, changes to settings | Audit records |

Sessions can be compared by wizard version, model and reasoning level.

## The user's choice

The wizard asks in each session whether its data may be stored for monitoring.

| Data | Allowed | Not allowed |
|---|---|---|
| Traces of the session | Stored | Not stored |
| Text of messages and replies | Only if the installation has turned it on and the question said so | Not stored |
| The AI model's reasoning, in full or as a summary, which can repeat things from messages and files | Only if the installation has turned on both message text and the reasoning, and the question said so | Not stored |
| Content of files: test files, the PoC's answers, and a reviewer's decision (the approved record, the changed fields, the reviewer's role and comment) | Only if the installation has turned on both message text and file content, and the question said so | Not stored |
| Type and size of those files, and a checksum of the test files | Stored | Not stored |
| A reviewer's decision as numbers: how many fields were changed | Stored | Not stored |
| Metrics without a session identifier | Stored | Stored |
| Audit records, without messages or file contents | Stored | Stored |
| The API's warnings and errors, with identifiers and e-mail addresses removed | Stored | Stored |

Audit records also hold the new values of changed settings and the reason an admin gives for overriding a gate, as the admin wrote it.

The admin cannot turn the storing of text on in the settings. It is decided when the wizard is installed.

## Alerts

There are ready-made alert rules for an API that does not answer, failed replies and runs, limits that are close, storage that fills up, the malware scanner and the content check: a refused file, a review that waits for an admin, and a check that is off. An alert never shows a file's name or content. Alerts show in Grafana. To get them by e-mail or chat, the installation adds a receiver in Alertmanager.

## The organisation's own tasks

- Decide who may see the dashboards, the traces and the audit records.
- Set the retention periods of logs and audit records.
- Adjust the alert limits to your own use, and name who reacts to them.
- When a user asks for their data to be removed, remove the session's traces before the session itself: the traces are found by the session's identifier. Audit records are kept until their retention period ends.
