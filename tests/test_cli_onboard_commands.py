"""CLI tests for ``raven onboard`` — the seven-step wizard.

Most tests exercise ``--non-interactive`` so we can drive the wizard
deterministically without a real TTY. Interactive paths are covered by
stubbing the per-step helper functions directly (``_select_provider``,
``_prompt_api_key``, etc.) — that's cheaper and more readable than
patching :mod:`questionary` internals.

Network is mocked at the ops-library boundary
(``raven.config.update_providers.test_provider``) and at the step-3
chat boundary (``raven.cli.onboard_commands.send_probe``).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import typer
from typer.testing import CliRunner

from raven import i18n
from raven.cli import _onboard_shared, _tty_guard, onboard_channels, onboard_commands, onboard_web
from raven.cli.commands import app
from raven.config.loader import set_config_path
from raven.i18n import t
from raven.i18n import zh as zh_catalog
from raven_everos import onboard as onboard_everos
from raven_everos import roots as _discover_mod
from raven_everos import server
from tests._everos_presence import everos_plugin_absent

runner = CliRunner()


@pytest.fixture(autouse=True)
def _everos_onboard_ui(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lend the wizard shell to the plugin's screen, as ``run()`` does.

    A test that calls one of the screen's helpers directly skips ``run()`` and
    so would find no handle installed. The shared-kit helpers are resolved per
    call rather than captured, which ``_onboard_ui`` is right not to do: a test
    monkeypatches one of them after this handle is built.
    """
    from dataclasses import replace

    monkeypatch.setattr(
        onboard_everos,
        "_UI",
        replace(
            onboard_commands._onboard_ui(),
            require_questionary=lambda: _onboard_shared._require_questionary(),
            prompt_api_key=lambda *a, **kw: _onboard_shared._prompt_api_key(*a, **kw),
            failure_choice=lambda *a, **kw: _onboard_shared._failure_choice(*a, **kw),
            back_placeholder=lambda *a, **kw: _onboard_shared._back_placeholder(*a, **kw),
            step_header=lambda *a, **kw: _onboard_shared._step_header(*a, **kw),
        ),
    )


# --------------------------------------------------------------------------- async stub helpers
# ``_scancode_login`` drives ``asyncio.run(adapter.login(...))``. Tests stay
# synchronous (no running loop) and replace ``login`` with an async function
# returning a canned value, so ``asyncio.run`` is the only loop in play.


def _async_return(value: Any):
    """Build an async method stub that always returns ``value``."""

    async def _login(self, *args, **kwargs):  # noqa: ANN001
        return value

    return _login


def _async_iter(values):
    """Build an async method stub that returns successive ``values`` per call."""

    async def _login(self, *args, **kwargs):  # noqa: ANN001
        return next(values)

    return _login


def _must_not_call(name: str):
    """Build a stub that fails the test if invoked (guards 'never reached').

    Raises ``BaseException`` so a stray call inside a ``try/except Exception``
    (e.g. ``_scancode_login``'s login guard) still surfaces instead of being
    swallowed.
    """

    def _boom(*args, **kwargs):
        raise BaseException(f"{name} should not have been called")  # noqa: TRY002

    return _boom


@pytest.fixture(autouse=True)
def _restore_event_loop():
    """Keep ``asyncio.run`` side effects from leaking across tests.

    ``_scancode_login`` calls ``asyncio.run()``, which closes the loop and
    unsets the thread's current loop. Tests elsewhere that still use the legacy
    ``asyncio.get_event_loop()`` pattern then fail with "no current event loop".
    Hand each test a fresh loop and install another afterward.
    """
    asyncio.set_event_loop(asyncio.new_event_loop())
    yield
    asyncio.set_event_loop(asyncio.new_event_loop())


@pytest.fixture(autouse=True)
def _no_everos_io(monkeypatch: pytest.MonkeyPatch):
    """Keep these tests away from a real EverOS server, in both directions.

    Spawning: any test that reaches `backend.start()` otherwise tries to launch
    the server and waits out its 30s readiness timeout when none comes up -- on a
    machine with no `~/.everos`, and on CI always. One test was paying 34s of a
    35s file.

    Probing: the memory step reads `/health` after starting the server, so
    without this the tests report whatever the developer's own install answers
    and change behaviour with it.

    Both defaults are the inert ones; tests that care install their own answer,
    which wins because it is set later.
    """
    import raven_everos.server as srv
    from raven_everos import health

    async def _no_spawn(*_a: object, **_kw: object) -> None:
        return None

    monkeypatch.setattr(srv, "ensure_everos_server", _no_spawn)
    monkeypatch.setattr(
        health,
        "probe_capabilities",
        lambda *_a, **_kw: health.CapabilityReport(reachable=False, error="probe disabled in tests"),
    )
    return monkeypatch


@pytest.fixture
def tmp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect config_path + workspace_path under tmp_path; stub template sync.

    ``_bootstrap_empty_config`` uses lazy imports, so we patch the *source*
    modules (``raven.config.paths`` / ``raven.utils.workspace``) rather
    than the consumer.
    """
    cfg = tmp_path / "config.json"
    workspace = tmp_path / "workspace"
    set_config_path(cfg)
    # Credentials live under ``~/.raven``, which ``set_config_path`` above does
    # not cover. Left un-isolated, the wizard reports "LLM provider already
    # configured" on a machine whose developer has signed in to one of them.
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("CHATGPT_TOKEN_DIR", "GITHUB_COPILOT_TOKEN_DIR", "MINIMAX_OAUTH_TOKEN_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "raven.config.paths.get_workspace_path",
        lambda: workspace,
    )
    monkeypatch.setattr(
        "raven.utils.workspace.sync_workspace_templates",
        lambda _, **kw: None,
    )
    yield cfg
    set_config_path(None)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _search_key_probe_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default: the web step's one real search finds the key live.

    The probe is a paid request against the vendor, so no test reaches it;
    the tests about the probe itself replace this with a failing one.
    """
    monkeypatch.setattr(onboard_web, "_probe_search", lambda vendor, key: (True, "1 result(s)"))


@pytest.fixture
def stub_verify(monkeypatch: pytest.MonkeyPatch):
    """Default: provider verification succeeds with an empty catalog.

    An empty ``model_ids`` makes ``_pick_model`` fall back to
    ``spec.default_model``, which the non-interactive happy-path tests rely
    on. Tests that need a populated catalog should patch ``test_provider``
    directly with a richer payload.
    """

    def _ok(name: str, *args, **kwargs) -> dict[str, Any]:
        return {
            "ok": True,
            "status": "valid",
            "models_count": 0,
            "model_ids": [],
            "elapsed_ms": 12,
        }

    monkeypatch.setattr("raven.config.update_providers.test_provider", _ok)
    return _ok


@pytest.fixture
def stub_step3(monkeypatch: pytest.MonkeyPatch):
    """Default: step 3 chat succeeds. Tests can override."""

    monkeypatch.setattr(
        onboard_commands,
        "send_probe",
        lambda: ("hi there", 24, 0.5),
    )


# --------------------------------------------------------------------------- help


def test_onboard_help_lists_all_flags() -> None:
    """``raven onboard --help`` exposes the full flag surface."""
    r = runner.invoke(app, ["onboard", "--help"])
    assert r.exit_code == 0, r.stdout
    out = r.stdout
    for flag in (
        "--provider",
        "--api-key",
        "--base-url",
        "--model",
        "--channel",
        "--skip-sandbox",
        "--skip-channel",
        "--skip-memory",
        "--skip-subagents",
        "--skip-import",
        "--non-interactive",
        "--yes",
        "--reset",
    ):
        assert flag in out, f"missing flag in help: {flag}"


# --------------------------------------------------------------------------- curated provider list


def test_curated_providers_all_exist_in_registry() -> None:
    from raven.providers.registry import find_by_name

    for entry in onboard_commands._CURATED_PROVIDERS:
        assert find_by_name(entry["name"]) is not None, f"unknown provider: {entry['name']}"


def test_curated_providers_cover_the_seeded_picker_providers() -> None:
    """Every provider seeded in the model picker must be pickable in the wizard.

    The two lists drifted apart once already: zhipu / dashscope / groq carried a
    curated shortlist and a default_model, yet the wizard offered no way to
    choose them short of --provider or "Other".
    """
    from tests.test_provider_catalog import _SEEDED_DIRECT_PROVIDERS

    curated = {entry["name"] for entry in onboard_commands._CURATED_PROVIDERS}
    assert set(_SEEDED_DIRECT_PROVIDERS) <= curated


def test_curated_providers_do_not_restate_registry_flags() -> None:
    # is_oauth lives on the ProviderSpec; a copy here would be a second source
    # of truth that silently goes stale.
    for entry in onboard_commands._CURATED_PROVIDERS:
        assert "is_oauth" not in entry


def test_curated_and_registry_provider_names_match_exactly() -> None:
    """The curated catalogue must name exactly the registry's providers, no more
    and no fewer.

    ``test_curated_providers_all_exist_in_registry`` only checks one direction
    (nothing curated is unknown to the registry) -- a provider added to the
    registry and never added to this hand-written shortlist passed that test
    silently, and stayed unreachable from the wizard's picker. Comparing the
    full sets both ways means either mistake, in either direction, turns this
    test red. The sentinel row is not a provider, so it is added to the
    registry side rather than dropped from the curated one.
    """
    from raven.providers.registry import PROVIDERS

    curated_names = {entry["name"] for group in onboard_commands._CURATED_GROUPS for entry in group["providers"]}
    registry_names = {spec.name for spec in PROVIDERS}
    assert curated_names == registry_names | {onboard_commands._PICK_LITELLM_VENDOR}


# --------------------------------------------------------------------------- language step


def test_pick_language_preselects_the_currently_active_language(monkeypatch: pytest.MonkeyPatch) -> None:
    """A re-run of the wizard must default the language screen to whatever
    language is already active, not silently reset a Chinese user to English.
    """
    import questionary

    monkeypatch.setattr(i18n, "_language", "zh")
    captured: dict[str, Any] = {}

    class _FQ:
        def ask(self):
            return "zh"

    def _select(message, **kwargs):
        captured.update(kwargs)
        return _FQ()

    monkeypatch.setattr(questionary, "select", _select)
    onboard_commands._pick_language()

    assert captured["default"] == "zh"


# --------------------------------------------------------------------------- non-interactive happy path


def test_onboard_non_interactive_minimum_flags(tmp_env: Path, stub_verify, stub_step3) -> None:
    """Minimum non-interactive invocation runs all three steps and writes config."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-fake-test-key",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code == 0, r.stdout
    assert "Welcome to the Raven setup wizard" in r.stdout
    assert "Connected" in r.stdout
    assert "Setup complete" in r.stdout

    data = json.loads(tmp_env.read_text())
    assert data["providers"]["openai"]["apiKey"] == "sk-fake-test-key"
    assert data["agents"]["defaults"]["model"] == "openai/gpt-5.5"


def test_onboard_non_interactive_skips_optional_steps(
    tmp_env: Path, everos_isolated: Path, stub_verify, stub_step3
) -> None:
    """Non-interactive mode auto-skips sandbox / channel / memory steps.

    ``everos_isolated`` keeps ``_memory_enabled`` from reading the dev
    machine's real ``~/.everos/everos.toml``: the seeded backend="everos" is
    only kept when an llm model is configured, so an empty (isolated) EverOS
    config makes the skip-guard deterministically resolve it back to None.
    """
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-fake",
            "--yes",
        ],
    )
    assert r.exit_code == 0, r.stdout
    assert "Keeping run location: Host (direct)" in r.stdout
    assert "Long-term memory stays off" in r.stdout
    assert "Setup complete" in r.stdout
    # Memory left unconfigured (no llm model) → backend resolves to None.
    data = json.loads(tmp_env.read_text())
    assert data.get("memory", {}).get("backend") != "everos"


def test_onboard_skip_channel_default(tmp_env: Path, stub_verify, stub_step3) -> None:
    """``--skip-channel`` produces the dim skip line in Step 3."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-fake",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code == 0
    assert "Skipped via --skip-channel" in r.stdout


def test_onboard_skip_import_default(tmp_env: Path, stub_verify, stub_step3) -> None:
    """``--skip-import`` produces the dim skip line in Step 5."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-fake",
            "--skip-channel",
            "--skip-import",
            "--yes",
        ],
    )
    assert r.exit_code == 0
    assert "Skipped via --skip-import" in r.stdout


def test_onboard_non_interactive_skips_import_step(tmp_env: Path, stub_verify, stub_step3) -> None:
    """Non-interactive mode auto-skips Step 5 even without ``--skip-import``."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-fake",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code == 0, r.stdout
    assert "Skipped (non-interactive)" in r.stdout
    assert "Setup complete" in r.stdout


# --------------------------------------------------------------------------- error paths


def test_onboard_non_interactive_missing_provider_fails(tmp_env: Path) -> None:
    """Without ``--provider`` non-interactive mode can't proceed."""
    r = runner.invoke(
        app,
        ["onboard", "--non-interactive", "--skip-channel", "--yes"],
    )
    assert r.exit_code != 0
    assert "--provider is required" in r.stdout


def test_onboard_non_interactive_custom_requires_base_url(
    tmp_env: Path,
) -> None:
    """``custom`` provider needs ``--base-url`` when non-interactive."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "custom",
            "--api-key",
            "sk-fake",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code != 0
    assert "--base-url is required" in r.stdout


def test_onboard_non_interactive_minimax_cn_uses_built_in_endpoint_and_model(
    tmp_env: Path, stub_verify, stub_step3
) -> None:
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "minimax-cn-api",
            "--api-key",
            "sk-minimax-cn-fake",
            "--skip-channel",
            "--yes",
        ],
    )

    assert r.exit_code == 0, r.stdout
    data = json.loads(tmp_env.read_text())
    assert data["providers"]["minimax_cn_api"]["apiKey"] == "sk-minimax-cn-fake"
    assert data["agents"]["defaults"]["model"] == "minimax-cn-api/MiniMax-M3"
    from raven.config.loader import load_config

    config = load_config()
    assert config.providers.minimax_cn_api.api_base is None
    assert config.get_api_base("minimax-cn-api/MiniMax-M3") == "https://api.minimaxi.com/v1/"


def test_onboard_oauth_non_interactive_errors(tmp_env: Path) -> None:
    """OAuth providers can't run headless — wizard must surface that."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "github_copilot",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code != 0
    assert "OAuth providers require an interactive browser flow" in r.stdout


@pytest.mark.parametrize("vendor", ["chatgpt", "bedrock", "sagemaker", "vertex_ai", "azure", "cloudflare"])
def test_onboard_non_interactive_bare_key_refused_vendor_errors(tmp_env: Path, vendor: str) -> None:
    """A vendor the refusal table marks unconfigurable by a bare key is
    refused before any credentials are written, instead of being sent through
    the generic single-key branch that would 401 (or, for chatgpt, be
    silently ignored) at the first call."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            vendor,
            "--api-key",
            "sk-fake",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code != 0
    from raven.providers.auth import key_refusal

    reason = key_refusal(vendor)
    assert reason is not None
    out = " ".join(r.stdout.split())
    assert " ".join(reason.split()) in out
    data = json.loads(tmp_env.read_text())
    assert vendor not in data.get("providers", {})


def test_onboard_non_tty_no_flag_fails(tmp_env: Path) -> None:
    """Without a TTY and without ``--non-interactive`` we give a clear hint.

    ``CliRunner`` captures stdout into a buffer, so ``isatty()`` already
    returns False here — no extra patching needed to trigger the bail.
    """
    r = runner.invoke(app, ["onboard"])
    assert r.exit_code == 2
    assert "Non-interactive terminal detected" in r.stdout


def test_check_tty_or_die_rejects_redirected_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    """A piped stdin is as fatal as a piped stdout: the wizard prompts read stdin."""

    class _Stream:
        def __init__(self, tty: bool) -> None:
            self._tty = tty

        def isatty(self) -> bool:
            return self._tty

    fake_sys = SimpleNamespace(stdin=_Stream(False), stdout=_Stream(True))
    # raising=False: the module only re-exports ``sys`` on the unfixed code path.
    monkeypatch.setattr(onboard_commands, "sys", fake_sys, raising=False)
    monkeypatch.setattr(_tty_guard, "sys", fake_sys)
    with pytest.raises(typer.Exit) as excinfo:
        onboard_commands._check_tty_or_die(False)
    assert excinfo.value.exit_code == 2


# --------------------------------------------------------------------------- existing-config handling


def test_onboard_existing_config_blocks_without_yes(tmp_env: Path, stub_verify, stub_step3) -> None:
    """Re-running over an existing populated config fails closed."""
    # Seed a populated config.
    runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-existing",
            "--skip-channel",
            "--yes",
        ],
    )

    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "anthropic",
            "--api-key",
            "sk-newer",
            "--skip-channel",
        ],
    )
    assert r.exit_code == 2
    assert "Existing config detected" in r.stdout
    # The original key must NOT have been overwritten.
    data = json.loads(tmp_env.read_text())
    assert data["providers"]["openai"]["apiKey"] == "sk-existing"


def test_onboard_reset_flag_forces_redo(tmp_env: Path, stub_verify, stub_step3) -> None:
    """``--reset`` bypasses the existing-config guard."""
    runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-old",
            "--skip-channel",
            "--yes",
        ],
    )
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-new",
            "--skip-channel",
            "--reset",
        ],
    )
    assert r.exit_code == 0, r.stdout
    data = json.loads(tmp_env.read_text())
    assert data["providers"]["openai"]["apiKey"] == "sk-new"


# --------------------------------------------------------------------------- verification / step3 failure paths


def test_onboard_provider_test_failure_warns_but_continues(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_step3
) -> None:
    """``test_provider`` failure should warn + continue in non-interactive mode."""

    def _fail(name: str, *args, **kwargs) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "invalid_key",
            "models_count": None,
            "elapsed_ms": 5,
            "error": "401 Unauthorized",
        }

    monkeypatch.setattr("raven.config.update_providers.test_provider", _fail)

    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-bad",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code == 0  # non-interactive falls through with warning
    assert "Auth failed" in r.stdout
    # The unmet connectivity check is summarized in the footer warning.
    assert "didn't pass a connectivity test" in r.stdout


def test_onboard_test_probe_failure_shows_warning_footer(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_verify
) -> None:
    """When the Step 1 test message raises, the footer must reflect the failure."""

    def _boom() -> tuple[str, int | None, float]:
        raise RuntimeError("AuthenticationError: bogus key")

    monkeypatch.setattr(onboard_commands, "send_probe", _boom)

    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-fake",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code == 0
    assert "Test failed" in r.stdout
    assert "Setup finished" in r.stdout
    assert "Setup complete" not in r.stdout
    assert "didn't pass a connectivity test" in r.stdout


# --------------------------------------------------------------------------- interactive (stubbed)


def test_onboard_interactive_uses_stubbed_pickers(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_verify, stub_step3
) -> None:
    """Interactive path: stub the per-step helpers and assert ops-lib is hit."""
    # CliRunner makes sys.stdout non-tty, so _check_tty_or_die would bail
    # before our stubs ever run. Skip it for this test.
    monkeypatch.setattr(onboard_commands, "_check_tty_or_die", lambda non_interactive: None)
    monkeypatch.setattr(onboard_commands, "_pick_language", lambda: None)
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: "anthropic")
    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda provider, **kw: "sk-int-test")
    # Bypass the autocomplete picker — Step 1 catalog UI is exercised
    # separately by ``test_step1_picker_uses_catalog_when_available``.
    monkeypatch.setattr(
        onboard_commands,
        "_pick_model",
        lambda provider, spec, **_: spec.default_model,
    )
    # Optional steps 2-4 are covered separately; no-op them here so the
    # interactive Step 1 path can be asserted without driving every screen.
    monkeypatch.setattr(onboard_commands, "_step2_sandbox", lambda **_: None)
    monkeypatch.setattr(onboard_channels, "_step3_channel", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step4_memory", lambda **_: None)
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step6_subagents", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step7_import", lambda **_: None)

    r = runner.invoke(app, ["onboard"])
    assert r.exit_code == 0, r.stdout

    data = json.loads(tmp_env.read_text())
    assert data["providers"]["anthropic"]["apiKey"] == "sk-int-test"
    assert data["agents"]["defaults"]["model"] == "anthropic/claude-sonnet-5"


@pytest.mark.parametrize(
    "provider,expected",
    [("zai", True), ("bigmodel", True), ("deepseek", False)],
)
def test_the_key_prompt_names_where_a_coding_plan_key_is_spent(
    tmp_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    expected: bool,
) -> None:
    """The Zhipu entries are where a GLM Coding Plan key gets pasted, and the
    note says where that key is actually spent: an anthropic-protocol section
    on the registry's own Anthropic-compatible address, so the address in the
    words cannot drift from the one the runtime routes to."""
    from raven.providers.registry import find_by_name

    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda name, **kw: "sk-plan")

    onboard_commands._collect_credentials(
        provider,
        is_oauth=False,
        is_custom=False,
        api_key=None,
        base_url=None,
        model=None,
        non_interactive=False,
    )

    out = capsys.readouterr().out
    assert ("Coding Plan" in out) is expected
    if expected:
        address = dict(find_by_name(provider).native_api_bases)["anthropic"]
        assert address in out
        assert "protocol anthropic" in out


# --------------------------------------------------------------------------- unit-level


def test_step1_writes_via_ops_lib(tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_verify) -> None:
    """Step 1's write path must go through ``set_provider_fields``."""
    calls: list[tuple[str, dict[str, Any]]] = []

    def _spy(name: str, fields: dict[str, Any], **_) -> dict[str, Any]:
        calls.append((name, dict(fields)))
        return {}

    monkeypatch.setattr("raven.config.update_providers.set_provider_fields", _spy)
    monkeypatch.setattr(onboard_commands, "send_probe", lambda: ("hi", 1, 0.1))

    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-spy",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code == 0, r.stdout
    assert calls, "set_provider_fields was never called"
    name, fields = calls[0]
    assert name == "openai"
    assert fields == {"api_key": "sk-spy"}


def test_styles_module_loads() -> None:
    """``_styles.py`` import must not crash and must export ``RAVEN_STYLE``."""
    from raven.cli._styles import RAVEN_STYLE  # noqa: F401

    assert RAVEN_STYLE is not None


# --------------------------------------------------------------------------- model picker


def test_step1_model_flag_overrides_picker(tmp_env: Path, stub_verify, stub_step3) -> None:
    """``--model X`` short-circuits the picker, even when a catalog exists."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openrouter",
            "--api-key",
            "sk-or-fake",
            "--model",
            "openrouter/openai/gpt-4o",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code == 0, r.stdout
    data = json.loads(tmp_env.read_text())
    assert data["agents"]["defaults"]["model"] == "openrouter/openai/gpt-4o"


def test_step1_falls_back_to_spec_default_in_non_interactive(tmp_env: Path, stub_verify, stub_step3) -> None:
    """Without --model + non-interactive → write whatever ProviderSpec says."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "anthropic",
            "--api-key",
            "sk-ant-fake",
            "--skip-channel",
            "--yes",
        ],
    )
    assert r.exit_code == 0, r.stdout
    data = json.loads(tmp_env.read_text())
    assert data["agents"]["defaults"]["model"] == "anthropic/claude-sonnet-5"


def test_step1_picker_uses_catalog_when_available(tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_step3) -> None:
    """When ``/v1/models`` returns a list and we're interactive, the picker
    feeds that list to ``questionary.autocomplete`` and writes the choice."""

    captured_choices: dict[str, list[str]] = {}

    def _ok_with_catalog(name: str, *args, **kwargs) -> dict[str, Any]:
        return {
            "ok": True,
            "status": "valid",
            "models_count": 3,
            "model_ids": ["claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5"],
            "elapsed_ms": 9,
        }

    monkeypatch.setattr("raven.config.update_providers.test_provider", _ok_with_catalog)
    monkeypatch.setattr(onboard_commands, "_check_tty_or_die", lambda non_interactive: None)
    monkeypatch.setattr(onboard_commands, "_pick_language", lambda: None)
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: "anthropic")
    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda provider, **kw: "sk-ant-test")

    import questionary

    class _FakeQuestion:
        def __init__(self, answer: Any) -> None:
            self._answer = answer

        def ask(self) -> Any:
            return self._answer

    def _fake_autocomplete(message, choices, default=None, **kwargs):
        captured_choices["choices"] = list(choices)
        captured_choices["default"] = default
        return _FakeQuestion("claude-haiku-4-5")

    monkeypatch.setattr(questionary, "autocomplete", _fake_autocomplete)
    monkeypatch.setattr(onboard_commands, "_step2_sandbox", lambda **_: None)
    monkeypatch.setattr(onboard_channels, "_step3_channel", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step4_memory", lambda **_: None)
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step6_subagents", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step7_import", lambda **_: None)

    r = runner.invoke(app, ["onboard"])
    assert r.exit_code == 0, r.stdout

    # Catalog feeds the picker, every id carrying the provider's route prefix,
    # with the provider's own recommended default at the head when the catalog
    # does not already carry it. It used to be the schema default that led here,
    # because the bootstrap wrote every default into the config and the wizard
    # read it back as "the current model" -- a value nobody had chosen, offered
    # as though somebody had.
    assert captured_choices["choices"] == [
        "anthropic/claude-sonnet-5",
        "anthropic/claude-haiku-4-5",
        "anthropic/claude-sonnet-4-5",
        "anthropic/claude-opus-4-5",
    ]
    assert captured_choices["default"] == "anthropic/claude-sonnet-5"
    # The pick made it into config, carrying the route prefix. The user may type
    # a bare id -- autocomplete accepts free text -- and a bare id is routed by
    # keyword and fallback rather than to the provider just configured, so the
    # wizard adds the prefix on the way out instead of persisting what was typed.
    data = json.loads(tmp_env.read_text())
    assert data["agents"]["defaults"]["model"] == "anthropic/claude-haiku-4-5"


def _capture_password_validate(monkeypatch: pytest.MonkeyPatch, answer: str) -> dict[str, Any]:
    """Stub ``questionary.password`` to record the ``validate`` callable the
    prompt installs and return ``answer`` from ``.ask()``."""
    import questionary

    captured: dict[str, Any] = {}

    class _FakeQuestion:
        def ask(self) -> Any:
            return answer

    def _fake_password(message: Any, *, validate: Any = None, **kwargs: Any) -> Any:
        captured["validate"] = validate
        return _FakeQuestion()

    monkeypatch.setattr(questionary, "password", _fake_password)
    return captured


def test_prompt_api_key_validator_rejects_whitespace_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """An all-whitespace (or empty) key must fail the field validator (which
    re-prompts) rather than pass the raw length check, strip to empty, and hit
    ``typer.Exit`` (which quit raven with no message)."""
    captured = _capture_password_validate(monkeypatch, "sk-realkey123")

    key = onboard_commands._prompt_api_key("serper")
    assert key == "sk-realkey123"

    validate = captured["validate"]
    assert validate("        ") is not True
    assert validate("") is not True
    assert validate("sk-12345678") is True


def test_prompt_api_key_empty_is_back_but_whitespace_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """With ``allow_back``, only a truly-empty submit is the back/cancel signal;
    a whitespace-only entry is still rejected as an invalid key (re-prompt), not
    silently treated as back."""
    captured = _capture_password_validate(monkeypatch, "")

    result = onboard_commands._prompt_api_key("serper", allow_back=True)
    assert result is onboard_commands._BACK

    validate = captured["validate"]
    assert validate("") is True  # truly-empty submit rewinds/cancels
    assert validate("        ") is not True  # whitespace rejected, not back
    assert validate("sk-12345678") is True


def test_format_model_for_provider_prefix_rules() -> None:
    """The provider's model prefix is applied unless the id already carries one."""
    from raven.providers.registry import find_by_name

    openrouter = find_by_name("openrouter")
    deepseek = find_by_name("deepseek")
    openai = find_by_name("openai")

    # Gateway with prefix: bare id gets prefixed
    assert (
        onboard_commands._format_model_for_provider("openrouter", openrouter, "anthropic/claude-sonnet-4-5")
        == "openrouter/anthropic/claude-sonnet-4-5"
    )
    # Already prefixed by us → idempotent
    assert (
        onboard_commands._format_model_for_provider("openrouter", openrouter, "openrouter/anthropic/claude-sonnet-4-5")
        == "openrouter/anthropic/claude-sonnet-4-5"
    )
    # Standard provider: LiteLLM knows it under our own name, so that is the prefix
    assert onboard_commands._format_model_for_provider("openai", openai, "gpt-4o-mini") == "openai/gpt-4o-mini"
    assert onboard_commands._format_model_for_provider("openai", openai, "openai/gpt-4o-mini") == "openai/gpt-4o-mini"
    # skip_prefixes match → no double-prefix
    assert (
        onboard_commands._format_model_for_provider("deepseek", deepseek, "deepseek/deepseek-chat")
        == "deepseek/deepseek-chat"
    )
    assert (
        onboard_commands._format_model_for_provider("deepseek", deepseek, "deepseek-chat") == "deepseek/deepseek-chat"
    )


def test_model_routes_to_provider_heuristic() -> None:
    """Mirror of ``Config._match_provider``: prefix match wins, else keyword."""
    from raven.providers.registry import find_by_name

    openrouter = find_by_name("openrouter")
    anthropic = find_by_name("anthropic")
    openai = find_by_name("openai")

    # Prefix match (most explicit)
    assert onboard_commands._model_routes_to_provider("openrouter/anthropic/claude-sonnet-4-5", openrouter)
    # Wrong prefix → no match for anthropic (even though "claude" is in the string)
    assert not onboard_commands._model_routes_to_provider("openrouter/anthropic/claude-sonnet-4-5", anthropic)
    # Bare model: keyword match
    assert onboard_commands._model_routes_to_provider("claude-sonnet-4-5", anthropic)
    assert onboard_commands._model_routes_to_provider("gpt-4o-mini", openai)
    # No match
    assert not onboard_commands._model_routes_to_provider("gemini-2.5-flash", openai)
    # Empty / None inputs
    assert not onboard_commands._model_routes_to_provider("", anthropic)
    assert not onboard_commands._model_routes_to_provider("claude", None)


def test_registry_default_models_present() -> None:
    """Each curated provider must carry a ``default_model`` in its ``ProviderSpec``.

    ``openai_codex`` is deliberately absent: every id shipped for it came back
    "not supported when using Codex with a ChatGPT account", so carrying one means
    the wizard writes a model that cannot answer. The account catalogue is the
    only source, and ``test_codex_carries_no_static_default_model`` pins that.
    """
    from raven.providers.registry import find_by_name

    for name in (
        "openrouter",
        "openai",
        "anthropic",
        "gemini",
        "deepseek",
        "github_copilot",
        "minimax_global",
        "minimax_cn",
    ):
        spec = find_by_name(name)
        assert spec is not None, f"missing provider in registry: {name}"
        assert spec.default_model, f"{name} has empty default_model"


@pytest.mark.parametrize(
    ("provider", "model", "expected"),
    [
        ("minimax_global", "MiniMax-M3", "minimax-global/MiniMax-M3"),
        ("minimax_cn", "MiniMax-M3", "minimax-cn/MiniMax-M3"),
    ],
)
def test_minimax_catalog_models_keep_public_provider_prefix(provider: str, model: str, expected: str) -> None:
    from raven.providers.registry import find_by_name

    assert onboard_commands._format_model_for_provider(provider, find_by_name(provider), model) == expected


# --------------------------------------------------------------------------- fixtures (5-step)


@pytest.fixture
def everos_isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect EverOS writes to a throwaway root raven owns.

    Owned is pinned rather than inferred: these tests exercise the wizard's
    write paths, and a root the user manages is read-only by design.
    """
    from raven_everos import config as ue

    root = tmp_path / ".everos"
    monkeypatch.setattr(ue, "everos_root", lambda: root)
    monkeypatch.setattr(ue, "everos_owned", lambda: True)
    # The managed lane asks for a port only when the intended one is taken, and
    # a bind test reads the real machine: on a developer box already running
    # everos on 18791 these tests met an unscripted prompt and died on EOF.
    # Tests that are about that question patch this themselves, afterwards.
    monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: True)
    # Discovery scans the real ``~/.everos`` and ``~/.raven`` paths, so without
    # this a developer box with an everos of its own decides which branch these
    # tests take -- and probes its /health while doing it. Tests about a found
    # root install their own candidate, afterwards.
    monkeypatch.setattr(_discover_mod, "discover", lambda **_kw: [])
    return root / "everos.toml"


def _seed_provider(provider: str = "openai", key: str = "sk-seed", model: str = "openai/gpt-4o-mini") -> None:
    """Write a minimal populated config via the ops layer."""
    from raven.config.update import set_default_model
    from raven.config.update_providers import set_provider_fields

    set_provider_fields(provider, {"api_key": key})
    set_default_model(model)


# --------------------------------------------------------------------------- gate


def test_is_config_populated_requires_provider_and_model(tmp_env: Path) -> None:
    """Gate criterion: provider key + default model are BOTH required."""
    from raven.config.update import set_default_model
    from raven.config.update_providers import set_provider_fields

    assert onboard_commands._is_config_populated() is False
    set_provider_fields("openai", {"api_key": "sk-x"})
    # key alone is not enough (default model still the schema default? no — fresh file has none)
    data = json.loads(tmp_env.read_text()) if tmp_env.exists() else {}
    if not data.get("agents", {}).get("defaults", {}).get("model"):
        assert onboard_commands._is_config_populated() is False
    set_default_model("openai/gpt-4o-mini")
    assert onboard_commands._is_config_populated() is True


def test_is_config_populated_accepts_minimax_oauth_token(
    tmp_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.config.update import set_default_model
    from raven.providers.minimax_oauth import MiniMaxOAuthToken, save_token

    monkeypatch.setenv("MINIMAX_OAUTH_TOKEN_DIR", str(tmp_path))
    save_token(
        "global",
        MiniMaxOAuthToken(
            "access",
            "refresh",
            4_000_000_000_000,
            "https://api.minimax.io/anthropic/v1",
        ),
    )
    set_default_model("minimax-global/MiniMax-M3")

    assert "minimax_global" in onboard_commands._configured_providers()
    assert onboard_commands._is_config_populated() is True


def test_is_config_populated_asks_who_serves_the_configured_model(
    tmp_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Credentials for some other provider do not make the model reachable.

    The gate used to accept any configured non-MiniMax provider regardless of
    which one the model names, so a key for one vendor let the session start on a
    model only another vendor could answer.
    """
    from raven.config.update import set_default_model
    from raven.config.update_providers import set_provider_fields

    set_provider_fields("openai", {"api_key": "sk-x"})
    set_default_model("anthropic/claude-sonnet-4-5")

    assert onboard_commands._configured_providers() == ["openai"]
    assert onboard_commands._is_config_populated() is False

    set_provider_fields("anthropic", {"api_key": "sk-ant"})

    assert onboard_commands._is_config_populated() is True


def test_is_config_populated_honours_an_explicit_provider(
    tmp_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``agents.defaults.provider`` decides, so a gateway serving another
    vendor's model id is not read as that vendor being unconfigured."""
    from raven.config.update import set_default_model
    from raven.config.update_providers import set_provider_fields

    set_provider_fields("openrouter", {"api_key": "sk-or-x"})
    set_default_model("anthropic/claude-sonnet-4-5")
    data = json.loads(tmp_env.read_text())
    data.setdefault("agents", {}).setdefault("defaults", {})["provider"] = "openrouter"
    tmp_env.write_text(json.dumps(data), encoding="utf-8")

    assert onboard_commands._is_config_populated() is True


def test_a_config_that_can_start_is_left_alone(
    tmp_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The gate runs nothing and says nothing when the config already works.

    Silence is half the behaviour: telling a working session that its default
    model resolves to nothing would be as wrong as restarting the wizard.
    """
    _seed_provider()
    ran: list[bool] = []
    monkeypatch.setattr(onboard_commands, "run_wizard", lambda **_: ran.append(True))

    onboard_commands.ensure_ready_to_start()

    assert ran == []
    assert capsys.readouterr().out == ""


def test_a_first_run_gets_the_wizard(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing configured at all is the case the wizard exists for -- it sets up
    five more subsystems than this one."""
    ran: list[bool] = []
    monkeypatch.setattr(onboard_commands, "run_wizard", lambda **_: ran.append(True))

    onboard_commands.ensure_ready_to_start()

    assert ran == [True]


def test_the_gate_starts_the_wizard_without_its_outro(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On the gate path the TUI takes the terminal as soon as the wizard
    returns, so the closing list of commands to try next is answered before it
    can be read. Pinned on the call itself: a stub that swallows kwargs left
    this wiring free to regress silently."""
    calls: list[dict] = []
    monkeypatch.setattr(onboard_commands, "run_wizard", lambda **kw: calls.append(kw))

    onboard_commands.ensure_ready_to_start()

    assert [c.get("show_next_steps") for c in calls] == [False]


def test_the_outro_flag_swaps_the_panel_for_one_line(
    tmp_env: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The suppressed outro still confirms the setup finished -- it drops only
    the command table, which is what the TUI is about to replace."""
    onboard_commands._print_next_steps(warnings=[], show_next_steps=False)
    suppressed = capsys.readouterr().out
    assert "Get started" not in suppressed
    assert "starting the TUI" in suppressed

    onboard_commands._print_next_steps(warnings=[], show_next_steps=True)
    full = capsys.readouterr().out
    assert "Get started" in full
    assert "starting the TUI" not in full


# --------------------------------------------------------------------------- entry-point gate wiring


def test_agent_bare_exits_with_pointer_without_wizard(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`raven agent` no longer hosts an interactive session: bare invocation
    exits non-zero with the TUI pointer before any config check, so the
    wizard never runs for it (even on missing config)."""
    gate_called: list[bool] = []
    monkeypatch.setattr(
        onboard_commands,
        "ensure_ready_to_start",
        lambda **_: gate_called.append(True),
    )
    r = runner.invoke(app, ["agent"])
    assert r.exit_code != 0
    assert "raven tui" in r.stdout
    assert gate_called == []


def test_agent_gate_skips_oneshot_message(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`raven agent -m '...'` (one-shot) must NOT enter the wizard even on a
    TTY with missing config — scripted use fails loudly later instead."""
    gate_called: list[bool] = []
    monkeypatch.setattr(
        onboard_commands,
        "ensure_ready_to_start",
        lambda **_: gate_called.append(True),
    )
    monkeypatch.setattr(
        "raven.cli.agent_commands.load_runtime_config",
        lambda *a, **kw: (_ for _ in ()).throw(typer.Exit(0)),
    )
    runner.invoke(app, ["agent", "-m", "hi"])
    assert gate_called == []


def test_tui_gate_triggers_when_missing(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`raven tui` (TTY, missing config) enters the wizard before launching Node."""
    from raven.cli import tui_commands

    monkeypatch.setattr(tui_commands, "_stdout_isatty", lambda: True)
    gate_called: list[bool] = []

    def _gate(**_):
        gate_called.append(True)
        raise typer.Exit(0)  # stop before find_node / spawn

    monkeypatch.setattr(onboard_commands, "run_wizard", _gate)
    r = runner.invoke(app, ["tui"])
    assert gate_called == [True]
    assert r.exit_code == 0


def test_tui_gate_skips_check_flag(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`raven tui --check` (no-TTY diagnostic) bypasses the wizard gate."""
    from raven.cli import tui_commands

    monkeypatch.setattr(tui_commands, "_stdout_isatty", lambda: True)
    gate_called: list[bool] = []
    monkeypatch.setattr(
        onboard_commands,
        "ensure_ready_to_start",
        lambda **_: gate_called.append(True),
    )
    # Stub find_node so --check exits fast without a real Node child.
    monkeypatch.setattr(tui_commands, "find_node", lambda: (None, None))
    runner.invoke(app, ["tui", "--check"])
    assert gate_called == []


# --------------------------------------------------------------------------- sandbox step


def test_sandbox_backend_persisted_via_ops(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Picking 'host' writes sandbox.backend=none through the ops layer."""
    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ("none"))
    monkeypatch.setattr(questionary, "confirm", lambda *a, **kw: _FQ(True))
    onboard_commands._step2_sandbox(skip=False, non_interactive=False)
    data = json.loads(tmp_env.read_text())
    assert data["tools"]["sandbox"]["backend"] == "none"


def test_windows_can_select_openshell(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import questionary

    offered: list[list] = []

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    def _select(*args, **kw):
        offered.append(list(kw.get("choices") or []))
        return _FQ("openshell")

    monkeypatch.setattr(questionary, "select", _select)
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (True, "ok"))
    monkeypatch.setattr("sys.platform", "win32")

    onboard_commands._step2_sandbox(skip=False, non_interactive=False)

    assert offered
    choice = next(choice for choice in offered[0] if choice.value == "openshell")
    assert "MXC" in choice.title
    assert json.loads(tmp_env.read_text())["tools"]["sandbox"]["backend"] == "openshell"


@pytest.mark.parametrize("ready", [True, False])
def test_windows_onboard_can_install_openshell_and_saves_only_a_working_sandbox(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys, ready: bool
) -> None:
    import questionary

    from raven.config.update import set_sandbox_backend
    from raven.sandbox import SandboxInitError, openshell_windows

    set_sandbox_backend("none", gateway="existing-gateway")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(questionary, "select", lambda *args, **kwargs: SimpleNamespace(ask=lambda: "openshell"))
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (False, "missing"))
    choices = iter(["install", "skip"])

    def failure_choice(options, *, non_interactive):
        assert options[0][1] == "install"
        return next(choices)

    async def install(progress):
        progress("Testing the OpenShell sandbox")
        current = json.loads(tmp_env.read_text())["tools"]["sandbox"]
        assert current == {"backend": "none", "gateway": "existing-gateway"}
        if not ready:
            raise SandboxInitError("MXC did not start its test sandbox")
        return openshell_windows.MANAGED_GATEWAY

    monkeypatch.setattr(onboard_commands, "_failure_choice", failure_choice)
    monkeypatch.setattr(openshell_windows, "install_windows_openshell", install)
    onboard_commands._step2_sandbox(skip=False, non_interactive=False)
    output = capsys.readouterr().out
    assert "Sandboxed commands can reach host loopback services" in " ".join(output.split())
    config = json.loads(tmp_env.read_text())["tools"]["sandbox"]
    if ready:
        assert config == {"backend": "openshell", "gateway": openshell_windows.MANAGED_GATEWAY}
    else:
        assert config == {"backend": "none", "gateway": "existing-gateway"}
        assert "MXC did not start its test sandbox" in output


def test_sandbox_probe_failure_falls_back(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An OpenShell probe failure → submenu → fall back to host."""
    import questionary

    answers = iter(["openshell"])

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(answers)))
    monkeypatch.setattr(questionary, "confirm", lambda *a, **kw: _FQ(True))
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (False, "missing"))
    # Failure submenu picks "fall back to host".
    monkeypatch.setattr(onboard_commands, "_failure_choice", lambda options, *, non_interactive: "host")
    onboard_commands._step2_sandbox(skip=False, non_interactive=False)
    data = json.loads(tmp_env.read_text())
    assert data["tools"]["sandbox"]["backend"] == "none"


def test_sandbox_missing_sdk_advises_the_running_environment(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The missing-SDK screen prints a copy-pasteable uv command that targets
    this raven's interpreter, not a global install of an index-resolvable name."""
    monkeypatch.setattr(sys, "platform", "linux")
    import questionary

    answers = iter(["openshell"])

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(answers)))
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (False, "missing"))
    monkeypatch.setattr(onboard_commands, "_failure_choice", lambda options, *, non_interactive: "skip")

    onboard_commands._step2_sandbox(skip=False, non_interactive=False)

    out = capsys.readouterr().out
    assert "uv pip install --python" in out
    assert "raven\\[sandbox]" not in out


def test_sandbox_install_hint_survives_long_interpreter_paths(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The install hint stays on one line even when the interpreter path pushes it
    past the console width, so copy-paste yields a single runnable command."""
    import questionary

    answers = iter(["openshell"])

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(answers)))
    # The hint is the non-Windows guidance; Windows installs the SDK from the step.
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("sys.executable", "/home/someone/.local/share/uv/tools/raven/bin/python")
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (False, "missing"))
    monkeypatch.setattr(onboard_commands, "_failure_choice", lambda options, *, non_interactive: "skip")

    onboard_commands._step2_sandbox(skip=False, non_interactive=False)

    assert onboard_commands.sandbox_install_hint() in capsys.readouterr().out


def test_sandbox_host_decline_reasks_submenu_without_reprobe(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Declining the host confirm inside the failure submenu returns to the
    submenu directly: no second probe, no reprinted failure banner."""
    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    probes: list[bool] = []

    def probe():
        probes.append(True)
        return (False, "missing")

    fc_answers = iter(["host", "skip"])
    fc_calls: list[bool] = []

    def fake_failure_choice(options, *, non_interactive):
        fc_calls.append(True)
        return next(fc_answers)

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ("openshell"))
    monkeypatch.setattr(questionary, "confirm", lambda *a, **kw: _FQ(False))
    monkeypatch.setattr(onboard_commands, "_probe_openshell", probe)
    monkeypatch.setattr(onboard_commands, "_failure_choice", fake_failure_choice)

    onboard_commands._step2_sandbox(skip=False, non_interactive=False)

    assert len(probes) == 1
    assert len(fc_calls) == 2


def test_sandbox_keep_current_first_option(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An already-configured sandbox offers a 'keep current' first choice."""
    monkeypatch.setattr(sys, "platform", "linux")
    from raven.config.update import set_sandbox_backend

    set_sandbox_backend("openshell")
    captured: dict[str, list] = {}
    import questionary

    class _FQ:
        def ask(self):
            return "keep"

    def _select(message, choices, **kw):
        captured["choices"] = [getattr(c, "value", c) for c in choices]
        return _FQ()

    monkeypatch.setattr(questionary, "select", _select)
    onboard_commands._step2_sandbox(skip=False, non_interactive=False)
    assert "keep" in captured["choices"]
    # 'keep' leaves the backend untouched.
    assert json.loads(tmp_env.read_text())["tools"]["sandbox"]["backend"] == "openshell"


def test_sandbox_unreachable_gateway_prints_install_guidance(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With the SDK installed but no gateway answering, the screen says how to get one running."""
    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ("openshell"))
    # The docs link belongs to the non-Windows guidance; Windows has its own text.
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (False, "unreachable"))
    monkeypatch.setattr(onboard_commands, "_failure_choice", lambda options, *, non_interactive: "skip")

    onboard_commands._step2_sandbox(skip=False, non_interactive=False)

    out = capsys.readouterr().out
    assert "openshell status" in out
    assert "docs.nvidia.com/openshell" in out


def test_sandbox_probe_success_persists_openshell(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ("openshell"))
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (True, "ok"))

    onboard_commands._step2_sandbox(skip=False, non_interactive=False)

    assert json.loads(tmp_env.read_text())["tools"]["sandbox"]["backend"] == "openshell"


def test_windows_sandbox_probe_reports_its_specific_failure(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import questionary

    from raven.sandbox import openshell_windows

    class _FQ:
        def ask(self):
            return "openshell"

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (False, "MXC is too old"))
    monkeypatch.setattr(onboard_commands, "_failure_choice", lambda options, *, non_interactive: "skip")
    monkeypatch.setattr(openshell_windows, "WINDOWS_GATEWAY_HELP", "Repair the gateway")

    onboard_commands._step2_sandbox(skip=False, non_interactive=False)

    output = " ".join(capsys.readouterr().out.split())
    assert "OpenShell MXC gateway is unavailable" in output
    assert "MXC is too old" in output


def test_sandbox_retry_probes_again_before_saving(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import questionary

    class _FQ:
        def ask(self):
            return "openshell"

    probe = Mock(side_effect=[(False, "unreachable"), (True, "ok")])
    choices = iter(["retry"])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())
    monkeypatch.setattr(onboard_commands, "_probe_openshell", probe)
    monkeypatch.setattr(
        onboard_commands,
        "_failure_choice",
        lambda options, *, non_interactive: next(choices),
    )

    onboard_commands._step2_sandbox(skip=False, non_interactive=False)

    assert probe.call_count == 2
    assert json.loads(tmp_env.read_text())["tools"]["sandbox"]["backend"] == "openshell"


class TestProbeOpenShell:
    def test_a_missing_sdk_is_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "openshell", None)
        assert onboard_commands._probe_openshell() == (False, "missing")

    def test_a_gateway_that_does_not_answer_is_unreachable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        openshell = pytest.importorskip("openshell")
        monkeypatch.setattr(sys, "platform", "linux")

        def _refuse(**_kw):
            raise ConnectionError("connection refused")

        monkeypatch.setattr(openshell.SandboxClient, "from_active_cluster", staticmethod(_refuse))
        assert onboard_commands._probe_openshell() == (False, "unreachable")

    def test_a_gateway_that_lists_sandboxes_is_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        openshell = pytest.importorskip("openshell")
        monkeypatch.setattr(sys, "platform", "linux")

        class _Client:
            def list_all(self, **_kw):
                return []

        monkeypatch.setattr(openshell.SandboxClient, "from_active_cluster", staticmethod(lambda **_kw: _Client()))
        assert onboard_commands._probe_openshell() == (True, "ok")

    def test_windows_probes_the_configured_mxc_gateway(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pytest.importorskip("openshell")
        from raven.sandbox import openshell_windows

        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(
            onboard_commands, "_load_raw_config", lambda: {"tools": {"sandbox": {"gateway": "local-mxc"}}}
        )
        gateways = []
        monkeypatch.setattr(openshell_windows, "probe_windows_gateway", gateways.append)
        assert onboard_commands._probe_openshell() == (True, "ok")
        assert gateways == ["local-mxc"]

    @pytest.mark.parametrize("failure", ["sandbox", "other"])
    def test_windows_probe_returns_a_useful_failure(self, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
        pytest.importorskip("openshell")
        from raven.sandbox import SandboxInitError, openshell_windows

        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(onboard_commands, "_load_raw_config", lambda: {})

        def _probe(_gateway):
            if failure == "sandbox":
                raise SandboxInitError("native MXC unavailable")
            raise RuntimeError("transport broke")

        monkeypatch.setattr(openshell_windows, "probe_windows_gateway", _probe)
        expected = (False, "native MXC unavailable") if failure == "sandbox" else (False, "unreachable")
        assert onboard_commands._probe_openshell() == expected


# --------------------------------------------------------------------------- memory step


class _FakeMemoryStep:
    """A minimal ``OnboardStep`` for exercising ``_step4_memory``'s loop
    without a real plugin screen behind it."""

    def __init__(self, outcome: Any) -> None:
        self._outcome = outcome
        self.run_calls = 0

    def run(self, ui, *, step_no, non_interactive, main_model, warnings, skip_test):
        self.run_calls += 1
        return self._outcome

    def configured(self) -> bool:
        return False


def _choose(monkeypatch: pytest.MonkeyPatch, answer: object, captured: dict | None = None) -> None:
    """Stub ``questionary.select`` the way the chooser calls it; ``answer`` is
    what ``.ask()`` returns (a name, the Off choice's value, or ``None``)."""
    import questionary

    class _FQ:
        def ask(self):
            return answer

    def _select(message, **kwargs):
        if captured is not None:
            captured.update(kwargs, message=message)
        return _FQ()

    monkeypatch.setattr(questionary, "select", _select)


def test_step4_memory_with_two_screens_runs_only_the_chosen_one(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two memory plugins: the wizard asks which, runs that one screen and
    records its outcome; the other screen never runs. (Until the chooser
    existed, every screen ran in order and the first CONFIGURED won.)"""
    from raven.plugins import StepOutcome

    step_a = _FakeMemoryStep(StepOutcome.CONFIGURED)
    step_b = _FakeMemoryStep(StepOutcome.DISABLED)
    monkeypatch.setattr(onboard_commands, "_memory_steps", lambda: [("a", step_a), ("b", step_b)])
    monkeypatch.setattr(onboard_commands, "_onboard_ui", lambda: object())
    captured: dict = {}
    _choose(monkeypatch, "b", captured)

    calls: list[str | None] = []
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: calls.append(name))

    result = onboard_commands._step4_memory(
        skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[]
    )

    assert result is None
    assert calls == [None]  # b was chosen and declined; a never ran
    assert step_a.run_calls == 0 and step_b.run_calls == 1
    assert captured["message"] == "Which memory backend?"
    assert [c.title for c in captured["choices"]] == ["a", "b", "Off", "Back"]


def test_step4_memory_chosen_screen_declining_clears_backend(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The chosen screen declines: the backend is recorded as ``None`` exactly
    once, and the screen not chosen is not consulted."""
    from raven.plugins import StepOutcome

    step_a = _FakeMemoryStep(StepOutcome.DISABLED)
    step_b = _FakeMemoryStep(StepOutcome.CONFIGURED)
    monkeypatch.setattr(onboard_commands, "_memory_steps", lambda: [("a", step_a), ("b", step_b)])
    monkeypatch.setattr(onboard_commands, "_onboard_ui", lambda: object())
    _choose(monkeypatch, "a")

    calls: list[str | None] = []
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: calls.append(name))

    result = onboard_commands._step4_memory(
        skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[]
    )

    assert result is None
    assert calls == [None]
    assert step_b.run_calls == 0


def test_step4_memory_chooser_preselects_the_current_backend(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.plugins import StepOutcome

    steps = [
        ("everos", _FakeMemoryStep(StepOutcome.CONFIGURED)),
        ("everos-cloud", _FakeMemoryStep(StepOutcome.CONFIGURED)),
    ]
    monkeypatch.setattr(onboard_commands, "_memory_steps", lambda: steps)
    monkeypatch.setattr(onboard_commands, "_onboard_ui", lambda: object())
    monkeypatch.setattr(onboard_commands, "_selected_backend", lambda: "everos-cloud")
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: None)
    captured: dict = {}
    _choose(monkeypatch, "everos-cloud", captured)

    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model=None, warnings=[])

    assert captured["default"] == "everos-cloud"


def test_step4_memory_choosing_off_writes_null_and_runs_no_screen(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.plugins import StepOutcome

    step_a = _FakeMemoryStep(StepOutcome.CONFIGURED)
    step_b = _FakeMemoryStep(StepOutcome.CONFIGURED)
    monkeypatch.setattr(onboard_commands, "_memory_steps", lambda: [("a", step_a), ("b", step_b)])
    monkeypatch.setattr(onboard_commands, "_onboard_ui", lambda: object())
    _choose(monkeypatch, onboard_commands._MEMORY_OFF)
    calls: list[str | None] = []
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: calls.append(name))

    result = onboard_commands._step4_memory(skip=False, non_interactive=False, main_model=None, warnings=[])

    assert result is None and calls == [None]
    assert step_a.run_calls == 0 and step_b.run_calls == 0


def test_step4_memory_one_screen_runs_without_a_question(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One memory plugin installed is today's shape: its screen runs straight
    away and nothing is asked first."""
    import questionary

    from raven.plugins import StepOutcome

    step = _FakeMemoryStep(StepOutcome.CONFIGURED)
    monkeypatch.setattr(onboard_commands, "_memory_steps", lambda: [("everos", step)])
    monkeypatch.setattr(onboard_commands, "_onboard_ui", lambda: object())

    def _never(*a, **k):
        raise AssertionError("the chooser must not run for a single screen")

    monkeypatch.setattr(questionary, "select", _never)
    calls: list[str | None] = []
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: calls.append(name))

    assert onboard_commands._step4_memory(skip=False, non_interactive=False, main_model=None, warnings=[]) is None
    assert calls == ["everos"] and step.run_calls == 1


def test_step4_memory_back_on_the_chooser_returns_to_the_previous_step(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chooser offers Back like the other steps' pickers: nothing runs, nothing is written."""
    from raven.plugins import StepOutcome

    step_a = _FakeMemoryStep(StepOutcome.CONFIGURED)
    monkeypatch.setattr(
        onboard_commands, "_memory_steps", lambda: [("a", step_a), ("b", _FakeMemoryStep(StepOutcome.CONFIGURED))]
    )
    calls: list = []
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: calls.append(name))
    _choose(monkeypatch, onboard_commands._BACK)
    assert (
        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model=None, warnings=[])
        is onboard_commands._BACK
    )
    assert calls == [] and step_a.run_calls == 0


def test_step4_memory_a_cancelled_choice_exits_one_and_writes_nothing(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Esc or Ctrl-C on the question ends the wizard; a dismissed question
    must not turn memory off."""
    import typer

    from raven.plugins import StepOutcome

    step_a = _FakeMemoryStep(StepOutcome.CONFIGURED)
    monkeypatch.setattr(
        onboard_commands, "_memory_steps", lambda: [("a", step_a), ("b", _FakeMemoryStep(StepOutcome.CONFIGURED))]
    )
    monkeypatch.setattr(onboard_commands, "_onboard_ui", lambda: object())
    _choose(monkeypatch, None)
    calls: list[str | None] = []
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: calls.append(name))

    with pytest.raises(typer.Exit) as exc:
        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model=None, warnings=[])

    assert exc.value.exit_code == 1
    assert calls == [] and step_a.run_calls == 0


def test_skipping_preserves_a_backend_that_contributes_no_screen(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``onboard`` is an optional contribution, so a backend without one is a
    normal shape -- a third-party plugin configured by hand, or one whose
    author wrote no wizard. Reading "no screen" as "not configured" made the
    skip lane clear exactly the choice the user made deliberately, and the
    recap and import step then reported it off."""
    import json

    config = tmp_env
    config.write_text(json.dumps({"memory": {"backend": "mem0"}}), encoding="utf-8")
    monkeypatch.setattr(onboard_commands, "_memory_steps", lambda: [("everos", _FakeMemoryStep(None))])
    calls: list[str | None] = []
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: calls.append(name))

    assert onboard_commands._memory_enabled() is True
    onboard_commands._step4_memory(skip=True, non_interactive=False, main_model=None, warnings=[])

    assert calls == []
    assert json.loads(config.read_text())["memory"]["backend"] == "mem0"


def test_skipping_still_clears_a_selected_backend_its_own_screen_calls_unconfigured(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule the clause exists for: the shipped default is seeded into every
    fresh config, and a user who never finished configuring it must not have a
    modelless backend activated behind them."""
    import json

    config = tmp_env
    config.write_text(json.dumps({"memory": {"backend": "everos"}}), encoding="utf-8")
    monkeypatch.setattr(onboard_commands, "_memory_steps", lambda: [("everos", _FakeMemoryStep(None))])
    calls: list[str | None] = []
    monkeypatch.setattr("raven.config.update.set_memory_backend", lambda name: calls.append(name))

    assert onboard_commands._memory_enabled() is False
    onboard_commands._step4_memory(skip=True, non_interactive=False, main_model=None, warnings=[])

    assert calls == [None]


def test_step4_memory_back_returns_sentinel_without_writing(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The chosen screen backs out: the wizard returns ``_BACK`` and nothing
    is recorded, not even for the screen that was not chosen."""
    from raven.plugins import StepOutcome

    step_a = _FakeMemoryStep(StepOutcome.BACK)
    step_b = _FakeMemoryStep(StepOutcome.CONFIGURED)
    monkeypatch.setattr(onboard_commands, "_memory_steps", lambda: [("a", step_a), ("b", step_b)])
    monkeypatch.setattr(onboard_commands, "_onboard_ui", lambda: object())
    _choose(monkeypatch, "a")

    calls: list[str | None] = []
    monkeypatch.setattr(
        "raven.config.update.set_memory_backend",
        lambda name: calls.append(name),
    )

    result = onboard_commands._step4_memory(
        skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[]
    )

    assert result is onboard_commands._BACK
    assert calls == []
    assert step_b.run_calls == 0


def test_memory_giving_up_sets_backend_null(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Backing out of a required role and giving up disables memory entirely.

    There is no enable/decline question any more -- everos is the only backend,
    so the step goes straight into configuring it and this is the only way out.
    """
    import questionary

    answers = iter(["managed", onboard_commands._BACK, "abort"])

    class _FQ:
        def ask(self):
            return next(answers)

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())
    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])
    data = json.loads(tmp_env.read_text())
    assert data["memory"]["backend"] is None
    # The step lays down EverOS's config templates before asking anything, so
    # what matters is that no role ended up configured -- not that the file is
    # absent. A template [llm] carries an empty api_key and reads as unconfigured.
    from raven_everos.config import everos_role_configured

    assert not everos_role_configured("llm")
    # Effective config (schema default is "everos") must resolve to disabled.
    from raven.config.raven import load_raven_config

    assert load_raven_config().memory.backend is None


def test_memory_step_without_the_plugin_says_so_and_writes_nothing(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The backend moved into its own distribution, and this install lacks it.

    Every lane of the step configures, starts or probes that service, so there
    is nothing to ask. Turning the backend off would be raven answering for the
    user a question only installing the plugin settles -- so the note names the
    distribution and the config is left exactly as it was.
    """
    import questionary

    def _explode(*_a, **_kw):
        raise AssertionError("step 4 must not prompt without the plugin it configures")

    monkeypatch.setattr(questionary, "select", _explode)
    monkeypatch.setattr(questionary, "text", _explode)

    with everos_plugin_absent():
        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    out = " ".join(capsys.readouterr().out.split())
    assert "everos-memory" in out
    assert not tmp_env.exists(), "wrote a config for a backend it could not configure"
    assert not everos_isolated.exists()

    from raven.config.raven import load_raven_config

    assert load_raven_config().memory.backend == "everos"


def test_giving_up_says_what_is_lost(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Losing memory is the one irreversible-feeling outcome of the wizard, and
    a user should not discover it weeks later by noticing the agent forgets
    everything."""
    import questionary

    answers = iter(["managed", onboard_commands._BACK, "abort"])

    class _FQ:
        def ask(self):
            return next(answers)

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())
    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    out = " ".join(capsys.readouterr().out.split())
    assert "no memory across sessions" in out
    assert "not remember anything" in out


@pytest.mark.parametrize(
    ("lang", "needles"),
    [
        ("en", ("no memory across sessions", "not remember anything")),
        ("zh", ("没有任何跨会话记忆", "不记得之前做过什么")),
    ],
)
def test_giving_up_says_what_is_lost_in_both_languages(
    tmp_env: Path,
    everos_isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    lang: str,
    needles: tuple[str, ...],
) -> None:
    """The UI language defaults to en, so a test written only in English leaves the
    Chinese half of every translation unguarded -- it can be watered down to a
    dim one-liner without a single test noticing."""
    import questionary

    monkeypatch.setattr(i18n, "_language", lang)
    answers = iter(["managed", onboard_commands._BACK, "abort"])

    class _FQ:
        def ask(self):
            return next(answers)

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())
    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    out = " ".join(capsys.readouterr().out.split())
    for needle in needles:
        assert needle in out, f"{lang}: missing {needle!r}"


def test_the_wizard_says_what_moving_the_embedding_model_costs(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Reconfiguring this role is where an operator most easily throws away
    every vector they have. The screen writes the pin and then says so -- after
    the tick, because the write did happen."""
    from raven.config.update import set_embedding_endpoint
    from raven_everos.onboard import _EVEROS_PROVIDERS

    _seed_provider("openrouter", "sk-or", "openrouter/anthropic/claude-sonnet-4-5")
    set_embedding_endpoint({"model": "the-old-one", "provider": "openrouter"})
    openrouter = next(p for p in _EVEROS_PROVIDERS if p["name"] == "openrouter")

    ui = onboard_commands._onboard_ui()
    cost = ui.set_embedding_endpoint({"model": "the-new-one", "provider": openrouter["name"]})

    assert "the-old-one" in cost and "the-new-one" in cost
    assert "rebuild" in cost
    # The host wording names no backend: which one is installed is the
    # plugin's fact, and this sentence is shown whatever it is.
    assert "everos" not in cost.casefold()
    # And nothing to say when the pin is re-written unchanged, or the screen
    # would cry wolf at everyone who picks "Keep current".
    assert ui.set_embedding_endpoint({"model": "the-new-one", "provider": openrouter["name"]}) == ""


def test_memory_enable_pins_the_roles_in_ravens_config(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enabling memory + LLM (a self-hosted endpoint) + embedding (a listed
    provider) records both in raven's config and leaves the EverOS toml alone;
    rerank/multimodal skipped.

    The self-hosted half is the case the pin shape had to keep working for: a
    hand-typed address belongs to the `custom` slot, which raven already keeps
    for exactly that, so the wizard records a vendor like any other role.
    """
    import tomllib

    import questionary

    from raven_everos.config import vendors
    from raven_everos.onboard import _EVEROS_PROVIDERS

    _seed_provider("openrouter", "sk-or", "openrouter/anthropic/claude-sonnet-4-5")
    openrouter = next(p for p in _EVEROS_PROVIDERS if p["name"] == "openrouter")
    # A self-hosted endpoint is a provider like any other -- `custom` is the slot
    # raven already keeps for one -- so the picker offers it rather than a
    # separate "Other" path that had nowhere to record the vendor.
    custom_slot = next(p for p in vendors() if p["name"] == "custom")

    # _step4_memory select() calls, in order:
    #   0. LLM "Keep current"           -> "redo"   (unset, it already follows
    #                                               the main model on openrouter)
    #   1. LLM source picker            -> the `custom` self-hosted slot
    #   2. embedding "Configure it?"    -> "redo"   (optional since it degrades
    #                                               rather than breaks memory)
    #   3. embedding source picker      -> openrouter, whose key is already on
    #      file, so this role asks for no endpoint of its own
    #   4. rerank "Configure it?"       -> "skip"
    #   5. multimodal "Configure it?"   -> "skip"
    select_answers = iter(
        ["managed", "redo", ("provider", custom_slot), "redo", ("provider", openrouter), "skip", "skip"]
    )
    # text(): LLM base_url, LLM model, embed model.
    text_answers = iter(["https://llm/v1", "mem-llm", "mem-embed"])
    # password(): LLM api key.
    password_answers = iter(["k-llm"])

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(select_answers)))
    monkeypatch.setattr(questionary, "text", lambda *a, **kw: _FQ(next(text_answers)))
    monkeypatch.setattr(questionary, "password", lambda *a, **kw: _FQ(next(password_answers)))
    # No network: model list can't be fetched → free-text entry; probe succeeds.
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: None)
    monkeypatch.setattr(onboard_everos, "_probe_everos_chat", lambda *a, **kw: (True, "ok"))
    monkeypatch.setattr(onboard_everos, "_verify_embedding_dim", lambda **kw: True)

    import raven_everos.server as everos_server

    async def _fake_ensure_everos_server(*a: object, **kw: object) -> None:
        return None

    monkeypatch.setattr(everos_server, "ensure_everos_server", _fake_ensure_everos_server)

    onboard_commands._step4_memory(
        skip=False,
        non_interactive=False,
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        warnings=[],
    )

    data = json.loads(tmp_env.read_text())
    assert data["memory"]["backend"] == "everos"
    # Effective config agrees (not just the raw JSON segment).
    from raven.config.raven import load_raven_config

    assert load_raven_config().memory.backend == "everos"
    # The role lands in raven's config as a pair naming the vendor, and the
    # endpoint it names lands on that vendor's provider row -- one address and
    # one key, wherever else they are needed.
    assert data["plugins"]["config"]["everos-memory"]["llm"] == {
        "model": "mem-llm",
        "provider": "custom",
    }
    assert data["providers"]["custom"]["apiKey"] == "k-llm"
    assert data["providers"]["custom"]["apiBase"] == "https://llm/v1"

    # And the toml this used to be written into is untouched: it still holds the
    # shipped template, which is what makes the env raven sends the only thing
    # deciding what memory runs.
    with everos_isolated.open("rb") as f:
        everos = tomllib.load(f)
    assert everos["llm"]["model"] != "mem-llm", "the wizard should not write this file's llm"
    assert everos["embedding"]["model"] != "mem-embed", "the wizard should not write this file's embedding"
    # The pair, and only the pair: the address and the key stay with the
    # provider, so this block names a choice rather than copying a credential.
    assert data["embedding"] == {"model": "mem-embed", "provider": "openrouter"}
    # Skipped roles keep whatever the shipped template holds, which is a model
    # name with no credentials -- so they must read as unconfigured rather than
    # be absent outright.
    from raven_everos.config import everos_role_configured

    assert not everos_role_configured("rerank")
    assert not everos_role_configured("multimodal")


def test_the_memory_step_reaches_the_capability_report(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report nothing calls is dead code. Walks the same path as
    `test_memory_enable_pins_the_roles_in_ravens_config` and only checks that the
    step gets as far as reporting what the server can do."""
    import questionary

    from raven_everos.config import vendors
    from raven_everos.onboard import _EVEROS_PROVIDERS

    _seed_provider("openrouter", "sk-or", "openrouter/anthropic/claude-sonnet-4-5")
    openrouter = next(p for p in _EVEROS_PROVIDERS if p["name"] == "openrouter")
    custom_slot = next(p for p in vendors() if p["name"] == "custom")
    select_answers = iter(
        ["managed", "redo", ("provider", custom_slot), "redo", ("provider", openrouter), "skip", "skip"]
    )
    text_answers = iter(["https://llm/v1", "mem-llm", "mem-embed"])
    password_answers = iter(["k-llm"])

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(select_answers)))
    monkeypatch.setattr(questionary, "text", lambda *a, **kw: _FQ(next(text_answers)))
    monkeypatch.setattr(questionary, "password", lambda *a, **kw: _FQ(next(password_answers)))
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: None)
    monkeypatch.setattr(onboard_everos, "_probe_everos_chat", lambda *a, **kw: (True, "ok"))
    monkeypatch.setattr(onboard_everos, "_verify_embedding_dim", lambda **kw: True)

    import raven_everos.server as everos_server

    async def _fake_ensure_everos_server(*a: object, **kw: object) -> None:
        return None

    monkeypatch.setattr(everos_server, "ensure_everos_server", _fake_ensure_everos_server)

    reported: list[int] = []
    monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: reported.append(1))

    onboard_commands._step4_memory(
        skip=False,
        non_interactive=False,
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        warnings=[],
    )

    assert reported == [1], "the memory step never reported what EverOS can do"


def test_memory_step_starts_the_configured_address_not_the_default(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wizard must probe the address the memory backend will actually use.

    Probing the 18791 default while ``plugins.config`` names another port made
    the wizard conclude nothing was running and spawn a second instance, which
    then died on the OME jobstore lock the first one held -- surfaced to the user
    as a 30s timeout that blamed a missing install. Both the first attempt and
    the retry have to carry the configured address.
    """
    import questionary

    tmp_env.write_text(
        json.dumps({"plugins": {"config": {"everos-memory": {"base_url": "http://localhost:1995"}}}}),
        encoding="utf-8",
    )

    seen: list[str] = []

    async def _fake_ensure(base_url: str, **_kw: object) -> None:
        seen.append(base_url)
        if len(seen) == 1:
            raise RuntimeError("boom")

    import raven_everos.server as everos_server

    monkeypatch.setattr(everos_server, "ensure_everos_server", _fake_ensure)
    # The port question is asked only when the intended port is taken, and this
    # case is about which address is used, not about occupancy. Left to a real
    # bind test it would depend on whether 1995 happens to be free on the
    # machine running the suite.
    monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: True)
    monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)
    monkeypatch.setattr(onboard_everos, "_config_everos_role", lambda **_: None)
    monkeypatch.setattr(onboard_everos, "_configured", lambda: False)

    class _FQ:
        def ask(self):
            return "retry"

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())

    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    assert seen == ["http://localhost:1995", "http://localhost:1995"]


@pytest.mark.parametrize(
    ("action", "expected_backend"),
    [("defer", "everos"), ("disable", None)],
)
def test_a_failed_start_does_not_decide_to_abandon_memory(
    tmp_env: Path,
    everos_isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    expected_backend: object,
) -> None:
    """Failing to start the service and giving up on memory are separate choices.

    The models are already on disk by this point, so deferring has to keep the
    whole configuration -- the runtime starts the service on demand anyway. Only
    the explicit third choice turns memory off.
    """
    import questionary

    async def _always_fails(*_a: object, **_kw: object) -> None:
        raise RuntimeError("boom")

    import raven_everos.server as everos_server

    monkeypatch.setattr(everos_server, "ensure_everos_server", _always_fails)
    monkeypatch.setattr(onboard_everos, "_config_everos_role", lambda **_: None)
    monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
    monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)

    class _FQ:
        def ask(self):
            return action

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())

    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    assert json.loads(tmp_env.read_text())["memory"]["backend"] == expected_backend


def test_a_failed_start_can_be_retried_until_it_works(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retry loops rather than disabling memory on the second failure."""
    import questionary

    attempts = []

    async def _fails_twice(*_a: object, **_kw: object) -> None:
        attempts.append(1)
        if len(attempts) < 3:
            raise RuntimeError("boom")

    import raven_everos.server as everos_server

    monkeypatch.setattr(everos_server, "ensure_everos_server", _fails_twice)
    monkeypatch.setattr(onboard_everos, "_config_everos_role", lambda **_: None)
    monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
    monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)

    class _FQ:
        def ask(self):
            return "retry"

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())

    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    assert len(attempts) == 3
    assert json.loads(tmp_env.read_text())["memory"]["backend"] == "everos"


def test_a_non_runtime_start_failure_reaches_the_retry_menu(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A response the probe cannot decode propagates as httpx.DecodingError;
    the wizard must offer its choices instead of ending in a traceback."""
    import httpx
    import questionary

    attempts = []

    async def _fails_once(*_a: object, **_kw: object) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.DecodingError("cannot decode response")

    import raven_everos.server as everos_server

    monkeypatch.setattr(everos_server, "ensure_everos_server", _fails_once)
    monkeypatch.setattr(onboard_everos, "_config_everos_role", lambda **_: None)
    monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
    monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)

    class _FQ:
        def ask(self):
            return "retry"

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())

    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    assert len(attempts) == 2
    assert json.loads(tmp_env.read_text())["memory"]["backend"] == "everos"


def test_a_print_failure_is_not_reported_as_a_failed_start(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The try guards the start call, not the success line printed after it.

    A bug in the wizard's own output filed as "EverOS service failed to start"
    would put a retry menu in front of the user for a service that is already
    running, and send them to change the port of a working server.
    """
    import questionary

    async def _starts(*_a: object, **_kw: object) -> None:
        return None

    import raven_everos.server as everos_server

    monkeypatch.setattr(everos_server, "ensure_everos_server", _starts)
    monkeypatch.setattr(onboard_everos, "_config_everos_role", lambda **_: None)
    monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
    monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)

    class _FQ:
        def ask(self):
            return "disable"

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())

    real_print = onboard_everos._UI.console.print

    def _print(*args, **kwargs):
        if args and "is running" in str(args[0]):
            raise RuntimeError("print broke")
        return real_print(*args, **kwargs)

    monkeypatch.setattr(onboard_everos._UI.console, "print", _print)

    with pytest.raises(RuntimeError, match="print broke"):
        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])


def test_a_failed_start_can_switch_port(tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The start menu offers a different port, for the race the pre-check
    cannot see: free at the check, taken by the time the server binds."""
    import questionary

    seen: list[str] = []

    async def _fails_once(base_url: str, **_kw: object) -> None:
        seen.append(base_url)
        if len(seen) == 1:
            raise RuntimeError("boom")

    import raven_everos.server as everos_server

    monkeypatch.setattr(everos_server, "ensure_everos_server", _fails_once)
    monkeypatch.setattr(onboard_everos, "_config_everos_role", lambda **_: None)
    monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
    monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)

    calls = {"n": 0}

    def _port_is_free(p: int) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            return True
        return p == 20000

    monkeypatch.setattr(onboard_everos, "_port_is_free", _port_is_free)
    monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: None)
    monkeypatch.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: "20000")

    class _FQ:
        def ask(self):
            return "change"

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())

    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    assert seen == ["http://localhost:18791", "http://localhost:20000"]
    data = json.loads(tmp_env.read_text())
    assert data["plugins"]["config"]["everos-memory"]["base_url"] == "http://localhost:20000"
    assert data["memory"]["backend"] == "everos"


def test_change_port_asks_even_when_the_port_tests_free(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same as the reuse lane: an explicit Change port must ask, not decide."""
    import questionary

    seen: list[str] = []

    async def _fails_once(base_url: str, **_kw: object) -> None:
        seen.append(base_url)
        if len(seen) == 1:
            raise RuntimeError("boom")

    import raven_everos.server as everos_server

    monkeypatch.setattr(everos_server, "ensure_everos_server", _fails_once)
    monkeypatch.setattr(onboard_everos, "_config_everos_role", lambda **_: None)
    monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
    monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)
    monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: True)
    prompted: list[str] = []
    monkeypatch.setattr(
        onboard_everos,
        "_prompt_text",
        lambda _label, **kw: prompted.append(kw.get("default", "")) or "20000",
    )

    class _FQ:
        def ask(self):
            return "change"

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())

    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    assert prompted == ["18791"], "Change port did not ask for a port"
    assert seen == ["http://localhost:18791", "http://localhost:20000"]


def _root_state(root: Path, **kw: Any) -> Any:
    from raven_everos.roots import RootState

    defaults = {
        "root": root,
        "configured": True,
        "declared_url": "http://127.0.0.1:18791",
        "alive": True,
        "lock_held": True,
    }
    defaults.update(kw)
    return RootState(**defaults)


def _found(monkeypatch: pytest.MonkeyPatch, state: Any) -> None:
    from raven_everos import roots as _discover

    monkeypatch.setattr(_discover, "discover", lambda **_kw: [state])


class TestTakingOverAFoundRoot:
    """The managed lane owns whatever memory directory it finds.

    Ownership is the lane, not a property of the directory: a root an earlier run
    recorded as the user's is taken over here, because that is what asking raven
    to run everos means. What the answer decides is whether the service is
    touched -- "use it as it is" must not stop, move or reconfigure anything,
    which is why the question comes before the work rather than after it.
    """

    @pytest.fixture(autouse=True)
    def _stubs(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)
        return monkeypatch

    @staticmethod
    def _answers(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
        import questionary

        it = iter(answers)
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer(next(it)))

    def test_using_it_as_it_is_leaves_the_service_where_it_is(
        self, tmp_env: Path, everos_isolated: Path, _stubs
    ) -> None:
        """The address it answers on is the answer: nothing stopped, nothing moved.

        Convergence used to run before the question, so a user who only wanted to
        confirm an existing setup had the service stopped and restarted on the
        configured port before any menu appeared.
        """

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, declared_url="http://localhost:1995"))
        touched: list[str] = []
        _stubs.setattr(server, "stop_pid", lambda *_a, **_kw: touched.append("stop"))

        async def _ensure(url: str, **_kw: object) -> None:
            touched.append(url)

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        _stubs.setattr(onboard_everos, "_config_everos_role", lambda **_kw: pytest.fail("reconfigured on reuse"))
        self._answers(_stubs, ["managed", "reuse"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert touched == [], "touched a service the user asked to leave as it is"
        data = json.loads(tmp_env.read_text())
        slice_ = data["plugins"]["config"]["everos-memory"]
        assert slice_["base_url"] == "http://localhost:1995"
        assert slice_["owned"] is True
        assert Path(slice_["root"]) == root
        assert data["memory"]["backend"] == "everos"

    def test_an_occupied_declared_port_is_replaced_before_start(
        self, tmp_env: Path, everos_isolated: Path, _stubs
    ) -> None:
        """The reuse lane checks the declared address before starting into it.

        A listener that does not answer /health -- another app squatting on the
        port -- reads as "not running" to discovery, so the wizard used to spawn
        into the collision and fail. The port question exists for exactly that
        case, and the reuse lane never asked it.
        """

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, alive=False, lock_held=False, declared_url="http://localhost:18791"))
        _stubs.setattr(onboard_everos, "_port_is_free", lambda p: p != 18791)
        _stubs.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        _stubs.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: "20000")
        started: list[str] = []

        async def _ensure(url: str, **_kw: object) -> None:
            started.append(url)

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        self._answers(_stubs, ["managed", "reuse"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert started == ["http://localhost:20000"]
        data = json.loads(tmp_env.read_text())
        assert data["plugins"]["config"]["everos-memory"]["base_url"] == "http://localhost:20000"
        assert data["memory"]["backend"] == "everos"

    def test_a_failed_start_offers_change_port(self, tmp_env: Path, everos_isolated: Path, _stubs) -> None:
        """The pre-check cannot see the future: a port free at the check can
        be taken before bind, so the failure menu is the second net."""

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, alive=False, lock_held=False, declared_url="http://localhost:18791"))

        calls = {"n": 0}

        def _port_is_free(p: int) -> bool:
            calls["n"] += 1
            if calls["n"] == 1:
                return True
            return p == 20000

        _stubs.setattr(onboard_everos, "_port_is_free", _port_is_free)
        _stubs.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        _stubs.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: "20000")
        started: list[str] = []

        async def _ensure(url: str, **_kw: object) -> None:
            started.append(url)
            if len(started) == 1:
                raise RuntimeError("taken between check and bind")

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        self._answers(_stubs, ["managed", "reuse", "change"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert started == ["http://localhost:18791", "http://localhost:20000"]
        data = json.loads(tmp_env.read_text())
        assert data["plugins"]["config"]["everos-memory"]["base_url"] == "http://localhost:20000"
        assert data["memory"]["backend"] == "everos"

    def test_a_failed_start_can_be_skipped(self, tmp_env: Path, everos_isolated: Path, _stubs) -> None:
        """A failed start in the reuse lane offers a way out that leaves
        memory off, instead of silently ending the step."""
        import questionary

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, alive=False, lock_held=False, declared_url="http://localhost:18791"))
        _stubs.setattr(onboard_everos, "_port_is_free", lambda _p: True)

        async def _ensure(*_a: object, **_kw: object) -> None:
            raise RuntimeError("boom")

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        asked: list[str] = []
        it = iter(["managed", "reuse", "skip"])

        def _select(message: str, *a: object, **kw: object) -> Any:
            asked.append(message)
            return _Answer(next(it))

        _stubs.setattr(questionary, "select", _select)

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert len(asked) == 3, "the failed start offered no way out"
        assert json.loads(tmp_env.read_text()).get("memory", {}).get("backend") != "everos"

    def test_change_port_prompts_even_when_the_port_tests_free(
        self, tmp_env: Path, everos_isolated: Path, _stubs
    ) -> None:
        """The start can fail for reasons no port fixes; Change port then
        silently rerunning the same address looks broken."""

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, alive=False, lock_held=False, declared_url="http://localhost:18791"))
        _stubs.setattr(onboard_everos, "_port_is_free", lambda _p: True)
        prompted: list[str] = []
        _stubs.setattr(
            onboard_everos,
            "_prompt_text",
            lambda _label, **kw: prompted.append(kw.get("default", "")) or "20000",
        )
        started: list[str] = []

        async def _ensure(url: str, **_kw: object) -> None:
            started.append(url)
            if len(started) == 1:
                raise RuntimeError("boom")

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        self._answers(_stubs, ["managed", "reuse", "change"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert prompted == ["18791"], "Change port did not ask for a port"
        assert started == ["http://localhost:18791", "http://localhost:20000"]
        data = json.loads(tmp_env.read_text())
        assert data["plugins"]["config"]["everos-memory"]["base_url"] == "http://localhost:20000"
        assert data["memory"]["backend"] == "everos"

    def test_a_root_recorded_as_the_users_is_taken_over_all_the_same(
        self, tmp_env: Path, everos_isolated: Path, _stubs
    ) -> None:
        """``owned: false`` from an earlier run does not survive this lane.

        Discovery no longer carries ownership, so there is no read-only branch to
        fall into and nothing to keep in sync: who runs everos was answered one
        screen ago.
        """
        root = tmp_env.parent / "theirs"
        tmp_env.write_text(
            json.dumps(
                {
                    "memory": {"backend": "everos"},
                    "plugins": {
                        "config": {
                            "everos-memory": {
                                "root": str(root),
                                "owned": False,
                                "base_url": "http://localhost:8000",
                            }
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        _found(_stubs, _root_state(root, declared_url="http://localhost:8000"))
        self._answers(_stubs, ["managed", "reuse"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["owned"] is True
        assert slice_["base_url"] == "http://localhost:8000"

    def test_reconfiguring_walks_the_roles_and_lands_on_the_configured_port(
        self, tmp_env: Path, everos_isolated: Path, _stubs
    ) -> None:
        """Moving the port is what reconfiguring is for, and only that."""

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, declared_url="http://localhost:1995"))
        reached: list[str] = []
        started: list[str] = []
        _stubs.setattr(onboard_everos, "_config_everos_role", lambda **kw: reached.append(kw["section"]))
        _stubs.setattr(onboard_everos, "_stop_for_reload", lambda *_a, **_kw: True)

        async def _ensure(url: str, **_kw: object) -> None:
            started.append(url)

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        self._answers(_stubs, ["managed", "redo"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert reached == ["llm", "embedding", "rerank", "multimodal"]
        assert started == ["http://localhost:18791"]
        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["base_url"] == "http://localhost:18791"
        assert slice_["port"] == 18791

    def test_a_root_that_is_down_is_started_where_it_declares(
        self, tmp_env: Path, everos_isolated: Path, _stubs
    ) -> None:
        """Reuse starts it at its own address rather than relocating it.

        The pre-upgrade port therefore survives a reuse, which is the deliberate
        trade: an install that wants the standard port answers "reconfigure",
        and one that just wants its memory back is not asked to accept a move it
        did not request.
        """

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, alive=False, lock_held=False, declared_url="http://localhost:1995"))
        started: list[str] = []

        async def _ensure(url: str, **_kw: object) -> None:
            started.append(url)

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        self._answers(_stubs, ["managed", "reuse"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert started == ["http://localhost:1995"]
        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["base_url"] == "http://localhost:1995"

    def test_the_lock_holders_port_is_used_when_it_can_be_found(
        self, tmp_env: Path, everos_isolated: Path, _stubs
    ) -> None:
        """Data served on a port nobody recorded is still raven's to use.

        One memory directory admits one engine, so the only way forward is to
        talk to the instance that already has it -- which the lock names, and
        whose port ``lock_holder`` can usually find.
        """
        from types import SimpleNamespace

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, alive=False, lock_held=True, declared_url="http://localhost:1995"))
        _stubs.setattr(
            onboard_everos,
            "_lock_holder",
            lambda _r: SimpleNamespace(pid=4242, port=20001, cmdline="everos server start"),
        )
        started: list[str] = []

        async def _ensure(url: str, **_kw: object) -> None:
            started.append(url)

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        self._answers(_stubs, ["managed", "reuse"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert started == [], "started a second instance against a directory already in use"
        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["base_url"] == "http://localhost:20001"

    def test_data_held_with_no_http_to_reach_is_reported(
        self, tmp_env: Path, everos_isolated: Path, _stubs, capsys: pytest.CaptureFixture
    ) -> None:
        """The one case with no way forward: say who has it and stop.

        An ``everos demo`` or an embedded engine holds the jobstore lock without
        serving HTTP. Spawning into that lock is the failure this whole step
        exists to prevent, so the pid and its command line are the deliverable.
        """
        from types import SimpleNamespace

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, alive=False, lock_held=True, declared_url="http://localhost:1995"))
        _stubs.setattr(
            onboard_everos,
            "_lock_holder",
            lambda _r: SimpleNamespace(pid=4242, port=None, cmdline="everos demo --root x"),
        )
        started: list[str] = []

        async def _ensure(url: str, **_kw: object) -> None:
            started.append(url)

        _stubs.setattr(server, "ensure_everos_server", _ensure)
        _stubs.setattr(onboard_everos, "_config_everos_role", lambda **_kw: pytest.fail("walked the roles anyway"))
        self._answers(_stubs, ["managed", "reuse"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        out = " ".join(capsys.readouterr().out.split())
        assert "4242" in out
        assert "everos demo --root x" in out, "did not say what is holding the directory"
        assert started == [], "spawned into a jobstore lock that is still held"
        assert "base_url" not in json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]

    def test_a_start_that_fails_is_reported_with_its_reason(
        self, tmp_env: Path, everos_isolated: Path, _stubs, capsys: pytest.CaptureFixture
    ) -> None:

        root = tmp_env.parent / "everos"
        _found(_stubs, _root_state(root, alive=False, lock_held=False, declared_url="http://localhost:1995"))

        async def _boom(_url: str, **_kw: object) -> None:
            raise RuntimeError("port 1995 is occupied")

        _stubs.setattr(server, "ensure_everos_server", _boom)
        _stubs.setattr(onboard_everos, "_config_everos_role", lambda **_kw: pytest.fail("walked the roles anyway"))
        self._answers(_stubs, ["managed", "reuse", "skip"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        out = " ".join(capsys.readouterr().out.split())
        assert "port 1995 is occupied" in out, "swallowed the reason the start failed"

    def test_going_back_writes_nothing(self, tmp_env: Path, everos_isolated: Path, _stubs) -> None:
        """Back has to be a real exit from the lane, not a spelling of reuse."""
        root = tmp_env.parent / "everos"
        tmp_env.write_text(json.dumps({"memory": {"backend": "everos"}}), encoding="utf-8")
        _found(_stubs, _root_state(root, declared_url="http://localhost:1995"))
        _stubs.setattr(onboard_everos, "_config_everos_role", lambda **_kw: pytest.fail("configured after Back"))
        self._answers(_stubs, ["managed", "back", "skip"])

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        slice_ = (json.loads(tmp_env.read_text()).get("plugins") or {}).get("config", {}).get("everos-memory", {})
        assert "root" not in slice_, "recorded a root the user backed out of"
        assert "owned" not in slice_


class _Answer:
    def __init__(self, value: object) -> None:
        self._value = value

    def ask(self) -> object:
        return self._value


def test_memory_llm_reuse_pulls_provider_creds(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Picking the main model's provider auto-reuses its API key."""
    import tomllib

    from raven.config.update_providers import set_provider_fields

    set_provider_fields("openai", {"api_key": "sk-main", "api_base": "https://api.openai.com/v1"})

    import questionary

    class _FakeApp:
        pre_run_callables: list = []
        current_buffer = None

    class _FQ:
        def __init__(self, a):
            self._a = a
            self.application = _FakeApp()

        def ask(self):
            return self._a

    openai_prov = {"name": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1"}
    select_answers = iter([("provider", openai_prov)])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(select_answers)))
    monkeypatch.setattr(questionary, "autocomplete", lambda *a, **kw: _FQ("gpt-4.1-mini"))
    monkeypatch.setattr(onboard_everos, "_probe_everos_chat", lambda *a, **kw: (True, "ok"))
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: ["gpt-4.1-mini"])

    onboard_everos._config_everos_role(
        section="llm", main_model="openai/gpt-4o-mini", non_interactive=False, warnings=[]
    )
    # The pin, and the key where a pin expects to find it. Nothing was written
    # into everos.toml: raven records the pair and resolves it at spawn time.
    from raven.config.update_providers import resolve_provider_credentials
    from raven_everos.config import role_pin

    assert role_pin("llm") == ("gpt-4.1-mini", "openai")
    assert resolve_provider_credentials("openai") == ("https://api.openai.com/v1", "sk-main")
    assert not everos_isolated.is_file() or "llm" not in tomllib.loads(everos_isolated.read_text(encoding="utf-8"))


def _seed_everos_role(section: str, *, model: str, provider: str, api_key: str = "", base_url: str = ""):
    """Seed a role the way raven records it now: a pin, plus the provider's key.

    The old shape wrote model+api_key+base_url into everos.toml. raven does not
    write that file for these sections any more, and the wizard reads the pin and
    asks the provider for the credential -- so a fixture that seeds the file is
    seeding somewhere nothing reads.
    """
    from raven.config.update_providers import set_provider_fields
    from raven_everos.config import set_role

    fields = {}
    if api_key:
        fields["api_key"] = api_key
    if base_url:
        fields["api_base"] = base_url
    if fields:
        set_provider_fields(provider, fields)
    set_role(section, model=model, provider=provider)


def test_memory_rerank_reuse_llm_provider(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rerank picks the LLM's provider by default and reuses its key."""
    _seed_everos_role(
        "llm", model="m", provider="deepinfra", api_key="k-llm", base_url="https://api.deepinfra.com/v1/openai"
    )

    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    deepinfra_prov = next(p for p in onboard_everos._EVEROS_PROVIDERS if p["name"] == "deepinfra")
    # No service-type select needed — curated provider auto-resolves it.
    select_answers = iter(["redo", ("provider", deepinfra_prov)])
    seen: dict = {}

    def _select(*a, **kw):
        seen["default"] = kw.get("default")
        return _FQ(next(select_answers))

    monkeypatch.setattr(questionary, "select", _select)
    monkeypatch.setattr(questionary, "text", lambda *a, **kw: _FQ("rerank-model"))
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: None)
    monkeypatch.setattr(onboard_everos, "_probe_rerank", lambda *a, **kw: (True, "ok"))

    onboard_everos._config_everos_role(
        section="rerank",
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        non_interactive=False,
        warnings=[],
    )
    # The pin names the vendor; the request shape and the rerank address are
    # derived from the vendor table at spawn time rather than stored twice.
    from raven_everos.config import everos_env, role_pin

    # The cursor, not just the outcome: the answer above names deepinfra
    # explicitly, so without this the default could be anything and this case
    # would still pass while its first sentence stopped being true.
    assert seen["default"] == ("provider", deepinfra_prov)
    assert role_pin("rerank") == ("rerank-model", "deepinfra")

    # The provider row keeps the vendor's own address, not this role's. DeepInfra
    # serves reranking from /v1/inference and chat from /v1/openai, and this row
    # is what every other role and the main chat model on deepinfra resolve
    # through -- it held /v1/inference until this line, which sent all of them
    # somewhere that does not answer.
    import json as _json

    row = _json.loads(tmp_env.read_text())["providers"]["deepinfra"]
    assert row["apiBase"] == "https://api.deepinfra.com/v1/openai"
    env = everos_env()
    assert env["EVEROS_RERANK__PROVIDER"] == "deepinfra"
    assert env["EVEROS_RERANK__BASE_URL"] == "https://api.deepinfra.com/v1/inference"
    assert env["EVEROS_RERANK__API_KEY"] == "k-llm"


def test_the_menu_names_each_roles_own_model(tmp_env: Path, everos_isolated: Path) -> None:
    """The keep/reconfigure menu names the model that role will actually run.

    All four roles read raven now, but from two different blocks -- embedding's
    is raven's own, the other three are this plugin's slice. A reader that falls
    back to embedding's block answers with the embedding model for the memory
    LLM: a model that step never configured, offered as its current one.
    """
    _seed_everos_role("llm", model="llm-model", provider="openrouter", api_key="k")
    _seed_everos_role("embedding", model="embed-model", provider="openrouter", api_key="k")

    assert onboard_everos._configured_model("llm") == "llm-model"
    assert onboard_everos._configured_model("embedding") == "embed-model"
    assert onboard_everos._configured_model("rerank") is None


def test_memory_rerank_default_is_qwen8b() -> None:
    """The rerank role's shipped default is the 8B Qwen3 reranker; the 4B one
    OpenRouter used to serve has been retired."""
    role = onboard_everos._EVEROS_ROLES["rerank"]

    assert role["example"] == "qwen/qwen3-reranker-8b"
    assert "qwen/qwen3-reranker-8b" in role["recommendation"]


def test_every_role_recommends_the_model_its_field_starts_on() -> None:
    """The example is what the model field starts on. A recommendation naming a
    different id sends the reader after a model the wizard will not offer."""
    for name, role in onboard_everos._EVEROS_ROLES.items():
        assert role["example"] in role["recommendation"], name


def test_every_recommendation_reaches_the_catalog() -> None:
    """A recommendation's English text is its catalog key, and `t()` answers
    with the English source when a key is missing. Refreshing a model id
    therefore drops that line's Chinese unless `zh.py` moves with it, and
    nothing else in the suite would notice."""
    for name, role in onboard_everos._EVEROS_ROLES.items():
        assert role["recommendation"] in zh_catalog.MESSAGES, name


def test_memory_seeded_role_is_not_configured(tmp_env: Path, everos_isolated: Path) -> None:
    """A half-configured role does not count as configured.

    The shape changed but the hazard did not: the shipped everos.toml seeds each
    section with a model and an empty api_key, and a gate that answered "yes" to
    that sent the wizard's Back step round forever. raven records the pair itself
    now, so half is a model pinned to a vendor with no usable credential -- and
    the seeded file, which raven no longer reads for this, is not configuration
    at all.
    """
    import json

    # The seeded file, which used to be the whole question, now answers nothing.
    # Written directly: raven's own writers cannot address these sections any
    # more, which is the point.
    everos_isolated.parent.mkdir(parents=True, exist_ok=True)
    everos_isolated.write_text('[llm]\nmodel = "openai/gpt-4.1-mini"\napi_key = ""\n', encoding="utf-8")
    assert onboard_everos._everos_role_configured("llm") is False

    raw = json.loads(tmp_env.read_text(encoding="utf-8")) if tmp_env.is_file() else {}
    raw.setdefault("providers", {})["deepseek"] = {"apiBase": "https://api.deepseek.com/v1"}
    raw.setdefault("plugins", {}).setdefault("config", {}).setdefault("everos-memory", {})["llm"] = {
        "model": "deepseek-chat",
        "provider": "deepseek",
    }
    tmp_env.write_text(json.dumps(raw), encoding="utf-8")
    # Pinned, but the vendor has no key: still half.
    assert onboard_everos._everos_role_configured("llm") is False

    raw["providers"]["deepseek"]["apiKey"] = "sk-real"
    tmp_env.write_text(json.dumps(raw), encoding="utf-8")
    assert onboard_everos._everos_role_configured("llm") is True


def test_memory_required_role_back_reaches_give_up_menu(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Backing out of the picker must offer the give-up exit even when the
    shipped everos.toml template already seeded a model with an empty api_key —
    otherwise Back re-asks the provider picker forever."""
    _seed_everos_role("llm", model="openai/gpt-4.1-mini", provider="openrouter")

    import questionary

    asked: list[str] = []

    class _FQ:
        def __init__(self, *a: object, **kw: object) -> None:
            values = [getattr(c, "value", None) for c in kw.get("choices", [])]  # type: ignore[union-attr]
            self._can_abort = "abort" in values

        def ask(self) -> object:
            asked.append("give-up" if self._can_abort else "picker")
            assert len(asked) <= 4, f"Back re-asked the picker instead of offering an exit: {asked}"
            return "abort" if self._can_abort else onboard_commands._BACK

    monkeypatch.setattr(questionary, "select", _FQ)

    out = onboard_everos._config_everos_role(section="llm", main_model=None, non_interactive=False, warnings=[])
    assert out is onboard_everos._ABORT_EVEROS
    assert asked == ["picker", "give-up"]


def test_model_openai_compatible_heuristic(tmp_env: Path) -> None:
    """Compat heuristic gates whether the memory LLM can reuse the main model.

    Host knowledge about providers, lent to the screen through ``OnboardUI``.
    """
    from raven.config.update_providers import resolve_main_model

    def f(model: str | None) -> bool:
        return bool(resolve_main_model(model or "")["openai_compatible"])

    assert f("openai/gpt-4o-mini")
    assert f("openrouter/anthropic/claude-sonnet-4-5")
    assert f("deepseek/deepseek-chat")
    assert not f("anthropic/claude-sonnet-4-5")
    assert not f("gemini/gemini-2.5-flash")
    assert not f(None)
    # A bare id with no configured custom provider isn't recognized.
    assert not f("qwen-max")


def test_custom_model_reuse_is_compatible(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A custom endpoint's bare model is reusable; the provider picker
    defaults to the matching provider and reuses its key."""
    from raven.config.update_providers import resolve_main_model, set_provider_fields

    set_provider_fields("custom", {"api_key": "sk-cust", "api_base": "https://my-llm/v1"})
    creds = resolve_main_model("qwen-max")
    assert creds["openai_compatible"]
    assert creds["provider"] == "custom"
    assert creds["model"] == "qwen-max"
    assert creds["api_key"] == "sk-cust"
    assert creds["base_url"] == "https://my-llm/v1"


# --------------------------------------------------------------------------- scancode channels


def test_channel_uses_interactive_login_real_specs() -> None:
    """Scancode channels (WhatsApp / WeChat) report interactive_login; others don't."""
    f = onboard_channels._channel_uses_interactive_login
    assert f("whatsapp") is True
    assert f("weixin") is True
    assert f("telegram") is False


def test_channel_order_overseas_common_before_domestic() -> None:
    """Curated picker order: US/global-common → China-common → uncommon tail.

    (Reordered from the old domestic-first layout.)
    """
    names = onboard_channels._ordered_channel_names()
    # US/global-common lead the list, ahead of the China-common group.
    for overseas in ("telegram", "discord", "slack", "whatsapp"):
        for domestic in ("weixin", "wecom", "feishu", "dingtalk", "qq"):
            assert names.index(overseas) < names.index(domestic)
    # China-common still come before the less-common tail (matrix / email).
    for domestic in ("weixin", "feishu"):
        for tail in ("matrix", "email"):
            assert names.index(domestic) < names.index(tail)


def test_scancode_login_success_enables_channel(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A successful scancode login enables the channel and asks no schema fields."""
    # Stub the adapter's async login to succeed.
    monkeypatch.setattr(
        "raven.channels.adapters.weixin.channel.WeixinChannel.login",
        _async_return(True),
    )
    # Guard: the reflected-schema prompt must NOT be used for scancode channels.
    monkeypatch.setattr(onboard_channels, "_prompt_channel_fields", _must_not_call("_prompt_channel_fields"))

    onboard_channels._scancode_login("weixin")
    data = json.loads(tmp_env.read_text())
    assert data["channels"]["weixin"]["enabled"] is True


def test_scancode_login_retry_then_success(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Login fails once → 'retry' submenu choice → second attempt succeeds."""
    results = iter([False, True])
    monkeypatch.setattr(
        "raven.channels.adapters.weixin.channel.WeixinChannel.login",
        _async_iter(results),
    )
    # Failure submenu: choose retry first; second login succeeds so menu isn't
    # reached again.
    monkeypatch.setattr(
        _onboard_shared,
        "_failure_choice",
        lambda options, *, non_interactive: "retry",
    )
    onboard_channels._scancode_login("weixin")
    data = json.loads(tmp_env.read_text())
    assert data["channels"]["weixin"]["enabled"] is True


def test_scancode_login_skip_reverts_enable(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """'skip' on a failed scan reverts the enable so the channel isn't shown as
    connected (config section is kept for a later `raven channels login`)."""
    monkeypatch.setattr(
        "raven.channels.adapters.weixin.channel.WeixinChannel.login",
        _async_return(False),
    )
    monkeypatch.setattr(
        _onboard_shared,
        "_failure_choice",
        lambda options, *, non_interactive: "skip",
    )
    onboard_channels._scancode_login("weixin")
    data = json.loads(tmp_env.read_text())
    # Not logged in → disabled, so it never falsely shows as connected.
    assert data["channels"]["weixin"]["enabled"] is False


def test_add_one_channel_routes_scancode(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`_add_one_channel` sends a scancode channel to login, NOT schema prompts."""
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: "weixin")
    monkeypatch.setattr(onboard_channels, "_select_channel", lambda: "weixin")
    routed: list[str] = []
    monkeypatch.setattr(onboard_channels, "_scancode_login", lambda c, **kw: routed.append(c))
    monkeypatch.setattr(onboard_channels, "_prompt_channel_fields", _must_not_call("_prompt_channel_fields"))
    onboard_channels._add_one_channel()
    assert routed == ["weixin"]


def test_scancode_login_node_missing_skip(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """WhatsApp with no Node/npm shows the install menu (NOT the QR menu); skip
    reverts the enable; the adapter's login is never called."""
    monkeypatch.setattr(onboard_channels, "_node_runtime_missing", lambda c: True)
    # The Node-missing menu is distinct from the QR menu — assert its options
    # (no 're-show QR') and that login is never reached.
    captured: dict[str, list] = {}

    def _fc(options, *, non_interactive):
        captured["labels"] = [label for label, _ in options]
        return "skip"

    monkeypatch.setattr(_onboard_shared, "_failure_choice", _fc)
    monkeypatch.setattr(
        "raven.channels.adapters.whatsapp.channel.WhatsAppChannel.login",
        _must_not_call("WhatsAppChannel.login"),
    )
    onboard_channels._scancode_login("whatsapp")
    data = json.loads(tmp_env.read_text())
    # Not logged in → reverted to disabled.
    assert data["channels"]["whatsapp"]["enabled"] is False
    # Install-then-retry menu, not "Re-show QR code".
    assert any("install" in lbl.lower() for lbl in captured["labels"])
    assert not any("qr" in lbl.lower() for lbl in captured["labels"])


def test_scancode_login_node_missing_retry_then_present(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Node-missing → 'retry' re-checks; once npm appears, login runs."""
    missing = iter([True, False])  # first check missing, then present
    monkeypatch.setattr(onboard_channels, "_node_runtime_missing", lambda c: next(missing))
    monkeypatch.setattr(
        _onboard_shared,
        "_failure_choice",
        lambda options, *, non_interactive: "retry",
    )
    monkeypatch.setattr(
        "raven.channels.adapters.whatsapp.channel.WhatsAppChannel.login",
        _async_return(True),
    )
    onboard_channels._scancode_login("whatsapp")
    data = json.loads(tmp_env.read_text())
    assert data["channels"]["whatsapp"]["enabled"] is True


def test_scancode_login_says_the_whatsapp_wait_is_bounded(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The shared line must not promise an unbounded wait: WhatsApp gives up
    after five minutes, and the wizard says so before the scan starts."""
    monkeypatch.setattr(onboard_channels, "_node_runtime_missing", lambda _channel: False)
    monkeypatch.setattr(
        "raven.channels.adapters.whatsapp.channel.WhatsAppChannel.login",
        _async_return(True),
    )

    onboard_channels._scancode_login("whatsapp")

    out = " ".join(capsys.readouterr().out.split())
    assert "five minutes" in out


def test_the_whatsapp_wait_note_is_translated() -> None:
    note = " WhatsApp stops waiting after five minutes."
    assert zh_catalog.MESSAGES[note] != note


# --------------------------------------------------------------------------- multi-provider add/remove


def test_provider_remove_clears_key(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Removing a provider clears its api_key (disable, not hard-delete)."""
    from raven.config.update_providers import set_provider_fields

    set_provider_fields("openai", {"api_key": "sk-a"})
    set_provider_fields("anthropic", {"api_key": "sk-b"})

    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    # pick anthropic → remove → back
    select_answers = iter(["anthropic", "remove", onboard_commands._BACK])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(select_answers)))

    onboard_commands._manage_existing_providers(non_interactive=False)
    data = json.loads(tmp_env.read_text())
    assert not data["providers"]["anthropic"].get("apiKey")
    assert data["providers"]["openai"]["apiKey"] == "sk-a"
    # openai still counts as configured; anthropic no longer does.
    assert onboard_commands._configured_providers() == ["openai"]


def test_provider_picker_back_sentinel(monkeypatch: pytest.MonkeyPatch) -> None:
    """The provider picker surfaces a back sentinel choice."""
    import questionary

    captured: dict[str, list] = {}

    class _FQ:
        def ask(self):
            return onboard_commands._BACK

    def _select(message, choices, **kw):
        captured["values"] = [getattr(c, "value", None) for c in choices]
        return _FQ()

    monkeypatch.setattr(questionary, "select", _select)
    result = onboard_commands._select_provider()
    assert result is onboard_commands._BACK
    assert onboard_commands._BACK in captured["values"]


# --------------------------------------------------------------------------- back navigation (state machine)


def test_back_navigation_rewinds_one_screen(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A screen returning _BACK rewinds the state machine by one index."""
    calls: list[str] = []

    def _s1(**_):
        calls.append("s1")
        return None

    def _s2(**_):
        calls.append("s2")
        # First visit to s2 goes back; second proceeds.
        return onboard_commands._BACK if calls.count("s2") == 1 else None

    def _s3(**_):
        calls.append("s3")
        return None

    monkeypatch.setattr(onboard_commands, "_check_tty_or_die", lambda non_interactive: None)
    monkeypatch.setattr(onboard_commands, "_pick_language", lambda: None)
    monkeypatch.setattr(onboard_commands, "_handle_existing_config", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_bootstrap_empty_config", lambda: None)
    monkeypatch.setattr(onboard_commands, "_step1_provider", _s1)
    monkeypatch.setattr(onboard_commands, "_step2_sandbox", _s2)
    monkeypatch.setattr(onboard_channels, "_step3_channel", _s3)
    monkeypatch.setattr(onboard_commands, "_step4_memory", lambda **_: None)
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step6_subagents", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step7_import", lambda **_: None)

    onboard_commands.run_wizard(non_interactive=False)
    # s2 returns BACK once → s1 replays → s2 again → forward.
    assert calls == ["s1", "s2", "s1", "s2", "s3"]


def test_first_screen_back_does_not_skip_step1(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_verify, stub_step3
) -> None:
    """BUG-1 regression: Back on the first screen must NOT skip required Step 1.

    Drives the REAL ``_step1_provider``: the picker first returns the back
    sentinel (which used to fall through and skip provider config entirely,
    leaving config unpopulated and re-tripping the gate), then a real provider.
    The wizard must re-display Step 1 and only advance once a provider+model
    are written.
    """
    picks = iter([onboard_commands._BACK, "openai"])
    monkeypatch.setattr(onboard_commands, "_check_tty_or_die", lambda non_interactive: None)
    monkeypatch.setattr(onboard_commands, "_pick_language", lambda: None)
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: next(picks))
    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda provider, **kw: "sk-back-test")
    monkeypatch.setattr(onboard_commands, "_pick_model", lambda provider, spec, **_: spec.default_model)
    # Optional steps are no-ops here; we only assert Step 1 wasn't skipped.
    monkeypatch.setattr(onboard_commands, "_step2_sandbox", lambda **_: None)
    monkeypatch.setattr(onboard_channels, "_step3_channel", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step4_memory", lambda **_: None)
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step6_subagents", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step7_import", lambda **_: None)

    onboard_commands.run_wizard(non_interactive=False)

    # Provider + model were written despite the first Back — config is populated,
    # so the gate would NOT re-trigger (no infinite loop).
    data = json.loads(tmp_env.read_text())
    assert data["providers"]["openai"]["apiKey"] == "sk-back-test"
    assert data["agents"]["defaults"]["model"] == "openai/gpt-5.5"
    assert onboard_commands._is_config_populated() is True


def test_switch_provider_returns_to_picker_keeps_steps(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_step3
) -> None:
    """BUG-2 regression: 'Switch provider' on a verify failure re-runs the
    picker instead of exiting the whole wizard."""
    # First provider verify fails, second succeeds.
    calls = {"n": 0}

    def _verify(name, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "ok": False,
                "status": "invalid_key",
                "models_count": None,
                "model_ids": None,
                "elapsed_ms": 1,
                "error": "401",
            }
        return {"ok": True, "status": "valid", "models_count": 0, "model_ids": [], "elapsed_ms": 1}

    monkeypatch.setattr("raven.config.update_providers.test_provider", _verify)
    monkeypatch.setattr(onboard_commands, "_check_tty_or_die", lambda non_interactive: None)
    monkeypatch.setattr(onboard_commands, "_pick_language", lambda: None)
    # Picker returns anthropic first (fails), then openai (succeeds on switch).
    picks = iter(["anthropic", "openai"])
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: next(picks))
    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda provider, **kw: f"sk-{provider}")
    monkeypatch.setattr(onboard_commands, "_pick_model", lambda provider, spec, **_: spec.default_model)
    # On the failure submenu, choose "switch".
    monkeypatch.setattr(onboard_commands, "_failure_choice", lambda options, *, non_interactive: "switch")
    monkeypatch.setattr(onboard_commands, "_step2_sandbox", lambda **_: None)
    monkeypatch.setattr(onboard_channels, "_step3_channel", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step4_memory", lambda **_: None)
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step6_subagents", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step7_import", lambda **_: None)

    # Should complete (not raise typer.Exit) — steps 2/3/4 ran.
    onboard_commands.run_wizard(non_interactive=False)
    data = json.loads(tmp_env.read_text())
    # Switched to openai; its key written, default model is openai's.
    assert data["providers"]["openai"]["apiKey"] == "sk-openai"
    assert data["agents"]["defaults"]["model"] == "openai/gpt-5.5"


def test_step1_bare_key_refused_vendor_rewinds_to_picker(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_verify, stub_step3, capsys: pytest.CaptureFixture
) -> None:
    """Picking a vendor the refusal table marks unconfigurable by a bare key
    (chatgpt: it authenticates through Raven's own OAuth path instead) prints
    the reason and rewinds to the picker via the wizard's existing back
    mechanism, the same one 'Switch provider' uses -- instead of prompting for
    a key that would never authenticate.
    """
    picks = iter(["chatgpt", "openai"])
    key_prompts: list[str] = []
    monkeypatch.setattr(onboard_commands, "_check_tty_or_die", lambda non_interactive: None)
    monkeypatch.setattr(onboard_commands, "_pick_language", lambda: None)
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: next(picks))

    def _fake_prompt_api_key(provider, **kw):
        key_prompts.append(provider)
        return f"sk-{provider}"

    monkeypatch.setattr(onboard_commands, "_prompt_api_key", _fake_prompt_api_key)
    monkeypatch.setattr(onboard_commands, "_pick_model", lambda provider, spec, **_: spec.default_model)
    monkeypatch.setattr(onboard_commands, "_step2_sandbox", lambda **_: None)
    monkeypatch.setattr(onboard_channels, "_step3_channel", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step4_memory", lambda **_: None)
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step6_subagents", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step7_import", lambda **_: None)

    onboard_commands.run_wizard(non_interactive=False)

    out = " ".join(capsys.readouterr().out.split())
    from raven.providers.auth import key_refusal

    assert " ".join(key_refusal("chatgpt").split()) in out
    # The refused vendor never reached the key prompt at all.
    assert key_prompts == ["openai"]
    data = json.loads(tmp_env.read_text())
    assert "chatgpt" not in data.get("providers", {})
    assert data["providers"]["openai"]["apiKey"] == "sk-openai"
    assert data["agents"]["defaults"]["model"] == "openai/gpt-5.5"


def test_collect_credentials_gigachat_hints_key_shape_before_prompting(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """GigaChat *can* be configured by a bare key -- it's just an unusual one
    (base64(client_id:client_secret)) -- so the wizard hints at its shape
    instead of refusing it."""
    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda provider, **kw: "Z2lnYWNoYXQ6c2VjcmV0")

    result = onboard_commands._collect_credentials(
        "gigachat",
        is_oauth=False,
        is_custom=False,
        is_local=False,
        api_key=None,
        base_url=None,
        model=None,
        non_interactive=False,
    )

    assert result is None
    out = " ".join(capsys.readouterr().out.split())
    assert "base64(client_id:client_secret)" in out
    data = json.loads(tmp_env.read_text())
    assert data["providers"]["gigachat"]["apiKey"] == "Z2lnYWNoYXQ6c2VjcmV0"


def test_add_provider_keeps_existing(tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_verify, stub_step3) -> None:
    """Adding a second provider in the existing-config entry doesn't drop the first."""
    _seed_provider("openai", "sk-first", "openai/gpt-4o-mini")

    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    # Entry menu: "add" once, then "done".
    entry_answers = iter(["add", "done"])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(entry_answers)))
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: "anthropic")
    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda provider, **kw: "sk-second")
    monkeypatch.setattr(onboard_commands, "_pick_model", lambda provider, spec, **_: spec.default_model)

    onboard_commands._step1_provider(
        provider=None,
        api_key=None,
        base_url=None,
        model=None,
        non_interactive=False,
        warnings=[],
    )

    data = json.loads(tmp_env.read_text())
    assert data["providers"]["openai"]["apiKey"] == "sk-first"
    assert data["providers"]["anthropic"]["apiKey"] == "sk-second"


def test_configure_existing_model_non_interactive_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Headless callers can't pick a model interactively, so the helper bails."""
    called = {"verify": False}
    monkeypatch.setattr(onboard_commands, "_verify_provider", lambda *a, **k: called.__setitem__("verify", True))

    assert onboard_commands._configure_existing_provider_model(non_interactive=True) is False
    assert called["verify"] is False


def test_configure_existing_model_no_configured_provider_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    """With nothing configured the provider list is empty, so there's nothing to pick."""
    monkeypatch.setattr(onboard_commands, "_configured_providers", lambda: [])

    assert onboard_commands._configure_existing_provider_model(non_interactive=False) is False


def _patch_single_provider_pick(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    """Make the provider ``select`` return ``provider`` and list it as configured."""
    import questionary

    class _FQ:
        def ask(self) -> str:
            return provider

    monkeypatch.setattr(onboard_commands, "_configured_providers", lambda: [provider])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())


def test_configure_existing_model_happy_path_persists_and_returns_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ok -> pick model -> persist -> test probe ok -> True."""
    _patch_single_provider_pick(monkeypatch, "minimax_global")
    monkeypatch.setattr(
        onboard_commands, "_verify_provider", lambda *a, **k: (True, "valid", ["minimax-global/MiniMax-M3"])
    )
    monkeypatch.setattr(onboard_commands, "_pick_model", lambda provider, spec, **_: "minimax-global/MiniMax-M3")
    persisted: list[str] = []
    monkeypatch.setattr(onboard_commands, "_persist_default_model", lambda m, provider: persisted.append((m, provider)))
    monkeypatch.setattr(onboard_commands, "_run_test_probe", lambda *a, **k: "ok")

    assert onboard_commands._configure_existing_provider_model(non_interactive=False) is True
    # The pin travels with the model: writing one without the other leaves the
    # wizard's own choice routed to whatever was pinned before.
    assert persisted == [("minimax-global/MiniMax-M3", "minimax_global")]


def test_configure_existing_model_verify_failure_returns_false_without_persist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed connectivity check aborts before any model is written."""
    _patch_single_provider_pick(monkeypatch, "openai")
    monkeypatch.setattr(onboard_commands, "_verify_provider", lambda *a, **k: (False, "invalid_key", None))
    persisted: list[str] = []
    monkeypatch.setattr(onboard_commands, "_persist_default_model", lambda m, provider: persisted.append((m, provider)))

    assert onboard_commands._configure_existing_provider_model(non_interactive=False) is False
    assert persisted == []


def test_configure_existing_model_reauth_delegates_to_oauth_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe asking for re-auth hands off to the OAuth login and returns its result."""
    _patch_single_provider_pick(monkeypatch, "minimax_global")
    monkeypatch.setattr(onboard_commands, "_verify_provider", lambda *a, **k: (True, "valid", []))
    monkeypatch.setattr(onboard_commands, "_pick_model", lambda provider, spec, **_: "minimax-global/MiniMax-M3")
    monkeypatch.setattr(onboard_commands, "_persist_default_model", lambda m, provider: None)
    monkeypatch.setattr(onboard_commands, "_run_test_probe", lambda *a, **k: "reauth")
    login_calls: list[str] = []
    monkeypatch.setattr(onboard_commands, "_run_oauth_login", lambda p: login_calls.append(p) or True)

    assert onboard_commands._configure_existing_provider_model(non_interactive=False) is True
    assert login_calls == ["minimax_global"]


def test_step1_model_action_invokes_existing_model_config(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The step-1 'Choose default model' action routes to the helper, then 'done' exits."""
    _seed_provider("openai", "sk-seed", "openai/gpt-4o-mini")

    import questionary

    class _FQ:
        def __init__(self, a: str) -> None:
            self._a = a

        def ask(self) -> str:
            return self._a

    entry_answers = iter(["model", "done"])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(entry_answers)))
    calls: list[bool] = []
    monkeypatch.setattr(
        onboard_commands,
        "_configure_existing_provider_model",
        lambda *, non_interactive: calls.append(non_interactive) or True,
    )

    onboard_commands._step1_provider(
        provider=None,
        api_key=None,
        base_url=None,
        model=None,
        non_interactive=False,
        warnings=[],
    )

    assert calls == [False]


def test_skip_memory_disables_backend_effective(tmp_env: Path, everos_isolated: Path, stub_verify, stub_step3) -> None:
    """BUG-3 regression: --skip-memory leaves effective memory.backend=None
    (schema default is 'everos', which would activate EverOS without models)."""
    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-fake",
            "--skip-channel",
            "--skip-memory",
            "--yes",
        ],
    )
    assert r.exit_code == 0, r.stdout
    from raven.config.raven import load_raven_config

    assert load_raven_config().memory.backend is None


def test_fresh_bootstrap_defaults_memory_backend_everos(
    tmp_env: Path, stub_verify, stub_step3, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh config seeds memory.backend="everos" (schema default). EverOS
    degrades gracefully without models, and Step 4 / the skip-guard resolve it
    back to None when memory is opted out or left unconfigured."""
    onboard_commands._bootstrap_empty_config()
    from raven.config.raven import load_raven_config

    assert load_raven_config().memory.backend == "everos"


def test_fresh_bootstrap_records_the_skill_hub_opt_in(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bootstrap records nothing the user did not set, with one exception: the
    Skill Hub opt-in. The URL itself is a schema default, so the file carries
    the switch and nothing else."""
    onboard_commands._bootstrap_empty_config()
    data = json.loads(tmp_env.read_text())
    assert "memory" not in data
    assert "plugins" not in data
    assert data["skillForge"] == {"router": {"hub": {"enabled": True}}}
    from raven.config.raven import load_raven_config

    rc = load_raven_config()
    assert rc.memory.backend == "everos"  # from the declaration, not the file
    assert rc.skill_forge.router.hub.endpoint == "https://skillhub.evermind.ai"


def test_bootstrap_leaves_a_preexisting_config_alone(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A config that predates the extension blocks is not backfilled: what the
    user set stays byte-for-byte, and the keys they never set answer from the
    declarations instead of being materialized. The Skill Hub opt-in is the one
    documented exception -- onboarding is where a fresh install records it."""
    tmp_env.write_text(
        json.dumps(
            {
                "providers": {"openai": {"apiKey": "sk-keep"}},
                "agents": {"defaults": {"model": "openai/gpt-4o"}},
                "memory": {"backend": "everos", "memoryTopK": 20},
            }
        )
    )

    onboard_commands._bootstrap_empty_config()
    data = json.loads(tmp_env.read_text())

    assert data["providers"]["openai"]["apiKey"] == "sk-keep"
    assert data["memory"]["backend"] == "everos"
    assert data["memory"]["memoryTopK"] == 20
    assert "userId" not in data["memory"]  # not backfilled
    assert "plugins" not in data
    assert data["skillForge"] == {"router": {"hub": {"enabled": True}}}
    from raven.config.raven import load_raven_config

    rc = load_raven_config()
    assert rc.memory.memory_top_k == 20  # the user's value


def test_bootstrap_keeps_a_configured_hub_endpoint(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_env.write_text(
        json.dumps({"skillForge": {"router": {"hub": {"endpoint": "https://hub.internal.test", "apiKey": "k"}}}})
    )

    onboard_commands._bootstrap_empty_config()

    hub = json.loads(tmp_env.read_text())["skillForge"]["router"]["hub"]
    assert hub == {"endpoint": "https://hub.internal.test", "apiKey": "k", "enabled": True}


def test_bootstrap_honours_an_explicit_null_hub_endpoint(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A null endpoint is the way a user keeps the Hub off across a repeat
    onboard; the opt-in must not read it as "unset" and turn it back on."""
    tmp_env.write_text(json.dumps({"skillForge": {"router": {"hub": {"endpoint": None}}}}))

    onboard_commands._bootstrap_empty_config()

    assert json.loads(tmp_env.read_text())["skillForge"]["router"]["hub"] == {"endpoint": None}


def test_bootstrap_does_not_re_enable_a_switched_off_hub(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A config that switched the source off stays off after a repeat onboard."""
    tmp_env.write_text(json.dumps({"skillForge": {"router": {"hub": {"enabled": False}}}}))

    onboard_commands._bootstrap_empty_config()

    hub = json.loads(tmp_env.read_text())["skillForge"]["router"]["hub"]
    assert hub == {"enabled": False}
    from raven.config.raven import load_raven_config

    assert load_raven_config().skill_forge.router.hub.enabled is False


def test_bootstrap_says_what_turning_skill_hub_search_on_sends(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Onboarding is the opt-in, so it is where the reader hears what the
    opt-in sends, where to, and how to stop it."""
    onboard_commands._bootstrap_empty_config()

    out = " ".join(capsys.readouterr().out.split())
    assert "Skill Hub search is on" in out
    assert "sends text from your conversation to https://skillhub.evermind.ai" in out
    assert "skillForge.router.hub.enabled" in out


@pytest.mark.parametrize(
    "hub",
    [{"enabled": False}, {"endpoint": None}],
    ids=["switched off", "explicit null"],
)
def test_bootstrap_says_nothing_about_skill_hub_when_it_is_off(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], hub: dict
) -> None:
    tmp_env.write_text(json.dumps({"skillForge": {"router": {"hub": hub}}}))

    onboard_commands._bootstrap_empty_config()

    assert "Skill Hub" not in capsys.readouterr().out


def test_bootstrap_names_a_configured_endpoint_in_the_notice(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tmp_env.write_text(json.dumps({"skillForge": {"router": {"hub": {"endpoint": "https://hub.internal.test"}}}}))

    onboard_commands._bootstrap_empty_config()

    out = " ".join(capsys.readouterr().out.split())
    assert "sends text from your conversation to https://hub.internal.test" in out


def test_bootstrap_disclosure_uses_the_resolved_endpoint(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``RAVEN_SKILLHUB_URL`` moves where the loop sends the text, so the opt-in
    disclosure has to name that address rather than the config's."""
    monkeypatch.setenv("RAVEN_SKILLHUB_URL", "https://staging.hub.test")

    onboard_commands._bootstrap_empty_config()

    out = " ".join(capsys.readouterr().out.split())
    assert "sends text from your conversation to https://staging.hub.test" in out


def test_bootstrap_disclosure_says_the_source_is_off_when_the_override_is_refused(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The client refuses the override and does not fall back to the
    marketplace, so the disclosure must not name any destination."""
    monkeypatch.setenv("RAVEN_SKILLHUB_URL", "http://staging.hub.test")

    onboard_commands._bootstrap_empty_config()

    out = " ".join(capsys.readouterr().out.split())
    assert "sends text from your conversation" not in out
    assert "RAVEN_SKILLHUB_URL was refused" in out


def _onboard_once() -> Any:
    return runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "openai",
            "--api-key",
            "sk-fake",
            "--skip-channel",
            "--skip-memory",
            "--yes",
        ],
    )


def test_onboard_materializes_the_a2a_face(tmp_env: Path, everos_isolated: Path, stub_verify, stub_step3) -> None:
    """A finished install provisions the A2A credential and leaves the face shut.

    The token is the one write that cannot come from a schema default: it is
    per-install secret material, and an empty one refuses every caller. Opening
    a listening face is a separate decision, so the wizard mints and stops.
    """
    r = _onboard_once()
    assert r.exit_code == 0, r.stdout

    server = json.loads(tmp_env.read_text())["a2a"]["server"]
    assert "enabled" not in server
    assert len(server["token"]) >= 40
    # A provisioned-but-closed face is only useful if the operator is told how
    # to open it, so the closing recap carries the command rather than a bare
    # "off" they would have to go looking for.
    assert "A2A" in r.stdout
    assert "a2a enable" in r.stdout


def test_onboard_writes_the_a2a_token_owner_only(tmp_env: Path, everos_isolated: Path, stub_verify, stub_step3) -> None:
    """Nothing else narrows config.json -- it is created under the umask, 0644
    under the common one -- so the wizard must not leave an execution-granting
    bearer token in a world-readable file.
    """
    assert _onboard_once().exit_code == 0

    assert tmp_env.stat().st_mode & 0o777 == 0o600


def test_reonboarding_does_not_rotate_the_a2a_token(
    tmp_env: Path, everos_isolated: Path, stub_verify, stub_step3
) -> None:
    """Re-running the wizard is routine; invalidating credentials already handed
    to peers is not.
    """
    assert _onboard_once().exit_code == 0
    first = json.loads(tmp_env.read_text())["a2a"]["server"]["token"]

    assert _onboard_once().exit_code == 0

    assert json.loads(tmp_env.read_text())["a2a"]["server"]["token"] == first


def test_prompt_channel_fields_gates_skip_on_required(monkeypatch: pytest.MonkeyPatch) -> None:
    """Optional fields get an ``(optional)`` label + skip hint; a required field
    that is not the first prompt (feishu ``app_secret``) must NOT show a skip
    hint. Regression guard for the ``idx>0`` heuristic that told users they
    could skip a required credential.
    """
    import questionary

    monkeypatch.setattr(i18n, "_language", "en")
    captured: list[tuple[str, Any]] = []

    class _Prompt:
        def __init__(self, label: str, placeholder: Any = None, **_: Any) -> None:
            self._label = label
            self._placeholder = placeholder

        def ask(self) -> str:
            captured.append((self._label, self._placeholder))
            return "x"  # non-empty: records the field without triggering back/skip

    monkeypatch.setattr(questionary, "text", lambda label, **kw: _Prompt(label, **kw))
    monkeypatch.setattr(questionary, "password", lambda label, **kw: _Prompt(label, **kw))

    onboard_channels._prompt_channel_fields("feishu")

    # promptable order: app_id, app_secret (both required), encrypt_key, verification_token (optional)
    def _ph_text(placeholder: Any) -> Any:
        return placeholder[0][1] if placeholder else None

    app_id_lbl, app_id_ph = captured[0]
    app_secret_lbl, app_secret_ph = captured[1]
    encrypt_lbl, encrypt_ph = captured[2]

    assert "(optional)" not in app_id_lbl
    assert "(optional)" not in app_secret_lbl
    assert "(optional)" in encrypt_lbl

    assert "back" in _ph_text(app_id_ph)  # first field: rewind affordance
    assert app_secret_ph is None  # required later field: no skip hint
    assert "skip" in _ph_text(encrypt_ph)  # optional field: skip hint


# --------------------------------------------------------------------------- step 5 (sub-agents)


def test_total_steps_is_seven() -> None:
    # sub-agents + import took the wizard from 4 to 6; web tool keys made it 7.
    # The progress dots + "Step n/N" header derive from this constant.
    assert onboard_commands._TOTAL_STEPS == 7


def test_step6_skip_or_non_interactive_never_configures(monkeypatch: pytest.MonkeyPatch) -> None:
    # Both the --skip-subagents and non-interactive paths must return without
    # entering the interactive configure flow (which would hit questionary/disk).
    import raven.cli.subagent_setup as setup

    calls: list = []
    monkeypatch.setattr(setup, "configure_subagents", lambda **k: calls.append(k))
    assert onboard_commands._step6_subagents(skip=True, non_interactive=False, warnings=[]) is None
    assert onboard_commands._step6_subagents(skip=False, non_interactive=True, warnings=[]) is None
    assert calls == []


def test_step6_interactive_delegates_to_shared_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    import raven.cli.subagent_setup as setup

    seen: dict = {}
    monkeypatch.setattr(setup, "configure_subagents", lambda **k: seen.update(k) or 0)
    onboard_commands._step6_subagents(skip=False, non_interactive=False, warnings=["w"])
    assert seen.get("non_interactive") is False and seen.get("warnings") == ["w"]


def _trace_screens(monkeypatch: pytest.MonkeyPatch, seen: list[str]) -> None:
    """Replace every screen with a recorder, so only the order is under test."""
    for mod, name in (
        (onboard_commands, "_step1_provider"),
        (onboard_commands, "_step2_sandbox"),
        (onboard_channels, "_step3_channel"),
        (onboard_commands, "_step4_memory"),
        (onboard_web, "_step5_web"),
        (onboard_commands, "_step6_subagents"),
        (onboard_commands, "_step7_import"),
    ):
        monkeypatch.setattr(mod, name, (lambda label: lambda **_: seen.append(label))(name))


def test_wizard_runs_the_web_step_between_memory_and_subagents(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Order is load-bearing, not cosmetic.

    The keys have to be on disk before Step 6 offers to set up the sub-agent
    folders, because that is the step whose launchers fall back to the host's
    config for exactly these two values.
    """
    seen: list[str] = []
    _trace_screens(monkeypatch, seen)

    onboard_commands.run_wizard(non_interactive=True, show_next_steps=False)

    assert seen == [
        "_step1_provider",
        "_step2_sandbox",
        "_step3_channel",
        "_step4_memory",
        "_step5_web",
        "_step6_subagents",
        "_step7_import",
    ]


def test_skip_web_reaches_the_web_step(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    _trace_screens(monkeypatch, [])
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **kw: seen.update(kw))

    onboard_commands.run_wizard(non_interactive=True, skip_web=True, show_next_steps=False)

    assert seen["skip"] is True


def test_web_key_flags_reach_the_web_step(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    _trace_screens(monkeypatch, [])
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **kw: seen.update(kw))

    onboard_commands.run_wizard(
        non_interactive=True,
        serper_api_key="sk-flag",
        jina_api_key="jina-flag",
        show_next_steps=False,
    )

    assert seen["serper_api_key"] == "sk-flag"
    assert seen["jina_api_key"] == "jina-flag"


def test_onboard_cli_writes_the_keys_passed_as_flags(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, stub_verify
) -> None:
    """End to end: the typer options exist and land in config.

    A non-interactive run auto-skips the screen, so without the flags being
    honoured past that skip this invocation would accept them and write nothing.
    """
    monkeypatch.setattr(onboard_commands, "_check_tty_or_die", lambda non_interactive: None)
    monkeypatch.setattr(onboard_commands, "_step6_subagents", lambda **_: None)
    monkeypatch.setattr(onboard_commands, "_step7_import", lambda **_: None)

    r = runner.invoke(
        app,
        [
            "onboard",
            "--non-interactive",
            "--provider",
            "anthropic",
            "--api-key",
            "sk-int-test",
            "--serper-api-key",
            "sk-flag",
            "--jina-api-key",
            "jina-flag",
        ],
    )
    assert r.exit_code == 0, r.stdout

    web = json.loads(tmp_env.read_text())["tools"]["web"]
    assert web["providers"]["serper"]["apiKey"] == "sk-flag"
    assert web["providers"]["jina"]["apiKey"] == "jina-flag"


def test_load_raw_config_raises_on_malformed(tmp_env: Path) -> None:
    # onboard's read gate must not silently treat a malformed config as empty
    # (which would let it misread state / write over a config with a typo).
    from raven.config.loader import ConfigReadError

    tmp_env.write_text("{  // comment => invalid JSON\n}", encoding="utf-8")
    with pytest.raises(ConfigReadError):
        onboard_commands._load_raw_config()


def test_removal_guard_sees_a_model_saved_under_a_former_name() -> None:
    """The guard exists to stop a removal from orphaning the default model.

    A model id written before the provider was renamed routes to the very
    provider being removed, which is exactly when the warning has to fire.
    """
    from raven.providers.registry import find_by_name

    spec = find_by_name("zai")
    assert onboard_commands._model_routes_to_provider("zhipu/glm-4.6", spec) is True
    assert onboard_commands._model_routes_to_provider("zai/glm-4.6", spec) is True


# ---------------------------------------------------------------------------
# Step 7 — import wizard navigation
# ---------------------------------------------------------------------------


class _ScriptedSelect:
    """A questionary stand-in that answers each prompt from a script.

    The navigation this covers lives entirely in questionary's return values,
    so unlike the rest of this file it cannot be exercised by stubbing a step
    helper. Each answer is matched by a substring of the prompt so a test reads
    as the sequence a user would actually click.
    """

    def __init__(self, answers: list[tuple[str, Any]]) -> None:
        self._answers = list(answers)
        self.asked: list[str] = []
        self.offered: list[tuple[str, list[Any]]] = []
        self.raw_choices: list[tuple[str, list[Any]]] = []
        self.prompt_kwargs: list[tuple[str, dict[str, Any]]] = []

    def select(self, message: str, choices: list[Any] | None = None, **kwargs: Any) -> Any:
        self.asked.append(message)
        # Recorded so a test can assert a choice was actually offered: scripting
        # an answer by prompt text alone would still "work" if the choice that
        # produces it had been deleted from the menu.
        self.offered.append((message, [getattr(c, "value", c) for c in (choices or [])]))
        self.raw_choices.append((message, list(choices or [])))
        # Everything else the prompt was given, verbatim. Swallowed kwargs are
        # invisible defects: while this dropped them, a prompt could lose
        # `style=RAVEN_STYLE` and fall back to questionary's own colours with the
        # suite still green.
        self.prompt_kwargs.append((message, dict(kwargs)))
        for index, (needle, value) in enumerate(self._answers):
            if needle in message:
                self._answers.pop(index)
                return _Answer(value)
        raise AssertionError(f"unscripted prompt: {message!r} (remaining: {self._answers})")

    def values_offered_for(self, needle: str) -> list[Any]:
        return [v for message, values in self.offered if needle in message for v in values]

    @staticmethod
    def Choice(title: str, value: Any = None, **kwargs: Any) -> Any:  # noqa: N802
        # Every keyword survives, not a hand-picked few. `disabled` -- which greys
        # a row and makes the arrow keys skip it -- was droppable with the suite
        # green until it was recorded, and the next keyword to matter would have
        # repeated that. `disabled` is defaulted so a test can read it off any
        # choice without asking whether it was passed.
        return SimpleNamespace(title=title, value=value, **{"disabled": None, **kwargs})


class _Answer:
    def __init__(self, value: Any) -> None:
        self._value = value

    def ask(self) -> Any:
        return self._value


def _import_results() -> list[Any]:
    from raven.importer.types import Platform, ScanResult, SourceKind

    return [
        ScanResult(
            source_key="user-md",
            platform=Platform.HERMES,
            kind=SourceKind.MEMORY_FILE,
            file_paths=(Path("/fake/USER.md"),),
            estimated_size=100,
            mtime=1.0,
        )
    ]


def _import_results_two_platforms() -> list[Any]:
    """One Hermes memory file plus one from Claude Code.

    The single-platform default skips the platform prompt's ambiguity entirely,
    which is the only condition under which "all platforms" means anything.
    """
    from raven.importer.types import Platform, ScanResult, SourceKind

    return [
        *_import_results(),
        ScanResult(
            source_key="claude-md",
            platform=Platform.CLAUDE_CODE,
            kind=SourceKind.MEMORY_FILE,
            file_paths=(Path("/fake/CLAUDE.md"),),
            estimated_size=100,
            mtime=1.0,
        ),
    ]


def _run_import_step(
    monkeypatch: pytest.MonkeyPatch,
    answers: list[tuple[str, Any]],
    results: list[Any] | None = None,
    confirm: bool = True,
) -> _ScriptedSelect:
    scripted = _ScriptedSelect(answers)
    # The step's confirmations are `typer.confirm`, not questionary, so the
    # scripted select cannot answer them and the real one would read the
    # suite's stdin.
    monkeypatch.setattr(typer, "confirm", lambda *_a, **_kw: confirm)
    # The step returns before its first prompt unless EverOS memory is both
    # selected and has its llm and embedding roles configured -- a property of
    # whoever's machine runs the suite, not of the behaviour under test. Left
    # real, these tests pass on a developer box that has onboarded and fail
    # everywhere else, including CI.
    monkeypatch.setattr(onboard_commands, "_memory_enabled", lambda: True)
    monkeypatch.setattr(onboard_commands, "_require_questionary", lambda: scripted)
    monkeypatch.setattr(
        "raven.importer.scanners.scan_all",
        AsyncMock(return_value=_import_results() if results is None else results),
    )
    # A foreground run reads the real config for a memory backend and imports
    # into it -- the same machine-dependence as `_memory_enabled` above, and here
    # it would write to whatever workspace the developer has configured. These
    # tests are about the choices the step makes, not about running an import.
    monkeypatch.setattr(
        "raven.cli.import_commands._build_and_run",
        AsyncMock(return_value=_no_op_import_result()),
    )
    onboard_commands._step7_import(skip=False, non_interactive=False)
    return scripted


def _no_op_import_result() -> Any:
    from raven.cli.import_commands import ImportRunResult
    from raven.importer.orchestrator import ImportSummary

    return ImportRunResult(summary=ImportSummary(total=0, submitted=0, skipped=0, failed=0, errors=[]))


def _patch_skills_only_install(monkeypatch: pytest.MonkeyPatch, workspace: Path, *, confirm: bool = True) -> AsyncMock:
    """Make the skill install a fixed 12, without reading the developer's disk.

    Returns the installer mock so a test can assert it never ran. `confirm`
    answers the `typer.confirm` the copy is gated on -- real, it would read the
    suite's stdin.
    """
    from raven.cli import import_commands
    from raven.importer.skills.installer import SkillImportSummary

    installer = AsyncMock(return_value=SkillImportSummary(total=12, installed=12))
    monkeypatch.setattr(import_commands, "install_skills", installer)
    monkeypatch.setattr(import_commands, "load_config", lambda: SimpleNamespace(workspace_path=workspace))
    monkeypatch.setattr(import_commands, "_importable_skill_count", AsyncMock(return_value=12))
    monkeypatch.setattr(typer, "confirm", lambda *_a, **_kw: confirm)
    return installer


def test_import_step_installs_skills_when_the_scan_finds_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """The wizard is the path every new user takes, and skills never arrive as
    ScanResults. Left unhandled, an install whose only importable data is skills
    is told there is nothing to import -- the same dead end `raven import run`
    already covers, on the entry point that matters more.
    """
    scripted = _ScriptedSelect([("import conversation history", "yes")])
    monkeypatch.setattr(onboard_commands, "_memory_enabled", lambda: True)
    monkeypatch.setattr(onboard_commands, "_require_questionary", lambda: scripted)
    monkeypatch.setattr("raven.importer.scanners.scan_all", AsyncMock(return_value=[]))
    _patch_skills_only_install(monkeypatch, tmp_path)

    onboard_commands._step7_import(skip=False, non_interactive=False)

    out = " ".join(capsys.readouterr().out.split())
    assert "12 installed" in out, out
    assert "No importable data found" not in out
    assert "未找到可导入的数据" not in out


def test_import_step_installs_skills_when_the_tier_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """The tier filter has nothing of the skills' to keep either, so picking the
    memory-files tier on a Hermes install that only has conversations lands on
    the same dead end one prompt later.
    """
    from raven.importer.types import Platform, ScanResult, SourceKind, Tier

    conversation = ScanResult(
        source_key="h1",
        platform=Platform.HERMES,
        kind=SourceKind.CONVERSATION,
        file_paths=(),
        estimated_size=0,
        mtime=0.0,
    )
    scripted = _ScriptedSelect(
        [
            ("import conversation history", "yes"),
            ("Select platform", Platform.HERMES.value),
            ("Select import tier", Tier.MEMORY_FILES),
        ]
    )
    monkeypatch.setattr(onboard_commands, "_memory_enabled", lambda: True)
    monkeypatch.setattr(onboard_commands, "_require_questionary", lambda: scripted)
    monkeypatch.setattr("raven.importer.scanners.scan_all", AsyncMock(return_value=[conversation]))
    _patch_skill_count(monkeypatch, 12)
    _patch_skills_only_install(monkeypatch, tmp_path)

    onboard_commands._step7_import(skip=False, non_interactive=False)

    out = " ".join(capsys.readouterr().out.split())
    assert "12 installed" in out, out
    assert "No items match the selected tier" not in out
    assert "所选档位无匹配项" not in out


def test_the_wizard_asks_before_copying_a_skill_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """The wizard's own "Start?" gate is further down, past the prompts this
    return skips, so declining here is the only thing between the user and a
    directory copy nothing undoes.
    """
    scripted = _ScriptedSelect([("import conversation history", "yes")])
    monkeypatch.setattr(onboard_commands, "_memory_enabled", lambda: True)
    monkeypatch.setattr(onboard_commands, "_require_questionary", lambda: scripted)
    monkeypatch.setattr("raven.importer.scanners.scan_all", AsyncMock(return_value=[]))
    installer = _patch_skills_only_install(monkeypatch, tmp_path, confirm=False)

    onboard_commands._step7_import(skip=False, non_interactive=False)

    installer.assert_not_awaited()
    out = " ".join(capsys.readouterr().out.split())
    assert "About to import 12 skills" in out, out
    assert "12 installed" not in out


def _spawned_argv(
    monkeypatch: pytest.MonkeyPatch,
    answers: list[tuple[str, Any]],
    results: list[Any] | None = None,
) -> list[list[str]]:
    """Run the import step and return every argv it detached.

    The Popen branch had no coverage at all, so an argv the child cannot act on
    was indistinguishable from one it can.
    """
    import subprocess

    spawned: list[list[str]] = []

    class _FakePopen:
        def __init__(self, cmd: list[str], **_kwargs: Any) -> None:
            spawned.append(list(cmd))

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    monkeypatch.setattr("shutil.which", lambda _name: "/usr/local/bin/raven")
    _run_import_step(monkeypatch, answers, results)
    return spawned


def test_a_background_import_names_the_platform_it_picked(monkeypatch: pytest.MonkeyPatch) -> None:
    """The child has no terminal, so every choice made here has to reach it as a
    flag rather than as a prompt it would raise."""
    from raven.importer.types import Platform, Tier

    spawned = _spawned_argv(
        monkeypatch,
        [
            ("import conversation history", "yes"),
            ("Select platform", Platform.HERMES.value),
            ("Select import tier", Tier.MEMORY_FILES),
            ("execution mode", "background"),
        ],
    )

    assert len(spawned) == 1, spawned
    argv = spawned[0]
    assert "--platform" in argv and Platform.HERMES.value in argv
    assert "--yes" in argv, "a child with no terminal cannot answer Proceed?"


def test_an_all_platforms_import_does_not_go_to_the_background(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """`import run` has no all-platforms flag, so the argv would omit --platform
    and the child would reach its platform picker -- on DEVNULL, with no terminal.
    The wizard printed "started in background" over a process that never moved.
    """
    from raven.importer.types import Tier

    spawned = _spawned_argv(
        monkeypatch,
        [
            ("import conversation history", "yes"),
            ("Select platform", "all"),
            ("Select import tier", Tier.MEMORY_FILES),
            ("execution mode", "background"),
        ],
        _import_results_two_platforms(),
    )

    assert spawned == [], "an all-platforms import must not be detached"
    out = " ".join(capsys.readouterr().out.split())
    assert "cannot run in the background" in out, out
    assert "started in background" not in out


def test_import_step_can_be_skipped_at_the_platform_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answering the offer with yes used to be a one-way door: the platform
    prompt had no exit, so changing your mind meant Esc, which aborts the whole
    onboarding rather than this step."""
    scripted = _run_import_step(
        monkeypatch,
        [("import conversation history", "yes"), ("Select platform", "skip")],
    )
    assert "skip" in scripted.values_offered_for("Select platform"), "the exit must be offered, not just handled"
    assert not any("execution mode" in m for m in scripted.asked)


def test_back_at_the_execution_mode_prompt_returns_instead_of_running(monkeypatch: pytest.MonkeyPatch) -> None:
    """The execution-mode prompt sat outside the navigation loop and offered no
    way back, so it was the one step of the wizard a user could not leave."""
    from raven.importer.types import Tier

    scripted = _run_import_step(
        monkeypatch,
        [
            ("import conversation history", "yes"),
            ("Select platform", "hermes"),
            ("Select import tier", Tier.MEMORY_FILES),
            ("execution mode", "back"),
            # Back is one level up, so the tier prompt comes next. Scripting the
            # platform prompt here instead would raise "unscripted prompt".
            ("Select import tier", back_value_sentinel()),
            ("Select platform", "skip"),
        ],
    )
    assert "back" in scripted.values_offered_for("execution mode"), "the exit must be offered, not just handled"
    order = [m for m in scripted.asked if "Select platform" in m or "Select import tier" in m or "execution mode" in m]
    assert [_short(m) for m in order] == ["platform", "tier", "mode", "tier", "platform"]


def back_value_sentinel() -> str:
    return "back"


def _short(message: str) -> str:
    if "Select platform" in message:
        return "platform"
    if "Select import tier" in message:
        return "tier"
    return "mode"


def _patch_skill_count(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    """Fix what the wizard's skill preview reports.

    The wizard shares ``import_commands``' counter rather than keeping its own,
    so this patches the one implementation both entry points call.
    """
    from raven.cli import import_commands

    async def _count(_platform: Any) -> int:
        return count

    monkeypatch.setattr(import_commands, "_importable_skill_count", _count)


def test_tier_choices_name_the_skills_that_will_be_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skills are not ScanResults, so every count taken from the scan omits
    them. The wizard used to offer "2 items" and then install a dozen skills
    the user had never been shown."""
    from raven.importer.types import Tier

    _patch_skill_count(monkeypatch, 12)
    scripted = _run_import_step(
        monkeypatch,
        [
            ("import conversation history", "yes"),
            ("Select platform", "hermes"),
            ("Select import tier", Tier.MEMORY_FILES),
            ("execution mode", "back"),
            ("Select import tier", "back"),
            ("Select platform", "skip"),
        ],
    )
    tier_labels = [c.title for c in _choices_of(scripted)]
    assert any("12" in t for t in tier_labels), f"skill count missing from the tier menu: {tier_labels}"


def test_tier_choices_omit_skills_when_the_platform_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code contributes no skills, so a count that can never move would
    be noise rather than information."""
    from raven.importer.types import Tier

    _patch_skill_count(monkeypatch, 0)
    scripted = _run_import_step(
        monkeypatch,
        [
            ("import conversation history", "yes"),
            ("Select platform", "hermes"),
            ("Select import tier", Tier.MEMORY_FILES),
            ("execution mode", "back"),
            ("Select import tier", "back"),
            ("Select platform", "skip"),
        ],
    )
    tier_labels = [c.title for c in _choices_of(scripted)]
    # Without this the assertion below passes on an empty menu, which is what a
    # step that returned early produces.
    assert tier_labels, "the tier menu was never shown"
    assert not any("skill" in t or "技能" in t for t in tier_labels), tier_labels


def _choices_of(scripted: _ScriptedSelect) -> list[Any]:
    return [c for message, choices in scripted.raw_choices if "Select import tier" in message for c in choices]


def test_the_wizard_offers_every_provider_the_registry_carries() -> None:
    """The picker must not be a hand-picked subset of the registry.

    Eight providers were configurable through the CLI and absent from the wizard,
    so a new user could not reach them and had to guess at the generic
    OpenAI-compatible flow instead.
    """
    from raven.cli.onboard_commands import _CURATED_PROVIDERS
    from raven.providers.registry import PROVIDERS

    names = [entry["name"] for entry in _CURATED_PROVIDERS]
    offered = set(names)
    registered = {spec.name for spec in PROVIDERS}
    assert registered - offered == set(), f"registry providers missing from the wizard: {sorted(registered - offered)}"
    # Once each, on top of the two directions already asserted: nothing stopped
    # one provider appearing twice under two labels.
    assert len(names) == len(offered), f"offered twice: {sorted({n for n in names if names.count(n) > 1})}"
    assert offered - registered == set(), f"wizard offers providers with no spec: {sorted(offered - registered)}"


def test_the_curated_groups_cover_the_flat_list_and_carry_both_fallbacks() -> None:
    """Grouping is what keeps twenty rows readable; the fallbacks close the set."""
    from raven.cli.onboard_commands import _CURATED_GROUPS, _PICK_LITELLM_VENDOR

    kinds = [group["kind"] for group in _CURATED_GROUPS]
    assert kinds == ["api_key", "oauth", "local", "fallback"]
    fallback = {entry["name"] for entry in _CURATED_GROUPS[-1]["providers"]}
    assert fallback == {_PICK_LITELLM_VENDOR, "custom"}
    # Local deployments are offered, which they were not: reaching Ollama meant
    # the custom-endpoint path, which routes through the generic OpenAI driver
    # and so loses the behaviour litellm applies to "ollama_chat/".
    local = {entry["name"] for group in _CURATED_GROUPS if group["kind"] == "local" for entry in group["providers"]}
    assert local == {"lm_studio", "ollama_chat", "hosted_vllm", "gpustack", "ovms", "splash"}


def test_the_vendor_step_offers_litellm_names_the_picker_does_not_already_list() -> None:
    """The second step exists so the first one stays short.

    It must not re-offer what the picker already shows, and it must not import
    LiteLLM to build the list -- that costs two seconds on a path that only
    renders choices.
    """
    import subprocess
    import sys

    probe = (
        "import sys, json\n"
        "from raven.cli.onboard_commands import _litellm_vendor_choices\n"
        "rest = _litellm_vendor_choices()\n"
        "print(json.dumps({'litellm': 'litellm' in sys.modules, 'count': len(rest), 'has': 'deepinfra' in rest,"
        " 'excludes_listed': 'openai' not in rest}))\n"
    )
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["litellm"] is False, "building the vendor list imported litellm"
    assert result["has"] is True, "a vendor litellm supports is missing from the second step"
    assert result["excludes_listed"] is True, "the second step re-offers what the picker already lists"
    assert result["count"] > 50


def test_minimax_precedes_deepseek_and_carries_the_open_source_partner_marker() -> None:
    """A deliberate placement, so a later reordering cannot drop it silently.

    "open-source partner" rather than a bare "partner": in a list of vendors the
    short form reads as paid placement. Only the API-key entry is marked -- the
    OAuth ones are the same vendor and already carry "(OAuth)".
    """
    from raven.cli.onboard_commands import _CURATED_GROUPS

    api_key_group = next(g for g in _CURATED_GROUPS if g["kind"] == "api_key")
    names = [entry["name"] for entry in api_key_group["providers"]]
    assert names.index("minimax") == names.index("minimax_cn_api") - 1
    assert names.index("minimax_cn_api") == names.index("deepseek") - 1

    minimax = api_key_group["providers"][names.index("minimax")]
    assert minimax["label"] == "MiniMax (Global, open-source partner)"
    minimax_cn = api_key_group["providers"][names.index("minimax_cn_api")]
    assert minimax_cn["label"] == "MiniMax (CN)"
    assert zh_catalog.MESSAGES[minimax["label"]] == "MiniMax Global(开源合作伙伴)"
    assert zh_catalog.MESSAGES[minimax_cn["label"]] == "MiniMax 中国"

    oauth_group = next(g for g in _CURATED_GROUPS if g["kind"] == "oauth")
    for entry in oauth_group["providers"]:
        assert "partner" not in entry["label"], entry["label"]
        assert "合作伙伴" not in zh_catalog.MESSAGES.get(entry["label"], ""), entry["label"]


def test_no_picker_label_names_the_routing_library() -> None:
    """LiteLLM is how Raven reaches a vendor, not something a user configures.

    A label that names it leaks an implementation detail and reads as though the
    user needed an account with it.
    """
    from raven.cli.onboard_commands import _CURATED_GROUPS

    for group in _CURATED_GROUPS:
        for entry in group["providers"]:
            for text in (entry["label"], zh_catalog.MESSAGES.get(entry["label"], "")):
                assert "litellm" not in text.lower(), f"{entry['name']}: {text}"


def test_a_local_deployment_is_configured_by_address_not_by_key(tmp_path, monkeypatch) -> None:
    """Ollama and vLLM authenticate on nothing; they are reached by URL.

    Sending them through the api_key prompt stopped the user at a minimum-length
    check for a credential that does not exist, which is what made offering them
    in the picker impossible before.
    """
    from raven.cli import onboard_commands

    (tmp_path / ".raven").mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    written: dict[str, Any] = {}
    monkeypatch.setattr(onboard_commands, "_write_provider_fields", lambda p, f: written.update({p: f}))

    result = onboard_commands._collect_credentials(
        "ollama_chat",
        is_oauth=False,
        is_custom=False,
        is_local=True,
        api_key=None,
        base_url="http://127.0.0.1:11434",
        model=None,
        non_interactive=True,
    )

    assert result is None
    assert written == {"ollama_chat": {"api_base": "http://127.0.0.1:11434"}}
    assert "api_key" not in written["ollama_chat"], "a local deployment was asked for a key"


def test_a_local_deployment_without_an_address_says_so(monkeypatch, tmp_path) -> None:
    """The address is the one thing it cannot be configured without."""
    from raven.cli import onboard_commands

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with pytest.raises(typer.BadParameter, match="base-url"):
        onboard_commands._collect_credentials(
            "ollama_chat",
            is_oauth=False,
            is_custom=False,
            is_local=True,
            api_key=None,
            base_url=None,
            model=None,
            non_interactive=True,
        )


def test_a_vendor_with_no_spec_is_configured_by_the_wizard_not_rejected(monkeypatch, tmp_path) -> None:
    """The second picker step offers 117 vendors Raven carries no spec for.

    Every one of them used to reach `spec.name` on a None and tear the wizard
    down after the key was already on disk. The gate that produced that -- "the
    wizard does not cover this" -- was the older limitation: credentials go in
    under the vendor's name and the model list comes from the vendor itself, so
    a spec is metadata here, not permission.
    """
    from raven.cli import onboard_commands
    from raven.providers.registry import find_by_name

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".raven").mkdir()

    assert onboard_commands._validate_provider_name("deepinfra") == "deepinfra"
    assert find_by_name("deepinfra") is None, "deepinfra gained a spec; pick another spec-less vendor"


def test_a_typo_in_the_vendor_step_is_a_message_not_a_traceback(monkeypatch, tmp_path) -> None:
    """Both entrances share one gate.

    The flag path validated; the picker path assigned the raw string, so a
    mistyped vendor name reached the config layer as an uncaught KeyError.
    """
    from raven.cli import onboard_commands

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with pytest.raises(typer.BadParameter, match="mistrall"):
        onboard_commands._validate_provider_name("mistrall")


def test_resolve_model_with_test_runs_for_a_provider_with_no_spec(monkeypatch, tmp_path) -> None:
    """Drives the path that crashed, rather than asserting a constant about it.

    Thirteen tests asserted what the picker lists and none walked into it, which
    is why a crash on every one of those vendors shipped green.
    """
    from raven.cli import onboard_commands

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".raven").mkdir()
    monkeypatch.setattr(
        onboard_commands,
        "_verify_provider",
        lambda provider, skip_test=False: (True, "valid", ["mistral-large-latest"]),
    )
    monkeypatch.setattr(onboard_commands, "_persist_default_model", lambda model, provider: None)

    chosen = onboard_commands._resolve_model_with_test(
        "mistral",
        None,  # no spec, which is the whole point
        is_custom=False,
        custom_model=None,
        user_model_flag="mistral/mistral-large-latest",
        non_interactive=True,
        warnings=[],
        skip_test=True,
    )
    assert chosen == "mistral/mistral-large-latest"


def test_the_wizard_offers_known_models_when_the_provider_cannot_be_reached(monkeypatch, tmp_path) -> None:
    """A failed fetch must not leave the user typing an id from memory.

    Deleting this fallback left all 86 onboard tests green, so half of what the
    candidate chain is for had nothing asserting it.
    """
    from raven.cli import onboard_commands
    from raven.providers.registry import find_by_name

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    offered: dict[str, Any] = {}

    class _Stub:
        def __init__(self, label, **kw):
            offered["choices"] = list(kw.get("choices") or [])

        def ask(self):
            return offered["choices"][0]

    fake_questionary = SimpleNamespace(autocomplete=_Stub, text=_Stub)
    monkeypatch.setattr(onboard_commands, "_require_questionary", lambda: fake_questionary)

    chosen = onboard_commands._pick_model(
        "moonshot",
        find_by_name("moonshot"),
        current_model=None,
        model_ids=None,  # the fetch came back empty
        probe_status="network_error",
        user_provided_model=None,
        non_interactive=False,
    )

    assert offered["choices"], "no candidates were offered after a failed fetch"
    assert chosen == offered["choices"][0]
    assert any(c.startswith("moonshot/") for c in offered["choices"]), offered["choices"][:3]


def test_a_spec_less_vendors_model_id_carries_its_route_prefix() -> None:
    """A bare id is routed by keyword and fallback, not to the section configured.

    Returning the vendor's id unprefixed produced "mistral-large-latest", which
    resolves to OpenAI when OpenAI also holds a key -- so the wizard handed back
    a default model that spends someone else's credential.
    """
    from raven.cli.onboard_commands import _format_model_for_provider

    assert _format_model_for_provider("mistral", None, "mistral-large-latest") == "mistral/mistral-large-latest"
    # Already prefixed stays put rather than being prefixed twice.
    assert _format_model_for_provider("mistral", None, "mistral/mistral-large-latest") == "mistral/mistral-large-latest"


def test_that_prefix_is_what_stops_the_key_going_elsewhere() -> None:
    """The consequence, asserted where it lands rather than on the string.

    This is the assertion the crash-fix needed and did not have: the id the
    wizard writes must resolve to the provider it was configured for, with that
    provider's credential, even when a keyword-matching vendor is also set up.
    """
    from raven.cli.onboard_commands import _format_model_for_provider
    from raven.config.schema import Config

    model = _format_model_for_provider("mistral", None, "mistral-large-latest")
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model}},
            "providers": {"mistral": {"apiKey": "sk-MISTRAL"}, "openai": {"apiKey": "sk-OPENAI"}},
        }
    )
    assert config.get_provider_name(model) == "mistral"
    assert config.get_api_key(model) == "sk-MISTRAL"


def test_rolling_back_a_failed_setup_restores_what_was_there(monkeypatch, tmp_path) -> None:
    """Restores the prior state, and does not touch an OAuth provider at all.

    Two shapes were wrong: keying the rollback off the previous api_key skipped a
    local deployment entirely, leaving a mistyped address in place of a working
    one; and writing credential fields for an OAuth provider raises, which turned
    a failed verification into a dead wizard.
    """
    from raven.cli.onboard_commands import _roll_back_provider_fields, _write_provider_fields
    from raven.config.loader import set_config_path
    from raven.config.update_providers import get_provider_config
    from raven.providers.registry import find_by_name

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"providers": {"ollama_chat": {"apiBase": "http://my-nas:11434"}}}))
    set_config_path(cfg)
    try:
        prior = get_provider_config("ollama_chat", redact_secrets=False)
        _write_provider_fields("ollama_chat", {"api_base": "http://typo:9999"})
        # The wizard's own rollback, called rather than re-implemented here.
        _roll_back_provider_fields(
            "ollama_chat",
            find_by_name("ollama_chat"),
            old_key=prior.get("api_key"),
            old_base=prior.get("api_base"),
        )
        assert get_provider_config("ollama_chat", redact_secrets=False)["api_base"] == "http://my-nas:11434"

        # And why the branch must not run for OAuth: the ops layer refuses these
        # fields, and the wizard's wrapper turns that refusal into an exit -- so
        # rolling back an OAuth provider ends the whole run.
        from raven.config.update_providers import set_provider_fields

        oauth = find_by_name("github_copilot")
        assert oauth is not None and oauth.is_oauth
        with pytest.raises(RuntimeError, match="OAuth"):
            set_provider_fields("github_copilot", {"api_key": ""}, config_path=cfg)
        with pytest.raises(typer.Exit):
            _write_provider_fields("github_copilot", {"api_key": ""})
        # So the rollback must not go near them -- calling it is a no-op.
        _roll_back_provider_fields("github_copilot", oauth, old_key=None, old_base=None)
    finally:
        set_config_path(None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("slug", "status", "expected", "absent"),
    [
        # Unreachable: a local deployment's usual cause is a wrong address, and
        # this is the branch it lands in -- retry alone left it unreachable.
        ("ollama_chat", "network_error", "rebase", "rekey"),
        ("hosted_vllm", "network_error", "rebase", "rekey"),
        # A vendor reached over the network gets retry only; the address is not
        # the user's to change, and the key is not what failed.
        ("deepseek", "network_error", "retry", "rebase"),
        # A certificate this machine does not trust ends the connection before the
        # key is sent, so the key is no more what failed than it is offline.
        ("deepseek", "certificate_untrusted", "retry", "rekey"),
        # Rejected credentials: the field to fix is the one the provider uses.
        ("ollama_chat", "invalid_key", "rebase", "rekey"),
        ("deepseek", "invalid_key", "rekey", "rebase"),
        ("github_copilot", "invalid_key", "reauth", "rekey"),
    ],
)
def test_the_failure_menu_offers_the_field_the_provider_actually_has(
    slug: str, status: str, expected: str, absent: str, monkeypatch
) -> None:
    """What is worth changing after a failure depends on how the provider is reached.

    A local deployment fails most often on a wrong address, and both failure
    branches offered "re-enter key" for a provider that holds none -- so the one
    field worth editing had no route back to it.
    """
    from raven.cli import onboard_commands
    from raven.providers.registry import find_by_name

    seen: list[list[str]] = []
    monkeypatch.setattr(
        onboard_commands,
        "_failure_choice",
        lambda options, non_interactive: (seen.append([v for _, v in options]), "switch")[1],
    )
    monkeypatch.setattr(onboard_commands, "_verify_provider", lambda provider, skip_test=False: (False, status, None))

    result = onboard_commands._resolve_model_with_test(
        slug,
        find_by_name(slug),
        is_custom=False,
        custom_model=None,
        user_model_flag=f"{slug}/probe",
        non_interactive=False,
        warnings=[],
    )

    assert result is None, "switch should unwind to the picker"
    assert seen, "the failure menu was never shown"
    assert expected in seen[0], f"{slug}/{status}: offered {seen[0]}"
    assert absent not in seen[0], f"{slug}/{status}: should not offer {absent}, got {seen[0]}"


def test_a_certificate_the_machine_does_not_trust_points_at_the_certificate_store(monkeypatch, capsys) -> None:
    """Behind a corporate proxy the network is fine and the remedy is the CA.

    Telling the reader to check the network, the proxy or the VPN sends them after
    the parts that work.
    """
    from raven.cli import onboard_commands
    from raven.config import update_providers

    monkeypatch.setattr(
        update_providers,
        "test_provider",
        lambda provider, **_: {
            "ok": False,
            "status": "certificate_untrusted",
            "error": "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate",
        },
    )

    ok, status, _ = onboard_commands._verify_provider("deepseek")

    out = " ".join(capsys.readouterr().out.split())
    assert (ok, status) == (False, "certificate_untrusted")
    assert "certificate store" in out
    assert "VPN" not in out


def test_a_refused_certificate_names_the_refusals_a_ca_does_not_fix(monkeypatch, capsys) -> None:
    """Adding a CA is one remedy of three.

    macOS and Windows refuse a certificate by their own rules even when the CA is
    trusted through ``SSL_CERT_FILE``, and an expired certificate, or one for
    another host, is the server's to fix.
    """
    from raven.cli import onboard_commands
    from raven.config import update_providers

    monkeypatch.setattr(
        update_providers,
        "test_provider",
        lambda provider, **_: {
            "ok": False,
            "status": "certificate_untrusted",
            "error": '"api.deepseek.com" certificate is not standards compliant',
        },
    )

    onboard_commands._verify_provider("deepseek")

    out = " ".join(capsys.readouterr().out.split())
    assert "RAVEN_NO_SYSTEM_CA=1" in out
    assert "expired" in out


def test_managing_an_oauth_provider_explains_instead_of_exiting(monkeypatch, tmp_path, capsys) -> None:
    """Update and Remove both wrote credential fields, which OAuth providers refuse.

    Generalising "not every provider has a key" only as far as local deployments
    left the OAuth ones ending the wizard from a menu meant for editing.
    """
    from raven.cli.onboard_commands import _roll_back_provider_fields
    from raven.providers.registry import find_by_name

    spec = find_by_name("github_copilot")
    assert spec is not None and spec.is_oauth
    # The shared guard both menu actions now use.
    _roll_back_provider_fields("github_copilot", spec, old_key=None, old_base=None)


def test_a_spec_less_provider_can_have_its_default_model_changed(monkeypatch, tmp_path) -> None:
    """Configuring a vendor and then editing its default model are one capability.

    The "choose default model" menu filtered out anything without a registry
    entry, so the new gate let a vendor be configured and then refused to let its
    model be changed -- the only way back was to re-enter the key through "add a
    provider". Removing that filter requires the spec dereference further down to
    be guarded, or the menu crashes on the very providers it just started
    offering; the two must move together, which is what this asserts.
    """
    from raven.cli import onboard_commands

    cfg_dir = tmp_path / ".raven"
    cfg_dir.mkdir()
    (cfg_dir / "config.json").write_text(
        json.dumps({"providers": {"mistral": {"apiKey": "sk-m"}, "openai": {"apiKey": "sk-o"}}})
    )
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    offered: list[str] = []

    class _Choice:
        def __init__(self, _title, value=None):
            self.value = value

    class _Select:
        def __init__(self, _label, **kw):
            offered.extend(c.value for c in kw.get("choices") or [])

        def ask(self):
            return "mistral"

    monkeypatch.setattr(
        onboard_commands,
        "_require_questionary",
        lambda: SimpleNamespace(select=_Select, autocomplete=_Select, Choice=_Choice),
    )
    monkeypatch.setattr(
        onboard_commands, "_verify_provider", lambda provider: (True, "valid", ["mistral-large-latest"])
    )
    monkeypatch.setattr(onboard_commands, "_pick_model", lambda provider, spec, **_: f"{provider}/probe")
    monkeypatch.setattr(onboard_commands, "_persist_default_model", lambda model, provider: None)
    # Reaching this without an AttributeError is the second half of the fix: the
    # probe is told whether the provider is OAuth, read off a spec that is None.
    monkeypatch.setattr(onboard_commands, "_run_test_probe", lambda provider, **kw: "ok")

    assert onboard_commands._configure_existing_provider_model(non_interactive=False) is True
    assert "mistral" in offered, f"a spec-less provider was filtered out: {offered}"


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        # What a user actually types: the vendor's own name for the model.
        ("mistral-large-latest", "mistral/mistral-large-latest"),
        ("mistral/mistral-large-latest", "mistral/mistral-large-latest"),
    ],
)
def test_every_exit_of_the_model_step_prefixes_what_it_returns(typed: str, expected: str, monkeypatch) -> None:
    """The invariant belongs on the exits, not on one branch.

    It was applied where the candidate list is built, which is the one branch a
    spec-less vendor never reaches: nothing can pre-check it, so there is no
    list, so the id is typed -- and typed ids went to config as typed. Three
    rounds of review found this same defect on three different branches, so this
    drives each exit rather than asserting the formatter in isolation.
    """
    from raven.cli import onboard_commands

    class _Prompt:
        def __init__(self, _label, **_kw):
            pass

        def ask(self):
            return typed

    monkeypatch.setattr(
        onboard_commands, "_require_questionary", lambda: SimpleNamespace(autocomplete=_Prompt, text=_Prompt)
    )

    # The flag exit.
    assert (
        onboard_commands._pick_model(
            "mistral",
            None,
            current_model=None,
            model_ids=None,
            probe_status="skipped",
            user_provided_model=typed,
            non_interactive=True,
        )
        == expected
    )
    # The typed exit, reached when there is no candidate list at all.
    assert (
        onboard_commands._pick_model(
            "mistral",
            None,
            current_model=None,
            model_ids=None,
            probe_status="skipped",
            user_provided_model=None,
            non_interactive=False,
        )
        == expected
    )


def test_what_the_model_step_returns_is_served_by_the_provider_it_was_configured_for() -> None:
    """The consequence, taken from the production value rather than a literal.

    Every earlier test on this fed an already-prefixed id in, so none of them
    could tell whether the wizard produces one. This takes what the step returns
    and asks who would be billed for it.
    """
    from raven.cli import onboard_commands
    from raven.config.schema import Config

    produced = onboard_commands._pick_model(
        "mistral",
        None,
        current_model=None,
        model_ids=None,
        probe_status="skipped",
        user_provided_model="mistral-large-latest",
        non_interactive=True,
    )
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": produced}},
            "providers": {"mistral": {"apiKey": "sk-MISTRAL"}, "openai": {"apiKey": "sk-OPENAI"}},
        }
    )
    assert config.get_provider_name(produced) == "mistral"
    assert config.get_api_key(produced) == "sk-MISTRAL"


def test_a_hyphenated_vendor_gets_the_prefix_litellm_will_accept() -> None:
    """Config names are matched loosely; a wire prefix cannot be.

    LiteLLM hyphenates three vendors. Prefixing with the normalized form produced
    "nano_gpt/...", which LiteLLM rejects outright -- so the provider configured
    successfully and then could not be called.
    """
    from raven.cli.onboard_commands import _format_model_for_provider
    from raven.providers.litellm_setup import import_litellm

    for typed_name in ("nano-gpt", "nano_gpt"):
        model = _format_model_for_provider(typed_name, None, "gpt-4o")
        assert model == "nano-gpt/gpt-4o", typed_name
        # And LiteLLM agrees it can route it.
        assert import_litellm().get_llm_provider(model)[1] == "nano-gpt"


def test_a_spec_less_vendor_is_offered_the_catalogue_rows_it_has() -> None:
    """Returning nothing for these is what forced the id to be typed.

    Every offered id carries the prefix, which the catalogue itself does not
    guarantee: DeepInfra's rows have it, Bedrock's do not. Offering an
    unprefixed one would put the bare id straight back into config.
    """
    from raven.providers.common_models import litellm_models_for

    for slug in ("deepinfra", "nebius", "bedrock"):
        models = litellm_models_for(slug)
        assert models, f"{slug}: no candidates offered"
        assert all(m.startswith(f"{slug}/") for m in models), [m for m in models if not m.startswith(f"{slug}/")][:3]
        # And no id was prefixed twice on the way through.
        assert not any(m.startswith(f"{slug}/{slug}/") for m in models)


def test_the_wizard_never_reads_a_spec_auth_flag_itself() -> None:
    """One answer to "how is this provider reached", and it does not live here.

    Every decision the wizard makes about a provider follows from that question,
    and it was derived independently at thirteen sites off the spec flags. Each of
    two review rounds found a site that disagreed with the rest: a rollback that
    wrote credential fields to an OAuth provider and ended the run, a menu that
    offered it a key prompt, a prompt that guarded a spec on one line and
    dereferenced it on the next. It is a registry function now, because the model
    picker needed the same answer and had been keeping a coarser one of its own.
    """
    import re
    from pathlib import Path as _Path

    path = _Path(__file__).resolve().parents[1] / "raven" / "cli" / "onboard_commands.py"
    offenders = [
        f"line {i}: {line.strip()}"
        for i, line in enumerate(path.read_text().splitlines(), 1)
        if re.search(r"\.is_(oauth|local)\b|\.requires_api_base\b", line) and not line.lstrip().startswith("#")
    ]
    assert not offenders, "ask auth_shape() instead:\n" + "\n".join(offenders)


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("github_copilot", "oauth"),
        ("openai_codex", "oauth"),
        ("minimax_global", "oauth"),
        ("minimax_cn_api", "endpoint"),
        ("ollama_chat", "local"),
        ("hosted_vllm", "local"),
        ("lm_studio", "local"),
        ("custom", "endpoint"),
        ("anthropic", "key"),
        ("mistral", "key"),  # no spec at all
    ],
)
def test_credential_kind_covers_every_shape(provider: str, expected: str) -> None:
    from raven.providers.registry import auth_shape

    assert auth_shape(provider) == expected


def test_every_registered_provider_has_exactly_one_credential_kind() -> None:
    """Sweep, so a provider added later cannot fall through the classification."""
    from raven.providers.registry import PROVIDERS, SHAPE_ENDPOINT, SHAPE_KEY, SHAPE_LOCAL, SHAPE_OAUTH, auth_shape

    known = {SHAPE_OAUTH, SHAPE_LOCAL, SHAPE_ENDPOINT, SHAPE_KEY}
    for spec in PROVIDERS:
        assert auth_shape(spec.name) in known, spec.name


def test_minimax_cn_onboarding_uses_vendor_credentials_and_model_picker(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: dict[str, dict[str, Any]] = {}

    def collect(provider: str, **kwargs: Any) -> None:
        calls["credentials"] = {"provider": provider, **kwargs}

    def resolve(provider: str, spec: Any, **kwargs: Any) -> str:
        calls["model"] = {"provider": provider, "spec": spec, **kwargs}
        return "minimax-cn-api/MiniMax-M3"

    monkeypatch.setattr(onboard_commands, "_collect_credentials", collect)
    monkeypatch.setattr(onboard_commands, "_resolve_model_with_test", resolve)
    monkeypatch.setattr(onboard_commands, "_persist_default_model", lambda *_args: None)

    result = onboard_commands._configure_one_provider(
        provider="minimax-cn-api",
        api_key=None,
        base_url=None,
        model=None,
        non_interactive=False,
        warnings=[],
    )

    assert result == {"provider": "minimax_cn_api", "model": "minimax-cn-api/MiniMax-M3"}
    assert calls["credentials"]["is_custom"] is False
    assert calls["model"]["is_custom"] is False


def test_the_picker_result_goes_through_the_same_gate_as_the_flag(monkeypatch, tmp_path) -> None:
    """N1: the joint that let 117 vendors crash, and stayed uncovered for three rounds.

    The flag path validated its input; the picker path assigned it. Deleting the
    validation call restores the original defect -- a typed name reaching the
    config layer as an uncaught KeyError mid-setup -- so the call itself is what
    needs holding down, not the validator in isolation.
    """
    from raven.cli import onboard_commands

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".raven").mkdir()
    validated: list[str] = []
    real = onboard_commands._validate_provider_name

    def spy(name: str) -> str:
        validated.append(name)
        return real(name)

    monkeypatch.setattr(onboard_commands, "_validate_provider_name", spy)
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: "mistrall")  # a typo
    printed: list[str] = []
    monkeypatch.setattr(onboard_commands.console, "print", lambda *a, **k: printed.append(str(a[0]) if a else ""))
    # Second pass: back out so the loop ends.
    calls = {"n": 0}

    def picker():
        calls["n"] += 1
        return "mistrall" if calls["n"] == 1 else onboard_commands._BACK

    monkeypatch.setattr(onboard_commands, "_select_provider", picker)

    assert (
        onboard_commands._configure_one_provider(
            provider=None, api_key=None, base_url=None, model=None, non_interactive=False, warnings=[]
        )
        is None
    )
    assert validated == ["mistrall"], "the picker result bypassed the gate"
    assert any("mistrall" in line for line in printed), "the typo was not reported to the user"


def test_a_failed_setup_calls_the_rollback(monkeypatch, tmp_path) -> None:
    """N2: deleting this call silently undoes both rollback fixes.

    `_roll_back_provider_fields` has its own tests, but nothing asserted the
    failure path reaches it -- so removing the call left a mistyped address in
    place of a working one with CI green.
    """
    from raven.cli import onboard_commands

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".raven").mkdir()
    rolled: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        onboard_commands,
        "_roll_back_provider_fields",
        lambda provider, spec, **kw: rolled.append((provider, kw)),
    )
    monkeypatch.setattr(onboard_commands, "_collect_credentials", lambda provider, **kw: None)
    # The model step reports "switch provider", which is the failure path.
    monkeypatch.setattr(onboard_commands, "_resolve_model_with_test", lambda provider, spec, **kw: None)
    calls = {"n": 0}

    def picker():
        calls["n"] += 1
        return "deepseek" if calls["n"] == 1 else onboard_commands._BACK

    monkeypatch.setattr(onboard_commands, "_select_provider", picker)

    onboard_commands._configure_one_provider(
        provider=None, api_key=None, base_url=None, model=None, non_interactive=False, warnings=[]
    )
    assert rolled, "a failed setup did not roll back"
    assert rolled[0][0] == "deepseek"
    assert set(rolled[0][1]) == {"old_key", "old_base"}, rolled[0][1]


def test_reconfiguring_a_local_server_is_seeded_with_its_own_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M6: the seeding fix is what stops a working address being replaced.

    Seeding the registry default unconditionally meant someone whose server runs
    somewhere other than localhost was offered localhost, and pressing Enter to
    move past a field they had already filled in wrote it -- the same data loss as
    the failed-setup rollback, reached by an ordinary keypress instead of a failure.
    """
    import questionary

    from raven.providers.registry import find_by_name

    captured: dict[str, Any] = {}

    class _FQ:
        def ask(self) -> str:
            return "http://gpu-box.lan:11434"

    def _text(message: Any, *, default: Any = None, **kwargs: Any) -> Any:
        captured["default"] = default
        return _FQ()

    monkeypatch.setattr(questionary, "text", _text)
    spec = find_by_name("ollama_chat")
    assert spec is not None and spec.default_api_base

    onboard_commands._prompt_local_api_base(spec, current="http://gpu-box.lan:11434")
    assert captured["default"] == "http://gpu-box.lan:11434", (
        "the configured address was replaced by the registry default"
    )

    onboard_commands._prompt_local_api_base(spec, current="")
    assert captured["default"] == spec.default_api_base, "a first-time setup lost its default"


def test_backing_out_of_the_vendor_sublist_returns_to_the_provider_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U8: an empty submit closes the sub-list the user opened, one level.

    Passing its ``_BACK`` straight up dropped them on the language screen -- three
    steps back from where they were -- so the row that opened the sub-list has to
    be redisplayed instead.
    """
    rows = iter([onboard_commands._PICK_LITELLM_VENDOR, "deepseek"])
    monkeypatch.setattr(onboard_commands, "_select_provider_row", lambda: next(rows))
    monkeypatch.setattr(onboard_commands, "_prompt_litellm_vendor", lambda: onboard_commands._BACK)

    assert onboard_commands._select_provider() == "deepseek"

    # Backing out of the provider list itself still leaves the step.
    rows = iter([onboard_commands._PICK_LITELLM_VENDOR, onboard_commands._BACK])
    monkeypatch.setattr(onboard_commands, "_select_provider_row", lambda: next(rows))
    assert onboard_commands._select_provider() is onboard_commands._BACK


def test_switching_provider_discards_every_flag_not_just_the_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Flag values belong to the pass they were typed for.

    They were carried into the next one, so switching from a failed keyed
    provider to a local deployment hit the guard that rejects --api-key for one
    and ended the wizard on a usage error, losing the steps this loop exists to
    keep. The quieter halves of the same bug: the stale key was written to the
    newly picked provider with no prompt, and the stale base URL pointed it at
    the previous provider's machine.
    """
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".raven").mkdir()
    seen: list[tuple[str, Any, Any, Any]] = []

    def _collect(provider: str, **kw: Any) -> Any:
        seen.append((provider, kw.get("api_key"), kw.get("base_url"), kw.get("model")))
        return onboard_commands._BACK if provider == "ollama_chat" else None

    picks = iter(["ollama_chat", onboard_commands._BACK])
    monkeypatch.setattr(onboard_commands, "_select_provider", lambda: next(picks))
    monkeypatch.setattr(onboard_commands, "_collect_credentials", _collect)
    monkeypatch.setattr(onboard_commands, "_resolve_model_with_test", lambda *a, **k: None)

    # No exception: reaching the local deployment used to raise BadParameter here.
    assert (
        onboard_commands._configure_one_provider(
            provider="deepseek",
            api_key="sk-stale",
            base_url="http://previous-box:1234",
            model="deepseek-chat",
            non_interactive=False,
            warnings=[],
        )
        is None
    )
    assert seen[0] == ("deepseek", "sk-stale", "http://previous-box:1234", "deepseek-chat"), (
        "the flags have to apply on the pass they were given for"
    )
    assert seen[1] == ("ollama_chat", None, None, None), f"a flag survived the switch: {seen[1]}"


def test_no_rewind_clears_the_flags_by_hand() -> None:
    """One answer to "what does a rewind discard", three call sites.

    Each of the three used to answer it separately and all three answered it the
    same incomplete way -- only the provider flag -- which is the shape of bug
    this branch exists to remove.
    """
    import ast
    from pathlib import Path as _Path

    path = _Path(__file__).resolve().parents[1] / "raven" / "cli" / "onboard_commands.py"
    source = path.read_text()
    tree = ast.parse(source)
    outer = next(
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_configure_one_provider"
    )
    rewind = next(node for node in ast.walk(outer) if isinstance(node, ast.FunctionDef) and node.name == "_rewind")
    lines = source.splitlines()
    allowed = range(rewind.lineno, (rewind.end_lineno or rewind.lineno) + 1)
    body = range(outer.lineno, (outer.end_lineno or outer.lineno) + 1)

    offenders = [
        f"line {i}: {lines[i - 1].strip()}"
        for i in body
        if "flag_provider = " in lines[i - 1] and "flag_provider = provider" not in lines[i - 1] and i not in allowed
    ]
    assert not offenders, "call _rewind() instead:\n" + "\n".join(offenders)


def test_a_provider_with_no_model_endpoint_is_not_reported_as_unreachable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """openai / anthropic / deepseek / gemini reach this with nothing wrong.

    They ship no api_base, so the pre-check is skipped rather than failed and
    there is no model list on a healthy run. The step printed "couldn't reach the
    provider" straight after the line saying the check had been skipped, so the
    first thing the user saw on the happy path was two contradictory sentences.
    """
    from raven.providers.registry import find_by_name

    offered: dict[str, Any] = {}

    class _Stub:
        def __init__(self, label: Any, **kw: Any) -> None:
            offered["choices"] = list(kw.get("choices") or [])

        def ask(self) -> Any:
            return offered["choices"][0]

    monkeypatch.setattr(
        onboard_commands, "_require_questionary", lambda: SimpleNamespace(autocomplete=_Stub, text=_Stub)
    )

    for status, unreachable_expected in (("skipped", False), ("network_error", True)):
        capsys.readouterr()
        onboard_commands._pick_model(
            "anthropic",
            find_by_name("anthropic"),
            current_model=None,
            model_ids=None,
            probe_status=status,
            user_provided_model=None,
            non_interactive=False,
        )
        out = capsys.readouterr().out.lower()
        assert ("couldn't reach" in out or "could not reach" in out) is unreachable_expected, (
            f"status={status!r} printed: {out.strip()}"
        )


@pytest.mark.parametrize("provider", ["custom", "azure_openai"])
def test_updating_an_endpoint_without_a_shipped_address_can_change_its_address(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """A key plus the address it is sent to; the menu only re-asked for the key.

    The URL is the field that moves when the user redeploys, and it was the one
    this menu could not reach -- leaving the stored address pointing at a machine
    that is gone, with no way out but editing the config file.
    """
    from raven.config.update_providers import set_provider_fields

    set_provider_fields(provider, {"api_key": "sk-old", "api_base": "http://old-box:8000/v1"})

    import questionary

    class _FQ:
        def __init__(self, a: Any) -> None:
            self._a = a

        def ask(self) -> Any:
            return self._a

    select_answers = iter([provider, "update", onboard_commands._BACK])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(select_answers)))
    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda provider, **kw: "sk-new")

    seeded: dict[str, Any] = {}

    def _base_url(default: str = "https://", **kw: Any) -> Any:
        seeded["default"] = default
        return "http://new-box:9000/v1"

    monkeypatch.setattr(onboard_commands, "_prompt_base_url", _base_url)

    onboard_commands._manage_existing_providers(non_interactive=False)

    section = json.loads(tmp_env.read_text())["providers"][provider]
    assert section.get("apiBase") == "http://new-box:9000/v1", section
    assert section.get("apiKey") == "sk-new", section
    assert seeded["default"] == "http://old-box:8000/v1", "the stored address was not offered back"


def test_updating_minimax_cn_rotates_only_the_key(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.config.loader import load_config
    from raven.config.update_providers import set_provider_fields

    set_provider_fields("minimax_cn_api", {"api_key": "sk-old"})

    import questionary

    class _FQ:
        def __init__(self, answer: Any) -> None:
            self._answer = answer

        def ask(self) -> Any:
            return self._answer

    select_answers = iter(["minimax_cn_api", "update", onboard_commands._BACK])
    monkeypatch.setattr(questionary, "select", lambda *args, **kwargs: _FQ(next(select_answers)))
    monkeypatch.setattr(onboard_commands, "_prompt_api_key", lambda provider, **kwargs: "sk-new")
    monkeypatch.setattr(onboard_commands, "_prompt_base_url", _must_not_call("_prompt_base_url"))

    onboard_commands._manage_existing_providers(non_interactive=False)

    data = json.loads(tmp_env.read_text())
    assert data["providers"]["minimax_cn_api"]["apiKey"] == "sk-new"
    config = load_config()
    assert config.providers.minimax_cn_api.api_base is None
    assert config.get_api_base("minimax-cn-api/MiniMax-M3") == "https://api.minimaxi.com/v1/"


def test_a_provider_whose_endpoint_only_the_user_knows_is_asked_for_it() -> None:
    """Azure gives every tenant its own resource URL, so there is nothing to default to.

    It was classified by name -- only "custom" counted -- so Azure was asked for a
    key alone and stored with no endpoint, and its own client raises
    "api_base is required" on the first call. Picking it from the curated list
    could not produce a working provider.
    """
    from raven.providers.registry import PROVIDERS, SHAPE_ENDPOINT, auth_shape

    assert auth_shape("azure_openai") == SHAPE_ENDPOINT
    for spec in PROVIDERS:
        expected = SHAPE_ENDPOINT if spec.requires_api_base else None
        if expected is not None:
            assert auth_shape(spec.name) == expected, spec.name


def test_the_model_picker_reports_the_same_credential_shape_as_the_wizard() -> None:
    """The picker knew only two shapes and offered a local deployment a key prompt.

    It kept its own literal list of who needs an endpoint, and reported every
    non-OAuth provider as taking an API key -- so Ollama was asked for a key it
    cannot use and never asked for the address it needs. The RPC surface reports
    the shared answer now; this reads it back off the payload rather than
    re-deriving it.
    """
    from raven.providers.registry import PROVIDERS, SHAPE_ENDPOINT, SHAPE_LOCAL, auth_shape
    from raven.rpc.methods.model import _build_provider_entry

    for spec in PROVIDERS:
        entry = _build_provider_entry(spec.name, current_provider=None)
        kind = auth_shape(spec.name)
        assert entry["auth_type"] == kind, spec.name
        expected_needs_base = kind == SHAPE_LOCAL or (kind == SHAPE_ENDPOINT and not spec.usable_default_api_base)
        assert entry["needs_api_base"] is expected_needs_base, spec.name


def test_configuring_azure_stores_the_endpoint_it_was_given(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The consequence, read back off disk rather than from the prompt count."""
    monkeypatch.setattr(
        onboard_commands,
        "_collect_fields",
        lambda prompts: ["sk-azure", "https://my-resource.openai.azure.com", "gpt-4o-deployment"],
    )

    returned = onboard_commands._collect_credentials(
        "azure_openai",
        is_oauth=False,
        is_custom=True,
        is_local=False,
        api_key=None,
        base_url=None,
        model=None,
        non_interactive=False,
    )

    section = json.loads(tmp_env.read_text())["providers"]["azure_openai"]
    assert section["apiBase"] == "https://my-resource.openai.azure.com", section
    assert section["apiKey"] == "sk-azure"
    # Azure takes a deployment name where every other provider takes a model id,
    # so the step locks it in rather than offering the picker.
    assert returned == "gpt-4o-deployment"


# --------------------------------------------------------------------------- everos capabilities


def _stub_capabilities(monkeypatch: pytest.MonkeyPatch, *, configured: tuple[str, ...], **caps: bool) -> None:
    from raven_everos import config as ue
    from raven_everos import health

    monkeypatch.setattr(ue, "everos_role_configured", lambda s: s in configured)
    monkeypatch.setattr(
        health,
        "probe_capabilities",
        lambda *_a, **_kw: health.CapabilityReport(reachable=True, capabilities=caps),
    )


def test_the_wizard_says_which_roles_everos_could_build(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _stub_capabilities(monkeypatch, configured=("llm", "embedding"), llm=True, embed=True)

    onboard_everos._report_everos_capabilities()

    assert "llm and embedding are available" in capsys.readouterr().out


def test_the_wizard_flags_a_role_everos_could_not_build(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """`ensure_everos_server` only proves the process answers. Since everos
    1.2.1 a server whose embedding provider failed still answers 200 and
    degrades to keyword-only search, so a tick there would be a lie."""
    _stub_capabilities(monkeypatch, configured=("llm", "embedding"), llm=True, embed=False)

    onboard_everos._report_everos_capabilities()

    out = capsys.readouterr().out
    assert "embedding is configured but EverOS could not build it" in out
    assert "runs degraded" in out


def test_the_wizard_stays_quiet_on_a_server_that_cannot_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Pre-1.2.1 servers answer a bare status; claiming a fault there would
    condemn a working install."""
    _stub_capabilities(monkeypatch, configured=("llm", "embedding"))

    onboard_everos._report_everos_capabilities()

    assert capsys.readouterr().out.strip() == ""


# --------------------------------------------------------------------------- memory model default


def test_the_recommended_model_is_what_the_field_starts_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reusing a provider carries the key over, not the model. The roles want
    different models, and the memory LLM is not the main chat model."""
    import questionary

    captured: dict = {}

    class _FQ:
        def __init__(self) -> None:
            self.application = SimpleNamespace(pre_run_callables=[])

        def ask(self):
            return "chosen"

    def _autocomplete(_message, **kwargs):
        captured.update(kwargs)
        return _FQ()

    monkeypatch.setattr(questionary, "autocomplete", _autocomplete)
    monkeypatch.setattr(
        onboard_everos,
        "_fetch_everos_models",
        lambda *a, **kw: ["anthropic/claude-sonnet-4-5", "openai/gpt-4.1-mini"],
    )

    onboard_everos._everos_pick_model(
        base_url="https://x/v1",
        api_key="k",
        example="gpt-4.1-mini",
        allow_back=False,
    )

    assert captured["default"] == "openai/gpt-4.1-mini"


def test_a_prefixed_catalog_entry_is_offered_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recommendation is a bare id; the catalog carries routing prefixes.
    The field has to start on the id the endpoint actually accepts."""
    import questionary

    captured: dict = {}

    class _FQ:
        def __init__(self) -> None:
            self.application = SimpleNamespace(pre_run_callables=[])

        def ask(self):
            return "chosen"

    monkeypatch.setattr(questionary, "autocomplete", lambda _m, **kw: (captured.update(kw), _FQ())[1])
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: ["x/gpt-4.1-mini"])

    onboard_everos._everos_pick_model(
        base_url="https://x/v1",
        api_key="k",
        example="gpt-4.1-mini",
        allow_back=False,
    )

    assert captured["default"] == "x/gpt-4.1-mini"


def test_a_catalog_without_the_recommendation_pre_fills_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Enter submits the default. Seeding the bare recommendation into a field
    whose own catalog has just denied it buys a verification failure to learn
    what the list already said."""
    import questionary

    captured: dict = {}

    class _FQ:
        def __init__(self) -> None:
            self.application = SimpleNamespace(pre_run_callables=[])

        def ask(self):
            return "deepseek-chat"

    monkeypatch.setattr(questionary, "autocomplete", lambda _m, **kw: (captured.update(kw), _FQ())[1])
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: ["deepseek-chat", "deepseek-reasoner"])

    onboard_everos._everos_pick_model(
        base_url="https://api.deepseek.com/v1",
        api_key="k",
        example="gpt-4.1-mini",
        allow_back=False,
    )

    assert captured["default"] == ""
    # An unexplained empty field reads as a broken prompt.
    out = " ".join(capsys.readouterr().out.split())
    assert "does not list" in out and "gpt-4.1-mini" in out


def test_the_recommendation_is_never_pre_filled_past_its_own_catalog(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reusing the main model's provider stops at the key. When that provider
    does not serve the recommended id, the field must not start on it -- that
    is the case the removed main-model pre-fill used to carry."""
    import questionary

    from raven.config.update_providers import set_provider_fields

    set_provider_fields("deepseek", {"api_key": "sk-ds"})

    captured: dict = {}

    class _FQ:
        def __init__(self, a: object) -> None:
            self._a = a
            self.application = SimpleNamespace(pre_run_callables=[])

        def ask(self) -> object:
            return self._a

    deepseek = next(p for p in onboard_everos._EVEROS_PROVIDERS if p["name"] == "deepseek")
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(("provider", deepseek)))
    monkeypatch.setattr(questionary, "autocomplete", lambda _m, **kw: (captured.update(kw), _FQ("deepseek-chat"))[1])
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: ["deepseek-chat", "deepseek-reasoner"])

    result = onboard_everos._everos_pick_creds_and_model(
        section="llm",
        example="gpt-4.1-mini",
        main_model="deepseek/deepseek-chat",
        non_interactive=False,
    )

    assert captured["default"] == ""
    assert result["api_key"] == "sk-ds"


# --------------------------------------------------------------------------- memory key reuse


def _everos_prov(name: str) -> dict:
    """The curated provider entry the picker would hand the credential lookup."""
    return next(p for p in onboard_everos._EVEROS_PROVIDERS if p["name"] == name)


def test_a_provider_configured_in_raven_needs_no_second_key_entry(tmp_env: Path, everos_isolated: Path) -> None:
    """The reuse that matters is not limited to the provider a previous step
    used: embedding and rerank routinely move to another vendor, and raven
    already holds that vendor's key."""
    from raven.config.update_providers import set_provider_fields

    set_provider_fields("siliconflow", {"api_key": "sk-sf"})
    _seed_everos_role("llm", model="m", provider="openrouter", api_key="k-llm", base_url="https://openrouter.ai/api/v1")

    creds, origin = onboard_everos._reusable_creds(
        "embedding", _everos_prov("siliconflow"), "openrouter/anthropic/claude-sonnet-4-5"
    )

    assert origin == "config"
    assert creds == {"api_key": "sk-sf", "base_url": "https://api.siliconflow.cn/v1"}


def test_a_key_typed_for_the_memory_llm_serves_the_roles_after_it(tmp_env: Path, everos_isolated: Path) -> None:
    """The behaviour survives; the route changed.

    A key typed into the memory-LLM step used to live in that everos.toml
    section and nowhere else, so a second store existed to read it back. Every
    step keeps its key under the provider now, which is the store the later
    roles already ask -- so one reader answers, and there is no second place for
    a key to be stranded in.
    """
    _seed_everos_role(
        "llm", model="m", provider="siliconflow", api_key="k-llm", base_url="https://api.siliconflow.cn/v1"
    )

    creds, origin = onboard_everos._reusable_creds("rerank", _everos_prov("siliconflow"), None)

    assert origin == "config"
    assert creds == {"api_key": "k-llm", "base_url": "https://api.siliconflow.cn/v1"}


def test_the_main_chat_models_key_answers_for_the_memory_llm(tmp_env: Path, everos_isolated: Path) -> None:
    from raven.config.update_providers import set_provider_fields

    set_provider_fields("openrouter", {"api_key": "sk-or"})

    creds, origin = onboard_everos._reusable_creds(
        "llm",
        _everos_prov("openrouter"),
        "openrouter/anthropic/claude-sonnet-4-5",
    )

    assert origin == "main"
    assert creds == {"api_key": "sk-or", "base_url": "https://openrouter.ai/api/v1"}


def test_a_provider_with_nothing_on_file_still_costs_a_key_entry(tmp_env: Path, everos_isolated: Path) -> None:
    """The reuse must not invent a key: an unconfigured provider has to ask,
    and the picker's label has to stay silent about reuse for it."""
    creds, origin = onboard_everos._reusable_creds("embedding", _everos_prov("dashscope"), None)

    assert (creds, origin) == (None, "")


def test_an_endpoint_held_key_is_lent_with_its_own_address(tmp_env: Path, everos_isolated: Path) -> None:
    """A non-empty `endpoints` list replaces the flat api_key outright. Reading
    the flat field lends a stale credential, and pairing it with the curated
    vendor URL sends a private-gateway key to the public endpoint."""
    from raven.config.update_providers import set_provider_fields

    set_provider_fields(
        "openrouter",
        {
            "api_key": "stale-flat",
            "endpoints": [{"label": "gw", "apiKey": "endpoint-key", "apiBase": "https://endpoint.example/v1"}],
        },
    )

    creds, origin = onboard_everos._reusable_creds("embedding", _everos_prov("openrouter"), None)

    assert origin == "config"
    assert creds == {"api_key": "endpoint-key", "base_url": "https://endpoint.example/v1"}


def test_a_header_authenticated_provider_is_not_offered_for_reuse(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An everos section carries a key and an address and no headers, so a group
    that authenticates with one cannot be lent. The label has to stay silent
    about reuse for it, or the step promises what it then cannot do."""
    import questionary

    from raven.config.update_providers import set_provider_fields

    set_provider_fields(
        "openai",
        {
            "endpoints": [
                {
                    "label": "tenant",
                    "apiKey": "relay-key",
                    "apiBase": "https://relay.internal/v1",
                    "extraHeaders": {"X-Tenant": "acme"},
                }
            ]
        },
    )

    assert onboard_everos._reusable_creds("llm", _everos_prov("openai"), "openai/gpt-4o-mini") == (None, "")

    labels: list[str] = []
    asked: list[str] = []

    class _FQ:
        def __init__(self, **kw: object) -> None:
            for choice in kw.get("choices", []):  # type: ignore[union-attr]
                title = getattr(choice, "title", None)
                if title:
                    labels.append(str(title))

        def ask(self) -> object:
            return onboard_commands._BACK

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(**kw))
    monkeypatch.setattr(_onboard_shared, "_prompt_api_key", lambda p, **kw: (asked.append(p), "k")[1])

    onboard_everos._everos_pick_creds_and_model(
        section="llm", example="gpt-4.1-mini", main_model="openai/gpt-4o-mini", non_interactive=False
    )

    offered = [line for line in labels if "OpenAI" in line and "OpenRouter" not in line]
    assert offered and all("reuse Key" not in line for line in offered), offered


def test_a_loan_that_cannot_speak_for_the_rerank_path_is_declined(tmp_env: Path, everos_isolated: Path) -> None:
    """rerank reaches a different service path on the same vendor. A key issued
    for some other address cannot speak for that path, and pointing it at the
    curated rerank URL is exactly the pairing the lender exists to prevent."""
    from raven.config.update_providers import set_provider_fields

    set_provider_fields(
        "dashscope",
        {"endpoints": [{"label": "gw", "apiKey": "gw-key", "apiBase": "https://private.example/v1"}]},
    )

    dashscope = _everos_prov("dashscope")
    assert dashscope["rerank_base_url"], "this test is about the roles that need a service-specific path"

    declined, origin = onboard_everos._reusable_creds("rerank", dashscope, None)
    # The same section still lends for a role that speaks the chat protocol.
    lent, lent_origin = onboard_everos._reusable_creds("embedding", dashscope, None)

    assert (declined, origin) == (None, "")
    assert (lent, lent_origin) == (
        {"api_key": "gw-key", "base_url": "https://private.example/v1"},
        "config",
    )


def test_the_picker_dials_the_lent_address_not_the_curated_one(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the key and the address it was issued for reach the everos
    section as one group."""
    import questionary

    from raven.config.update_providers import set_provider_fields

    set_provider_fields(
        "openrouter",
        {
            "api_key": "stale-flat",
            "endpoints": [{"label": "gw", "apiKey": "endpoint-key", "apiBase": "https://endpoint.example/v1"}],
        },
    )

    dialled: dict = {}

    class _FQ:
        def __init__(self, a: object) -> None:
            self._a = a
            self.application = SimpleNamespace(pre_run_callables=[])

        def ask(self) -> object:
            return self._a

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(("provider", _everos_prov("openrouter"))))
    monkeypatch.setattr(questionary, "text", lambda *a, **kw: _FQ("some/model"))
    monkeypatch.setattr(
        onboard_everos,
        "_fetch_everos_models",
        lambda base_url, api_key, **kw: dialled.update(base_url=base_url, api_key=api_key) or None,
    )
    monkeypatch.setattr(
        _onboard_shared, "_prompt_api_key", lambda *a, **kw: pytest.fail("asked for a key raven already holds")
    )

    result = onboard_everos._everos_pick_creds_and_model(
        section="embedding",
        example="Qwen/Qwen3-Embedding-4B",
        main_model=None,
        non_interactive=False,
    )

    assert dialled == {"base_url": "https://endpoint.example/v1", "api_key": "endpoint-key"}
    assert result["base_url"] == "https://endpoint.example/v1"
    assert result["api_key"] == "endpoint-key"


@pytest.mark.parametrize(
    ("lang", "tag"),
    [("en", "(configured, reuse Key)"), ("zh", "（已配置，复用 Key）")],
)
def test_the_picker_tags_every_provider_whose_key_is_on_file(
    tmp_env: Path,
    everos_isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    lang: str,
    tag: str,
) -> None:
    """Reuse the user cannot see is reuse they will not use -- they back out and
    go hunt for the key instead."""
    import questionary

    from raven.config.update_providers import set_provider_fields

    monkeypatch.setattr(i18n, "_language", lang)
    set_provider_fields("siliconflow", {"api_key": "sk-sf"})
    _seed_everos_role("llm", model="m", provider="openrouter", api_key="k-llm", base_url="https://openrouter.ai/api/v1")

    labels: list[str] = []

    class _FQ:
        def __init__(self, **kw: object) -> None:
            for choice in kw.get("choices", []):  # type: ignore[union-attr]
                labels.append(str(getattr(choice, "title", "")))

        def ask(self) -> object:
            return onboard_commands._BACK

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(**kw))

    out = onboard_everos._everos_pick_creds_and_model(
        section="embedding",
        example="Qwen/Qwen3-Embedding-4B",
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        non_interactive=False,
    )

    assert out is onboard_commands._BACK
    # Provider names go through the catalog too, so the name to look for is the
    # one this language renders, not the English source.
    tagged = [line for line in labels if tag in line]
    assert any(t(_everos_prov("siliconflow")["label"]) in line for line in tagged), labels
    assert not any(t(_everos_prov("deepinfra")["label"]) in line for line in tagged), labels


def test_reusing_a_provider_does_not_reuse_its_model(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The llm role reuses the main model's provider and key, and stops there:
    the model field starts on the role's recommendation, not on the chat model
    the user talks to."""
    import questionary

    from raven.config.update_providers import set_provider_fields

    set_provider_fields("openrouter", {"api_key": "sk-or"})

    captured: dict = {}

    class _FQ:
        def __init__(self, a: object) -> None:
            self._a = a
            self.application = SimpleNamespace(pre_run_callables=[])

        def ask(self) -> object:
            return self._a

    openrouter = next(p for p in onboard_everos._EVEROS_PROVIDERS if p["name"] == "openrouter")
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(("provider", openrouter)))
    monkeypatch.setattr(
        questionary,
        "autocomplete",
        lambda _m, **kw: (captured.update(kw), _FQ("qwen/qwen3.8-flash"))[1],
    )
    monkeypatch.setattr(
        onboard_everos,
        "_fetch_everos_models",
        lambda *a, **kw: ["anthropic/claude-sonnet-4-5", "openai/gpt-4.1-mini"],
    )

    onboard_everos._everos_pick_creds_and_model(
        section="llm",
        example="gpt-4.1-mini",
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        non_interactive=False,
    )

    assert captured["default"] == "openai/gpt-4.1-mini"


def test_picking_another_configured_provider_does_not_ask_for_its_key(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the memory LLM is on OpenRouter, embedding moves to
    SiliconFlow, and raven already holds a SiliconFlow key."""

    import questionary

    from raven.config.update_providers import set_provider_fields

    set_provider_fields("siliconflow", {"api_key": "sk-sf"})
    _seed_everos_role("llm", model="m", provider="openrouter", api_key="k-llm", base_url="https://openrouter.ai/api/v1")

    class _FQ:
        def __init__(self, a: object) -> None:
            self._a = a

        def ask(self) -> object:
            return self._a

    siliconflow = next(p for p in onboard_everos._EVEROS_PROVIDERS if p["name"] == "siliconflow")
    answers = iter(["redo", ("provider", siliconflow)])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(answers)))
    monkeypatch.setattr(questionary, "text", lambda *a, **kw: _FQ("Qwen/Qwen3-Embedding-4B"))
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: None)
    monkeypatch.setattr(onboard_everos, "_verify_embedding_dim", lambda **kw: True)
    monkeypatch.setattr(
        _onboard_shared,
        "_prompt_api_key",
        lambda *a, **kw: pytest.fail("asked for a key raven already holds"),
    )

    onboard_everos._config_everos_role(
        section="embedding",
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        non_interactive=False,
        warnings=[],
    )

    # Recorded in raven's own block: the endpoint is shared with the knowledge
    # base, which never speaks to the memory service.
    import json

    block = json.loads(tmp_env.read_text(encoding="utf-8"))["embedding"]
    assert block["model"] == "Qwen/Qwen3-Embedding-4B"
    assert block["provider"] == "siliconflow"
    # The key the wizard borrowed to talk to the provider is not copied into
    # the block: it stays the provider's, so rotating it is one edit there.
    assert "apiKey" not in block and "baseUrl" not in block


def test_a_configured_embedding_reaches_the_service_the_wizard_launches(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wizard starts EverOS itself, and the child inherits this process's
    environment.

    Asserting on the file alone passed while the server the wizard had just
    launched held no embedding endpoint at all: the binding lives in
    `EverosBackend.start`, which belongs to a session that has not begun, and
    `ensure_everos_server` does not restart a service that already answers. So
    this reads the environment the spawn actually hands the child.
    """
    import questionary

    from raven.config.update_providers import set_provider_fields
    from raven_everos.server import _child_env

    for name in ("MODEL", "BASE_URL", "API_KEY", "DIMENSIONS"):
        monkeypatch.delenv(f"EVEROS_EMBEDDING__{name}", raising=False)
    set_provider_fields("siliconflow", {"api_key": "sk-sf"})

    class _FQ:
        def __init__(self, a: object) -> None:
            self._a = a

        def ask(self) -> object:
            return self._a

    siliconflow = next(p for p in onboard_everos._EVEROS_PROVIDERS if p["name"] == "siliconflow")
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(("provider", siliconflow)))
    monkeypatch.setattr(questionary, "text", lambda *a, **kw: _FQ("Qwen/Qwen3-Embedding-4B"))
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: None)
    monkeypatch.setattr(onboard_everos, "_verify_embedding_dim", lambda **kw: True)

    onboard_everos._config_everos_role(
        section="embedding",
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        non_interactive=False,
        warnings=[],
    )

    env = _child_env()
    # Resolved through the provider named in the pin: the block stores the pair,
    # and the address and key come from the provider raven already has.
    assert env["EVEROS_EMBEDDING__MODEL"] == "Qwen/Qwen3-Embedding-4B"
    assert env["EVEROS_EMBEDDING__BASE_URL"] == "https://api.siliconflow.cn/v1"
    assert env["EVEROS_EMBEDDING__API_KEY"] == "sk-sf"


def test_keeping_the_stored_endpoint_still_reaches_the_service(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second run through the wizard answers "Keep current" and configures
    nothing, then restarts EverOS all the same.

    Binding at the moment the endpoint is written covered only the first run;
    this answer returns before any writer, so the restart handed the child an
    environment with no endpoint in it -- from a menu whose whole point was
    that everything was already set up.
    """
    import questionary

    from raven.config.update import set_embedding_endpoint
    from raven_everos.server import _child_env

    for name in ("MODEL", "BASE_URL", "API_KEY", "DIMENSIONS"):
        monkeypatch.delenv(f"EVEROS_EMBEDDING__{name}", raising=False)
    from raven.config.update_providers import set_provider_fields

    set_provider_fields("siliconflow", {"api_key": "sk-sf"})
    set_embedding_endpoint({"model": "Qwen/Qwen3-Embedding-4B", "provider": "siliconflow"})

    class _FQ:
        def ask(self) -> str:
            return "keep"

    asked: list[str] = []

    def _select(message: str, **_kw: object) -> _FQ:
        asked.append(message)
        return _FQ()

    monkeypatch.setattr(questionary, "select", _select)

    onboard_everos._config_everos_role(
        section="embedding",
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        non_interactive=False,
        warnings=[],
    )

    assert any("Already configured" in m for m in asked), "the stored endpoint must offer Keep current"
    env = _child_env()
    # Resolved through the provider named in the pin: the block stores the pair,
    # and the address and key come from the provider raven already has.
    assert env["EVEROS_EMBEDDING__MODEL"] == "Qwen/Qwen3-Embedding-4B"
    assert env["EVEROS_EMBEDDING__BASE_URL"] == "https://api.siliconflow.cn/v1"
    assert env["EVEROS_EMBEDDING__API_KEY"] == "sk-sf"


def test_a_configured_required_role_is_not_offered_a_skip(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`optional` answers "may be left unset", not "may be erased".

    Embedding's table entry says optional, because a fresh install may leave it
    unset and fall back to keyword recall. This menu is the other question --
    the role IS set, and Skip here called `clear_role`, which wiped the one
    endpoint every knowledge base embeds with. REQUIRED_ROLES is the answer to
    that question, and rerank is the control that shows the guard is narrow.
    """
    import questionary

    from raven.config.update import set_embedding_endpoint
    from raven.config.update_providers import set_provider_fields
    from raven_everos.config import set_role

    set_provider_fields("openrouter", {"api_key": "sk-or"})
    set_embedding_endpoint({"model": "bge-m3", "provider": "openrouter"})
    set_role("rerank", model="bge-reranker", provider="openrouter")

    offered: dict[str, list[str]] = {}

    class _FQ:
        def ask(self) -> str:
            return "keep"

    def _select(message: str, **kw: object) -> _FQ:
        if "Already configured" in message:
            offered[_select.section] = [str(getattr(c, "value", c)) for c in kw.get("choices") or []]
        return _FQ()

    monkeypatch.setattr(questionary, "select", _select)

    for section in ("embedding", "rerank"):
        _select.section = section
        onboard_everos._config_everos_role(
            section=section,
            main_model="openrouter/anthropic/claude-sonnet-4-5",
            non_interactive=False,
            warnings=[],
        )

    assert "off" not in offered["embedding"], f"a required role was offered erasure: {offered['embedding']}"
    assert "off" in offered["rerank"], f"the control lost its Skip: {offered['rerank']}"


# --------------------------------------------------------------------------- capability tiers


@pytest.mark.parametrize(
    ("lang", "needles"),
    [
        ("en", ("memory LLM only", "recall matches keywords", "+ memory embedding", "+ memory rerank")),
        ("zh", ("仅记忆 LLM", "召回按关键词匹配", "+ 记忆 embedding", "+ 记忆 rerank")),
    ],
)
def test_the_memory_step_states_the_capability_tiers(
    tmp_env: Path,
    everos_isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    lang: str,
    needles: tuple[str, ...],
) -> None:
    """embedding and rerank are both skippable, so what each one buys has to be
    on screen before the user decides. Without this the step reads as three
    prompts of equal weight."""
    import questionary

    monkeypatch.setattr(i18n, "_language", lang)
    answers = iter(["managed", onboard_commands._BACK, "abort"])

    class _FQ:
        def ask(self):
            return next(answers)

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())
    onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    out = " ".join(capsys.readouterr().out.split())
    for needle in needles:
        assert needle in out, f"{lang}: missing {needle!r}"


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_skipping_embedding_names_what_it_costs(monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    """Skipping rerank costs ordering; skipping embedding costs semantic recall
    altogether. The second cannot read like the first."""
    monkeypatch.setattr(i18n, "_language", lang)

    note = t(onboard_everos._EVEROS_ROLES["embedding"]["skip_note"])

    assert "yellow" in note, "a degradation this large must not be dim"
    assert "cascade backfill" in note
    if lang == "zh":
        assert "关键词匹配" in note
    else:
        assert "keywords, not meaning" in note


def test_every_optional_role_carries_its_own_skip_note() -> None:
    """The renderer prints these verbatim now, so a note without its own markup
    would come out unstyled."""
    for name, role in onboard_everos._EVEROS_ROLES.items():
        if not role.get("optional"):
            continue
        note = role.get("skip_note")
        assert note, f"{name} is optional but says nothing when skipped"
        for text in (note, zh_catalog.MESSAGES[note]):
            assert text.startswith("  ["), f"{name}: skip_note must carry its own style and indent: {text!r}"


def test_a_mistyped_local_address_can_be_retyped_without_losing_the_setup(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U4: the branch a user reaches by getting their own server's address wrong.

    A local deployment that cannot be reached is almost always a typo, so the
    failure menu offers the address back. What that choice then runs had no test:
    it re-reads the stored address, seeds the prompt with it, writes what comes
    back, and re-verifies -- and returning None from it would have been read as
    "switch provider" and rolled the setup back instead of retrying.
    """
    from raven.config.update_providers import set_provider_fields
    from raven.providers.registry import find_by_name

    set_provider_fields("ollama_chat", {"api_base": "http://typo:11434"})

    attempts: list[str] = []

    def _probe(provider: str, *a: Any, **kw: Any) -> dict[str, Any]:
        stored = json.loads(tmp_env.read_text())["providers"]["ollama_chat"]["apiBase"]
        attempts.append(stored)
        ok = stored == "http://gpu-box:11434"
        return {"ok": ok, "status": "valid" if ok else "network_error", "error": "" if ok else "unreachable"}

    monkeypatch.setattr("raven.config.update_providers.test_provider", _probe)
    monkeypatch.setattr(onboard_commands, "_failure_choice", lambda options, **kw: "rebase")
    seeded: dict[str, Any] = {}

    def _retype(spec: Any, *, current: str = "", **kw: Any) -> str:
        seeded["current"] = current
        return "http://gpu-box:11434"

    monkeypatch.setattr(onboard_commands, "_prompt_local_api_base", _retype)

    ok, status, _models = onboard_commands._verify_provider("ollama_chat")
    assert not ok and status == "network_error"

    # Drive the branch the menu selects.
    result = onboard_commands._resolve_model_with_test(
        "ollama_chat",
        find_by_name("ollama_chat"),
        is_custom=False,
        custom_model=None,
        user_model_flag="ollama_chat/codegeex4",
        non_interactive=False,
        warnings=[],
        skip_test=True,
    )

    assert seeded["current"] == "http://typo:11434", "the address being fixed was not offered back"
    assert json.loads(tmp_env.read_text())["providers"]["ollama_chat"]["apiBase"] == "http://gpu-box:11434"
    assert result is not None, "a retyped address must not read as 'switch provider'"
    assert attempts[-1] == "http://gpu-box:11434", "the retyped address was not re-verified"

    # Ctrl+C at that prompt quits, like the other credential prompts.
    def _cancelled(*a: Any, **kw: Any) -> Any:
        raise typer.Exit(1)

    monkeypatch.setattr(onboard_commands, "_prompt_local_api_base", _cancelled)
    monkeypatch.setattr(onboard_commands, "_failure_choice", lambda options, **kw: "rebase")
    monkeypatch.setattr(
        "raven.config.update_providers.test_provider",
        lambda *a, **kw: {"ok": False, "status": "network_error", "error": "unreachable"},
    )
    with pytest.raises(typer.Exit):
        onboard_commands._resolve_model_with_test(
            "ollama_chat",
            find_by_name("ollama_chat"),
            is_custom=False,
            custom_model=None,
            user_model_flag="ollama_chat/codegeex4",
            non_interactive=False,
            warnings=[],
            skip_test=True,
        )


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({"api_key": "sk-nope"}, "takes no --api-key"),
        ({"base_url": "gpu-box:11434"}, "must start with http"),
    ],
)
def test_the_flag_path_rejects_credentials_a_local_deployment_cannot_use(
    tmp_env: Path, flags: dict[str, Any], expected: str
) -> None:
    """U6: both guards face command-line users and neither was covered.

    Dropping the key silently would look like it had been accepted, and a
    scheme-less address passed the interactive validator's absence and only failed
    at first use.
    """
    with pytest.raises(typer.BadParameter) as excinfo:
        onboard_commands._collect_credentials(
            "ollama_chat",
            is_oauth=False,
            is_custom=False,
            is_local=True,
            api_key=flags.get("api_key"),
            base_url=flags.get("base_url"),
            model=None,
            non_interactive=True,
        )
    assert expected in str(excinfo.value)


def test_removing_a_spec_less_provider_warns_when_it_serves_the_default_model(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U12: who serves the default is decided differently for a vendor with no spec.

    It is reached by its prefix alone, so that is the whole test -- and treating
    "no spec" as "not the source" skipped the warning entirely, leaving a default
    model pointing at a provider whose key had just been removed.
    """
    import questionary

    from raven.config.update_providers import set_provider_fields

    set_provider_fields("mistral", {"api_key": "sk-mistral"})
    onboard_commands._persist_default_model("mistral/mistral-large-latest", "mistral")

    asked: list[str] = []

    class _FQ:
        def __init__(self, a: Any) -> None:
            self._a = a

        def ask(self) -> Any:
            return self._a

    def _confirm(message: Any, **kw: Any) -> Any:
        asked.append(str(message))
        return _FQ(False)  # decline, so nothing is removed

    select_answers = iter(["mistral", "remove", onboard_commands._BACK])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(select_answers)))
    monkeypatch.setattr(questionary, "confirm", _confirm)
    monkeypatch.setattr(onboard_commands, "_configured_providers", lambda: ["mistral"])

    onboard_commands._manage_existing_providers(non_interactive=False)

    assert asked, "removing the provider behind the default model asked nothing"
    assert "default model" in asked[0].lower() or "默认模型" in asked[0]
    # Declined, so the key is still there.
    assert json.loads(tmp_env.read_text())["providers"]["mistral"].get("apiKey") == "sk-mistral"


# --------------------------------------------------------------------------- role cost lines


def test_embedding_states_what_skipping_it_costs() -> None:
    """The one role whose absence changes how recall works at all -- searching
    lexically instead of semantically -- has to say so before it is skipped."""
    en = onboard_everos._EVEROS_ROLES["embedding"]["cost"]
    zh = zh_catalog.MESSAGES[en]

    assert "keywords" in en, en
    assert "关键词" in zh, zh


def test_cost_lines_lead_with_the_consequence() -> None:
    """Whichever roles carry one, they read the same way, so a reader comparing
    two of them is comparing like with like."""
    for name, role in onboard_everos._EVEROS_ROLES.items():
        cost = role.get("cost")
        if not cost:
            continue
        en = cost
        zh = zh_catalog.MESSAGES[en]
        assert en.startswith("Without it:"), f"{name}: English cost must lead with the consequence: {en!r}"
        assert zh.startswith("不配置："), f"{name}: Chinese cost must lead with the consequence: {zh!r}"


@pytest.mark.parametrize("name", ["embedding", "rerank"])
def test_the_roles_we_want_configured_say_so(name: str) -> None:
    """Calling all three merely "optional" flattens the difference between
    losing semantic recall and losing some ranking accuracy. These two carry the
    encouragement in their own tag."""
    tag = onboard_everos._EVEROS_ROLES[name].get("tag")

    assert tag, f"{name} should carry its own tag"
    en = tag
    zh = zh_catalog.MESSAGES[en]
    assert "advised" in en, en
    assert "建议" in zh, zh


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_role_blocks_fit_eighty_columns(monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    """These blocks are hand-wrapped because rich re-wraps at the terminal width
    and drops the leading indent, leaving a stray left-flush line mid-sentence."""
    from rich.text import Text

    monkeypatch.setattr(i18n, "_language", lang)
    for name, role in onboard_everos._EVEROS_ROLES.items():
        parts = [t(role["label"]), t(role["purpose"])]
        for key in ("tag", "cost", "recommendation", "skip_note"):
            if role.get(key):
                parts.append(t(role[key]))
        for part in parts:
            for line in Text.from_markup(part).plain.split("\n"):
                width = Text(line).cell_len + 2  # the two-space info column
                assert width <= 80, f"{lang}/{name}: {width} cols: {line!r}"


@pytest.mark.parametrize(
    ("lang", "needle"),
    [("en", "Without it:"), ("zh", "不配置：")],
)
def test_the_cost_line_actually_reaches_the_screen(
    tmp_env: Path,
    everos_isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    lang: str,
    needle: str,
) -> None:
    """A cost the role carries but the renderer never prints is dead data. Every
    assertion above reads `_EVEROS_ROLES`; this one reads the terminal."""
    import questionary

    monkeypatch.setattr(i18n, "_language", lang)

    class _FQ:
        def ask(self):
            return "skip"

    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ())
    onboard_everos._config_everos_role(
        section="embedding", main_model="openai/gpt-4o-mini", non_interactive=False, warnings=[]
    )

    out = " ".join(capsys.readouterr().out.split())
    assert needle in out, f"{lang}: the cost line never printed"
    assert ("only match keywords" if lang == "en" else "只能使用关键词检索") in out


# --------------------------------------------------------------------------- platform menu


def _platform_menu(monkeypatch: pytest.MonkeyPatch, lang: str = "en") -> list:
    """The platform prompt's choices, as the wizard builds them.

    The scripted answers are keyed on prompt text, so they have to be written in
    whichever language the step is running in.
    """
    monkeypatch.setattr(i18n, "_language", lang)
    offer, platform = (
        ("import conversation history", "Select platform") if lang == "en" else ("导入对话历史", "选择平台")
    )
    scripted = _run_import_step(monkeypatch, [(offer, "yes"), (platform, "skip")])
    return [c for message, choices in scripted.raw_choices if platform in message for c in choices]


def test_unsupported_platforms_cannot_be_picked(monkeypatch: pytest.MonkeyPatch) -> None:
    """They used to be selectable, costing the user a round trip to be told the
    platform is unsupported. `disabled` both greys the row and makes the arrow
    keys skip it."""
    menu = _platform_menu(monkeypatch)

    coming = [c for c in menu if str(c.value).startswith("coming:")]
    assert coming, "the menu no longer lists the unsupported platforms at all"
    for choice in coming:
        assert choice.disabled, f"{choice.value} is pickable but unsupported"


def test_pickable_platforms_are_not_greyed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    menu = _platform_menu(monkeypatch)

    for choice in menu:
        if not str(choice.value).startswith("coming:"):
            assert not choice.disabled, f"{choice.value} is greyed out but pickable"


def test_unsupported_platforms_sink_below_the_pickable_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    """In enum order the two kinds interleave, which buried Hermes between two
    placeholders."""
    menu = _platform_menu(monkeypatch)
    kinds = ["coming" if str(c.value).startswith("coming:") else "real" for c in menu]

    assert kinds.index("coming") > kinds.index("real"), kinds
    # and no pickable row appears after the first greyed one, other than the exit
    tail = [c for c in menu[kinds.index("coming") :] if not str(c.value).startswith("coming:")]
    assert [c.value for c in tail] == ["skip"], [c.value for c in tail]


def test_the_coming_soon_label_keeps_the_full_width_parens(monkeypatch: pytest.MonkeyPatch) -> None:
    """questionary appends a `disabled` reason string in its own hardcoded ASCII
    " (...)", so the reason is passed as True and the label carries the pair the
    rest of the Chinese copy uses."""
    menu = _platform_menu(monkeypatch, lang="zh")

    coming = [c for c in menu if str(c.value).startswith("coming:")]
    assert coming
    for choice in coming:
        assert "（即将支持）" in choice.title, choice.title
        assert choice.disabled is True, f"a reason string would bring ASCII parens: {choice.disabled!r}"


def test_every_import_prompt_carries_the_shared_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    """A prompt that forgets `style` falls back to questionary's own colours and
    marker, which reads as a different program mid-wizard. Unassertable until the
    fake stopped swallowing the prompt's keywords."""
    from raven.cli._theme import QMARK

    scripted = _run_import_step(monkeypatch, [("import conversation history", "yes"), ("Select platform", "skip")])

    assert scripted.prompt_kwargs, "no prompt was raised at all"
    for message, kwargs in scripted.prompt_kwargs:
        assert kwargs.get("style") is not None, f"{message!r} has no style"
        assert kwargs.get("qmark") == QMARK, f"{message!r} has qmark {kwargs.get('qmark')!r}"


def test_every_credential_prompt_means_the_same_thing_by_ctrl_c(monkeypatch: pytest.MonkeyPatch) -> None:
    """One contract across the four credential prompts, so no call site has to
    remember which one it is holding.

    Scoped to those four deliberately. The vendor search and the provider row
    picker return None on cancellation and their caller translates it; that is a
    separate chain, and claiming the whole module here would be the same
    overreach twice.
    """
    from types import SimpleNamespace

    from raven.providers.registry import find_by_name

    class _Cancelled:
        def ask(self) -> None:
            return None

    def fake():
        return SimpleNamespace(text=lambda *a, **kw: _Cancelled(), password=lambda *a, **kw: _Cancelled())

    # _prompt_api_key lives in the shared kit; the other three prompts live
    # here -- patch the seam in both namespaces so each body sees the fake.
    monkeypatch.setattr(onboard_commands, "_require_questionary", fake)
    monkeypatch.setattr(_onboard_shared, "_require_questionary", fake)

    for call in (
        lambda: onboard_commands._prompt_api_key("deepseek"),
        lambda: onboard_commands._prompt_base_url(),
        lambda: onboard_commands._prompt_custom_model(),
        lambda: onboard_commands._prompt_local_api_base(find_by_name("ollama_chat")),
    ):
        with pytest.raises(typer.Exit):
            call()


def test_no_call_site_translates_a_cancelled_address_prompt() -> None:
    """The translations the divergence made necessary are gone, not relocated.

    Scoped to the function each call sits in, and to comparisons against the name
    that call assigned. An earlier version grepped one spelling across the file and
    stayed green with a third caller translating under another name; scanning every
    line for those names instead would go red on any unrelated `base_url is None`,
    of which this module has room for plenty.
    """
    import ast
    from pathlib import Path as _Path

    source = (_Path(__file__).resolve().parents[1] / "raven" / "cli" / "onboard_commands.py").read_text()
    tree = ast.parse(source)

    def _assigned_names(scope: ast.AST) -> list[str]:
        """Names this scope binds from a call to the address prompt."""
        out: list[str] = []
        for node in ast.walk(scope):
            if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
                continue
            if getattr(node.value.func, "id", None) != "_prompt_local_api_base":
                continue
            out += [t.id for t in node.targets if isinstance(t, ast.Name)]
        return out

    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    checked = 0
    offenders: list[str] = []
    for func in functions:
        names = _assigned_names(func)
        if not names:
            continue
        checked += 1
        for node in ast.walk(func):
            if not isinstance(node, ast.Compare) or not isinstance(node.ops[0], (ast.Is, ast.Eq)):
                continue
            left, right = node.left, node.comparators[0]
            if getattr(left, "id", None) in names and isinstance(right, ast.Constant) and right.value is None:
                offenders.append(f"{func.name} line {node.lineno}: {left.id} is None")

    assert checked, "no function calls the prompt; this test would prove nothing"
    assert not offenders, "the prompt raises now; its callers must not test for None:\n" + "\n".join(offenders)


@pytest.mark.parametrize(
    ("slug", "raw"),
    [
        pytest.param("openai_codex", "gpt-5.6-sol", id="codex-from-the-account-catalogue"),
        pytest.param("minimax_global", "MiniMax-M2", id="minimax-through-anthropics-driver"),
    ],
)
def test_a_model_the_wizard_writes_resolves_back_to_the_provider_it_configured(slug: str, raw: str) -> None:
    """The wizard's list comes back bare, and a bare id is claimed by keyword:
    "gpt-5.6-sol" resolves to OpenAI, so a Codex model written that way is sent to
    a provider that does not serve it -- which is what the test message hit.
    """
    from raven.providers.registry import find_by_model, find_by_name

    spec = find_by_name(slug)
    written = onboard_commands._format_model_for_provider(slug, spec, raw)

    assert "/" in written, f"{slug} model written bare: {written}"
    resolved = find_by_model(written)
    assert resolved is not None and resolved.name == slug, f"{written} resolves to {resolved and resolved.name}"


def test_pressing_enter_on_the_model_prompt_takes_the_first_one_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    """A provider with no static default still has to have one at the prompt: the
    empty submit falls back to it, and with nothing to fall back to Enter exited
    the wizard instead of choosing. The account's list is newest-first, so its
    head is the answer a hard-coded id could not be.
    """
    import questionary

    from raven.providers.registry import find_by_name

    captured: dict = {}

    class _EmptySubmit:
        def ask(self):
            return ""

    def fake_autocomplete(label, **kwargs):
        captured.update(kwargs)

        return _EmptySubmit()

    monkeypatch.setattr(questionary, "autocomplete", fake_autocomplete)
    monkeypatch.setattr(onboard_commands, "_require_questionary", lambda: questionary)

    chosen = onboard_commands._pick_model(
        "openai_codex",
        find_by_name("openai_codex"),
        current_model=None,
        model_ids=["gpt-5.6-sol", "gpt-5.4"],
        probe_status="valid",
        user_provided_model=None,
        non_interactive=False,
    )

    assert captured["default"] == "openai-codex/gpt-5.6-sol", "the prompt offered no default to accept"
    assert chosen == "openai-codex/gpt-5.6-sol"


def test_an_already_routing_current_model_stays_the_offered_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model already pointed at this provider must stay the prompt's default.

    Every other ``_pick_model`` test in this file passes ``current_model=None``,
    so the branch that seeds ``default_value`` from an already-configured model
    had nothing asserting it: deleting it left every one of them green, and the
    prompt would have silently fallen back to the newest account model instead
    of what was already set.
    """
    import questionary

    from raven.providers.registry import find_by_name

    captured: dict = {}

    class _FQ:
        def ask(self):
            return "openai-codex/gpt-5.4"

    def fake_autocomplete(label, **kwargs):
        captured.update(kwargs)
        return _FQ()

    monkeypatch.setattr(questionary, "autocomplete", fake_autocomplete)
    monkeypatch.setattr(onboard_commands, "_require_questionary", lambda: questionary)

    chosen = onboard_commands._pick_model(
        "openai_codex",
        find_by_name("openai_codex"),
        current_model="openai-codex/gpt-5.4",
        model_ids=["gpt-5.6-sol", "gpt-5.4"],
        probe_status="valid",
        user_provided_model=None,
        non_interactive=False,
    )

    assert captured["default"] == "openai-codex/gpt-5.4", "the already-configured model was not offered as default"
    assert chosen == "openai-codex/gpt-5.4"


def test_a_cleared_model_prompt_says_which_one_it_fell_back_to(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    """Clearing the prefill and pressing Enter echoes an empty answer, and the next
    thing on screen is a test message being sent. Substituting silently left the
    model it was sent with appearing nowhere."""
    import questionary

    from raven.providers.registry import find_by_name

    class _Cleared:
        def ask(self):
            return "   "

    monkeypatch.setattr(questionary, "autocomplete", lambda label, **kw: _Cleared())
    monkeypatch.setattr(onboard_commands, "_require_questionary", lambda: questionary)

    chosen = onboard_commands._pick_model(
        "openai_codex",
        find_by_name("openai_codex"),
        current_model=None,
        model_ids=["gpt-5.6-sol", "gpt-5.4"],
        probe_status="valid",
        user_provided_model=None,
        non_interactive=False,
    )

    assert chosen == "openai-codex/gpt-5.6-sol"
    assert "openai-codex/gpt-5.6-sol" in capsys.readouterr().out, "fell back without saying to what"


# "agent" dropped from the params: bare `raven agent` exits with the tui
# pointer before any gate, so it has no wizard path to protect anymore.
@pytest.mark.parametrize("entry", ["tui"])
def test_a_stale_default_model_does_not_restart_the_wizard(
    entry: str,
    tmp_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider that works plus a default model naming one that does not is a
    single wrong line, and the wizard restarts at the language screen to fix it.
    Resetting the provider a session happened to be using put every user there.
    """
    from raven.config.update import set_default_model
    from raven.config.update_providers import set_provider_fields

    set_provider_fields("openrouter", {"api_key": "sk-or-x"})
    set_default_model("openai-codex/gpt-5.6-sol")  # nobody signed in to codex

    assert onboard_commands._configured_providers() == ["openrouter"]
    assert onboard_commands._is_config_populated() is False, "the gate should still say this cannot start"

    def _never(**_):
        raise AssertionError("the wizard ran over a config with a working provider")

    monkeypatch.setattr(onboard_commands, "run_wizard", _never)

    if entry == "agent":
        from raven.cli import agent_commands

        monkeypatch.setattr(agent_commands, "_stdout_isatty", lambda: True)
        monkeypatch.setattr(
            "raven.core.config_stack.load_runtime_config",
            lambda *a, **kw: (_ for _ in ()).throw(typer.Exit(0)),
        )
        result = runner.invoke(app, ["agent"])
    else:
        from raven.cli import tui_commands

        monkeypatch.setattr(tui_commands, "_stdout_isatty", lambda: True)
        monkeypatch.setattr(tui_commands, "find_node", lambda: (None, None))
        result = runner.invoke(app, ["tui"])

    assert "openai-codex/gpt-5.6-sol" in result.output, "the notice did not name the model to fix"


# ---------------------------------------------------------------------------
# The wizard's vendor list against the registry
# ---------------------------------------------------------------------------


def test_each_provider_sits_in_the_group_its_credentials_put_it_in() -> None:
    """A vendor filed under the wrong heading is asked for the wrong thing.

    The group decides which prompt the wizard runs -- a key, a sign-in, or an
    address -- so it has to follow the declared connection shape rather than
    where a hand edit happened to put the row.
    """
    from raven.providers.auth import KIND_API_KEY, KIND_DEVICE_FLOW, KIND_NONE, credential_status

    # Every kind maps to exactly one group. Defaulting the unlisted kinds to
    # "whatever group this row is already in" made the check tautological for
    # them: a key-based provider filed under "oauth" compared "oauth" against
    # "oauth" and passed, so only one of the two directions was ever tested.
    # No entry for `ambient`: no provider the wizard offers declares it (Bedrock,
    # the only one, has no spec and is not offered). Mapping it anyway would be
    # guessing at a group for a row that cannot appear -- and the assertion below
    # turns its arrival into an explicit decision rather than a silent default.
    group_for_kind = {
        KIND_DEVICE_FLOW: "oauth",
        KIND_NONE: "local",
        KIND_API_KEY: "api_key",
    }
    misfiled = []
    for group in onboard_commands._CURATED_GROUPS:
        if group["kind"] == "fallback":
            continue  # not a provider group: the vendor search and the generic endpoint
        for entry in group["providers"]:
            if entry["name"] == onboard_commands._PICK_LITELLM_VENDOR:
                continue
            kind = credential_status(entry["name"], None).kind
            want = group_for_kind.get(kind)
            assert want, f"{entry['name']}: credential kind {kind!r} maps to no group"
            if group["kind"] != want:
                misfiled.append(f"{entry['name']}: filed under {group['kind']!r}, credentials say {want!r}")
    assert not misfiled, "; ".join(misfiled)


# --------------------------------------------------------------------------- first-run hints


def test_installers_send_first_run_to_the_page_not_the_wizard() -> None:
    """Neither installer ends by naming a command to type.

    Both now finish by starting ``raven web``, and the page carries its own
    onboarding, so a first run is walked through in the browser. The pin that
    matters is the one that used to matter for the closing hint: ``raven
    onboard`` must not appear, because the startup gate runs the wizard and
    continues in the same process -- naming it would present one continuous
    flow as two steps.
    """
    root = Path(__file__).resolve().parents[1]
    for name in ("install.sh", "install.ps1"):
        text = (root / name).read_text()
        assert "raven onboard" not in text, name
        assert "web --foreground" in text, name


def test_installers_build_both_web_assets_for_an_editable_install() -> None:
    """An editable install of a checkout has to build the served page too.

    ``ui-web/dist/index.html`` and ``ui-tui/dist/entry.js`` are both gitignored, so
    a release wheel carries them and a clone install gets neither. The bundle
    was built here from the start; the page was not, which left ``raven web``
    refusing to start on every source install until someone ran ui-web/build.py by
    hand. Both now share one node/npm probe, so its skip path has to name both
    consequences rather than only the TUI's.
    """
    root = Path(__file__).resolve().parents[1]
    for name, page, assembler, tui_skip, stale in (
        (
            "install.sh",
            "ui-web/dist/index.html",
            "ui-web/build.py",
            "skipping TUI build",
            ("$src/ui/dist", '"$1/ui"', "$1/ui/build.py"),
        ),
        (
            "install.ps1",
            r"ui-web\dist\index.html",
            r"ui-web\build.py",
            "skipping TUI bundle build",
            (r'"ui\dist\index.html"', r'"ui\build.py"', 'Join-Path $ScriptDir "ui"'),
        ),
    ):
        text = (root / name).read_text()
        assert page in text, f"{name}: does not probe for a built page"
        assert assembler in text, f"{name}: never runs the page assembler"
        assert tui_skip in text, f"{name}: lost the TUI bundle's own skip warning"
        assert "raven web will not start" in text, f"{name}: page skip names no consequence"
        # Naming the new path is not the same as having dropped the old one. The
        # page's sources moved from `ui/` to `ui-web/` and this test was where the
        # omission hid: it asserted the strings it was handed, so an installer
        # still probing, entering and assembling the directory that no longer
        # exists satisfied it. A source install that does that produces no page
        # and only warns, which is the failure this case exists to prevent.
        for path in stale:
            assert path not in text, f"{name}: still builds from the removed ui/ tree ({path})"


def test_no_workflow_step_enters_the_removed_page_directory() -> None:
    """CI must not `cd` into a directory the repository no longer has.

    The page's sources moved from `ui/` to `ui-web/`. A workflow that updated
    its cache key and left `working-directory: ui` below it stops at `npm ci` on
    a fresh checkout -- before the contract check, the type-check and the tests
    it exists to run -- and the job's own failure is the only signal, in a step
    whose name says it is checking something else.

    Asserted over every workflow rather than the one that had the bug: this is a
    property of the tree, not of one file.
    """
    root = Path(__file__).resolve().parents[1]
    workflows = sorted((root / ".github" / "workflows").glob("*.yml"))
    assert workflows, "no workflows found -- the glob is wrong, not the tree"
    for path in workflows:
        text = path.read_text(encoding="utf-8")
        assert "working-directory: ui\n" not in text + "\n", f"{path.name}: enters the removed ui/ tree"
        assert "--prefix ui " not in text and "--prefix ui\n" not in text + "\n", (
            f"{path.name}: runs npm against the removed ui/ tree"
        )
        assert "python3 ui/build.py" not in text and "python ui/build.py" not in text, (
            f"{path.name}: assembles the page from the removed ui/ tree"
        )


def test_the_windows_installer_reads_back_every_npm_exit_code() -> None:
    """No unchecked native call may decide a build succeeded.

    PowerShell's ``$ErrorActionPreference`` does not cover native commands, and
    the variable that would change that, ``$PSNativeCommandUseErrorActionPreference``,
    is False by default as late as 7.6.5 -- so this is not a 5.1-only hazard. An
    unchecked ``npm`` failure returns to the caller, runs the next ``npm``
    anyway, and the installer goes on to report success with no artifact. The
    bundle's own build was the one that did this, which left bare ``raven`` --
    the TUI -- unusable after a green install.
    """
    lines = (Path(__file__).resolve().parents[1] / "install.ps1").read_text().splitlines()
    calls = [i for i, line in enumerate(lines) if "$npm.Source" in line]
    assert calls, "no npm invocation found; this test no longer guards anything"
    unchecked = [lines[i].strip() for i in calls if "$LASTEXITCODE" not in (lines[i + 1] if i + 1 < len(lines) else "")]
    assert not unchecked, f"npm invocations with no exit-code check: {unchecked}"


def test_installers_no_longer_probe_config_to_word_a_closing_hint() -> None:
    """Both installers used to read config.json only so the closing hint could
    say "Raven updated" instead of "All set". There is no closing hint now --
    both paths end on the same running page -- so the probe has to go with it,
    or it reads as a decision the script still makes.
    """
    root = Path(__file__).resolve().parents[1]
    for name in ("install.sh", "install.ps1"):
        text = (root / name).read_text()
        assert "config.json" not in text, name
        assert "All set" not in text, name
        assert "Raven updated" not in text, name


def test_readme_quickstart_matches_the_installer() -> None:
    """Both READMEs' Quick Start must describe the clone install the way the
    installer behaves. ``./install.sh`` and a piped run do different things from
    inside a checkout -- local mode requires ``$0`` to be a real file -- and
    RAVEN_LOCAL_SRC is the documented opt-out. A reader who cannot see that from
    the README installs the release wheel believing they installed their tree.

    This replaces a pin on the old "Onboard and run" heading. The installers no
    longer close with a first-run hint and the READMEs no longer carry that
    section, so the two have no shared command left to agree on; the clone
    install is what they must not drift on now.

    The section is located by its heading text rather than by the decorative
    prefix in front of it. Pinning that prefix meant a purely cosmetic heading
    restyle failed here with a bare StopIteration that named neither the file
    nor what it had been looking for. Each README carries its own heading word
    because the two are written in different languages.
    """
    root = Path(__file__).resolve().parents[1]
    assert "RAVEN_LOCAL_SRC" in (root / "install.sh").read_text(encoding="utf-8")
    for name, heading in (("README.md", "Quick Start"), ("README.zh-CN.md", "快速开始")):
        text = (root / name).read_text(encoding="utf-8")
        sections = [
            b for b in re.split(r"^## ", text, flags=re.MULTILINE) if b.partition("\n")[0].rstrip().endswith(heading)
        ]
        assert len(sections) == 1, f"{name}: expected one '## ...{heading}' section, found {len(sections)}"
        quickstart = sections[0]
        assert "git clone" in quickstart, name
        assert "./install.sh" in quickstart, name
        assert "RAVEN_LOCAL_SRC" in quickstart, name


def test_pick_model_shows_default_positioning_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Before prompting, ``_pick_model`` explains why the prefilled default
    model is recommended (not just its name)."""
    import re
    from types import SimpleNamespace

    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    monkeypatch.setattr(onboard_commands.console, "_width", 200)
    monkeypatch.setattr(questionary, "autocomplete", lambda *a, **kw: _FQ("m1"))
    spec = SimpleNamespace(
        name="openai",
        default_model="m1",
        litellm_prefix="",
        skip_prefixes=(),
        keywords=("openai",),
    )
    chosen = onboard_commands._pick_model(
        "openai",
        spec,
        current_model=None,
        model_ids=["m1", "m2"],
        probe_status="ok",
        user_provided_model=None,
        non_interactive=False,
    )
    captured_out = capsys.readouterr().out
    assert re.search(r"Default: .*—", captured_out)
    assert chosen == "openai/m1"


def test_memory_skip_hints_configure_later(
    tmp_env: Path,
    everos_isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """The Step 4 skip/non-interactive exit must name the remediation command,
    matching the give-up exit's 'run raven onboard again' hint."""
    import re

    monkeypatch.setattr(onboard_commands.console, "_width", 200)
    onboard_commands._step4_memory(skip=True, non_interactive=False, main_model=None, warnings=[])
    out = " ".join(capsys.readouterr().out.split())
    assert re.search(r"raven onboard.*again", out)


def test_sandbox_host_choice_warns_and_confirms(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Interactively picking host must show the prompt-injection risk warning
    and pass through an explicit confirmation before persisting."""
    import re

    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    confirm_calls: list = []

    def _confirm(*a, **kw):
        confirm_calls.append((a, kw))
        return _FQ(True)

    monkeypatch.setattr(onboard_commands.console, "_width", 200)
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ("none"))
    monkeypatch.setattr(questionary, "confirm", _confirm)
    onboard_commands._step2_sandbox(skip=False, non_interactive=False)
    out = capsys.readouterr().out
    confirm_called = bool(confirm_calls)
    assert confirm_called
    assert re.search(r"full host privileges|host access", out, re.I)
    assert json.loads(tmp_env.read_text())["tools"]["sandbox"]["backend"] == "none"


def test_sandbox_host_decline_returns_to_menu(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Declining the host confirmation re-shows the run-location menu instead
    of persisting; the next pick (openshell) wins."""
    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    answers = iter(["none", "openshell"])
    monkeypatch.setattr(questionary, "select", lambda *a, **kw: _FQ(next(answers)))
    monkeypatch.setattr(questionary, "confirm", lambda *a, **kw: _FQ(False))
    monkeypatch.setattr(onboard_commands, "_probe_openshell", lambda: (True, "ok"))
    onboard_commands._step2_sandbox(skip=False, non_interactive=False)
    assert json.loads(tmp_env.read_text())["tools"]["sandbox"]["backend"] == "openshell"


def test_sandbox_non_interactive_host_warns(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Non-interactive runs landing on host still surface the risk warning
    (without blocking, keeping headless usable)."""
    import re

    monkeypatch.setattr(onboard_commands.console, "_width", 200)
    onboard_commands._step2_sandbox(skip=False, non_interactive=True)
    out = capsys.readouterr().out
    assert re.search(r"full host privileges|host access", out, re.I)


def test_step2_skip_path_reports_the_backend_it_actually_keeps(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """[N7-F7] The skip/non-interactive branch used to print "host (direct)"
    unconditionally while writing nothing -- re-running over a sandboxed config
    kept the sandbox and told the user it kept host. The message must render the
    backend it actually keeps."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(onboard_commands.console, "_width", 200)
    monkeypatch.setattr(onboard_commands, "_current_sandbox_backend", lambda: "openshell")
    onboard_commands._step2_sandbox(skip=True, non_interactive=False)
    out = capsys.readouterr().out
    assert "Sandbox (OpenShell)" in out
    assert "Host (direct)" not in out


@pytest.mark.parametrize(("skip", "non_interactive"), [(True, False), (False, True)])
def test_step2_on_windows_keeps_the_configured_sandbox_backend(
    monkeypatch: pytest.MonkeyPatch, capsys, skip: bool, non_interactive: bool
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(onboard_commands.console, "_width", 300)
    monkeypatch.setattr(onboard_commands, "_current_sandbox_backend", lambda: "openshell")
    persisted: list[str] = []
    monkeypatch.setattr(onboard_commands, "_persist_sandbox_backend", persisted.append)
    onboard_commands._step2_sandbox(skip=skip, non_interactive=non_interactive)
    out = capsys.readouterr().out
    assert "Keeping run location: Sandbox (OpenShell)" in out
    assert "run directly" not in out and "full host privileges" not in out
    assert persisted == []


def test_everos_role_optionality_matches_design():
    """Design guard: the memory llm role is mandatory (no skip affordance in
    the wizard) while embedding/rerank/multimodal degrade gracefully and stay
    skippable. Keeps the wizard metadata aligned with the health contract."""
    from raven_everos.health import DEGRADING_SECTIONS, REQUIRED_SECTIONS
    from raven_everos.onboard import _EVEROS_ROLES

    assert REQUIRED_SECTIONS == ("llm",)
    assert set(DEGRADING_SECTIONS) == {"embedding", "rerank", "multimodal"}
    assert "skip_note" not in _EVEROS_ROLES["llm"]
    for role in DEGRADING_SECTIONS:
        assert "skip_note" in _EVEROS_ROLES[role]


class TestMemoryEnabledRespectsOwnership:
    """ "Configured" means something different for a root raven does not own.

    The check reads ``[llm]`` out of the active root's toml, which for a
    user-managed EverOS is a file raven has promised never to touch -- and
    since a user-managed root is no longer recorded at all, there is no path to
    read. What raven knows about such a server is its address and that a health
    probe once answered there; that is the whole of what "configured" can mean.
    """

    def test_an_unowned_slice_is_enabled_on_its_address_alone(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:

        tmp_env.write_text(
            json.dumps(
                {
                    "memory": {"backend": "everos"},
                    "plugins": {"config": {"everos-memory": {"owned": False, "base_url": "http://localhost:8000"}}},
                }
            ),
            encoding="utf-8",
        )

        def _must_not_read_their_toml(_section: str) -> bool:
            raise AssertionError("read the user's everos.toml for an unowned root")

        monkeypatch.setattr(onboard_everos, "_everos_role_configured", _must_not_read_their_toml)

        assert onboard_everos._configured() is True

    def test_an_unowned_slice_without_an_address_is_not_enabled(self, tmp_env: Path) -> None:

        tmp_env.write_text(
            json.dumps(
                {
                    "memory": {"backend": "everos"},
                    "plugins": {"config": {"everos-memory": {"owned": False}}},
                }
            ),
            encoding="utf-8",
        )

        assert onboard_everos._configured() is False

    def test_an_owned_slice_still_reads_the_llm_role(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:

        tmp_env.write_text(
            json.dumps(
                {
                    "memory": {"backend": "everos"},
                    "plugins": {"config": {"everos-memory": {"owned": True, "base_url": "http://localhost:18791"}}},
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(onboard_everos, "_everos_role_configured", lambda _s: False)

        assert onboard_everos._configured() is False


class TestTheConvergenceTargetIsConfigured:
    """Where a raven-managed server should listen is a setting, not a constant.

    Comparing the running address against a hardcoded 18791 cannot tell a port
    an old raven left behind from a port the user picked on purpose, so it
    treated both as drift and moved them back -- announcing the user's own
    choice as "a port an earlier Raven version used".
    """

    def test_defaults_to_the_shipped_port(self, tmp_env: Path) -> None:

        tmp_env.write_text(json.dumps({}), encoding="utf-8")

        assert onboard_everos._configured_target_url() == "http://localhost:18791"

    def test_a_recorded_port_wins(self, tmp_env: Path) -> None:

        tmp_env.write_text(
            json.dumps({"plugins": {"config": {"everos-memory": {"port": 20000}}}}),
            encoding="utf-8",
        )

        assert onboard_everos._configured_target_url() == "http://localhost:20000"


class TestPointingRavenAtAnEverosYouRun:
    """Self-managed setup is a turn the user takes, not one raven proposes.

    Discovery no longer looks for anyone else's EverOS, so this path starts
    with a person who knows they run one and types its address. Nothing about
    that server is inspected beyond a single health probe, and nothing about it
    is recorded beyond where it answers -- not even its root, so there is no
    path on disk raven could write to even by mistake.
    """

    @staticmethod
    def _stub_prompts(monkeypatch, *, host: str, port: str) -> None:
        import questionary

        answers = iter([host, port])
        # _prompt_text reaches questionary through the shell the host lends, and
        # that resolves through the shared wizard module, so that is where the
        # stub has to land.
        monkeypatch.setattr(questionary, "text", lambda *a, **kw: _Answer(next(answers)))
        monkeypatch.setattr(_onboard_shared, "_require_questionary", lambda: questionary)

    def test_a_reachable_address_is_recorded_without_a_root(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from raven_everos.server import ProbeVerdict

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        self._stub_prompts(monkeypatch, host="127.0.0.1", port="8000")
        monkeypatch.setattr("raven_everos.server.probe_health", lambda _u, **_kw: ProbeVerdict.OK)

        assert onboard_everos._use_self_managed_everos() is True

        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["base_url"] == "http://127.0.0.1:8000"
        assert slice_["owned"] is False
        assert "root" not in slice_, "recorded a path into a root raven promised not to touch"

    def test_an_unreachable_address_is_refused(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Recording an address that never answered would defer the failure to
        every future session, with nothing left to say why."""
        import questionary

        from raven_everos.server import ProbeVerdict

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        self._stub_prompts(monkeypatch, host="127.0.0.1", port="8000")
        # A refusal now offers a retype before giving up; this case is the
        # giving-up branch, so answer it that way.
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer("skip"))
        monkeypatch.setattr("raven_everos.server.probe_health", lambda _u, **_kw: ProbeVerdict.REFUSED)

        assert onboard_everos._use_self_managed_everos() is False

        slice_ = (json.loads(tmp_env.read_text()).get("plugins") or {}).get("config", {}).get("everos-memory", {})
        assert not slice_.get("base_url")

    def test_no_port_default_is_offered(self) -> None:
        """The port is the user's to state. Pre-filling raven's own 18791 is an
        invitation to accept it by reflex, and accepting it points this path at
        the managed setup's address."""
        import inspect

        src = inspect.getsource(onboard_everos._use_self_managed_everos)
        assert "18791" not in src


class TestTheIntendedPortIsAlwaysRecorded:
    """The target address is only a setting if something writes it.

    _configured_target_url reads `port` to tell a port an old raven left behind
    from one the user chose. Only the adopt branch ever wrote it, so on every
    ordinary converge the field stayed absent and the target fell back to the
    shipped constant -- which is exactly the behaviour the field exists to
    prevent, arriving one branch further along.
    """

    def test_setting_the_address_records_the_port_with_it(self, tmp_env: Path) -> None:

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        onboard_everos._set_base_url("http://localhost:20000")

        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["base_url"] == "http://localhost:20000"
        assert slice_["port"] == 20000, "address recorded without the intent behind it"

    def test_the_target_then_survives_a_second_run(self, tmp_env: Path) -> None:

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        onboard_everos._set_base_url("http://localhost:20000")

        assert onboard_everos._configured_target_url() == "http://localhost:20000"


class TestSwitchingToSelfManagedClearsTheOldRoot:
    """`owned: False` next to a stale `root` is a contradiction with teeth.

    The slice is written by merge, so recording a self-managed address left any
    previously recorded root in place. configure_everos_env exports that root
    as EVEROS_ROOT, so raven would still be pointed at a directory it had just
    promised to stop touching -- and the promise was documented as structural
    precisely because no path is recorded.
    """

    def test_the_previous_root_does_not_survive(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from raven_everos.server import ProbeVerdict

        tmp_env.write_text(
            json.dumps(
                {
                    "memory": {"backend": "everos"},
                    "plugins": {"config": {"everos-memory": {"root": "/previous/root", "owned": True}}},
                }
            ),
            encoding="utf-8",
        )
        import questionary

        answers = iter(["127.0.0.1", "8000"])
        monkeypatch.setattr(questionary, "text", lambda *a, **kw: _Answer(next(answers)))
        monkeypatch.setattr(_onboard_shared, "_require_questionary", lambda: questionary)
        monkeypatch.setattr("raven_everos.server.probe_health", lambda _u, **_kw: ProbeVerdict.OK)

        assert onboard_everos._use_self_managed_everos() is True

        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["owned"] is False
        assert "root" not in slice_, "kept a path into a root raven promised not to touch"


class TestTheManagedPortIsOfferedNotImposed:
    """18791 is a recommendation, not a fixed address.

    A managed setup could only ever reach a different port by having a server
    already running on one and the user electing to keep it. Nobody could say
    up front "use this port instead", which is the case that matters when 18791
    is already taken -- there the managed path had no way forward at all.
    """

    def test_a_free_port_is_not_worth_a_screen(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: True)
        monkeypatch.setattr(
            onboard_everos, "_prompt_text", lambda *a, **kw: pytest.fail("asked about a port that was free")
        )

        assert onboard_everos._ask_managed_port(Path("/r")) == 18791

    def test_a_typed_port_is_recorded_as_the_target(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda p: p == 20000)
        monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        monkeypatch.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: "20000")

        assert onboard_everos._ask_managed_port(Path("/r")) == 20000

    def test_nonsense_is_rejected_until_the_default_is_kept(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: False)
        monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        answers = iter(["not-a-port", ""])
        monkeypatch.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: next(answers))

        assert onboard_everos._ask_managed_port(Path("/r")) == 18791

    def test_an_already_recorded_port_is_the_offered_default(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A second run must not offer 18791 to someone who already moved off
        it -- accepting the offer would silently undo their choice."""

        tmp_env.write_text(
            json.dumps({"plugins": {"config": {"everos-memory": {"port": 20000}}}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: False)
        monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        seen: list[str] = []
        answers = iter(["20000", ""])

        def _spy(_label, **kw):
            seen.append(kw.get("default", ""))
            return next(answers)

        monkeypatch.setattr(onboard_everos, "_prompt_text", _spy)

        assert onboard_everos._ask_managed_port(Path("/r")) == 20000
        assert seen == ["20000", "20000"]

    def test_a_declared_default_is_the_port_checked(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A caller that brings its own port -- the reuse lane, whose root
        declares one -- has that port checked, not raven's recorded intent."""

        tmp_env.write_text(
            json.dumps({"plugins": {"config": {"everos-memory": {"port": 20000}}}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: True)
        monkeypatch.setattr(
            onboard_everos, "_prompt_text", lambda *a, **kw: pytest.fail("asked about a port that was free")
        )

        assert onboard_everos._ask_managed_port(Path("/r"), default=1995) == 1995

    def test_an_occupied_answer_is_rechecked(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Typing a port that is also taken asks again instead of starting
        into a bind failure one screen later."""

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda p: p == 20001)
        monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        answers = iter(["20000", "20001"])
        monkeypatch.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: next(answers))

        assert onboard_everos._ask_managed_port(Path("/r")) == 20001

    def test_an_out_of_range_port_is_rejected_not_fatal(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The bind test raises OverflowError outside 0-65535, so a typed
        out-of-range port must be rejected before it reaches the socket."""

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        seen: list[int] = []

        def _port_is_free(p: int) -> bool:
            if not (0 < p <= 65535):
                raise OverflowError("bind(): port must be 0-65535")
            seen.append(p)
            return p == 20000

        monkeypatch.setattr(onboard_everos, "_port_is_free", _port_is_free)
        answers = iter(["70000", "0", "20000"])
        monkeypatch.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: next(answers))

        assert onboard_everos._ask_managed_port(Path("/r")) == 20000
        assert seen == [18791, 20000], "the bind test saw the out-of-range answers"

    def test_the_bind_guard_rejects_out_of_range_ports(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """0 and >65535 must not reach the socket: bind(0) silently takes an
        ephemeral port, and bind(70000) raises OverflowError."""

        assert onboard_everos._port_is_free(0) is False
        assert onboard_everos._port_is_free(70000) is False

    def test_force_prompt_asks_even_when_the_port_is_free(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Change port is an explicit request; deciding the port is fine and
        staying put makes the menu item look broken."""

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: True)
        prompted: list[str] = []
        monkeypatch.setattr(
            onboard_everos,
            "_prompt_text",
            lambda _label, **kw: prompted.append(kw.get("default", "")) or "20000",
        )

        assert onboard_everos._ask_managed_port(Path("/r"), force_prompt=True) == 20000
        assert prompted == ["18791"]

    def test_the_build_path_asks(self) -> None:
        import inspect

        assert "_ask_managed_port" in inspect.getsource(onboard_everos._step4_memory)


class TestARefusedSelfManagedAddressReturnsToTheLaneQuestion:
    """Choosing self-managed and mistyping the port is not a change of mind.

    The step used to fall through to the managed path, so a user who had just
    said "I run my own EverOS" was walked through four model roles and an API key
    for a setup they had not asked for. Ending the step outright was the other
    over-correction: the address was refused because the server is not up yet or
    a digit is wrong, and both are fixed where the user already is.
    """

    @staticmethod
    def _seed(tmp_env: Path) -> None:
        tmp_env.write_text(json.dumps({"memory": {"backend": "everos"}}), encoding="utf-8")

    def test_the_wizard_does_not_go_on_to_configure_models(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import questionary

        self._seed(tmp_env)
        monkeypatch.setattr(onboard_everos, "_use_self_managed_everos", lambda: False)
        monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
        monkeypatch.setattr(
            onboard_everos,
            "_config_everos_role",
            lambda **_kw: pytest.fail("configured a managed model after the user chose self-managed"),
        )
        monkeypatch.setattr(_discover_mod, "discover", lambda **_kw: [])
        answers = iter(["self", "skip"])
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer(next(answers)))

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert next(answers, None) is None, "the lane question was not asked again"

    def test_the_refusal_itself_changes_nothing(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The setup that was working a moment ago still is.

        Only the answer given on the second pass decides -- here "skip", which
        resolves a modelless seed to off rather than leaving the runtime to
        activate everos with nothing behind it.
        """
        import questionary

        self._seed(tmp_env)
        monkeypatch.setattr(onboard_everos, "_use_self_managed_everos", lambda: False)
        monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
        monkeypatch.setattr(_discover_mod, "discover", lambda **_kw: [])
        answers = iter(["self", "skip"])
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer(next(answers)))

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        data = json.loads(tmp_env.read_text())
        assert data["memory"]["backend"] is None
        assert "everos-memory" not in (data.get("plugins") or {}).get("config", {})


class TestARefusedAddressCanBeRetyped:
    """A mistyped port should cost a retype, not a whole onboard run.

    Ending the step outright was right about not falling through to the managed
    path, but wrong about the most likely cause: the address was refused because
    the server is not up yet or the port has a digit wrong. Both are fixed in
    one line, and neither is a reason to send the user back to the start.
    """

    @staticmethod
    def _prompts(monkeypatch, answers):

        it = iter(answers)
        monkeypatch.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: next(it))

    @staticmethod
    def _choices(monkeypatch, answers):
        import questionary

        it = iter(answers)
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer(next(it)))
        monkeypatch.setattr(_onboard_shared, "_require_questionary", lambda: questionary)

    def test_a_second_address_is_accepted(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from raven_everos.server import ProbeVerdict

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        self._prompts(monkeypatch, ["127.0.0.1", "8000", "127.0.0.1", "8100"])
        self._choices(monkeypatch, ["retry"])
        seen: list[str] = []

        def _probe(url, **_kw):
            seen.append(url)
            return ProbeVerdict.OK if url.endswith(":8100") else ProbeVerdict.REFUSED

        monkeypatch.setattr("raven_everos.server.probe_health", _probe)

        assert onboard_everos._use_self_managed_everos() is True
        assert seen == ["http://127.0.0.1:8000", "http://127.0.0.1:8100"]
        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["base_url"] == "http://127.0.0.1:8100"

    def test_skipping_gives_up_without_recording_anything(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from raven_everos.server import ProbeVerdict

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        self._prompts(monkeypatch, ["127.0.0.1", "8000"])
        self._choices(monkeypatch, ["skip"])
        monkeypatch.setattr("raven_everos.server.probe_health", lambda _u, **_kw: ProbeVerdict.REFUSED)

        assert onboard_everos._use_self_managed_everos() is False
        slice_ = (json.loads(tmp_env.read_text()).get("plugins") or {}).get("config", {}).get("everos-memory", {})
        assert not slice_.get("base_url")

    def test_a_nonsense_port_offers_the_same_choice(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A typo in the port is the same mistake as a typo in the host; it
        should not be the one that ends the step without asking."""
        from raven_everos.server import ProbeVerdict

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        self._prompts(monkeypatch, ["127.0.0.1", "80o0", "127.0.0.1", "8000"])
        self._choices(monkeypatch, ["retry"])
        monkeypatch.setattr("raven_everos.server.probe_health", lambda _u, **_kw: ProbeVerdict.OK)

        assert onboard_everos._use_self_managed_everos() is True


class TestARefusalDoesNotAnnounceAnythingItDidNotDo:
    """Between the refused address and the next question, nothing is claimed.

    The old step turned memory off here and said so. It now returns to the lane
    question with the config untouched, so a line about memory being off would be
    describing something that has not happened.
    """

    def test_nothing_between_the_two_questions_says_memory_is_off(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        import questionary

        tmp_env.write_text(json.dumps({"memory": {"backend": "everos"}}), encoding="utf-8")
        monkeypatch.setattr(onboard_everos, "_use_self_managed_everos", lambda: False)
        monkeypatch.setattr(onboard_everos, "_configured", lambda: False)
        monkeypatch.setattr(_discover_mod, "discover", lambda **_kw: [])
        answers = iter(["self", "skip"])
        # One snapshot per question, so what follows the refusal can be read on
        # its own instead of being mixed with the closing lines of the step.
        between: list[str] = []

        def _select(*_a: object, **_kw: object) -> object:
            between.append(capsys.readouterr().out)
            return _Answer(next(answers))

        monkeypatch.setattr(questionary, "select", _select)

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        assert len(between) == 2, "the lane question was not asked again"
        after_refusal = " ".join(between[1].split())
        assert "长期记忆保持关闭" not in after_refusal
        assert "stays off" not in after_refusal
        assert "left as it is" not in after_refusal


class TestReconfiguringRestartsOurOwnService:
    """Rewriting the models has to reach the process that reads them.

    EverOS builds its LLM client in the API lifespan, at startup, so a server
    already running keeps the models it booted with. Reconfiguring therefore
    wrote new models to disk and left them inert: the wizard's closing
    `ensure_everos_server` finds the address answering and returns, and the
    user's change silently takes effect at some unrelated restart.
    """

    def test_our_own_port_is_not_reported_as_taken(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The occupancy check is a bind test, so a service we started and are
        about to restart into looks exactly like a stranger squatting."""
        from raven_everos.server import LockHolder

        tmp_env.write_text(
            json.dumps({"plugins": {"config": {"everos-memory": {"port": 31995, "root": "/r"}}}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: False)
        monkeypatch.setattr(
            onboard_everos,
            "_lock_holder",
            lambda _root: LockHolder(pid=1, cmdline="everos server start --root /r", port=31995),
        )
        monkeypatch.setattr(
            onboard_everos, "_prompt_text", lambda *a, **kw: pytest.fail("asked about a port that is ours")
        )

        assert onboard_everos._ask_managed_port(Path("/r")) == 31995

    def test_a_stranger_on_the_port_still_asks(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:

        tmp_env.write_text(json.dumps({}), encoding="utf-8")
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda p: p == 19999)
        monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        monkeypatch.setattr(onboard_everos, "_prompt_text", lambda *a, **kw: "19999")

        assert onboard_everos._ask_managed_port(Path("/r")) == 19999

    def test_the_running_service_is_stopped_before_the_restart(self, monkeypatch: pytest.MonkeyPatch) -> None:

        stopped: list[str] = []
        monkeypatch.setattr(onboard_everos, "_stop_for_reload", lambda root: stopped.append(str(root)) or True)
        assert "_stop_for_reload" in __import__("inspect").getsource(onboard_everos._step4_memory)

    def test_stop_for_reload_is_a_noop_when_nothing_runs(self, monkeypatch: pytest.MonkeyPatch) -> None:

        monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: None)
        assert onboard_everos._stop_for_reload(Path("/r")) is False

    def test_a_stop_that_does_not_finish_says_which_way_it_failed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Three situations a bool collapsed into one: a process raven never
        started, a signal that could not be delivered, and a server still
        draining. The wizard told a user whose memory tasks were mid-flight that
        raven had not started the process, which is simply untrue."""
        from raven_everos.server import StopOutcome

        said: list[str] = []
        monkeypatch.setattr(onboard_everos, "_lock_holder", lambda _root: SimpleNamespace(pid=7))
        # The whole UI, not one field: it is a frozen dataclass, and what this
        # case is about is the sentence, not the plumbing under it.
        monkeypatch.setattr(
            onboard_everos,
            "_UI",
            SimpleNamespace(
                console=SimpleNamespace(print=lambda *a, **kw: said.append(str(a[0]))),
                t=lambda text, **kw: text.format(**kw) if kw else text,
            ),
        )
        monkeypatch.setattr("raven_everos.server.stop_for_reload", lambda _root: StopOutcome.STILL_DRAINING)

        assert onboard_everos._stop_for_reload(Path("/r")) is False
        assert any("still finishing memory work" in m for m in said), said

    def test_a_role_the_shell_set_reports_the_shell_s_model(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An operator who exported the endpoint outranks raven, so the menu has
        to name what they set rather than the pin raven happens to hold."""
        monkeypatch.setattr(onboard_everos, "_everos_role_configured", lambda _s: True)
        monkeypatch.setattr("raven_everos.config.role_is_env_managed", lambda _s: True)
        monkeypatch.setenv("EVEROS_RERANK__MODEL", "theirs/reranker")

        assert onboard_everos._configured_model("rerank") == "theirs/reranker"


class TestIntentAndAddressAreDifferentQuestions:
    """Where it should be, and where it is, are answered from different fields.

    Convergence compares them, so it must not read the current address as the
    intent -- doing that makes every pre-upgrade install look like it is already
    where it belongs, and the "keep it or move it" question never fires. The
    upgrade path then quietly ends at the old port forever, which is the
    outcome the question exists to put in front of the user.

    Creating a root is the other question, and there a recorded address is the
    best answer available: ignoring it was the original defect behind
    "start the everos server at its configured address, not the default".
    """

    def test_no_recorded_intent_targets_the_default(self, tmp_env: Path) -> None:

        tmp_env.write_text(
            json.dumps({"plugins": {"config": {"everos-memory": {"base_url": "http://localhost:1995"}}}}),
            encoding="utf-8",
        )

        assert onboard_everos._configured_target_url() == "http://localhost:18791"

    def test_recorded_intent_wins(self, tmp_env: Path) -> None:

        tmp_env.write_text(
            json.dumps(
                {"plugins": {"config": {"everos-memory": {"base_url": "http://localhost:1995", "port": 20000}}}}
            ),
            encoding="utf-8",
        )

        assert onboard_everos._configured_target_url() == "http://localhost:20000"

    def test_creating_a_root_still_honours_a_recorded_address(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The build path is where "do not ignore the configured address"
        belongs; convergence is not."""

        tmp_env.write_text(
            json.dumps({"plugins": {"config": {"everos-memory": {"base_url": "http://localhost:1995"}}}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: True)

        assert onboard_everos._ask_managed_port(Path("/r")) == 1995


class TestTheLaneDecidesOwnership:
    """Who runs everos is answered once, and nothing infers it again.

    The enabled menu used to be shared, so a self-managed install got Keep or
    Reconfigure -- and Reconfigure, the only plausible button for "change the
    address of my own server", walked the four model roles, recorded raven's own
    root, flipped ``owned`` to true and replaced the address, none of it
    confirmed. There is now one question, before any of that.
    """

    @staticmethod
    def _self_managed(tmp_env: Path) -> None:
        tmp_env.write_text(
            json.dumps(
                {
                    "memory": {"backend": "everos"},
                    "plugins": {"config": {"everos-memory": {"owned": False, "base_url": "http://127.0.0.1:8000"}}},
                }
            ),
            encoding="utf-8",
        )

    def test_the_self_managed_lane_never_reaches_the_model_roles(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Configuring models is not an action that exists for a server the user
        runs: those are their keys and their toml."""
        import questionary

        self._self_managed(tmp_env)
        monkeypatch.setattr(_discover_mod, "discover", lambda **_kw: [])
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer("self"))
        monkeypatch.setattr(
            onboard_everos,
            "_config_everos_role",
            lambda **_kw: pytest.fail("walked a self-managed install through the model roles"),
        )
        monkeypatch.setattr(onboard_everos, "_use_self_managed_everos", lambda: True)

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

    def test_skipping_leaves_a_self_managed_setup_untouched(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Nothing may flip owned, record a root, or move the address behind a skip."""
        import questionary

        self._self_managed(tmp_env)
        monkeypatch.setattr(_discover_mod, "discover", lambda **_kw: [])
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer("skip"))

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        data = json.loads(tmp_env.read_text())
        slice_ = data["plugins"]["config"]["everos-memory"]
        assert slice_["owned"] is False
        assert slice_["base_url"] == "http://127.0.0.1:8000"
        assert "root" not in slice_
        assert data["memory"]["backend"] == "everos", "turned off a working self-managed setup"

    @pytest.mark.parametrize("recorded_port", [None, 8000])
    def test_the_managed_lane_does_not_inherit_their_address(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch, recorded_port: int | None
    ) -> None:
        """Raven's own service must not be configured on the user's port.

        A merging write keeps the old address, and ``_ask_managed_port`` reads
        exactly that as the port raven is meant to listen on -- silently when
        their server is stopped (the natural order: shut it down, then re-run
        onboard), and with "already in use by something else" pointing at their
        own EverOS when it is not. Both shapes are parametrized: a reuse recorded
        through ``_set_base_url`` leaves an explicit ``port`` behind as well as
        the address, and the address alone is what a self-managed setup records.
        """
        import questionary

        from raven_everos import config as ue

        mine = tmp_env.parent / "mine"
        monkeypatch.setattr(ue, "default_everos_root", lambda: mine)
        monkeypatch.setattr(ue, "legacy_everos_root", lambda: tmp_env.parent / "legacy")
        slice_in: dict[str, Any] = {"owned": False, "base_url": "http://127.0.0.1:8000"}
        if recorded_port is not None:
            slice_in["port"] = recorded_port
        tmp_env.write_text(
            json.dumps({"memory": {"backend": "everos"}, "plugins": {"config": {"everos-memory": slice_in}}}),
            encoding="utf-8",
        )
        assert onboard_everos._configured() is True

        monkeypatch.setattr(_discover_mod, "discover", lambda **_kw: [])
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer("managed"))
        monkeypatch.setattr(onboard_everos, "_config_everos_role", lambda **_kw: None)
        monkeypatch.setattr(onboard_everos, "_report_everos_capabilities", lambda: None)
        monkeypatch.setattr(onboard_everos, "_stop_for_reload", lambda *_a, **_kw: None)
        # Their server is stopped, so every port looks free and nothing prompts:
        # the port raven ends up on is whatever the record hands it.
        monkeypatch.setattr(onboard_everos, "_port_is_free", lambda _p: True)

        async def _ok(*_a: object, **_kw: object) -> None:
            return None

        monkeypatch.setattr("raven_everos.server.ensure_everos_server", _ok)

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["owned"] is True
        assert Path(slice_["root"]) == mine
        assert slice_["port"] == 18791, "raven's own service was parked on the user's port"
        assert slice_["base_url"] == "http://localhost:18791"

    def test_a_managed_port_the_user_moved_to_survives_the_switch(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Retracting the address is about theirs, not about raven's own.

        Taking over a found root also reaches here, and there the recorded
        address can be raven's own on a port the user deliberately moved to.
        Dropping that offers 18791 again on the next run, which is the silent
        undo ``_ask_managed_port`` exists to prevent.
        """

        mine = tmp_env.parent / "mine"
        tmp_env.write_text(
            json.dumps(
                {
                    "plugins": {
                        "config": {
                            "everos-memory": {
                                "owned": True,
                                "root": str(tmp_env.parent / "old"),
                                "base_url": "http://localhost:20000",
                                "port": 20000,
                            }
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        onboard_everos._adopt_root(mine)

        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert Path(slice_["root"]) == mine
        assert slice_["port"] == 20000
        assert slice_["base_url"] == "http://localhost:20000"


class TestALeftoverRootIsOnlyTakenOverOnPurpose:
    """A directory on disk cannot start a takeover by itself.

    An abandoned raven root -- the normal shape after switching to a server of
    one's own -- was picked by discovery, recorded as owned and converged before
    any menu appeared, silently moving the user off their own server. Taking it
    over is now something the managed lane does, after being chosen.
    """

    def test_a_leftover_root_is_untouched_when_the_lane_is_not_chosen(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import questionary

        tmp_env.write_text(
            json.dumps(
                {
                    "memory": {"backend": "everos"},
                    "plugins": {"config": {"everos-memory": {"owned": False, "base_url": "http://127.0.0.1:8000"}}},
                }
            ),
            encoding="utf-8",
        )
        leftover = _root_state(Path("/leftover/everos"), alive=False, lock_held=False)
        monkeypatch.setattr(_discover_mod, "discover", lambda: [leftover])
        monkeypatch.setattr(questionary, "select", lambda *a, **kw: _Answer("skip"))
        monkeypatch.setattr(
            onboard_everos,
            "_found_root_menu",
            lambda _s: pytest.fail("offered a takeover the user did not ask for"),
        )

        onboard_commands._step4_memory(skip=False, non_interactive=False, main_model="openai/gpt-4o-mini", warnings=[])

        slice_ = json.loads(tmp_env.read_text())["plugins"]["config"]["everos-memory"]
        assert slice_["owned"] is False
        assert slice_["base_url"] == "http://127.0.0.1:8000"
        assert "root" not in slice_


# ---------------------------------------------------------------------------
# Step 5 — web access (vendor pick + key per vendor)
# ---------------------------------------------------------------------------


def _set_keys(cfg: Path, *, serper: str = "", jina: str = "") -> None:
    from raven.config import update_tools

    update_tools.set_web_search({"api_key": serper}, config_path=cfg)
    update_tools.set_jina_api_key(jina, config_path=cfg)


def test_env_file_carries_both_keys_owner_only(tmp_env: Path) -> None:
    import stat as _stat

    from raven.cli import onboard_web

    _set_keys(tmp_env, serper="sk-serper", jina="jina-abc")

    path = onboard_web.write_env_file()

    assert path is not None
    body = path.read_text(encoding="utf-8")
    assert "export SERPER_API_KEY=sk-serper" in body
    assert "export JINA_API_KEY=jina-abc" in body
    # The whole point of a separate file: the rc stays credential-free and this
    # one is not world-readable the way ~/.bashrc is under a 0022 umask.
    assert _stat.S_IMODE(path.stat().st_mode) == 0o600


def test_env_file_never_exports_a_key_that_is_not_set(tmp_env: Path) -> None:
    from raven.cli import onboard_web

    _set_keys(tmp_env, serper="sk-serper")

    body = onboard_web.write_env_file().read_text(encoding="utf-8")

    assert "export SERPER_API_KEY=sk-serper" in body
    # An empty export is not the same as no export: it would shadow a
    # JINA_API_KEY the user exported for themselves, turning a working key into
    # "". The unconfigured key gets the retire stanza instead, which is a no-op
    # unless raven is the one that exported it.
    assert "export JINA_API_KEY" not in body
    assert "unset JINA_API_KEY" in body


def test_env_file_is_not_created_when_neither_key_is_set(tmp_env: Path) -> None:
    from raven.cli import onboard_web

    _set_keys(tmp_env)

    assert onboard_web.write_env_file() is None
    assert not (Path.home() / ".raven" / "env").exists()


def test_clearing_a_key_retires_it_rather_than_only_dropping_the_export(tmp_env: Path) -> None:
    """Omitting the export is not the same as clearing the key.

    A shell that sourced the previous mirror already holds the value in its own
    environment, and every shell started from it inherits it. Re-sourcing a file
    that merely lacks the line leaves that untouched, so the credential the user
    just cleared stays live and the tools keep resolving it through their
    environment fallback.
    """
    from raven.cli import onboard_web

    _set_keys(tmp_env, serper="sk-serper", jina="jina-abc")
    path = onboard_web.write_env_file()

    _set_keys(tmp_env)
    again = onboard_web.write_env_file()

    body = path.read_text(encoding="utf-8")
    assert again == path
    assert "export SERPER_API_KEY" not in body
    assert "export JINA_API_KEY" not in body
    assert "unset SERPER_API_KEY" in body
    assert "unset JINA_API_KEY" in body


def test_a_cleared_key_is_gone_from_a_shell_that_inherited_it(tmp_env: Path) -> None:
    """The behaviour the file shape exists for, driven through a real shell.

    One process sources the configured mirror and then the cleared one, which is
    what a live shell does across a `raven onboard` that clears the key.
    """
    import shutil
    import subprocess

    from raven.cli import onboard_web

    _set_keys(tmp_env, serper="sk-serper")
    configured = onboard_web.write_env_file()
    kept = configured.with_name("configured.env")
    shutil.copyfile(configured, kept)

    _set_keys(tmp_env)
    cleared = onboard_web.write_env_file()

    out = subprocess.run(
        ["sh", "-c", f'. "{kept}"; . "{cleared}"; printf "[%s]" "${{SERPER_API_KEY-unset}}"'],
        capture_output=True,
        text=True,
        check=True,
    )

    assert out.stdout == "[unset]"


def test_clearing_does_not_disturb_a_key_the_user_exported_themselves(tmp_env: Path) -> None:
    """The other direction, which a blanket `unset` would get wrong.

    Someone who exports `SERPER_API_KEY` in their own rc, and never configured
    one in raven, must keep it: the mirror may only retire what it set itself.
    """
    import subprocess

    from raven.cli import onboard_web

    _set_keys(tmp_env, jina="jina-abc")
    cleared = onboard_web.write_env_file()

    out = subprocess.run(
        ["sh", "-c", f'export SERPER_API_KEY=mine; . "{cleared}"; printf "[%s]" "${{SERPER_API_KEY-unset}}"'],
        capture_output=True,
        text=True,
        check=True,
    )

    assert out.stdout == "[mine]"


def test_env_file_survives_a_key_that_would_break_the_shell(tmp_env: Path) -> None:
    import subprocess

    from raven.cli import onboard_web

    nasty = "a'b c$d\"e"
    _set_keys(tmp_env, serper=nasty)

    path = onboard_web.write_env_file()
    out = subprocess.run(
        ["sh", "-c", f'. "{path}"; printf %s "$SERPER_API_KEY"'],
        capture_output=True,
        text=True,
        check=True,
    )

    assert out.stdout == nasty


def test_bash_targets_the_login_profile_as_well_as_the_rc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``bash -lic`` reads the profile chain, not ``~/.bashrc``.

    The env capture every cli/acp sub-agent inherits from runs exactly that, so
    a line that lives only in ``~/.bashrc`` reaches a sub-agent solely by grace
    of a distro ``~/.profile`` that happens to source it. Both files are
    targeted: the profile for the capture and for login shells, the rc for the
    user's own interactive non-login terminals.
    """
    from raven.cli import onboard_web

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SHELL", "/bin/bash")

    assert onboard_web.rc_targets() == [tmp_path / ".profile", tmp_path / ".bashrc"]


def test_bash_profile_wins_over_profile_when_it_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """bash reads the FIRST of bash_profile / bash_login / profile, and stops.

    Writing to ``~/.profile`` on a home that has a ``~/.bash_profile`` puts the
    line in a file bash will never open.
    """
    from raven.cli import onboard_web

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SHELL", "/bin/bash")
    (tmp_path / ".bash_profile").write_text("", encoding="utf-8")

    assert onboard_web.rc_targets() == [tmp_path / ".bash_profile", tmp_path / ".bashrc"]


def test_zsh_targets_zshenv_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # ~/.zshenv is read by every zsh invocation, login or not, so one file is
    # the whole answer -- unlike bash, which needs two.
    from raven.cli import onboard_web

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SHELL", "/usr/bin/zsh")

    assert onboard_web.rc_targets() == [tmp_path / ".zshenv"]


def test_rc_targets_are_empty_for_a_shell_the_env_capture_cannot_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mirrors ``login_shell_env``'s own {bash, zsh} allowlist.

    Writing a fish rc would put the keys where the sub-agent env capture never
    looks, so the step reports the line instead of pretending it wired anything.
    """
    from raven.cli import onboard_web

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SHELL", "/usr/bin/fish")
    assert onboard_web.rc_targets() == []
    monkeypatch.delenv("SHELL", raising=False)
    assert onboard_web.rc_targets() == []


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash to run the capture")
def test_the_login_shell_capture_actually_sees_the_keys(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The end-to-end claim the whole step rests on.

    Everything else here checks a file's contents; this checks that the shell
    invocation ``login_shell_env`` performs -- and therefore every cli/acp
    sub-agent's environment -- comes back holding both keys. The home is given a
    ``~/.bash_profile`` that does not source ``~/.bashrc``, which is the shape
    that made an rc-only append silently reach nothing.
    """
    import subprocess

    from raven.cli import onboard_web

    home = Path.home()
    (home / ".bash_profile").write_text("# no bashrc sourcing here\n", encoding="utf-8")
    _set_keys(tmp_env, serper="sk-capture", jina="jina-capture")
    onboard_web.write_env_file()
    for target in onboard_web.rc_targets_for("bash"):
        onboard_web.ensure_rc_source_line(target)

    captured = subprocess.run(
        ["bash", "-lic", "env"],
        env={"HOME": str(home), "SHELL": "/bin/bash", "PATH": "/usr/local/bin:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        start_new_session=True,
    ).stdout

    assert "SERPER_API_KEY=sk-capture" in captured
    assert "JINA_API_KEY=jina-capture" in captured


def test_rc_source_line_is_appended_exactly_once(tmp_path: Path) -> None:
    from raven.cli import onboard_web

    rc = tmp_path / ".bashrc"
    rc.write_text("export PATH=/x\n", encoding="utf-8")

    assert onboard_web.ensure_rc_source_line(rc) is True
    # `onboard --reset` re-runs the step; a second append would grow the rc by a
    # line every time.
    assert onboard_web.ensure_rc_source_line(rc) is False

    body = rc.read_text(encoding="utf-8")
    assert body.count(onboard_web.RC_MARKER) == 1
    assert body.startswith("export PATH=/x\n")


def test_rc_source_line_does_not_break_a_shell_without_the_env_file(tmp_path: Path) -> None:
    import subprocess

    from raven.cli import onboard_web

    rc = tmp_path / ".bashrc"
    rc.write_text("", encoding="utf-8")
    onboard_web.ensure_rc_source_line(rc)

    # No ~/.raven/env exists here: the guard is what keeps a deleted env file
    # from making every new shell print an error.
    done = subprocess.run(
        ["sh", "-c", f'HOME="{tmp_path}"; . "{rc}"; echo ok'],
        capture_output=True,
        text=True,
    )

    assert done.returncode == 0
    assert done.stdout.strip() == "ok"
    assert done.stderr == ""


def test_step5_skip_or_non_interactive_writes_nothing(tmp_env: Path) -> None:
    from raven.cli import onboard_web

    assert onboard_web._step5_web(skip=True, non_interactive=False) is None
    assert onboard_web._step5_web(skip=False, non_interactive=True) is None

    # Not "tools.web is empty" but "nothing was created at all": a skipped step
    # that still materialised the section would leave `web_search` looking
    # configured-but-blank to anything reading the file.
    assert not tmp_env.exists()
    assert not (Path.home() / ".raven" / "env").exists()


def test_step5_writes_both_keys_and_the_env_file(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.cli import onboard_web

    answers = iter(["sk-serper", "jina-abc"])
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: current)
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: next(answers))
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _rc: False)

    onboard_web._step5_web(skip=False, non_interactive=False)

    web = json.loads(tmp_env.read_text())["tools"]["web"]
    assert web["search"]["provider"] == "serper" and web["fetch"]["provider"] == "jina"
    assert web["providers"]["serper"]["apiKey"] == "sk-serper"
    assert web["providers"]["jina"]["apiKey"] == "jina-abc"
    body = (Path.home() / ".raven" / "env").read_text(encoding="utf-8")
    assert "export SERPER_API_KEY=sk-serper" in body and "export JINA_API_KEY=jina-abc" in body


def test_step5_picking_a_vendor_asks_for_that_vendors_key(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key prompt follows the pick: a Tavily deployment is asked for a
    Tavily key and the answer lands in Tavily's slot, and because Tavily also
    reads pages, choosing it for web_fetch too asks for nothing a second time."""
    picks = iter(["tavily", "tavily"])
    prompts: list[str] = []

    def _prompt(**kw):
        prompts.append(kw["label"])
        return "tv-key"

    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: next(picks))
    monkeypatch.setattr(onboard_web, "_prompt_key", _prompt)
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _rc: False)

    onboard_web._step5_web(skip=False, non_interactive=False)

    web = json.loads(tmp_env.read_text())["tools"]["web"]
    assert web["search"]["provider"] == "tavily" and web["fetch"]["provider"] == "tavily"
    assert web["providers"]["tavily"]["apiKey"] == "tv-key"
    assert prompts == ["Tavily API key"], "one account serves both tools, so the key is asked for once"
    body = (Path.home() / ".raven" / "env").read_text(encoding="utf-8")
    assert "export TAVILY_API_KEY=tv-key" in body
    assert "export SERPER_API_KEY" not in body


def test_step5_a_keyed_reader_is_asked_for_its_key(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    picks = iter(["serper", "firecrawl"])
    answers = iter(["sk-serper", "fc-key"])
    notes: list[str] = []

    def _prompt(**kw):
        notes.append(kw["optional_note"])
        return next(answers)

    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: next(picks))
    monkeypatch.setattr(onboard_web, "_prompt_key", _prompt)
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _rc: False)

    onboard_web._step5_web(skip=False, non_interactive=False)

    web = json.loads(tmp_env.read_text())["tools"]["web"]
    assert web["fetch"]["provider"] == "firecrawl"
    assert web["providers"]["firecrawl"]["apiKey"] == "fc-key"
    assert notes[1] == " required for web_fetch", "a reader with no anonymous tier must not be offered as optional"


def test_step5_empty_answer_keeps_the_key_already_configured(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.cli import onboard_web

    _set_keys(tmp_env, serper="sk-existing", jina="jina-existing")
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: current)
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: "")
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _rc: False)

    onboard_web._step5_web(skip=False, non_interactive=False)

    # The pre-vendor leaves are left where they were, not blanked and not
    # copied: an empty answer means "keep it", and the tools read those leaves.
    web = json.loads(tmp_env.read_text())["tools"]["web"]
    assert web["search"]["apiKey"] == "sk-existing"
    assert web["jinaApiKey"] == "jina-existing"
    assert "export SERPER_API_KEY=sk-existing" in (Path.home() / ".raven" / "env").read_text(encoding="utf-8")


def test_step5_a_typed_search_key_is_spent_on_one_real_search(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key is probed through the vendor it was typed for, before anything
    is written: a rejected key surfacing here is the whole point of the probe."""
    probed: list[tuple[str, str]] = []

    def _probe(vendor: str, key: str) -> tuple[bool, str]:
        probed.append((vendor, key))
        return True, "1 result(s)"

    monkeypatch.setattr(onboard_web, "_probe_search", _probe)
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: "tavily")
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: "tv-key")
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _rc: False)

    onboard_web._step5_web(skip=False, non_interactive=False)

    assert probed == [("tavily", "tv-key")], "one search, through the picked vendor, with the typed key"


def test_step5_a_rejected_search_key_can_be_typed_again(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-enter loops back to the prompt, and only the key that passed lands
    in config -- the rejected one is never written."""
    answers = iter(["sk-typo", "sk-good", "jina-abc"])
    verdicts = {"sk-typo": (False, "Serper answered HTTP 401"), "sk-good": (True, "1 result(s)")}
    choices: list[list[str]] = []

    def _choose(options, *, non_interactive):
        choices.append([value for _label, value in options])
        return "rekey"

    monkeypatch.setattr(onboard_web, "_probe_search", lambda vendor, key: verdicts[key])
    monkeypatch.setattr(_onboard_shared, "_failure_choice", _choose)
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: current)
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: next(answers))
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _rc: False)

    onboard_web._step5_web(skip=False, non_interactive=False)

    web = json.loads(tmp_env.read_text())["tools"]["web"]
    assert web["providers"]["serper"]["apiKey"] == "sk-good"
    assert choices == [["rekey", "retry", "continue"]], "asked once, for the key that failed"


def test_step5_continue_anyway_keeps_a_key_the_probe_refused(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A vendor outage must not hold the wizard hostage: the user can keep the
    key they typed and move on."""
    answers = iter(["sk-serper", ""])
    monkeypatch.setattr(onboard_web, "_probe_search", lambda vendor, key: (False, "Serper could not be reached"))
    monkeypatch.setattr(_onboard_shared, "_failure_choice", lambda options, *, non_interactive: "continue")
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: current)
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: next(answers))
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _rc: False)

    onboard_web._step5_web(skip=False, non_interactive=False)

    assert json.loads(tmp_env.read_text())["tools"]["web"]["providers"]["serper"]["apiKey"] == "sk-serper"


def test_step5_a_kept_search_key_is_probed_and_no_key_is_not(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Enter on a stored key re-checks it (it may have been revoked since);
    Enter on an empty slot probes nothing, because leaving web_search off is a
    choice and there is no key to spend."""
    probed: list[str] = []

    def _probe(vendor: str, key: str) -> tuple[bool, str]:
        probed.append(key)
        return True, "1 result(s)"

    monkeypatch.setattr(onboard_web, "_probe_search", _probe)
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: current)
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: "")
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _rc: False)

    onboard_web._step5_web(skip=False, non_interactive=False)
    assert probed == []

    _set_keys(tmp_env, serper="sk-existing")
    onboard_web._step5_web(skip=False, non_interactive=False)
    assert probed == ["sk-existing"]


def test_step5_a_search_key_flag_is_probed_and_a_failure_only_warns(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A scripted run has nobody to re-enter the key, so the flag's value is
    written as asked and the refusal is reported, not acted on."""
    monkeypatch.setattr(onboard_web, "_probe_search", lambda vendor, key: (False, "Exa answered HTTP 401"))
    monkeypatch.setattr(
        _onboard_shared,
        "_failure_choice",
        lambda options, *, non_interactive: (
            pytest.fail("no menu in a scripted run") if not non_interactive else options[-1][1]
        ),
    )

    onboard_web._step5_web(skip=False, non_interactive=True, search_provider="exa", search_api_key="exa-flag")

    assert json.loads(tmp_env.read_text())["tools"]["web"]["providers"]["exa"]["apiKey"] == "exa-flag"
    out = " ".join(capsys.readouterr().out.split())
    assert "Couldn't verify Exa API key: Exa answered HTTP 401" in out


def test_step5_leaves_the_rc_alone_unless_the_user_confirms(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.cli import onboard_web

    rc = Path.home() / ".bashrc"
    rc.write_text("export PATH=/x\n", encoding="utf-8")
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: current)
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: "sk-serper")
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _targets: False)

    onboard_web._step5_web(skip=False, non_interactive=False)

    assert rc.read_text(encoding="utf-8") == "export PATH=/x\n"
    assert not (Path.home() / ".profile").exists()


def test_yes_answers_the_rc_confirmation_instead_of_stopping_on_it(
    tmp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--yes`` is documented as "Skip all confirm prompts".

    A confirm the flag does not reach turns a scripted `raven onboard --yes`
    into one that blocks on a prompt nobody is there to answer, which is the
    opposite of the flag's contract. Skipping is answering it, not declining:
    the name says yes.
    """
    from raven.cli import onboard_web

    rc = Path.home() / ".bashrc"
    rc.write_text("export PATH=/x\n", encoding="utf-8")
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: current)
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: "sk-serper")
    monkeypatch.setattr(
        onboard_web,
        "_confirm_rc",
        lambda _targets: pytest.fail("--yes must not reach the confirmation"),
    )

    onboard_web._step5_web(skip=False, non_interactive=False, yes=True)

    assert onboard_web.RC_MARKER in rc.read_text(encoding="utf-8")


def test_the_wizard_hands_yes_to_the_web_step(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The plumbing half: the flag has to arrive, not just be honoured once here.
    seen: dict = {}
    _trace_screens(monkeypatch, [])
    monkeypatch.setattr(onboard_web, "_step5_web", lambda **kw: seen.update(kw))

    onboard_commands.run_wizard(non_interactive=True, yes=True, show_next_steps=False)

    assert seen["yes"] is True


def test_step5_appends_to_every_target_on_confirmation(tmp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.cli import onboard_web

    rc = Path.home() / ".bashrc"
    rc.write_text("export PATH=/x\n", encoding="utf-8")
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setattr(onboard_web, "_pick_provider", lambda kind, current: current)
    monkeypatch.setattr(onboard_web, "_prompt_key", lambda **_: "sk-serper")
    monkeypatch.setattr(onboard_web, "_confirm_rc", lambda _targets: True)

    onboard_web._step5_web(skip=False, non_interactive=False)

    # Both, for the two different things bash does with them: the profile is
    # what `bash -lic` reads (so, sub-agents), the rc what an interactive
    # non-login terminal reads.
    assert onboard_web.RC_MARKER in rc.read_text(encoding="utf-8")
    assert onboard_web.RC_MARKER in (Path.home() / ".profile").read_text(encoding="utf-8")


def test_step5_key_flags_are_written_even_though_the_step_is_skipped(tmp_env: Path) -> None:
    """Non-interactive auto-skips the screen, so a flag is the only way in.

    Without this, ``raven onboard --non-interactive --serper-api-key ...`` would
    accept the flag and silently drop it.
    """
    from raven.cli import onboard_web

    onboard_web._step5_web(
        skip=False,
        non_interactive=True,
        serper_api_key="sk-flag",
        jina_api_key="jina-flag",
    )

    web = json.loads(tmp_env.read_text())["tools"]["web"]
    assert web["providers"]["serper"]["apiKey"] == "sk-flag"
    assert web["providers"]["jina"]["apiKey"] == "jina-flag"
    assert "export SERPER_API_KEY=sk-flag" in (Path.home() / ".raven" / "env").read_text(encoding="utf-8")


def test_step5_refuses_an_unknown_vendor_flag_before_writing(tmp_env: Path) -> None:
    """A vendor the tools cannot serve is a usage error, not a traceback, and
    nothing lands in config on the way to it."""
    import click

    from raven.cli import onboard_web

    with pytest.raises(click.BadParameter, match="bing"):
        onboard_web._step5_web(skip=False, non_interactive=True, search_provider="bing", search_api_key="k")
    with pytest.raises(click.BadParameter, match="google") as caught:
        onboard_web._step5_web(skip=False, non_interactive=True, fetch_provider="google")
    assert caught.value.param_hint == "--fetch-provider", "the usage line names the flag to fix"
    assert not tmp_env.exists()


def test_step5_role_flags_select_the_vendor_and_file_its_key(tmp_env: Path) -> None:
    """``--search-provider exa --search-api-key K`` is the scripted form of the
    pick-then-key screen: the key lands under the vendor the flag names, and a
    role key given without a provider goes to the vendor already configured."""
    from raven.cli import onboard_web

    onboard_web._step5_web(
        skip=False,
        non_interactive=True,
        search_provider="exa",
        search_api_key="exa-flag",
        fetch_api_key="jina-flag",
    )

    web = json.loads(tmp_env.read_text())["tools"]["web"]
    assert web["search"]["provider"] == "exa"
    assert web["providers"]["exa"]["apiKey"] == "exa-flag"
    assert web["providers"]["jina"]["apiKey"] == "jina-flag", "no --fetch-provider, so the configured reader (jina)"
    body = (Path.home() / ".raven" / "env").read_text(encoding="utf-8")
    assert "export EXA_API_KEY=exa-flag" in body and "export JINA_API_KEY=jina-flag" in body


def test_the_lent_writer_records_the_endpoint_in_ravens_own_config(tmp_env: Path) -> None:
    """The wizard's embedding role writes raven's block, not the backend's.

    It used to write everos.toml, which left the host's block empty: an
    operator configured the endpoint in the wizard and every other reader --
    the knowledge base above all -- still fell back to the old file and said so
    on each use.
    """
    import json

    ui = onboard_commands._onboard_ui()

    from raven.config.update_providers import set_provider_fields

    set_provider_fields("siliconflow", {"api_key": "sk-sf"})

    ui.set_embedding_endpoint({"model": "m-1", "provider": "siliconflow"})

    block = json.loads(tmp_env.read_text(encoding="utf-8"))["embedding"]
    # The pair only: the address and key belong to the provider, so the block
    # never holds a secret and rotating one is an edit somewhere else.
    assert block == {"model": "m-1", "provider": "siliconflow"}


def test_the_lent_writer_merges_rather_than_replaces(tmp_env: Path) -> None:
    """A run that configures only the model keeps the provider already recorded."""
    import json

    from raven.config.update_providers import set_provider_fields

    set_provider_fields("siliconflow", {"api_key": "sk-sf"})
    ui = onboard_commands._onboard_ui()
    ui.set_embedding_endpoint({"model": "m-1", "provider": "siliconflow"})

    ui.set_embedding_endpoint({"model": "m-2"})

    block = json.loads(tmp_env.read_text(encoding="utf-8"))["embedding"]
    assert block["model"] == "m-2" and block["provider"] == "siliconflow"


class TestTheRerankProtocolDecidesTheRequestShape:
    """Each protocol posts to a different path, and reads a different reply.

    This is the fact the whole rerank half of the role change exists for:
    EverOS's `rerank.provider` selects a client implementation, and borrowing
    the chat address or the wrong shape is why reranking configured from the
    settings page never worked against DeepInfra. Observed on the wire during
    acceptance -- `vllm` reached `POST /v1/rerank`, `deepinfra` reached
    `POST /v1/<model>` -- and pinned here so the dispatch cannot drift back.
    """

    @staticmethod
    def _capture(monkeypatch: pytest.MonkeyPatch, payload: dict, status: int = 200):
        import httpx

        seen: dict = {}

        class _Resp:
            status_code = status
            text = ""

            @staticmethod
            def json() -> dict:
                return payload

        class _Client:
            def __init__(self, *a, **kw) -> None: ...
            def __enter__(self):
                return self

            def __exit__(self, *a) -> None: ...
            def post(self, url, json, headers):  # noqa: A002 - httpx's own name
                seen["url"] = url
                seen["body"] = json
                seen["headers"] = headers
                return _Resp()

        monkeypatch.setattr(httpx, "Client", _Client)
        return seen

    def test_deepinfra_posts_to_base_slash_model_and_reads_scores(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen = self._capture(monkeypatch, {"scores": [0.9]})

        ok, detail = onboard_everos._probe_rerank(
            "Qwen/Qwen3-Reranker-4B",
            api_key="k",
            base_url="https://api.deepinfra.com/v1/inference/",
            rerank_protocol="deepinfra",
        )

        assert ok, detail
        assert seen["url"] == "https://api.deepinfra.com/v1/inference/Qwen/Qwen3-Reranker-4B"
        assert set(seen["body"]) == {"queries", "documents"}

    def test_deepinfra_without_scores_is_not_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._capture(monkeypatch, {"scores": []})

        ok, detail = onboard_everos._probe_rerank(
            "m", api_key="k", base_url="https://d/v1/inference", rerank_protocol="deepinfra"
        )

        assert not ok
        assert "no scores" in detail

    def test_dashscope_posts_to_its_own_service_path_and_reads_results(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen = self._capture(monkeypatch, {"output": {"results": [{"index": 0}]}})

        ok, detail = onboard_everos._probe_rerank(
            "gte-rerank",
            api_key="k",
            base_url="https://dashscope.aliyuncs.com",
            rerank_protocol="dashscope",
        )

        assert ok, detail
        assert seen["url"].endswith("/api/v1/services/rerank/text-rerank/text-rerank")
        assert seen["body"]["model"] == "gte-rerank"

    def test_dashscope_without_results_is_not_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._capture(monkeypatch, {"output": {}})

        ok, detail = onboard_everos._probe_rerank(
            "m", api_key="k", base_url="https://dashscope.aliyuncs.com", rerank_protocol="dashscope"
        )

        assert not ok
        assert "no results" in detail

    def test_anything_else_is_the_openai_compatible_rerank_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The control: `vllm` and an unnamed protocol share one shape."""
        seen = self._capture(monkeypatch, {"results": [{"index": 0}]})

        ok, detail = onboard_everos._probe_rerank(
            "bge-reranker-v2-m3",
            api_key="k",
            base_url="https://api.siliconflow.cn/v1/",
            rerank_protocol="vllm",
        )

        assert ok, detail
        assert seen["url"] == "https://api.siliconflow.cn/v1/rerank"
        assert seen["body"]["query"] == "ping"


def test_a_self_hosted_rerank_source_asks_the_operator_for_the_shape(
    tmp_env: Path, everos_isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vendor the table cannot answer for gets its request shape from the
    person who deployed it.

    The table answers for the vendors it knows -- that branch is covered by
    `test_memory_rerank_reuse_llm_provider`. A self-hosted box is the case no
    table can answer: reranking against it needs `deepinfra` / `vllm` /
    `dashscope`, and guessing is what posted to the wrong path. This is also
    the branch the settings page has no room for (D9), so the wizard is the
    only door that asks.
    """
    _seed_everos_role("llm", model="m", provider="openrouter", api_key="k-llm", base_url="https://openrouter.ai/api/v1")

    import questionary

    class _FQ:
        def __init__(self, a):
            self._a = a

        def ask(self):
            return self._a

    from raven_everos.config import vendors

    custom = next(v for v in vendors() if v["name"] == "custom")
    assert not custom.get("rerank_protocol"), "this case needs a vendor the table cannot answer for"

    asked: list[str] = []

    def _select(message, *a, **kw):
        m = str(message)
        asked.append(m)
        if "Rerank service type" in m:
            return _FQ("vllm")
        if "Already configured" in m or "what now" in m:
            return _FQ("redo")
        return _FQ(("provider", custom))

    monkeypatch.setattr(questionary, "select", _select)
    monkeypatch.setattr(questionary, "text", lambda *a, **kw: _FQ("http://127.0.0.1:9000/v1"))
    from dataclasses import replace as _replace

    monkeypatch.setattr(onboard_everos, "_UI", _replace(onboard_everos._UI, prompt_api_key=lambda *a, **kw: "k-local"))
    monkeypatch.setattr(onboard_everos, "_fetch_everos_models", lambda *a, **kw: None)
    monkeypatch.setattr(onboard_everos, "_probe_rerank", lambda *a, **kw: (True, "ok"))

    onboard_everos._config_everos_role(
        section="rerank",
        main_model="openrouter/anthropic/claude-sonnet-4-5",
        non_interactive=False,
        warnings=[],
    )

    assert any("Rerank service type" in m for m in asked), f"the operator was never asked: {asked}"

    from raven_everos.config import rerank_protocol_for_role, role_pin

    assert role_pin("rerank") is not None
    # Recorded on the role, because the table is silent exactly here.
    assert rerank_protocol_for_role() == "vllm"


def test_a_wider_embedding_model_passes_the_wizard_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """The verdict the settings page reaches: EverOS keeps the first 1024 of a
    wider vector, so the model serves; the wizard used to refuse it."""
    monkeypatch.setattr(onboard_everos, "_probe_embedding_dim", lambda url, headers, model: 1536)

    assert onboard_everos._verify_embedding_dim(model="m", api_key="k", base_url="http://p", non_interactive=True)


def test_a_narrower_embedding_model_still_fails_the_wizard_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onboard_everos, "_probe_embedding_dim", lambda url, headers, model: 768)

    assert not onboard_everos._verify_embedding_dim(model="m", api_key="k", base_url="http://p", non_interactive=True)


def test_the_wizard_reads_a_borrowed_web_key(tmp_path: Path) -> None:
    """A DeepSeek key under providers.* pays for the web tools too, so the
    wizard must not ask for a second one -- or probe with an empty string."""
    import json

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"providers": {"deepseek": {"apiKey": "sk-llm"}}}), encoding="utf-8")
    set_config_path(cfg)
    try:
        assert onboard_web._stored_key("deepseek") == "sk-llm"
        assert onboard_web._stored_key("tavily") == ""
    finally:
        set_config_path(None)


def test_the_onboarding_web_explanation_reaches_the_zh_catalog() -> None:
    """The step-5 text is its own gettext key; a rewrite that leaves the zh entry
    behind silently falls the whole screen back to English."""
    assert onboard_web.WEB_STEPS_INTRO in zh_catalog.MESSAGES


# ---------------------------------------------------------------------------
# Step 1: the key itself is confirmed, not only the model list
# ---------------------------------------------------------------------------


def test_verify_provider_confirms_the_key_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenRouter's list answers anyone; the probe is asked to check the key too."""
    seen: dict[str, Any] = {}

    def probe(name: str, **kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"ok": True, "status": "valid", "models_count": 2, "model_ids": ["a", "b"], "elapsed_ms": 1}

    monkeypatch.setattr("raven.config.update_providers.test_provider", probe)

    assert onboard_commands._verify_provider("openrouter") == (True, "valid", ["a", "b"])
    assert seen["check_credential"] is True


def test_verify_provider_says_an_unconfirmed_key_is_unconfirmed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A catalogue that checks no keys, on a vendor with no path that would.

    Not a failure -- the list is real and the wizard goes on with it -- and not
    "Connected!" either: the test message is the check that remains, and the
    line says so. With ``--skip-test`` there is no such message, and the line
    says that instead.
    """

    def probe(name: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "key_unchecked",
            "models_count": 2,
            "model_ids": ["a", "b"],
            "error": "this vendor's models endpoint answers without checking the key",
            "elapsed_ms": 1,
        }

    monkeypatch.setattr("raven.config.update_providers.test_provider", probe)

    assert onboard_commands._verify_provider("custom") == (True, "unchecked", ["a", "b"])
    out = " ".join(capsys.readouterr().out.split())
    assert "Connected" not in out
    assert "without checking the key" in out
    assert "test message" in out

    assert onboard_commands._verify_provider("custom", skip_test=True) == (True, "unchecked", ["a", "b"])
    out = " ".join(capsys.readouterr().out.split())
    assert "Connected" not in out
    assert "--skip-test" in out
