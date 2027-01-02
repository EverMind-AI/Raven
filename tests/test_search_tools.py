"""Unit tests for the grep and find search tools.

Tests exercise both the bundled ripgrep path and the pure-Python fallback
(forced by disabling binary resolution).
"""

from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from raven.agent.tools import file_search
from raven.agent.tools.file_search import FindTool, GrepTool


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("import os\ndef hello():\n    return 'world'\n")
    (tmp_path / "src" / "util.py").write_text("def helper():\n    return 42\n")
    (tmp_path / "README.md").write_text("# Title\nhello there\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "junk.py").write_text("def hello():\n    pass\n")
    return tmp_path


# ── grep ────────────────────────────────────────────────────────────────


async def test_grep_content_finds_match(tree: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern=r"def hello")
    assert "app.py" in out
    assert "node_modules" not in out  # ignored dir


async def test_grep_no_match(tree: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern=r"zzz_nonexistent")
    assert out == "No matches found."


async def test_grep_glob_filter(tree: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="hello", glob="*.md")
    assert "README.md" in out
    assert "app.py" not in out


async def test_grep_files_with_matches(tree: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern=r"def hello", output_mode="files_with_matches")
    assert "app.py" in out
    assert ":" not in out.split("\n")[0]  # path only, no line content


async def test_grep_count(tree: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="def", output_mode="count")
    assert "app.py:1" in out
    assert "util.py:1" in out


async def test_grep_case_insensitive(tree: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="HELLO", case_insensitive=True)
    assert "app.py" in out


async def test_grep_invalid_regex(tree: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="(unclosed")
    assert "invalid regular expression" in out


async def test_grep_python_fallback(tree: Path, monkeypatch):
    monkeypatch.setattr(file_search, "_resolve_rg", lambda: None)
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern=r"def hello")
    assert "app.py" in out
    assert "node_modules" not in out


async def test_grep_fallback_skips_binary(tree: Path, monkeypatch):
    (tree / "blob.bin").write_bytes(b"def hello\x00\x01binary")
    monkeypatch.setattr(file_search, "_resolve_rg", lambda: None)
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="hello")
    assert "blob.bin" not in out


async def test_grep_context(tree: Path, monkeypatch):
    monkeypatch.setattr(file_search, "_resolve_rg", lambda: None)  # deterministic format
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="return 'world'", context=1)
    assert "def hello" in out  # context line above the match


async def test_grep_outside_allowed_dir(tmp_path: Path):
    workspace = tmp_path / "chanwork"
    workspace.mkdir()
    tool = GrepTool(workspace=workspace, allowed_dirs=(workspace,))
    out = await tool.execute(pattern="x", path="/etc")
    assert "Error" in out


async def test_grep_uses_bundled_rg_without_path(tree: Path, monkeypatch):
    monkeypatch.setenv("PATH", "")

    def unexpected_fallback(*args, **kwargs):
        pytest.fail("The installed rg must work without its scripts directory on PATH")

    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    monkeypatch.setattr(tool, "_run_python", unexpected_fallback)
    out = await tool.execute(pattern="def hello")
    assert "src/app.py:2:def hello():" in out
    assert "node_modules" not in out
    assert await tool.execute(pattern="zzz_nonexistent") == "No matches found."


@pytest.mark.parametrize("system_rg", ["/system/rg", None])
def test_rg_resolution_without_bundled_binary(tmp_path, monkeypatch, system_rg):
    monkeypatch.setattr(file_search, "sysconfig", SimpleNamespace(get_path=lambda _: str(tmp_path)))
    monkeypatch.setattr(file_search.shutil, "which", lambda _: system_rg)
    assert file_search._resolve_rg() == system_rg


@pytest.mark.parametrize("output_mode", ["content", "files_with_matches", "count"])
async def test_grep_completed_fallback_no_match(tree: Path, monkeypatch, output_mode):
    monkeypatch.setattr(file_search, "_resolve_rg", lambda: None)
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="zzz_nonexistent", output_mode=output_mode)
    assert out == "No matches found."


@pytest.fixture
def locked(tree: Path):
    data = tree / "data"
    data.mkdir()
    (data / "table.txt").write_text("hello\n")
    data.chmod(0)
    if os.access(data, os.R_OK):
        data.chmod(0o755)
        pytest.skip("this account can read a directory with no permission bits")
    yield data
    data.chmod(0o755)


@pytest.mark.parametrize("output_mode", ["content", "files_with_matches", "count"])
async def test_grep_keeps_matches_beside_an_unreadable_directory(tree: Path, locked: Path, output_mode):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="hello", output_mode=output_mode)
    warning, _, matches = out.partition("\n\n")
    assert warning.startswith("Warning:") and warning.endswith("skipped: data")
    assert "src/app.py" in matches
    assert "README.md" in matches


async def test_grep_no_match_names_the_unreadable_directory(tree: Path, locked: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="zzz_nonexistent")
    assert "skipped: data\n" in out
    assert out.endswith("No matches found.")


async def test_grep_unreadable_search_root_is_an_error(tree: Path, locked: Path):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="hello", path="data")
    assert out.startswith("Error running rg:")


@pytest.mark.parametrize("args", [{"pattern": "(?<=def )hello"}, {"pattern": "hello", "glob": "a["}])
async def test_grep_rejected_by_rg_is_an_error(tree: Path, locked: Path, args):
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(**args)
    assert out.startswith("Error running rg:")


async def test_grep_warning_caps_the_unreadable_paths(tree: Path, locked: Path):
    for i in range(7):
        (tree / f"secret{i}").write_text("hello\n")
        (tree / f"secret{i}").chmod(0)
    tool = GrepTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="hello")
    assert "and 3 more\n" in out
    assert "src/app.py" in out


# ── grep: rg stderr, fed in synthetic (no chmod, so it runs under root too) ──

_CONFIG_DIAG = "rg: failed to read the file specified in RIPGREP_CONFIG_PATH: /nope/rgrc: No such file or directory (os error 2)"
_GLOB_DIAG = "rg: error parsing flag -g: error parsing glob 'a[': unclosed character class; missing ']'"
_REGEX_DIAG = "rg: regex parse error:\n    (?<=def )hello\n    ^^^^^^\nerror: look-around, including look-ahead and look-behind, is not supported"


def test_unreadable_descendants_lf_and_crlf(tmp_path: Path):
    a = f"rg: {tmp_path / 'a'}: Permission denied (os error 13)"
    b = f"rg: {tmp_path / 'b'}: Permission denied (os error 13)"
    expected = [str(tmp_path / "a"), str(tmp_path / "b")]
    assert file_search._unreadable_descendants(f"{a}\n{b}", tmp_path) == expected
    # rg on Windows ends records with CRLF; the earlier path must not keep a \r
    assert file_search._unreadable_descendants(f"{a}\r\n{b}\r\n", tmp_path) == expected


def test_unreadable_descendants_rejects_root_and_outside(tmp_path: Path):
    root = f"rg: {tmp_path}: Permission denied (os error 13)"
    outside = f"rg: {tmp_path.parent / 'other'}: Permission denied (os error 13)"
    below = f"rg: {tmp_path / 'a'}: Permission denied (os error 13)"
    assert file_search._unreadable_descendants(root, tmp_path) is None
    assert file_search._unreadable_descendants(f"{below}\n{root}", tmp_path) is None
    assert file_search._unreadable_descendants(f"{below}\n{outside}", tmp_path) is None


@pytest.mark.parametrize("diag", [_CONFIG_DIAG, _GLOB_DIAG, _REGEX_DIAG])
def test_unreadable_descendants_rejects_mixed_diagnostics(tmp_path: Path, diag: str):
    below = f"rg: {tmp_path / 'a'}: Permission denied (os error 13)"
    assert file_search._unreadable_descendants(f"{below}\n{diag}", tmp_path) is None
    assert file_search._unreadable_descendants(f"{diag}\n{below}", tmp_path) is None


def test_unreadable_descendants_windows_and_macos_messages():
    base = PureWindowsPath("C:/work/proj")
    win = "rg: C:\\work\\proj\\sub\\x.txt: Access is denied. (os error 5)\r\nrg: C:/work/proj/y: Access is denied. (os error 5)\r\n"
    assert file_search._unreadable_descendants(win, base) == ["C:\\work\\proj\\sub\\x.txt", "C:/work/proj/y"]
    assert file_search._unreadable_descendants("rg: D:\\other\\z: Access is denied. (os error 5)", base) is None
    mac = "rg: /Users/me/proj/Library/x: Operation not permitted (os error 1)"
    assert file_search._unreadable_descendants(mac, Path("/Users/me/proj")) == ["/Users/me/proj/Library/x"]


class _FakeRg:
    def __init__(self, err: str, code: int = 2, out: str = ""):
        self.returncode, self._out, self._err = code, out.encode(), err.encode()

    async def communicate(self):
        return self._out, self._err


def _fake_rg(monkeypatch, stderr_for):
    """Replace the rg subprocess; stderr_for(base) builds its stderr."""

    async def fake_exec(*args, **kwargs):
        return _FakeRg(stderr_for(Path(args[-1])), out=f"{args[-1]}/src/app.py:1:hello\n")

    monkeypatch.setattr(file_search, "_resolve_rg", lambda: "rg")
    monkeypatch.setattr(file_search.asyncio, "create_subprocess_exec", fake_exec)


async def test_grep_pure_unreadable_child_stays_a_warning(tree: Path, monkeypatch):
    _fake_rg(monkeypatch, lambda b: f"rg: {b / 'data'}: Permission denied (os error 13)\r\nrg: {b / 'x'}: Permission denied (os error 13)\r\n")
    out = await GrepTool(workspace=tree, allowed_dirs=(tree,)).execute(pattern="hello")
    assert out.startswith("Warning: search incomplete") and "skipped: data, x\n" in out
    assert "src/app.py" in out


@pytest.mark.parametrize("diag", [_CONFIG_DIAG, _GLOB_DIAG, _REGEX_DIAG])
async def test_grep_mixed_failure_stays_an_error(tree: Path, monkeypatch, diag: str):
    # an unreadable child beside a fatal rg diagnostic must not hide the diagnostic
    _fake_rg(monkeypatch, lambda b: f"rg: {b / 'data'}: Permission denied (os error 13)\n{diag}")
    out = await GrepTool(workspace=tree, allowed_dirs=(tree,)).execute(pattern="hello")
    assert out.startswith("Error running rg:") and diag.splitlines()[0][4:] in out


async def test_grep_config_diagnostic_alone_stays_an_error(tree: Path, monkeypatch):
    # nonexistent RIPGREP_CONFIG_PATH ends in "(os error 2)" like a path error
    _fake_rg(monkeypatch, lambda b: _CONFIG_DIAG)
    out = await GrepTool(workspace=tree, allowed_dirs=(tree,)).execute(pattern="hello")
    assert out.startswith("Error running rg:")


# ── find ────────────────────────────────────────────────────────────────


async def test_find_basename_recursive(tree: Path):
    tool = FindTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="*.py")
    assert "src/app.py" in out
    assert "src/util.py" in out
    assert "node_modules" not in out  # ignored


async def test_find_path_pattern(tree: Path):
    tool = FindTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="src/*.py")
    assert "src/app.py" in out
    assert "README.md" not in out


async def test_find_no_match(tree: Path):
    tool = FindTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="*.rs")
    assert out == "No files found matching pattern."


async def test_find_limit(tree: Path):
    tool = FindTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="*.py", limit=1)
    assert "showing first 1 of 2" in out


async def test_find_sorted_by_recency(tree: Path):
    # util.py touched last → should sort first
    import os
    import time

    os.utime(tree / "src" / "util.py", (time.time() + 100, time.time() + 100))
    tool = FindTool(workspace=tree, allowed_dirs=(tree,))
    out = await tool.execute(pattern="*.py")
    lines = out.splitlines()
    assert lines[0].endswith("util.py")
