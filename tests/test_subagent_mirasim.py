"""The Mira presets end to end: Raven's own ACP client driving the adapter over a stand-in Mira host."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from raven.acp_client.acp_agent import AcpAgentBackend
from raven.acp_client.capabilities import verify_agent
from raven.acp_client.client import AcpClient
from raven.acp_client.pool import close_pool
from raven.agent.subagent.instances import InstanceRegistry
from raven.agent.subagent.mirasim_presets import mira_agents, mirasim_rows
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.config.schema import ThirdPartyAcpSubagentConfig
from raven.utils.commands import command_argv
from tests.mirasim_fake_host import FakeHost


@pytest.fixture(autouse=True)
async def _no_pooled_connections():
    yield
    await close_pool()


@pytest.fixture
async def host() -> Any:
    fake = FakeHost()
    await fake.start()
    yield fake
    await fake.stop()


def adapter_config(tmp_path: Path, host: FakeHost) -> ThirdPartyAcpSubagentConfig:
    """The shipped claude row, pointed at a stand-in host and homes of its own."""
    assert host.address is not None and host.address.port is not None
    row = third_party_subagent_preset("mirasim_claude")
    env = {
        "RAVEN_HOME": str(tmp_path / "home"),
        "MIRASIM_HOME": str(tmp_path / "mirasim"),
        "RAVEN_MIRASIM_HOST": str(host.address.port),
    }
    return ThirdPartyAcpSubagentConfig.model_validate({**row, "env": env})


def test_each_row_runs_the_adapter_on_this_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUBAGENT_PYTHON", raising=False)
    for agent in mira_agents():
        key = f"mirasim_{agent.id}"
        row = third_party_subagent_preset(key)
        assert row["name"] == f"{agent.label}-Mira"
        assert command_argv(row["command"]) == [sys.executable, "-P", "-m", "raven.acp.mirasim", "--agent", agent.id]
        assert row["sessionMcp"] is False
    # The table itself keeps the template, so nothing machine-specific is shipped.
    assert all(row["command"].startswith("{PYTHON} ") for row in mirasim_rows().values())
    interpreter = str(Path("Python with spaces") / "python")
    monkeypatch.setenv("SUBAGENT_PYTHON", interpreter)
    assert command_argv(third_party_subagent_preset("mirasim_codex")["command"]) == [
        interpreter,
        "-P",
        "-m",
        "raven.acp.mirasim",
        "--agent",
        "codex",
    ]


@pytest.mark.slow
async def test_verify_records_a_resumable_agent_with_mirasims_menus(tmp_path: Path, host: FakeHost) -> None:
    snapshot = await verify_agent(adapter_config(tmp_path, host))
    assert snapshot.status == "ready", snapshot.detail
    assert snapshot.can_load and snapshot.can_steer
    assert snapshot.agent_name == "mirasim-claude"
    # Claude Code's own models twice, on its own account and on the platform.
    assert [(choice.group, choice.value) for choice in snapshot.model_choices] == [
        ("Claude Code", "own:sonnet"),
        ("Claude Code", "own:opus"),
        ("Mira", "platform:sonnet"),
        ("Mira", "platform:opus"),
        ("Mira", "glm-5.3-flash"),
        ("Own key", "profile:abc"),
    ]
    # Effort is a thought_level option now, not a session mode: the adapter
    # advertises no modes, and the rungs ride the option that names them.
    assert snapshot.available_modes == ()
    assert snapshot.effort_option == "effort"
    assert [(choice.value, choice.name) for choice in snapshot.effort_choices] == [
        ("low", "Low"),
        ("high", "High"),
        ("max", "Max"),
    ]
    # The handshake asked the host for its menus and started no turn.
    assert host.frames("listClis") and host.frames("getCatalog") and not host.frames("prompt")


@pytest.mark.slow
async def test_a_row_on_a_model_without_rungs_records_no_effort_menu(tmp_path: Path, host: FakeHost) -> None:
    """The row's effort menu is its own model's: glm-5.3-flash takes no rung,
    so the row offers none rather than the default model's three, every one of
    which its turns would drop."""
    flash = await verify_agent(adapter_config(tmp_path, host).model_copy(update={"model": "glm-5.3-flash"}))
    assert flash.status == "ready", flash.detail
    assert (flash.effort_option, flash.effort_choices) == ("", ())

    own = await verify_agent(adapter_config(tmp_path, host).model_copy(update={"model": "own:sonnet"}))
    assert [choice.value for choice in own.effort_choices] == ["low", "high", "max"]


@pytest.mark.slow
async def test_an_instance_continues_its_conversation_in_a_new_adapter_process(tmp_path: Path, host: FakeHost) -> None:
    cfg = adapter_config(tmp_path, host)
    snapshot = await verify_agent(cfg)
    registry = InstanceRegistry(path=tmp_path / "instances.json")

    def backend() -> AcpAgentBackend:
        return AcpAgentBackend(
            name=cfg.name, command=cfg.command, env=dict(cfg.env), snapshot=snapshot, registry=registry
        )

    workspace = tmp_path / "work"
    workspace.mkdir()
    first = await backend().run(
        "remember PELICAN-7", task_id="t1", workspace=workspace, session_key="s", instance="w", executor=None
    )
    match = re.match(r"turn 1 of (claude:\S+) on sonnet effort high: remember PELICAN-7", first)
    assert match, first
    await close_pool()
    second = await backend().run(
        "what was it?", task_id="t2", workspace=workspace, session_key="s", instance="w", executor=None
    )
    assert second.startswith(f"turn 2 of {match.group(1)} ")


@pytest.mark.slow
async def test_a_dispatch_cancelled_in_raven_leaves_no_turn_running(tmp_path: Path, host: FakeHost) -> None:
    host.respond = lambda prompt, session: [("text", "working"), ("hold",)]
    cfg = adapter_config(tmp_path, host)
    workspace = tmp_path / "work"
    workspace.mkdir()
    run = asyncio.create_task(
        AcpAgentBackend(name=cfg.name, command=cfg.command, env=dict(cfg.env)).run(
            "wait", task_id="t1", workspace=workspace, executor=None
        )
    )
    session = await host.wait_for(lambda: host.sessions and host.session().running and host.session(), limit=60)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    await close_pool()
    await host.wait_for(lambda: session.running is None, limit=10)
    assert host.frames("stop")[0]["sessionKey"] == session.key


@pytest.mark.slow
@pytest.mark.parametrize("queued", [False, True])
async def test_closing_the_adapter_stops_its_turn_on_the_shared_host(
    tmp_path: Path, host: FakeHost, queued: bool
) -> None:
    from raven.acp.mirasim.host import HostConnection

    host.respond = lambda prompt, session: [("text", "working"), ("hold",)]
    cfg = adapter_config(tmp_path, host)
    client = await AcpClient.launch(name=cfg.name, command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env))
    pending = []
    try:
        await client.request("initialize", {"protocolVersion": 1}, timeout=30)
        opened = await client.request("session/new", {"cwd": str(tmp_path), "mcpServers": []}, timeout=30)
        pending.append(
            asyncio.create_task(
                client.request(
                    "session/prompt",
                    {"sessionId": opened["sessionId"], "prompt": [{"type": "text", "text": "wait"}]},
                    timeout=30,
                )
            )
        )
        session = await host.wait_for(lambda: host.sessions and host.session().running and host.session())
        if queued:
            pending.append(
                asyncio.create_task(
                    client.request(
                        "session/prompt",
                        {"sessionId": opened["sessionId"], "prompt": [{"type": "text", "text": "queued"}]},
                        timeout=30,
                    )
                )
            )
            await asyncio.sleep(0)
            await client.request("session/set_mode", {"sessionId": opened["sessionId"], "modeId": "low"}, timeout=10)
        await client.close()
        await host.wait_for(lambda: session.running is None)
        assert host.frames("stop")[0]["sessionKey"] == session.key
        assert len(host.frames("prompt")) == 1
        connection = HostConnection(on_frame=lambda frame: None, locate=lambda: host.address)
        try:
            await connection.connect()
            assert connection.connected
        finally:
            await connection.close()
    finally:
        await client.close()
        await asyncio.gather(*pending, return_exceptions=True)


async def test_closing_the_adapter_waits_for_a_first_prompt_the_host_takes_late_and_stops_it(
    tmp_path: Path, host: FakeHost
) -> None:
    host.respond = lambda prompt, session: [("text", "working"), ("hold",)]
    host.accepting = asyncio.Event()
    cfg = adapter_config(tmp_path, host)
    client = await AcpClient.launch(name=cfg.name, command=cfg.command, cwd=str(tmp_path), env=dict(cfg.env))
    pending = []
    try:
        await client.request("initialize", {"protocolVersion": 1}, timeout=30)
        opened = await client.request("session/new", {"cwd": str(tmp_path), "mcpServers": []}, timeout=30)
        prompt = {"sessionId": opened["sessionId"], "prompt": [{"type": "text", "text": "wait"}]}
        pending.append(asyncio.create_task(client.request("session/prompt", prompt, timeout=30)))
        await host.wait_for(lambda: host.frames("prompt"))
        closing = asyncio.create_task(client.close())
        # Past the grace every local agent gets: only the one this adapter asks for covers it.
        await asyncio.sleep(1.5)
        host.accepting.set()
        await closing
        session = host.session()
        await host.wait_for(lambda: session.running is None)
        assert [frame["sessionKey"] for frame in host.frames("stop")] == [session.key]
    finally:
        host.accepting.set()
        await client.close()
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.mark.slow
@pytest.mark.parametrize("dual_route", [False, True])
async def test_the_live_preset_fixture_keeps_its_desktop_token_home(
    tmp_path: Path, monkeypatch, dual_route: bool
) -> None:
    import importlib.util

    desktop = tmp_path / "desktop profile"
    state = desktop / ".mirasim"
    (state / "run").mkdir(parents=True)
    host = FakeHost(token="fixture-token")
    await host.start()
    try:
        assert host.address is not None
        (state / "run" / f"local-{host.address.port}.token").write_text(host.token, encoding="utf-8")
        monkeypatch.delenv("MIRASIM_HOME", raising=False)
        monkeypatch.setenv("HOME", str(desktop))
        monkeypatch.setenv("USERPROFILE", str(desktop))
        monkeypatch.setenv("RAVEN_MIRASIM_HOST", str(host.address.port))
        spec = importlib.util.spec_from_file_location(
            "mirasim_live_fixture", Path(__file__).parent / "integration" / "test_acp_mirasim_real_llm.py"
        )
        assert spec is not None and spec.loader is not None
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
        assert live.HOST == host.address
        isolated = tmp_path / "isolated profile"
        isolated.mkdir()
        monkeypatch.setenv("HOME", str(isolated))
        monkeypatch.setenv("USERPROFILE", str(isolated))
        workdir = tmp_path / "work"
        workdir.mkdir()
        monkeypatch.setitem(live._RUN, "dir", workdir)
        if dual_route:
            host.catalogs["claude"]["routeByModel"].pop(live.MODEL)
        await asyncio.wait_for(live.test_raven_dispatches_to_a_mirasim_preset(tmp_path), 40)
        assert [(f["prompt"], f["model"], f["route"]) for f in host.frames("prompt")] == [
            ("Reply with exactly: PONG", live.MODEL, "cloud")
        ]
    finally:
        await host.stop()


def _live_module(name: str) -> Any:
    """The live suite's module, loaded the way pytest would not: it is collected only by hand."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).parent / "integration" / "test_acp_mirasim_real_llm.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_live_runs_side_by_side_hold_slots_of_their_own_and_sweep_only_theirs(
    tmp_path: Path, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live suite deletes conversations on the user's own host: only ever the ones in the slot it holds."""
    monkeypatch.setenv("RAVEN_MIRASIM_HOST", "1")
    live = _live_module("mirasim_live_slots")
    monkeypatch.setattr(live, "HOST", host.address)
    monkeypatch.setattr(live, "SLOTS", tmp_path / "slots")
    with live._slot() as mine, live._slot() as theirs:
        assert (mine.name, theirs.name) == ("slot-0", "slot-1")
        own = host.add_session("claude", str(mine), [])
        running_elsewhere = host.add_session("claude", str(theirs), [])
        users = host.add_session("claude", str(tmp_path / "slots"), [])
        assert await live._sweep(mine) == [own.key]
        assert running_elsewhere.key in host.sessions and users.key in host.sessions
    with live._slot() as again:
        assert again.name == "slot-0"


async def test_the_live_dispatch_runs_no_turn_when_the_menu_lacks_its_model(
    tmp_path: Path, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused the model, a dispatch would run on the agent's premium default and still answer PONG."""
    monkeypatch.setenv("RAVEN_MIRASIM_HOST", "1")
    live = _live_module("mirasim_live_menu")
    monkeypatch.setattr(live, "HOST", host.address)
    monkeypatch.setitem(live._RUN, "dir", tmp_path)
    host.catalogs["claude"]["models"] = [m for m in host.catalogs["claude"]["models"] if m["id"] != live.MODEL]
    with pytest.raises(AssertionError, match=f"offers no {live.MODEL}"):
        await live.test_raven_dispatches_to_a_mirasim_preset(tmp_path)
    assert host.frames("prompt") == []


@pytest.mark.slow
async def test_the_agents_mirasim_has_are_asked_of_the_adapter_in_the_login_shells_environment(
    host: FakeHost, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The question the boot's verification asks before handshaking a preset: the host's agent list.

    Asked where the presets' adapters look -- the login shell's environment -- not in raven's own.
    The real adapter subprocess waits for the production listClis quiet window.
    """
    from raven.agent.subagent.backends import env as backends_env
    from raven.agent.subagent.mirasim_presets import installed_agents

    assert host.address is not None
    monkeypatch.setenv("RAVEN_MIRASIM_HOST", f"unix:{tmp_path / 'not-this.sock'}" if sys.platform != "win32" else "1")
    login = {**os.environ, "RAVEN_MIRASIM_HOST": str(host.address.port)}
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: login)
    assert await installed_agents(path=None) == frozenset({"claude", "codex", "qwen"})


async def test_with_no_host_running_the_adapter_lists_no_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """None is installed as far as any handshake could tell: each would fail on the same missing host."""
    from raven.agent.subagent.backends import env as backends_env
    from raven.agent.subagent.mirasim_presets import installed_agents

    address = f"unix:{tmp_path / 'no.sock'}" if sys.platform != "win32" else "1"
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: {**os.environ, "RAVEN_MIRASIM_HOST": address})
    assert await installed_agents(path=None) == frozenset()


async def test_a_host_that_does_not_list_its_agents_in_time_leaves_it_to_the_handshake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.agent.subagent import mirasim_presets
    from raven.agent.subagent.backends import env as backends_env

    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    monkeypatch.setattr(mirasim_presets, "INSTALLED_QUERY", '{PYTHON} -c "import sys; sys.exit(1)"')
    assert await mirasim_presets.installed_agents(path=None) is None


def test_a_rows_budgets_cover_the_adapters_own_slowest_answers() -> None:
    """Past its own limits the adapter refuses and says why; a budget under them reads as an agent that hung."""
    from raven.acp.mirasim import host as host_mod
    from raven.acp.mirasim import server as server_mod
    from raven.agent.subagent import mirasim_presets

    connect = host_mod.HEALTH_TIMEOUT_S + host_mod.CONNECT_TIMEOUT_S
    menus = server_mod.CLIS_TIMEOUT_S + server_mod.QUERY_TIMEOUT_S
    # A session/new may read the menus twice: again when the first read says the agent is not installed.
    for row in mirasim_rows().values():
        assert row["readyTimeoutMs"] / 1000 > connect + 2 * menus
    assert mirasim_presets.INSTALLED_TIMEOUT_S > connect + server_mod.CLIS_TIMEOUT_S


def test_the_host_variables_a_row_can_name_are_the_ones_the_adapter_reads() -> None:
    from raven.acp.mirasim import host as host_mod
    from raven.agent.subagent.mirasim_presets import HOST_ENV_KEYS

    assert set(HOST_ENV_KEYS) == {host_mod.HOST_ENV, "MIRASIM_HOME"}


# -- whether Mira is here: what the probe reads instead of an executable --------


def test_the_places_the_presence_check_looks_are_the_adapters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One rule in two packages: this one may not import the adapter, a served surface.

    The names and paths, and the decision too: a token file the adapter reads as no token (blank) is no
    host here either, so a listener behind it is `installed`, as `locate_host` finds nothing.
    """
    from raven.acp.mirasim import host as host_mod
    from raven.agent.subagent import mirasim_presets as mp

    assert mp.HOST_ENV == host_mod.HOST_ENV and mp.DESKTOP_PORT == host_mod.DESKTOP_PORT
    assert mp.remote_socket() == host_mod.remote_socket()
    for env in ({}, {"MIRASIM_HOME": str(tmp_path)}):
        assert mp.mirasim_home(env) == host_mod.mirasim_home(env)
    env = {"MIRASIM_HOME": str(tmp_path)}
    monkeypatch.setattr(mp, "remote_root", lambda: tmp_path / "no-remote")
    monkeypatch.setattr(mp, "_listening", lambda port: port == mp.DESKTOP_PORT)
    mp.token_file(env).parent.mkdir(parents=True)
    for written in ("desk\n", "", "   \n"):
        mp.token_file(env).write_text(written, encoding="utf-8")
        assert mp.port_token(mp.DESKTOP_PORT, env) == host_mod.port_token(host_mod.DESKTOP_PORT, env)
        found = host_mod.locate_host(env)
        state, _where = mp.presence(env, path=str(tmp_path / "bin"))
        assert (state == "running") == (found is not None), written
    assert host_mod.locate_host(env) is None and mp.presence(env, path=None)[0] == "installed"


def test_the_ports_the_presence_check_tries_are_the_adapters_in_the_same_order(tmp_path: Path) -> None:
    from raven.acp.mirasim import host as host_mod
    from raven.agent.subagent import mirasim_presets as mp

    assert mp.SERVE_PORT == host_mod.SERVE_PORT
    env = {"MIRASIM_HOME": str(tmp_path)}
    assert mp.token_ports(env) == host_mod.token_ports(env) == []
    run = tmp_path / "run"
    run.mkdir()
    for port, token in (
        (36925, "old"),
        (4939, "serve"),
        (4940, "moved"),
        (mp.DESKTOP_PORT, "desk"),
        (3000, "dev"),
        (4100, " "),
    ):
        mp.token_file(env, port).write_text(f"{token}\n", encoding="utf-8")
    for other in ("local-x.token", "local-0.token", "local-70000.token", "space-api.env"):
        (run / other).write_text("x\n", encoding="utf-8")
    assert mp.token_ports(env) == host_mod.token_ports(env) == [mp.DESKTOP_PORT, 4939, 3000, 4940, 36925]


@pytest.fixture
def nowhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A Mira home, a PATH and a remote root with nothing of Mira in them."""
    from raven.agent.subagent import mirasim_presets as mp

    listening = mp._listening  # the real one, for the test that is about it
    monkeypatch.setattr(mp, "remote_root", lambda: tmp_path / "no-remote")
    monkeypatch.setattr(mp, "_listening", lambda port: False)
    (tmp_path / "bin").mkdir()
    return {"env": {"MIRASIM_HOME": str(tmp_path / "mirasim")}, "path": str(tmp_path / "bin"), "listening": listening}


def test_with_nothing_of_mirasim_here_it_is_absent(nowhere: dict[str, Any]) -> None:
    from raven.agent.subagent.mirasim_presets import presence

    assert presence(nowhere["env"], path=nowhere["path"]) == ("absent", "")


def test_the_launcher_under_mirasims_home_or_on_the_path_means_installed_but_no_host(
    tmp_path: Path, nowhere: dict[str, Any]
) -> None:
    """Mira writes `bin/mirasim` under its home and puts that directory on no PATH; an owner may."""
    from raven.agent.subagent.mirasim_presets import LAUNCHER, presence

    launcher = Path(nowhere["env"]["MIRASIM_HOME"]).joinpath(*LAUNCHER)
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    assert presence(nowhere["env"], path=nowhere["path"]) == ("installed", str(launcher))

    launcher.unlink()
    # `shutil.which` on Windows finds a command only under a PATHEXT extension; elsewhere, an executable bit.
    on_path = tmp_path / "bin" / ("mirasim.cmd" if sys.platform == "win32" else "mirasim")
    on_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    on_path.chmod(0o755)
    state, where = presence(nowhere["env"], path=nowhere["path"])
    assert state == "installed" and str(Path(where)).lower() == str(on_path).lower()


@pytest.mark.parametrize("name", ["mirasim.cmd", "mirasim.exe"])
def test_a_launcher_with_the_extension_a_windows_command_carries_is_found(nowhere: dict[str, Any], name: str) -> None:
    from raven.agent.subagent.mirasim_presets import LAUNCHER, presence

    launcher = Path(nowhere["env"]["MIRASIM_HOME"]).joinpath(*LAUNCHER).with_name(name)
    launcher.parent.mkdir(parents=True)
    launcher.write_bytes(b"")
    assert presence(nowhere["env"], path=nowhere["path"]) == ("installed", str(launcher))


def test_a_token_file_counts_as_a_host_only_while_something_listens_and_holds_a_token(
    nowhere: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A killed host leaves its token file behind (measured against 0.0.571); a stopped one removes it."""
    from raven.agent.subagent import mirasim_presets as mp

    mp.token_file(nowhere["env"]).parent.mkdir(parents=True)
    mp.token_file(nowhere["env"]).write_text("desk\n", encoding="utf-8")
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("installed", nowhere["env"]["MIRASIM_HOME"])

    monkeypatch.setattr(mp, "_listening", lambda port: port == mp.DESKTOP_PORT)
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("running", f"127.0.0.1:{mp.DESKTOP_PORT}")
    # A blank file is no token to the adapter (`port_token`), so what listens behind it is not its host.
    mp.token_file(nowhere["env"]).write_text("  \n", encoding="utf-8")
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("installed", nowhere["env"]["MIRASIM_HOME"])


def test_a_host_on_any_port_a_token_file_names_is_running(
    nowhere: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`mirasim serve` listens on 4939, or on the next port when that one is taken; neither is the desktop app's."""
    from raven.agent.subagent import mirasim_presets as mp

    mp.token_file(nowhere["env"], 36925).parent.mkdir(parents=True)
    mp.token_file(nowhere["env"], 36925).write_text("old\n", encoding="utf-8")
    mp.token_file(nowhere["env"], mp.SERVE_PORT).write_text("killed\n", encoding="utf-8")
    mp.token_file(nowhere["env"], 4940).write_text("moved\n", encoding="utf-8")
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("installed", nowhere["env"]["MIRASIM_HOME"])
    monkeypatch.setattr(mp, "_listening", lambda port: port == 4940)
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("running", "127.0.0.1:4940")


def test_a_listener_on_the_desktop_port_with_no_token_file_is_not_a_host(
    nowhere: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anything may hold the port; the token file is what makes it Mira's, as the adapter reads it."""
    from raven.agent.subagent import mirasim_presets as mp

    monkeypatch.setattr(mp, "_listening", lambda port: True)
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("absent", "")


def test_listening_is_read_off_the_loopback_port_itself(
    nowhere: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    from raven.agent.subagent import mirasim_presets as mp

    monkeypatch.setattr(mp, "_listening", nowhere["listening"])  # the real one is under test here
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        monkeypatch.setattr(mp, "DESKTOP_PORT", port)  # before the token file is named after it
        mp.token_file(nowhere["env"]).parent.mkdir(parents=True)
        mp.token_file(nowhere["env"]).write_text("desk\n", encoding="utf-8")
        assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("running", f"127.0.0.1:{port}")
    assert mp.presence(nowhere["env"], path=nowhere["path"])[0] == "installed"


def test_a_host_named_in_the_environment_is_running_whatever_the_files_say(nowhere: dict[str, Any]) -> None:
    from raven.agent.subagent.mirasim_presets import HOST_ENV, presence

    env = {**nowhere["env"], HOST_ENV: "4971"}
    assert presence(env, path=nowhere["path"]) == ("running", f"the host named in {HOST_ENV}")


@pytest.fixture
def remote_root(nowhere: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Path:
    """A `~/.mirasim-remote` of its own, short enough to bind a socket under (macOS caps the path at 104)."""
    import shutil
    import tempfile

    from raven.agent.subagent import mirasim_presets as mp

    root = Path(tempfile.mkdtemp(prefix="mrs-", dir="/tmp" if os.path.isdir("/tmp") else None))
    monkeypatch.setattr(mp, "remote_root", lambda: root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _remote_layout(root: Path, *, version: str = "0.0.587") -> Path:
    """What the desktop client leaves on a machine it delivered a server to, with the server stopped."""
    from raven.agent.subagent.mirasim_presets import REMOTE_SERVERS, REMOTE_START

    (root.joinpath(*REMOTE_SERVERS) / version).mkdir(parents=True)
    start = root.joinpath(*REMOTE_START)
    start.parent.mkdir(parents=True)
    start.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (root / "run").mkdir()
    return start


def test_a_server_mirasim_installed_over_ssh_and_stopped_is_installed_not_absent(
    nowhere: dict[str, Any], remote_root: Path
) -> None:
    """Its clean stop removes the socket, the pid and the version; the install stays, and the row must not
    send this owner to the desktop app's download page."""
    from raven.agent.subagent import mirasim_presets as mp

    start = _remote_layout(remote_root)
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("installed", str(start))
    start.unlink()  # a delivered version with no current server picked yet
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("installed", str(remote_root / "servers"))


@pytest.mark.skipif(sys.platform == "win32", reason="a unix socket")
def test_the_socket_of_a_server_run_over_ssh_is_a_host_only_while_it_answers(
    nowhere: dict[str, Any], remote_root: Path
) -> None:
    """A server that was killed, or whose machine rebooted, leaves `run/server.sock` on disk: Mira's own
    start script removes it before every start, and so do not read the file as a host."""
    import socket

    from raven.agent.subagent import mirasim_presets as mp

    _remote_layout(remote_root)
    sock_path = mp.remote_socket()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(sock_path))
        server.listen(1)
        assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("running", str(sock_path))
    assert sock_path.exists(), "closing the listener leaves the file, as a killed server does"
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("installed", str(remote_root / "current" / "start.sh"))
    # Only what the dead server left: still an install, never a host.
    (remote_root / "current" / "start.sh").unlink()
    (remote_root / "servers" / "0.0.587").rmdir()
    assert mp.presence(nowhere["env"], path=nowhere["path"]) == ("installed", str(remote_root))


def test_which_rows_get_ravens_interpreter_is_declared_not_inferred_from_the_command() -> None:
    """A command that happens to spell a placeholder does not make its row a bundled shim."""
    from raven.agent.subagent.presets import _launchable

    shaped = {"preset": "codex", "command": "{PYTHON} -P -m example"}
    assert _launchable(shaped) == shaped

    bundled = {"preset": "mirasim_claude", "command": "{PYTHON} -P -m example"}
    expanded = _launchable(bundled)["command"]
    assert "{PYTHON}" not in expanded and expanded.endswith(" -P -m example")


# -- the roster comes from Mira's ui-cli --port <port> clis ------------------


def test_clis_output_becomes_the_mira_roster() -> None:
    from raven.agent.subagent import mirasim_presets as mp

    rows = mp._parse_clis(
        json.dumps(
            [
                {"id": "claude", "label": "Claude Code", "installed": True},
                {"id": "acp-raven-code", "label": "Raven-Code", "installed": False},
                {"id": "echo", "label": "Echo", "installed": True},
                {"id": "Bad Id", "label": "bad"},
                {"id": "claude", "label": "Duplicate"},
                "not-a-row",
            ]
        )
    )
    assert rows == (
        mp.MiraAgent("claude", "Claude Code", True),
        mp.MiraAgent("acp-raven-code", "Raven-Code", False),
    )
    assert mp._parse_clis("not json") is None
    assert mp._parse_clis(json.dumps({"id": "claude"})) is None


def test_the_echo_stub_mira_lists_is_not_a_delegable_agent() -> None:
    from raven.agent.subagent import mirasim_presets as mp

    assert mp._parse_clis(json.dumps([{"id": "echo", "label": "Echo", "installed": True}])) == ()


def test_a_mira_agent_row_uses_the_hosts_label_and_known_description(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    monkeypatch.setattr(
        mp,
        "_SNAPSHOT",
        (mp.MiraAgent("claude", "Claude Code", True), mp.MiraAgent("acme", "Acme Agent")),
    )
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", time.monotonic())
    rows = mp.mirasim_rows()
    assert set(rows) == {"mirasim_claude", "mirasim_acme"}
    assert rows["mirasim_claude"]["name"] == "Claude Code-Mira"
    assert rows["mirasim_claude"]["description"] == "Anthropic's agentic coding tool, run through Mira."
    assert rows["mirasim_acme"]["name"] == "Acme Agent-Mira"
    assert rows["mirasim_acme"]["description"] == "Acme Agent, a coding agent run through Mira."
    assert rows["mirasim_acme"]["command"] == "{PYTHON} -P -m raven.acp.mirasim --agent acme"
    assert mp.mirasim_row("mirasim_acme") == rows["mirasim_acme"]
    assert mp.mirasim_row("mirasim_missing") is None
    assert mp.mirasim_row("claude_code") is None


def test_dynamic_mira_presets_participate_in_selector_resolution() -> None:
    from raven.agent.subagent.presets import preset_key_for, preset_row_for

    assert preset_key_for("Claude Code-Mira") == "mirasim_claude"
    assert preset_key_for("mirasim_acme") == "mirasim_acme"
    assert preset_row_for("mirasim_claude") is not None
    assert preset_row_for(None) is None


def test_a_stored_mira_row_accepts_an_agent_id_the_host_did_not_list() -> None:
    from raven.config.schema import ThirdPartyAcpSubagentConfig

    row = {
        "name": "Acme-Mira",
        "preset": "mirasim_acme",
        "command": f"{sys.executable} -P -m raven.acp.mirasim --agent acme",
    }
    cfg = ThirdPartyAcpSubagentConfig.model_validate(row)
    assert cfg.preset == "mirasim_acme"


def test_the_roster_reads_ui_cli_clis_from_the_running_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp
    from raven.agent.subagent.backends import env as backends_env

    env = {"PATH": "/login/bin", "MIRASIM_HOME": "/mirasim", "RAVEN_MIRASIM_HOST": "127.0.0.1:4939"}
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: env)
    monkeypatch.setattr(
        mp.shutil,
        "which",
        lambda exe, path=None: "/usr/bin/mirasim" if exe == "mirasim" and path == "/login/bin" else None,
    )
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        calls.append((argv, env))
        return 0, json.dumps([{"id": "claude", "label": "Claude Code", "installed": True}]), ""

    monkeypatch.setattr(mp, "_run_cli", fake_run)
    assert mp._fetch_agents() == (mp.MiraAgent("claude", "Claude Code", True),)
    assert calls[0][0] == ["/usr/bin/mirasim", "ui-cli", "--port", "4939", "clis"]
    assert calls[0][1] == env


def test_the_roster_reads_a_unix_socket_host_through_the_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.agent.subagent import mirasim_presets as mp
    from raven.agent.subagent.backends import env as backends_env

    env = {
        "PATH": "/login/bin",
        "MIRASIM_HOME": str(tmp_path / "mirasim"),
        "RAVEN_MIRASIM_HOST": f"unix:{tmp_path / 'host.sock'}",
    }
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: env)
    monkeypatch.setattr(
        mp, "_mirasim_cli", lambda env, path: (_ for _ in ()).throw(AssertionError("ui-cli cannot address a socket"))
    )
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        calls.append((argv, env))
        return 0, json.dumps([{"id": "claude", "label": "Claude Code", "installed": True}, {"id": "echo"}]), ""

    monkeypatch.setattr(mp, "_run_cli", fake_run)
    assert mp._fetch_agents() == (mp.MiraAgent("claude", "Claude Code", True),)
    assert calls[0][0][-4:] == ["-P", "-m", "raven.acp.mirasim", "--clis"]
    assert calls[0][1] == env


def test_the_roster_falls_back_to_the_known_agents_when_the_socket_roster_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.agent.subagent import mirasim_presets as mp
    from raven.agent.subagent.backends import env as backends_env

    env = {"PATH": "/login/bin", "RAVEN_MIRASIM_HOST": f"unix:{tmp_path / 'host.sock'}"}
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: env)
    monkeypatch.setattr(mp, "_mirasim_cli", lambda env, path: None)
    monkeypatch.setattr(mp, "_run_cli", lambda argv, env: (1, "", "no host"))
    assert mp._fetch_agents() == mp.MIRASIM_FALLBACK_AGENTS
    assert {"claude", "codex", "qwen", "zcode"} <= {agent.id for agent in mp.MIRASIM_FALLBACK_AGENTS}


@pytest.mark.skipif(sys.platform == "win32", reason="a unix socket")
def test_the_roster_reads_the_remote_host_socket_when_no_port_is_running(
    nowhere: dict[str, Any], remote_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    from raven.agent.subagent import mirasim_presets as mp
    from raven.agent.subagent.backends import env as backends_env

    sock_path = mp.remote_socket()
    sock_path.parent.mkdir(parents=True)
    env = nowhere["env"]
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: env)
    monkeypatch.setattr(mp, "_mirasim_cli", lambda env, path: None)
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        calls.append((argv, env))
        return 0, json.dumps([{"id": "qwen", "label": "Qwen Code", "installed": True}]), ""

    monkeypatch.setattr(mp, "_run_cli", fake_run)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(sock_path))
        server.listen(1)
        assert mp._fetch_agents() == (mp.MiraAgent("qwen", "Qwen Code", True),)
    assert calls and calls[0][0][-4:] == ["-P", "-m", "raven.acp.mirasim", "--clis"]


def test_the_mirasim_cli_falls_back_to_the_launcher_under_miras_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    monkeypatch.setattr(mp.shutil, "which", lambda exe, path=None: None)
    home = tmp_path / "mirasim"
    launcher = home.joinpath(*mp.LAUNCHER)
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    assert mp._mirasim_cli({"MIRASIM_HOME": str(home)}, None) == str(launcher)
    assert mp._mirasim_cli({"MIRASIM_HOME": str(tmp_path / "missing")}, None) is None


def test_the_ui_cli_port_comes_from_the_named_host_or_the_listening_token_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    assert mp._cli_port({"RAVEN_MIRASIM_HOST": "4939"}) == 4939
    assert mp._cli_port({"RAVEN_MIRASIM_HOST": "127.0.0.1:4939"}) == 4939
    assert mp._cli_port({"RAVEN_MIRASIM_HOST": "unix:/tmp/s.sock"}) is None
    assert mp._cli_port({"RAVEN_MIRASIM_HOST": "nope"}) is None
    env = {"MIRASIM_HOME": str(tmp_path)}
    monkeypatch.setattr(mp, "_listening", lambda port: port == 4939)
    mp.token_file(env, 4939).parent.mkdir(parents=True)
    mp.token_file(env, 4939).write_text("tok\n", encoding="utf-8")
    assert mp._cli_port(env) == 4939
    assert mp._cli_port({"MIRASIM_HOME": str(tmp_path / "empty")}) is None


def test_a_roster_read_that_cannot_reach_mira_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp
    from raven.agent.subagent.backends import env as backends_env

    monkeypatch.setattr(mp, "remote_root", lambda: tmp_path / "no-remote")
    monkeypatch.setattr(mp, "mirasim_home", lambda env: tmp_path / "mirasim")
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: {"PATH": "/login/bin"})
    monkeypatch.setattr(mp, "_mirasim_cli", lambda env, path: None)
    assert mp._fetch_agents() is None
    monkeypatch.setattr(mp, "_mirasim_cli", lambda env, path: "/usr/bin/mirasim")
    monkeypatch.setattr(mp, "_cli_port", lambda env: None)
    assert mp._fetch_agents() is None
    monkeypatch.setattr(mp, "_cli_port", lambda env: 4939)
    monkeypatch.setattr(
        mp,
        "_run_cli",
        lambda argv, env: (_ for _ in ()).throw(OSError("cannot start")),
    )
    assert mp._fetch_agents() is None
    monkeypatch.setattr(mp, "_run_cli", lambda argv, env: None)
    assert mp._fetch_agents() is None
    monkeypatch.setattr(mp, "_run_cli", lambda argv, env: (1, "", "no host"))
    assert mp._fetch_agents() is None
    monkeypatch.setattr(mp, "_run_cli", lambda argv, env: (0, "not json", ""))
    assert mp._fetch_agents() is None
    monkeypatch.setattr(
        backends_env,
        "login_shell_env",
        lambda: (_ for _ in ()).throw(RuntimeError("shell failed")),
    )
    assert mp._fetch_agents() is None


def test_run_cli_redirects_output_to_files_and_kills_the_tree_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    class _Proc:
        pid = 4321

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            self.argv = argv
            self.kwargs = kwargs
            self.returncode: int | None = None
            self.communicate_called = False
            self.waits: list[float | None] = []

        def wait(self, timeout: float | None = None) -> int:
            self.waits.append(timeout)
            if len(self.waits) == 1:
                raise mp.subprocess.TimeoutExpired(self.argv, timeout)
            self.returncode = -9
            return self.returncode

        def poll(self) -> int | None:
            return self.returncode

        def kill(self) -> None:
            self.returncode = -9

        def communicate(self, *args: Any, **kwargs: Any) -> Any:
            self.communicate_called = True
            raise AssertionError("pipe capture would block on a descendant")

    created: list[_Proc] = []
    killed: list[tuple[_Proc, bool]] = []

    def fake_popen(argv: list[str], **kwargs: Any) -> _Proc:
        proc = _Proc(argv, **kwargs)
        created.append(proc)
        return proc

    monkeypatch.setattr(mp.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(mp, "_kill_process_tree", lambda proc, *, windows: killed.append((proc, windows)))
    monkeypatch.setattr(mp, "CLIS_TIMEOUT_S", 0.01)
    monkeypatch.setattr(mp, "_TASKKILL_TIMEOUT_S", 0.01)

    assert mp._run_cli(["mirasim"], {"PATH": "/bin"}) is None
    proc = created[0]
    assert not proc.communicate_called
    assert proc.kwargs["stdout"] not in (None, mp.subprocess.PIPE, mp.subprocess.DEVNULL)
    assert proc.kwargs["stderr"] not in (None, mp.subprocess.PIPE, mp.subprocess.DEVNULL)
    assert killed == [(proc, os.name == "nt")]


def test_run_cli_reads_redirected_output(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    class _Proc:
        pid = 4321

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.returncode: int | None = None

        def wait(self, timeout: float | None = None) -> int:
            self.kwargs["stdout"].write(b"[]")
            self.kwargs["stderr"].write(b"note")
            self.returncode = 0
            return 0

    monkeypatch.setattr(mp.subprocess, "Popen", lambda argv, **kwargs: _Proc(argv, **kwargs))
    assert mp._run_cli(["mirasim"], {"PATH": "/bin"}) == (0, "[]", "note")


def test_windows_timeout_kills_the_launcher_tree_with_taskkill(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    class _Proc:
        pid = 4321
        returncode: int | None = None
        killed = False

        def poll(self) -> int | None:
            return self.returncode

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

    calls: list[tuple[list[str], dict[str, Any]]] = []
    proc = _Proc()
    monkeypatch.setattr(mp.shutil, "which", lambda name: "taskkill.exe" if name == "taskkill" else None)

    def fake_taskkill(argv: list[str], **kwargs: Any) -> None:
        calls.append((argv, kwargs))
        proc.returncode = -9

    monkeypatch.setattr(mp.subprocess, "run", fake_taskkill)
    mp._kill_process_tree(proc, windows=True)

    assert calls[0][0] == ["taskkill.exe", "/T", "/F", "/PID", "4321"]
    assert calls[0][1].get("creationflags") == getattr(mp.subprocess, "CREATE_NO_WINDOW", 0)
    assert not proc.killed


def test_windows_timeout_falls_back_when_taskkill_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    class _Proc:
        pid = 4321
        returncode: int | None = None
        killed = False

        def poll(self) -> int | None:
            return self.returncode

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

    proc = _Proc()
    monkeypatch.setattr(mp.shutil, "which", lambda name: None)
    mp._kill_process_tree(proc, windows=True)

    assert proc.killed


def test_a_fresh_roster_is_returned_without_asking_mira(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    seeded = (mp.MiraAgent("claude", "Claude Code"),)
    now = time.monotonic()
    monkeypatch.setattr(mp, "_SNAPSHOT", seeded)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", now)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", now)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(
        mp,
        "_fetch_agents",
        lambda: (_ for _ in ()).throw(AssertionError("a fresh roster must not be refetched")),
    )
    assert mp.mira_agents() == seeded
    assert mp.refresh_agents() == seeded


def test_a_stale_roster_is_served_while_a_background_refresh_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    old = (mp.MiraAgent("claude", "Claude Code"),)
    new = (mp.MiraAgent("claude", "Claude Code"), mp.MiraAgent("kimi", "Kimi Code"))
    started = threading.Event()
    release = threading.Event()

    def fake_fetch() -> tuple[Any, ...]:
        started.set()
        release.wait(5)
        return new

    monkeypatch.setattr(mp, "_SNAPSHOT", old)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", time.monotonic() - mp.AGENTS_TTL_S - 1)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", fake_fetch)
    assert mp.mira_agents() == old
    assert started.wait(2)
    thread = mp._REFRESH_THREAD
    assert thread is not None
    release.set()
    thread.join(2)
    assert mp.mira_agents() == new


def test_a_failed_refresh_keeps_the_previous_roster_and_waits_before_retrying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    old = (mp.MiraAgent("claude", "Claude Code"),)
    calls: list[int] = []

    def fake_fetch() -> None:
        calls.append(1)
        return None

    monkeypatch.setattr(mp, "_SNAPSHOT", old)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", time.monotonic() - mp.AGENTS_TTL_S - 1)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", fake_fetch)
    assert mp.refresh_agents(force=True) == old
    assert calls == [1]
    assert mp.refresh_agents() == old
    assert calls == [1]


def test_a_refresh_worker_keeps_the_snapshot_when_the_read_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    old = (mp.MiraAgent("claude", "Claude Code"),)
    monkeypatch.setattr(mp, "_SNAPSHOT", old)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", 0.0)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert mp.refresh_agents(force=True) == old


async def test_ensure_agents_serves_a_stale_roster_while_refreshing_in_background(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    old = (mp.MiraAgent("claude", "Claude Code"),)
    new = (mp.MiraAgent("claude", "Claude Code"), mp.MiraAgent("kimi", "Kimi Code"))
    monkeypatch.setattr(mp, "_SNAPSHOT", old)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", time.monotonic() - mp.AGENTS_TTL_S - 1)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", lambda: new)
    assert await mp.ensure_agents() == old
    thread = mp._REFRESH_THREAD
    assert thread is not None
    thread.join(2)
    assert await mp.ensure_agents() == new


async def test_ensure_agents_force_rereads_a_fresh_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    old = (mp.MiraAgent("claude", "Claude Code"),)
    new = (mp.MiraAgent("codex", "Codex"),)
    now = time.monotonic()
    monkeypatch.setattr(mp, "_SNAPSHOT", old)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", now)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", now)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", lambda: new)
    assert await mp.ensure_agents() == old
    assert await mp.ensure_agents(force=True) == new


async def test_ensure_agents_returns_the_old_roster_while_a_failed_read_is_gated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    monkeypatch.setattr(mp, "_SNAPSHOT", None)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", 0.0)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", time.monotonic())
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", lambda: (_ for _ in ()).throw(AssertionError("must not retry")))
    assert await mp.ensure_agents() == ()


async def test_ensure_agents_returns_a_stale_roster_without_waiting_for_a_hung_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    old = (mp.MiraAgent("claude", "Claude Code"),)
    started = threading.Event()
    release = threading.Event()
    worker: list[threading.Thread] = []

    def fake_fetch() -> tuple[mp.MiraAgent, ...]:
        worker.append(threading.current_thread())
        started.set()
        release.wait()
        return (mp.MiraAgent("kimi", "Kimi Code"),)

    monkeypatch.setattr(mp, "_SNAPSHOT", old)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", time.monotonic() - mp.AGENTS_TTL_S - 1)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", fake_fetch)

    try:
        assert await mp.ensure_agents() == old
        assert started.wait(30)
        assert mp._REFRESH_THREAD is not None and mp._REFRESH_THREAD.is_alive()
    finally:
        release.set()
        if worker:
            worker[0].join(5)


async def test_ensure_agents_bounds_the_first_refresh_when_no_snapshot_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    started = threading.Event()
    release = threading.Event()
    worker: list[threading.Thread] = []

    def fake_fetch() -> tuple[mp.MiraAgent, ...]:
        worker.append(threading.current_thread())
        started.set()
        release.wait()
        return (mp.MiraAgent("kimi", "Kimi Code"),)

    monkeypatch.setattr(mp, "_SNAPSHOT", None)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", 0.0)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", fake_fetch)
    monkeypatch.setattr(mp, "ENSURE_JOIN_TIMEOUT_S", 0.05)

    try:
        assert await mp.ensure_agents() == ()
        assert mp._REFRESH_THREAD is None
        assert started.wait(30)
    finally:
        release.set()
        if worker:
            worker[0].join(5)


def test_a_slow_failed_refresh_backs_off_from_when_it_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    old = (mp.MiraAgent("claude", "Claude Code"),)
    calls: list[int] = []
    finished: list[float] = []

    def slow_failure() -> None:
        calls.append(1)
        time.sleep(0.55)
        finished.append(time.monotonic())
        return None

    monkeypatch.setattr(mp, "AGENTS_RETRY_S", 0.5)
    monkeypatch.setattr(mp, "_SNAPSHOT", old)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", time.monotonic() - mp.AGENTS_TTL_S - 1)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", slow_failure)

    assert mp.mira_agents() == old
    thread = mp._REFRESH_THREAD
    assert thread is not None
    thread.join(2)
    assert calls == [1]
    assert mp._ATTEMPT_AT >= finished[0]
    assert mp.refresh_agents() == old
    assert calls == [1]


def test_ensure_agents_sync_reads_the_first_roster(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    new = (mp.MiraAgent("codex", "Codex"),)
    monkeypatch.setattr(mp, "_SNAPSHOT", None)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", 0.0)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", lambda: new)
    assert mp.ensure_agents_sync() == new


def test_refresh_agents_bounds_a_hung_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    old = (mp.MiraAgent("claude", "Claude Code"),)
    started = threading.Event()
    release = threading.Event()
    worker: list[threading.Thread] = []

    def fake_fetch() -> tuple[mp.MiraAgent, ...]:
        worker.append(threading.current_thread())
        started.set()
        release.wait()
        return (mp.MiraAgent("kimi", "Kimi Code"),)

    monkeypatch.setattr(mp, "_SNAPSHOT", old)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", time.monotonic() - mp.AGENTS_TTL_S - 1)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    monkeypatch.setattr(mp, "_fetch_agents", fake_fetch)
    monkeypatch.setattr(mp, "REFRESH_JOIN_TIMEOUT_S", 0.05)

    try:
        assert mp.refresh_agents() == old
        assert mp._REFRESH_THREAD is None
        assert started.wait(30)
    finally:
        release.set()
        if worker:
            worker[0].join(5)


def test_a_second_refresh_worker_does_not_block_on_a_hung_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.agent.subagent import mirasim_presets as mp

    class _BusyLock:
        entered = False

        def acquire(self, blocking: bool = True) -> bool:
            return False

        def release(self) -> None:
            raise AssertionError("a busy fetch lock must not be released")

        def __enter__(self) -> _BusyLock:
            self.entered = True
            return self

        def __exit__(self, *args: object) -> bool:
            return False

    busy = _BusyLock()
    fetched: list[bool] = []
    monkeypatch.setattr(mp, "_FETCH_LOCK", busy)
    monkeypatch.setattr(mp, "_fetch_agents", lambda: fetched.append(True) or None)
    mp._refresh_worker()

    assert not busy.entered
    assert fetched == []
