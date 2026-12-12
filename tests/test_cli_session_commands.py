"""Tests for the ``raven sessions`` CLI subapp."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from raven.agent.task_board import store as board_store
from raven.agent.task_board.board import Board, TaskGroup, board_to_dict
from raven.agent.task_board.store import BOARD_DB_FILENAME, load_board, save_board
from raven.cli import session_commands
from raven.cli.commands import app
from raven.cli.session_commands import (
    resolve_session_cross_channel,
    session_app,
)
from raven.session.manager import SessionManager, new_chat_id

runner = CliRunner()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True)
    return ws


@pytest.fixture
def patched_workspace(workspace: Path, monkeypatch) -> Path:
    monkeypatch.setattr(
        "raven.cli.session_commands.get_workspace_path",
        lambda: workspace,
    )
    return workspace


@pytest.fixture
def manager(workspace: Path) -> SessionManager:
    return SessionManager(workspace)


@pytest.fixture
def two_sessions(manager: SessionManager, workspace: Path, monkeypatch) -> list[str]:
    monkeypatch.setattr(
        "raven.cli.session_commands.get_workspace_path",
        lambda: workspace,
    )
    chat_id_a = new_chat_id()
    chat_id_b = new_chat_id()
    for cid in (chat_id_a, chat_id_b):
        s = manager.get_or_create(f"cli:{cid}")
        s.add_message("user", "hello")
        manager.save(s)
    return [chat_id_a, chat_id_b]


# ── help ──────────────────────────────────────────────────────────────


def test_session_help_works() -> None:
    r = runner.invoke(session_app, ["--help"])
    assert r.exit_code == 0
    assert "session" in r.stdout.lower()


def test_group_registered_as_sessions_not_session() -> None:
    """The group is mounted as ``raven sessions``; the legacy ``raven
    session`` name is gone (hard rename, no deprecated alias)."""
    ok = runner.invoke(app, ["sessions", "--help"])
    assert ok.exit_code == 0
    assert "Manage sessions." in ok.stdout

    gone = runner.invoke(app, ["session", "--help"])
    assert gone.exit_code != 0


def test_session_create_help() -> None:
    r = runner.invoke(session_app, ["create", "--help"])
    assert r.exit_code == 0
    assert "--title" in r.stdout


def test_session_list_help() -> None:
    r = runner.invoke(session_app, ["list", "--help"])
    assert r.exit_code == 0
    assert "--all" in r.stdout


def test_session_resume_help() -> None:
    r = runner.invoke(session_app, ["resume", "--help"])
    assert r.exit_code == 0


def test_session_delete_help() -> None:
    r = runner.invoke(session_app, ["delete", "--help"])
    assert r.exit_code == 0


# ── create ────────────────────────────────────────────────────────────


def test_create_prints_id(patched_workspace: Path) -> None:
    """First stdout line is exactly the bare chat_id (scripting contract)."""
    import re

    r = runner.invoke(session_app, ["create"])
    assert r.exit_code == 0
    first_line = r.stdout.splitlines()[0].strip()
    assert re.fullmatch(r"\d{8}_\d{6}_[0-9a-f]{6}", first_line), f"expected bare chat_id on line 1, got {first_line!r}"


def test_create_bare_persists_file(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["create"])
    assert r.exit_code == 0
    sessions_dir = patched_workspace / "sessions" / "cli"
    jsonl_files = list(sessions_dir.glob("*.jsonl")) if sessions_dir.exists() else []
    assert jsonl_files, "bare `sessions create` must persist metadata immediately"


def test_create_with_title_persists(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["create", "--title", "My Session"])
    assert r.exit_code == 0
    sessions_dir = patched_workspace / "sessions" / "cli"
    jsonl_files = list(sessions_dir.glob("*.jsonl")) if sessions_dir.exists() else []
    assert jsonl_files, "`session create --title` must persist metadata immediately"


def test_create_with_title_output_contains_id(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["create", "--title", "Work"])
    assert r.exit_code == 0
    assert any("_" in line for line in r.stdout.splitlines())


# ── list ──────────────────────────────────────────────────────────────


def test_list_empty_cli_channel(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["list"])
    assert r.exit_code == 0


def test_list_shows_cli_sessions(two_sessions: list[str], patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["list"])
    assert r.exit_code == 0
    for cid in two_sessions:
        assert cid in r.stdout, f"expected bare id {cid!r} in list output"


def test_list_default_cli_only(two_sessions: list[str], patched_workspace: Path, manager: SessionManager) -> None:
    other_cid = new_chat_id()
    s = manager.get_or_create(f"feishu:{other_cid}")
    s.add_message("user", "hi")
    manager.save(s)

    r = runner.invoke(session_app, ["list"])
    assert r.exit_code == 0
    assert other_cid not in r.stdout, "default list must not show feishu sessions"


def test_list_all_includes_other_channels(
    two_sessions: list[str], patched_workspace: Path, manager: SessionManager
) -> None:
    other_cid = new_chat_id()
    s = manager.get_or_create(f"feishu:{other_cid}")
    s.add_message("user", "hi")
    manager.save(s)

    r = runner.invoke(session_app, ["list", "--all"])
    assert r.exit_code == 0
    assert other_cid in r.stdout, "--all must include sessions from other channels"


# ── resume ────────────────────────────────────────────────────────────


def test_resume_full_id(two_sessions: list[str], patched_workspace: Path) -> None:
    cid = two_sessions[0]
    r = runner.invoke(session_app, ["resume", cid])
    assert r.exit_code == 0
    assert cid in r.stdout


def test_resume_prefix_match(two_sessions: list[str], patched_workspace: Path) -> None:
    cid = two_sessions[0]
    prefix = cid[:20]
    r = runner.invoke(session_app, ["resume", prefix])
    assert r.exit_code == 0
    assert cid in r.stdout


def test_resume_not_found(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["resume", "nonexistent000"])
    assert r.exit_code != 0


def test_resume_ambiguous_prefix(patched_workspace: Path, manager: SessionManager) -> None:
    cid_a = "20990101_000000_aaaaaa"
    cid_b = "20990101_000000_bbbbbb"
    for cid in (cid_a, cid_b):
        s = manager.get_or_create(f"cli:{cid}")
        s.add_message("user", "x")
        manager.save(s)

    r = runner.invoke(session_app, ["resume", "20990101"])
    assert r.exit_code != 0
    out = r.stdout.lower()
    assert "ambiguous" in out or "candidates" in out
    assert cid_a in r.stdout
    assert cid_b in r.stdout


def test_resume_exact_match_wins_over_prefix(patched_workspace: Path, manager: SessionManager) -> None:
    """A bare id that equals another id's prefix must exact-match, not
    be reported as ambiguous."""
    short_cid = "20990101_000000_aaa"
    long_cid = "20990101_000000_aaaaaa"
    for cid in (short_cid, long_cid):
        s = manager.get_or_create(f"cli:{cid}")
        s.add_message("user", "x")
        manager.save(s)

    r = runner.invoke(session_app, ["resume", short_cid])
    assert r.exit_code == 0, r.stdout
    first_line = r.stdout.splitlines()[0].strip()
    assert first_line == f"cli:{short_cid}"


# ── resolve_session_cross_channel ─────────────────────────────────────


def _seed(manager: SessionManager, key: str) -> None:
    s = manager.get_or_create(key)
    s.add_message("user", "hi")
    manager.save(s)


def test_cross_channel_full_key_passthrough(manager: SessionManager) -> None:
    """A value already carrying ``:`` is returned verbatim, no lookup."""
    assert resolve_session_cross_channel(manager, "feishu:abc123") == "feishu:abc123"


def test_cross_channel_bare_exact_cli(manager: SessionManager) -> None:
    cid = "20990101_000000_aaaaaa"
    _seed(manager, f"cli:{cid}")
    assert resolve_session_cross_channel(manager, cid) == f"cli:{cid}"


def test_cross_channel_bare_exact_tui(manager: SessionManager) -> None:
    """Cross-channel: a bare id living under tui resolves to its tui key."""
    cid = "20990101_000000_bbbbbb"
    _seed(manager, f"tui:{cid}")
    assert resolve_session_cross_channel(manager, cid) == f"tui:{cid}"


def test_cross_channel_bare_prefix_unique(manager: SessionManager) -> None:
    cid = "20990101_000000_cccccc"
    _seed(manager, f"tui:{cid}")
    assert resolve_session_cross_channel(manager, cid[:20]) == f"tui:{cid}"


def test_cross_channel_ambiguous_same_id_two_channels(
    manager: SessionManager,
) -> None:
    """Same bare id under two channels → ambiguous, must not guess."""
    cid = "20990101_000000_dddddd"
    _seed(manager, f"cli:{cid}")
    _seed(manager, f"tui:{cid}")
    with pytest.raises(typer.BadParameter):
        resolve_session_cross_channel(manager, cid)


def test_cross_channel_ambiguous_prefix_two_matches(
    manager: SessionManager,
) -> None:
    _seed(manager, "cli:20990101_000000_eeeeee")
    _seed(manager, "tui:20990101_000000_ffffff")
    with pytest.raises(typer.BadParameter):
        resolve_session_cross_channel(manager, "20990101")


def test_cross_channel_unknown_bare_falls_back_to_cli(
    manager: SessionManager,
) -> None:
    """No match anywhere → fall back to cli:<value> (never a colon-less key)."""
    assert resolve_session_cross_channel(manager, "nope000") == "cli:nope000"


# ── delete ────────────────────────────────────────────────────────────


def test_delete_by_bare_id(two_sessions: list[str], patched_workspace: Path, manager: SessionManager) -> None:
    cid = two_sessions[0]
    r = runner.invoke(session_app, ["delete", cid])
    assert r.exit_code == 0
    assert not manager.exists(f"cli:{cid}"), "file should be deleted"


def test_delete_by_full_key(two_sessions: list[str], patched_workspace: Path, manager: SessionManager) -> None:
    cid = two_sessions[1]
    r = runner.invoke(session_app, ["delete", f"cli:{cid}"])
    assert r.exit_code == 0
    assert not manager.exists(f"cli:{cid}")


def test_delete_removes_the_sqlite_board_and_sidecars(
    two_sessions: list[str], patched_workspace: Path, manager: SessionManager
) -> None:
    """The CLI deletes from a process of its own, where no host's delete observer is
    attached: it removes the board itself, or a chat that takes the key again inherits it."""
    key = f"cli:{two_sessions[0]}"
    board_dir = manager.session_dir(key)
    save_board(board_dir, Board([TaskGroup("g_a", "Fix bug A", "", "idle", 1, 1, [])], []))
    for name in (f"{BOARD_DB_FILENAME}-wal", f"{BOARD_DB_FILENAME}-shm"):
        (board_dir / name).write_bytes(b"")

    r = runner.invoke(session_app, ["delete", key])

    assert r.exit_code == 0
    for name in (BOARD_DB_FILENAME, f"{BOARD_DB_FILENAME}-wal", f"{BOARD_DB_FILENAME}-shm"):
        assert not (board_dir / name).exists()


def test_delete_takes_the_board_of_a_session_a_project_run_filed(workspace: Path, patched_workspace: Path) -> None:
    """`raven agent`, `tui` and `serve` file their sessions under the launch directory's
    project slug; this command's store has none and finds the transcript by searching every
    group, so the board beside it has to be found while the transcript is still there."""
    project = SessionManager(workspace, project_slug="proj")
    key = "cli:work"
    session = project.get_or_create(key)
    session.add_message("user", "hello")
    project.save(session)
    save_board(project.session_dir(key), Board([TaskGroup("g_a", "Fix bug A", "", "idle", 1, 1, [])], []))
    board = project.session_dir(key) / BOARD_DB_FILENAME

    r = runner.invoke(session_app, ["delete", key])

    assert r.exit_code == 0
    assert not project.exists(key)
    assert not board.exists()


def test_delete_that_cannot_remove_the_board_still_deletes_and_says_where_it_stays(
    two_sessions: list[str], patched_workspace: Path, manager: SessionManager, monkeypatch
) -> None:
    """The session is gone by then; a board a reader still holds is no reason to report a failure."""
    key = f"cli:{two_sessions[0]}"

    def held(_session_dir: Path) -> None:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(session_commands, "reset_board", held)

    r = runner.invoke(session_app, ["delete", key])

    assert r.exit_code == 0
    assert not manager.exists(key)
    said = " ".join(r.output.split())
    assert "task board" in said and "Access is denied" in said, "Rich wraps the path at the console's width"


def test_delete_unknown_id_nonzero(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["delete", "00000000_000000_aaaaaa"])
    assert r.exit_code != 0


# ── fork ──────────────────────────────────────────────────────────────


def test_session_fork_help() -> None:
    r = runner.invoke(session_app, ["fork", "--help"])
    assert r.exit_code == 0
    # Not just "fork": the usage line echoes the subcommand name, so that
    # would hold even with no help text at all.
    assert "fork-at-head" in r.stdout
    assert "--title" in r.stdout


def test_fork_prints_child_id(two_sessions: list[str], patched_workspace: Path, manager: SessionManager) -> None:
    cid = two_sessions[0]
    r = runner.invoke(session_app, ["fork", cid])
    assert r.exit_code == 0, r.stdout
    child_bare = r.stdout.strip().splitlines()[0].strip()
    assert child_bare != cid
    assert manager.exists(f"cli:{child_bare}")
    child = manager.get_or_create(f"cli:{child_bare}")
    assert child.metadata["parent_session_id"] == f"cli:{cid}"


def test_fork_carries_the_sqlite_board(
    two_sessions: list[str], patched_workspace: Path, manager: SessionManager
) -> None:
    """A fork carries its parent's turns, so it carries the board their steps name, as
    ``session.branch`` does."""
    cid = two_sessions[0]
    save_board(manager.session_dir(f"cli:{cid}"), Board([TaskGroup("g_a", "Fix bug A", "", "idle", 1, 1, [])], []))

    r = runner.invoke(session_app, ["fork", cid])

    assert r.exit_code == 0, r.stdout
    child = r.stdout.strip().splitlines()[0].strip()
    child_dir = manager.session_dir(f"cli:{child}")
    assert (child_dir / BOARD_DB_FILENAME).is_file()
    assert board_to_dict(load_board(child_dir)) == board_to_dict(load_board(manager.session_dir(f"cli:{cid}")))


def test_fork_that_cannot_copy_the_board_still_gives_the_child(
    two_sessions: list[str], patched_workspace: Path, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = two_sessions[0]
    save_board(manager.session_dir(f"cli:{cid}"), Board([TaskGroup("g_a", "Fix bug A", "", "idle", 1, 1, [])], []))

    def refuse(*_args, **_kwargs):
        raise sqlite3.OperationalError("No space left on device")

    monkeypatch.setattr(board_store, "_connect_ro", refuse)

    r = runner.invoke(session_app, ["fork", cid])

    assert r.exit_code == 0, r.stdout
    child = r.stdout.strip().splitlines()[0].strip()
    assert manager.exists(f"cli:{child}")
    assert "task board" in r.stdout


def test_fork_prefix_match(two_sessions: list[str], patched_workspace: Path) -> None:
    cid = two_sessions[0]
    r = runner.invoke(session_app, ["fork", cid[:20]])
    assert r.exit_code == 0, r.stdout


def test_fork_unknown_id_errors(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["fork", "nonexistent000"])
    assert r.exit_code != 0


def test_fork_empty_session_errors(patched_workspace: Path, manager: SessionManager) -> None:
    cid = new_chat_id()
    empty = manager.get_or_create(f"cli:{cid}")
    manager.save(empty)  # persisted metadata line, zero messages
    assert manager.exists(f"cli:{cid}")

    r = runner.invoke(session_app, ["fork", cid])
    assert r.exit_code != 0
    normalized = " ".join(r.stdout.split())
    assert "session is empty or missing" in normalized


def test_fork_title_option(two_sessions: list[str], patched_workspace: Path, manager: SessionManager) -> None:
    cid = two_sessions[0]
    r = runner.invoke(session_app, ["fork", cid, "--title", "Spinoff"])
    assert r.exit_code == 0, r.stdout
    child_bare = r.stdout.strip().splitlines()[0].strip()
    child = manager.get_or_create(f"cli:{child_bare}")
    assert child.metadata["title"] == "Spinoff"


# ── session export ──────────────────────────────────────────────────────


def test_export_by_bare_id_writes_markdown(patched_workspace: Path, manager: SessionManager) -> None:
    cid = "20990101_000000_abcdef"
    _seed(manager, f"cli:{cid}")
    r = runner.invoke(session_app, ["export", cid])
    assert r.exit_code == 0, r.output
    files = list((patched_workspace / "exports").glob("*.md"))
    assert len(files) == 1
    assert "hi" in files[0].read_text(encoding="utf-8")


def test_export_custom_output_path(patched_workspace: Path, manager: SessionManager, tmp_path: Path) -> None:
    cid = "20990101_000000_bbbbbb"
    _seed(manager, f"cli:{cid}")
    dest = tmp_path / "custom" / "out.md"
    r = runner.invoke(session_app, ["export", cid, "--output", str(dest)])
    assert r.exit_code == 0, r.output
    assert dest.exists()
    assert "hi" in dest.read_text(encoding="utf-8")


def test_export_unknown_id_exits_nonzero_writing_nothing(
    patched_workspace: Path,
) -> None:
    r = runner.invoke(session_app, ["export", "nope000"])
    assert r.exit_code != 0
    assert not (patched_workspace / "exports").exists()


def test_export_write_failure_exits_cleanly(patched_workspace: Path, manager: SessionManager, tmp_path: Path) -> None:
    cid = "20990101_000000_cccccc"
    _seed(manager, f"cli:{cid}")
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    dest = blocker / "out.md"
    r = runner.invoke(session_app, ["export", cid, "--output", str(dest)])
    assert r.exit_code != 0
    assert r.exception is None or isinstance(r.exception, SystemExit)


# ── board export ──────────────────────────────────────────────────────


def _save_one_group(manager: SessionManager, key: str) -> None:
    save_board(manager.session_dir(key), Board([TaskGroup("g_a", "Fix bug A", "", "idle", 1, 1, [])], []))


def test_board_export_prints_the_board_json(patched_workspace: Path, manager: SessionManager) -> None:
    cid = "20990101_000000_abcdef"
    _seed(manager, f"tui:{cid}")
    _save_one_group(manager, f"tui:{cid}")

    r = runner.invoke(app, ["sessions", "board", "export", cid])

    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["groups"][0]["title"] == "Fix bug A"


def test_board_export_writes_the_output_file(patched_workspace: Path, manager: SessionManager, tmp_path: Path) -> None:
    cid = "20990101_000000_bbbbbb"
    _seed(manager, f"cli:{cid}")
    _save_one_group(manager, f"cli:{cid}")
    dest = tmp_path / "nested" / "board.json"

    r = runner.invoke(session_app, ["board", "export", cid, "-o", str(dest)])

    assert r.exit_code == 0, r.output
    assert json.loads(dest.read_text(encoding="utf-8"))["groups"][0]["title"] == "Fix bug A"
    assert "Exported" in r.stdout
    assert "groups" not in r.stdout


def test_board_export_refuses_an_unknown_session(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["board", "export", "nope000"])
    assert r.exit_code == 1


def test_board_export_refuses_an_unknown_full_key(patched_workspace: Path) -> None:
    """A well-formed ``channel:chat_id`` passes ``resolve_key`` unchecked; export must
    still refuse a session that is not there instead of printing an empty board."""
    r = runner.invoke(session_app, ["board", "export", "web:no_such_session"])

    assert r.exit_code == 1
    assert "No session matching" in r.stdout
    assert '"groups"' not in r.stdout


def test_board_export_refuses_an_ambiguous_id(patched_workspace: Path, manager: SessionManager) -> None:
    cid = "20990101_000000_cccccc"
    _seed(manager, f"cli:{cid}")
    _seed(manager, f"tui:{cid}")

    r = runner.invoke(session_app, ["board", "export", cid])

    assert r.exit_code == 1
    assert f"cli:{cid}" in r.stdout and f"tui:{cid}" in r.stdout


def test_board_export_write_failure_exits_cleanly(
    patched_workspace: Path, manager: SessionManager, tmp_path: Path
) -> None:
    cid = "20990101_000000_dddddd"
    _seed(manager, f"cli:{cid}")
    _save_one_group(manager, f"cli:{cid}")
    blocker = tmp_path / "blocker"
    blocker.write_text("x")

    r = runner.invoke(session_app, ["board", "export", cid, "--output", str(blocker / "board.json")])

    assert r.exit_code == 1
    assert r.exception is None or isinstance(r.exception, SystemExit)


def test_board_export_read_failure_exits_cleanly(patched_workspace: Path, manager: SessionManager) -> None:
    cid = "20990101_000000_eeeeee"
    _seed(manager, f"cli:{cid}")
    session_dir = manager.session_dir(f"cli:{cid}")
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / BOARD_DB_FILENAME).write_bytes(b"corrupt")

    r = runner.invoke(session_app, ["board", "export", cid])

    assert r.exit_code == 1
    assert r.exception is None or isinstance(r.exception, SystemExit)
    assert "Failed to read board" in r.output


# ── create/delete roundtrip ───────────────────────────────────────────


def test_session_create_list_delete_roundtrip(patched_workspace: Path) -> None:
    created = runner.invoke(session_app, ["create"])
    assert created.exit_code == 0
    sid = created.stdout.splitlines()[0].strip()

    listed = runner.invoke(session_app, ["list"])
    assert sid in listed.stdout

    deleted = runner.invoke(session_app, ["delete", sid])
    assert deleted.exit_code == 0


def test_session_delete_unknown_id_still_clear(patched_workspace: Path) -> None:
    r = runner.invoke(session_app, ["delete", "20990101_000000_deadbe"])
    assert r.exit_code == 1
    assert "not found" in r.output.lower()


# ── auto-title ────────────────────────────────────────────────────────


def test_session_autotitle_from_first_message(patched_workspace: Path, manager: SessionManager) -> None:
    msg = "hello raven"
    cid = new_chat_id()
    s = manager.get_or_create(f"cli:{cid}")
    s.add_message("user", msg)
    manager.save(s)

    reloaded = manager.peek(f"cli:{cid}")
    assert reloaded is not None
    title = reloaded.metadata.get("title")
    assert title
    assert msg.startswith(title)
    assert len(title) <= 40

    r = runner.invoke(session_app, ["list"])
    assert r.exit_code == 0
    row = next(line for line in r.stdout.splitlines() if cid in line)
    cells = [c.strip() for c in row.split("│") if c.strip()]
    assert cells[1] == title
    assert cells[1] != "-"


def test_session_explicit_title_not_overwritten(patched_workspace: Path, manager: SessionManager) -> None:
    import re

    created = runner.invoke(session_app, ["create", "--title", "X"])
    assert created.exit_code == 0
    match = re.search(r"\d{8}_\d{6}_[0-9a-f]{6}", created.stdout)
    assert match, created.stdout
    cid = match.group(0)

    s = manager.get_or_create(f"cli:{cid}")
    s.add_message("user", "a completely different first message")
    manager.save(s)

    reloaded = manager.peek(f"cli:{cid}")
    assert reloaded is not None
    assert reloaded.metadata.get("title") == "X"
