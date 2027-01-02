"""A disposable Host process driving Raven's real relay without ssh.

Use the existing task cursor for output. For fixture usage only, fetch
a small observation file over fs/pull and simulate a lost acknowledgement
by leaving both cursors at their previous positions after saving the rows.
"""

from __future__ import annotations

import base64
import json
import shlex
import subprocess
import sys
from pathlib import Path

from raven.node import protocol


def run(relay: subprocess.Popen, root: Path, workspace: Path, action: str, *args: str) -> None:
    frames = []

    def receive() -> dict:
        message = json.loads(relay.stdout.readline())
        assert "error" not in message, message
        if message.get("method") == protocol.AGENT_FRAME:
            frame = message["params"]
            frames.append((frame["n"], json.loads(frame["line"])))
        return message

    def request(method: str, **params) -> dict:
        print(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}), file=relay.stdin, flush=True)
        while "id" not in (reply := receive()):
            pass
        return reply["result"]

    hello = request(protocol.HELLO, protocol=protocol.PROTOCOL)
    assert hello["mode"] == "daemon" and Path(hello["home"]) == root
    task = {"task": "task-demo-01", "channel": 1}
    saved = Path("received.json")
    if action == "dispatch":
        command = shlex.join([sys.executable, "-I", str(Path(__file__).with_name("_model_gateway_agent.py")), *args])
        started = request(protocol.AGENT_LAUNCH, command=command, cwd=str(workspace), no_mirror=True, **task)
        request(protocol.AGENT_STDIN, channel=1, data="Read the proof.\n", eof=True)
        while not frames:
            receive()
        assert frames == [(1, {"accepted": True})]
        state = {"agent": started["pid"], "after": frames[0][0], "through": 0, "results": {}, "usage": {}}
        saved.write_text(json.dumps(state))
        print(json.dumps({"daemon": hello["pid"]}), flush=True)
        sys.stdin.readline()
        request(protocol.PING)
        return

    state = json.loads(saved.read_text())
    replay = request(protocol.AGENT_ATTACH, after=state["after"], **task)
    assert replay["pid"] == state["agent"] and replay["rc"] is not None
    pulled = request(protocol.PULL, path=str(workspace / "usage.jsonl"), roots=[str(workspace)])
    assert pulled["eof"]
    events = [json.loads(line) for line in base64.b64decode(pulled["data"]).splitlines()]
    pending = [event for event in events if event["seq"] > state["through"]]
    for number, result in frames:
        state["results"][str(number)] = result
    for event in pending:
        state["usage"][event["request_id"]] = event
    if action != "drop_ack":
        state["after"] = replay["frames"]
        state["through"] = events[-1]["seq"]
    saved.write_text(json.dumps(state))
    print(json.dumps({"daemon": hello["pid"], "replayed": replay["replayed"], "received": len(pending), **state}))


if __name__ == "__main__":
    root = Path(sys.argv[1])
    command = [sys.executable, "-I", "-m", "raven.node", "--attach", "--dir", str(root)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as relay:
        run(relay, root, Path(sys.argv[2]), *sys.argv[3:])
