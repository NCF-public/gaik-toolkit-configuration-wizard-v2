"""The agent chain's spec and review agents, run on Amazon Bedrock AgentCore Runtime.

One runtime serves both roles; the payload names the role:

    {"role": "spec", "ticket": "..."}
    {"role": "review", "spec": "...", "diff": "...", "gates": {...}}

Each call is one Bedrock Converse request with the role's instructions as a cached system
prompt, so the instructions are paid for in full once and read from the cache after that.
The reply carries the token counts of the call (input, output, cache read, cache write), so
the chain can report what each step cost.

A review answers in JSON only: {"pass": bool, "findings": [{"severity", "file", "summary"}]}.
A reply that is not that JSON counts as a failed review, never as a pass.
"""

from __future__ import annotations

import json
import os

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp

MODEL = os.environ.get("AGENT_MODEL", "eu.anthropic.claude-sonnet-4-6")
REGION = os.environ.get("AWS_REGION", "eu-north-1")
MAX_TOKENS = int(os.environ.get("AGENT_MAX_TOKENS", "4000"))

INSTRUCTIONS = {
    "spec": (
        "You turn a ticket into a specification a coding agent can implement without asking. "
        "Write Markdown with these sections: Goal (one sentence), Scope (files or modules to "
        "touch, and what is out of scope), Behaviour (numbered, testable statements), "
        "Acceptance tests (each one a concrete check a test can make), Risks. Do not invent "
        "requirements the ticket does not imply; list open questions under Risks instead."
    ),
    "review": (
        "You review a change against its specification and the results of its machine gates "
        "(tests, scans). Answer with JSON only, no prose around it: "
        '{"pass": true|false, "findings": [{"severity": "important"|"follow-up"|"nit", '
        '"file": "path or empty", "summary": "one sentence"}]}. '
        "pass is false when any gate failed, when a behaviour or acceptance test of the "
        "specification is not met by the diff, or when the diff adds a security problem. "
        "An important finding always means pass is false."
    ),
}

app = BedrockAgentCoreApp()
_bedrock = boto3.client("bedrock-runtime", region_name=REGION)


def _user_text(role: str, payload: dict) -> str:
    if role == "spec":
        return f"Ticket:\n{payload.get('ticket', '')}"
    return (
        f"Specification:\n{payload.get('spec', '')}\n\n"
        f"Gate results:\n{json.dumps(payload.get('gates', {}), ensure_ascii=False)}\n\n"
        f"Diff:\n{payload.get('diff', '')}"
    )


def _review_verdict(text: str) -> dict:
    """The review's JSON, or a failed verdict when the reply is not that JSON."""
    start, end = text.find("{"), text.rfind("}")
    try:
        verdict = json.loads(text[start : end + 1])
        if isinstance(verdict.get("pass"), bool) and isinstance(verdict.get("findings"), list):
            if any(f.get("severity") == "important" for f in verdict["findings"]):
                verdict["pass"] = False
            return verdict
    except (ValueError, AttributeError):
        pass
    return {
        "pass": False,
        "findings": [
            {
                "severity": "important",
                "file": "",
                "summary": "The review reply was not the expected JSON.",
            }
        ],
    }


@app.entrypoint
def invoke(payload: dict) -> dict:
    role = payload.get("role")
    if role not in INSTRUCTIONS:
        return {"error": f"unknown role {role!r}; expected one of {sorted(INSTRUCTIONS)}"}
    response = _bedrock.converse(
        modelId=MODEL,
        system=[{"text": INSTRUCTIONS[role]}, {"cachePoint": {"type": "default"}}],
        messages=[{"role": "user", "content": [{"text": _user_text(role, payload)}]}],
        inferenceConfig={"maxTokens": MAX_TOKENS},
    )
    text = "".join(b.get("text", "") for b in response["output"]["message"]["content"])
    usage = response.get("usage", {})
    result = {
        "role": role,
        "model": MODEL,
        "usage": {
            "input": usage.get("inputTokens", 0),
            "output": usage.get("outputTokens", 0),
            "cache_read": usage.get("cacheReadInputTokens", 0),
            "cache_write": usage.get("cacheWriteInputTokens", 0),
        },
        "stop_reason": response.get("stopReason"),
    }
    if role == "spec":
        result["spec"] = text
    else:
        result.update(_review_verdict(text))
    return result


if __name__ == "__main__":
    app.run()
