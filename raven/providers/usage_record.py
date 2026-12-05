"""Account every model call once, at the provider seam.

The usage file (``<raven home>/telemetry/usage-*.jsonl``) is written by
``UsageTracker``, and the tracker only hears the calls somebody hands it. For a
long time that was the turn loop and image generation alone, while some forty
other callers -- the heartbeat, the sentinel, memory consolidation, session
titles, the permission judge, the playbook planner, the in-process sub-agent's
own loop -- called a provider directly and were never billed anywhere.

So the recording happens here instead, around the calls themselves:
:func:`instrument` wraps every provider class's ``chat``, ``chat_with_retry``
and ``chat_stream`` (``raven.providers.base.LLMProvider`` applies it to each
subclass), and the sink bound for the calling context hears each call once.

Which sink a call goes to is decided in two steps. A caller that *is* a
generation binds its own registry for the calls it makes (:func:`bind`, entered
by the loop for the turn it is about to run); everything else -- the heartbeat,
the sentinel, consolidation, a session title, the judge -- reports to the
process-wide default :func:`install` was given.

The two-step is what keeps a generation swap honest. A candidate is built while
the generation it replaces may still be serving (a candidate that later fails to
assemble, or one overlapping its predecessor's shutdown grace), so the loop
binds its own registry per turn rather than trusting whichever assembly ran
last: the serving generation's turns are billed to the serving generation,
throughout a build that fails.

Once, in three senses:

- **Nested wrappers record at the outermost entry.** ``ResolvingProvider``,
  ``PerModelProvider`` and ``LazyProvider`` delegate to an inner provider, and
  the base retry ladder calls ``chat`` for every attempt; the outermost call
  marks the context as owned, and every inner entry passes straight through.
  The outermost call is the one whose answer the caller received, so a retried
  or fallen-back call is one row, under the response that came back -- the same
  unit the turn loop has always recorded.
- **A caller that records the call itself says so.** A caller that makes one
  call and records it can run it inside :func:`recorded_by_caller` and nothing
  here records it a second time. The turn loop does *not* do that: one Action
  decision may make several calls (best-of-n, a critic pass), and a claim over
  the whole decision would lose every call but the one returned. The seam
  records each of them instead, and the loop skips its own row while any call
  behind it was recorded -- :func:`recorded_inbound`, which counts the calls
  made under this context rather than comparing registries. A registry
  comparison is what made a swap bill one call twice: the serving generation's
  `after_llm_call` no longer matched a process-wide sink that a candidate build
  had already replaced, so the call was recorded by the seam into the
  candidate's tracker and again by the loop into its own.
- **A stream is one row, recorded when it is exhausted.** Usage and the finish
  reason may arrive on different deltas, so neither alone is the trigger. The
  wrapper nearest the wire owns the stream: it marks the deltas it passes on,
  and a wrapper that finds the first delta already marked is yielding an inner
  provider's stream and records nothing. A stream abandoned before its end is
  not recorded -- its usage never arrived.

A call that failed before reaching a model -- an error response carrying no
usage -- is not recorded: nothing was spent, and a row of zeros would read as a
cheap call. A call that raised has no response to record.

With no sink installed and none bound, nothing is recorded, which is what an
entry point that assembles no runtime (``raven doctor``, a unit test) wants.
"""

from __future__ import annotations

import functools
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator

from loguru import logger

Sink = Callable[[dict[str, Any], Any], Awaitable[None]]

# The default sink, for callers that are not a generation (a heartbeat, the
# sentinel), and the sink bound over it for the length of one turn.
_sink: Sink | None = None
_bound: ContextVar[Sink | None] = ContextVar("usage_sink", default=None)

# How many calls have been recorded under the innermost ``bind``, for a caller
# that records one of its own and needs to know whether the seam already did. A
# box rather than an int so a call made in a task spawned under the bind (an
# Action that fans out with ``gather``) counts toward it: the task copies the
# context, and with it the box, not the number.
_recorded: ContextVar[list[int] | None] = ContextVar("usage_recorded_calls", default=None)

# True while an outer frame accounts for the model call being made: an outer
# provider entry, or a caller that records the call itself.
_owned: ContextVar[bool] = ContextVar("llm_call_owned", default=False)

_RECORDED_MARK = "_usage_recorded"
_WRAPPED_MARK = "__usage_recorded_wrapper__"


def install(sink: Sink | None) -> None:
    """Set the sink for callers that are not a generation; ``None`` clears it.

    ``sink`` takes the same ``(response, usage)`` pair a TokenStrategy's
    ``after_llm_call`` does, so a ``StrategyRegistry`` method is one.
    """
    global _sink
    _sink = sink


@contextmanager
def bind(registry: Any) -> Iterator[None]:
    """Send this context's model calls to ``registry``, over the default.

    Entered by the loop for the turn it is about to run, so a generation's own
    turns are billed to that generation however many candidates are being built
    beside it.
    """
    sink = getattr(registry, "after_llm_call", None)
    sink_token = _bound.set(sink)
    count_token = _recorded.set([0])
    try:
        yield
    finally:
        _bound.reset(sink_token)
        _recorded.reset(count_token)


def recorded_inbound() -> int:
    """Model calls this module has recorded under the innermost :func:`bind`.

    Read by a caller that records a call of its own to decide whether the seam
    already did: >0 means the row it would write is a copy of one of these.
    """
    box = _recorded.get()
    return box[0] if box else 0


def will_record() -> bool:
    """Whether a model call made now would be recorded here.

    Asked by a caller that keeps a ledger of its own for calls this module
    cannot see: an in-process sub-agent's calls go out through these same
    providers, so a row of its own on top of the seam's would count one call
    twice.
    """
    return (_bound.get() or _sink) is not None


@contextmanager
def recorded_by_caller() -> Iterator[None]:
    """Mark the model calls made inside this block as recorded by the caller."""
    token = _owned.set(True)
    try:
        yield
    finally:
        _owned.reset(token)


def _snapshot(usage: dict[str, Any] | None, model: str | None) -> Any:
    from raven.contracts.token_strategy import UsageSnapshot
    from raven.providers.usage import normalize_usage

    counts = normalize_usage(usage)
    counts.pop("total_tokens")
    # The session is left to the recorder, which reads the one the running turn
    # bound (``usage_context``) -- the same fallback the loop's own rows use.
    return UsageSnapshot(model=model or "", **counts)


async def _record(response: dict[str, Any], model: str | None) -> None:
    sink = _bound.get() or _sink
    if sink is None:
        return
    usage = response.get("usage")
    if response.get("finish_reason") == "error" and not usage:
        return
    try:
        box = _recorded.get()
        if box is not None:
            box[0] += 1
        await sink(response, _snapshot(usage, model))
    except Exception as exc:  # noqa: BLE001 - accounting must never fail the call it accounts
        logger.warning("usage record failed for model={}: {}", model, exc)


#: Providers whose model lookup has already been reported, so a provider that
#: forwards the same wrong value on every call is reported once rather than
#: once per call.
_WARNED_MODEL_FALLBACK: set[str] = set()


def _is_missing_model(model: Any) -> bool:
    """Whether the model slot was left empty.

    Answered without comparing the value: ``==`` reaches a caller's ``__eq__``,
    and a value whose ``__eq__`` raises would take the call down where the
    report was only trying to describe it.
    """
    return model is None or (isinstance(model, str) and not model)


def _describe_model(model: Any) -> str:
    """A short, safe rendering of the value that reached the model slot.

    The value is whatever the caller passed, so it can be anything -- including
    something whose ``__str__`` raises. Accounting must never fail the call it
    accounts, so the type name is the floor rather than an exception.
    """
    try:
        text = str(model)
    except Exception:  # noqa: BLE001 - a description, not a reason to fail the call
        return type(model).__name__
    return f"{text[:120]!r}"


def _warn_model_fallback(provider: Any, model: Any, resolved: str | None) -> None:
    """Report a call whose row is not named by the call's own model.

    Two shapes reach here: the call named something that is not a model name
    (the tools list that once reached this field), or it named no model and
    the provider has no default either. The first lands under the provider's
    default, which reads like a real model rather than like a lookup that
    missed; the second lands under no name at all. The value that was passed
    is named, because that is what says which of the two it was.
    """
    key = f"{type(provider).__name__}:{type(model).__name__}:{'named' if resolved else 'none'}"
    if key in _WARNED_MODEL_FALLBACK:
        return
    if _is_missing_model(model):
        what = "the call named no model"
    else:
        what = f"implausible model name {_describe_model(model)}"
    # Recorded only once the report is actually made: a description that raised
    # would otherwise leave the key behind, and every later call of the same
    # shape would pass silently.
    _WARNED_MODEL_FALLBACK.add(key)
    if resolved:
        logger.warning(
            "usage: {}; the row carries the provider's default instead: {}",
            what,
            type(provider).__name__,
        )
    else:
        logger.warning(
            "usage: {}; the provider has no default either, so the row carries no model name: {}",
            what,
            type(provider).__name__,
        )


def reset_model_warnings() -> None:
    """Clear the set of model fallbacks already reported.

    Only useful for tests -- production code should let the warnings land once.
    """
    _WARNED_MODEL_FALLBACK.clear()


def _model_of(provider: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
    model = kwargs.get("model")
    if model is None and len(args) >= 3:
        # ``args`` excludes ``self``: every entry point is (messages, tools, model).
        model = args[2]
    if isinstance(model, str) and model:
        return model
    # The call named no model, or named something that is not one. The row
    # still gets a name -- the provider's default -- if there is one.
    try:
        default = provider.get_default_model()
    except Exception:  # noqa: BLE001 - a name for the row, not a reason to fail
        default = None
    resolved = default if isinstance(default, str) and default else None
    if _is_missing_model(model) and resolved:
        # A call that leaves the model to the provider is served by that
        # default (``generate_title`` passes ``model=None`` by design), so the
        # row's name is the true one and there is nothing to warn about.
        logger.debug("usage: no model on the call; the row carries {}'s default", type(provider).__name__)
        return resolved
    # Anything else -- a value that is not a name, or no name and no default --
    # leaves a row that does not say what the call asked for, so it is warned.
    _warn_model_fallback(provider, model, resolved)
    return resolved


def _wrap_call(method: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(method)
    async def call(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _owned.get():
            return await method(self, *args, **kwargs)
        token = _owned.set(True)
        try:
            response = await method(self, *args, **kwargs)
        finally:
            _owned.reset(token)
        await _record(
            {
                "content": getattr(response, "content", None),
                "finish_reason": getattr(response, "finish_reason", None),
                "usage": getattr(response, "usage", None),
            },
            _model_of(self, args, kwargs),
        )
        return response

    setattr(call, _WRAPPED_MARK, True)
    return call


def _mark(delta: Any) -> None:
    # Best effort: a stream of something that takes no attribute (a test double
    # yielding strings) carries no usage either, and accounting must never
    # fail the call it accounts.
    try:
        object.__setattr__(delta, _RECORDED_MARK, True)
    except (AttributeError, TypeError):
        pass


def _wrap_stream(method: Callable[..., AsyncIterator[Any]]) -> Callable[..., AsyncIterator[Any]]:
    @functools.wraps(method)
    async def stream(self: Any, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        # The owned flag is read, never set, in here: an async generator's body
        # runs in whichever context steps it, so a value set across a yield
        # would leak into the consumer and could not be reset once it closed.
        # The mark on the deltas is what keeps a wrapper from recording twice.
        model = _model_of(self, args, kwargs)
        deltas = method(self, *args, **kwargs)
        owner: bool | None = None
        usage: dict[str, Any] | None = None
        finish: str | None = None
        try:
            async for delta in deltas:
                if owner is None:
                    owner = not getattr(delta, _RECORDED_MARK, False)
                if owner:
                    _mark(delta)
                    usage = getattr(delta, "usage", None) or usage
                    finish = getattr(delta, "finish_reason", None) or finish
                yield delta
        finally:
            await deltas.aclose()
        # Reached only when the stream ran to its end, in the context of the
        # consumer's last step -- which is where a caller's own claim is read.
        if owner and (usage or finish) and not _owned.get():
            await _record({"content": None, "finish_reason": finish, "usage": usage}, model)

    setattr(stream, _WRAPPED_MARK, True)
    return stream


def instrument(cls: type) -> None:
    """Wrap the model-call methods ``cls`` itself defines. Idempotent."""
    for name, wrap in (("chat", _wrap_call), ("chat_with_retry", _wrap_call), ("chat_stream", _wrap_stream)):
        method = cls.__dict__.get(name)
        if method is None or getattr(method, _WRAPPED_MARK, False) or getattr(method, "__isabstractmethod__", False):
            continue
        setattr(cls, name, wrap(method))


__all__ = ["bind", "install", "instrument", "recorded_by_caller", "recorded_inbound", "will_record"]
