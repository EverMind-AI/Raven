"""The model a piece of work is running on, scoped to that work.

A model id and the credential that serves it are one pair, so they travel
together as a :class:`ModelBinding` rather than as two attributes someone
can update by halves.

The binding is held in a :class:`~contextvars.ContextVar` rather than
passed down, for two reasons. The turn path reads it at sixteen places
across three packages -- ``raven.agent`` (the loop and the subagent
manager), ``raven.context_engine`` (the history strategy and the history
trimmer) and ``raven.memory_engine`` (the consolidator) -- and threading a
parameter through all of them would touch far more code than it explains.
More importantly, ``asyncio.create_task`` copies the current context, so
work detached during a turn (a subagent, a consolidation task) keeps the
binding it was started under for its whole life, which is exactly the
semantics those tasks need: a subagent spawned before a model switch must
not finish on the model chosen after it.

Nothing here builds providers. :mod:`raven.providers.pool` does that, and
:class:`~raven.agent.loop.main.AgentLoop` decides which binding a turn
runs under.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from raven.providers.base import LLMProvider


@dataclass(frozen=True)
class ModelBinding:
    """A model id, the provider whose credential serves it, and how much of it
    that model can hold.

    The window belongs here for the same reason the credential does: it is a
    fact about this model, and two sessions on models of different sizes are
    now a normal thing to have at once. Held on the loop instead, one int would
    have to answer for both -- which is the mis-sizing the window ladder exists
    to prevent, arriving through a different door.
    """

    provider: "LLMProvider"
    model: str
    #: An explicit ``agents.defaults.contextWindowTokens``. A user who pinned a
    #: number meant it for whatever they run, so it outranks the model's own
    #: size here exactly as it does in ``rates.effective_context_window``.
    configured_window: int | None = None

    def __post_init__(self) -> None:
        if not self.model:
            raise ValueError("a ModelBinding needs a model id")

    @property
    def context_window(self) -> int:
        """This model's real window, or the placeholder until a turn resolves it.

        Construction sizes the context engine with :attr:`construction_window`,
        not this property: a catalogue row read here while LiteLLM is warm can
        be stale, and caching it would size trimming for the life of the
        binding. The first prompt-assembling turn calls
        :meth:`ensure_context_window`, which waits for LiteLLM's local metadata
        in a worker thread and then fills this in. A read is allowed to resolve
        only when LiteLLM is already ready, because that path does not wait for
        anything.

        ``allow_fetch=False`` keeps every read off the network -- this property
        is read inside a running turn, on the event loop. A miss is answered
        with the default and is not adopted as final: a provisional default
        held for one turn is re-asked at the next prompt turn, so a later
        catalogue or endpoint answer can correct the binding.
        """
        from raven.providers.rates import (
            DEFAULT_CONTEXT_WINDOW_TOKENS,
            _litellm_ready,
            documented_context_window,
            resolve_context_window,
        )

        if self.configured_window:
            return self.configured_window
        remembered = self.__dict__.get("_context_window")
        if remembered:
            return int(remembered)
        documented = documented_context_window(self.model)
        if documented:
            object.__setattr__(self, "_context_window", int(documented))
            object.__setattr__(self, "_context_window_provisional", False)
            return int(documented)
        if _litellm_ready():
            window = resolve_context_window(self.model, allow_fetch=False)
            if window:
                object.__setattr__(self, "_context_window", window)
                object.__setattr__(self, "_context_window_provisional", False)
                return window
        return DEFAULT_CONTEXT_WINDOW_TOKENS

    @property
    def construction_window(self) -> int:
        """What construction may size with before a turn resolves the window.

        The configured number or the placeholder, never a catalogue answer.
        The first prompt-assembling turn resolves the real value with LiteLLM
        ready and copies it into the context engine, so a construction-time
        read cannot freeze an ``allow_fetch=False`` row for the life of the
        binding.
        """
        from raven.providers.rates import DEFAULT_CONTEXT_WINDOW_TOKENS

        return self.configured_window or DEFAULT_CONTEXT_WINDOW_TOKENS

    async def ensure_context_window(self) -> int:
        """Resolve this binding's window before a turn sizes anything with it.

        LiteLLM's import and Raven's post-import pass are blocking (the import
        alone is roughly 2-7s) and may already be running on the prewarm
        thread, so they are moved to a worker thread rather than awaited on the
        event loop. Only local metadata is read afterwards:
        ``allow_fetch=False`` keeps the OpenRouter catalogue off the network.
        The documented vendor window and the explicit configured window keep
        their existing precedence inside ``resolve_context_window``.

        An explicit configured window or a documented window for a direct
        route answers without waiting for the import: both are already in hand
        and outrank the table the import would read. A resolved window is
        remembered. A miss is held as the provisional default for this turn
        only: the next prompt turn asks again, so a later local catalogue or
        endpoint answer can correct the same binding. An import failure is
        not remembered, leaving a later turn a chance to retry.
        """
        from raven.providers import rates

        if self.configured_window:
            return self.configured_window
        remembered = self.__dict__.get("_context_window")
        if remembered and not self.__dict__.get("_context_window_provisional"):
            return int(remembered)

        documented = rates.documented_context_window(self.model)
        if documented:
            object.__setattr__(self, "_context_window", int(documented))
            object.__setattr__(self, "_context_window_provisional", False)
            return int(documented)

        if not rates._litellm_ready():
            try:
                await asyncio.to_thread(rates.ensure_litellm_ready)
            except Exception:
                return rates.DEFAULT_CONTEXT_WINDOW_TOKENS
            if not rates._litellm_ready():
                return rates.DEFAULT_CONTEXT_WINDOW_TOKENS

        try:
            window = rates.resolve_context_window(self.model, allow_fetch=False)
        except Exception:
            return rates.DEFAULT_CONTEXT_WINDOW_TOKENS
        if not window:
            object.__setattr__(self, "_context_window", rates.DEFAULT_CONTEXT_WINDOW_TOKENS)
            object.__setattr__(self, "_context_window_provisional", True)
            return rates.DEFAULT_CONTEXT_WINDOW_TOKENS
        resolved = int(window)
        object.__setattr__(self, "_context_window", resolved)
        object.__setattr__(self, "_context_window_provisional", False)
        return resolved


_ACTIVE: ContextVar["ModelBinding | None"] = ContextVar("raven_active_model_binding", default=None)


def active_binding() -> "ModelBinding | None":
    """The binding the current turn runs under, or None outside a turn.

    Callers outside a turn (startup, a CLI one-shot, a test) get None and
    should fall back to whatever default they were built with.
    """
    return _ACTIVE.get()


@contextmanager
def use_binding(binding: "ModelBinding") -> Iterator["ModelBinding"]:
    """Run a block -- and everything it awaits or spawns -- on one binding."""
    token = _ACTIVE.set(binding)
    try:
        yield binding
    finally:
        _ACTIVE.reset(token)


def active_window(fallback: int) -> int:
    """How much the running turn's model can hold, or ``fallback`` outside one.

    The counterpart of :func:`active_binding` for the subsystems that size
    themselves against the window -- the history trimmer, the history builder
    and the consolidator. Each is built once and outlives any number
    of turns, so a window copied at construction answers for the session that
    happened to build it and for no other.
    """
    binding = _ACTIVE.get()
    return binding.context_window if binding is not None else fallback


def resolve(pin: "ModelBinding | None", fallback: "ModelBinding") -> "ModelBinding":
    """Which binding should a subsystem use for this call?

    Precedence is the configured rule: a subsystem with a model of its own,
    paired with credentials of its own, uses that; otherwise it follows the
    model of the turn it is running under; outside a turn it uses the fallback
    it was built with.

    ``pin`` is already a pair -- a bare pinned model id never reaches here,
    because a model id without a credential is what mis-pairs one vendor's key
    with another's endpoint.
    """
    if pin is not None:
        return pin
    return _ACTIVE.get() or fallback
