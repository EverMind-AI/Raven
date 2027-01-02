"""Own one isolated foreground OpenClaw Gateway for its ACP connection."""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import portalocker

from raven.agent.subagent.backends.env import resolve_program
from raven.utils.atomic_io import atomic_replace


def _finish(process: subprocess.Popen | None) -> None:
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    except ProcessLookupError:
        process.wait(timeout=5)


def main() -> int:
    root = Path(os.environ["OPENCLAW_STATE_DIR"])
    lock_path = root / "connector-gateway.lock"
    if lock_path.is_symlink():
        raise ValueError("The private Gateway lock must not be a symbolic link.")
    with portalocker.Lock(lock_path, timeout=0):
        return _serve()


def _serve() -> int:
    env = dict(os.environ)
    env["OPENCLAW_GATEWAY_TOKEN"] = secrets.token_urlsafe(32)
    token_file = Path(env["OPENCLAW_STATE_DIR"]) / "connector-gateway.token"
    if token_file.is_symlink():
        raise ValueError("The private Gateway token must not be a symbolic link.")
    atomic_replace(token_file, env["OPENCLAW_GATEWAY_TOKEN"], mode=0o600)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    ready_file = Path(env["OPENCLAW_STATE_DIR"]) / "connector-gateway.json"
    gateway = None
    client = None
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    try:
        gateway = subprocess.Popen(
            resolve_program(
                ["openclaw", "gateway", "run", "--port", str(port), "--bind", "loopback"], env, batch_files=True
            ),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=sys.stderr,
            stderr=sys.stderr,
        )
        health = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + max(60.0, float(env.get("RAVEN_CONNECTOR_GATEWAY_TIMEOUT", "60")))
        while not stopping and time.monotonic() < deadline:
            if gateway.poll() is not None:
                raise RuntimeError("The private OpenClaw Gateway failed to start.")
            try:
                with health.open(url + "/health", timeout=0.5) as response:
                    if response.status == 200:
                        break
            except (urllib.error.URLError, TimeoutError):
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError("The private OpenClaw Gateway did not become ready.")
        atomic_replace(ready_file, json.dumps({"port": port, "pid": gateway.pid}), mode=0o600)
        client = subprocess.Popen(
            resolve_program(
                ["openclaw", "acp", "--url", f"ws://127.0.0.1:{port}", "--token-file", str(token_file)],
                env,
                batch_files=True,
            ),
            env=env,
        )
        while not stopping and client.poll() is None and gateway.poll() is None:
            time.sleep(0.1)
        return client.returncode if client.returncode is not None else 1
    finally:
        try:
            _finish(client)
        finally:
            try:
                _finish(gateway)
            finally:
                token_file.unlink(missing_ok=True)
                ready_file.unlink(missing_ok=True)


async def confirm_model(
    session_id: str, env: dict[str, str], selected: str, budget: float, *, reset_effort: bool = False
) -> None:
    """Require the private Gateway's model-control acknowledgement before inference."""
    import asyncio

    from raven.acp_client.protocol import AcpConnectionError
    from raven.agent.subagent.backends.env import login_shell_env

    environment = {**login_shell_env(), **env}
    root = Path(environment["OPENCLAW_STATE_DIR"])
    ready_path = root / "connector-gateway.json"
    token_path = root / "connector-gateway.token"
    if any(path.is_symlink() or path.stat().st_size > 32768 for path in (ready_path, token_path)):
        raise AcpConnectionError("The private OpenClaw Gateway state could not be verified.")
    ready = json.loads(ready_path.read_text())
    if type(ready.get("port")) is not int or not 1 <= ready["port"] <= 65535:
        raise AcpConnectionError("The private OpenClaw Gateway address could not be verified.")
    environment["OPENCLAW_GATEWAY_TOKEN"] = token_path.read_text()
    params: dict[str, str | None] = {"key": "acp-bridge:" + session_id, "model": selected}
    if reset_effort:
        params["thinkingLevel"] = None
    argv = resolve_program(
        [
            "openclaw",
            "gateway",
            "call",
            "sessions.patch",
            "--admin",
            "--json",
            "--timeout",
            str(max(1, int(budget * 1000))),
            "--port",
            str(ready["port"]),
            "--expect-url",
            f"ws://127.0.0.1:{ready['port']}",
            "--params",
            json.dumps(params),
        ],
        environment,
        batch_files=True,
    )
    process = await asyncio.create_subprocess_exec(
        *argv, env=environment, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=budget)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise AcpConnectionError("The private OpenClaw Gateway refused the selected Raven model; no prompt was sent.")
    result = json.loads(output)
    route = result.get("resolved", {})
    provider, model = selected.split("/", 1)
    if not result.get("ok") or route.get("model") != model or route.get("modelProvider") != provider:
        raise AcpConnectionError(
            "The private OpenClaw Gateway did not confirm the selected Raven model; no prompt was sent."
        )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, portalocker.exceptions.LockException):
        print(
            "The isolated OpenClaw connection could not start safely; no native Gateway was changed.", file=sys.stderr
        )
        raise SystemExit(1) from None
