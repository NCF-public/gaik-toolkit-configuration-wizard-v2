#!/usr/bin/env python3
"""Delete MLflow traces older than the retention period, in the experiments named.

Run nightly by the CronJob in trace-retention.yaml. The wizard API's traces can hold the text of
chat messages and replies, and MLflow knows a session only by its pseudonym: once the wizard has
removed a session (by its user, or 90 days after it last changed), its traces can no longer be found
by its id. So a trace is deleted TRACE_RETENTION_DAYS after it started, 90 by default. The age is the
trace's own, not the session's: a session still in use after that, or kept by an operator, loses its
older traces while the session stays.

    MLFLOW_URL=http://127.0.0.1:5000 TRACE_RETENTION_DAYS=90 python3 trace_retention.py [--dry-run]

TRACE_RETENTION_EXPERIMENTS names the experiments, comma-separated (default: wizard-v2-api); an
experiment that does not exist is skipped. It prints counts only. Python's standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

#: Traces MLflow deletes in one request.
BATCH = 1000
DAY_MS = 24 * 60 * 60 * 1000


def _request(mlflow: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"{mlflow}{path}", data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def experiment_id(mlflow: str, name: str) -> str | None:
    """The id of the experiment with that name, or None when there is none."""
    query = urllib.parse.urlencode({"experiment_name": name})
    try:
        found = _request(mlflow, f"/api/2.0/mlflow/experiments/get-by-name?{query}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return found["experiment"]["experiment_id"]


def older_than(mlflow: str, experiment: str, cutoff_ms: int) -> int:
    """How many of the experiment's traces started before the cutoff."""
    location = {"type": "MLFLOW_EXPERIMENT", "mlflow_experiment": {"experiment_id": experiment}}
    count, token = 0, None
    while True:
        body = {
            "locations": [location],
            "filter": f"trace.timestamp_ms < {cutoff_ms}",
            "max_results": 500,
            **({"page_token": token} if token else {}),
        }
        page = _request(mlflow, "/api/3.0/mlflow/traces/search", body)
        count += len(page.get("traces", []))
        token = page.get("next_page_token")
        if not token:
            return count


def delete_older(mlflow: str, experiment: str, cutoff_ms: int) -> int:
    """Delete the experiment's traces that started before the cutoff; how many MLflow deleted."""
    deleted = 0
    while True:
        body = {"experiment_id": experiment, "max_timestamp_millis": cutoff_ms, "max_traces": BATCH}
        now = _request(mlflow, "/api/3.0/mlflow/traces/delete-traces", body).get(
            "traces_deleted", 0
        )
        deleted += now
        if now < BATCH:
            return deleted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--dry-run", action="store_true", help="count what would be deleted, delete nothing"
    )
    args = parser.parse_args(argv)
    mlflow = os.environ.get("MLFLOW_URL", "http://127.0.0.1:5000").rstrip("/")
    try:
        days = int(os.environ.get("TRACE_RETENTION_DAYS", "90"))
    except ValueError:
        days = 0
    if days < 1:
        print("TRACE_RETENTION_DAYS must be a whole number of days, 1 or more.", file=sys.stderr)
        return 2
    names = [
        n.strip() for n in os.environ.get("TRACE_RETENTION_EXPERIMENTS", "wizard-v2-api").split(",")
    ]
    cutoff_ms = int(time.time() * 1000) - days * DAY_MS
    for name in filter(None, names):
        experiment = experiment_id(mlflow, name)
        if experiment is None:
            print(f"{name}: no such experiment, skipped")
            continue
        if args.dry_run:
            count = older_than(mlflow, experiment, cutoff_ms)
            print(f"{name}: {count} trace(s) older than {days} days")
        else:
            count = delete_older(mlflow, experiment, cutoff_ms)
            print(f"{name}: deleted {count} trace(s) older than {days} days")
    return 0


if __name__ == "__main__":
    sys.exit(main())
