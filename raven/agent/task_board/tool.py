"""The ``task_board`` tool: how the host model reads its own Task Board back.

One schema carries all three actions on purpose. The post-turn call sends the
turn's own tools array, byte for byte, so a provider that caches by prefix reads
the tools and the system message from cache; an update-only schema sent there
alone would miss it from the first token. During a turn ``update`` and ``carry``
are refused -- the board is kept by the post-turn call, which reads that call's
arguments itself.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from raven.agent.subagent.dag_live import live_run_ids
from raven.agent.subagent.task_rows import live_spawn_handles
from raven.agent.task_board.board import TaskLink
from raven.agent.task_board.lineage import task_status
from raven.agent.task_board.recall import list_groups, rank, search, thread_text, turn_texts
from raven.agent.task_board.service import TaskBoardService
from raven.contracts.tool import Tool

TOOL_NAME = "task_board"
REFUSED_UPDATE = "The board is updated for you after this turn ends; use action=recall to read it."

# The update's shape -- fields, statuses, handles -- is stated by the post-turn
# instruction, paid once per turn, rather than nested here, where every model call
# of every turn would pay for it. Only an entry's lists, and `matters` whole, are
# typed: a provider that builds the call's JSON from the model's XML by this schema
# (MiniMax) can tell a list or a boolean from text by nothing else, and sends an
# undeclared list as {"item": ...}.
_STRINGS: dict[str, Any] = {"type": "array", "items": {"type": "string"}}
PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["recall", "update", "carry"]},
        "query": {"type": "string"},
        "group_id": {"type": "string"},
        "include_turns": {"type": "boolean"},
        "steps": {
            "type": "array",
            "items": {"type": "object", "properties": {"tasks": _STRINGS, "questions": _STRINGS}},
        },
        "groups": {"type": "array", "items": {"type": "object", "properties": {"questions": _STRINGS}}},
        "matters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "group": {"type": "string"},
                    "moved": {"type": "boolean"},
                    "evidence": {"type": "string"},
                },
            },
        },
    },
    "required": ["action"],
}


class TaskBoardTool(Tool):
    """Reads this conversation's Task Board: a listing, one group's thread, or a search.

    ``loop`` is asked what it is still running, the way ``tasks.list`` asks it, so a
    linked Task reads the same in recall as on the page; without one, nothing is.
    """

    def __init__(self, service: TaskBoardService, *, loop: Any = None) -> None:
        self._service = service
        self._loop = loop
        self._session_key: ContextVar[str | None] = ContextVar("task_board_session_key", default=None)

    def set_context(self, channel: str, chat_id: str, session_key: str | None = None) -> None:
        self._session_key.set(session_key or f"{channel}:{chat_id}")

    @property
    def name(self) -> str:
        return TOOL_NAME

    @property
    def description(self) -> str:
        return (
            "This conversation's task board -- one group per matter, one step per turn that moved it. "
            "During the conversation, use action=recall. Alone it lists the groups and their open questions; "
            "group_id gives one group's thread; query finds a matter by its words; include_turns adds each "
            "step's turn. Use action=update or action=carry only when the host's post-turn instruction "
            "requests that action."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return PARAMETERS

    async def execute(
        self,
        action: str,
        query: str | None = None,
        group_id: str | None = None,
        include_turns: bool = False,
        **_: Any,
    ) -> str:
        if action in ("update", "carry"):
            return REFUSED_UPDATE
        if action != "recall":
            return f"Error: unknown action {action!r}; use action=recall."
        key = self._session_key.get()
        if not key:
            return "Error: no conversation is bound to this call."
        service = self._service
        board = service.load(key)
        now = service.now_ms()
        if not group_id and not query:
            return list_groups(board, now_ms=now)
        lineage = service.lineage(key, board)
        session_dir = service.session_dir(key)
        live, live_runs = live_spawn_handles(self._loop, key), live_run_ids(self._loop)

        def status_of(link: TaskLink) -> str:
            return task_status(session_dir, key, link, live=live, live_runs=live_runs)

        if group_id:
            try:
                out = thread_text(board, group_id, status_of=status_of, lineage=lineage)
            except KeyError:
                return f"No group {group_id!r} on the board.\n\n{list_groups(board, now_ms=now)}"
            shown = next(g for g in board.groups if g.id == group_id)
        else:
            out = search(board, query or "", status_of=status_of, lineage=lineage)
            ranked = rank(board, query or "")
            shown = ranked[0] if ranked else None
        if include_turns and shown is not None:
            out += "\n\n" + turn_texts(service.messages(key), [s.turn_at for s in shown.steps])
        return out
