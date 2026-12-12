"""Strongly-typed dataclasses for CAHO cross-module communication and checkpointing."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Optional

# Bumped whenever the checkpoint layout changes in a way that invalidates cached
# traces as fork-replay sources (v2: capability checkpoints + action request
# digests). Cached traces of an older version are re-run instead of reused.
TRACE_SCHEMA_VERSION = 2


def task_family(task_id: str) -> str:
    stem, _, variant = task_id.rpartition("_")
    return stem if stem and variant.isdecimal() else task_id


@dataclass
class TokenUsage:
    """Billed and cached token counters for one call, trace, or round."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    live_llm_calls: int = 0
    replayed_llm_calls: int = 0
    saved_prompt_tokens: int = 0
    saved_completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def saved_tokens(self) -> int:
        return self.saved_prompt_tokens + self.saved_completion_tokens

    def add(self, other: "TokenUsage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.live_llm_calls += other.live_llm_calls
        self.replayed_llm_calls += other.replayed_llm_calls
        self.saved_prompt_tokens += other.saved_prompt_tokens
        self.saved_completion_tokens += other.saved_completion_tokens

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "TokenUsage":
        if not data:
            return cls()
        return cls(
            prompt_tokens=int(data.get("prompt_tokens", 0)),
            completion_tokens=int(data.get("completion_tokens", 0)),
            cache_read_tokens=int(data.get("cache_read_tokens", 0)),
            live_llm_calls=int(data.get("live_llm_calls", 0)),
            replayed_llm_calls=int(data.get("replayed_llm_calls", 0)),
            saved_prompt_tokens=int(data.get("saved_prompt_tokens", 0)),
            saved_completion_tokens=int(data.get("saved_completion_tokens", 0)),
        )


@dataclass
class Checkpoint:
    """Module-boundary snapshot captured at step ``step_idx``."""

    step_idx: int
    module_name: str  # planning | memory | capability | action | tool_execute
    agent_state: dict[str, Any]  # JSON-serializable messages / input summary
    env_snapshot_id: str  # SHA-256 of executed_codes prefix + operator_preamble
    executed_codes: list[str] = field(default_factory=list)
    module_output: dict[str, Any] = field(default_factory=dict)
    usage: TokenUsage = field(default_factory=TokenUsage)
    rng_seed: int = 0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["usage"] = self.usage.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Checkpoint":
        return cls(
            step_idx=int(data["step_idx"]),
            module_name=str(data["module_name"]),
            agent_state=dict(data.get("agent_state") or {}),
            env_snapshot_id=str(data.get("env_snapshot_id") or ""),
            executed_codes=list(data.get("executed_codes") or []),
            module_output=dict(data.get("module_output") or {}),
            usage=TokenUsage.from_dict(data.get("usage")),
            rng_seed=int(data.get("rng_seed", 0)),
        )


@dataclass
class PerturbationSpec:
    """Reproducible in-manifold perturbation specification for AppWorld."""

    operator_name: str
    params: dict[str, Any] = field(default_factory=dict)
    instruction_override: Optional[str] = None
    operator_preamble: Optional[str] = None
    stdout_prefix: Optional[str] = None
    stdout_suffix: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Optional["PerturbationSpec"]:
        if not data:
            return None
        return cls(
            operator_name=str(data["operator_name"]),
            params=dict(data.get("params") or {}),
            instruction_override=data.get("instruction_override"),
            operator_preamble=data.get("operator_preamble"),
            stdout_prefix=data.get("stdout_prefix"),
            stdout_suffix=data.get("stdout_suffix"),
        )


@dataclass
class ExecutionTrace:
    """Full structured trace of one task evaluation (normal, fork_replay, or intervene)."""

    task_id: str
    harness_id: str
    commit_sha: str
    is_adversarial: bool
    success: bool
    loss: float  # 0.0 for full pass, 1.0 for fail
    partial_loss: float  # 1.0 - pass_count / num_tests (diagnostic tie-breaker)
    pass_count: int = 0
    num_tests: int = 0
    infra_error: Optional[str] = None
    elapsed_s: float = 0.0
    mode: Literal["normal", "fork_replay", "intervene"] = "normal"
    fork_step_idx: Optional[int] = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    checkpoints: list[Checkpoint] = field(default_factory=list)
    evaluation_failures: list[dict[str, Any]] = field(default_factory=list)
    final_response: str = ""
    perturbation: Optional[PerturbationSpec] = None
    rng_seed: int = 0
    # Set when the candidate mutated its own (shared) source worktree during
    # the batch. The candidate's fault, not infra: scored as a fail, never
    # retried by the infra rerun ladder.
    harness_violation: Optional[str] = None
    # First prefix step at which the candidate harness produced an LLM request
    # different from the source trace, so fork replay went live from there.
    prefix_diverged_at: Optional[int] = None
    schema_version: int = TRACE_SCHEMA_VERSION
    activation_source: Optional[str] = None
    activated: Optional[bool] = None
    activation_labels: list[str] = field(default_factory=list)

    @property
    def token_cost(self) -> int:
        return self.usage.total_tokens

    @property
    def step_count(self) -> int:
        return len(self.checkpoints)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "harness_id": self.harness_id,
            "commit_sha": self.commit_sha,
            "is_adversarial": self.is_adversarial,
            "success": self.success,
            "loss": self.loss,
            "partial_loss": self.partial_loss,
            "pass_count": self.pass_count,
            "num_tests": self.num_tests,
            "infra_error": self.infra_error,
            "elapsed_s": self.elapsed_s,
            "mode": self.mode,
            "fork_step_idx": self.fork_step_idx,
            "usage": self.usage.to_dict(),
            "checkpoints": [cp.to_dict() for cp in self.checkpoints],
            "evaluation_failures": self.evaluation_failures,
            "final_response": self.final_response,
            "perturbation": self.perturbation.to_dict() if self.perturbation else None,
            "rng_seed": self.rng_seed,
            "harness_violation": self.harness_violation,
            "prefix_diverged_at": self.prefix_diverged_at,
            "schema_version": self.schema_version,
            "activation_source": self.activation_source,
            "activated": self.activated,
            **({"activation_labels": self.activation_labels} if self.activation_labels else {}),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExecutionTrace":
        return cls(
            task_id=str(data["task_id"]),
            harness_id=str(data.get("harness_id") or ""),
            commit_sha=str(data.get("commit_sha") or ""),
            is_adversarial=bool(data.get("is_adversarial", False)),
            success=bool(data.get("success", False)),
            loss=float(data.get("loss", 1.0)),
            partial_loss=float(data.get("partial_loss", 1.0)),
            pass_count=int(data.get("pass_count", 0)),
            num_tests=int(data.get("num_tests", 0)),
            infra_error=data.get("infra_error"),
            elapsed_s=float(data.get("elapsed_s", 0.0)),
            mode=data.get("mode", "normal"),
            fork_step_idx=data.get("fork_step_idx"),
            usage=TokenUsage.from_dict(data.get("usage")),
            checkpoints=[Checkpoint.from_dict(c) for c in (data.get("checkpoints") or [])],
            evaluation_failures=list(data.get("evaluation_failures") or []),
            final_response=str(data.get("final_response") or ""),
            perturbation=PerturbationSpec.from_dict(data.get("perturbation")),
            rng_seed=int(data.get("rng_seed", 0)),
            harness_violation=data.get("harness_violation"),
            prefix_diverged_at=data.get("prefix_diverged_at"),
            # Traces written before the field existed are schema v1.
            schema_version=int(data.get("schema_version", 1)),
            activation_source=data.get("activation_source"),
            activated=data.get("activated"),
            activation_labels=list(data.get("activation_labels") or []),
        )


@dataclass
class ShortcutHypothesis:
    """White-box red-team hypothesis identifying a brittle harness assumption."""

    hypothesis_id: str
    target_module: str
    code_span: str
    brittle_assumption: str
    base_task_id: str
    suggested_operator: str
    perturbation_params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ShortcutHypothesis":
        return cls(
            hypothesis_id=str(data["hypothesis_id"]),
            target_module=str(data["target_module"]),
            code_span=str(data.get("code_span") or ""),
            brittle_assumption=str(data.get("brittle_assumption") or ""),
            base_task_id=str(data["base_task_id"]),
            suggested_operator=str(data["suggested_operator"]),
            perturbation_params=dict(data.get("perturbation_params") or {}),
        )


@dataclass
class AdversarialSample:
    """Verified in-manifold adversarial variant stored in D_adv."""

    adv_id: str
    base_task_id: str
    operator_name: str
    perturbation: PerturbationSpec
    hypothesis: ShortcutHypothesis
    verified_valid: bool
    validity_detail: str = ""
    created_round: int = 0
    last_loss: float = 1.0
    last_partial_loss: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "adv_id": self.adv_id,
            "base_task_id": self.base_task_id,
            "operator_name": self.operator_name,
            "perturbation": self.perturbation.to_dict(),
            "hypothesis": self.hypothesis.to_dict(),
            "verified_valid": self.verified_valid,
            "validity_detail": self.validity_detail,
            "created_round": self.created_round,
            "last_loss": self.last_loss,
            "last_partial_loss": self.last_partial_loss,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AdversarialSample":
        return cls(
            adv_id=str(data["adv_id"]),
            base_task_id=str(data["base_task_id"]),
            operator_name=str(data["operator_name"]),
            perturbation=PerturbationSpec.from_dict(data["perturbation"]),  # type: ignore[arg-type]
            hypothesis=ShortcutHypothesis.from_dict(data["hypothesis"]),
            verified_valid=bool(data.get("verified_valid", False)),
            validity_detail=str(data.get("validity_detail") or ""),
            created_round=int(data.get("created_round", 0)),
            last_loss=float(data.get("last_loss", 1.0)),
            last_partial_loss=float(data.get("last_partial_loss", 1.0)),
        )


@dataclass
class FragilityEntry:
    """Per-module fragility score and short-term avoidance memory."""

    module_name: str
    cte_hit_count: int = 0
    repair_fail_count: int = 0
    recent_modified_round: int = -1
    avoid_notes: list[str] = field(default_factory=list)
    recent_rejected_strategies: list[str] = field(default_factory=list)

    @property
    def score(self) -> float:
        return 1.0 + 1.5 * self.cte_hit_count + 1.0 * self.repair_fail_count

    def add_avoid_note(self, note: str, max_notes: int = 3) -> None:
        cleaned = note.strip()
        if not cleaned:
            return
        self.avoid_notes.append(cleaned)
        if len(self.avoid_notes) > max_notes:
            self.avoid_notes = self.avoid_notes[-max_notes:]

    def record_rejected_strategies(self, strategy_names: list[str], max_recent: int = 6) -> None:
        for raw in strategy_names:
            name = str(raw).strip()
            if not name:
                continue
            if name in self.recent_rejected_strategies:
                self.recent_rejected_strategies.remove(name)
            self.recent_rejected_strategies.append(name)
        if len(self.recent_rejected_strategies) > max_recent:
            self.recent_rejected_strategies = self.recent_rejected_strategies[-max_recent:]

    def clear_rejected_strategies(self) -> None:
        self.recent_rejected_strategies.clear()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FragilityEntry":
        return cls(
            module_name=str(data["module_name"]),
            cte_hit_count=int(data.get("cte_hit_count", 0)),
            repair_fail_count=int(data.get("repair_fail_count", 0)),
            recent_modified_round=int(data.get("recent_modified_round", -1)),
            avoid_notes=list(data.get("avoid_notes") or []),
            recent_rejected_strategies=list(data.get("recent_rejected_strategies") or []),
        )


@dataclass
class CounterfactualResult:
    """Outcome of counterfactual intervention probing on one failing trace."""

    task_id: str
    target_step_idx: int
    target_module: str
    coupled_module: Optional[str]
    cte: float
    partial_cte: float
    orig_loss: float
    intervened_loss: float
    intervention_payload: dict[str, Any]
    rationale: str
    probed_steps: list[dict[str, Any]] = field(default_factory=list)
    used_reverse_probe: bool = False
    used_coupled_fallback: bool = False
    meta_usage: TokenUsage = field(default_factory=TokenUsage)
    frozen_usage: TokenUsage = field(default_factory=TokenUsage)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["meta_usage"] = self.meta_usage.to_dict()
        d["frozen_usage"] = self.frozen_usage.to_dict()
        return d


@dataclass
class RepairTarget:
    """One training failure and its independently localized repair context."""

    key: str  # task ID or adv:<sample ID>
    trace: ExecutionTrace
    cf: CounterfactualResult
    hypothesis: Optional[ShortcutHypothesis]
    fragility: Optional[FragilityEntry]


@dataclass
class RepairCandidate:
    """One edited or recombined harness patch on a detached git worktree."""

    candidate_id: str
    strategy_name: str
    parent_sha: str
    commit_sha: Optional[str]
    changed_files: list[str]
    summary: str
    mechanism: str
    l0_passed: bool
    l0_reason: str = ""
    diff_text: str = ""
    recombination_of: Optional[str] = None
    archive_cell: Optional[str] = None
    edit_slot: Optional[str] = None
    activation_source: Optional[str] = None
    target_key: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class L2bResult:
    """Full confirmation of one candidate against the round's parent."""

    candidate_id: str
    passed: bool
    reason: str
    clean_loss_before: float
    clean_loss_after: float
    adv_loss_before: float
    adv_loss_after: float
    cost_before: float
    cost_after: float
    j_before: float
    j_after: float
    infra_report: dict[str, Any]
    l2b_dir: str
    gsme_score: Optional[float]
    activated_clean_trials: Optional[int]


@dataclass
class GateDecision:
    """Result of L0 -> L1 -> L2a -> L2b gatekeeping for a round."""

    accepted: bool
    chosen_candidate_id: Optional[str]
    chosen_commit_sha: Optional[str]
    reason: str
    clean_loss_before: float
    clean_loss_after: float
    adv_loss_before: float
    adv_loss_after: float
    cost_before: float
    cost_after: float
    j_before: float
    j_after: float
    l1_results: list[dict[str, Any]] = field(default_factory=list)
    l2a_results: list[dict[str, Any]] = field(default_factory=list)
    frozen_usage: TokenUsage = field(default_factory=TokenUsage)
    # Trials per clean task behind clean_loss_before/after (1, or 3 on periodic rounds).
    k_val: int = 1
    # Audit of pairwise infrastructure exclusions.
    infra_report: dict[str, Any] = field(default_factory=dict)
    # Where the chosen candidate's L2b traces live, so an accepted harness
    # can reuse them as its clean anchor pool.
    l2b_dir: Optional[str] = None
    # The reported finalist: the promoted candidate or the best rejected one.
    l2b_candidate_id: Optional[str] = None
    gsme_score: Optional[float] = None
    activated_clean_trials: Optional[int] = None
    l2b_results: list[L2bResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["frozen_usage"] = self.frozen_usage.to_dict()
        return d
