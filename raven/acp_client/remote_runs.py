"""What this computer keeps of a run on a registered machine, for as long as the run is in flight.

A run on a machine belongs to the machine's daemon (:mod:`raven.node.server`):
it goes on, and its frames are kept there, when this process is gone -- killed,
restarted with ``/restart``, or stopped on purpose. What this process has to
keep is what the machine does not know, so that the next process can pick the
run up where this one left it: whose run it is (the Raven session, the agent,
the instance handle, the dispatch), the ACP session the turn runs in, the id
of the prompt whose answer is awaited, how many of the agent's frames reached
here, the ids this side has used, and what the agent answered to
``initialize`` on the connection -- none of the ACP part for a cli entry's
command, whose whole output is its reply, read from the start. One file per run under
``<raven home>/machines/runs/<task>.json``, owner-only, written when the turn
starts and removed once its outcome has reached the conversation: by the
manager, after its announce of the reply was taken (:func:`forget_dispatch`),
by the backend when the turn ended here with no reply, or by the process that
picked the run up, once it has reported it. A host that stops between the
agent's answer and the announce has the record still, and the next start
reads the reply again: the record moves past no frame of the turn itself, so
the turn is replayed whole. A
file left behind is a run to pick up (:mod:`raven.acp_client.remote_resume`),
by one process at a time: the pick-up is made under a claim beside the record
(:func:`claim`), since two processes of one Raven home can start together.
No address is in it: the machine is named by its registry id.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.home import raven_home
from raven.providers.gateway_keys import GatewayKeys
from raven.utils.model_gateway import ContractError, Device, Grant
from raven.utils.pid import pid_alive

if TYPE_CHECKING:
    from raven.agent.subagent.activity import DeferredResult

#: Where the records live under the raven home.
RUNS_DIR = ("machines", "runs")
VERSION = 1


@dataclass
class RemoteRun:
    """One turn running on a machine, as this computer must remember it to pick it up again."""

    machine: str
    """The registry id of the machine."""
    task: str
    """The task id the machine's daemon runs the agent under."""
    agent: str
    session_key: str
    handle: str
    task_id: str
    """The dispatch's id on this computer (the manager's), which the announce names."""
    session_id: str
    """The ACP session the turn runs in."""
    prompt_id: int
    """The JSON-RPC id of the ``session/prompt`` whose answer is awaited."""
    next_id: int
    """The id the request after the prompt would carry; a later process goes on past it."""
    initialize: Any
    """The agent's answer to ``initialize`` on this connection: the capabilities of the process serving it."""
    launch_key: str
    config_key: str
    session_cwd: str
    stateful: bool
    launch_cwd: str = ""
    """The launch ``cwd`` the pooled connection used, so adoption after a restart lands on the same slot."""
    received: int = 0
    """How many of the agent's frames this computer had read when the prompt went out: where an attach goes on
    from, so a pick-up reads the turn from its first frame."""
    stderr_received: int = 0
    """How many of the agent's stderr lines had reached this computer when the prompt went out: where a pick-up
    asks the stderr replay from. An ACP agent is one task across every prompt its process is sent, so what the
    earlier prompts wrote is not read again into this turn's tail and journal; a cli run, whose task is the
    command's own, keeps 0 and reads all of it."""
    started: float = field(default_factory=time.time)
    kind: str = "acp"
    """``acp`` for a turn in an ACP session, ``cli`` for a command whose whole output is the reply
    (:mod:`raven.agent.subagent.backends.cli_agent`): which entry picks the run up, and how."""
    authored_task: str = ""
    """The task as the dispatching model wrote it: what the announce after a restart quotes, never the rendered prompt."""
    task_summary: str = ""
    """The dispatch's summary, as the announce names the run."""
    origin: dict[str, Any] | None = None
    """The dispatch's origin as the manager built it (instance, handle, node, tool call), added when the run is
    left (:func:`annotate`); ``None`` for a host that stopped before it could say so."""

    grant: Grant | None = None
    dag_nodes_root: str = ""
    dag_attempt: int = 0
    dag_run_id: str = ""
    direct_agent: str = ""
    announcement_sent: bool = False
    result_reported: bool = False
    """The outcome reached the caller. Only its managed ACK may remain to be queued."""

    def as_json(self) -> dict[str, Any]:
        return {"version": VERSION, **asdict(self)}

    @classmethod
    def from_json(cls, data: Any) -> RemoteRun | None:
        """A record read back, or ``None`` for one this version does not read."""
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return None
        fields = {name for name in cls.__dataclass_fields__}
        try:
            run = cls(**{key: value for key, value in data.items() if key in fields})
            if type(run.result_reported) is not bool or type(run.announcement_sent) is not bool:
                return None
            if not isinstance(run.direct_agent, str) or (run.direct_agent and (run.dag_attempt or not run.grant)):
                return None
            if type(run.dag_attempt) is not int or run.dag_attempt < 0 or not isinstance(run.dag_nodes_root, str):
                return None
            if not isinstance(run.dag_run_id, str) or (run.dag_run_id and not run.dag_attempt):
                return None
            if bool(run.dag_attempt) != bool(run.dag_nodes_root) or (run.dag_attempt and run.grant is None):
                return None
            if run.grant is not None:
                run.grant = Grant.from_wire(data["grant"])
                if run.kind != "acp" or run.grant.task != run.task or run.grant.plan.device.machine != run.machine:
                    return None
        except (TypeError, ContractError):
            return None
        if not (run.machine and run.task and run.agent and (run.session_id or run.kind == "cli")):
            return None
        return run


def runs_dir() -> Path:
    """The directory of the records, made owner-only."""
    path = raven_home().joinpath(*RUNS_DIR)
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.chmod(0o700)
    return path


def path_of(task: str) -> Path:
    return runs_dir() / f"{task}.json"


def record(run: RemoteRun) -> Path:
    """Write ``run``'s record, whole and owner-only, in place of any earlier one."""
    path = path_of(run.task)
    tmp = path.with_suffix(".json.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(run.as_json(), handle, default=str)
        if run.result_reported:
            handle.flush()
            os.fsync(handle.fileno())
    os.replace(tmp, path)
    return path


def annotate(task_id: str, **fields: Any) -> bool:
    """Add ``fields`` to the record of the dispatch ``task_id`` (the manager's id); whether there was one.

    What the manager knows and the backend that wrote the record did not --
    the dispatch's origin and summary -- written when the manager learns the
    run was left, so the announce after a restart carries what the announce
    here would have. A host killed outright never gets here, and the record
    is read without them then (:mod:`raven.agent.subagent.resume_remote`).
    """
    for run in pending():
        if run.dag_attempt or run.task_id != task_id:
            continue
        for name, value in fields.items():
            setattr(run, name, value)
        try:
            record(run)
        except OSError as exc:
            logger.warning("remote run record {} could not be annotated: {}", run.task, exc)
            return False
        finally:
            if run.grant is not None:
                release(run.task)
        return True
    return False


def forget(task: str) -> None:
    """Remove the record of ``task``, and the claim on it: the turn ended here, or was concluded here."""
    with contextlib.suppress(FileNotFoundError, OSError):
        path_of(task).unlink()
    release(task)


def gateway_keys(grant: Grant) -> GatewayKeys:
    return GatewayKeys(raven_home() / "model-gateway" / "keys.sqlite3", authority_id=grant.plan.device.authority_id)


def pending_gateway_syncs() -> list[tuple[Device, GatewayKeys]]:
    """Reopen authorities with pending results, revocations or installations."""
    path = raven_home() / "model-gateway" / "keys.sqlite3"
    return [
        (device, GatewayKeys(path, authority_id=device.authority_id))
        for device in GatewayKeys.pending_sync_devices(path)
    ]


_DELIVERY_RETRIES: set[asyncio.Task[None]] = set()
_RECEIPT_RETRY_S = 2.0


def _enqueue_receipt(grant: Grant) -> GatewayKeys:
    keys = gateway_keys(grant)
    keys.note_result(grant, delivered=True)
    return keys


def _send_receipt(grant: Grant, keys: GatewayKeys) -> None:
    from raven.ops.remote_path import gateway_nodes

    try:
        asyncio.get_running_loop()
        gateway_nodes().schedule_gateway_sync(grant.plan.device, keys)
    except RuntimeError:
        logger.warning("Managed result synchronization deferred for {}", grant.task)


def conclude(run: RemoteRun, *, retry: bool = True) -> bool:
    """Return whether the ACK is durable. An already reported turn must never be displayed again."""
    if run.grant is not None:
        if not run.result_reported:
            run.result_reported = True
            try:
                record(run)
            except OSError:
                logger.warning("Managed delivery marker could not be written for {}", run.task)
        try:
            keys = _enqueue_receipt(run.grant)
        except (OSError, sqlite3.Error, ContractError):
            release(run.task)
            logger.warning("Managed result acknowledgement deferred for {}", run.task)
            if retry:
                with contextlib.suppress(RuntimeError):
                    task = asyncio.get_running_loop().create_task(_retry_reported(run), name="gateway-receipt")
                    _DELIVERY_RETRIES.add(task)
                    task.add_done_callback(_DELIVERY_RETRIES.discard)
            return False
        _send_receipt(run.grant, keys)
    forget(run.task)
    return True


async def _retry_reported(run: RemoteRun) -> None:
    """Retry only the ledger write for a live delivery, independently of restart recovery."""
    from raven.acp_client import remote

    delay = _RECEIPT_RETRY_S
    while run.grant is not None and not remote.leaving():
        await asyncio.sleep(delay)
        if remote.leaving() or not claim(run.task):
            return
        try:
            if refresh(run) is None:
                return
            keys = await asyncio.to_thread(_enqueue_receipt, run.grant)
            path_of(run.task).unlink(missing_ok=True)
        except (OSError, sqlite3.Error, ContractError):
            delay = min(30, delay * 2)
            continue
        finally:
            release(run.task)
        _send_receipt(run.grant, keys)
        return


@contextlib.contextmanager
def report_on_return(owner: DeferredResult | None) -> Iterator[Callable[[RemoteRun], bool]]:
    """Transfer a managed reply to its output writer or conclude it when the backend returns."""
    pending_result: RemoteRun | None = None

    def hold(run: RemoteRun) -> bool:
        nonlocal pending_result
        if run.grant is None:
            return False
        pending_result = run
        return True

    try:
        yield hold
        if pending_result is not None:
            run = pending_result
            if owner and (owner.session_key, owner.task_id) == (run.session_key, run.task_id):
                owner.on_save = lambda: conclude(run)
                owner.on_release = lambda: release(run.task)
            else:
                conclude(run)
            pending_result = None
    finally:
        if pending_result is not None:
            release(pending_result.task)


def retry_deliveries(device: Device, keys: GatewayKeys) -> None:
    """Transfer already reported results to the ACK queue without picking up the Agent again."""
    for run in pending():
        if not run.result_reported or run.grant is None or run.grant.plan.device != device:
            continue
        if not claim(run.task):
            continue
        try:
            current = refresh(run)
            if current is None or not current.result_reported:
                continue
            keys.note_result(run.grant, delivered=True)
            path_of(run.task).unlink(missing_ok=True)
        finally:
            release(run.task)


def forget_dispatch(task_id: str, *, saved: bool = True) -> bool:
    """Remove the record of the dispatch ``task_id`` (the manager's id), and its claim; whether there was one.

    The manager's end of a run that returned here. The backend leaves the
    record behind with the reply when the caller reports the reply itself
    (``reported_by_caller``), and it goes once the announce was taken: a
    host that stops between the two has the way back to the run still.
    """
    for run in pending():
        if not run.dag_attempt and run.task_id == task_id:
            if not saved and run.grant is not None:
                # The conversation already received its summary. Replay only to repair the archive.
                run.announcement_sent = True
                try:
                    record(run)
                except OSError:
                    logger.warning("Could not save announcement status for {}", run.task)
                finally:
                    release(run.task)
                return False
            conclude(run)
            return True
    return False


def claim_path(task: str) -> Path:
    """Beside the record: the file naming the process that is picking ``task`` up."""
    return runs_dir() / f"{task}.json.claim"


def claim(task: str) -> bool:
    """Take the pick-up of ``task`` for this process; ``False`` while a live process of this computer holds it.

    Two processes of one Raven home can start together -- a gateway and a
    page stack -- and each would pick the same run up: the machine's daemon
    hands the task to whichever attaches last, and the other waits out a
    prompt that will never answer it, then reports to the conversation a
    failure the run did not have. So a run is picked up under a claim: a
    file beside its record naming the process that holds it, made whole and
    linked into place, so two processes cannot both make it. A claim whose
    process is gone is taken over. :func:`forget` removes it with the
    record; :func:`release` alone, when the run is left for a later start.
    """
    path = claim_path(task)
    with _one_at_a_time():
        for _ in range(2):
            if _take(path):
                return True
            holder = _holder(path)
            if holder is not None and pid_alive(holder):
                return False
            with contextlib.suppress(OSError):
                path.unlink()
    return False


@contextlib.contextmanager
def _one_at_a_time() -> Iterator[None]:
    """The claims of this home taken one process at a time, so the claim a process removes is the one it judged dead.

    Judging a claim stale and taking it over are two steps, and between them
    another process could make a fresh claim at the same path -- which the
    first then removed and took, two processes picking one run up after all.
    An advisory lock on one file beside the claims holds the two steps
    together; the kernel drops it with the process, so a holder that dies
    leaves no lock behind. Where the lock file cannot be made, the claim
    goes on without it and says so if it fails.
    """
    try:
        fd = os.open(runs_dir() / "claims.lock", os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        yield
        return
    try:
        _lock(fd)
        yield
    finally:
        with contextlib.suppress(OSError):
            _unlock(fd)
        os.close(fd)


try:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)

except ImportError:  # pragma: no cover - the other platform
    import msvcrt

    def _lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)

    def _unlock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def release(task: str) -> None:
    """Give the claim on ``task`` up: the run waits for a later start."""
    with contextlib.suppress(FileNotFoundError, OSError):
        claim_path(task).unlink()


def _take(path: Path) -> bool:
    """``path`` made as this process's claim, whole, and only where nothing is: ``True`` when it is ours."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        except OSError:
            # No hard links here: made in place, with a moment in which it names nobody yet.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(str(os.getpid()))
        return True
    except FileExistsError:
        return False
    except OSError as exc:
        logger.warning("remote run record {}: a claim could not be made: {}", path.name, exc)
        return False
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def _holder(path: Path) -> int | None:
    """The process a claim names, or ``None`` for one that names nobody."""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def refresh(run: RemoteRun) -> RemoteRun | None:
    """Re-read after claiming. A prior owner may have sent the prompt or finished since the scan."""
    try:
        current = RemoteRun.from_json(json.loads(path_of(run.task).read_bytes()))
    except (OSError, ValueError):
        return None
    if current is None or current.task != run.task or current.grant != run.grant:
        return None
    return current


def pending() -> list[RemoteRun]:
    """Every run a process of this Raven left on a machine, oldest first.

    A record that is not JSON -- half a write, a disk that filled, bytes
    that are not UTF-8 -- is set aside once, under a name that says so, and
    named in the log that once; nothing can be picked up from it, and a
    start that warned about it every time would be warning about a run
    nobody reports. One that cannot be opened at all, or that a later
    version wrote, is left where it is. One bad record never stops the
    others from being read.
    """
    out: list[RemoteRun] = []
    for path in sorted(runs_dir().glob("*.json")):
        try:
            data = path.read_bytes()
        except OSError as exc:
            logger.warning("remote run record {} could not be read: {}", path.name, exc)
            continue
        try:
            # The bytes, not a text read: a record that is not UTF-8 fails
            # here, as not JSON (``UnicodeDecodeError`` is a ``ValueError``),
            # and is set aside like one, instead of ending the whole scan.
            run = RemoteRun.from_json(json.loads(data))
        except ValueError as exc:
            aside = path.with_name(f"{path.name}.unreadable-{int(time.time())}")
            try:
                os.replace(path, aside)
            except OSError as moving:
                logger.warning(
                    "remote run record {} is not JSON ({}) and could not be set aside: {}", path.name, exc, moving
                )
                continue
            logger.warning(
                "remote run record {} is not JSON ({}); set aside as {}, nothing is picked up from it",
                path.name,
                exc,
                aside.name,
            )
            continue
        if run is None:
            logger.warning("remote run record {} is not one this version reads; left alone", path.name)
            continue
        out.append(run)
    return sorted(out, key=lambda run: run.started)


class Tracker:
    """One run's record, kept current until the prompt is out, and removed when the turn ends here.

    ``received`` is what a channel endpoint's watcher calls after every frame
    the connection has handed on (:class:`raven.node.client.ChannelEndpoint`).
    It moves the record only until ``prompt_sent``: the turn's own frames are
    never checkpointed, since the reply is put together from all of them --
    the chunks before the answer as much as the answer -- and a process that
    picks the run up has to read the turn from its first frame. ``stderr_count``
    is read once, as the prompt goes out: the stderr lines before it are the
    earlier prompts', and a pick-up asks the replay from past them.
    """

    def __init__(self, run: RemoteRun, *, stderr_count: Callable[[], Any] | None = None) -> None:
        self.run = run
        self.kept = False
        self._stderr_count = stderr_count
        if run.grant is not None and not claim(run.task):
            raise OSError("Another Host owns this managed dispatch.")
        try:
            record(run)
        except BaseException:
            if run.grant is not None:
                release(run.task)
            raise

    def prompt_sent(self, request_id: int) -> None:
        """The prompt went out under ``request_id``: what a later process awaits the answer to; the stderr line
        count is taken now."""
        self.run.prompt_id = request_id
        self.run.next_id = request_id + 1
        if self._stderr_count is not None:
            n = self._stderr_count()
            if isinstance(n, int) and not isinstance(n, bool) and n > self.run.stderr_received:
                self.run.stderr_received = n
        try:
            record(self.run)
        except OSError as exc:
            if self.run.grant is not None:
                raise OSError("Cannot persist the managed prompt identity.") from None
            logger.warning("remote run record {} could not be updated: {}", self.run.task, exc)

    def received(self, n: int) -> None:
        if self.run.prompt_id > 0 or n <= self.run.received:
            return
        self.run.received = n
        try:
            record(self.run)
        except OSError as exc:
            logger.warning("remote run record {} could not be updated: {}", self.run.task, exc)

    def close(self, *, keep: bool, reported_by_caller: bool = False) -> None:
        """The turn ended here (``keep`` false), or the record stays (``keep`` true): the turn goes on without
        this process, or the caller reports the reply and forgets the record then (:func:`forget_dispatch`)."""
        self.kept = keep
        if not keep:
            conclude(self.run)
        elif self.run.grant is not None and not reported_by_caller:
            release(self.run.task)


# The dispatches whose turns this process left running on a machine, by the manager's task id: the
# manager reads one as left, not cancelled, when the run's task is cancelled at shutdown.
_LEFT: set[str] = set()


def mark_left(task_id: str) -> None:
    _LEFT.add(task_id)


def was_left(task_id: str) -> bool:
    """Whether the dispatch ``task_id`` was left running on its machine; read once."""
    try:
        _LEFT.remove(task_id)
    except KeyError:
        return False
    return True


__all__ = [
    "RUNS_DIR",
    "RemoteRun",
    "Tracker",
    "annotate",
    "claim",
    "claim_path",
    "conclude",
    "gateway_keys",
    "forget",
    "forget_dispatch",
    "mark_left",
    "path_of",
    "pending",
    "record",
    "report_on_return",
    "refresh",
    "retry_deliveries",
    "release",
    "runs_dir",
    "was_left",
]
