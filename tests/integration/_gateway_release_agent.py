"""A synthetic ACP executable for a two-request release test without auxiliary title traffic."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener


def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def update(**event):
    send(method="session/update", params={"sessionId": "session", "update": event})


def request(messages):
    config = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])
    base = config["provider"]["raven-gateway"]["options"]["baseURL"]
    assert base.startswith("http://127.0.0.1:") and "GW_LAB_KEY" not in os.environ
    token = os.environ["RAVEN_LOCAL_MODEL_TOKEN"]
    assert token not in config["model"]
    body = {
        "model": "demo",
        "stream": True,
        "messages": messages,
        "tools": [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}],
    }
    query = Request(
        base + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    result = {}
    with build_opener(ProxyHandler({})).open(query, timeout=105) as response:
        for line in response:
            if line.strip() == b"data: [DONE]":
                return result
            if line.startswith(b"data: "):
                result.update(json.loads(line[6:])["choices"][0]["delta"])
    raise AssertionError("Incomplete SSE")


def turn():
    messages = [{"role": "user", "content": "Read the proof."}]
    first = request(messages)
    (call,) = first["tool_calls"]
    call.pop("index")
    assert call["function"]["name"] == "read"
    name = json.loads(call["function"]["arguments"])["filePath"]
    assert name == "proof.txt"
    tool = {"toolCallId": "proof", "kind": "read", "title": "read", "rawInput": {"filePath": name}}
    update(sessionUpdate="tool_call", status="in_progress", **tool)
    send(
        id=22,
        method="session/request_permission",
        params={"sessionId": "session", "toolCall": tool, "options": [{"kind": "allow_once", "optionId": "permit"}]},
    )
    assert json.loads(input())["result"]["outcome"]["optionId"] == "permit"
    with Path("tool-count").open("a") as output:
        print("read", file=output)
    messages.extend([first, {"role": "tool", "tool_call_id": "proof", "content": Path(name).read_text()}])
    second = request(messages)
    update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": second["content"]})
    return {"stopReason": "end_turn"}


if __name__ == "__main__":
    if sys.argv[1:] == ["--version"]:
        print("1.18.25")
        sys.exit()
    assert sys.argv[1:] == ["acp"]
    for line in sys.stdin:
        frame = json.loads(line)
        if frame["method"] == "initialize":
            result = {
                "protocolVersion": 1,
                "agentInfo": {"name": "OpenCode", "version": "1.18.25"},
                "agentCapabilities": {},
            }
        elif frame["method"] == "session/new":
            model = "raven-gateway/demo"
            result = {
                "sessionId": "session",
                "configOptions": [
                    {
                        "id": "model",
                        "name": "Model",
                        "category": "model",
                        "type": "select",
                        "currentValue": model,
                        "options": [{"value": model, "name": "Demo"}],
                    }
                ],
            }
        elif frame["method"] == "session/prompt":
            result = turn()
        else:
            raise AssertionError("Unexpected ACP request")
        send(id=frame["id"], result=result)
