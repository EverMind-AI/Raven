"""Collect comparable full-task target trials for an immutable parent and child."""

from collections.abc import Callable
from math import ceil
from pathlib import Path
from time import monotonic

from caho.runtime.evaluator import AppWorldEvaluator, _cache_matches, read_cached_trace
from caho.runtime.target_trial import target_trial_args
from caho.types import ExecutionTrace, RepairCandidate, TokenUsage

SEED_START = 1000
RESPONSE_RESERVE_S = 30


def paired_check_timeout_s(required: int, conc: int, trial_s: float, *, replay: bool = False) -> int:
    """Fit the initial parent and child batches, optional replay, and response overhead."""
    waves = 2 * ceil(required / max(1, conc)) + int(replay)
    return ceil(waves * trial_s + 2 * RESPONSE_RESERVE_S)


class TargetPairSampler:
    def __init__(
        self,
        evaluator: AppWorldEvaluator,
        candidate: RepairCandidate,
        target: ExecutionTrace,
        parent_sha: str,
        trials_dir: Path,
        max_pairs: int,
        *,
        valid_score: Callable[[ExecutionTrace], bool] = lambda _: True,
        parent_dir: Path | None = None,
        deadline: float | None = None,
        first_tag: int | None = None,
    ):
        if candidate.commit_sha is None or candidate.parent_sha != parent_sha or target.commit_sha != parent_sha:
            raise ValueError("paired target requires frozen commits and a target from its parent")
        self.evaluator = evaluator
        self.candidate = candidate
        self.max_pairs = max_pairs
        self.deadline = deadline
        self.valid_score = valid_score
        self.usage = TokenUsage()
        self.trials: list[tuple[int, ExecutionTrace, ExecutionTrace]] = []
        self.valid: list[tuple[ExecutionTrace, ExecutionTrace]] = []
        self.reused = 0
        self.batch_index = 0
        self.commits = {"parent": parent_sha, "candidate": candidate.commit_sha}
        self.dirs = {
            "parent": parent_dir if parent_dir is not None else trials_dir / "parent",
            "candidate": trials_dir / "candidate",
        }
        self.items = {
            arm: [{
                **target_trial_args(target, None, candidate.activation_source if arm == "candidate" else None),
                "rng_seed": SEED_START + index,
                "tag": f"trial_{SEED_START + index}" if first_tag is None else f"trial_{first_tag + index:02d}",
            } for index in range(max_pairs)] for arm in self.commits
        }
        self.cached = {
            arm: {index: trace for index, item in enumerate(self.items[arm])
                  if (trace := self._read(arm, item)) is not None} for arm in self.commits
        }
        saved = self.cached["parent"].keys() | self.cached["candidate"].keys()
        self.order = sorted(range(max_pairs), key=lambda index: (index not in saved, index))
        self.candidate_observations = dict(self.cached["candidate"])
        # A later explicit retry can recover exhausted infrastructure-only failures.
        # Leave complete valid cohorts and candidate violations immutable on reread.
        complete = self.cached["parent"].keys() & self.cached["candidate"].keys()
        self.retry_infra = (
            len(complete) == max_pairs
            and not any(t.harness_violation for t in self.cached["candidate"].values())
        )

    def _read(self, arm: str, item: dict) -> ExecutionTrace | None:
        trace = read_cached_trace(
            self.dirs[arm] / f"{item['tag']}.json", commit_sha=self.commits[arm], item=item, allow_failed=True,
        )
        if trace is None or trace.infra_error is not None or trace.harness_violation is not None:
            return trace
        return trace if self.valid_score(trace) else None

    @property
    def deadline_reached(self) -> bool:
        return self.deadline is not None and monotonic() >= self.deadline

    def _valid_pair(self, index: int, parent: ExecutionTrace, child: ExecutionTrace) -> bool:
        return all(
            _cache_matches(trace, commit_sha=self.commits[arm], item=self.items[arm][index])
            and self.valid_score(trace)
            for arm, trace in (("parent", parent), ("candidate", child))
        )

    def collect(self, required: int, progress: Callable[[], None] | None = None) -> None:
        total_cached_valid = sum(
            self._valid_pair(i, t, self.cached["candidate"][i])
            for i, t in self.cached["parent"].items() if i in self.cached["candidate"]
        )
        retry_infra = self.retry_infra and total_cached_valid < required
        while len(self.valid) < required and len(self.trials) < self.max_pairs and not self.deadline_reached:
            if progress:
                progress()
            start = len(self.trials)
            end = min(self.max_pairs, start + required - len(self.valid))
            indices = self.order[start:end]
            arms = ("parent", "candidate") if self.batch_index % 2 == 0 else ("candidate", "parent")
            rows = {arm: {} for arm in arms}
            fresh = set()
            for arm in arms:
                for i in indices:
                    trace = self.cached[arm].get(i)
                    if trace is not None and not (retry_infra and trace.infra_error is not None):
                        rows[arm][i] = trace
                missing = [i for i in indices if i not in rows[arm]]
                if missing and not self.deadline_reached:
                    results = self.evaluator.evaluate_batch(
                        commit_sha=self.commits[arm],
                        harness_id="l1_parent" if arm == "parent" else self.candidate.candidate_id,
                        items=[self.items[arm][i] for i in missing], out_dir=self.dirs[arm],
                        experiment=f"{self.candidate.candidate_id}_l1t_{arm}",
                        reuse_existing=False, max_infra_retries=0,
                    )
                    for i, trace in zip(missing, results, strict=True):
                        item = self.items[arm][i]
                        if (trace.task_id, trace.commit_sha, trace.rng_seed, trace.mode) != (
                            item["task_id"], self.commits[arm], item["rng_seed"], item.get("mode", "normal"),
                        ):
                            raise ValueError("L1 batch returned a mismatched task, version, seed or mode")
                        rows[arm][i] = trace
                        fresh.add(i)
                        self.usage.add(trace.usage)
                if arm == "candidate":
                    self.candidate_observations.update(rows[arm])
            self.batch_index += 1
            for i in indices:
                if i not in rows["parent"] or i not in rows["candidate"]:
                    return
                parent, child = rows["parent"][i], rows["candidate"][i]
                self.trials.append((self.items["parent"][i]["rng_seed"], parent, child))
                if self._valid_pair(i, parent, child):
                    self.valid.append((parent, child))
                    self.reused += i not in fresh
            if any(child.harness_violation is not None for child in self.candidate_observations.values()):
                return
