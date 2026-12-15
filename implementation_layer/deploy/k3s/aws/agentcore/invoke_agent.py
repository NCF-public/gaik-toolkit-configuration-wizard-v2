"""Lambda between the Step Functions agent chain and the AgentCore runtime.

Step Functions cannot read AgentCore's streamed reply through its SDK integration, so this
function calls the runtime and hands the parsed JSON back. The chain's work for one ticket
lives under s3://<CHAIN_BUCKET>/chain/<execution>/:

- spec role: the event carries the ticket; the spec is written to spec.md there, where the
  implementation build reads it.
- review role: the spec (spec.md), the diff (diff.patch) and the gate results (gates.json)
  are read from there, the ones the implementation build wrote; the review is written to
  review-<attempt>.json, where the next attempt reads its findings.

    {"execution": "<execution name>", "role": "spec", "ticket": "..."}
    {"execution": "<execution name>", "role": "review", "attempt": 1}

The execution name is also the runtime session id, so one ticket's calls share a session.
"""

from __future__ import annotations

import json
import os

import boto3

RUNTIME_ARN = os.environ["AGENT_RUNTIME_ARN"]
BUCKET = os.environ["CHAIN_BUCKET"]
_agentcore = boto3.client("bedrock-agentcore")
_s3 = boto3.client("s3")


def _key(execution: str, name: str) -> str:
    return f"chain/{execution}/{name}"


def _read(execution: str, name: str, default: str = "") -> str:
    try:
        return _s3.get_object(Bucket=BUCKET, Key=_key(execution, name))["Body"].read().decode()
    except _s3.exceptions.NoSuchKey:
        return default


def _write(execution: str, name: str, text: str) -> None:
    _s3.put_object(Bucket=BUCKET, Key=_key(execution, name), Body=text.encode())


def _call(execution: str, payload: dict) -> dict:
    # A runtime session id has to be at least 33 characters.
    session = f"chain-{execution}".ljust(33, "0")[:100]
    response = _agentcore.invoke_agent_runtime(
        agentRuntimeArn=RUNTIME_ARN,
        runtimeSessionId=session,
        contentType="application/json",
        accept="application/json",
        payload=json.dumps(payload).encode(),
    )
    result = json.loads(response["response"].read())
    if "error" in result:
        raise RuntimeError(result["error"])
    return result


def handler(event, _context):
    execution = str(event["execution"])
    role = event.get("role")
    if role == "spec":
        result = _call(execution, {"role": "spec", "ticket": event.get("ticket", "")})
        _write(execution, "spec.md", result.pop("spec", ""))
        return result
    if role == "review":
        gates = json.loads(_read(execution, "gates.json", "{}") or "{}")
        result = _call(
            execution,
            {
                "role": "review",
                "spec": _read(execution, "spec.md"),
                "diff": _read(execution, "diff.patch"),
                "gates": gates,
            },
        )
        result["gates_passed"] = bool(gates.get("passed"))
        result["diff_empty"] = not _read(execution, "diff.patch").strip()
        if result["diff_empty"]:
            result["pass"] = False
        _write(
            execution,
            f"review-{event.get('attempt', 1)}.json",
            json.dumps(result, ensure_ascii=False),
        )
        return result
    raise ValueError(f"unknown role {role!r}")
