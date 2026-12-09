#!/usr/bin/env python3
"""Evaluate one or more candidate harness commits on a task split and record summary metrics."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from caho.run_caho import _evaluation_backend, _load_task_ids, _task_splits, _workbook_base, load_caho_config
from caho.types import ExecutionTrace
from evolver.tree import git_ops


def _parse_commit_arg(spec: str) -> tuple[str, str]:
    if "=" not in spec:
        raise argparse.ArgumentTypeError(f"Expected label=sha, got {spec!r}")
    label, sha = spec.split("=", 1)
    label = label.strip()
    sha = sha.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", label) or not sha:
        raise argparse.ArgumentTypeError(f"Expected a safe label and non-empty SHA, got {spec!r}")
    return label, sha


def _summarize_traces(label: str, sha: str, traces: list[ExecutionTrace]) -> dict[str, Any]:
    total = len(traces)
    infra = sum(1 for tr in traces if tr.infra_error is not None)
    passed = sum(1 for tr in traces if tr.success)
    passed_valid = sum(1 for tr in traces if tr.success and tr.infra_error is None)
    valid_total = total - infra
    total_prompt = sum(tr.usage.prompt_tokens for tr in traces)
    total_cache_read = sum(tr.usage.cache_read_tokens for tr in traces)
    mean_tokens = round(sum(tr.token_cost for tr in traces) / total, 1) if total else 0.0
    cache_hit_pct = round((total_cache_read / total_prompt) * 100.0, 2) if total_prompt > 0 else 0.0
    mean_steps = round(sum(tr.step_count for tr in traces) / total, 2) if total else 0.0
    mean_elapsed_s = round(sum(tr.elapsed_s for tr in traces) / total, 2) if total else 0.0
    pass_rate_pct = round((passed / total) * 100.0, 2) if total else 0.0
    pass_rate_valid_pct = round((passed_valid / valid_total) * 100.0, 2) if valid_total > 0 else 0.0
    return {
        "label": label,
        "commit_sha": sha,
        "passed": passed,
        "total": total,
        "valid_total": valid_total,
        "pass_rate_pct": pass_rate_pct,
        "pass_rate_valid_pct": pass_rate_valid_pct,
        "infra": infra,
        "mean_tokens": mean_tokens,
        "cache_hit_pct": cache_hit_pct,
        "mean_steps": mean_steps,
        "mean_elapsed_s": mean_elapsed_s,
        "task_pass": {tr.task_id: bool(tr.success) for tr in traces},
        "infra_tasks": {tr.task_id: tr.infra_error for tr in traces if tr.infra_error is not None},
    }


def _compute_pairwise_vs_ref(
    harnesses: dict[str, dict[str, Any]],
    ref_label: str,
) -> dict[str, dict[str, Any]]:
    ref_map: dict[str, bool] = harnesses[ref_label]["task_pass"]
    pairwise: dict[str, dict[str, Any]] = {}
    for label, entry in harnesses.items():
        if label == ref_label:
            continue
        cur_map: dict[str, bool] = entry["task_pass"]
        rescued = [tid for tid in cur_map if cur_map[tid] and not ref_map.get(tid, False)]
        regressed = [tid for tid in cur_map if (not cur_map[tid]) and ref_map.get(tid, False)]
        pairwise[label] = {
            "ref_label": ref_label,
            "rescued_count": len(rescued),
            "regressed_count": len(regressed),
            "net_gain": len(rescued) - len(regressed),
            "rescued": rescued,
            "regressed": regressed,
        }
    return pairwise


def _write_summary_atomic(out_dir: Path, payload: dict[str, Any]) -> None:
    target = out_dir / "summary.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate candidate harness commits on a configured benchmark split.")
    parser.add_argument("--config", type=Path, default=Path("caho/configs/appworld_glm53.yaml"))
    parser.add_argument("--split", type=Path, default=None, help="Task ID file (defaults to subject.test_task_file).")
    parser.add_argument(
        "--commits",
        nargs="+",
        required=True,
        type=_parse_commit_arg,
        help="One or more label=sha pairs to evaluate sequentially.",
    )
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=None, help="Base AppWorld server port.")
    parser.add_argument("--conc", type=int, default=None, help="Concurrent AppWorld servers/workers.")
    parser.add_argument("--max-infra-retries", type=int, default=2)
    parser.add_argument("--no-reuse", action="store_true", help="Re-run even if per-task JSON outputs already exist.")
    args = parser.parse_args(argv)

    cfg = load_caho_config(args.config)
    sub = cfg["subject"]

    _, test_ids, dataset = _task_splits(cfg)
    split_path = args.split.resolve() if args.split is not None else sub.get("test_task_file")
    task_ids = _load_task_ids(Path(split_path)) if args.split is not None else test_ids
    if not task_ids or len(set(task_ids)) != len(task_ids) or (dataset and set(task_ids) - dataset.cases.keys()):
        parser.error("split contains no tasks or unknown task IDs")
    split_label = str(split_path) if split_path else "generated holdout"
    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    git_ops.set_ephemeral_root(out_dir / "tmp_wt")

    base_port = int(args.port if args.port is not None else sub.get("base_port", 0))
    conc = min(int(args.conc if args.conc is not None else sub["conc"]), max(1, len(task_ids)))
    reuse_existing = not bool(args.no_reuse)
    commits: list[tuple[str, str]] = list(args.commits)
    if dataset and any(sha == "base" for _, sha in commits):
        base_sha = _workbook_base(cfg, dataset, out_dir)
        commits = [(label, base_sha if sha == "base" else sha) for label, sha in commits]

    summary_harnesses: dict[str, dict[str, Any]] = {}
    with _evaluation_backend(cfg, out_dir, conc, base_port, dataset) as (evaluator, _):
        for label, sha in commits:
            print(
                f"[caho:eval] evaluating {label} ({sha[:12]}) on {len(task_ids)} tasks from {split_label} ...",
                flush=True,
            )
            items = [{"task_id": tid, "tag": f"{tid}_k0", "mode": "normal", "rng_seed": 0} for tid in task_ids]
            traces = evaluator.evaluate_batch(
                commit_sha=sha,
                harness_id=label,
                items=items,
                out_dir=out_dir / label,
                experiment=f"eval_{label}",
                reuse_existing=reuse_existing,
                max_infra_retries=int(args.max_infra_retries),
            )
            stats = _summarize_traces(label, sha, traces)
            summary_harnesses[label] = stats
            print(
                f"[caho:eval] {label} ({sha[:12]}): "
                f"pass={stats['passed']}/{stats['total']} ({stats['pass_rate_pct']:.1f}%) "
                f"infra={stats['infra']} mean_tokens={stats['mean_tokens']:.0f} "
                f"cache_hit={stats['cache_hit_pct']:.1f}% mean_steps={stats['mean_steps']:.1f} "
                f"mean_elapsed={stats['mean_elapsed_s']:.1f}s",
                flush=True,
            )

            ref_label = "H_0" if "H_0" in summary_harnesses else next(iter(summary_harnesses))
            payload = {
                "split_file": split_label,
                "total_tasks": len(task_ids),
                "reference_label": ref_label,
                "harnesses": summary_harnesses,
                "pairwise_vs_ref": _compute_pairwise_vs_ref(summary_harnesses, ref_label),
            }
            _write_summary_atomic(out_dir, payload)

    print(f"[caho:eval] completed {len(summary_harnesses)} harnesses; wrote {out_dir / 'summary.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
