"""Private OpenClaw startup and control checks own their processes and validate the resolved route."""

from __future__ import annotations

import asyncio
import itertools
import json
import signal
import subprocess
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from urllib.error import URLError

import pytest

from raven.acp_client import openclaw_process as gateway
from raven.acp_client.protocol import AcpConnectionError


@pytest.mark.parametrize("change", ["valid", "wrong_model", "wrong_provider", "echo_only", "refused"])
@pytest.mark.parametrize("reset_effort", [False, True])
async def test_model_control_requires_the_resolved_route_and_keeps_credentials_out_of_argv(
    tmp_path, monkeypatch, change, reset_effort
):
    (tmp_path / "connector-gateway.json").write_text(json.dumps({"port": 12345, "pid": 123}))
    (tmp_path / "connector-gateway.token").write_text("synthetic-private-control-token")
    response = {"ok": True, "resolved": {"modelProvider": "raven-test", "model": "gpt-4.1"}}
    if change == "wrong_model":
        response["resolved"]["model"] = "other"
    elif change == "wrong_provider":
        response["resolved"]["modelProvider"] = "other"
    elif change == "echo_only":
        response = {"ok": True, "requested": "raven-test/gpt-4.1"}
    proc = SimpleNamespace(
        returncode=1 if change == "refused" else 0,
        communicate=AsyncMock(return_value=(json.dumps(response).encode(), b"")),
    )
    spawning = AsyncMock(return_value=proc)
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawning)
    monkeypatch.setattr("raven.agent.subagent.backends.env.login_shell_env", lambda: {"PATH": "/unused"})
    env = {
        "OPENCLAW_STATE_DIR": str(tmp_path),
        "RAVEN_CONNECTOR_API_KEY": "synthetic-provider-secret",
        "PATH": "/chosen-native-path",
    }
    if change == "valid":
        await gateway.confirm_model("session", env, "raven-test/gpt-4.1", 30, reset_effort=reset_effort)
    else:
        with pytest.raises(AcpConnectionError, match="no prompt was sent"):
            await gateway.confirm_model("session", env, "raven-test/gpt-4.1", 30, reset_effort=reset_effort)
    argv = spawning.call_args.args
    assert "synthetic-provider-secret" not in repr(argv)
    assert "synthetic-private-control-token" not in repr(argv)
    params = json.loads(argv[argv.index("--params") + 1])
    assert ("thinkingLevel" in params) is reset_effort
    assert params.get("thinkingLevel") is None
    assert spawning.call_args.kwargs["env"]["PATH"] == "/chosen-native-path"
    assert spawning.call_args.kwargs["env"]["OPENCLAW_GATEWAY_TOKEN"] == "synthetic-private-control-token"


@pytest.mark.parametrize("change", ["invalid_port", "ready_link", "token_link"])
async def test_model_control_rejects_unverified_private_state_without_starting_a_client(tmp_path, monkeypatch, change):
    ready = tmp_path / "connector-gateway.json"
    token = tmp_path / "connector-gateway.token"
    ready.write_text(json.dumps({"port": -1 if change == "invalid_port" else 12345}))
    token.write_text("synthetic-control-token")
    if change.endswith("link"):
        path = ready if change == "ready_link" else token
        actual = path.with_suffix(".saved")
        path.rename(actual)
        try:
            path.symlink_to(actual)
        except (OSError, NotImplementedError):
            pytest.skip("Symlink creation is unavailable for this account")
    spawning = AsyncMock(side_effect=AssertionError("Invalid state must not start a client"))
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawning)
    with pytest.raises(AcpConnectionError):
        await gateway.confirm_model("session", {"OPENCLAW_STATE_DIR": str(tmp_path)}, "raven-test/gpt-4.1", 30)
    spawning.assert_not_called()


def test_gateway_cleanup_reaps_only_the_owned_process():
    process = Mock()
    process.poll.return_value = None
    process.wait.side_effect = [subprocess.TimeoutExpired("owned", 5), 0]
    gateway._finish(process)
    process.terminate.assert_called_once_with()
    process.kill.assert_called_once_with()
    assert process.wait.call_count == 2


@pytest.mark.parametrize(
    "outcome", ["healthy", "gateway_exit", "not_ready", "client_error", "interrupted", "gateway_dies"]
)
def test_gateway_startup_and_shutdown_keep_authentication_and_process_ownership(outcome, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(gateway.secrets, "token_urlsafe", lambda size: "synthetic-owned-token")
    lock = Mock(return_value=nullcontext())
    monkeypatch.setattr(gateway.portalocker, "Lock", lock)
    reservation = MagicMock()
    reservation.__enter__.return_value = reservation
    reservation.getsockname.return_value = ("127.0.0.1", 32123)
    monkeypatch.setattr(gateway, "socket", SimpleNamespace(socket=lambda: reservation))
    handlers = {}
    monkeypatch.setattr(
        gateway,
        "signal",
        SimpleNamespace(SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, signal=handlers.__setitem__),
    )

    def process(pid):
        owned = Mock(pid=pid, returncode=None)
        owned.poll.side_effect = lambda: owned.returncode
        owned.terminate.side_effect = lambda: setattr(owned, "returncode", -15)
        return owned

    server, client = process(123), process(456)
    if outcome == "gateway_exit":
        server.returncode = 1
    calls = []

    def spawn(argv, **kwargs):
        calls.append(argv)
        assert kwargs["env"]["OPENCLAW_GATEWAY_TOKEN"] == "synthetic-owned-token"
        assert "synthetic-owned-token" not in repr(argv)
        if len(calls) == 1:
            return server
        assert json.loads((tmp_path / "connector-gateway.json").read_text()) == {"port": 32123, "pid": 123}
        assert (tmp_path / "connector-gateway.token").read_text() == "synthetic-owned-token"
        if outcome == "client_error":
            raise OSError("Synthetic client refusal")
        return client

    monkeypatch.setattr(
        gateway,
        "subprocess",
        SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired),
    )
    monkeypatch.setattr(gateway, "resolve_program", lambda argv, env, **kwargs: argv)
    attempts = 0

    def health(url, **kwargs):
        nonlocal attempts
        attempts += 1
        assert url == "http://127.0.0.1:32123/health"
        if attempts == 1 and outcome == "healthy":
            raise URLError("Synthetic startup delay")
        return nullcontext(SimpleNamespace(status=503 if outcome == "not_ready" else 200))

    def opener(proxy):
        assert proxy.proxies == {}
        return SimpleNamespace(open=health)

    monkeypatch.setattr(gateway.urllib.request, "build_opener", opener)

    def advance(_delay):
        if len(calls) == 2:
            if outcome == "interrupted":
                handlers[signal.SIGTERM](signal.SIGTERM, None)
            elif outcome == "gateway_dies":
                server.returncode = 1
            else:
                client.returncode = 0

    clock = iter([0, 0, 61]) if outcome == "not_ready" else itertools.repeat(0)
    monkeypatch.setattr(gateway, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=advance))
    if outcome in {"gateway_exit", "not_ready", "client_error"}:
        with pytest.raises(
            (RuntimeError, OSError), match="failed to start|did not become ready|Synthetic client refusal"
        ):
            gateway.main()
    else:
        assert gateway.main() == (0 if outcome == "healthy" else 1)
    lock.assert_called_once_with(tmp_path / "connector-gateway.lock", timeout=0)
    reservation.bind.assert_called_once_with(("127.0.0.1", 0))
    assert not (tmp_path / "connector-gateway.token").exists()
    assert not (tmp_path / "connector-gateway.json").exists()
    server.wait.assert_called_once_with(timeout=5)
    if outcome in {"healthy", "interrupted", "gateway_dies"}:
        client.wait.assert_called_once_with(timeout=5)
    else:
        client.wait.assert_not_called()
    if outcome in {"interrupted", "gateway_dies"}:
        client.terminate.assert_called_once_with()


@pytest.mark.parametrize("filename", ["connector-gateway.lock", "connector-gateway.token"])
def test_gateway_refuses_private_state_links_before_starting_a_process(filename, tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(Path, "is_symlink", lambda path: path.name == filename)
    monkeypatch.setattr(gateway.portalocker, "Lock", lambda *args, **kwargs: nullcontext())
    spawning = Mock(side_effect=AssertionError("Untrusted state must not start a process"))
    monkeypatch.setattr(gateway.subprocess, "Popen", spawning)
    with pytest.raises(ValueError, match="symbolic link"):
        gateway.main()
    spawning.assert_not_called()


def test_gateway_cleanup_reaps_a_child_that_exited_during_termination():
    process = Mock()
    process.poll.return_value = None
    process.terminate.side_effect = ProcessLookupError
    gateway._finish(process)
    process.wait.assert_called_once_with(timeout=5)


@pytest.mark.parametrize("failure", [TimeoutError, asyncio.CancelledError])
async def test_model_control_cancellation_reaps_its_own_client(failure, tmp_path, monkeypatch):
    (tmp_path / "connector-gateway.json").write_text(json.dumps({"port": 12345}))
    (tmp_path / "connector-gateway.token").write_text("synthetic-private-control-token")
    process = SimpleNamespace(
        returncode=None, communicate=AsyncMock(side_effect=failure), kill=Mock(), wait=AsyncMock()
    )
    monkeypatch.setattr("asyncio.create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr("raven.agent.subagent.backends.env.login_shell_env", lambda: {"PATH": "/unused"})
    with pytest.raises(failure):
        await gateway.confirm_model("session", {"OPENCLAW_STATE_DIR": str(tmp_path)}, "raven-test/gpt-4.1", 1)
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()


def test_gateway_health_bypasses_proxy_without_changing_child_environment(tmp_path, monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.error import HTTPError

    def serve(status, requests):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(status)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        return server, thread

    healthy_requests, proxy_requests = [], []
    healthy, healthy_thread = serve(200, healthy_requests)
    proxy, proxy_thread = serve(503, proxy_requests)
    try:
        proxy_url = f"http://127.0.0.1:{proxy.server_port}"
        for key in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("HTTP_PROXY", proxy_url)
        monkeypatch.setenv("http_proxy", proxy_url)
        monkeypatch.setattr(gateway.urllib.request, "_opener", None)
        monkeypatch.setattr(
            gateway,
            "os",
            SimpleNamespace(environ={"OPENCLAW_STATE_DIR": str(tmp_path), "HTTP_PROXY": proxy_url}),
        )
        reservation = MagicMock()
        reservation.__enter__.return_value = reservation
        reservation.getsockname.return_value = ("127.0.0.1", healthy.server_port)
        monkeypatch.setattr(gateway, "socket", SimpleNamespace(socket=lambda: reservation))
        monkeypatch.setattr(
            gateway, "signal", SimpleNamespace(SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, signal=lambda *a: None)
        )
        server = Mock(pid=123, returncode=None)
        server.poll.return_value = None
        client = Mock(pid=456, returncode=0)
        client.poll.return_value = 0
        spawned = []

        def spawn(argv, **kwargs):
            assert kwargs["env"]["HTTP_PROXY"] == proxy_url
            spawned.append(argv)
            return server if len(spawned) == 1 else client

        monkeypatch.setattr(
            gateway,
            "subprocess",
            SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired),
        )
        monkeypatch.setattr(gateway, "resolve_program", lambda argv, *a, **kw: argv)
        clock = iter([0, 0, 61])
        monkeypatch.setattr(gateway, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _: None))
        assert gateway._serve() == 0
        assert healthy_requests == ["/health"] and proxy_requests == []
        assert len(spawned) == 2
        with pytest.raises(HTTPError) as exc:
            gateway.urllib.request.urlopen(f"http://127.0.0.1:{healthy.server_port}/health", timeout=0.5)
        assert exc.value.code == 503 and len(proxy_requests) == 1
        exc.value.close()
    finally:
        for server, thread in ((healthy, healthy_thread), (proxy, proxy_thread)):
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
