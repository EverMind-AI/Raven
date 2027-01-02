"""Node-side stand-in for one Chat tool loop and its usage observer.

The synthetic upstream credential lives in this test double. No gateway,
vendor executable or credential delivery protocol is exercised here.
"""

from __future__ import annotations

import json
import sys
import time
from http.client import HTTPConnection
from pathlib import Path


def checkpoint(stage: str) -> None:
    if stage == sys.argv[2]:
        Path("paused").touch()
        while not Path("resume").exists():
            time.sleep(0.01)


def record_usage(seq: int, status: str, usage: dict | None) -> None:
    event = {
        "device": {"authority_id": "host-demo", "installation_id": "install-demo", "machine": "lab"},
        "seq": seq,
        "dispatch_id": "dispatch-demo-01",
        "request_id": f"request-demo-{seq:02d}",
        "attempt": 1,
        "revision": 42,
        "provider": "custom",
        "wire_model": "demo-text-1",
        "status": status,
        "usage": usage,
    }
    with Path("usage.jsonl").open("a") as log:
        print(json.dumps(event), file=log)


def request(seq: int, messages: list[dict]) -> dict:
    connection = HTTPConnection("127.0.0.1", int(sys.argv[1]), source_address=("127.0.0.2", 0), timeout=10)
    payload = {
        "model": "demo-text-1",
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "tools": [{"type": "function", "function": {"name": "read_proof", "parameters": {"type": "object"}}}],
    }
    headers = {"Content-Type": "application/json", "Authorization": "Bearer synthetic-lab"}
    try:
        connection.request("POST", "/v1/chat/completions", json.dumps(payload), headers)
        stream = connection.getresponse()
        if stream.status != 200:
            raise ValueError(f"http_{stream.status}")
        delta = {}
        usage = None
        for line in stream:
            if not line.strip():
                continue
            if line == b"data: [DONE]\n":
                record_usage(seq, "completed", usage)
                return delta
            try:
                chunk = json.loads(line.removeprefix(b"data: "))
            except json.JSONDecodeError:
                break
            if chunk["choices"]:
                delta.update(chunk["choices"][0]["delta"])
                if seq == 1:
                    checkpoint("stream")
            if tokens := chunk.get("usage"):
                usage = {"input_tokens": tokens["prompt_tokens"], "output_tokens": tokens["completion_tokens"]}
        raise ValueError("incomplete_stream")
    except OSError as exc:
        raise ValueError("provider_unreachable") from exc
    finally:
        connection.close()


def main() -> int:
    messages = [{"role": "user", "content": input()}]
    print(json.dumps({"accepted": True}), flush=True)
    checkpoint("accepted")
    seq = 1
    try:
        assistant = request(seq, messages)
        (call,) = assistant["tool_calls"]
        assert call["function"] == {"name": "read_proof", "arguments": "{}"}
        call.pop("index")
        with Path("tools.jsonl").open("a") as log:
            print(json.dumps(call["id"]), file=log)
        proof = Path("proof.txt").read_text()
        messages.extend([assistant, {"role": "tool", "tool_call_id": call["id"], "content": proof}])
        checkpoint("tool")
        seq = 2
        answer = request(seq, messages)
        checkpoint("final")
        print(json.dumps({"answer": answer["content"]}))
        return 0
    except ValueError as exc:
        record_usage(seq, "failed", None)
        print(json.dumps({"error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
