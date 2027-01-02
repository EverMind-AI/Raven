"""Runs left on registered machines by a process before this one, picked up and reported to their sessions.

After startup the Host reads each outstanding turn from its machine
(:func:`raven.acp_client.remote_resume.pick_up`) and reports the outcome to
the conversation that asked. Managed runs retry independently if the Node
is unreachable. Ordinary runs wait for the next startup. An interrupted
pick-up or a rejected announcement leaves the record on disk.
A cli entry's run is picked up the same way, its command's whole output being
its reply (``CliAgentBackend.pick_up``). Each run is picked up under a claim on its record
(:func:`raven.acp_client.remote_runs.claim`): two processes of one Raven home
that start together pick it up once, not once each.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from loguru import logger

from raven.acp_client import remote, remote_resume, remote_runs
from raven.acp_client.acp_agent import AcpAgentBackend
from raven.agent.subagent import activity
from raven.agent.subagent.backends.cli_agent import CliAgentBackend
from raven.agent.subagent.dag_store import index_guard, publish_spawn_outcome, recover_node_outcome
from raven.agent.subagent.direct_chat import DirectChatRecord, direct_root
from raven.agent.subagent.history import NODE_ID_PATTERN, SpawnRecord, node_file_in, nodes_root, session_history_root
from raven.agent.subagent.instances import get_registry
from raven.agent.subagent.run_ending import picked_up_ending
from raven.utils.atomic_io import atomic_replace
from raven.utils.paths import safe_path_segment

#: How long after start the pick-up begins: the channels and the page are up by then, so an announce has a reader.
START_DELAY_S = 2.0
_RETRY_DELAYS_S = (2.0, 4.0, 8.0, 16.0, 30.0)

_SCHEDULED = False
_TASKS: set[asyncio.Task[Any]] = set()


async def _schedule_pending_controls(attempt: int = 0) -> None:
    """Rediscover pending gateway controls independently of the runs that still need to be reported."""
    from raven.ops.remote_path import gateway_nodes

    if attempt:
        await asyncio.sleep(_RETRY_DELAYS_S[min(attempt - 1, len(_RETRY_DELAYS_S) - 1)])
    if remote.leaving():
        return
    try:
        for device, keys in await asyncio.to_thread(remote_runs.pending_gateway_syncs):
            gateway_nodes().schedule_gateway_sync(device, keys)
    except (OSError, sqlite3.OperationalError, RuntimeError):
        logger.warning("Pending gateway controls await synchronization")
        task = asyncio.create_task(_schedule_pending_controls(attempt + 1), name="remote-control-retry")
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
    except (sqlite3.Error, ValueError):
        logger.warning("Cannot read the pending gateway controls")


def schedule_remote_resume(manager: Any, *, delay_s: float = START_DELAY_S) -> asyncio.Task[Any] | None:
    """Pick up the runs left on machines, once per process, in the background."""
    global _SCHEDULED
    if _SCHEDULED or not hasattr(manager, "session_dir_for"):
        return None
    _SCHEDULED = True

    async def _later() -> None:
        await asyncio.sleep(delay_s)
        await _schedule_pending_controls()
        try:
            await resume_remote_runs(manager, retry_managed=True)
        except Exception:  # noqa: BLE001 - a pick-up that fails must not take the host down
            logger.opt(exception=True).warning("picking up the runs left on machines failed")

    task = asyncio.create_task(_later(), name="remote-resume")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task


async def resume_remote_runs(manager: Any, *, retry_managed: bool = False) -> int:
    """Report pending turns. Startup also schedules retries for unreachable managed tasks."""
    pending = remote_runs.pending()
    managed = []
    concluded = 0
    async with asyncio.TaskGroup() as group:
        # Only managed turns have a separate Agent process and isolated session per dispatch.
        for run in pending:
            if run.grant is not None:
                managed.append(group.create_task(_resume_managed(manager, run, retry_managed)))
        for run in pending:
            if remote.leaving():
                logger.info("this computer is stopping: the runs left on machines wait for the next start")
                break
            if run.grant is None and await _resume_one(manager, run):
                concluded += 1
    return concluded + sum(task.result() for task in managed)


async def _resume_managed(manager: Any, run: remote_runs.RemoteRun, retry: bool) -> bool:
    if remote.leaving():
        return False
    result = await _try_managed(manager, run)
    if result is None and retry and not remote.leaving():
        task = asyncio.create_task(_retry_managed(manager, run), name="remote-resume-retry")
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
    return bool(result)


async def _retry_managed(manager: Any, run: remote_runs.RemoteRun) -> None:
    attempt = 0
    while not remote.leaving():
        await asyncio.sleep(_RETRY_DELAYS_S[min(attempt, len(_RETRY_DELAYS_S) - 1)])
        if remote.leaving() or await _try_managed(manager, run) is not None:
            return
        attempt += 1


async def _try_managed(manager: Any, run: remote_runs.RemoteRun) -> bool | None:
    try:
        return await _resume_one(manager, run)
    except Exception:  # A broken record must not cancel a sibling's active pickup.
        logger.opt(exception=True).warning("Managed dispatch {} awaits recovery", run.task)
        return None


async def _resume_one(manager: Any, run: remote_runs.RemoteRun) -> bool | None:
    """Return True after delivery, False when done here, or None to retry an unread record."""
    if not remote_runs.claim(run.task):
        logger.info(
            "the run of {!r} on machine {} is being picked up by another process of this computer",
            run.agent,
            run.machine,
        )
        return False
    concluded = False
    try:
        if run.grant is not None:
            current = remote_runs.refresh(run)
            if current is None:
                return False
            run = current
            try:
                if run.result_reported or remote_runs.gateway_keys(run.grant).result_delivered(run.grant):
                    queued = remote_runs.conclude(run, retry=False)
                    concluded = True
                    return False if queued else None
            except (OSError, ValueError, sqlite3.Error):
                logger.warning("Managed dispatch {} awaits verification", run.task)
                return None
        did = None
        backend = _backend_of(manager, run)
        if backend is None:
            if run.grant is not None:
                logger.warning("Managed dispatch {} awaits its original Agent on {}", run.task, run.machine)
                return None
            picked = remote_resume.PickedUp(
                "error",
                f"the run of {run.agent!r} left on machine {run.machine} cannot be picked up: the agent is no "
                f"longer on the agent table as an {run.kind} agent on that machine; its frames are on the machine, "
                f"task {run.task}",
            )
        else:
            try:
                with activity.collecting() if run.grant is not None else nullcontext() as did:
                    picked = await _pick_up(run, backend)
            except remote_resume.UnreachableError as exc:
                if run.grant is not None:
                    logger.warning("Managed dispatch {} awaits reconnection: {}", run.task, exc)
                else:
                    logger.warning(
                        "the run of {!r} on machine {} waits for a later start: {}", run.agent, run.machine, exc
                    )
                return None
            except Exception as exc:  # noqa: BLE001 - one run's failure is reported as its own, the next is tried
                logger.opt(exception=True).warning(
                    "picking up the run of {!r} on machine {} failed", run.agent, run.machine
                )
                if run.grant is not None:
                    return None
                picked = remote_resume.PickedUp("error", f"the run of {run.agent!r} could not be picked up: {exc}")
        try:
            taken = await _conclude(manager, run, picked.status, picked.reply, did)
        except Exception as exc:  # noqa: BLE001 - a failed delivery must not cancel other pickups
            if run.grant is not None and isinstance(exc, (OSError, sqlite3.Error)):
                logger.warning("Managed dispatch {} awaits delivery", run.task)
                return None
            logger.opt(exception=True).warning(
                "concluding the run of {!r} on machine {} failed; its record stays for the next start",
                run.agent,
                run.machine,
            )
            return False
        if not taken:
            logger.warning(
                "the run of {!r} on machine {} was not delivered; its record stays for the next start",
                run.agent,
                run.machine,
            )
            return False
        remote_runs.conclude(run)
        concluded = True
        return True
    finally:
        if not concluded:
            remote_runs.release(run.task)


async def _pick_up(run: remote_runs.RemoteRun, backend: Any) -> remote_resume.PickedUp:
    """The reply the run owes, read the way its kind is read: a cli entry its command's output, an acp one its turn."""
    if run.kind == "cli":
        return await backend.pick_up(run)
    return await remote_resume.pick_up(run, backend)


def _backend_of(manager: Any, run: remote_runs.RemoteRun) -> Any:
    registry = getattr(manager, "registry", None)
    backend = registry.backend(run.agent) if registry is not None else None
    wanted = CliAgentBackend if run.kind == "cli" else AcpAgentBackend
    if not isinstance(backend, wanted) or backend.machine != run.machine:
        return None
    return backend


def _restore_dag_output(session_dir: Path, run: remote_runs.RemoteRun, result: str, ok: bool) -> tuple[str, str]:
    """Restore only the original session's files, even if a run record names a different root."""
    root = nodes_root(session_dir)
    if (
        root.resolve() != nodes_root(session_dir.resolve())
        or root.resolve() != Path(run.dag_nodes_root).resolve()
        or not re.fullmatch(NODE_ID_PATTERN, run.task_id)
    ):
        raise OSError("Cannot verify the original DAG output location.")
    attempt = run.dag_attempt
    if not node_file_in(root, run.task_id, f"attempt-{attempt}.prompt.md").is_file():
        raise OSError("The original DAG attempt is unavailable.")
    suffix = "out.md" if ok else "error.md"
    archive = node_file_in(root, run.task_id, f"attempt-{attempt}.{suffix}")

    def publish() -> bool:
        atomic_replace(archive, result, newline="")
        # A later attempt may have finished while the original Host was offline.
        try:
            node_file_in(root, run.task_id, f"attempt-{attempt + 1}.prompt.md").stat()
        except FileNotFoundError:
            atomic_replace(node_file_in(root, run.task_id, suffix), result, newline="")
            return True
        return False

    owner = recover_node_outcome(
        session_history_root(session_dir), run.task_id, run_id=run.dag_run_id, ok=ok, publish=publish
    )
    return str(archive), owner


async def _restore_dag_node(session_dir: Path, run: remote_runs.RemoteRun, result: str, ok: bool) -> str:
    async with index_guard(str(session_history_root(session_dir))):
        path, owner = await asyncio.to_thread(_restore_dag_output, session_dir, run, result, ok)
        if owner:
            instances = get_registry()
            rows = await asyncio.to_thread(instances.list_instances, run.session_key)
            previous = next(
                (
                    row
                    for row in rows
                    if row.get("kind") == "dag-node" and row.get("runId") == owner and row.get("nodeId") == run.task_id
                ),
                {},
            )
            updated = dict(
                session_key=run.session_key,
                run_id=owner,
                node_id=run.task_id,
                agent=previous.get("agent") or run.agent,
                status="completed" if ok else "failed",
                attempt_agents=previous.get("attemptAgents"),
                instance=previous.get("nodeInstance"),
                instance_auto=previous.get("nodeInstanceAuto", False),
                selected_routes=previous.get("selectedRoutes"),
                route_evidence=previous.get("routeEvidence"),
            )
            if not await instances.upsert_dag_nodes([updated]):
                raise OSError("The recovered DAG node status was not saved.")
        return path


async def _conclude(
    manager: Any, run: remote_runs.RemoteRun, status: str, reply: str, did: activity.RunActivity | None = None
) -> bool:
    """Close what the dispatch left open here and announce the outcome into its conversation; whether it was taken.

    The record is the caller's to remove, after this: a conclusion cut short
    leaves it for the next start.
    """
    ok = status == "ok"
    session_dir = Path(manager.session_dir_for(run.session_key))
    direct, direct_found = (None, False) if run.dag_attempt else _direct_record(session_dir, run)
    if run.direct_agent and not direct_found:
        raise OSError("The original direct chat is unavailable.")
    record, meta = (None, {}) if direct_found or run.dag_attempt else _spawn_record(session_dir, run)
    record_path = None
    already_saved = record is not None and meta.get("status") != "running"
    if already_saved and record is not None:
        # An exit between finish and index publication leaves a closed but unreadable claim.
        saved = record.file("out.md" if ok else "error.md")
        if not saved.is_file():
            raise OSError("The original spawn output is unavailable.")
        record_path = str(saved)
        history = session_history_root(session_dir)
        async with index_guard(str(history)):
            await asyncio.to_thread(
                publish_spawn_outcome,
                history,
                record.node_id,
                status=meta["status"],
                has_output=ok,
                ended_at_ms=int(meta.get("ended_at_ms") or time.time() * 1000),
            )
    elif run.dag_attempt:
        result = activity.persisted_output(did, reply) if ok else f"Error: {reply}"
        record_path = await _restore_dag_node(session_dir, run, result or "", ok)
    elif (destination := direct or record) is not None:
        if record is not None and run.grant is not None and not (run.origin or {}).get("node_id"):
            # Pin legacy records before closing them. An announcement retry must not pick a newer spawn.
            run.origin = {**(run.origin or {}), "node_id": record.node_id}
            remote_runs.record(run)
        destination.finish(
            status="completed" if ok else "failed",
            output=reply if ok else None,
            error=None if ok else f"Error: {reply}",
            activity=did,
            ending=picked_up_ending(ok, reply),
            require_saved=run.grant is not None,
        )
        suffix = "out.md" if ok else "error.md"
        if record is not None:
            indexed = await manager._finalize_node_claim(run.session_key, record)
            if run.grant is not None and indexed is False:
                raise OSError("The spawn index was not saved.")
            record_path = str(record.file(suffix))
        else:
            record_path = str(destination.dir / suffix)
    try:
        if ok and run.grant is None and run.stateful and run.session_id:
            # Where nothing is bound yet: a dispatch to the same named
            # instance that ran while the pick-up waited bound its own
            # session, and that newer binding stays (``bind_if_absent``;
            # the derived case is ``CliAgentBackend._bind_picked_up``).
            await get_registry().bind_if_absent(run.session_key, run.agent, run.handle, run.session_id, kind=run.kind)
        elif not run.dag_attempt and not already_saved and (run.grant is None or record_path is not None):
            source = run.origin.get("agent") if isinstance(run.origin, dict) else None
            await get_registry().upsert_spawn(
                run.session_key, source or run.agent, run.handle, "completed" if ok else "failed"
            )
    except Exception:  # noqa: BLE001 - the registry row must not keep the result from its reader
        logger.opt(exception=True).warning("the registry row of {}/{} could not be closed", run.agent, run.handle)
    if run.announcement_sent:
        return record_path is not None
    channel, sep, chat_id = run.session_key.partition(":")
    if not (sep and channel and chat_id):
        logger.warning("the run of {!r} has no conversation to report to (session {!r})", run.agent, run.session_key)
        return run.grant is None or record_path is not None
    manager.remember_session(run.session_key)
    origin = _origin_of(run, record, meta, channel=channel, chat_id=chat_id)
    summary = str(run.task_summary or meta.get("task_summary") or f"{run.agent} on machine {run.machine}")
    # The task as the model wrote it, or the summary: never the rendered
    # prompt on disk, which a `{{ ref:... }}` spawn expands a whole file into.
    asked = str(run.authored_task or origin.get("authored_task") or summary)
    taken = await manager._announce_result(
        run.task_id,
        summary,
        asked,
        reply if ok else f"Error: {reply}",
        origin,
        "ok" if ok else "error",
        record_path=record_path,
    )
    return taken is not False


def _origin_of(
    run: remote_runs.RemoteRun, record: SpawnRecord | None, meta: dict[str, Any], *, channel: str, chat_id: str
) -> dict[str, Any]:
    """The dispatch's origin for the announce: as the manager added it to the record, or made up from what is left.

    What ``spawn`` builds -- instance, handle, node, tool call, the task as
    authored -- the manager adds to the record when the run is left
    (:func:`raven.acp_client.remote_runs.annotate`). A host killed outright
    never did: then the spawn record names the node, a handle that is not
    the dispatch's id is the instance, and the conversation is read off the
    session key.
    """
    origin: dict[str, Any] = dict(run.origin) if isinstance(run.origin, dict) else {}
    origin.setdefault("agent", run.agent)
    origin.setdefault("handle", run.handle)
    origin.setdefault("instance", run.handle if run.handle != run.task_id else None)
    origin.setdefault("node_id", (record.node_id if record is not None else None) or meta.get("call_id") or run.task_id)
    if run.authored_task:
        origin.setdefault("authored_task", run.authored_task)
    origin.update({"channel": channel, "chat_id": chat_id, "session_key": run.session_key})
    return origin


def _direct_record(session_dir: Path, run: remote_runs.RemoteRun) -> tuple[DirectChatRecord | None, bool]:
    """Find the direct turn by its dispatch id, including one already concluded on a prior pickup."""
    if not run.task_id or (run.grant and isinstance(run.origin, dict) and run.origin.get("node_id")):
        return None, False
    agent = run.direct_agent or run.agent
    root = direct_root(session_dir, agent, run.handle)
    try:
        paths = list(root.iterdir())
    except FileNotFoundError:
        return None, False
    except OSError:
        if run.grant is not None:
            raise
        return None, False
    suffix = f"-{safe_path_segment(run.task_id)}"
    for path in paths:
        if not path.name.endswith(suffix):
            continue
        try:
            meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if run.grant is not None:
                raise OSError("Cannot verify the original direct turn.") from exc
            continue
        if not isinstance(meta, dict) or meta.get("agent") != agent or meta.get("handle") != run.handle:
            continue
        if meta.get("status") != "running":
            if run.direct_agent:
                suffix = "out.md" if meta.get("status") == "completed" else "error.md"
                if not (path / suffix).is_file():
                    raise OSError("The original direct chat output is unavailable.")
            return None, True
        try:
            prompt = (path / "prompt.md").read_text(encoding="utf-8")
        except OSError:
            prompt = ""
        return DirectChatRecord(
            path, agent=agent, handle=run.handle, started_at_ms=0, session_dir=session_dir, task=prompt
        ), True
    return None, False


def _spawn_record(session_dir: Path, run: remote_runs.RemoteRun) -> tuple[SpawnRecord | None, dict[str, Any]]:
    """Resolve the original dispatch, including a managed retry after its record closed.

    The one the manager named when it left the run -- ``node_id`` in the
    run's origin (:func:`raven.acp_client.remote_runs.annotate`): a newer
    turn to the same named instance opens its own record, ``running`` and
    under the handle, as its dispatch starts, and that record is the newer
    turn's to finish. A run a host killed outright carries no origin; for it
    the latest of this agent and handle left running is the best guess.
    """
    root = nodes_root(session_dir)
    origin = run.origin if isinstance(run.origin, dict) else {}
    named = str(origin.get("node_id") or "")
    if named:
        if not re.fullmatch(NODE_ID_PATTERN, named):
            return None, {}
        meta = _open_meta(root / f"{named}.meta.json", run, pinned=run.grant is not None)
        if meta is None:
            return None, {}
        return _record(root, session_dir, named), meta
    best: tuple[int, str, dict[str, Any]] | None = None
    for path in root.glob("*.meta.json") if root.is_dir() else []:
        meta = _open_meta(path, run)
        if meta is None:
            continue
        started = int(meta.get("started_at_ms") or 0)
        if best is None or started > best[0]:
            best = (started, path.name[: -len(".meta.json")], meta)
    if best is None:
        return None, {}
    _, node_id, meta = best
    return _record(root, session_dir, node_id), meta


def _open_meta(path: Path, run: remote_runs.RemoteRun, *, pinned: bool = False) -> dict[str, Any] | None:
    """An exact managed identity may read a closed record, a handle search may not."""
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if pinned:
            raise OSError("Cannot verify the original spawn record.") from exc
        return None
    if not isinstance(meta, dict) or (not pinned and meta.get("status") != "running"):
        return None
    source = run.origin.get("agent") if isinstance(run.origin, dict) else None
    if meta.get("agent") != (source or run.agent) or str(meta.get("handle") or "") != run.handle:
        return None
    return meta


def _record(root: Path, session_dir: Path, node_id: str) -> SpawnRecord:
    task = ""
    try:
        task = (root / f"{node_id}.prompt.md").read_text(encoding="utf-8")
    except OSError:
        pass
    return SpawnRecord(root, session_dir=session_dir, task=task, node_id=node_id)


__all__ = ["START_DELAY_S", "resume_remote_runs", "schedule_remote_resume"]
