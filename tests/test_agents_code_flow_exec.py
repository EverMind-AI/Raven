"""The code flow's exec: trunk's shell tool with the fork's fixes.

A long timeout is clamped instead of refused; a timed-out command keeps the
output it produced and says so in as many words; an oversized output is saved
whole under Agent home with the path in the result. Keeping the output is no
longer a difference -- trunk does that itself now -- so what this adds on that
axis is the explicit marker. And the sandbox discipline: the factory serves this
host-running replacement only where the host's own exec would run on the host
too, and declines under any configured sandbox backend.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from raven.agent.loop.checkpoint import CheckpointService
from raven.agent.tools.registry import ToolRegistry
from raven.agent.tools.shell import ExecTool as TrunkExecTool
from raven.plugins.context import PluginContext, ServiceLocator
from raven.sandbox.direct_executor import DirectExecutor

REPO = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO / "agents" / "raven-code" / "plugins" / "code-flow"
sys.path.insert(0, str(PLUGIN_DIR))

from code_flow.tools import plugin as factories  # noqa: E402
from code_flow.tools.exec import (  # noqa: E402
    ADOPTED_NOTE,
    DEADLINE_PASSED_NOTE,
    MAX_OUTPUT,
    NO_LIMIT_NOTE,
    NO_TIME_NOTE,
    SPILL_SUBDIR,
    TIMED_OUT_NOTE,
    CodeExecResult,
    CodeExecTool,
    CodeExecutor,
    _CappedLog,
)


def _run(coro):
    return asyncio.run(coro)


def _ctx(tmp_path: Path, tools: dict | None = None) -> PluginContext:
    return PluginContext(
        config={"enabled": True, "tools": {"enabled": True, **(tools or {})}},
        services=ServiceLocator(workspace=tmp_path / "home", user_id="u", agent_id="a"),
    )


def _tool(tmp_path: Path, max_timeout: int = 1200) -> CodeExecTool:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return CodeExecTool(
        timeout=60,
        working_dir=str(home),
        executor=CodeExecutor(max_timeout=max_timeout, spill_dir=home / SPILL_SUBDIR),
        extra_allowed_dirs=(home,),
        max_timeout=max_timeout,
    )


def _diagnostic_tool(tmp_path: Path, tools: dict | None = None) -> CodeExecTool:
    (tmp_path / "home").mkdir(exist_ok=True)
    tool = factories.make_exec(_ctx(tmp_path, tools))
    assert tool is not None
    # The existing CodeExecutor probe uses POSIX quoting. Exercise the new
    # diagnostic layer with the real native host executor on Windows.
    if os.name == "nt":
        tool._executor = DirectExecutor()
    repos = {}

    def shadow(root):
        if root not in repos:
            repos[root] = CheckpointService(root)
        return repos[root]

    # As the loop wires a same-name exec: the write record and the visibility
    # hook arrive together, through the one door production uses.
    tool.measure_writes(shadow)
    return tool


def _python_command(tmp_path: Path, source: str) -> str:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=tmp_path, suffix=".py", delete=False) as script:
        script.write(source)
    argv = [sys.executable, script.name]
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def _write_command(tmp_path: Path, files: dict[str, str], *, exit_code: int = 0) -> str:
    source = "from pathlib import Path\n"
    for name, text in files.items():
        source += f"Path({name!r}).parent.mkdir(parents=True, exist_ok=True)\n"
        source += f"Path({name!r}).write_text({text!r}, encoding='utf-8')\n"
    return _python_command(tmp_path, source + f"raise SystemExit({exit_code})\n")


def test_exec_gives_a_child_eof_when_its_host_has_stdin(tmp_path, monkeypatch):
    source = tmp_path / "host-stdin"
    source.write_bytes(b"input for the host\n")
    command = _python_command(tmp_path, "import sys\nprint(repr(sys.stdin.buffer.read()))\n")
    spawn = asyncio.create_subprocess_shell

    with source.open("rb") as inherited:

        async def spawn_with_host_stdin(command, **kwargs):
            if kwargs.get("stdin") is None:
                kwargs["stdin"] = inherited
            return await spawn(command, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_shell", spawn_with_host_stdin)
        executor = CodeExecutor(max_timeout=10, spill_dir=tmp_path)
        result = _run(executor.exec(command, cwd=str(tmp_path)))

    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "b''"


def test_exec_created_python_gets_name_diagnostics_in_the_command_result(tmp_path):
    tool = _diagnostic_tool(tmp_path)
    out = _run(tool.execute(command=_write_command(tmp_path, {"created.py": "result = missing_value\n"})))
    assert "Exit code: 0" in str(out) and "F821" in str(out) and "missing_value" in str(out)
    assert getattr(out, "ok", None) is True
    assert (tmp_path / "home" / "created.py").read_text() == "result = missing_value\n"


def test_exec_diagnostics_work_in_paths_with_spaces_and_non_ascii_characters(tmp_path):
    root = tmp_path / "space path \u00e9"
    root.mkdir()
    tool = _diagnostic_tool(root)
    out = _run(tool.execute(command=_write_command(root, {"created.py": "result = missing_value\n"})))
    assert out.ok is True and "F821" in str(out)
    assert (root / "home" / "created.py").read_text() == "result = missing_value\n"


def test_exec_reuses_the_hosts_write_record_and_keeps_it_in_the_result(tmp_path):
    tool = _diagnostic_tool(tmp_path)
    out = _run(tool.execute(command=_write_command(tmp_path, {"recorded.py": "result = missing_value\n"})))
    assert "F821" in str(out)
    assert len(out.written) == 1 and out.written[0].path.endswith("recorded.py")


def test_exec_modified_python_labels_unknown_baseline_and_ignores_untouched_files(tmp_path):
    tool = _diagnostic_tool(tmp_path)
    home = tmp_path / "home"
    (home / "untouched.py").write_text("old = untouched_missing\n")
    (home / "changed.py").write_text("value = 1\n")
    out = str(_run(tool.execute(command=_write_command(tmp_path, {"changed.py": "value = newly_missing\n"}))))
    assert "newly_missing" in out and "baseline is unknown" in out
    assert "untouched_missing" not in out
    assert "Python diagnostics" not in str(
        _run(
            tool.execute(
                command=_python_command(tmp_path, "from pathlib import Path; print(Path('changed.py').read_text())")
            )
        )
    )


def test_exec_syntax_feedback_keeps_command_failure_and_does_not_rollback(tmp_path):
    tool = _diagnostic_tool(tmp_path)
    out = _run(tool.execute(command=_write_command(tmp_path, {"broken.py": "def f(:\n"}, exit_code=7)))
    assert "Exit code: 7" in str(out) and "syntax error" in str(out)
    assert getattr(out, "ok", None) is False
    assert (tmp_path / "home" / "broken.py").read_text() == "def f(:\n"


def test_exec_diagnostics_follow_explicit_working_directory_and_have_a_switch(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    elsewhere = home / "elsewhere"
    elsewhere.mkdir()
    tool = _diagnostic_tool(tmp_path)
    out = str(
        _run(tool.execute(command=_write_command(tmp_path, {"other.py": "x = missing\n"}), working_dir=str(elsewhere)))
    )
    assert os.path.join("elsewhere", "other.py") in out and "F821" in out
    quiet = _diagnostic_tool(tmp_path, {"execPythonDiagnostics": False})
    out = str(_run(quiet.execute(command=_write_command(tmp_path, {"quiet.py": "def f(:\n"}))))
    assert "Python diagnostics" not in out


def test_exec_notes_preserve_file_metadata_and_control_flags():
    from code_flow.tools.exec import _prefixed

    from raven.contracts.tool import Continuation, FileRemoval, FileWrite, ToolOutput, ToolResult

    for cls in (ToolOutput, ToolResult):
        original = cls(
            "command failed",
            ok=False,
            retryable=False,
            blocks_call=True,
            continuation=Continuation.CONTINUE,
            written=(FileWrite(path="a.py", created=True, size=1),),
            removed=(FileRemoval(path="gone.py"),),
        )
        annotated = _prefixed(" diagnostic", original, append=True)
        assert annotated.written == original.written and annotated.removed == original.removed
        assert annotated.ok is False and annotated.retryable is False and annotated.blocks_call is True


def test_exec_diagnostics_do_not_read_files_withheld_by_the_host(tmp_path):
    class Shadow:
        async def stage_tree(self):
            return None

        async def trackable(self, paths):
            return {path for path in paths if Path(path).name != "private.py"}

    tool = _diagnostic_tool(tmp_path)
    tool.measure_writes(lambda root: Shadow())
    out = _run(
        tool.execute(
            command=_write_command(
                tmp_path,
                {"private.py": "private_value = private_missing\n", "public.py": "public_value = public_missing\n"},
            )
        )
    )
    assert "public_missing" in str(out)
    assert "private_missing" not in str(out)
    assert out.ok is True and len(out.written) == 2


def test_exec_without_a_write_record_reads_nothing(tmp_path, monkeypatch):
    from code_flow.tools import diagnostics

    from raven.contracts.tool import FileWrite, ToolOutput

    tool = _diagnostic_tool(tmp_path)
    target = tmp_path / "home" / "recorded.py"
    reads, records = [], []
    monkeypatch.setattr(diagnostics, "read_source", lambda path: reads.append(path) or b"")

    async def host(*args, **kwargs):
        # With no record, as when the host's listing gave up: the output alone.
        return ToolOutput("Exit code: 0", ok=True, written=tuple(records))

    monkeypatch.setattr(TrunkExecTool, "execute", host)
    out = _run(tool.execute(command="test command"))
    assert out.ok is True and str(out) == "Exit code: 0" and reads == []
    # The control: the same tool reads the file once the host records it.
    records.append(FileWrite(path=str(target), created=True, size=24))
    _run(tool.execute(command="test command"))
    assert reads == [target]


@pytest.mark.parametrize("kind", ["timeout", "exception"])
def test_exec_post_command_checker_failure_keeps_original_exit_and_output(tmp_path, monkeypatch, kind):
    from code_flow.tools import exec as module

    tool = _diagnostic_tool(tmp_path)

    async def broken(*args):
        if kind == "timeout":
            await asyncio.Event().wait()
        raise RuntimeError("diagnostic failed")

    monkeypatch.setattr(tool, "_diagnose_writes", broken)
    monkeypatch.setattr(module, "_DIAGNOSTIC_WAIT_SECONDS", 0.01)
    out = _run(tool.execute(command=_python_command(tmp_path, "print('evidence'); raise SystemExit(9)")))
    assert "evidence" in str(out) and "Exit code: 9" in str(out)
    assert out.ok is False


def test_exec_refused_command_takes_no_diagnostics(tmp_path, monkeypatch):
    tool = _diagnostic_tool(tmp_path)
    calls = []

    async def diagnose(*args):
        calls.append(args)
        return "unexpected"

    monkeypatch.setattr(tool, "_diagnose_writes", diagnose)
    monkeypatch.setattr(tool, "_guard_command", lambda *args: "refused for this test")
    out = _run(tool.execute(command="echo refused"))
    assert not calls and out.blocks_call


def test_exec_diagnostics_limit_changed_files_and_output(tmp_path):
    tool = _diagnostic_tool(tmp_path)
    files = {f"file{i}.py": "result = missing\n" for i in range(10)}
    files.update({f"notes{i}.txt": "not python\n" for i in range(3)})
    out = str(_run(tool.execute(command=_write_command(tmp_path, files))))
    assert out.count("Python diagnostics for") == 8
    assert "2 more were skipped" in out and "notes" not in out
    assert len(out) < 6500


def test_exec_checks_four_files_at_a_time_in_stable_order_with_an_eight_file_cap(tmp_path, monkeypatch):
    from code_flow.tools import diagnostics

    tool = _diagnostic_tool(tmp_path)
    barrier = threading.Barrier(4, timeout=2)
    lock = threading.Lock()
    active = peak = 0
    checked = []

    def note(self, path, text, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            checked.append(path.name)
        try:
            barrier.wait()
            return f"checked:{path.name}"
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(diagnostics.PythonDiagnostics, "note", note)
    out = str(_run(tool.execute(command=_write_command(tmp_path, {f"file{i}.py": "x = 1\n" for i in range(10)}))))
    assert peak == 4 and len(checked) == 8
    assert sorted(checked) == [f"file{i}.py" for i in range(8)]
    positions = [out.index(f"checked:file{i}.py") for i in range(8)]
    assert positions == sorted(positions)
    assert "2 more were skipped" in out


@pytest.mark.parametrize("visible_count", [1, 10])
def test_exec_withheld_files_do_not_consume_the_diagnostic_file_limit(tmp_path, monkeypatch, visible_count):
    from raven.contracts.tool import FileWrite, ToolOutput

    batches = []

    class Shadow:
        async def trackable(self, paths):
            batches.append(list(paths))
            return {path for path in paths if Path(path).name.startswith("visible")}

    tool = _diagnostic_tool(tmp_path)
    tool.measure_writes(lambda root: Shadow())
    paths = [tmp_path / "home" / f"private{i}.py" for i in range(8)] + [
        tmp_path / "home" / f"visible{i}.py" for i in range(visible_count)
    ]
    for path in paths:
        path.write_text("value = missing_binding\n")

    async def host(*args, **kwargs):
        return ToolOutput(
            "Exit code: 0", ok=True, written=tuple(FileWrite(path=str(p), created=True, size=24) for p in paths)
        )

    monkeypatch.setattr(TrunkExecTool, "execute", host)
    out = str(_run(tool.execute(command="test command")))
    assert "visible0.py" in out and "F821" in out
    assert all(f"private{i}.py" not in out for i in range(8))
    assert [len(batch) for batch in batches] == [8 + visible_count]
    assert out.count("Python diagnostics for") == min(8, visible_count)
    if visible_count > 8:
        assert "2 more were skipped" in out and "visible8.py" not in out
    else:
        assert "were skipped" not in out


def test_exec_ignored_files_are_asked_about_in_wide_batches(tmp_path, monkeypatch):
    from raven.contracts.tool import FileWrite, ToolOutput

    queries = []

    class Shadow:
        async def trackable(self, paths):
            queries.append(len(paths))
            return {path for path in paths if Path(path).name == "visible.py"}

    tool = _diagnostic_tool(tmp_path)
    tool.measure_writes(lambda root: Shadow())
    home = tmp_path / "home"
    ignored = [home / "build" / f"mod{i}.py" for i in range(600)]
    visible = home / "visible.py"
    visible.write_text("shown = visible_missing\n")

    async def host(*args, **kwargs):
        # Ordered the way the host sorts its record: the ignored tree first.
        records = [FileWrite(path=str(p), created=True, size=1) for p in ignored]
        records.append(FileWrite(path=str(visible), created=True, size=24))
        return ToolOutput("Exit code: 0", ok=True, written=tuple(records))

    monkeypatch.setattr(TrunkExecTool, "execute", host)
    out = str(_run(tool.execute(command="test command")))
    assert queries == [256, 256, 89]
    assert "visible_missing" in out and "mod0.py" not in out


def test_exec_visibility_queries_stop_once_the_file_limit_is_visible(tmp_path, monkeypatch):
    from raven.contracts.tool import FileWrite, ToolOutput

    queries = []

    class Shadow:
        async def trackable(self, paths):
            queries.append(len(paths))
            return set(paths)

    tool = _diagnostic_tool(tmp_path)
    tool.measure_writes(lambda root: Shadow())
    paths = [tmp_path / "home" / f"file{i:03}.py" for i in range(300)]
    for path in paths[:8]:
        path.write_text("value = missing_binding\n")

    async def host(*args, **kwargs):
        return ToolOutput(
            "Exit code: 0", ok=True, written=tuple(FileWrite(path=str(p), created=True, size=24) for p in paths)
        )

    monkeypatch.setattr(TrunkExecTool, "execute", host)
    out = str(_run(tool.execute(command="test command")))
    assert queries == [256]
    assert out.count("Python diagnostics for") == 8
    assert "248 more were skipped" in out
    assert "44 additional changed files were not checked" in out


def test_exec_visibility_batches_yield_to_the_post_command_deadline(tmp_path, monkeypatch):
    from code_flow.tools import exec as module

    from raven.contracts.tool import FileWrite, ToolOutput

    calls = []

    class Shadow:
        async def trackable(self, paths):
            # Stands for the host resolving every path on the loop: no await.
            calls.append(len(paths))
            time.sleep(0.06)
            return set()

    tool = _diagnostic_tool(tmp_path)
    tool.measure_writes(lambda root: Shadow())
    home = tmp_path / "home"
    records = tuple(FileWrite(path=str(home / f"mod{i}.py"), created=True, size=1) for i in range(3000))

    async def host(*args, **kwargs):
        return ToolOutput("Exit code: 0", ok=True, written=records)

    monkeypatch.setattr(TrunkExecTool, "execute", host)
    monkeypatch.setattr(module, "_DIAGNOSTIC_WAIT_SECONDS", 0.05)
    out = _run(tool.execute(command="test command"))
    assert str(out) == "Exit code: 0" and out.ok is True
    # Twelve batches in all; the deadline stops them at a yield in between.
    assert 1 <= len(calls) < 12


@pytest.mark.asyncio
async def test_exec_diagnostics_do_not_stat_walk_or_open_files_on_the_event_loop(tmp_path, monkeypatch):
    """The plugin's own selection, with the host's visibility hook faked out:
    every stat, walk and open it needs happens on a diagnostic worker."""
    import io

    from raven.contracts.tool import FileWrite, ToolOutput

    loop_thread = threading.get_ident()
    on_loop, walked = [], []
    active = False

    def watch(module, name):
        original = getattr(module, name)

        def watched(*args, **kwargs):
            if active and threading.get_ident() == loop_thread:
                on_loop.append(name)
            if active and name == "scandir":
                walked.append(args)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, watched)

    for module, name in ((os, "stat"), (os, "lstat"), (os, "scandir"), (os.path, "realpath"), (io, "open")):
        watch(module, name)

    class Shadow:
        async def trackable(self, paths):
            return {path for path in paths if Path(path).name == "visible.py"}

    tool = _diagnostic_tool(tmp_path)
    tool.measure_writes(lambda root: Shadow())
    home = tmp_path / "home"
    visible = home / "visible.py"
    visible.write_text("shown = visible_missing\n")
    records = [FileWrite(path=str(home / "build" / f"mod{i}.py"), created=True, size=1) for i in range(3000)]
    records.append(FileWrite(path=str(visible), created=True, size=24))
    active = True
    try:
        note = await tool._diagnose_writes(home, ToolOutput("Exit code: 0", ok=True, written=tuple(records)))
    finally:
        active = False
    assert "visible_missing" in note
    assert on_loop == [] and walked == []


@pytest.mark.asyncio
async def test_exec_checks_a_changed_file_as_a_written_one_is_checked(tmp_path):
    """Syntax past the name checks' bound, a line for each check that did not
    run, and bytes Python cannot decode reported where decoding stops."""
    from code_flow.tools.diagnostics import MAX_SOURCE_BYTES, MAX_SYNTAX_BYTES

    from raven.contracts.tool import FileWrite, ToolOutput

    class Shadow:
        async def trackable(self, paths):
            return set(paths)

    tool = _diagnostic_tool(tmp_path)
    tool.measure_writes(lambda root: Shadow())
    home = tmp_path / "home"
    rows = MAX_SOURCE_BYTES // len("value = 1\n") + 1
    files = {
        "large_broken.py": ("value = 1\n" * rows + "def broken(:\n").encode(),
        "large_clean.py": ("value = 1\n" * rows).encode(),
        "huge.py": b"#" * (MAX_SYNTAX_BYTES + 1),
        "legacy.py": "# coding: gbk\nlabel = '\u4e2d'\n".encode(),
    }
    for name, raw in files.items():
        (home / name).write_bytes(raw)
    records = tuple(FileWrite(path=str(home / name), created=True, size=len(raw)) for name, raw in files.items())
    note = await tool._diagnose_writes(home, ToolOutput("Exit code: 0", ok=True, written=records))
    assert f"WARNING: line {rows + 1}, column 12: Python syntax error" in note
    assert f"Python name checks skipped for {home / 'large_clean.py'}" in note
    assert f"Python diagnostics skipped for {home / 'huge.py'}: the source is over 2 MiB" in note
    assert "line 2, column 12: Python syntax error: 'gbk' codec can't decode byte 0xad" in note


def test_exec_diagnostics_skip_symlinks_cache_and_non_python_files(tmp_path):
    tool = _diagnostic_tool(tmp_path)
    home = tmp_path / "home"
    outside = tmp_path / "outside.py"
    outside.write_text("value = external_missing\n")
    try:
        (tmp_path / "probe_link.py").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("This host cannot create the symlink fixture")
    command = _python_command(
        tmp_path,
        "import os\n"
        "from pathlib import Path\n"
        f"os.symlink({str(outside)!r}, 'link.py')\n"
        "Path('.venv').mkdir()\n"
        "Path('.venv/cached.py').write_text('x = cached_missing\\n')\n"
        "Path('text.txt').write_text('def f(:\\n')\n"
        "Path('shown.py').write_text('y = shown_missing\\n')\n",
    )
    out = str(_run(tool.execute(command=command)))
    assert (home / "link.py").is_symlink()
    assert "shown_missing" in out
    assert "external_missing" not in out and "cached_missing" not in out and "text.txt" not in out


@pytest.mark.parametrize("params", [{"machine": "elsewhere"}, {"run_in_background": True}])
def test_exec_nonlocal_or_background_commands_take_no_local_diagnostics(tmp_path, monkeypatch, params):
    from raven.contracts.tool import ToolOutput

    tool = _diagnostic_tool(tmp_path)
    calls = []

    async def diagnose(*args):
        calls.append(args)
        return "unexpected"

    async def host(*args, **kwargs):
        return ToolOutput("host response", ok=True)

    monkeypatch.setattr(tool, "_diagnose_writes", diagnose)
    monkeypatch.setattr(TrunkExecTool, "execute", host)
    assert str(_run(tool.execute(command="test command", **params))) == "host response"
    assert calls == []


def test_exec_missing_visibility_verdict_never_falls_back_to_reading_the_file(tmp_path, monkeypatch):
    from raven.contracts.tool import FileWrite, ToolOutput

    class Shadow:
        async def trackable(self, paths):
            raise RuntimeError("visibility unavailable")

    tool = _diagnostic_tool(tmp_path)
    target = tmp_path / "home" / "withheld.py"
    target.write_text("value = confidential_name\n")
    tool.measure_writes(lambda root: Shadow())

    async def host(*args, **kwargs):
        return ToolOutput("Exit code: 0", ok=True, written=(FileWrite(path=str(target), created=True, size=1),))

    monkeypatch.setattr(TrunkExecTool, "execute", host)
    out = _run(tool.execute(command="test command"))
    assert out.ok is True and len(out.written) == 1
    assert "confidential_name" not in str(out)


@pytest.mark.parametrize("hook", [None, lambda root: None])
def test_exec_without_checkpoint_never_reads_changed_file_contents(tmp_path, monkeypatch, hook):
    from code_flow.tools import diagnostics

    from raven.contracts.tool import FileWrite, ToolOutput

    tool = _tool(tmp_path)
    tool.measure_writes(hook)
    target = tmp_path / "home" / "local_secrets.py"
    target.write_text("token = confidential_name\n")
    (target.parent / ".gitignore").write_text("local_secrets.py\n")
    reads = []

    def read(path):
        reads.append(path)
        return path.read_bytes()

    async def host(*args, **kwargs):
        return ToolOutput("Exit code: 0", ok=True, written=(FileWrite(path=str(target), created=True, size=26),))

    monkeypatch.setattr(diagnostics, "read_source", read)
    monkeypatch.setattr(TrunkExecTool, "execute", host)
    out = _run(tool.execute(command="test command"))
    assert reads == [] and str(out) == "Exit code: 0"
    assert out.ok is True and len(out.written) == 1


# --- the schema and the clamp -------------------------------------------------------


def test_the_timeout_has_a_ceiling_but_no_schema_maximum(tmp_path):
    """Trunk refuses ``timeout > 600`` at validation; here the schema carries no
    maximum, so the call runs and the clamp is reported instead."""
    tool = _tool(tmp_path)
    timeout = tool.parameters["properties"]["timeout"]
    assert "maximum" not in timeout
    assert "clamped" in timeout["description"] and "1200" in timeout["description"]
    trunk = TrunkExecTool().parameters["properties"]["timeout"]
    assert trunk["maximum"] == 600, "the trunk shape this replacement departs from"
    assert tool.timeout_seconds == 1260.0


def test_a_timeout_above_the_ceiling_is_clamped_and_said_so(tmp_path):
    tool = _tool(tmp_path)
    out = _run(tool.execute(command="echo clamped-run", timeout=99_999))
    text = str(out)
    assert text.startswith("[note: timeout 99999s clamped to the 1200s ceiling")
    assert "clamped-run" in text and "Exit code: 0" in text
    assert getattr(out, "ok", None) is True, "the note does not change the verdict"


def test_a_timeout_within_the_ceiling_runs_untouched(tmp_path):
    tool = _tool(tmp_path)
    out = str(_run(tool.execute(command="echo fine", timeout=900)))
    assert not out.startswith("[note") and "fine" in out


def test_the_registry_runs_a_long_timeout_instead_of_refusing_it(tmp_path):
    """Through the registry, which validates against the schema: trunk's tool
    would answer a validation error, this one runs."""
    reg = ToolRegistry()
    reg.register(_tool(tmp_path))
    out = str(_run(reg.execute("exec", {"command": "echo via-registry", "timeout": 5000})))
    assert "via-registry" in out and "clamped to the 1200s ceiling" in out


# --- partial output on timeout -----------------------------------------------------------


def test_a_timed_out_command_keeps_the_output_it_produced(tmp_path, monkeypatch):
    """When there is nothing to hand the work to, the kill path still reports
    what the command had printed: the output is not what was lost."""

    async def refuse_adoption(*args, **kwargs):
        return None

    monkeypatch.setattr(CodeExecutor, "_adopt", refuse_adoption)
    tool = _tool(tmp_path)
    out = _run(tool.execute(command="echo started; echo more >&2; sleep 30", timeout=1))
    text = str(out)
    assert "started" in text, "what the command printed before the kill is kept"
    assert "STDERR:\nmore" in text
    assert "Timed out after 1s" in text and TIMED_OUT_NOTE in text
    assert "still running" not in text, "nothing was adopted, so nothing is still running"
    assert "Exit code: -1" in text
    assert getattr(out, "ok", None) is False


def test_trunks_executor_preserves_output_on_timeout(tmp_path, monkeypatch):
    """The shared executor preserves output produced before the timeout.

    This is the retired half of the reason the fork replaced it: trunk used to
    wait on ``communicate()`` and lose the buffered output when that raised,
    which is why this file's own partial-output fix was written. Trunk drains
    the pipes itself now, so that axis no longer tells the two apart.

    What is still this fork's on the same axis is the explicit marker. Trunk
    reports the kill through the stderr line and exit ``-1`` and nothing more,
    while ``CodeExecResult`` also flags ``timed_out`` and renders
    ``TIMED_OUT_NOTE``, which tells the model its output is a fragment. The
    last assertion is what keeps the two from quietly converging. Adoption is
    refused here so the fork kills, rather than adopting, which is the only
    path that renders this marker now.
    """
    from raven.sandbox.direct_executor import DirectExecutor

    async def refuse_adoption(*args, **kwargs):
        return None

    monkeypatch.setattr(CodeExecutor, "_adopt", refuse_adoption)

    command = "echo started; sleep 30"
    result = _run(DirectExecutor().exec(command, timeout=0.3))
    assert result.stdout == "started\n"
    assert "Timed out" in result.stderr
    assert result.exit_code == -1

    # Both sides measured in one run, because the absence on its own is the
    # vacuous kind of assertion: it also holds for a fork that stopped marking
    # anything. The pair says the difference exists and which way round it is.
    forked = str(_run(_tool(tmp_path).execute(command=command, timeout=0.3)))
    assert TIMED_OUT_NOTE in forked, "the fork tells the model its output is a fragment"
    assert TIMED_OUT_NOTE not in result.as_text(), "trunk does not, and that is what is left"


def test_a_finished_command_reports_its_exit_code_and_both_streams(tmp_path):
    tool = _tool(tmp_path)
    text = str(_run(tool.execute(command="echo out; echo err >&2; exit 3")))
    assert "out" in text and "STDERR:\nerr" in text and "Exit code: 3" in text
    assert TIMED_OUT_NOTE not in text


# --- the output budget and the spill ---------------------------------------------------


def test_an_oversized_output_is_cut_at_the_budget_and_saved_whole(tmp_path):
    tool = _tool(tmp_path)
    text = str(_run(tool.execute(command="i=0; while [ $i -lt 4000 ]; do echo line-$i-0123456789; i=$((i+1)); done")))
    assert len(text) < MAX_OUTPUT + 600
    assert "chars truncated; full output" in text
    assert "full output saved to " in text
    saved = Path(text.split("full output saved to ", 1)[1].split(";", 1)[0])
    assert saved.parent == tmp_path / "home" / SPILL_SUBDIR, "under Agent home, never in the repository"
    body = saved.read_text()
    assert body.count("line-") == 4000 and "line-3999-0123456789" in body
    assert "line-0-0123456789" in text and "line-3999-0123456789" in text, "head and tail stay in view"


def test_the_budget_is_thirty_thousand_not_trunks_ten(tmp_path):
    result = CodeExecResult(stdout="x" * 20_000, stderr="", exit_code=0, spill_dir=tmp_path / "spill")
    assert "truncated" not in result.as_text(), "20k fits the new budget"
    assert not (tmp_path / "spill").exists(), "nothing is saved while nothing was cut"
    assert "truncated" in result.as_text(10_000), "and would not have fit trunk's"
    assert (tmp_path / "spill").exists(), "cut at trunk's budget, the whole output is saved"


def test_a_spill_that_cannot_be_written_still_returns_the_head_and_tail(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the directory should be")
    result = CodeExecResult(stdout="y" * 40_000, stderr="", exit_code=0, spill_dir=blocked)
    text = result.as_text()
    assert "truncated" in text and "re-run redirecting to a file" in text


# --- the environment discipline --------------------------------------------------------


def _child_env_keys(text: str) -> set[str]:
    body = text.split("\nExit code:", 1)[0]
    return set(json.loads(body))


def test_the_child_sees_exactly_the_host_executors_baseline(tmp_path, monkeypatch):
    """No private import of the trunk allowlist (a cargo redline), yet no drift
    from it either: the keys a child gets here equal the keys a child gets from
    the host's own executor, and a credential in the process environment
    reaches neither."""
    from raven.sandbox.direct_executor import DirectExecutor

    monkeypatch.setenv("CODE_FLOW_TEST_SECRET", "do-not-leak")
    probe = f"{sys.executable} -c 'import json,os;print(json.dumps(sorted(os.environ)))'"
    theirs = set(json.loads(_run(DirectExecutor().exec(probe, timeout=15)).stdout))
    ours = _child_env_keys(str(_run(_tool(tmp_path).execute(command=probe))))
    shell_added = {"PWD", "OLDPWD", "SHLVL", "_"}
    assert ours - shell_added == theirs - shell_added
    assert "CODE_FLOW_TEST_SECRET" not in ours and "CODE_FLOW_TEST_SECRET" not in theirs
    assert "PATH" in ours


def test_the_baseline_is_learned_once_and_read_fresh(tmp_path, monkeypatch):
    tool = _tool(tmp_path)
    executor = tool._executor
    first = _run(executor.allowed_keys())
    assert first is _run(executor.allowed_keys()), "one probe per executor"
    monkeypatch.setenv("PATH", os.environ["PATH"] + os.pathsep + str(tmp_path / "fresh-bin"))
    text = str(_run(tool.execute(command="echo $PATH")))
    assert str(tmp_path / "fresh-bin") in text, "values come from the process environment at spawn time"


def test_a_failed_probe_leaves_exec_erroring_rather_than_guessing(tmp_path, monkeypatch):
    tool = _tool(tmp_path)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "no-such-python"))
    out = str(_run(tool.execute(command="echo never")))
    assert out.startswith("Error executing command:") and "environment baseline" in out


# --- the factory and the sandbox discipline ---------------------------------------------


def test_the_factory_serves_the_replacement_only_on_the_host_backend(tmp_path):
    served = factories.make_exec(
        _ctx(tmp_path, {"exec": {"sandboxBackend": "none", "maxTimeout": 900, "timeout": 120}})
    )
    assert isinstance(served, CodeExecTool)
    assert served._MAX_TIMEOUT == 900 and served.timeout == 120
    assert isinstance(served._executor, CodeExecutor) and served._executor.is_sandboxed is False
    for backend in ("openshell", "boxlite", "auto", "docker"):
        assert factories.make_exec(_ctx(tmp_path, {"exec": {"sandboxBackend": backend}})) is None, backend


def test_the_factory_declines_with_the_rest_of_the_face(tmp_path):
    off = PluginContext(
        config={"enabled": True, "tools": {"enabled": False}},
        services=ServiceLocator(workspace=tmp_path / "home", user_id="u", agent_id="a"),
    )
    assert factories.make_exec(off) is None


def test_the_same_name_replacement_answers_the_call(tmp_path):
    reg = ToolRegistry()
    reg.register(TrunkExecTool(working_dir=str(tmp_path)))
    reg.register(factories.make_exec(_ctx(tmp_path)))
    served = reg.get("exec")
    assert type(served) is CodeExecTool
    assert "clamped" in reg.get("exec").parameters["properties"]["timeout"]["description"]


def test_the_published_config_carries_the_ceiling_in_the_slice_not_in_a_dead_host_key():
    """Trunk's ``tools.exec`` knows ``timeout`` and ``pathAppend`` only; a
    ``maxTimeout`` there was silently ignored. It lives in this plugin's slice."""
    published = json.loads((REPO / "agents" / "raven-code" / "config.json").read_text())
    assert "maxTimeout" not in published["tools"]["exec"]
    assert published["plugins"]["config"]["code-flow"]["tools"]["exec"] == {"maxTimeout": 600}


def test_the_unstated_timeout_is_the_configured_one(tmp_path):
    """``tools.exec.timeout`` is read live for the next command, not bypassed
    for the module default: a deployment that configured 23 gets 23."""
    from code_flow.tools.exec import DEFAULT_MAX_TIMEOUT, DEFAULT_TIMEOUT

    from raven.sandbox.interfaces import ExecResult

    assert (DEFAULT_TIMEOUT, DEFAULT_MAX_TIMEOUT) == (120, 600)

    class Capture(DirectExecutor):
        def __init__(self) -> None:
            self.timeouts: list[int | None] = []

        async def exec(self, command, cwd=None, timeout=None, env=None):
            self.timeouts.append(timeout)
            return ExecResult(stdout="", stderr="", exit_code=0)

    home = tmp_path / "home"
    home.mkdir()
    executor = Capture()
    tool = CodeExecTool(
        timeout=23,
        working_dir=str(home),
        executor=executor,
        extra_allowed_dirs=(home,),
        max_timeout=DEFAULT_MAX_TIMEOUT,
    )
    assert tool._bounded_timeout(None) == 23
    _run(tool.execute(command="true"))
    assert executor.timeouts == [23], "the configured value is what the executor actually ran under"


def test_a_turn_deadline_shortens_the_command_and_says_so(tmp_path):
    """Clamped to the time the turn has left, minus its wrap-up.

    The loop stops between iterations, so a command that runs to the ceiling
    can outlive the deadline it was meant to fit inside.
    """
    from raven.agent import turn_clock

    tool = _tool(tmp_path, max_timeout=600)
    started = time.monotonic()
    turn_clock.set_deadline(started + 100)
    try:
        out = _run(tool.execute(command="sleep 2", timeout=600))
    finally:
        turn_clock.set_deadline(None)

    text = out if isinstance(out, str) else out.model_text
    assert "Exit code: 0" in text, "the command ran to completion inside the shortened limit"
    assert time.monotonic() - started < 5, "the 600 s request was cut to the turn's remaining time"
    assert "deadline" in text.lower(), "the note says why the request was shortened"


def test_the_deadline_reserve_is_twenty_seconds(tmp_path):
    from raven.agent import turn_clock

    tool = _tool(tmp_path, max_timeout=600)
    turn_clock.set_deadline(time.monotonic() + 101.5)
    try:
        assert tool._bounded_timeout(600) == 81, "100 s left minus the 20 s wrap-up reserve"
    finally:
        turn_clock.set_deadline(None)


def test_the_short_command_floor_never_exceeds_the_time_left(tmp_path):
    """Five seconds is a floor for a nearly expired turn, not a licence to
    overrun its clock: with less than that left, the command gets what is
    actually there."""
    from raven.agent import turn_clock

    tool = _tool(tmp_path)
    turn_clock.set_deadline(time.monotonic() + 0.9)
    try:
        assert tool._bounded_timeout(None) == 0, "under a second left is under a second, not five"
    finally:
        turn_clock.set_deadline(None)


def test_the_floor_is_five_seconds_when_that_much_is_left(tmp_path):
    from raven.agent import turn_clock

    tool = _tool(tmp_path)
    turn_clock.set_deadline(time.monotonic() + 10.5)
    try:
        assert tool._bounded_timeout(None) == 5, "the reserve cannot be paid, so the floor applies"
    finally:
        turn_clock.set_deadline(None)


def test_a_sub_second_deadline_refuses_the_command_instead_of_adopting_it(tmp_path, monkeypatch):
    """A zero-second bound cannot start the command, so it must not report one
    as running in the background. The old path spawned it anyway, timed out
    before the child could run, and adopted what had never started."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    from raven.agent import turn_clock
    from raven.agent.tools import background_exec

    tool = _tool(tmp_path)
    turn_clock.set_deadline(time.monotonic() + 0.9)
    try:
        out = _run(tool.execute(command="echo never-ran", timeout=60))
    finally:
        turn_clock.set_deadline(None)

    text = out if isinstance(out, str) else out.model_text
    assert getattr(out, "ok", None) is False, "a command the turn could not start is not a success"
    assert "was not started" in text
    assert "less than a second" in text, "the answer names the real reason"
    assert text == NO_TIME_NOTE, "some time is left, so it is not the passed-deadline answer"
    assert "still running" not in text
    assert "background as bg-" not in text
    assert "never-ran" not in text, "the command produced no output because it never ran"
    assert not [t for t in background_exec.running() if "echo never-ran" in t["command"]]


def test_without_a_deadline_the_request_is_only_capped_by_the_ceiling(tmp_path):
    from raven.agent import turn_clock

    turn_clock.set_deadline(None)
    tool = _tool(tmp_path, max_timeout=600)
    assert tool._bounded_timeout(600) == 600
    assert tool._bounded_timeout(5000) == 600


@pytest.mark.slow
def test_a_timed_out_command_is_adopted_instead_of_killed(tmp_path, monkeypatch):
    """The work is still the session's: it keeps running, its log grows, and
    the result says where to look rather than pretending it died."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    import re

    from raven.agent.tools import background_exec

    tool = _tool(tmp_path)

    async def main() -> str:
        result = await tool.execute(command="echo first; sleep 1.2; echo second", timeout=1)
        assert getattr(result, "ok", None) is False, "an unfinished call is not a success"
        # The pipes are ours, so the pumping lives on this loop: keep it running
        # past the call the way a live turn does.
        await asyncio.sleep(1.0)
        return str(result)

    text = _run(main())

    found = re.search(r"background as (bg-[0-9a-f-]+)", text)
    assert found, f"the result names the task: {text[:200]}"
    task_id = found.group(1)
    assert "first" in text, "what it printed before the limit is still the result"
    assert "still running" in text
    assert "was killed" not in text, "the command was adopted, not killed"
    assert "Retry with a larger" not in text, "a larger timeout would start a duplicate"
    assert TIMED_OUT_NOTE not in text
    assert ADOPTED_NOTE in text
    data = background_exec.status(task_id) or {}
    assert data.get("log_path"), "the record outlives the call while the process does"
    assert data["log_path"] in text, "the result names where the rest of the output goes"
    assert "second" in Path(data["log_path"]).read_text(encoding="utf-8")
    background_exec.reap(task_id)


def _count_spawns(monkeypatch) -> list[str]:
    spawned: list[str] = []
    real = CodeExecutor.exec

    async def spy(self, command, *args, **kwargs):
        spawned.append(command)
        return await real(self, command, *args, **kwargs)

    monkeypatch.setattr(CodeExecutor, "exec", spy)
    return spawned


def test_an_expired_turn_refuses_the_command_without_starting_it(tmp_path, monkeypatch):
    """Once the turn's clock has run out the command is not started at all. It
    used to be spawned and killed, so the shell ran whatever it reached first;
    the answer also says the deadline has passed, not that a moment is left."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    from raven.agent import turn_clock
    from raven.agent.tools import background_exec

    spawned = _count_spawns(monkeypatch)
    marker = tmp_path / "ran"
    tool = _tool(tmp_path)
    turn_clock.set_deadline(time.monotonic() - 1)
    try:
        out = _run(tool.execute(command=f"touch {shlex.quote(str(marker))}; sleep 30", timeout=1))
    finally:
        turn_clock.set_deadline(None)

    text = getattr(out, "model_text", None) or str(out)
    assert spawned == [], "the executor was never asked to start the command"
    assert getattr(out, "ok", None) is False
    assert text == DEADLINE_PASSED_NOTE, text[:300]
    assert "less than a second" not in text, "no time is left, not a little"
    time.sleep(0.3)
    assert not marker.exists(), "the command never ran, so it wrote nothing"
    assert not [t for t in background_exec.running() if "sleep 30" in t["command"]]


def test_a_zero_second_setting_refuses_the_command_instead_of_adopting_it(tmp_path, monkeypatch):
    """A zero limit from the tool's own setting cannot run the command either.
    Spawned under it, the command timed out at once and was adopted, so the
    result said it was still running in the background."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    from raven.agent import turn_clock
    from raven.agent.tools import background_exec

    spawned = _count_spawns(monkeypatch)
    marker = tmp_path / "ran"
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    tool = CodeExecTool(
        timeout=0,
        working_dir=str(home),
        executor=CodeExecutor(max_timeout=600, spill_dir=home / SPILL_SUBDIR),
        extra_allowed_dirs=(home,),
        max_timeout=600,
    )
    turn_clock.set_deadline(None)
    try:
        out = _run(tool.execute(command=f"touch {shlex.quote(str(marker))}"))
    finally:
        for task in background_exec.running():
            background_exec.reap(str(task["task_id"]))

    text = out if isinstance(out, str) else out.model_text
    assert text == NO_LIMIT_NOTE, text[:300]
    assert getattr(out, "ok", None) is False
    assert spawned == [], "the executor was never asked to start the command"
    assert not marker.exists()
    assert not background_exec.running()


@pytest.mark.slow
def test_a_failed_adoption_kills_the_command_instead_of_leaking_it(tmp_path, monkeypatch):
    """A log the harness cannot open must not leave the child running unseen."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))
    from raven.agent.tools import background_exec

    def refuse(*args, **kwargs):
        raise OSError("no space left on device")

    monkeypatch.setattr(background_exec, "adopt", refuse)
    pidfile = tmp_path / "pid"
    tool = _tool(tmp_path)
    out = _run(tool.execute(command=f"echo $$ > {shlex.quote(str(pidfile))}; sleep 30", timeout=1))

    text = str(out)
    assert "Timed out after 1s" in text and TIMED_OUT_NOTE in text
    assert "still running" not in text, "the handover failed, so the kill path answered"
    pid = int(pidfile.read_text().strip())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail(f"the command (pid {pid}) outlived the failed adoption")


def test_an_adopted_log_rotates_at_its_size_cap(tmp_path):
    """A chatty adopted command must not be able to fill the disk with its log."""
    from raven.agent.tools import background_exec

    path = tmp_path / "capped.log"
    with path.open("ab", buffering=0) as raw:
        log = _CappedLog(raw, 200)
        for index in range(100):
            log.write(f"line-{index:03d}\n".encode())
        log.close()

    data = path.read_bytes()
    assert background_exec.LOG_ROTATE_MARK in data, "the reader is told the front is gone"
    assert len(data) <= 200, "the file stays at its cap while the pipe keeps draining"
    assert b"line-099" in data, "the recent output is the part kept"
    assert b"line-000" not in data, "the opening output was rotated out"


@pytest.mark.slow
def test_an_adoption_that_ends_before_it_returns_does_not_say_still_running(tmp_path, monkeypatch):
    """The command can exit between the timeout and the handover; a stale
    "still running" then sends the model to wait for work that is over."""
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "home"))

    class Racy:
        def __init__(self) -> None:
            self.reads = 0

        @property
        def returncode(self):
            self.reads += 1
            return None if self.reads == 1 else 0

        stdout = None
        stderr = None

    tool = _tool(tmp_path)

    async def adopt_it():
        adopted = await tool._executor._adopt(
            Racy(), 4_000_001, "make all", 5, bytearray(b"partial\n"), bytearray(), []
        )
        await asyncio.sleep(0)
        return adopted

    result = _run(adopt_it())

    assert result is not None
    text = result.as_text()
    assert "finished just as the harness took it over" in text
    assert "still running" not in text
    assert "was killed" not in text
    assert result.adopted is False, "a finished command is a complete result, not a held one"
    assert result.exit_code == 0, "the command's real exit code answers for it"
