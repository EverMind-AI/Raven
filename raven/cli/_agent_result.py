"""Machine-readable one-shot agent results shared by the CLI and its launcher."""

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
    ) -> "AgentResult":
        stopped_by = outcome.stopped_by if isinstance(outcome, TurnOutcome) else None
        if outcome is None or isinstance(outcome, TurnFailed) and outcome.cancelled:
            status, category, code = "cancelled", None, AgentExitCode.CANCELLED
            stopped_by = "cancelled"
        elif isinstance(outcome, TurnFailed):
            category = outcome.failure or ("turn_failed" if outcome.reported else "runtime_error")
            status, code = "error", failure_exit_code(category)
        elif outcome.status == "error":
            status, category = outcome.status, outcome.failure or "turn_failed"
            code = failure_exit_code(category)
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
        return self.exit_code in (AgentExitCode.ACTIONS_REFUSED, AgentExitCode.CONTEXT_OVERFLOW) or (
            self.exit_code == AgentExitCode.FAILED and self.error_category in _ANSWERLESS_CATEGORIES
        )

    def write(self, path: Path | None) -> None:
        if path is not None:
            atomic_replace(path, self.model_dump_json(indent=2) + "\n", mode=0o600)
