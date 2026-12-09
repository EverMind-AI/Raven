"""What a delegated run *did*, beside the answer it returned.

A backend already knows far more than the string it hands back: which tools the
sub-agent called, how many tokens it spent, how long it spent thinking. All of it
went to a tracing span and nowhere else (see
:mod:`raven.agent.subagent.backends.observability`), so the panel that shows a
run's transcript could only ever show two messages -- the prompt, and the answer
-- and anyone asking "what did it actually do" had to open a trace viewer to find
out. For an ACP agent that is doubly odd: the protocol reports every tool call as
it happens, and the answer arrived with all of that already collected and then
thrown away.

This module is the one seam that carries it to the record on disk.

A contextvar rather than a parameter on ``SubagentBackend.run``: that protocol has
four implementations here plus whatever a third party wrote, and widening it
would break every one of them for a field most cannot fill. A backend with
nothing to report simply never publishes, and its record looks exactly as it did.
The cli lane has no *structured* per-step account -- no tool calls, no usage --
but it does publish its console tail, which is everything that lane can see.

Nothing here may fail a run. An audit trail that takes down the work it is
describing is worse than no audit trail, so ``publish`` swallows a bad shape
rather than raising into a backend's happy path.
"""

from __future__ import annotations

import difflib
import os
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from loguru import logger

from raven.agent.tools import snapshot as workdir_snapshot
from raven.config.agent_names import canonical_agent_name

if TYPE_CHECKING:
    from raven.agent.subagent.live_control import LiveDelegation

# Names a provider might report token counts under. OpenAI-shaped
# (``prompt_tokens``) is what raven's own providers normalise to; the camelCase
# spellings are what an ACP agent's ``usage_update`` has been seen to send, and
# neither side is in a position to make the other change.
_IN_KEYS = ("prompt_tokens", "promptTokens", "input_tokens", "inputTokens")
_OUT_KEYS = ("completion_tokens", "completionTokens", "output_tokens", "outputTokens")

_MAX_TOOL_CALLS = 200
"""Beyond this the list stops growing. A run that called 200 tools has already
told the reader what kind of run it was, and meta.json is read on every poll of a
panel that polls every few seconds."""


@dataclass
class RunActivity:
    """One delegated run's account of itself, filled in by whoever ran it.

    Every field is optional in the same sense ``record_outcome`` means it: absent
    is "this lane cannot say", which is not the same as zero. A row rendering
    "0 tokens" for an agent that never reports usage would be a lie about the
    agent rather than a gap in the record.
    """

    # This run's name for anything that must outlive it by mistake. A caller
    # keying on ``id(activity)`` names a memory address, which CPython hands to
    # the next object the moment this one is collected -- the shared browser
    # binds a tab per owner and keeps it for ten minutes, so a later run
    # inherited a finished run's tab and read another conversation's page.
    # Not in ``as_meta``: it identifies the object, not the work.
    uid: str = field(default_factory=lambda: uuid4().hex)
    # The key the live index holds this activity under. Not always the key its
    # block opened with: a replan moves a running node into the successor run,
    # and the block's exit must release whichever key the node ended under.
    live_key: str | None = None
    tool_calls: list[str] = field(default_factory=list)
    # The subset of those that reported failure, in order. Recorded because the
    # tally was the one fact about a run that nothing kept: a run whose calls all
    # failed and which then said nothing new left a record indistinguishable from
    # a run that worked, and the caller reading it announced success.
    tool_failures: list[str] = field(default_factory=list)
    # One entry per path a writing tool touched, in the order it was first
    # touched: ``{path, op: add|write|edit|delete, add, del, size}``, folded
    # across repeat touches of one path by ``merge_file_change`` -- see it for
    # which op survives which. Every lane fills it, from whatever that lane can
    # see: the in-process one from its tools' own results, the acp one from the
    # diff blocks its agent reports, and all three from a before/after listing
    # of the working directory for the files only a command touched.
    files: list[dict[str, Any]] = field(default_factory=list)
    tokens_in: int | None = None
    tokens_out: int | None = None
    thought_chars: int = 0
    step_counts: dict[str, int] = field(default_factory=dict)
    # The run's own transcript, as provider-shaped messages (assistant entries
    # carrying reasoning/tool_calls, tool entries carrying results), when the
    # transport can see it. Not part of as_meta: it is written to its own file
    # beside the record, not into a meta.json read on every panel poll.
    transcript: list[dict[str, Any]] = field(default_factory=list)
    # Where this run's ACP frames sit in its connection's journal: the file, the
    # byte range this call occupied, and where the connection's own handshake
    # ends. A pointer rather than the frames themselves -- they are already a
    # file, and meta.json is read on every poll of a panel that polls often.
    frames: dict[str, Any] = field(default_factory=dict)
    # What the agent attached to its prompt response under ``_meta`` (the field
    # ACP reserves for an agent's own metadata), kept verbatim and namespaced
    # as sent. The host reads none of it: a product's report reaches the run
    # record without the host knowing the product.
    response_meta: dict[str, Any] = field(default_factory=dict)
    # What the run said after its last step, when the transport can tell that
    # apart from what it said on the way. `None` is "this lane cannot say" and
    # the full output stands in; `""` is "it ended on a step and said nothing
    # after it", which is a different fact and must not fall back.
    closing: str | None = None
    # What this run was asked, so a reader watching it can show the turn's own
    # prompt before the turn lands. No file holds it yet for the reader that
    # matters: the record's `prompt.md` is addressed by a task id, and the
    # instance log gets the row only at the end.
    prompt: str | None = None
    # When this run began, so a reader watching it can date the turn. Set on
    # construction rather than reported by the run: what a watcher needs is one
    # instant that does not move between polls, and nothing else on the way holds
    # one -- the transcript rows a transport publishes carry no clock of their
    # own, and the record's timestamps do not exist until the turn lands.
    started_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    # When this run became the turn an instance is answering, stamped by
    # `watching_instance` as it takes the slot. Distinct from `started_at_ms`
    # above, which is when collection opened: for a spawn those differ by the
    # whole wait on `hold_handle`, and only this one is the turn. `None` until
    # the slot is taken, and for a run that answers no instance at all.
    turn_started_at_ms: int | None = None
    # When the run's backend last reported anything about it -- a tool call, a
    # step, console bytes, a usage report, a transcript republished mid-flight,
    # or a frame from the agent's process. Any report counts: for a lane whose
    # liveness is a transcript rather than a discrete event (acp, openai_api),
    # the transcript being republished IS the sign of life, and a lane that
    # stamped only on its end-of-turn notes would read as dead for the whole
    # flight (measured 2026-09-04: a streaming acp node was announced as
    # stalled after ten healthy minutes). None until the first report: a run
    # that has not reported one has not started yet -- it may be queued behind
    # a dispatch gate or a scheduler -- and the stall watcher stays silent for
    # it rather than calling the wait a stall.
    # Live-only, like ``steer``: what it answers is "is this run still moving",
    # which is a question about now.
    last_event_ms: int | None = None
    # When the lane handed the task over -- the acp client wrote
    # ``session/prompt``, the cli process started. Unlike ``last_event_ms``
    # this is not evidence the agent is running: a server-side pool can hold
    # the request. The stall watcher uses it for one pre-admission notice, so
    # a turn that never starts still surfaces once instead of never.
    handover_ms: int | None = None
    # The tail of the run's raw console output, for the lane whose only
    # in-flight signal IS its console (a cli agent that streams no transcript).
    # Live-only, like transcript: the finished record keeps the full output.
    console: str = ""
    # How to merge a person's words into this run while it is in flight, or
    # None when its transport cannot. Set by the backend for the span of its
    # prompt (``offer_steer``); a reader of the run's conversation reaches it
    # through ``live_instance``. Answers the steer's status string rather than
    # raising for a refusal. Not persisted: a live handle, not a fact about the
    # run, which is why it is absent from ``as_meta``.
    steer: Callable[[str], Awaitable[str]] | None = None
    control: LiveDelegation | None = None
    reported_early: bool = False
    # The run's answer *before* the reply cap cut it, when the cap did cut it.
    # `None` means nothing was discarded and what the backend returned is the
    # whole answer -- so a reader must never treat this as "the output", only as
    # "the output the caller is not being handed".
    #
    # Here rather than on the return value for the reason this module exists at
    # all: the cap is applied at the process boundary, several frames below
    # whoever owns the record, and widening `SubagentBackend.run` to carry it
    # would break every implementation for a field most cannot fill.
    full_output: str | None = None
    # The truncation as meta.json states it -- set together with `full_output`
    # and empty whenever it is, so one test answers "was anything dropped".
    truncation: dict[str, Any] = field(default_factory=dict)
    # A different truncation, deliberately not folded into the field above: that
    # one is the host capping the answer it hands back, this one is the run's own
    # last generation stopping at the model's output ceiling. `False` is "not
    # known to have been cut" -- a transport that cannot report it says nothing
    # -- and never "ran to completion".
    output_limited: bool = False
    # The facts the Run Ending is classified from (`run_ending.classify_ending`).
    # Each stays None (empty) for a lane that cannot report it, which is a
    # different fact from False: a lane that never says whether its task reached
    # the agent must not read as one whose task did not. Not in `as_meta`: they
    # reach the record only through the ending, so each is written once.
    delivered: bool | None = None
    stop_reason: str | None = None
    settle: str | None = None
    still_running: list[str] = field(default_factory=list)
    exit_code: int | None = None

    @property
    def tokens(self) -> int | None:
        """What a row shows as the cost of the run, or None if nobody said."""
        if self.tokens_in is None and self.tokens_out is None:
            return None
        return (self.tokens_in or 0) + (self.tokens_out or 0)

    def as_meta(self) -> dict[str, Any]:
        """The subset worth persisting, with empty fields left out entirely.

        Omitted rather than written as null: ``meta.json`` is read back by a
        reader that treats a missing key and a null as the same "not reported",
        and writing both spellings of it would invite the two to drift.
        """
        meta: dict[str, Any] = {}
        if self.tool_calls:
            meta["tool_calls"] = self.tool_calls
        if self.tool_failures:
            meta["tool_failures"] = self.tool_failures
        if self.files:
            meta["files"] = self.files
        if self.tokens_in is not None:
            meta["tokens_in"] = self.tokens_in
        if self.tokens_out is not None:
            meta["tokens_out"] = self.tokens_out
        if self.thought_chars:
            meta["thought_chars"] = self.thought_chars
        if self.step_counts:
            meta["step_counts"] = self.step_counts
        if self.frames:
            meta["acp_frames"] = self.frames
        if self.response_meta:
            meta["acp_response_meta"] = self.response_meta
        if self.reported_early:
            meta["reported_early"] = True
        if self.truncation:
            meta.update(self.truncation)
        return meta


_current: ContextVar[RunActivity | None] = ContextVar("raven_subagent_activity", default=None)

_live: dict[str, RunActivity] = {}
"""Runs being collected right now, keyed by their record's address.

The disk record is written when the run finishes, so while it is in flight the
only account of it lives in the ``RunActivity`` being collected. This index is
what lets ``subagent.context`` and ``tasks.list`` serve that account to a panel
watching the run, instead of a prompt and nothing until the end. Entries live
exactly as long as their ``collecting`` block. The key names the record, not
the run's own id alone: a spawn's id is unique for one conversation only
(``history.spawn_live_key``), and a dag node's carries its run
(``dag_store.node_live_key``) -- the index is one per process, and two
conversations must not share an entry."""


_settled: dict[str, dict[str, Any]] = {}
"""The account of a run's node that has finished while its run has not.

A dag node's account reaches disk with the run's manifest, written once the
whole run is over; between the node's own end (when ``collecting`` drops it from
``_live``) and that write, nothing else holds it, and a reader that showed the
node's usage while it ran would show nothing the moment it finished. The runner
records the account here as the node settles and forgets the run's entries once
the manifest is written."""


def record_settled(key: str, meta: dict[str, Any]) -> None:
    """Set aside a finished node's account under its live key."""
    _settled[key] = dict(meta)


def settled(key: str) -> dict[str, Any] | None:
    """The account of a node that finished while its run has not, or None."""
    return _settled.get(key)


def forget_settled(keys: Iterable[str]) -> None:
    """Drop the accounts a run set aside, once its manifest carries them."""
    for key in keys:
        _settled.pop(key, None)


_live_instances: dict[tuple[str, str, str], RunActivity] = {}
"""The same activities, addressed the way a *conversation* reader has to ask.

``_live`` is keyed by the record's address -- a node root the panel watching
one call derives from its session, plus an id it holds. A reader of an
instance's conversation holds ``(session_key, agent, handle)`` and nothing else
-- the node id is one it never saw -- so the same run is indexed twice rather
than having that reader guess at a directory layout. Entries live exactly as
long as their ``collecting`` block, as ``_live``'s do."""


@contextmanager
def collecting(
    live_key: str | None = None,
    instance: tuple[str, str, str] | None = None,
    prompt: str | None = None,
) -> Iterator[RunActivity]:
    """Collect one run's activity for the duration of the block.

    Opened by whoever owns the record -- the spawn manager, or the DAG runner for
    one node -- because that is who will write the result down. A backend never
    opens one: it publishes into whatever is open, and publishing into nothing is
    a no-op, which is what keeps a backend usable outside either path (a probe, a
    test, a direct call).

    ``live_key`` registers the activity in the live index for the duration of
    the block, so a reader can watch the run before its record lands on disk.
    ``instance`` is ``(session_key, agent, handle)`` and registers it a second
    time for the reader that watches an instance's conversation rather than one
    call.

    ``prompt`` is set here rather than by a call afterwards so that it is in
    place the moment the run becomes findable: a reader landing in the gap would
    otherwise see a turn with steps and no question, and drop the prompt row it
    had already drawn.

    The instance slot is held by whichever run took it first, and released only
    by that run: two lanes addressing one instance serialise on ``hold_handle``,
    so the one answering is the one that got there first, and a second lane
    registering while it waited for the lock used to take the slot over -- the
    conversation view then showed the queued turn's prompt and none of the
    running turn's steps, and the running turn's exit dropped the queued turn's
    entry with it (2026-09-08). Register through :func:`watching_instance` once
    the lock is held instead; ``instance`` here stays for the lanes that already
    hold it when they open the block.
    """
    activity = RunActivity(prompt=prompt, live_key=live_key or None)
    token = _current.set(activity)
    if live_key:
        _live[live_key] = activity
    with watching_instance(activity, instance):
        try:
            yield activity
        finally:
            _current.reset(token)
            if activity.live_key and _live.get(activity.live_key) is activity:
                _live.pop(activity.live_key, None)


@contextmanager
def watching_instance(activity: RunActivity, instance: tuple[str, str, str] | None) -> Iterator[None]:
    """Index ``activity`` as the turn ``instance`` is answering, for the block.

    Takes the slot only when it is free and releases only its own registration,
    so a lane that opened its block before taking the instance's lock can
    register here once it holds it, and no lane can unseat the one answering.
    """
    if instance is not None:
        session_key, agent, handle = instance
        instance = (session_key, canonical_agent_name(agent), handle)
    owned = False
    if instance and _live_instances.get(instance) is None:
        _live_instances[instance] = activity
        # When this instance's turn actually began, which is now and not when
        # the activity was built. A spawn constructs its activity, then waits on
        # `hold_handle`; only the lane that takes the lock gets here, so this is
        # the first instant the run is the one the instance is answering. The
        # manager states the same rule one line from its own acquisition -- it
        # writes `running` "only now ... until the lock is held the run is still
        # the pending spawn() reported" -- and a clock drawn from the build time
        # would open at however long the spawn had queued behind the turn before
        # it.
        activity.turn_started_at_ms = int(time.time() * 1000)
        owned = True
    try:
        yield
    finally:
        if owned and _live_instances.get(instance) is activity:
            _live_instances.pop(instance, None)


def offer_steer(activity: RunActivity | None, steer: Callable[[str], Awaitable[str]] | None) -> None:
    """Publish (or, with None, withdraw) the way to steer the run being collected."""
    if activity is not None:
        activity.steer = steer


def rekey_live(old: str, new: str) -> None:
    """Move a run in flight from one live key to another.

    For a node a replan carried into its successor: the attempt is the same, its
    run id is not. A no-op when nothing is held under ``old``, and never displaces
    an activity already under ``new`` -- that one is newer than the move.
    """
    activity = _live.get(old)
    if activity is None or new in _live:
        return
    _live[new] = _live.pop(old)
    activity.live_key = new


def rekey_settled(old: str, new: str) -> None:
    """Move a finished node's account from one live key to another, on the terms of :func:`rekey_live`."""
    if old in _settled and new not in _settled:
        _settled[new] = _settled.pop(old)


def live(key: str) -> RunActivity | None:
    """The activity of a run in flight, or None once it has finished."""
    return _live.get(key)


def live_instance(session_key: str, agent: str, handle: str) -> RunActivity | None:
    """The activity of the turn this instance is answering, if it is answering one."""
    return _live_instances.get((session_key, canonical_agent_name(agent), handle))


def current() -> RunActivity | None:
    """The activity being collected, if anything is collecting."""
    return _current.get()


def _touch(activity: "RunActivity") -> None:
    """Stamp the run's last sign of life.

    Every note_* and set_* below that reports the run moving calls it first:
    each is the run's backend reporting on the run, and a report is a sign of
    life whatever it carries. ``note_delivered`` is the exception -- it records
    the Run Ending's delivery fact, not movement. The stall watcher
    (``dag_runner._watch_stall``) reads nothing else, so a publisher that
    skipped the stamp would have its lane announced as wedged while it streams.
    """
    activity.last_event_ms = int(time.time() * 1000)


def note_alive(activity: "RunActivity | None") -> None:
    """Stamp one named run as alive, for a publisher that saw the agent move
    but has nothing to record yet -- a frame whose kind no transcript row
    reads (``usage_update``, an unknown ``sessionUpdate``). Named rather than
    ambient for the reason ``set_transcript`` is."""
    if activity is not None:
        _touch(activity)


def note_tool_call(name: str) -> None:
    """Record one tool call, in the order it happened."""
    activity = _current.get()
    if activity is None or not isinstance(name, str) or not name:
        return
    _touch(activity)
    if len(activity.tool_calls) < _MAX_TOOL_CALLS:
        activity.tool_calls.append(name)


def merge_file_change(entries: list[dict[str, Any]], change: dict[str, Any]) -> None:
    """Fold one file change into a list holding one entry per path.

    One entry per path, not per call: a node that edits a file twice changed
    one file, and the readers of this list count it (``tasks.list``'s
    ``files``, drawn as "N files changed") and key rows by it. ``add``/``del``
    accumulate because the diff a reader opens is every hunk against the
    path; ``size`` is the last touch's, which is the file as it stands.

    The ``op`` is what the whole run did to the path, read the way a version
    control system reads a range of commits rather than as the last tool call:

    * ``add`` outlives a later ``write`` or ``edit`` -- a file this run created
      is a creation however many times it was then rewritten;
    * ``write`` outlives ``edit`` in either order, because a node that ever
      rewrote the path whole produced the file's true current content, which a
      patch against the pre-node baseline cannot reconstruct;
    * ``delete`` replaces a ``write`` or ``edit`` and takes the removal's own
      counts: what the run did to that path is remove it, and the lines it wrote
      on the way are not in any file a reader can open;
    * ``add`` then ``delete`` leaves no entry at all. The run created the file
      and removed it, so nothing of it survives the run -- git shows the same
      nothing for a file born and deleted inside one range;
    * ``delete`` then a write of the path is that write: the path exists again,
      and what is in it was written after the deletion. A creation among them
      counts as a ``write`` -- an entry survives as a ``delete`` only for a path
      the run did not create, so putting it back is a rewrite over the range.
    """
    for index, entry in enumerate(entries):
        if entry["path"] != change["path"]:
            continue
        if change["op"] == "delete":
            if entry["op"] == "add":
                entries.pop(index)
                return
            entry["op"] = "delete"
            entry["add"] = 0
            entry["del"] = change["del"]
            entry["size"] = None
            return
        if entry["op"] == "delete":
            if change["op"] == "add":
                # Read as a creation, a second removal of the path would cancel
                # the entry away under the add-then-delete rule above, and the
                # run would show nothing at all for a file it deleted. The lines
                # the removal took out stay counted: they were in the file the
                # range started from.
                entry["op"] = "write"
                entry["add"] = change["add"]
                entry["size"] = change["size"]
                return
            entry["op"] = change["op"]
            entry["add"] = change["add"]
            entry["del"] = change["del"]
            entry["size"] = change["size"]
            return
        entry["add"] += change["add"]
        entry["del"] += change["del"]
        entry["size"] = change["size"]
        if change["op"] == "write" and entry["op"] != "add":
            entry["op"] = "write"
        return
    if len(entries) < _MAX_TOOL_CALLS:
        entries.append(change)


def note_file_change(path: str, op: str, add: int, delete: int, size: int | None) -> None:
    """Record one file a tool created, wrote, edited or removed, folded by path.

    ``size`` is nullable because a removal has none to report: the file is gone,
    and zero would read as a file that is there and empty.

    See :func:`merge_file_change` for how a repeat touch of a path already
    recorded combines with what is there.
    """
    record_file_change(_current.get(), path, op, add, delete, size)


def record_file_change(
    activity: "RunActivity | None", path: str, op: str, add: int, delete: int, size: int | None
) -> None:
    """:func:`note_file_change` for a lane that holds its run rather than running
    inside it.

    The ACP collector is called from the connection's read loop, a task created
    before this run existed, so the ContextVar there names another run or none --
    see ``_TurnCollector``, which captures the run for exactly this reason.
    """
    if activity is None or not isinstance(path, str) or not path:
        return
    _touch(activity)
    merge_file_change(activity.files, {"path": path, "op": op, "add": add, "del": delete, "size": size})


def count_line_changes(before: str | None, after: str) -> tuple[int, int]:
    """Lines added and removed between two whole contents.

    ``before is None`` is a file that did not exist, so every line of ``after``
    counts as added; otherwise the two are compared line by line.
    """
    after_lines = after.splitlines()
    if before is None:
        return len(after_lines), 0
    before_lines = before.splitlines()
    add = delete = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before_lines, after_lines).get_opcodes():
        if tag in ("insert", "replace"):
            add += j2 - j1
        if tag in ("delete", "replace"):
            delete += i2 - i1
    return add, delete


def workspace_relative(path: str, workspace: Path | str | None) -> str:
    """The path a file record carries: relative to the run's workspace when the
    file is under it (the file endpoint anchors relative paths there, and the
    panel reads ``work/notes.md`` where an absolute path says nothing), absolute
    otherwise."""
    if workspace is None:
        return path
    try:
        return str(Path(path).resolve().relative_to(Path(workspace).resolve()))
    except (ValueError, OSError):
        return path


#: Past this a created file's lines are not counted. Reading it would mean
#: holding a quarter of a megabyte of text to learn a number the panel shows
#: beside a file it will open itself.
SNAPSHOT_TEXT_MAX_BYTES = 256 * 1024


def compute_snapshot_changes(
    before: workdir_snapshot.Snapshot | None,
    after: workdir_snapshot.Snapshot | None,
    workspace: Path | str | None,
    *,
    already: Collection[str] = (),
    seen_created: Collection[str] = (),
) -> tuple[tuple[str, str, str, int, int, int | None], ...]:
    """Compute file changes from two directory snapshots without mutating run state.

    Returns ``(real_path, display_path, op, add, delete, size)`` records so a
    worker thread can perform path resolution and line-counting I/O while the
    owning event loop applies the resulting changes to ``RunActivity``.
    """
    created, modified, deleted = workdir_snapshot.diff(before, after)
    if not (created or modified or deleted):
        return ()
    accounted = {os.path.realpath(path) for path in already}
    seen = set(seen_created)
    changes: list[tuple[str, str, str, int, int, int | None]] = []
    for path in created:
        real = os.path.realpath(path)
        if real in accounted or real in seen:
            continue
        seen.add(real)
        size = (after or {})[path][0]
        changes.append((real, workspace_relative(path, workspace), "add", _line_count(path, size), 0, size))
    for path in modified:
        real = os.path.realpath(path)
        if real in accounted:
            continue
        changes.append((real, workspace_relative(path, workspace), "write", 0, 0, (after or {})[path][0]))
    for path in deleted:
        real = os.path.realpath(path)
        if real in accounted:
            continue
        seen.discard(real)
        changes.append((real, workspace_relative(path, workspace), "delete", 0, 0, None))
    return tuple(changes)


def apply_snapshot_changes(
    changes: Collection[tuple[str, str, str, int, int, int | None]],
    *,
    run: "RunActivity | None" = None,
    seen_created: set[str] | None = None,
) -> None:
    """Apply precomputed snapshot changes to ``run`` on the owning event loop."""
    if not changes:
        return
    target = run if run is not None else _current.get()
    for real, rel_path, op, add, delete, size in changes:
        if op == "add":
            if seen_created is not None:
                if real in seen_created:
                    continue
                seen_created.add(real)
        elif op == "delete" and seen_created is not None:
            seen_created.discard(real)
        record_file_change(target, rel_path, op, add, delete, size)


def record_snapshot_changes(
    before: workdir_snapshot.Snapshot | None,
    after: workdir_snapshot.Snapshot | None,
    workspace: Path | str | None,
    *,
    already: Collection[str] = (),
    run: "RunActivity | None" = None,
    seen_created: set[str] | None = None,
) -> None:
    """Record what a command left behind, from two listings of its directory.

    Recorded here rather than in ``snapshot`` so that module stays a reading of
    the filesystem with no opinion about the record it feeds.

    A created file is an ``add`` and counts its lines; a file that merely changed
    is a ``write`` with no counts, because the listing never held its old
    content and inventing a count would be worse than showing none. ``already``
    are the absolute paths this same call accounted for from a tool result or a
    diff block -- the listing sees those too, and recording one again would
    count a single deletion twice.

    ``seen_created``, when a lane keeps one across its calls, are the paths its
    earlier listings already reported created. Two calls in flight at once are
    two windows over the same tree, and a file written inside both reads as
    created in both -- recorded twice, its lines are counted twice. A removal
    takes the path back out, so a file created again after being removed counts
    again.
    """
    changes = compute_snapshot_changes(
        before,
        after,
        workspace,
        already=already,
        seen_created=seen_created or (),
    )
    apply_snapshot_changes(changes, run=run, seen_created=seen_created)


def _line_count(path: str, size: int) -> int:
    """Lines in a file the listing found, or 0 when it is too large or not text."""
    if size > SNAPSHOT_TEXT_MAX_BYTES:
        return 0
    try:
        return len(Path(path).read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError):
        return 0


def note_tool_failure(name: str) -> None:
    """Record that one call reported failure.

    Separate from :func:`note_tool_call` rather than a flag on it, because the
    two are known at different moments: a call is announced before it runs, and
    a run that dies mid-call must still show the call it died in.
    """
    activity = _current.get()
    if activity is None or not isinstance(name, str) or not name:
        return
    _touch(activity)
    if len(activity.tool_failures) < _MAX_TOOL_CALLS:
        activity.tool_failures.append(name)


def note_usage(usage: Any) -> None:
    """Add one provider usage report to the run's running total.

    Added, not replaced: the in-process loop calls the model once per iteration,
    so a run that used five iterations has five reports and the cost of the run is
    their sum. An ACP agent sends one cumulative ``usage_update`` instead, which
    is why that backend publishes exactly once.
    """
    activity = _current.get()
    if activity is None or not isinstance(usage, dict):
        return
    _touch(activity)
    try:
        for keys, attr in ((_IN_KEYS, "tokens_in"), (_OUT_KEYS, "tokens_out")):
            value = next((usage[k] for k in keys if isinstance(usage.get(k), (int, float))), None)
            if value is None:
                continue
            setattr(activity, attr, (getattr(activity, attr) or 0) + int(value))
    except Exception as exc:  # noqa: BLE001 - the record must never fail the run
        logger.debug("subagent activity: unreadable usage report ({})", exc)


async def note_provider_usage(
    usage: Any,
    *,
    model: str,
    session_key: str | None,
    task_id: str,
    counts_known: bool = True,
    finish_reason: str | None = None,
) -> None:
    """Record one direct provider call in the run activity and usage ledger.

    ``counts_known`` false books a call whose usage never arrived as one with
    unknown counts (see :func:`note_ledger_usage`).
    """
    note_usage(usage)
    await note_ledger_usage(
        usage,
        model=model,
        session_key=session_key,
        task_id=task_id,
        counts_known=counts_known,
        finish_reason=finish_reason,
    )


async def note_ledger_usage(
    usage: Any,
    *,
    model: str,
    session_key: str | None,
    task_id: str,
    counts_known: bool = True,
    finish_reason: str | None = None,
) -> None:
    """Book one delegated call in the usage ledger under the conversation that delegated it.

    ``counts_known`` false books a call whose token counts are unknown: they are
    stored as missing and only its cost is booked.
    """
    if session_key is None or not isinstance(usage, dict):
        return
    try:
        from raven.token_wise.usage_tracker import record_delegated_usage

        await record_delegated_usage(
            usage,
            model=model,
            root=session_key,
            task_id=task_id,
            counts_known=counts_known,
            finish_reason=finish_reason,
        )
    except Exception:  # noqa: BLE001 - accounting must never fail the delegated run
        logger.debug("subagent activity: usage ledger write failed", exc_info=True)


def note_frames(frames: dict[str, Any] | None) -> None:
    """Record where this run's wire frames live. Replaced, not merged."""
    activity = _current.get()
    if activity is not None and isinstance(frames, dict) and frames:
        _touch(activity)
        activity.frames = dict(frames)


def note_output_limit() -> None:
    """Record that this run's generation stopped at the model's output ceiling.

    Says the run's LAST response was cut, which is why nothing here clears it:
    the caller decides that by choosing when to call, and a run that was cut and
    then answered in full must simply not call. The reader that matters -- the
    node verdict -- is asking what this run has to show for itself.
    """
    activity = _current.get()
    if activity is not None:
        activity.output_limited = True


def note_delivered(delivered: bool) -> None:
    """Record whether this run's task has reached its agent.

    A lane that can tell says ``False`` when its run starts and ``True`` once the
    task is on its way to the agent, so a failure in between reads as a task the
    agent never saw. A lane that cannot tell never calls this.

    This is bookkeeping for the Run Ending, not a sign of life: the stall clock
    starts at the first activity the lane reports, so a task written to a
    server that has not admitted it yet stays unstamped. ``True`` records the
    handover instant too, which the watcher uses for one notice if the agent
    never starts at all.
    """
    activity = _current.get()
    if activity is not None:
        activity.delivered = delivered
        if delivered:
            activity.handover_ms = int(time.time() * 1000)


def note_stop_reason(reason: Any) -> None:
    """Record the agent's own Stop Reason, as the prompt answer carried it."""
    activity = _current.get()
    if activity is not None and isinstance(reason, str):
        activity.stop_reason = reason


def note_settle(why: str, running: list[str]) -> None:
    """Record how the Background Settle ended and which tasks were still live then."""
    activity = _current.get()
    if activity is not None:
        activity.settle = why
        activity.still_running = list(running)


def note_exit_code(code: int | None) -> None:
    """Record a CLI agent's exit code; the last invocation of the run stands."""
    activity = _current.get()
    if activity is not None and code is not None:
        activity.exit_code = code


def note_response_meta(meta: Any) -> None:
    """Record the agent's prompt-response ``_meta``. Replaced, not merged; a
    response without one leaves the record as it was."""
    activity = _current.get()
    if activity is not None and isinstance(meta, dict) and meta:
        activity.response_meta = dict(meta)


def note_steps(counts: dict[str, int] | None) -> None:
    """Record how many updates of each kind the run produced."""
    activity = _current.get()
    if activity is None or not isinstance(counts, dict):
        return
    _touch(activity)
    for kind, count in counts.items():
        if isinstance(kind, str) and isinstance(count, int):
            activity.step_counts[kind] = activity.step_counts.get(kind, 0) + count


def note_thoughts(chars: int) -> None:
    activity = _current.get()
    if activity is not None and isinstance(chars, int) and chars > 0:
        _touch(activity)
        activity.thought_chars += chars


_MAX_CONSOLE_CHARS = 8000
"""The console keeps a tail, not a log: a panel polling a live run redraws the
last screenful, and the finished record already keeps the whole output."""


def note_console(text: str) -> None:
    """Append a chunk of the run's console output, keeping only the tail."""
    activity = _current.get()
    if activity is None or not isinstance(text, str) or not text:
        return
    _touch(activity)
    activity.console = (activity.console + text)[-_MAX_CONSOLE_CHARS:]


_MAX_TRANSCRIPT_MESSAGES = 400


def set_transcript(activity: "RunActivity | None", messages: list[dict[str, Any]] | None) -> None:
    """Record a transcript on one named run, rather than on the ambient one.

    A publisher that does not run in the task the run was opened in has to say
    which run it means. ``_current`` is a ContextVar, and a task copies the
    context at creation: the ACP read loop is created when the *connection* is
    opened, so it sees whatever was current then -- nothing, or worse, another
    run that happens to share the pooled connection.
    """
    if activity is None or not isinstance(messages, list):
        return
    # A republish is the transcript lane's heartbeat: the acp collector calls
    # this on every update the agent sends, the openai_api lane on every
    # reasoning step. Without the stamp neither lane ever moved
    # ``last_event_ms`` before its end-of-turn notes.
    _touch(activity)
    activity.transcript = [deepcopy(m) for m in messages[:_MAX_TRANSCRIPT_MESSAGES] if isinstance(m, dict)]


def set_tool_calls(activity: "RunActivity | None", calls: list[str] | None, failures: list[str] | None = None) -> None:
    """Record the calls one named run has made so far, and which of them failed.

    Replaced, not appended: the acp collector republishes the whole list on
    every tool frame, because the opening ``tool_call`` frame names a call by
    its title and only a later frame carries the arguments its label is built
    from. Named rather than ambient for the reason ``set_transcript`` is.
    """
    if activity is None or not isinstance(calls, list):
        return
    _touch(activity)
    activity.tool_calls = [c for c in calls[:_MAX_TOOL_CALLS] if isinstance(c, str) and c]
    if isinstance(failures, list):
        activity.tool_failures = [c for c in failures[:_MAX_TOOL_CALLS] if isinstance(c, str) and c]


def note_closing(text: str | None) -> None:
    """Record what the run said after its last step, for a lane that can tell.

    Separate from the transcript because it is not a row in it: it is what the
    reader of the record appends as the closing message, and the transcript is
    everything before that.
    """
    activity = _current.get()
    if activity is not None and text is not None:
        _touch(activity)
        activity.closing = text


def append_closing(text: str) -> None:
    """Add to the closing message a run has already reported.

    For a line raven itself appends to the reply after the agent has stopped --
    the partial-turn notice. It has to reach the closing row too, or the one
    sentence saying the answer is incomplete is missing from exactly the record
    a reader goes to for the answer.
    """
    activity = _current.get()
    if activity is not None and activity.closing is not None:
        activity.closing = f"{activity.closing}{text}"


def note_output_truncation(full: str, *, returned: int, reason: str) -> None:
    """Record that the reply handed back was capped, and keep the whole of it.

    Published by whichever backend applied the cap. Two facts, not one: the
    counters make the loss *legible* (a reader of meta.json can say how much
    went), and ``full_output`` makes it *recoverable* -- the record writer takes
    the answer from here, so ``out.md`` holds what the sub-agent actually said
    rather than the head of it the caller's context could afford.

    Which is the whole point. The cap exists to protect a context window; a
    record is not a context window, and writing the capped value to both was
    what made the advertised recovery artifact a copy of the thing it was meant
    to recover from.
    """
    activity = _current.get()
    if activity is None or not isinstance(full, str):
        return
    _touch(activity)
    kept = max(0, int(returned))
    activity.full_output = full
    activity.truncation = {
        "output_truncated": True,
        "output_chars_total": len(full),
        "output_chars_returned": kept,
        "output_chars_discarded": max(0, len(full) - kept),
        "output_truncation_reason": reason,
    }


def persisted_output(activity: Any, delivered: str | None) -> str | None:
    """What a record should write as this run's output, given what was delivered.

    The whole answer when the reply cap cut one, and ``delivered`` untouched
    otherwise -- including when nothing published an activity at all, which is
    every direct call, probe, and test.

    Typed loosely for the reason ``SpawnRecord.finish`` is: this is called by
    the record writers, which take their activity as an opaque bag of counters
    and should not have to import this module's dataclass to pass one through.

    ``delivered is None`` (a failed or cancelled turn) stays ``None``: there is
    no output row to write, and a truncation published before the failure
    describes an answer that never became the turn's result.
    """
    if delivered is None:
        return None
    whole = getattr(activity, "full_output", None) if getattr(activity, "truncation", None) else None
    return whole if isinstance(whole, str) and len(whole) > len(delivered) else delivered


def note_transcript(messages: list[dict[str, Any]] | None) -> None:
    """Record the run's own transcript, for the lane that can actually see one.

    Replaced, not extended: an ACP backend hands over the whole turn at once,
    and a second call within one run would mean the run itself retried -- where
    the later account is the one that produced the answer.
    """
    set_transcript(_current.get(), messages)


__all__ = [
    "append_closing",
    "apply_snapshot_changes",
    "compute_snapshot_changes",
    "RunActivity",
    "collecting",
    "current",
    "forget_settled",
    "set_tool_calls",
    "set_transcript",
    "live",
    "live_instance",
    "record_settled",
    "settled",
    "count_line_changes",
    "merge_file_change",
    "note_alive",
    "note_closing",
    "note_console",
    "note_file_change",
    "note_frames",
    "note_output_limit",
    "note_response_meta",
    "note_output_truncation",
    "note_steps",
    "note_thoughts",
    "note_tool_call",
    "note_tool_failure",
    "note_transcript",
    "note_usage",
    "persisted_output",
    "record_file_change",
    "record_snapshot_changes",
    "workspace_relative",
]
