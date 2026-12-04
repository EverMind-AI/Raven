"""``config.get`` / ``config.set`` / ``config.unset`` RPC handlers.

The v0.1 surface exposes only **four hot-changeable** keys; any other write
target raises :class:`ConfigFieldReadonlyError` (-32010). Values are stored
in ``~/.raven/config.json`` using dotted-path nesting (``tui.theme`` →
``{"tui": {"theme": "..."}}``) so that the same file is what ``raven.config.loader`` reads.

Validation
----------

Per-key validators reject:

* ``agent.temperature``: must be a number (int/float) in the closed range
  ``[0.0, 2.0]``.
* ``tui.theme``: must be a non-empty string matching ``[A-Za-z0-9_-]+``.
* ``tui.show_token_usage``: must be a boolean.

Anything else → :class:`ConfigValidationError` (-32011).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.core.config_stack import load_runtime_config
from raven.providers.auth import MissingCredentialsError
from raven.providers.error_hints import provider_error_hint
from raven.providers.factory import make_provider
from raven.providers.wire import stored_model_id
from raven.rpc.errors import (
    ConfigFieldReadonlyError,
    ConfigValidationError,
    InternalError,
    ModelNotAvailableError,
)
from raven.utils.atomic_io import atomic_replace

if TYPE_CHECKING:
    from raven.rpc.dispatcher import Dispatcher
    from raven.rpc.methods.session import AgentLoopFactory


_CONFIG_DIR_NAME = ".raven"
_CONFIG_FILENAME = "config.json"

# Default values returned by config.get when the on-disk config omits the key.
_DEFAULTS: dict[str, Any] = {
    "agent.temperature": 1.0,
    "tui.theme": "default",
    "tui.show_token_usage": True,
    "language": "en",
    # What config.get reports as the default and what config.unset restores,
    # so it has to be the value PermissionsConfig.mode carries.
    "permissions.mode": "smart",
}


# ---------------------------------------------------------------------------
# Per-key validators
# ---------------------------------------------------------------------------


_THEME_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _validate_temperature(value: Any) -> float:
    if isinstance(value, bool):  # bool is a subclass of int — reject upfront
        raise ConfigValidationError(
            "agent.temperature must be a number in [0, 2]",
            data={"field": "agent.temperature", "got": repr(value)},
        )
    if not isinstance(value, (int, float)):
        raise ConfigValidationError(
            "agent.temperature must be a number in [0, 2]",
            data={"field": "agent.temperature", "got": repr(value)},
        )
    if not (0.0 <= float(value) <= 2.0):
        raise ConfigValidationError(
            "agent.temperature out of range [0, 2]",
            data={"field": "agent.temperature", "value": value},
        )
    return float(value)


def _validate_theme(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigValidationError(
            "tui.theme must be a non-empty string",
            data={"field": "tui.theme", "got": repr(value)},
        )
    if not _THEME_NAME_RE.match(value):
        raise ConfigValidationError(
            "tui.theme must match [A-Za-z0-9_-]+",
            data={"field": "tui.theme", "value": value},
        )
    return value


def _validate_show_token_usage(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ConfigValidationError(
            "tui.show_token_usage must be a boolean",
            data={"field": "tui.show_token_usage", "got": repr(value)},
        )
    return value


def _validate_permission_mode(value: Any) -> str:
    if value not in ("ask", "smart", "full"):
        raise ConfigValidationError(
            "permissions.mode must be 'ask', 'smart' or 'full'",
            data={"field": "permissions.mode", "got": repr(value)},
        )
    return value


def _validate_language(value: Any) -> str:
    if value not in ("en", "zh"):
        raise ConfigValidationError(
            "language must be 'en' or 'zh'",
            data={"field": "language", "got": repr(value)},
        )
    return value


def _apply_language(value: Any) -> None:
    """Move the process language with the file.

    The sentences Raven composes itself -- the Skill Hub notice, the embedding
    warning -- are rendered through ``raven.i18n`` from process state, and the
    web picker and the onboarding wizard persist through this method while the
    settings page goes through ``settings.set``. Only the latter moved that
    state, so a page picked into Chinese could still be answered with English
    prose.
    """
    from raven import i18n

    i18n.set_language(str(value))


_VALIDATORS: dict[str, Callable[[Any], Any]] = {
    "agent.temperature": _validate_temperature,
    "tui.theme": _validate_theme,
    "tui.show_token_usage": _validate_show_token_usage,
    # Both clients read this to pick their UI language; it also drives the
    # agent's reply language through the system prompt.
    "language": _validate_language,
    # Read live by the permission gate, so a switch takes effect on the next
    # tool call rather than the next restart.
    "permissions.mode": _validate_permission_mode,
}

# Public: the canonical writable-key set; consumers can iterate to enumerate
# defaults without mutating ``_DEFAULTS`` directly.
CONFIG_WRITABLE_KEYS: tuple[str, ...] = tuple(_VALIDATORS.keys())

# Where each wire key's value lives on disk. The two were the same string, and
# that is how ``agent.temperature`` came to write a top-level ``agent`` key:
# the root config model is ``extra='forbid'``, so the write reported success
# and the next start refused to load -- a setting that bricked the install it
# was meant to tune. The value the runtime actually reads sits at
# ``agents.defaults.temperature`` (resolving_provider reads it) and was never
# being touched. The wire key is the client's contract and is frozen; only the
# right-hand side is this module's business.
_STORAGE_PATHS: dict[str, str] = {
    "agent.temperature": "agents.defaults.temperature",
    "tui.theme": "tui.theme",
    "tui.show_token_usage": "tui.show_token_usage",
    "language": "language",
    "permissions.mode": "permissions.mode",
}


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------


def _config_path() -> Path:
    """The config file this surface reads and writes.

    Asked of the loader rather than rebuilt from ``Path.home()``: the loader is
    where ``--config`` and ``RAVEN_HOME`` are honoured, and building the path
    here ignored both -- so on a non-default home every ``config.set`` wrote
    into the default installation's file, which nothing running was reading.
    It also matters for the load-back check in :func:`_save_config`, which has
    to verify the same file it just wrote.
    """
    from raven.config.loader import get_config_path

    return get_config_path()


def _load_config() -> dict[str, Any]:
    """Load ``config.json`` for a read-modify-write (get/set/_set_model).

    Absent / empty -> ``{}`` (safe to create fresh). A present-but-unparseable
    file raises ConfigValidationError rather than the old empty-dict fallback:
    returning ``{}`` here and then ``_save_config`` would overwrite the user's
    whole config with just the changed key (data loss). The on-disk file is the
    source of truth; downstream loaders read the same file independently.
    """
    from raven.config.loader import ConfigReadError, read_raw_or_raise

    try:
        return read_raw_or_raise(_config_path())
    except ConfigReadError as exc:
        raise ConfigValidationError(str(exc)) from exc


def _save_config(payload: dict[str, Any]) -> None:
    """Write the config, then prove the result still starts -- or put it back.

    A write here decides whether the next launch works at all: the root model
    is ``extra='forbid'``, so one key in the wrong place turns a successful
    ``config.set`` into an install that refuses to boot, with nothing to point
    at but a validation error at startup. Per-value validators cannot catch
    that -- the value was fine, the placement was not.

    So the check is the real one: load the file back through the same
    ``load_config`` the startup path calls, and on failure restore exactly
    what was there (or remove a file we created) and refuse. That way a bad
    key path costs the caller an error message instead of costing the user
    their working install, and it holds for whatever the whitelist grows next
    rather than only for the two keys known to have been wrong.
    """
    from raven.config.loader import load_config

    path = _config_path()
    previous = path.read_text(encoding="utf-8") if path.exists() else None
    # The write and the rollback both go through the locked atomic replace:
    # the load-back check proves the content, the replace makes each swap
    # tear-proof against a concurrent reader.
    atomic_replace(path, json.dumps(payload, indent=2, sort_keys=True))
    try:
        load_config(path)
    except Exception as exc:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            atomic_replace(path, previous)
        raise ConfigValidationError(
            f"refusing this write: the config would no longer load ({exc}). Nothing was changed.",
            data={"reason": str(exc)},
        ) from exc


def _get_nested(payload: dict[str, Any], dotted_key: str) -> Any | None:
    """Return the value at the dotted path, or None if absent."""
    parts = dotted_key.split(".")
    cur: Any = payload
    for part in parts:
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set_nested(payload: dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = dotted_key.split(".")
    cur: dict[str, Any] = payload
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _unset_nested(payload: dict[str, Any], dotted_key: str) -> Any | None:
    """Remove the leaf at the dotted path and prune emptied parents.

    Returns the removed value, or ``None`` when nothing was stored. Pruning
    matters: an override-free file should look override-free, not carry a
    trail of empty tables that reads as configuration.
    """
    parts = dotted_key.split(".")
    trail: list[dict[str, Any]] = []
    cur: Any = payload
    for part in parts[:-1]:
        if not isinstance(cur, dict) or part not in cur:
            return None
        trail.append(cur)
        cur = cur[part]
    if not isinstance(cur, dict) or parts[-1] not in cur:
        return None
    previous = cur.pop(parts[-1])
    for parent, part in zip(reversed(trail), reversed(parts[:-1])):
        if parent[part]:
            break
        del parent[part]
    return previous


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def config_get(params: dict) -> dict:
    """Return values for whitelisted keys.

    Spec §3.6: unknown keys are silently omitted (NOT an error).
    """
    requested_raw = params.get("keys") if isinstance(params, dict) else None
    if requested_raw is None:
        requested: list[str] = list(CONFIG_WRITABLE_KEYS)
    else:
        if not isinstance(requested_raw, list) or not all(isinstance(k, str) for k in requested_raw):
            raise ConfigValidationError(
                "config.get params.keys must be a list[str] if provided",
                data={"field": "keys", "got": repr(requested_raw)},
            )
        requested = requested_raw

    payload = _load_config()
    out: dict[str, Any] = {}
    for key in requested:
        if key not in _VALIDATORS:
            # Unknown / non-whitelisted key — silently omit per spec.
            continue
        value = _get_nested(payload, _STORAGE_PATHS[key])
        out[key] = value if value is not None else _DEFAULTS[key]
    session_id = params.get("session_id") if isinstance(params, dict) else None
    if "permissions.mode" in out and isinstance(session_id, str) and session_id:
        from raven.permissions.session import session_mode

        out["permissions.mode"] = session_mode(session_id) or out["permissions.mode"]
    return {"config": out}


def _session_scope(params: dict, key: str) -> tuple[str | None, bool]:
    """The conversation a scoped write names, and whether the write stays with it.

    Shared by the two keys with a per-conversation reading, ``model`` and
    ``permissions.mode``. With a ``session_id`` the write is scoped to that
    conversation unless ``scope="default"`` says otherwise; without one it moves
    the default a new conversation starts on. ``both`` is the model switch's
    third scope (this conversation and the default); a permission mode has no
    default half to move twice, so it is refused there.
    """
    session_id = params.get("session_id")
    scope = params.get("scope")
    allowed = (None, "session", "default", "both") if key == "model" else (None, "session", "default")
    if scope not in allowed:
        expected = "'session', 'default' or 'both'" if key == "model" else "'session' or 'default'"
        raise ConfigValidationError(
            f"config.set {key} scope must be {expected}",
            data={"field": "scope", "got": repr(scope)},
        )
    has_session = isinstance(session_id, str) and bool(session_id)
    if scope == "session" and not has_session:
        # Never widen a scope the caller narrowed: falling through to the
        # default branch would move every conversation that never switched.
        # The TUI sends a session_id that is null until the first
        # session.create resolves, so this is reachable.
        raise ConfigValidationError(
            f"config.set {key} scope 'session' needs a session_id",
            data={"field": "session_id", "got": repr(session_id)},
        )
    return (session_id if has_session else None), scope != "default" and has_session


async def config_set(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
    ensure_stack: "Callable[[], Awaitable[bool]] | None" = None,
) -> dict:
    """Write a single whitelisted key. Returns ``{applied, previous}``.

    The special key ``"model"`` switches the live agent loop's provider/model
    (returns ``{applied, previous, value}``); see :func:`_set_model`.

    Raises:
        ConfigValidationError (-32011): params shape or value invalid.
        ConfigFieldReadonlyError (-32010): key not in writable whitelist.
    """
    if not isinstance(params, dict):
        raise ConfigValidationError(
            "config.set params must be an object",
            data={"got": type(params).__name__},
        )

    key = params.get("key")
    if not isinstance(key, str) or not key:
        raise ConfigValidationError(
            "config.set params.key is required and must be a non-empty string",
            data={"field": "key", "got": repr(key)},
        )
    if "value" not in params:
        raise ConfigValidationError(
            "config.set params.value is required",
            data={"field": "value"},
        )
    raw_value = params["value"]

    if key == "model":
        out = _set_model(params, raw_value, agent_loop_factory)
        if out.get("needs_restart") and ensure_stack is not None:
            # The write landed on a process that has no loop -- the one state a
            # late assembly can still resolve, and the config it would build
            # from is now on disk. Assembling is not this handler's job: it
            # asks the seam its host supplied, so the wiring stays with
            # whoever owns the stack. What survives is the narrower claim:
            # `needs_restart` now means a rebuild was tried and this process
            # still cannot run a turn.
            del out["needs_restart"]
            if not await ensure_stack():
                out["needs_restart"] = True
        return out

    if key not in _VALIDATORS:
        raise ConfigFieldReadonlyError(
            f"key '{key}' is not in the v0.1 hot-changeable whitelist",
            data={"field": key, "writable": list(CONFIG_WRITABLE_KEYS)},
        )

    validated = _VALIDATORS[key](raw_value)

    if key == "permissions.mode":
        session_id, session_scoped = _session_scope(params, key)
        if session_scoped:
            from raven.permissions.session import set_session_mode

            # Read by the gate on the conversation's next tool call, and kept
            # on the conversation's record so a restart does not undo it; the
            # config file keeps the default a new conversation starts on.
            previous = set_session_mode(session_id or "", validated)
            loop = agent_loop_factory() if agent_loop_factory is not None else None
            if loop is not None:
                _remember_session_permission_mode(loop, session_id or "", validated)
            return {"applied": True, "previous": previous}

    path = _STORAGE_PATHS[key]
    payload = _load_config()
    previous = _get_nested(payload, path)
    _set_nested(payload, path, validated)
    _save_config(payload)
    if key == "language":
        _apply_language(validated)

    return {"applied": True, "previous": previous}


async def config_unset(params: dict) -> dict:
    """Remove a stored override so the default answers again.

    Same whitelist as ``config.set``; ``"model"`` is refused because it is a
    switch with scopes, not a stored override -- switching back is another
    ``config.set``. Returns ``{removed, previous, default}``: ``removed`` is
    False when nothing was stored, which is not an error -- the state the
    caller asked for is the state they have.

    Raises:
        ConfigValidationError (-32011): params shape invalid, or key "model".
        ConfigFieldReadonlyError (-32010): key not in the writable whitelist.
    """
    if not isinstance(params, dict):
        raise ConfigValidationError(
            "config.unset params must be an object",
            data={"got": type(params).__name__},
        )
    key = params.get("key")
    if not isinstance(key, str) or not key:
        raise ConfigValidationError(
            "config.unset params.key is required and must be a non-empty string",
            data={"field": "key", "got": repr(key)},
        )
    if key == "model":
        raise ConfigValidationError(
            "'model' is a switch, not a stored override; switch back with config.set",
            data={"field": "key"},
        )
    if key not in _VALIDATORS:
        raise ConfigFieldReadonlyError(
            f"key '{key}' is not in the v0.1 hot-changeable whitelist",
            data={"field": key, "writable": list(CONFIG_WRITABLE_KEYS)},
        )

    payload = _load_config()
    previous = _unset_nested(payload, _STORAGE_PATHS[key])
    if previous is not None:
        _save_config(payload)
    if key == "language":
        _apply_language(_DEFAULTS[key])
    return {"removed": previous is not None, "previous": previous, "default": _DEFAULTS[key]}


def _provider_status(provider: str) -> Any:
    """What this provider is missing, asked the way every gate asks it.

    Through ``ProvidersConfig`` rather than off the raw payload: the file holds
    camelCase (``apiKey``), a section can carry its credential in more than one
    shape (Gemini's ``apiKeyList``), and a key alone is not always enough
    (Azure needs an address too). ``setup.py`` learned all three the hard way
    and says so; this is the same question, so it is the same call.
    """
    from raven.config.schema import ProvidersConfig
    from raven.providers.auth import credential_status

    providers = _load_config().get("providers")
    section: Any = None
    if isinstance(providers, dict):
        try:
            section = ProvidersConfig.model_validate(providers).get(provider)
        except Exception:
            section = None
    # Asked even with nothing on file: a provider logged in through OAuth keeps
    # its credential in a token file and writes no section at all, and
    # `include_external` is the half of the question that sees it. Returning
    # early on the missing section would refuse exactly those first runs.
    return credential_status(provider, section if section is not None else {}, include_external=True)


def _loop_or_none_on_first_run(
    agent_loop_factory: "AgentLoopFactory | None",
    model: str,
    provider: str,
) -> Any:
    """The live loop, or None when there is not one to build yet.

    The loop is what validates the pair and what gets re-pointed, and it is
    built from the config on disk. On a fresh install that config names no
    model, so the factory refuses for want of a provider -- and the call it
    refuses is the one that would have supplied it. Onboarding and the settings
    page both end there, silently: the key is written, the model choice does
    nothing, and the install cannot be finished from either surface.

    So a refusal for missing credentials is read as "no loop yet" rather than
    as an answer about this request. Nothing is validated in that case, which
    is why the provider named here is put to the credential gate every other
    surface asks (``providers.auth``) before the caller is allowed to persist
    it -- the loop's refusal is about the config's current state, not about
    whether this provider holds a key.
    """
    if agent_loop_factory is None:
        return None
    try:
        return agent_loop_factory()
    except InternalError as exc:
        if (getattr(exc, "data", None) or {}).get("reason") != "missing_credentials":
            raise
        status = _provider_status(provider)
        if not status.ok:
            raise ModelNotAvailableError(
                # The gap itself, named the way the credential gate names it:
                # "cannot build provider for model ..." says that the switch
                # failed, not what is missing.
                status.headline,
                data={
                    "model": model,
                    "provider": provider,
                    "remedy": getattr(exc, "data", {}).get("remedy"),
                    "hint": provider_error_hint(status.category, provider, surface="tui"),
                },
            ) from exc
        return None


def _set_model(
    params: dict,
    raw_value: Any,
    agent_loop_factory: "AgentLoopFactory | None",
) -> dict:
    """Switch the model this session runs on, and/or the default new ones start on.

    Three scopes, because they answer different questions. With a
    ``session_id`` (what the TUI picker and the ACP surface send) the switch is
    scoped to that session: no other session moves, and ``agents.defaults`` is
    left alone so a new session still starts on the configured default. Pass
    ``scope="default"``, or omit ``session_id``, to change that default
    instead; sessions that already switched keep their own model. The web
    composer's chip sends ``scope="both"``: the asking conversation and the
    default move together in one write, so a client never has to roll back half
    of a pick. Without a ``session_id`` there is no conversation to bind and
    ``both`` writes only the default, which is what the session minted from a
    draft reads.

    Either way the provider is built before anything is persisted or applied,
    so a rebuild failure aborts with the on-disk model untouched.

    A switch during a turn is not refused. The running turn holds the binding
    it started on for its whole tree, so the new model takes effect on the
    session's next turn -- which is what a user asking mid-answer means.
    """
    if not isinstance(raw_value, str) or not raw_value:
        raise ConfigValidationError(
            "config.set model value must be a non-empty string",
            data={"field": "value", "got": repr(raw_value)},
        )
    new_provider = params.get("provider")
    if new_provider is not None and not isinstance(new_provider, str):
        raise ConfigValidationError(
            "config.set model provider must be a string",
            data={"field": "provider", "got": repr(new_provider)},
        )
    # Required, not derived. A model id does not name whose credential serves
    # it -- `openrouter` serving `anthropic/claude-haiku-4-5` and `anthropic`
    # serving `claude-haiku-4-5` are both real and bill different accounts --
    # and a prefix is LiteLLM routing syntax rather than evidence about a key.
    # The picker sends one, `/model` refuses without one, and this is the same
    # rule at the boundary where it can actually be enforced.
    if not new_provider:
        raise ConfigValidationError(
            f"config.set model needs a provider: {raw_value!r} does not name whose credential serves it",
            data={"field": "provider", "model": raw_value},
        )

    # Stored the way every other surface stores it -- naming its provider -- so
    # the three cannot disagree about what was chosen. A hand-typed bare id used
    # to be written raw here while the wizard qualified the same input, which is
    # the spelling drift the storage rule exists to end.
    raw_value = stored_model_id(new_provider, raw_value)

    session_id, session_scoped = _session_scope(params, "model")
    both = params.get("scope") == "both"
    has_session = session_id is not None
    scope_name = "both" if both else ("session" if session_scoped else "default")

    loop = _loop_or_none_on_first_run(agent_loop_factory, raw_value, new_provider)
    binding = None
    if loop is not None:
        runtime = load_runtime_config(None, None)
        runtime.agents.defaults.model = raw_value
        if new_provider is not None:
            runtime.agents.defaults.provider = new_provider
        try:
            binding = _build_binding(loop, runtime, raw_value, new_provider)
        except MissingCredentialsError as exc:
            # Carried through as the sentence the user needs. `typer.Exit`
            # subclasses RuntimeError, so this used to land in the branch below
            # and `str(exc)` was the exit code -- the picker said
            # `cannot build provider ... error: "1"`.
            raise ModelNotAvailableError(
                exc.summary_headline,
                data={
                    "model": raw_value,
                    "provider": exc.provider,
                    "remedy": exc.remedy,
                    "hint": provider_error_hint(exc.category, exc.provider, surface="tui"),
                },
            ) from exc
        except (SystemExit, RuntimeError, ValueError) as exc:
            raise ModelNotAvailableError(
                f"cannot build provider for model {raw_value!r}",
                data={"model": raw_value, "error": str(exc)},
            ) from exc

    if session_scoped and not both:
        if loop is None:
            # Nothing was built, so nothing was validated -- do not report a
            # switch that did not happen. The reason is the one the default
            # scope reports too, and it belongs here for the same cause: a
            # refusal resolves, so a caller watching only for a raise hears
            # nothing at all. A pick staged on a draft goes through this branch
            # on a first run, and used to end as a chip showing a model the
            # session does not have.
            # Not `needs_restart`: that flag means the write landed and a
            # restart applies it, and nothing landed here. A session binding
            # has no loop to live on, and persisting the pick as the default
            # instead would widen a choice made for one conversation. The
            # refusal is what the caller gets, and it is the caller's job to
            # say it -- a refusal resolves, so watching only for a raise
            # leaves a chip on a model the session does not have.
            return {"applied": False, "previous": None, "value": raw_value, "scope": "session"}
        previous = loop.session_model(session_id)
        loop.set_session_binding(session_id, binding)
        _remember_session_model(loop, session_id, raw_value, new_provider)
        return {
            "applied": True,
            "previous": previous,
            "value": raw_value,
            "scope": "session",
            "session_id": session_id,
            "applies_to_session": True,
        }

    if both and session_scoped and loop is None:
        # Nothing can bind the asking conversation, and writing only the
        # default would leave half the pick in force behind a refusal the
        # caller has to report. Refused as a whole.
        return {"applied": False, "previous": None, "value": raw_value, "scope": "both"}

    previous_session = None
    if both and session_scoped:
        previous_session = loop.session_model(session_id)

    # A default-scoped switch still moves the asking conversation when that
    # conversation never chose a model of its own, because it reads the
    # default. Answered here rather than inferred from the scope: the client
    # cannot see which sessions have their own binding.
    follows_default = None
    if loop is not None and has_session and not both:
        has_own = getattr(loop, "has_session_binding", None)
        if callable(has_own):
            follows_default = not has_own(session_id)

    payload = _load_config()
    previous = _get_nested(payload, "agents.defaults.model")
    _set_nested(payload, "agents.defaults.model", raw_value)
    if new_provider is not None:
        _set_nested(payload, "agents.defaults.provider", new_provider)
    _save_config(payload)

    if both and session_scoped:
        # The conversation half lands after the file write, the only step here
        # that can fail on its own; the bindings below follow a write that
        # already succeeded.
        loop.set_session_binding(session_id, binding)
        _remember_session_model(loop, session_id, raw_value, new_provider)

    if loop is not None:
        # Not a two-attribute assignment: the subagent manager, the context
        # engine and the consolidator each hold a fallback for work that runs
        # outside a turn, and this is what re-points them.
        loop.set_default_binding(binding)
        from raven.rpc.methods.console import everos_follows_main_model

        everos_follows_main_model(agent_loop_factory)

    out = {
        "applied": True,
        "previous": previous_session if both and session_scoped else previous,
        "value": raw_value,
        "scope": scope_name,
        "applies_to_session": True if both and session_scoped else follows_default,
    }
    if both and session_scoped:
        out["session_id"] = session_id
    if loop is None and agent_loop_factory is not None:
        # The write landed; the process serving it did not gain a loop. This
        # gateway built without one -- that is why nothing validated the pair --
        # and the wiring a turn needs (the scheduler above all) is put together
        # once, at stack build. So the config is right and this process still
        # cannot run a turn on it. Said in the reply rather than left for the
        # caller to discover on the next send, which is where a first run used
        # to end up without a word.
        out["needs_restart"] = True
    return out


def _remember_session_model(loop: Any, session_key: str, model: str, provider_name: str | None) -> None:
    """Persist the choice on the session, so a restart does not undo it.

    Stored on the session record rather than in ``agents.defaults``: it is
    this conversation's model, and a new conversation must still start on the
    configured default.

    Written in memory unconditionally, saved only for a session that already
    has a file. ``session.create`` is lazy -- it mints a key and writes
    nothing until the session's first real save -- so saving here would
    manufacture a record with zero messages for anyone who runs ``/model``
    before saying anything, and ``/sessions list`` would grow an untitled row
    per switch. The choice still reaches disk: it rides the session's first
    real save. ``session.title`` guards the identical case the same way.
    """
    sessions = getattr(loop, "sessions", None)
    if sessions is None:
        return
    try:
        patch: dict[str, Any] = {"model": model}
        if provider_name:
            patch["provider"] = provider_name
        sessions.get_or_create(session_key).metadata.update(patch)
        # The patch is a no-op for a session with no transcript yet, which is
        # the lazy case this helper already answered by not saving.
        sessions.append_metadata_patch(session_key, patch)
    except Exception:
        logger.warning("could not persist the model on session {!r}", session_key)


def _remember_session_permission_mode(loop: Any, session_key: str, mode: str) -> None:
    """Persist the conversation's mode on its record, under the same rule as its model:
    written in memory unconditionally, saved only for a session that already has a file."""
    sessions = getattr(loop, "sessions", None)
    if sessions is None:
        return
    try:
        sessions.get_or_create(session_key).metadata["permissions_mode"] = mode
        sessions.append_metadata_patch(session_key, {"permissions_mode": mode})
    except Exception:
        logger.warning("could not persist the permission mode on session {!r}", session_key)


def _build_binding(loop: Any, runtime: Any, model: str, provider_name: str | None) -> Any:
    """One provider per (vendor, model), reused across sessions and switches.

    Building one imports LiteLLM and writes vendor env vars, so a session
    flipping between two models must not pay for it twice. The pool is the
    loop's; without one (an older wiring, a test) fall back to building
    directly.
    """
    from raven.providers.binding import ModelBinding

    pool = getattr(loop, "provider_pool", None)
    if pool is not None:
        return pool.bind(model, provider_name)
    return ModelBinding(make_provider(runtime), model)


def register_config_methods(
    dispatcher: "Dispatcher",
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
    ensure_stack: "Callable[[], Awaitable[bool]] | None" = None,
) -> None:
    """Register ``config.get`` / ``config.set`` / ``config.unset`` on a dispatcher instance."""

    async def _set(params: dict) -> dict:
        return await config_set(params, agent_loop_factory=agent_loop_factory, ensure_stack=ensure_stack)

    dispatcher.register("config.get", config_get)
    dispatcher.register("config.set", _set)
    dispatcher.register("config.unset", config_unset)


__all__ = [
    "config_get",
    "config_set",
    "config_unset",
    "register_config_methods",
    "CONFIG_WRITABLE_KEYS",
]
