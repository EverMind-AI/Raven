"""exec -- the host's shell tool with the fork's fixes, served by name.

The trunk ``ExecTool`` is kept whole (its guards, its background lane, its
machine lane); this subclass changes what a coding run kept tripping over, and
does it on the executor seam ``ExecTool.__init__`` already exposes:

*A long timeout is clamped, not refused.* Trunk's schema says ``maximum: 600``,
so a model asking for 900 seconds for a slow test suite is answered with a
validation error and learns nothing. Here the schema carries no maximum, the
request is clamped to the configured ceiling, and the result says so.

*A timed-out command says so, in as many words.* Trunk's executor used to wait
on ``communicate()``, so when that raised on timeout the buffered output was
gone and the model read ``Timed out after 600s`` with nothing else -- for a
test suite that printed forty passes and one hang, the forty passes vanished.
Trunk drains the pipes itself now and hands back what arrived, so the output is
no longer what separates the two. What remains here is the reading: trunk
signals the kill through ``exit_code`` and a stderr line, while
``CodeExecResult`` flags ``timed_out`` and renders ``TIMED_OUT_NOTE``, which
tells the model the output is a fragment rather than the whole run. A command
that still has turn time left is not killed at all: the executor adopts it into
the background lane and renders ``ADOPTED_NOTE`` instead, so the model reads
"still running, do not rerun" rather than two contradictory sentences. The
drain below therefore duplicates trunk's; retiring it is the fork owners' call,
and nothing depends on which of the two performs it.

*A large output is saved whole, not lost in the middle.* Trunk keeps the head
and the tail of 10,000 characters; the middle is nowhere. Here the budget is
30,000 and the complete output is written under Agent home (never into the
repository), with the path in the result, so the model can grep it instead of
re-running blind.

Sandbox discipline: this executor runs on the host, exactly as the trunk's
``DirectExecutor`` does when ``tools.sandbox.backend`` is ``none``. The factory
serves this tool only in that case and declines otherwise, so a configured
sandbox is never bypassed by a same-name replacement.

Environment discipline: the host executor hands a child only an allowlisted
baseline of the process environment (never credentials), and that allowlist is
a private detail of the trunk module -- a product plugin may not import it
(the cargo redlines). So the baseline is learned from the host executor itself:
one probe command run through the public ``exec`` reports which variables a
child receives, and this executor passes exactly those, read fresh from the
process environment at every spawn. No copy of the list, so no drift.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import shlex
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from code_flow.tools.diagnostic_workers import MAX_WORKERS
from code_flow.tools.diagnostics import UNKNOWN, PythonDiagnostics
from raven.agent.tools import background_exec
from raven.agent.tools.shell import ExecTool
from raven.contracts.tool import ToolOutput, ToolResult
from raven.sandbox.direct_executor import DirectExecutor
from raven.sandbox.interfaces import ExecResult

DEFAULT_TIMEOUT = 120
DEFAULT_MAX_TIMEOUT = 600
#: Seconds a command must leave inside the turn's clock for the turn to finish.
#: The loop checks the turn's own deadline between iterations, so this is the
#: room the last call and the wrap-up need after the command returns. A one-shot
#: budget also cuts a running tool at its phase deadline; the reserve keeps the
#: command ending on its own terms before that backstop, with its output.
DEADLINE_RESERVE_SECONDS = 20
MAX_OUTPUT = 30_000
#: Where an oversized output is saved whole, under Agent home.
SPILL_SUBDIR = "exec-output"

TIMED_OUT_NOTE = (
    "[the command hit its time limit and was killed; the output above is what it had "
    "produced by then and is partial. Retry with a larger `timeout` if it just needs "
    "longer, or run it with run_in_background: true and read its log]"
)
#: The same marker for a command that was handed over instead of killed. It must
#: not say the work is gone: the model would start it again while the adopted
#: copy is still writing to its port or its build directory.
ADOPTED_NOTE = (
    "[the command was not killed: the harness kept it running in the background. Do not "
    "run it again -- read the log named above, which is still being written]"
)
#: What a turn with no usable second left answers instead of spawning. A
#: zero-second wait times out before the child can run, and the background lane
#: would then report a command that never started as "still running".
NO_TIME_NOTE = (
    "[the command was not started: less than a second is left before this turn's deadline, "
    "so there is no time to run it here. Run it in a later turn, or with "
    "run_in_background: true if it should outlive this one]"
)
#: The same refusal once the clock has run out, where "less than a second"
#: would suggest a moment is still left.
DEADLINE_PASSED_NOTE = (
    "[the command was not started: this turn's deadline has passed, so there is no time to "
    "run it here. Run it in a later turn, or with run_in_background: true if it should "
    "outlive this one]"
)
#: A limit of zero seconds from the tool's own setting rather than the turn's
#: clock. It is refused for the same reason: spawned, the command would time out
#: at once and be reported as still running in the background.
NO_LIMIT_NOTE = (
    "[the command was not started: its time limit is not a positive number of seconds, so it "
    "could not run. Pass a positive `timeout`; if the same answer comes back, the configured "
    "exec ceiling is zero and has to be raised]"
)

_SPILL_COUNTER = itertools.count(1)

#: Variables the probe's own shell adds on top of the baseline; not part of it.
_SHELL_ADDED = frozenset({"PWD", "OLDPWD", "SHLVL", "_"})
_PROBE_TIMEOUT = 15
_DIAGNOSTIC_WAIT_SECONDS = 3.0
_DIAGNOSTIC_FILES = 8
_DIAGNOSTIC_CHARS = 6000
_VISIBILITY_BATCH = 256


def spill_output(text: str, spill_dir: Path | None) -> str | None:
    """Save ``text`` whole under ``spill_dir``; the path, or None when it cannot be saved."""
    if spill_dir is None:
        return None
    path = spill_dir / f"exec-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{next(_SPILL_COUNTER)}.log"
    try:
        spill_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        logger.warning("code-flow exec: could not save the full output to {}: {}", path, exc)
        return None
    return str(path)


@dataclass
class CodeExecResult(ExecResult):
    """Trunk's result plus what a coding run needs to read it right."""

    timed_out: bool = False
    adopted: bool = False
    spill_dir: Path | None = None

    def as_text(self, max_chars: int = MAX_OUTPUT) -> str:
        parts = []
        if self.stdout:
            parts.append(self.stdout)
        if self.stderr.strip():
            parts.append(f"STDERR:\n{self.stderr}")
        parts.append(f"\nExit code: {self.exit_code}")
        if self.adopted:
            parts.append(ADOPTED_NOTE)
        elif self.timed_out:
            parts.append(TIMED_OUT_NOTE)
        result = "\n".join(parts)
        if len(result) <= max_chars:
            return result
        half = max_chars // 2
        total_lines = result.count("\n") + 1
        spilled = spill_output(result, self.spill_dir)
        if spilled:
            recovery = (
                f"... [full output saved to {spilled}; grep it, or page through it with read_file offset/limit] ...\n\n"
            )
        else:
            recovery = (
                "... [re-run redirecting to a file (`cmd > out.log 2>&1`) and page through it "
                "with read_file to see all of it] ...\n\n"
            )
        marker = (
            f"\n\n... ({len(result) - max_chars:,} chars truncated; full output "
            f"{len(result):,} chars / {total_lines:,} lines) ...\n" + recovery
        )
        return result[:half] + marker + result[-half:]


class _CappedLog:
    """A binary log that stops growing at ``limit`` while its pipe stays drained.

    Rotation keeps the recent output, which is the part a reader needs, and
    discarding the rest is what keeps a chatty adopted command from filling the
    disk. The caller must keep feeding every chunk: the child blocks when its
    pipe fills, so dropping bytes is the writer's job, not a reason to stop
    reading.
    """

    def __init__(self, handle: Any, limit: int) -> None:
        self._handle = handle
        self._limit = max(limit, len(background_exec.LOG_ROTATE_MARK) + 1)
        self._written = 0

    def write(self, chunk: bytes) -> None:
        if not chunk:
            return
        marker = background_exec.LOG_ROTATE_MARK
        if len(chunk) >= self._limit:
            self._rotate()
            chunk = chunk[-(self._limit - len(marker)) :]
        elif self._written + len(chunk) > self._limit:
            self._rotate()
        self._handle.write(chunk)
        self._written += len(chunk)

    def _rotate(self) -> None:
        marker = background_exec.LOG_ROTATE_MARK
        self._handle.seek(0)
        self._handle.truncate()
        self._handle.write(marker)
        self._written = len(marker)

    def close(self) -> None:
        self._handle.close()


async def _pump(stream: asyncio.StreamReader | None, handle: Any) -> None:
    """Copy a live pipe into an adopted task's log, to the end."""
    if stream is None:
        return
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            return
        handle.write(chunk)


async def _drain(stream: asyncio.StreamReader | None, into: bytearray) -> None:
    if stream is None:
        return
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            return
        into.extend(chunk)


class CodeExecutor(DirectExecutor):
    """The host executor, draining the pipes as the command runs.

    Same spawn (``sh -c``, the baseline environment allowlist, its own
    session so the whole group can be killed) and the same kill on timeout;
    the difference is that output already read is returned instead of
    dropped, and the ceiling is the product's, not the module constant.
    """

    def __init__(self, *, max_timeout: int = DEFAULT_MAX_TIMEOUT, spill_dir: Path | None = None) -> None:
        super().__init__()
        self._max_timeout = max_timeout
        self._spill_dir = spill_dir
        self._allowed_keys: frozenset[str] | None = None

    async def allowed_keys(self) -> frozenset[str]:
        """The environment variables the host executor lets a child see.

        Learned once, through the public ``exec`` of the parent class: the
        probe is this interpreter printing the child's variable names, so what
        comes back is exactly the trunk allowlist as applied on this host. A
        probe that cannot run leaves exec unusable on purpose -- guessing a
        list here is how credentials would start reaching commands.
        """
        if self._allowed_keys is None:
            probe = (
                shlex.quote(sys.executable)
                + " -c 'import json,os,sys;sys.stdout.write(json.dumps(sorted(os.environ)))'"
            )
            result = await super().exec(probe, timeout=_PROBE_TIMEOUT)
            try:
                names = json.loads(result.stdout)
            except ValueError as exc:
                raise RuntimeError(
                    f"could not learn the host executor's environment baseline (exit {result.exit_code}): "
                    f"{result.stderr.strip() or result.stdout[:200]!r}"
                ) from exc
            self._allowed_keys = frozenset(str(n) for n in names) - _SHELL_ADDED
        return self._allowed_keys

    async def _spawn_env(self, extra: dict[str, str] | None) -> dict[str, str]:
        allowed = await self.allowed_keys()
        env = {key: value for key, value in os.environ.items() if key in allowed}
        env.update(extra or {})
        return env

    async def _adopt(
        self,
        process: asyncio.subprocess.Process,
        pgid: int,
        command: str,
        effective: int,
        out: bytearray,
        err: bytearray,
        drains: list[asyncio.Task[None]],
    ) -> CodeExecResult | None:
        """Hand a command that outlived its limit to the background lane.

        The pipes stay ours, so the adopter has to keep reading them: the
        output already captured opens the log, and the two further readers
        append the rest. ``None`` when the process is already gone or the
        harness has no clock left to give it -- the caller then kills.

        ``exit_code`` stays ``-1`` unless the command ended while custody was
        being taken: the call did not produce a finished result, so ``ok`` is
        false with it. A failed adoption raises and the caller kills; it must
        never leave the child running with nobody writing its log.
        """
        from raven.agent import turn_clock

        if process.returncode is not None:
            return None
        left = turn_clock.remaining()
        if left is not None and left <= 0:
            return None
        task = background_exec.adopt(command, pgid, session_key=turn_clock.session_key() or None)
        handle: _CappedLog | None = None
        try:
            handle = _CappedLog(open(task.log_path, "ab", buffering=0), background_exec.LOG_MAX_BYTES)
            handle.write(bytes(out) + bytes(err))
        except BaseException:
            if handle is not None:
                handle.close()
            raise
        sink = handle
        for drain in drains:
            drain.cancel()
        pumps = [
            asyncio.create_task(_pump(process.stdout, sink)),
            asyncio.create_task(_pump(process.stderr, sink)),
        ]

        async def _close_when_done() -> None:
            await asyncio.gather(*pumps, return_exceptions=True)
            sink.close()

        asyncio.create_task(_close_when_done())
        # The command may have exited between the timeout and this point. Saying
        # "still running" then is stale in the one direction that matters: the
        # model is told to wait for work that is already over. Its result is
        # complete too, so it is not marked adopted or partial.
        finished = process.returncode is not None
        if finished:
            message = (
                f"Timed out after {effective}s; the command finished just as the harness took it "
                f"over. Its output is in {task.log_path}."
            )
        else:
            message = (
                f"Timed out after {effective}s; the command is still running in the background "
                f"as {task.task_id}. Output continues in {task.log_path}."
            )
        return CodeExecResult(
            stdout=bytes(out).decode("utf-8", errors="replace"),
            stderr=(bytes(err).decode("utf-8", errors="replace").rstrip("\n") + "\n" if err else "") + message,
            exit_code=int(process.returncode) if finished else -1,
            timed_out=not finished,
            adopted=not finished,
            spill_dir=self._spill_dir,
        )

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        timeout: int | None = None,
        env: dict[str, str] | None = None,
    ) -> CodeExecResult:
        effective = min(DEFAULT_TIMEOUT if timeout is None else timeout, self._max_timeout)
        spawn_env = await self._spawn_env(env)
        process = await asyncio.create_subprocess_shell(
            command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=spawn_env,
            start_new_session=True,
        )
        pgid = process.pid
        out, err = bytearray(), bytearray()
        drains = [
            asyncio.create_task(_drain(process.stdout, out)),
            asyncio.create_task(_drain(process.stderr, err)),
        ]
        timed_out = False
        try:
            await asyncio.wait_for(process.wait(), timeout=effective)
        except asyncio.TimeoutError:
            timed_out = True
            try:
                adopted = await self._adopt(process, pgid, command, effective, out, err, drains)
            except Exception as exc:  # noqa: BLE001 - a failed handover must kill, never escape
                logger.warning("code-flow exec: could not adopt the timed-out command: {}", exc)
                adopted = None
            if adopted is None:
                self._kill_process_group(process, pgid)
                try:
                    await asyncio.wait_for(process.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
            else:
                return adopted
        except asyncio.CancelledError:
            self._kill_process_group(process, pgid)
            for task in drains:
                task.cancel()
            try:
                await asyncio.wait_for(process.wait(), timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            raise
        # The pipes close when the group is gone; a grandchild that kept one open
        # after the shell exited is not waited on for ever.
        try:
            await asyncio.wait_for(asyncio.gather(*drains, return_exceptions=True), timeout=5.0)
        except asyncio.TimeoutError:
            for task in drains:
                task.cancel()
        stderr = err.decode("utf-8", errors="replace")
        if timed_out:
            stderr = (stderr.rstrip("\n") + "\n" if stderr.strip() else "") + f"Timed out after {effective}s"
        return CodeExecResult(
            stdout=out.decode("utf-8", errors="replace"),
            stderr=stderr,
            exit_code=-1 if timed_out else int(process.returncode if process.returncode is not None else -1),
            timed_out=timed_out,
            spill_dir=self._spill_dir,
        )


def _prefixed(note: str, out: str | ToolResult, *, append: bool = False) -> str | ToolResult:
    """``note`` in front of a tool's answer, whatever shape the answer took."""
    text = out.model_text if isinstance(out, ToolResult) else str(out)
    text = text + note if append else note + text
    if isinstance(out, ToolOutput):
        return ToolOutput(
            text,
            out.display_text,
            retryable=out.retryable,
            blocks_call=out.blocks_call,
            continuation=out.continuation,
            ok=out.ok,
            blocks=out.blocks,
            diff=out.diff,
            file_change=out.file_change,
            removed=out.removed,
            written=out.written,
        )
    if isinstance(out, ToolResult):
        return ToolResult(
            model_text=text,
            display_text=out.display_text,
            retryable=out.retryable,
            blocks_call=out.blocks_call,
            continuation=out.continuation,
            ok=out.ok,
            blocks=out.blocks,
            diff=out.diff,
            file_change=out.file_change,
            removed=out.removed,
            written=out.written,
        )
    return text


class CodeExecTool(ExecTool):
    """Trunk's exec with a clamped ceiling and a 30,000-character budget."""

    _MAX_OUTPUT = MAX_OUTPUT

    def __init__(
        self,
        *args: Any,
        max_timeout: int = DEFAULT_MAX_TIMEOUT,
        python_diagnostics: bool = True,
        python_lint: bool = True,
        python_unused_imports: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._python_diagnostics = python_diagnostics
        self._diagnostics = PythonDiagnostics(lint=python_lint, unused_imports=python_unused_imports)
        # The base ``execute`` clamps against ``self._MAX_TIMEOUT``; the
        # instance value replaces the class constant of 600.
        self._MAX_TIMEOUT = max_timeout
        # The loop's backstop above the executor's own timeout, as trunk sets it.
        self.timeout_seconds = float(max_timeout + 60)

    async def _diagnose_writes(self, root: Path, out: str | ToolResult) -> str:
        if self._shadow is None or (shadow := self._shadow(root)) is None:
            return ""
        # The host's write record lists regular files under the command's
        # directory and already skips symlinks; only its Python files matter.
        changed = [
            (item.path, None if item.created else UNKNOWN)
            for item in getattr(out, "written", ())
            if Path(item.path).suffix == ".py"
        ]
        if not changed:
            return ""
        unchecked_visibility = 0
        candidates = []
        for start in range(0, len(changed), _VISIBILITY_BATCH):
            # The host resolves a batch's paths on the loop, so batches bound
            # each stretch and the sleep gives the outer deadline a point to
            # cancel between them. Far wider than the file limit: each query
            # is a git process, and batches of eight spent the wait on ignored
            # files.
            await asyncio.sleep(0)
            batch = changed[start : start + _VISIBILITY_BATCH]
            shown = await shadow.trackable([path for path, _ in batch])
            candidates.extend((Path(path), old) for path, old in batch if path in shown)
            if len(candidates) >= _DIAGNOSTIC_FILES:
                unchecked_visibility = len(changed) - start - len(batch)
                break
        selected = candidates[:_DIAGNOSTIC_FILES]
        limit = asyncio.Semaphore(MAX_WORKERS)

        async def check(path: Path, old: Any) -> str:
            async with limit:
                return await self._diagnostics.check(path, before=old)

        results = await asyncio.gather(*(check(path, old) for path, old in selected))
        notes = []
        size = 0
        for note in results:
            if note:
                if size + len(note) > _DIAGNOSTIC_CHARS:
                    notes.append("\nFurther Python diagnostics omitted to keep this tool result bounded.")
                    break
                notes.append(note)
                size += len(note)
        if len(candidates) > _DIAGNOSTIC_FILES:
            notes.append(
                f"\nPython diagnostics limited to {_DIAGNOSTIC_FILES} changed files; "
                f"{len(candidates) - _DIAGNOSTIC_FILES} more were skipped."
            )
        if unchecked_visibility:
            notes.append(
                f"\n{unchecked_visibility} additional changed files were not checked after the "
                f"{_DIAGNOSTIC_FILES}-file diagnostic limit; their visibility was not evaluated."
            )
        return "\n".join(notes)

    @property
    def parameters(self) -> dict[str, Any]:
        schema = super().parameters
        timeout = schema["properties"]["timeout"]
        timeout.pop("maximum", None)
        timeout["description"] = (
            "Timeout in seconds for a command on THIS computer. Increase for long-running work "
            f"such as a build or a test suite (default {self.timeout}, ceiling {self._MAX_TIMEOUT}; a "
            "larger value is clamped to the ceiling, not rejected). A command that hits its limit is "
            "handed to the background when the turn has time left -- it keeps running, and the result "
            "names its task and log -- or killed when the turn does not, with the output it produced so "
            "far marked partial. With less than a second left the command is not started at all. "
            "Not read with 'machine' or 'run_in_background'."
        )
        return schema

    def _bounded_timeout(self, timeout: int | None) -> int:
        """The seconds this command may run: the request, the ceiling, and the turn's clock.

        The loop reads the turn's own deadline between iterations, so a command
        allowed to run past it spends the overrun after the turn was supposed to
        stop. A one-shot budget is the exception: its phase deadline also cuts a
        running tool, so this bounded timeout is the graceful exit that keeps
        the command's output, and the reserve is what the turn still needs to
        answer. The five-second floor gives a nearly expired turn one short command
        instead of nothing, but it may not exceed what is actually left: a
        floor above zero is still a promise the clock does not keep. Zero
        therefore means the turn cannot start a command at all.
        """
        from raven.agent import turn_clock

        effective = min(self.timeout if timeout is None else timeout, self._MAX_TIMEOUT)
        left = turn_clock.remaining()
        if left is None:
            return effective
        budget = int(left - DEADLINE_RESERVE_SECONDS)
        return min(effective, max(5, budget), int(left))

    async def execute(
        self,
        command: str,
        working_dir: str | None = None,
        timeout: int | None = None,
        machine: str = "",
        run_in_background: bool = False,
        **kwargs: Any,
    ) -> str | ToolResult:
        note = ""
        inspect_writes = (
            self._python_diagnostics and not machine and not run_in_background and not self._executor.is_sandboxed
        )
        if timeout is not None and not machine and not run_in_background and timeout > self._MAX_TIMEOUT:
            note = (
                f"[note: timeout {timeout}s clamped to the {self._MAX_TIMEOUT}s ceiling; for longer "
                "work use run_in_background: true]\n"
            )
            timeout = self._MAX_TIMEOUT
        if not machine and not run_in_background:
            from raven.agent import turn_clock

            base = min(self.timeout if timeout is None else timeout, self._MAX_TIMEOUT)
            if base <= 0:
                return ToolResult(model_text=NO_LIMIT_NOTE, ok=False)
            requested = self._bounded_timeout(timeout)
            if requested <= 0:
                left = turn_clock.remaining() or 0.0
                return ToolResult(model_text=NO_TIME_NOTE if left > 0 else DEADLINE_PASSED_NOTE, ok=False)
            if requested < base:
                note += (
                    f"[note: timeout {requested}s, cut to what is left of this turn's deadline; "
                    "longer work belongs in run_in_background: true]\n"
                )
            timeout = requested
        out = await super().execute(
            command,
            working_dir=working_dir,
            timeout=timeout,
            machine=machine,
            run_in_background=run_in_background,
            **kwargs,
        )
        if inspect_writes and isinstance(out, (ToolOutput, ToolResult)) and not out.blocks_call:
            root = Path(self._cwd_for(working_dir))
            try:
                diagnostics = await asyncio.wait_for(self._diagnose_writes(root, out), timeout=_DIAGNOSTIC_WAIT_SECONDS)
            except Exception as exc:  # noqa: BLE001 - never replace a completed command's output with a checker error
                logger.debug("code-flow: post-exec diagnostics unavailable: {}", exc)
            else:
                if diagnostics:
                    out = _prefixed(diagnostics, out, append=True)
        return _prefixed(note, out) if note else out


__all__ = [
    "ADOPTED_NOTE",
    "DEADLINE_PASSED_NOTE",
    "DEFAULT_MAX_TIMEOUT",
    "DEFAULT_TIMEOUT",
    "MAX_OUTPUT",
    "NO_LIMIT_NOTE",
    "NO_TIME_NOTE",
    "SPILL_SUBDIR",
    "TIMED_OUT_NOTE",
    "CodeExecResult",
    "CodeExecTool",
    "CodeExecutor",
    "spill_output",
]
