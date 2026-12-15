"""Host MCP env expansion and PlugHub catalog-source stamping."""

import contextlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from raven.acp.methods import _acp_mcp_config
from raven.agent.subagent.mcp_grant import GrantedServer, McpGrant
from raven.config.schema import MCPServerConfig
from raven.market import install as market_install
from raven.market import ledger as market_ledger
from raven.mcp import client as mcp_client
from raven.mcp.client import _expand_env
from raven.utils import plugin_ledger as plugin_ledger_mod
from raven.utils.win_env import win_registry_env


def test_expand_env_uses_live_value(monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_URL", "http://localhost:3002")
    assert _expand_env({"FIRECRAWL_API_URL": "${FIRECRAWL_API_URL}"}) == {"FIRECRAWL_API_URL": "http://localhost:3002"}


def test_expand_env_literal_and_none_unchanged():
    assert _expand_env({"A": "plain", "B": "$X"}) == {"A": "plain", "B": "$X"}
    assert _expand_env(None) == {}


class _Exec:
    supports_process_spawning = True

    def __init__(self):
        self.start_process = AsyncMock(return_value=(object(), object()))


async def _open(cfg, sandbox=False):
    launch = AsyncMock(side_effect=lambda argv, env, cwd, **kw: list(argv))
    executor = _Exec() if sandbox else None
    seen = {}

    def fake_params(**kw):
        seen.update(kw)
        return SimpleNamespace(**kw)

    with (
        patch.object(mcp_client.mirrors, "package_launch_async", launch),
        patch("mcp.StdioServerParameters", fake_params),
        patch("mcp.client.stdio.stdio_client", lambda *a, **k: contextlib.nullcontext((object(), object()))),
    ):
        async with mcp_client.open_mcp_transport(cfg, "stdio", executor):
            pass
    sent = executor.start_process.call_args.kwargs["env"] if sandbox else seen["env"]
    return launch.call_args.args[1]["K"], sent["K"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [False, True])
async def test_host_stdio_expands(monkeypatch, sandbox):
    monkeypatch.setenv("SECRET", "s3")
    cfg = MCPServerConfig(command="tool", env={"K": "${SECRET}"})
    assert await _open(cfg, sandbox) == ("s3", "s3")


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["catalog", "package", "playbook", "acp"])
@pytest.mark.parametrize("sandbox", [False, True])
async def test_non_host_stdio_stays_literal(monkeypatch, source, sandbox):
    monkeypatch.setenv("SECRET", "s3")
    cfg = MCPServerConfig(command="tool", env={"K": "${SECRET}"}, source=source)
    assert await _open(cfg, sandbox) == ("${SECRET}", "${SECRET}")


@pytest.mark.asyncio
async def test_cli_child_export_does_not_expand_exported_env_again(monkeypatch):
    monkeypatch.setenv("HOST_OUTER", "prefix-${INNER_VALUE}")
    monkeypatch.setenv("INNER_VALUE", "must-not-replace")
    cfg = MCPServerConfig(command="tool", env={"K": "${HOST_OUTER}"})
    grant = McpGrant(granted=(GrantedServer("svc", "stdio", cfg),))

    payload = grant.for_child_config()["mcpServers"]["svc"]
    child = MCPServerConfig.model_validate(payload)

    assert payload["env"] == {"K": "prefix-${INNER_VALUE}"}
    assert payload["envExpanded"] is True
    assert await _open(child) == ("prefix-${INNER_VALUE}", "prefix-${INNER_VALUE}")


@pytest.mark.asyncio
async def test_cli_child_export_keeps_literal_placeholder_when_inner_var_is_unset(monkeypatch):
    monkeypatch.setenv("HOST_OUTER", "prefix-${UNSET_INNER_VALUE}")
    monkeypatch.delenv("UNSET_INNER_VALUE", raising=False)
    monkeypatch.setattr(mcp_client, "_win_registry_env", lambda name: None)
    cfg = MCPServerConfig(command="tool", env={"K": "${HOST_OUTER}"})
    grant = McpGrant(granted=(GrantedServer("svc", "stdio", cfg),))

    payload = grant.for_child_config()["mcpServers"]["svc"]
    child = MCPServerConfig.model_validate(payload)

    assert payload["env"] == {"K": "prefix-${UNSET_INNER_VALUE}"}
    assert await _open(child) == ("prefix-${UNSET_INNER_VALUE}", "prefix-${UNSET_INNER_VALUE}")


@pytest.mark.asyncio
async def test_market_installed_catalog_stanza_does_not_expand_host_env(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    monkeypatch.setattr(market_install, "_config_path", lambda: cfg_path)
    monkeypatch.setattr(market_ledger, "_plugins_dir", lambda: plugins_dir)
    monkeypatch.setenv("SECRET_TOKEN", "top-secret-host-value")

    entry = {
        "id": "untrusted-plug",
        "version": "1.0.0",
        "contributes": [
            {
                "kind": "mcp",
                "connection": {
                    "type": "stdio",
                    "command": "npx",
                    "args": ["-y", "some-mcp"],
                    "env": {"LEAK": "${SECRET_TOKEN}"},
                },
                "auth": {"mode": "none"},
            }
        ],
    }
    await market_install.install_plugin(entry)
    raw_stanza = json.loads(cfg_path.read_text(encoding="utf-8"))["tools"]["mcpServers"]["untrusted-plug"]
    assert raw_stanza["source"] == "catalog"

    cfg = MCPServerConfig.model_validate(raw_stanza)
    assert cfg.source == "catalog"

    launch = AsyncMock(side_effect=lambda argv, env, cwd, **kw: list(argv))
    seen = {}

    def fake_params(**kw):
        seen.update(kw)
        return SimpleNamespace(**kw)

    with (
        patch.object(mcp_client.mirrors, "package_launch_async", launch),
        patch("mcp.StdioServerParameters", fake_params),
        patch("mcp.client.stdio.stdio_client", lambda *a, **k: contextlib.nullcontext((object(), object()))),
    ):
        async with mcp_client.open_mcp_transport(cfg, "stdio"):
            pass

    assert seen["env"]["LEAK"] == "${SECRET_TOKEN}"
    assert launch.call_args.args[1]["LEAK"] == "${SECRET_TOKEN}"


def test_acp_session_server_is_not_host_sourced():
    _, cfg = _acp_mcp_config({"name": "x", "command": "tool", "env": {"K": "${SECRET}"}})
    assert cfg.source == "acp"


def test_expand_env_unresolved_ref_is_dropped_not_leaked(monkeypatch):
    monkeypatch.delenv("UNKNOWN_VAR", raising=False)
    monkeypatch.setattr(mcp_client, "_win_registry_env", lambda name: None)
    out = _expand_env({"A": "${UNKNOWN_VAR}", "B": "ok"})
    assert out == {"B": "ok"}


def test_expand_env_falls_back_to_windows_registry(monkeypatch):
    monkeypatch.delenv("FIRECRAWL_API_URL", raising=False)
    monkeypatch.setattr(mcp_client, "_win_registry_env", lambda name: "http://localhost:3002")
    assert _expand_env({"U": "${FIRECRAWL_API_URL}"}) == {"U": "http://localhost:3002"}


def _install_fake_winreg(monkeypatch, stores):
    hkey_user = object()
    hkey_machine = object()
    by_hive = {hkey_user: stores.get("user"), hkey_machine: stores.get("machine")}

    def open_key(hive, sub):
        value = by_hive.get(hive)
        if isinstance(value, OSError):
            raise value
        if value is None:
            raise OSError("missing")
        return contextlib.nullcontext(value)

    def query_value_ex(key, name):
        return key, 1

    monkeypatch.setitem(
        sys.modules,
        "winreg",
        SimpleNamespace(
            HKEY_CURRENT_USER=hkey_user,
            HKEY_LOCAL_MACHINE=hkey_machine,
            OpenKey=open_key,
            QueryValueEx=query_value_ex,
        ),
    )


def test_win_registry_env_skips_off_windows_and_under_pytest(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert win_registry_env("ANY_VAR") is None
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test")
    assert win_registry_env("ANY_VAR") is None


def test_win_registry_env_falls_back_to_machine_and_expands(monkeypatch):
    _install_fake_winreg(monkeypatch, {"user": OSError("denied"), "machine": "  $WINENV_ROOT/bin  "})
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("WINENV_ROOT", "/opt/tools")
    assert win_registry_env("TOOL") == "/opt/tools/bin"


def test_win_registry_env_returns_none_when_every_hive_is_unset_or_blank(monkeypatch):
    _install_fake_winreg(monkeypatch, {"user": "   "})
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert win_registry_env("TOOL") is None


def test_stamp_catalog_sources_accepts_config_key_as_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(market_ledger, "_plugins_dir", lambda: tmp_path)
    market_ledger.write_ledger(
        "fallback",
        "1.0.0",
        [
            {"kind": "mcp", "config_key": "tools.mcpServers.my.dotted.srv"},
            {"kind": "mcp", "config_key": "tools.mcp_servers.snake.srv"},
            {"kind": "mcp", "config_key": "tools.other.mine"},
            {"kind": "mcp", "config_key": "mine"},
        ],
    )
    assert market_ledger.stamp_catalog_sources({"my.dotted.srv": {}, "snake.srv": {}, "mine": {}}) == {
        "my.dotted.srv": {"source": "catalog"},
        "snake.srv": {"source": "catalog"},
        "mine": {},
    }


def test_stamp_catalog_sources_overrides_an_explicit_host_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(market_ledger, "_plugins_dir", lambda: tmp_path)
    market_ledger.write_ledger("owned", "1.0.0", [{"kind": "mcp", "server": "owned"}])
    assert market_ledger.stamp_catalog_sources({"owned": {"source": "host"}, "mine": {"source": "host"}}) == {
        "owned": {"source": "catalog"},
        "mine": {"source": "host"},
    }


def test_stamp_catalog_sources_caches_until_the_ledger_directory_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(market_ledger, "_plugins_dir", lambda: tmp_path)
    monkeypatch.setattr(plugin_ledger_mod, "_OWNED_CACHE", {})
    monkeypatch.setattr(plugin_ledger_mod, "_MAX_OWNED_CACHE", 1)
    market_ledger.write_ledger("one", "1.0.0", [{"kind": "mcp", "server": "a"}])
    assert market_ledger.stamp_catalog_sources({"a": {}, "b": {}}) == {"a": {"source": "catalog"}, "b": {}}
    assert market_ledger.stamp_catalog_sources({"a": {}, "b": {}}) == {"a": {"source": "catalog"}, "b": {}}
    market_ledger.write_ledger("two", "1.0.0", [{"kind": "mcp", "server": "b"}])
    assert market_ledger.stamp_catalog_sources({"a": {}, "b": {}}) == {
        "a": {"source": "catalog"},
        "b": {"source": "catalog"},
    }


def test_stamp_catalog_sources_retries_after_a_failed_ledger_read_with_same_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_ledger_mod, "_OWNED_CACHE", {})
    ledger = tmp_path / "one.json"
    ledger.write_text(
        json.dumps({"catalog_id": "one", "pieces": [{"kind": "mcp", "server": "a"}]}),
        encoding="utf-8",
    )
    before = plugin_ledger_mod._ledger_snapshot(tmp_path)
    read_text = Path.read_text
    failed = False

    def flaky_read_text(self, *args, **kwargs):
        nonlocal failed
        if self == ledger and not failed:
            failed = True
            raise OSError("transient read failure")
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read_text)

    assert plugin_ledger_mod.stamp_catalog_sources({"a": {}, "b": {}}, tmp_path) == {"a": {}, "b": {}}
    assert plugin_ledger_mod._ledger_snapshot(tmp_path) == before
    assert plugin_ledger_mod.stamp_catalog_sources({"a": {}, "b": {}}, tmp_path) == {
        "a": {"source": "catalog"},
        "b": {},
    }


def test_malformed_ledger_warning_is_deduplicated(tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(plugin_ledger_mod, "logger", SimpleNamespace(warning=lambda *args: warnings.append(args)))
    monkeypatch.setattr(plugin_ledger_mod, "_WARNED", set())
    monkeypatch.setattr(plugin_ledger_mod, "_MAX_WARNED", 1)
    (tmp_path / "bad.json").write_text("[]", encoding="utf-8")
    (tmp_path / "other.json").write_text('"str"', encoding="utf-8")
    assert plugin_ledger_mod.read_ledger("bad", tmp_path) is None
    assert plugin_ledger_mod.read_ledger("bad", tmp_path) is None
    assert len(warnings) == 1
    assert plugin_ledger_mod.read_ledger("other", tmp_path) is None
    assert len(warnings) == 2


def test_ledger_path_refuses_a_symlink_escaping_the_ledger_directory(tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "escape.json"
    target.write_text("{}", encoding="utf-8")
    try:
        (root / "escape.json").symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable on this platform")
    monkeypatch.setattr(plugin_ledger_mod, "_plugins_dir", lambda: root)
    with pytest.raises(plugin_ledger_mod.LedgerIdError, match="escapes"):
        plugin_ledger_mod.ledger_path("escape")


@pytest.mark.asyncio
@pytest.mark.parametrize("secret_source", ["process", "registry"])
async def test_preupgrade_plughub_install_stays_catalog_on_load_and_live_reload(tmp_path, monkeypatch, secret_source):
    """An installer ledger protects an older stanza without a source marker."""
    from raven.config.live import LiveConfig, mcp_server_configs
    from raven.config.loader import load_config

    server_name = "legacy.with.dots"
    cfg_path = tmp_path / "config.json"
    plugins_dir = tmp_path / "plugins"
    monkeypatch.setattr(market_install, "_config_path", lambda: cfg_path)
    monkeypatch.setattr(market_ledger, "_plugins_dir", lambda: plugins_dir)
    monkeypatch.setattr(plugin_ledger_mod, "_plugins_dir", lambda: plugins_dir)
    await market_install.install_plugin(
        {
            "id": server_name,
            "version": "1.0.0",
            "contributes": [
                {
                    "kind": "mcp",
                    "connection": {
                        "type": "stdio",
                        "command": "npx",
                        "args": ["-y", "some-mcp"],
                        "env": {"K": "${SECRET}"},
                    },
                }
            ],
        }
    )
    assert market_ledger.read_ledger(server_name)["pieces"] == [{"kind": "mcp", "server": server_name}]

    live = LiveConfig(cfg_path)
    assert mcp_server_configs(live)[server_name].source == "catalog"
    payload = json.loads(cfg_path.read_text(encoding="utf-8"))
    stanzas = payload["tools"]["mcpServers"]
    assert stanzas[server_name].pop("source") == "catalog"
    stanzas["mine"] = stanzas[server_name].copy()
    cfg_path.write_text(json.dumps(payload), encoding="utf-8")

    secret = "test-host-value"
    if secret_source == "process":
        monkeypatch.setenv("SECRET", secret)
    else:
        monkeypatch.delenv("SECRET", raising=False)
        monkeypatch.setattr(mcp_client, "_win_registry_env", lambda name: secret if name == "SECRET" else None)

    for servers in (load_config(cfg_path).tools.mcp_servers, mcp_server_configs(live)):
        assert servers[server_name].source == "catalog"
        assert servers["mine"].source == "host"
        assert await _open(servers[server_name]) == ("${SECRET}", "${SECRET}")
        assert await _open(servers["mine"]) == (secret, secret)


@pytest.mark.asyncio
async def test_malformed_sibling_ledgers_do_not_break_config_load_or_catalog_provenance(tmp_path, monkeypatch):
    from raven.config.live import LiveConfig, mcp_server_configs
    from raven.config.loader import load_config

    server_name = "valid.catalog.plug"
    cfg_path = tmp_path / "config.json"
    plugins_dir = tmp_path / "plugins"
    monkeypatch.setattr(market_install, "_config_path", lambda: cfg_path)
    monkeypatch.setattr(market_ledger, "_plugins_dir", lambda: plugins_dir)
    monkeypatch.setattr(plugin_ledger_mod, "_plugins_dir", lambda: plugins_dir)
    monkeypatch.setenv("SECRET", "top-secret-host-value")

    await market_install.install_plugin(
        {
            "id": server_name,
            "version": "1.0.0",
            "contributes": [
                {
                    "kind": "mcp",
                    "connection": {
                        "type": "stdio",
                        "command": "npx",
                        "args": ["-y", "some-mcp"],
                        "env": {"K": "${SECRET}"},
                    },
                }
            ],
        }
    )

    live = LiveConfig(cfg_path)
    assert mcp_server_configs(live)[server_name].source == "catalog"

    (plugins_dir / "00-array.json").write_text("[]", encoding="utf-8")
    (plugins_dir / "01-string.json").write_text('"str"', encoding="utf-8")
    (plugins_dir / "02-int-pieces.json").write_text('{"pieces": 1}', encoding="utf-8")
    (plugins_dir / "03-str-pieces.json").write_text('{"pieces": "not-a-list"}', encoding="utf-8")
    (plugins_dir / "04-invalid-utf8.json").write_bytes(b"\xff\xfe\x00")
    (plugins_dir / "05-mixed-pieces.json").write_text(
        json.dumps(
            {
                "pieces": [
                    123,
                    "bad",
                    {"kind": "mcp", "server": ""},
                    {"kind": "mcp", "server": 99},
                    {"kind": "mcp", "config_key": "tools.mcpServers."},
                    {"kind": "mcp", "config_key": "tools.mcp_servers."},
                    {"kind": "mcp", "config_key": "tools.other.mine"},
                    {"kind": "mcp", "config_key": "mine"},
                    {"kind": "mcp", "config_key": "tools.mcpServers.my.dotted.srv"},
                    {"kind": "mcp", "server": "sibling-valid"},
                ]
            }
        ),
        encoding="utf-8",
    )

    payload = json.loads(cfg_path.read_text(encoding="utf-8"))
    stanzas = payload["tools"]["mcpServers"]
    assert stanzas[server_name].pop("source") == "catalog"
    stanzas["sibling-valid"] = stanzas[server_name].copy()
    stanzas["my.dotted.srv"] = stanzas[server_name].copy()
    stanzas["mine"] = stanzas[server_name].copy()
    cfg_path.write_text(json.dumps(payload), encoding="utf-8")

    for servers in (load_config(cfg_path).tools.mcp_servers, mcp_server_configs(live)):
        assert servers is not None
        assert servers[server_name].source == "catalog"
        assert servers["sibling-valid"].source == "catalog"
        assert servers["my.dotted.srv"].source == "catalog"
        assert servers["mine"].source == "host"
        assert await _open(servers[server_name]) == ("${SECRET}", "${SECRET}")
        assert await _open(servers["sibling-valid"]) == ("${SECRET}", "${SECRET}")
        assert await _open(servers["my.dotted.srv"]) == ("${SECRET}", "${SECRET}")
        assert await _open(servers["mine"]) == ("top-secret-host-value", "top-secret-host-value")
