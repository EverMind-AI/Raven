"""Where a session's sub-agent call history is kept on disk.

Both ways of delegating to a sub-agent record what they were asked and what
they answered, inside that session's metadata directory:

    <agent home>/sessions/<group>/<chat_id>/subagents/
    |-- mas_dag/<run_id>/         what is run-scoped: graph.json, manifest.json
    `-- nodes/<node_id>.*         one task's files, flat across both surfaces

``<group>`` is the project slug on ``raven tui`` / ``raven agent`` and the
channel name on the gateway. Rather than re-derive it, the roots below take
the directory from ``SessionManager.session_dir``, so ``<chat_id>.jsonl`` and
``<chat_id>/`` sit side by side even where the two derivations would disagree
-- a transcript written before project grouping keeps its old group, and only
the session manager knows that.

This is deliberately not inside the session's *working* directory: the history
is an audit trail the agent owns, with the same lifetime as the transcript,
while the working directory holds user artifacts and is configured per channel
(or is a project checkout). ``sessions`` is a protected subtree
(raven/agent/workdir.py), so a working directory can never be aimed at it and
no tool write can reach the history.

A file name is never derived from a sub-agent's output, only from ids raven
mints itself, so nothing here is attacker-controlled.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loguru import logger

from raven.agent.subagent.activity import persisted_output
from raven.utils.atomic_io import atomic_replace
from raven.utils.paths import safe_path_segment

_HISTORY_DIRNAME = "subagents"
_DAG_DIRNAME = "mas_dag"
_NODES_DIRNAME = "nodes"

# A node id is a path segment under the flat node root and the key a later task
# references the node by, so it is refused rather than sanitised: a mangled id
# would still be the key, and `{{ <id>.output }}` would name a file nothing
# wrote. Shared by both delegation surfaces -- see `dag_graph.DagNodeSpec` and
# `SpawnTool.execute`.
NODE_ID_PATTERN = r"^[A-Za-z0-9_-]+$"


_STAMP_LOCK = threading.Lock()
_LAST_STAMP_US = 0


def history_stamp() -> str:
    """A UTC stamp that is strictly increasing within this process.

    ``<stamp>-<suffix>`` ids are sorted lexicographically by every reader of
    this tree, and the suffix carries no order at all -- it is a task id or
    random hex. So the stamp is the whole ordering, and a stamp only accurate
    to the second made two calls in one second sort by random hex: the panel
    reshuffled them on every poll, and the listing test that asserts newest
    first failed about one run in six.

    Microseconds are not enough on their own -- two spawns land in the same
    microsecond often enough to tie -- so a tie (or a clock that steps back)
    takes the next microsecond instead. That keeps ids ordered by the order
    they were minted in, which is what the readers actually mean by newest.
    """
    global _LAST_STAMP_US
    with _STAMP_LOCK:
        now = int(datetime.now(timezone.utc).timestamp() * 1_000_000)
        if now <= _LAST_STAMP_US:
            now = _LAST_STAMP_US + 1
        _LAST_STAMP_US = now
    whole = datetime.fromtimestamp(now // 1_000_000, tz=timezone.utc)
    return f"{whole.strftime('%Y%m%dT%H%M%S')}{now % 1_000_000:06d}Z"


def make_call_id(task_id: str | None = None) -> str:
    """A sortable id for one ``spawn`` call: ``<UTC timestamp>-<8 hex>``.

    Same shape as ``make_run_id`` for DAG runs, so the two history trees sort
    and read alike. ``task_id`` reuses the id the manager already logs under
    (``Subagent [<task_id>] ...``), so a directory can be tied back to the log
    lines for that run; a caller without one gets a fresh suffix.
    """
    return f"{history_stamp()}-{safe_path_segment(task_id) if task_id else uuid.uuid4().hex[:8]}"


def session_history_root(session_dir: Path) -> Path:
    """The history root inside one session's metadata directory. Not created here.

    ``session_dir`` is what ``SessionManager.session_dir(key)`` returns. Taking
    it rather than rebuilding it from agent home and the key is what keeps the
    history with its transcript: the manager resolves a pre-grouping session to
    the group its file is actually in, and a second derivation here would send
    the history to the group this process would have chosen instead.
    """
    return Path(session_dir) / _HISTORY_DIRNAME


def dag_root(session_dir: Path) -> Path:
    """Where this session's ``run_subagent_dag`` run dirs live."""
    return session_history_root(session_dir) / _DAG_DIRNAME


def nodes_root(session_dir: Path) -> Path:
    """Where this session's node artifacts live, flat and keyed by node id.

    Flat rather than per-run because a node id is unique for the whole
    conversation: giving each run a directory made the same id resolvable only
    through the index that knew which run owned it.
    """
    return nodes_root_in(session_history_root(session_dir))


def nodes_root_in(history_root: Path | str) -> Path:
    """The node-artifact root inside a history root, as :func:`session_history_root` names one."""
    return Path(history_root) / _NODES_DIRNAME


def spawn_live_key(root: Path, node_id: str) -> str:
    """The live-index key a spawn's activity is collected under.

    The record's own address -- the node root of its conversation plus its
    id -- rather than the id alone: a node id is unique for one conversation
    only, and the live index is one per process, so two conversations that
    named a spawn alike would otherwise share an entry (and the first to
    finish would drop the other's). Shared with the readers the way the dag
    side shares ``node_live_key``; the writer holds the root as
    ``SpawnRecord.dir`` and a reader as the node files' root, which both
    resolve from the same session directory.
    """
    return f"spawn:{root}:{node_id}"


def node_file_in(root: Path, node_id: str, name: str) -> Path:
    """One artifact of one node, under a node root the caller already holds.

    The flat naming itself, for callers on the host side that resolved the node
    root already and would otherwise spell ``f"{node_id}.{name}"`` for
    themselves. ``dag_store``'s ``prompt_path_in`` / ``output_path_in`` /
    ``memory_path_in`` are the same convention over the DAG core's abstract
    backend; the two spellings exist because the layers differ, not because the
    rule does.
    """
    return root / f"{node_id}.{name}"


def node_file(session_dir: Path, node_id: str, name: str) -> Path:
    """One artifact of one node, whichever surface wrote it.

    ``name`` is the suffix (``out.md``, ``prompt.md``, ``meta.json``, ...). The
    id is a filename prefix rather than a directory, so a reader that wants a
    node's files never has to know whether a spawn or a graph produced them.
    """
    return node_file_in(nodes_root(session_dir), node_id, name)


def _instance_identity(meta: dict[str, Any], prompt: str | None = None) -> tuple[str, str, str, str]:
    """``(agent, handle, session_key, title)`` for the instance this meta describes.

    Shared by the two lanes that touch an instance log -- the one that opens it
    and the one that appends to it -- so an instance cannot be opened under one
    name and appended to under another.

    The dispatched title has both spellings, because the two lanes that dispatch
    write different ones: a spawn record's meta says ``task_summary``, a graph
    node's says ``node_summary``.

    An instance the reader started themselves has no dispatch behind it and so
    neither spelling, and it used to be left unnamed -- every panel of one was
    headed by its handle, which is an id. It is named the way a conversation
    with no title is named, by the same rule from the same function: the first
    line of the message that opened it. The header is written once, so that
    first message names the instance and later ones do not rename it -- which is
    exactly what ``save`` does for a session, and the reason a title derived
    this way is stable enough to head a panel.
    """
    return (
        str(meta.get("agent") or ""),
        str(meta.get("handle") or meta.get("instance") or ""),
        str(meta.get("session_key") or ""),
        str(meta.get("task_summary") or meta.get("node_summary") or "") or _derived(prompt),
    )


def _derived(prompt: str | None) -> str:
    """The opening message's first line as a name, or ``""``.

    Imported where it is used rather than at module scope: this module is loaded
    on the dispatch path and the session manager is a heavier import than an
    audit trail should force on it.
    """
    if not prompt:
        return ""
    try:
        from raven.session.manager import derive_title

        return derive_title(prompt) or ""
    except Exception as exc:  # noqa: BLE001 - a missing name never fails a run
        # Said here or nowhere. This runs before the try blocks in
        # `open_instance_log_for` and `add_turn_to_instance_log`, so neither of
        # their warnings sees a failure in here -- an instance would simply be
        # headed by its handle, which is also what an unnamed one looks like.
        logger.warning("Instance title could not be derived from the opening message: {}", exc)
        return ""


def open_instance_log_for(
    session_dir: Path | None, *, meta: dict[str, Any], kind: str = "", prompt: str | None = None
) -> None:
    """Name the instance this call is about to run, before it runs.

    Called when a record opens rather than when it finishes, so a panel opened
    while the run is still going is headed by what the run is for instead of by
    the handle. See ``instance_log.open_instance_log``.

    ``prompt`` is the message that opened the instance, used as its name when no
    dispatch named it -- see ``_instance_identity``.
    """
    agent, handle, session_key, title = _instance_identity(meta, prompt)
    try:
        from raven.agent.subagent.instance_log import open_instance_log

        open_instance_log(session_dir, agent=agent, handle=handle, session_key=session_key, kind=kind, title=title)
    except Exception as exc:  # noqa: BLE001 - the instance log may not break a run
        logger.warning("Subagent instance log could not be opened: {}", exc)


def add_turn_to_instance_log(
    session_dir: Path | None,
    *,
    meta: dict[str, Any],
    prompt: str | None,
    output: str | None = None,
    error: str | None = None,
    activity: Any = None,
    kind: str = "",
) -> list[dict[str, Any]]:
    """Add one finished turn to the instance's own conversation log, and return it.

    Every lane that owns a record calls this, because an instance's conversation
    is spread across all of them: the same handle can be dispatched by ``spawn``,
    run as a DAG node and then direct-chatted, and only the union is that
    instance's conversation.

    Typed loosely and failing silently for the same reason the rest of this
    module is: an audit trail must never take down the run it describes.

    Returns the turn ``append_turn`` wrote, empty on an early return or a
    failed write. A caller that also has to hand this call's conversation to
    everos for extraction reads back exactly what landed on disk instead of
    building its own copy that could drift from it.
    """
    agent, handle, session_key, title = _instance_identity(meta, prompt)
    if session_dir is None or not agent or not handle:
        return []
    # A transport that narrated as it went already has that prose on the steps it
    # was said before, so the closing row is what it said after the last one --
    # not `output`, which for a turn that ended on a step is the message before
    # that step, already on its row. A lane that cannot tell them apart reports
    # None and `output` stands in whole.
    closing = getattr(activity, "closing", None)
    answer = output if closing is None else (closing or None)
    try:
        from raven.agent.subagent.instance_log import append_turn

        return append_turn(
            session_dir,
            agent=agent,
            handle=handle,
            session_key=session_key,
            kind=kind,
            title=title,
            prompt=prompt,
            messages=getattr(activity, "transcript", None),
            answer=answer,
            error=error,
        )
    except Exception as exc:  # noqa: BLE001 - the instance log may not break a run
        logger.warning("Subagent instance log could not be updated: {}", exc)
        return []


class SpawnRecord:
    """One ``spawn`` call's on-disk record: ``nodes/<node_id>.*``.

    Not merely mirroring what a DAG node leaves behind -- writing the same
    files, in the same place, under the id the model chose. That is what lets a
    later task reference this one without knowing which surface ran it.

    ``open`` writes the prompt before the sub-agent is dispatched, so a call
    that never returns -- a hang, a killed gateway -- still leaves evidence of
    what was asked. ``finish`` then records the outcome, including failures:
    the failure case is the one worth keeping.

    History writes are best-effort unless a managed recovery must verify
    persistence before acknowledging the result.
    """

    def __init__(
        self,
        directory: Path,
        session_dir: Path | None = None,
        task: str | None = None,
        node_id: str | None = None,
    ) -> None:
        self.dir = directory
        self.node_id = node_id or directory.name
        # Kept so `finish` can add this turn to the instance's own log: that file
        # is addressed by (agent, handle) under the session, which the record
        # directory's path does not spell out.
        self.session_dir = session_dir
        self.task = task
        # What `finish` logged, for a caller that also has to hand this call's
        # conversation to everos. Empty until `finish` runs, and stays empty if
        # it returns early -- there is nothing to prime with in that case either.
        self.turn: list[dict[str, Any]] = []
        self._finished = False
        self.saved = False

    def file(self, name: str) -> Path:
        """This record's copy of ``name``, in the flat node namespace.

        One namer for every artifact, shared with :func:`node_file`: a site
        that joined the root and the suffix by hand is how the DAG side
        drifted before its own helpers existed.
        """
        return self.dir / f"{self.node_id}.{name}"

    @classmethod
    def open(
        cls,
        session_dir: Path,
        *,
        task_id: str,
        task: str,
        meta: dict[str, Any],
        node_id: str | None = None,
    ) -> "SpawnRecord":
        record = cls(
            nodes_root(session_dir),
            session_dir=Path(session_dir),
            task=task,
            node_id=node_id or task_id,
        )
        try:
            record.dir.mkdir(parents=True, exist_ok=True)
            record.file("prompt.md").write_text(task, encoding="utf-8")
            record._write_meta({**meta, "status": "running", "started_at_ms": int(time.time() * 1000)})
        except OSError as exc:
            logger.warning("Subagent [{}] history could not be opened at {}: {}", task_id, record.dir, exc)
        # Outside the try above, which guards the record directory: the instance
        # log is a separate file with its own failure handling, and a record that
        # could not be written is still a run whose instance deserves a name.
        open_instance_log_for(record.session_dir, meta=meta, kind="spawn", prompt=task)
        return record

    def finish(
        self,
        *,
        status: str,
        output: str | None = None,
        error: str | None = None,
        activity: Any = None,
        ending: Any = None,
        require_saved: bool = False,
    ) -> None:
        """Record the outcome. ``output`` and ``error`` are written as files.

        ``activity`` is a :class:`~raven.agent.subagent.activity.RunActivity` when
        the backend that ran this had anything to say about *how* it got there --
        which tools it called, what it cost. Merged into ``meta.json`` rather than
        given a file of its own: it is a handful of scalars and a short list, and a
        reader already opens meta.json for every row it draws.

        ``ending`` is the run's :class:`~raven.agent.subagent.run_ending.RunEnding`,
        kept under ``ending`` beside ``status``; the first outcome's ending stands
        with it.

        Typed loosely on purpose. The record is written from the manager and read
        by the RPC layer, and neither should have to import the other's module to
        pass a bag of counters through.
        """
        # First outcome wins: a cancel racing a completion ran finish twice,
        # appending a duplicate turn to the instance log and clobbering the
        # recorded status.
        if self._finished:
            return
        self._finished = True
        try:
            if not self.dir.is_dir():
                if require_saved:
                    raise FileNotFoundError(self.dir)
                return
            # The whole answer, not the capped value the caller was handed: this
            # directory is what the spawn tool advertises as the record of the
            # call, and a copy of the truncation is no recovery path at all.
            if (whole := persisted_output(activity, output)) is not None:
                self.file("out.md").write_text(whole, encoding="utf-8")
            if error is not None:
                self.file("error.md").write_text(error, encoding="utf-8")
            meta = self._read_meta()
            if require_saved and not meta:
                raise OSError("The original task metadata is unavailable.")
            meta.update(status=status, ended_at_ms=int(time.time() * 1000))
            if ending is not None:
                meta["ending"] = ending.as_meta()
            if activity is not None:
                meta.update(getattr(activity, "as_meta", dict)() or {})
                # The run's own transcript, one provider-shaped message per
                # line. Its own file, not meta.json: the panel polls meta on
                # every redraw, and only the opened record reads this.
                transcript = getattr(activity, "transcript", None)
                if isinstance(transcript, list) and transcript:
                    self.file("transcript.jsonl").write_text(
                        "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in transcript),
                        encoding="utf-8",
                    )
                # What it said after its last step, when the lane can tell that
                # apart from everything it said. The context read draws this as
                # the answer row, so a narrating agent's progress notes stay
                # on the steps they preceded; `out.md` keeps the whole reply,
                # before the cap the caller's copy went through.
                closing = getattr(activity, "closing", None)
                if output is not None and isinstance(closing, str) and closing.strip():
                    self.file("closing.md").write_text(closing, encoding="utf-8")
            self._write_meta(meta)
            self.saved = True
        except OSError as exc:
            if require_saved:
                raise
            logger.warning("Subagent history at {} could not be finished: {}", self.dir, exc)
        self.turn = add_turn_to_instance_log(
            self.session_dir,
            meta=self._read_meta(),
            prompt=self.task,
            output=output,
            error=error,
            activity=activity,
            kind="spawn",
        )

    def read_meta(self) -> dict[str, Any]:
        """What this record says about itself, for a caller outside it.

        The node registry is closed from what `finish` wrote rather than from
        what its caller thinks happened: four branches call `finish`, and only
        the file it left knows which of them won a race.
        """
        return self._read_meta()

    def _read_meta(self) -> dict[str, Any]:
        try:
            return json.loads(self.file("meta.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        # Rewritten by `open` and again by `finish` while the panel polls it on
        # every redraw; the locked replace keeps a poller from reading a torn file.
        atomic_replace(self.file("meta.json"), json.dumps(meta, ensure_ascii=False, indent=2))
