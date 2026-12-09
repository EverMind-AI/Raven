"""Segment 1 — ``# Raven`` identity / runtime. Host-owned."""

from __future__ import annotations

import json
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any

from raven.config.agent_names import GENERIC_AGENT
from raven.context_engine.runtime_context import (
    AGENT_ROSTER_FIELD,
    AGENT_ROSTER_NOTICE_KEY,
    agent_roster_notice,
    told_notices,
)
from raven.context_engine.segments import render
from raven.contracts.context import AssemblyContext, Segment

if TYPE_CHECKING:
    from raven.agent.subagent.backends import AgentMeta


_Roster = dict[str, tuple[str, str]]


def _saved_roster(ctx: AssemblyContext) -> tuple[_Roster | None, bool]:
    """Read the last baseline and any compaction since it from the session log."""
    log_id = ctx.session_revision.log_id if ctx.session_revision is not None else None
    refresh = False
    for message in reversed(ctx.session_messages):
        state = message.get(AGENT_ROSTER_FIELD)
        if message.get("role") != "user" or not isinstance(state, dict) or state.get("log_id") != log_id:
            continue
        refresh = refresh or state.get("refresh") is True
        agents = state.get("agents")
        if isinstance(agents, dict) and all(
            isinstance(name, str)
            and isinstance(row, (list, tuple))
            and len(row) == 2
            and all(isinstance(value, str) for value in row)
            for name, row in agents.items()
        ):
            return {name: (row[0], row[1]) for name, row in agents.items()}, refresh
    return None, refresh


def _roster_notice(baseline: _Roster, live: _Roster) -> str | None:
    added = sorted(live.keys() - baseline.keys())
    removed = sorted(baseline.keys() - live.keys())
    updated = sorted(name for name in live.keys() & baseline.keys() if live[name] != baseline[name])
    if not (added or removed or updated):
        return None
    changes = {
        "added": added,
        "removed or disabled": removed,
        "updated": updated,
        "ownership": {name: live[name][0] or None for name in (*added, *updated)},
    }
    return agent_roster_notice(json.dumps(changes))


def _task_block(ctx: AssemblyContext) -> str:
    """What this dispatch's Charter asked of the turn, as the identity shows it.

    Appended, never substituted. The text above carries the runtime facts a
    turn cannot work without -- the working directory, the platform policy, the
    rule about untrusted content -- so a brief that replaced it would buy a
    narrower job at the cost of the agent knowing where it is standing.

    Rendered here and decided elsewhere: Memory fills the two strings on the
    turn (it owns what a turn shows its model), and this segment owns how the
    identity reads.
    """
    if not (ctx.task_brief or ctx.task_done_when):
        return ""
    lines = ["", "## This task", ""]
    if ctx.task_brief:
        lines.append(ctx.task_brief)
    if ctx.task_done_when:
        lines.append("")
        lines.append(f"Done when: {ctx.task_done_when}")
    return "\n".join(lines) + "\n"


class IdentitySegmentBuilder:
    name = "identity"
    order = 1
    needs_prefix = False
    # SOUL.md and the identity header: the same text on every turn.
    stable = True

    def __init__(
        self,
        workspace: Path,
        list_subagents: Callable[[], list[AgentMeta]] | None = None,
        get_tool_definitions: Any | None = None,
        *,
        has_memory_backend: bool = False,
        task_board: bool = False,
    ) -> None:
        self._workspace = workspace
        self._list_subagents = list_subagents
        self._get_tool_definitions = get_tool_definitions
        self._has_memory_backend = has_memory_backend
        self._task_board = task_board

    def _live_roster(self) -> _Roster | None:
        if self._list_subagents is None:
            return None
        from raven.agent.subagent.backends import format_agent_listing

        try:
            metas = self._list_subagents() or []
        except Exception:
            return None
        return {
            meta.name: (
                meta.owns if meta.name != GENERIC_AGENT else "",
                sha256(format_agent_listing([meta]).encode()).hexdigest(),
            )
            for meta in metas
            if meta.name
        }

    async def build(self, ctx: AssemblyContext) -> Segment | None:
        # Playbooks are listed in ``load_playbook``'s tool description and
        # nowhere else: one resident surface, where the parameter table lives,
        # where it can be narrowed per turn, and where the model is standing
        # when it has to choose. A second listing here would drift against it.
        dispatch = render.live_dispatch_tools(self._get_tool_definitions)
        baseline, refresh = _saved_roster(ctx)
        live = self._live_roster() if dispatch else None
        meta: dict[str, Any] = {}
        if live is not None and (baseline is None or refresh):
            baseline = live
            meta[AGENT_ROSTER_FIELD] = baseline
        if dispatch and baseline is not None:
            notice = (
                _roster_notice(baseline, live)
                if live is not None
                else told_notices(ctx.session_messages).get(AGENT_ROSTER_NOTICE_KEY)
            )
            if notice:
                meta["agent_roster_notice"] = notice
        text = render.identity_text(
            self._workspace,
            specialists=[(name, owns) for name, (owns, _) in (baseline or {}).items() if owns],
            dispatch_tools=dispatch,
            has_memory_backend=self._has_memory_backend,
            board_shown=render.board_on_page(self._task_board, ctx.channel, ctx.surface),
        )
        return Segment(text=text + _task_block(ctx), meta=meta)
