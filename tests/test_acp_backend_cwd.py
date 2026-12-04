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
import shutil
import subprocess
import sys
import threading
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


def _settle_value(workspace, *, agent="Raven-Code", skey="tui:s", handle="h", initialize=None, env=None, command=None):
    """What the dispatch gets: the directory, plus what the move decided about it."""
    return _reachable_session_cwd(
        workspace,
        agent,
        {"agentInfo": {"name": "raven"}} if initialize is None else initialize,
        session_key=skey,
        handle=handle,
        env=env,
        command=command,
    )


def _settle(
    workspace, *, agent="Raven-Code", skey="tui:s", handle="h", initialize=None, env=None, command=None
) -> Path:
    return Path(
        _settle_value(workspace, agent=agent, skey=skey, handle=handle, initialize=initialize, env=env, command=command)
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


def test_the_child_home_gates_the_move_not_the_hosts(tmp_path, monkeypatch):
    """An ACP row may hand the child another instance's ``RAVEN_HOME``, and the
    child's gate is then the one the session is held to.

    Reproduced at the head before the fix: this host's engine home sits outside
    the caller's workspace, so the host gate accepts ``$HOME`` and nothing is
    moved; the child reads its own config and refuses ``$HOME`` as an ancestor
    of its workspace, so the handshake dies on the original
    ``-32602 cwd is not usable`` -- the very failure the fallback exists to
    prevent.
    """
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    host_engine = tmp_path / "srv" / "host-engine"
    host_engine.mkdir(parents=True)
    (data_root / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(host_engine)}}}), encoding="utf-8"
    )
    child_home = home / ".raven-main"
    child_home.mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    # The host's gate takes the caller's workspace; the child's does not.
    assert validate_override(home, host_engine) == home
    assert _settle(home) == home
    with pytest.raises(ValueError, match="must not contain the agent home"):
        validate_override(home, child_home / "workspace")

    moved = _settle(home, env={"RAVEN_HOME": str(child_home)})

    assert moved.parent == child_home / "tmp" / "subagents", "the lane belongs to the instance that will use it"
    assert validate_override(moved, child_home / "workspace") == moved, "the child's own gate must accept it"
    assert not (data_root / "tmp" / "subagents").exists()


def test_the_child_home_can_accept_a_workspace_the_host_refuses(tmp_path, monkeypatch):
    """The same equivalence read the other way. A child whose engine home is
    outside the caller's workspace opens the caller's directory as given, though
    this host's own gate would have moved it."""
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    child_home = tmp_path / "instances" / "child"
    child_home.mkdir(parents=True)
    child_engine = tmp_path / "srv" / "engine"
    child_engine.mkdir(parents=True)
    (child_home / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(child_engine)}}}), encoding="utf-8"
    )
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    with pytest.raises(ValueError, match="must not contain the agent home"):
        validate_override(home, data_root / "workspace")

    assert _settle(home, env={"RAVEN_HOME": str(child_home)}) == home
    assert not (child_home / "tmp").exists(), "nothing is moved for a workspace the child accepts"


def test_the_childs_config_file_outranks_its_home(tmp_path, monkeypatch):
    """A row launched with ``--config`` reads that file, not the one in
    ``RAVEN_HOME``. The env alone does not name the gate the child answers."""
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    child_home = home / "child"
    child_home.mkdir()
    explicit = tmp_path / "explicit"
    explicit.mkdir()
    engine = tmp_path / "srv"
    engine.mkdir()
    (explicit / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(engine)}}}), encoding="utf-8"
    )
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    assert _settle(home, env={"RAVEN_HOME": str(child_home)}) != home
    assert (
        _settle(home, env={"RAVEN_HOME": str(child_home)}, command=f"raven acp --config {explicit / 'config.json'}")
        == home
    )


def test_a_child_config_that_cannot_be_read_says_the_gate_was_not_checked(tmp_path, monkeypatch):
    """A broken child config leaves the gate unanswered, and the note must not
    claim a refusal that never happened.

    The dispatch keeps the narrower containment test, so the move still
    happens for a workspace holding the data root; what changes is the reason
    the reader is given."""
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    (data_root / "config.json").mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    from raven.acp_client.acp_agent import _workspace_note

    lane = _settle_value(home, handle="task-a")

    assert Path(lane).parent == data_root / "tmp" / "subagents", "the containment test still moves it"
    assert lane.gate == "unchecked"
    note = _workspace_note(home, lane, None)
    assert note is not None
    assert "could not be checked" in note
    assert "will not let a session work in" not in note
    assert str(data_root) not in note


def test_an_unchecked_gate_still_keeps_a_workspace_outside_the_data_root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    (data_root / "config.json").mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    assert _settle(work) == work
    assert not (data_root / "tmp").exists()


def test_the_gate_answers_nothing_when_the_engine_cannot_be_asked(monkeypatch):
    """``_gate_accepts`` separates "the engine refuses" from "the engine could
    not be asked": only the first is a boolean, and the second must not be
    spent as one."""
    from raven.acp_client import acp_agent

    def unreadable(*args, **kwargs):
        raise RuntimeError("the config could not be read")

    monkeypatch.setattr("raven.agent.workdir.validate_override", unreadable)

    assert acp_agent._gate_accepts(Path("/work"), Path("/engine")) is None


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


def test_finished_lanes_beyond_the_cap_are_reclaimed_oldest_first(tmp_path, monkeypatch):
    """A long-lived host never restarts, so its finished lanes would pile up
    forever; the reviewer measured 301 lanes after 300 dispatches.

    The cap counts lanes whose owner is dead, oldest first, and applies inside
    the quiet window too -- that window governs an uncongested tree, not a tree
    that has outgrown its bound.
    """
    from raven.acp_client.acp_agent import _prune_lanes

    monkeypatch.setenv("RAVEN_SUBAGENT_LANES_MAX", "2")
    root = tmp_path / "subagents"
    root.mkdir()
    dead = _dead_pid()
    lanes = [_lane(root, f"raven-code-{i}", age_seconds=(i + 1) * 3600, owner=dead) for i in range(4)]

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert sorted(dropped) == ["raven-code-2", "raven-code-3"], "the oldest finished lanes go first"
    assert not lanes[2].exists() and not lanes[3].exists()
    assert lanes[0].exists() and lanes[1].exists()


def test_the_bound_never_counts_a_lane_its_owner_is_still_using(tmp_path, monkeypatch):
    """Removing a running turn's directory is the worse error, so the bound is
    measured over finished lanes only -- even with no room left for any."""
    from raven.acp_client.acp_agent import _prune_lanes

    monkeypatch.setenv("RAVEN_SUBAGENT_LANES_MAX", "0")
    root = tmp_path / "subagents"
    root.mkdir()
    active = _lane(root, "raven-code-active", age_seconds=3600, owner=os.getpid())
    dead = _lane(root, "raven-code-dead", age_seconds=3600, owner=_dead_pid())

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert dropped == ["raven-code-dead"]
    assert active.exists() and (active / "shadow" / "HEAD").exists()
    assert not dead.exists()


def test_the_byte_bound_reclaims_finished_lanes_oldest_first(tmp_path, monkeypatch):
    """Disk is the resource the bound exists for, so a tree small in lane
    count but large in bytes is bounded too."""
    from raven.acp_client.acp_agent import _prune_lanes

    monkeypatch.setenv("RAVEN_SUBAGENT_LANES_MAX_BYTES", "1500")
    root = tmp_path / "subagents"
    root.mkdir()
    dead = _dead_pid()
    old = _lane(root, "raven-code-old", age_seconds=7200, owner=dead)
    (old / "payload.bin").write_bytes(b"x" * 1024)
    new = _lane(root, "raven-code-new", age_seconds=3600, owner=dead)
    (new / "payload.bin").write_bytes(b"x" * 1024)
    for lane, age in ((old, 7200), (new, 3600)):
        stamp = time.time() - age
        os.utime(lane, (stamp, stamp))
        os.utime(lane / ".owner", (stamp, stamp))

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert dropped == ["raven-code-old"]
    assert not old.exists() and new.exists()


def test_the_dispatch_schedules_the_sweep_instead_of_running_it(tmp_path, monkeypatch):
    """The sweep was a full walk of the lane tree, run synchronously in the
    event loop by every fallback dispatch: 10ms at 500 lanes, 46ms at 2,000.

    Nothing in a turn needs its answer, so the dispatch hands it to the
    scheduler and returns; the walk itself is the scheduler's thread."""
    from raven.acp_client import acp_agent

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    scheduled: list[Path] = []
    monkeypatch.setattr(acp_agent, "_schedule_lane_sweep", lambda root, *, current: scheduled.append(current))
    monkeypatch.setattr(acp_agent, "_prune_lanes", lambda *a, **k: pytest.fail("the turn ran the sweep"))

    lane = _settle_value(home, handle="task-a")

    assert scheduled == [Path(lane)]


def test_the_scheduler_runs_the_walk_on_a_background_thread(tmp_path, monkeypatch):
    """One sweep per interval, on a thread of its own: two dispatches in the
    same minute pay for one walk, and neither pays on its own thread."""
    from raven.acp_client import acp_agent

    root = tmp_path / "subagents"
    root.mkdir()
    seen: list[threading.Thread] = []

    def recording_prune(root: Path, *, current: Path) -> list[str]:
        seen.append(threading.current_thread())
        return []

    monkeypatch.setattr(acp_agent, "_prune_lanes", recording_prune)
    monkeypatch.setattr(acp_agent, "_last_sweep", 0.0)
    monkeypatch.setattr(acp_agent, "_sweep_running", False)

    acp_agent._schedule_lane_sweep(root, current=root / "raven-code-current")
    deadline = time.monotonic() + 5
    while not seen and time.monotonic() < deadline:
        time.sleep(0.01)

    assert seen, "the scheduled sweep must run"
    assert seen[0] is not threading.main_thread()
    acp_agent._schedule_lane_sweep(root, current=root / "raven-code-current")
    assert len(seen) == 1, "the interval debounces a second dispatch in the same minute"


def _lane(
    root: Path,
    name: str,
    *,
    age_seconds: float,
    owner: int | None = None,
    identity: dict[str, Any] | None = None,
) -> Path:
    lane = root / name
    lane.mkdir(parents=True)
    (lane / "shadow").mkdir()
    (lane / "shadow" / "HEAD").write_text("ref: refs/heads/lane\n", encoding="utf-8")
    if identity is not None:
        (lane / ".owner").write_text(json.dumps(identity) + "\n", encoding="utf-8")
    elif owner is not None:
        (lane / ".owner").write_text(f"{owner}\n", encoding="utf-8")
    stamp = time.time() - age_seconds
    os.utime(lane, (stamp, stamp))
    if identity is not None or owner is not None:
        os.utime(lane / ".owner", (stamp, stamp))
    return lane


def _dead_pid() -> int:
    """A pid that named a process which has since exited."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _identity(pid: int, *, start: int = 4242, boot_id: str = "boot-one", pid_ns: str = "pid:[1]") -> dict[str, Any]:
    """A process identity the test owns.

    The reader that produces one is a POSIX reader: Windows has no boot id and
    no PID namespace to name, so a test that needs an identity builds it here
    and hands it to the sweep."""
    return {"pid": pid, "start": start, "boot_id": boot_id, "pid_ns": pid_ns}


def _named_identity(monkeypatch, **fields) -> dict[str, Any]:
    """Give the sweep an identity reader that answers with one identity.

    Every pid reads as the same process with a different number, so a test can
    say "the number was reused" by moving the start time alone."""
    from raven.acp_client import acp_agent

    identity = _identity(os.getpid(), **fields)
    monkeypatch.setattr(acp_agent, "process_identity", lambda pid: {**identity, "pid": pid})
    return identity


def _product_row_command(product: str = "raven-code") -> tuple[str, Path]:
    """The real command a roster row for a built-in agent spawns, placeholders resolved.

    Read from the shipped manifest rather than retyped: the shape under test is
    the one a dispatch actually runs (``{PYTHON} {SUBAGENT_DIR}/run.py --acp``),
    and a change to it has to reach this test.
    """
    folder = Path(__file__).resolve().parent.parent / "agents" / product
    row = json.loads((folder / "subagent.json").read_text(encoding="utf-8"))
    command = row["command"].replace("{PYTHON}", sys.executable).replace("{SUBAGENT_DIR}", str(folder))
    return command, folder


def _launcher_render(folder: Path) -> Path:
    """The config the built-in launcher hands its child, rendered by the launcher itself."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(f"row_launcher_{folder.name.replace('-', '_')}", folder / "run.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    return launcher.render_acp_config(launcher.DEFAULT_CONFIG)


def test_the_builtin_launchers_rendered_workspace_is_the_one_the_move_gates_on(tmp_path, monkeypatch):
    """The five built-in agents start through ``agents/<product>/run.py``, and that
    launcher renders the config its child loads.

    The rendered ``agents.defaults.workspace`` is the product's ACP home, not the
    host's configured workspace, so the config file in the child's home answers
    for an engine the child does not run. The review reproduced it: with this
    host's engine home outside the caller's ``$HOME``, the host's gate accepted
    ``$HOME`` and the dispatch left it as given -- while the child refused it and
    answered the original ``-32602 cwd is not usable``.

    The child is asked in its handshake (``_reported_workspace``), and this pins
    the answer against the launcher's own render: the value the move gates on is
    the value the child puts in front of its gate.
    """
    from raven.acp.capabilities import initialize_result
    from raven.config.loader import load_config

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    host_engine = tmp_path / "srv" / "host-engine"
    host_engine.mkdir(parents=True)
    (data_root / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(host_engine)}}}), encoding="utf-8"
    )
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    monkeypatch.setenv("CODE_API_KEY", "synthetic-own-key")
    point_home(monkeypatch, home)

    command, folder = _product_row_command()
    rendered_workspace = Path(
        json.loads(_launcher_render(folder).read_text(encoding="utf-8"))["agents"]["defaults"]["workspace"]
    )

    assert rendered_workspace != load_config().workspace_path, "the two configs disagree, which is the bug"
    assert validate_override(home, load_config().workspace_path) == home, "the host's gate would keep $HOME"
    with pytest.raises(ValueError, match="must not contain the agent home"):
        validate_override(home, rendered_workspace)

    reported = initialize_result({"protocolVersion": 1}, workspace=str(rendered_workspace))
    assert reported["_meta"]["raven.workspace"] == str(rendered_workspace)

    moved = _settle(home, command=command, initialize=reported)

    assert moved.parent == data_root / "tmp" / "subagents", "the move gates on what the child reported"
    assert validate_override(moved, rendered_workspace) == moved, "the child's gate must accept the lane"
    assert _settle(home, command=command) == home, "without the report, the old fallback answers for the wrong config"


def test_the_reported_workspace_outranks_the_config_file_in_the_childs_home(tmp_path, monkeypatch):
    """A launcher's rendered config is not the file in ``RAVEN_HOME``, so the
    handshake's report is what a child that starts through a launcher is held to."""
    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    child_home = tmp_path / "child"
    child_home.mkdir()
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)
    rendered = tmp_path / "rendered"
    rendered.mkdir()
    (child_home / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"workspace": str(rendered)}}}), encoding="utf-8"
    )

    reported = {"agentInfo": {"name": "raven"}, "_meta": {"raven.workspace": str(data_root / "workspace")}}
    assert _settle(home, env={"RAVEN_HOME": str(child_home)}, initialize=reported) != home
    assert _settle(home, env={"RAVEN_HOME": str(child_home)}) == home


def test_a_lane_its_host_is_still_using_is_never_reclaimed(tmp_path):
    """A turn can run for hours and write nothing for long stretches, so age
    says nothing about whether somebody is still in the directory. The host
    process recorded in the lane is the only proof there is, and while it lives
    no queue position may reclaim the lane.

    Reproduced before the fix: a dispatch with forty newer lanes removed the
    working directory of a running turn, which then held a `(deleted)` cwd.
    """
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    active = _lane(root, "raven-code-active", age_seconds=30 * 24 * 3600, owner=os.getpid())
    dead = _dead_pid()
    for i in range(40):
        _lane(root, f"raven-code-{i:03d}", age_seconds=_LANE_QUIET_SECONDS + 600, owner=dead)

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert active.exists(), "the host named by the lane is alive, so the lane is in use"
    assert (active / "shadow" / "HEAD").exists()
    assert sorted(dropped) == [f"raven-code-{i:03d}" for i in range(40)]


def test_a_pid_another_process_was_given_does_not_pin_a_dead_lane(tmp_path, monkeypatch):
    """A lane records who wrote it, not just the number.

    The pid is alive -- it belongs to some unrelated process now -- so the pid
    probe says the lane is in use and it would be kept for as long as that
    process lives. The start time recorded with the lane is not the one the
    number carries, which is what makes it a reuse rather than an owner.
    """
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    mine = _named_identity(monkeypatch)
    reused = _lane(
        root,
        "raven-code-reused",
        age_seconds=_LANE_QUIET_SECONDS + 600,
        identity={**mine, "start": int(mine["start"]) - 1},
    )

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert dropped == ["raven-code-reused"]
    assert not reused.exists()


def test_a_lane_written_in_another_pid_namespace_is_never_reclaimed(tmp_path, monkeypatch):
    """Pids are only comparable inside one PID namespace.

    A second instance sharing the data root may run in a container: its owner
    pid names nothing here, and the pid probe would report it gone. Six hours
    of quiet then deleted a lane a running turn was using. The record says the
    namespaces differ, so the answer is "cannot compare" and the lane stays.
    """
    from raven.acp_client.acp_agent import _LANE_UNOWNED_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    mine = _named_identity(monkeypatch)
    foreign = _lane(
        root,
        "raven-code-foreign",
        age_seconds=_LANE_UNOWNED_SECONDS + 30 * 24 * 3600,
        identity={**mine, "pid": 999_999, "pid_ns": "pid:[4026539999]"},
    )

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert dropped == []
    assert (foreign / "shadow" / "HEAD").exists()


def test_a_lane_from_a_previous_boot_is_reclaimed(tmp_path, monkeypatch):
    """A record whose boot is not this one names a process that cannot exist here,
    whatever number it carries."""
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    mine = _named_identity(monkeypatch)
    gone = _lane(
        root,
        "raven-code-last-boot",
        age_seconds=_LANE_QUIET_SECONDS + 600,
        identity={**mine, "pid": 999_999, "boot_id": "00000000-0000-0000-0000-000000000000"},
    )

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert dropped == ["raven-code-last-boot"]
    assert not gone.exists()


def test_a_lane_whose_owners_identity_cannot_be_read_is_not_reclaimed(tmp_path, monkeypatch):
    """What cannot be read is not evidence that the lane is free."""
    from raven.acp_client import acp_agent
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    mine = _named_identity(monkeypatch)
    unanswered = _lane(
        root,
        "raven-code-unreadable",
        age_seconds=_LANE_QUIET_SECONDS + 600,
        identity={**mine, "pid": os.getpid()},
    )

    calls: list[int] = []

    def only_the_first_answers(pid: int):
        calls.append(pid)
        return {**mine, "pid": pid} if len(calls) == 1 else None

    monkeypatch.setattr(acp_agent, "process_identity", only_the_first_answers)

    assert _prune_lanes(root, current=root / "raven-code-current") == []
    assert unanswered.exists()


def test_a_dispatch_records_who_wrote_the_lane(tmp_path, monkeypatch):
    """The owner record carries the start time and PID namespace, not a bare pid:
    a later host needs them to tell an owner from a reuse."""
    from raven.acp_client.leftovers import process_identity

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    lane = _settle(home, handle="task-a")
    owner = json.loads((lane / ".owner").read_text(encoding="utf-8"))
    mine = process_identity(os.getpid())

    assert owner["pid"] == os.getpid()
    if mine is not None:
        assert (owner["start"], owner["boot_id"], owner["pid_ns"]) == (
            mine["start"],
            mine["boot_id"],
            mine["pid_ns"],
        )


def test_a_lane_of_a_host_that_is_gone_is_reclaimed_after_the_quiet_window(tmp_path):
    """A process that has exited leaves its lanes behind; they go, but not before
    the quiet window, so a conversation a gone process would have resumed is not
    deleted the moment that process exits.

    A lane without the marker predates it, so it gets a week of silence instead:
    nothing can say whether the process that made it is still running.
    """
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _LANE_UNOWNED_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    dead = _dead_pid()
    gone = _lane(root, "raven-code-gone", age_seconds=_LANE_QUIET_SECONDS + 600, owner=dead)
    recent = _lane(root, "raven-code-recent", age_seconds=_LANE_QUIET_SECONDS - 600, owner=dead)
    unowned_old = _lane(root, "raven-code-unowned-old", age_seconds=_LANE_UNOWNED_SECONDS + 600)
    unowned_recent = _lane(root, "raven-code-unowned-recent", age_seconds=24 * 3600)

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert sorted(dropped) == ["raven-code-gone", "raven-code-unowned-old"]
    assert not gone.exists() and not unowned_old.exists()
    assert recent.exists() and unowned_recent.exists()


def test_a_reclaimed_lane_is_announced_again_as_a_new_empty_directory(tmp_path, monkeypatch):
    """A resumed conversation whose lane was reclaimed was told the files were
    still there, because the announcement state was only in one process's memory
    and a real reclaim happens in another process or after a restart.

    The record is on disk beside the lanes, so the dispatch that recreates a
    lane reads that it was announced before and says it starts empty."""
    from raven.acp_client.acp_agent import _workspace_note

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    lane = _settle_value(home, handle="task-a")
    first = _workspace_note(home, lane, None)
    assert first is not None and "files it wrote are there" in first
    assert _workspace_note(home, _settle_value(home, handle="task-a"), None) is None, "once per lane"

    shutil.rmtree(lane)
    again = _settle_value(home, handle="task-a")

    assert str(again) == str(lane)
    assert again.reset, "the record says this lane was here before"
    note = _workspace_note(home, again, None)
    assert note is not None, "a remade lane must be announced again"
    assert "new empty directory" in note
    assert str(data_root) not in note


def test_a_second_process_still_knows_a_lane_was_reclaimed(tmp_path, monkeypatch):
    """The reclaim a user meets in practice happens after a restart, so the
    process that recreates the lane never saw the first announcement.

    This runs the re-creation in a fresh interpreter: an empty in-process table
    is exactly the state a restarted host has."""
    import shutil as shutil_module

    from raven.acp_client.acp_agent import _workspace_note

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)

    lane = _settle_value(home, handle="task-a")
    assert "files it wrote are there" in (_workspace_note(home, lane, None) or "")

    shutil_module.rmtree(lane)
    script = (
        "import json, sys\n"
        "from raven.acp_client.acp_agent import _reachable_session_cwd, _workspace_note\n"
        "lane = _reachable_session_cwd(sys.argv[1], 'Raven-Code', {'agentInfo': {'name': 'raven'}},\n"
        "                             session_key='tui:s', handle='task-a')\n"
        "print(json.dumps({'lane': str(lane), 'note': _workspace_note(sys.argv[1], lane, None)}))\n"
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if "proxy" not in key.lower() and key not in ("RAVEN_HOME", "HOME", "PYTHONPATH")
    }
    env.update(
        {
            "RAVEN_HOME": str(data_root),
            "HOME": str(home),
            "PYTHONPATH": str(Path(__file__).resolve().parent.parent),
        }
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, str(home)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    answer = json.loads(completed.stdout.strip().splitlines()[-1])

    assert answer["lane"] == str(lane)
    assert answer["note"] is not None and "new empty directory" in answer["note"]
    assert str(data_root) not in answer["note"]


def test_the_dispatchs_own_lane_is_never_pruned(tmp_path):
    """Whatever the queue says, the lane this dispatch is about to open is not a
    candidate: it is the one in use."""
    from raven.acp_client.acp_agent import _LANE_UNOWNED_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    current = _lane(root, "raven-code-current", age_seconds=_LANE_UNOWNED_SECONDS + 600)
    for i in range(3):
        _lane(root, f"raven-code-{i}", age_seconds=_LANE_UNOWNED_SECONDS + 600)

    dropped = _prune_lanes(root, current=current)

    assert current.exists()
    assert sorted(dropped) == ["raven-code-0", "raven-code-1", "raven-code-2"]
    assert [p.name for p in root.iterdir()] == ["raven-code-current"]


# ---------------------------------------------------------------------------
# the defensive paths of the lane bookkeeping
# ---------------------------------------------------------------------------
# Every branch here is a path the lane code takes when the world is not what it
# expects: a record that cannot be parsed, a directory that cannot be written,
# an identity this host cannot name. None of them may raise into a turn, and
# none of them may call a lane free on evidence it does not have.


def test_a_bound_that_is_not_a_number_falls_back_to_the_default(monkeypatch):
    """The retention bounds are the operator's, and a bound that is not a
    number is not one: it falls back rather than capping at nothing."""
    from raven.acp_client.acp_agent import _LANES_MAX_BYTES_DEFAULT, _LANES_MAX_DEFAULT, _lane_retention

    monkeypatch.setenv("RAVEN_SUBAGENT_LANES_MAX", "many")
    monkeypatch.setenv("RAVEN_SUBAGENT_LANES_MAX_BYTES", "-1")

    retention = _lane_retention()

    assert retention.max_dead == _LANES_MAX_DEFAULT
    assert retention.max_bytes == _LANES_MAX_BYTES_DEFAULT


def test_an_owner_record_that_cannot_be_read_names_no_owner(tmp_path):
    """A record that cannot be parsed is not an owner, and a record without a
    usable pid is not one either."""
    from raven.acp_client.acp_agent import _lane_owner

    lane = tmp_path / "lane"
    lane.mkdir()

    (lane / ".owner").write_text("{not json", encoding="utf-8")
    assert _lane_owner(lane) is None

    (lane / ".owner").write_text('{"pid": "twelve"}', encoding="utf-8")
    assert _lane_owner(lane) is None

    (lane / ".owner").write_text("not a pid", encoding="utf-8")
    assert _lane_owner(lane) is None


def test_a_lane_owner_that_cannot_be_written_is_not_fatal(tmp_path, monkeypatch):
    """A lane whose marker cannot be written is still a lane: the dispatch
    carries on, and the lane is reclaimed on the age rule instead."""
    from raven.acp_client.acp_agent import _write_lane_owner

    lane = tmp_path / "lane"
    lane.mkdir()

    def _refuse(*args, **kwargs):
        raise OSError("no write")

    monkeypatch.setattr(Path, "write_text", _refuse)
    _write_lane_owner(lane)

    assert not (lane / ".owner").exists()


def test_a_lane_state_that_cannot_be_written_is_not_fatal(tmp_path, monkeypatch):
    """The same for the announcement record: a lane that cannot be recorded
    still opens."""
    from raven.acp_client.acp_agent import _write_lane_state

    root = tmp_path / "lanes-root"
    (root / ".lanes").mkdir(parents=True)

    def _refuse(*args, **kwargs):
        raise OSError("no write")

    monkeypatch.setattr(Path, "write_text", _refuse)
    _write_lane_state(root, "lane-a", {"generation": 0, "announced": True})

    assert not (root / ".lanes" / "lane-a.json").exists()


def test_a_lane_record_that_cannot_be_removed_is_left_alone(tmp_path, monkeypatch):
    """A record the sweep cannot delete is kept: it is the only thing that
    remembers what the lane was."""
    from raven.acp_client.acp_agent import _prune_lane_state

    root = tmp_path / "root"
    state = root / ".lanes"
    state.mkdir(parents=True)
    record = state / "lane-a.json"
    record.write_text("{}", encoding="utf-8")

    def _refuse(*args, **kwargs):
        raise OSError("no remove")

    monkeypatch.setattr(Path, "unlink", _refuse)
    _prune_lane_state(root, time.time() + 30 * 24 * 3600)

    assert record.exists()


def test_a_lane_whose_owner_this_host_cannot_name_is_never_reclaimed(tmp_path, monkeypatch):
    """What this host cannot name, it cannot call dead.

    The owner record names a boot, a namespace and a start time; if this host
    cannot read its own identity, the two cannot be compared, and a lane held
    by a running turn is kept rather than guessed at."""
    from raven.acp_client import acp_agent
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    mine = _named_identity(monkeypatch)
    lane = _lane(
        root,
        "raven-code-unnamed",
        age_seconds=_LANE_QUIET_SECONDS + 600,
        identity={**mine, "pid": os.getpid()},
    )

    monkeypatch.setattr(acp_agent, "process_identity", lambda pid: None)

    assert _prune_lanes(root, current=root / "raven-code-current") == []
    assert lane.exists()


def test_a_lane_whose_owner_has_exited_is_reclaimed(tmp_path, monkeypatch):
    """The owner is gone and the record agrees: the lane is free."""
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    mine = _named_identity(monkeypatch)
    gone = _lane(
        root,
        "raven-code-exited",
        age_seconds=_LANE_QUIET_SECONDS + 600,
        identity={**mine, "pid": _dead_pid()},
    )

    assert _prune_lanes(root, current=root / "raven-code-current") == ["raven-code-exited"]
    assert not gone.exists()


def test_a_lanes_root_that_cannot_be_read_ends_the_sweep(tmp_path, monkeypatch):
    """A tree the sweep cannot list is a tree it leaves alone."""
    from raven.acp_client.acp_agent import _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    _lane(root, "raven-code-0", age_seconds=30 * 24 * 3600)

    def _refuse(*args, **kwargs):
        raise OSError("no read")

    monkeypatch.setattr(Path, "iterdir", _refuse)
    assert _prune_lanes(root, current=root / "raven-code-current") == []


def test_a_lane_whose_bytes_cannot_be_counted_is_not_counted(tmp_path, monkeypatch):
    """A directory the sweep cannot walk contributes nothing to the size bound
    rather than ending the sweep."""
    from raven.acp_client.acp_agent import _lane_bytes

    lane = tmp_path / "lane"
    (lane / "shadow").mkdir(parents=True)
    (lane / "shadow" / "HEAD").write_text("ref: refs/heads/lane\n", encoding="utf-8")

    def _refuse(*args, **kwargs):
        raise OSError("no walk")

    monkeypatch.setattr(os, "scandir", _refuse)
    assert _lane_bytes(lane) == 0


def test_a_command_that_cannot_be_parsed_falls_back_to_the_homes_config(tmp_path):
    """A command line with an unbalanced quote names no config, so the child's
    own home answers."""
    from raven.acp_client.acp_agent import _child_config_path

    home = tmp_path / "home"

    assert _child_config_path(home, 'python "unclosed') == home / "config.json"


def test_a_config_flag_in_the_command_names_the_childs_config(tmp_path):
    """``--config=<path>`` is the same flag as ``--config <path>``."""
    from raven.acp_client.acp_agent import _child_config_path

    home = tmp_path / "home"

    assert _child_config_path(home, ["python", "--config=/tmp/child.json"]) == Path("/tmp/child.json")


def test_the_handshake_survives_a_config_it_cannot_read(monkeypatch):
    """The handshake tells the parent which workspace the engine holds a
    session to. A config that cannot be read leaves the parent with the route
    it had, rather than failing the handshake."""
    import raven.config
    from raven.acp.methods import _engine_workspace

    def _broken():
        raise RuntimeError("no config to read")

    monkeypatch.setattr(raven.config, "load_config", _broken)

    assert _engine_workspace() is None


def test_a_lane_reclaimed_long_after_it_was_announced_is_announced_again(tmp_path, monkeypatch):
    """A lane reclaimed after the week in which its record was written is still
    announced as new and empty.

    The record is what tells the next dispatch that the lane it is about to
    create was there before and is empty now. The sweep that reclaimed the
    lane forgot the record with it -- it was older than the week a record is
    kept -- and the reader was told the files it wrote were still there, on a
    directory that holds nothing."""
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    home = tmp_path / "home"
    data_root = home / ".raven"
    data_root.mkdir(parents=True)
    monkeypatch.setenv("RAVEN_HOME", str(data_root))
    point_home(monkeypatch, home)
    mine = _named_identity(monkeypatch)

    lane = _settle(home, handle="task-a")
    record = lane.parent / ".lanes" / f"{lane.name}.json"
    assert record.exists(), "the first dispatch announces the lane"

    (lane / ".owner").write_text(json.dumps({**mine, "pid": _dead_pid()}) + "\n", encoding="utf-8")
    stamp = time.time() - (_LANE_QUIET_SECONDS + 600)
    os.utime(lane, (stamp, stamp))
    os.utime(lane / ".owner", (stamp, stamp))
    old = time.time() - 8 * 24 * 3600
    os.utime(record, (old, old))

    assert _prune_lanes(lane.parent, current=lane.parent / "raven-code-other") == [lane.name]
    assert record.exists(), "the record of a reclaimed lane is what the next dispatch reads"

    again = _settle_value(home, handle="task-a")

    assert again.announce is True
    assert again.reset is True, "the lane was reclaimed, so it starts empty"


def test_a_lane_record_that_cannot_be_read_is_skipped(tmp_path, monkeypatch):
    """A record the sweep cannot stat is skipped, not guessed at.

    Windows will not make a symlink without a privilege the test does not have,
    so the unreadable record is made by refusing the stat instead."""
    from raven.acp_client.acp_agent import _prune_lane_state

    root = tmp_path / "root"
    state = root / ".lanes"
    state.mkdir(parents=True)
    record = state / "lane-a.json"
    record.write_text("{}", encoding="utf-8")

    real_stat = Path.stat

    def _refuse(self, *args, **kwargs):
        if self.name == "lane-a.json":
            raise OSError("cannot stat")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _refuse)

    _prune_lane_state(root, time.time() + 30 * 24 * 3600)

    assert os.path.exists(record)


def test_a_lane_file_that_vanishes_is_not_counted(tmp_path, monkeypatch):
    """A file that goes between the walk and the measurement contributes
    nothing to the size bound rather than ending the sweep."""
    from raven.acp_client import acp_agent

    lane = tmp_path / "lane"
    lane.mkdir()

    class _Vanished:
        path = str(lane / "gone")

        def is_dir(self, follow_symlinks: bool = True) -> bool:
            return False

        def is_file(self, follow_symlinks: bool = True) -> bool:
            return True

        def stat(self, follow_symlinks: bool = True):
            raise OSError("gone")

    real_scandir = os.scandir
    monkeypatch.setattr(
        acp_agent.os,
        "scandir",
        lambda path: [_Vanished()] if str(path) == str(lane) else real_scandir(path),
    )

    assert acp_agent._lane_bytes(lane) == 0


def test_a_lane_held_by_a_bare_pid_of_a_live_process_is_never_reclaimed(tmp_path):
    """The bare pid is the record an earlier version wrote.

    It carries no start time to compare, so the pid probe stands in for it: a
    lane held by a process that is running stays, and one whose process has
    exited goes once it has been quiet long enough. Windows records the same
    way when it cannot name a process, so the fallback is worth its own test."""
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    live = _lane(root, "raven-code-bare-live", age_seconds=_LANE_QUIET_SECONDS + 600, owner=os.getpid())
    dead = _lane(root, "raven-code-bare-dead", age_seconds=_LANE_QUIET_SECONDS + 600, owner=_dead_pid())

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert dropped == ["raven-code-bare-dead"]
    assert live.exists(), "the host named by the lane is alive, so the lane is in use"


def test_a_windows_lane_owner_whose_number_was_reused_is_reclaimed(tmp_path, monkeypatch):
    """Windows recycles pid numbers, so the number alone cannot say whether the
    process behind it wrote the lane.

    The creation time is what does: it is absolute, so a lane written by the
    process that used to hold the number reads as dead once the number belongs
    to somebody else."""
    from raven.acp_client.acp_agent import _LANE_QUIET_SECONDS, _prune_lanes

    root = tmp_path / "subagents"
    root.mkdir()
    mine = _named_identity(monkeypatch, boot_id="windows", pid_ns="windows")
    reused = _lane(
        root,
        "raven-code-windows-reused",
        age_seconds=_LANE_QUIET_SECONDS + 600,
        identity={**mine, "start": int(mine["start"]) - 1},
    )

    dropped = _prune_lanes(root, current=root / "raven-code-current")

    assert dropped == ["raven-code-windows-reused"]
    assert not reused.exists()


def test_a_junction_out_of_the_lane_is_not_counted(tmp_path, monkeypatch):
    """A junction is a directory that points somewhere else.

    It reports as a directory and not as a symlink, so the walk would step into
    a tree the lane does not hold: the size bound would count another
    directory's bytes, and a slow target would stall the sweep."""
    from raven.acp_client import acp_agent

    lane = tmp_path / "lane"
    (lane / "shadow").mkdir(parents=True)
    head = "ref: refs/heads/lane\n"
    (lane / "shadow" / "HEAD").write_text(head, encoding="utf-8", newline="")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big.bin").write_bytes(b"x" * 4096)

    class _Junction:
        path = str(outside)

        def is_dir(self, follow_symlinks: bool = True) -> bool:
            return True

        def is_file(self, follow_symlinks: bool = True) -> bool:
            return False

        def is_junction(self) -> bool:
            return True

        def stat(self, follow_symlinks: bool = True):
            raise OSError("a junction is not measured")

    real_scandir = os.scandir
    monkeypatch.setattr(
        acp_agent.os,
        "scandir",
        lambda path: [*real_scandir(path), _Junction()] if str(path) == str(lane) else real_scandir(path),
    )

    assert acp_agent._lane_bytes(lane) == len(head)
