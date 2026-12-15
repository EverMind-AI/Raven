"""The default subagent backend: a bounded in-process Raven agent loop.

This is the logic that used to live inline in ``SubagentManager._run_subagent_inner``
and ``_build_subagent_prompt``, extracted verbatim so a spawned sub-agent's
*executor* becomes pluggable without changing default behavior.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.agent import turn_clock
from raven.agent.subagent import activity
from raven.agent.subagent import charter as charter_mod
from raven.agent.subagent.attachments import with_attachment_note
from raven.agent.subagent.backends.base import IN_SUBAGENT_RUN
from raven.agent.subagent.delegate import outbound_charter
from raven.agent.subagent.mcp_grant import (
    McpGrant,
    McpSource,
    annotate_mcp_failure,
    raven_loop_target,
    resolve_grant,
)
from raven.agent.subagent.tool_vocabulary import RAVEN_NAME
from raven.agent.tools import snapshot
from raven.agent.tools.background_exec import reap_execution
from raven.agent.tools.filesystem import EditFileTool, ListDirTool, ReadFileTool, WriteFileTool
from raven.agent.tools.registry import ToolRegistry, call_failed
from raven.agent.tools.removals import RemovalWatch
from raven.agent.tools.shell import ExecTool
from raven.agent.tools.snapshot import take as take_snapshot
from raven.agent.tools.web import ImageSearchTool, WebFetchTool, WebSearchTool, image_search_vendor, resolve_vendor_key
from raven.agent.turn_report import REPORT_INSTRUCTION
from raven.config.held_secrets import scrub_tool_output
from raven.config.live import LiveConfig, exec_extra_deny_patterns, live_vendor_key, skill_blocklist
from raven.config.schema import LLM_ERROR_RETRY_DELAYS_DEFAULT, ExecToolConfig
from raven.contracts.llm_provider import LLMProvider
from raven.contracts.participant import StepView
from raven.contracts.subagent_backend import SubagentActionAbortedError, SubagentNoAnswerError
from raven.contracts.tool import SKIPPED_AFTER_BLOCKED_CALL, Continuation
from raven.memory_engine import filter_by_required_tools
from raven.providers import usage_record
from raven.providers.reasoning_loop import LOOP_REDIRECT_NOTE, MAX_LOOP_REDIRECTS, REASONING_LOOP
from raven.providers.streaming import generation_kwargs, stream_llm_call
from raven.providers.text_tool_calls import recover_text_tool_calls
from raven.providers.tool_calls import openai_tool_call
from raven.security.trust import wrap_untrusted
from raven.spine.message import Media
from raven.spine.turn import TurnReport
from raven.utils.messages import build_assistant_message

if TYPE_CHECKING:
    from raven.contracts.llm_provider import LLMResponse
    from raven.memory_engine import LocalSkillCatalog
    from raven.providers.binding import ModelBinding

_LIVE_CONFIG = LiveConfig()
#: The ladder a spawn waits out when its caller passed none. Only a rig that
#: builds a backend by hand lands here; every product path carries the
#: deployment's own ``agents.defaults.llmErrorRetryDelays``.
_STREAM_RETRY_DELAYS = LLM_ERROR_RETRY_DELAYS_DEFAULT


def _live_exec_extra_deny() -> list[str] | None:
    """The operator's live exec deny extras, shared by every sub-agent run.

    Module-level so the byte-compare cache is warm across runs; the answer is
    identical to the main loop's reader, which is the point -- a tightened
    permission gates a delegated shell the same call it gates a direct one.
    """
    return exec_extra_deny_patterns(_LIVE_CONFIG)


def _append_participant_note(messages: list[dict[str, Any]], note: str) -> None:
    """One round's generated advice, written where a tool result is not.

    A tool result is fenced as untrusted input, so guidance appended into one
    reaches the model as something a tool told it: a note that lands after a
    tool round is a message of its own. Everything else is written exactly as
    before.

    Nothing is deduplicated here. Whether the words have already been said is a
    question about the transcript, and the participant answers it by reading
    that transcript (``CharterParticipant.advise``) -- which is what makes a
    note a rollback popped deliver again instead of being counted as spent.
    """
    if not messages or not note:
        return
    if messages[-1].get("role") == "tool":
        messages.append({"role": "user", "content": note})
        return
    body = messages[-1].get("content")
    if isinstance(body, str):
        messages[-1]["content"] = f"{body}\n\n{note}" if body else note
    elif isinstance(body, list):
        messages[-1]["content"] = [*body, {"type": "text", "text": note}]
    elif body is None:
        messages[-1]["content"] = note


def _withheld_here(tools: ToolRegistry, mcp_source: "McpSource | None") -> frozenset[str]:
    """Which of this run's tools are not on offer right now.

    Two sources, asked per assembly the way ``AgentLoop._withheld_tool_names``
    asks them: the operator's MCP blacklist, and every registered tool that
    says it is unconfigured. This lane builds its own registry, so without the
    second source a source install without the browser extra advertised eight
    ``browser_*`` tools to a delegated run that could only watch them fail --
    the main loop withholds exactly those, and a delegated run is not a
    different deployment.
    """
    withheld: set[str] = set(mcp_source.disabled_tools()) if mcp_source is not None else set()
    for name in tools.names():
        spec = tools.spec_of(name)
        if spec is None or spec.configured is None:
            continue
        try:
            offered = bool(spec.configured())
        except Exception as exc:
            logger.warning("tool {} could not say whether it is configured: {}", name, exc)
            continue
        if not offered:
            withheld.add(name)
    return frozenset(withheld)


def _file_change_counts(file_change: Any, diff: str | None) -> tuple[int, int]:
    """Added/removed line counts for one file change, preferring the tool's own diff.

    A unified diff, when the tool produced one, is counted directly. A rewrite
    the tool dropped for being too large to render (or a write with no prior
    content to diff against) has no ``diff``, so the two contents are compared
    directly: a new file (``before is None``) counts every line of ``after`` as
    added, and an existing file is compared line-by-line with ``difflib``.
    """
    if diff:
        lines = diff.splitlines()
        add = sum(1 for line in lines if line.startswith("+") and not line.startswith("+++"))
        delete = sum(1 for line in lines if line.startswith("-") and not line.startswith("---"))
        return add, delete
    return activity.count_line_changes(file_change.before, file_change.after)


def build_subagent_prompt(
    agent_home: Path,
    work_dir: Path,
    tool_names: Collection[str] = (),
    skills_allow: Collection[str] | None = None,
    *,
    catalog: "LocalSkillCatalog | None" = None,
) -> str:
    """Build a focused system prompt for an in-process raven subagent.

    ``agent_home`` is where the agent's memory and skills live; ``work_dir`` is
    the session directory this sub-agent reads and writes files in. They are
    different directories and only ``agent_home`` may reach the skill catalog
    or the memory store -- pointing those at ``work_dir`` would build a private
    raven tree inside the user's own directory and hide every skill the agent
    actually has.

    ``tool_names`` is what this sub-agent's registry actually holds; skills
    declaring a ``requires.tools`` outside it are withheld, so the prompt can
    never hand the sub-agent a procedure it has no tool to follow. That covers
    the orchestration guide (it needs ``run_subagent_dag``, which only the main
    agent registers) without naming it, and any future tool-gated skill for
    free.

    The default is an *empty* set rather than "unknown": a sub-agent prompt is
    always built next to its own registry, so no names means no tools -- unlike
    the main agent's segment builder, where a callable that fails to answer has
    to degrade to showing everything.

    ``skills_allow`` narrows the skills menu on top of the tool filter:
    ``None`` keeps the current full-catalog behaviour, ``[]`` hides the menu
    entirely, and a list shows only the named skills. It stacks with the tool
    filter rather than replacing it, so a whitelisted skill whose required
    tools this sub-agent lacks is still withheld. The run's ``read_skill``
    takes the same list, so the tool and the menu name the same skills.

    The menu names ``read_skill`` as the way in whenever the registry holds it:
    a builtin skill's SKILL.md sits inside the installed package, which a run
    confined to its directories cannot open with ``read_file``, while
    ``read_skill`` reads the body out of the registry. ``catalog`` is the one
    the run's ``read_skill`` reads, so the menu and the tool agree on what
    exists, the operator blocklist included; without it the menu builds its
    own.
    """
    from raven.agent.context import ContextBuilder
    from raven.memory_engine import LocalSkillCatalog

    # Transient ContextBuilder just for the runtime-context builder; the
    # subagent has no ContextBuilder of its own (and must not start a watcher).
    time_ctx = ContextBuilder(agent_home, start_watcher=False)._build_runtime_context(None, None)
    parts = [
        f"""# Subagent

{time_ctx}

You are a subagent spawned by the main agent to complete a specific task.
Stay focused on the assigned task. Your final response will be reported back to the main agent.

## Directories
- Working directory: {work_dir} — files you produce go here; relative paths resolve here.
- Agent home: {agent_home} — the agent's memory and skills."""
    ]

    if catalog is None:
        catalog = LocalSkillCatalog(agent_home, start_watcher=False)
    visible = filter_by_required_tools(catalog.registry.list_all(), tool_names)
    if skills_allow is not None:
        allowed = set(skills_allow)
        visible = [s for s in visible if s.name in allowed]
    skills_summary = catalog.build_skills_summary(only=visible) if visible else ""
    if skills_summary:
        if "read_skill" in tool_names:
            route = 'Read a skill\'s instructions with read_skill("local/<name>"), using the name shown below.'
        else:
            route = "Read SKILL.md with read_file to use a skill."
        parts.append(f"## Skills\n\n{route}\n\n{skills_summary}")

    return "\n\n".join(parts)


class RavenLoopBackend:
    """Runs the task as a bounded in-process Raven agent loop (the default).

    Streaming forwards *every* model call's text, including the preamble a call
    writes before reaching for a tool. Only the final answer is returned, so a
    live direct chat shows more than the record replays afterwards: the preamble
    is progress, and a run's evidence is the answer it arrived at. Withholding it
    is not an option -- whether a call is the last one is knowable only once it
    has finished, which is after the whole reply would have been buffered.
    """

    kind = "raven-loop"
    streams = True

    def __init__(
        self,
        *,
        provider: LLMProvider,
        model: str,
        agent_home: Path,
        restrict_to_workspace: bool = False,
        exec_config: "ExecToolConfig | None" = None,
        search_api_key: str | None = None,
        jina_api_key: str | None = None,
        web_proxy: str | None = None,
        web_search_provider: str = "serper",
        web_fetch_provider: str = "jina",
        web_provider_keys: dict[str, str] | None = None,
        image_search: bool = False,
        tools_allow: Collection[str] | None = None,
        skills_allow: Collection[str] | None = None,
        mcp_allow: Collection[str] | None = None,
        retry_delays: "Sequence[float] | None" = None,
        retry_after_output: bool = False,
        pin: Callable[[], ModelBinding | None] | None = None,
        max_iterations: int | Callable[[], int | None] | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        # The row's own model paired with its own credential, resolved per run
        # (`SubagentManager.build_builtin_backend`); None means this agent runs
        # on whatever pair the dispatch brings.
        self._pin = pin
        # Global, unlike the per-run ``workspace``: memory and skills are the
        # agent's identity and stay in one place whatever directory a session
        # works in.
        self.agent_home = Path(agent_home)
        self.restrict_to_workspace = restrict_to_workspace
        self.exec_config = exec_config or ExecToolConfig()
        self.search_api_key = search_api_key
        self.jina_api_key = jina_api_key
        self.web_proxy = web_proxy
        self.web_search_provider = web_search_provider
        self.web_fetch_provider = web_fetch_provider
        self.web_provider_keys = web_provider_keys
        self.image_search = image_search
        # Per-role capability whitelists (playbook roles build one backend per
        # role). None = current full set; [] = none; a list = only those.
        # skills_allow additionally stacks with the tool-based skill filter.
        self.tools_allow = set(tools_allow) if tools_allow is not None else None
        self.skills_allow = skills_allow
        self.mcp_allow = list(mcp_allow) if mcp_allow is not None else None
        # The loop's own ladder, so a spawn waits what the deployment configured
        # rather than a constant -- an empty list there means no waits, and reading
        # it as "unset" put 105 seconds back on a deployment that turned them off.
        self.retry_delays = _STREAM_RETRY_DELAYS if retry_delays is None else tuple(retry_delays)
        self.retry_after_output = retry_after_output
        # Resolved per run, never fixed here: the manager hands in the live config
        # value, so a sub-agent's budget is its agent's, not this backend's.
        self._max_iterations: Callable[[], int | None] | None = (
            (lambda: max_iterations) if isinstance(max_iterations, int) else max_iterations
        )
        self.mcp_source: McpSource | None = None

    def _resolved_max_iterations(self) -> int | None:
        resolver = self._max_iterations
        budget = resolver() if resolver is not None else None
        # The config helper reads 0 and an explicit null as "no cap"; a negative
        # value is not a budget either.
        if budget is not None and budget > 0:
            return budget
        return None

    def _web_key(self, vendor: str) -> str | None:
        return resolve_vendor_key(vendor, self.web_provider_keys, self.search_api_key, self.jina_api_key)

    def set_mcp_source(self, source: McpSource | None) -> None:
        """Late-bind the host MCP view without rebuilding this cached backend."""
        self.mcp_source = source

    def resolve_mcp_grant(self, mcps: list[str] | None = None) -> McpGrant:
        """Resolve this dispatch's override or the agent row's default."""
        effective = self.mcp_allow if mcps is None else mcps
        return resolve_grant(effective, self.mcp_source, raven_loop_target())

    async def _refresh_live_config(
        self, live_config: LiveConfig, *, force: bool = False
    ) -> AbstractContextManager[None]:
        """Reuse an active pin for the path, or refresh it locally off-loop."""
        if not force and live_config.pinned_snapshot(live_config.path()) is not None:
            return nullcontext()
        refresh_source = getattr(self.mcp_source, "refresh_live_config", None)
        if callable(refresh_source):
            scope = await refresh_source(force=force)
            if isinstance(scope, nullcontext):
                if not force and live_config.pinned_snapshot(live_config.path()) is not None:
                    return nullcontext()
            else:
                with scope:
                    path = live_config.path()
                    snapshot = live_config.pinned_snapshot(path)
                    if snapshot is not None:
                        return live_config.use_snapshot(path, snapshot, keep=force)

        while True:
            path, snapshot = await live_config.refresh_async()
            if path == live_config.path():
                return live_config.use_snapshot(path, snapshot, keep=force)

    async def run(
        self,
        task: str,
        *,
        task_id: str,
        workspace: Path,
        executor: Any,
        session_key: str | None = None,
        instance: str | None = None,
        provider: LLMProvider | None = None,
        model: str | None = None,
        mcps: list[str] | None = None,
        mcp_grant: McpGrant | None = None,
        mode: str | None = None,
        authored_task: str | None = None,
        history: list[dict[str, Any]] | None = None,
        on_messages: Callable[[list[dict[str, Any]]], None] | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        media: Sequence[Media] = (),
    ) -> str:
        token = IN_SUBAGENT_RUN.set(True)
        try:
            with await self._refresh_live_config(_LIVE_CONFIG):
                grant = mcp_grant if mcp_grant is not None else self.resolve_mcp_grant(mcps)
            # The in-process half of what ``_meta`` carries over ACP. A forked
            # worker reads its charter off the wire and opens the scope in its own
            # turn; a sub-agent that runs here never crosses a process boundary, so
            # the dispatch's charter would otherwise be set by ``spawn`` and read by
            # nobody -- the brief would ride along in the task text while the tools,
            # the checks and the deadline it named were silently dropped.
            #
            # Read here rather than deeper for the reason ``IN_SUBAGENT_RUN`` is set
            # here: this call is the whole of the dispatched run, and a scope that
            # did not span it would leave part of the run unbriefed.
            charter = charter_mod.parse(outbound_charter())
            if charter is not None:
                # The same line the ACP lane logs on arrival. Without it a briefed
                # in-process run and an unbriefed one read identically in the log,
                # and the difference between them is the whole of this feature.
                logger.info("agent playbook: charter applied to this run {}", charter.boundary_summary())
            run = activity.current()
            # In-process: this call is the handover, so it is the run's first sign
            # of life; the acp and cli lanes stamp when the prompt reaches the agent.
            activity.note_alive(run)
            control = run.control if run is not None else None
            report = TurnReport(run.uid) if control is not None and run is not None else None
            run_session = session_key or task_id
            if control is not None and report is not None:

                async def request_report() -> str:
                    report.requested.set()
                    return "report_requested"

                control.report_now = request_report
            try:
                with (
                    annotate_mcp_failure(grant),
                    charter_mod.charter_scope(charter),
                    turn_clock.execution_scope(run_session, report.execution_id if report else None),
                ):
                    return await self._run(
                        task,
                        task_id=task_id,
                        workspace=workspace,
                        executor=executor,
                        session_key=session_key,
                        instance=instance,
                        provider=provider,
                        model=model,
                        grant=grant,
                        history=history,
                        on_messages=on_messages,
                        on_delta=on_delta,
                        media=media,
                        report=report,
                        authored_task=authored_task,
                    )
            except asyncio.CancelledError:
                if report is not None:
                    try:
                        await reap_execution(run_session, report.execution_id)
                    except TimeoutError:
                        logger.error("Subagent {} could not stop all its background commands", task_id)
                raise
            finally:
                if control is not None:
                    control.report_now = None
        finally:
            IN_SUBAGENT_RUN.reset(token)

    async def _run(  # noqa: C901 -- this is the bounded in-process worker loop
        self,
        task: str,
        *,
        task_id: str,
        workspace: Path,
        executor: Any,
        session_key: str | None = None,
        instance: str | None = None,
        provider: LLMProvider | None = None,
        model: str | None = None,
        grant: McpGrant,
        history: list[dict[str, Any]] | None = None,
        on_messages: Callable[[list[dict[str, Any]]], None] | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        media: Sequence[Media] = (),
        report: TurnReport | None = None,
        authored_task: str | None = None,
    ) -> str:
        # The spawn's snapshot wins over the pair this backend was built with;
        # see ``SubagentBackend.run``. The constructor pair remains the fallback
        # for callers that drive a backend directly.
        provider = provider or self.provider
        model = model or self.model
        # The row's own model, when it has one, over the pair the dispatch
        # brought: a per-agent model is a fact about this agent, and the turn's
        # binding is the fallback it was always meant to be. Read per run
        # because this backend is cached across bindings; a pin that resolves
        # to nothing usable leaves the pair alone (see `live_pin_resolver`).
        pinned = await asyncio.to_thread(self._pin) if self._pin is not None else None
        if pinned is not None:
            provider, model = pinned.provider, pinned.model
        # Build subagent tools (no message tool, no spawn tool). The gate is
        # unattended by construction: a spawned task inherits the parent turn's
        # context -- responder included -- and a sub-agent must never pop an
        # approval prompt of its own. Its ask-tier calls are refused with the
        # reason in the tool error; the parent can rerun the step in the user's
        # own turn, where approval is interactive.
        from raven.config.live import permissions_config
        from raven.permissions import BuiltinRulings, PermissionGate
        from raven.permissions.turn import set_current_tool_call_id

        live_config = LiveConfig()

        async def refresh_config(*, force: bool = False):
            return await self._refresh_live_config(live_config, force=force)

        def _subagent_permissions():
            # The parent turn's mode, not a pin: the user authorized the spawn,
            # not every command the sub-agent composes afterwards. Its ask tier
            # reaches the same responder the parent turn bound -- the ContextVar
            # is inherited into this task -- so a delegated push asks the human
            # exactly as a direct one would, and an unattended parent (cron,
            # one-shot) leaves it unattended too.
            return permissions_config(live_config)

        gate = PermissionGate(
            config_source=_subagent_permissions,
            builtin=BuiltinRulings(
                extra_deny_patterns=self.exec_config.extra_deny_patterns,
                # The same live deny source the main loop's gate reads: a
                # tightened permission must gate a delegated shell the same
                # call it gates a direct one.
                extra_deny_source=_live_exec_extra_deny,
            ),
            allow_ask=True,
        )
        # This lane runs its own loop rather than an ``AgentLoop``, so it has
        # no harness to borrow the Action role from -- it builds the default
        # one for the single thing the registry asks of it: the judgement this
        # dispatch's Charter carries -- wired the way ``AgentLoop`` wires its
        # own, so a charter's ``checks`` hold on this lane as they do on the
        # forked one.
        # Imported here, not at module scope: ``raven.agent.harness`` reaches
        # this module through ``raven.agent.subagent``'s own package import, so
        # naming it at the top closes a cycle that only shows at first import.
        from raven.agent.harness import DefaultAction

        _verifier = DefaultAction()
        tools = ToolRegistry(permission_gate=gate, verifier_provider=lambda: _verifier)
        tools.set_withheld_source(lambda: _withheld_here(tools, self.mcp_source))
        tools.set_live_config_refresher(refresh_config)
        for wrapper, origin in grant.for_registry():
            tools.register(wrapper, origin=origin)

        def allowed(name: str) -> bool:
            return self.tools_allow is None or name in self.tools_allow

        # Two roots, matching the main loop: the session directory the run works
        # in, and agent home, whose absolute paths this prompt hands out.
        allowed_dirs = (workspace, self.agent_home) if self.restrict_to_workspace else ()
        # follow_binding=False: this run is a background asyncio task that can
        # outlive the turn that spawned it, since SubagentManager.spawn captures
        # the workspace at spawn time, so its tools must fence on the directory
        # captured for this run, not on whatever the ambient workdir binding
        # holds by the time they actually execute.
        if allowed("read_file"):
            tools.register(ReadFileTool(workspace=workspace, allowed_dirs=allowed_dirs, follow_binding=False))
        if allowed("write_file"):
            tools.register(WriteFileTool(workspace=workspace, allowed_dirs=allowed_dirs, follow_binding=False))
        if allowed("edit_file"):
            tools.register(EditFileTool(workspace=workspace, allowed_dirs=allowed_dirs, follow_binding=False))
        if allowed("list_dir"):
            tools.register(ListDirTool(workspace=workspace, allowed_dirs=allowed_dirs, follow_binding=False))
        # The skills agent home holds, read the way the main agent reads them:
        # out of the registry, so a builtin skill's body reaches a run whose
        # file tools are fenced to its own directories. The tool takes the
        # same effective skill list the menu does, so it reads nothing the
        # row or the node left out.
        from raven.memory_engine import LocalSkillCatalog

        skill_catalog = await asyncio.to_thread(
            LocalSkillCatalog,
            self.agent_home,
            start_watcher=False,
            blocklist_reader=lambda: skill_blocklist(_LIVE_CONFIG),
        )
        if allowed("read_skill"):
            from raven.agent.tools.skill_hub import ReadSkillTool

            tools.register(
                ReadSkillTool(
                    registry=skill_catalog.registry,
                    blocklist_reader=lambda: skill_blocklist(_LIVE_CONFIG),
                    allow=self.skills_allow,
                )
            )
        if allowed("exec"):
            tools.register(
                ExecTool(
                    working_dir=str(workspace),
                    timeout=self.exec_config.timeout,
                    restrict_to_workspace=self.restrict_to_workspace,
                    path_append=self.exec_config.path_append,
                    executor=executor,
                    extra_allowed_dirs=allowed_dirs,
                    follow_binding=False,
                )
            )

        def live_key(vendor: str) -> Callable[[], str]:
            # Read on every call, as the main loop's are: a refused key pauses
            # the tool and points the user at the config slot, so the slot has
            # to be what the next call reads -- for all three tools, since all
            # three carry that advice.
            return lambda: live_vendor_key(_LIVE_CONFIG, vendor, boot=self._web_key(vendor))

        # Withheld without a key, same as the main loop: a sub-agent that reaches
        # for a search it cannot run reports the failure to its caller, and that
        # text ends up in the parent turn. The whitelist stacks on top: a
        # whitelisted web_search without a key is still withheld. A vendor that
        # needs no key is registered whether or not a key resolves, the way the
        # main loop offers it.
        if allowed("web_search"):
            search_provider = self.web_search_provider
            web_search = WebSearchTool(
                api_key=live_key(search_provider), proxy=self.web_proxy, provider=search_provider
            )
            if await asyncio.to_thread(lambda: web_search.ready):
                tools.register(web_search)
        if self.image_search and allowed("image_search"):
            picture_vendor = image_search_vendor(self.web_search_provider, self._web_key)
            image_search = ImageSearchTool(
                api_key=live_key(picture_vendor), proxy=self.web_proxy, provider=picture_vendor
            )
            if await asyncio.to_thread(lambda: image_search.api_key):
                tools.register(image_search)
        if allowed("web_fetch"):
            # Both halves are read live, as the main loop's fetch tool reads
            # them: the selection picks the vendor per call and the key is
            # resolved for that vendor, so a key that appears -- or a borrowed
            # one that rotates or is revoked -- reaches the next call rather
            # than the next spawn.
            tools.register(
                WebFetchTool(
                    api_key=lambda: live_vendor_key(
                        _LIVE_CONFIG,
                        self.web_fetch_provider,
                        boot=self._web_key(self.web_fetch_provider),
                    ),
                    proxy=self.web_proxy,
                    provider=lambda: self.web_fetch_provider,
                )
            )
        # The same browser the parent drives, in a tab of this run's own: the
        # tools name the run in flight as their owner, so two sub-agents
        # browsing at once are two tabs, never one page typed into twice.
        from raven.agent.tools.browser import browser_tools

        for tool in browser_tools():
            if allowed(tool.name):
                tools.register(tool)

        # A resumed instance brings its own history, system prompt included;
        # rebuilding the prompt here would append a second system turn. A
        # fresh run's prompt carries the role's skill whitelist.
        if history:
            messages: list[dict[str, Any]] = list(history)
        else:
            prompt = await asyncio.to_thread(
                build_subagent_prompt,
                self.agent_home,
                workspace,
                tools.tool_names,
                self.skills_allow,
                catalog=skill_catalog,
            )
            messages = [{"role": "system", "content": prompt}]
        iteration = 0
        max_iterations = await asyncio.to_thread(self._resolved_max_iterations)
        participants = charter_mod.charter_participants()
        # The question a generated function reads is the task the dispatching
        # model wrote, not the one this lane hands the loop: the charter's
        # preamble is already on ``task`` by the time it arrives, so reading
        # ``task`` would answer on the brief twice over. An older caller that
        # carries no authored task leaves ``task`` in place, and so does one
        # that carries an empty or blank one -- which is no task at all. A
        # task that carries text keeps that text exactly: the indentation of
        # code, YAML and diffs is part of it.
        original_task = authored_task if (authored_task or "").strip() else task

        async def participant_answer(verb: str, *args: Any) -> Any:
            if not participants:
                return None
            try:
                return await getattr(participants[0], verb)(*args)
            except Exception:
                logger.exception("generated charter participant %s raised; treating it as silence", verb)
                return None

        async def participant_step(phase: str, *, response: Any = None) -> StepView:
            with await tools.refresh_live_config():
                defs = tuple(tools.get_definitions())
            return StepView(
                session_key=session_key or task_id,
                iteration=iteration,
                response=response,
                transcript=tuple(messages),
                history=tuple(history or ()),
                turn_base=len(history or ()),
                question=original_task,
                rollbacks=0,
                mode=None,
                mode_overlay=None,
                phase=phase,
                tools=defs,
                max_iterations=max_iterations,
            )

        if participants:
            intake = await participant_answer("intake", task, await participant_step("user_inbound"))
            if isinstance(intake, Mapping):
                if intake.get("reply") is not None:
                    return str(intake["reply"])
                if isinstance(intake.get("text"), str):
                    task = intake["text"]
        messages.append({"role": "user", "content": with_attachment_note(task, media)})
        # Where this run's own turns begin. Taken here rather than assumed to be
        # index 2, because a resumed instance arrives with its whole history in
        # front of the task -- slicing from a constant would replay every earlier
        # node's work as this node's.
        own_turns_from = len(messages)

        async def call_with_usage(call: Awaitable[LLMResponse]) -> LLMResponse:
            # The delegated row carries the child session and bills the parent turn.
            with usage_record.recorded_by_caller() if session_key else nullcontext():
                response = await call
            usage = response.usage or {}
            if response.finish_reason == "error" and not usage:
                activity.note_usage(usage)
            else:
                await activity.note_provider_usage(
                    usage,
                    model=str(model or ""),
                    session_key=session_key,
                    task_id=task_id,
                    counts_known=bool(usage) or response.finish_reason != REASONING_LOOP,
                    finish_reason=response.finish_reason,
                )
            return response

        final_result: str | None = None
        # Whether the run ended on a reply with nothing visible in it, as against
        # running out of rounds: the one wrap-up call below is worded for each,
        # and so is the failure if that call answers nothing either.
        answered_blank = False
        # Whether the rounds ran out with the model still calling tools: the
        # answer is then a wrap-up, and the reply says it is partial.
        ran_out = False
        # Whether the LAST model response of this run was cut at the output
        # ceiling, not whether any was: a round that was cut and then answered
        # in full delivered its answer, and the verdict reading this is asking
        # what the run has to show for itself.
        cut_at_ceiling = False
        # Whether the answer this run hands back was drawn by the stream, and so
        # has already gone out through ``on_delta``: the wrap-up's has not, and
        # neither has a waited-for call's after a cut stream.
        answer_streamed = False
        # How many times a looping thought was dropped and its step asked again.
        redirects = 0
        # What this run has written, so a command of its own that removes one of
        # those files reaches the record. Per run, like everything else here: the
        # backend object is shared and other runs write beside this one.
        removal_watch = RemovalWatch()
        while max_iterations is None or iteration < max_iterations:
            if report and report.requested.is_set():
                break
            iteration += 1
            if participants:
                advice = await participant_answer("advise", await participant_step("iteration"))
                if isinstance(advice, str) and advice:
                    _append_participant_note(messages, advice)
            reply_streamed = False
            with await tools.refresh_live_config():
                tool_definitions = tools.get_definitions()
            if on_delta is None:
                response = await call_with_usage(
                    provider.chat_with_retry(messages=messages, tools=tool_definitions, model=model)
                )
                if response.finish_reason == "error" and not response.has_tool_calls:
                    # The ladder was chat_with_retry's own, so an error here is
                    # one it already gave up on. Raised rather than returned: the
                    # error text would otherwise be the run's answer and the
                    # record would read completed (see SubagentNoAnswerError).
                    verdict = response.error_classification
                    raise SubagentNoAnswerError(
                        "sub-agent's model call failed"
                        + (f" ({verdict.category})" if verdict is not None else "")
                        + ": "
                        + (response.content or "")[:200]
                    )
            else:
                # A spawned run keeps the retry ladder; only a caller that asked
                # to watch the reply form gives it up (a stream that already
                # rendered deltas cannot be retried without duplicating them).
                # The ladder has to be handed over for that to be true: left to
                # the signature's defaults this call reconnected once and waited
                # never, so one dropped stream ended a run with an hour behind it.
                # The generation settings are passed on so this run answers under
                # the same budget as the same instance's spawns -- chat_stream's
                # signature would otherwise cap it at its own literal 4096.
                response = await call_with_usage(
                    stream_llm_call(
                        provider,
                        messages=messages,
                        tools=tool_definitions,
                        model=model,
                        on_token_delta=on_delta,
                        retry_delays=self.retry_delays,
                        retry_after_output=self.retry_after_output,
                        **generation_kwargs(provider),
                    )
                )
                reply_streamed = True
                if response.finish_reason == "error" and not response.has_tool_calls:
                    # An error reply has two sources: a stream that died before
                    # anything deliverable arrived (still retryable), or one that
                    # died after rendering, whose retry ``stream_llm_call`` has
                    # already spent so the same words are not drawn twice. Either
                    # way its text is a diagnostic, not the answer. The failed
                    # call's tokens were still spent -- a cut mid-thought is 11-15k
                    # reasoning tokens -- so they are billed before the reply is
                    # replaced.
                    verdict = response.error_classification
                    if verdict is None and (classify := getattr(provider, "classify_error", None)) is not None:
                        verdict = classify(content=response.content or None)
                    if verdict is None or not verdict.retryable:
                        # A refusal the repo has already decided not to retry -- an
                        # oversized or unsupported image -- is refused the same way
                        # a minute later, so asking the same bytes again is waste and
                        # calling it transport is wrong. The run fails on it.
                        raise SubagentNoAnswerError(
                            "sub-agent's model call failed"
                            + (f" ({verdict.category})" if verdict is not None else "")
                            + ": "
                            + (response.content or "")[:200]
                        )
                    # Retryable, and nothing of it was rendered: asking again through
                    # the waited-for call repeats nothing and gets the retry ladder a
                    # watched reply gave up.
                    logger.warning(
                        "Subagent [{}] streamed reply ended in transport ({}); asking again without the stream",
                        task_id,
                        (response.content or "")[:160],
                    )
                    response = await call_with_usage(
                        provider.chat_with_retry(messages=messages, tools=tool_definitions, model=model)
                    )
                    reply_streamed = False
                    if response.finish_reason == "error" and not response.has_tool_calls:
                        raise SubagentNoAnswerError(
                            "sub-agent's model call failed in transport twice: " + (response.content or "")[:200]
                        )
            looped = response.finish_reason == REASONING_LOOP
            if looped and redirects < MAX_LOOP_REDIRECTS:
                # Dropped, not carried: re-fed, a looping thought is continued. The
                # (empty) assistant keeps the note from following a tool result.
                redirects += 1
                logger.warning("Subagent [{}] reasoning went in circles; asking the step again without it", task_id)
                messages.append(build_assistant_message("(empty)"))
                messages.append({"role": "user", "content": LOOP_REDIRECT_NOTE})
                iteration -= 1
                continue
            if not looped and (recovered := recover_text_tool_calls(response, tool_definitions)) is not None:
                logger.warning(
                    "Subagent [{}] read {} <use_mcp_tool> block(s) in the reply as calls",
                    task_id,
                    len(recovered.tool_calls),
                )
                response = recovered
            cut_at_ceiling = response.truncated
            if response.has_tool_calls:
                # A tool round ends the step and the redirect it spent.
                redirects = 0
                tool_call_dicts = [openai_tool_call(tc) for tc in response.tool_calls]
                messages.append(
                    build_assistant_message(
                        response.content or "",
                        tool_calls=tool_call_dicts,
                        reasoning_content=response.reasoning_content,
                        thinking_blocks=response.thinking_blocks,
                    )
                )
                for call_index, tool_call in enumerate(response.tool_calls):
                    if report and report.requested.is_set():
                        for skipped in response.tool_calls[call_index:]:
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": skipped.id,
                                    "name": skipped.name,
                                    "content": "Skipped because the host requested a final reply.",
                                }
                            )
                        break
                    args_str = json.dumps(tool_call.arguments, ensure_ascii=False)
                    logger.debug("Subagent [{}] executing: {} with arguments: {}", task_id, tool_call.name, args_str)
                    # Before the call, not after: a tool that raises is still
                    # something the sub-agent did, and it is the one a reader
                    # asking "what happened" most needs to see.
                    activity.note_tool_call(tool_call.name)
                    set_current_tool_call_id(tool_call.id)
                    # Only around a command: every other tool reports the file it
                    # touched, and walking the workspace twice per call would cost
                    # a run far more than the one change it could find. Off the
                    # loop, because the walk is tens of milliseconds of it and
                    # every other session on this process waits behind them. The
                    # directory is the one the command runs in, which the tool
                    # itself resolves: the workspace unless the call names another.
                    exec_root = (
                        snapshot.root_for(tools.get(tool_call.name), tool_call.arguments, workspace)
                        if RAVEN_NAME.get(tool_call.name, tool_call.name) == "exec"
                        else None
                    )
                    before_files = await asyncio.to_thread(take_snapshot, exec_root) if exec_root is not None else None
                    with await tools.refresh_live_config():
                        result = await tools.execute(tool_call.name, tool_call.arguments, run_meta=tool_call.run_meta)
                    # What this call already accounted for by name, so the listing
                    # below does not report the same change a second time.
                    accounted: list[str] = []
                    # Settled before this call's own write is noted, so the file
                    # it just wrote is not stat'ed to say it exists.
                    for removal in removal_watch.settle(getattr(result, "removed", ())):
                        accounted.append(removal.path)
                        # No add, and no size: the file is gone, and a zero there
                        # would read as a file that is present and empty.
                        activity.note_file_change(
                            activity.workspace_relative(removal.path, workspace),
                            "delete",
                            0,
                            len((removal.before or "").splitlines()),
                            None,
                        )
                    removal_watch.note_write(getattr(result, "file_change", None))
                    if (file_change := getattr(result, "file_change", None)) is not None:
                        accounted.append(file_change.path)
                        # The op is the tool's, except that a write onto nothing
                        # is a creation: `before is None` is the only record that
                        # the file did not exist, and a reader draws an added file
                        # differently from a rewritten one.
                        add, delete = _file_change_counts(file_change, getattr(result, "diff", None))
                        if "edit" in RAVEN_NAME.get(tool_call.name, tool_call.name):
                            op = "edit"
                        else:
                            op = "add" if file_change.before is None else "write"
                        activity.note_file_change(
                            activity.workspace_relative(file_change.path, workspace),
                            op,
                            add,
                            delete,
                            len(file_change.after.encode("utf-8")),
                        )
                    if before_files is not None:
                        after_files = await asyncio.to_thread(take_snapshot, exec_root)
                        changes = await asyncio.to_thread(
                            activity.compute_snapshot_changes,
                            before_files,
                            after_files,
                            workspace,
                            already=accounted,
                        )
                        activity.apply_snapshot_changes(changes)
                    # Recorded beside the call, so the run's account says how
                    # its calls went and not only that it made them. Through the
                    # registry's own predicate: a call refused before dispatch
                    # comes back as a bare string with no `ok` to read.
                    if call_failed(result):
                        activity.note_tool_failure(tool_call.name)
                    # The subagent's loop is an untrusted-data path too — scrub and
                    # fence its tool output like the main loop does in add_tool_result.
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "name": tool_call.name,
                            "content": wrap_untrusted(
                                str(result)
                                if getattr(result, "agent_output", False)
                                else scrub_tool_output(tool_call.arguments, str(result)),
                                source=tool_call.name,
                            ),
                        }
                    )
                    # In flight, not at the end: the collector is how a panel
                    # watches a running node, and an account that only exists
                    # once the answer does is not a live view of anything. Same
                    # reason the acp lane republishes on every update.
                    blocks_call = getattr(result, "blocks_call", False)
                    if blocks_call:
                        # The siblings in this same response are refused with it:
                        # a refused operation must not be reachable through a
                        # call the model wrote before it knew the answer. They
                        # are answered rather than merely skipped, because the
                        # assistant message above advertises every call id and a
                        # provider that finds one without a matching result
                        # rejects the whole history -- which the next round would
                        # hit on the path where the turn continues.
                        for skipped in response.tool_calls[call_index + 1 :]:
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": skipped.id,
                                    "name": skipped.name,
                                    "content": SKIPPED_AFTER_BLOCKED_CALL,
                                }
                            )
                    activity.note_transcript(messages[own_turns_from:])
                    if blocks_call:
                        # Two decisions: the call is refused either way, and the
                        # continuation says whether the turn survives it.
                        if getattr(result, "continuation", None) is Continuation.ABORT_TURN:
                            raise SubagentActionAbortedError
                        break
                if participants:
                    advice = await participant_answer(
                        "advise", await participant_step("after_iteration", response=response)
                    )
                    if isinstance(advice, str) and advice:
                        _append_participant_note(messages, advice)
            else:
                # A reply with nothing visible in it is no answer, whatever its
                # finish reason says: handed on as "", a spawn records it
                # ``completed`` and a DAG node is left to its judge with nothing
                # to judge (manager.py, dag_runner.py). The wrap-up below already
                # reads its own blank reply as none; the first reply is read the
                # same way. Measured with a real provider: a vendor's reply of
                # one space, or empty, ended the run as the answer after one call.
                # A looped finish whose redirects are spent is still the dropped
                # thought: an inline loop leaves its unclosed ``<think>`` text in
                # the content, so read it as blank and let the wrap-up ask again.
                final_result = response.content if not looped and (response.content or "").strip() else None
                answered_blank = final_result is None
                answer_streamed = reply_streamed and not answered_blank
                break

        if final_result is None:
            # Either the rounds ran out while the model was still calling tools,
            # or it ended its turn with nothing. What it gathered is all in
            # ``messages``, so ask once more with no tools at all: unable to call
            # another, it answers from what it has. Observed need -- a research
            # node spent its whole tool budget on web_fetch and wrote nothing,
            # and the run's whole output was the placeholder that used to sit
            # here.
            reporting = report is not None and report.requested.is_set()
            ran_out = not answered_blank and not reporting
            if reporting and report is not None:
                reason = REPORT_INSTRUCTION
                if tails := await reap_execution(session_key or task_id, report.execution_id):
                    reason += "\n\nOutput from stopped background commands:\n" + wrap_untrusted(tails, source="tool")
            elif answered_blank:
                logger.warning("Subagent [{}] ended its turn with an empty reply; asking once with no tools", task_id)
                reason = "Your reply was empty."
            else:
                logger.warning(
                    "Subagent [{}] used all {} rounds without answering; asking once with no tools",
                    task_id,
                    max_iterations,
                )
                reason = "You have used the whole tool budget for this task."
            wrap_up = await call_with_usage(
                provider.chat_with_retry(
                    messages=[
                        *messages,
                        {
                            "role": "user",
                            "content": (
                                f"{reason} Answer now from what you already gathered above -- no more "
                                "tool calls are available. If it is incomplete, say what you have and "
                                "name what is missing."
                            ),
                        },
                    ],
                    model=model,
                )
            )
            if wrap_up.finish_reason == "error":
                raise SubagentNoAnswerError("sub-agent's wrap-up model call failed: " + (wrap_up.content or "")[:200])
            final_result = (wrap_up.content or "").strip() or None
            if final_result is not None and reporting and (run := activity.current()) is not None:
                run.reported_early = True
            cut_at_ceiling = wrap_up.truncated
        # Reported before the raise below, so a run that ends with no answer at
        # all carries the reason as well -- that is the shape this exists for.
        if cut_at_ceiling:
            activity.note_output_limit()
        if final_result is None and participants:
            salvaged = await participant_answer("salvage", await participant_step("answerless"))
            final_result = salvaged if isinstance(salvaged, str) and salvaged else None
        if final_result is None:
            # Nothing to hand back. Raised rather than returned, so the node
            # fails instead of completing with a sentence the next step would
            # merge as if it were the work. Worded for what happened: a run that
            # answered nothing twice did not use its rounds.
            raise SubagentNoAnswerError(
                "sub-agent's reply was empty, and so was its answer when asked once more"
                if answered_blank
                else f"sub-agent used all {max_iterations} rounds and produced no answer"
            )
        logger.info("Subagent [{}] completed successfully", task_id)
        # The final state of the account, for whoever opens the node later. The
        # loop above already republished it after every tool result, so this call
        # only matters for a run that answered without calling anything -- and
        # for keeping the last write the complete one. The reader supplies the
        # prompt and the answer itself, so only the middle goes here.
        activity.note_transcript(messages[own_turns_from:])
        if on_delta is not None and not answer_streamed:
            # What streams has to end with the reply the record stores: once
            # anything has streamed the turn sends no closing text, so an answer
            # kept from ``on_delta`` would be recorded and never shown.
            await on_delta(final_result)
        # What the instance's own history keeps as its reply.
        kept = final_result
        if ran_out:
            # The ACP backend's partial-turn notice for the same case, so a caller
            # reads a capped run the same way whichever backend ran it. Not kept:
            # it is raven telling the caller about this run, and a resumed
            # instance that read it as its own words could repeat it in a reply
            # that was not cut.
            notice = (
                f"\n\n[raven] The sub-agent used all {max_iterations} tool rounds before finishing; reply is partial."
            )
            if on_delta is not None:
                await on_delta(notice)
            final_result += notice
        if note := grant.note_text():
            notice = f"\n\n[raven] {note}."
            if on_delta is not None:
                await on_delta(notice)
            final_result += notice
            kept += notice
        if on_messages is not None:
            messages.append({"role": "assistant", "content": kept})
            on_messages(messages)
        return final_result
