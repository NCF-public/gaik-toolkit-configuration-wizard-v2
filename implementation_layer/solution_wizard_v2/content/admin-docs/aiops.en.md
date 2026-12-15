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

The wizard sends its data to the collector only. The collector replaces user and session identifiers with keyed hashes and masks network addresses before the data is stored.

## What can be followed

| Subject | Examples | Where |
|---|---|---|
| Health | request rate, errors, latency, stuck replies | Grafana |
| Capacity | agents and sandbox runs against their limits, storage, database size | Grafana |
| Cost | cost of replies, sessions and models | Grafana and MLflow |
| Quality | finished sessions, passed PoC runs, rejected gates | MLflow |
| Security | refused requests, gates, deletions, changes to settings | Audit records |

Sessions can be compared by wizard version, model and reasoning level.

## The user's choice

The wizard asks in each session whether its data may be stored for monitoring.

| Data | Allowed | Not allowed |
|---|---|---|
| Traces of the session | Stored | Not stored |
| Text of messages and replies | Only if the installation has turned it on and the question said so | Not stored |
| General metrics without a session identifier | Stored | Stored |
| Audit records, without any content | Stored | Stored |

The admin cannot turn the storing of text on in the settings. It is decided when the wizard is installed.

## Alerts

There are ready-made alert rules for an API that does not answer, failed replies and runs, limits that are close, storage that fills up and the malware scanner. Alerts show in Grafana. To get them by e-mail or chat, the installation adds a receiver in Alertmanager.

## The organisation's own tasks

- Decide who may see the dashboards, the traces and the audit records.
- Set the retention periods of logs and audit records.
- Adjust the alert limits to your own use, and name who reacts to them.
- When a user asks for their data to be removed, remove the session's traces as well.
