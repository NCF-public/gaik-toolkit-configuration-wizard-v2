"""The routes an OpenCode agent calls back on: its tool guard and the wizard's tools.

An agent on OpenCode (``services/opencode_agent.py``) runs in the agent
container. Before every tool call the plugin baked into the image sends the
tool's name and arguments to ``POST /agent/guard``; the wizard's own tools are
custom OpenCode tools that send theirs to ``POST /agent/tools/{name}``.

The caller is the agent, not the web app, so these routes do not take the
service token (``security.EXEMPT_PREFIXES``). Each request carries the agent's
own token instead, issued when the agent started and revoked when it ended; the
token alone names the session, so no session id is in a path or a span.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from wizard_api.services import agent_service, opencode_agent

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["agent"])

#: A tool call's arguments carry a whole file at most (write, apply_patch).
_MAX_BODY = 8 * 1024 * 1024


async def _caller(request: Request) -> tuple[opencode_agent.AgentGrant | None, dict]:
    """The live agent the request's token belongs to, and the request's JSON object."""
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    grant = opencode_agent.grant_for_token(token)
    if grant is None:
        return None, {}
    body = await request.body()
    if len(body) > _MAX_BODY:
        return grant, {"_too_large": True}
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        data = {}
    return grant, data if isinstance(data, dict) else {}


def _unknown() -> JSONResponse:
    logger.warning("an agent callback came without a live agent's token")
    return JSONResponse({"detail": "Unknown agent."}, status_code=401)


#: The most tool calls one prompt keeps a record of; past it the prompt is stopped
#: long before (``opencode_agent._TOOL_CALLS_PER_STEP``).
_MAX_ALLOWED_IDS = 10_000


@router.post("/guard")
async def guard(request: Request) -> JSONResponse:
    """Whether the agent may make a tool call: ``{"allow": bool, "reason": str}``.

    The plugin also sends OpenCode's id of the call, which an allowed call is
    recorded under (a call that ran without it was never checked), and what the
    session has cost and the model calls the prompt has made, against the
    prompt's limits. Once loaded it sends ``{"hello": true}``: the agent gets no
    prompt before that.
    """
    grant, data = await _caller(request)
    if grant is None:
        return _unknown()
    if data.get("hello") is True:
        # The plugin has loaded in the agent: its client waits for this.
        grant.ready = True
        return JSONResponse({"ready": True})
    if data.get("_too_large"):
        return JSONResponse({"allow": False, "reason": "The tool call is too large to run."})
    if grant.limit is not None:
        spent = await grant.limit(data.get("cost"), data.get("steps"), data.get("calls"))
        if spent:
            return JSONResponse({"allow": False, "reason": spent})
    tool = data.get("tool")
    args = data.get("args")
    if not isinstance(tool, str) or not tool:
        return JSONResponse({"allow": False, "reason": "The tool call names no tool."})
    calls = opencode_agent.guard_calls(tool, args if isinstance(args, dict) else {}, grant.cwd)
    if isinstance(calls, str):
        return JSONResponse({"allow": False, "reason": calls})
    for name, tool_input in calls:
        answer: dict[str, Any] = await grant.guard.hook(
            {"tool_name": name, "tool_input": tool_input}, None, None
        )
        reason = (answer.get("hookSpecificOutput") or {}).get("permissionDecisionReason")
        if answer:
            return JSONResponse(
                {"allow": False, "reason": reason or "The wizard refused this tool call."}
            )
    call_id = data.get("callID")
    if isinstance(call_id, str) and call_id and len(grant.allowed) < _MAX_ALLOWED_IDS:
        grant.allowed.add(call_id[:200])
    return JSONResponse({"allow": True})


@router.post("/tools/{name}")
async def wizard_tool(name: str, request: Request) -> JSONResponse:
    """Run one of the wizard's own tools for the agent's session: ``{"text", "error"}``."""
    grant, data = await _caller(request)
    if grant is None:
        return _unknown()
    session_id = grant.session_id
    if name == "reopen_gate":
        text, refused = await agent_service.reopen_gate_for_agent(session_id, data), False
    elif name == "offer_language":
        text, refused = await agent_service.offer_language_for_agent(session_id, data), False
    elif name == "review_bpmn":
        text, refused = await agent_service.review_bpmn_for_agent(session_id, data)
    elif name == "read_history":
        text, refused = await agent_service.read_history_for_agent(session_id)
    else:
        return JSONResponse({"text": f"There is no wizard tool {name}.", "error": True})
    return JSONResponse({"text": text, "error": bool(refused)})
