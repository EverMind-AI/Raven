"""The instance registry is shared between processes, not owned by one.

A sub-agent spawn is its own ``cli`` process and registers itself in this file,
while the gateway serving the UI is a different process reading it. The gateway
therefore has to notice writes it did not make.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from raven.agent.subagent import instances as instances_mod
from raven.agent.subagent.instances import InstanceRegistry
from raven.config.agent_names import GENERIC_AGENT


def _write(path: Path, records: list[dict[str, object]]) -> None:
    """Write the file the way another process would: wholesale, from outside."""
    path.write_text(json.dumps({"version": 1, "instances": records}), encoding="utf-8")


def _row(session: str, handle: str) -> dict[str, object]:
    return {
        "kind": "cli",
        "sessionKey": session,
        "agent": "Raven-Research",
        "handle": handle,
        "createdAtMs": 1,
        "updatedAtMs": 1,
    }


class _ObservedLock:
    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.entered = 0
        self.entered_event = threading.Event()

    def __enter__(self) -> Any:
        self.entered += 1
        self.entered_event.set()
        return self._inner.__enter__()

    def __exit__(self, *exc: object) -> Any:
        return self._inner.__exit__(*exc)

    def acquire(self, *args: Any, **kwargs: Any) -> bool:
        return self._inner.acquire(*args, **kwargs)

    def release(self) -> None:
        self._inner.release()


class TestAWriteFromAnotherProcessIsPickedUp:
    def test_a_record_added_after_the_first_read_is_listed(self, tmp_path: Path) -> None:
        path = tmp_path / "reg.json"
        _write(path, [_row("s1", "first")])
        registry = InstanceRegistry(path)
        assert [r["handle"] for r in registry.list_instances("s1")] == ["first"]

        # The spawn's own process registers itself while the gateway is running.
        _write(path, [_row("s1", "first"), _row("s1", "second")])

        listed = sorted(str(r["handle"]) for r in registry.list_instances("s1"))
        assert listed == ["first", "second"], (
            "the gateway answered from the snapshot it loaded at startup, so a "
            "session's own sub-agents stayed invisible until it was restarted"
        )

    def test_a_session_that_did_not_exist_at_startup_is_found(self, tmp_path: Path) -> None:
        path = tmp_path / "reg.json"
        _write(path, [])
        registry = InstanceRegistry(path)
        assert registry.list_instances("later") == []

        _write(path, [_row("later", "ran-after-boot")])

        assert [r["handle"] for r in registry.list_instances("later")] == ["ran-after-boot"]


class TestOurOwnWritesDoNotCauseARereadThatLosesThem:
    @pytest.mark.asyncio
    async def test_a_commit_survives_the_next_read(self, tmp_path: Path) -> None:
        path = tmp_path / "reg.json"
        _write(path, [_row("s1", "first")])
        registry = InstanceRegistry(path)

        await registry.commit("s1", "Raven-Research", "mine", "agent-id-1")

        listed = sorted(str(r["handle"]) for r in registry.list_instances("s1"))
        assert listed == ["first", "mine"]

    @pytest.mark.asyncio
    async def test_a_commit_does_not_make_the_next_read_reparse(self, tmp_path: Path) -> None:
        """Our own write is not news. Without re-stamping after the flush, every
        write left the cache looking stale and the next read re-parsed the whole
        file -- on a registry that grows to thousands of rows."""
        path = tmp_path / "reg.json"
        _write(path, [_row("s1", "first")])
        registry = InstanceRegistry(path)
        registry.list_instances("s1")

        reads = 0
        real = Path.read_text

        def counted(self: Path, *a: object, **kw: object) -> str:
            nonlocal reads
            if self == path:
                reads += 1
            return real(self, *a, **kw)  # type: ignore[arg-type]

        await registry.commit("s1", "Raven-Research", "mine", "agent-id-1")
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(Path, "read_text", counted)
            registry.list_instances("s1")
        assert reads == 0

    @pytest.mark.asyncio
    async def test_a_commit_keeps_what_another_process_added_first(self, tmp_path: Path) -> None:
        """The reload is also what stops a stale cache overwriting the file.

        ``_flush`` writes the whole cached map back, so committing from a cache
        loaded before another process appended would drop that process's row.
        """
        path = tmp_path / "reg.json"
        _write(path, [_row("s1", "first")])
        registry = InstanceRegistry(path)
        registry.list_instances("s1")

        _write(path, [_row("s1", "first"), _row("s1", "from-elsewhere")])
        await registry.commit("s1", "Raven-Research", "mine", "agent-id-1")

        on_disk = json.loads(path.read_text(encoding="utf-8"))
        handles = sorted(str(r["handle"]) for r in on_disk["instances"])
        assert handles == ["first", "from-elsewhere", "mine"]


class TestARowTheFileCannotHoldGoesNoFurther:
    @pytest.mark.asyncio
    async def test_a_later_write_from_another_session_still_lands(self, tmp_path: Path) -> None:
        """A text the file cannot encode fails its own write, and that write alone.

        Every session of the process shares the cache, and ``_flush`` writes the whole of it
        back: a row left in it after its own write failed made every later write fail the same
        way, whichever session made it, until the process restarted.
        """
        path = tmp_path / "reg.json"
        _write(path, [_row("s1", "first")])
        registry = InstanceRegistry(path)
        unencodable = "asks how " + chr(0xD83D) + " to configure it"

        with pytest.raises(UnicodeEncodeError):
            await registry.upsert_dag_node(
                "s2", "r1", "triage", "Raven-Research", "completed", route_evidence=unencodable
            )
        await registry.commit("s1", "Raven-Research", "mine", "agent-id-1")

        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert sorted(str(r["handle"]) for r in on_disk["instances"]) == ["first", "mine"]
        assert registry.list_instances("s2") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["spawn", "link", "unbind", "forget", "delete_session"])
async def test_failed_write_is_not_persisted_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    await reg.commit("s1", "agent", "h1", "aid-1")
    await reg.upsert_spawn("s1", "agent", "h1", "idle")
    before = reg.list_instances("s1")[0].copy()
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    if operation == "spawn":
        await reg.upsert_spawn("s1", "agent", "h1", "running")
    elif operation == "link":
        await reg.link_dag_node("s1", "agent", "h1", "run", "node")
    elif operation == "unbind":
        assert await reg.unbind("s1", "agent", "h1") is False
    elif operation == "forget":
        assert await reg.forget("s1", "agent", "h1") is False
    else:
        assert await reg.delete_session("s1") == 0
    assert reg.list_instances("s1") == [before]
    monkeypatch.setattr(reg, "_flush", real_flush)
    await reg.upsert_spawn("s1", "agent", "h2", "idle")
    assert next(row for row in InstanceRegistry(path).list_instances("s1") if row["handle"] == "h1") == before


@pytest.mark.asyncio
async def test_a_failed_commit_stays_live_in_process_and_persists_on_a_later_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-strict commit is best-effort: the mapping it wrote stays readable in
    this process, and the next successful flush carries it to disk. A strict
    writer, which reports the binding onward, is the one that must claim none."""
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-1")
    assert await reg.lookup("s1", "agent", "h1") == "aid-1"
    monkeypatch.setattr(reg, "_flush", real_flush)
    await reg.upsert_spawn("s1", "agent", "h2", "idle")
    on_disk = InstanceRegistry(path).list_instances("s1")
    held = next(row for row in on_disk if row["handle"] == "h1")
    assert held["agentId"] == "aid-1"


@pytest.mark.asyncio
async def test_a_failed_commit_stays_live_across_a_conflict_and_a_stamp_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cache invalidation (a CAS conflict or any other failed write) must not
    drop a non-strict mapping whose flush failed: it stays live here and the
    next successful flush carries it to disk."""
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-1")
    assert await reg.lookup("s1", "agent", "h1") == "aid-1"

    await InstanceRegistry(path).upsert_spawn("s1", "agent", "other", "idle")
    with pytest.raises(instances_mod.RegistryConflictError):
        await reg.cancel_spawn_entry("s1", "agent", "h1", expected={"stale": True})
    assert await reg.lookup("s1", "agent", "h1") == "aid-1", "the failed mapping survived the invalidation"

    monkeypatch.setattr(reg, "_flush", real_flush)
    await reg.upsert_spawn("s1", "agent", "h2", "idle")
    rows = {row["handle"]: row for row in InstanceRegistry(path).list_instances("s1")}
    assert rows["h1"]["agentId"] == "aid-1"
    assert set(rows) == {"h1", "other", "h2"}


@pytest.mark.asyncio
async def test_a_failed_commit_does_not_cover_a_newer_row_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed flush leaves the local binding live in-process, but a newer row
    another process wrote for the same key owns the mapping on the next read."""
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-old")
    assert await reg.lookup("s1", "agent", "h1") == "aid-old"

    newer = {
        "kind": "cli",
        "sessionKey": "s1",
        "agent": "agent",
        "handle": "h1",
        "agentId": "aid-new",
        "createdAtMs": 1,
        "updatedAtMs": 10**15,
    }
    _write(path, [newer])
    assert await reg.lookup("s1", "agent", "h1") == "aid-new"
    assert ("s1", "agent", "h1") not in reg._unflushed

    monkeypatch.setattr(reg, "_flush", real_flush)
    await reg.upsert_spawn("s1", "agent", "h2", "idle")
    rows = {row["handle"]: row for row in InstanceRegistry(path).list_instances("s1")}
    assert rows["h1"]["agentId"] == "aid-new"
    assert set(rows) == {"h1", "h2"}


@pytest.mark.asyncio
async def test_a_failed_commit_does_not_resurrect_a_row_deleted_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successful read that no longer holds the prior row is a deletion: it
    owns the mapping over a pending failed flush."""
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    await reg.commit("s1", "agent", "h1", "aid-new")
    key = ("s1", "agent", "h1")
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-old")
    assert key in reg._unflushed

    assert await InstanceRegistry(path).forget("s1", "agent", "h1") is True
    assert await reg.lookup("s1", "agent", "h1") is None
    assert key not in reg._unflushed
    assert key not in reg._unflushed_prior

    monkeypatch.setattr(reg, "_flush", real_flush)
    await reg.upsert_spawn("s1", "agent", "h2", "idle")
    rows = {row["handle"]: row for row in InstanceRegistry(path).list_instances("s1")}
    assert set(rows) == {"h2"}


@pytest.mark.asyncio
async def test_a_failed_commit_keeps_its_overlay_when_the_registry_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unreadable file is not evidence that the prior row changed."""
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    await reg.commit("s1", "agent", "h1", "aid-new")
    key = ("s1", "agent", "h1")
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-old")

    path.write_text("{ not json", encoding="utf-8")
    assert await reg.lookup("s1", "agent", "h1") == "aid-old"
    assert key in reg._unflushed
    assert key in reg._unflushed_prior


@pytest.mark.asyncio
async def test_a_failed_commit_keeps_its_overlay_when_the_registry_is_not_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A decode failure is a failed read too: it neither raises nor drops the overlay."""
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    await reg.commit("s1", "agent", "h1", "aid-new")
    key = ("s1", "agent", "h1")
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-old")

    path.write_bytes(b'{"version": 1, "instances": [\xff]}')
    assert await reg.lookup("s1", "agent", "h1") == "aid-old"
    assert [(row["handle"], row["agentId"]) for row in reg.list_instances("s1")] == [("h1", "aid-old")]
    assert key in reg._unflushed
    assert key in reg._unflushed_prior


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "corrupt",
    [
        b"{ not json",
        b'{"version": 1, "instances": [\xff]}',
        b'{"version": 1, "instances": {}}',
        b'{"version": 1, "instances": "not a list"}',
        b'{"version": 1, "instances": 7}',
        b"{}",
        b'{"version": 1}',
        b"[]",
    ],
)
async def test_a_write_after_an_unreadable_registry_does_not_replace_it(tmp_path: Path, corrupt: bytes) -> None:
    path = tmp_path / "reg.json"
    registry = InstanceRegistry(path)
    _write(path, [_row("s1", "h1"), _row("s2", "h2")])
    path.write_bytes(corrupt)

    await registry.upsert_spawn("s1", "agent", "h3", "idle")
    assert path.read_bytes() == corrupt

    update = dict(
        session_key="s1",
        run_id="r1",
        node_id="n1",
        agent="agent",
        status="running",
    )
    assert await registry.upsert_dag_nodes([update]) is False
    assert path.read_bytes() == corrupt

    _write(path, [_row("s1", "h1"), _row("s2", "h2")])
    await registry.upsert_spawn("s1", "agent", "h3", "idle")
    rows = InstanceRegistry(path).list_instances()
    assert {row["handle"] for row in rows} == {"h1", "h2", "h3"}


@pytest.mark.asyncio
async def test_a_failed_read_is_not_cached_for_the_next_read(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    row = {
        "kind": "cli",
        "sessionKey": "s1",
        "agent": "agent",
        "handle": "h1",
        "agentId": "aid-1",
        "createdAtMs": 1,
        "updatedAtMs": 1,
    }
    valid = json.dumps({"version": 1, "instances": [row]}, indent=2, ensure_ascii=False)
    path.write_bytes(valid.encode("utf-8"))
    before = path.stat()
    broken = "{" + " " * (len(valid) - 1)
    path.write_bytes(broken.encode("utf-8"))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    registry = InstanceRegistry(path)

    assert await registry.lookup("s1", "agent", "h1") is None

    path.write_bytes(valid.encode("utf-8"))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    assert await registry.lookup("s1", "agent", "h1") == "aid-1"


@pytest.mark.asyncio
async def test_list_instances_fallback_applies_the_overlay_while_the_state_lock_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    await reg.commit("s1", "agent", "h1", "aid-new")
    prior = InstanceRegistry(path).list_instances("s1")[0]
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-old")
    _write(path, [prior])

    reg._state_lock.acquire()
    try:
        rows = reg.list_instances("s1")
    finally:
        reg._state_lock.release()
    assert [(row["handle"], row["agentId"]) for row in rows] == [("h1", "aid-old")]


def test_list_instances_waits_for_the_overlay_lock_before_using_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "reg.json"
    _write(path, [_row("s1", "h1")])
    reg = InstanceRegistry(path)
    assert [row["handle"] for row in reg.list_instances("s1")] == ["h1"]

    real_lock = reg._overlay_lock
    observed = _ObservedLock(real_lock)
    monkeypatch.setattr(reg, "_overlay_lock", observed)
    rows: list[dict[str, Any]] = []
    errors: list[Exception] = []

    def read() -> None:
        try:
            rows.extend(reg.list_instances("s1"))
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion below
            errors.append(exc)

    real_lock.acquire()
    reader = threading.Thread(target=read)
    try:
        reader.start()
        assert observed.entered_event.wait(2.0), "the snapshot was read without the overlay lock"
        assert reader.is_alive()
    finally:
        real_lock.release()
        reader.join(2.0)
    assert not reader.is_alive()
    assert errors == []
    assert [row["handle"] for row in rows] == ["h1"]


def test_read_records_waits_for_the_state_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "reg.json"
    _write(path, [{**_row("s1", "h1"), "agent": "agent", "agentId": "aid-1"}])
    registry = InstanceRegistry(path)
    real_lock = registry._state_lock
    observed = _ObservedLock(real_lock)
    monkeypatch.setattr(registry, "_state_lock", observed)
    rows: list[dict[tuple[str, str, str], dict[str, Any]]] = []
    errors: list[Exception] = []

    def read() -> None:
        try:
            rows.append(registry.read_records())
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion below
            errors.append(exc)

    real_lock.acquire()
    reader = threading.Thread(target=read)
    try:
        reader.start()
        assert observed.entered_event.wait(2.0), "read_records did not take the state lock"
        assert reader.is_alive()
    finally:
        real_lock.release()
        reader.join(2.0)
    assert not reader.is_alive()
    assert errors == []
    assert [row["handle"] for row in rows[0].values()] == ["h1"]


def test_read_records_returns_detached_copies(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    _write(
        path,
        [
            {
                **_row("s1", "h1"),
                "agent": "agent",
                "agentId": "aid-1",
                "selectedRoutes": ["a"],
                "attemptAgents": ["alpha"],
            }
        ],
    )
    registry = InstanceRegistry(path)
    key = ("s1", "agent", "h1")

    records = registry.read_records()
    records[key]["agentId"] = "mutated"
    records[key]["selectedRoutes"].append("mutated")
    records[key]["attemptAgents"].append("mutated")
    records[("s1", "agent", "other")] = {"handle": "other"}

    fresh = registry.read_records()
    assert fresh[key]["agentId"] == "aid-1"
    assert fresh[key]["selectedRoutes"] == ["a"]
    assert fresh[key]["attemptAgents"] == ["alpha"]
    assert ("s1", "agent", "other") not in fresh


def test_list_instances_and_spawn_entry_return_detached_copies(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    _write(
        path,
        [
            {
                **_row("s1", "h1"),
                "agent": "agent",
                "agentId": "aid-1",
                "selectedRoutes": ["a"],
                "attemptAgents": ["alpha"],
            }
        ],
    )
    registry = InstanceRegistry(path)

    listed = registry.list_instances("s1")
    assert len(listed) == 1
    listed[0]["selectedRoutes"].append("mutated")
    listed[0]["attemptAgents"].append("mutated")

    entry = registry.spawn_entry("s1", "agent", "h1")
    assert entry is not None
    entry["selectedRoutes"].append("mutated")
    entry["attemptAgents"].append("mutated")

    fresh_listed = registry.list_instances("s1")
    assert len(fresh_listed) == 1
    assert fresh_listed[0]["selectedRoutes"] == ["a"]
    assert fresh_listed[0]["attemptAgents"] == ["alpha"]
    fresh_entry = registry.spawn_entry("s1", "agent", "h1")
    assert fresh_entry is not None
    assert fresh_entry["selectedRoutes"] == ["a"]
    assert fresh_entry["attemptAgents"] == ["alpha"]


def test_list_instances_state_lock_branch_returns_detached_copies(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    _write(
        path,
        [
            {
                **_row("s1", "h1"),
                "agent": "agent",
                "agentId": "aid-1",
                "selectedRoutes": ["a"],
                "attemptAgents": ["alpha"],
            }
        ],
    )
    registry = InstanceRegistry(path)

    listed = registry.list_instances("s1")
    assert len(listed) == 1
    listed[0]["selectedRoutes"].append("mutated")
    listed[0]["attemptAgents"].append("mutated")

    fresh = registry.read_records()
    assert fresh[("s1", "agent", "h1")]["selectedRoutes"] == ["a"]
    assert fresh[("s1", "agent", "h1")]["attemptAgents"] == ["alpha"]


def test_list_instances_snapshot_branch_returns_detached_copies(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    _write(
        path,
        [
            {
                **_row("s1", "h1"),
                "agent": "agent",
                "agentId": "aid-1",
                "selectedRoutes": ["a"],
                "attemptAgents": ["alpha"],
            }
        ],
    )
    registry = InstanceRegistry(path)
    assert len(registry.list_instances("s1")) == 1

    listed = registry.list_instances("s1")
    assert len(listed) == 1
    listed[0]["selectedRoutes"].append("mutated")
    listed[0]["attemptAgents"].append("mutated")

    fresh = registry.list_instances("s1")
    assert len(fresh) == 1
    assert fresh[0]["selectedRoutes"] == ["a"]
    assert fresh[0]["attemptAgents"] == ["alpha"]


def test_list_instances_fallback_branch_returns_detached_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "reg.json"
    _write(
        path,
        [
            {
                **_row("s1", "h1"),
                "agent": "agent",
                "agentId": "aid-1",
                "selectedRoutes": ["a"],
                "attemptAgents": ["alpha"],
            }
        ],
    )
    registry = InstanceRegistry(path)
    reads: list[dict[tuple[str, str, str], dict[str, Any]]] = []
    real_read = registry._read_disk_records

    def captured():
        stamp, records, read_ok = real_read()
        reads.append(records)
        return stamp, records, read_ok

    monkeypatch.setattr(registry, "_read_disk_records", captured)

    registry._state_lock.acquire()
    try:
        listed = registry.list_instances("s1")
    finally:
        registry._state_lock.release()
    assert len(listed) == 1
    listed[0]["selectedRoutes"].append("mutated")
    listed[0]["attemptAgents"].append("mutated")

    assert len(reads) == 1
    held = reads[0][("s1", "agent", "h1")]
    assert held["selectedRoutes"] == ["a"]
    assert held["attemptAgents"] == ["alpha"]


def test_bind_reads_and_stores_the_overlay_under_the_overlay_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = InstanceRegistry(tmp_path / "reg.json")
    overlay = _ObservedLock(registry._overlay_lock)
    monkeypatch.setattr(registry, "_overlay_lock", overlay)
    key = ("s1", "agent", "h1")
    records = {
        key: {
            "kind": "cli",
            "sessionKey": "s1",
            "agent": "agent",
            "handle": "h1",
            "agentId": "aid-old",
            "createdAtMs": 1,
            "updatedAtMs": 1,
        }
    }
    seen: list[int] = []

    def fail_commit() -> None:
        seen.append(overlay.entered)
        raise OSError("disk failure")

    monkeypatch.setattr(registry, "_commit", fail_commit)
    registry._bind(records, key, "aid-new", "cli")

    assert seen == [1]
    assert overlay.entered == 2
    assert registry._unflushed[key]["agentId"] == "aid-new"
    assert registry._unflushed_prior[key]["agentId"] == "aid-old"


def test_invalidate_cache_clears_the_snapshot_under_the_overlay_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = InstanceRegistry(tmp_path / "reg.json")
    overlay = _ObservedLock(registry._overlay_lock)
    monkeypatch.setattr(registry, "_overlay_lock", overlay)
    registry._records = {("s1", "agent", "h1"): {"handle": "h1"}}
    registry._stamp = (1, 1)
    registry._snapshot = ((1, 1), ({"handle": "h1"},))

    registry._invalidate_cache()

    assert overlay.entered == 1
    assert registry._records is None
    assert registry._stamp is None
    assert registry._snapshot is None


@pytest.mark.asyncio
@pytest.mark.parametrize("same_stamp", [False, True])
@pytest.mark.parametrize("reader", ["lookup", "list_instances", "spawn_entry"])
async def test_a_failed_commit_lets_an_equal_timestamp_disk_row_win(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_stamp: bool, reader: str
) -> None:
    """Another writer's row owns the mapping at an equal updatedAtMs too, even
    when the rewrite has the same length and restores the cached mtime stamp,
    for every read path that exposes the mapping."""
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    await reg.commit("s1", "agent", "h1", "aid-new")
    before = path.stat()
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-old")
    key = ("s1", "agent", "h1")
    local = dict(reg._unflushed[key])
    disk_row = {
        "kind": "cli",
        "sessionKey": "s1",
        "agent": "agent",
        "handle": "h1",
        "agentId": "aid-oth",
        "createdAtMs": local["createdAtMs"],
        "updatedAtMs": local["updatedAtMs"],
    }
    path.write_text(json.dumps({"version": 1, "instances": [disk_row]}, indent=2, ensure_ascii=False), encoding="utf-8")
    if same_stamp:
        assert path.stat().st_size == before.st_size
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert reg._file_stamp() == reg._stamp, "the cached stamp cannot see the rewrite"

    if reader == "lookup":
        assert await reg.lookup("s1", "agent", "h1") == "aid-oth"
    elif reader == "list_instances":
        assert [(r["handle"], r["agentId"]) for r in reg.list_instances("s1")] == [("h1", "aid-oth")]
    else:
        entry = reg.spawn_entry("s1", "agent", "h1")
        assert entry is not None and entry["agentId"] == "aid-oth"
    assert key not in reg._unflushed
    assert key not in reg._unflushed_prior

    monkeypatch.setattr(reg, "_flush", real_flush)
    await reg.upsert_spawn("s1", "agent", "h2", "idle")
    rows = {row["handle"]: row for row in InstanceRegistry(path).list_instances("s1")}
    assert rows["h1"]["agentId"] == "aid-oth"
    assert set(rows) == {"h1", "h2"}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["strict", "unencodable"])
async def test_a_strict_or_unencodable_failure_keeps_an_unrelated_failed_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A strict or unserialisable write drops only its own key from both overlay
    maps: the failing key had a failed non-strict mapping and prior row, and an
    unrelated failed non-strict mapping stays live and reaches disk on the next
    flush."""
    path = tmp_path / "reg.json"
    reg = InstanceRegistry(path)
    await reg.commit("s1", "agent", "h1", "aid-h1")
    await reg.commit("s1", "agent", "h2", "aid-h2")
    disk_rows = {row["handle"]: row for row in InstanceRegistry(path).list_instances("s1")}
    key_h1 = ("s1", "agent", "h1")
    key_h2 = ("s1", "agent", "h2")
    real_flush = reg._flush

    def fail() -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(reg, "_flush", fail)
    await reg.commit("s1", "agent", "h1", "aid-h1-failed")
    await reg.commit("s1", "agent", "h2", "aid-h2-failed")
    assert key_h1 in reg._unflushed and key_h2 in reg._unflushed
    assert reg._unflushed_prior[key_h1] == disk_rows["h1"]
    assert reg._unflushed_prior[key_h2] == disk_rows["h2"]

    if failure == "strict":
        with pytest.raises(OSError):
            await reg.bind_if_absent("s1", "agent", "h2", "aid-h2-failed")
    else:
        monkeypatch.setattr(reg, "_flush", real_flush)
        unencodable = "aid-" + chr(0xD83D)
        with pytest.raises(UnicodeEncodeError):
            await reg.commit("s1", "agent", "h2", unencodable)
    assert key_h2 not in reg._unflushed
    assert key_h2 not in reg._unflushed_prior
    assert key_h1 in reg._unflushed
    assert key_h1 in reg._unflushed_prior
    assert reg._unflushed_prior[key_h1] == disk_rows["h1"]

    monkeypatch.setattr(reg, "_flush", real_flush)
    await reg.upsert_spawn("s1", "agent", "h3", "idle")
    rows = {row["handle"]: row for row in InstanceRegistry(path).list_instances("s1")}
    assert rows["h1"]["agentId"] == "aid-h1-failed"
    assert rows["h2"]["agentId"] == "aid-h2"
    assert set(rows) == {"h1", "h2", "h3"}


@pytest.mark.asyncio
async def test_cancel_before_commit_cannot_write_later(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reg = InstanceRegistry(tmp_path / "reg.json")
    entered = threading.Event()
    release = threading.Event()
    done = threading.Event()
    real_load = reg._load

    def blocked_load():
        entered.set()
        try:
            assert release.wait(5)
            return real_load()
        finally:
            done.set()

    monkeypatch.setattr(reg, "_load", blocked_load)
    task = asyncio.create_task(reg.upsert_spawn("s1", "agent", "late", "running"))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    assert await asyncio.to_thread(done.wait, 2)
    monkeypatch.setattr(reg, "_load", real_load)
    await reg.upsert_spawn("s1", "agent", "other", "idle")
    assert [row["handle"] for row in InstanceRegistry(reg._path).list_instances("s1")] == ["other"]


@pytest.mark.asyncio
async def test_expired_lock_wait_aborts_before_commit(tmp_path: Path) -> None:
    from raven.utils.portable_lock import LockTimeoutError, file_lock

    reg_path = tmp_path / "reg.json"
    lock_path = reg_path.parent / ".lock" / (reg_path.name + ".lock")
    reg = InstanceRegistry(reg_path)
    await reg.upsert_spawn("s1", "agent", "seed", "idle")

    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with file_lock(lock_path):
            held.set()
            release.wait(5.0)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(2.0)
    try:
        with instances_mod.bounded_write_lock(0.15):
            with pytest.raises((TimeoutError, LockTimeoutError)):
                await asyncio.wait_for(reg.upsert_spawn("s1", "agent", "late", "running"), timeout=0.15)
    finally:
        release.set()
        holder.join(2.0)

    await asyncio.sleep(0.05)
    assert [row["handle"] for row in InstanceRegistry(reg_path).list_instances("s1")] == ["seed"]


@pytest.mark.asyncio
async def test_cancelled_worker_waits_for_held_flush_without_blocking_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = InstanceRegistry(tmp_path / "reg.json")
    entered = threading.Event()
    release = threading.Event()
    flushed = threading.Event()
    watchdog_fired = threading.Event()
    real_flush = reg._flush
    real_to_thread = asyncio.to_thread
    real_shield = asyncio.shield
    worker = None
    cancelled_worker_waits = 0

    def slow_flush() -> None:
        entered.set()
        assert release.wait(5)
        real_flush()
        flushed.set()

    async def tracked_to_thread(fn, *args, **kwargs):
        nonlocal worker
        if fn.__name__ == "_run_txn":
            worker = asyncio.current_task()
        return await real_to_thread(fn, *args, **kwargs)

    def checked_shield(arg):
        nonlocal cancelled_worker_waits
        if arg is worker and worker is not None and worker.cancelled():
            cancelled_worker_waits += 1
            assert cancelled_worker_waits < 100, "spinning on cancelled worker task"
        return real_shield(arg)

    def watchdog() -> None:
        if entered.wait(2) and not release.wait(2):
            watchdog_fired.set()
            release.set()

    monkeypatch.setattr(reg, "_flush", slow_flush)
    monkeypatch.setattr(asyncio, "to_thread", tracked_to_thread)
    monkeypatch.setattr(asyncio, "shield", checked_shield)
    guard = threading.Thread(target=watchdog, daemon=True)
    guard.start()
    writer = asyncio.create_task(reg.upsert_spawn("s1", "agent", "h1", "idle"))
    try:
        assert await real_to_thread(entered.wait, 2)
        assert worker is not None
        worker.cancel()
        await asyncio.sleep(0.05)
        assert not watchdog_fired.is_set()
        assert not flushed.is_set()
        assert not writer.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(writer, 2)
        assert flushed.is_set()
        assert [row["handle"] for row in InstanceRegistry(reg._path).list_instances("s1")] == ["h1"]
    finally:
        release.set()
        await asyncio.gather(writer, return_exceptions=True)
        guard.join(2)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["commit", "bind_if_absent"])
async def test_cancel_during_an_unbounded_commit_is_raised_after_it_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """``commit`` and ``bind_if_absent`` use no ``bounded_write_lock``; the registry
    must return the cancellation itself instead of reporting a completed write."""
    reg = InstanceRegistry(tmp_path / "reg.json")
    entered = threading.Event()
    release = threading.Event()
    real_flush = reg._flush

    def blocked_flush() -> None:
        entered.set()
        assert release.wait(5)
        real_flush()

    monkeypatch.setattr(reg, "_flush", blocked_flush)
    write = (
        reg.commit("s1", "agent", "h1", "aid-1")
        if operation == "commit"
        else reg.bind_if_absent("s1", "agent", "h1", "aid-1")
    )
    task = asyncio.create_task(write)
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0.05)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await reg.lookup("s1", "agent", "h1") == "aid-1"
    assert [row["handle"] for row in InstanceRegistry(reg._path).list_instances("s1")] == ["h1"]


@pytest.mark.asyncio
async def test_slow_commit_settles_after_timeout_without_blocking_rpc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.rpc.methods.instances import instances_list

    reg = InstanceRegistry(tmp_path / "reg.json")
    await reg.upsert_spawn("s1", "agent", "seed", "idle")
    monkeypatch.setattr(instances_mod, "_registry", reg)
    entered = threading.Event()
    release = threading.Event()
    real_flush = reg._flush

    def slow_flush() -> None:
        entered.set()
        assert release.wait(6)
        real_flush()

    monkeypatch.setattr(reg, "_flush", slow_flush)

    async def write() -> None:
        with instances_mod.bounded_write_lock(2.0):
            await asyncio.wait_for(reg.upsert_spawn("s1", "agent", "h1", "idle"), timeout=2.0)

    writer = asyncio.create_task(write())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        # While _flush() is stalled past 2.0s, both sync list_instances and
        # async instances_list RPC return immediately from the committed snapshot.
        mid_rpc = await asyncio.wait_for(instances_list({"session_key": "s1"}), timeout=0.5)
        assert [row["handle"] for row in mid_rpc["instances"]] == ["seed"]
        await asyncio.sleep(2.2)
        assert not writer.done()
        mid_rpc_after_timeout = await asyncio.wait_for(instances_list({"session_key": "s1"}), timeout=0.5)
        assert [row["handle"] for row in mid_rpc_after_timeout["instances"]] == ["seed"]
    finally:
        release.set()
        await writer
    after_rpc = await asyncio.wait_for(instances_list({"session_key": "s1"}), timeout=1.0)
    assert sorted(row["handle"] for row in after_rpc["instances"]) == ["h1", "seed"]
    assert sorted(row["handle"] for row in InstanceRegistry(reg._path).list_instances("s1")) == ["h1", "seed"]


class TestARowWrittenUnderAFormerNameOfItsAgent:
    """The generic agent was renamed, ``raven`` -> ``Raven`` -> ``Raven-General``,
    and the rename itself rewrote nothing here: a row keeps its former name on disk
    until the registry's next write, which saves every loaded row under the current
    one. A spawn continuing one of its instances asks
    under the current name, and has to reach the session the old row bound -- or
    the instance silently restarts without its context."""

    @staticmethod
    def _old_row(agent: str, *, updated: int = 1, agent_id: str = "sess-1") -> dict[str, object]:
        return {
            "kind": "acp",
            "sessionKey": "s1",
            "agent": agent,
            "handle": "h1",
            "agentId": agent_id,
            "createdAtMs": 1,
            "updatedAtMs": updated,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("former", ["raven", "Raven"])
    async def test_a_lookup_under_the_current_name_finds_it(self, tmp_path: Path, former: str) -> None:
        path = tmp_path / "reg.json"
        _write(path, [self._old_row(former)])

        assert await InstanceRegistry(path).lookup("s1", GENERIC_AGENT, "h1", kind="acp") == "sess-1"

    def test_it_is_listed_under_the_current_name(self, tmp_path: Path) -> None:
        path = tmp_path / "reg.json"
        _write(path, [self._old_row("Raven")])

        assert [r["agent"] for r in InstanceRegistry(path).list_instances("s1")] == [GENERIC_AGENT]

    def test_two_spellings_of_one_instance_keep_the_newer(self, tmp_path: Path) -> None:
        """The first rename could leave both: the old row, and the one a later
        resume wrote under the then-current name."""
        path = tmp_path / "reg.json"
        _write(
            path,
            [self._old_row("Raven", updated=5, agent_id="newer"), self._old_row("raven", updated=2, agent_id="older")],
        )

        (row,) = InstanceRegistry(path).list_instances("s1")
        assert row["agentId"] == "newer"

    @pytest.mark.parametrize("former", ["raven", "Raven"])
    async def test_alias_binding_reads_and_writes_agree_before_and_after_reload(self, tmp_path: Path, former: str):
        path = tmp_path / "reg.json"
        registry = InstanceRegistry(path)
        await registry.commit("s1", former, "h1", "sess-1", kind="acp")

        for reader in (registry, InstanceRegistry(path)):
            for name in (GENERIC_AGENT, "Raven", "raven"):
                assert await reader.lookup("s1", name, "h1", kind="acp") == "sess-1"
        assert await registry.bind_if_absent("s1", GENERIC_AGENT, "h1", "other", kind="acp") == "sess-1"
        assert await registry.unbind("s1", former, "h1")
        assert await registry.lookup("s1", GENERIC_AGENT, "h1", kind="acp") is None
        assert await registry.forget("s1", former, "h1")
        assert InstanceRegistry(path).list_instances("s1") == []

    @pytest.mark.parametrize("former", ["raven", "Raven"])
    async def test_alias_status_and_dag_link_update_the_existing_record(self, tmp_path: Path, former: str):
        path = tmp_path / "reg.json"
        _write(path, [self._old_row(former)])
        registry = InstanceRegistry(path)

        await registry.upsert_spawn("s1", former, "h1", "running")
        await registry.link_dag_node("s1", former, "h1", "run1", "node1")

        for reader in (registry, InstanceRegistry(path)):
            (record,) = reader.list_instances("s1")
            assert (record["agent"], record["agentId"], record["kind"]) == (GENERIC_AGENT, "sess-1", "acp")
            assert (record["status"], record["runId"], record["nodeId"]) == ("running", "run1", "node1")

        await registry.upsert_dag_node("s1", "run1", "node1", former, "running")
        await registry.upsert_dag_node("s1", "run1", "node1", GENERIC_AGENT, "completed")
        assert len(registry.list_instances("s1")) == 2
        assert {record["agent"] for record in registry.list_instances("s1")} == {GENERIC_AGENT}


class TestMovingADagNodeRowToAnotherAgent:
    """A node's ``dag-node`` row is keyed by agent, so a reassigned node that only
    wrote a row under its new agent would be listed twice: the old row is still
    there. The move writes the new row and drops the old one in one transaction.

    The row's ``handle`` is synthetic (``<run>/<node>``) and cannot say which
    instance the node actually ran on, so a moved row carries ``nodeInstance``
    and ``nodeInstanceAuto`` beside the attempt history.
    """

    @staticmethod
    async def _alpha_row(registry: InstanceRegistry) -> int:
        await registry.upsert_dag_node("s1", "r1", "fix", "alpha", "exception", selected_routes=[])
        await registry.link_dag_node("s1", "alpha", "fix-h", "r1", "fix")
        return int(next(r for r in registry.list_instances("s1") if r.get("kind") == "dag-node")["createdAtMs"])

    @pytest.mark.asyncio
    async def test_a_move_leaves_one_row_under_the_new_agent_with_its_creation_time_and_history(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "reg.json"
        registry = InstanceRegistry(path)
        created_before = await self._alpha_row(registry)

        await registry.move_dag_node(
            "s1",
            run_id="r1",
            node_id="fix",
            old_agent="alpha",
            new_agent="beta",
            status="running",
            instance="fix-minted",
            instance_auto=True,
            attempt_agents=["alpha", "beta"],
        )

        rows = InstanceRegistry(path).list_instances("s1")
        moved = [r for r in rows if r.get("kind") == "dag-node" and r.get("nodeId") == "fix"]
        assert len(moved) == 1
        moved = moved[0]
        assert moved["agent"] == "beta"
        assert moved["createdAtMs"] == created_before
        assert moved["attemptAgents"] == ["alpha", "beta"]
        assert moved["selectedRoutes"] == []
        assert (moved["nodeInstance"], moved["nodeInstanceAuto"]) == ("fix-minted", True)

    @pytest.mark.asyncio
    async def test_a_move_does_not_carry_the_native_session_binding(self, tmp_path: Path) -> None:
        """The new agent's session is its own. Transplanting the old ``agentId``
        would make the destination resume a conversation it never had, so the
        row the move writes carries none and the new pair binds nothing."""
        path = tmp_path / "reg.json"
        _write(
            path,
            [
                {
                    "kind": "dag-node",
                    "sessionKey": "s1",
                    "agent": "alpha",
                    "handle": "r1/fix",
                    "runId": "r1",
                    "nodeId": "fix",
                    "status": "exception",
                    "agentId": "alpha-native-session",
                    "createdAtMs": 1,
                    "updatedAtMs": 1,
                }
            ],
        )
        registry = InstanceRegistry(path)

        await registry.move_dag_node(
            "s1",
            run_id="r1",
            node_id="fix",
            old_agent="alpha",
            new_agent="beta",
            status="running",
            instance="fix-minted",
            instance_auto=True,
            attempt_agents=["alpha", "beta"],
        )

        moved = next(r for r in InstanceRegistry(path).list_instances("s1") if r.get("kind") == "dag-node")
        assert "agentId" not in moved
        assert await registry.lookup("s1", "beta", "fix-minted") is None
        assert await registry.lookup("s1", "beta", "r1/fix", kind="dag-node") is None

    @pytest.mark.asyncio
    async def test_a_move_keeps_the_branch_outcome_it_was_not_told_again(self, tmp_path: Path) -> None:
        """A branch's selection is the node's, not the attempt's: the move is a
        status change and must not erase what the branch already decided."""
        path = tmp_path / "reg.json"
        registry = InstanceRegistry(path)
        await registry.upsert_dag_node(
            "s1", "r1", "fix", "alpha", "exception", reason="when_false", route_evidence="it said so"
        )
        await registry.upsert_dag_node("s1", "r1", "fix", "alpha", "exception", selected_routes=["docs"])

        await registry.move_dag_node(
            "s1",
            run_id="r1",
            node_id="fix",
            old_agent="alpha",
            new_agent="beta",
            status="running",
            instance=None,
            instance_auto=False,
            attempt_agents=["alpha", "beta"],
        )

        moved = next(r for r in InstanceRegistry(path).list_instances("s1") if r.get("kind") == "dag-node")
        assert moved["selectedRoutes"] == ["docs"]

    @pytest.mark.asyncio
    async def test_a_move_does_not_restore_a_stale_snapshot_over_unrelated_writes(self, tmp_path: Path) -> None:
        """The registry is read-modify-written by several processes. A move made
        from a cache loaded before another process appended must not flush that
        older map back and drop the other row."""
        path = tmp_path / "reg.json"
        _write(path, [_row("s1", "first")])
        registry = InstanceRegistry(path)
        await self._alpha_row(registry)
        await InstanceRegistry(path).commit("s1", "Raven-Research", "from-elsewhere", "agent-x")

        await registry.move_dag_node(
            "s1",
            run_id="r1",
            node_id="fix",
            old_agent="alpha",
            new_agent="beta",
            status="running",
            instance=None,
            instance_auto=False,
            attempt_agents=["alpha", "beta"],
        )

        rows = InstanceRegistry(path).list_instances("s1")
        assert ("Raven-Research", "from-elsewhere") in {(r["agent"], r["handle"]) for r in rows}
        assert len([r for r in rows if r.get("kind") == "dag-node"]) == 1

    @pytest.mark.asyncio
    async def test_a_failed_move_keeps_the_previous_row_and_a_retry_is_idempotent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "reg.json"
        registry = InstanceRegistry(path)
        created_before = await self._alpha_row(registry)
        real = instances_mod.atomic_replace
        calls = {"n": 0}

        def failing(target: Path, text: str) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("no space left on device")
            real(target, text)

        monkeypatch.setattr(instances_mod, "atomic_replace", failing)
        arguments = {
            "run_id": "r1",
            "node_id": "fix",
            "old_agent": "alpha",
            "new_agent": "beta",
            "status": "running",
            "instance": "fix-minted",
            "instance_auto": True,
            "attempt_agents": ["alpha", "beta"],
        }
        with pytest.raises(OSError):
            await registry.move_dag_node("s1", **arguments)

        def on_disk() -> list[dict[str, object]]:
            return InstanceRegistry(path).list_instances("s1")

        # The transaction left the file as it was -- and the writer that failed
        # must not answer from the map it could not persist either, or a reader
        # sharing this process sees a row no other process can.
        for rows in (on_disk(), registry.list_instances("s1")):
            held = [r for r in rows if r.get("kind") == "dag-node"]
            assert len(held) == 1
            assert (held[0]["agent"], held[0].get("attemptAgents")) == ("alpha", None)

        await registry.move_dag_node("s1", **arguments)

        moved = [r for r in on_disk() if r.get("kind") == "dag-node"]
        assert len(moved) == 1
        assert (moved[0]["agent"], moved[0]["createdAtMs"]) == ("beta", created_before)

    @pytest.mark.asyncio
    async def test_a_moved_node_that_never_had_a_row_gets_one_under_the_target(self, tmp_path: Path) -> None:
        """A move accepted while a node was still pending writes its first row
        under the destination; there is no old row to drop."""
        path = tmp_path / "reg.json"

        await InstanceRegistry(path).move_dag_node(
            "s1",
            run_id="r1",
            node_id="fix",
            old_agent="alpha",
            new_agent="beta",
            status="running",
            instance=None,
            instance_auto=False,
            attempt_agents=["beta"],
        )

        (moved,) = InstanceRegistry(path).list_instances("s1")
        assert (moved["agent"], moved["runId"], moved["nodeId"]) == ("beta", "r1", "fix")
        assert moved["attemptAgents"] == ["beta"]


class TestRestoreDetectsAChangedRow:
    @pytest.mark.asyncio
    async def test_restore_spawn_entry_raises_conflict_and_keeps_a_newer_row(self, tmp_path: Path) -> None:
        path = tmp_path / "reg.json"
        registry = InstanceRegistry(path)
        await registry.upsert_spawn("s1", "agent", "h1", "pending")
        prior = registry.spawn_entry("s1", "agent", "h1")
        assert prior is not None
        receipt: list[dict[str, Any]] = []
        await registry.upsert_spawn("s1", "agent", "h1", "running", receipt=receipt)
        after = receipt[0]

        other = InstanceRegistry(path)
        await other.upsert_spawn("s1", "agent", "h1", "completed")
        newer = other.spawn_entry("s1", "agent", "h1")
        assert newer is not None and newer["status"] == "completed"

        with pytest.raises(instances_mod.RegistryConflictError):
            await registry.restore_spawn_entry("s1", "agent", "h1", prior, after=after)

        assert InstanceRegistry(path).spawn_entry("s1", "agent", "h1") == newer

    @pytest.mark.parametrize("entry", ["cancel_spawn_entry", "restore_spawn_entry", "restore_dag_node_move"])
    @pytest.mark.asyncio
    async def test_every_cas_entry_raises_conflict_for_a_same_length_rewrite_at_the_same_stamp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
    ) -> None:
        path = tmp_path / "reg.json"
        registry = InstanceRegistry(path)
        if entry == "cancel_spawn_entry":
            await registry.upsert_spawn("s1", "agent", "h1", "pending")
            expected = registry.spawn_entry("s1", "agent", "h1")
            assert expected is not None and expected["status"] == "pending"
            before = path.stat()
            other = InstanceRegistry(path)
            await other.upsert_spawn("s1", "agent", "h1", "running")
            changed = other.spawn_entry("s1", "agent", "h1")
            assert changed is not None and changed["status"] == "running"
            expected_rows = [changed]

            async def cas() -> None:
                await registry.cancel_spawn_entry("s1", "agent", "h1", expected=expected)

            def rows() -> list[dict[str, Any]]:
                return [r for r in InstanceRegistry(path).list_instances("s1") if r.get("handle") == "h1"]
        elif entry == "restore_spawn_entry":
            await registry.upsert_spawn("s1", "agent", "h1", "pending")
            prior = registry.spawn_entry("s1", "agent", "h1")
            assert prior is not None
            receipt: list[dict[str, Any]] = []
            await registry.upsert_spawn("s1", "agent", "h1", "running", receipt=receipt)
            after = receipt[0]
            before = path.stat()
            other = InstanceRegistry(path)
            await other.upsert_spawn("s1", "agent", "h1", "pending")
            changed = other.spawn_entry("s1", "agent", "h1")
            assert changed is not None and changed["status"] == "pending"
            expected_rows = [changed]

            async def cas() -> None:
                await registry.restore_spawn_entry("s1", "agent", "h1", prior, after=after)

            def rows() -> list[dict[str, Any]]:
                return [r for r in InstanceRegistry(path).list_instances("s1") if r.get("handle") == "h1"]
        else:
            await registry.upsert_dag_node("s1", "r1", "fix", "alpha", "exception")
            move_receipt: list[instances_mod.MoveReceipt] = []
            await registry.move_dag_node(
                "s1",
                run_id="r1",
                node_id="fix",
                old_agent="alpha",
                new_agent="beta",
                status="running",
                instance=None,
                instance_auto=False,
                attempt_agents=["alpha", "beta"],
                receipt=move_receipt,
            )
            before = path.stat()
            other = InstanceRegistry(path)
            await other.upsert_dag_node("s1", "r1", "fix", "beta", "pending", attempt_agents=["alpha", "beta"])
            expected_rows = [row for row in other.list_instances("s1") if row.get("kind") == "dag-node"]
            assert len(expected_rows) == 1 and expected_rows[0]["status"] == "pending"

            async def cas() -> None:
                await registry.restore_dag_node_move(move_receipt[0])

            def rows() -> list[dict[str, Any]]:
                return [r for r in InstanceRegistry(path).list_instances("s1") if r.get("kind") == "dag-node"]

        assert path.stat().st_size == before.st_size, "both rows must have the same length"
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert registry._file_stamp() == registry._stamp, "the cached stamp cannot see the rewrite"

        reads = 0
        real_read = registry._read_disk_records

        def counted_read():
            nonlocal reads
            reads += 1
            return real_read()

        flushes = 0
        real_flush = registry._flush

        def counted_flush() -> None:
            nonlocal flushes
            flushes += 1
            real_flush()

        monkeypatch.setattr(registry, "_read_disk_records", counted_read)
        monkeypatch.setattr(registry, "_flush", counted_flush)

        with pytest.raises(instances_mod.RegistryConflictError):
            await cas()

        assert reads == 1
        assert flushes == 0
        assert rows() == expected_rows

    @pytest.mark.asyncio
    async def test_restore_dag_node_move_raises_conflict_and_keeps_a_newer_row(self, tmp_path: Path) -> None:
        path = tmp_path / "reg.json"
        registry = InstanceRegistry(path)
        await registry.upsert_dag_node("s1", "r1", "fix", "alpha", "exception")
        receipt: list[instances_mod.MoveReceipt] = []
        await registry.move_dag_node(
            "s1",
            run_id="r1",
            node_id="fix",
            old_agent="alpha",
            new_agent="beta",
            status="running",
            instance=None,
            instance_auto=False,
            attempt_agents=["alpha", "beta"],
            receipt=receipt,
        )

        other = InstanceRegistry(path)
        await other.upsert_dag_node("s1", "r1", "fix", "beta", "completed")
        newer = [row for row in other.list_instances("s1") if row.get("kind") == "dag-node"]
        assert len(newer) == 1 and newer[0]["status"] == "completed"

        with pytest.raises(instances_mod.RegistryConflictError):
            await registry.restore_dag_node_move(receipt[0])

        assert [row for row in InstanceRegistry(path).list_instances("s1") if row.get("kind") == "dag-node"] == newer


class TestAttemptHistoryOnAStatusWrite:
    """``attemptAgents`` and the execution instance travel on the row of a node
    that moved. A node that never moved keeps exactly the row it always had --
    an empty history on every node would claim a reassignment that never
    happened."""

    @pytest.mark.asyncio
    async def test_a_node_that_never_moved_carries_no_attempt_history(self, tmp_path: Path) -> None:
        registry = InstanceRegistry(tmp_path / "reg.json")

        await registry.upsert_dag_node("s1", "r1", "plain", "alpha", "completed")

        (row,) = registry.list_instances("s1")
        assert not {"attemptAgents", "nodeInstance", "nodeInstanceAuto"} & set(row)

    @pytest.mark.asyncio
    async def test_a_status_write_can_carry_the_attempt_history_and_execution_instance(self, tmp_path: Path) -> None:
        registry = InstanceRegistry(tmp_path / "reg.json")

        await registry.upsert_dag_node(
            "s1", "r1", "moved", "beta", "running", attempt_agents=["alpha", "beta"], instance=None, instance_auto=False
        )

        (row,) = InstanceRegistry(tmp_path / "reg.json").list_instances("s1")
        assert row["attemptAgents"] == ["alpha", "beta"]
        assert row["nodeInstance"] is None
        assert row["nodeInstanceAuto"] is False


@pytest.mark.asyncio
async def test_bind_if_absent_reports_a_failed_write_instead_of_a_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = InstanceRegistry(tmp_path / "reg.json")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(instances_mod, "atomic_replace", boom)
    with pytest.raises(OSError):
        await registry.bind_if_absent("s1", "Raven-Research", "h", "id-1")
    monkeypatch.undo()
    assert await registry.lookup("s1", "Raven-Research", "h") is None


def test_a_shared_registry_survives_a_second_event_loop(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    registry = InstanceRegistry(path)

    async def contend(suffix: str) -> None:
        await asyncio.gather(
            registry.upsert_spawn("s1", "agent", f"a-{suffix}", "running"),
            registry.lookup("s1", "agent", f"a-{suffix}"),
            registry.upsert_spawn("s1", "agent", f"b-{suffix}", "idle"),
        )

    asyncio.run(contend("one"))
    asyncio.run(contend("two"))

    rows = {row["handle"] for row in InstanceRegistry(path).list_instances("s1")}
    assert rows == {"a-one", "b-one", "a-two", "b-two"}


def test_a_shared_registry_serializes_contention_from_other_event_loops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registry lock held by one loop's read must serialize contenders from other
    loops instead of binding an asyncio lock to one of them."""
    path = tmp_path / "reg.json"
    _write(path, [{**_row("s1", "h"), "agentId": "aid-1"}])
    registry = InstanceRegistry(path)
    entered = threading.Event()
    release = threading.Event()
    real_load = registry._load
    first_load = True

    def blocked_load():
        nonlocal first_load
        if first_load:
            first_load = False
            entered.set()
            assert release.wait(5.0)
        return real_load()

    monkeypatch.setattr(registry, "_load", blocked_load)
    results: list[str | None] = []
    errors: list[Exception] = []
    started = [threading.Event(), threading.Event()]
    finished = [threading.Event(), threading.Event()]

    def run_lookup(timeout: float, mark: threading.Event | None = None, done: threading.Event | None = None) -> None:
        async def main() -> str | None:
            lookup = asyncio.create_task(registry.lookup("s1", "Raven-Research", "h"))
            if mark is not None:
                await asyncio.sleep(0)
                mark.set()
            return await asyncio.wait_for(lookup, timeout=timeout)

        try:
            results.append(asyncio.run(main()))
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion
            errors.append(exc)
        finally:
            if done is not None:
                done.set()

    holder = threading.Thread(target=run_lookup, args=(5.0,))
    holder.start()
    contenders: list[threading.Thread] = []
    try:
        assert entered.wait(2.0)
        contenders = [
            threading.Thread(target=run_lookup, args=(3.0, started[i], finished[i])) for i in range(len(started))
        ]
        for thread in contenders:
            thread.start()
        for mark in started:
            assert mark.wait(2.0)
        for done in finished:
            assert not done.wait(0.5), "a contender finished while the first lookup still held the registry lock"
    finally:
        release.set()
        holder.join(5.0)
        for thread in contenders:
            thread.join(5.0)

    assert not holder.is_alive()
    assert all(not thread.is_alive() for thread in contenders)
    assert errors == []
    assert results == ["aid-1"] * 3


@pytest.mark.asyncio
async def test_cancel_spawn_entry_closes_a_statusless_binding_row(tmp_path: Path) -> None:
    registry = InstanceRegistry(tmp_path / "reg.json")
    await registry.upsert_spawn("s1", "agent", "h1", "running")
    await registry.commit("s1", "agent", "h1", "sid-1", kind="acp")
    expected = registry.spawn_entry("s1", "agent", "h1")
    assert expected is not None and "status" not in expected

    await registry.cancel_spawn_entry("s1", "agent", "h1", expected=expected)

    row = InstanceRegistry(tmp_path / "reg.json").spawn_entry("s1", "agent", "h1")
    assert row is not None
    assert (row["status"], row["kind"], row["agentId"]) == ("cancelled", "acp", "sid-1")


@pytest.mark.asyncio
async def test_cancel_spawn_entry_keeps_a_completed_row_even_when_expected_matches(tmp_path: Path) -> None:
    registry = InstanceRegistry(tmp_path / "reg.json")
    await registry.upsert_spawn("s1", "agent", "h1", "completed")
    expected = registry.spawn_entry("s1", "agent", "h1")
    assert expected is not None

    with pytest.raises(instances_mod.RegistryConflictError):
        await registry.cancel_spawn_entry("s1", "agent", "h1", expected=expected)

    assert registry.spawn_entry("s1", "agent", "h1") == expected


@pytest.mark.asyncio
async def test_restore_spawn_entry_detaches_prior_nested_fields(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    _write(
        path,
        [
            {
                **_row("s1", "h1"),
                "agent": "agent",
                "status": "pending",
                "agentId": "aid-1",
                "selectedRoutes": ["a"],
                "attemptAgents": ["alpha"],
            }
        ],
    )
    registry = InstanceRegistry(path)
    prior = registry.spawn_entry("s1", "agent", "h1")
    assert prior is not None
    receipt: list[dict[str, Any]] = []
    await registry.upsert_spawn("s1", "agent", "h1", "running", receipt=receipt)

    await registry.restore_spawn_entry("s1", "agent", "h1", prior, after=receipt[0])
    prior["selectedRoutes"].append("mutated")
    prior["attemptAgents"].append("mutated")

    fresh = registry.spawn_entry("s1", "agent", "h1")
    assert fresh is not None
    assert fresh["selectedRoutes"] == ["a"]
    assert fresh["attemptAgents"] == ["alpha"]


@pytest.mark.asyncio
async def test_restore_dag_node_move_detaches_receipt_nested_fields(tmp_path: Path) -> None:
    registry = InstanceRegistry(tmp_path / "reg.json")
    await registry.upsert_dag_node(
        "s1",
        "r1",
        "fix",
        "alpha",
        "exception",
        reason="why",
        selected_routes=["a"],
        route_evidence="ev",
        attempt_agents=["alpha"],
    )
    receipt: list[instances_mod.MoveReceipt] = []
    await registry.move_dag_node(
        "s1",
        run_id="r1",
        node_id="fix",
        old_agent="alpha",
        new_agent="beta",
        status="running",
        instance=None,
        instance_auto=False,
        attempt_agents=["alpha", "beta"],
        receipt=receipt,
    )

    await registry.restore_dag_node_move(receipt[0])
    before, _after = receipt[0]
    alpha_key = next(key for key, row in before.items() if row is not None and row.get("agent") == "alpha")
    before[alpha_key]["selectedRoutes"].append("mutated")
    before[alpha_key]["attemptAgents"].append("mutated")

    (row,) = [r for r in registry.list_instances("s1") if r.get("kind") == "dag-node"]
    assert (row["agent"], row["selectedRoutes"], row["attemptAgents"]) == ("alpha", ["a"], ["alpha"])


@pytest.mark.asyncio
async def test_move_dag_node_detaches_carried_routes_from_the_old_row(tmp_path: Path) -> None:
    registry = InstanceRegistry(tmp_path / "reg.json")
    await registry.upsert_dag_node("s1", "r1", "fix", "alpha", "exception", selected_routes=["a"])
    records = registry._load()
    held = records[("s1", "alpha", "r1/fix")]

    await registry.move_dag_node(
        "s1",
        run_id="r1",
        node_id="fix",
        old_agent="alpha",
        new_agent="beta",
        status="running",
        instance=None,
        instance_auto=False,
        attempt_agents=["alpha", "beta"],
    )
    held["selectedRoutes"].append("mutated")

    fresh = registry.read_records()[("s1", "beta", "r1/fix")]
    assert fresh["selectedRoutes"] == ["a"]


@pytest.mark.asyncio
async def test_move_dag_node_run_detaches_nested_fields_from_the_old_row(tmp_path: Path) -> None:
    registry = InstanceRegistry(tmp_path / "reg.json")
    await registry.upsert_dag_node(
        "s1", "r1", "fix", "alpha", "exception", selected_routes=["a"], attempt_agents=["alpha"]
    )
    records = registry._load()
    held = records[("s1", "alpha", "r1/fix")]

    await registry.move_dag_node_run("s1", agent="alpha", node_id="fix", old_run_id="r1", new_run_id="r2")
    held["selectedRoutes"].append("mutated")
    held["attemptAgents"].append("mutated")

    fresh = registry.read_records()[("s1", "alpha", "r2/fix")]
    assert fresh["selectedRoutes"] == ["a"]
    assert fresh["attemptAgents"] == ["alpha"]


@pytest.mark.asyncio
async def test_link_dag_node_detaches_nested_fields_from_the_existing_row(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    _write(
        path,
        [
            {
                **_row("s1", "h1"),
                "agent": "agent",
                "status": "running",
                "selectedRoutes": ["a"],
                "attemptAgents": ["alpha"],
            }
        ],
    )
    registry = InstanceRegistry(path)
    records = registry._load()
    existing = records[("s1", "agent", "h1")]

    await registry.link_dag_node("s1", "agent", "h1", "r1", "fix")
    existing["selectedRoutes"].append("mutated")
    existing["attemptAgents"].append("mutated")

    fresh = registry.read_records()[("s1", "agent", "h1")]
    assert (fresh["runId"], fresh["nodeId"]) == ("r1", "fix")
    assert fresh["selectedRoutes"] == ["a"]
    assert fresh["attemptAgents"] == ["alpha"]


@pytest.mark.asyncio
async def test_unbind_detaches_nested_fields_from_the_existing_row(tmp_path: Path) -> None:
    path = tmp_path / "reg.json"
    _write(
        path,
        [
            {
                **_row("s1", "h1"),
                "agent": "agent",
                "agentId": "aid-1",
                "selectedRoutes": ["a"],
                "attemptAgents": ["alpha"],
            }
        ],
    )
    registry = InstanceRegistry(path)
    records = registry._load()
    existing = records[("s1", "agent", "h1")]

    assert await registry.unbind("s1", "agent", "h1") is True
    existing["selectedRoutes"].append("mutated")
    existing["attemptAgents"].append("mutated")

    fresh = registry.read_records()[("s1", "agent", "h1")]
    assert fresh["agentId"] is None
    assert fresh["selectedRoutes"] == ["a"]
    assert fresh["attemptAgents"] == ["alpha"]


@pytest.mark.asyncio
async def test_bind_if_absent_writes_no_spawn_owner_inside_a_spawn_turn(tmp_path: Path) -> None:
    from raven.agent.subagent.instances import hold_spawn_owner

    registry = InstanceRegistry(tmp_path / "reg.json")
    async with hold_spawn_owner("spawn-turn-token"):
        await registry.commit("s1", "agent", "claimed", "aid-claimed")
        assert await registry.bind_if_absent("s1", "agent", "picked", "aid-picked") == "aid-picked"

    claimed = registry.spawn_entry("s1", "agent", "claimed")
    picked = registry.spawn_entry("s1", "agent", "picked")
    assert claimed is not None and claimed.get("spawnOwner") == "spawn-turn-token"
    assert picked is not None and "spawnOwner" not in picked
