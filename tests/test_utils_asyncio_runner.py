"""The bounded replacement for ``asyncio.run`` at the shutdown-bearing entry points.

Driven as a subprocess, deliberately: the defect is in the runner's own
teardown, which only happens when a runner owns the loop. A test that awaited
the stubborn task inside pytest's loop would report success against a shape
production never takes -- that is precisely the hole this file exists to close.
"""

from __future__ import annotations

import asyncio
import signal
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]

_STUBBORN_TASK = """
import asyncio
{runner_import}

async def deaf():
    while True:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            continue

async def main():
    task = asyncio.create_task(deaf())
    await asyncio.sleep(0.05)
    task.cancel()
    _, pending = await asyncio.wait([task], timeout=0.05)
    print(f"teardown returned with {{len(pending)}} pending", flush=True)

{run_call}
print("runner returned", flush=True)
"""


def _run_script(body: str, timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", body],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(_REPO),
    )


@pytest.mark.production_timing
def test_stdlib_run_hangs_on_a_task_that_swallows_its_cancellation() -> None:
    """The defect being fixed, pinned so the fix cannot be quietly reverted.

    ``asyncio.runners._cancel_all_tasks`` gathers what it cancelled with no
    timeout, so a bounded teardown that leaves one such task pending has moved
    the hang rather than removed it.
    """
    body = _STUBBORN_TASK.format(runner_import="", run_call="asyncio.run(main())")
    with pytest.raises(subprocess.TimeoutExpired):
        _run_script(body, timeout=5)


def test_the_bounded_runner_exits_on_a_task_that_swallows_its_cancellation() -> None:
    body = _STUBBORN_TASK.format(
        runner_import="from raven.utils import asyncio_runner as bounded_asyncio",
        run_call="bounded_asyncio.run(main(), sweep_timeout=0.2)",
    )
    done = _run_script(body, timeout=20)

    assert done.returncode == 0
    assert "teardown returned with 1 pending" in done.stdout
    assert "runner returned" in done.stdout
    assert "ignored their cancellation" in done.stderr


def test_the_bounded_runner_returns_the_coroutines_value_and_propagates_errors() -> None:
    """The sweep is the only difference from `asyncio.run`; the contract holds."""
    import asyncio

    from raven.utils import asyncio_runner as bounded_asyncio

    async def answer() -> int:
        await asyncio.sleep(0)
        return 42

    async def boom() -> None:
        raise RuntimeError("from the coroutine")

    assert bounded_asyncio.run(answer()) == 42
    with pytest.raises(RuntimeError, match="from the coroutine"):
        bounded_asyncio.run(boom())


# Every entry point whose coroutine awaits a teardown of its own, and the exact
# call each one owns. Listed rather than globbed because the property being
# guarded is "this call site is the bounded runner", which a module-level
# substring check cannot tell apart from some other call in the same file.
_OWNING_ENTRY_POINTS = {
    "cli/tui_commands.py": "bounded_asyncio.run(_main())",
    "cli/gateway_commands.py": "bounded_asyncio.run(run())",
    "cli/serve_commands.py": "bounded_asyncio.run(_serve_main(",
    "cli/_tui_relay.py": "bounded_asyncio.run(_main())",
    "cli/acp_commands.py": "bounded_asyncio.run(_serve(",
}

# `asyncio.run` calls in those same modules that own no teardown, so the sweep
# has nothing to give up on and the stdlib runner is the right one.
_PROBES_EXEMPT_FROM_THE_MIGRATION = {
    "cli/_tui_relay.py": ["asyncio.run(_healthy(port))"],
    # These two-second HTTP probes close their own sessions and start no engine.
    "cli/serve_commands.py": [
        "asyncio.run(_attach(",
        "asyncio.run(_health(",
        "asyncio.run(_verify_web_dev(",
    ],
}


def test_every_shutdown_bearing_entry_point_uses_the_bounded_runner() -> None:
    """A host whose coroutine tears down sub-agents and the ACP pool must not
    hand the leftovers back to a runner that waits on them without a bound."""
    for module, call in _OWNING_ENTRY_POINTS.items():
        src = (_REPO / "raven" / module).read_text(encoding="utf-8")
        assert call in src, module


def test_no_owning_entry_point_slips_back_to_the_stdlib_runner() -> None:
    """The guard above only proves the bounded call is present. This one proves
    no *other* `asyncio.run` survives in those modules except the probes named
    as exempt -- which is how the relay and `raven acp` were missed once."""
    for module in _OWNING_ENTRY_POINTS:
        src = (_REPO / "raven" / module).read_text(encoding="utf-8")
        stray = [
            line.strip()
            for line in src.splitlines()
            if "asyncio.run(" in line
            and "bounded_asyncio.run(" not in line
            and not any(ok in line for ok in _PROBES_EXEMPT_FROM_THE_MIGRATION.get(module, []))
        ]
        assert not stray, f"{module}: {stray}"


_CTRL_C_SHUTDOWN = """
import asyncio
import signal
from raven.utils import asyncio_runner as bounded_asyncio

# The disposition a terminal gives a foreground process, set explicitly because
# this one inherits it: a non-interactive CI shell hands its children SIG_IGN,
# and `Runner.run` only installs its handler when the default one is in place.
# Without this the child ignores the signal outright and the test times out
# having proved nothing about the teardown.
signal.signal(signal.SIGINT, signal.default_int_handler)

async def main():
    try:
        print("running", flush=True)
        await asyncio.Event().wait()
    finally:
        print("cleanup started", flush=True)
        await asyncio.sleep(0.3)
        print("cleanup finished", flush=True)

try:
    bounded_asyncio.run(main())
except KeyboardInterrupt:
    print("keyboard interrupt propagated", flush=True)
"""


def test_ctrl_c_still_lets_the_main_coroutine_run_its_teardown() -> None:
    """The whole shutdown this runner exists for lives in the main coroutine's
    `finally`. `Runner.run` reaches it by cancelling the main *task*; a raw
    `run_until_complete` would instead raise KeyboardInterrupt out of the loop
    and leave that teardown to the leftover sweep's much smaller budget."""
    proc = subprocess.Popen(
        [sys.executable, "-c", _CTRL_C_SHUTDOWN],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(_REPO),
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "running"
        proc.send_signal(signal.SIGINT)
        out, _ = proc.communicate(timeout=20)
    except BaseException:
        proc.kill()
        raise

    assert "cleanup started" in out
    assert "cleanup finished" in out, "the teardown was cut short by the sweep"


def test_the_bounded_close_caps_both_open_ended_steps_and_restores_the_seams() -> None:
    """Pins the two stdlib attributes the close swaps, so a rename upstream
    fails here rather than silently restoring an unbounded shutdown."""
    from asyncio import constants, runners

    from raven.utils import asyncio_runner

    seen: dict[str, object] = {}

    class _FakeRunner:
        def close(self) -> None:
            seen["cancel"] = runners._cancel_all_tasks
            seen["join"] = constants.THREAD_JOIN_TIMEOUT

    before_cancel = runners._cancel_all_tasks
    before_join = constants.THREAD_JOIN_TIMEOUT

    asyncio_runner._close_bounded(_FakeRunner(), 1.5, 0.5)

    assert seen["cancel"] is not before_cancel, "the unbounded gather was left in place"
    assert seen["join"] == 0.5, "the 300s executor join was left in place"
    assert runners._cancel_all_tasks is before_cancel
    assert constants.THREAD_JOIN_TIMEOUT == before_join


def _make_win10054_reset() -> ConnectionResetError:
    exc = ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host")
    exc.winerror = 10054
    return exc


class _ResetShapedOSError(OSError):
    """An ``OSError`` that carries ``ECONNRESET`` without being a reset error."""


def _proactor_call_connection_lost() -> None:
    """Stands in for the CPython callback the benign reset comes out of."""


_proactor_call_connection_lost.__qualname__ = "_ProactorBasePipeTransport._call_connection_lost"


def _outer_call_connection_lost() -> None:
    """A different class whose method names end the same way."""


_outer_call_connection_lost.__qualname__ = "Outer._ProactorBasePipeTransport._call_connection_lost"


def _handle_for(callback: object) -> asyncio.Handle:
    """A real ``Handle``, the way the loop hands a failed callback over."""
    loop = asyncio.new_event_loop()
    try:
        return asyncio.Handle(callback, (), loop)
    finally:
        loop.close()


def test_is_benign_proactor_reset_matches_only_proactor_call_connection_lost() -> None:
    import errno

    from raven.utils.asyncio_runner import is_benign_proactor_reset

    win_reset = _make_win10054_reset()
    posix_reset = ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")

    assert is_benign_proactor_reset(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            "exception": win_reset,
        }
    )

    # A live handle names the callback itself, which is what the message is
    # rendered from.
    assert is_benign_proactor_reset(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost()",
            "exception": win_reset,
            "handle": _handle_for(_proactor_call_connection_lost),
        }
    )

    class _ReprOnlyHandle:
        """A handle-shaped object that only renders the callback name."""

        def __repr__(self) -> str:
            return "<Handle _ProactorBasePipeTransport._call_connection_lost(None)>"

    assert is_benign_proactor_reset(
        {
            "message": "Exception in callback",
            "exception": win_reset,
            "handle": _ReprOnlyHandle(),
        }
    )
    assert is_benign_proactor_reset(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            "exception": posix_reset,
        }
    )

    # Normal application callbacks/futures with ConnectionResetError must NOT be suppressed.
    assert not is_benign_proactor_reset(
        {
            "message": "Task exception was never retrieved",
            "exception": win_reset,
            "future": "<Task finished name='app-fetch'>",
        }
    )
    assert not is_benign_proactor_reset(
        {
            "message": "Exception in callback my_app_callback()",
            "exception": win_reset,
        }
    )
    # Non-ConnectionResetError or missing exception must NOT match.
    assert not is_benign_proactor_reset(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            "exception": RuntimeError("real bug"),
        }
    )
    assert not is_benign_proactor_reset(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
        }
    )


def test_the_marker_is_the_callback_name_and_not_a_substring_of_it() -> None:
    """A class whose names end the same way is not the CPython callback."""
    from raven.utils.asyncio_runner import is_benign_proactor_reset

    win_reset = _make_win10054_reset()

    assert not is_benign_proactor_reset(
        {
            "message": "Exception in callback Outer._ProactorBasePipeTransport._call_connection_lost(None)",
            "exception": win_reset,
        }
    )
    assert not is_benign_proactor_reset(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            "exception": win_reset,
            "handle": _handle_for(_outer_call_connection_lost),
        }
    )


def _report_through_the_runner(context: dict[str, object]) -> tuple[list[dict[str, object]], list[str]]:
    """Push a context through the runner's own handler and report what it did.

    Returns the contexts the stdlib default handler saw and the debug lines the
    filter logged, so a test can tell "downgraded" from "swallowed".
    """
    from loguru import logger

    from raven.utils import asyncio_runner as bounded_asyncio

    reported: list[dict[str, object]] = []
    debugged: list[str] = []

    async def main() -> None:
        loop = asyncio.get_running_loop()
        original = loop.default_exception_handler
        loop.default_exception_handler = reported.append  # type: ignore[method-assign]
        try:
            loop.call_exception_handler(context)
        finally:
            loop.default_exception_handler = original  # type: ignore[method-assign]

    sink = logger.add(lambda m: debugged.append(m.record["message"]), level="DEBUG")
    try:
        bounded_asyncio.run(main())
    finally:
        logger.remove(sink)
    return reported, debugged


def test_a_reset_shaped_os_error_is_reported_and_never_downgraded() -> None:
    """An ``OSError`` that is not a ``ConnectionResetError`` is not the noise.

    It carries ``ECONNRESET``, so the error-code clause lets it through and
    only the exception type stands between it and the downgrade.
    """
    import errno

    exc = _ResetShapedOSError(errno.ECONNRESET, "Connection reset by peer")
    assert not isinstance(exc, ConnectionResetError)

    reported, debugged = _report_through_the_runner(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            "exception": exc,
        }
    )

    assert len(reported) == 1, "the reset-shaped OSError was swallowed instead of reported"
    assert not any("ignoring benign Proactor" in line for line in debugged)


def test_a_reset_with_another_error_code_is_reported_and_never_downgraded() -> None:
    """A synthetic reset with another error code is reported, not downgraded.

    The code check is a backstop: CPython does not raise
    ``ConnectionResetError`` with an ``errno`` other than ``ECONNRESET``, so
    this manually built shape only pins that the backstop never widens the
    downgrade.
    """
    import errno

    exc = ConnectionResetError(errno.ECONNABORTED, "Software caused connection abort")
    assert exc.errno == errno.ECONNABORTED
    assert getattr(exc, "winerror", None) != 10054

    reported, debugged = _report_through_the_runner(
        {
            "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
            "exception": exc,
        }
    )

    assert len(reported) == 1, "a reset carrying another error code was swallowed"
    assert not any("ignoring benign Proactor" in line for line in debugged)


def test_the_teardown_filter_drops_only_what_it_owns() -> None:
    """The shutdown handler swallows the pending-task complaint and the benign
    reset, and hands everything else to the stdlib."""
    from loguru import logger

    from raven.utils import asyncio_runner

    class _FakeLoop:
        def __init__(self) -> None:
            self.reported: list[dict[str, object]] = []

        def default_exception_handler(self, context: dict[str, object]) -> None:
            self.reported.append(context)

    loop = _FakeLoop()
    debugged: list[str] = []
    sink = logger.add(lambda m: debugged.append(m.record["message"]), level="DEBUG")
    try:
        asyncio_runner._drop_destroyed_pending(
            loop,
            {
                "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
                "exception": _make_win10054_reset(),
            },
        )
        assert loop.reported == [], "the benign reset was reported instead of downgraded"
        assert any("ignoring benign Proactor" in line for line in debugged)

        asyncio_runner._drop_destroyed_pending(loop, {"message": "Task was destroyed but it is pending!"})
        assert loop.reported == [], "the pending-task complaint was reported instead of dropped"

        asyncio_runner._drop_destroyed_pending(
            loop,
            {"message": "Exception in callback worker_cb()", "exception": RuntimeError("real error")},
        )
        assert len(loop.reported) == 1, "a real error was swallowed by the teardown filter"
    finally:
        logger.remove(sink)


def test_the_sweep_installs_the_teardown_filter_for_the_pending_task_complaint() -> None:
    """The filter is only reachable once the sweep gives up on a task."""
    import functools
    import gc

    from raven.utils import asyncio_runner

    release = asyncio.Event()

    async def deaf() -> None:
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    loop = asyncio.new_event_loop()
    # Held: a task nothing references can be collected before the sweep sees it.
    task = loop.create_task(deaf())
    try:
        loop.run_until_complete(asyncio.sleep(0))
        gc.collect()
        assert loop.get_exception_handler() is None
        asyncio_runner._sweep(loop, timeout=0.05)
        assert not task.done()
        handler = loop.get_exception_handler()
        assert isinstance(handler, functools.partial)
        assert handler.func is asyncio_runner._drop_destroyed_pending
        assert handler.keywords == {"previous": None}
    finally:
        release.set()
        loop.run_until_complete(task)
        loop.close()


def test_bounded_runner_downgrades_benign_proactor_reset_and_delegates_other_errors() -> None:
    import asyncio

    from loguru import logger

    from raven.utils import asyncio_runner as bounded_asyncio

    debug_records: list[str] = []
    delegated: list[dict[str, object]] = []
    sink_id = logger.add(lambda m: debug_records.append(m.record["message"]), level="DEBUG")

    async def main() -> None:
        loop = asyncio.get_running_loop()
        orig_default = loop.default_exception_handler

        def spy_default(context: dict[str, object]) -> None:
            delegated.append(context)

        loop.default_exception_handler = spy_default  # type: ignore[method-assign]
        try:
            loop.call_exception_handler(
                {
                    "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
                    "exception": _make_win10054_reset(),
                }
            )
            loop.call_exception_handler(
                {
                    "message": "Task exception was never retrieved",
                    "exception": _make_win10054_reset(),
                }
            )
            loop.call_exception_handler(
                {
                    "message": "Exception in callback worker_cb()",
                    "exception": RuntimeError("real error"),
                }
            )
        finally:
            loop.default_exception_handler = orig_default  # type: ignore[method-assign]

    try:
        bounded_asyncio.run(main())
    finally:
        logger.remove(sink_id)

    assert any("_ProactorBasePipeTransport._call_connection_lost" in msg for msg in debug_records)
    assert len(delegated) == 2
    assert delegated[0]["message"] == "Task exception was never retrieved"
    assert delegated[1]["message"] == "Exception in callback worker_cb()"


def test_bounded_runner_chains_preinstalled_custom_exception_handler() -> None:
    """A pre-installed loop exception handler receives non-suppressed errors."""
    from loguru import logger

    from raven.utils import asyncio_runner as bounded_asyncio

    debug_records: list[str] = []
    delegated: list[dict[str, object]] = []
    default_called: list[dict[str, object]] = []
    sink_id = logger.add(lambda m: debug_records.append(m.record["message"]), level="DEBUG")

    orig_policy = asyncio.get_event_loop_policy()

    class _CustomPolicy(type(orig_policy)):  # type: ignore[misc]
        def new_event_loop(self) -> asyncio.AbstractEventLoop:
            loop = super().new_event_loop()
            loop.set_exception_handler(lambda _loop, ctx: delegated.append(ctx))
            return loop

    async def main() -> None:
        loop = asyncio.get_running_loop()
        orig_default = loop.default_exception_handler
        loop.default_exception_handler = default_called.append  # type: ignore[method-assign]
        try:
            loop.call_exception_handler(
                {
                    "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
                    "exception": _make_win10054_reset(),
                }
            )
            loop.call_exception_handler(
                {
                    "message": "Exception in callback worker_cb()",
                    "exception": RuntimeError("real error"),
                }
            )
        finally:
            loop.default_exception_handler = orig_default  # type: ignore[method-assign]

    asyncio.set_event_loop_policy(_CustomPolicy())
    try:
        bounded_asyncio.run(main())
    finally:
        asyncio.set_event_loop_policy(orig_policy)
        logger.remove(sink_id)

    assert any("_ProactorBasePipeTransport._call_connection_lost" in msg for msg in debug_records)
    assert default_called == []
    assert len(delegated) == 1
    assert delegated[0]["message"] == "Exception in callback worker_cb()"


def test_sweep_timeout_teardown_filter_chains_prior_exception_handler() -> None:
    """After _sweep times out, non-suppressed errors still reach the prior handler."""
    import functools

    from loguru import logger

    from raven.utils import asyncio_runner

    debug_records: list[str] = []
    prior_seen: list[dict[str, object]] = []
    default_called: list[dict[str, object]] = []
    sink_id = logger.add(lambda m: debug_records.append(m.record["message"]), level="DEBUG")

    async def deaf() -> None:
        while True:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                continue

    loop = asyncio.new_event_loop()
    try:
        orig_default = loop.default_exception_handler
        loop.default_exception_handler = default_called.append  # type: ignore[method-assign]
        loop.set_exception_handler(
            functools.partial(
                asyncio_runner._runtime_exception_handler,
                previous=lambda _loop, ctx: prior_seen.append(ctx),
            )
        )
        loop.create_task(deaf())
        loop.run_until_complete(asyncio.sleep(0))

        asyncio_runner._sweep(loop, timeout=0.05)

        loop.call_exception_handler({"message": "Task was destroyed but it is pending!"})
        loop.call_exception_handler(
            {
                "message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
                "exception": _make_win10054_reset(),
            }
        )
        loop.call_exception_handler(
            {
                "message": "Exception in callback late_teardown_cb()",
                "exception": RuntimeError("real teardown error"),
            }
        )
        loop.default_exception_handler = orig_default  # type: ignore[method-assign]
    finally:
        loop.close()
        logger.remove(sink_id)

    assert any("_ProactorBasePipeTransport._call_connection_lost" in msg for msg in debug_records)
    assert default_called == []
    assert len(prior_seen) == 1
    assert prior_seen[0]["message"] == "Exception in callback late_teardown_cb()"


def test_a_handler_installed_during_the_run_is_chained_by_the_sweep() -> None:
    """A coroutine that installs its own handler keeps it through teardown.

    install_crash_handlers() replaces the handler set at run() entry, so _sweep
    must read the handler current at timeout time and chain that one.
    """
    import functools
    import sys

    from loguru import logger

    from raven.acp import server
    from raven.utils import asyncio_runner

    records: list[str] = []
    sink_id = logger.add(lambda m: records.append(m.record["message"]), level="ERROR")
    original_hook = sys.excepthook
    captured_loop: asyncio.AbstractEventLoop | None = None
    captured_late: object = None

    async def main() -> str:
        nonlocal captured_loop, captured_late
        loop = asyncio.get_running_loop()
        captured_loop = loop
        server.install_crash_handlers()
        captured_late = loop.get_exception_handler()

        async def deaf() -> None:
            while True:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    continue

        loop.create_task(deaf())
        await asyncio.sleep(0)
        return "done"

    try:
        assert asyncio_runner.run(main(), sweep_timeout=0.05) == "done"
        assert captured_loop is not None
        loop = captured_loop
        handler = loop.get_exception_handler()
        assert isinstance(handler, functools.partial)
        assert handler.func is asyncio_runner._drop_destroyed_pending
        assert handler.keywords["previous"] is captured_late
        handler(loop, {"message": "Task was destroyed but it is pending!"})
        handler(loop, {"message": "late handler error", "exception": RuntimeError("boom")})
        assert not any("Task was destroyed" in line for line in records)
        assert any("late handler error" in line for line in records)
    finally:
        sys.excepthook = original_hook
        logger.remove(sink_id)


def test_a_non_callable_previous_handler_falls_back_to_the_default() -> None:
    from raven.utils import asyncio_runner

    class _FakeLoop:
        def __init__(self) -> None:
            self.reported: list[dict[str, object]] = []

        def default_exception_handler(self, context: dict[str, object]) -> None:
            self.reported.append(context)

    loop = _FakeLoop()
    context = {"message": "Exception in callback worker_cb()", "exception": RuntimeError("real")}
    asyncio_runner._runtime_exception_handler(loop, context, previous=object())
    asyncio_runner._drop_destroyed_pending(loop, context, previous=object())
    asyncio_runner._drop_destroyed_pending(
        loop, {"message": "Task was destroyed but it is pending!"}, previous=object()
    )
    assert loop.reported == [context, context]
