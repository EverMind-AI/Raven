"""Candidate contracts for CAHO's mechanism-diverse edit slots."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path

from caho.types import CounterfactualResult, task_family
from evolver.tree import git_ops

RUNTIME_SLOTS = ("runtime", "runtime_alternative")


def expanded_slots_supported(cf: CounterfactualResult) -> bool:
    """Require a full flip at the selected boundary before spending extra edits."""
    return cf.cte >= 1.0 and cf.intervened_loss == 0.0 and not cf.used_coupled_fallback


def alternative_runtime_evidence(cf: CounterfactualResult) -> CounterfactualResult:
    """Prefer a separately verified boundary in a different module, when available."""
    other = [
        probe for probe in cf.probed_steps
        if probe["module_name"] != cf.target_module and probe["cte"] >= 1.0
        and probe["intervened_loss"] == 0.0
    ]
    if not other:
        return cf
    probe = max(other, key=lambda p: (p["partial_cte"], -p["step_idx"]))
    return replace(
        cf, target_step_idx=probe["step_idx"], target_module=probe["module_name"],
        coupled_module=None, cte=probe["cte"], partial_cte=probe["partial_cte"],
        orig_loss=probe["orig_loss"], intervened_loss=probe["intervened_loss"],
        intervention_payload=probe["intervention"], rationale=probe["rationale"],
    )


def slot_directive(slot: str, source: str | None, *, workbook: bool = False) -> str:
    if slot == "text":
        if workbook:
            return "TEXT SLOT: Refine only prompt.txt or description.txt for a general workbook task contract."
        return (
            "TEXT SLOT: Clarify the smallest general text contract in APPWORLD_PROMPT or the execute "
            "tool description. Keep executable behavior and other files unchanged."
        )
    if slot in RUNTIME_SLOTS:
        focus = (
            "Fix the faulty step locally when its trigger condition holds. "
            if slot == "runtime" else
            "Develop a second executable route. If a separate boundary is supplied, implement there. "
            "Otherwise use upstream state preparation or downstream detection and recovery, "
            "with a different call site from a direct fix at the faulty step. "
        )
        return (
            "RUNTIME SLOT: Deliver a connected, executable change in a tool, validator, state manager, "
            "or control flow. " + focus + "Prompt text alone, "
            "an uncalled helper, and telemetry alone do not qualify. Wire the behavior into the active "
            "path; a minimal description change for wiring is fine. "
            "Import activation_beacon from evolver.activation.ledger and use "
            f"activation_beacon({source!r}, '<site>') only where the new behavior actually runs. "
            "Run a small local check covering both an affected and a normal input. Explain the "
            "observable effect and its trigger in MECHANISM."
        )
    if slot == "simplification":
        return (
            "SIMPLIFICATION SLOT: Identify an existing instruction, wrapper, or branch that repeats or "
            "conflicts with working behavior. Remove or consolidate it while preserving the relevant "
            "call path. Make a net reduction of substantive source or prompt content; whitespace alone "
            "does not count. Explain which conflict this removes and why the target should improve."
        )
    return (
        "ALTERNATIVE SLOT: Address a distinct hypothesis or implementation. Consider simplifying a "
        "conflicting rule, loading a skill on demand, or changing a different part of the execution path. "
        "Explain how your approach differs from a text-contract fix and a direct runtime fix."
    )


def _is_beacon_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "activation_beacon"


class _BehaviorAst(ast.NodeTransformer):
    """Ignore passive text and beacon plumbing when checking for a runtime change."""

    def __init__(self, path: str):
        self.path = path

    def visit_Expr(self, node: ast.Expr):
        if _is_beacon_call(node.value) or isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return None
        return self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        if node.module == "evolver.activation.ledger":
            node.names = [alias for alias in node.names if alias.name != "activation_beacon"]
            if not node.names:
                return None
        return node

    def visit_Assign(self, node: ast.Assign):
        if self.path == "benchmarks/appworld/agent_cli.py" and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id == "APPWORLD_PROMPT":
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    node.value = ast.Constant(value="")
        return self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef):
        self.generic_visit(node)
        if self.path == "benchmarks/appworld/tool.py" and node.name == "description" and len(node.body) == 1:
            stmt = node.body[0]
            if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                stmt.value = ast.Constant(value="")
        return node

    def visit_If(self, node: ast.If):
        self.generic_visit(node)
        return node if node.body or node.orelse else None


def validate_slot(
    slot: str,
    source: str | None,
    repo_root: Path,
    parent_sha: str,
    files: dict[str, bytes],
    deletions: tuple[str, ...],
    *,
    workbook: bool = False,
) -> str | None:
    """Return a rejection reason for changes that fail their explicit slot contract."""
    if slot not in ("text", *RUNTIME_SLOTS, "simplification"):
        return None
    changes = set(files) | set(deletions)
    text_paths = (
        {"benchmarks/spreadsheetbench/harness/prompt.txt", "benchmarks/spreadsheetbench/harness/description.txt"}
        if workbook else {"benchmarks/appworld/agent_cli.py", "benchmarks/appworld/tool.py"}
    )
    if slot == "text" and changes - text_paths:
        return "text slot must only change the AppWorld prompt or execute description"

    changed_behavior = False
    has_beacon = False
    content_delta = 0
    for path in sorted(changes):
        if slot != "simplification" and not path.endswith(".py"):
            continue
        try:
            before = git_ops.read_file_at(repo_root, parent_sha, path)
        except git_ops.GitOpError as exc:
            if exc.returncode == -1:
                raise
            before = b""
        if slot == "simplification":
            content_delta += len(b"".join(files.get(path, b"").split())) - len(b"".join(before.split()))
            continue
        after = ast.parse(files.get(path, b""))
        if source:
            has_beacon |= any(
                _is_beacon_call(node) and node.args and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == source
                for node in ast.walk(after)
            )
        changed_behavior |= ast.dump(_BehaviorAst(path).visit(after)) != ast.dump(
            _BehaviorAst(path).visit(ast.parse(before))
        )
    if slot == "text" and changed_behavior:
        return "text slot changed executable code"
    if slot in RUNTIME_SLOTS and not changed_behavior:
        return "runtime slot has no executable behavior change beyond text and instrumentation"
    if slot in RUNTIME_SLOTS and not has_beacon:
        return "runtime slot missing its activation beacon"
    if slot == "simplification" and content_delta >= 0:
        return "simplification slot did not reduce non-whitespace content"
    return None


def rotating_family_subset(task_ids: list[str], size: int, round_idx: int) -> list[str]:
    """Pick one variant per family before adding additional siblings."""
    families: dict[str, list[str]] = {}
    for task_id in task_ids:
        families.setdefault(task_family(task_id), []).append(task_id)
    variants_by_priority = [
        choices[(level + round_idx + index) % len(choices)]
        for level in range(max(map(len, families.values()), default=0))
        for index, choices in enumerate(families.values())
        if level < len(choices)
    ]
    return variants_by_priority[:size]
