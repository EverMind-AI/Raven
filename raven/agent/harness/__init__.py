"""The four harness strategy roles, and the default set the loop runs on.

``default_harness_modules`` is the behaviour-preserving set: Memory is this
generation's context engine plus the window's own turn decisions, Planning
passes messages through, Capability reports the registry's own view, and
Action dispatches the one call the loop used to dispatch inline. Binding it
changes nothing a turn does -- that is the point, and it is what the
same-query comparison against the previous revision checks.

Every organ reaches the roles through a callable rather than a captured
instance: a live ``/model`` switch rebuilds the provider and the window, and
a hot config apply rebuilds the registry, so anything read once at assembly
would answer for the retired one.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from raven.agent.harness.action import DefaultAction
from raven.agent.harness.action import bind as bind_action
from raven.agent.harness.capability import DefaultCapability
from raven.agent.harness.memory import DefaultMemory
from raven.agent.harness.memory import bind as bind_memory
from raven.agent.harness.planning import DefaultPlanning
from raven.agent.harness.planning import bind as bind_planning
from raven.contracts.harness import HarnessModules

if TYPE_CHECKING:
    from raven.agent.tools.registry import ToolRegistry
    from raven.contracts.context import ContextEngine


def default_harness_modules(
    engine: "ContextEngine",
    registry_provider: Callable[[], "ToolRegistry"],
    *,
    provider: Callable[[], Any],
    model: Callable[[], str],
    context_window_tokens: Callable[[], int],
    system_prompt: Callable[[list[Any] | None], str],
    compaction: Callable[[], Any],
    headroom: Callable[[], Any] | None = None,
    context_model: Callable[[], str | None] | None = None,
    keep_recent_exchanges: Callable[[], int] | None = None,
) -> HarnessModules:
    """Assemble the default four around this generation's own organs.

    ``context_model`` names the model the turn's window was resolved for when
    it differs from the binding's (see ``DefaultMemory._effective_model``); it
    sizes the reply reserve, while ``model`` stays the binding's own answer for
    every auxiliary call.
    """
    memory = DefaultMemory(
        engine,
        provider=provider,
        model=model,
        context_window_tokens=context_window_tokens,
        tool_definitions=lambda: registry_provider().get_definitions(),
        system_prompt=system_prompt,
        compaction=compaction,
        headroom=headroom,
        context_model=context_model,
        keep_recent_exchanges=keep_recent_exchanges,
    )
    return HarnessModules(
        memory=bind_memory(memory),
        planning=bind_planning(DefaultPlanning()),
        capability=DefaultCapability(registry_provider),
        action=bind_action(DefaultAction()),
    )


_BOUND: ContextVar["HarnessModules | None"] = ContextVar("raven_harness", default=None)


@contextmanager
def bind_harness(modules: HarnessModules):
    """The modules a turn runs on, for the seats that ask them from inside the
    hook chain. Turn-scoped like the model binding: a swap that lands mid-turn
    is not visible to the turn that already started."""
    token = _BOUND.set(modules)
    try:
        yield modules
    finally:
        _BOUND.reset(token)


def current_harness() -> "HarnessModules | None":
    return _BOUND.get()


__all__ = [
    "bind_harness",
    "current_harness",
    "DefaultAction",
    "DefaultCapability",
    "DefaultMemory",
    "DefaultPlanning",
    "HarnessModules",
    "default_harness_modules",
]
