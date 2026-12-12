"""Unprivileged MCP client for the repair editor's single bound target."""

import json
import socket
import sys

from mcp.server.mcpserver import MCPServer


def main(path: str, timeout_s: float) -> None:
    server = MCPServer("caho", log_level="ERROR")

    @server.tool()
    def check_target() -> dict:
        """Run the assigned training target with the current harness edits."""
        failure = {"status": "infra_error", "reason": "target_check_unavailable"}
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(timeout_s)
                conn.connect(path)
                conn.sendall(b"\n")
                with conn.makefile("rb") as stream:
                    return json.loads(stream.readline(4096))
        except (OSError, ValueError):
            return failure

    server.run()


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]))
