"""Collect terminal provider observations in memory independently of grant lifetime."""

from typing import Literal

from raven.node.model_gateway import Grant, TokenUsage, UsageEvent

type Terminal = Literal["completed", "failed", "cancelled", "interrupted"]


class UsageLog:
    """One device's observations. Each Chat request currently has a single upstream attempt."""

    def __init__(self) -> None:
        self._events: dict[tuple[str, str, int], UsageEvent] = {}

    @property
    def events(self) -> tuple[UsageEvent, ...]:
        return tuple(self._events.values())

    def observe(
        self, grant: Grant, request_id: str, status: Terminal, usage: TokenUsage | None, *, attempt: int = 1
    ) -> None:
        identity = (grant.dispatch_id, request_id, attempt)
        if identity in self._events:
            return
        plan = grant.plan
        self._events[identity] = UsageEvent(
            plan.device,
            len(self._events) + 1,
            grant.dispatch_id,
            request_id,
            attempt,
            plan.revision,
            plan.provider,
            plan.wire_model,
            status,
            usage,
        )
