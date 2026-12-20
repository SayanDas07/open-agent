"""A fake ACP agent server for tests (JSON-RPC 2.0 over stdio).

Behaviour comes from a spec file (path in argv[1]); every message received is
appended to ``record.json`` next to it.

Spec keys: ``load`` (supports session/load), ``options`` (configOptions),
``legacy`` (older models/modes fields instead), ``info`` (agentInfo), ``auth``
(authMethods), ``script`` (actions during session/prompt), ``stop``
(stopReason), ``exit`` (exit before answering the prompt).
"""

from __future__ import annotations

import itertools
import json
import os
import sys
from typing import Any

SPEC_PATH = sys.argv[1]
SPEC: dict[str, Any] = json.load(open(SPEC_PATH))  # noqa: SIM115
RECORD = os.path.join(os.path.dirname(SPEC_PATH), "record.json")
_ids = itertools.count(1001)


def send(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()


def receive() -> dict[str, Any] | None:
    line = sys.stdin.readline()
    if not line:
        return None
    message: dict[str, Any] = json.loads(line)
    with open(RECORD, "a") as handle:
        handle.write(json.dumps(message) + "\n")
    return message


def update(session_id: str, body: dict[str, Any]) -> None:
    send({"method": "session/update", "params": {"sessionId": session_id, "update": body}})


def wait_for(predicate: Any) -> dict[str, Any] | None:
    while True:
        message = receive()
        if message is None or predicate(message):
            return message


def run_prompt(request_id: Any, session_id: str) -> None:
    if SPEC.get("exit"):
        sys.stderr.write("crashed\n")
        sys.exit(3)
    for action in SPEC.get("script", []):
        if "update" in action:
            update(session_id, action["update"])
        elif "ask" in action:
            asked = next(_ids)
            send(
                {
                    "id": asked,
                    "method": "session/request_permission",
                    "params": {
                        "sessionId": session_id,
                        "toolCall": action["ask"],
                        "options": [
                            {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                            {"optionId": "no", "name": "Reject", "kind": "reject_once"},
                        ],
                    },
                }
            )
            wait_for(lambda m, asked=asked: m.get("id") == asked)
        elif action.get("hang"):
            wait_for(lambda m: m.get("method") == "session/cancel")
            send({"id": request_id, "result": {"stopReason": "cancelled"}})
            return
    send(
        {
            "id": request_id,
            "result": {
                "stopReason": SPEC.get("stop", "end_turn"),
                "usage": {"inputTokens": 7, "outputTokens": 3},
            },
        }
    )


def main() -> None:
    session_id = "ses_fake1"
    while (message := receive()) is not None:
        method, request_id = message.get("method"), message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            caps = {"loadSession": bool(SPEC.get("load"))}
            result = {"protocolVersion": SPEC.get("protocol", 1), "agentCapabilities": caps}
            if "info" in SPEC:
                result["agentInfo"] = SPEC["info"]
            if "auth" in SPEC:
                result["authMethods"] = SPEC["auth"]
            send({"id": request_id, "result": result})
        elif method == "session/new":
            if "new_error" in SPEC:
                send({"id": request_id, "error": {"code": -32603, "message": SPEC["new_error"]}})
            elif "legacy" in SPEC:
                send({"id": request_id, "result": {"sessionId": session_id, **SPEC["legacy"]}})
            else:
                send(
                    {
                        "id": request_id,
                        "result": {
                            "sessionId": session_id,
                            "configOptions": SPEC.get("options", []),
                        },
                    }
                )
        elif method == "session/load":
            session_id = params["sessionId"]
            update(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "OLD HISTORY"},
                },
            )
            send({"id": request_id, "result": {"configOptions": SPEC.get("options", [])}})
        elif method in ("session/set_model", "session/set_mode"):
            send({"id": request_id, "result": {}})
        elif method == "session/set_config_option":
            send({"id": request_id, "result": {"configOptions": SPEC.get("options", [])}})
        elif method == "session/prompt":
            run_prompt(request_id, session_id)
        elif request_id is not None:
            send({"id": request_id, "error": {"code": -32601, "message": f"no {method}"}})


if __name__ == "__main__":
    main()
