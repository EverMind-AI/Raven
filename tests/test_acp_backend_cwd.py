"""The workspace handed to the acp backend is the cwd every session gets.

The host resolves a turn's working directory (spawn captures workdir.current(),
direct chat passes the session workdir, DAG nodes read workdir.current() too)
and hands it to the backend as `workspace`; the backend must carry exactly that
into session/new AND session/load - the agent-side gate and workdir binding key
off it. The entry-level `cwd` field stays the operator override.

One exception: a workspace that contains the Raven data root is a directory the
engine's workdir gate refuses, so the local branch opens the session in a
fallback under the data root instead. The last tests pin that move, the gate it
answers, and the per-lane scope that keeps two dispatches of one agent out of
each other's files.
"""

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from raven.acp_client.acp_agent import AcpAgentBackend, _reachable_session_cwd
from raven.agent.workdir import validate_override
from tests._home import point_home


class _FakeClient:
    def __init__(self):
        self.requests: list[tuple[str, dict]] = []

    async def request(self, method: str, params: dict, timeout: float = 0) -> Any:
        self.requests.append((method, params))
        if method == "session/new":
            return {"sessionId": "acp:fresh"}
        return {}


class _FakeRegistry:
    def __init__(self, known: str | None):
        self._known = known
        self.unbound: list[tuple] = []

    async def lookup(self, *a, **k):
        return self._known

    async def unbind(self, *a):
        self.unbound.append(a)


class _Snapshot:
    def __init__(self, resume: bool, load: bool):
        self.can_resume = resume
        self.can_load = load


def _backend(snapshot=None) -> AcpAgentBackend:
    return AcpAgentBackend(
        name="Raven-Code",
        command="ignored --acp",
        snapshot=snapshot,
        registry=_FakeRegistry(None),
    )


def _settle(workspace, *, agent="Raven-Code", skey="tui:s", handle="h", initialize=None) -> Path:
    return Path(
        _reachable_session_cwd(
            workspace,
            agent,
            {"agentInfo": {"name": "raven"}} if initialize is None else initialize,
            session_key=skey,
            handle=handle,
        )
    )


def test_session_new_carries_the_passed_workspace():
    backend = _backend(snapshot=None)  # no snapshot -> stateless -> always session/new
    client = _FakeClient()
    session_id, resumed = asyncio.run(
        backend._open_session(client, cwd="/work/repo", skey="tui:s", handle="h", budget=5, mcp_servers=[])
    )
    assert (session_id, resumed) == ("acp:fresh", False)
    assert client.requests == [("session/new", {"cwd": "/work/repo", "mcpServers": []})]


def test_session_load_carries_the_passed_workspace_too():
    backend = _backend(snapshot=_Snapshot(resume=True, load=True))
    backend._registry = _FakeRegistry("acp:old")
    client = _FakeClient()
    session_id, resumed = asyncio.run(
        backend._open_session(client, cwd="/work/repo", skey="tui:s", handle="h", budget=5, mcp_servers=[])
    )
    assert (session_id, resumed) == ("acp:old", True)
    assert client.requests == [("session/load", {"sessionId": "acp:old", "cwd": "/work/repo", "mcpServers": []})]


def test_a_workspace_that_contains_the_data_root_gets_a_directory_the_gate_accepts(tmp_path, monkeypatch):
    """Launched from $HOME, every session/new was refused: the engine will not
    let a turn work in an ancestor of the agent home. The fallback moves the
    session under the data root, and the same gate accepts it.

    The home is pointed at the fixture with `point_home` because the scrubber
    reads it from `expanduser("~")`: with only RAVEN_HOME pointed at a temp
    tree, no read in this test reaches the redaction pass at all, and the
    exemption below would hold for the wrong reason.
    """
    home = tmp_path / "home"
    data_root = home / ".raven"
    agent_home = data_root / "subagent_sessions" / "raven-code" / "acp"
    agent_home.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    with pytest.raises(ValueError, match="must not contain the agent home"):
        validate_override(home, agent_home)

    fallback = _settle(home)

    assert fallback.parent == data_root / "tmp" / "subagents"
    assert fallback.name.startswith("raven-code-")
    assert fallback.is_dir()
    assert validate_override(fallback, agent_home) == fallback

    from raven.config.held_secrets import scrub_tool_output

    source = 'api_key = "placeholder-for-tests"\n'
    generated = fallback / "example.py"
    generated.write_text(source, encoding="utf-8")
    assert scrub_tool_output({"path": str(generated)}, generated.read_text(encoding="utf-8")) == source

    neighbour = data_root / "bridge" / "example.py"
    neighbour.parent.mkdir()
    neighbour.write_text(source, encoding="utf-8")
    assert scrub_tool_output({"path": str(neighbour)}, neighbour.read_text(encoding="utf-8")) != source


def test_an_ordinary_workspace_is_left_alone(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    data_root.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, tmp_path / "home")

    assert _settle(work) == work
    assert not (data_root / "tmp" / "subagents").exists(), "nothing made for a workspace the gate accepts"


def test_a_workspace_the_gate_accepts_keeps_it_even_though_it_holds_the_data_root(tmp_path, monkeypatch):
    """The move answers the gate, so a workspace the gate accepts keeps its turn.

    ``agents.defaults.workspace`` points this host's engine home outside the
    data root. From ``$HOME`` the gate then takes the caller's directory -- it
    is neither the engine home, nor an ancestor of it, nor inside its trees --
    and the engine opens the session there. The containment test this replaced
    moved it anyway: a silent redirect of a workspace nothing refused, under a
    reply that said the workspace "contains raven's data directory".
    """
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    engine_home = tmp_path / "srv" / "engine"
    engine_home.mkdir(parents=True)
    (data_root / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(engine_home)}}}), encoding="utf-8"
    )
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    from raven.config.loader import load_config

    assert load_config().workspace_path == engine_home
    assert validate_override(home, load_config().workspace_path) == home.resolve()

    assert _settle(home) == home
    assert not (data_root / "tmp" / "subagents").exists(), "the gate accepts it, so nothing is made or moved"


def test_a_relocated_data_root_outside_the_workspace_does_not_move_it(tmp_path, monkeypatch):
    """The predicate is the resolved data root, not $HOME: a RAVEN_HOME kept
    elsewhere leaves an ordinary workspace untouched."""
    data_root = tmp_path / "elsewhere" / "raven"
    data_root.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, tmp_path / "home")

    assert _settle(work) == work


def test_a_fallback_that_cannot_be_made_keeps_the_caller_workspace(tmp_path, monkeypatch):
    """A fallback that cannot be created must not fail the dispatch here: the
    handshake refuses the caller's directory and says why."""
    home = tmp_path / "home"
    data_root = home / ".raven"
    home.mkdir()
    data_root.mkdir()
    (data_root / "tmp").write_text("not a directory\n", encoding="utf-8")
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    assert _settle(home) == home


def test_a_third_party_engine_keeps_the_caller_workspace(tmp_path, monkeypatch):
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    assert _settle(home, initialize={"agentInfo": {"name": "claude-code"}}) == home
    assert not (data_root / "tmp").exists()


def test_two_lanes_of_one_agent_get_directories_of_their_own(tmp_path, monkeypatch):
    """A bare spawn's handle is its task id and a DAG node's is its own id, so
    two concurrent dispatches name different lanes. Sharing one directory let
    each turn's per-turn checkpoint see the other's files.

    The identity is stable, so a resumed instance finds what it wrote."""
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    first = _settle(home, handle="task-a")
    second = _settle(home, handle="task-b")

    assert first != second
    assert first.parent == second.parent == data_root / "tmp" / "subagents"

    (first / "kept.py").write_text("x = 1\n", encoding="utf-8")
    assert _settle(home, handle="task-a") == first
    assert (first / "kept.py").read_text(encoding="utf-8") == "x = 1\n"
    assert _settle(home, skey="tui:other", handle="task-a") != first


def test_two_agents_that_share_a_truncated_name_keep_their_own_directories(tmp_path, monkeypatch):
    """The readable part of the name is cut at 40 characters, so two agents
    can share it. The digest is what tells their lanes apart.

    The handle is a name the caller picks, so two agents can be handed the
    same one; without the agent in the identity the two lanes shared a
    directory, and each turn's per-turn checkpoint could see the other's
    files.
    """
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    shared = "a" * 40
    first = _settle(home, agent=f"{shared}-one", handle="same")
    second = _settle(home, agent=f"{shared}-two", handle="same")

    assert first != second
    assert first.parent == second.parent == data_root / "tmp" / "subagents"


def test_two_spellings_of_one_agent_land_in_one_directory(tmp_path, monkeypatch):
    """The registry keys on the canonical name, so the directory does too.

    Two spellings of one agent that reached two directories would give the
    agent's own files two homes.
    """
    from raven.config.agent_names import GENERIC_AGENT

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    assert _settle(home, agent="raven", handle="x") == _settle(home, agent=GENERIC_AGENT, handle="x")


def test_the_fallback_segment_is_one_bounded_directory_name(tmp_path, monkeypatch):
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    fallback = _settle(home, agent="Raven/Code", handle="x" * 500)

    assert fallback.parent == data_root / "tmp" / "subagents"
    assert fallback.name.startswith("raven_code-")
    assert len(fallback.name) <= 64
    # The digest has to be wide enough that two live lanes do not collide:
    # eight hex characters are 32 bits, and the width should not have to follow
    # the retention cap.
    assert len(fallback.name.rsplit("-", 1)[1]) == 16


def _lane(root: Path, name: str, *, age_seconds: float) -> Path:
    lane = root / name
    lane.mkdir(parents=True)
    (lane / "shadow").mkdir()
    (lane / "shadow" / "HEAD").write_text("ref: refs/heads/lane\n", encoding="utf-8")
    stamp = time.time() - age_seconds
    os.utime(lane, (stamp, stamp))
    return lane


def test_the_lanes_of_finished_dispatches_are_reclaimed(tmp_path, monkeypatch):
    """A bare spawn's handle is a fresh task id, so every dispatch makes a lane,
    and the engine keeps a shadow repository inside it. Left alone the tree
    grows by one repository per dispatch for the life of the installation.

    The cap is a count and the order is last use, so the lanes a conversation
    may still resume are the ones kept.
    """
    from raven.acp_client.acp_agent import _LANES_KEPT

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    root = data_root / "tmp" / "subagents"
    root.mkdir(parents=True)
    stale = [_lane(root, f"raven-code-{i:016x}", age_seconds=7 * 24 * 3600 - i) for i in range(_LANES_KEPT + 8)]

    fresh = _settle(home, handle="task-new")

    assert sorted(p.name for p in root.iterdir()) == sorted(
        [fresh.name] + [lane.name for lane in stale[-(_LANES_KEPT):]]
    ), "the cap keeps the newest, the dispatch's own lane included"
    assert not stale[0].exists()
    assert all(lane.exists() for lane in stale[-4:])


def test_a_lane_written_recently_is_not_reclaimed_under_a_running_dispatch(tmp_path, monkeypatch):
    """Sibling dispatches run at once, and a turn can run for hours. A lane
    touched inside the quiet window can be a working directory somebody is
    still in, so it is held back even when the queue puts it past the cap."""
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _LANES_KEPT

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    root = data_root / "tmp" / "subagents"
    root.mkdir(parents=True)
    ancient = [_lane(root, f"raven-code-{i:016x}", age_seconds=9 * 24 * 3600) for i in range(8)]
    # Older than the cap allows, but each written within the quiet window.
    running = [
        _lane(root, f"raven-code-run-{i:03d}", age_seconds=_LANE_QUIET_SECONDS - 3600 + i)
        for i in range(_LANES_KEPT + 4)
    ]
    assert _LANE_QUIET_SECONDS - 3600 + len(running) < _LANE_QUIET_SECONDS

    _settle(home, handle="task-new")

    assert all(lane.exists() for lane in running), "a lane touched inside the quiet window is still in use"
    assert all((lane / "shadow" / "HEAD").exists() for lane in running)
    assert not any(lane.exists() for lane in ancient), "the finished ones beyond the cap are gone"
    # 32 kept, the dispatch's own lane, and the four the quiet window held back.
    assert len(list(root.iterdir())) == 32 + 1 + 4


def test_the_dispatchs_own_lane_is_never_pruned(tmp_path, monkeypatch):
    """Whatever the queue says, the lane this dispatch is about to open is not a
    candidate: it is the one in use."""
    from raven.acp_client.acp_agent import _prune_lanes

    root = tmp_path / "subagents"
    current = _lane(root, "raven-code-current", age_seconds=30 * 24 * 3600)
    for i in range(3):
        _lane(root, f"raven-code-{i}", age_seconds=30 * 24 * 3600)

    dropped = _prune_lanes(root, current=current, keep=0)

    assert current.exists()
    assert sorted(dropped) == ["raven-code-0", "raven-code-1", "raven-code-2"]
    assert [p.name for p in root.iterdir()] == ["raven-code-current"]
