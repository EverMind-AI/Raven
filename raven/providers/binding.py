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
        """Read the window in force without entering a metadata lookup.

        The stored-id documented answer is a static fallback only, and is not
        written to ``_context_window``: which documented figure applies depends
        on the route the provider will take, and that question is answered by
        :meth:`ensure_context_window` (in its worker) once the provider can name
        it. Caching this guess here would let a pre-turn read outrank the
        resolved answer. It also does not ask the provider, whose route lookup
        belongs to the request path -- this property is read on the event loop.

        What a daemon reported is not shown here either, and for the same
        reason: that figure belongs to one running instance, and naming the one
        the request will reach needs the provider's declared address, which
        this property does not ask for. The retained number
        ``ensure_context_window`` resolved (under that address, when it named
        one) answers instead.

        A window held for the running turn answers before any of the above,
        including when the turn sends to a model other than ``self.model``: an
        auto-routed turn sizes its prompt, trimming and report for the model it
        will actually call, and ``held_window_model`` names that model. The
        held figure lives on the turn's context, never on this binding's
        retained route, so alternating routed models cannot leave a residual
        answer behind.
        """
        from raven.providers.rates import (
            DEFAULT_CONTEXT_WINDOW_TOKENS,
            documented_context_window,
        )

        if (window := self.held_context_window) is not None:
            return window
        if self.configured_window:
            return self.configured_window
        remembered = self.__dict__.get("_context_window")
        if remembered:
            return int(remembered)
        return documented_context_window(self.model) or DEFAULT_CONTEXT_WINDOW_TOKENS

    @property
    def held_context_window(self) -> int | None:
        held = _ACTIVE_WINDOW.get()
        return held[1] if held is not None and _ACTIVE.get() is self else None

    @property
    def held_window_model(self) -> str | None:
        """Who the window in force belongs to, or ``None`` when none is held.

        Normally ``self.model``. It differs while an auto-routed turn holds the
        window of the model it is about to send to (see
        ``AgentLoop._prepare_turn_window``): the request, its trimming and the
        turn's report are all sized for that model, while the session binding
        and everything else that reads ``self.model`` stay on the session's own
        pair.
        """
        held = _ACTIVE_WINDOW.get()
        return held[0] if held is not None and _ACTIVE.get() is self else None

    def hold_context_window(self, window: int, *, model: str | None = None) -> None:
        """Hold a window for the rest of this turn, naming the model it sizes.

        ``model`` defaults to this binding's own. A caller that resolved the
        window for another model -- the one an auto-router picked for this
        turn -- passes it, without writing the figure to this binding's retained
        route or to any session record: the hold is scoped to the ``use_binding``
        block the turn runs in.
        """
        if _ACTIVE.get() is self:
            _ACTIVE_WINDOW.set((model or self.model, int(window)))

    def _forget_window(self) -> None:
        """Drop a retained window that no longer describes this binding's route.

        Called when the worker reports a different or unknown route, or cannot
        confirm one. A concurrent resolver may already have cleared it.
        """
        if "_context_window" in self.__dict__:
            object.__delattr__(self, "_context_window")
        if "_context_window_route" in self.__dict__:
            object.__delattr__(self, "_context_window_route")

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

        An explicit window answers directly. Everything else -- the documented
        lookup, the wait for LiteLLM and any relay or disk I/O -- is resolved in
        a worker under the route this binding's provider declares
        (``wire_route``), so an explicit gateway section cannot be sized by the
        vendor figure its stored model prefix names. A route the provider cannot
        name before its build, and any other provisional answer, is not retained
        and can be retried on the next turn.

        A window a daemon reported is used only for the daemon this request
        reaches: the same worker asks the provider for the route and the address
        it will carry in one read (``window_route``), answered statically from
        the config or the declared route, and a figure a probe learned at
        another address does not answer. The address is named only when the
        route's wire is the Ollama driver the probe travelled
        (``providers.endpoints.wire_address_identity``), so a fixed single
        Ollama endpoint names one and its daemon's report sizes the turn, as it
        did before this branch. A section whose endpoints send to different
        addresses, a gateway or another driver, and a route not known before the
        build name none, and the id-keyed tiers answer instead. The address is
        checked without building or refreshing anything: this worker runs beside
        the request path, which owns those adapters.

        A retained window carries the route -- and the address, when one was
        named -- it was resolved under. The worker asks the provider for that
        route again and returns the number unchanged only while it still
        matches, so a hot-edited section that rebuilds its adapter onto another
        gateway or moves it to another daemon is re-resolved instead of keeping
        the old answer. One route stays cached; the check itself is on the
        worker. The request path may adopt a gateway edit after this read, so
        the first turn after such an edit can still be sized by the previous
        route's row; the next turn resolves against the adopted one.

        A route that becomes unknown, or an operation whose worker raised
        before it could confirm the route, forgets the retained number rather
        than leaving it for the synchronous reads on the event loop or for the
        out-of-turn fallbacks a turn preparation copies down from those reads.
        The next operation asks again.
        """
        from raven.providers import rates

        if self.configured_window:
            return self.configured_window
        remembered = self.__dict__.get("_context_window")
        remembered_key = self.__dict__.get("_context_window_route")
        prior = (remembered_key, int(remembered)) if remembered and remembered_key is not None else None

        try:
            answer = await asyncio.to_thread(
                rates.resolve_binding_context_window,
                self.model,
                self.provider,
                remembered=prior,
            )
        except Exception:
            answer = None

        # A concurrent consumer can resolve this binding while the worker runs.
        remembered = self.__dict__.get("_context_window")
        remembered_key = self.__dict__.get("_context_window_route")
        if answer is not None and remembered and remembered_key is not None:
            if remembered_key == answer[2]:
                return int(remembered)
        if answer is None:
            # The worker raised before it could confirm the route: the retained
            # number cannot be shown to belong to the request's current route.
            self._forget_window()
            return rates.DEFAULT_CONTEXT_WINDOW_TOKENS
        window, retain, key = answer
        if retain and key is not None:
            object.__setattr__(self, "_context_window", window)
            object.__setattr__(self, "_context_window_route", key)
        else:
            # The route moved or became unknown and this operation could not
            # replace the window. The old row describes a route the request no
            # longer takes, so it must not keep answering the sync reads; the
            # next operation asks again.
            self._forget_window()
        return window or rates.DEFAULT_CONTEXT_WINDOW_TOKENS


_ACTIVE: ContextVar["ModelBinding | None"] = ContextVar("raven_active_model_binding", default=None)
_ACTIVE_WINDOW: ContextVar["tuple[str, int] | None"] = ContextVar("raven_active_context_window", default=None)


def active_binding() -> "ModelBinding | None":
    """The binding the current turn runs under, or None outside a turn.

    Callers outside a turn (startup, a CLI one-shot, a test) get None and
    should fall back to whatever default they were built with.
    """
    return _ACTIVE.get()


@contextmanager
def use_binding(binding: "ModelBinding", *, context_window: int | None = None) -> Iterator["ModelBinding"]:
    """Run a block -- and everything it awaits or spawns -- on one binding.

    ``context_window`` is a window the caller resolved for this block; it is
    filed under ``binding.model``, the model the block was entered for. A turn
    that sends to another model replaces it through
    ``ModelBinding.hold_context_window(..., model=...)`` rather than entering a
    second binding, so model selection and window sizing stay separate facts.
    """
    token = _ACTIVE.set(binding)
    window_token = _ACTIVE_WINDOW.set((binding.model, int(context_window)) if context_window is not None else None)
    try:
        yield binding
    finally:
        _ACTIVE_WINDOW.reset(window_token)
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
