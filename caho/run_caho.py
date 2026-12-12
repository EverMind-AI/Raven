#!/usr/bin/env python3
"""Main CAHO (Causal Adversarial Harness Optimization) closed-loop CLI for AppWorld on Raven.

Supports:
  - Full CAHO (Inner Max white-box red-team + Outer Min counterfactual forking & raven-code repair)
  - Ablation A: ``--ablation w/o-redteam``  (Phase 1 only)
  - Ablation B: ``--ablation w/o-forking``  (Phase 2 red-team without fork-replay / CTE)
  - Ablation C: ``--ablation off-manifold`` (off-manifold noise, Validity Gate bypassed)
  - ``--phase0-check N``: Go/No-Go determinism verification (full vs mid-fork replay on N tasks)
  - ``--smoke``: fast 3-task 1-round end-to-end verification
"""

from __future__ import annotations

import time
import argparse
import hashlib
import json
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

import yaml

from caho.blue_team.counterfactual import CounterfactualLocalizer
from caho.blue_team.gatekeeper import CAHOGatekeeper, _mean_cost, _mean_loss
from caho.blue_team.gsme import collect_donor_references, observe_round, resolve_recombination_targets
from caho.blue_team.repairer import RavenCodeCausalRepairer
from caho.blue_team.target_probability import TargetProbabilityConfig
from caho.blue_team.targets import localize_targets, recheck_pool_failures, record_repair_feedback, select_failures
from caho.red_team.adv_pool import AdversarialPool
from caho.red_team.auditor import RedTeamAuditor
from caho.red_team.validity_gate import AppWorldValidityGate
from caho.round_sampling import pair_cohort_adversarials, pin_training_cohort
from caho.runtime.appworld_pool import AppWorldServerPool
from caho.runtime.evaluator import AppWorldEvaluator
from caho.runtime.privsep import SANDBOX_DIR_NAME, PrivSep, ensure_sandbox_python
from caho.telemetry.analyzer import audit_harness_complexity, diff_changed_mutable_files
from caho.telemetry.logger import TelemetryLogger
from caho.types import (
    AdversarialSample,
    ExecutionTrace,
    FragilityEntry,
    GateDecision,
    TokenUsage,
)
from evolver.launch.models import make_raven_call_fn
from evolver.orchestrator.archive import GsmeArchive
from evolver.tree import git_ops

_DEFAULT_MODULES = ("planning", "memory", "capability", "action", "tool_execute")


def _resolve_path(base_dir: Path, raw: str) -> Path:
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (base_dir / p).resolve()


def _resolve_editor_model_spec(meta_spec: dict[str, Any], ed: dict[str, Any]) -> dict[str, Any]:
    """Derive Raven-Code repairer model spec from ``meta_model`` with optional ``editor`` overrides."""
    spec = dict(meta_spec)
    if ed.get("provider"):
        spec["provider"] = str(ed["provider"])
    if ed.get("model"):
        spec["model"] = str(ed["model"])
    effort = ed.get("reasoning_effort") or ed.get("reasoningEffort")
    if effort:
        spec["reasoning_effort"] = str(effort)
    return spec


def _load_task_ids(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_caho_config(config_path: Path) -> dict[str, Any]:
    cfg_path = Path(config_path).resolve()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    base_dir = cfg_path.parent
    raw["repo_root"] = str(_resolve_path(base_dir, raw["repo_root"]))
    raw["work_dir"] = str(_resolve_path(base_dir, raw["work_dir"]))
    sub = raw["subject"]
    for key in ("runtime_config", "appworld_data_root", "train_task_file", "test_task_file", "dataset", "test_dataset"):
        if sub.get(key):
            sub[key] = str(_resolve_path(base_dir, sub[key]))
    ed = raw["editor"]
    if ed.get("raven_code_dir"):
        ed["raven_code_dir"] = str(_resolve_path(base_dir, ed["raven_code_dir"]))
    iso = raw.setdefault("isolation", {})
    iso["sealed_paths"] = [str(_resolve_path(base_dir, p)) for p in iso.get("sealed_paths") or []]
    return raw


def _task_splits(cfg):
    subject = cfg["subject"]
    if subject.get("backend", "appworld") == "spreadsheet":
        from caho.runtime.spreadsheet.dataset import WorkbookDataset

        dataset = WorkbookDataset(
            Path(subject["dataset"]),
            Path(subject["test_dataset"]) if subject.get("test_dataset") else None,
        )
        train, test = dataset.splits(
            Path(subject["train_task_file"]) if subject.get("train_task_file") else None,
            Path(subject["test_task_file"]) if subject.get("test_task_file") else None,
        )
        return train, test, dataset
    if subject.get("backend", "appworld") != "appworld":
        raise ValueError("unknown CAHO subject backend")
    return (
        _load_task_ids(Path(subject["train_task_file"])),
        _load_task_ids(Path(subject["test_task_file"])) if subject.get("test_task_file") else [],
        None,
    )


@contextmanager
def _evaluation_backend(cfg, work_dir, conc, base_port, dataset):
    subject = cfg["subject"]
    evaluator_args = {
        "repo_root": Path(cfg["repo_root"]),
        "subject_config_path": Path(subject["runtime_config"]),
        "workspace_root": work_dir / "ws",
        "task_timeout_s": float(subject.get("task_timeout_s", 400)),
    }
    if dataset is not None:
        from caho.runtime.spreadsheet.evaluator import SpreadsheetEvaluator

        yield SpreadsheetEvaluator(
            **evaluator_args, dataset=dataset, conc=conc, image=subject["image"], metric=subject["metric"],
        ), None
        return
    with AppWorldServerPool(
        appworld_root=Path(subject["appworld_data_root"]),
        base_port=base_port, conc=conc, log_dir=work_dir / "env_logs",
    ) as pool:
        yield AppWorldEvaluator(**evaluator_args, server_pool=pool), pool


def _workbook_base(cfg, dataset, work_dir):
    if dataset is None:
        return cfg["base_sha"]
    from caho.runtime.spreadsheet.evaluator import HARNESS

    repo = Path(cfg["repo_root"])
    files = {HARNESS + name: (repo / HARNESS / name).read_bytes()
             for name in ("prompt.txt", "description.txt", "execute.py")}
    digest = hashlib.sha256()
    for name, content in files.items():
        digest.update(name.encode() + b"\0" + hashlib.sha256(content).digest())
    parent = git_ops.get_current_sha(repo) if cfg["base_sha"] == "HEAD" else cfg["base_sha"]
    ref = f"refs/caho/workbook-bases/{parent}-{digest.hexdigest()}"
    if git_ops.commit_exists(repo, ref):
        # Return the actual immutable commit (not its ref name).
        git = shutil.which("git")
        if git is None:
            raise RuntimeError("Git is required for a workbook baseline")
        existing = subprocess.check_output([git, "-C", str(repo), "rev-parse", ref], text=True, timeout=30).strip()
    else:
        existing, _ = git_ops.commit_files_as_child(repo, parent, files, "CAHO workbook baseline")
        git_ops.create_ref(repo, ref, existing)
    if cfg.get("workbook_base_sha", existing) != existing:
        raise ValueError("workbook baseline does not match the pinned comparison commit")
    manifest = work_dir / "workbook_base.txt"
    if manifest.exists() and manifest.read_text().strip() != existing:
        raise ValueError("workbook baseline changed; use a new work_dir")
    manifest.write_text(existing + "\n", encoding="utf-8")
    return existing


def partition_clean_outcomes(
    task_ids: list[str], traces: dict[str, ExecutionTrace]
) -> tuple[list[str], list[str], list[str]]:
    """Split tasks into (passing, failing, infra).

    Under Option A (``option_a_paired_exclusion``), persistent infra traces are
    kept on disk for auditability and excluded pairwise from clean/adv metrics,
    carrying no usable trajectory for red-team, counterfactual, or repair targets.
    """
    passing: list[str] = []
    failing: list[str] = []
    infra: list[str] = []
    for tid in task_ids:
        tr = traces.get(tid)
        if tr is None:
            continue
        if tr.infra_error is not None:
            infra.append(tid)
        elif tr.success:
            passing.append(tid)
        else:
            failing.append(tid)
    return passing, failing, infra


def l2b_k_for_round(round_idx: int, *, max_rounds: int, every: int, k_default: int, k_periodic: int) -> int:
    """Trials per clean task for this round's L2b confirm: K=3 every ``every`` rounds and on the last."""
    periodic = (every > 0 and round_idx % every == 0) or round_idx == max_rounds
    return max(1, int(k_periodic if periodic else k_default))


def _run_trials(
    *,
    evaluator: AppWorldEvaluator,
    commit_sha: str,
    harness_id: str,
    task_ids: list[str],
    k: int,
    out_dir: Path,
    experiment: str,
) -> tuple[dict[str, list[ExecutionTrace]], TokenUsage]:
    """K trials per task (seeds 0..K-1), cached per tag under ``out_dir``."""
    items = [
        {"task_id": tid, "tag": f"clean_{tid}_k{j}", "mode": "normal", "rng_seed": j}
        for tid in task_ids
        for j in range(k)
    ]
    traces = evaluator.evaluate_batch(
        commit_sha=commit_sha,
        harness_id=harness_id,
        items=items,
        out_dir=out_dir,
        experiment=experiment,
        reuse_existing=True,
    )
    trials: dict[str, list[ExecutionTrace]] = {}
    usage = TokenUsage()
    for item, tr in zip(items, traces):
        trials.setdefault(item["task_id"], []).append(tr)
        usage.add(tr.usage)
    return trials, usage


def _adopt_l2b_traces(l2b_dir: Optional[str], anchors_dir: Path) -> int:
    """Copy an accepted candidate's L2b clean trials into its own anchor dir.

    Its k=0 trials become the next round's clean anchor pool, so after a
    resume (and for later K=3 baselines) the harness is measured by the same
    traces that accepted it instead of a fresh re-run.
    """
    if not l2b_dir:
        return 0
    src_files = sorted(Path(l2b_dir).glob("clean_*_k*.json"))
    anchors_dir.mkdir(parents=True, exist_ok=True)
    if src_files:
        for old in anchors_dir.glob("clean_*_k*.json"):
            old.unlink()
    n = 0
    for src in src_files:
        shutil.copy2(src, anchors_dir / src.name)
        n += 1
    return n


class CAHOState:
    """Resume-safe persistent state for a CAHO evolution run."""

    def __init__(self, path: Path, base_sha: str) -> None:
        self.path = Path(path)
        self.base_sha = base_sha
        self.current_round: int = 0
        self.failed_round_attempts: int = 0
        self.current_commit_sha: str = base_sha
        self.current_harness_id: str = "H_0"
        self.ref_cost_h0: float = 0.0
        self.ref_code_loc_h0: int = 0
        self.ref_prompt_chars_h0: int = 0
        self.current_code_loc: int = 0
        self.current_prompt_chars: int = 0
        self.clean_loss: float = 1.0
        self.clean_loss_k: int = 1
        self.adv_loss: float = 0.0
        self.cost: float = 0.0
        self.fragility_map: dict[str, FragilityEntry] = {m: FragilityEntry(module_name=m) for m in _DEFAULT_MODULES}
        self.diversity_state: dict[str, dict[str, Any]] = {}
        self.red_family_attempts: dict[str, int] = {}
        self.failed_task_cursor: int = 0
        self.repair_task_attempts: dict[str, int] = {}
        self.gsme_archive = GsmeArchive()
        self.gsme_h0_outcomes: Optional[dict[str, bool]] = None
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.current_round = int(data.get("current_round", 0))
        self.failed_round_attempts = int(data.get("failed_round_attempts", 0))
        self.current_commit_sha = str(data.get("current_commit_sha") or self.base_sha)
        self.current_harness_id = str(data.get("current_harness_id") or "H_0")
        self.ref_cost_h0 = float(data.get("ref_cost_h0", 0.0))
        self.ref_code_loc_h0 = int(data.get("ref_code_loc_h0", 0))
        self.ref_prompt_chars_h0 = int(data.get("ref_prompt_chars_h0", 0))
        self.current_code_loc = int(data.get("current_code_loc", 0))
        self.current_prompt_chars = int(data.get("current_prompt_chars", 0))
        self.clean_loss = float(data.get("clean_loss", 1.0))
        self.clean_loss_k = max(1, int(data.get("clean_loss_k", 1)))
        self.adv_loss = float(data.get("adv_loss", 0.0))
        self.cost = float(data.get("cost", 0.0))
        self.failed_task_cursor = int(data.get("failed_task_cursor", 0))
        self.repair_task_attempts = dict(data.get("repair_task_attempts") or {})
        if isinstance(data.get("gsme_archive"), dict):
            self.gsme_archive.restore(data["gsme_archive"])
        if isinstance(data.get("gsme_h0_outcomes"), dict):
            self.gsme_h0_outcomes = data["gsme_h0_outcomes"]
        if isinstance(data.get("fragility_map"), dict):
            self.fragility_map = {k: FragilityEntry.from_dict(v) for k, v in data["fragility_map"].items()}
        if isinstance(data.get("diversity_state"), dict):
            self.diversity_state = dict(data["diversity_state"])
        if isinstance(data.get("red_family_attempts"), dict):
            self.red_family_attempts = dict(data["red_family_attempts"])

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "base_sha": self.base_sha,
            "current_round": self.current_round,
            "failed_round_attempts": self.failed_round_attempts,
            "current_commit_sha": self.current_commit_sha,
            "current_harness_id": self.current_harness_id,
            "ref_cost_h0": self.ref_cost_h0,
            "ref_code_loc_h0": self.ref_code_loc_h0,
            "ref_prompt_chars_h0": self.ref_prompt_chars_h0,
            "current_code_loc": self.current_code_loc,
            "current_prompt_chars": self.current_prompt_chars,
            "clean_loss": self.clean_loss,
            "clean_loss_k": self.clean_loss_k,
            "adv_loss": self.adv_loss,
            "cost": self.cost,
            "failed_task_cursor": self.failed_task_cursor,
            "repair_task_attempts": self.repair_task_attempts,
            "gsme_archive": self.gsme_archive.snapshot(),
            "gsme_h0_outcomes": self.gsme_h0_outcomes,
            "fragility_map": {k: v.to_dict() for k, v in self.fragility_map.items()},
            "diversity_state": self.diversity_state,
            "red_family_attempts": self.red_family_attempts,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)


def _record_rejected_attempt(
    state: CAHOState, telemetry: TelemetryLogger, round_idx: int, attempt: int,
    usage: TokenUsage, **details: Any,
) -> None:
    state.failed_round_attempts = attempt
    state.save()
    telemetry.log_event("round_attempt_rejected", {
        "round": round_idx,
        "attempt": attempt,
        "harness_id": state.current_harness_id,
        "commit_sha": state.current_commit_sha,
        "round_frozen_usage": usage.to_dict(),
        **details,
    })


def _promote_candidate(
    state: CAHOState, decision: GateDecision, round_idx: int, repo_root: Path, work_dir: Path,
    adv_pool: AdversarialPool, adv_samples: list[AdversarialSample],
    clean_traces: Optional[dict[str, ExecutionTrace]], adv_traces: Optional[list[ExecutionTrace]],
) -> dict[str, ExecutionTrace]:
    if decision.chosen_commit_sha is None or clean_traces is None:
        raise RuntimeError("accepted CAHO candidate has no commit or clean traces")
    state.current_commit_sha = decision.chosen_commit_sha
    state.current_harness_id = f"H_{round_idx}"
    _adopt_l2b_traces(decision.l2b_dir, work_dir / "clean_anchors" / state.current_harness_id)
    state.clean_loss = decision.clean_loss_after
    state.clean_loss_k = max(1, int(decision.k_val))
    state.adv_loss = decision.adv_loss_after
    state.cost = decision.cost_after
    if adv_traces is not None:
        adv_pool.update_losses({
            sample.adv_id: (trace.loss, trace.partial_loss)
            for sample, trace in zip(adv_samples, adv_traces)
            if trace.infra_error is None
        })
    # Persist accepted snapshot reference under refs/caho/<harness_id>
    try:
        git_ops.create_ref(repo_root, f"refs/caho/{work_dir.name}/{state.current_harness_id}", state.current_commit_sha)
    except Exception:
        pass
    return clean_traces


def _compute_bloat_signal(state: CAHOState) -> bool:
    """True when prompt length or mutable code LOC expanded materially over H_0."""
    if state.ref_prompt_chars_h0 > 0 and state.current_prompt_chars > state.ref_prompt_chars_h0 * 1.15:
        return True
    if state.ref_code_loc_h0 > 0 and state.current_code_loc > state.ref_code_loc_h0 * 1.20:
        return True
    return False


def _load_or_run_clean_traces(
    *,
    evaluator: AppWorldEvaluator,
    commit_sha: str,
    harness_id: str,
    task_ids: list[str],
    out_dir: Path,
    experiment: str,
) -> tuple[dict[str, ExecutionTrace], TokenUsage]:
    trials, usage = _run_trials(
        evaluator=evaluator,
        commit_sha=commit_sha,
        harness_id=harness_id,
        task_ids=task_ids,
        k=1,
        out_dir=out_dir,
        experiment=experiment,
    )
    return {tid: runs[0] for tid, runs in trials.items()}, usage


def _prepare_training_baseline(
    state: CAHOState, evaluator: AppWorldEvaluator, telemetry: TelemetryLogger, *,
    train_ids: list[str], boot_k: int, work_dir: Path, repo_root: Path, base_sha: str,
    scope: dict[str, Any], archive_enabled: bool, sampled: bool, require_valid: bool,
) -> dict[str, ExecutionTrace]:
    """Collect only the active parent's current cohort and retain matching H0 receipts."""
    print(
        f"[caho] bootstrapping clean anchor pool for {state.current_harness_id} "
        f"({state.current_commit_sha[:12]}) on {len(train_ids)} tasks (K={boot_k}) …",
        flush=True,
    )
    boot_trials, init_usage = _run_trials(
        evaluator=evaluator,
        commit_sha=state.current_commit_sha,
        harness_id=state.current_harness_id,
        task_ids=train_ids,
        k=boot_k,
        out_dir=work_dir / "clean_anchors" / state.current_harness_id,
        experiment=f"clean_{state.current_harness_id}",
    )
    clean_traces = {tid: runs[0] for tid, runs in boot_trials.items() if runs}
    telemetry.record_usage(frozen=init_usage)
    if archive_enabled and (sampled or state.gsme_h0_outcomes is None):
        h0_outcomes = state.gsme_h0_outcomes or {}
        missing = [tid for tid in train_ids if tid not in h0_outcomes]
        if missing:
            h0_traces = clean_traces
            if state.current_commit_sha != base_sha:
                h0_traces, h0_usage = _load_or_run_clean_traces(
                    evaluator=evaluator, commit_sha=base_sha, harness_id="H_0", task_ids=missing,
                    out_dir=work_dir / "clean_anchors" / "H_0", experiment="clean_H_0",
                )
                telemetry.record_usage(frozen=h0_usage)
            h0_outcomes.update({
                tid: trace.success for tid, trace in h0_traces.items()
                if tid in missing and trace.infra_error is None and trace.harness_violation is None
            })
        state.gsme_h0_outcomes = h0_outcomes
    boot_flat = [tr for runs in boot_trials.values() for tr in runs]
    valid_boot = [tr for tr in boot_flat if tr.infra_error is None]
    if require_valid and not valid_boot:
        raise RuntimeError("workbook baseline produced no valid trials; inspect the clean_anchors traces")
    state.clean_loss = _mean_loss(valid_boot) if valid_boot else 1.0
    state.cost = _mean_cost(valid_boot) if valid_boot else 0.0
    if state.ref_cost_h0 <= 0:
        state.ref_cost_h0 = max(1.0, state.cost)
    if state.ref_code_loc_h0 <= 0 or state.current_code_loc <= 0:
        if state.ref_code_loc_h0 <= 0:
            with git_ops.worktree_at(repo_root, base_sha) as base_wt:
                base_comp = audit_harness_complexity(base_wt, files=None, **scope)
            state.ref_code_loc_h0 = int(base_comp["code_loc"])
            state.ref_prompt_chars_h0 = int(base_comp["prompt_chars"])
        if state.current_commit_sha == base_sha:
            state.current_code_loc = state.ref_code_loc_h0
            state.current_prompt_chars = state.ref_prompt_chars_h0
        else:
            with git_ops.worktree_at(repo_root, state.current_commit_sha) as cur_wt:
                cur_comp = audit_harness_complexity(cur_wt, files=None, **scope)
            state.current_code_loc = int(cur_comp["code_loc"])
            state.current_prompt_chars = int(cur_comp["prompt_chars"])
    state.clean_loss_k = boot_k
    state.save()
    boot_infra = sorted(tid for tid, runs in boot_trials.items() if any(tr.infra_error is not None for tr in runs))
    print(
        f"[caho] baseline {state.current_harness_id}: clean_acc={(1 - state.clean_loss) * 100:.1f}% "
        f"(K={boot_k}, valid={len(valid_boot)}/{len(boot_flat)}, infra_excluded={len(boot_infra)}) "
        f"mean_tokens={state.cost:.0f}"
        + (f" infra={boot_infra}" if boot_infra else ""),
        flush=True,
    )
    return clean_traces


def _run_phase0_check(cfg: dict[str, Any], n_tasks: int) -> int:
    work_dir = Path(cfg["work_dir"]) / "phase0_check"
    work_dir.mkdir(parents=True, exist_ok=True)
    sub = cfg["subject"]
    train_ids, _, dataset = _task_splits(cfg)
    train_ids = train_ids[:n_tasks]
    base_sha = _workbook_base(cfg, dataset, work_dir)

    print(f"[caho:phase0] verifying fork_replay consistency on {len(train_ids)} tasks (base_sha={base_sha[:12]})", flush=True)
    with _evaluation_backend(cfg, work_dir, min(int(sub["conc"]), len(train_ids)),
                             int(sub.get("base_port", 0)), dataset) as (ev, _):
        norm_items = [{"task_id": tid, "tag": f"norm_{tid}", "mode": "normal", "rng_seed": 0} for tid in train_ids]
        norm_traces = ev.evaluate_batch(
            commit_sha=base_sha,
            harness_id="H_0",
            items=norm_items,
            out_dir=work_dir / "norm",
            experiment="p0_norm",
        )
        fork_items = []
        for tr in norm_traces:
            action_steps = [cp.step_idx for cp in tr.checkpoints if cp.module_name == "action"]
            mid_k = action_steps[len(action_steps) // 2] if len(action_steps) >= 2 else 0
            fork_items.append(
                {
                    "task_id": tr.task_id,
                    "tag": f"fork_{tr.task_id}_k{mid_k}",
                    "mode": "fork_replay" if mid_k > 0 else "normal",
                    "source_trace": tr if mid_k > 0 else None,
                    "target_step_idx": mid_k if mid_k > 0 else None,
                    "rng_seed": 0,
                }
            )
        fork_traces = ev.evaluate_batch(
            commit_sha=base_sha,
            harness_id="H_0",
            items=fork_items,
            out_dir=work_dir / "fork",
            experiment="p0_fork",
        )

    matches = 0
    for nt, ft in zip(norm_traces, fork_traces):
        same_outcome = (
            nt.infra_error is None and ft.infra_error is None
            and nt.success == ft.success and nt.pass_count == ft.pass_count
        )
        if same_outcome:
            matches += 1
        print(
            f"  {nt.task_id}: norm=(ok={nt.success}, {nt.pass_count}/{nt.num_tests}, tok={nt.token_cost}) "
            f"fork(k={ft.fork_step_idx})=(ok={ft.success}, {ft.pass_count}/{ft.num_tests}, "
            f"tok={ft.token_cost}, saved={ft.usage.saved_tokens}, replayed={ft.usage.replayed_llm_calls}) "
            f"match={same_outcome}",
            flush=True,
        )
    rate = matches / len(norm_traces) if norm_traces else 0.0
    print(f"[caho:phase0] Go/No-Go match rate: {matches}/{len(norm_traces)} ({rate * 100:.1f}%)", flush=True)
    return 0 if rate >= 0.99 else 1


def _target_check_options(editor, evaluator, train_ids, work_dir, *, probability=None, fork_replay=True):
    budget = editor.get("target_check_budget", 0)
    if type(budget) is not int or budget < 0:
        raise ValueError("editor.target_check_budget must be a nonnegative integer")
    if not budget:
        return {}
    permitted_targets = frozenset(train_ids)
    options = {"target_check_budget": budget, "target_check_log_dir": work_dir / "editor_target_checks"}
    evaluate_paired = getattr(evaluator, "evaluate_paired_repair_target", None)
    if probability is not None and evaluate_paired is not None:
        from caho.runtime.paired_target import paired_check_timeout_s

        first_look = TargetProbabilityConfig(
            looks=(probability.looks[0],), advance_probability=probability.advance_probability,
            reject_probability=probability.reject_probability,
        )

        def evaluate_bound_pairs(snapshot, target, output, candidate, activation_source, fork_step, deadline):
            if target.task_id not in permitted_targets:
                raise ValueError("editor target must be in this run's training split")
            return evaluate_paired(snapshot, target, output, candidate, activation_source, fork_step, deadline,
                                   config=first_look)

        return {
            **options, "evaluate_paired_target": evaluate_bound_pairs,
            "target_check_timeout_s": paired_check_timeout_s(
                first_look.looks[0], evaluator.server_pool.conc, evaluator.task_timeout_s + 15, replay=fork_replay,
            ),
        }

    evaluate_repair_target = getattr(evaluator, "evaluate_repair_target", None)
    if evaluate_repair_target is None:
        raise ValueError("this dataset backend does not support editor target checks")

    def evaluate_bound_target(snapshot, target, output, candidate, activation_source, fork_step_idx):
        if target.task_id not in permitted_targets:
            raise ValueError("editor target must be in this run's training split")
        return evaluate_repair_target(snapshot, target, output, candidate, activation_source, fork_step_idx)

    return {
        **options,
        "evaluate_target": evaluate_bound_target,
        "target_diagnostics": getattr(evaluator, "repair_target_diagnostics", None),
        "target_check_timeout_s": 2 * max(60, int(evaluator.task_timeout_s) + 45),
    }


def _target_probability_policy(hp: dict[str, Any]) -> TargetProbabilityConfig | None:
    mode = hp.get("l1_target_mode", "probability")
    if mode == "single_replay":
        return None
    if mode != "probability":
        raise ValueError("caho.l1_target_mode must be probability or single_replay")
    return TargetProbabilityConfig(
        looks=tuple(hp.get("l1_target_looks", (3, 5, 9))),
        advance_probability=float(hp.get("l1_target_advance_probability", 0.8)),
        reject_probability=float(hp.get("l1_target_reject_probability", 0.2)),
    )


def run_caho(
    config_path: Path,
    *,
    ablation: str = "none",
    smoke: bool = False,
    max_rounds_override: Optional[int] = None,
    port_override: Optional[int] = None,
) -> int:
    cfg = load_caho_config(config_path)
    repo_root = Path(cfg["repo_root"])
    sub = cfg["subject"]
    ed = cfg["editor"]
    hp = cfg["caho"]
    target_probability = _target_probability_policy(hp)
    gsme_limit = 0 if smoke else max(0, int(hp.get("recombinations_per_round", 1)))
    mechanism_slots = not smoke and bool(ed.get("mechanism_slots", True))
    target_limit = int(hp.get("repair_targets_per_round", 3))
    if target_limit < 1:
        raise ValueError("repair_targets_per_round must be positive")
    max_round_attempts = 1 if smoke else hp.get("max_round_attempts", 3)
    if type(max_round_attempts) is not int or max_round_attempts < 1:
        raise ValueError("max_round_attempts must be a positive integer")

    work_dir = Path(cfg["work_dir"])
    if ablation != "none":
        work_dir = work_dir.parent / f"{work_dir.name}_{ablation.replace('/', '_').replace('-', '_')}"
    if smoke:
        work_dir = work_dir.parent / f"{work_dir.name}_smoke"
    work_dir.mkdir(parents=True, exist_ok=True)
    git_ops.set_ephemeral_root(work_dir / "tmp_wt")

    train_ids, test_ids, dataset = _task_splits(cfg)
    base_sha = _workbook_base(cfg, dataset, work_dir)
    scope = {}
    if dataset is not None:
        from caho.runtime.spreadsheet.evaluator import HARNESS

        scope = {"whitelist_prefixes": (HARNESS,)}
        if ablation == "off-manifold":
            raise ValueError("off-manifold ablation is not implemented for workbook tasks")
        binding = work_dir / "workbook_splits.json"
        splits = {"train": train_ids, "test": test_ids}
        if binding.exists() and json.loads(binding.read_text()) != splits:
            raise ValueError("workbook split changed; use a new work_dir")
        binding.write_text(json.dumps(splits, indent=2), encoding="utf-8")
    if smoke:
        train_ids = train_ids[:3]
        test_ids = []
    training_pool = train_ids
    sample_size = None if smoke else hp.get("round_sample_size")
    sample_seed = hp.get("round_sample_seed", 0)
    if sample_size is not None:
        if type(sample_size) is not int or not 1 <= sample_size <= len(set(training_pool)):
            raise ValueError("round_sample_size must fit the training split")
        if type(sample_seed) is not int:
            raise ValueError("round_sample_seed must be an integer")

    base_port = int(port_override if port_override is not None else (8670 if smoke else sub.get("base_port", 0)))
    conc = min(int(sub["conc"]), max(1, len(train_ids)))
    max_rounds = int(max_rounds_override if max_rounds_override is not None else (1 if smoke else hp["max_rounds"]))

    use_red_team = ablation != "w/o-redteam"
    use_forking = ablation != "w/o-forking"
    off_manifold = ablation == "off-manifold"

    meta_spec = dict(cfg["meta_model"])
    raw_meta_call_fn = make_raven_call_fn(
        meta_spec["model"],
        max_tokens=int(meta_spec.get("max_tokens", 32768)),
        reasoning_effort=meta_spec.get("reasoning_effort"),
    )

    def meta_call_fn(messages: list[dict[str, str]]) -> str:
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                return raw_meta_call_fn(messages)
            except RuntimeError as exc:
                last_err = exc
                if "empty content" not in str(exc).lower() or attempt == 1:
                    break
                # Retry once with an explicit brevity nudge so max-effort reasoning leaves room for JSON.
                messages = [
                    *messages,
                    {
                        "role": "user",
                        "content": "Be concise in your reasoning and output the required JSON object immediately.",
                    },
                ]
        print(f"[caho:meta] warning: meta_call_fn failed after retry ({last_err}); returning empty JSON", flush=True)
        return "{}"

    # The repair editor runs as an unprivileged uid; its worktrees live under
    # the repo's .caho_sandbox (never inside the sealed work tree) and every
    # sealed path is verified unreadable before any token is spent.
    iso = cfg.get("isolation") or {}
    if dataset is not None and not iso.get("enabled", True):
        raise ValueError("workbook evolution requires a sealed dataset and output directory")
    privsep: Optional[PrivSep] = None
    if iso.get("enabled", True):
        privsep = PrivSep(
            uid=int(iso.get("sandbox_uid", 65534)),
            gid=int(iso.get("sandbox_gid", 65534)),
            sealed_paths=[Path(p) for p in iso.get("sealed_paths") or []]
            + (
                [dataset.path, dataset.test_path, work_dir, Path(sub["runtime_config"]),
                 *[Path(sub[key]) for key in ("train_task_file", "test_task_file") if sub.get(key)]]
                if dataset else []
            ),
            python_exe=str(ensure_sandbox_python(repo_root)),
        )
        for p in privsep.ensure_ready():
            print(f"[caho:seal] sealed {p}", flush=True)
        print(f"[caho:seal] {len(privsep.resolved_sealed())} sealed paths verified unreadable by uid {privsep.uid}", flush=True)
    repair_root = repo_root / SANDBOX_DIR_NAME / "repair" / work_dir.name

    state = CAHOState(work_dir / "state.json", base_sha)
    telemetry = TelemetryLogger(work_dir)
    adv_pool = AdversarialPool(work_dir / "adv_pool.json", max_size=int(hp.get("n_adv_max", len(train_ids) // 2)))

    with _evaluation_backend(cfg, work_dir, conc, base_port, dataset) as (evaluator, pool):
        coach_dir = Path(hp["coach_directory"]) if hp.get("coach_directory") else None
        if coach_dir:
            from raven.ops import harness_control, harness_rounds
            from raven.ops.harness_jobs import write

            def batch_progress(name, completed, total):
                write(coach_dir / "batch.json", dict(name=name, completed=completed, total=total, updated=time.time(),
                                                     round=harness_control.state(coach_dir).get("round", 0)))

            evaluator.batch_progress = batch_progress
        red_budget = 2 if smoke else int(hp.get("b_red", 8))
        if dataset is not None:
            from caho.runtime.spreadsheet.red_team import WorkbookRedTeam

            evaluator.worker.assert_editor_isolated(privsep)
            red_team = WorkbookRedTeam(evaluator, meta_call_fn, red_budget)
        else:
            validity_gate = AppWorldValidityGate(
                appworld_root=Path(sub["appworld_data_root"]),
                server_pool=pool,
                meta_call_fn=meta_call_fn,
            )
            red_team = RedTeamAuditor(
                repo_root=repo_root,
                appworld_root=Path(sub["appworld_data_root"]),
                evaluator=evaluator,
                validity_gate=validity_gate,
                meta_call_fn=meta_call_fn,
                b_red=red_budget,
                off_manifold=off_manifold,
            )
        red_team.diversity_state = state.diversity_state
        red_team.family_attempts = state.red_family_attempts

        localizer = CounterfactualLocalizer(
            evaluator=evaluator,
            meta_call_fn=meta_call_fn,
            c_max=2 if smoke else int(hp.get("c_max_boundaries", 4)),
            r_crn_seeds=int(hp.get("r_crn_seeds", 1)),
            tau_cte=float(hp.get("tau_cte", 0.33)),
            **({"workbook": True} if dataset is not None else {}),
        )
        repairer = RavenCodeCausalRepairer(
            repo_root=repo_root,
            raven_code_dir=Path(ed["raven_code_dir"]),
            design_model_spec=_resolve_editor_model_spec(meta_spec, ed),
            timeout_s=int(ed.get("timeout_s", 1800)),
            temperature=float(ed.get("temperature", 0.2)),
            k_candidates=1 if smoke else int(ed.get("k_candidates", 3)),
            parallel=bool(ed.get("parallel_candidates", True)),
            strategies=ed.get("strategies"),
            mechanism_slots=mechanism_slots,
            adaptive_slots=bool(ed.get("adaptive_slots", False)),
            privsep=privsep,
            target_check_use_fork_replay=use_forking,
            **_target_check_options(ed, evaluator, train_ids, work_dir,
                                    probability=target_probability, fork_replay=use_forking),
            **scope, **({"workbook": True} if dataset is not None else {}),
        )
        gatekeeper = CAHOGatekeeper(
            evaluator=evaluator,
            beta_adv=float(hp.get("beta_adv", 0.5)),
            epsilon_clean=float(hp.get("epsilon_clean", 0.0)),
            r_clean_anchors=1 if smoke else int(hp.get("r_clean_anchors", 5)),
            l1_max_clean_regressions=int(hp.get("l1_max_clean_regressions", 1)),
            l1_target_probability=target_probability,
            l2a_clean_subset=int(hp.get("l2a_clean_subset", 30)),
            l2a_mode=hp.get("l2a_mode", "all"),
            l2a_max_pass_drop=int(hp.get("l2a_max_pass_drop", 1)),
            l2b_k_val=int(hp.get("l2b_k_val", 1)),
            use_fork_replay=use_forking,
            rotate_screen_variants=mechanism_slots,
            gsme_score_uses_h0_lift=sample_size is not None,
        )
        target_limit = min(target_limit, repairer.k_candidates)
        if repairer.adaptive_slots:
            target_limit = min(target_limit, 5)

        def prepare_baseline(ids: list[str], k: int) -> dict[str, ExecutionTrace]:
            return _prepare_training_baseline(
                state, evaluator, telemetry, train_ids=ids, boot_k=k, work_dir=work_dir, repo_root=repo_root,
                base_sha=base_sha, scope=scope, archive_enabled=bool(gsme_limit),
                sampled=sample_size is not None, require_valid=dataset is not None,
            )

        prepared_round = None
        if sample_size is None:
            clean_traces = prepare_baseline(train_ids, state.clean_loss_k if state.current_round > 0 else 1)

        # Main Red/Blue evolution loop
        coach_round = None
        while state.current_round < max_rounds:
            round_idx = state.current_round + 1
            attempt = state.failed_round_attempts + 1
            if attempt > max_round_attempts:
                print(
                    f"[caho] round {round_idx} exhausted {state.failed_round_attempts} attempts; "
                    f"retaining {state.current_harness_id} without advancing the round.",
                    flush=True,
                )
                break
            print(
                f"\n[caho] ===== ROUND {round_idx}/{max_rounds} "
                f"(attempt={attempt}, ablation={ablation}, H={state.current_harness_id}) =====",
                flush=True,
            )
            if coach_dir and coach_round != round_idx:
                if not harness_control.begin(coach_dir, round_idx):
                    break
                from raven.ops.harness_coach import round_input

                coach_round = round_idx
                first_coach_attempt = attempt
                round_started = time.time()
                settings = round_input(coach_dir, round_idx, hp.get("optimization_goal", ""))
                repairer.user_requirements = "\n".join(filter(None, (settings["goal"], settings["direction"])))
            round_dir = work_dir / f"round_{round_idx:02d}"
            attempt_dir = round_dir if attempt == 1 else round_dir / f"attempt_{attempt:02d}"
            attempt_dir.mkdir(parents=True, exist_ok=True)
            round_frozen = TokenUsage()

            if sample_size is not None and prepared_round != round_idx:
                train_ids = pin_training_cohort(
                    work_dir, round_idx, training_pool, sample_size, sample_seed, state.current_commit_sha,
                )
                print(f"[caho:cohort] round {round_idx}: {len(train_ids)}/{len(training_pool)} training tasks",
                      flush=True)
                clean_traces = prepare_baseline(train_ids, 1)
                prepared_round = round_idx
            if coach_dir and attempt == first_coach_attempt:
                previous_traces, previous_score = clean_traces.copy(), 1 - state.clean_loss
            passing_ids, failing_ids, infra_ids = partition_clean_outcomes(train_ids, clean_traces)
            periodic_every = int(hp.get("periodic_k3_every", 5))
            effective_every = 0 if smoke else periodic_every
            effective_k_periodic = 1 if smoke else int(hp.get("periodic_k", 3))
            is_periodic = (not smoke) and ((periodic_every > 0 and round_idx % periodic_every == 0) or round_idx == max_rounds)
            round_k = l2b_k_for_round(
                round_idx,
                max_rounds=max_rounds,
                every=effective_every,
                k_default=int(hp.get("l2b_k_val", 1)),
                k_periodic=effective_k_periodic,
            )

            flips: list[tuple[AdversarialSample, ExecutionTrace]] = []
            red_stats: dict[str, Any] = {}
            can_run_red = use_red_team and bool(passing_ids) and red_budget > 0

            # Inner Max: White-Box In-Manifold Red Team
            if can_run_red:
                flips, red_stats, red_usage = red_team.generate_and_attack(
                    round_idx=round_idx,
                    round_attempt=attempt,
                    base_sha=base_sha,
                    commit_sha=state.current_commit_sha,
                    harness_id=state.current_harness_id,
                    passing_task_ids=passing_ids,
                    fragility_map=state.fragility_map,
                    out_dir=attempt_dir / "red_team",
                    passing_traces=clean_traces,
                    known_samples=tuple(adv_pool.samples),
                )
                round_frozen.add(red_usage)
                admitted = adv_pool.add_many(sample for sample, _trace in flips)
                red_stats["admitted_count"] = len(admitted)
                red_stats["pool_size"] = len(adv_pool.samples)
                if flips:
                    print(f"[caho:red] flips={len(flips)}, admitted={len(admitted)}, pool={len(adv_pool.samples)}", flush=True)
                    flips = [(s, t) for s, t in flips if adv_pool.get(s.adv_id) is not None]

            # Reserve ordinary edit capacity for each selected, distinct training failure.
            clean_failures = [clean_traces[tid] for tid in failing_ids if not clean_traces[tid].harness_violation]
            covered = {trace.task_id for _, trace in flips} | {trace.task_id for trace in clean_failures}
            # When current flips are absent, leave room for a previously exposed difficulty.
            pool_needed = max(target_limit - len(covered), int(target_limit > 1 and not flips))
            if use_red_team and pool_needed > 0:
                old_flips, replay_usage = recheck_pool_failures(
                    adv_pool, evaluator, parent_sha=state.current_commit_sha, harness_id=state.current_harness_id,
                    covered=covered, limit=pool_needed, out_dir=attempt_dir / "pool_targets",
                    training_ids=set(train_ids), round_idx=round_idx + attempt - 1,
                )
                round_frozen.add(replay_usage)
                flips.extend(old_flips)
            failures = select_failures(
                flips, clean_failures, cursor=state.failed_task_cursor, limit=target_limit,
                attempts=state.repair_task_attempts,
            )
            if not failures:
                telemetry.record_usage(frozen=round_frozen)
                reason = "no verified failing training targets"
                print(f"[caho] round {round_idx} attempt {attempt}: {reason}.", flush=True)
                _record_rejected_attempt(
                    state, telemetry, round_idx, attempt, round_frozen, reason=reason, red_team=red_stats,
                )
                if coach_dir and (not can_run_red or attempt == max_round_attempts):
                    harness_rounds.native_round(coach_dir, work_dir, round_idx, round_started, state,
                                                previous_traces, {}, None, [], None, previous_score)
                if can_run_red:
                    continue
                break
            targets = localize_targets(
                failures, localizer=localizer if use_forking else None, parent_sha=state.current_commit_sha,
                harness_id=state.current_harness_id, out_dir=attempt_dir / "counterfactual",
                adaptive_slots=repairer.adaptive_slots, fragility_map=state.fragility_map,
            )
            state.failed_task_cursor += sum(target.hypothesis is None for target in targets)
            for target in targets:
                round_frozen.add(target.cf.frozen_usage)
                tid = target.trace.task_id
                state.repair_task_attempts[tid] = state.repair_task_attempts.get(tid, 0) + 1
            by_key = {target.key: target for target in targets}
            primary = targets[0]

            clean_anchor_summaries = [
                f"{tid} (steps={clean_traces[tid].step_count}, pass=True)"
                for tid in passing_ids[:6]
            ]
            bloat_signal = _compute_bloat_signal(state)
            if sample_size is None:
                adv_list = list(adv_pool.samples)
            else:
                adv_list, adv_usage = pair_cohort_adversarials(
                    adv_pool, evaluator, training_ids=set(train_ids), parent_sha=state.current_commit_sha,
                    harness_id=state.current_harness_id, current_flips=flips, out_dir=round_dir / "adv_parent",
                )
                round_frozen.add(adv_usage)
            h0_cohort = {
                tid: state.gsme_h0_outcomes[tid] for tid in train_ids
                if state.gsme_h0_outcomes and tid in state.gsme_h0_outcomes
            } if gsme_limit else None
            donor_references = collect_donor_references(
                state.gsme_archive, repo_root=repo_root, parent_sha=state.current_commit_sha,
                clean_traces=clean_traces, adv_samples=adv_list,
                **scope,
            ) if gsme_limit else {}
            # Update baseline adv_loss over current D_adv before gating
            state.adv_loss = (
                sum(s.last_loss for s in adv_list) / len(adv_list) if adv_list else 0.0
            )
            gate_session = gatekeeper.create_streaming_session(
                round_idx=round_idx,
                failing_trace=primary.trace,
                cf=primary.cf,
                clean_task_ids=train_ids,
                baseline_clean_traces=clean_traces,
                adv_samples=adv_list,
                baseline_clean_loss=state.clean_loss,
                baseline_adv_loss=state.adv_loss,
                baseline_cost=state.cost,
                out_dir=attempt_dir / "gatekeeper",
                baseline_commit_sha=state.current_commit_sha,
                k_val=round_k,
                baseline_trials_dir=work_dir / "clean_anchors" / state.current_harness_id,
                gsme_h0_outcomes=h0_cohort,
                max_gate_workers=max(1, min(len(targets) + gsme_limit, int(hp.get("max_streaming_gate_workers", 2)))),
            )
            submitted_ids: set[str] = set()

            def _on_candidate(cand: Any) -> None:
                submitted_ids.add(cand.candidate_id)
                cand_overrides: dict[str, tuple[Any, Any]] = {}
                if cand.target_key is not None:
                    cand_overrides[cand.candidate_id] = (by_key[cand.target_key].trace, by_key[cand.target_key].cf)
                elif donor_references and cand.recombination_of:
                    donor_targets, gsme_usage = resolve_recombination_targets(
                        [cand], donor_references, parent_sha=state.current_commit_sha,
                        parent_id=state.current_harness_id,
                        clean_traces=clean_traces, adv_samples=adv_list, cf=primary.cf, evaluator=evaluator,
                        out_dir=attempt_dir / "gsme",
                    )
                    cand_overrides.update(donor_targets)
                    round_frozen.add(gsme_usage)
                if cand.recombination_of:
                    print(f"[caho:gsme] {cand.candidate_id} from {cand.archive_cell}", flush=True)
                gate_session.submit(cand, target_overrides=cand_overrides)

            try:
                candidates = repairer.generate_for_targets(
                    round_idx=round_idx,
                    round_attempt=attempt,
                    parent_sha=state.current_commit_sha,
                    targets=targets,
                    clean_anchor_summaries=clean_anchor_summaries,
                    work_tmp_dir=repair_root / f"round_{round_idx:02d}",
                    bloat_signal=bloat_signal,
                    recombination_donors=donor_references,
                    recombinations_per_round=gsme_limit,
                    on_candidate=_on_candidate,
                )
                for cand in candidates:
                    if cand.candidate_id not in submitted_ids:
                        _on_candidate(cand)
            except BaseException:
                gate_session.close()
                raise
            print(
                "[caho:repair] candidates: "
                + ", ".join(f"{c.candidate_id}(l0={c.l0_passed}, files={len(c.changed_files)})" for c in candidates),
                flush=True,
            )

            # Outer Min Step 3: Four-stage Gatekeeper (L0 -> L1 -> L2a -> L2b)
            decision, new_clean_map, new_adv_traces = gate_session.finalize(candidates)
            round_frozen.add(decision.frozen_usage)
            telemetry.record_usage(frozen=round_frozen)
            if decision.l2b_results:
                print(
                    f"[caho:gate] L2b confirmed {len(decision.l2b_results)}, "
                    f"{sum(result.passed for result in decision.l2b_results)} qualified for promotion",
                    flush=True,
                )
            print(f"[caho:gate] {decision.reason}", flush=True)
            if gsme_limit:
                observe_round(
                    state.gsme_archive, repo_root=repo_root, ref_namespace=f"refs/caho/{work_dir.name}/gsme",
                    candidates=candidates, decision=decision, round_idx=round_idx,
                    target_module=primary.cf.target_module, target_key=primary.key,
                )
            record_repair_feedback(state.fragility_map, by_key, candidates, decision, round_idx)
            if not decision.accepted:
                _record_rejected_attempt(
                    state, telemetry, round_idx, attempt, round_frozen,
                    reason=decision.reason, red_team=red_stats, gate=decision.to_dict(),
                    candidates=[
                        {"candidate_id": cand.candidate_id, "target_key": cand.target_key,
                         "l0": cand.l0_passed, "l0_reason": cand.l0_reason}
                        for cand in candidates
                    ],
                )
                if coach_dir and attempt == max_round_attempts:
                    harness_rounds.native_round(coach_dir, work_dir, round_idx, round_started, state,
                                                previous_traces, clean_traces, decision, candidates,
                                                None, previous_score)
                continue

            # Outer Min Step 4: State Refresh
            clean_traces = _promote_candidate(
                state, decision, round_idx, repo_root, work_dir, adv_pool, adv_list,
                new_clean_map, new_adv_traces,
            )

            # Structural complexity audit on current commit
            changed_since_h0 = diff_changed_mutable_files(repo_root, base_sha, state.current_commit_sha, **scope)
            with git_ops.worktree_at(repo_root, state.current_commit_sha) as wt:
                complexity = audit_harness_complexity(wt, files=changed_since_h0 or None, **scope)
                core_complexity = audit_harness_complexity(wt, files=None, **scope)
                state.current_code_loc = int(core_complexity["code_loc"])
                state.current_prompt_chars = int(core_complexity["prompt_chars"])

            # Periodic blind test evaluation on dev.txt (every 5 rounds or final round; NEVER fed back).
            blind_test_acc: Optional[float] = None
            blind_infra: list[str] = []
            if test_ids and is_periodic:
                print(
                    f"[caho:blind] running blind dev({len(test_ids)}) x K={round_k} on {state.current_harness_id} ...",
                    flush=True,
                )
                blind_trials, blind_usage = _run_trials(
                    evaluator=evaluator,
                    commit_sha=state.current_commit_sha,
                    harness_id=state.current_harness_id,
                    task_ids=test_ids,
                    k=round_k,
                    out_dir=round_dir / "blind_test",
                    experiment=f"blind_r{round_idx}",
                )
                telemetry.record_usage(frozen=blind_usage)
                blind_flat = [tr for runs in blind_trials.values() for tr in runs]
                valid_blind = [tr for tr in blind_flat if tr.infra_error is None]
                blind_test_acc = round(1.0 - _mean_loss(valid_blind), 4) if valid_blind else None
                blind_infra = sorted(t for t, runs in blind_trials.items() if any(r.infra_error for r in runs))
                blind_acc_str = f"{blind_test_acc * 100:.1f}%" if blind_test_acc is not None else "n/a"
                print(
                    f"[caho:blind] dev({len(test_ids)}) pass@1 (K={round_k}) = {blind_acc_str} "
                    f"(valid={len(valid_blind)}/{len(blind_flat)}, infra_tasks={len(blind_infra)})",
                    flush=True,
                )

            state.current_round = round_idx
            state.failed_round_attempts = 0
            state.save()

            telemetry.log_event(
                "round_summary",
                {
                    "round": round_idx,
                    "attempt": attempt,
                    "ablation": ablation,
                    "harness_id": state.current_harness_id,
                    "commit_sha": state.current_commit_sha,
                    "val_acc": round(1.0 - state.clean_loss, 4),
                    "adv_acc": round(1.0 - state.adv_loss, 4) if adv_list else None,
                    "test_acc": blind_test_acc,
                    "val_test_gap": round((1.0 - state.clean_loss) - blind_test_acc, 4) if blind_test_acc is not None else None,
                    "l2b_k": round_k,
                    "training_count": len(train_ids),
                    "training_pool_count": len(training_pool),
                    "clean_infra_tasks": infra_ids,
                    "blind_infra_tasks": blind_infra,
                    "red_team": red_stats,
                    "counterfactual": primary.cf.to_dict(),  # Primary attribution for older readers.
                    "repair_targets": [
                        {"target_key": t.key, "task_id": t.trace.task_id, "counterfactual": t.cf.to_dict(),
                         "candidate_ids": [c.candidate_id for c in candidates if c.target_key == t.key
                                           and c.strategy_name != "gsme_recombination"]}
                        for t in targets
                    ],
                    "selected_strategies": [c.strategy_name for c in candidates],
                    "mechanism_slots": [
                        {"candidate_id": c.candidate_id, "target_key": c.target_key, "slot": c.edit_slot, "l0": c.l0_passed,
                         "l0_reason": c.l0_reason, "activation_source": c.activation_source}
                        for c in candidates if c.edit_slot
                    ],
                    "gsme": {
                        "archive_cells": len(state.gsme_archive.cells),
                        "available_donors": len(donor_references),
                        "h0_cohort_size": len(h0_cohort or {}),
                        "candidates": [
                            {"candidate_id": c.candidate_id, "donor_sha": c.recombination_of, "cell": c.archive_cell}
                            for c in candidates if c.recombination_of
                        ],
                    },
                    "bloat_signal": bloat_signal,
                    "objective_weights": {"clean_loss": 1.0, "adv_loss": gatekeeper.beta_adv},
                    "gate": decision.to_dict(),
                    "complexity": complexity,
                    "changed_files_since_h0": changed_since_h0,
                    "round_frozen_usage": round_frozen.to_dict(),
                },
            )

            if coach_dir:
                harness_rounds.native_round(coach_dir, work_dir, round_idx, round_started, state,
                                            previous_traces, clean_traces, decision, candidates,
                                            blind_test_acc, previous_score)

    print(
        f"\n[caho] finished {state.current_round} rounds: final={state.current_harness_id} "
        f"({state.current_commit_sha[:12]}) val_acc={(1 - state.clean_loss) * 100:.1f}%",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CAHO: Causal Adversarial Harness Optimization on AppWorld + Raven.")
    parser.add_argument("--config", type=Path, default=Path("caho/configs/appworld_glm53.yaml"))
    parser.add_argument(
        "--ablation",
        choices=("none", "w/o-redteam", "w/o-forking", "off-manifold"),
        default="none",
    )
    parser.add_argument("--smoke", action="store_true", help="3-task 1-round smoke test on port 8670.")
    parser.add_argument("--max-rounds", type=int, default=None)
    parser.add_argument("--port", type=int, default=None, help="Override base AppWorld env port.")
    parser.add_argument("--phase0-check", type=int, default=0, help="Run Phase 0 fork-replay Go/No-Go check on N tasks.")
    args = parser.parse_args(argv)

    if args.phase0_check > 0:
        cfg = load_caho_config(args.config)
        if args.port is not None:
            cfg["subject"]["base_port"] = args.port
        return _run_phase0_check(cfg, args.phase0_check)

    return run_caho(
        args.config,
        ablation=args.ablation,
        smoke=args.smoke,
        max_rounds_override=args.max_rounds,
        port_override=args.port,
    )


if __name__ == "__main__":
    raise SystemExit(main())
