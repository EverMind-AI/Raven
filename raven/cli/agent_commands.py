"""Top-level ``agent`` command (one-shot ``-m`` mode).

``raven agent -m "..."`` runs a single USER turn through the spine
(submit -> lane -> run_turn -> hub -> CliOutlet) and exits. The
interactive REPL was removed — ``raven tui`` is the interactive
front-end; invoking ``raven agent`` without ``-m`` prints a pointer
and exits non-zero.

``commands.py`` registers the command via :func:`register`.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, NoReturn, TypeVar
from uuid import uuid4

import typer
from loguru import logger
from rich.console import Console
from rich.markdown import Markdown
from rich.text import Text

from raven import __logo__
from raven.agent import turn_clock
from raven.cli._agent_result import AgentExitCode, AgentResult, AgentUsage, failure_exit_code
from raven.cli._helpers import (
    load_runtime_config,
    parse_fake_now,
    print_config_migration_notices,
    print_deprecated_allow_destructive_notice,
    print_deprecated_memory_window_notice,
    report_memory_write_outcome,
)
from raven.contracts.permissions import DecisionSource
from raven.core.provider_stack import build_model_routing
from raven.providers.factory import make_provider
from raven.spine import TurnFailed, TurnOutcome
from raven.spine.turn import TurnReport
from raven.utils.workspace import sync_workspace_templates

console = Console()


#: How long a quiet moment has to last before the launcher calls the work done.
_BACKGROUND_SETTLE_S = 2.0
#: How often the launcher asks whether that work is still there.
_BACKGROUND_POLL_S = 1.0


def _report_refusals(refusals: list) -> bool:
    """Say which calls the gate turned down, once, after the reply.

    Deduplicated by action: a refused call the model repeats is refused again
    with an "earlier in this turn" reason, and that is one refusal to a reader.
    Only a refusal nobody could answer sets the exit code; a builtin or user
    deny rule is the policy the operator chose, doing what it was set to do.
    """
    from rich.markup import escape

    from raven.contracts.permissions import DecisionSource

    seen: dict[tuple[str, str], object] = {}
    for refusal in refusals:
        seen.setdefault((refusal.tool_name, refusal.action), refusal)
    if not seen:
        return False
    unattended = [r for r in refusals if r.source == DecisionSource.UNATTENDED.value]
    console.print()
    console.print(f"[yellow]{len(seen)} action(s) were refused in this run:[/yellow]")
    for refusal in seen.values():
        action = refusal.action if len(refusal.action) <= 160 else refusal.action[:157] + "..."
        console.print(f"  - {escape(refusal.tool_name)}: {escape(action)}")
        console.print(f"    [dim]{escape(refusal.reason[:200])}[/dim]")
    if unattended:
        console.print(
            "[yellow]A one-shot run has nobody to approve a call. Re-run with "
            "--permission-mode full to allow what needed approval.[/yellow]"
        )
    return bool(unattended)


def _report_unanswered(questions: list) -> None:
    """Say which questions nobody could answer, once, after the reply.

    Deduplicated by the question text: a repeat is the same question to a
    reader. This does not change the exit code. The turn continued, which is
    what the model was told to do; a refusal is the run that did not.
    """
    from rich.markup import escape

    seen: dict[str, object] = {}
    for item in questions:
        text = str(getattr(item, "question", "") or "").strip()
        if text:
            seen.setdefault(text, item)
    if not seen:
        return
    console.print()
    console.print(f"[yellow]{len(seen)} question(s) went unanswered in this run:[/yellow]")
    for text in seen:
        shown = text if len(text) <= 160 else text[:157] + "..."
        console.print(f"  - {escape(shown)}")
    console.print(
        "[yellow]A one-shot run has nobody to answer a question. "
        "The model was told to proceed with its best judgment.[/yellow]"
    )


def _one_shot_lanes(conversation: str) -> set[str]:
    """The conversation's own lane plus the lane a sub-agent follow-up lands on."""
    return {conversation, "cli:direct"}


async def _wait_for_background_work(
    agent_loop, scheduler, conversation: str, *, execution_id: str | None = None
) -> None:
    """Wait for running sub-agents, this session's background commands, and the turns they start.

    A sub-agent completion submits a ``SUBAGENT`` turn after its running count
    drops, so the short second check closes that hand-off gap. A held
    unprompted report still inside its debounce window is not counted here.

    Background commands are counted on their own: a command adopted past its
    limit outlives the call that started it, and returning before it ends
    would leave the reader with a task id and no output.

    ``execution_id`` narrows that count to the commands this execution started.
    A one-shot deadline passes it because it owns only the primary turn's work:
    a sub-agent's commands belong to the sub-agent's own execution, and a
    follow-up turn carries no report at all, so neither is waited for here. The
    lane checks below still cover their turns; only their commands are outside
    this wait.
    """
    from raven.agent.tools import background_exec

    subagents = getattr(agent_loop, "subagents", None)
    lanes = _one_shot_lanes(conversation)
    selection = {"execution_id": execution_id} if execution_id is not None else {}

    async def background_running() -> bool:
        return bool(
            await asyncio.to_thread(
                background_exec.running,
                session_key=conversation,
                **selection,
            )
        )

    def other_busy() -> bool:
        if subagents is None:
            return any(scheduler.has_inflight(lane) for lane in lanes)
        return subagents.get_running_count() > 0 or any(scheduler.has_inflight(lane) for lane in lanes)

    async def busy() -> bool:
        if await background_running():
            return True
        return other_busy()

    if subagents is None and not await background_running():
        return
    while True:
        if not await busy():
            await asyncio.sleep(_BACKGROUND_SETTLE_S)
            if not await busy():
                return
        await asyncio.sleep(_BACKGROUND_POLL_S)


async def _reap_follow_up_commands(conversation: str, *, report_until: float) -> None:
    """Kill the detached commands a follow-up turn left, before shutdown.

    A follow-up turn carries no report, so its commands are recorded with
    ``execution_id=None`` and the execution-scoped reap never sees them.
    Cancelling its lane stops the turn, not a detached process, and the atexit
    reaper only runs on a normal exit; a launcher kill at the deadline would
    leave the command running. The answer is already filed, so reaping these
    does not change the outcome.
    """
    from raven.agent.tools import background_exec

    reaping = asyncio.timeout(max(0.0, report_until - time.monotonic()))
    try:
        async with reaping:
            leftovers = [
                task for task in await background_exec.live_records(conversation) if task.get("execution_id") is None
            ]
            for task in leftovers:
                await asyncio.to_thread(background_exec.reap, task["task_id"], force=True, data=task)
    except TimeoutError:
        if not reaping.expired():
            raise
        logger.warning("one-shot cleanup ran out of reporting time before reaping follow-up commands")


async def _finish_background_work(
    agent_loop, scheduler, conversation: str, *, budget: turn_clock.OneShotBudget, execution_id: str
) -> bool:
    """Stop what the deadline interrupts, keeping the same execution scope as the wait.

    The wait and the first reap stay within this execution: a sub-agent's
    commands belong to the sub-agent's own execution. A follow-up turn carries
    no report, so its commands are recorded with no execution id and the lane
    check stops the turn but not the detached process; those are reaped on
    both exits, within the report window.
    """
    from raven.agent.tools import background_exec

    wait = asyncio.timeout(max(0.0, budget.work_until - time.monotonic()))
    try:
        async with wait:
            await _wait_for_background_work(agent_loop, scheduler, conversation, execution_id=execution_id)
        await _reap_follow_up_commands(conversation, report_until=budget.report_until)
        return False
    except TimeoutError:
        if not wait.expired():
            raise
    try:
        running = await background_exec.live_records(conversation, execution_id=execution_id)
        # reap only checks liveness and signals the process group, then returns; the
        # thread keeps that probe and the signal off the event loop, whose budget is
        # the one reserved for reporting and persistence.
        for task in running:
            await asyncio.to_thread(background_exec.reap, task["task_id"], force=True, data=task)
        stopped = bool(running)
    except Exception:
        # Reached only after the wait above expired, so work was still running at
        # the deadline. A scan that fails cannot prove there was none, and calling
        # that run completed would tell a verifier the opposite of what happened.
        logger.exception("one-shot cleanup could not scan for running commands; keeping the deadline stop")
        stopped = True
    # The caller has filed the turn's answer before calling this, so a fault
    # below costs the cleanup, never the result -- but it must not also discard
    # a stop this function already saw, or a run the deadline did cut would be
    # reported as completed.
    try:
        subagents = getattr(agent_loop, "subagents", None)
        if subagents is not None and subagents.get_running_count():
            cancel = asyncio.timeout(max(0.0, budget.report_until - time.monotonic()))
            try:
                async with cancel:
                    cancelled = await subagents.cancel_by_session(
                        conversation, reason="the one-shot deadline was reached"
                    )
                    stopped = bool(cancelled) or stopped
            except TimeoutError:
                if not cancel.expired():
                    raise
                stopped = True
        # A sub-agent's follow-up turn outlives the running count that scheduled
        # it: the checks above can see an idle record set and no running
        # sub-agent while the turn is already on its lane.
        lanes = _one_shot_lanes(conversation)
        if any(scheduler.has_inflight(lane) or scheduler.is_busy(lane) for lane in lanes):
            for lane in lanes:
                scheduler.cancel_conversation(lane)
            stopped = True
        await _reap_follow_up_commands(conversation, report_until=budget.report_until)
    except Exception:
        # Reached only after the wait above expired, so work was still running at
        # the deadline. A cleanup that faults cannot prove it had ended, and
        # calling the run completed would tell a verifier the opposite of what
        # happened.
        logger.exception("one-shot cleanup failed after the deadline; keeping the deadline stop")
        stopped = True
    return stopped


async def _settle_one_shot_outcome(
    agent_loop,
    scheduler,
    conversation: str,
    outcome: TurnOutcome | TurnFailed | None,
    budget: turn_clock.OneShotBudget | None,
    report: TurnReport | None,
    checkpoint: Callable[[TurnOutcome | TurnFailed | None], None],
) -> TurnOutcome | TurnFailed | None:
    if budget is None or report is None:
        await _wait_for_background_work(agent_loop, scheduler, conversation)
        return outcome
    # Filed before the drain: the launcher may kill this process during shutdown,
    # and a cleanup that fails must not cost the result already answered.
    checkpoint(outcome)
    try:
        stopped = await _finish_background_work(
            agent_loop, scheduler, conversation, budget=budget, execution_id=report.execution_id
        )
    except Exception:
        # The turn's own answer is filed already. A cleanup fault must not fail
        # the process, or the launcher discards that result as unmatched.
        logger.exception("one-shot background cleanup failed; keeping the filed result")
        return outcome
    if stopped and isinstance(outcome, TurnOutcome) and outcome.status == "completed":
        outcome = replace(outcome, status="interrupted", stopped_by="wall_clock")
    checkpoint(outcome)
    return outcome


def _usage_tracking_on(raven_config: Any) -> bool:
    """Whether this config installs the tracker that writes the usage rows.

    Read from the block the strategy stack is built from, so ``--usage-dir``
    answers for the tracker that would actually record the calls.
    """
    token_wise = getattr(raven_config, "token_wise", None)
    return bool(getattr(token_wise, "enabled", True) and getattr(token_wise, "usage_tracking", True))


def _read_one_shot_settings(
    configuration_failure: Callable[[Exception], NoReturn],
    *,
    usage_tracking: bool,
) -> tuple[turn_clock.OneShotBudget | None, str | None]:
    budget_raw = os.environ.pop(turn_clock.ONE_SHOT_BUDGET_ENV, None)
    telemetry_dir = os.environ.pop(turn_clock.ONE_SHOT_USAGE_DIR_ENV, None)
    # The flag promises a file of usage rows. With tracking switched off no
    # tracker writes them, so the directory would stay empty without a word.
    if telemetry_dir is not None and not usage_tracking:
        configuration_failure(ValueError("--usage-dir requires TokenWise usage tracking to be enabled"))
    try:
        budget = turn_clock.OneShotBudget.decode(budget_raw) if budget_raw is not None else None
    except (ValueError, OverflowError):
        configuration_failure(ValueError("Invalid one-shot deadline"))
    return budget, telemetry_dir


def _checkpoint_one_shot_result(
    outcome: TurnOutcome | TurnFailed | None,
    *,
    refused: Callable[[], bool],
    build_result: Callable[[TurnOutcome | TurnFailed | None, bool], AgentResult],
    write_result: Callable[[AgentResult], int],
) -> None:
    """File the timed result before the launcher can kill the process during shutdown."""
    write_result(build_result(outcome, refused()))


def _unattended_refusal(runner_ref: list[Any]) -> bool:
    """Whether this run refused a call because nobody was there to approve it.

    ``runner_ref`` is filled when the spine is built, before the first turn
    runs, so an empty list means no runner exists and nothing can be refused.
    """
    if not runner_ref:
        return False
    return any(item.source == DecisionSource.UNATTENDED.value for item in runner_ref[0].refusals())


def _all_refusals(refusals: list, runner_ref: list[Any]) -> list:
    """Every refusal this run made, from either record of them.

    ``teardown`` hands its copy over only after the scheduler has shut down, and
    a fault in any shutdown step ahead of that skips the hand-over. The runner
    keeps every turn it bound from the moment the spine was built, so its list
    is complete then too; extending with it re-adds only what the callback
    already passed on, which ``_report_refusals`` collapses.
    """
    if runner_ref:
        refusals.extend(runner_ref[0].refusals())
    return refusals


def _one_shot_result(
    outcome: TurnOutcome | TurnFailed | None,
    refused: bool,
    *,
    model: str,
    tracker: Any,
    started: float,
    turn_failures: list[TurnOutcome | TurnFailed],
    deadline_enabled: bool,
) -> AgentResult:
    """The result record for one one-shot outcome, read from this run's tracker and clock."""
    return AgentResult.from_outcome(
        outcome,
        refused=refused,
        model=model,
        usage=AgentUsage.from_snapshot(tracker.snapshot()) if tracker is not None else None,
        elapsed_ms=int((time.monotonic() - started) * 1000),
        turn_failures=turn_failures,
        deadline_enabled=deadline_enabled,
    )


def _one_shot_report(budget: turn_clock.OneShotBudget | None) -> TurnReport | None:
    """The report a timed run files its progress into; an untimed run has none."""
    return TurnReport(uuid4().hex) if budget is not None else None


async def _shutdown_after_one_shot(
    hub: Any, teardown: Callable[[], Awaitable[None]], agent_loop: Any, *, result_filed: bool
) -> None:
    """Finish the one-shot shutdown without letting one step cost the result.

    ``result_filed`` says a result file is already on disk: a timed run that
    also named ``--result-json`` writes its checkpoint before any shutdown step,
    and the launcher reads that file only when the exit code matches the
    process. Such a run's shutdown error has to be logged and skipped rather
    than raised; each step still gets its turn, and the caller still writes the
    final result. A run with no result file has nothing to protect -- the
    launcher's budget alone files none -- so its shutdown keeps failing the
    process the way it did before the deadline existed.
    """
    steps: tuple[tuple[str, Callable[[], Awaitable[None]]], ...] = (
        ("render barrier", lambda: hub.wait_idle("cli")),
        ("spine teardown", teardown),
        ("MCP shutdown", agent_loop.close_mcp),
    )
    for label, step in steps:
        if not result_filed:
            await step()
            continue
        try:
            await step()
        except Exception:
            logger.exception("one-shot {} failed during shutdown; the result is still written", label)


def _print_turn_failure(text: str) -> None:
    """Render a failed turn without the reply banner."""
    from rich.markup import escape

    if _print_llm_error(text):
        return
    console.print()
    console.print(f"[red]Error: turn failed: {escape(text[:200])}[/red]")
    console.print()


def _print_agent_response(response: str, render_markdown: bool) -> None:
    """Render assistant response with consistent terminal styling.

    ``--no-markdown`` prints the reply soft-wrapped, which means the console
    inserts no newlines of its own. It matters for a caller that parses what a
    one-shot printed: hard-wrapping at the terminal width puts a line break
    inside a JSON string literal, and the reply stops being parseable at all.
    """
    content = response or ""
    console.print()
    console.print(f"[cyan]{__logo__} Raven[/cyan]")
    if render_markdown:
        console.print(Markdown(content))
    else:
        console.print(Text(content), soft_wrap=True)
    console.print()


def _parse_fake_now_or_report(
    fake_now: str | None,
    setup_failure: Callable[[str, AgentExitCode], None],
):
    try:
        return parse_fake_now(fake_now)
    except typer.BadParameter:
        setup_failure("usage", AgentExitCode.USAGE)
        raise


def _resolve_session_or_report(
    manager: Any,
    value: str,
    setup_failure: Callable[[str, AgentExitCode], None],
) -> str:
    from raven.cli.session_commands import resolve_session

    try:
        return resolve_session(manager, value)
    except typer.Exit:
        setup_failure("usage", AgentExitCode.USAGE)
        raise typer.Exit(AgentExitCode.USAGE) from None


def _resolve_session_key_or_report(
    manager: Any,
    value: str,
    setup_failure: Callable[[str, AgentExitCode], None],
) -> str:
    from raven.cli.session_commands import resolve_session_cross_channel

    try:
        return resolve_session_cross_channel(manager, value)
    except typer.BadParameter:
        setup_failure("usage", AgentExitCode.USAGE)
        raise


_T = TypeVar("_T")


def _guarded_setup(setup: Callable[[], _T], fail: Callable[[Exception], NoReturn]) -> _T:
    """Run one local setup step, turning its OSError/ValueError into the
    classified configuration failure instead of a traceback that skips the
    requested result file."""
    try:
        return setup()
    except (OSError, ValueError) as exc:
        fail(exc)


def _print_llm_error(content: str) -> str | None:
    """Render a provider error as a diagnosis + fix hint instead of a fake
    agent reply. Returns its category when handled.

    The detail is printed whole: it arrives already cut to
    ``providers.base.LLM_ERROR_DETAIL_MAX`` by the sentence's own constructor,
    and a second bound here would only be a second number to keep in step."""
    from rich.markup import escape

    from raven.providers.base import parse_llm_error
    from raven.providers.error_hints import provider_error_hint

    parsed = parse_llm_error(content)
    if parsed is None:
        return None
    category, provider, detail = parsed
    console.print()
    if category == "auth":
        # No status code here: the auth bucket also fires on 403, on
        # PermissionDeniedError and on substring matches, so naming one would
        # be a guess. The detail carries the provider's own reason instead.
        where = f" ({escape(provider)})" if provider else ""
        console.print(f"[red]Error: provider rejected the credentials{where}: {escape(detail)}[/red]")
    else:
        console.print(f"[red]Error: LLM call failed ({escape(category)}): {escape(detail)}[/red]")
    hint = provider_error_hint(category, provider, surface="cli")
    if hint:
        console.print(escape(hint))
    console.print()
    return category


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


async def _ensure_required_tool(agent_loop: Any, name: str | None, fail: Callable[[Exception], NoReturn]) -> None:
    """Connect the requested MCP tool before a one-shot turn freezes its tool inventory."""
    if not name or agent_loop.tools.offers_by_name(name):
        return
    try:
        async with asyncio.timeout(30):
            await agent_loop._start_executor()
            await agent_loop._connect_mcp()
    except TimeoutError:
        pass
    if not agent_loop.tools.offers_by_name(name):
        await agent_loop.close_mcp()
        await agent_loop.close_executor()
        fail(ValueError(f"Required tool unavailable: {name}"))


def register(app: typer.Typer) -> None:
    """Attach the ``agent`` command to ``app``."""

    @app.command()
    def agent(
        message: str = typer.Option(None, "--message", "-m", help="Message to send to the agent"),
        message_file: Path | None = typer.Option(
            None,
            "--message-file",
            help=(
                "Read the message from this file instead of the command line. An unattended "
                "driver should prefer it: a prompt passed with -m sits in this process's argv, "
                "where every other process in the sandbox can read it -- and be killed by it, "
                "if something in the run matches on a command line."
            ),
        ),
        permission_mode: str | None = typer.Option(
            None,
            "--permission-mode",
            help=(
                "How this turn reads the ask tier: ask, smart or full. A one-shot has nobody to "
                "ask, so a call routed to approval fails closed, is listed after the reply, and "
                "makes the run exit 3; `full` is how an unattended driver says it accepts that. "
                "Builtin denies and user deny rules hold regardless."
            ),
        ),
        session_id: str | None = typer.Option(
            None,
            "--session",
            "-s",
            help=(
                "Full session key (channel:chat_id), any channel. By default "
                "a fresh cli session is minted per invocation. The legacy "
                "'direct' session remains reachable via --resume direct."
            ),
        ),
        continue_: bool = typer.Option(False, "--continue", "-c", help="Continue the most recent cli session"),
        resume: str | None = typer.Option(None, "--resume", "-r", help="Resume session by bare id or unique prefix"),
        workspace: str | None = typer.Option(
            None,
            "--workspace",
            "-w",
            help="Working directory for this run (default: current directory)",
        ),
        home: str | None = typer.Option(
            None,
            "--home",
            help="Agent home directory (memory, skills, transcripts)",
        ),
        config: str | None = typer.Option(None, "--config", help="Config file path"),
        result_json: Path | None = typer.Option(None, "--result-json", help="Write the one-shot result as JSON."),
        markdown: bool = typer.Option(True, "--markdown/--no-markdown", help="Render assistant output as Markdown"),
        logs: bool = typer.Option(False, "--logs/--no-logs", help="Show Raven runtime logs during chat"),
        require_tool: str | None = typer.Option(
            None,
            "--require-tool",
            help="Wait for a configured tool before starting this one-shot turn",
        ),
        fake_now: str | None = typer.Option(
            None,
            "--fake-now",
            help=(
                "ISO-8601 timestamp to freeze 'now' for the Sentinel stack. "
                "Used by the proactivity-eval subprocess harness; leave unset "
                "for normal operation."
            ),
        ),
    ):
        """Run a one-shot agent turn (requires -m); interactive chat lives in `raven tui`."""
        started = time.monotonic()

        def write_result(result: AgentResult) -> int:
            try:
                result.write(result_json)
            except OSError as exc:
                Console(stderr=True).print(f"Error writing --result-json: {exc}", style="red", markup=False)
                return result.exit_code or AgentExitCode.CONFIGURATION
            return result.exit_code

        def setup_failure(category: str, code: AgentExitCode) -> None:
            if result_json is not None:
                write_result(
                    AgentResult(
                        status="error",
                        exit_code=code,
                        error_category=category,
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
                )

        def bad_parameter(detail: str) -> NoReturn:
            setup_failure("usage", AgentExitCode.USAGE)
            raise typer.BadParameter(detail)

        def configuration_failure(exc: Exception) -> NoReturn:
            Console(stderr=True).print(str(exc), style="red", markup=False)
            setup_failure("configuration", AgentExitCode.CONFIGURATION)
            raise typer.Exit(AgentExitCode.CONFIGURATION) from None

        if sum((session_id is not None, continue_, resume is not None)) > 1:
            bad_parameter("--session, --continue and --resume are mutually exclusive")

        if message is not None and message_file is not None:
            bad_parameter("--message and --message-file are mutually exclusive")
        if message_file is not None:
            try:
                message = message_file.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as error:
                bad_parameter(f"--message-file: {error}")
            if not message.strip():
                bad_parameter(f"--message-file: {message_file} is empty")

        if permission_mode is not None:
            from raven.contracts.permissions import PermissionMode

            try:
                permission_mode = PermissionMode(permission_mode.strip().lower()).value
            except ValueError:
                allowed = ", ".join(mode.value for mode in PermissionMode)
                bad_parameter(f"--permission-mode: expected one of {allowed}")

        if message is None:
            console.print(
                "[yellow]The interactive REPL was removed. Use [bold]raven tui[/bold] "
                'for interactive chat, or [bold]raven agent -m "..."[/bold] for a '
                "one-shot turn.[/yellow]"
            )
            setup_failure("usage", AgentExitCode.USAGE)
            raise typer.Exit(AgentExitCode.USAGE)

        now_fn = _parse_fake_now_or_report(fake_now, setup_failure)

        from raven.agent.loop.bundles import HostWiring, TurnPolicy
        from raven.agent.loop.recovery import limits_from_defaults
        from raven.config.loader import ConfigReadError
        from raven.config.raven import load_raven_config
        from raven.core.engine_stack import build_local_sessions
        from raven.core.proactive_stack import (
            attach_sentinel_decision_consumer,
            attach_sentinel_spawn,
            build_sentinel_stack,
            sentinel_hooks,
        )
        from raven.providers.errors import MissingCredentialsError
        from raven.session.manager import new_chat_id

        # load_runtime_config must run FIRST: it calls set_config_path() so
        # that subsequent load_raven_config() reads from --config, not the
        # default ~/.raven/config.json. Otherwise skill_forge / sentinel
        # from --config are silently ignored.
        try:
            config = load_runtime_config(config, home=home)
            ec_config = load_raven_config()
            print_deprecated_memory_window_notice(config)
            print_deprecated_allow_destructive_notice(config)
            print_config_migration_notices()
            sync_workspace_templates(config.workspace_path, notify=lambda m: console.print(f"  [dim]{m}[/dim]"))
        except typer.Exit:
            setup_failure("configuration", AgentExitCode.CONFIGURATION)
            raise typer.Exit(AgentExitCode.CONFIGURATION) from None
        except (ConfigReadError, OSError, ValueError) as exc:
            configuration_failure(exc)
        sentinel_cfg = ec_config.sentinel

        try:
            provider = make_provider(config)
        except MissingCredentialsError as exc:
            console.print(f"Error: {exc.summary}.", style="red", markup=False)
            if exc.remedy:
                console.print(exc.remedy, markup=False)
            category = "configuration" if exc.category in {"address", "other", "not_configured"} else "auth"
            code = failure_exit_code(category)
            setup_failure(category, code)
            raise typer.Exit(code) from None
        except (OSError, ValueError) as exc:
            configuration_failure(exc)
        # Model routing (config.routing). Returns the provider unchanged when
        # routing is disabled, and wraps it for the knn backend so routed model
        # names reach their own endpoints.
        router, provider = _guarded_setup(lambda: build_model_routing(config, provider), configuration_failure)
        try:
            session_manager, workdir_resolver = build_local_sessions(config, workspace=workspace)
        except ValueError as e:
            bad_parameter(str(e))
        except OSError as exc:
            configuration_failure(exc)

        # New-session-by-default: independent one-shots don't bleed into each other.
        if resume is not None:
            session_id = _resolve_session_or_report(session_manager, resume, setup_failure)
        elif continue_:
            # Scoped to this checkout: resuming must not reopen a conversation
            # started elsewhere just because it is the newer one.
            recent = session_manager.find_most_recent_chat_id("cli", this_project_only=True)
            if recent is None:
                console.print("[dim]no previous cli session — starting fresh[/dim]")
                recent = new_chat_id()
            session_id = f"cli:{recent}"
        elif session_id is None:
            session_id = f"cli:{new_chat_id()}"
        else:
            session_id = _resolve_session_key_or_report(session_manager, session_id, setup_failure)

        if permission_mode is not None:
            from raven.permissions import set_session_mode

            _guarded_setup(lambda: set_session_mode(session_id, permission_mode), configuration_failure)

        # Build Sentinel stack if enabled — same wiring gateway uses, so the two
        # processes share state via ~/.raven/sentinel/state.json. Discover
        # triggers are dispatcher-side: only the gateway has real channel
        # adapters, so this process must NOT drain them or feishu/slack triggers
        # get consumed without delivery.
        sentinel_runner, sentinel_response_modifier, sentinel_on_user_inbound = _guarded_setup(
            lambda: build_sentinel_stack(
                config,
                sentinel_cfg,
                session_manager,
                provider,
                now_fn=now_fn,
                include_discover_triggers=False,
            ),
            configuration_failure,
        )

        if logs:
            logger.enable("raven")
        else:
            logger.disable("raven")

        # Build the plugin-provided memory backend (the bundled
        # everos backend by default). Returns ``None`` when no plugin
        # contributes the configured backend name — AgentLoop then runs
        # without a memory backend. Lifecycle (start /
        # stop) is handled in ``run_once`` so the awaits land in the
        # right event loop context.
        # Build the plugin registry once and reuse it for both the memory
        # backend and the plugin-contributed tools so discovery/activation
        # runs a single time.
        from raven.core.runtime import build_runtime

        runtime = _guarded_setup(
            lambda: build_runtime(
                config,
                ec_config,
                provider=provider,
                session_manager=session_manager,
                router=router,
                workdir_resolver=workdir_resolver,
                policy=TurnPolicy(
                    now_fn=now_fn,
                    max_iterations=config.agents.defaults.max_tool_iterations,
                    empty_recovery=limits_from_defaults(config.agents.defaults),
                    interactive=False,
                ),
                host=HostWiring(
                    notify=lambda m: console.print(m, style="yellow", markup=False),
                    channels_config=config.channels,
                    hooks=sentinel_hooks(sentinel_on_user_inbound, sentinel_response_modifier),
                ),
            ),
            configuration_failure,
        )
        agent_loop = runtime.loop
        backend = runtime.backend
        attach_sentinel_spawn(sentinel_runner, agent_loop)
        attach_sentinel_decision_consumer(sentinel_runner, agent_loop, sentinel_cfg=sentinel_cfg)
        # One-shot mode has no real ChannelManager — provide a minimal shim
        # that reports "cli" as the sole enabled channel so sentinel
        # (sentinel:direct) resolution targets the terminal instead of being
        # dropped.
        from types import SimpleNamespace

        cli_shim = SimpleNamespace(enabled_channels=["cli"])
        if sentinel_runner is not None:
            sentinel_runner.set_channel_manager(cli_shim)

        # Show spinner when logs are off (no output to miss); skip when logs are on
        def _thinking_ctx():
            if logs:
                from contextlib import nullcontext

                return nullcontext()
            return console.status("[dim]Raven is thinking...[/dim]", spinner="dots")

        # Single message mode — one USER turn through spine (submit -> lane ->
        # run_turn -> hub -> CliOutlet), with the cli/direct defaults
        # (channel="cli", chat_id="direct", session_key=session_id). Progress
        # renders via the CliOutlet, gated by the same two config flags the
        # gateway honors (send_progress / send_tool_hints).
        from raven.cli._one_shot_spine import build_one_shot_spine
        from raven.spine import ChatType, Origin, Source, TurnRequest
        from raven.token_wise.usage_context import bind_telemetry_dir

        budget, telemetry_dir = _read_one_shot_settings(
            configuration_failure, usage_tracking=_usage_tracking_on(ec_config)
        )

        refusals: list = []
        runner_ref: list[Any] = []

        unanswered: list = []
        turn_failures: list[TurnOutcome | TurnFailed] = []
        strategies = getattr(agent_loop, "strategies", None)
        tracker = strategies.get("usage_tracker") if result_json is not None and strategies is not None else None

        result_from_outcome = partial(
            _one_shot_result,
            model=config.agents.defaults.model,
            tracker=tracker,
            started=started,
            turn_failures=turn_failures,
            deadline_enabled=budget is not None,
        )

        checkpoint = partial(
            _checkpoint_one_shot_result,
            refused=partial(_unattended_refusal, runner_ref),
            build_result=result_from_outcome,
            write_result=write_result,
        )

        async def run_once() -> TurnOutcome | TurnFailed | None:
            # Bring the memory-backend plugin online before any turn
            # runs. ``backend`` is ``None`` when no plugin is wired.
            if backend is not None:
                try:
                    await backend.start()
                except Exception:
                    logger.exception(
                        "memory backend start failed; continuing with legacy memory path",
                    )
            try:
                await _ensure_required_tool(agent_loop, require_tool, configuration_failure)
                # Build inside the running loop: Scheduler pins its home loop in
                # __init__, so build_one_shot_spine must not run in the sync prologue.
                ch = agent_loop.channels_config
                scheduler, hub, teardown = build_one_shot_spine(
                    agent_loop,
                    "cli",
                    lambda t: _print_agent_response(t, render_markdown=markdown),
                    render_notice=lambda c: console.print(f"  [dim]↳ {c}[/dim]"),
                    render_error=_print_turn_failure,
                    send_progress=bool(ch.send_progress) if ch else False,
                    send_tool_hints=bool(ch.send_tool_hints) if ch else False,
                    on_refusals=refusals.extend,
                    on_unanswered=unanswered.extend,
                    on_failure=turn_failures.append,
                    on_runner=runner_ref.append,
                )
                # Wire submit so a sub-agent's completion can schedule its
                # follow-up turn. There is no hard exit here: the one-shot
                # awaits the turn, the wait below drains the running sub-agent
                # work and the turns already submitted, and only then does
                # teardown run.
                agent_loop.subagents.set_submit(scheduler.submit)
                report = _one_shot_report(budget)
                with _thinking_ctx():
                    handle = scheduler.submit(
                        TurnRequest(
                            origin=Origin.USER,
                            source=Source(
                                channel="cli",
                                chat_id="direct",
                                sender_id="user",
                                chat_type=ChatType.DM,
                            ),
                            text=message,
                            conversation=session_id,
                            report=report,
                        )
                    )
                    outcome = await _settle_one_shot_outcome(
                        agent_loop, scheduler, session_id, await handle.result(), budget, report, checkpoint
                    )
                await _shutdown_after_one_shot(
                    hub, teardown, agent_loop, result_filed=budget is not None and result_json is not None
                )
                return outcome
            finally:
                # The loop's skill watcher is a daemon thread parked inside
                # watchfiles' Rust watch(); left running, Py_FinalizeEx tears
                # the interpreter down under that call and a one-shot that
                # rendered its whole turn still exits 139.
                agent_loop.context.skills.stop_file_watcher()
                if backend is not None:
                    try:
                        # Drain queued writes first: stopping the backend
                        # closes the HTTP client they still need.
                        drain_outcome = await agent_loop.drain_backend_stores()
                        report_memory_write_outcome(drain_outcome, console)
                        await backend.stop()
                    except Exception:
                        logger.exception(
                            "memory backend stop failed; continuing shutdown",
                        )

        try:
            with turn_clock.one_shot_budget_scope(budget), bind_telemetry_dir(telemetry_dir):
                outcome = asyncio.run(run_once())
        except KeyboardInterrupt:
            outcome = None
        refused = _report_refusals(_all_refusals(refusals, runner_ref))
        _report_unanswered(unanswered)
        code = write_result(result_from_outcome(outcome, refused=refused))
        if code:
            raise typer.Exit(code)


__all__ = ["register"]
