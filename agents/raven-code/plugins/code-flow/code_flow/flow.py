"""The code flow's turn participant.

Repository instructions join the system message through the ``system_addendum``
verb. They never rewrite the inbound query. The participant tracks the turn in
the session ledger, binds and restores its checklist, and files the workspace
report at send. Session deletion discards product state; new session IDs isolate
new tasks. One participant per turn: the checklist binding and the per-directory
instruction cache are attributes that die with the turn.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic import ValidationError

from code_flow.completion_gates import gate_round_budget
from code_flow.config import FlowConfig
from code_flow.manifest import build_manifest
from code_flow.sessions import LEDGER, SessionLedger
from code_flow.system_context import sized_addendum
from code_flow.tools.read_state import Owner, ReadSessions, forget_session, owner_for
from code_flow.tools.todo import STORES, TodoStore
from raven.agent import turn_clock, workdir
from raven.agent.hook.participant import ParticipantHook
from raven.agent.loop import TURN_BUDGETS_KEY, tool_result_changed_files
from raven.agent.tools import background_exec
from raven.contracts.loop_hooks import AgentHook, AgentHookContext, HookDecision
from raven.contracts.participant import AgentParticipant, Answer, Resample, StepView

if TYPE_CHECKING:
    from raven.plugins.context import PluginContext

#: The observer entry the ACP layer relays as the prompt response's ``_meta``.
ACP_META_OBSERVER = "acp_meta"
#: The ACP layer reads this off ``acp_meta`` and keeps ``session/prompt`` open.
HOLD_TURN_KEY = "raven.holdTurn"
#: The ``_meta`` namespace this product's workspace report travels under.
MANIFEST_META_KEY = "raven.harnessManifest"

#: The coding set of a checkout's own instruction files, read from the bound
#: working directory. The launcher renders these names into the slice; the
#: slice decides, so an eval that must judge the model alone empties it.
PROJECT_FILES = ["AGENTS.md", "CLAUDE.md", "CONTEXT.md"]

#: Per-file ceiling. A repository can carry an arbitrarily large markdown at
#: these names, and a turn's prompt must not inherit that size.
PROJECT_FILE_MAX_CHARS = 24_000

PROJECT_INSTRUCTIONS_HEAD = (
    "# Repository instructions\n"
    "The working directory carries its own instruction files. They describe how this "
    "repository is built, tested and contributed to; follow them for this task unless the "
    "task itself says otherwise."
)

WORKSPACE_SAFETY = (
    "# Workspace safety\n"
    "Other Raven-Code sessions may be working in this same directory, and nothing locks the tree. "
    "Re-read a file immediately before every write; modify only the files this task explicitly "
    "covers; never overwrite unrelated or unexplained existing changes. If a target file changes "
    "unexpectedly or appears concurrently modified by another task, stop writing and report it."
)
"""What every session is told about the tree it shares.

Fixed text, sent on every turn whether or not a neighbour is mid-turn. The
count this paragraph used to carry moved with every neighbour's turn, which
rewrote the system prompt and cost every session reading it the provider's
cached prefix; the advice it carried with it is what stays.
"""


DELIVERABLE_GUIDANCE = (
    "# Verify the deliverables\n"
    "For tasks that change files or deliver artifacts, identify the requested outputs, entry points, formats, "
    "and explicit constraints before implementing. For multi-step work, use the todo checklist if available "
    "to keep the requirements and their checks visible. Leave a check open until it has evidence.\n"
    "Decide the expected behavior independently of the implementation. When permitted, test through the "
    "requested entry point. For nontrivial behavior, choose one check that can distinguish a plausible "
    "wrong solution from a correct one. Consider an intermediate state, a change to an input assumption, "
    "or a comparison with a simpler reference or the actual consumer. Reuse evidence for unchanged "
    "artifacts and rerun affected checks after edits. Report requirements you could not verify."
)
DELIVERABLE_REVIEW = (
    "Before sending the final reply, compare the current deliverables with the original request, including "
    "explicit constraints on format and how to run them. For nontrivial changes, identify a counterexample "
    "that could reveal a defect missed by the current checks. Derive the expected outcome from the "
    "requirements or an independent reference. If the evidence is missing or stale, run the smallest "
    "discriminating check that is feasible and permitted. Fix any discrepancy and retest. "
    "If existing evidence covers the risk, finish. State any verification gaps."
)
DELIVERABLE_RECHECK = (
    "Files changed after review. Check the latest version against the original requirements. "
    "Reuse checks that still apply. Rerun affected checks when feasible and permitted, including "
    "the counterexample that motivated a fix. Report what passed and any remaining uncertainty."
)
DELIVERABLE_REVIEW_MIN_SECONDS = 60


def _tool_batch_changed_files(step: StepView) -> bool:
    for message in reversed(step.transcript):
        if message.get("role") == "assistant":
            break
        if message.get("role") == "tool" and tool_result_changed_files(message):
            return True
    return False


def project_instructions(root: Path | None, names: list[str]) -> str:
    """The bound checkout's instruction files, as one block, or empty.

    Nothing bound reads nothing: unbound, these names would resolve against the
    agent's own home, whose files are the agent's and not a project's. A name
    that is missing, is not a regular file, or cannot be read is skipped
    rather than raised -- context assembly runs on every turn, and one bad
    symlink in someone's checkout must not end the conversation. Not fenced as
    untrusted: these are the project's standing instructions to whoever works
    in it, the same footing the participant stands on, and a data fence would tell
    the model to ignore exactly what it is being handed to follow.
    """
    if root is None or not names:
        return ""
    try:
        root = Path(root).resolve(strict=True)
    except (OSError, RuntimeError):
        return ""
    parts: list[str] = []
    seen: set[Path] = set()
    for name in names:
        path = Path(root) / name
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root):
                logger.warning("code-flow: skipping an instruction file outside the working directory: {}", path)
                continue
            if resolved in seen or not resolved.is_file():
                continue
            with resolved.open(encoding="utf-8", errors="replace") as source:
                text = source.read(PROJECT_FILE_MAX_CHARS + 1)
            seen.add(resolved)
        except (OSError, RuntimeError) as exc:
            logger.warning("code-flow: could not read the project file {}: {}", path, exc)
            continue
        if len(text) > PROJECT_FILE_MAX_CHARS:
            text = text[:PROJECT_FILE_MAX_CHARS] + "\n\n... (truncated to fit the context window)"
        parts.append(f"## {path.name}\n\n{text.rstrip()}")
    if not parts:
        return ""
    return PROJECT_INSTRUCTIONS_HEAD + "\n\n" + "\n\n".join(parts)


class CodeParticipant(AgentParticipant):
    """The code flow's judgements and bookkeeping, one instance per turn.

    Process-level dependencies (the ledger, the checklist store, the slice's
    file names) arrive through ``__init__``; what used to ride the hook
    context's metadata dict -- the turn's checklist binding, the per-directory
    instruction cache, the pending restore note the sizing must count -- is an
    attribute here and dies with the turn.
    """

    def __init__(
        self,
        ledger: SessionLedger,
        project_files: list[str],
        todos: TodoStore | None,
        flow_enabled: bool,
        reads: ReadSessions | None,
        verify_deliverables: bool,
    ) -> None:
        self._ledger = ledger
        self._project_files = project_files
        # The checklist store this product's ``todo`` tool writes through, or
        # None when the tool face is not served (nothing to bind or restore).
        self._todos = todos
        self._flow_enabled = flow_enabled
        self._reads = reads
        self._todo_binding: tuple[str, str | None] | None = None
        self._instructions: tuple[Any, str] | None = None
        self._pending_note: str | None = None
        self._verify_deliverables = verify_deliverables
        self._verification_due = False
        self._reviews_requested = 0
        self._review_limit = min(2, gate_round_budget())

    async def intake(self, text: str, step: StepView) -> Answer | None:
        # Commands return before iteration or after_send, so they must not
        # create an in-flight mark for a turn that will never report back.
        if (text or "").strip().lower() in {"/new", "/help"}:
            return None
        cwd = workdir.current()
        if self._flow_enabled:
            self._ledger.begin_turn(step.session_key, cwd)
        if self._todos is not None:
            try:
                self._todos.bind(step.session_key, cwd)
                self._todo_binding = (step.session_key, str(cwd) if cwd is not None else None)
            except Exception:  # noqa: BLE001 - a record problem must not cost the turn
                logger.exception("code-flow: could not bind the checklist for {}", step.session_key)
        return None

    async def advise(self, step: StepView) -> str | None:
        """The checklist, restored into context when the window elided it."""
        if step.response is not None:
            # Asked before the call and after it; everything here belongs before.
            return None
        if self._reads is not None:
            self._reads.bind(step.session_key)
        if self._flow_enabled:
            self._ledger.touch(step.session_key)
        note: str | None = None
        if self._todos is not None:
            # System turns skip inbound, and the loop can select another
            # session after inbound. The turn's binding survives rollbacks
            # because the participant does.
            cwd = workdir.current()
            binding = (step.session_key, str(cwd) if cwd is not None else None)
            try:
                if self._todo_binding != binding or not self._todos.is_bound:
                    self._todos.bind(*binding)
                    self._todo_binding = binding
                snapshot = self._todos.snapshot_if_hidden(list(step.transcript))
                if snapshot is not None:
                    logger.info("code-flow: restoring the checklist into context for {}", step.session_key)
                    note = snapshot
            except Exception:  # noqa: BLE001 - a checklist failure must not discard repository instructions
                logger.exception("code-flow: could not restore the checklist for {}", step.session_key)
        # What the sizing below must count: the note lands on the prompt in
        # the same call the addendum does.
        self._pending_note = note
        return note

    async def system_addendum(self, step: StepView) -> Answer | None:
        if not self._flow_enabled:
            return None
        cwd = workdir.current()
        if self._instructions is None or self._instructions[0] != cwd:
            self._instructions = (cwd, project_instructions(cwd, self._project_files))
        return sized_addendum(
            step.transcript,
            step.tools,
            self._instructions[1],
            guidance=WORKSPACE_SAFETY,
            optional_guidance=DELIVERABLE_GUIDANCE if self._verify_deliverables else "",
            window=step.window,
            min_reply_headroom_tokens=step.min_reply_headroom_tokens,
            pending_note=self._pending_note,
            context_used=step.context_used,
            context_anchor=step.context_anchor,
            context_system_tokens=step.context_system_tokens,
        )

    async def review(self, step: StepView) -> Answer | None:
        if not self._verify_deliverables or not step.tools_ran or self._reviews_requested >= self._review_limit:
            return None
        response = step.response
        if response is None:
            return None
        if response.tool_calls:
            if _tool_batch_changed_files(step):
                self._verification_due = True
            return None

        todos = self._todos
        open_checklist = (
            self._reviews_requested == 0
            and todos is not None
            and todos.session_key == step.session_key
            and todos.writes > 0
            and any(item["status"] in ("pending", "in_progress") for item in todos.items)
        )
        if not (self._verification_due or open_checklist) or not str(response.content or "").strip():
            return None
        if step.max_iterations is not None and step.iteration >= step.max_iterations:
            return None
        remaining = turn_clock.remaining()
        if remaining is not None and remaining < DELIVERABLE_REVIEW_MIN_SECONDS:
            return None
        reminder = DELIVERABLE_RECHECK if self._reviews_requested else DELIVERABLE_REVIEW
        self._verification_due = False
        self._reviews_requested += 1
        # Marked synthetic like the loop's own recovery rows: this is an
        # instruction for the re-sample, not something the reader said, so it
        # is not filed as a reader message. It still rides the preceding kept
        # row's wire_after, so a later turn replays it as scaffolding.
        return Resample(
            "deliverable verification is due",
            inject=[
                {
                    "role": "user",
                    "content": f"<system-reminder>\n{reminder}\n</system-reminder>",
                    "_recovery_synthetic": True,
                }
            ],
        )

    async def archive(self, step: StepView, reply: str | None) -> dict[str, dict[str, Any]] | None:
        if self._reads is not None:
            self._reads.unbind()
        if not self._flow_enabled:
            return None
        record = self._ledger.record(step.session_key)
        cwd = workdir.current()
        if cwd is None and record is not None and record.cwd:
            cwd = Path(record.cwd)
        report = build_manifest(
            step.session_key,
            cwd,
            record.base_commit if record is not None else None,
            shared_with=len(record.peers) if record is not None else 0,
        )
        self._ledger.end_turn(step.session_key)
        meta: dict[str, Any] = {MANIFEST_META_KEY: report}
        # A command that outlived its call is still this session's work. The
        # client must not be told the turn ended while it runs, or it reads the
        # agent as finished; the ACP layer keeps the prompt open and runs a
        # closing turn once these are gone. The tasks ride the hold because the
        # registry retires a record the moment its process exits: a command that
        # finishes before the watcher's first poll still has to be named in the
        # closing turn, or the model is told work finished with no work named.
        execution = turn_clock.execution_id()
        selection = {"execution_id": execution} if execution is not None else {}
        tasks = await background_exec.live_records(step.session_key, **selection)
        if tasks:
            left = turn_clock.remaining()
            meta[HOLD_TURN_KEY] = {
                "why": "waiting for a background command this turn started",
                "untilMs": None if left is None else int((time.time() + left) * 1000),
                "background": True,
                "tasks": [
                    {"task_id": task.get("task_id"), "command": task.get("command"), "log_path": task.get("log_path")}
                    for task in tasks
                ],
            }
        return {ACP_META_OBSERVER: meta}


class CodeFlowHook(ParticipantHook):
    """The code flow's seat in the hook chain: one participant per turn.

    Kept as a named class rather than a bare ``ParticipantHook`` because the
    constructor is the product's assembly surface -- the factory below and a
    ledger's worth of tests wire sessions through it -- and because
    ``isinstance`` is how the factory's admission is asserted.
    """

    def __init__(
        self,
        ledger: SessionLedger | None = None,
        project_files: list[str] | None = None,
        todos: TodoStore | None = None,
        *,
        flow_enabled: bool = True,
        reads: ReadSessions | None = None,
        verify_deliverables: bool = False,
    ) -> None:
        seated_ledger = ledger if ledger is not None else LEDGER
        names = list(project_files or [])
        super().__init__(
            "code_flow",
            lambda: CodeParticipant(seated_ledger, names, todos, flow_enabled, reads, verify_deliverables),
            rolls_back=verify_deliverables,
        )


class SessionForget:
    """The session-events seat: a deleted session leaves the ledger, and its
    saved checklist goes with it."""

    def __init__(self, ledger: SessionLedger, todos: TodoStore | None = None, read_owner: Owner | None = None) -> None:
        self._ledger = ledger
        self._todos = todos
        self._read_owner = read_owner

    def on_session_deleted(self, session_key: str, removed: bool) -> None:
        self._ledger.forget(session_key)
        if self._read_owner is not None:
            forget_session(self._read_owner, session_key)
        if self._todos is not None:
            try:
                if self._todos.discard(session_key):
                    logger.info("code-flow: discarded the saved checklist of deleted session {}", session_key)
            except OSError as exc:
                logger.warning("code-flow: could not discard the checklist of {}: {}", session_key, exc)


def make_session_forget(ledger: SessionLedger) -> SessionForget:
    return SessionForget(ledger)


def _flow_config(ctx: "PluginContext", seat: str) -> FlowConfig | None:
    try:
        return FlowConfig.from_slice(dict(ctx.config or {}))
    except ValidationError as exc:
        logger.warning("code-flow: config slice is malformed; declining the {}: {}", seat, exc)
        return None


def make_flow_hook(ctx: "PluginContext") -> CodeFlowHook | None:
    """Factory for the ``code_flow`` hook contribution.

    Checklist and file-observation lifecycles remain while tools are enabled,
    even when the flow's notices and workspace reports are off. An absent or malformed
    slice casts no surface.
    """
    cfg = _flow_config(ctx, "hook")
    if cfg is None or not (cfg.enabled or cfg.tools.enabled):
        return None
    return CodeFlowHook(
        project_files=cfg.project_files,
        todos=_todo_store(ctx, cfg),
        flow_enabled=cfg.enabled,
        reads=ReadSessions(owner_for(ctx)) if cfg.tools.enabled else None,
        verify_deliverables=cfg.enabled and cfg.verify_deliverables,
    )


class TurnBudgetHook(AgentHook):
    """The turn clock this product asks the loop to run under.

    Data rather than config the loop reads: the loop serves every agent and
    must not know any of them, so a product that declares no clock here runs
    on the iteration cap its own config asks for -- none at all when it asks
    for none. The value travels under the shared budget key, which the loop
    reads once, at turn start.
    """

    def __init__(self, wall_clock_seconds: float) -> None:
        self._wall_clock_seconds = wall_clock_seconds

    async def before_user_inbound(self, ctx: AgentHookContext) -> HookDecision:
        ctx.metadata[TURN_BUDGETS_KEY] = {"wall_clock_seconds": self._wall_clock_seconds}
        return HookDecision()


def make_turn_budget_hook(ctx: "PluginContext") -> TurnBudgetHook | None:
    """Factory for the ``code_turn_budget`` contribution; declines with no clock."""
    try:
        cfg = FlowConfig.from_slice(dict(ctx.config or {}))
    except ValidationError as exc:
        logger.warning("code-flow: config slice is malformed; declining the turn-budget seat: {}", exc)
        return None
    if not cfg.wall_clock_seconds:
        return None
    return TurnBudgetHook(float(cfg.wall_clock_seconds))


def make_session_observer(ctx: "PluginContext") -> SessionForget | None:
    """Factory for the ``session_forget`` observer contribution; same admission."""
    cfg = _flow_config(ctx, "observer")
    if cfg is None or not (cfg.enabled or cfg.tools.enabled):
        return None
    return SessionForget(LEDGER, todos=_todo_store(ctx, cfg), read_owner=owner_for(ctx) if cfg.tools.enabled else None)


def _todo_store(ctx: "PluginContext", cfg: FlowConfig) -> TodoStore | None:
    """The checklist store the ``todo`` tool factory uses, or None when the
    tool face is off -- then there is no tool to bind a session for."""
    if not cfg.tools.enabled:
        return None
    return STORES.for_home(ctx.services.workspace)


__all__ = [
    "ACP_META_OBSERVER",
    "MANIFEST_META_KEY",
    "PROJECT_FILES",
    "PROJECT_FILE_MAX_CHARS",
    "PROJECT_INSTRUCTIONS_HEAD",
    "WORKSPACE_SAFETY",
    "CodeParticipant",
    "CodeFlowHook",
    "SessionForget",
    "make_flow_hook",
    "make_session_forget",
    "make_session_observer",
    "project_instructions",
]
