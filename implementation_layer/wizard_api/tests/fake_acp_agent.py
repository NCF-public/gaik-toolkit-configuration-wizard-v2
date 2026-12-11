"""A stand-in for ``opencode acp`` in the tests: the ACP messages OpenCode 1.19 sends.

Each prompt names what happens with "scenario:<name>" in its text ("text" when
it names none). What the agent receives, and the start-up it saw, are written
as JSON lines to the file in FAKE_ACP_LOG.

Where its environment names the wizard's guard (WIZARD_AGENT_GUARD_URL and
WIZARD_AGENT_TOKEN), it asks the guard before a tool call runs, as the plugin
in wizard_api/opencode/ does, with the session's cost so far (FAKE_ACP_COST).
"""

import json
import os
import re
import sys
import urllib.request

LOG = os.environ.get("FAKE_ACP_LOG")
FAIL_FIRST = os.environ.get("FAKE_ACP_FAIL_FIRST") == "1"


def log(record: dict) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as out:
            out.write(json.dumps(record) + "\n")


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def update(session_id: str, body: dict) -> None:
    send(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": session_id, "update": body},
        }
    )


def chunk(session_id: str, text: str, message_id: str) -> None:
    update(
        session_id,
        {
            "sessionUpdate": "agent_message_chunk",
            "messageId": message_id,
            "content": {"type": "text", "text": text},
        },
    )


def guard(call_id: str, tool: str, args: dict) -> dict | None:
    """The guard's verdict on a call, as the plugin asks it; None without a guard."""
    url, token = os.environ.get("WIZARD_AGENT_GUARD_URL"), os.environ.get("WIZARD_AGENT_TOKEN")
    if not url or not token:
        return None
    body = {
        "tool": tool,
        "args": args,
        "callID": call_id,
        "cost": float(os.environ.get("FAKE_ACP_COST", "0")),
        "steps": int(os.environ.get("FAKE_ACP_STEPS", "1")),
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json", "authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(request, timeout=30) as res:
        verdict = json.loads(res.read())
    log({"guarded": {"callID": call_id, "tool": tool, "verdict": verdict}})
    return verdict


def tool_call(
    session_id: str, call_id: str, tool: str, args: dict, *, guarded: bool = True
) -> None:
    """One tool call as OpenCode reports it: pending, running, then its outcome."""
    update(
        session_id,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": tool,
            "kind": "other",
            "status": "pending",
            "rawInput": {},
        },
    )
    verdict = guard(call_id, tool, args) if guarded else None
    if verdict is not None and verdict.get("allow") is not True:
        update(
            session_id,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": call_id,
                "status": "failed",
                "rawOutput": {"error": verdict.get("reason")},
            },
        )
        return
    update(
        session_id,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "in_progress",
            "rawInput": args,
        },
    )
    update(
        session_id,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "completed",
            "rawOutput": {"output": "..."},
        },
    )


def end(request_id, reason: str = "end_turn") -> None:
    send(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "stopReason": reason,
                "usage": {
                    "inputTokens": 10,
                    "outputTokens": 5,
                    "cachedReadTokens": 2,
                    "totalTokens": 17,
                },
            },
        }
    )


def main() -> None:
    config = json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT") or "{}")
    log(
        {
            "startup": {
                "argv": sys.argv[1:],
                "cwd": os.getcwd(),
                "model": config.get("model"),
                "key_set": bool(os.environ.get("OPENCODE_WIZARD_KEY")),
                "home": os.environ.get("HOME"),
                "token_set": bool(os.environ.get("WIZARD_AGENT_TOKEN")),
                "emptied": sorted(name for name, value in os.environ.items() if value == ""),
                "base_url_set": "OPENAI_BASE_URL" in os.environ,
                "password_set": bool(os.environ.get("OPENCODE_SERVER_PASSWORD")),
            }
        }
    )
    session_id = "ses_fake"
    prompts = 0
    waiting = None  # (prompt id, what it waits for)
    for line in sys.stdin:
        message = json.loads(line)
        log({"received": message})
        method = message.get("method")
        if method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {"protocolVersion": 1, "agentCapabilities": {}},
                }
            )
        elif method == "session/new":
            # The plugin reports itself to the guard as OpenCode loads it.
            url, token = (
                os.environ.get("WIZARD_AGENT_GUARD_URL"),
                os.environ.get("WIZARD_AGENT_TOKEN"),
            )
            if url and token and os.environ.get("FAKE_ACP_NO_HELLO") != "1":
                hello = urllib.request.Request(
                    url,
                    data=b'{"hello": true}',
                    headers={
                        "content-type": "application/json",
                        "authorization": f"Bearer {token}",
                    },
                )
                with urllib.request.urlopen(hello, timeout=30) as res:
                    log({"hello": json.loads(res.read())})
            # OpenCode names the session's model among its options.
            model = os.environ.get("FAKE_ACP_MODEL") or config.get("model")
            options = [
                {"id": "model", "currentValue": model},
                {"id": "mode", "currentValue": "build"},
            ]
            send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {"sessionId": session_id, "configOptions": options},
                }
            )
        elif method == "session/cancel":
            if waiting and waiting[1] == "cancel":
                end(waiting[0], "cancelled")
                waiting = None
        elif method == "session/prompt":
            prompts += 1
            request_id = message["id"]
            text = message["params"]["prompt"][0]["text"]
            found = re.search(r"scenario:(\w+)", text)
            scenario = found.group(1) if found else "text"
            if FAIL_FIRST and prompts == 1:
                scenario = "error"
            if scenario == "text":
                chunk(session_id, "Hello ", "m1")
                chunk(session_id, "world.", "m1")
                update(
                    session_id,
                    {
                        "sessionUpdate": "usage_update",
                        "used": 100,
                        "size": 1000,
                        "cost": {"amount": 0.25, "currency": "USD"},
                    },
                )
                end(request_id)
            elif scenario == "tool":
                chunk(session_id, "Let me read.", "m1")
                tool_call(
                    session_id, "t1", "read", {"filePath": os.path.join(os.getcwd(), "SKILL.md")}
                )
                chunk(session_id, "Here it is.", "m2")
                end(request_id)
            elif scenario == "unguarded":
                # A call that ran without the guard: the plugin did not load.
                tool_call(session_id, "t4", "bash", {"command": "ls"}, guarded=False)
                chunk(session_id, "Done.", "m2")
                end(request_id)
            elif scenario == "many_tools":
                for n in range(6):
                    tool_call(
                        session_id,
                        f"r{n}",
                        "read",
                        {"filePath": os.path.join(os.getcwd(), "SKILL.md")},
                    )
                waiting = (request_id, "cancel")
            elif scenario == "spend":
                tool_call(
                    session_id, "t5", "read", {"filePath": os.path.join(os.getcwd(), "SKILL.md")}
                )
                waiting = (request_id, "cancel")
            elif scenario == "long":
                chunk(session_id, "A reply cut", "m1")
                end(request_id, "max_tokens")
            elif scenario == "filtered":
                chunk(session_id, "A reply the", "m1")
                end(request_id, "refusal")
            elif scenario == "budget":
                chunk(session_id, "Spent a lot.", "m1")
                update(
                    session_id,
                    {
                        "sessionUpdate": "usage_update",
                        "used": 100,
                        "size": 1000,
                        "cost": {"amount": 9.0, "currency": "USD"},
                    },
                )
                end(request_id)
            elif scenario == "max_turns":
                chunk(session_id, "Still going.", "m1")
                end(request_id, "max_turn_requests")
            elif scenario == "error":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {
                            "code": -32603,
                            "message": "AI_APICallError: 401 Incorrect API key provided: "
                            + os.environ.get("OPENCODE_WIZARD_KEY", ""),
                        },
                    }
                )
            elif scenario == "cancel":
                chunk(session_id, "Working", "m1")
                update(
                    session_id,
                    {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "t2",
                        "title": "bash",
                        "kind": "execute",
                        "status": "pending",
                        "rawInput": {},
                    },
                )
                update(
                    session_id,
                    {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "t2",
                        "status": "in_progress",
                        "rawInput": {"command": "python scripts/x.py"},
                    },
                )
                waiting = (request_id, "cancel")
            elif scenario == "permission":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": 900,
                        "method": "session/request_permission",
                        "params": {
                            "sessionId": session_id,
                            "toolCall": {"toolCallId": "t3", "title": "bash"},
                            "options": [
                                {"optionId": "once", "kind": "allow_once", "name": "Allow"},
                                {"optionId": "reject", "kind": "reject_once", "name": "Reject"},
                            ],
                        },
                    }
                )
                waiting = (request_id, 900)
            elif scenario == "fs_write":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": 901,
                        "method": "fs/write_text_file",
                        "params": {"sessionId": session_id, "path": "/w/x.txt", "content": "x"},
                    }
                )
                waiting = (request_id, 901)
            elif scenario == "die":
                sys.exit(3)
        elif "id" in message and waiting and message["id"] == waiting[1]:
            chunk(session_id, "Answered.", "m1")
            end(waiting[0])
            waiting = None


if __name__ == "__main__":
    main()
