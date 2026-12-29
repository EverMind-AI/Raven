"""Serve two deterministic Chat turns with a barrier inside the first SSE response."""

from __future__ import annotations

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        expected = "Bearer " + os.environ["GW_LAB_KEY"]
        if self.path != "/v1/chat/completions" or self.headers.get_all("Authorization") != [expected]:
            self.send_error(401)
            return
        assert body["model"] == "demo"
        number = len(body["messages"])
        assert number in (1, 3)
        with Path("calls").open("a") as output:
            print(self.client_address[0], number, file=output)
        print("PROVIDER", self.client_address[0], number, flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(delta, finish=None):
            chunk = {
                "id": f"lab-{number}",
                "object": "chat.completion.chunk",
                "model": "demo",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            if finish:
                chunk["usage"] = {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()

        send({"role": "assistant"})
        if number == 1:
            Path("streaming").touch()
            deadline = time.monotonic() + 90
            while not Path("resume").exists():
                if time.monotonic() > deadline:
                    raise TimeoutError
                time.sleep(0.05)
            send(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "proof",
                            "type": "function",
                            "function": {"name": "read", "arguments": json.dumps({"filePath": "proof.txt"})},
                        }
                    ]
                }
            )
            send({}, "tool_calls")
        else:
            assert body["messages"][-1] == {"role": "tool", "tool_call_id": "proof", "content": "NODE_ONLY_PROOF"}
            send({"content": "GW_RELEASE_OK"})
            send({}, "stop")
        self.wfile.write(b"data: [DONE]\n\n")


if __name__ == "__main__":
    with HTTPServer((sys.argv[1], int(sys.argv[2])), Provider) as server:
        Path("port").write_text(str(server.server_port))
        print("PROVIDER READY", flush=True)
        server.serve_forever()
