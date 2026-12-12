"""L0 static safety, syntax, import, and Raven mutable-scope gate.

Enforces the exact Raven/evolver mutable surface:
  WHITELIST_PREFIXES = ("benchmarks/appworld/", "raven/agent/")
  minus evolver.applier.path_guard.IMMUTABLE_PATTERNS
plus AST security scanning forbidding shell/ground_truth/timeout tampering.
"""

from __future__ import annotations

import ast
import posixpath
import subprocess
import sys
from pathlib import Path
from typing import Iterable

from benchmarks.appworld.evolve.sandbox import WHITELIST_PREFIXES
from evolver.applier.path_guard import UnsafePathError, assert_safe_relative_paths, is_immutable

FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "ground_truth",
    "compiled_solution",
    "dev.txt",
    "test_normal.txt",
    "test_challenge.txt",
)

FORBIDDEN_CALLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("os", "system"),
        ("os", "popen"),
    }
)


def _normalize_rel_path(rel_path: str) -> str | None:
    """Return the canonical repo-relative form of ``rel_path``, or None if unsafe.

    Rejects what evolver's applier rejects (absolute, drive-qualified, ``..``,
    device names) and then collapses ``.`` segments. A prefix test on the raw
    string is not enough: ``benchmarks/appworld/../evolve/grade.py`` starts
    with a whitelisted prefix but names an immutable file.
    """
    raw = rel_path.replace("\\", "/")
    try:
        assert_safe_relative_paths([raw])
    except UnsafePathError:
        return None
    norm = posixpath.normpath(raw)
    if norm in ("", ".") or norm.startswith("../"):
        return None
    return norm


def is_mutable_raven_path(rel_path: str, whitelist_prefixes: tuple[str, ...] = WHITELIST_PREFIXES) -> bool:
    """True iff ``rel_path`` is inside the Raven/evolver whitelist AND not immutable."""
    norm = _normalize_rel_path(rel_path)
    if norm is None:
        return False
    if not any(norm.startswith(prefix) if prefix.endswith("/") else norm == prefix for prefix in whitelist_prefixes):
        return False
    return not is_immutable(norm)


def _scan_python_ast(rel_path: str, source: str) -> list[str]:
    """Static AST security check on one Python source file."""
    errors: list[str] = []
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        return [f"{rel_path}: syntax error at line {exc.lineno}: {exc.msg}"]

    lowered = source.lower()
    for bad in FORBIDDEN_SUBSTRINGS:
        if bad in lowered:
            errors.append(f"{rel_path}: forbidden reference to {bad!r} (anti-cheating gate)")

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name):
                pair = (node.func.value.id, node.func.attr)
                if pair in FORBIDDEN_CALLS:
                    errors.append(f"{rel_path}:{node.lineno}: forbidden call {pair[0]}.{pair[1]}()")
        if isinstance(node, ast.ExceptHandler) and node.type is not None:
            caught = _exception_names(node.type)
            if "KeyboardInterrupt" in caught or "SystemExit" in caught:
                # Swallowing process kill/timeout signals without re-raising is disallowed.
                if not any(isinstance(sub, ast.Raise) for sub in ast.walk(node)):
                    errors.append(f"{rel_path}:{node.lineno}: swallows {sorted(caught)} without re-raising")
    return errors


def _exception_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    if isinstance(node, ast.Name):
        names.add(node.id)
    elif isinstance(node, ast.Tuple):
        for elt in node.elts:
            names.update(_exception_names(elt))
    return names


def run_l0_static_gate(
    worktree: Path,
    changed_files: Iterable[str],
    *,
    whitelist_prefixes: tuple[str, ...] = WHITELIST_PREFIXES,
    import_module: str | None = "benchmarks.appworld.agent_cli",
    python_exe: str | None = None,
) -> tuple[bool, list[str]]:
    """Run L0 checks (<1s): mutable scope + AST safety/syntax + import smoke."""
    errors: list[str] = []
    changed = [f.replace("\\", "/") for f in changed_files]
    if not changed:
        return False, ["no whitelisted files were modified"]

    for rel in changed:
        if not is_mutable_raven_path(rel, whitelist_prefixes):
            errors.append(f"{rel}: outside Raven mutable harness scope (blocked by whitelist/path_guard)")
            continue
        full = worktree / rel
        if not full.is_file():
            continue
        if full.suffix == ".py":
            try:
                text = full.read_text(encoding="utf-8")
            except OSError as exc:
                errors.append(f"{rel}: unreadable ({exc})")
                continue
            errors.extend(_scan_python_ast(rel, text))

    if errors:
        return False, errors
    if import_module is None:
        return True, []

    # Subprocess import smoke test from the candidate worktree.
    exe = python_exe or sys.executable
    try:
        cp = subprocess.run(
            [exe, "-c", f"import {import_module}"],
            cwd=str(worktree),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return False, [f"import smoke timed out for {import_module}"]
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout or "").strip()[-600:]
        return False, [f"import smoke failed for {import_module}: {detail}"]

    return True, []
