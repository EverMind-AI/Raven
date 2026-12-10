"""Machine-readable one-shot agent results shared by the CLI and its launcher."""

from collections.abc import Sequence
from enum import IntEnum
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel

from raven.contracts.token_strategy import UsageSnapshot
from raven.spine.events import TurnFailed
from raven.spine.runner import TurnOutcome
from raven.utils.atomic_io import atomic_replace

_Status = Literal["completed", "interrupted", "error", "cancelled"]


class AgentExitCode(IntEnum):
    """Stable process codes for one-shot agent drivers."""

    COMPLETED = 0
    FAILED = 1
    USAGE = 2
    ACTIONS_REFUSED = 3
    AUTH = 10
    BILLING = 11
    PROVIDER_FAILURE = 12
    MODEL_UNAVAILABLE = 13
    CONTEXT_OVERFLOW = 14
    CONFIGURATION = 15
    TIMEOUT = 124
    CANCELLED = 130


_PROVIDER_EXIT_CODES = {
    "auth": AgentExitCode.AUTH,
    "billing": AgentExitCode.BILLING,
    "first_byte_timeout": AgentExitCode.PROVIDER_FAILURE,
    "stream_idle_timeout": AgentExitCode.PROVIDER_FAILURE,
    "network": AgentExitCode.PROVIDER_FAILURE,
    "rate_limit": AgentExitCode.PROVIDER_FAILURE,
    "server": AgentExitCode.PROVIDER_FAILURE,
    "upstream_transport_failure": AgentExitCode.PROVIDER_FAILURE,
    "model_unavailable": AgentExitCode.MODEL_UNAVAILABLE,
    "context_overflow": AgentExitCode.CONTEXT_OVERFLOW,
    "configuration": AgentExitCode.CONFIGURATION,
    "protocol_mismatch": AgentExitCode.CONFIGURATION,
}

_ANSWERLESS_CATEGORIES = {"empty", "post_tool_empty", "thinking_only", "truncated", "refusal", "turn_failed"}


def failure_exit_code(category: str | None) -> AgentExitCode:
    return _PROVIDER_EXIT_CODES.get(category or "", AgentExitCode.FAILED)


def _failure_category(outcome: TurnOutcome | TurnFailed) -> str:
    if outcome.failure:
        return outcome.failure
    if isinstance(outcome, TurnFailed) and not outcome.reported:
        return "runtime_error"
    return "turn_failed"


def _can_grade(exit_code: int, category: str | None) -> bool:
    if exit_code == AgentExitCode.TIMEOUT:
        # The deadline ended the turn, but a run that also refused actions still
        # leaves a verdict a verifier can grade; the code alone would hide it.
        return category == "actions_refused"
    return exit_code in (AgentExitCode.ACTIONS_REFUSED, AgentExitCode.CONTEXT_OVERFLOW) or (
        exit_code == AgentExitCode.FAILED and category in _ANSWERLESS_CATEGORIES
    )


def _turn_failure_can_grade(outcome: TurnOutcome | TurnFailed) -> bool:
    category = _failure_category(outcome)
    return _can_grade(failure_exit_code(category), category)


def _select_result_outcome(
    primary: TurnOutcome | TurnFailed | None, turn_failures: Sequence[TurnOutcome | TurnFailed]
) -> TurnOutcome | TurnFailed | None:
    """The turn whose outcome the result reports. A follow-up failure that
    blocks grading outranks a successful primary turn; a gradeable one leaves
    the primary's own outcome in place."""
    if not turn_failures or primary is None or isinstance(primary, TurnFailed) and primary.cancelled:
        return primary
    primary_failed = isinstance(primary, TurnFailed) or primary.status == "error"
    if primary_failed and not _turn_failure_can_grade(primary):
        return primary
    for failure in turn_failures:
        if not _turn_failure_can_grade(failure):
            return failure
    return primary


class AgentUsage(BaseModel):
    """Observed model usage in this process, with fresh input counted separately."""

    calls: int
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    reasoning_tokens: int | None
    cost_usd: float | None

    @classmethod
    def from_snapshot(cls, snapshot: UsageSnapshot) -> "AgentUsage":
        return cls(
            calls=snapshot.calls,
            input_tokens=None if snapshot.input_missing_calls else snapshot.input_tokens,
            output_tokens=None if snapshot.output_missing_calls else snapshot.output_tokens,
            cache_read_tokens=None if snapshot.cache_read_missing_calls else snapshot.cache_read_tokens,
            cache_write_tokens=None if snapshot.cache_write_missing_calls else snapshot.cache_write_tokens,
            reasoning_tokens=snapshot.reasoning_tokens if snapshot.calls else None,
            cost_usd=None if snapshot.cost_missing_calls else snapshot.cost_usd,
        )


class AgentResult(BaseModel):
    """Versioned result for one CLI invocation. Contains no response or diagnostic text."""

    schema_version: Literal[1] = 1
    status: _Status
    exit_code: int
    stopped_by: str | None = None
    error_category: str | None = None
    iterations: int | None = None
    model: str | None = None
    usage: AgentUsage | None = None
    elapsed_ms: int
    agent_exit_code: int | None = None
    answer_committed: bool | None = None

    @classmethod
    def from_outcome(
        cls,
        outcome: TurnOutcome | TurnFailed | None,
        *,
        refused: bool,
        model: str,
        usage: AgentUsage | None,
        elapsed_ms: int,
        turn_failures: Sequence[TurnOutcome | TurnFailed] = (),
        deadline_enabled: bool = False,
    ) -> "AgentResult":
        outcome = _select_result_outcome(outcome, turn_failures)
        stopped_by = outcome.stopped_by if isinstance(outcome, TurnOutcome) else None
        if outcome is None or isinstance(outcome, TurnFailed) and outcome.cancelled:
            status, category, code = "cancelled", None, AgentExitCode.CANCELLED
            stopped_by = "cancelled"
        elif isinstance(outcome, TurnFailed) or outcome.status == "error":
            category = _failure_category(outcome)
            status, code = "error", failure_exit_code(category)
        elif deadline_enabled and stopped_by == "wall_clock":
            # A deadline and an unattended refusal can both be true. The code
            # says the clock ended the turn; the category keeps the refusal
            # visible, and ``_can_grade`` treats that pair as gradeable.
            status, category, code = (
                outcome.status,
                "actions_refused" if refused else outcome.failure,
                AgentExitCode.TIMEOUT,
            )
        elif refused:
            status, category, code = outcome.status, "actions_refused", AgentExitCode.ACTIONS_REFUSED
        else:
            status, category, code = outcome.status, outcome.failure, AgentExitCode.COMPLETED
        return cls(
            status=cast("_Status", status),
            exit_code=code,
            stopped_by=stopped_by,
            error_category=category,
            iterations=outcome.iterations if outcome else None,
            model=(outcome.model if outcome else None) or model,
            usage=usage,
            elapsed_ms=elapsed_ms,
        )

    def can_grade(self) -> bool:
        return _can_grade(self.exit_code, self.error_category)

    def write(self, path: Path | None) -> None:
        if path is not None:
            atomic_replace(path, self.model_dump_json(indent=2) + "\n", mode=0o600)
