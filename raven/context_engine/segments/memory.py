"""Segment 4 — ``# Memory``. Host user.md ⊕ EverOS recall(user).

The one composite segment: a single ``# Memory`` heading whose body
merges the host's slow-changing ``user.md`` dump with the backend's
query-conditioned recall hits. Two contributing sources, one owner.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.context_engine.segments import render
from raven.contracts.context import AssemblyContext, Segment
from raven.observability import semconv
from raven.security.trust import wrap_untrusted
from raven.tracing import trace

if TYPE_CHECKING:
    from raven.contracts.memory import MemoryBackend
    from raven.memory_engine import MemoryStore

# The turn's own bound on recall. The backend plugin carries a stricter one so
# its circuit breaker fires first; this is the floor under any third-party
# MemoryBackend, which the Protocol does not oblige to have a timeout at all.
_RECALL_BUDGET_S: float = 5.0


class MemorySegmentBuilder:
    name = "memory"
    order = 4
    needs_prefix = False
    # Host memory is picked per message and EverOS recall is a query against
    # it, so this segment answers to the user's latest words -- which is also
    # what puts it in the turn scratch rather than the system prompt.
    stable = False

    def __init__(
        self,
        memory_store: "MemoryStore",
        backend: "MemoryBackend | None" = None,
        user_id: str = "default",
        memory_top_k: int = 5,
    ) -> None:
        self._memory_store = memory_store
        self._backend = backend
        self._user_id = user_id
        self._memory_top_k = memory_top_k

    def _top_k(self) -> int:
        """How deep to recall, as the file has it now.

        Read here rather than copied at construction: the depth is a preference
        about the next recall, and this builder outlives any number of turns.
        What it was built with answers when the file has no opinion.
        """
        from raven.config.live import default_live, held, memory_top_k

        configured = held("memory.memoryTopK", lambda: memory_top_k(default_live()))
        return configured or self._memory_top_k

    async def build(self, ctx: AssemblyContext) -> Segment | None:
        # Host direct-read (sync) and EverOS recall (async I/O). The recall is
        # bounded and degrades to no hits: memory enhances an answer, it does
        # not gate one, and an outage must not hold the turn before the model
        # call.
        sections = tuple(self._memory_store.memory_sections(current_message=ctx.current_message))
        recall_hits = await self._recall(ctx.current_message)
        hits = tuple(render.recalled_memory_bullets(recall_hits))
        items = (*sections, *hits)
        meta: dict[str, Any] = {"memory_hits": len(recall_hits)}
        if not items:
            return Segment(text="", meta=meta)

        def render_items(kept: tuple[str, ...]) -> str:
            kept_set = set(kept)
            parts: list[str] = []
            kept_sections = [s for s in sections if s in kept_set]
            if kept_sections:
                parts.append("## Long-term Memory\n\n" + "\n\n".join(kept_sections))
            kept_hits = [h for h in hits if h in kept_set]
            if kept_hits:
                parts.append(wrap_untrusted("\n".join(kept_hits), source="recalled memory"))
            return "# Memory\n\n" + "\n\n".join(parts) if parts else ""

        return Segment(text=render_items(items), meta=meta, items=items, render=render_items)

    @trace.instrument("memory.recall", extract=semconv.memory_recall)
    async def _recall(self, query: str) -> list[Any]:
        if self._backend is None:
            return []
        try:
            hits = await asyncio.wait_for(
                self._backend.recall(
                    query=query,
                    user_id=self._user_id,
                    top_k=self._top_k(),
                ),
                timeout=_RECALL_BUDGET_S,
            )
        except TimeoutError:
            logger.warning(
                "memory recall exceeded its {}s turn budget; continuing this turn without recalled memory",
                _RECALL_BUDGET_S,
            )
            return []
        except Exception as e:
            logger.warning(
                "memory recall failed ({}: {}); continuing this turn without recalled memory",
                type(e).__name__,
                e,
            )
            return []
        return list(hits)
