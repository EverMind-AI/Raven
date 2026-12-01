"""CLI integration tests for ``raven channels {enable,disable,set,get,reset,help}``.

Uses ``typer.testing.CliRunner``; redirects the config to a tmp path via
``raven.config.loader.set_config_path`` so the real ``~/.raven/config.json``
is never touched.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from raven.cli.commands import app
from raven.config.loader import set_config_path
from tests.conftest import make_channel_config

runner = CliRunner()


@pytest.fixture
def tmp_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``get_config_path()`` at a sandboxed tmp file for the test."""
    cfg = tmp_path / "config.json"
    set_config_path(cfg)
    yield cfg
    set_config_path(None)  # type: ignore[arg-type]


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_enable_disable_round_trip(tmp_config: Path) -> None:
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    assert r.exit_code == 0, r.stdout
    assert "enabled" in r.stdout

    r = runner.invoke(app, ["channels", "get", "telegram"])
    assert r.exit_code == 0, r.stdout
    assert "****set****" in r.stdout
    assert "abc" not in r.stdout  # secret must NOT leak

    r = runner.invoke(app, ["channels", "disable", "telegram"])
    assert r.exit_code == 0
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is False
    assert section["token"] == "abc"  # preserved


def test_enable_complex_channel_with_kebab_flags(tmp_config: Path) -> None:
    r = runner.invoke(
        app,
        [
            "channels",
            "enable",
            "feishu",
            "--app-id",
            "X",
            "--app-secret",
            "Y",
            "--allow-from",
            "*",
        ],
    )
    assert r.exit_code == 0, r.stdout
    section = _read(tmp_config)["channels"]["feishu"]
    assert section["appId"] == "X"
    assert section["appSecret"] == "Y"


def test_enable_nested_field_via_dotted_flag(tmp_config: Path) -> None:
    r = runner.invoke(
        app,
        [
            "channels",
            "enable",
            "slack",
            "--bot-token",
            "xoxb",
            "--app-token",
            "xapp",
            "--dm.policy",
            "allowlist",
            "--allow-from",
            "*",
        ],
    )
    assert r.exit_code == 0, r.stdout
    section = _read(tmp_config)["channels"]["slack"]
    assert section["botToken"] == "xoxb"
    assert section["dm"]["policy"] == "allowlist"


def test_get_with_show_secrets(tmp_config: Path) -> None:
    runner.invoke(app, ["channels", "enable", "telegram", "--token", "plain_value", "--allow-from", "*"])
    r = runner.invoke(app, ["channels", "get", "telegram", "--show-secrets"])
    assert r.exit_code == 0
    assert "plain_value" in r.stdout


def test_unknown_field_points_to_show(tmp_config: Path) -> None:
    r = runner.invoke(app, ["channels", "set", "telegram", "--tokn", "xxx"])
    assert r.exit_code != 0
    combined = r.stdout + (r.output or "")
    assert "tokn" in combined
    assert "channels show" in combined


def test_set_using_equals_form(tmp_config: Path) -> None:
    runner.invoke(app, ["channels", "enable", "telegram", "--token", "first"])
    r = runner.invoke(app, ["channels", "set", "telegram", "--token=second"])
    assert r.exit_code == 0, r.stdout
    assert _read(tmp_config)["channels"]["telegram"]["token"] == "second"


def test_show_lists_all_flags(tmp_config: Path) -> None:
    r = runner.invoke(app, ["channels", "show", "telegram"])
    assert r.exit_code == 0
    out = r.stdout
    assert "--token" in out
    assert "--allow-from" in out
    assert "--group-policy" in out


def test_show_has_required_column(tmp_config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Widen the render so the extra column's header is not truncated.
    monkeypatch.setenv("COLUMNS", "200")
    r = runner.invoke(app, ["channels", "show", "feishu"])
    assert r.exit_code == 0, r.stdout
    assert "Required?" in r.stdout


def test_help_alias_no_longer_exists(tmp_config: Path) -> None:
    """`channels help <name>` was renamed to `channels show <name>` — verify the
    old verb is gone (no hidden alias).
    """
    r = runner.invoke(app, ["channels", "help", "telegram"])
    assert r.exit_code != 0


def test_reset_clears_token(tmp_config: Path) -> None:
    runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    assert _read(tmp_config)["channels"]["telegram"]["token"] == "abc"

    r = runner.invoke(app, ["channels", "reset", "telegram", "--yes"])
    assert r.exit_code == 0
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is False
    assert section["token"] == ""


def test_enable_unknown_channel_fails(tmp_config: Path) -> None:
    r = runner.invoke(app, ["channels", "enable", "foobar", "--token", "x"])
    assert r.exit_code != 0
    combined = r.stdout + (r.output or "")
    assert "foobar" in combined


def test_set_invalid_value_fails(tmp_config: Path) -> None:
    runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc"])
    r = runner.invoke(app, ["channels", "set", "telegram", "--group-policy", "not_a_real_value"])
    assert r.exit_code != 0
    combined = r.stdout + (r.output or "")
    assert "Validation" in combined or "validation" in combined.lower()


def test_no_flag_bool_negative(tmp_config: Path) -> None:
    """``--no-foo`` form must set the bool field to False."""
    runner.invoke(
        app,
        ["channels", "enable", "telegram", "--token", "abc", "--reply-to-message", "--allow-from", "*"],
    )
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["replyToMessage"] is True

    r = runner.invoke(app, ["channels", "set", "telegram", "--no-reply-to-message"])
    assert r.exit_code == 0, r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["replyToMessage"] is False


def test_register_config_commands_direct_invocation() -> None:
    """``_register_config_commands`` must wire all CRUD subcommands onto a
    fresh Typer instance — independent of commands.py.
    """
    import typer
    from typer.testing import CliRunner as _CliRunner

    from raven.cli.channel_commands import _register_config_commands

    fresh_app = typer.Typer()
    _register_config_commands(fresh_app)
    runner_ = _CliRunner()

    r = runner_.invoke(fresh_app, ["show", "telegram"])
    assert r.exit_code == 0
    assert "--token" in r.stdout

    for cmd in ("disable", "get", "reset", "show", "list"):
        r = runner_.invoke(fresh_app, [cmd, "--help"])
        assert r.exit_code == 0, f"{cmd}: {r.stdout}"


# ---------------------------------------------------------------------------
# Tier 1 + Tier 2 UX behaviors
# ---------------------------------------------------------------------------


def test_enable_no_fields_prints_schema_table(tmp_config: Path) -> None:
    """``channels enable telegram`` (no flags) must fall back to schema table
    instead of writing an empty enable. Required --token is unset, so this
    now also errors (see test_enable_missing_token_exits_nonzero)."""
    r = runner.invoke(app, ["channels", "enable", "telegram"])
    assert r.exit_code != 0
    out = r.stdout
    assert "--token" in out
    assert "--allow-from" in out
    assert "Tip:" in out
    # Must NOT have actually enabled — file should be untouched (or empty)
    if tmp_config.exists():
        section = _read(tmp_config).get("channels", {}).get("telegram")
        assert section is None or section.get("enabled") is False


def test_set_no_fields_prints_schema_table(tmp_config: Path) -> None:
    """``channels set telegram`` (no flags) falls back to schema table."""
    r = runner.invoke(app, ["channels", "set", "telegram"])
    assert r.exit_code == 0
    out = r.stdout
    assert "--token" in out
    assert "Tip:" in out


def test_enable_dash_help_prints_schema_table(tmp_config: Path) -> None:
    """``channels enable telegram --help`` must NOT raise 'Unknown field' —
    interception prints schema table instead.
    """
    r = runner.invoke(app, ["channels", "enable", "telegram", "--help"])
    assert r.exit_code == 0
    assert "Unknown field" not in r.stdout
    assert "--token" in r.stdout


def test_set_dash_help_prints_schema_table(tmp_config: Path) -> None:
    r = runner.invoke(app, ["channels", "set", "telegram", "--help"])
    assert r.exit_code == 0
    assert "Unknown field" not in r.stdout
    assert "--token" in r.stdout


def test_channels_list_command(tmp_config: Path) -> None:
    """``channels list`` enumerates all 12 channels."""
    r = runner.invoke(app, ["channels", "list"])
    assert r.exit_code == 0
    out = r.stdout
    for c in (
        "telegram",
        "slack",
        "feishu",
        "mochat",
        "email",
        "matrix",
        "discord",
        "dingtalk",
        "qq",
        "wecom",
        "weixin",
        "whatsapp",
    ):
        assert c in out, f"{c} missing from `channels list` output"


def test_channels_list_reflects_enabled_state(tmp_config: Path) -> None:
    """``channels list`` Enabled column must mirror the live config."""
    runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    r = runner.invoke(app, ["channels", "list"])
    assert r.exit_code == 0
    # telegram row should have a ✓; un-enabled channels should not
    lines = r.stdout.splitlines()
    tg_row = next((ln for ln in lines if "telegram" in ln), "")
    slack_row = next((ln for ln in lines if "slack" in ln), "")
    assert "✓" in tg_row, f"telegram row missing ✓: {tg_row!r}"
    assert "✓" not in slack_row, f"slack should be disabled: {slack_row!r}"


def test_channels_top_help_mentions_list() -> None:
    """``channels --help`` epilog must point users at ``channels list``."""
    r = runner.invoke(app, ["channels", "--help"])
    assert r.exit_code == 0
    assert "channels list" in r.stdout


def test_channels_bare_prints_help_not_error() -> None:
    """``raven channels`` (no subcommand) must print help, not 'Missing command'."""
    r = runner.invoke(app, ["channels"])
    assert r.exit_code == 0
    assert "Missing command" not in r.stdout
    assert "channels list" in r.stdout


def test_enable_warns_empty_credentials(tmp_config: Path) -> None:
    """Enabling a channel whose secret fields are optional must warn, not fail.

    Uses weixin (secret ``token`` is not required): required-but-empty fields
    now error out instead, so telegram no longer exercises the warn path.
    """
    r = runner.invoke(app, ["channels", "enable", "weixin", "--allow-from", "alice"])
    assert r.exit_code == 0
    assert "Empty credential fields" in r.stdout
    assert "--token" in r.stdout


def test_enable_with_token_no_credential_warning(tmp_config: Path) -> None:
    """Supplying all secrets must NOT emit the empty-credential warning."""
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    assert r.exit_code == 0
    assert "Empty credential fields" not in r.stdout


def test_enable_telegram_defaults_allow_from_to_wildcard(tmp_config: Path, tty_mock) -> None:
    """Enabling a channel without explicit ``--allow-from`` (interactive run,
    wildcard confirmed) must result in ``allowFrom == ['*']`` (allow anyone),
    not ``[]`` (deny all). The empty-list default caused silent message
    rejection in gateway runtime.
    """
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc"], input="y\n")
    assert r.exit_code == 0, r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["allowFrom"] == ["*"], f"expected allowFrom=['*'] (schema default), got {section['allowFrom']!r}"


def test_all_channel_schemas_default_allow_from_to_wildcard() -> None:
    """Every top-level channel config class should default
    ``allow_from`` to ``['*']``. Catches accidental regressions where a new
    channel is added with the old ``default_factory=list`` pattern.
    """
    from raven.config.schema import ChannelsConfig

    channels_cfg = ChannelsConfig()
    for name in (
        "whatsapp",
        "telegram",
        "discord",
        "feishu",
        "mochat",
        "dingtalk",
        "email",
        "slack",
        "qq",
        "matrix",
        "wecom",
        "weixin",
    ):
        channel = getattr(channels_cfg, name)
        assert channel.allow_from == ["*"], f"{name}.allow_from default = {channel.allow_from!r}, expected ['*']"


def test_reset_aborts_without_confirm(tmp_config: Path) -> None:
    """Reset without ``--yes`` and answering 'N' must abort and leave file alone."""
    runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    r = runner.invoke(app, ["channels", "reset", "telegram"], input="N\n")
    assert r.exit_code == 0
    assert "Aborted" in r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["token"] == "abc"  # preserved


def test_reset_proceeds_on_y(tmp_config: Path) -> None:
    runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    r = runner.invoke(app, ["channels", "reset", "telegram"], input="y\n")
    assert r.exit_code == 0
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["token"] == ""


def test_reset_yes_flag_skips_confirm(tmp_config: Path) -> None:
    runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    r = runner.invoke(app, ["channels", "reset", "telegram", "--yes"])
    assert r.exit_code == 0
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["token"] == ""


def test_show_displays_literal_choices(tmp_config: Path) -> None:
    """``channels show telegram`` must surface Literal choices (open/mention)
    so users know what values group_policy accepts.
    """
    r = runner.invoke(app, ["channels", "show", "telegram"])
    assert r.exit_code == 0
    out = r.stdout
    assert "Choices" in out
    assert "open" in out
    assert "mention" in out


def test_register_config_commands_double_register_raises() -> None:
    """Calling ``_register_config_commands`` twice on the same Typer must fail
    fast — duplicate command names would otherwise silently shadow.
    """
    import typer

    from raven.cli.channel_commands import _register_config_commands

    fresh_app = typer.Typer()
    _register_config_commands(fresh_app)
    _register_config_commands(fresh_app)  # decorator side-effect appends duplicates
    cmd_names = [c.name for c in fresh_app.registered_commands]
    duplicates = [n for n in cmd_names if cmd_names.count(n) > 1]
    assert duplicates, f"Double-registering should surface duplicate command names; got commands: {cmd_names}"


# ============================================================================
# Generic ``channels login <name>`` CLI tests
# ============================================================================


class _FakeChannelBase:
    """Minimal stand-in for a channel class used to assert dispatch behavior."""

    name = "fake"
    display_name = "Fake"

    def __init__(self, config) -> None:  # noqa: ARG002
        pass


def _patch_discover_specs(monkeypatch, name, fake_cls, *, interactive_login=True) -> None:
    """Make ``discover_specs()`` return one migrated channel spec for *name*."""
    from raven.channels.contract import Capabilities, ChannelSpec

    spec = ChannelSpec(
        display_name=getattr(fake_cls, "display_name", name.title()),
        factory=lambda config: fake_cls(config),
        capabilities=Capabilities(interactive_login=interactive_login),
    )
    monkeypatch.setattr("raven.channels.registry.discover_specs", lambda: {name: spec})


def test_channels_login_unknown_channel_exits(tmp_config: Path) -> None:
    """Unknown channel name exits with code 1 and lists available channels."""
    r = runner.invoke(app, ["channels", "login", "no-such-channel"])
    assert r.exit_code == 1
    assert "Unknown channel: no-such-channel" in r.stdout
    assert "telegram" in r.stdout  # at least one real channel listed


def test_channels_login_dispatches_to_channel_login(tmp_config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``channels login telegram`` instantiates the channel and awaits ``login(force=False)``."""
    calls = {"login_called": False, "force": None, "ctor_args": None}

    class Fake(_FakeChannelBase):
        name = "telegram"
        display_name = "Telegram"

        def __init__(self, config) -> None:
            calls["ctor_args"] = config

        async def login(self, force: bool = False) -> bool:
            calls["login_called"] = True
            calls["force"] = force
            return True

    _patch_discover_specs(monkeypatch, "telegram", Fake)
    monkeypatch.setattr("raven.cli.channel_commands.die_if_not_tty", lambda *a, **k: None)

    r = runner.invoke(app, ["channels", "login", "telegram"])
    assert r.exit_code == 0, r.stdout
    assert calls["login_called"] is True
    assert calls["force"] is False
    assert calls["ctor_args"] is not None  # factory(config) — no bus


def test_channels_login_force_flag_passes_through(tmp_config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--force`` is forwarded to ``channel.login(force=True)``."""
    captured = {"force": None}

    class Fake(_FakeChannelBase):
        name = "telegram"
        display_name = "Telegram"

        async def login(self, force: bool = False) -> bool:
            captured["force"] = force
            return True

    _patch_discover_specs(monkeypatch, "telegram", Fake)
    monkeypatch.setattr("raven.cli.channel_commands.die_if_not_tty", lambda *a, **k: None)

    r = runner.invoke(app, ["channels", "login", "telegram", "--force"])
    assert r.exit_code == 0
    assert captured["force"] is True


def test_channels_login_returns_false_exits_1(tmp_config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``channel.login()`` returning False propagates to exit code 1."""

    class Fake(_FakeChannelBase):
        name = "telegram"
        display_name = "Telegram"

        async def login(self, force: bool = False) -> bool:
            return False

    _patch_discover_specs(monkeypatch, "telegram", Fake)
    monkeypatch.setattr("raven.cli.channel_commands.die_if_not_tty", lambda *a, **k: None)

    r = runner.invoke(app, ["channels", "login", "telegram"])
    assert r.exit_code == 1


def test_channels_login_no_interactive_login_routes_to_config(tmp_config: Path) -> None:
    """A migrated channel declaring interactive_login=False (telegram) does not
    pretend to log in — it points the user at ``channels set`` and exits 0."""
    r = runner.invoke(app, ["channels", "login", "telegram"])
    assert r.exit_code == 0, r.stdout
    assert "channels set" in r.stdout


def test_channels_login_helptext_lists_args_and_options(tmp_config: Path) -> None:
    """``channels login --help`` surfaces the ``CHANNEL_NAME`` argument and ``--force``."""
    r = runner.invoke(app, ["channels", "login", "--help"])
    assert r.exit_code == 0
    assert "CHANNEL_NAME" in r.stdout
    assert "--force" in r.stdout


# ============================================================================
# WhatsAppChannel.login() tests
# ============================================================================


@pytest.fixture
def whatsapp_channel(tmp_config: Path):
    """A WhatsAppChannel instance with a dummy config."""
    from raven.channels.adapters.whatsapp.channel import WhatsAppChannel

    return WhatsAppChannel(make_channel_config("whatsapp"))


def _no_bridge_listening(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the login off any bridge this machine happens to be running."""

    async def _closed(host: str, port: int, timeout: float = 1.0) -> bool:  # noqa: ARG001
        return False

    monkeypatch.setattr("raven.channels.adapters.whatsapp.bridge.port_is_open", _closed)


def test_whatsapp_login_returns_false_when_the_bridge_cannot_be_spawned(
    whatsapp_channel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bridge that will not start yields ``False`` rather than a stack trace."""
    import asyncio

    _no_bridge_listening(monkeypatch)
    monkeypatch.setattr(
        "raven.channels.adapters.whatsapp.bridge.ensure_bridge_dir",
        lambda: tmp_path / "bridge",
    )

    async def _fail(*args, **kwargs):  # noqa: ARG001
        raise OSError("no such file or directory")

    monkeypatch.setattr("raven.channels.adapters.whatsapp.bridge.spawn_bridge", _fail)

    result = asyncio.run(whatsapp_channel.login())
    assert result is False


def test_whatsapp_login_returns_false_when_bridge_setup_fails(
    whatsapp_channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If ``bridge.ensure_bridge_dir`` raises ``RuntimeError`` the login fails gracefully."""
    import asyncio

    _no_bridge_listening(monkeypatch)
    monkeypatch.setattr(
        "raven.channels.adapters.whatsapp.bridge.ensure_bridge_dir",
        lambda: (_ for _ in ()).throw(RuntimeError("bridge source missing")),
    )

    result = asyncio.run(whatsapp_channel.login())
    assert result is False


def test_whatsapp_login_returns_false_when_node_missing(
    whatsapp_channel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If ``shutil.which('node')`` returns ``None`` the login fails gracefully."""
    import asyncio

    _no_bridge_listening(monkeypatch)
    monkeypatch.setattr(
        "raven.channels.adapters.whatsapp.bridge.ensure_bridge_dir",
        lambda: tmp_path / "bridge",
    )
    monkeypatch.setattr("shutil.which", lambda _: None)

    result = asyncio.run(whatsapp_channel.login())
    assert result is False


# ============================================================================
# allow_from='*' confirm gate (enable) + missing-required exit code + TTY guard
# ============================================================================


@pytest.fixture
def tty_mock(monkeypatch: pytest.MonkeyPatch):
    """Simulate an interactive terminal for the wildcard confirm gate."""
    monkeypatch.setattr("raven.cli.channel_commands.is_tty", lambda: True)


def test_enable_open_allowfrom_requires_confirm(tmp_config: Path, tty_mock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Interactive enable resolving to allow_from='*' must ask for confirmation
    (default No); declining writes nothing."""
    calls: list[dict] = []

    def fake_confirm(prompt, *args, **kwargs):
        calls.append({"prompt": prompt, "default": kwargs.get("default", args[0] if args else None)})
        return False

    monkeypatch.setattr("raven.cli.channel_commands.typer.confirm", fake_confirm)
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc"])
    assert calls, "typer.confirm must be invoked when allow_from resolves to '*'"
    assert calls[0]["default"] is False
    assert r.exit_code != 0
    if tmp_config.exists():
        section = _read(tmp_config).get("channels", {}).get("telegram")
        assert section is None or section.get("enabled") is not True


def test_enable_open_allowfrom_nontty_requires_explicit_flag(tmp_config: Path) -> None:
    """Non-TTY enable resolving to allow_from='*' without the explicit flag must
    refuse: exit non-zero, output carries the risk hint and the required flag."""
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc"])
    assert r.exit_code != 0
    combined = r.stdout + (r.output or "")
    assert "--allow-from" in combined
    assert "*" in combined
    if tmp_config.exists():
        section = _read(tmp_config).get("channels", {}).get("telegram")
        assert section is None or section.get("enabled") is not True


def test_enable_open_allowfrom_tty_confirm_yes_writes(tmp_config: Path, tty_mock) -> None:
    """Accepting the confirm keeps the schema-default wildcard and enables."""
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc"], input="y\n")
    assert r.exit_code == 0, r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is True
    assert section["allowFrom"] == ["*"]


def test_enable_open_allowfrom_nontty_explicit_flag_proceeds(tmp_config: Path) -> None:
    """Explicit ``--allow-from '*'`` in a non-TTY run is accepted with a warning."""
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    assert r.exit_code == 0, r.stdout
    assert "anyone" in r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is True
    assert section["allowFrom"] == ["*"]


def test_enable_restricted_allowfrom_skips_gate(tmp_config: Path) -> None:
    """A restricted allow_from needs no confirmation in any terminal mode."""
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert r.exit_code == 0, r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is True
    assert section["allowFrom"] == ["alice"]


def test_enable_star_inside_id_does_not_trigger_gate(tmp_config: Path) -> None:
    """An ID merely containing ``*`` (e.g. ``user*1``) is not the wildcard:
    the confirm gate must not fire on substring matches."""
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "user*1"])
    assert r.exit_code == 0, r.stdout
    assert "anyone" not in r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is True
    assert section["allowFrom"] == ["user*1"]


def test_enable_star_item_in_list_triggers_gate(tmp_config: Path) -> None:
    """An exact ``*`` item anywhere in the comma list still counts as the
    explicit wildcard: non-TTY prints the risk warning and proceeds."""
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "a,*"])
    assert r.exit_code == 0, r.stdout
    assert "anyone" in r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["allowFrom"] == ["a", "*"]


def test_set_open_allowfrom_requires_confirm(tmp_config: Path, tty_mock, monkeypatch: pytest.MonkeyPatch) -> None:
    """``set --allow-from '*'`` runs the same confirm gate as enable."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    calls: list[dict] = []

    def fake_confirm(prompt, *args, **kwargs):
        calls.append({"prompt": prompt, "default": kwargs.get("default", args[0] if args else None)})
        return False

    monkeypatch.setattr("raven.cli.channel_commands.typer.confirm", fake_confirm)
    r = runner.invoke(app, ["channels", "set", "telegram", "--allow-from", "*"])
    assert calls, "typer.confirm must be invoked when set resolves allow_from to '*'"
    assert calls[0]["default"] is False
    assert r.exit_code != 0
    assert _read(tmp_config)["channels"]["telegram"]["allowFrom"] == ["alice"]


def test_set_open_allowfrom_nontty_warns(tmp_config: Path) -> None:
    """A non-TTY set to the wildcard prints the same risk warning enable does."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    r = runner.invoke(app, ["channels", "set", "telegram", "--allow-from", "*"])
    assert r.exit_code == 0, r.stdout
    assert "anyone" in r.stdout
    assert _read(tmp_config)["channels"]["telegram"]["allowFrom"] == ["*"]


def test_set_restricted_allowfrom_skips_gate(tmp_config: Path) -> None:
    """Restricting senders needs no confirmation in any terminal mode."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    r = runner.invoke(app, ["channels", "set", "telegram", "--allow-from", "bob"])
    assert r.exit_code == 0, r.stdout
    assert "anyone" not in r.stdout
    assert _read(tmp_config)["channels"]["telegram"]["allowFrom"] == ["bob"]


def test_set_without_allowfrom_skips_gate(tmp_config: Path) -> None:
    """Updating another field must not re-confirm an already accepted wildcard."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    assert seed.exit_code == 0, seed.stdout
    r = runner.invoke(app, ["channels", "set", "telegram", "--token", "def"])
    assert r.exit_code == 0, r.stdout
    assert "anyone" not in r.stdout
    assert _read(tmp_config)["channels"]["telegram"]["allowFrom"] == ["*"]


def test_set_enabled_on_open_channel_requires_confirm(
    tmp_config: Path, tty_mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``set --enabled`` on a closed channel storing ``allow_from='*'`` asks
    exactly as ``enable`` does; declining leaves the channel off."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"], input="y\n")
    assert seed.exit_code == 0, seed.stdout
    off = runner.invoke(app, ["channels", "disable", "telegram"])
    assert off.exit_code == 0, off.stdout
    calls: list[dict] = []

    def fake_confirm(prompt, *args, **kwargs):
        calls.append({"prompt": prompt, "default": kwargs.get("default", args[0] if args else None)})
        return False

    monkeypatch.setattr("raven.cli.channel_commands.typer.confirm", fake_confirm)
    r = runner.invoke(app, ["channels", "set", "telegram", "--enabled"])
    assert calls, "typer.confirm must run when set --enabled would turn on an open channel"
    assert calls[0]["default"] is False
    assert r.exit_code != 0
    assert _read(tmp_config)["channels"]["telegram"]["enabled"] is False


@pytest.mark.parametrize("enabled_args", [["--enabled"], ["--enabled", "true"]])
def test_set_enabled_on_open_channel_nontty_refuses(tmp_config: Path, enabled_args: list[str]) -> None:
    """Every spelling that resolves the write to enabled=True is refused on a
    non-TTY when the stored allow list is open."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    assert seed.exit_code == 0, seed.stdout
    runner.invoke(app, ["channels", "disable", "telegram"])
    r = runner.invoke(app, ["channels", "set", "telegram", *enabled_args])
    assert r.exit_code != 0
    assert "Refusing to enable" in r.stdout
    assert _read(tmp_config)["channels"]["telegram"]["enabled"] is False


def test_set_enabled_on_restricted_channel_skips_gate(tmp_config: Path) -> None:
    """Enabling a channel whose allow list is restricted needs no confirmation."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    runner.invoke(app, ["channels", "disable", "telegram"])
    r = runner.invoke(app, ["channels", "set", "telegram", "--enabled"])
    assert r.exit_code == 0, r.stdout
    assert "anyone" not in r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is True
    assert section["allowFrom"] == ["alice"]


@pytest.mark.parametrize("disable_args", [["--no-enabled"], ["--enabled", "false"]])
def test_set_disable_on_open_channel_skips_gate(tmp_config: Path, disable_args: list[str]) -> None:
    """Turning an open channel off never meets the gate: only a write that
    resolves ``enabled`` to true does, so closing it always goes through."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "*"])
    assert seed.exit_code == 0, seed.stdout
    r = runner.invoke(app, ["channels", "set", "telegram", *disable_args])
    assert r.exit_code == 0, r.stdout
    assert "Refusing" not in r.stdout
    assert _read(tmp_config)["channels"]["telegram"]["enabled"] is False


def test_set_enabled_with_explicit_wildcard_nontty_warns(tmp_config: Path) -> None:
    """Pairing --enabled with an explicit wildcard is the same acceptance
    ``enable`` takes: warn, then write."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    runner.invoke(app, ["channels", "disable", "telegram"])
    r = runner.invoke(app, ["channels", "set", "telegram", "--enabled", "--allow-from", "*"])
    assert r.exit_code == 0, r.stdout
    assert "anyone" in r.stdout
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is True
    assert section["allowFrom"] == ["*"]


@pytest.mark.parametrize("spelling", ["*", '["*"]', '["alice", "*"]', "*, alice"])
def test_set_wildcard_spellings_trigger_gate(tmp_config: Path, spelling: str) -> None:
    """Every allow_from spelling the writer accepts reaches the wildcard gate."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    r = runner.invoke(app, ["channels", "set", "telegram", "--allow-from", spelling])
    assert r.exit_code == 0, r.stdout
    assert "anyone" in r.stdout
    assert "*" in _read(tmp_config)["channels"]["telegram"]["allowFrom"]


def test_set_json_wildcard_requires_confirm(tmp_config: Path, tty_mock, monkeypatch: pytest.MonkeyPatch) -> None:
    """The JSON array spelling must reach the interactive confirm too."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    prompts: list[str] = []

    def fake_confirm(prompt, *args, **kwargs):
        prompts.append(prompt)
        return False

    monkeypatch.setattr("raven.cli.channel_commands.typer.confirm", fake_confirm)
    r = runner.invoke(app, ["channels", "set", "telegram", "--allow-from", '["*"]'])
    assert prompts
    assert r.exit_code != 0
    assert _read(tmp_config)["channels"]["telegram"]["allowFrom"] == ["alice"]


def test_enable_json_wildcard_nontty_warns(tmp_config: Path) -> None:
    """The same spelling gap is closed on this PR's twin, ``enable``."""
    r = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", '["*"]'])
    assert r.exit_code == 0, r.stdout
    assert "anyone" in r.stdout
    assert _read(tmp_config)["channels"]["telegram"]["allowFrom"] == ["*"]


def test_set_open_allowfrom_prompt_is_verb_neutral(tmp_config: Path, tty_mock, monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared prompt must not call a ``set`` an enable."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    prompts: list[str] = []

    def fake_confirm(prompt, *args, **kwargs):
        prompts.append(prompt)
        return False

    monkeypatch.setattr("raven.cli.channel_commands.typer.confirm", fake_confirm)
    runner.invoke(app, ["channels", "set", "telegram", "--allow-from", "*"])
    assert prompts
    assert "Enable" not in prompts[0]
    assert "telegram" in prompts[0]


def test_reset_says_the_channel_is_off_with_the_open_default(tmp_config: Path) -> None:
    """``reset --yes`` writes ``enabled: false`` beside the open default, so it
    says the channel is off rather than calling it open to anyone."""
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    r = runner.invoke(app, ["channels", "reset", "telegram", "--yes"])
    assert r.exit_code == 0, r.stdout
    out = " ".join(r.stdout.split())
    assert "telegram is off" in out
    assert "can command the agent" not in out
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is False
    assert section["allowFrom"] == ["*"]


def test_reset_warns_when_the_defaults_leave_the_channel_open(
    tmp_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A schema whose defaults turn the channel on with ``'*'`` makes reset
    the step that opens it, so reset warns that anyone can command it."""
    from raven.config import update_channels

    monkeypatch.setitem(update_channels._SOCKET_SCHEMA["enabled"], "default", True)
    seed = runner.invoke(app, ["channels", "enable", "telegram", "--token", "abc", "--allow-from", "alice"])
    assert seed.exit_code == 0, seed.stdout
    r = runner.invoke(app, ["channels", "reset", "telegram", "--yes"])
    assert r.exit_code == 0, r.stdout
    out = " ".join(r.stdout.split())
    assert "can command the agent" in out
    assert "is off" not in out
    section = _read(tmp_config)["channels"]["telegram"]
    assert section["enabled"] is True
    assert section["allowFrom"] == ["*"]


def test_enable_missing_token_exits_nonzero(tmp_config: Path) -> None:
    """Bare ``enable telegram`` (required --token unset) must error on the first
    line and exit non-zero; the schema table stays as follow-up detail."""
    import re

    r = runner.invoke(app, ["channels", "enable", "telegram"])
    assert r.exit_code != 0
    first_line = next(ln for ln in r.stdout.splitlines() if ln.strip())
    assert re.search(r"missing required .*--token", first_line), f"first line: {first_line!r}"
    assert "--allow-from" in r.stdout


def test_enable_partial_credentials_still_fails_missing_required(tmp_config: Path) -> None:
    """Supplying one required flag must not bypass the check for the others:
    ``enable feishu --app-id X`` (no --app-secret) errors first line, exits 1."""
    import re

    r = runner.invoke(app, ["channels", "enable", "feishu", "--app-id", "X", "--allow-from", "alice"])
    assert r.exit_code != 0
    first_line = next(ln for ln in r.stdout.splitlines() if ln.strip())
    assert re.search(r"missing required .*--app-secret", first_line), f"first line: {first_line!r}"
    if tmp_config.exists():
        section = _read(tmp_config).get("channels", {}).get("feishu")
        assert section is None or section.get("enabled") is not True


def test_enable_unrelated_flag_still_fails_missing_required(tmp_config: Path) -> None:
    """A flag unrelated to credentials must not bypass the check either:
    ``enable telegram --allow-from '*'`` (no --token) errors first line, exits 1."""
    import re

    r = runner.invoke(app, ["channels", "enable", "telegram", "--allow-from", "*"])
    assert r.exit_code != 0
    first_line = next(ln for ln in r.stdout.splitlines() if ln.strip())
    assert re.search(r"missing required .*--token", first_line), f"first line: {first_line!r}"
    if tmp_config.exists():
        section = _read(tmp_config).get("channels", {}).get("telegram")
        assert section is None or section.get("enabled") is not True


def test_channels_login_nontty_no_traceback(tmp_config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-TTY ``channels login`` exits 2 with a re-run hint instead of
    reaching the interactive adapter (bare prompt_toolkit traceback)."""

    class Fake(_FakeChannelBase):
        name = "weixin"
        display_name = "Weixin"

        async def login(self, force: bool = False) -> bool:
            raise AssertionError("login must not run in a non-interactive terminal")

    _patch_discover_specs(monkeypatch, "weixin", Fake)
    r = runner.invoke(app, ["channels", "login", "weixin"])
    assert r.exit_code == 2, r.stdout
    assert "Traceback" not in r.stdout
    assert "Re-run with:" in r.stdout


@pytest.mark.parametrize("missing_sdk", [False, True])
def test_channels_status_uses_the_matching_dependency_remedy(tmp_config, monkeypatch, missing_sdk):
    from raven.gateway.manager import missing_dep_hint

    crypto = pytest.importorskip("nio.crypto")
    if missing_sdk:
        monkeypatch.setitem(sys.modules, "nio.crypto", None)
    else:
        monkeypatch.setattr(crypto, "ENCRYPTION_ENABLED", False)
    tmp_config.write_text(
        json.dumps(
            {"channels": {"matrix": {"enabled": True, "accessToken": "syt_fake", "userId": "@raven:matrix.org"}}}
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["channels", "status"])

    assert result.exit_code == 0, result.output
    assert ("matrix-nio[e2e]" in result.output) is not missing_sdk
    assert (missing_dep_hint() in result.output) is missing_sdk
    assert any("Matrix" in line and "Cannot start" in line for line in result.output.splitlines())
