"""CLI tests for ``raven agent``.

The ``agent`` command is a one-shot ``-m`` single-turn runner (the
interactive REPL was removed; ``raven tui`` is the interactive front-end).
Smoke-level coverage: ``--help`` works, options are surfaced, the
``no-API-key`` path exits cleanly, bare invocation points at the TUI.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from raven.cli.commands import app
from raven.config.loader import set_config_path

runner = CliRunner()


@pytest.fixture
def tmp_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "config.json"
    set_config_path(cfg)
    yield cfg
    set_config_path(None)  # type: ignore[arg-type]


def test_agent_help_works() -> None:
    """``raven agent --help`` lists the key options."""
    r = runner.invoke(app, ["agent", "--help"])
    assert r.exit_code == 0
    assert "one-shot agent turn" in r.stdout
    # core options surfaced
    assert "--message" in r.stdout
    assert "--session" in r.stdout
    assert "--workspace" in r.stdout
    assert "--config" in r.stdout
    assert "--markdown" in r.stdout
    assert "--require-tool" in r.stdout
    assert "--result-json" in r.stdout


def test_home_flag_moves_agent_home(tmp_config: Path, tmp_path: Path):
    from raven.core.config_stack import load_runtime_config

    config = load_runtime_config(None, home=str(tmp_path / "elsewhere"))
    assert config.agents.defaults.workspace == str(tmp_path / "elsewhere")


def test_agent_help_documents_both_directories():
    r = runner.invoke(app, ["agent", "--help"])
    assert r.exit_code == 0
    assert "--home" in r.output
    assert "Working directory" in r.output


def test_agent_help_omits_removed_skill_extract_flags() -> None:
    """The inert skill-extraction flags stay removed: the mechanism their
    help text described was replaced by the MemoryBackend plugin, so the
    flags never had any effect."""
    r = runner.invoke(app, ["agent", "--help"])
    assert r.exit_code == 0
    assert "--wait-skill-extract" not in r.stdout
    assert "--flush-skill-buffer" not in r.stdout


def test_agent_without_message_prints_pointer_and_exits_nonzero(tmp_config: Path) -> None:
    """Bare ``raven agent`` no longer enters an interactive loop: it points
    at ``raven tui`` / ``agent -m`` and exits non-zero."""
    r = runner.invoke(app, ["agent"])
    assert r.exit_code != 0
    assert "REPL was removed" in r.stdout
    assert "raven tui" in r.stdout
    assert "-m" in r.stdout


def test_agent_without_api_key_exits_cleanly(tmp_config: Path) -> None:
    """With no provider configured, the command must exit non-zero — and
    crucially must not raise a *crash* exception (NameError / AttributeError /
    ImportError). ``typer.testing.CliRunner`` captures the exception, so the
    only reliable way to detect a regression like a missing import is to
    inspect ``r.exception`` directly.
    """
    from raven.config.loader import save_config
    from raven.config.schema import Config

    save_config(Config())  # default config, no keys

    r = runner.invoke(app, ["agent", "-m", "hello"])
    # Reject any crash-class exception: those signal a refactor regression,
    # not user error. typer.Exit(...) is fine (intentional non-zero exit).
    if r.exception is not None:
        assert not isinstance(r.exception, (NameError, AttributeError, ImportError)), (
            f"Crash-class exception leaked through: {r.exception!r}"
        )
    assert r.exit_code != 0


# ============================================================================
# Session binding flags (task 3.3)
# ============================================================================


def test_agent_help_shows_continue_flag() -> None:
    """--continue flag appears in agent --help."""
    r = runner.invoke(app, ["agent", "--help"])
    assert r.exit_code == 0
    assert "--continue" in r.stdout


def test_agent_help_shows_resume_flag() -> None:
    """--resume flag appears in agent --help."""
    r = runner.invoke(app, ["agent", "--help"])
    assert r.exit_code == 0
    assert "--resume" in r.stdout


async def _skip_background_grace(*_args, **_kwargs) -> None:
    """Stand-in for ``_wait_for_background_work``: the stub subagents/scheduler
    below never go busy, so the real 2 s sub-agent hand-off grace has nothing
    to wait for and only adds wall time."""
    return None


def _invoke_agent_capturing_session(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    extra_args: list[str],
    *,
    backend: object | None = None,
    drain_outcome: object | None = None,
    message_args: list[str] | None = None,
    during_turn: Callable[[], None] | None = None,
    turn_fields: dict | None = None,
    reply: str = "stub-response",
) -> tuple[object, dict[str, str]]:
    """Run ``agent -m`` with the provider and AgentLoop stubbed out, capturing
    the session_id that reaches the spine turn (req.conversation is the session
    key, mirroring the old session_key arg). ``message_args`` replaces the
    default ``-m hi`` so the --message-file path can be exercised too.
    ``during_turn`` runs inside the turn's own task, where the gate would."""
    from raven.config.loader import save_config
    from raven.config.schema import Config
    from raven.spine import Text, TurnOutcome, Usage

    cfg = Config()
    cfg.providers.openrouter.api_key = "stub-test-key"
    save_config(cfg)

    captured: dict[str, str] = {}

    class _StubSubagents:
        def set_submit(self, _submit) -> None:
            pass

        def get_running_count(self) -> int:
            return 0

    class _StubAgentLoop:
        def __init__(self, **kwargs):
            self.channels_config = kwargs.get("channels_config")
            # The real loop carries the backend; RavenRuntime.backend reads it
            # through, and the one-shot CLI retires it at teardown. It arrives
            # inside the engine bundle, as the real constructor takes it.
            self.backend = getattr(kwargs.get("engine"), "backend", None)
            self.subagents = _StubSubagents()
            self.tools = SimpleNamespace(offers_by_name=lambda name: name == captured.get("connected_tool"))
            # The teardown stops the loop's skill watcher, so the double
            # carries the context the real loop always has.
            self.context = SimpleNamespace(skills=SimpleNamespace(stop_file_watcher=lambda: None))

        def configure_personalization(self, *_args) -> None:
            pass

        async def run_turn(self, req, emit, drain, *, stream, **_kw) -> TurnOutcome:
            captured["session_id"] = req.conversation
            captured["text"] = str(getattr(req, "text", ""))
            if during_turn is not None:
                during_turn()
            await emit(Text(content=reply, source=req.source))
            return TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=True, **(turn_fields or {}))

        async def await_pending_extractions(self, **_kw) -> None:
            pass

        async def _start_executor(self) -> None:
            pass

        async def _connect_mcp(self) -> None:
            captured["connected_tool"] = "mcp_caho_check_target"

        async def close_executor(self) -> None:
            pass

        async def close_mcp(self) -> None:
            pass

        async def drain_backend_stores(self, *_a, **_kw):
            from raven.memory_engine import DrainOutcome

            return drain_outcome if drain_outcome is not None else DrainOutcome(lost=0, in_flight=0)

    monkeypatch.setattr("raven.cli.agent_commands.make_provider", lambda _: object())
    monkeypatch.setattr("raven.agent.loop.AgentLoop", _StubAgentLoop)
    monkeypatch.setattr("raven.cli.agent_commands._wait_for_background_work", _skip_background_grace)
    # This test exercises session keying, not memory: don't boot the real
    # (bundled) everos backend / plugin tools inside the CliRunner (the
    # embedded everos runtime is heavy and not under test here).
    monkeypatch.setattr(
        "raven.core.plugin_stack.maybe_build_memory_backend",
        lambda *a, **k: backend,
    )
    monkeypatch.setattr(
        "raven.core.plugin_stack.build_plugin_tools",
        lambda *a, **k: [],
    )
    message = message_args if message_args is not None else ["-m", "hi"]
    r = runner.invoke(app, ["agent", *message, "--home", str(home), *extra_args])
    return r, captured


def test_agent_default_mints_fresh_session(tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bare ``agent -m`` mints a fresh ``cli:{chat_id}`` per invocation."""
    import re

    ws = tmp_path / "chanwork"
    ws.mkdir()

    r1, cap1 = _invoke_agent_capturing_session(monkeypatch, ws, [])
    assert r1.exit_code == 0, r1.stdout
    assert re.fullmatch(r"cli:\d{8}_\d{6}_[0-9a-f]{6}", cap1["session_id"]), (
        f"expected freshly minted cli session key, got {cap1['session_id']!r}"
    )

    r2, cap2 = _invoke_agent_capturing_session(monkeypatch, ws, [])
    assert r2.exit_code == 0
    assert cap1["session_id"] != cap2["session_id"], "each bare invocation must mint a NEW session"


def test_a_one_shot_shutdown_tells_the_user_what_the_drain_left(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``agent -m`` renders the drain outcome; it does not merely compute it.

    The one-shot exit is the only place a CLI user learns a turn did not
    settle -- there is no next screen to carry the notice. The same teardown
    in ``tui_commands`` is driven by its own test and this copy was driven by
    none, so dropping the render here would have cost nothing red.
    """
    from raven.memory_engine import DrainOutcome

    class _Backend:
        def __init__(self) -> None:
            self.stopped = False

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            self.stopped = True

    ws = tmp_path / "chanwork"
    ws.mkdir()
    backend = _Backend()

    r, _ = _invoke_agent_capturing_session(
        monkeypatch,
        ws,
        [],
        backend=backend,
        drain_outcome=DrainOutcome(lost=2, in_flight=0),
    )

    assert r.exit_code == 0, r.stdout
    assert "2 turn(s) were not written" in r.stdout
    # The drain has to precede the stop: stopping closes the HTTP client the
    # queued writes still need.
    assert backend.stopped


def test_agent_continue_binds_most_recent_cli_session(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``-c`` binds the agent to the most-recent persisted cli session."""
    from raven.session.manager import SessionManager

    ws = tmp_path / "chanwork"
    ws.mkdir()
    mgr = SessionManager(ws)
    seeded = "20990101_000000_aaaaaa"
    s = mgr.get_or_create(f"cli:{seeded}")
    s.add_message("user", "earlier turn")
    mgr.save(s)

    r, captured = _invoke_agent_capturing_session(monkeypatch, ws, ["-c"])
    assert r.exit_code == 0, r.stdout
    assert captured["session_id"] == f"cli:{seeded}"


def test_agent_resume_binds_resolved_session(tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--resume <prefix>`` resolves and binds that cli session."""
    from raven.session.manager import SessionManager

    ws = tmp_path / "chanwork"
    ws.mkdir()
    mgr = SessionManager(ws)
    seeded = "20990101_000000_bbbbbb"
    s = mgr.get_or_create(f"cli:{seeded}")
    s.add_message("user", "earlier turn")
    mgr.save(s)

    r, captured = _invoke_agent_capturing_session(monkeypatch, ws, ["--resume", seeded[:20]])
    assert r.exit_code == 0, r.stdout
    assert captured["session_id"] == f"cli:{seeded}"


def test_agent_session_key_passthrough(tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--session <key>`` passes a full key through unchanged (any channel)."""
    ws = tmp_path / "chanwork"
    ws.mkdir()

    r, captured = _invoke_agent_capturing_session(monkeypatch, ws, ["--session", "feishu:ou_xyz"])
    assert r.exit_code == 0, r.stdout
    assert captured["session_id"] == "feishu:ou_xyz"


def test_agent_bare_session_resolves_cross_channel(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--session <bare id>`` resolves to an existing session on a non-cli
    channel — it must NOT be mis-routed to a colon-less/malformed key."""
    from raven.session.manager import SessionManager

    ws = tmp_path / "chanwork"
    ws.mkdir()
    mgr = SessionManager(ws)
    cid = "20990101_000000_cccccc"
    s = mgr.get_or_create(f"tui:{cid}")
    s.add_message("user", "earlier turn")
    mgr.save(s)

    r, captured = _invoke_agent_capturing_session(monkeypatch, ws, ["--session", cid])
    assert r.exit_code == 0, r.stdout
    assert captured["session_id"] == f"tui:{cid}"


def test_agent_unknown_bare_session_falls_back_to_cli(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--session <bare id>`` with no matching session falls back to a proper
    ``cli:<id>`` key — never a colon-less/malformed path."""
    ws = tmp_path / "chanwork"
    ws.mkdir()
    cid = "20990101_000000_dddddd"

    r, captured = _invoke_agent_capturing_session(monkeypatch, ws, ["--session", cid])
    assert r.exit_code == 0, r.stdout
    assert captured["session_id"] == f"cli:{cid}"


@pytest.mark.parametrize(
    "args",
    [
        ["-c", "--resume", "x"],
        ["--session", "cli:abc", "-c"],
        ["--session", "cli:abc", "--resume", "x"],
        ["--session", "cli:abc", "-c", "--resume", "x"],
    ],
)
def test_agent_session_binding_flags_mutually_exclusive(tmp_config: Path, args: list[str]) -> None:
    """More than one of --session/--continue/--resume exits with usage error."""
    r = runner.invoke(app, ["agent", "-m", "hi", *args])
    assert r.exit_code == 2, f"expected usage error, got {r.exit_code}: {r.stdout}"
    assert "mutually exclusive" in r.stdout


def test_agent_continue_without_prior_session_starts_fresh(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``-c`` with no stored cli session prints a notice and mints fresh."""
    import re

    ws = tmp_path / "chanwork"
    ws.mkdir()

    r, captured = _invoke_agent_capturing_session(monkeypatch, ws, ["-c"])
    assert r.exit_code == 0, r.stdout
    assert re.fullmatch(r"cli:\d{8}_\d{6}_[0-9a-f]{6}", captured["session_id"])
    assert "no previous cli session" in r.stdout


@pytest.mark.asyncio
async def test_wait_for_background_work_covers_subagent_follow_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """One-shot teardown waits for a sub-agent and its submitted follow-up."""
    from raven.cli import agent_commands

    state = {"subagent_running": True, "follow_up_running": False}
    sleeps: list[float] = []

    class _Subagents:
        def get_running_count(self) -> int:
            return int(state["subagent_running"])

    class _Scheduler:
        def has_inflight(self, conversation: str) -> bool:
            return conversation == "cli:direct" and state["follow_up_running"]

    async def _sleep(delay: float) -> None:
        sleeps.append(delay)
        if delay == 1.0 and state["subagent_running"]:
            state["subagent_running"] = False
            state["follow_up_running"] = True
        elif delay == 1.0:
            state["follow_up_running"] = False
        elif delay == 2.0:
            state["follow_up_running"] = False

    monkeypatch.setattr(agent_commands.asyncio, "sleep", _sleep)
    from types import SimpleNamespace

    await agent_commands._wait_for_background_work(SimpleNamespace(subagents=_Subagents()), _Scheduler(), "cli:session")

    assert sleeps == [1.0, 1.0, 2.0]


# ============================================================================
# No cron on the one-shot path
# ============================================================================


def test_agent_message_mode_constructs_no_cron_service(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``agent -m`` must not build a CronService (and hence never registers
    CronTool): with the REPL gone this process is never a cron runner, so a
    cli-bound job it created would have nothing to fire it."""
    import raven.proactive_engine.schedulers.cron.service as cron_mod

    ws = tmp_path / "chanwork"
    ws.mkdir()
    constructed: list[object] = []
    orig_init = cron_mod.CronService.__init__

    def _spy_init(self, *args, **kwargs) -> None:
        constructed.append(self)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(cron_mod.CronService, "__init__", _spy_init)
    r, _ = _invoke_agent_capturing_session(monkeypatch, ws, [])

    assert r.exit_code == 0, r.stdout
    assert constructed == [], "agent -m must not construct a CronService"


# ============================================================================
# Pure helper functions
# ============================================================================


def test_print_agent_response_with_markdown(capsys: pytest.CaptureFixture) -> None:
    """``_print_agent_response`` renders the body — markdown mode."""
    from raven.cli.agent_commands import _print_agent_response

    _print_agent_response("# hi", render_markdown=True)
    out = capsys.readouterr().out
    # rich's Markdown renderer typically prints the heading text
    assert "hi" in out


def test_print_agent_response_plain(capsys: pytest.CaptureFixture) -> None:
    """``_print_agent_response`` renders plain text — markdown disabled."""
    from raven.cli.agent_commands import _print_agent_response

    _print_agent_response("hello world", render_markdown=False)
    out = capsys.readouterr().out
    assert "hello world" in out


# ============================================================================
# agent -m single-shot mode (mocked)
# ============================================================================


def test_agent_message_mode_mocked_provider(tmp_config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``agent -m 'hi'`` with a mocked provider must reach a clean exit
    (no traceback). We mock ``make_provider`` so the agent loop builds
    without contacting any LLM."""
    from raven.config.loader import save_config
    from raven.config.schema import Config

    # Save a config with the openrouter key so the gateway-validation passes.
    cfg = Config()
    cfg.providers.openrouter.api_key = "stub-test-key"
    save_config(cfg)

    monkeypatch.setattr(
        "raven.cli.agent_commands.make_provider",
        lambda _: (_ for _ in ()).throw(RuntimeError("mock-no-provider")),
    )

    # We can't drive the full agent loop without a real provider; we only
    # assert that the CLI exits cleanly (no uncaught traceback) when the
    # provider build raises a controlled error.
    r = runner.invoke(app, ["agent", "-m", "hello"])
    if r.exception is not None:
        assert not isinstance(r.exception, (NameError, AttributeError, ImportError)), (
            f"Crash-class exception leaked through: {r.exception!r}"
        )


# ============================================================================
# Provider error rendering
# ============================================================================


def test_agent_auth_error_exit_nonzero_with_guidance(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 401 from the provider must exit non-zero, show a fix hint, and must
    not dump the duplicated exception name or the raw JSON error body.

    The provider is a real ``LiteLLMProvider`` whose ``acompletion`` is stubbed
    to raise the same exception shape litellm raises on an OpenRouter 401 —
    no network involved.
    """
    from raven.config.loader import save_config
    from raven.config.schema import Config
    from raven.spine import AnswerlessTurnError, TurnOutcome

    cfg = Config()
    cfg.providers.openrouter.api_key = "sk-or-v1-stub-invalid"
    save_config(cfg)

    class AuthenticationError(Exception):
        status_code = 401

    async def _raise_401(**_kwargs):
        raise AuthenticationError(
            "litellm.AuthenticationError: AuthenticationError: OpenrouterException - "
            '{"error":{"message":"User not found.","code":401}}'
        )

    # Pre-register the env var with monkeypatch so the provider's _setup_env
    # write is rolled back with the test instead of leaking a fake key.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-stub-invalid")
    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", _raise_401)
    monkeypatch.setattr("raven.cli.agent_commands._wait_for_background_work", _skip_background_grace)

    class _StubSubagents:
        def set_submit(self, _submit) -> None:
            pass

        def get_running_count(self) -> int:
            return 0

    class _AuthFailAgentLoop:
        def __init__(self, **kwargs):
            self.channels_config = kwargs.get("channels_config")
            self.backend = getattr(kwargs.get("engine"), "backend", None)
            self.subagents = _StubSubagents()
            self.context = SimpleNamespace(skills=SimpleNamespace(stop_file_watcher=lambda: None))

        def configure_personalization(self, *_args) -> None:
            pass

        async def run_turn(self, req, emit, drain, *, stream, **_kw) -> TurnOutcome:
            from raven.providers.litellm_provider import LiteLLMProvider

            provider = LiteLLMProvider(
                api_key="sk-or-v1-stub-invalid",
                default_model="anthropic/claude-opus-4-5",
                provider_name="openrouter",
            )
            resp = await provider.chat_with_retry(messages=[{"role": "user", "content": req.text}])
            assert resp.error_classification is not None
            raise AnswerlessTurnError(
                resp.content,
                failure=resp.error_classification.category,
                iterations=1,
                model="anthropic/claude-opus-4-5",
            )

        async def await_pending_extractions(self, **_kw) -> None:
            pass

        async def close_mcp(self) -> None:
            pass

    monkeypatch.setattr("raven.cli.agent_commands.make_provider", lambda _: object())
    monkeypatch.setattr("raven.agent.loop.AgentLoop", _AuthFailAgentLoop)
    monkeypatch.setattr("raven.core.plugin_stack.maybe_build_memory_backend", lambda *a, **k: None)
    monkeypatch.setattr("raven.core.plugin_stack.build_plugin_tools", lambda *a, **k: [])

    ws = tmp_path / "ws"
    ws.mkdir()
    path = tmp_path / "result.json"
    result = runner.invoke(app, ["agent", "-m", "hi", "-w", str(ws), "--result-json", str(path)])

    assert result.exit_code == 10, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["error_category"] == "auth"
    assert record["exit_code"] == 10
    assert record["iterations"] == 1
    assert "User not found" not in path.read_text(encoding="utf-8")
    assert result.output.count("AuthenticationError") <= 1
    assert "raven provider" in result.output
    assert '{"error"' not in result.output


def test_print_turn_failure_draws_a_failure_not_a_reply(capsys: pytest.CaptureFixture) -> None:
    """A failed turn's words are printed as a failure and the command exits
    non-zero. The canonical error sentence still takes the diagnosis path; any
    other text is marked as an error rather than drawn under the answer banner."""
    from raven.cli import agent_commands

    agent_commands._print_turn_failure("APIError: OpenrouterException - Cannot connect to host")
    out = capsys.readouterr().out
    assert "Error: turn failed: APIError: OpenrouterException - Cannot connect to host" in out
    assert "Raven" not in out

    agent_commands._print_turn_failure("APIError: bad value [/v1/chat] rejected")
    assert "[/v1/chat]" in capsys.readouterr().out

    agent_commands._print_turn_failure("Error calling LLM (network@openrouter): connection refused")
    out = capsys.readouterr().out
    assert "Error: turn failed" not in out
    assert "connection refused" in out


def test_print_llm_error_renders_diagnosis_and_returns_category(capsys: pytest.CaptureFixture) -> None:
    """``_print_llm_error`` turns the canonical error content into a
    diagnosis + fix hint and returns its category; ordinary reply
    content is left for the normal renderer."""
    from raven.cli import agent_commands
    from raven.providers.base import LLMProvider, format_llm_error

    class _AuthError(Exception):
        status_code = 401

    exc = _AuthError(
        "litellm.AuthenticationError: AuthenticationError: OpenrouterException - "
        '{"error":{"message":"User not found.","code":401}}'
    )
    content = format_llm_error(exc, LLMProvider.classify_error(exc), provider="openrouter")

    assert agent_commands._print_llm_error(content) == "auth"
    out = capsys.readouterr().out
    assert "provider rejected the credentials" in out
    assert "openrouter" in out
    assert "User not found." in out
    assert "raven provider test openrouter" in out
    assert '{"error"' not in out
    assert agent_commands._print_llm_error("just a normal reply") is None


def test_print_llm_error_auth_does_not_fabricate_a_status_code(capsys: pytest.CaptureFixture) -> None:
    """The auth bucket also fires on 403 / PermissionDeniedError, so the
    rendered line must not claim 401; the provider's own reason is what the
    user needs to tell an invalid key from a key without access."""
    from raven.cli import agent_commands
    from raven.providers.base import LLMProvider, format_llm_error

    class _PermissionDeniedError(Exception):
        status_code = 403

    exc = _PermissionDeniedError("permission denied: your key has no access to anthropic/claude-opus-4-5")
    classification = LLMProvider.classify_error(exc)
    assert classification.category == "auth"
    content = format_llm_error(exc, classification, provider="openrouter")

    assert agent_commands._print_llm_error(content) == "auth"
    out = capsys.readouterr().out
    assert "401" not in out
    assert "provider rejected the credentials (openrouter)" in out
    assert "no access to anthropic/claude-opus-4-5" in out
    assert "raven provider test openrouter" in out


def test_print_llm_error_non_auth_categories_get_apt_hint_not_key_guidance(
    capsys: pytest.CaptureFixture,
) -> None:
    """Non-auth categories must not print the credential fix line: a rate
    limit or a network drop is not fixed by re-checking the key. Each gets a
    category-apt hint instead; categories with no apt one-liner render the
    error line alone."""
    from raven.cli import agent_commands

    cases = {
        "rate_limit": "retry",
        "network": "connectivity",
        "context_overflow": "shorten",
        "server": "retry",
        "model_unavailable": "provider use",
        "billing": "account",
        "protocol_mismatch": "does not speak this provider's protocol",
    }
    for category, expected in cases.items():
        content = f"Error calling LLM ({category}@openrouter): something went wrong"
        assert agent_commands._print_llm_error(content) == category
        out = capsys.readouterr().out
        assert "raven provider test" not in out, category
        assert "raven onboard" not in out, category
        assert expected in out, f"{category}: missing apt hint in {out!r}"

    assert agent_commands._print_llm_error("Error calling LLM (unknown): boom") == "unknown"
    out = capsys.readouterr().out
    assert "raven provider test" not in out
    assert "Fix:" not in out
    assert "Hint:" not in out


# ---------------------------------------------------------------------------
# Workspace template sync prints one summary line, not one per file, and
# the one-shot path renders a per-turn tokens/cost summary line.
# ---------------------------------------------------------------------------


def test_workspace_sync_prints_single_summary(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from raven.utils.workspace import sync_workspace_templates

    ws = tmp_path / "workspace"
    added = sync_workspace_templates(ws)
    first = capsys.readouterr()
    first_text = first.out + first.err
    assert added
    assert "Initialized workspace" in first_text
    assert first_text.count("Created") == 0

    added_again = sync_workspace_templates(ws)
    second = capsys.readouterr()
    assert added_again == []
    assert (second.out + second.err).strip() == ""

    (ws / added[0]).unlink()
    re_added = sync_workspace_templates(ws)
    third = capsys.readouterr()
    assert len(re_added) == 1
    assert "(1 file)" in (third.out + third.err)


def test_workspace_sync_debug_detail_lifts_with_raven_logging(tmp_path: Path) -> None:
    """The module-level logger.disable in helpers yields to a later
    logger.enable('raven'): loguru drops descendant rules whenever a parent
    rule is set, so callers that enable logging before syncing get the
    per-file detail. Freezes the behavior the helpers comment relies on."""
    from loguru import logger

    from raven.utils.workspace import sync_workspace_templates

    records: list[str] = []
    sink_id = logger.add(lambda m: records.append(str(m)), level="DEBUG")
    try:
        logger.enable("raven")
        sync_workspace_templates(tmp_path / "ws", silent=True)
    finally:
        logger.remove(sink_id)
    assert any("workspace sync: wrote" in m for m in records)


def _invoke_agent_with_usage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, turn_summary_off: bool = False):
    """Run ``agent -m`` with a stub AgentLoop that reports LLM usage through
    the TokenWise after-hook, mirroring how the real loop feeds UsageTracker."""
    from raven.config.loader import save_config
    from raven.config.schema import Config
    from raven.contracts.token_strategy import UsageSnapshot
    from raven.spine import Text, TurnOutcome, Usage
    from raven.token_wise.registry import StrategyRegistry

    cfg = Config()
    cfg.providers.openrouter.api_key = "stub-test-key"
    if turn_summary_off:
        cfg.cli.turn_summary = False
    save_config(cfg)

    class _StubSubagents:
        def set_submit(self, _submit) -> None:
            pass

        def get_running_count(self) -> int:
            return 0

    class _StubAgentLoop:
        def __init__(self, **kwargs):
            self.channels_config = kwargs.get("channels_config")
            self.backend = getattr(kwargs.get("engine"), "backend", None)
            self.subagents = _StubSubagents()
            self.context = SimpleNamespace(skills=SimpleNamespace(stop_file_watcher=lambda: None))
            self.strategies = StrategyRegistry([])

        def configure_personalization(self, *_args) -> None:
            pass

        async def run_turn(self, req, emit, drain, *, stream, **_kw) -> TurnOutcome:
            await self.strategies.after_llm_call(
                {"content": "stub"},
                UsageSnapshot(
                    model="stub-model",
                    input_tokens=1200,
                    output_tokens=340,
                    cost_usd=0.004,
                    session_key=req.conversation,
                ),
            )
            await emit(Text(content="stub-response", source=req.source))
            return TurnOutcome(usage=Usage(1200, 340, 1540), explicit_reply=True)

        async def await_pending_extractions(self, **_kw) -> None:
            pass

        async def close_mcp(self) -> None:
            pass

    monkeypatch.setattr("raven.cli.agent_commands.make_provider", lambda _: object())
    monkeypatch.setattr("raven.agent.loop.AgentLoop", _StubAgentLoop)
    monkeypatch.setattr("raven.cli.agent_commands._wait_for_background_work", _skip_background_grace)
    monkeypatch.setattr("raven.core.plugin_stack.maybe_build_memory_backend", lambda *a, **k: None)
    monkeypatch.setattr("raven.core.plugin_stack.build_plugin_tools", lambda *a, **k: [])
    return runner.invoke(app, ["agent", "-m", "hi", "-w", str(tmp_path / "ws")])


def test_turn_summary_line_present(tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r = _invoke_agent_with_usage(monkeypatch, tmp_path)
    assert re.search(r"\d[\d.,k]*\s*(in|tokens)", r.output)


def test_turn_summary_respects_config_off(tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r = _invoke_agent_with_usage(monkeypatch, tmp_path, turn_summary_off=True)
    assert not re.search(r"\d[\d.,k]*\s*(in|tokens)", r.output)


def test_one_shot_teardown_stops_the_skill_file_watcher() -> None:
    """The one-shot teardown must stop the skill watcher before exit.

    The loop's ``ContextBuilder`` starts ``SkillFileWatcher``, a daemon thread
    parked inside ``watchfiles``' Rust ``watch()``. Nothing here stopped it, so
    ``Py_FinalizeEx`` tore the interpreter down under that native call:
    measured 2026-09-18, a one-shot that rendered its whole turn and its own
    teardown still exited 139.

    This command used to carry its own ``os._exit(0)`` for that hazard. It was
    traded for a hard-exit gate in ``raven.cli.commands.run``, and that gate has
    since been removed, so the exit is an ordinary one again and the thread has
    to actually be stopped.

    The teardown is nested in the command with no import seam, so this pins the
    call in the source.
    """
    import inspect

    from raven.cli import agent_commands

    src = inspect.getsource(agent_commands.register)
    teardown = src.split("finally:", 1)[1]
    assert "stop_file_watcher()" in teardown


def test_agent_help_shows_the_message_file_and_permission_mode_flags() -> None:
    r = runner.invoke(app, ["agent", "--help"])
    assert r.exit_code == 0
    assert "--message-file" in r.stdout
    assert "--permission-mode" in r.stdout


def test_message_file_is_read_instead_of_argv(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unattended driver passes the prompt in a file: it must reach the turn.

    The point of the flag is that the prompt is NOT in this process's argv,
    where every other process in the sandbox can read it.
    """
    ws = tmp_path / "chanwork"
    ws.mkdir()
    prompt = tmp_path / "prompt.md"
    prompt.write_text("judge the gates and write the report\n", encoding="utf-8")

    r, captured = _invoke_agent_capturing_session(monkeypatch, ws, [], message_args=["--message-file", str(prompt)])
    assert r.exit_code == 0, r.stdout
    assert "judge the gates" in captured["text"]


def test_message_and_message_file_are_mutually_exclusive(tmp_config: Path, tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("hi\n", encoding="utf-8")
    r = runner.invoke(app, ["agent", "-m", "hi", "--message-file", str(prompt)])
    assert r.exit_code != 0
    assert "mutually exclusive" in r.stdout


def test_an_empty_message_file_is_a_usage_error(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("   \n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    r = runner.invoke(app, ["agent", "--message-file", prompt.name])
    assert r.exit_code != 0
    assert "is empty" in r.stdout


def test_a_missing_message_file_is_a_usage_error(tmp_config: Path, tmp_path: Path) -> None:
    r = runner.invoke(app, ["agent", "--message-file", str(tmp_path / "nope.md")])
    assert r.exit_code != 0
    assert "--message-file" in r.stdout


def test_permission_mode_binds_the_mode_to_this_turns_session(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--permission-mode full`` is how an unattended run says it has no reader."""
    from raven.permissions import session_mode

    ws = tmp_path / "chanwork"
    ws.mkdir()
    r, captured = _invoke_agent_capturing_session(monkeypatch, ws, ["--permission-mode", "full"])
    assert r.exit_code == 0, r.stdout
    assert session_mode(captured["session_id"]) == "full"


def test_an_unknown_permission_mode_names_the_ones_that_exist(tmp_config: Path) -> None:
    r = runner.invoke(app, ["agent", "-m", "hi", "--permission-mode", "yolo"])
    assert r.exit_code != 0
    assert "ask" in r.stdout and "full" in r.stdout


def test_a_plain_reply_is_not_rewrapped_by_the_console(capsys: pytest.CaptureFixture) -> None:
    """A driver parses what the one-shot printed, so the console adds no newlines.

    Hard-wrapping at the terminal width lands a line break inside a JSON string
    literal, and the reply the caller has to parse stops being JSON.
    """
    from raven.cli.agent_commands import _print_agent_response

    line = '{"text": "' + "word " * 60 + '"}'
    _print_agent_response(line, render_markdown=False)
    printed = capsys.readouterr().out
    assert line in printed


def test_a_one_shot_whose_mutations_were_refused_says_so_and_exits_3(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Observed: an unattended ``-m`` under the ask tier had every write, spawn
    and mutating exec refused, was told to carry on without them, and exited 0
    with nothing on screen to say so. A driver reading the status code could not
    tell that run from one that did the work."""
    from raven.permissions.turn import note_refusal

    ws = tmp_path / "chanwork"
    ws.mkdir()
    path = tmp_path / "result.json"

    def refuse_twice() -> None:
        reason = "This call requires user approval (ask tier), but this turn is not interactive"
        note_refusal("write_file", "write_file path=report.md", reason, "unattended")
        note_refusal("write_file", "write_file path=report.md", "denied earlier", "denied_earlier")

    r, _ = _invoke_agent_capturing_session(monkeypatch, ws, ["--result-json", str(path)], during_turn=refuse_twice)

    assert r.exit_code == 3, r.stdout
    assert "stub-response" in r.stdout
    # One action, reported once, however many times the model repeated it.
    assert "1 action(s) were refused" in r.stdout
    assert "write_file path=report.md" in r.stdout
    assert "--permission-mode full" in r.stdout
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["error_category"]) == ("completed", 3, "actions_refused")


def test_a_one_shot_refused_only_by_a_deny_rule_reports_it_and_exits_0(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deny rule is the operator's own policy doing what it was set to do:
    worth saying, not a failed run, and no advice to widen permissions."""
    from raven.permissions.turn import note_refusal

    ws = tmp_path / "chanwork"
    ws.mkdir()

    def deny() -> None:
        note_refusal("exec", "git push origin main", "blocked by a deny rule", "user_deny")

    r, _ = _invoke_agent_capturing_session(monkeypatch, ws, [], during_turn=deny)

    assert r.exit_code == 0, r.stdout
    assert "1 action(s) were refused" in r.stdout
    assert "git push origin main" in r.stdout
    assert "--permission-mode" not in r.stdout


def test_a_one_shot_whose_questions_went_unanswered_says_so_and_exits_0(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A question nobody could answer used to vanish into the model's context.
    The run still succeeded: the model was told to continue."""
    from raven.permissions.turn import note_unanswered

    ws = tmp_path / "chanwork"
    ws.mkdir()

    def ask_twice() -> None:
        note_unanswered("Which base branch?")
        note_unanswered("Which base branch?")

    r, _ = _invoke_agent_capturing_session(monkeypatch, ws, [], during_turn=ask_twice)
    plain = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout)

    assert r.exit_code == 0, plain
    assert "stub-response" in plain
    assert "1 question(s) went unanswered" in plain
    assert plain.count("Which base branch?") == 1
    assert "best judgment" in plain
    assert "were refused" not in plain
    assert "--permission-mode" not in plain


def test_a_one_shot_with_nothing_refused_prints_no_report(
    tmp_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "chanwork"
    ws.mkdir()
    r, _ = _invoke_agent_capturing_session(monkeypatch, ws, [])
    assert r.exit_code == 0, r.stdout
    assert "were refused" not in r.stdout


@pytest.mark.parametrize(
    ("category", "code"),
    [
        ("billing", 11),
        ("rate_limit", 12),
        ("network", 12),
        ("server", 12),
        ("model_unavailable", 13),
        ("context_overflow", 14),
        ("thinking_only", 1),
    ],
)
def test_result_json_distinguishes_turn_failures(tmp_config, tmp_path, monkeypatch, category, code):
    from raven.spine import AnswerlessTurnError

    path = tmp_path / "result.json"

    def fail():
        raise AnswerlessTurnError("provider diagnostics", failure=category, iterations=4)

    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        during_turn=fail,
    )
    assert result.exit_code == code, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["error_category"], record["iterations"]) == ("error", category, 4)
    assert record["schema_version"] == 1
    assert "provider diagnostics" not in path.read_text(encoding="utf-8")


def test_result_json_identifies_wall_clock_wrap_up(tmp_config, tmp_path, monkeypatch):
    path = tmp_path / "result.json"
    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        turn_fields={"status": "interrupted", "stopped_by": "wall_clock", "iterations": 7, "model": "test-model"},
    )
    assert result.exit_code == 0, result.output
    assert "stub-response" in result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["stopped_by"], record["iterations"]) == ("interrupted", "wall_clock", 7)
    assert record["model"] == "test-model"
    assert record["elapsed_ms"] >= 0


def test_one_shot_hard_budget_reports_a_gradeable_timeout(tmp_config, tmp_path, monkeypatch):
    import time

    from raven.agent import turn_clock
    from raven.token_wise import usage_context

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 30, now + 60, now + 65)
    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, budget.encode())
    monkeypatch.setenv(turn_clock.ONE_SHOT_USAGE_DIR_ENV, str(tmp_path / "usage"))
    seen = []
    path = tmp_path / "result.json"

    def observe():
        seen.append((turn_clock.one_shot_budget(), usage_context.telemetry_dir()))

    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        during_turn=observe,
        turn_fields={"status": "interrupted", "stopped_by": "wall_clock"},
    )
    assert result.exit_code == 124, result.output
    assert seen == [(budget, str(tmp_path / "usage"))]
    assert "stub-response" in result.output
    assert json.loads(path.read_text(encoding="utf-8"))["exit_code"] == 124
    assert turn_clock.one_shot_budget() is None


def test_a_one_shot_deadline_keeps_a_refusal_gradeable(tmp_config, tmp_path, monkeypatch):
    """A deadline stop and an unattended refusal can both be true.

    The exit code still says the clock ended the turn, but the category has to
    keep the refusal: a verifier grading on ``can_grade()`` otherwise sees a
    plain timeout and loses the one signal that says nothing was done."""
    import time

    from raven.agent import turn_clock
    from raven.cli._agent_result import AgentResult
    from raven.permissions.turn import note_refusal

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 30, now + 60, now + 65)
    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, budget.encode())
    path = tmp_path / "result.json"

    def refuse() -> None:
        reason = "This call requires user approval (ask tier), but this turn is not interactive"
        note_refusal("write_file", "write_file path=report.md", reason, "unattended")

    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        during_turn=refuse,
        turn_fields={"status": "interrupted", "stopped_by": "wall_clock"},
    )

    assert result.exit_code == 124, result.output
    record = AgentResult.model_validate_json(path.read_text(encoding="utf-8"))
    assert (record.status, record.stopped_by, record.exit_code) == ("interrupted", "wall_clock", 124)
    assert record.error_category == "actions_refused"
    assert record.can_grade()


def test_the_provisional_result_carries_the_refusal_before_teardown(tmp_config, tmp_path, monkeypatch):
    """The launcher can kill the child during shutdown.

    The result filed before teardown is the only one a hard kill leaves behind,
    so it has to carry the refusal the deadline stopped on. The cleanup hook
    reads that file and aborts the run before the final write."""
    import time

    from raven.agent import turn_clock
    from raven.cli import agent_commands
    from raven.permissions.turn import note_refusal

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 30, now + 60, now + 65)
    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, budget.encode())
    path = tmp_path / "result.json"
    filed: list[dict] = []

    async def stop_before_teardown(*_args, **_kwargs):
        filed.append(json.loads(path.read_text(encoding="utf-8")))
        raise SystemExit(99)

    monkeypatch.setattr(agent_commands, "_finish_background_work", stop_before_teardown)

    def refuse() -> None:
        reason = "This call requires user approval (ask tier), but this turn is not interactive"
        note_refusal("write_file", "write_file path=report.md", reason, "unattended")

    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        during_turn=refuse,
        turn_fields={"status": "interrupted", "stopped_by": "wall_clock"},
    )

    assert result.exit_code == 99, result.output
    assert filed, "the cleanup hook must run after the first checkpoint"
    record = filed[0]
    assert (record["status"], record["stopped_by"], record["exit_code"]) == ("interrupted", "wall_clock", 124)
    assert record["error_category"] == "actions_refused"


def test_malformed_one_shot_budget_fails_before_starting_the_agent(tmp_config, tmp_path, monkeypatch):
    from raven.agent import turn_clock

    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, "[100,99,101]")
    path = tmp_path / "result.json"
    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        during_turn=lambda: pytest.fail("The agent started without a usable deadline"),
    )
    assert result.exit_code == 15, result.output
    assert json.loads(path.read_text())["error_category"] == "configuration"


@pytest.mark.asyncio
async def test_deadline_reaps_only_background_commands_owned_by_the_current_execution(monkeypatch):
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands
    from raven.spine import TurnOutcome, Usage
    from raven.spine.turn import TurnReport

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)
    seen = []

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(session_key, *, execution_id=None):
        assert session_key == "cli:session"
        if execution_id is None:
            return []
        assert execution_id == "this-run"
        return [{"task_id": "current-command"}]

    def reap(task_id, *, force, data):
        seen.append((task_id, force))

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)
    monkeypatch.setattr(background_exec, "reap", reap)

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    saved = []
    outcome = await agent_commands._settle_one_shot_outcome(
        SimpleNamespace(subagents=None),
        Scheduler(),
        "cli:session",
        TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=True),
        budget,
        TurnReport("this-run"),
        saved.append,
    )
    assert seen == [("current-command", True)]
    assert [item.status for item in saved] == ["completed", "interrupted"]
    assert saved[-1] is outcome
    assert (outcome.status, outcome.stopped_by) == ("interrupted", "wall_clock")


@pytest.mark.asyncio
async def test_the_one_shot_result_is_filed_before_the_background_cleanup(monkeypatch):
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.cli import agent_commands
    from raven.spine import TurnOutcome, Usage
    from raven.spine.turn import TurnReport

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)

    async def fail(*args, **kwargs):
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(agent_commands, "_finish_background_work", fail)
    saved = []
    outcome = await agent_commands._settle_one_shot_outcome(
        SimpleNamespace(subagents=None),
        None,
        "cli:session",
        TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=True),
        budget,
        TurnReport("this-run"),
        saved.append,
    )
    assert [item.status for item in saved] == ["completed"]
    assert outcome is not None and outcome.status == "completed"


@pytest.mark.asyncio
async def test_a_deadline_stops_a_follow_up_turn_that_outlived_the_subagent_count(monkeypatch):
    """An idle background record set and no running sub-agent do not mean the
    lane is idle: a sub-agent's completion submits its follow-up turn after the
    count drops, and the hard deadline has to stop that turn instead of leaving
    teardown to cancel it unobserved."""
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(*args, **kwargs):
        return []

    cancelled = []

    class Scheduler:
        def has_inflight(self, lane):
            return lane == "cli:direct"

        def is_busy(self, lane):
            return lane == "cli:direct"

        def cancel_conversation(self, lane):
            cancelled.append(lane)
            return 1

    class Subagents:
        def get_running_count(self):
            return 0

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)

    stopped = await agent_commands._finish_background_work(
        SimpleNamespace(subagents=Subagents()),
        Scheduler(),
        "cli:session",
        budget=budget,
        execution_id="this-run",
    )

    assert stopped is True
    assert set(cancelled) == {"cli:session", "cli:direct"}


@pytest.mark.asyncio
async def test_a_deadline_reaps_a_follow_up_turns_command_after_the_lanes_are_idle(monkeypatch):
    """A follow-up turn carries no report, so the command it starts is recorded
    with no execution id and the execution-scoped reap misses it. The lane check
    stops that turn only, and an idle lane must not leave the detached command to
    outlive the launcher's kill at the deadline."""
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)
    reaped = []

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(session_key, *, execution_id=None):
        assert session_key == "cli:session"
        if execution_id is None:
            return [{"task_id": "follow-up-command", "execution_id": None}]
        return []

    def reap(task_id, *, force, data):
        reaped.append((task_id, force))

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)
    monkeypatch.setattr(background_exec, "reap", reap)

    stopped = await agent_commands._finish_background_work(
        SimpleNamespace(subagents=None),
        Scheduler(),
        "cli:session",
        budget=budget,
        execution_id="this-run",
    )

    assert reaped == [("follow-up-command", True)]
    # The answer this turn filed is untouched: the command belonged to a turn
    # that already ended, so killing it does not relabel the run.
    assert stopped is False


@pytest.mark.asyncio
async def test_a_normal_exit_reaps_a_follow_up_turns_command(monkeypatch):
    """The wait returning on its own must still reap a follow-up command.

    The production wait returns as soon as the lanes are idle, which is before
    the deadline when a follow-up turn already ended. Its detached command is
    invisible to the execution-scoped wait and must not be left to the atexit
    reaper alone: a shutdown that outlives the launcher's hard kill would leave
    it running.
    """
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now + 60, now + 120, now + 125)
    reaped = []

    async def wait(*args, **kwargs):
        return None

    async def live(session_key, *, execution_id=None):
        assert session_key == "cli:session"
        if execution_id is None:
            return [{"task_id": "follow-up-command", "execution_id": None}]
        return []

    def reap(task_id, *, force, data):
        reaped.append((task_id, force))

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)
    monkeypatch.setattr(background_exec, "reap", reap)

    stopped = await agent_commands._finish_background_work(
        SimpleNamespace(subagents=None),
        Scheduler(),
        "cli:session",
        budget=budget,
        execution_id="this-run",
    )

    assert reaped == [("follow-up-command", True)]
    assert stopped is False


@pytest.mark.asyncio
async def test_a_deadline_cancels_running_subagents_and_reports_the_stop(monkeypatch):
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)
    cancelled = []

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(*args, **kwargs):
        return []

    class Subagents:
        def get_running_count(self):
            return 1

        async def cancel_by_session(self, session_key, *, reason):
            cancelled.append((session_key, reason))
            return 1

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)

    stopped = await agent_commands._finish_background_work(
        SimpleNamespace(subagents=Subagents()),
        Scheduler(),
        "cli:session",
        budget=budget,
        execution_id="this-run",
    )

    assert stopped is True
    assert cancelled == [("cli:session", "the one-shot deadline was reached")]


@pytest.mark.asyncio
async def test_a_subagent_cancelled_at_the_deadline_relabels_a_completed_outcome(monkeypatch):
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands
    from raven.spine import TurnOutcome, Usage
    from raven.spine.turn import TurnReport

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)
    cancelled = []

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(*args, **kwargs):
        return []

    class Subagents:
        def get_running_count(self):
            return 1

        async def cancel_by_session(self, session_key, *, reason):
            cancelled.append((session_key, reason))
            return 1

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)

    saved = []
    outcome = await agent_commands._settle_one_shot_outcome(
        SimpleNamespace(subagents=Subagents()),
        Scheduler(),
        "cli:session",
        TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=True),
        budget,
        TurnReport("this-run"),
        saved.append,
    )

    assert cancelled == [("cli:session", "the one-shot deadline was reached")]
    assert [item.status for item in saved] == ["completed", "interrupted"]
    assert saved[-1] is outcome
    assert (outcome.status, outcome.stopped_by) == ("interrupted", "wall_clock")


@pytest.mark.asyncio
async def test_a_cleanup_fault_after_the_reap_keeps_the_stop_it_observed(monkeypatch):
    """The reap that found the command is the stop. A later stage failing must
    not report that run as completed: the deadline did cut work off, and an
    exit-0 record would tell a verifier the opposite."""
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands
    from raven.spine import TurnOutcome, Usage
    from raven.spine.turn import TurnReport

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(session_key, *, execution_id=None):
        return [] if execution_id is None else [{"task_id": "current-command"}]

    def reap(task_id, *, force, data):
        return True

    class Subagents:
        def get_running_count(self):
            return 1

        async def cancel_by_session(self, session_key, *, reason):
            raise RuntimeError("the cancel faulted")

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)
    monkeypatch.setattr(background_exec, "reap", reap)

    saved = []
    outcome = await agent_commands._settle_one_shot_outcome(
        SimpleNamespace(subagents=Subagents()),
        Scheduler(),
        "cli:session",
        TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=True),
        budget,
        TurnReport("this-run"),
        saved.append,
    )

    assert [item.status for item in saved] == ["completed", "interrupted"]
    assert (outcome.status, outcome.stopped_by) == ("interrupted", "wall_clock")


@pytest.mark.asyncio
async def test_a_scan_fault_after_the_expired_wait_keeps_the_deadline_stop(monkeypatch):
    """The wait expired, so work was still running at the deadline.

    A failing record scan cannot prove there was none; reporting the run as
    completed would tell a verifier the deadline interrupted nothing.
    """
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands
    from raven.spine import TurnOutcome, Usage
    from raven.spine.turn import TurnReport

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(*args, **kwargs):
        raise RuntimeError("the record scan failed")

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)

    saved = []
    outcome = await agent_commands._settle_one_shot_outcome(
        SimpleNamespace(subagents=None),
        Scheduler(),
        "cli:session",
        TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=True),
        budget,
        TurnReport("this-run"),
        saved.append,
    )

    assert [item.status for item in saved] == ["completed", "interrupted"]
    assert (outcome.status, outcome.stopped_by) == ("interrupted", "wall_clock")


@pytest.mark.asyncio
async def test_a_cancel_fault_after_the_empty_scan_keeps_the_deadline_stop(monkeypatch):
    """The running count proved a sub-agent was still running at the deadline.

    The command scan found nothing, so the stop was not recorded before the
    cancel raised. A cleanup that faults cannot prove the deadline cut no work,
    and reporting the run as completed would tell a verifier the opposite.
    """
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands
    from raven.spine import TurnOutcome, Usage
    from raven.spine.turn import TurnReport

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(*args, **kwargs):
        return []

    class Subagents:
        def get_running_count(self):
            return 1

        async def cancel_by_session(self, session_key, *, reason):
            raise RuntimeError("the cancel faulted")

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)

    saved = []
    outcome = await agent_commands._settle_one_shot_outcome(
        SimpleNamespace(subagents=Subagents()),
        Scheduler(),
        "cli:session",
        TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=True),
        budget,
        TurnReport("this-run"),
        saved.append,
    )

    assert [item.status for item in saved] == ["completed", "interrupted"]
    assert (outcome.status, outcome.stopped_by) == ("interrupted", "wall_clock")


@pytest.mark.asyncio
async def test_a_subagent_cancel_past_the_report_deadline_still_stops(monkeypatch):
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 3, now - 2, now - 1)
    cancelled = []

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(*args, **kwargs):
        return []

    class Subagents:
        def get_running_count(self):
            return 1

        async def cancel_by_session(self, session_key, *, reason):
            cancelled.append((session_key, reason))
            await asyncio.Future()

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)

    stopped = await asyncio.wait_for(
        agent_commands._finish_background_work(
            SimpleNamespace(subagents=Subagents()),
            Scheduler(),
            "cli:session",
            budget=budget,
            execution_id="this-run",
        ),
        timeout=1,
    )

    assert stopped is True
    assert cancelled == [("cli:session", "the one-shot deadline was reached")]


@pytest.mark.asyncio
async def test_a_subagent_that_finished_before_the_cancel_leaves_the_outcome_completed(monkeypatch):
    """The running count is read before the cancel, so it can name a sub-agent
    that finished in between. A cancel that stopped nothing must not relabel
    the turn: the deadline interrupted no work."""
    import asyncio
    import time
    from types import SimpleNamespace

    from raven.agent import turn_clock
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands
    from raven.spine import TurnOutcome, Usage
    from raven.spine.turn import TurnReport

    now = time.monotonic()
    budget = turn_clock.OneShotBudget(now - 2, now - 1, now + 1)
    cancelled = []

    async def wait(*args, **kwargs):
        await asyncio.Future()

    async def live(*args, **kwargs):
        return []

    class Subagents:
        def get_running_count(self):
            return 1

        async def cancel_by_session(self, session_key, *, reason):
            cancelled.append((session_key, reason))
            return 0

    class Scheduler:
        def has_inflight(self, lane):
            return False

        def is_busy(self, lane):
            return False

        def cancel_conversation(self, lane):
            raise AssertionError("no lane is busy; the scheduler must not be asked to cancel one")

    monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait)
    monkeypatch.setattr(background_exec, "live_records", live)

    saved = []
    outcome = await agent_commands._settle_one_shot_outcome(
        SimpleNamespace(subagents=Subagents()),
        Scheduler(),
        "cli:session",
        TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=True),
        budget,
        TurnReport("this-run"),
        saved.append,
    )

    assert cancelled == [("cli:session", "the one-shot deadline was reached")]
    assert [item.status for item in saved] == ["completed", "completed"]
    assert (outcome.status, outcome.stopped_by) == ("completed", None)


def test_a_cleanup_failure_keeps_the_exit_code_aligned_with_the_filed_result(tmp_config, tmp_path, monkeypatch):
    """The launcher reads a child result only when its exit_code matches the
    process return code. A cleanup fault after the checkpoint must therefore
    leave both at 0 rather than fail the process and discard the answer."""
    import time

    from raven.agent import turn_clock
    from raven.cli import agent_commands

    now = time.monotonic()
    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, turn_clock.OneShotBudget(now - 2, now - 1, now + 1).encode())

    async def fail(*args, **kwargs):
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(agent_commands, "_finish_background_work", fail)
    path = tmp_path / "result.json"

    result, _ = _invoke_agent_capturing_session(monkeypatch, tmp_path, ["--result-json", str(path)])

    assert result.exit_code == 0, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"]) == ("completed", 0)


def test_a_teardown_failure_after_the_checkpoint_keeps_the_filed_result(tmp_config, tmp_path, monkeypatch):
    """A shutdown step that raises after the checkpoint must not fail the
    process: the launcher reads the filed result only when the exit code
    matches, and the committed answer still has to print."""
    import time

    from raven.agent import turn_clock
    from raven.spine.delivery import DeliveryHub

    now = time.monotonic()
    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, turn_clock.OneShotBudget(now + 30, now + 60, now + 65).encode())

    async def fail_aclose(self):
        raise RuntimeError("teardown failed")

    monkeypatch.setattr(DeliveryHub, "aclose", fail_aclose)
    path = tmp_path / "result.json"

    result, _ = _invoke_agent_capturing_session(monkeypatch, tmp_path, ["--result-json", str(path)])

    assert result.exit_code == 0, result.output
    assert "stub-response" in result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"]) == ("completed", 0)


def test_a_shutdown_fault_still_reports_an_unattended_refusal(tmp_config, tmp_path, monkeypatch):
    """teardown hands its refusals over only after the scheduler shuts down.

    A fault in that step skips the hand-over, and the final write must not read
    the empty copy: that replaced a refused run with a clean one. The filed
    result is what makes the fault survivable here, so this is a timed run.
    """
    import time

    from raven.agent import turn_clock
    from raven.permissions.turn import note_refusal
    from raven.spine.scheduler import Scheduler

    now = time.monotonic()
    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, turn_clock.OneShotBudget(now + 30, now + 60, now + 65).encode())

    async def fail_shutdown(self, grace):
        raise RuntimeError("shutdown failed")

    monkeypatch.setattr(Scheduler, "shutdown", fail_shutdown)
    path = tmp_path / "result.json"

    def refuse() -> None:
        reason = "This call requires user approval (ask tier), but this turn is not interactive"
        note_refusal("write_file", "write_file path=report.md", reason, "unattended")

    result, _ = _invoke_agent_capturing_session(monkeypatch, tmp_path, ["--result-json", str(path)], during_turn=refuse)

    assert result.exit_code == 3, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["error_category"], record["exit_code"]) == ("completed", "actions_refused", 3)


def test_an_untimed_shutdown_fault_still_fails_the_run(tmp_config, tmp_path, monkeypatch):
    """With no result filed there is nothing to protect from a shutdown fault.

    An untimed run writes its result after the shutdown, so swallowing the
    failure would report a clean exit for a run that never filed one; the fault
    has to reach the caller instead.
    """
    from raven.spine.scheduler import Scheduler

    async def fail_shutdown(self, grace):
        raise RuntimeError("shutdown failed")

    monkeypatch.setattr(Scheduler, "shutdown", fail_shutdown)

    result, _ = _invoke_agent_capturing_session(monkeypatch, tmp_path, [])

    assert isinstance(result.exception, RuntimeError), result.output
    assert result.exit_code == 1, result.output


@pytest.mark.parametrize(("with_result", "filed"), [(False, False), (True, True)])
def test_a_budget_alone_does_not_mean_a_result_was_filed(tmp_config, tmp_path, monkeypatch, with_result, filed):
    """The launcher sets the one-shot budget from ``--timeout`` alone.

    A run without ``--result-json`` writes nothing, so reading the budget as a
    filed result would swallow a shutdown fault and report a clean exit for a
    run whose teardown failed.
    """
    import time

    from raven.agent import turn_clock
    from raven.cli import agent_commands

    now = time.monotonic()
    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, turn_clock.OneShotBudget(now + 30, now + 60, now + 65).encode())
    seen: list[bool] = []

    async def observe(*_args, **kwargs):
        seen.append(kwargs["result_filed"])
        raise SystemExit(99)

    monkeypatch.setattr(agent_commands, "_shutdown_after_one_shot", observe)
    args = ["--result-json", str(tmp_path / "result.json")] if with_result else []

    result, _ = _invoke_agent_capturing_session(monkeypatch, tmp_path, args)

    assert result.exit_code == 99, result.output
    assert seen == [filed]


def test_a_shutdown_fault_keeps_a_deadline_refusal_gradeable(tmp_config, tmp_path, monkeypatch):
    """A deadline stop that also refused a call must survive a shutdown fault.

    The provisional result already carries the refusal; the final write must not
    drop it and turn a gradeable ``124`` into a plain timeout.
    """
    import time

    from raven.agent import turn_clock
    from raven.cli._agent_result import AgentResult
    from raven.permissions.turn import note_refusal
    from raven.spine.scheduler import Scheduler

    now = time.monotonic()
    monkeypatch.setenv(turn_clock.ONE_SHOT_BUDGET_ENV, turn_clock.OneShotBudget(now + 30, now + 60, now + 65).encode())

    async def fail_shutdown(self, grace):
        raise RuntimeError("shutdown failed")

    monkeypatch.setattr(Scheduler, "shutdown", fail_shutdown)
    path = tmp_path / "result.json"

    def refuse() -> None:
        reason = "This call requires user approval (ask tier), but this turn is not interactive"
        note_refusal("write_file", "write_file path=report.md", reason, "unattended")

    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        during_turn=refuse,
        turn_fields={"status": "interrupted", "stopped_by": "wall_clock"},
    )

    assert result.exit_code == 124, result.output
    record = AgentResult.model_validate_json(path.read_text(encoding="utf-8"))
    assert (record.status, record.stopped_by, record.error_category) == ("interrupted", "wall_clock", "actions_refused")
    assert record.can_grade()


def test_usage_dir_refuses_a_config_that_records_no_usage(tmp_config, tmp_path, monkeypatch):
    """``--usage-dir`` promises a usage file, and a config with tracking off writes none.

    Failing beats naming a directory that stays empty.
    """
    import raven.config.raven as raven_config_module
    from raven.agent import turn_clock

    real_loader = raven_config_module.load_raven_config

    def load_without_tracking(*args, **kwargs):
        loaded = real_loader(*args, **kwargs)
        loaded.token_wise.usage_tracking = False
        return loaded

    monkeypatch.setattr(raven_config_module, "load_raven_config", load_without_tracking)
    monkeypatch.setenv(turn_clock.ONE_SHOT_USAGE_DIR_ENV, str(tmp_path / "usage"))
    path = tmp_path / "result.json"

    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        during_turn=lambda: pytest.fail("The agent started without a tracker to record"),
    )

    assert result.exit_code == 15, result.output
    assert json.loads(path.read_text(encoding="utf-8"))["error_category"] == "configuration"


def test_result_json_keeps_failure_class_after_a_salvaged_reply(tmp_config, tmp_path, monkeypatch):
    path = tmp_path / "result.json"
    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--result-json", str(path)],
        turn_fields={"status": "error", "failure": "billing", "iterations": 4},
    )
    assert result.exit_code == 11, result.output
    assert "stub-response" in result.output
    assert json.loads(path.read_text(encoding="utf-8"))["error_category"] == "billing"


@pytest.mark.parametrize(
    ("primary_failure", "follow_up_failures", "expected_code", "expected_category"),
    [
        (None, ("auth", "empty"), 10, "auth"),
        (None, ("empty", "auth"), 10, "auth"),
        (None, ("salvaged_auth", "empty"), 10, "auth"),
        (None, ("empty",), 0, None),
        (None, ("empty", "truncated"), 0, None),
        ("empty", ("auth",), 10, "auth"),
        ("auth", ("empty",), 10, "auth"),
    ],
)
def test_result_json_keeps_failures_that_prevent_grading(
    tmp_config, tmp_path, monkeypatch, primary_failure, follow_up_failures, expected_code, expected_category
):
    from raven.cli import _one_shot_spine, agent_commands
    from raven.spine import AnswerlessTurnError, ChatType, Origin, Source, TurnRequest

    build_spine = _one_shot_spine.build_one_shot_spine
    path = tmp_path / "result.json"
    handles = []
    failures = iter(follow_up_failures)
    scheduler = None
    turn_fields = {}

    async def wait_for_follow_ups(*_args):
        for handle in handles:
            await handle.result()

    def capture_scheduler(*args, **kwargs):
        nonlocal scheduler
        scheduler, hub, teardown = build_spine(*args, **kwargs)
        monkeypatch.setattr(agent_commands, "_wait_for_background_work", wait_for_follow_ups)
        return scheduler, hub, teardown

    def run_turn():
        if handles:
            failure = next(failures)
            if failure == "salvaged_auth":
                turn_fields.update(status="error", failure="auth")
                return
            raise AnswerlessTurnError("follow-up failed", failure=failure)
        assert scheduler is not None
        source = Source(channel="cli", chat_id="direct", sender_id="subagent", chat_type=ChatType.DM)
        for _ in follow_up_failures:
            handles.append(
                scheduler.submit(
                    TurnRequest(origin=Origin.SUBAGENT, source=source, text="follow-up", conversation="cli:direct")
                )
            )
        if primary_failure:
            raise AnswerlessTurnError("primary turn failed", failure=primary_failure)

    monkeypatch.setattr(_one_shot_spine, "build_one_shot_spine", capture_scheduler)
    result, _ = _invoke_agent_capturing_session(
        monkeypatch,
        tmp_path,
        ["--session", "cli:direct", "--result-json", str(path)],
        during_turn=run_turn,
        turn_fields=turn_fields,
    )

    assert next(failures, None) is None
    assert result.exit_code == expected_code, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["exit_code"], record["error_category"]) == (expected_code, expected_category)


def test_agent_reply_cannot_set_a_provider_failure_code(tmp_config, tmp_path, monkeypatch):
    path = tmp_path / "result.json"
    reply = "Error calling LLM (auth): sample error text"
    result, _ = _invoke_agent_capturing_session(
        monkeypatch, tmp_path, ["--no-markdown", "--result-json", str(path)], reply=reply
    )
    assert result.exit_code == 0, result.output
    assert reply in result.output
    assert json.loads(path.read_text(encoding="utf-8"))["error_category"] is None


def test_result_json_reports_missing_provider_credentials(tmp_config, tmp_path, monkeypatch):
    from raven.providers.errors import MissingCredentialsError

    def no_key(_config):
        raise MissingCredentialsError("Missing provider key", provider="custom")

    monkeypatch.setattr("raven.cli.agent_commands.make_provider", no_key)
    path = tmp_path / "result.json"
    result = runner.invoke(app, ["agent", "-m", "hi", "--home", str(tmp_path), "--result-json", str(path)])
    assert result.exit_code == 10, result.output
    assert "Missing provider key" in result.output
    assert json.loads(path.read_text(encoding="utf-8"))["error_category"] == "auth"


def test_result_json_for_usage_and_configuration_errors(tmp_config, tmp_path):
    path = tmp_path / "result.json"
    for args, code, category in (
        (["--permission-mode", "invalid"], 2, "usage"),
        (["--config", str(tmp_path / "missing-config.json")], 15, "configuration"),
    ):
        result = runner.invoke(app, ["agent", "-m", "hi", "--result-json", str(path), *args])
        assert result.exit_code == code, result.output
        record = json.loads(path.read_text(encoding="utf-8"))
        assert (record["exit_code"], record["error_category"], record["usage"]) == (code, category, None)


@pytest.mark.parametrize("blocked_directory", [".", "sessions"])
def test_result_json_covers_a_file_blocking_agent_home_setup(tmp_config, tmp_path, monkeypatch, blocked_directory):
    tmp_config.write_text("{}", encoding="utf-8")
    home = tmp_path / "agent-home"
    blocked = home / blocked_directory
    blocked.parent.mkdir(exist_ok=True)
    blocked.touch()
    monkeypatch.setattr("raven.cli.agent_commands.make_provider", lambda _: object())
    path = tmp_path / "result.json"

    result = runner.invoke(app, ["agent", "-m", "hi", "--home", str(home), "--result-json", str(path)])

    assert result.exit_code == 15, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["error_category"]) == ("error", 15, "configuration")


def test_result_json_covers_a_schema_invalid_config(tmp_config, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    bad_config = tmp_path / "bad.json"
    bad_config.write_text('{"agents": {"defaults": {"max_tool_iterations": "not-a-number"}}}', encoding="utf-8")
    path = tmp_path / "result.json"

    result, _ = _invoke_agent_capturing_session(
        monkeypatch, ws, ["--config", str(bad_config), "--result-json", str(path)]
    )

    assert result.exit_code == 15, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["error_category"]) == ("error", 15, "configuration")


@pytest.mark.parametrize("config_contents", ["[]", "null", "42"])
def test_result_json_covers_a_non_object_config(tmp_config, tmp_path, config_contents):
    tmp_config.write_text(config_contents, encoding="utf-8")
    path = tmp_path / "result.json"

    result = runner.invoke(app, ["agent", "-m", "hi", "--config", str(tmp_config), "--result-json", str(path)])

    assert result.exit_code == 15, result.output
    assert "must be a JSON object" in " ".join(result.output.split())
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["error_category"]) == ("error", 15, "configuration")
    assert tmp_config.read_text(encoding="utf-8") == config_contents


@pytest.mark.parametrize("option", ["--config", "--home"])
def test_result_json_covers_an_unexpandable_setup_path(tmp_config, tmp_path, monkeypatch, option):
    tmp_config.write_text("{}", encoding="utf-8")
    unexpandable = Path("~missing-user") / "raven"
    expanduser = Path.expanduser

    def expand(path: Path) -> Path:
        if path == unexpandable:
            raise RuntimeError("Could not determine home directory.")
        return expanduser(path)

    monkeypatch.setattr(Path, "expanduser", expand)
    path = tmp_path / "result.json"

    result = runner.invoke(app, ["agent", "-m", "hi", option, str(unexpandable), "--result-json", str(path)])

    assert result.exit_code == 15, result.output
    assert "Could not determine home directory" in " ".join(result.output.split())
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["error_category"]) == ("error", 15, "configuration")


def test_result_json_covers_an_unexpandable_working_directory(tmp_config, tmp_path, monkeypatch):
    unexpandable = Path("~missing-user") / "raven"
    expanduser = Path.expanduser

    def expand(path: Path) -> Path:
        if path == unexpandable:
            raise RuntimeError("Could not determine home directory.")
        return expanduser(path)

    monkeypatch.setattr(Path, "expanduser", expand)
    path = tmp_path / "result.json"

    result, _ = _invoke_agent_capturing_session(
        monkeypatch, tmp_path / "agent-home", ["--workspace", str(unexpandable), "--result-json", str(path)]
    )

    assert result.exit_code == 2, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["error_category"]) == ("error", 2, "usage")


def test_result_json_covers_a_runtime_setup_failure(tmp_config, tmp_path, monkeypatch):
    from raven.core import runtime as runtime_module

    ws = tmp_path / "ws"
    ws.mkdir()
    path = tmp_path / "result.json"

    def broken_runtime(*_args, **_kwargs):
        raise OSError("plugin directory unreadable")

    monkeypatch.setattr(runtime_module, "build_runtime", broken_runtime)

    result, _ = _invoke_agent_capturing_session(monkeypatch, ws, ["--result-json", str(path)])

    assert result.exit_code == 15, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["status"], record["exit_code"], record["error_category"]) == ("error", 15, "configuration")


def test_an_unwritable_result_path_fails_a_successful_turn(tmp_config, tmp_path, monkeypatch):
    path = tmp_path / "existing-directory"
    path.mkdir()
    result, _ = _invoke_agent_capturing_session(monkeypatch, tmp_path, ["--result-json", str(path)])
    assert result.exit_code == 15, result.output
    assert "Error writing --result-json" in result.output
    assert path.is_dir()


def test_result_json_covers_an_invalid_fake_now(tmp_config, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    path = tmp_path / "result.json"
    result, _ = _invoke_agent_capturing_session(
        monkeypatch, ws, ["--result-json", str(path), "--fake-now", "not-a-time"]
    )
    assert result.exit_code == 2, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["exit_code"], record["error_category"]) == (2, "usage")


def test_result_json_covers_an_unresolved_resume(tmp_config, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    path = tmp_path / "result.json"
    result, _ = _invoke_agent_capturing_session(monkeypatch, ws, ["--result-json", str(path), "--resume", "deadbeef"])
    assert result.exit_code == 2, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["exit_code"], record["error_category"]) == (2, "usage")


def test_result_json_covers_an_ambiguous_session_prefix(tmp_config, tmp_path, monkeypatch):
    from raven.session.manager import SessionManager

    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(ws)
    for suffix in ("aaaaaa", "bbbbbb"):
        session = manager.get_or_create(f"cli:20990101_000000_{suffix}")
        session.add_message("user", "earlier turn")
        manager.save(session)

    path = tmp_path / "result.json"
    result, _ = _invoke_agent_capturing_session(
        monkeypatch, ws, ["--result-json", str(path), "--session", "20990101_000000"]
    )
    assert result.exit_code == 2, result.output
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["exit_code"], record["error_category"]) == (2, "usage")


@pytest.mark.asyncio
async def test_a_one_shot_run_waits_for_its_background_commands(monkeypatch):
    """A command adopted past its limit is still the session's work.

    Exiting while it runs would hand the caller a task id for output that never
    gets written; the launcher waits, the way it already waits for sub-agents.
    """
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    calls = iter([[{"task_id": "bg-1"}], [{"task_id": "bg-1"}], []])
    monkeypatch.setattr(background_exec, "running", lambda session_key=None: next(calls, []))
    monkeypatch.setattr(agent_commands, "_BACKGROUND_SETTLE_S", 0)
    monkeypatch.setattr(agent_commands, "_BACKGROUND_POLL_S", 0)

    class Scheduler:
        def has_inflight(self, lane):
            return False

    class Loop:
        subagents = None

    await agent_commands._wait_for_background_work(Loop(), Scheduler(), "cli:c")


@pytest.mark.asyncio
async def test_a_run_with_nothing_to_wait_for_returns_at_once(monkeypatch):
    """No sub-agents and no background command is the common one-shot case."""
    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    monkeypatch.setattr(background_exec, "running", lambda session_key=None: [])

    class Scheduler:
        def has_inflight(self, lane):
            raise AssertionError("nothing to wait for; the scheduler must not be polled")

    class Loop:
        subagents = None

    await agent_commands._wait_for_background_work(Loop(), Scheduler(), "cli:c")


@pytest.mark.asyncio
async def test_background_scan_in_the_cli_wait_runs_off_the_event_loop(monkeypatch):
    import threading

    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    loop_thread = threading.get_ident()
    seen_threads: list[int] = []

    def running(*, session_key=None):
        del session_key
        seen_threads.append(threading.get_ident())
        return []

    monkeypatch.setattr(background_exec, "running", running)

    class Scheduler:
        def has_inflight(self, lane):
            raise AssertionError("nothing to wait for; the scheduler must not be polled")

    class Loop:
        subagents = None

    await agent_commands._wait_for_background_work(Loop(), Scheduler(), "cli:c")

    assert seen_threads
    assert all(thread != loop_thread for thread in seen_threads), seen_threads


@pytest.mark.asyncio
async def test_the_wait_polls_while_the_background_command_is_running(monkeypatch):
    """The elapsed time is the proof: a wait that ignores background work
    returns after the settle window and never reaches a second poll."""
    import time as clock

    from raven.agent.tools import background_exec
    from raven.cli import agent_commands

    task = {"task_id": "bg-7", "command": "make all", "log_path": "/tmp/bg-7.log"}
    calls = iter([task, task, task, task, []])
    monkeypatch.setattr(background_exec, "running", lambda session_key=None: next(calls, []))
    monkeypatch.setattr(agent_commands, "_BACKGROUND_SETTLE_S", 0.05)
    monkeypatch.setattr(agent_commands, "_BACKGROUND_POLL_S", 0.05)

    class Scheduler:
        def has_inflight(self, lane):
            return False

    class Loop:
        subagents = None

    started = clock.monotonic()
    await agent_commands._wait_for_background_work(Loop(), Scheduler(), "cli:c")
    elapsed = clock.monotonic() - started

    assert elapsed >= 0.15, f"the launcher did not keep polling a running command ({elapsed:.3f}s)"


@pytest.mark.parametrize("tool, available", [("mcp_caho_check_target", True), ("missing_tool", False)])
def test_agent_requires_tool_before_submitting_turn(tmp_config, tmp_path, monkeypatch, tool, available):
    path = tmp_path / "result.json"
    result, captured = _invoke_agent_capturing_session(
        monkeypatch, tmp_path, ["--require-tool", tool, "--result-json", str(path)]
    )
    assert captured["connected_tool"] == "mcp_caho_check_target"
    assert ("session_id" in captured) == available
    if available:
        assert result.exit_code == 0
    else:
        assert result.exit_code != 0
        assert json.loads(path.read_text())["error_category"] == "configuration"
