"""Exercise selective CI checks against real changed, removed and renamed Git paths."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "user.name=CI Fixture", "-c", "user.email=ci@example.invalid", *args],
        cwd=root,
        text=True,
        stderr=subprocess.PIPE,
    ).strip()


@pytest.mark.parametrize(
    ("path", "change", "selected"),
    [
        ("README.md", "edit", set()),
        ("ui-web/src/app.tsx", "edit", set()),
        ("agents/fixture.json", "edit", {"launch"}),
        ("raven/security/fixture.py", "edit", {"install"}),
        ("raven/providers/rates.py", "edit", {"models"}),
        ("tests/test_subagent_model_reuse.py", "delete", {"models"}),
        ("tests/integration/test_agent_model_reuse_real_process.py", "rename", {"models"}),
        ("tests/integration/install_environment.py", "edit", {"install", "models"}),
        ("tests/test_ci_agent_checks.py", "edit", {"models"}),
        ("raven/rpc/methods/subagents.py", "edit", {"install", "models"}),
        ("raven/agent/subagent/backends/model_reuse.py", "edit", {"launch", "install", "models"}),
        ("raven/utils/native_install.py", "edit", {"launch", "install", "models"}),
        ("raven/config/schema.py", "edit", {"launch", "install", "models"}),
        ("uv.lock", "edit", {"launch", "install", "models"}),
        (".github/workflows/ci.yml", "edit", {"launch", "install", "models"}),
    ],
)
def test_agent_check_selection_follows_changed_paths(tmp_path, path, change, selected):
    _assert_selection(tmp_path, path, change, selected)


@pytest.mark.parametrize("base", ["", "0" * 40])
def test_agent_check_selection_keeps_pushes_and_missing_bases_covered(tmp_path, base):
    _assert_selection(tmp_path, "README.md", "edit", {"launch", "install", "models"}, base=base)


def _assert_selection(root, path, change, selected, *, base=None):
    bash = shutil.which("bash")
    if bash is None or shutil.which("git") is None:
        pytest.skip("The workflow selector requires Bash and Git")
    _git(root, "init", "-q")
    (root / ".fixture").write_text("fixture\n", encoding="utf-8")
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("before\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "test: create CI fixture")
    previous = _git(root, "rev-parse", "HEAD")
    if change == "delete":
        target.unlink()
    elif change == "rename":
        target.rename(root / "README.md")
    else:
        target.write_text("after\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "test: change CI fixture")
    output = root / "output"
    jobs = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    selector = next(step for step in jobs["unit"]["steps"] if step.get("id") == "agent_checks")
    windows_selector = next(step for step in jobs["windows-acp"]["steps"] if step.get("id") == "agent_checks")
    assert selector == windows_selector
    subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", selector["run"]],
        cwd=root,
        env={**os.environ, "BASE": previous if base is None else base, "GITHUB_OUTPUT": output.as_posix()},
        check=True,
        capture_output=True,
        text=True,
    )
    assert dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines()) == {
        suite: str(suite in selected).lower() for suite in ("launch", "install", "models")
    }


def test_windows_model_checks_use_the_model_selector_and_keep_main_scheduling():
    jobs = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    model_steps = [
        step
        for step in jobs["windows-acp"]["steps"]
        if "connector-unit.xml" in step.get("run", "") or step.get("env", {}).get("RAVEN_VERIFY_MANAGED_ANTIGRAVITY")
    ]
    model_steps = [step for step in model_steps if step.get("shell") != "python"]
    assert len(model_steps) == 2
    assert all(step.get("if") == "steps.agent_checks.outputs.models == 'true'" for step in model_steps)
    assert jobs["unit"]["strategy"]["matrix"]["shard"] == [f"{index}/6" for index in range(1, 7)]
    unit_run = next(step["run"] for step in jobs["unit"]["steps"] if "make coverage-shard" in step.get("run", ""))
    assert all(flag in unit_run for flag in ("--dist=worksteal", "--idle-ceiling-strict", "--junitxml="))
