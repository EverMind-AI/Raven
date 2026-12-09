"""AST structural complexity & prompt-length auditor for Raven harness commits."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import Any

from caho.runtime.static_gate import is_mutable_raven_path

_BRANCH_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.ExceptHandler,
    ast.IfExp,
    ast.Assert,
    ast.comprehension,
)


def _cyclomatic_complexity(tree: ast.AST) -> int:
    cc = 1
    for node in ast.walk(tree):
        if isinstance(node, _BRANCH_NODES):
            cc += 1
        elif isinstance(node, ast.BoolOp):
            cc += max(0, len(node.values) - 1)
    return cc


def _code_loc(source: str) -> int:
    return sum(1 for line in source.splitlines() if line.strip() and not line.lstrip().startswith("#"))


def audit_harness_complexity(worktree: Path, files: list[str] | None = None, *, whitelist_prefixes=None) -> dict[str, Any]:
    """Compute code LOC, McCabe cyclomatic complexity, and APPWORLD_PROMPT length."""
    target_files = files or [
        "benchmarks/appworld/agent_cli.py",
        "benchmarks/appworld/tool.py",
        "raven/agent/harness/planning.py",
        "raven/agent/harness/memory.py",
        "raven/agent/harness/capability.py",
        "raven/agent/harness/action.py",
    ]
    scope = (whitelist_prefixes,) if whitelist_prefixes else ()
    if whitelist_prefixes and not files:
        target_files = [
            p.relative_to(worktree).as_posix()
            for prefix in whitelist_prefixes for p in (worktree / prefix).rglob("*")
        ]
    total_loc = 0
    total_cc = 0
    per_file: dict[str, dict[str, int]] = {}
    prompt_chars = 0

    for rel in sorted(set(target_files)):
        if not is_mutable_raven_path(rel, *scope):
            continue
        p = worktree / rel
        if not p.is_file():
            continue
        if whitelist_prefixes and p.name in ("prompt.txt", "description.txt"):
            prompt_chars += len(p.read_text(encoding="utf-8"))
        if p.suffix != ".py":
            continue
        src = p.read_text(encoding="utf-8", errors="replace")
        loc = _code_loc(src)
        try:
            tree = ast.parse(src, filename=rel)
            cc = _cyclomatic_complexity(tree)
            if rel == "benchmarks/appworld/agent_cli.py":
                for node in tree.body:
                    if isinstance(node, ast.Assign):
                        for target in node.targets:
                            if isinstance(target, ast.Name) and target.id == "APPWORLD_PROMPT":
                                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                                    prompt_chars = len(node.value.value)
        except SyntaxError:
            cc = 0
        total_loc += loc
        total_cc += cc
        per_file[rel] = {"loc": loc, "cyclomatic_complexity": cc}

    return {
        "code_loc": total_loc,
        "ast_cyclomatic_complexity": total_cc,
        "prompt_chars": prompt_chars,
        "prompt_token_est": max(0, prompt_chars // 4),
        "files": per_file,
    }


def diff_changed_mutable_files(repo_root: Path, base_sha: str, commit_sha: str, *, whitelist_prefixes=None) -> list[str]:
    """List mutable files changed between ``base_sha`` and ``commit_sha``."""
    if not base_sha or not commit_sha or base_sha == commit_sha:
        return []
    cp = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--name-only", base_sha, commit_sha],
        capture_output=True,
        text=True,
        check=False,
    )
    if cp.returncode != 0:
        return []
    scope = (whitelist_prefixes,) if whitelist_prefixes else ()
    return [line.strip() for line in cp.stdout.splitlines() if line.strip() and is_mutable_raven_path(line.strip(), *scope)]
