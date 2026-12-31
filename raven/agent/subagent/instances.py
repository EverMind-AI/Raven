"""Persistent instance registry for stateful third-party CLI subagents.

Maps ``(session_key, agent, handle)`` to the CLI's own session id so a later
spawn with the same handle resumes instead of starting fresh. Stored as a list
rather than a keyed object so an arbitrary handle needs no key escaping.

A record's lifetime is its chat session's: there is no time-based expiry, and
``delete_session`` (called when the session is deleted) is what bounds the file.
"""

from __future__ import annotations

import asyncio
import copy
import json
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from loguru import logger

from raven.config.agent_names import canonical_agent_name
from raven.utils.atomic_io import atomic_replace, write_transaction
from raven.utils.paths import mint_slug
from raven.utils.portable_lock import LockTimeoutError

_FILENAME = "subagent_instances.json"

_Key = tuple[str, str, str]

_ReceiptRows = dict[_Key, dict[str, Any] | None]
MoveReceipt = tuple[_ReceiptRows, _ReceiptRows]

_MAX_SLUG_CHARS = 32

_WRITE_LOCK_TIMEOUT_S: ContextVar[float | None] = ContextVar("subagent_registry_write_lock_timeout_s", default=None)
_SPAWN_OWNER: ContextVar[str | None] = ContextVar("subagent_registry_spawn_owner", default=None)


class RegistryConflictError(RuntimeError):
    """A row changed between the caller's snapshot and its conditional write or rollback."""


@contextmanager
def bounded_write_lock(timeout: float) -> Iterator[None]:
    """Bind a file-lock acquisition deadline for registry writes in this task.

    A write that settles after an external cancel (the commit is allowed to
    finish) must not read as success: on a clean exit the cancellation is
    re-raised, so no caller carries on to dispatch work. The deadline's own
    ``wait_for`` has already uncancelled by then, so expiry is not mistaken for it.
    """
    task = asyncio.current_task()
    cancelling = task.cancelling() if task is not None else 0
    token = _WRITE_LOCK_TIMEOUT_S.set(timeout)
    try:
        yield
    finally:
        _WRITE_LOCK_TIMEOUT_S.reset(token)
    if task is not None and task.cancelling() > cancelling:
        raise asyncio.CancelledError


@asynccontextmanager
async def hold_spawn_owner(owner: str) -> AsyncIterator[None]:
    """Bind ``owner`` to registry writes made during one spawned turn."""
    token = _SPAWN_OWNER.set(owner)
    try:
        yield
    finally:
        _SPAWN_OWNER.reset(token)


def _slug(seed: str) -> str:
    return mint_slug(seed, max_chars=_MAX_SLUG_CHARS)


def mint_handle(seed: str, *, fallback: str = "agent") -> str:
    """A fresh handle for a stateful call that named no instance.

    The six hex characters are what make it addressable rather than merely
    unique: a handle repeated across two DAG runs would otherwise share one
    session between graphs that asked for nothing of the sort, and a handle
    equal to a name the model might also choose would shadow it. Reading the
    slug is the only reason the seed is carried at all -- nothing keys on it.
    ``fallback`` keeps the handle readable when the seed itself slugifies to
    nothing, which a non-Latin label does routinely rather than as an edge
    case; it is slugified the same way, and ``"agent"`` remains the last
    resort when the fallback reduces to nothing too.
    """
    slug = _slug(seed) or _slug(fallback) or "agent"
    return f"{slug}-{uuid.uuid4().hex[:6]}"


def default_registry_path() -> Path:
    from raven.config.loader import get_config_path

    return get_config_path().parent / _FILENAME


def _instance_metadata(existing: dict[str, Any]) -> dict[str, Any]:
    """The private sessions, instance generation and DAG origin carried forward across a rewrite.

    Every writer below rebuilds its record wholesale, so a status write or a
    re-``commit`` would drop the link ``link_dag_node`` stamped -- and the link
    is the only thing that can pair a minted handle back to its node:
    ``mint_handle`` says outright that nothing keys on the slug it derives.
    """
    return {
        k: existing[k]
        for k in ("runId", "nodeId", "instanceGeneration", "directSessions", "routedSessions")
        if existing.get(k)
    }


def instance_generation(row: dict[str, Any] | None) -> str:
    """An instance keeps the same identity across status changes, including legacy registry rows."""
    return str(row.get("instanceGeneration") or row.get("createdAtMs")) if row else ""


def _attempt_history(attempt_agents: list[str] | None, instance: str | None, instance_auto: bool) -> dict[str, Any]:
    """The history a reassigned node's row carries, or nothing for any other node.

    ``attempt_agents`` being supplied is what marks the node as reassigned; an
    empty history on every node would claim a move that never happened. The
    instance fields ride along because the row's own handle is synthetic.
    """
    if attempt_agents is None:
        return {}
    return {
        "attemptAgents": list(attempt_agents),
        "nodeInstance": instance,
        "nodeInstanceAuto": bool(instance_auto),
    }


def _carried_outcome(
    held: dict[str, Any],
    reason: str | None,
    selected_routes: list[str] | None,
    route_evidence: str | None,
) -> dict[str, Any]:
    """The branch outcome to write: what the caller supplied, else what the row held.

    A move is a change of agent, not a new branch decision, so the outcome the
    old row records survives it -- an empty selection included, since a decision
    node that chose nothing has still decided.
    """
    fields = {
        "reason": reason if reason is not None else held.get("reason"),
        "selectedRoutes": (
            list(selected_routes) if selected_routes is not None else copy.deepcopy(held.get("selectedRoutes"))
        ),
        "routeEvidence": route_evidence if route_evidence is not None else held.get("routeEvidence"),
    }
    return {key: value for key, value in fields.items() if value is not None}


def _spawn_row_closable(row: dict[str, Any]) -> bool:
    """Whether a spawn row is still open enough for a cancellation to close it.

    A status-less cli/acp binding row stays closable and keeps its binding;
    ``_bind``, ``link_dag_node`` and remote pick-up ``bind_if_absent`` all
    produce such rows. This checks the row shape only: the caller's ``expected``
    snapshot and ownership guard decide whether the row is the turn's own.
    """
    if row.get("status") in ("pending", "running"):
        return True
    return "status" not in row and row.get("kind") in ("cli", "acp")


def _spawn_row_owned_by(current: dict[str, Any], owned: dict[str, Any]) -> bool:
    """Whether ``current`` is this turn's ``owned`` row or a rewrite of it.

    ``_bind`` replaces a running row with a status-less binding row and
    ``unbind`` clears its ``agentId``; either rewrite belongs to the turn that
    wrote ``owned`` only when it carries the same spawn-owner token. A pending
    row carries the spawn's own token, so its only owned state is the row
    itself: a binding row another writer derived from it is not accepted.
    """
    if owned.get("status") in ("pending", "running") and current == owned:
        return True
    if owned.get("status") != "running":
        return False
    owner = owned.get("spawnOwner")
    if not isinstance(owner, str) or not owner or current.get("spawnOwner") != owner:
        return False
    if "status" not in current and current.get("kind") in ("cli", "acp"):
        if "agentId" not in current:
            return False
        for field in ("sessionKey", "agent", "handle", "createdAtMs", "runId", "nodeId", "instanceGeneration"):
            if current.get(field) != owned.get(field):
                return False
        allowed = {
            "kind",
            "sessionKey",
            "agent",
            "handle",
            "agentId",
            "createdAtMs",
            "updatedAtMs",
            "runId",
            "nodeId",
            "spawnOwner",
            "instanceGeneration",
            "directSessions",
            "routedSessions",
        }
        return set(current) <= allowed
    if current.get("status") == "running" and current.get("routedSessions") != owned.get("routedSessions"):
        changed = {"routedSessions", "updatedAtMs"}
        return {k: v for k, v in current.items() if k not in changed} == {
            k: v for k, v in owned.items() if k not in changed
        }
    if current.get("status") == "running" and current.get("agentId") is None and owned.get("agentId") is not None:
        stripped_current = {key: value for key, value in current.items() if key != "updatedAtMs"}
        stripped_owned = {key: value for key, value in owned.items() if key != "updatedAtMs"}
        stripped_owned["agentId"] = None
        return stripped_current == stripped_owned
    return False


class InstanceRegistry:
    """Handle-to-session-id store backed by one JSON file."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or default_registry_path()
        self._state_lock = threading.Lock()
        self._overlay_lock = threading.Lock()
        self._write_context = threading.local()
        self._records: dict[_Key, dict[str, Any]] | None = None
        self._stamp: tuple[int, int] | None = None
        self._snapshot: tuple[tuple[int, int] | None, tuple[dict[str, Any], ...]] | None = None
        self._unflushed: dict[_Key, dict[str, Any]] = {}
        self._unflushed_prior: dict[_Key, dict[str, Any] | None] = {}
        self._base_read_failed = False

    def _publish_snapshot_locked(self, stamp: tuple[int, int] | None, records: dict[_Key, dict[str, Any]]) -> None:
        """Cache the committed rows for lock-free reads.

        Rows are replaced wholesale rather than mutated in place, so the snapshot
        holds the row objects themselves; ``list_instances`` deep-copies every row
        it returns.
        """
        self._snapshot = (stamp, tuple(records.values()))

    def _invalidate_cache(self) -> None:
        """Drop the disk-backed cache, keeping failed-flush mappings live for the next flush."""
        self._records = None
        self._stamp = None
        with self._overlay_lock:
            self._snapshot = None

    async def _run_write(self, fn: Callable[[], Any]) -> Any:
        """Run one registry write, settling a commit before the caller leaves.

        A cancellation that arrives after ``fn`` has begun committing waits for
        the commit to finish rather than abandoning a half-applied file. For an
        unbounded write the settle is not a success for the caller: when the
        task's cancellation count grew while the write was in flight, the
        cancellation is re-raised once the write is durable, so a caller cannot
        mistake a cancelled commit for a completed one and carry on. A bounded
        write leaves that decision to its deadline: the deadline's own
        ``wait_for`` uncancels before ``bounded_write_lock`` checks, so only an
        external cancellation stays counted there. A cancellation that arrives
        before the commit begins aborts the transaction instead.
        """
        task = asyncio.current_task()
        cancelling_at_entry = task.cancelling() if task is not None else 0
        lock_timeout = _WRITE_LOCK_TIMEOUT_S.get()
        deadline = None if lock_timeout is None else time.monotonic() + max(0.0, lock_timeout)
        gate = threading.Lock()
        loop = asyncio.get_running_loop()
        commit_done: asyncio.Future[tuple[Any, BaseException | None]] = loop.create_future()
        cancelled = False
        committing = False

        def _check() -> None:
            if cancelled or (deadline is not None and time.monotonic() >= deadline):
                raise LockTimeoutError("registry write expired before commit")

        def _txn() -> Any:
            nonlocal committing
            with gate:
                _check()
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            with write_transaction(self._path, timeout=remaining):
                with gate:
                    _check()
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                acquired = (
                    self._state_lock.acquire() if remaining is None else self._state_lock.acquire(timeout=remaining)
                )
                if not acquired:
                    raise TimeoutError("registry state lock timed out")
                try:
                    with gate:
                        _check()

                    def _begin_commit() -> None:
                        nonlocal committing
                        with gate:
                            _check()
                            committing = True

                    self._write_context.begin_commit = _begin_commit
                    try:
                        return fn()
                    except BaseException:
                        self._invalidate_cache()
                        raise
                    finally:
                        del self._write_context.begin_commit
                finally:
                    self._state_lock.release()

        def _run_txn() -> None:
            try:
                result = _txn()
            except BaseException as exc:
                outcome = (None, exc)
            else:
                outcome = (result, None)
            finally:
                try:
                    loop.call_soon_threadsafe(commit_done.set_result, outcome)
                except RuntimeError:
                    pass  # The loop may have closed after a pre-commit cancellation.

        worker = asyncio.create_task(asyncio.to_thread(_run_txn))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            with gate:
                if not committing:
                    cancelled = True
                    raise
            # The worker task can be cancelled independently of its thread.
            # Wait for the thread's signal, not the cancelled task.
            while True:
                try:
                    return_value, error = await asyncio.shield(commit_done)
                    break
                except asyncio.CancelledError:
                    continue
            if worker.cancelled():
                raise
        else:
            return_value, error = await asyncio.shield(commit_done)
        if error is not None:
            raise error
        if lock_timeout is None and task is not None and task.cancelling() > cancelling_at_entry:
            raise asyncio.CancelledError
        return return_value

    def _file_stamp(self) -> tuple[int, int] | None:
        """What the file looked like when we last read or wrote it."""
        try:
            st = self._path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _read_disk_records(self) -> tuple[tuple[int, int] | None, dict[_Key, dict[str, Any]], bool]:
        stamp = self._file_stamp()
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raw, read_ok = {}, True
        except (OSError, UnicodeDecodeError):
            raw, read_ok = {}, False
        else:
            try:
                raw = json.loads(text)
            except json.JSONDecodeError:
                raw, read_ok = {}, False
            else:
                entries = raw.get("instances") if isinstance(raw, dict) else None
                read_ok = isinstance(entries, list)
                raw = {"instances": entries if read_ok else []}
        records: dict[_Key, dict[str, Any]] = {}
        for rec in (raw.get("instances") if isinstance(raw, dict) else None) or []:
            if not isinstance(rec, dict):
                continue
            if isinstance(rec.get("agent"), str):
                # A row written under a former name of a built-in row is keyed, and
                # listed, under the current one: a resume asks with that name.
                rec["agent"] = canonical_agent_name(rec["agent"])
            key = (rec.get("sessionKey"), rec.get("agent"), rec.get("handle"))
            if not all(isinstance(part, str) and part for part in key):
                continue
            if "kind" not in rec:
                rec["kind"] = "cli"
            if "directSessions" in rec:
                bindings = rec["directSessions"]
                if not isinstance(bindings, dict) or not all(isinstance(v, str) and v for v in bindings.values()):
                    rec.pop("directSessions")
            if "routedSessions" in rec:
                routed = rec["routedSessions"]
                if not isinstance(routed, dict) or not all(
                    target
                    and isinstance(sessions, dict)
                    and sessions
                    and all(isinstance(v, str) and v for v in sessions.values())
                    for target, sessions in routed.items()
                ):
                    rec.pop("routedSessions")
            held = records.get(key)
            if held is not None and (held.get("updatedAtMs") or 0) > (rec.get("updatedAtMs") or 0):
                continue
            records[key] = rec  # type: ignore[index]
        return stamp, records, read_ok

    def _apply_unflushed_overlay(
        self,
        records: dict[_Key, dict[str, Any]],
        *,
        read_ok: bool,
        evict: bool,
    ) -> None:
        """Overlay failed-flush mappings unless a successful read shows the prior row changed.

        A disk row that differs from the overlay's prior row owns the mapping; a
        read failure cannot prove a change, so it keeps every overlay live. Only
        a caller holding the state lock passes ``evict=True``.
        """
        with self._overlay_lock:
            self._apply_unflushed_overlay_locked(records, read_ok=read_ok, evict=evict)

    def _apply_unflushed_overlay_locked(
        self,
        records: dict[_Key, dict[str, Any]],
        *,
        read_ok: bool,
        evict: bool,
    ) -> None:
        for key, row in list(self._unflushed.items()):
            disk = records.get(key)
            if read_ok and disk != self._unflushed_prior.get(key):
                if evict:
                    del self._unflushed[key]
                    self._unflushed_prior.pop(key, None)
                continue
            records[key] = dict(row)

    def _load(self, *, reread: bool = False) -> dict[_Key, dict[str, Any]]:
        """Records as they are on disk, re-read whenever the file has moved on.

        This store is shared by processes, not owned by one: a sub-agent spawn
        is its own ``cli`` process and registers itself there, while the gateway
        serving the UI is a different process entirely. Caching the file for the
        lifetime of a process meant the gateway answered every later question
        from the snapshot it happened to load at startup -- so a session's own
        sub-agents were invisible to the panel that exists to list them, and
        stayed invisible until the gateway was restarted.

        It also bounds the damage a concurrent writer can do: ``_flush`` writes
        the whole cached map back, so flushing from a stale cache would drop
        every record another process had added in the meantime.

        A compare-and-swap passes ``reread=True`` while holding the exclusive
        file lock: two same-length rows written within one coarse timestamp tick
        share a stamp, so the cached copy would otherwise compare equal to a
        snapshot another process already replaced. A non-strict binding whose
        flush failed stays live through the ``_unflushed`` overlay below: while
        one is pending, ordinary reads skip the stamp shortcut so a row another
        process changed or deleted meanwhile can take precedence over the overlay.
        """
        if not reread:
            stamp = self._file_stamp()
            if self._records is not None and self._stamp is not None and stamp == self._stamp and not self._unflushed:
                return self._records
        stamp, records, read_ok = self._read_disk_records()
        with self._overlay_lock:
            self._apply_unflushed_overlay_locked(records, read_ok=read_ok, evict=True)
            self._records = records
            self._base_read_failed = not read_ok
            if read_ok:
                # Stamped from the stat taken BEFORE the read: a writer that lands
                # between the two is then seen as a change on the next call rather than
                # being stamped as already-loaded and skipped forever.
                self._stamp = stamp
                self._publish_snapshot_locked(stamp, records)
            else:
                # A failed read is not a snapshot of the file: leave the cache
                # unstamped so the next read tries the file again.
                self._stamp = None
                self._snapshot = None
        return records

    def _commit(self) -> None:
        begin_commit = getattr(self._write_context, "begin_commit", None)
        if begin_commit is not None:
            begin_commit()
        self._flush()

    def _flush(self) -> None:
        assert self._records is not None  # noqa: S101
        if self._base_read_failed:
            raise OSError("subagent instance registry could not be read; refusing to replace it")
        data = {"version": 1, "instances": list(self._records.values())}
        try:
            atomic_replace(self._path, json.dumps(data, indent=2, ensure_ascii=False))
        except (TypeError, ValueError):
            # A value the file cannot hold, such as text UTF-8 cannot encode. Each write
            # flushes the whole cache, so a row left in it would fail every later write in
            # the process, whichever session made it; the next read reloads the file instead.
            self._drop_unencodable_unflushed()
            self._invalidate_cache()
            raise
        # Our own write is not a reason to re-read on the next call.
        stamp = self._file_stamp()
        with self._overlay_lock:
            self._stamp = stamp
            self._unflushed.clear()
            self._unflushed_prior.clear()
            self._publish_snapshot_locked(stamp, self._records)

    def _drop_unencodable_unflushed(self) -> None:
        """Drop only the failed-flush mappings the file cannot encode."""
        with self._overlay_lock:
            for key, row in list(self._unflushed.items()):
                try:
                    json.dumps(row, ensure_ascii=False).encode("utf-8")
                except (TypeError, ValueError):
                    del self._unflushed[key]
                    self._unflushed_prior.pop(key, None)

    async def lookup(self, session_key: str, agent: str, handle: str, *, kind: str = "cli") -> str | None:
        """The transport session id bound to this handle, or ``None``.

        ``kind`` is matched, not ignored: the same key space also holds status
        rows (``dag-node``), and a handle bound over one transport is meaningless
        over another -- a cli session id cannot be resumed by ``session/load``.
        Defaults to ``cli`` so every existing caller keeps its behaviour.
        """
        key = (session_key, canonical_agent_name(agent), handle)

        def _read() -> dict[str, Any] | None:
            with self._state_lock:
                rec = self._load().get(key)
                return dict(rec) if rec is not None else None

        rec = await asyncio.to_thread(_read)
        if not rec or rec.get("kind") != kind:
            return None
        return rec.get("agentId")

    async def commit(self, session_key: str, agent: str, handle: str, agent_id: str, *, kind: str = "cli") -> None:
        key = (session_key, canonical_agent_name(agent), handle)
        owner = _SPAWN_OWNER.get()
        await self._run_write(lambda: self._bind(self._load(), key, agent_id, kind, owner=owner))

    async def bind_direct(
        self,
        session_key: str,
        agent: str,
        handle: str,
        profile: str,
        session_id: str | None,
        generation: str | None,
        retiring: str | None = None,
        *,
        target: str | None = None,
    ) -> None:
        """Keep a routed profile on its entry so forgetting that entry retires the binding."""
        key = (session_key, canonical_agent_name(agent), handle)
        owner = _SPAWN_OWNER.get()

        def _apply() -> None:
            records = self._load(reread=True)
            row = records.get(key) or {}
            if generation is not None and generation != instance_generation(row):
                return
            routed = dict(row.get("routedSessions") or {})
            sessions = dict((routed.get(target) if target else row.get("directSessions")) or {})
            if session_id is None:
                if profile not in sessions or (retiring is not None and sessions[profile] != retiring):
                    return
                sessions.pop(profile)
            else:
                sessions[profile] = session_id
            if target:
                if sessions:
                    routed[target] = sessions
                else:
                    routed.pop(target, None)
                now = int(time.time() * 1000)
                records[key] = {
                    "kind": "acp",
                    "agent": agent,
                    "handle": handle,
                    "sessionKey": session_key,
                    "createdAtMs": now,
                    "agentId": None,
                    **({"instanceGeneration": uuid.uuid4().hex} if not row else {}),
                    **row,
                    "routedSessions": routed,
                    "updatedAtMs": now,
                }
                self._commit()
                return
            if session_id is None:
                records[key] = {**row, "directSessions": sessions, "updatedAtMs": int(time.time() * 1000)}
                self._commit()
                return
            native = row.get("agentId") if row.get("kind") == "acp" else None
            hint = row.get("entryGeneration")
            if not row and generation is None:
                # Older dispatchers wrote a target-only binding. An unambiguous running
                # entry can be a routing hint but cannot own a session by handle alone.
                entries = [
                    instance_generation(r)
                    for (sk, _, h), r in records.items()
                    if (sk, h) == (session_key, handle) and r.get("status") == "running"
                ]
                if len(entries) == 1:
                    hint = entries[0]
            self._bind(records, key, native, "acp", owner=owner, direct=sessions, entry_generation=hint)

        await self._run_write(_apply)

    async def bind_if_absent(
        self, session_key: str, agent: str, handle: str, agent_id: str, *, kind: str = "cli"
    ) -> str:
        """Bind ``handle`` to ``agent_id`` unless it is bound to another id already; the id it is bound to after this.

        One step in the registry's own transaction, for a writer that must neither
        replace a binding made meanwhile nor wait for the handle's lock: the
        pick-up of a run a stopped host left on a machine
        (``CliAgentBackend._bind_picked_up``, ``resume_remote._conclude``).
        A dispatch to the same named instance holds ``hold_handle`` across
        its whole turn and commits last; whichever order the two land in,
        the handle ends bound to the dispatch's session, and the pick-up
        never waits for that turn. A row of another ``kind``, or a status row
        with no id, counts as absent, as :meth:`lookup` reads it. A row
        bound to ``agent_id`` itself is rebuilt as a binding alone, as
        :meth:`commit` rebuilds one: a left turn that resumed the session
        its handle is bound to owns that row, and the rebuild closes the
        ``running`` the manager put on it when the turn began -- or the
        instance reads as interrupted after a reply that was announced. A
        pick-up's binding carries no spawn-turn owner token, so a running
        spawn turn's cancellation cannot mistake it for its own rewrite.
        """
        key = (session_key, canonical_agent_name(agent), handle)

        def _apply() -> str:
            records = self._load()
            rec = records.get(key)
            if rec and rec.get("kind") == kind and rec.get("agentId") and rec["agentId"] != agent_id:
                return str(rec["agentId"])
            # Unbound, or bound to this very id: this run's own row either way.
            self._bind(records, key, agent_id, kind, strict=True, owner=None)
            return agent_id

        return await self._run_write(_apply)

    def _bind(
        self,
        records: dict[_Key, dict[str, Any]],
        key: _Key,
        agent_id: str | None,
        kind: str,
        *,
        strict: bool = False,
        owner: str | None = None,
        direct: dict[str, str] | None = None,
        entry_generation: str | None = None,
    ) -> None:
        """Write ``key``'s binding into ``records`` and to disk; the caller holds the transaction and the state lock.

        A failed write keeps a non-strict mapping live in-process: a later
        successful flush carries it to disk, and the documented cost is that it
        does not survive a restart before that. ``strict`` re-raises the failure
        and drops the mapping for a caller that reports the binding onward and
        must not claim one that does not exist. ``owner`` is the spawn-turn
        token to stamp, or ``None`` for a binding no spawn turn owns.
        """
        session_key, agent, handle = key
        now = int(time.time() * 1000)
        existing = records.get(key) or {}
        with self._overlay_lock:
            prior_row = (
                self._unflushed_prior.get(key)
                if key in self._unflushed
                else (dict(records[key]) if key in records else None)
            )
        records[key] = {
            "kind": kind,
            "sessionKey": session_key,
            "agent": agent,
            "handle": handle,
            "agentId": agent_id,
            "createdAtMs": existing.get("createdAtMs", now),
            "updatedAtMs": now,
            **({"spawnOwner": owner} if owner is not None else {}),
            **_instance_metadata(existing),
            **({"directSessions": direct} if direct is not None else {}),
            **({"entryGeneration": entry_generation} if entry_generation else {}),
            **({"instanceGeneration": uuid.uuid4().hex} if direct is not None and not existing else {}),
        }
        try:
            self._commit()
        except OSError as e:  # noqa: BLE001 - persistence is best-effort
            if strict:
                with self._overlay_lock:
                    self._unflushed.pop(key, None)
                    self._unflushed_prior.pop(key, None)
                self._invalidate_cache()
                logger.warning("subagent instance registry write failed (mapping dropped): {}", e)
                raise
            logger.warning(
                "subagent instance registry write failed (mapping live in-process, will not survive restart): {}",
                e,
            )
            with self._overlay_lock:
                self._unflushed[key] = dict(records[key])
                self._unflushed_prior[key] = prior_row
        except (TypeError, ValueError):
            with self._overlay_lock:
                self._unflushed.pop(key, None)
                self._unflushed_prior.pop(key, None)
            raise

    def spawn_entry(self, session_key: str, agent: str, handle: str) -> dict[str, Any] | None:
        """A deep copy of the entry for this handle as it stands now, or ``None``."""
        agent = canonical_agent_name(agent)
        for row in self.list_instances(session_key):
            if row.get("agent") == agent and row.get("handle") == handle:
                return row
        return None

    def read_binding(self, session_key: str, agent: str, handle: str) -> dict[str, Any] | None:
        """Read one owner without copying every registry row for a background stream."""
        with self._state_lock:
            return copy.deepcopy(self._load().get((session_key, canonical_agent_name(agent), handle)))

    def read_records(self) -> dict[_Key, dict[str, Any]]:
        """A locked deep copy of the live records, including failed-flush mappings."""
        with self._state_lock:
            return {key: copy.deepcopy(row) for key, row in self._load().items()}

    async def restore_spawn_entry(
        self,
        session_key: str,
        agent: str,
        handle: str,
        prior: dict[str, Any] | None,
        *,
        after: dict[str, Any] | None,
    ) -> None:
        """Put the entry back exactly as ``prior`` (a ``spawn_entry`` copy); remove it when ``prior`` is ``None``.

        ``after`` is the entry as the caller's own write left it. The restore is a
        compare-and-swap against it: another writer that changed the row meanwhile
        owns it by then, and its change is kept rather than overwritten by a
        rollback of a write it never saw.
        """
        key = (session_key, canonical_agent_name(agent), handle)

        def _apply() -> None:
            records = self._load(reread=True)
            if records.get(key) != after:
                raise RegistryConflictError("registry spawn entry changed during cancellation")
            if prior is None:
                records.pop(key, None)
            else:
                records[key] = copy.deepcopy(prior)
            self._commit()

        await self._run_write(_apply)

    async def cancel_spawn_entry(
        self,
        session_key: str,
        agent: str,
        handle: str,
        *,
        expected: dict[str, Any],
    ) -> None:
        """Close a pending or running spawn entry as cancelled while it is still ``expected``.

        A status-less binding row rebuilt by ``_bind`` during the turn counts as
        closable too; the cancelled row keeps its ``agentId`` and ``kind``. The
        status check and the write are one registry transaction: another writer
        that changed the row after the caller read it owns the row, so a mismatch
        raises ``RegistryConflictError`` and the newer row is kept.
        """
        agent = canonical_agent_name(agent)
        key = (session_key, agent, handle)

        def _apply() -> None:
            records = self._load(reread=True)
            current = records.get(key)
            if current is None or current != expected or not _spawn_row_closable(current):
                raise RegistryConflictError("registry spawn entry changed during cancellation")
            now = int(time.time() * 1000)
            records[key] = {
                "kind": current.get("kind") or "cli",
                "sessionKey": session_key,
                "agent": agent,
                "handle": handle,
                "status": "cancelled",
                "agentId": current.get("agentId"),
                "createdAtMs": current.get("createdAtMs", now),
                "updatedAtMs": now,
                **_instance_metadata(current),
            }
            self._commit()

        await self._run_write(_apply)

    async def upsert_spawn(
        self,
        session_key: str,
        agent: str,
        handle: str,
        status: str,
        agent_id: str | None = None,
        *,
        receipt: list[dict[str, Any]] | None = None,
        expected_generation: str | None = None,
    ) -> None:
        """Record or update one third-party CLI spawn's status.

        ``receipt`` receives a copy of the row this write persisted, appended
        before the write returns only when the commit succeeded -- so a caller
        whose cancellation lands after the commit can still name the row it
        wrote, even though the cancellation then replaces the call's result. A
        failed commit appends nothing, leaving the caller's prior snapshot as the
        row to settle against.

        A failed flush is best-effort: an ``OSError`` invalidates the cached
        records, logs a warning and drops the row instead of raising, so a
        caller that reports the row onward must read it back. Unlike
        ``bind_if_absent``'s strict write, the ``OSError`` does not reach the
        caller.

        A row's status is one of ``idle`` | ``running`` | ``completed`` |
        ``failed`` | ``cancelled``. ``idle`` is an instance the user created and
        has not addressed yet, and it is deliberately not one of the two
        ``reconcile_instance_rows`` rewrites: it is true across a restart, where
        an unfinished ``running`` is not. ``agent_id`` carries forward from any existing record
        when not given, so a status write after a successful create does not
        erase the session id ``commit`` already stored for that handle.
        ``pending`` and ``running`` rows written inside a spawn turn carry its
        spawn-owner token, so a cancellation can tell two spawns' pending rows
        apart on one handle.
        """
        agent = canonical_agent_name(agent)

        def _apply() -> None:
            records = self._load(reread=True) if expected_generation is not None else self._load()
            key = (session_key, agent, handle)
            now = int(time.time() * 1000)
            existing = records.get(key) or {}
            if expected_generation is not None and instance_generation(existing) != expected_generation:
                return
            owner = _SPAWN_OWNER.get() if status in ("pending", "running") else None
            records[key] = {
                # Carried forward, not hardcoded: a status write shares this key
                # with the binding `commit` made, so stamping "cli" here would
                # retype an acp binding and `lookup` would then refuse to find it.
                "kind": existing.get("kind") or "cli",
                "sessionKey": session_key,
                "agent": agent,
                "handle": handle,
                "status": status,
                "agentId": agent_id or existing.get("agentId"),
                "createdAtMs": existing.get("createdAtMs", now),
                "updatedAtMs": now,
                **({"spawnOwner": owner} if owner is not None else {}),
                **_instance_metadata(existing),
                **({"instanceGeneration": uuid.uuid4().hex} if not existing else {}),
            }
            try:
                self._commit()
            except OSError as e:  # noqa: BLE001 - persistence is best-effort
                self._invalidate_cache()
                logger.warning("subagent instance registry write failed (spawn status dropped): {}", e)
                return
            if receipt is not None:
                receipt.append(dict(records[key]))

        await self._run_write(_apply)

    async def upsert_dag_node(
        self,
        session_key: str,
        run_id: str,
        node_id: str,
        agent: str,
        status: str,
        *,
        reason: str | None = None,
        selected_routes: list[str] | None = None,
        route_evidence: str | None = None,
        attempt_agents: list[str] | None = None,
        instance: str | None = None,
        instance_auto: bool = False,
    ) -> None:
        """Record or update one DAG node's status, and what a branch decided about it.

        The handle is namespaced by run id so a node can never collide with a
        user-chosen CLI instance handle.

        ``reason``, ``selected_routes`` and ``route_evidence`` are written as
        ``reason``, ``selectedRoutes`` and ``routeEvidence``, each only when given;
        an empty selection is given, since a decision node that chose nothing has still
        decided. Until the run's manifest is written they are the only durable
        record of a branch's outcome. The record is rebuilt on every write, so the
        row always says what the latest write said: a write without them leaves
        none behind.

        ``attempt_agents`` is the agents that have tried a node that moved off the
        one the graph submitted, and it is given only for such a node: a run
        without a reassignment carries no history at all rather than an empty one
        on every row. Beside it travel ``nodeInstance`` and ``nodeInstanceAuto`` --
        the instance the node actually ran on, and whether that handle was minted.
        The row's own ``handle`` is ``<run>/<node>`` and cannot say either, and the
        absence of the key on a row written before reassignment existed is a
        different fact from an explicit null (a stateless attempt).
        """
        await self.upsert_dag_nodes(
            [
                dict(
                    session_key=session_key,
                    run_id=run_id,
                    node_id=node_id,
                    agent=agent,
                    status=status,
                    reason=reason,
                    selected_routes=selected_routes,
                    route_evidence=route_evidence,
                    attempt_agents=attempt_agents,
                    instance=instance,
                    instance_auto=instance_auto,
                )
            ]
        )

    async def upsert_dag_nodes(self, updates: list[dict[str, Any]]) -> bool:
        """Apply many ``upsert_dag_node`` updates under one lock hold and ONE flush.

        Each item holds ``upsert_dag_node``'s arguments as keywords. One whole-file
        rewrite instead of N keeps the lock hold O(1) disk replaces. Returns
        whether the flush landed: an ``OSError`` stays best-effort, and ``False``
        tells a caller such as the DAG runner that the batch still owes each row
        a retry.
        """
        if not updates:
            return True

        def _apply() -> bool:
            live = self._load()
            # Stage on a copy (rows are replaced, never mutated) and publish only
            # once every row merged: a bad row leaves the live cache untouched.
            staged = dict(live)
            for u in updates:
                self._apply_dag_node_locked(staged, **u)
            self._records = staged
            try:
                self._commit()
            except OSError as e:  # noqa: BLE001 - persistence is best-effort
                # Disk failure: drop the staged rows so a later unrelated write
                # cannot persist a batch the caller saw fail; the cache then still
                # matches the untouched file.
                self._records = live
                logger.warning("subagent instance registry write failed (dag node batch dropped): {}", e)
                return False
            except BaseException:
                self._records = live  # failed flush: drop the staged rows
                raise
            return True

        return await self._run_write(_apply)

    @staticmethod
    def _apply_dag_node_locked(
        records: dict,
        *,
        session_key: str,
        run_id: str,
        node_id: str,
        agent: str,
        status: str,
        reason: str | None = None,
        selected_routes: list[str] | None = None,
        route_evidence: str | None = None,
        attempt_agents: list[str] | None = None,
        instance: str | None = None,
        instance_auto: bool = False,
    ) -> None:
        agent = canonical_agent_name(agent)
        handle = f"{run_id}/{node_id}"
        key = (session_key, agent, handle)
        now = int(time.time() * 1000)
        existing = records.get(key) or {}
        records[key] = {
            "kind": "dag-node",
            "sessionKey": session_key,
            "agent": agent,
            "handle": handle,
            "runId": run_id,
            "nodeId": node_id,
            "status": status,
            **({"reason": reason} if reason is not None else {}),
            **({"selectedRoutes": list(selected_routes)} if selected_routes is not None else {}),
            **({"routeEvidence": route_evidence} if route_evidence is not None else {}),
            **_attempt_history(attempt_agents, instance, instance_auto),
            "createdAtMs": existing.get("createdAtMs", now),
            "updatedAtMs": now,
        }

    async def move_dag_node(
        self,
        session_key: str,
        *,
        run_id: str,
        node_id: str,
        old_agent: str,
        new_agent: str,
        status: str,
        instance: str | None,
        instance_auto: bool,
        attempt_agents: list[str],
        reason: str | None = None,
        selected_routes: list[str] | None = None,
        route_evidence: str | None = None,
        receipt: list[MoveReceipt] | None = None,
    ) -> None:
        """Move a node's ``dag-node`` row onto the agent about to run it.

        The row is keyed by agent, so writing the new agent's row alone would
        leave the old one behind and every reader would list one node twice. Both
        halves happen in one locked read-modify-write, so another process never
        sees the pair half-applied -- and a failure leaves the file exactly as it
        was, because the whole map is written atomically at the end.

        ``createdAtMs`` is carried over: it is when this node's work began, and
        the move is a change of agent rather than a new piece of work. The
        branch outcome is carried only for the fields the caller did not supply
        again. The old row's ``agentId`` is deliberately *not* carried: it binds
        a native session to the old agent, and the destination has its own.

        Absent ``old_agent`` row is not an error -- a move accepted while the node
        was still pending writes its first row under the destination.

        Raises:
            OSError: the file could not be written. The in-process cache is
                dropped first, so a reader in this process answers from the
                previous complete file rather than from this unpersisted map.
        """
        old_agent = canonical_agent_name(old_agent)
        new_agent = canonical_agent_name(new_agent)
        handle = f"{run_id}/{node_id}"

        def _apply() -> None:
            records = self._load()
            keys = {(session_key, old_agent, handle), (session_key, new_agent, handle)}
            before = {key: copy.deepcopy(records.get(key)) for key in keys} if receipt is not None else None
            previous = records.pop((session_key, old_agent, handle), None)
            held = previous if previous is not None else records.get((session_key, new_agent, handle)) or {}
            now = int(time.time() * 1000)
            records[(session_key, new_agent, handle)] = {
                "kind": "dag-node",
                "sessionKey": session_key,
                "agent": new_agent,
                "handle": handle,
                "runId": run_id,
                "nodeId": node_id,
                "status": status,
                **_carried_outcome(held, reason, selected_routes, route_evidence),
                **_attempt_history(attempt_agents, instance, instance_auto),
                "createdAtMs": held.get("createdAtMs", now),
                "updatedAtMs": now,
            }
            try:
                self._commit()
            except OSError:
                # The map in memory now holds a row the file does not. Sharing
                # it would make this process answer differently from every
                # other reader over the same registry.
                self._invalidate_cache()
                raise
            if receipt is not None and before is not None:
                receipt.append((before, {key: copy.deepcopy(records.get(key)) for key in keys}))

        await self._run_write(_apply)

    async def restore_dag_node_move(self, receipt: MoveReceipt) -> None:
        before, after = receipt

        def _restore() -> None:
            records = self._load(reread=True)
            if any(records.get(key) != row for key, row in after.items()):
                raise RegistryConflictError("registry assignment changed during cancellation")
            for key, row in before.items():
                if row is None:
                    records.pop(key, None)
                else:
                    records[key] = copy.deepcopy(row)
            self._commit()

        await self._run_write(_restore)

    async def move_dag_node_run(
        self, session_key: str, *, agent: str, node_id: str, old_run_id: str, new_run_id: str
    ) -> None:
        """Move a node's ``dag-node`` row from one run to its successor.

        A replan carries a node into the successor run, and the row is keyed by
        ``<run>/<node>``, so the old row is moved rather than copied: two rows
        would list one node twice. Everything the row says about the node is
        kept; only its run changes. A missing source row writes nothing. When the
        successor already holds a row for the node -- it landed after the switch
        and wrote one -- the newer of the two wins, so a move never overwrites an
        outcome with an older status. One locked read-modify-write, as
        ``move_dag_node`` does it.
        """
        agent = canonical_agent_name(agent)
        old_handle = f"{old_run_id}/{node_id}"
        new_handle = f"{new_run_id}/{node_id}"

        def _apply() -> None:
            records = self._load()
            source = records.pop((session_key, agent, old_handle), None)
            if source is None:
                return
            held = records.get((session_key, agent, new_handle))
            if held is None or int(held.get("updatedAtMs") or 0) < int(source.get("updatedAtMs") or 0):
                records[(session_key, agent, new_handle)] = {
                    **copy.deepcopy(source),
                    "handle": new_handle,
                    "runId": new_run_id,
                    "updatedAtMs": int(time.time() * 1000),
                }
            try:
                self._commit()
            except OSError:
                self._invalidate_cache()
                raise

        await self._run_write(_apply)

    async def link_dag_node(self, session_key: str, agent: str, handle: str, run_id: str, node_id: str) -> None:
        """Mark the instance a DAG node is running on as belonging to that node.

        A node's own status lives on its ``dag-node`` row, keyed by
        ``<run_id>/<node_id>``; when its sub-agent is stateful the node *also*
        runs on an ordinary handle, which the backend commits under separately.
        Nothing in either row says they are the same piece of work, and the
        handle cannot supply it -- ``mint_handle`` derives a readable slug from
        the node id but promises nothing keys on it. So the pairing is recorded
        here, by the one caller that holds both halves.

        Written before the node dispatches, so the row exists even if the node
        never reaches ``commit``: an instance that failed on its first turn is
        still the node's, and a reader that saw only the ``dag-node`` row would
        report the graph twice.
        """
        agent = canonical_agent_name(agent)

        def _apply() -> None:
            records = self._load()
            key = (session_key, agent, handle)
            now = int(time.time() * 1000)
            existing = records.get(key) or {}
            if existing.get("runId") == run_id and existing.get("nodeId") == node_id:
                return
            records[key] = {
                # `kind` is carried, never stamped: this may run before the
                # backend has committed its binding, and typing the row here
                # would make `lookup` refuse the acp id that arrives later.
                **copy.deepcopy(existing),
                **({"instanceGeneration": uuid.uuid4().hex} if not existing else {}),
                "kind": existing.get("kind") or "cli",
                "sessionKey": session_key,
                "agent": agent,
                "handle": handle,
                "runId": run_id,
                "nodeId": node_id,
                "createdAtMs": existing.get("createdAtMs", now),
                "updatedAtMs": now,
            }
            try:
                self._commit()
            except OSError as e:  # noqa: BLE001 - persistence is best-effort
                self._invalidate_cache()
                logger.warning("subagent instance registry write failed (dag node link dropped): {}", e)

        await self._run_write(_apply)

    async def unbind(self, session_key: str, agent: str, handle: str) -> bool:
        """Drop only the transport session id, keeping the instance itself.

        What a failed resume actually learned is that this ``agentId`` is stale,
        not that the instance stopped existing -- and the instance is what the
        chip strip and ``/instance`` list are drawn from. Deleting the row
        instead took the instance off screen for the length of the turn that was
        recovering it, and permanently if that turn then failed, since only a
        *successful* turn commits the replacement id.
        """
        key = (session_key, canonical_agent_name(agent), handle)

        def _apply() -> bool:
            records = self._load()
            rec = records.get(key)
            if rec is None or rec.get("agentId") is None:
                return False
            row = {**copy.deepcopy(rec), "agentId": None, "updatedAtMs": int(time.time() * 1000)}
            if row.get("spawnOwner") != _SPAWN_OWNER.get():
                row.pop("spawnOwner", None)
            records[key] = row
            try:
                self._commit()
            except OSError as e:  # noqa: BLE001 - persistence is best-effort
                self._invalidate_cache()
                logger.warning("subagent instance registry write failed (binding drop reverted): {}", e)
                return False
            return True

        return await self._run_write(_apply)

    async def forget(self, session_key: str, agent: str, handle: str) -> bool:
        """Drop one record (e.g. after its CLI-side session was pruned). Returns
        whether a record was actually removed."""
        key = (session_key, canonical_agent_name(agent), handle)

        def _apply() -> bool:
            records = self._load()
            if key not in records:
                return False
            del records[key]
            try:
                self._commit()
            except OSError as e:  # noqa: BLE001 - persistence is best-effort
                self._invalidate_cache()
                logger.warning("subagent instance registry write failed (record drop reverted): {}", e)
                return False
            return True

        return await self._run_write(_apply)

    async def delete_session(self, session_key: str) -> int:
        """Drop every record for a deleted chat session. Returns the count removed."""

        def _apply() -> int:
            records = self._load()
            doomed = [k for k in records if k[0] == session_key]
            for key in doomed:
                del records[key]
            if doomed:
                try:
                    self._commit()
                except OSError as e:  # noqa: BLE001 - persistence is best-effort
                    self._invalidate_cache()
                    logger.warning("subagent instance registry write failed (session delete reverted): {}", e)
                    return 0
            return len(doomed)

        return await self._run_write(_apply)

    def list_instances(self, session_key: str | None = None) -> list[dict[str, Any]]:
        """Most-recently-used first, optionally scoped to one session; each row is a deep copy."""
        stamp = self._file_stamp()
        with self._overlay_lock:
            snapshot = self._snapshot
            if snapshot is not None and (snapshot[0] != stamp or self._unflushed):
                snapshot = None
        if snapshot is not None:
            records = [
                copy.deepcopy(rec) for rec in snapshot[1] if session_key is None or rec.get("sessionKey") == session_key
            ]
        elif self._state_lock.acquire(blocking=False):
            try:
                records = [
                    copy.deepcopy(rec)
                    for rec in self._load().values()
                    if session_key is None or rec.get("sessionKey") == session_key
                ]
            finally:
                self._state_lock.release()
        else:
            # A writer is inside _flush(). Read the last atomic file from disk
            # without blocking on _state_lock so sync callers and the gateway
            # event loop stay responsive while disk I/O is stalled.
            _disk_stamp, disk_records, read_ok = self._read_disk_records()
            self._apply_unflushed_overlay(disk_records, read_ok=read_ok, evict=False)
            records = [
                copy.deepcopy(rec)
                for rec in disk_records.values()
                if session_key is None or rec.get("sessionKey") == session_key
            ]
        return sorted(records, key=lambda r: r.get("updatedAtMs") or 0, reverse=True)


def reconcile_instance_rows(
    rows: list[dict[str, Any]],
    *,
    live_handles: "Callable[[str], set[tuple[str, str]]]",
    active_run_ids: "Callable[[], set[str]]",
) -> list[dict[str, Any]]:
    """Rewrite rows the process index says are not actually running.

    The registry is durable and the task index is not, so a gateway that was
    killed mid-spawn leaves rows reading ``running`` forever. Whether one is
    genuinely live is answered by a different index per kind: a spawn (``cli``,
    which is also what a built-in or HTTP instance is recorded as) by the
    manager's in-flight handles, a ``dag-node`` by its run still being active.
    A kind with neither is left alone rather than guessed at.

    Shared by the TUI and the web RPC rather than derived twice: two surfaces
    disagreeing about which instances are live is the hardest kind of bug to
    find later. The two indexes arrive as callables so this module stays free of
    the manager and the DAG tool -- neither of which the registry knows about.

    Never mutates a row: the registry hands out detached copies, so a rewrite in
    place would only change the caller's copy and never reach a later read.
    """
    live_by_session: dict[str, set[tuple[str, str]]] = {}
    runs: set[str] | None = None
    out: list[dict[str, Any]] = []
    for row in rows:
        kind = row.get("kind")
        if kind == "dag-node" and row.get("status") in ("pending", "running"):
            if runs is None:
                runs = active_run_ids()
            if row.get("runId") not in runs:
                out.append({**row, "status": "interrupted"})
                continue
        elif kind in ("cli", "acp") and row.get("status") in ("pending", "running"):
            # An acp row answers to the same in-flight index as a cli spawn:
            # a bound server whose process died leaves no live handle, and
            # without this branch such a row read "running" forever.
            session_key = row.get("sessionKey", "")
            if session_key not in live_by_session:
                live_by_session[session_key] = {
                    (canonical_agent_name(agent), handle) for agent, handle in live_handles(session_key)
                }
            if (canonical_agent_name(row.get("agent", "")), row.get("handle")) not in live_by_session[session_key]:
                out.append({**row, "status": "interrupted"})
                continue
        out.append(row)
    return out


_registry: InstanceRegistry | None = None


def get_registry() -> InstanceRegistry:
    """Process-wide registry, so the gateway's RPC reads what the backend wrote."""
    global _registry
    if _registry is None:
        _registry = InstanceRegistry()
    return _registry


@dataclass
class _HeldLock:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


_handle_locks: dict[_Key, _HeldLock] = {}

# Which task currently holds each key, so a nested acquire from that same task
# passes straight through. Without this, a caller that takes the lock and then
# calls a backend that takes it again deadlocks on a plain asyncio.Lock: it is
# waiting for itself, with no timeout and nothing logged.
_handle_owners: dict[_Key, "asyncio.Task[Any]"] = {}


@asynccontextmanager
async def hold_handle(session_key: str, agent: str, handle: str) -> AsyncIterator[None]:
    """Serialize everything that resumes one stateful instance handle.

    A handle maps to a single session inside the CLI's own store; two runs
    resuming it at once interleave that session's transcript or corrupt it.
    Process-wide and keyed by the handle rather than held on a backend object,
    because the DAG tool and the sub-agent manager build *separate* backends
    from the same config -- a per-backend lock would let a spawn and a DAG node
    resume the same session side by side.

    The refcount is taken before the lock is awaited, so a waiter keeps the
    entry alive and the map never strands a lock two callers disagree about.

    Re-entrant within one task, and it has to be: the direct-chat path takes
    this around a whole turn, and the cli backend takes it again around its own
    lookup-run-commit sequence. Both are right to -- each is the outermost hold
    on some other path -- and the two together are still one resumption, which
    is what the lock protects. Non-reentrant, that pair is a deadlock with no
    error and no timeout: the turn's record simply stays ``running`` forever.
    """
    key = (session_key, canonical_agent_name(agent), handle)
    current = asyncio.current_task()

    if current is not None and _handle_owners.get(key) is current:
        yield
        return

    entry = _handle_locks.get(key)
    if entry is None:
        entry = _handle_locks[key] = _HeldLock()
    entry.users += 1
    try:
        async with entry.lock:
            _handle_owners[key] = current  # type: ignore[assignment]
            try:
                yield
            finally:
                _handle_owners.pop(key, None)
    finally:
        entry.users -= 1
        if entry.users == 0:
            _handle_locks.pop(key, None)


__all__ = [
    "InstanceRegistry",
    "MoveReceipt",
    "RegistryConflictError",
    "bounded_write_lock",
    "get_registry",
    "default_registry_path",
    "hold_handle",
    "hold_spawn_owner",
]
