"""session.* RPC handlers (lifecycle + management).

``session.create`` mints a fresh ``tui:<chat_id>`` key on every call (lazy —
no file is written until the session's first save). ``session.resume`` loads
the stored transcript from disk for a known ``session_id`` and falls back to a
fresh-minted key with empty messages for an unknown or absent id.
``session.close`` flushes any unpersisted messages of the named session.
``session.list`` returns tui-channel sessions sorted by updated_at desc.
``session.delete`` removes a session file and invalidates the cache.
``session.most_recent`` wraps find_most_recent_chat_id("tui").
``session.title`` sets or gets the title field in session metadata (lazy —
title persists on the next save that writes metadata).
``session.archive`` hides or restores a session through persisted metadata.

Wire shape for session.create/resume: the ``info`` field is the init bundle
consumed by ``ui-tui/src/components/branding.tsx`` (SessionPanel). Requires
``info.skills`` / ``info.tools`` / ``info.model`` — Object.entries(info.skills)
on line 138 will throw if these are missing.

``agent_loop=None`` graceful fallback: empty tools/skills, zero usage,
``lazy=True``. Mirrors ``turn.py``'s factory-exception guard.

Known divergence: ``system.hello`` still advertises ``default_session_key``
``tui:default`` and the ui-tui turn path still hardcodes it.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext, suppress
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable

from loguru import logger
from pydantic import ValidationError

from raven.agent import session_effort
from raven.agent.task_board.board import board_to_dict, drop_turns
from raven.agent.task_board.dispatches import dag_run_id_of, spawn_task_id_of
from raven.agent.task_board.service import remove_unheard, reset_for
from raven.agent.task_board.store import copy_board, load_board, save_board
from raven.config.loader import drain_migration_notices, load_config, raven_home
from raven.config.raven import SessionsConfig, load_raven_config
from raven.config.schema import REASONING_EFFORTS
from raven.providers import effort_levels
from raven.providers.binding import use_binding
from raven.providers.overlay import declared_for
from raven.providers.rates import resolve_context_window
from raven.providers.usage import reported_cost, token_count
from raven.rpc.errors import (
    ConfigValidationError,
    InvalidParamsError,
    SessionNotFoundError,
    SessionTitleTooLongError,
    TurnInProgressError,
)
from raven.rpc.methods import turn as turn_module
from raven.rpc.methods.system import _raven_version
from raven.rpc.models import SessionResumeParams
from raven.session.export import default_export_path, write_transcript
from raven.session.manager import Session, SessionWriterConflictError, TailView, new_chat_id
from raven.session.refs import tool_result_view
from raven.session.resolve import manager_for
from raven.session.search import search_sessions
from raven.session.title import TITLE_STORAGE_MAX, collapse_to_line
from raven.token_wise.usage_tracker import read_usage_rows, row_root
from raven.trajectory import imported
from raven.trajectory import index as trajectory_index
from raven.updates.update_notice import update_notice
from raven.utils.tokens import estimate_prompt_tokens

if TYPE_CHECKING:
    from raven.agent.loop.main import AgentLoop
    from raven.config.schema import Config
    from raven.rpc.dispatcher import Dispatcher


AgentLoopFactory = Callable[[], "AgentLoop | None"]


# Cache the package version once at module load — importlib.metadata.version
# walks site-packages dist-info on every call. system._raven_version()
# already guards PackageNotFoundError for source-checkout environments.
_RAVEN_VERSION = _raven_version()


def _task_board(agent_loop: Any) -> Any:
    """The host's task board service, when the loop up is one that keeps a board."""
    return getattr(agent_loop, "task_board", None) if agent_loop is not None else None


def _safe_invoke_factory(
    factory: "AgentLoopFactory | None",
) -> "AgentLoop | None":
    """Invoke ``factory()`` with the same try/except guard ``turn.py`` uses.

    Boot races, transient construction failures, or any other factory-raises
    path must degrade to ``agent_loop=None`` (lazy bundle) rather than crash
    the banner. Mirrors ``turn.py::turn_send`` lines 103-109.
    """
    if factory is None:
        return None
    try:
        return factory()
    except Exception:
        logger.exception("session.*: agent_loop_factory raised")
        return None


@contextmanager
def _cut_rolled_back_on_conflict(session: Any) -> Iterator[None]:
    """Put the in-memory copy back when the transcript refuses a cut.

    ``clear`` and ``undo_last_turn`` change the copy before the save that makes
    the cut real. A save that loses the transcript to another writer raises, and
    the copy would otherwise keep a cut the file never took: every later save of
    it is refused, and a reader of the live copy reads a session the file does
    not hold. The conflict is re-raised after the restore, so the caller sees it.
    """
    before = (
        session.messages,
        session.last_consolidated,
        dict(session.metadata),
        session.truncations,
        session.log_id,
        session.log_generation,
        session.log_started_at,
        session.updated_at,
        session._persisted_count,
        session._persisted_truncations,
    )
    try:
        yield
    except SessionWriterConflictError:
        (
            session.messages,
            session.last_consolidated,
            metadata,
            session.truncations,
            session.log_id,
            session.log_generation,
            session.log_started_at,
            session.updated_at,
            session._persisted_count,
            session._persisted_truncations,
        ) = before
        session.metadata = metadata
        raise


def _enumerate_tools(agent_loop: "AgentLoop | None") -> dict[str, list[str]]:
    """Banner ``info.tools`` subfield — single ``"builtin"`` bucket per handoff §3.4."""
    if agent_loop is None:
        return {}
    return {"builtin": sorted(agent_loop.tools.tool_names)}


def _enumerate_skills(agent_loop: "AgentLoop | None") -> dict[str, list[str]]:
    """Banner ``info.skills`` subfield — group by ``source``.

    ``LocalSkillCatalog.list_skills(filter_unavailable=True)`` returns the
    legacy drop-in shape ``list[dict[str, str]]`` (``{name, path, source}``),
    not :class:`SkillMeta` instances.
    """
    if agent_loop is None:
        return {}
    skills = agent_loop.context.skills.list_skills(filter_unavailable=True)
    grouped: dict[str, list[str]] = {}
    for skill in skills:
        grouped.setdefault(skill["source"], []).append(skill["name"])
    return {source: sorted(names) for source, names in grouped.items()}


async def _baseline_usage(
    agent_loop: "AgentLoop | None",
    config: "Config",
    model: str | None = None,
) -> dict[str, Any]:
    """Banner ``info.usage`` subfield — boot baseline (no turn has run yet).

    All counters are zero at session.create: a fresh session_key carries no
    prior LLM calls. Each turn's ``message.complete`` event updates them
    post-turn. ``context_max`` follows the same ladder ``AgentLoop`` uses: a
    pinned ``context_window_tokens`` wins outright; otherwise the model's real
    window (live from the provider table when LiteLLM lags, e.g. OpenRouter),
    or 0 when neither is known — the UI's empty state, not a borrowed number.
    Usage starts at zero for a fresh session by design. Resume reuses the
    zero baseline; counters refresh on the next turn.

    Cost is the exception: on a subscription there is no per-token figure, so the
    banner says so rather than opening at $0.00. Zero here read as free until the
    first turn replaced it, which is the answer this session will never have.

    ``resolve_context_window`` defaults to ``allow_fetch=True``, so a cold
    OpenRouter model can reach for a synchronous 10s HTTP call; this handler
    runs on the event loop (an RPC method), so that call is pushed to a
    thread rather than blocking every other session in flight.

    ``model`` is whose window this is, and a caller that has a session passes
    that session's own (:func:`_session_model`): a percentage is only a
    percentage of the window the model being reported actually has. Read off
    the default binding instead, a session switched from a 100k model to a 200k
    one was reported on the model it switched to and measured against the
    window it left. Omitted -- a session being created, which has not switched
    anything yet -- the loop's own binding stands, as it always did.
    """
    from raven.providers.rates import is_plan_billed

    model = model or getattr(agent_loop, "model", None)
    configured = config.agents.defaults.context_window_tokens
    if configured:
        context_max = configured
    elif model:
        context_max = await asyncio.to_thread(resolve_context_window, model) or 0
    else:
        context_max = 0
    return {
        "input": 0,
        "output": 0,
        "cost_usd": None if model and is_plan_billed(str(model)) else 0.0,
        "calls": 0,
        "context_max": context_max,
        "context_used": 0,
        "context_percent": 0,
    }


def _session_cwd(agent_loop: "AgentLoop | None", session_key: str | None) -> str:
    """Where this session's turns actually run.

    The resolver's answer, not one of its three inputs. ``WorkdirResolver``
    reads ``explicit_workdir or persisted override or policy default``, and the
    gateway builds it with ``PER_CHANNEL`` -- so a ``tui:`` session with nothing
    pinned does not run in the launch directory at all, and a run started with
    ``-w`` outranks whatever that session has stored. Reading the metadata alone
    got two of those three wrong.

    This is the value the page shortens every path it shows against, and it is
    how the file panel used to root itself (``console._workspace_root``).
    ``os.getcwd()`` stays the answer for a caller with no loop to ask.
    """
    peek = getattr(agent_loop, "peek_session_workdir", None) if agent_loop is not None else None
    if peek is not None and session_key:
        with suppress(ValueError):
            return str(peek(session_key))
    return os.getcwd()


async def _warm_workdir(agent_loop: "AgentLoop | None", session_key: str) -> None:
    """Start the shadow-repo staging for the directory this session opens on.

    As the session opens rather than inside its first command, which would
    otherwise hash a large tree before it could run (``ExecTool.warm``).
    Returns at once, and never fails the open.
    """
    if agent_loop is None:
        return
    try:
        warm = getattr(agent_loop.tools.get("exec"), "warm", None)
        if warm is None:
            return
        target = agent_loop.peek_session_workdir(session_key)
        if target.is_dir():
            await warm(target)
    except Exception as exc:  # noqa: BLE001 -- a warm-up never breaks a session open
        logger.debug("session: warm-up for {} failed: {}", session_key, exc)


def _session_model(agent_loop: "AgentLoop | None", config: "Config", session_key: str | None) -> str:
    """The model a session runs on: its own when it has one, else the default.

    A session that switched models has its own, and reporting the default would
    show every other session's user the wrong model. With no ``session_key`` (a
    session being created) the default is the right answer, because that is what
    a new session starts on.
    """
    model_id = config.agents.defaults.model
    if session_key and agent_loop is not None:
        session_model = getattr(agent_loop, "session_model", None)
        if callable(session_model):
            model_id = session_model(session_key)
    return model_id


async def _default_session_info(
    agent_loop: "AgentLoop | None",
    config: "Config",
    session_key: str | None = None,
) -> dict[str, Any]:
    """Build the init bundle returned by ``session.create`` / ``session.resume``.

    ``agent_loop=None`` triggers graceful fallback (``tools={}``, ``skills={}``,
    zero usage, ``lazy=True``); version is always real (cached at module load).

    The model reported is the one this session runs on, not the configured
    default: see :func:`_session_model`.
    """
    model_id = _session_model(agent_loop, config, session_key)
    # Only for a session that exists: created, this bundle reports the
    # configured default while the turn will run on the loop's binding, and
    # sizing the window off the report would be a second change to a path this
    # is not about.
    usage = await _baseline_usage(agent_loop, config, model_id if session_key else None)
    info: dict[str, Any] = {
        "model": model_id,
        "model_id": model_id,
        "provider": config.agents.defaults.provider,
        "context_window": usage["context_max"],
        "lazy": agent_loop is None,
        "skills": _enumerate_skills(agent_loop),
        "tools": _enumerate_tools(agent_loop),
        "usage": usage,
        "version": _RAVEN_VERSION,
        "cwd": _session_cwd(agent_loop, session_key),
        # What this session may search, as it was left. Empty for a session
        # that has not been created yet -- the bundle is built before the
        # create writes one, and the create fills it in below.
        "knowledge_bases": list(_read_knowledge(agent_loop, config, session_key)),
        "mcp_servers": [],
        # Which of a multi-endpoint provider's endpoints this session is on.
        # None for every single-endpoint provider -- there is one address and it
        # carries no label worth showing.
        "endpoint": getattr(getattr(agent_loop, "provider", None), "active_endpoint_label", None),
        # A page that reloads onto a session whose turn is still running has no
        # other way to learn it: the turn's own events went to the socket this
        # page did not have. Without it the reader gets an idle composer over a
        # conversation that is answering, and a send that is refused as -32003.
        # Answering rather than busy: a cron or channel turn never passed
        # through turn.send's bookkeeping, and it is as much in flight as a
        # typed one.
        "running": bool(session_key) and turn_module.is_session_answering(session_key),
        # What this session's own calls think at, for the status bar beside the
        # model: its own pick, else what it would run at without one.
        "reasoning_effort": _effort_in_force(agent_loop, config, session_key, model_id),
    }

    # Nudge the status bar to run `raven upgrade` when the cached latest release
    # is newer. Reading the cache is pure/fast; the cache is refreshed once per
    # launch from the `raven tui` entrypoint (see cli/tui_commands.py), so a
    # freshly published release shows up on the next launch.
    notice = update_notice(_RAVEN_VERSION)
    if notice is not None:
        info["update_available"], info["update_command"] = notice

    # Anything a config migration changed on the user's behalf while this
    # backend booted. The CLI prints these itself; a TUI/served-page user never
    # sees that terminal, so the first session of the launch carries them into
    # the transcript instead. Drained, so a later resume does not repeat them.
    migrated = drain_migration_notices()
    if migrated:
        info["config_notices"] = migrated

    return info


def _delivered_file(item: dict[str, Any], on_disk: bool) -> dict[str, Any]:
    """One delivered file as the transcript draws it: whether it is still there, and how to fetch it.

    Off this machine's own conversations (``on_disk`` false) the record names a
    file on whatever machine wrote it, and a path or download token that happens
    to resolve here belongs to something else: such a file is always missing,
    and no token travels with it.
    """
    if on_disk:
        return {**item, "missing": not os.path.isfile(str(item.get("path") or ""))}
    gone = {**item, "missing": True}
    if "download_path" in gone:
        gone["download_path"] = ""
    return gone


def _map_to_wire(
    messages: list[dict[str, Any]], session_key: str, *, deliveries_on_disk: bool = True
) -> list[dict[str, Any]]:
    """Map stored session messages to the GatewayTranscriptMessage wire shape.

    The TS side (``gatewayTypes.ts``) expects ``{role, text?, context?, name?}``.
    Stored messages carry ``content`` (not ``text``) so we rename the field.
    All well-formed stored messages are included (N stored → N wire) — no
    consolidation filter; non-dict or roleless entries are skipped with a
    warning so one corrupt line never bricks resume for the whole session.
    Multimodal user messages store LIST content (text/image blocks); the
    ``text`` fields of ``type == "text"`` blocks are joined and non-text
    blocks dropped. role="tool" entries pass through with name/context; known
    degradation: the TS renderer collapses them into a generic tool trail line
    attached to the next assistant message.

    Beyond that shape, three stored fields ride along so a resumed transcript
    can be drawn with the same detail as a live one (the GUI restores thought
    folds, per-call targets and answer times from them; clients that do not
    read them are unaffected):

    * ``reasoning_content`` — the assistant's thought for that message;
    * ``tool_calls`` — flattened to ``[{id, name, arguments}]``, matched to a
      later ``role="tool"`` entry through its ``tool_call_id``. The provider
      shape is rebuilt rather than forwarded so a live-cache message holding
      provider objects still serialises;
    * ``timestamp`` — the stored ISO wall clock;
    * ``diff`` — a file tool's unified diff of the change it made, on its
      ``role="tool"`` entry. The one record with real line numbers, which the
      arguments alone can never reconstruct.
    * ``file_removed`` — the files that call made vanish, as ``{path, del}``.
      Nothing else records a deletion: the arguments of the command that did it
      are a string, and the file it names is gone by the time anyone looks.
    * ``file_written`` — the files a command left behind, as
      ``{path, created, size, lines}``, with ``added`` / ``removed`` / ``diff``
      where the change could be measured. The other half of the same silence: a
      command reports its output, never the files it wrote.
    * ``reasoning_ms`` / ``duration_ms`` — how long the thought on that
      assistant entry took, and how long the call that ``role="tool"`` entry
      answers ran. Absent on anything written before they were recorded, and
      absent means unknown: a client must draw the bare header rather than a
      zero, which would claim the turn thought for no time at all.
    * ``mid_turn`` — set on a user entry the runtime merged into a turn that was
      already running, so a reload draws it inside that turn rather than opening
      a new one around it.
    * ``silent`` — set on an assistant entry that is the model's silence marker,
      so a reload draws one muted line rather than the marker as an answer.
    * ``replied_via_tool`` — set on the last assistant entry with text or tool
      calls of a turn the message tool answered, so a reader can tell such a turn
      from a Silent Turn.

    ``deliveries_on_disk`` is false for a transcript recorded on another
    machine (an Imported Session): its delivered files are drawn as
    missing whatever this machine has at their paths (``_delivered_file``).

    A ``role="tool"`` entry's ``text`` is cut to ``TOOL_RESULT_VIEW_MAX_CHARS``
    (:func:`~raven.session.refs.tool_result_view`); what is stored is left whole.
    """
    out = []
    for m in messages:
        if not isinstance(m, dict) or "role" not in m:
            logger.warning("session.resume: skipping malformed stored message in {}", session_key)
            continue
        entry: dict[str, Any] = {"role": m["role"]}
        content = m.get("content", "")
        if isinstance(content, list):
            entry["text"] = " ".join(
                blk.get("text", "") for blk in content if isinstance(blk, dict) and blk.get("type") == "text"
            )
        elif isinstance(content, str):
            entry["text"] = content
        elif content is not None:
            entry["text"] = str(content)
        if m["role"] == "tool" and isinstance(entry.get("text"), str):
            entry["text"] = tool_result_view(entry["text"])
        for extra_key in (
            "context",
            "name",
            "tool_call_id",
            "timestamp",
            "diff",
            "file_removed",
            "file_written",
            "turn_ended",
            "notice",
            "origin",
            "delegated",
            "mid_turn",
            "silent",
            "replied_via_tool",
            "reasoning_ms",
            "duration_ms",
            "metadata",
        ):
            if extra_key in m:
                entry[extra_key] = m[extra_key]
        metadata = entry.get("metadata")
        if isinstance(metadata, dict):
            delivery = metadata.get("raven_delivery")
            if isinstance(delivery, dict) and isinstance(delivery.get("files"), list):
                entry["metadata"] = {
                    **metadata,
                    "raven_delivery": {
                        **delivery,
                        "files": [
                            _delivered_file(item, deliveries_on_disk) if isinstance(item, dict) else item
                            for item in delivery["files"]
                        ],
                    },
                }
        if m.get("name") == "run_subagent_dag" and isinstance(content, str):
            # Derived here rather than stored, so every session already on disk gains
            # the link; the receipt reader is shared with the task board.
            if run_id := dag_run_id_of(content):
                entry["dag_run_id"] = run_id
        if m.get("name") == "spawn" and isinstance(content, str):
            # The label between the brackets is model-authored text and can
            # itself contain a "started (id: ...)" shape; the manager's own
            # suffix is the last one in the sentence it wrote, so the last
            # match is the task id.
            if task_id := spawn_task_id_of(content):
                entry["spawn_task_id"] = task_id
        reasoning = m.get("reasoning_content")
        if isinstance(reasoning, str) and reasoning.strip():
            entry["reasoning_content"] = reasoning
        calls = _wire_tool_calls(m.get("tool_calls"))
        if calls:
            entry["tool_calls"] = calls
        out.append(entry)
    return out


def _wire_tool_calls(raw: Any) -> list[dict[str, str]]:
    """Flatten stored ``tool_calls`` to the ``[{id, name, arguments}]`` wire shape.

    Entries that carry neither a name nor arguments are dropped: a row with
    nothing to say about the call it made is worse than no row.
    """
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for call in raw:
        if isinstance(call, dict):
            fn = call.get("function") if isinstance(call.get("function"), dict) else {}
            cid, name, args = call.get("id"), fn.get("name"), fn.get("arguments")
        else:
            fn = getattr(call, "function", None)
            cid, name, args = getattr(call, "id", None), getattr(fn, "name", None), getattr(fn, "arguments", None)
        if not name and not args:
            continue
        out.append(
            {
                "id": str(cid or ""),
                "name": str(name or ""),
                "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False, default=str),
            }
        )
    return out


async def session_create(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.create`` — invoke factory (guarded) and build init bundle.

    Zero-factory invocation (``session_create({})``) is the test/demo path
    and degrades to ``agent_loop=None`` fallback bundle. Production wires
    ``agent_loop_factory`` via :func:`register_session_methods`.

    A fresh ``tui:<chat_id>`` key is minted on every call (lazy — no file
    written until the session's first save). An optional ``title`` param
    is accepted and ignored here; clients set titles via ``session.title``.

    An optional ``workdir`` (absolute path) pins where this session's turns
    run: it lands in the cached session's metadata as the workdir override
    ``WorkdirResolver`` already honors, and persists with the first save —
    as lazy as the mint itself. This is how a client attached to a shared
    gateway keeps its own launch directory instead of inheriting the
    gateway's. An unusable path (relative, or inside the agent home) is a
    ``ConfigValidationError``.
    """
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    session_id = f"tui:{new_chat_id()}"
    # Passed the minted key so ``cwd`` names where THIS session's turns will
    # run rather than the gateway's launch directory; the model stays the
    # configured default, which is what a new session starts on.
    info = await _default_session_info(agent_loop, config)
    info["cwd"] = _session_cwd(agent_loop, session_id)
    workdir = params.get("workdir")
    if workdir:
        from raven.agent.workdir import validate_override

        try:
            resolved = validate_override(workdir, config.workspace_path)
        except ValueError as e:
            raise ConfigValidationError(str(e), data={"field": "workdir"}) from e
        manager_for(agent_loop, config).get_or_create(session_id).metadata["workdir"] = str(resolved)
        info["cwd"] = str(resolved)
    picked = params.get("knowledge_bases")
    if picked:
        info["knowledge_bases"] = _write_knowledge(agent_loop, config, session_id, picked)
    harness = params.get("harness")
    if harness:
        binder = getattr(agent_loop, "bind_session_harness", None)
        if not callable(binder):
            raise ConfigValidationError("this build cannot bind a Harness to a session", data={"field": "harness"})
        try:
            info["harness"] = binder(session_id, str(harness))
        except ValueError as e:
            raise ConfigValidationError(str(e), data={"field": "harness"}) from e
    await _warm_workdir(agent_loop, session_id)
    return {
        "session_id": session_id,
        "info": info,
    }


def _mode_effort(agent_loop: object, session_key: str | None) -> str | None:
    """The session's mode's own effort, where the catalogue sets one (``raven-code`` does)."""
    policy = getattr(agent_loop, "session_policy", None)
    held = policy(session_key or "") if callable(policy) and session_key else None
    mode_effort = getattr(held, "reasoning_effort", None)
    return mode_effort if isinstance(mode_effort, str) and mode_effort else None


def _configured_effort(config: Any) -> str | None:
    """``agents.defaults.reasoningEffort`` as the file has it now, or None for an unset key.

    Read fresh rather than off the loop, the way ``default_reasoning_effort``
    reads the file, so a settings edit shows here without a restart.
    """
    configured = getattr(getattr(getattr(config, "agents", None), "defaults", None), "reasoning_effort", None)
    return configured if isinstance(configured, str) and configured else None


def _default_effort(
    agent_loop: object,
    config: Any,
    session_key: str | None,
    model_levels: tuple[str, ...] | None,
) -> str | None:
    """What a session runs at with no pick of its own: the one rule, with no pick.

    ``session_effort.in_force`` ranks it, the same rule the turn runs at, so
    what this reports and what the next turn sends cannot drift apart: None is
    the provider's own default on both sides. The model bounds this answer too,
    the way the turn bounds it: a word below the whole ladder runs at the
    lowest declared level, and a model declaring no level leaves it as it
    stands.
    """
    value = session_effort.in_force(None, _mode_effort(agent_loop, session_key), _configured_effort(config))
    if model_levels:
        return session_effort.downgrade(value, model_levels)
    return value


def _effort_levels(model_id: str, config: Any, *, refresh: bool = False) -> tuple[str, ...] | None:
    """What this model declares, with the provider that serves it as the authority.

    The provider is the section the config routes ``model_id`` through, not the
    id's own prefix: a forced gateway serves a bare vendor id, and the ladder
    and the overlay have to follow the API that receives the word. The id
    answers only when the config cannot name one (no usable section, or a
    caller with no routing of its own).
    """
    from raven.providers.registry import find_by_model, split_model_id

    get_provider_name = getattr(config, "get_provider_name", None)
    provider = get_provider_name(model_id) if callable(get_provider_name) else None
    if not provider:
        provider, _rest = split_model_id(model_id)
        if not provider:
            spec = find_by_model(model_id)
            provider = getattr(spec, "name", "") if spec else ""
    declared = declared_for(getattr(config, "providers", None), provider, model_id)
    return effort_levels.levels_for(model_id, declared, provider=provider, refresh=refresh)


def _effort_in_force(
    agent_loop: object,
    config: Any,
    session_key: str | None,
    model_id: str | None = None,
) -> str | None:
    """The effort this session's own calls run at: its pick, bounded by its model, over the default."""
    model_id = model_id or _session_model(agent_loop, config, session_key)
    picked = session_effort.read(manager_for(agent_loop, config), session_key) if session_key else None
    levels = _effort_levels(model_id, config)
    effective = session_effort.in_force(picked, _mode_effort(agent_loop, session_key), _configured_effort(config))
    return session_effort.downgrade(effective, levels) if levels else effective


def _read_knowledge(agent_loop: object, config: object, session_key: str | None) -> tuple[str, ...]:
    """What one session may search, for the bundle that reports it."""
    from raven.agent import knowledge_scope

    if not session_key:
        return ()
    try:
        return knowledge_scope.read(manager_for(agent_loop, config), session_key)
    except Exception:  # noqa: BLE001 - a bundle is not worth failing over a selection
        return ()


def _write_knowledge(agent_loop: object, config: object, session_id: str, picked: object) -> list[str]:
    """Record which bases a session's turns may search.

    Ids are taken as given and not looked up. Whether a base still exists is
    the engine's question at search time -- a session naming one since deleted
    has to open, and its search answers nothing for it, which is what a deleted
    base holds.
    """
    from raven.agent import knowledge_scope

    if not isinstance(picked, (list, tuple)):
        raise ConfigValidationError("knowledge_bases must be a list of ids", data={"field": "knowledge_bases"})
    sessions = manager_for(agent_loop, config)
    return list(knowledge_scope.write(sessions, session_id, [str(one) for one in picked]))


async def session_set_knowledge(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.set_knowledge`` -- choose what this session's turns may search.

    Replaces rather than adds: the picker sends what is ticked, and a call that
    added would have no way to say that something was unticked.
    """
    session_id = str(params.get("session_id") or "").strip()
    if not session_id:
        raise ConfigValidationError("session_id is required", data={"field": "session_id"})
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    return {"knowledge_bases": _write_knowledge(agent_loop, config, session_id, params.get("knowledge_bases") or [])}


async def session_close(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.close`` — flush any unpersisted messages for the given session.

    With per-turn saves the session is normally already fully persisted.
    This handler handles the edge cases: a message added after the last save,
    or a cut (``session.clear``, ``session.undo``) whose own save failed. An
    absent or unknown ``session_id`` param is silently ignored.
    """
    session_key = params.get("session_id")
    if not session_key:
        return {"ok": True}
    config = load_config()
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    mgr = manager_for(agent_loop, config)
    try:
        mgr.flush(session_key)
    except SessionWriterConflictError:
        # The tail this close was for is gone with the refused copy, so it is
        # reported, as a refused clear or undo is, rather than closed as saved.
        raise
    except Exception:
        logger.warning("session.close: failed to flush {}", session_key)
    return {"ok": True}


def _observe_warm_up(future: "asyncio.Future[Any]") -> None:
    """Consume a fire-and-forget warm-up's outcome so a failure reaches the log."""
    if future.cancelled():
        return
    error = future.exception()
    if error is not None:
        logger.warning("session.resume: warming recent tails failed: {}", error)


def _resume_params(params: dict[str, Any]) -> SessionResumeParams:
    """Validate ``session.resume`` params, rejecting coercion and out-of-range paging."""
    if isinstance(params, dict):
        for name in ("before", "limit"):
            value = params.get(name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise InvalidParamsError(f"{name}: must be an integer")
    try:
        return SessionResumeParams.model_validate(params, strict=True)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        raise InvalidParamsError(str(first.get("msg", "invalid params"))) from exc


def _session_cache_settings() -> "SessionsConfig | None":
    """The ``sessions`` cache block, or None when the config cannot be validated."""
    try:
        return load_raven_config().sessions
    except Exception:
        logger.warning("session.resume: could not read sessions settings; keeping the current settings")
        return None


def _resume_page_size(limit: int | None, tail: int) -> int:
    return limit if limit is not None else (tail or 200)


async def session_resume(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.resume`` — load stored messages and return the resumed session key.

    Without ``limit`` or ``before`` it returns the whole stored history through
    ``manager.peek`` (cache first, then disk). ``limit`` opts into the tail: the
    last ``limit`` rows are read through ``manager.peek_tail`` and returned with
    ``total_messages``, ``oldest_index`` and ``has_more``; a tail with no stored
    window reading, or a turn in flight, takes one whole-history snapshot so
    page, count and usage agree. ``before`` asks for the page ending just before
    that row index, which is what "load earlier" sends next. An unknown or
    absent session_id — or any load failure — falls back to a fresh-minted key
    with empty messages.

    Wire shape: the stored message rows themselves (not get_history(), which
    slices and drops leading non-user messages). The unpaged response is one
    wire row per stored row; a paged one carries the requested slice plus the
    paging fields.

    ``info.usage.context_used`` is filled in from the loaded transcript. The
    zero baseline is right for a brand-new session and wrong for a resumed one:
    a client that shows how full the window is would read 0% on a session
    already carrying 40 messages, until the next turn happened to report real
    usage. The number is the window the session's last model call measured, or
    a tiktoken estimate where no call recorded one, which ``context_estimated``
    marks (:func:`_fill_resumed_context`).
    """
    parsed = _resume_params(params)
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    session_key = parsed.session_id
    if imported.is_imported_key(session_key):
        return await _imported_resume(session_key, config, parsed.before, parsed.limit)
    # No restore call here: ``_default_session_info`` asks the loop for this
    # session's model, and the loop reads the stored one on first ask. Restoring
    # from this handler covered only the surface that calls it -- a conversation
    # arriving on a channel came back on the default with its choice unread.
    info = await _default_session_info(agent_loop, config, session_key)

    if session_key:
        try:
            mgr = manager_for(agent_loop, config)
            mgr.is_running = turn_module.is_session_answering
            cache = _session_cache_settings()
            if cache is not None and mgr.configure_resume_cache(cache.warm_recent, cache.resume_tail):
                mgr._warmed = False
            before, limit = parsed.before, parsed.limit
            tail = mgr.resume_tail
            if not getattr(mgr, "_warmed", False):
                mgr._warmed = True  # off the loop; reset when the cache settings change
                future = asyncio.get_running_loop().run_in_executor(None, mgr.warm_recent_tails)
                mgr._warm_future = future  # kept, and its outcome observed below
                future.add_done_callback(_observe_warm_up)
            if before is not None:
                # "Load earlier": a page ending just before the oldest row the client holds.
                raw = await asyncio.to_thread(mgr.peek, session_key)
                if raw is not None:
                    # One snapshot, taken on the loop before any await: a live session may
                    # append while the workdir warms, and page, total and usage must agree.
                    rows = list(raw.messages)
                    snap = _snapshot_session(raw, rows)
                    size = _resume_page_size(limit, tail)
                    hi = min(before, len(rows))
                    lo = max(0, hi - size)
                    _fill_resumed_context(info["usage"], snap)
                    if info["running"]:
                        info["running_ms"] = _running_ms(rows)
                    title = snap.metadata.get("title")
                    if isinstance(title, str) and title:
                        info["title"] = title
                    wire = _map_to_wire(rows[lo:hi], session_key)
                    await _warm_workdir(agent_loop, session_key)
                    return {
                        "session_id": session_key,
                        "info": info,
                        "messages": wire,
                        "total_messages": len(rows),
                        "oldest_index": lo,
                        "has_more": lo > 0,
                    }
            raw = None
            req_limit = limit
            view = await asyncio.to_thread(mgr.peek_tail, session_key, req_limit) if req_limit is not None else None
            if view is not None and (info["running"] or not _last_window_reading(view.messages)[0]):
                # No window reading in the tail, or a turn in flight (its timer needs the
                # latest user row, which may lie outside the page): one whole-history
                # snapshot, taken synchronously, supplies page, count, usage and timing.
                raw = await asyncio.to_thread(mgr.peek, session_key)
                if raw is not None:
                    rows = list(raw.messages)
                    total = len(rows)
                    tail_msgs = rows[-req_limit:]
                    view = TailView(
                        tail_msgs,
                        dict(raw.metadata or {}),
                        total,
                        (0, 0),
                        oldest=max(0, total - len(tail_msgs)),
                    )
                    _fill_resumed_context(info["usage"], _snapshot_session(raw, rows))
                    if info["running"]:
                        info["running_ms"] = _running_ms(rows)
                    raw = SimpleNamespace(messages=view.messages, metadata=view.metadata, estimated=True)
            elif view is not None:
                raw = SimpleNamespace(messages=view.messages, metadata=view.metadata)
            else:
                raw = await asyncio.to_thread(mgr.peek, session_key)
            if raw is not None:
                if not getattr(raw, "estimated", False):
                    _fill_resumed_context(info["usage"], raw)
                if info["running"] and not getattr(raw, "estimated", False):
                    info["running_ms"] = _running_ms(list(raw.messages))
                # The banner names what is being resumed. Read from the stored
                # metadata rather than derived here: whoever named this session
                # -- a person, `save`, or the naming call -- put the name there.
                title = (raw.metadata or {}).get("title")
                if isinstance(title, str) and title:
                    info["title"] = title
                await _warm_workdir(agent_loop, session_key)
                result = {
                    "session_id": session_key,
                    "info": info,
                    "messages": _map_to_wire(raw.messages, session_key),
                }
                if view is not None:
                    result.update(total_messages=view.total, oldest_index=view.oldest_index, has_more=view.has_more)
                return result
        except Exception:
            logger.exception(
                "session.resume: failed to load {}; falling back to fresh mint",
                session_key,
            )

    return {
        "session_id": f"tui:{new_chat_id()}",
        "info": info,
        "messages": [],
    }


def _snapshot_session(raw: Any, rows: list[dict[str, Any]]) -> Any:
    """A detached Session over ``rows``, so ``get_history`` reads the captured snapshot."""
    return Session(
        key=getattr(raw, "key", ""),
        messages=rows,
        metadata=dict(raw.metadata or {}),
        last_consolidated=getattr(raw, "last_consolidated", 0),
    )


def _fill_resumed_context(usage: dict[str, Any], session: Any) -> None:
    """How full the context window is, into a caller's usage mapping.

    Read off the newest stored row that carries the window a call measured
    (``context_used``): that is the number the meter showed when the turn ended.
    The stored log cannot stand in for it. The context engine compacts on its
    own and leaves the log whole, so ``last_consolidated`` never moves and the
    log is not what the model was sent: a long session's log estimated at forty
    times the window its last call measured, and a short one at a few tokens,
    the system prompt and the tool list being no part of it.

    ``usage.context_parts`` is taken off that same row and left absent when the
    row carries none: an older breakdown describes a prompt the newer reading
    did not measure, so pairing the two would draw a composition the fill never
    had.

    A session with no reading -- written before rows carried one, or whose
    calls never reported their usage -- falls back to a tiktoken estimate of
    ``get_history(max_messages=0)``, marked ``context_estimated``. Failures
    leave the zero baseline alone rather than guessing -- a wrong denominator is
    worse than an unknown one.
    """
    if session is None:
        return
    context_max = usage.get("context_max") or 0
    measured, parts = _last_window_reading(session.messages)
    if measured:
        usage["context_used"] = measured
        usage["context_percent"] = round(100 * measured / context_max) if context_max else 0
        usage["context_estimated"] = False
        if parts is not None:
            usage["context_parts"] = parts
        return
    try:
        # The estimate counts what an engine that leaves compaction to the
        # consolidator would be handed: max_messages=0 is "all of it", the slice
        # ``DefaultMemory.candidate_messages`` and the consolidator's own
        # estimator both take. The default caps at the last 500, and that tail is
        # bounded in tokens rather than in messages -- consolidation fires on the
        # window -- so a chatty session on a large-window model sits well past
        # 500 and the meter would go quiet exactly as it started to matter.
        messages = session.get_history(max_messages=0)
    except Exception:
        logger.exception("session.*: could not read the session history")
        return
    if not messages:
        return
    try:
        used = estimate_prompt_tokens(messages)
    except Exception:
        logger.exception("session.*: context estimate failed")
        return
    usage["context_used"] = used
    usage["context_percent"] = round(100 * used / context_max) if context_max else 0
    usage["context_estimated"] = True


# No context window holds a billion tokens, so a stored reading past this was
# not written by a call; one past float range would also raise on the way to a
# percentage. Either is read as no reading.
_READING_CEILING = 1_000_000_000

# The parts a breakdown may carry, in the order the card draws them. A stored
# key outside this set is not part of the contract and is not passed on.
_PART_KEYS = (
    "system",
    "reasoning",
    "tools",
    "tool_calls",
    "conversation",
    "files",
    "memory",
    "skills",
)

_LEGACY_PART_KEYS = {"tool_output": "tool_calls"}
"""The keys an older breakdown may carry, folded onto the part that holds them now.

The tool calls and the tool output were two rows before they were one, so a
session stored then has the answers under ``tool_output``. Dropping the key
would silently lose that half of the traffic; adding it to ``tool_calls`` reads
the same window back with the row the card now draws.
"""


def _last_window_reading(messages: list[Any]) -> tuple[int, dict[str, int] | None]:
    """The newest reading-carrying row's window and breakdown, or ``(0, None)``."""
    for message in reversed(messages):
        used = message.get("context_used") if isinstance(message, dict) else None
        if isinstance(used, int) and not isinstance(used, bool) and 0 < used <= _READING_CEILING:
            return used, _stored_parts(message.get("context_parts"))
    return 0, None


def _stored_parts(value: Any) -> dict[str, int] | None:
    """The breakdown's token counts, or None when none is one.

    The record is drawn by a page and the session file is editable: a string, a
    bool (an ``int`` to Python), a negative count or one past any window is
    dropped rather than reaching the card. A partly valid record keeps its
    valid counts.

    A record stored before the tool traffic was merged carries ``tool_output``
    beside ``tool_calls``; the two are added under ``tool_calls`` so neither
    half of the traffic is lost on the way to the card.
    """
    if not isinstance(value, dict):
        return None
    parts = {key: count for key in _PART_KEYS if _is_part_count(count := value.get(key))}
    for legacy, part in _LEGACY_PART_KEYS.items():
        if _is_part_count(count := value.get(legacy)):
            parts[part] = parts.get(part, 0) + count
    return parts or None


def _is_part_count(count: Any) -> bool:
    """Whether ``count`` is a token count a breakdown may carry."""
    return isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= _READING_CEILING


def _session_to_list_item(info: dict[str, Any]) -> dict[str, Any]:
    """Convert a list_sessions entry to the SessionListItem wire shape.

    The generated SessionListItem contract requires the identity, preview,
    timing, title, count, and pin fields returned below.
    ``preview`` is the first user message, retained as the identity fallback
    for untitled sessions. ``last_message_preview`` is the latest readable
    user or assistant text and backs the browser rail's secondary line.

    ``updated_at`` is the latest readable conversational message stamp. User,
    assistant, runtime-origin, and delegated entries all move the picker because
    each adds visible Session content; tool/system records do not, and neither
    does a silent assistant row, which delivered nothing, nor the turn the
    runtime opened that it closes. It falls back through metadata to creation
    time for old sessions.
    """
    key = info.get("key", "")

    def _ts(value: Any) -> float:
        if not value:
            return 0.0
        try:
            return datetime.fromisoformat(str(value)).timestamp()
        except ValueError:
            return 0.0

    started_at = _ts(info.get("created_at"))
    meta = info.get("metadata") or {}
    title = meta.get("title") or ""
    return {
        "id": key,
        "message_count": info.get("message_count", 0),
        # The user's first message: what an untitled session gets titled with.
        "preview": info.get("first_user_message", ""),
        "last_message_preview": info.get("last_message_preview", ""),
        "source": key.partition(":")[0] or "tui",
        "started_at": started_at,
        "updated_at": _ts(info.get("last_message_at")) or _ts(info.get("updated_at")) or started_at,
        "title": title,
        "pinned": bool(meta.get("pinned")),
        # Same question as the resume bundle's, same answer: whoever started it.
        "running": turn_module.is_session_answering(key),
        # The override session.create stored, and nothing else: a session on the
        # policy default answers null, which is how the rail tells the two apart.
        "workdir": str(meta["workdir"]) if meta.get("workdir") else None,
    }


def _running_ms(messages: list[dict[str, Any]]) -> int | None:
    """How long the turn in flight has been running, measured here.

    Measured rather than handed over as the stamp it starts from: that stamp is
    written by the loop off the gateway's wall clock, and a client that read it
    against its own would get the offset between the two zones back as the
    turn's age. Comparing like with like on this side -- naive against
    ``datetime.now()``, aware against ``datetime.now(tz)`` -- makes the zone
    cancel, whatever zone the reader is in.
    """
    asked = next((m for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "user"), None)
    stamp = asked.get("timestamp") if asked else None
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        started = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    now = datetime.now(started.tzinfo) if started.tzinfo is not None else datetime.now()
    return max(0, int((now - started).total_seconds() * 1000))


def _as_local_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo is not None else parsed


def _auto_archive_stale(mgr: Any, entries: list[dict]) -> None:
    """Archive the sessions ``sessions.autoArchiveAfterDays`` says are stale.

    Runs inside session.list because listing already reads every file's
    metadata; the mark is one appended record per stale session and nothing
    is loaded. Pinned sessions and any session that already carries the
    ``archived`` key (True, or the False a restore writes) are left alone.
    """
    try:
        after_days = load_raven_config().sessions.auto_archive_after_days
    except Exception:
        logger.exception("session.list: could not read sessions.autoArchiveAfterDays")
        return
    if not after_days:
        return
    cutoff = datetime.now() - timedelta(days=after_days)
    for entry in entries:
        meta = entry.get("metadata") or {}
        if "archived" in meta or meta.get("pinned"):
            continue
        last = _as_local_datetime(entry.get("last_message_at")) or _as_local_datetime(entry.get("updated_at"))
        if last is None or last >= cutoff:
            continue
        key = entry.get("key")
        if not isinstance(key, str) or not key:
            continue
        try:
            mgr.append_metadata_patch(key, {"archived": True, "archivedBy": "auto"})
        except OSError:
            logger.warning("session.list: could not auto-archive {}", key)
            continue
        entry["metadata"] = {**meta, "archived": True, "archivedBy": "auto"}


# ── Imported Sessions ──────────────────────────────────────────────────
#
# What session.* answers for an imported key: the session is served from
# its own directory under the raven home (raven/trajectory/imported.py) and the
# SessionManager is never asked about it. Disk work runs in a worker thread.


def _imported_row(session: imported.ImportedSession) -> dict[str, Any]:
    try:
        at = datetime.fromisoformat(session.imported_at).timestamp()
    except ValueError:
        at = 0.0
    return {
        "id": session.key,
        "message_count": session.message_count,
        "preview": session.title,
        "last_message_preview": "",
        "source": imported.CHANNEL,
        "started_at": at,
        "updated_at": at,
        "title": session.title,
        "pinned": False,
        "running": False,
        "workdir": None,
        "imported": {"kind": session.kind, "source_name": session.source_name},
    }


async def _imported_rows() -> list[dict[str, Any]]:
    sessions = await asyncio.to_thread(imported.list_sessions)
    return [_imported_row(session) for session in sessions]


async def _imported_resume(
    key: str, config: "Config", before: int | None = None, limit: int | None = None
) -> dict[str, Any]:
    imported_session = await asyncio.to_thread(imported.get, key)
    if imported_session is None:
        raise SessionNotFoundError(f"no imported session {key!r}")
    session = await asyncio.to_thread(imported.read_session, key)
    # No loop and no key: the banner is the configured default's, and nothing
    # here may ask the SessionManager about a session it does not keep.
    info = await _default_session_info(None, config, None)
    info["title"] = imported_session.title
    info["read_only"] = True
    info["running"] = False
    messages: list[dict[str, Any]] = []
    if session is not None:
        _fill_resumed_context(info["usage"], session)
        rows = session.messages
        paged = limit is not None or before is not None
        if not paged:
            return {
                "session_id": key,
                "info": info,
                "messages": _map_to_wire(rows, key, deliveries_on_disk=False),
            }
        cache = _session_cache_settings()
        tail = cache.resume_tail if cache is not None else SessionsConfig().resume_tail
        size = _resume_page_size(limit, tail)
        hi = min(before, len(rows)) if before is not None else len(rows)
        lo = max(0, hi - size)
        return {
            "session_id": key,
            "info": info,
            "messages": _map_to_wire(rows[lo:hi], key, deliveries_on_disk=False),
            "total_messages": len(rows),
            "oldest_index": lo,
            "has_more": lo > 0,
        }
    return {"session_id": key, "info": info, "messages": messages}


async def _imported_title(key: str, new_title: Any) -> dict[str, Any]:
    if new_title is None:
        imported_session = await asyncio.to_thread(imported.get, key)
        if imported_session is None:
            raise SessionNotFoundError(f"no imported session {key!r}")
        return {"title": imported_session.title, "session_key": key, "pending": False}
    if not isinstance(new_title, str):
        raise InvalidParamsError("title: must be a string")
    cleaned = collapse_to_line(new_title)
    if not cleaned:
        raise InvalidParamsError("title: an imported session keeps a name; it cannot be emptied")
    if len(cleaned) > TITLE_STORAGE_MAX:
        raise SessionTitleTooLongError(
            f"session title is {len(cleaned)} characters; the maximum is {TITLE_STORAGE_MAX}",
            data={"limit": TITLE_STORAGE_MAX},
        )
    try:
        renamed = await asyncio.to_thread(imported.rename, key, cleaned)
    except LookupError:
        raise SessionNotFoundError(f"no imported session {key!r}") from None
    return {"title": renamed.title, "session_key": key, "pending": False}


async def _imported_delete(key: str) -> dict[str, Any]:
    target = await asyncio.to_thread(imported.trajectory_target, key)
    if target is None:
        return {"deleted": None, "still_on_disk": False}
    removed = await asyncio.to_thread(imported.delete, key)
    # Back on the event loop, which is the only place the indexer registry is touched.
    trajectory_index.drop_indexer(target[0])
    return {"deleted": key if removed else None, "still_on_disk": False}


async def session_list(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.list`` — list sessions by latest conversational activity.

    ``channels`` (optional list of channel names) picks which session
    channels to include; it defaults to ["tui"] so existing pickers are
    unchanged — the GUI passes ["tui", "cron"] to also show scheduled runs
    (each item's ``source`` carries its channel). An optional positive
    integer ``limit`` slices after the sort (newest sessions win); zero,
    negative, or non-integer limits are ignored.
    Returns the SessionListResponse shape: {sessions: SessionListItem[]}.
    """
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    channels = params.get("channels")
    if not isinstance(channels, list) or not channels:
        channels = ["tui"]
    channels = list(dict.fromkeys(channel for channel in channels if isinstance(channel, str) and channel))
    entries = mgr.list_sessions(channels=channels)
    _auto_archive_stale(mgr, entries)
    want_archived = bool(params.get("archived", False))
    entries = [e for e in entries if bool((e.get("metadata") or {}).get("archived")) is want_archived]
    entries.sort(key=lambda x: x.get("last_message_at") or x.get("updated_at") or "", reverse=True)
    limit = params.get("limit")
    if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
        entries = entries[:limit]
    rows = [_session_to_list_item(e) for e in entries]
    if imported.CHANNEL in channels and not want_archived:
        rows += await _imported_rows()
    return {"sessions": rows}


def _bounded_int(value: Any, *, default: int, high: int) -> int:
    """A caller's positive integer inside ``1..high``, else the default."""
    if isinstance(value, int) and not isinstance(value, bool):
        return max(1, min(high, value))
    return default


async def session_search(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.search`` -- find text in the stored messages of listed sessions.

    The rail's own filter sees a title and the last-message preview; this reads
    the transcripts themselves. ``query`` is matched case-insensitively against
    stored user and assistant text. ``limit`` caps the total (default 20, max
    50) and ``per_session`` caps one conversation (default 5, max 10). A hit's
    ``message_index`` is the position in the message list ``session.resume``
    returns, so a client can reveal the row it names. Archived sessions are not
    searched. The channels the rail lists are: tui, cron, and imported; a
    subagent transcript is a step inside a turn, not a conversation the rail
    lists, so it is not searched.
    """
    raw_query = params.get("query")
    query = raw_query.strip() if isinstance(raw_query, str) else ""
    if not query:
        return {"hits": [], "scanned": 0, "truncated": False}
    limit = _bounded_int(params.get("limit"), default=20, high=50)
    per_session = _bounded_int(params.get("per_session"), default=5, high=10)
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    sessions = await asyncio.to_thread(mgr.list_sessions, channels=["tui", "cron"])
    entries = [entry for entry in sessions if not bool((entry.get("metadata") or {}).get("archived"))]
    entries += [
        {
            "key": item.key,
            "path": str(item.path / imported.SESSION_FILE),
            "last_message_at": item.imported_at,
        }
        for item in await asyncio.to_thread(imported.list_sessions)
    ]
    entries.sort(key=lambda entry: entry.get("last_message_at") or entry.get("updated_at") or "", reverse=True)
    hits, truncated, scanned = await asyncio.to_thread(
        search_sessions, entries, query, per_session=per_session, total=limit
    )
    return {
        "hits": [
            {
                "session_id": hit.session_id,
                "message_index": hit.message_index,
                "role": hit.role,
                "text": hit.text,
                **({"at": hit.at} if hit.at else {}),
            }
            for hit in hits
        ],
        "scanned": scanned,
        "truncated": truncated,
    }


async def session_delete(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.delete`` — remove a session file and invalidate its cache entry.

    Returns {deleted: session_id} only when a file was actually removed;
    {deleted: null} otherwise (unknown id, missing param, or removal failure)
    so the UI can tell a typo from a real removal. ``still_on_disk`` splits that
    null: true only when a file remains on disk because the removal was refused
    -- by the filesystem, or by a cached history-window row that could not be
    erased -- which is the one case a client must keep listing.
    """
    session_key = params.get("session_id", "")
    if imported.is_imported_key(session_key):
        return await _imported_delete(session_key)
    removed = False
    still_on_disk = False
    if session_key:
        agent_loop = _safe_invoke_factory(agent_loop_factory)
        board = _task_board(agent_loop)
        async with board.lock(session_key) if board is not None else nullcontext():
            if turn_module.is_session_busy(session_key):
                raise TurnInProgressError(
                    f"session {session_key!r} has an active turn; interrupt it before deleting",
                    data={"session_key": session_key},
                )
            config = load_config()
            mgr = manager_for(agent_loop, config)
            # Resolve the board directory while the transcript still identifies it.
            board_dir = mgr.session_dir(session_key)
            removed = await asyncio.to_thread(mgr.delete, session_key)
            still_on_disk = not removed and mgr.exists(session_key)
            remove_unheard(board, session_key, board_dir, transcript_kept=still_on_disk)
            # An unsaved session can have a binding even when delete returns False.
            clear = getattr(agent_loop, "clear_session_binding", None)
            if callable(clear):
                clear(session_key)
    return {"deleted": session_key if removed else None, "still_on_disk": still_on_disk}


async def session_most_recent(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.most_recent`` — return the most-recently-updated tui session key.

    Returns the SessionMostRecentResponse shape: {session_id?: string | null, ...}.
    The TS caller (createGatewayEventHandler.ts) reads r?.session_id; null
    is the tolerated no-sessions value.

    Scoped to this checkout: the TUI offers this session to reopen, and one
    started in another project is not the one the user left.
    """
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    chat_id = mgr.find_most_recent_chat_id("tui", this_project_only=True, include_archived=False)
    session_id = f"tui:{chat_id}" if chat_id else None
    return {"session_id": session_id}


async def session_title(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.title`` — get or set the title of a session.

    Set path (``title`` param present): the title goes into the session's
    metadata via get_or_create. If the session file already exists on disk,
    it is persisted immediately (metadata-only save) and ``pending`` is
    False; for a never-saved lazy session the title stays in memory
    (``pending`` True — it lands with the session's first save, preserving
    the lazy mint).
    Get path: returns the current title from the cached or disk-loaded
    session.

    Wire shape per SessionTitleResponse (gatewayTypes.ts):
      {title?: string, session_key: string, pending: bool}
    """
    session_key = params.get("session_id", "")
    if not session_key:
        return {"title": None, "session_key": "", "pending": False}
    if imported.is_imported_key(session_key):
        return await _imported_title(session_key, params.get("title"))
    title = params.get("title")
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)

    if title is not None:
        session = mgr.get_or_create(session_key)
        try:
            session.set_title(title)
        except ValueError as exc:
            # A name too long for the metadata record is ordinary user input, not
            # a bug: letting the ValueError reach the dispatcher answers -32603
            # with a traceback in the log and the word "internal_error" in the
            # user's toast, which says nothing about what they typed.
            raise SessionTitleTooLongError(str(exc), data={"limit": TITLE_STORAGE_MAX}) from exc
        # The stored form, not the argument: `set_title` collapses whitespace, and
        # answering with the raw text would have the caller draw a name that is
        # not the one on disk.
        title = session.metadata["title"]
        # Two keys rather than a saved session: ``set_title`` drops the
        # ``title_auto`` marker, which a patch says as an explicit False --
        # both readers of that marker ask whether it is true.
        try:
            persisted = mgr.append_metadata_patch(session_key, {"title": title, "title_auto": False})
        except Exception:
            logger.warning("session.title: failed to persist title for {}", session_key)
            persisted = False
        return {"title": title, "session_key": session_key, "pending": not persisted}

    raw = mgr.peek(session_key)
    current_title = None
    if raw is not None:
        current_title = (raw.metadata or {}).get("title")
    return {"title": current_title, "session_key": session_key, "pending": False}


async def session_pin(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.pin`` — pin or unpin a session in the picker.

    The flag lives in session metadata, exactly like the title, so it survives
    a page reload and is shared by every client reading the same session pool.
    Same lazy-session contract as ``session.title``: a never-saved session
    keeps the flag in memory (``pending`` True) until its first save.
    """
    session_key = params.get("session_id", "")
    pinned = bool(params.get("pinned"))
    if not session_key:
        return {"pinned": pinned, "session_key": "", "pending": False}
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    # Unpinning writes False rather than dropping the key: a patch can set a
    # key, not remove one, and both readers of this flag ask whether it is
    # true, so the two spellings read the same.
    try:
        persisted = mgr.append_metadata_patch(session_key, {"pinned": pinned})
    except Exception:
        logger.warning("session.pin: failed to persist pin for {}", session_key)
        persisted = False
    if not persisted:
        mgr.get_or_create(session_key).metadata["pinned"] = pinned
    return {"pinned": pinned, "session_key": session_key, "pending": not persisted}


async def session_archive(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.archive`` — hide or restore a session in ``session.list``."""
    session_key = params.get("session_id", "")
    archived = bool(params.get("archived"))
    if not session_key:
        return {"archived": archived, "session_key": "", "pending": False}
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    # Restore writes an explicit False rather than dropping the key: the auto
    # archive pass in session.list skips any session that carries the key, so
    # a restored session stays out of its reach for good.
    #
    # One appended key rather than a saved session, the same way the auto
    # archive pass writes it: ``save`` rewrites the whole metadata record from
    # this process's copy of it, so a second client holding the conversation
    # from before the archive dropped the flag on its next save of anything --
    # a title, a model -- and the conversation came back.
    try:
        persisted = mgr.append_metadata_patch(session_key, {"archived": archived})
    except Exception:
        logger.warning("session.archive: failed to persist archive state for {}", session_key)
        persisted = False
    if not persisted:
        mgr.get_or_create(session_key).metadata["archived"] = archived
    return {"archived": archived, "session_key": session_key, "pending": not persisted}


async def session_clear(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.clear`` — wipe a session's messages in place, keeping its id.

    Unlike ``session.create`` (which mints a new id), clear preserves the
    session_key so scripts/bookmarks referencing it stay valid. Rejected
    while a turn is in flight (mutating history under a running writer races).
    """
    session_key = params.get("session_id", "")
    if not session_key:
        return {"session_id": "", "cleared": False}
    if turn_module.is_session_busy(session_key):
        raise TurnInProgressError(
            f"session {session_key!r} has an active turn; interrupt it before clearing",
            data={"session_key": session_key},
        )
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    session = mgr.get_or_create(session_key)
    with _cut_rolled_back_on_conflict(session):
        session.clear()
        if mgr.exists(session_key):
            try:
                mgr.save(session)
            except SessionWriterConflictError:
                # The transcript never took the clear: another process holds this
                # session. Reported rather than swallowed, because a success a
                # reload reverses is the one outcome the caller cannot see.
                raise
            except Exception:
                logger.warning("session.clear: failed to persist cleared {}", session_key)
    await reset_for(_task_board(agent_loop), session_key, mgr.session_dir(session_key))
    return {"session_id": session_key, "cleared": True}


async def session_undo(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.undo`` — drop the last ``n`` turns (default 1) in place.

    Turn boundaries derive from the role=="user" boundary. Rejected while a
    turn is in flight. ``n`` is reserved for forward-compat; the ui-tui
    ``/undo`` and ``/retry`` commands send no ``n`` (default 1).
    """
    session_key = params.get("session_id", "")
    if not session_key:
        return {"removed": 0}
    if turn_module.is_session_busy(session_key):
        raise TurnInProgressError(
            f"session {session_key!r} has an active turn; interrupt it before undo",
            data={"session_key": session_key},
        )
    n = params.get("n", 1)
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    session = mgr.get_or_create(session_key)
    before = list(session.messages)
    with _cut_rolled_back_on_conflict(session):
        removed = session.undo_last_turn(n)
        if removed and mgr.exists(session_key):
            try:
                mgr.save(session)
            except SessionWriterConflictError:
                # The in-memory cut must not report an undo the transcript never
                # took: another process holds the session, and the caller has to
                # see that rather than a success that a reload reverses. The cut
                # itself is rolled back by the guard.
                raise
            except Exception:
                logger.warning("session.undo: failed to persist undo for {}", session_key)
    if removed:
        # A step is keyed by its turn's question, stamped when the turn arrived.
        # Named from the messages this undo cut off the tail, not from what the
        # log no longer holds: consolidation has moved older turns out, and a
        # coarse clock can give a kept answer the undone question's stamp.
        undone = {
            str(m["timestamp"])
            for m in before[len(session.messages) :]
            if m.get("role") == "user" and m.get("timestamp")
        }
        try:
            if (board := _task_board(agent_loop)) is not None:
                await board.drop_turns(session_key, undone)
            else:
                directory = mgr.session_dir(session_key)
                current = load_board(directory)
                kept = drop_turns(current, undone)
                if board_to_dict(kept, revisions=True) != board_to_dict(current, revisions=True):
                    save_board(directory, kept, previous=current)
        except OSError as exc:
            # The turn is gone from the transcript either way; reporting an error
            # would invite a retry that removes another.
            logger.warning("session.undo: failed to update the task board for {}: {}", session_key, exc)
    return {"removed": removed}


def _compress_window_binding(agent_loop: Any) -> Any | None:
    """The binding whose window a manual compression must read.

    The consolidator sizes itself against the running turn's window and, outside
    a turn, against the binding this loop was built with. Construction holds the
    configured window or the placeholder until a prompt-assembling turn resolves
    the real value, so an explicit compression before that turn would size
    itself with the placeholder. Resolving the same binding here restores the
    window compression read when construction resolved it from local data.

    A session with a model of its own is covered by the same binding: outside a
    turn the consolidator has always read this default fallback, and binding the
    session's model here would also move which provider and model summarise it.
    That is a separate, pre-existing behavior.

    ``None`` covers a caller with no real binding to resolve (a duck-typed loop
    in a test or an embedder), so the caller keeps the previous path unchanged.
    """
    return getattr(agent_loop, "default_binding", None)


def _live_window_binding(agent_loop: Any, binding: Any) -> Any:
    """The binding carrying the window override the next automatic turn reads.

    One resolution for both surfaces: an automatic turn enters through
    ``AgentLoop._with_live_window``, which holds the current
    ``agents.defaults.contextWindowTokens`` for that turn. A manual compression
    asks the same method for the same binding, so an override set or cleared
    since the last turn sizes this pass too, while the summariser keeps the
    default provider and model it already had. A loop without that method keeps
    the binding it handed over -- the previous path.
    """
    with_live = getattr(agent_loop, "_with_live_window", None)
    if not callable(with_live):
        return binding
    try:
        return with_live(binding)
    except Exception:
        logger.opt(exception=True).warning(
            "session.compress: cannot read the live window setting; using the binding's own"
        )
        return binding


async def session_compress(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.compress`` — archive old messages now instead of at the window.

    The runtime already compacts on its own once a prompt outgrows the context
    window (``maybe_consolidate_by_tokens`` on every user-inbound turn). This is
    the deliberate version: it forces the same loop early, which is what a user
    asks for when they know the earlier exploration is dead weight.

    Returns the TUI's ``SessionCompressResponse`` subset — before/after token
    estimates, message counts, and a ``summary`` the clients print verbatim.
    ``noop`` marks the cases where nothing moved: no consolidator (the history
    strategy owns compaction), an empty session, or no safe boundary.
    """
    session_key = params.get("session_id", "")
    if not session_key:
        raise ConfigValidationError(
            "session.compress requires params.session_id",
            data={"field": "session_id"},
        )
    # ``is_session_busy`` already covers both views: it asks
    # ``is_session_answering`` for the main lane -- where a channel or cron turn
    # runs, visible to the scheduler and not to ``_active_turns`` -- and the
    # surface's own lanes after it. Asking the second question again here would
    # consult the scheduler twice for one answer.
    if turn_module.is_session_busy(session_key):
        raise TurnInProgressError(
            f"session {session_key!r} has an active turn; interrupt it before compressing",
            data={"session_key": session_key},
        )

    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    session = mgr.get_or_create(session_key)

    consolidator = getattr(agent_loop, "memory_consolidator", None)
    owns = bool(getattr(getattr(agent_loop, "context_engine", None), "owns_compaction", False))
    if consolidator is None or owns:
        before_messages = len(session.messages)
        note = "the context engine manages context on its own" if owns else "no memory consolidator in this runtime"
        return {
            "before_messages": before_messages,
            "after_messages": before_messages,
            "before_tokens": 0,
            "after_tokens": 0,
            "removed": 0,
            "summary": {"headline": "nothing to compress", "noop": True, "note": note},
        }

    # The consolidator reads the running turn's window, and outside a turn that
    # is its construction fallback. An empty session returns before it reads
    # anything, so the window is not resolved for it.
    binding = _compress_window_binding(agent_loop) if session.messages else None
    if binding is not None:
        binding = _live_window_binding(agent_loop, binding)
    window = None
    if binding is not None:
        revision = session.revision
        persisted = mgr.exists(session_key)
        try:
            window = await binding.ensure_context_window()
        except Exception:
            # A window this could not resolve is the fallback the handler used
            # before; it must not fail an explicit compaction.
            logger.opt(exception=True).warning(
                "session.compress: cannot resolve the window for {}; using the fallback", session_key
            )
            binding = None
        # The wait above yields to the loop. A turn may have started on this
        # session in the meantime -- including on the scheduler's own lane,
        # which ``_active_turns`` alone does not see.
        if turn_module.is_session_busy(session_key):
            raise TurnInProgressError(
                f"session {session_key!r} has an active turn; interrupt it before compressing",
                data={"session_key": session_key},
            )
        if (
            mgr.peek(session_key) is not session
            or session.revision != revision
            or (persisted and not mgr.exists(session_key))
        ):
            raise SessionWriterConflictError(f"session {session_key!r} changed while preparing compression")
    before_messages = len(session.messages)
    with use_binding(binding, context_window=window) if binding is not None else nullcontext():
        stats = await consolidator.maybe_consolidate_by_tokens(session, force=True)
    before_tokens = int(stats.get("before_tokens", 0))
    after_tokens = int(stats.get("after_tokens", before_tokens))
    compacted = int(stats.get("compacted", 0))
    if compacted and mgr.exists(session_key):
        try:
            mgr.save(session)
        except SessionWriterConflictError:
            # The boundary the consolidator moved lives only on the copy the
            # conflict drops; a summary of it would be undone by the next read.
            raise
        except Exception:
            logger.warning("session.compress: failed to persist {}", session_key)

    # Consolidation annotates and advances ``last_consolidated``; it never
    # removes anything from the list. So the survivors are the slice past that
    # boundary, and the count comes from the same slice the payload does --
    # deriving it as ``before - compacted`` let the number and the messages
    # beside it describe two different lists.
    survivors = session.messages[session.last_consolidated :]
    headline = f"compacted {compacted} messages" if compacted else "nothing to compress"
    result: dict[str, Any] = {
        "before_messages": before_messages,
        "after_messages": len(survivors),
        "before_tokens": before_tokens,
        "after_tokens": after_tokens,
        "removed": compacted,
        "summary": {
            "headline": headline,
            "noop": compacted == 0,
            "token_line": f"{before_tokens} -> {after_tokens} tokens",
        },
    }
    if compacted:
        # A caller that just compacted half the transcript is looking at messages
        # that no longer exist. Returning the survivors plus refreshed info and
        # usage is what lets it redraw instead of reporting a compaction while
        # still showing what was compacted -- the same three fields
        # ``session.resume`` hands back, produced the same way.
        #
        # Which means handing over the key, as resume does: without it the
        # bundle answers for no session in particular -- the configured default
        # model rather than this session's, and the launch directory rather than
        # where its turns run. The TUI adopts this bundle wholesale, so that
        # reads as `/compress` moving the session to another directory.
        #
        # Best-effort on purpose: the compaction is the operation and it has already
        # committed. Failing the whole call because a redraw aid could not be
        # assembled would report failure for work that succeeded, and would leave
        # the caller with neither the new transcript nor the knowledge that its
        # old one is stale.
        try:
            info = await _default_session_info(agent_loop, config, session_key)
            _fill_resumed_context(info["usage"], session)
            result["info"] = info
            result["messages"] = _map_to_wire(survivors, session_key)
            usage = info.get("usage")
            if isinstance(usage, dict):
                result["usage"] = usage
        except Exception:
            logger.warning("session.compress: compacted {} but could not build the redraw payload", session_key)
    return result


def _usage_days(session: Any) -> list[date]:
    """The telemetry days a session's calls can be in: its first day to today.

    Rows name the root session and are filed under the day they were written, so
    nothing filed before the session existed can be about it and nothing after
    today can exist yet. A session that was neither cached nor on disk gets the
    settings page's own 90-day window, rather than a silent walk of every file
    the install ever wrote.
    """
    today = date.today()
    created = getattr(session, "created_at", None)
    first = min(created.date(), today) if isinstance(created, datetime) else today - timedelta(days=89)
    return [first + timedelta(days=offset) for offset in range((today - first).days + 1)]


def _scan_usage(root: str, days: list[date]) -> dict[str, Any]:
    """Sum every call recorded under ``root`` over ``days``.

    Tool rows carry no tokens and no price, so they are skipped the way the
    settings page skips them. Attribution is by root session -- the session
    itself for a turn run directly, the delegating session for a sub-agent's own
    turn -- which is what makes one conversation's panel count what it spent
    through every agent it dispatched.

    Cost counts only what a provider reported (schema version 2). A row from
    before that carries a locally estimated figure, which is not a bill; it is
    counted missing like any other unpriced call, and ``cost_usd`` stays None
    until some call reports a price.
    """
    tel_dir = raven_home() / "telemetry"
    calls = 0
    fresh = 0
    output = 0
    cache_read = 0
    cache_write = 0
    cost_usd: float | None = None
    cost_missing = 0
    for day in days:
        path = tel_dir / f"usage-{day.isoformat()}.jsonl"
        if not path.is_file():
            continue
        for row in read_usage_rows(path):
            if row.get("_type") == "tool_call":
                continue
            if row_root(row) != root:
                continue
            calls += 1
            fresh += token_count(row.get("input_tokens")) or 0
            output += token_count(row.get("output_tokens")) or 0
            cache_read += token_count(row.get("cache_read_tokens")) or 0
            cache_write += token_count(row.get("cache_write_tokens")) or 0
            cost = reported_cost(row.get("cost_usd")) if row.get("schema_version") == 2 else None
            if cost is None:
                cost_missing += 1
            else:
                cost_usd = (cost_usd or 0.0) + cost
    return {
        "calls": calls,
        "input": fresh,
        "output": output,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "total": fresh + output + cache_read + cache_write,
        "cost_usd": cost_usd,
        "cost_status": "exact" if cost_missing == 0 else "estimated",
        "cost_missing_calls": cost_missing,
    }


async def session_usage(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.usage`` — what this conversation has spent, delegations included.

    The footer counts the turn that just finished; this counts the session, and
    the two agree because both attribute a call to the session at the root of
    its delegation chain. A sub-agent's calls are recorded under its own key
    with the parent as root, so the parent's panel includes them and a worker
    that asks about itself sees none of them -- the "worker sees zeros" the
    slash command has always promised. The key asked about is the root of the
    sum, never a delegation the RPC happens to run under, so the answer does not
    depend on where the call was made.

    Read from the recorder's telemetry, the only account that outlives the
    process: one row per call, from the day this session first existed to today.
    The counters are a flow -- summed over the session, ``total`` being the four
    the panel prints -- while ``context_*`` is a gauge: how full the window is
    now, read the way ``session.resume`` reads it.
    """
    session_key = str(params.get("session_id") or "")
    if not session_key:
        raise ConfigValidationError(
            "session.usage requires params.session_id",
            data={"field": "session_id"},
        )

    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    session = manager_for(agent_loop, config).peek(session_key)
    result = _scan_usage(session_key, _usage_days(session))
    result["model"] = _session_model(agent_loop, config, session_key)
    baseline = await _baseline_usage(agent_loop, config, result["model"])
    result["context_max"] = baseline["context_max"]
    result["context_used"] = 0
    result["context_percent"] = 0
    result["context_estimated"] = False
    _fill_resumed_context(result, session)
    return result


async def session_branch(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.branch`` — fork the named session into a new diverging child.

    Forks ``session_id`` at its head (full-copy) via ``SessionManager.fork``
    and returns the ``SessionBranchResponse`` shape
    ``{session_id, title, message_count}`` the TUI consumes (it switches ``sid``
    to the returned ``session_id`` and reports ``message_count`` carried). The
    optional ``name`` param becomes the child title when non-empty. An unknown
    or empty (zero-message) source yields ``session_id=None`` so the TUI guard
    treats it as a no-op.
    """
    session_key = params.get("session_id", "")
    if not session_key:
        return {"session_id": None, "title": None}
    name = params.get("name")
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    child = mgr.fork(session_key, title=(name or None))
    if child is not None:
        try:
            copy_board(mgr.session_dir(session_key), mgr.session_dir(child.key))
        except OSError as exc:
            logger.warning("session.branch: failed to copy the task board of {} to {}: {}", session_key, child.key, exc)
    if child is not None and agent_loop is not None:
        # A fork continues its parent's conversation, so it continues on the
        # parent's model; without this it would silently drop to the default.
        binding_for = getattr(agent_loop, "binding_for_session", None)
        setter = getattr(agent_loop, "set_session_binding", None)
        has_own = getattr(agent_loop, "has_session_binding", None)
        if callable(binding_for) and callable(setter) and callable(has_own) and has_own(session_key):
            setter(child.key, binding_for(session_key))
    if child is None:
        return {"session_id": None, "title": None}
    return {
        "session_id": child.key,
        "title": child.metadata.get("title"),
        "message_count": len(child.messages),
    }


async def session_export(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.export`` — render a session transcript to a Markdown file.

    Read-only: unlike clear/undo there is no busy-guard. ``session_id`` is
    resolved via the shared cross-channel core; an unresolved value is reported
    as not-found and an ambiguous one returns the candidate keys — neither
    writes a file. On success the rendered Markdown lands at
    ``<workspace>/exports/<sid>.md`` and the absolute path is returned.
    """
    value = params.get("session_id", "")
    if not value:
        return {"exported": False, "path": None, "reason": "not_found"}
    agent_loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(agent_loop, config)
    res = mgr.resolve_key(value)
    if res.status == "ambiguous":
        return {
            "exported": False,
            "path": None,
            "reason": "ambiguous",
            "candidates": list(res.candidates),
        }
    session = mgr.peek(res.key) if res.status == "resolved" else None
    if session is None:
        return {"exported": False, "path": None, "reason": "not_found"}
    dest = default_export_path(config.workspace_path, res.key)
    try:
        written = write_transcript(session, dest)
    except OSError:
        logger.warning("session.export: failed to write export for {}", res.key)
        return {"exported": False, "path": None, "reason": "write_failed"}
    return {"exported": True, "path": str(written)}


async def session_set_mode(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.set_mode`` -- report, set or clear this session's sub-agent tier.

    The same switch ``session/set_mode`` serves over ACP, resolved against the
    same catalogue and landing on the same per-session policy, so the two
    surfaces cannot accept different words. Three calls, told apart by which
    fields are present rather than by a sentinel id.

    A tier moves what raven asks of the sub-agents it dispatches. Raven's own
    effort is the same in every tier.

    Does not call ``SessionModes.set``: it logs its own "switched from X to
    Y" line by reading ``self.current(session_id)``, which answers with the
    catalogue default for a session it has never seen -- and every call here
    builds a fresh, throwaway ``SessionModes``, so it would always report
    switching from the default. The loop's session policy is the durable
    state; this handler reads the real previous tier from there, writes
    through ``AgentLoop.set_session_policy``, and logs the transition itself.
    """
    from raven.config.mode_catalogue import build_mode_catalogue

    modes = build_mode_catalogue(load_config())
    profiles = tuple(modes.profiles.values())
    menu = [{"id": p.id, "name": p.name, "description": p.description} for p in profiles]
    session_key = str(params.get("session_key") or "")
    raw = params.get("mode")
    wanted = str(raw) if isinstance(raw, str) and raw else None
    loop = _safe_invoke_factory(agent_loop_factory)

    def _current() -> str | None:
        if loop is None:
            return modes.default or None
        return getattr(loop.session_policy(session_key), "mode", "") or modes.default or None

    if wanted is None and not params.get("clear"):
        return {"mode": _current(), "availableModes": menu}
    if loop is None:
        raise ConfigValidationError("no agent loop, so this session has no tier to set")
    tier = modes.default if params.get("clear") else wanted
    if tier not in modes.ids():
        raise ConfigValidationError(f"no mode {tier!r}; this build offers {', '.join(modes.ids()) or 'none'}")
    previous = getattr(loop.session_policy(session_key), "mode", "")
    profile = {p.id: p for p in profiles}[tier]
    loop.set_session_policy(
        session_key,
        mode=tier,
        mode_overlay=profile.overlay,
        max_iterations=profile.max_iterations,
        reasoning_effort=profile.reasoning_effort,
    )
    if previous != tier:
        logger.info("session {} sub-agent tier {} -> {}", session_key, previous or "<unset>", tier)
    return {"mode": tier, "availableModes": menu}


async def session_set_effort(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.set_effort`` -- report, set or clear this session's reasoning effort.

    The effort this session's own model calls run at, as a person picked it
    for this conversation: the shape ``session.set_mode`` has -- three calls
    told apart by which fields are present -- over a different knob. A tier
    moves what raven asks of its sub-agents; this moves how much raven's own
    model thinks before each answer, and reaches no sub-agent.

    Kept on the session's record (``raven.agent.session_effort``) rather than
    on the loop's in-memory policy, so it outlives the gateway and a resumed
    conversation runs at what it was left at. A set lands on the next turn.

    Every answer carries ``default`` -- what the session runs at without a
    pick of its own, the mode's word or the configured default, bounded by the
    model the way the turn bounds it -- so a control can say what "default"
    means on this install. ``effort`` is the pick as this model takes it: the
    word where the model declares it, else the highest word it declares below
    it, else its lowest declared word when the pick sits below the whole
    ladder, the way the turn runs it (``session_effort.downgrade``); null only
    when the model declares no level, and the turn runs at ``default``.
    ``options`` are the
    words this model declares, so a control need not spell them itself. A
    draft names its model, since it has no session record to read one from.

    A report reads the account catalogue's cache; only an explicit set
    refreshes it -- a clear needs no word to validate -- and that refresh runs
    off the event loop, so a UI read never blocks on the network.
    """
    session_key = str(params.get("session_key") or "")
    raw = params.get("effort")
    wanted = str(raw) if isinstance(raw, str) and raw else None
    requested_model = params.get("model")
    loop = _safe_invoke_factory(agent_loop_factory)
    config = load_config()
    mgr = manager_for(loop, config)
    model_id = (
        str(requested_model)
        if not session_key and isinstance(requested_model, str) and requested_model
        else _session_model(loop, config, session_key)
    )
    refresh_catalogue = wanted is not None
    model_levels = (
        await asyncio.to_thread(_effort_levels, model_id, config, refresh=True)
        if refresh_catalogue
        else _effort_levels(model_id, config)
    )

    def _reply(stored: str | None) -> dict:
        return {
            "session_key": session_key,
            "effort": session_effort.downgrade(stored, model_levels),
            "default": _default_effort(loop, config, session_key or None, model_levels),
            "options": list(model_levels) if model_levels is not None else list(REASONING_EFFORTS),
        }

    if wanted is None and not params.get("clear"):
        # A draft asks too, with no key: the model, the default and the words
        # are what its first turn will run at, and the row is drawn before it
        # is sent.
        return _reply(session_effort.read(mgr, session_key) if session_key else None)
    if not session_key:
        raise ConfigValidationError("session_key is required to set or clear a reasoning effort")
    effort = None if params.get("clear") else wanted
    if effort is not None:
        allowed = model_levels if model_levels is not None else REASONING_EFFORTS
        if not allowed:
            raise ConfigValidationError(f"{model_id} declares no reasoning effort")
        if effort not in allowed:
            raise ConfigValidationError(
                f"no reasoning effort {effort!r} for {model_id}; the words are {', '.join(allowed)}"
            )
    previous = session_effort.read(mgr, session_key)
    session_effort.write(mgr, session_key, effort)
    if previous != effort:
        logger.info("session {} reasoning effort {} -> {}", session_key, previous or "<default>", effort or "<default>")
    return _reply(effort)


async def session_set_harness(
    params: dict,
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> dict:
    """``session.set_harness`` -- report, bind or unbind this session's Harness.

    Three calls told apart by which fields are present, the way
    ``session.set_mode`` does it: no ``harness`` key reports, a name binds, and
    an explicit null unbinds.

    Binding freezes a snapshot onto the session rather than storing the name to
    look up later, so a window a user opened on a Persona keeps the Persona
    they opened it on even after the library entry is edited or removed.
    """
    session_key = str(params.get("session_key") or params.get("session_id") or "")
    if not session_key:
        raise ConfigValidationError("session_key is required", data={"field": "session_key"})
    loop = _safe_invoke_factory(agent_loop_factory)
    reader = getattr(loop, "session_harness_name", None)
    if "harness" not in params:
        return {"session_key": session_key, "harness": reader(session_key) if callable(reader) else None}
    binder = getattr(loop, "bind_session_harness", None)
    if not callable(binder):
        raise ConfigValidationError("this build cannot bind a Harness to a session", data={"field": "harness"})
    raw = params.get("harness")
    try:
        bound = binder(session_key, str(raw) if raw else None)
    except ValueError as e:
        raise ConfigValidationError(str(e), data={"field": "harness"}) from e
    return {"session_key": session_key, "harness": bound}


def register_session_methods(
    dispatcher: "Dispatcher",
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> None:
    """Register the 16 session handlers on a dispatcher.

    Mirrors :func:`raven.rpc.methods.turn.register_turn_methods` —
    wraps the module-level handlers in single-argument closures that pre-bind
    ``agent_loop_factory``, satisfying the dispatcher's ``params -> dict``
    contract.
    """

    async def _create(params: dict) -> dict:
        return await session_create(params, agent_loop_factory=agent_loop_factory)

    async def _close(params: dict) -> dict:
        return await session_close(params, agent_loop_factory=agent_loop_factory)

    async def _resume(params: dict) -> dict:
        return await session_resume(params, agent_loop_factory=agent_loop_factory)

    async def _list(params: dict) -> dict:
        return await session_list(params, agent_loop_factory=agent_loop_factory)

    async def _search(params: dict) -> dict:
        return await session_search(params, agent_loop_factory=agent_loop_factory)

    async def _delete(params: dict) -> dict:
        return await session_delete(params, agent_loop_factory=agent_loop_factory)

    async def _most_recent(params: dict) -> dict:
        return await session_most_recent(params, agent_loop_factory=agent_loop_factory)

    async def _title(params: dict) -> dict:
        return await session_title(params, agent_loop_factory=agent_loop_factory)

    async def _pin(params: dict) -> dict:
        return await session_pin(params, agent_loop_factory=agent_loop_factory)

    async def _archive(params: dict) -> dict:
        return await session_archive(params, agent_loop_factory=agent_loop_factory)

    async def _clear(params: dict) -> dict:
        return await session_clear(params, agent_loop_factory=agent_loop_factory)

    async def _undo(params: dict) -> dict:
        return await session_undo(params, agent_loop_factory=agent_loop_factory)

    async def _compress(params: dict) -> dict:
        return await session_compress(params, agent_loop_factory=agent_loop_factory)

    async def _usage(params: dict) -> dict:
        return await session_usage(params, agent_loop_factory=agent_loop_factory)

    async def _branch(params: dict) -> dict:
        return await session_branch(params, agent_loop_factory=agent_loop_factory)

    async def _export(params: dict) -> dict:
        return await session_export(params, agent_loop_factory=agent_loop_factory)

    async def _set_mode(params: dict) -> dict:
        return await session_set_mode(params, agent_loop_factory=agent_loop_factory)

    async def _set_harness(params: dict) -> dict:
        return await session_set_harness(params, agent_loop_factory=agent_loop_factory)

    async def _set_effort(params: dict) -> dict:
        return await session_set_effort(params, agent_loop_factory=agent_loop_factory)

    dispatcher.register("session.create", _create)
    dispatcher.register("session.close", _close)
    dispatcher.register("session.resume", _resume)
    dispatcher.register("session.list", _list)
    dispatcher.register("session.search", _search)
    dispatcher.register("session.delete", _delete)
    dispatcher.register("session.most_recent", _most_recent)
    dispatcher.register("session.title", _title)
    dispatcher.register("session.pin", _pin)
    dispatcher.register("session.archive", _archive)
    dispatcher.register("session.clear", _clear)
    dispatcher.register("session.undo", _undo)
    dispatcher.register("session.compress", _compress)
    dispatcher.register("session.usage", _usage)
    dispatcher.register("session.branch", _branch)
    dispatcher.register("session.export", _export)
    dispatcher.register("session.set_mode", _set_mode)
    dispatcher.register("session.set_effort", _set_effort)
    dispatcher.register("session.set_harness", _set_harness)

    async def _set_knowledge(params: dict) -> dict:
        return await session_set_knowledge(params, agent_loop_factory=agent_loop_factory)

    dispatcher.register("session.set_knowledge", _set_knowledge)


__all__ = [
    "AgentLoopFactory",
    "session_create",
    "session_set_knowledge",
    "session_close",
    "session_resume",
    "session_list",
    "session_search",
    "session_delete",
    "session_most_recent",
    "session_pin",
    "session_archive",
    "session_title",
    "session_clear",
    "session_undo",
    "session_compress",
    "session_usage",
    "session_branch",
    "session_export",
    "session_set_harness",
    "session_set_mode",
    "register_session_methods",
]
