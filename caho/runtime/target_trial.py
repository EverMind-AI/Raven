"""Shared target trial setup for editor checks and formal L1."""

from caho.types import ExecutionTrace


def l1_fork_step(step_idx: int, use_fork_replay: bool) -> int | None:
    return step_idx if use_fork_replay and step_idx > 0 else None


def target_trial_args(
    target: ExecutionTrace, fork_step_idx: int | None, activation_source: str | None,
) -> dict:
    """Keep the task, seed, perturbation and replay source consistent."""
    return {
        "task_id": target.task_id,
        "mode": "fork_replay" if fork_step_idx is not None else "normal",
        "source_trace": target if fork_step_idx is not None else None,
        "target_step_idx": fork_step_idx,
        "perturbation": target.perturbation,
        "rng_seed": target.rng_seed,
        **({"activation_source": activation_source} if activation_source else {}),
    }
