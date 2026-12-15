"""Config values that are allowed to change while the process runs.

Most of what a loop reads out of ``config.json`` is settled when it is built: a
provider is constructed, MCP servers are connected, a workspace root is resolved.
Those are expensive or stateful, and re-doing them mid-turn is a different
feature with different risks.

A preference is not like that. "Do not offer me this tool" is a sentence about
the *next* request, and reading it once at startup makes it a sentence about the
next restart -- so a switch on the page changed a file and nothing else, and the
only way to be believed was to quit. This module is the small amount of
machinery that closes that gap, and it is deliberately the only thing in it:

- **one file, compared by content.** A parse happens only when the bytes
  actually changed. Every writer is covered by construction, because what is
  watched is the file rather than any particular writer -- the page, the TUI,
  another process, a hand edit.
- **failures keep the last good answer.** A config being rewritten is briefly
  unparseable, and a torn read must not empty the answer: withholding every tool
  for one turn because a file was mid-write is worse than answering with the
  value from a second ago.

What must NOT be read through here: anything whose change implies work rather
than a different answer. Constructing a provider imports litellm (seconds),
connecting an MCP server touches the network, and moving the workspace root
mid-turn changes what a path means halfway through a tool call. Those keep their
explicit apply paths (``apply_mcp_config``, ``apply_agents``) where the cost is
visible at the call site.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import threading
import weakref
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

from loguru import logger

if TYPE_CHECKING:
    from raven.config.schema import SubagentRuntimeConfig

__all__ = [
    "LiveConfig",
    "hold_for_this_turn",
    "held",
    "context_window_tokens",
    "cron_default_timezone",
    "default_live",
    "default_model",
    "exec_timeout",
    "memory_top_k",
    "personalization_enabled",
    "reasoning_effort",
    "web_providers",
    "max_tool_iterations",
    "disabled_playbook_names",
    "disabled_tool_names",
    "exec_extra_deny_patterns",
    "mcp_server_configs",
    "media_tool_config",
    "permissions_config",
    "routing_profile",
    "subagent_runtime",
    "web_provider_keys",
    "web_search_key",
]


#: The values one unit of work has already read, or None outside such a unit.
#: A ContextVar for the reason the model binding is one: work detached during a
#: turn copies the context, so a sub-agent keeps the values its turn started on.
_HELD: ContextVar[dict[str, Any] | None] = ContextVar("raven_live_held", default=None)
#: Pinned snapshots keyed by resolved config path, so synchronous readers across
#: ``LiveConfig`` instances (e.g. ``self._live_config`` and ``default_live()``) reuse
#: the off-loop read instead of hitting disk on the loop. The scope travels beside
#: each snapshot: copied contexts (such as ``asyncio.gather`` child tasks) share it
#: while active, and it is deactivated when its ``use_snapshot`` exits so a detached
#: task cannot keep a stale pin.
_Snapshot = tuple[dict[str, Any], bool]


@dataclass
class _PinScope:
    owner: asyncio.Task[Any] | None
    active: bool = True


_Pin = tuple[_Snapshot, _PinScope]
_PINNED_BY_PATH: ContextVar[dict[Path, _Pin] | None] = ContextVar("raven_live_pinned_by_path", default=None)


def _pin_owner() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


@dataclass
class _PathState:
    generation: int = 0
    published_generation: int = 0
    published_bytes: bytes | None = None
    failed_read: tuple[int, bytes] | None = None
    snapshot: _Snapshot = field(default_factory=lambda: ({}, False))
    admitted: dict[str, Any] = field(default_factory=dict)


@contextmanager
def hold_for_this_turn(**resolved: Any) -> Iterator[None]:
    """Read each of these values once for the work inside, not once per use.

    Reading live is right for a preference and wrong in the middle of a turn: a
    turn asks several times, sometimes minutes apart -- the iteration cap is
    first read after context assembly, and a subsystem pin is asked for per
    call. Answering those differently splits one piece of work across two
    settings: the new model continues the old one's partial plan, or a cap
    lowered mid-flight stops a request that was already running.

    So a turn holds what it reads, the way it holds its model binding. Values
    passed here are resolved at the boundary, which is what the cap needs: read
    lazily it would still be read after assembly, which is the window the edit
    lands in. Everything else is held at its first read inside.

    Outside a hold -- a caller below ``run_turn``, a background path -- every
    read is live, which is the behaviour that was there before.
    """
    token = _HELD.set(dict(resolved))
    try:
        yield
    finally:
        _HELD.reset(token)


def held(key: str, read: "Callable[[], Any]") -> Any:
    """``read()``, once per hold; every time outside one."""
    values = _HELD.get()
    if values is None:
        return read()
    if key not in values:
        values[key] = read()
    return values[key]


class LiveConfig:
    """One config file, re-parsed only when its bytes change.

    Not a cache with a timeout: a timeout answers staleness with a delay, and the
    question here has an exact answer available for the price of one small read.

    The comparison is the file's bytes, not a ``stat`` fingerprint:
    ``(mtime_ns, size)`` is not a fingerprint of the content, because two writes
    of equal length land on the same pair wherever the clock granularity is
    coarser than the gap between them, and the second one is then invisible for
    good. Reading a config-sized file is cheap next to the LLM call it precedes;
    being wrong about it is not.
    """

    def __init__(self, path: Path | None = None):
        self._path = path
        self._lock = threading.RLock()
        self._states: dict[Path, _PathState] = defaultdict(_PathState)

    def path(self) -> Path:
        """Resolved per read, not captured: the tests and ``raven --config`` move
        it, and a path captured at construction outlives the move."""
        if self._path is not None:
            return Path(os.path.abspath(self._path))
        from raven.config.loader import get_config_path

        return Path(os.path.abspath(get_config_path()))

    def raw(self) -> dict[str, Any]:
        """The file as parsed JSON, re-parsing it only if its bytes changed."""
        return self._current_snapshot(self.path())[0]

    @staticmethod
    def pinned_snapshot(path: Path) -> _Snapshot | None:
        """Return the active pin for a normalized config path without reading disk."""
        pinned = _PINNED_BY_PATH.get()
        entry = pinned.get(path) if pinned is not None else None
        if entry is None:
            return None
        snapshot, scope = entry
        if not scope.active:
            return None
        return snapshot

    def _current_snapshot(self, path: Path) -> _Snapshot:
        return self.pinned_snapshot(path) or self._read_uncached(path)

    async def refresh_async(self) -> tuple[Path, _Snapshot]:
        """Read and parse off the event loop, returning the path and snapshot pair."""
        path = self.path()
        return path, await asyncio.to_thread(self._read_uncached, path)

    def _read_uncached(self, path: Path) -> _Snapshot:
        """Read without consulting the pin; a slow read cannot overwrite a newer publish."""
        with self._lock:
            state = self._states[path]
            state.generation += 1
            generation = state.generation

        try:
            data = path.read_bytes()
        except FileNotFoundError:
            # Absent is a real answer and a stable one: no file, no preferences.
            # Distinguished from a failed parse below, which keeps what it had.
            data = None
        except OSError as exc:
            logger.debug("live config: {} is not readable right now ({})", path, exc)
            with self._lock:
                return state.snapshot

        with self._lock:
            if generation < state.published_generation:
                return state.snapshot
            if state.published_generation and data == state.published_bytes:
                state.published_generation = generation
                return state.snapshot
            if state.failed_read is not None and data == state.failed_read[1]:
                return state.snapshot

        snapshot: _Snapshot
        if data is None:
            snapshot = ({}, True)
        else:
            try:
                parsed = json.loads(data.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001 - a torn read is not worth a turn
                # These exact bytes are remembered so the same broken file is not
                # re-parsed every turn, while the snapshot keeps the last good answer: a
                # config is briefly unparseable every time something rewrites it, and
                # that instant must not change any answer. The write that lands next
                # differs in content, so it is seen.
                logger.debug("live config: {} is not readable right now ({})", path, exc)
                with self._lock:
                    if state.failed_read is None or generation > state.failed_read[0]:
                        state.failed_read = generation, data
                    return state.snapshot
            else:
                snapshot = (parsed, True) if isinstance(parsed, dict) else ({}, False)

        with self._lock:
            if generation > state.published_generation:
                state.published_generation = generation
                state.published_bytes = data
                state.snapshot = snapshot
            return state.snapshot

    @contextmanager
    def use_snapshot(self, path: Path, snapshot: _Snapshot, *, keep: bool = False) -> Iterator[None]:
        """Serve the same snapshot to all readers of ``path`` without re-reading disk.

        Child tasks that inherit the copied context share the pin while this scope
        is active; exiting deactivates it so a detached task cannot keep using it.
        ``keep`` leaves the update in place on exit when this task already owns
        an active pin for ``path``, so a forced refresh changes the surrounding
        scope's snapshot rather than falling back to it at the end of the block.
        """
        owner = _pin_owner()
        existing = _PINNED_BY_PATH.get()
        previous = existing.get(path) if existing is not None else None
        keep_update = keep and previous is not None and previous[1].active and previous[1].owner is owner
        scope = previous[1] if keep_update else _PinScope(owner)
        updated = {**(existing or {}), path: (snapshot, scope)}
        token = _PINNED_BY_PATH.set(updated)
        try:
            yield
        finally:
            if not keep_update:
                scope.active = False
                _PINNED_BY_PATH.reset(token)

    def readable(self) -> bool:
        """Whether :meth:`raw` is an answer: the file parsed as an object, or there is none.

        A file that has not parsed since this reader started, or parsed as
        something other than an object, leaves ``raw`` empty without saying
        anything; a reader that must not mistake that for "no preferences" asks.
        """
        return self._current_snapshot(self.path())[1]

    def get(self, dotted: str, default: Any = None) -> Any:
        """One dotted key, the way the settings surface names them."""
        node: Any = self.raw()
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node


def disabled_playbook_names(live: LiveConfig) -> frozenset[str]:
    """The playbooks the user has switched off, read live.

    One spelling, unlike :func:`disabled_tool_names`: nothing writes this list
    from a settings page, so ``playbooks.disabled`` is the only name it has on
    disk (``config/update.set_playbook_disabled``, ``raven playbook disable``).

    Read here rather than captured at loop start so that switching one off takes
    effect on the next model call instead of the next process. The list is the
    only per-machine playbook state -- playbook.md is the distribution unit and
    carries no switch -- so this is the whole of what disabling can enforce.
    """
    value = live.get("playbooks.disabled")
    if not isinstance(value, list):
        return frozenset()
    return frozenset(str(x) for x in value if isinstance(x, str))


def _admit(live: LiveConfig, slot: str, *, present: bool, value: Any, path: Path | None = None) -> Any:
    """Dispense one reader's answer with last-good memory.

    ``present`` False -- the section left the file -- forgets the memory and
    answers None, which is the callers' constructor-fallback lane. A present
    candidate that failed validation (``value`` None) keeps the last admitted
    answer serving: a rejected edit must not roll a credential back to the
    boot value, and must not revoke what the last valid file granted.
    """
    path = live.path() if path is None else path
    with live._lock:
        admitted = live._states[path].admitted
        if not present:
            admitted.pop(slot, None)
            return None
        if value is None:
            return admitted.get(slot)
        admitted[slot] = value
        return value


def cron_default_timezone(live: LiveConfig) -> str | None:
    """The zone a new cron-expression job captures, keeping the last valid answer.

    An invalid edit must not prevent scheduling or silently move reminders to
    another zone. Without the field the answer is None, and a new job fires on
    the host's local time; existing jobs already hold their own zone and never
    consult this reader.
    """
    from zoneinfo import ZoneInfo

    from raven.config.schema import CronConfig

    raw = live.raw()
    section = raw.get("cron")
    present = "cron" in raw and (
        not isinstance(section, dict) or "defaultTimezone" in section or "default_timezone" in section
    )
    value = None
    if present and isinstance(section, dict):
        candidate = section.get("defaultTimezone", section.get("default_timezone"))
        if candidate is None:
            # Null is the schema's own "unset", not a rejected edit.
            present = False
        else:
            try:
                value = CronConfig.model_validate({"default_timezone": candidate}).default_timezone
                ZoneInfo(value)
            except (ValueError, TypeError, KeyError):
                value = None
    return _admit(live, "cron_default_timezone", present=present, value=value)


def exec_extra_deny_patterns(live: LiveConfig) -> list[str] | None:
    """``tools.exec.extra_deny_patterns`` as the file has it, or None for "no answer".

    None lets the caller keep what it has: no key on disk under either
    spelling (the lane eval harnesses pass patterns through with no file
    behind them), and equally a value the schema rejects -- validated through
    ``ExecToolConfig``, the same door the loader applies, because this list is
    a safety gate and a coerced answer here would *replace* the last valid
    deny rule rather than tighten it.
    """
    for key in ("tools.exec.extraDenyPatterns", "tools.exec.extra_deny_patterns"):
        value = live.get(key)
        if value is None:
            continue
        from raven.config.schema import ExecToolConfig

        try:
            return list(ExecToolConfig.model_validate({"extra_deny_patterns": value}).extra_deny_patterns)
        except Exception:  # noqa: BLE001 - an invalid candidate dispenses no new answer
            return None
    return None


def web_search_key(live: LiveConfig) -> str | None:
    """The Serper key as the file has it, or None for "no answer".

    The file's own section, when present and valid, governs entirely --
    including an empty value, which is how a key gets revoked without a
    restart. None means the file has no ``tools.web.search`` section at all,
    which is the constructor-fallback lane. A section the schema rejects
    (validated through ``WebSearchConfig``) dispenses no new answer: the last
    admitted key keeps serving, so a bad edit can neither roll the credential
    back to the boot value nor revoke what the last valid file granted.
    """
    from raven.config.schema import live_web_search_key

    raw = live.get("tools.web.search")
    if raw is None:
        return _admit(live, "web_search_key", present=False, value=None)
    return _admit(live, "web_search_key", present=True, value=live_web_search_key(raw))


def web_jina_key(live: LiveConfig) -> str | None:
    """The Jina key at the pre-vendor leaf ``tools.web.jinaApiKey``, or None for "no answer".

    :func:`web_search_key`'s twin for the other pre-vendor leaf. The leaf is a
    scalar on ``tools.web`` rather than a section, so "present" is the leaf
    itself being in the file. Same contract otherwise: a present and valid
    leaf governs entirely, including an empty value, and one the schema
    rejects dispenses no new answer.
    """
    from raven.config.schema import live_web_jina_key

    raw = live.get("tools.web")
    if not isinstance(raw, dict) or "jinaApiKey" not in raw:
        return _admit(live, "web_jina_key", present=False, value=None)
    return _admit(live, "web_jina_key", present=True, value=live_web_jina_key(raw))


def web_provider_keys(live: LiveConfig) -> dict[str, str]:
    """Every per-vendor web key the file holds now, keyed by vendor.

    The singular reader answers one vendor a caller already named; a spawn has
    to hand the whole set down, because the sub-agent picks its own vendor.

    A cleared vendor is present with an empty value, not absent: the caller
    merges this over what it booted with, and dropping the empty would restore
    the credential the settings surface just removed. Absent still means "the
    file says nothing about this vendor", which is the only case the boot value
    may answer -- the same distinction the singular reader draws.
    """
    raw = live.get("tools.web.providers")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for vendor in raw:
        # Through the singular reader, which is schema-backed and memoised:
        # the key's spelling belongs to the schema, not to every reader of it.
        value = web_provider_key(live, str(vendor))
        if value is not None:
            out[str(vendor)] = value
    return out


def web_provider_key(live: LiveConfig, vendor: str) -> str | None:
    """One web vendor's key as the file has it, or None for "no answer".

    The canonical half of :func:`web_search_key`: keys live at
    ``tools.web.providers.<vendor>.apiKey`` now, and the pre-vendor leaf that
    function reads is Serper's alone. Same contract otherwise -- a present and
    valid subtree governs entirely, including an empty key, and one the schema
    rejects dispenses no new answer.

    Memoised per vendor, so two vendors' last-good answers cannot overwrite
    each other in the one slot.
    """
    from raven.config.schema import live_web_provider_key

    raw = live.get("tools.web.providers")
    slot = f"web_provider_key:{vendor}"
    if raw is None:
        return _admit(live, slot, present=False, value=None)
    return _admit(live, slot, present=True, value=live_web_provider_key(raw, vendor))


def live_vendor_key(live: LiveConfig, vendor: str, *, boot: str | None) -> str:
    """One web vendor's key as the file has it now, else the value the process booted with.

    Resolved in the order ``WebToolsConfig.vendor_key`` uses: the canonical
    ``tools.web.providers.<vendor>.apiKey`` slot, then the pre-vendor leaf that
    is Serper's (``tools.web.search.apiKey``) or Jina's (``tools.web.jinaApiKey``),
    then the LLM provider key a borrowing vendor shares an account with, then
    ``boot``. A vendor the file names with an empty key is revoked, not
    missed -- except a borrowing vendor, whose own slot is optional and whose
    source is the provider section; a rejected edit to that section keeps the
    last admitted key, and a section resolving to another host lends nothing.
    The boot value serves only when the file says nothing about the vendor at
    all -- no slot of its own, no leaf, and no provider section -- which is the
    lane a harness passes a key through with no file behind it; a ``providers``
    subtree that names other vendors says nothing about this one. A tool that
    reads its key through this on every call sees a key the user sets or
    rotates in the file without a restart -- which is what an error message
    telling them to set one has to be able to promise.
    """
    slot = web_provider_key(live, vendor)
    if slot:
        return slot
    leaf = web_search_key(live) if vendor == "serper" else web_jina_key(live) if vendor == "jina" else None
    if leaf is not None:
        return leaf
    from raven.config.schema import live_borrowed_web_answer

    named, borrowed = live_borrowed_web_answer(vendor, live.get("providers"))
    if named:
        # A borrowing vendor's web slot is optional, so an empty one is the
        # ordinary state rather than the revocation it is for every other vendor.
        # A rejected provider edit keeps the last admitted key, as every other
        # reader here does; the answer itself may still be "" (a section that
        # resolves to another host lends nothing).
        admitted = _admit(live, f"web_borrowed_key:{vendor}", present=True, value=borrowed)
        return "" if admitted is None else str(admitted)
    if slot == "" and _names_vendor(live, vendor):
        return ""
    return boot or ""


def _names_vendor(live: LiveConfig, vendor: str) -> bool:
    """Whether the file's ``tools.web.providers`` subtree has an entry for ``vendor``.

    The schema-backed reader answers an empty key for a vendor the subtree
    does not name (``WebProvidersConfig.key_for``), the same answer it gives
    for one named with an empty key; only the second is a revocation.
    """
    raw = live.get("tools.web.providers")
    return isinstance(raw, dict) and vendor in raw


def media_tool_config(live: LiveConfig, kind: str):
    """``tools.media.<kind>`` as the file has it, resolved the way
    ``Config.effective_media_config`` resolves it, or None for "no answer".

    The resolution itself -- validation and the borrowing rule -- lives in
    ``config.schema`` next to ``effective_media_config``, so the rule is stated
    once and this module never handles a credential field. Only the per-tool
    section (key / base / model / headers, and the image and video sections'
    provider) and the provider it borrows from are live preferences; the
    surrounding wiring (proxy, output directory, workspace restriction) is
    generation state and changes with a swap. None means the file has no
    ``tools.media`` section at all -- the constructor-fallback lane. A candidate
    that fails validation mid-rewrite dispenses no new answer and the last
    admitted slice keeps serving, the slice-level form of the rule ``raw``
    applies to the file.
    """
    from raven.config.schema import live_media_tool_config

    slot = f"media_tool_config:{kind}"
    media = live.get("tools.media")
    if media is None:
        value = _admit(live, slot, present=False, value=None)
    else:
        candidate = (
            live_media_tool_config(media.get(kind), live.get("providers"), kind) if isinstance(media, dict) else None
        )
        value = _admit(live, slot, present=True, value=candidate)
    return resolve_media_selection(value, kind)


def resolve_media_selection(config, kind: str = "image"):
    """Resolve a host-owned selection for both tool availability and execution."""
    source = getattr(config, "selection_config", "")
    if not source:
        return config
    from raven.config.schema import MediaToolConfig, live_media_tool_config

    live = _selection_live(source)
    media = live.get("tools.media")
    if media is None:
        _admit(live, f"media_selection:{kind}", present=False, value=None)
        return MediaToolConfig()
    value = live_media_tool_config(media.get(kind), live.get("providers"), kind) if isinstance(media, dict) else None
    return _admit(live, f"media_selection:{kind}", present=True, value=value) or MediaToolConfig()


@lru_cache(maxsize=1)
def default_live() -> LiveConfig:
    """The shared reader for the default config path.

    One instance, because the byte cache is what makes a live read cheap: a
    fresh ``LiveConfig`` per call has nothing to compare against and parses the
    file every time, which is the cost this module exists to avoid. Callers
    that own a long-lived object of their own (the agent loop) keep theirs;
    this is for the ones that read from a method and have nowhere to put it.

    Safe across a moved config: ``path()`` is resolved per read, and a file
    whose bytes differ from the cached ones is re-parsed by construction.
    """
    return LiveConfig()


@lru_cache(maxsize=32)
def _selection_live(source: str) -> LiveConfig:
    return LiveConfig(Path(source))


def mcp_server_configs(live: LiveConfig) -> dict | None:
    """``tools.mcpServers`` as the file has it, validated, or None for "no answer".

    None -- no section under either spelling, or one that fails validation
    mid-rewrite -- keeps the servers the process already has. An *empty*
    section is a real answer and detaches everything; removing the whole key
    is indistinguishable from never having managed it here, so it
    deliberately changes nothing.
    """
    for key in ("tools.mcpServers", "tools.mcp_servers"):
        raw = live.get(key)
        if isinstance(raw, dict):
            from raven.config.schema import MCPServerConfig
            from raven.utils.plugin_ledger import stamp_catalog_sources

            try:
                raw = stamp_catalog_sources(raw)
                return {str(name): MCPServerConfig.model_validate(cfg) for name, cfg in raw.items()}
            except Exception:  # noqa: BLE001 - a torn read is not worth a reconnect storm
                return None
    return None


def routing_profile(live: LiveConfig) -> str | None:
    """``routing.profile`` as the file has it, or None for "no answer"."""
    value = live.get("routing.profile")
    return value if isinstance(value, str) and value else None


def default_model(live: LiveConfig) -> str | None:
    """``agents.defaults.model`` as the file has it, or None for "no answer"."""
    value = live.get("agents.defaults.model")
    return value if isinstance(value, str) and value else None


def context_window_tokens(live: LiveConfig) -> int | None:
    """``agents.defaults.contextWindowTokens`` as the file has it, or None.

    None means "no override": the model's own window from the rates ladder
    answers instead. Read live, but consumed once per turn rather than per
    read -- see ``AgentLoop._with_live_window``, which is what holds one
    turn's budget still while it runs.

    Both spellings, like :func:`disabled_tool_names`: ``settings.set`` writes
    whichever one the file already uses.
    """
    for key in ("agents.defaults.contextWindowTokens", "agents.defaults.context_window_tokens"):
        value = live.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def max_tool_iterations(live: LiveConfig) -> int | None:
    """``agents.defaults.maxToolIterations`` as the file has it.

    ``None`` is "no answer": keep the cap the loop was built with. ``0`` is the
    file saying it wants no cap at all -- an explicit null reads the same way,
    because a product that writes one means "unbounded", not "unchanged". A
    positive int is the cap.

    A cap is a sentence about the next turn, not work to redo, so it belongs
    here rather than behind a reload. Both spellings, like
    :func:`disabled_tool_names`: ``settings.set`` writes whichever one the file
    already uses.
    """
    absent = object()
    for key in ("agents.defaults.maxToolIterations", "agents.defaults.max_tool_iterations"):
        value = live.get(key, absent)
        if value is absent or isinstance(value, bool):
            continue
        if value is None:
            return 0
        if isinstance(value, int):
            return value if value >= 0 else None
    return None


def reasoning_effort(live: LiveConfig) -> str | None:
    """``agents.defaults.reasoningEffort`` as the file has it, or None.

    Held for a turn like the cap: it rides every model call the turn makes, and
    two calls of one turn at different efforts is the same split the subsystem
    pins were fixed for.

    The provider keeps its own configured default (``GenerationSettings``),
    which is deliberately frozen at construction -- the comment on
    ``ResolvingProvider`` explains why a credentials refresh must not import a
    live ``agents`` section. So the value is sent as an explicit argument
    instead, the way a session's pinned effort already is.
    """
    for key in ("agents.defaults.reasoningEffort", "agents.defaults.reasoning_effort"):
        value = live.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def personalization_enabled(live: LiveConfig) -> bool | None:
    """``agents.defaults.enablePersonalization`` as the file has it, or None."""
    for key in ("agents.defaults.enablePersonalization", "agents.defaults.enable_personalization"):
        value = live.get(key)
        if isinstance(value, bool):
            return value
    return None


def memory_top_k(live: LiveConfig) -> int | None:
    """``memory.memoryTopK`` as the file has it, or None for "no answer"."""
    for key in ("memory.memoryTopK", "memory.memory_top_k"):
        value = live.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def subagent_runtime(live: LiveConfig) -> SubagentRuntimeConfig:
    """``subagents.runtime`` validated, keeping the last valid answer; the defaults without one.

    Read by the host when it launches an agent and on each idle check, so the
    next launch and the next check follow an edit. A rejected edit keeps the
    last admitted answer rather than falling back to the defaults, which would
    switch sharing on or off behind the operator's back.
    """
    from raven.config.schema import SubagentRuntimeConfig

    parent = live.raw().get("subagents")
    # Only a section that left the file, or a null (the schema's own "unset"),
    # brings the defaults back. Anything else in its place -- ``false``, a
    # string, a non-mapping ``subagents`` -- is an edit that failed.
    section = parent.get("runtime") if isinstance(parent, dict) else parent
    present = section is not None
    value = None
    if isinstance(section, dict):
        try:
            value = SubagentRuntimeConfig.model_validate(section)
        except ValueError:
            value = None
    return _admit(live, "subagent_runtime", present=present, value=value) or SubagentRuntimeConfig()


def exec_timeout(live: LiveConfig) -> int | None:
    """``tools.exec.timeout`` as the file has it, or None for "no answer"."""
    # One spelling: ``exec`` and ``timeout`` are the same word either way.
    value = live.get("tools.exec.timeout")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def web_providers(live: LiveConfig) -> tuple[str | None, str | None]:
    """``tools.web.search.provider`` and ``tools.web.fetch.provider``.

    Read where a sub-agent is spawned rather than copied onto the manager at
    build: the two vendors are a preference about the next spawn, and the keys
    beside them (``web_provider_key``) have been read live since they landed.
    """

    def one(*keys: str) -> str | None:
        for key in keys:
            value = live.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    return (
        one("tools.web.search.provider"),
        one("tools.web.fetch.provider"),
    )


def disabled_tool_names(live: LiveConfig) -> frozenset[str]:
    """The operator's off switches, as the tool registry wants them.

    Both spellings, because both are on disk: ``settings.set`` writes
    ``tools.disabledTools`` (the wire name the page uses) and the loader's schema
    reads ``tools.disabled_tools``. A switch that only counts under one of them is
    a switch that works from one surface.
    """
    names: set[str] = set()
    for key in ("tools.disabledTools", "tools.disabled_tools"):
        value = live.get(key)
        if isinstance(value, list):
            names.update(str(x) for x in value if isinstance(x, str))
    return frozenset(names)


def skill_blocklist(live: LiveConfig) -> frozenset[str]:
    """The operator's skill off switches, read on every ask.

    ``settings.set`` writes ``skillForge.blocklist`` and a hand-written config
    may spell the block ``skill_forge``; a switch that only counts under one
    spelling works from one surface.
    """
    from raven.skill_hub.policy import normalize_blocklist

    names: list[str] = []
    for key in ("skillForge.blocklist", "skill_forge.blocklist"):
        value = live.get(key)
        if isinstance(value, list):
            names.extend(str(x) for x in value if isinstance(x, str))
    return normalize_blocklist(names)


def hub_source_on(hub: Any) -> bool:
    """Whether a raw ``hub`` block leaves the conversational source on.

    Validated through the schema, so a hand-written ``0`` / ``"false"`` reads
    the way the loader reads it instead of by Python truthiness. A block the
    loader would refuse answers off, which is the safe direction for a switch
    that stops text leaving the machine. A missing block is not a refusal: it
    reads as the schema default, which is the shared marketplace on.
    """
    from raven.config.raven import HubSourceConfig

    if hub is None:
        return HubSourceConfig().enabled
    if not isinstance(hub, dict):
        return False
    try:
        cfg = HubSourceConfig.model_validate(hub)
    except Exception:  # noqa: BLE001 - a block the loader refuses is not consent
        return False
    return bool(cfg.endpoint) and cfg.enabled


def skill_hub_on(raw: Any) -> bool:
    """Whether a config, as the file writes it, leaves the conversational Skill Hub source on.

    The loader's migrations run first, on a copy. Some of them are never written
    back to the file -- a legacy top-level ``skillRouter`` nested under
    ``skillForge``, the retired ``hub.prefetchBodies`` dropped -- so a file keeps
    those shapes for good, and reading it without them turns off a Hub the
    runtime built from the same bytes.

    Both top-level spellings are accepted, the way the writer resolves them; a
    file carrying both non-null spellings is refused by the loader, so it is off
    here too.
    """
    from raven.config.loader import _migrate_config

    if not isinstance(raw, dict):
        return False
    try:
        data = _migrate_config(copy.deepcopy(raw), pop_extension_keys=False)
    except Exception:  # noqa: BLE001 - a file the loader cannot walk is not consent
        return False
    camel = data.get("skillForge")
    snake = data.get("skill_forge")
    if camel is not None and snake is not None:
        return False
    block = camel if camel is not None else snake
    if not isinstance(block, dict):
        return hub_source_on(None)
    router = block.get("router")
    hub = router.get("hub") if isinstance(router, dict) else None
    return hub_source_on(hub)


_HUB_ANSWERS: "weakref.WeakKeyDictionary[LiveConfig, tuple[dict[str, Any], bool]]" = weakref.WeakKeyDictionary()


def skill_hub_enabled(live: LiveConfig) -> bool:
    """Whether the conversational Skill Hub source may run, read on every ask.

    Read live rather than captured at loop start so switching the source off
    stops the next query, not the next process. The answer is kept per parsed
    file, so the migration in :func:`skill_hub_on` runs once per change of the
    bytes rather than once per search.
    """
    raw = live.raw()
    kept = _HUB_ANSWERS.get(live)
    if kept is not None and kept[0] is raw:
        return kept[1]
    answer = skill_hub_on(raw)
    _HUB_ANSWERS[live] = (raw, answer)
    return answer


def project_skills_on(raw: Any) -> bool:
    """Whether a config, as the file writes it, leaves the project skill source on.

    Mirrors :func:`skill_hub_on`: the loader's migrations run first, on a copy,
    because some of them never reach the file, and both top-level spellings are
    accepted. A shape this reader cannot validate answers off, the way the Hub's
    does -- the source reads files the project carries, and a file the loader
    would refuse is not consent to read them. A ``projectSkills`` node that is
    absent or null was never written and answers the schema default, which is on.
    """
    from raven.config.loader import _migrate_config
    from raven.config.raven import ProjectSkillsConfig

    default = ProjectSkillsConfig().enabled
    if not isinstance(raw, dict):
        return False
    try:
        data = _migrate_config(copy.deepcopy(raw), pop_extension_keys=False)
    except Exception:  # noqa: BLE001 - a file the loader cannot walk is not consent
        return False
    camel = data.get("skillForge")
    snake = data.get("skill_forge")
    if camel is not None and snake is not None:
        return False
    block = camel if camel is not None else snake
    if not isinstance(block, dict):
        return default
    value = block.get("projectSkills")
    if value is None:
        value = block.get("project_skills")
    if value is None:
        return default
    try:
        cfg = ProjectSkillsConfig.model_validate(value)
    except Exception:  # noqa: BLE001 - a block the loader refuses is not consent
        return False
    return cfg.enabled


_PROJECT_ANSWERS: "weakref.WeakKeyDictionary[LiveConfig, tuple[dict[str, Any], bool]]" = weakref.WeakKeyDictionary()


def project_skills_enabled(live: LiveConfig) -> bool:
    """Whether the project skill source may run, read on every ask.

    Read live rather than captured at loop start so switching the source off
    stops the next search, not the next process. The answer is kept per parsed
    file, the way :func:`skill_hub_enabled` keeps the Hub's, so the migration
    runs once per change of the bytes rather than once per search.
    """
    raw = live.raw()
    kept = _PROJECT_ANSWERS.get(live)
    if kept is not None and kept[0] is raw:
        return kept[1]
    answer = project_skills_on(raw)
    _PROJECT_ANSWERS[live] = (raw, answer)
    return answer


def permissions_config(live: LiveConfig) -> "Any":
    """The permission gate's config, read live and validated.

    Validated on every byte change rather than at loop start so that a mode
    switched on a settings surface reads on the next tool call, which is the
    whole point of the gate re-asking.

    A node that does not validate keeps the LAST VALIDATED policy, mirroring
    ``LiveConfig.raw()``'s stance on a torn file -- and for the same security
    reason stated there, one step up: resetting to the schema's defaults would
    drop the user's explicit deny rules, and a default-allow tool a broken
    edit just un-denied is a policy change nobody made. Only a config that has
    never validated in this process answers with the defaults, because there
    is nothing better to keep.
    """
    from raven.config.schema import PermissionsConfig

    path = live.path()
    node = live._current_snapshot(path)[0].get("permissions")
    if not isinstance(node, dict):
        node = {}
    try:
        validated = PermissionsConfig.model_validate(node)
    except Exception as exc:  # noqa: BLE001 - a torn or wrong node keeps the last good policy
        kept = _admit(live, "permissions", present=True, value=None, path=path)
        logger.warning(
            "live config: permissions node is not valid right now ({}); keeping the {} policy",
            exc,
            "last validated" if kept is not None else "default",
        )
        return kept if kept is not None else PermissionsConfig()
    return _admit(live, "permissions", present=True, value=validated, path=path)


def network_permissions_of(raw: dict[str, Any]) -> Any:
    """``permissions.network`` as the loader reads it from ``raw``; raises when it does not validate.

    The loader reads a ``tools.sandbox.allowNet`` that an older build wrote back
    into ``permissions.network`` on every load without writing the file, so the
    same move is made here, on a copy.
    """
    from raven.config.loader import _migrate_sandbox_network
    from raven.config.schema import NetworkPermissions

    permissions = raw.get("permissions", {})
    if not isinstance(permissions, dict):
        raise ValueError("permissions is not an object")
    tools = raw.get("tools")
    sandbox = tools.get("sandbox") if isinstance(tools, dict) else None
    data: dict[str, Any] = {"permissions": dict(permissions)}
    if isinstance(sandbox, dict):
        data["tools"] = {"sandbox": dict(sandbox)}
    _migrate_sandbox_network(data)
    if "network" not in data["permissions"]:
        return NetworkPermissions()
    node = data["permissions"]["network"]
    if node is None:
        # The loader refuses it; read as a missing section it would open the network.
        raise ValueError("permissions.network is null")
    return NetworkPermissions.model_validate(node)


def network_permissions(live: LiveConfig) -> Any:
    """What sandboxes may reach, read live the way the loader reads it.

    A section that does not validate keeps the last validated one, as
    :func:`permissions_config` does. One that has never validated in this
    process closes the network instead of answering the open default: the
    rules it was meant to hold are not known, and the open default is for a
    file that says nothing.
    """
    from raven.config.schema import NetworkPermissions

    path = live.path()
    raw, readable = live._current_snapshot(path)
    try:
        if not readable:
            raise ValueError("the config file has not parsed as an object")
        network = network_permissions_of(raw)
    except Exception as exc:  # noqa: BLE001 - a torn or wrong section keeps the last good one
        kept = _admit(live, "network_permissions", present=True, value=None, path=path)
        logger.warning(
            "live config: permissions.network is not valid right now ({}); keeping the {}",
            exc,
            "last validated set" if kept is not None else "network closed",
        )
        return kept if kept is not None else NetworkPermissions(default="closed")
    return _admit(live, "network_permissions", present=True, value=network, path=path)
