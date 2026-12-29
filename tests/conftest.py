"""Shared pytest fixtures.

Autouse fixtures live here so every test sees them without explicit
declaration.
"""

from __future__ import annotations

import codecs
import locale
import os


def _is_utf8_codec(encoding: str) -> bool:
    """Whether ``encoding`` names the UTF-8 codec. Compared by codec rather than
    by name: Windows calls UTF-8 ``cp65001`` when it is the system code page,
    and every default open() there already decodes UTF-8."""
    return codecs.lookup(encoding).name == "utf-8"


# The suite must run with UTF-8 as the default text encoding. Without an
# explicit encoding=, text I/O follows the locale code page, so a Windows
# checkout under GBK decodes and encodes cp936 wherever a test forgot
# encoding= -- the mechanism behind
# test_no_workflow_step_enters_the_removed_page_directory. This repo documents
# `uv run pytest` in AGENTS.md, and that caller does not read the Makefile, so
# Makefile exports alone cannot close the gap. Any conftest-loaded run on a
# non-UTF-8 interpreter stops here, with the fix on the message.
if not _is_utf8_codec(locale.getpreferredencoding(False)):
    raise RuntimeError(
        "raven's tests must run in UTF-8 mode (set 'PYTHONUTF8=1' or add "
        "'-X utf8' to the python call) so text I/O without an explicit encoding= decodes "
        "consistently on every platform. The current interpreter's preferred "
        "encoding is "
        f"{locale.getpreferredencoding(False)!r}."
    )

import contextlib
import fnmatch
import functools
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

# LiteLLM fetches its price and context table over the network at import unless
# this is set, and setting it before first use is too late -- the remote table is
# already loaded by then. The suite reads that table as a fixed input, the same
# reason `_no_openrouter_network` keeps raven's own catalogue fetch off the wire,
# so leaving it remote makes assertions depend on what a vendor published that
# morning: a newly added row answered a lookup several tests had arranged to
# miss, and they failed on numbers nobody in this repo had touched.
# `setdefault`, so a developer can still point a run at the live table.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

# matplotlib builds its font list into its config dir the first time a process
# typesets anything: every system font is opened, and on macOS the list comes
# from a `system_profiler` call -- 8 to 12 s. The dir defaults to a path under
# HOME, and `_no_real_raven_home` hands every test a fresh HOME, so the list was
# rebuilt on every run and thrown away with the temp dir. A git-ignored dir in
# the checkout keeps it warm across runs; `setdefault` respects a developer's own.
_MPL_CACHE = Path(__file__).resolve().parent.parent / ".pytest_cache" / "matplotlib"
if os.environ.setdefault("MPLCONFIGDIR", str(_MPL_CACHE)) == str(_MPL_CACHE):
    _MPL_CACHE.mkdir(parents=True, exist_ok=True)


_IDLE_EXEMPT_MARKERS = ("slow", "production_timing")
_IDLE_CEILING_S = 0.0
_IDLE_PROPERTY = "raven_idle_s"
_WALL_PROPERTY = "raven_wall_s"
_QUEUED_PROPERTY = "raven_queued_s"
_TASKS = Path("/proc/self/task")
_THREAD_SELF = Path("/proc/thread-self/schedstat")


class _Clocks(NamedTuple):
    wall: float
    #: Every CPU second spent on this process's behalf, as ``os.times`` accounts it.
    cpu_s: float
    #: Per live thread id, nanoseconds spent queued for a CPU.
    queues: dict[str, int]
    #: How many threads had ended by this reading; the window's own are recorded after that.
    ended: int


_CLOCKS = pytest.StashKey[_Clocks]()
_idle_hits: list[tuple[float, float, float, str]] = []


#: Three seconds rather than two, which is where this started. Measured across
#: the suite: the honest waits cluster at one second (a test that sets a one
#: second timeout and lets it expire), the highest unmarked one is 1.6 s, and
#: nothing sits between that and the marked renders. A runner stretches those
#: to about 2.2 s, so a two second line failed shards over tests that were
#: waiting the second they meant to. Every production ladder this guards
#: against is longer than three: the shortest constant the audit found was a
#: three second grace, and the rest run 5, 15, 30 and 60.
_DEFAULT_IDLE_CEILING_S = 3.0


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("raven")
    group.addoption(
        "--idle-ceiling",
        type=float,
        default=_DEFAULT_IDLE_CEILING_S,
        help="seconds an unmarked test may spend waiting (wall clock minus CPU and run-queue wait) before it is reported; 0 disables",
    )
    group.addoption(
        "--idle-ceiling-strict",
        action="store_true",
        help="fail an otherwise green session when any unmarked test is over the idle ceiling",
    )
    group.addoption(
        "--shard",
        default=None,
        metavar="K/N",
        help="collect only the K-th of N slices of the test files (1-based); files are dealt round-robin in sorted order",
    )


_SHARD: tuple[int, int] | None = None


def pytest_configure(config: pytest.Config) -> None:
    global _IDLE_CEILING_S, _SHARD
    _IDLE_CEILING_S = float(config.getoption("--idle-ceiling"))
    _idle_hits.clear()
    _SHARD = None
    spec = config.getoption("--shard")
    if spec is not None:
        try:
            k, n = (int(part) for part in spec.split("/"))
        except ValueError:
            raise pytest.UsageError(f"--shard wants K/N, got {spec!r}") from None
        if not 1 <= k <= n:
            raise pytest.UsageError(f"--shard {spec}: K must be between 1 and N")
        _SHARD = (k, n)
    if config.getoption("--idle-ceiling-strict"):
        _warm_the_heaviest_import()


def _warm_the_heaviest_import() -> None:
    """Pay the cold reads here rather than inside whichever test is first.

    Opening litellm's few thousand files costs about 1.7 s that no CPU accounts
    for, so it lands as idle on one test, and which test that is depends on the
    order the shard collected. A gate cannot be held to a moving target. Most
    runs import it during collection anyway, from the twenty test modules that
    name a provider at module level, and this is then a no-op.

    The provider catalogue under raven/providers/data is the same shape and was
    not covered: half a megabyte of json behind an lru_cache that the tests drop
    through ``reset_cache()``, so it is read again and again, and the first read
    of the run is a cold one landing wherever it lands. Measured on
    ``tests/test_rpc_model.py`` with this hook already active, litellm's three
    large files no longer open inside a test and ``models.json`` still did.
    """
    # Under a temporary home for the length of the call. This runs before the
    # autouse fixtures that redirect the home, and the import publishes the
    # OAuth token directories, which creates them: warming it as-is put an
    # `oauth` directory in the developer's own ~/.raven.
    home = tempfile.mkdtemp(prefix="raven-warmup-")
    pinned = {
        "RAVEN_HOME": home,
        "GITHUB_COPILOT_TOKEN_DIR": os.path.join(home, "oauth", "github_copilot"),
        "CHATGPT_TOKEN_DIR": os.path.join(home, "oauth", "chatgpt"),
    }
    previous = {name: os.environ.get(name) for name in pinned}
    os.environ.update(pinned)
    try:
        from raven.providers.litellm_setup import import_litellm

        import_litellm()

        from raven.providers import registry_data

        # One accessor per data file, because each is behind its own cache.
        registry_data.row_by_name("gpt-4o")
        registry_data.curated_for("openai")
        registry_data.provider_metadata("openai")
    except Exception as exc:  # noqa: BLE001 -- a missing extra is not this hook's business
        print(f"idle ceiling: litellm did not warm up ({exc}); a first import may be charged to a test")
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        shutil.rmtree(home, ignore_errors=True)


def _no_recurse(pattern: str, directory: Path) -> bool:
    """pytest's norecursedirs rule: a pattern with a slash matches the whole path."""
    if "/" in pattern:
        return fnmatch.fnmatch(str(directory), f"*/{pattern}")
    return fnmatch.fnmatch(directory.name, pattern)


@functools.cache
def _test_file_index(
    tests_root: Path, python_files: tuple[str, ...], norecursedirs: tuple[str, ...]
) -> dict[Path, int]:
    """Every test file pytest would collect under ``tests_root``, sorted.

    Built from the ini values pytest itself collects by, so the index and the
    collection agree: a file in a directory pytest never enters has no index,
    and a file pytest would collect always has one. A collected file that had
    no index would be run by every shard.
    """
    files = {
        path
        for pattern in python_files
        for path in tests_root.rglob(pattern)
        if "__pycache__" not in path.parts
        and not any(
            _no_recurse(rule, tests_root / parent)
            for parent in path.relative_to(tests_root).parents
            for rule in norecursedirs
        )
    }
    return {path: index for index, path in enumerate(sorted(files))}


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Under ``--shard K/N``, leave the test files of the other shards alone.

    Decided here, before the file is imported, so a shard pays collection for
    its own modules only: importing all of them is two minutes of a CI runner.
    Round-robin over the sorted list, so a slow family whose files sort together
    (the ppt engine's) is spread over the shards rather than handed to one.
    Answers True or None, never False: the hook is firstresult, and False would
    stop pytest's own implementation, which is where --ignore and collect_ignore
    are honoured.
    """
    if _SHARD is None or collection_path.suffix != ".py":
        return None
    python_files = tuple(config.getini("python_files"))
    if not any(fnmatch.fnmatch(collection_path.name, pattern) for pattern in python_files):
        return None
    index = _test_file_index(config.rootpath / "tests", python_files, tuple(config.getini("norecursedirs"))).get(
        collection_path
    )
    if index is None:
        return None
    k, n = _SHARD
    return True if index % n != k - 1 else None


def _queued_ns(stat: Path) -> int | None:
    """Nanoseconds the thread behind a schedstat file spent queued for a CPU; None where the kernel does not say.

    The second field of ``schedstat``, which Linux keeps under
    ``CONFIG_SCHED_INFO`` (on in the distribution kernels). A sleeping thread
    is not on a run queue, so a test that waits on purpose accrues none of it.
    """
    try:
        return int(stat.read_text().split()[1])
    except (OSError, IndexError, ValueError):
        return None


def _thread_queues() -> dict[str, int]:
    """Per live thread of this process, nanoseconds spent queued for a CPU.

    Every thread rather than the one running the test, because the work a test
    waits on is often done on another: a catalogue read handed to
    ``asyncio.to_thread`` queues for a CPU on that thread while the test's own
    thread sleeps.
    """
    queues = {}
    for stat in _TASKS.glob("*/schedstat"):
        queued = _queued_ns(stat)
        if queued is not None:
            queues[stat.parent.name] = queued
    return queues


#: (thread id, nanoseconds queued) of every thread that has ended, in the order
#: they ended. A thread's account leaves ``/proc`` with it, and the threads that
#: do a test's work often end inside the test: the event loop a test is given
#: is closed at its end and takes its executor threads with it. So each thread
#: writes its own last line here on the way out.
_ended: list[tuple[str, int]] = []
_ended_lock = threading.Lock()


def _remember_the_ending_thread() -> None:
    queued = _queued_ns(_THREAD_SELF)
    if queued is None:
        return
    with _ended_lock:
        _ended.append((str(threading.get_native_id()), queued))


def _bootstrap_inner_then_remember(self: threading.Thread) -> None:
    try:
        _bootstrap_inner(self)
    finally:
        _remember_the_ending_thread()


# Every thread passes through ``_bootstrap_inner`` whether or not it overrides
# ``run``; the guard keeps a second import of this module from wrapping twice.
if not getattr(threading.Thread._bootstrap_inner, "_raven_remembers", False):
    _bootstrap_inner = threading.Thread._bootstrap_inner
    _bootstrap_inner_then_remember._raven_remembers = True  # type: ignore[attr-defined]
    threading.Thread._bootstrap_inner = _bootstrap_inner_then_remember  # type: ignore[method-assign]


def _clocks() -> _Clocks:
    spent = os.times()
    cpu = spent.user + spent.system + spent.children_user + spent.children_system
    return _Clocks(time.perf_counter(), cpu, _thread_queues(), len(_ended))


def _spent(started: _Clocks, now: _Clocks) -> tuple[float, float, float]:
    """Wall clock, idle and run-queue wait between two readings.

    Idle is the wall clock minus every CPU second spent on the test's behalf
    minus the time its threads spent queued for a CPU. Wall clock minus CPU
    alone cannot tell a sleep from a wait for a CPU, and on a runner carrying
    four workers, the controller and coverage that wait reached four seconds
    inside one long test, failing green shards on whichever test was executing
    when contention peaked.

    ``os.times`` counts the CPU of every thread, ended ones included, and of
    the children this process has reaped; POSIX makes that recursive, so a
    subprocess doing real work -- a LibreOffice conversion, a browser, eight
    spawned workers -- lands on the account of the test that waited for it.
    The queue time is the scheduler's, per thread: the live ones as read now,
    the ones that ended inside the window as they wrote it on the way out,
    each less what it had already accrued at the start. Readings are taken
    one window at a time, so what a window consumed of the ended list is
    dropped here.
    """
    wall = now.wall - started.wall
    cpu = now.cpu_s - started.cpu_s
    with _ended_lock:
        ended = _ended[started.ended : now.ended]
        del _ended[: now.ended]
    queued = 0
    for tid, waited in (*now.queues.items(), *ended):
        queued += waited - started.queues.get(tid, 0)
    queued_s = max(0.0, queued / 1e9)
    return wall, wall - cpu - queued_s, queued_s


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    """Let a checkpoint warm-up the test started finish before its fixtures go.

    A turn stages its working directory into the shadow repo on a thread of its
    own (``CheckpointService.warm``), and a fixture removing that directory
    under a git still writing into it fails the cleanup. Ahead of the fixture
    finalizers, which run in the default teardown after this one.
    """
    for thread in threading.enumerate():
        if thread.name == "raven-stage":
            thread.join(30)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    item.stash[_CLOCKS] = _clocks()
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    """Write the test's idle time onto its teardown report.

    Idle is the wall clock of setup, call and teardown minus the CPU anyone
    spent on the test in that window, minus the time its threads spent queued
    for a CPU (:func:`_spent`). It is what the ceiling judges, rather than
    wall clock, because the class it guards against is a test waiting: on a
    production backoff, on a timeout it arranged, on a process that answers
    nothing. A wait costs the same seconds on every machine, where work costs
    two seconds on a laptop and seven on a CI runner and is not the problem,
    and neither is a busy runner making the process wait its turn. The report
    carries the numbers so the xdist controller, which sees only reports, can
    judge them.
    """
    outcome = yield
    if call.when != "teardown":
        return
    started = item.stash.get(_CLOCKS, None)
    if started is None:
        return
    wall, idle, queued = _spent(started, _clocks())
    report = outcome.get_result()
    report.user_properties.append((_IDLE_PROPERTY, idle))
    report.user_properties.append((_WALL_PROPERTY, wall))
    report.user_properties.append((_QUEUED_PROPERTY, queued))


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Hold every unmarked test to the idle ceiling.

    The suite's slow tail was production backoff waited out by tests with error
    stubs, and nothing failed when one more was added. A test that waits for a
    reason it can name carries ``slow`` or ``production_timing``.
    """
    if _IDLE_CEILING_S <= 0 or report.when != "teardown":
        return
    clocks = dict(report.user_properties)
    idle = clocks.get(_IDLE_PROPERTY)
    if idle is None or idle <= _IDLE_CEILING_S:
        return
    if any(marker in report.keywords for marker in _IDLE_EXEMPT_MARKERS):
        return
    _idle_hits.append((float(idle), float(clocks[_WALL_PROPERTY]), float(clocks[_QUEUED_PROPERTY]), report.nodeid))


def pytest_terminal_summary(terminalreporter, exitstatus: int, config: pytest.Config) -> None:
    if not _idle_hits:
        return
    strict = config.getoption("--idle-ceiling-strict")
    verdict = "failing the session" if strict else "warning only; --idle-ceiling-strict fails it"
    terminalreporter.write_sep(
        "=",
        f"{len(_idle_hits)} unmarked test(s) waited more than {_IDLE_CEILING_S:g}s "
        f"(wall clock minus CPU and run-queue wait) ({verdict})",
    )
    for idle, wall, queued, nodeid in sorted(_idle_hits, reverse=True)[:50]:
        terminalreporter.write_line(f"{idle:7.2f}s idle of {wall:6.2f}s ({queued:.2f}s queued)  {nodeid}")
    terminalreporter.write_line("mark it slow or production_timing with the reason, or take the wait out of the test")


def pytest_unconfigure(config: pytest.Config) -> None:
    """On CI, hard-exit past interpreter finalization once the run is over.

    A fully green run still exited 139 on Linux: the suite finalizes with
    native state live (asyncio subprocess transports collected during GC),
    and Py_FinalizeEx segfaults on it, masking the recorded status. The
    helper lives in ``tests/_hard_exit.py``; nothing under ``raven/`` needs it.

    Local runs keep normal semantics so nothing masks an exit-time error, and
    the recorded status is preserved either way -- a failing run still exits
    non-zero.
    """
    import os

    if not os.environ.get("CI"):
        return

    from tests._hard_exit import flush_and_hard_exit

    flush_and_hard_exit(int(getattr(config, "_raven_exitstatus", 0)))


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Stash the real exit status so pytest_unconfigure can preserve it.

    The idle verdict is applied here, on the controller only: an xdist
    worker's exit status is not the run's, and the hits it saw were forwarded.
    """
    if (
        _idle_hits
        and exitstatus == 0
        and session.config.getoption("--idle-ceiling-strict")
        and not hasattr(session.config, "workerinput")
    ):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        exitstatus = int(session.exitstatus)
    session.config._raven_exitstatus = int(exitstatus)  # type: ignore[attr-defined]


@contextlib.contextmanager
def stopping_skill_watchers() -> Iterator[None]:
    """Stop every SKILL.md watcher started inside the block.

    ``LocalSkillCatalog`` starts one unless the caller passes
    ``start_watcher=False``, and the daemon thread it starts holds a strong
    reference back to the catalog through the ``on_change`` bound method -- so
    nothing collects it when the test that built it returns. The catalog says as
    much in its own comment, and every short-lived *production* consumer already
    passes the flag; a test is a short-lived consumer that never did.

    Tracking rather than suppressing: the watcher still starts, so a test that
    asserts on watcher behaviour keeps working and a production path that
    regresses into starting one is still visible. Only the cleanup is added.
    """
    from raven.memory_engine.skill_local.watcher import SkillFileWatcher

    started: list[SkillFileWatcher] = []
    real_start = SkillFileWatcher.start

    def _tracking_start(self: SkillFileWatcher) -> bool:
        ok = real_start(self)
        if ok:
            started.append(self)
        return ok

    SkillFileWatcher.start = _tracking_start  # type: ignore[method-assign]
    try:
        yield
    finally:
        SkillFileWatcher.start = real_start  # type: ignore[method-assign]
        for watcher in started:
            watcher.stop()


@pytest.fixture(autouse=True)
def _no_leaked_skill_watchers() -> Iterator[None]:
    """Keep watcher threads from accumulating across the session.

    Left alone this is not a slow leak: six of the catalog-building test files
    finish with 81 live watcher threads between them, and a full xdist worker
    carried hundreds, each holding its own inotify handles.
    """
    with stopping_skill_watchers():
        yield


@pytest.fixture(autouse=True)
def _forget_learned_reply_headroom() -> Iterator[None]:
    """The reply headroom a refusal teaches is process state, keyed by model id:
    a test whose provider refuses one prompt would otherwise move the trigger
    of every later test on the same stub model."""
    from raven.context_engine import headroom

    headroom.reset()
    yield
    headroom.reset()


@pytest.fixture(autouse=True)
def no_discovered_products(monkeypatch):
    """Pin agent-table discovery off, so the suite sees the same table everywhere.

    ``AgentRegistry.apply`` discovers rows from the ``agents/`` product tree, and
    the suite runs inside a checkout that has one. Left alone, every table
    assertion would depend on machine state a test never set: five extra rows,
    each enabled or not according to which engine wheels that developer has
    installed. A test that wants the discovered rows patches ``agents_root``
    itself to a tree it built.
    """
    monkeypatch.setattr("raven.agent.subagent.vendored_agents.agents_root", lambda: None)


@pytest.fixture(autouse=True)
def _mirasim_roster(monkeypatch):
    """Pin Mira's agent roster to a deterministic snapshot for the suite.

    The production roster is read from the running Mira host, which a test
    machine may or may not have. Seeding a fresh snapshot keeps the suite off
    that host and keeps the preset table stable across machines.
    """
    from raven.agent.subagent import mirasim_presets as mp

    agents = tuple(
        mp.MiraAgent(id=agent_id, label=label, installed=True)
        for agent_id, label in (
            ("claude", "Claude Code"),
            ("codex", "Codex"),
            ("kimi", "Kimi Code"),
            ("antigravity", "Antigravity"),
            ("qwen", "Qwen Code"),
            ("grok", "Grok Build"),
            ("dsh", "DSH"),
            ("pi", "Pi"),
            ("zcode", "ZCode CLI"),
        )
    )
    now = time.monotonic()
    monkeypatch.setattr(mp, "_SNAPSHOT", agents)
    monkeypatch.setattr(mp, "_SNAPSHOT_AT", now)
    monkeypatch.setattr(mp, "_ATTEMPT_AT", now)
    monkeypatch.setattr(mp, "_REFRESH_THREAD", None)
    yield


@pytest.fixture(autouse=True, scope="session")
def _console_socket_registered():
    """Register the real CLI into the rpc console socket, once per worker.

    Production hosts register at assembly (the surfaces law forbids rpc from
    importing the cli, so the table arrives by registration); the suite
    registers the same way so method-level tests keep driving dispatch and
    the catalog as a hosted console. Tests that pin the UNregistered
    behaviour call ``cli_socket.reset()`` and re-register in their own
    cleanup.
    """
    from raven.cli._console_feature import register_console_feature

    register_console_feature()
    yield


@pytest.fixture(autouse=True)
def _no_configured_vision_model(monkeypatch):
    """No test reaches a real vision endpoint by default.

    The parsers resolve the configured ``vision`` pin when they are handed no
    model -- which is right in production and a trap here: a developer who has
    configured one, on the machine the suite runs on, pays for a describe call
    every time a test parses a picture, a figure or a page with no text layer.
    It happened: a PDF fixture short enough to read as scanned sent its page to
    a live model, and the test failed on the answer.

    A test that wants the path passes its own stub, which is what every test
    here does. One that wants to prove the unconfigured behaviour gets it for
    free.
    """
    monkeypatch.setattr("raven.knowledge._vision.load_vision_model", lambda: None)


@pytest.fixture(autouse=True)
def _no_declared_surface_families():
    """Start every test with no command family declared.

    ``set_surface_approval_families`` writes a ContextVar so a surface's
    declaration reaches every tool built under it, sub-agents included. The
    runtime declares the seven families before it builds its loop, and the
    suite calls ``build_runtime`` from many files; pytest runs its tests in one
    context per worker, so a declaration made in one test stays for the next,
    and "the default policy declares no family" turns red in whichever test
    happens to follow. Reset here, in the test's own context, and put back.
    """
    from raven.permissions import shell_policy

    token = shell_policy._SURFACE_FAMILIES.set(())
    yield
    shell_policy._SURFACE_FAMILIES.reset(token)


@pytest.fixture(autouse=True)
def _restore_i18n_language():
    """Undo any ``raven.i18n.set_language`` left over from a prior test.

    The reply language is a module-level global only the CLI seeds at startup
    and the console's live switch now mutates in-process. Once one test flips
    it -- directly or through any path that applies a config -- every later
    test on that xdist worker renders the other language's templates, and
    which tests share a worker moves whenever the suite grows.
    """
    from raven import i18n

    before = i18n.current_language()
    yield
    i18n.set_language(before)


@pytest.fixture(autouse=True)
def _restore_loguru_enabled_state():
    """Undo any ``loguru.logger.disable("raven")`` left over from a
    prior test.

    ``raven/cli/agent_commands.py`` toggles ``logger.disable("raven")``
    based on a ``--no-logs`` flag. The disable is process-global on
    loguru's singleton logger, so once a CliRunner-based test exercises
    that branch the flag persists for the rest of the pytest session,
    silently dropping every ``raven.*`` log emission and breaking
    any later test that asserts on loguru output via a sink.
    """
    from loguru import logger

    yield
    logger.enable("raven")


@pytest.fixture(autouse=True)
def _no_real_raven_home(tmp_path, monkeypatch):
    """Keep the suite out of the config file of whoever is running it.

    ``get_config_path()`` answers ``RAVEN_HOME/config.json``, and anything reading
    it at test time therefore reads a real person's preferences. The tool array is
    assembled through one of those reads (``LiveConfig``, so an off switch takes
    effect on the next turn rather than the next restart), which makes the
    developer who has actually used that switch the one whose suite fails: a home
    config carrying ``tools.disabledTools: ["web_search"]`` reds tests in
    ``test_tool_capabilities.py`` and nothing in the failure points at the cause.

    ``_current_config_path`` is reset alongside it because it wins over both and
    is module-global: one test calling ``set_config_path`` otherwise aims every
    later test in the process at that path.

    The knob is ``HOME`` because it is the only one every test that isolates the
    home itself can still beat, and this fixture must lose to all of them. Tests
    do it two ways -- ``monkeypatch.setattr(Path, "home", ...)`` and
    ``monkeypatch.setenv("HOME", ...)`` -- and the precedence runs
    ``RAVEN_HOME`` > ``Path.home`` > ``HOME``. Setting ``RAVEN_HOME`` here beats
    both camps (measured: 17 unrelated failures), patching ``Path.home`` beats the
    ``setenv`` camp (measured: 3), and setting ``HOME`` beats neither: an attribute
    patch shadows it, and a later ``setenv`` replaces it.

    ``USERPROFILE`` is set beside it, through :func:`tests._home.point_home`: on
    Windows ``os.path.expanduser`` and ``Path.home`` read that one and ignore
    ``HOME`` (``ntpath``), so a test that brings no home of its own -- the ssh
    alias tests that take only ``store`` and ``reached`` -- otherwise writes its
    ``Host`` block into the ``~/.ssh/config`` of whoever runs the suite on Windows.
    It loses the same way ``HOME`` does; a test that wants ``~`` moved on every
    platform moves both, through the same helper.
    """

    # Outside ``tmp_path`` rather than under it, and fresh per test. Tests use
    # ``tmp_path`` as a workspace root and enumerate it, so a directory this
    # fixture leaves in there shows up in their assertions; and a session-shared
    # home would let one test read the config another one wrote. A sibling of
    # ``tmp_path`` rather than a second numbered directory: pytest picks the next
    # number by scanning the whole base temp dir, and with 22k tests that scan
    # cost 44 s per worker for the numbered dirs this fixture alone created.
    from tests._home import point_home

    home = tmp_path.with_name(f"{tmp_path.name}-home")
    home.mkdir()
    point_home(monkeypatch, home)
    # The suite's baseline permission mode is full access -- the behaviour the
    # whole suite was written against before the gate existed, and what a test
    # about streaming or diffs should keep seeing. The product default is ask;
    # tests about the gate itself write their own permissions node (LiveConfig
    # re-reads on byte change, so overwriting this file mid-test takes effect
    # on the next tool call).
    raven_home = home / ".raven"
    raven_home.mkdir()
    # The Skill Hub source defaults on and its URL defaults to the shared
    # marketplace, so a default config would make every turn assembly call out
    # to it. The suite opts out here; a test about the Hub constructs its own
    # client with a stub transport, as ``test_skill_hub_source.py`` does.
    (raven_home / "config.json").write_text(
        '{"permissions": {"mode": "full"}, "skillForge": {"router": {"hub": {"enabled": false}}}}'
    )
    # Unset rather than set: ``RAVEN_HOME`` outranks everything above, so a
    # developer who exports it hands their own directory to every test that
    # isolates the home some other way. Deleting it is the one move that closes
    # that without overriding anybody -- a test that wants the variable sets it
    # itself, which lands after this.
    monkeypatch.delenv("RAVEN_HOME", raising=False)
    monkeypatch.setattr("raven.home._current_config_path", None)
    yield


@pytest.fixture(autouse=True)
def _no_production_waits(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Collapse the production retry and grace ladders to a millisecond for the suite.

    A stub that answers every call with an error drives the code under test
    into its backoff, and the backoff is tuned for a real outage: the loop's
    LLM-error ladder is 105 s, the provider's 7 s per model, an empty reply's
    resend backs off 5 to 60 s, a memory store retries for 52 s, a subagent
    steer waits 3 s for a hook, an ACP cancel is given 5 s to settle, the
    gateway holds delivery 2 s at teardown. One checkpoint test slept 133 s
    that way and proved nothing by it.

    The lengths stay. ``len(ladder)`` is how both retry ladders count their
    attempts, so an empty tuple would change behaviour rather than speed; the
    seconds collapse to a millisecond. Not to zero: the store pipeline waits
    its backoff out with ``wait_for(stopping.wait(), timeout=delay)``, and a
    zero timeout cancels that wait before it runs, so the stop it listens for
    could never be heard. The steer grace keeps one poll's worth so the loop
    body it guards stays exercised. A test that proves a timing property, or
    asserts a default's value, opts out with ``@pytest.mark.production_timing``
    and sets what it needs itself.
    """
    if request.node.get_closest_marker("production_timing"):
        return
    from raven.acp_client import client as acp_client
    from raven.agent.loop import recovery
    from raven.agent.subagent import manager
    from raven.config import schema
    from raven.gateway import spine
    from raven.memory_engine import store_pipeline
    from raven.providers.base import LLMProvider

    def shortened(delays):
        return tuple(0.001 for _ in delays)

    monkeypatch.setattr(LLMProvider, "_CHAT_RETRY_DELAYS", shortened(LLMProvider._CHAT_RETRY_DELAYS))
    monkeypatch.setattr(schema, "LLM_ERROR_RETRY_DELAYS_DEFAULT", shortened(schema.LLM_ERROR_RETRY_DELAYS_DEFAULT))
    monkeypatch.setattr(recovery, "EMPTY_RETRY_BASE_DELAY_S", 0.001)
    monkeypatch.setattr(recovery, "EMPTY_RETRY_MAX_DELAY_S", 0.001)
    monkeypatch.setattr(store_pipeline, "BACKOFF_S", shortened(store_pipeline.BACKOFF_S))
    monkeypatch.setattr(manager, "_STEER_HOOK_GRACE_S", 0.05)
    monkeypatch.setattr(acp_client, "_CANCEL_SETTLE_S", 0.05)
    monkeypatch.setattr(spine, "_DELIVERY_GRACE", 0.05)


@pytest.fixture(autouse=True)
def _no_update_check(tmp_path, monkeypatch):
    """Keep the startup update check off the network and off the real disk.

    ``raven tui`` fires ``maybe_refresh_async()`` and ``session.create`` reads
    the cache, so any test reaching either path would otherwise fetch the
    GitHub releases API and write ``<cache dir>/update_check.json`` under the
    real home. Redirecting the cache dir alone still leaves an empty cache,
    which is exactly the state that spawns the fetch -- so opt out by env for
    the whole suite. Tests that exercise the notice clear the variable.
    """
    from raven.updates import update_notice

    monkeypatch.setenv(update_notice._OPT_OUT_ENV, "1")
    monkeypatch.setattr(update_notice, "_cache_path", lambda: tmp_path / "update_check.json")
    yield


@pytest.fixture(autouse=True)
def _no_real_oauth_credentials(tmp_path, monkeypatch):
    """Point every OAuth credential lookup at a temp dir for the whole suite.

    ``import_litellm`` publishes these variables so LiteLLM's drivers and raven
    agree on one location, and they outlive the test that triggered the import:
    a later test that fakes the home directory still reads whatever the first one
    resolved. On a developer machine that is a real signed-in credential, which
    makes providers report themselves configured, sends the Codex catalog lookup
    to the network, and puts a real credential file in reach of a test that
    deletes one. All four families are covered, not only the two LiteLLM reads by
    variable: the other two derive their path from the home directory, which a
    test may or may not have faked. Tests that exercise a credential set these
    themselves.
    """
    for name in ("CHATGPT_TOKEN_DIR", "CHATGPT_AUTH_FILE", "GITHUB_COPILOT_TOKEN_DIR", "MINIMAX_OAUTH_TOKEN_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "oauth" / "chatgpt"))
    monkeypatch.setenv("GITHUB_COPILOT_TOKEN_DIR", str(tmp_path / "oauth" / "github_copilot"))
    monkeypatch.setenv("MINIMAX_OAUTH_TOKEN_DIR", str(tmp_path / "oauth"))
    yield


@pytest.fixture(autouse=True)
def _isolate_tracing_state_dir(tmp_path, monkeypatch):
    """Keep span emission off the real ``~/.raven/traces`` for the whole suite.

    Tracing is on by default and ``trace.span()`` calls are embedded in library
    code (agent loop, subagents, TUI RPC), so any test exercising those paths
    emits spans with fabricated session keys (``session-a``, ``weixin:c``, ...)
    into the real trace store — they then surface as phantom sessions in
    ``raven trajectory``. Redirect only the directory, not the enabled switch,
    so the suite keeps exercising the real emission path with zero behavior
    change; leaks land in tmp instead.

    ``raven.tracing.spans._store`` is a lazy module-level singleton pinned to
    the directory resolved at first emit, so it must be reset around each test
    or it keeps pointing at whichever directory was active when some earlier
    test (or the real environment) first emitted. Tests that need their own
    directory keep working: their ``monkeypatch.setenv`` runs after this
    fixture and wins, and they already reset ``_store`` themselves.
    """
    from raven.tracing import spans as _spans

    monkeypatch.setenv("RAVEN_TRACING_DIR", str(tmp_path / "traces"))
    _spans._store = None
    yield
    _spans._store = None


@pytest.fixture(autouse=True)
def _no_leaked_usage_sink():
    """Clear the provider seam's usage sink around each test.

    ``install_from_config`` hands its registry to ``raven.providers.usage_record``
    process-wide, so a test that assembles a runtime would leave every later
    test's provider calls reporting to a tracker built under that test's
    temporary home. Tests that want the seam install their own sink.
    """
    from raven.providers import usage_record

    usage_record.install(None)
    yield
    usage_record.install(None)


@pytest.fixture(autouse=True)
def _no_openrouter_network(tmp_path):
    """Keep the OpenRouter catalog fetch off the network and off the real disk.

    The cross-provider pricing/context fallback fetches OpenRouter's /models for
    any LiteLLM-miss model, so an un-mocked test would hit the network. Default
    to an empty catalog; tests that exercise the catalog restore the real fetch
    and mock the transport. The disk cache path is also redirected to a temp
    file so the real ~/.raven/cache/ is never read or written.
    """
    from raven.providers import model_catalog_cache, rates

    original_fetch = rates._fetch_openrouter_models
    original_path = model_catalog_cache._CACHE_PATH
    rates._fetch_openrouter_models = lambda: {}
    model_catalog_cache._CACHE_PATH = tmp_path / "model-catalog.json"
    try:
        yield
    finally:
        rates._fetch_openrouter_models = original_fetch
        model_catalog_cache._CACHE_PATH = original_path
        rates.reset_openrouter_cache()


@pytest.fixture(autouse=True)
def _no_codex_version_network(monkeypatch):
    """Keep the Codex release lookup off npm.

    Every Codex turn asks which CLI release to name, so an un-mocked test of the
    provider would reach registry.npmjs.org and send whatever was published that
    morning. Unreachable by default, which answers the bundled fallback; tests
    of the lookup put back the real fetch and mock the transport.
    """
    from raven.providers import codex_client_version

    def offline(*, timeout: float) -> object:
        raise OSError("npm is not reached in tests")

    codex_client_version.reset_cache()
    monkeypatch.setattr(codex_client_version, "_fetch_latest", offline)
    yield
    codex_client_version.reset_cache()


@pytest.fixture(autouse=True)
def _no_mirror_fallback(monkeypatch):
    """Keep the mirror fallback, and the probes it makes, off the network.

    Every launch of a uvx or npx agent or MCP server, every bridge build, and
    the upgrade helper's uv first ask whether the default registry answers, so an
    un-mocked test would reach registry.npmjs.org or pypi.org and wait on
    whatever the runner's network does. Opted out by env for the whole suite,
    which is the launch each test was written against; tests that exercise a
    fallback clear the variable.
    """
    from raven.utils import mirrors

    monkeypatch.setenv(mirrors.OPT_OUT_ENV, "1")
    yield


@pytest.fixture(autouse=True)
def _no_provider_probe(monkeypatch):
    """Keep the credential probe's socket off the network, and only the socket.

    `model.options` asks every configured provider for `/v1/models` to learn
    what it serves, and a test that writes an address gets a real connection
    attempt to it. On a developer's machine an unroutable address is refused in
    milliseconds; on a CI runner the packets go nowhere and it waits out the
    two-second timeout instead -- twice per call of the picker, which is how
    `[ovms]`, whose address is `10.0.0.5:8080`, came to wait nearly four
    seconds for something it was never going to reach.

    Fenced at `_probe_models_endpoint`, the one place every HTTP probe opens its
    client, rather than at `test_provider`: the vocabulary a caller reads back
    -- `unknown_provider`, `not_configured`, `no_probe_endpoint` -- is decided
    above this line, and a test asking which of those a section earns is asking
    about that code, not about the network. A probe that hands in its own
    `transport` is mounting a fake server on purpose, and that is the injection
    point the function documents, so those go through untouched.
    """
    from raven.config import update_providers

    real = update_providers._probe_models_endpoint

    def unreachable(url, headers, *, timeout_s, transport=None, extras=(), verify=True):
        if transport is not None:
            return real(url, headers, timeout_s=timeout_s, transport=transport, extras=extras)
        return {
            "ok": False,
            "status": "network_error",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": "no probe in tests",
        }

    monkeypatch.setattr(update_providers, "_probe_models_endpoint", unreachable)
    yield


@pytest.fixture(autouse=True)
def real_probe_embedding_dimensions(monkeypatch):
    """Keep the embedding pin's width probe off the network.

    `set_embedding_endpoint` asks the provider how wide the model's vectors are
    before it stores the pair -- one real request per write. A test that pins an
    embedding is almost never asking about that width, so here every model
    answers with the width the index wants. A case about the refusal patches
    `probe_embedding_dimensions` itself; a case about the probe takes this
    fixture by name and gets the real one back.
    """
    from raven.config import update

    real = update.probe_embedding_dimensions
    monkeypatch.setattr(
        update, "probe_embedding_dimensions", lambda url, headers, model: update.REQUIRED_EMBEDDING_DIMENSIONS
    )
    return real


@pytest.fixture(autouse=True)
def real_running_everos_version(monkeypatch):
    """Keep the version comparison in ``ensure_everos_server`` off the network.

    Whether the server answering on the configured port runs the everos this
    raven installs is read from its ``/health``. A test that stubs the liveness
    probe to "healthy" has no server there, and on a developer's machine the
    real one on 18791 may be a version behind, which would turn an adopt into a
    restart. Here the running server always matches. The cases about a
    mismatch patch the two readers themselves; the cases about the reader take
    this fixture by name and get the real one back.
    """
    from raven_everos import server as everos_server

    real = everos_server.running_everos_version
    monkeypatch.setattr(everos_server, "running_everos_version", lambda _url: everos_server.installed_everos_version())
    return real


@pytest.fixture(autouse=True)
def _no_huggingface_lookup(monkeypatch):
    """Keep LiteLLM's context-window lookup off huggingface.co.

    `rates._try_litellm_context_window` asks `litellm.get_model_info`, and for a
    model whose row carries no window LiteLLM fetches
    `huggingface.co/<model>/raw/main/config.json` to read `max_position_embeddings`.
    It is one request per process, cached afterwards, which is why it lands on
    whichever test in a worker happens to ask first -- a different name on every
    run, each charged one to four seconds of waiting it did not cause.

    The sibling above keeps raven's own catalogue fetch off the wire for the same
    reason; this one was missed because the request is made inside LiteLLM rather
    than here. `None` is the answer that function already gives when the fetch
    fails, so nothing downstream sees a shape it does not handle.
    """
    from litellm import utils as litellm_utils

    monkeypatch.setattr(litellm_utils, "_get_max_position_embeddings", lambda model_name: None)
    yield


@pytest.fixture(autouse=True)
def _no_ollama_model_info(monkeypatch):
    """Keep the same lookup off the local Ollama daemon.

    The third branch of `litellm.get_model_info` that leaves the process, and
    the last one the picker reaches. A model the catalogue does not carry and
    whose provider is `ollama` is not answered from the table at all: LiteLLM
    POSTs `{api_base}/api/show` to ask the daemon itself, defaulting to
    `localhost:11434`. Opening the model picker asks once per model, so a single
    `model.options` makes a handful of them and a test module full of picker
    tests makes a hundred.

    Nothing listens on that port under test, and a refused connection is
    cheap -- on a developer's machine. A CI runner with no IPv6 route spends
    tens of milliseconds per attempt on the `::1` address `localhost` also
    resolves to, and a hundred of those is the 3.5s of idle that failed shard
    1/4. LiteLLM already catches the failure and answers with a zeroed row, so
    that is what this hands back, minus the wait.
    """
    from litellm.llms.ollama.common_utils import OllamaModelInfo
    from litellm.types.utils import ModelInfoBase

    def unreachable(self, model: str, api_base: str | None = None, api_key: str | None = None) -> ModelInfoBase:
        if model.startswith(("ollama/", "ollama_chat/")):
            model = model.split("/", 1)[1]
        return ModelInfoBase(
            key=model,
            litellm_provider="ollama",
            mode="chat",
            input_cost_per_token=0.0,
            output_cost_per_token=0.0,
            max_tokens=None,
            max_input_tokens=None,
            max_output_tokens=None,
        )

    monkeypatch.setattr(OllamaModelInfo, "get_model_info", unreachable)
    monkeypatch.setattr(OllamaModelInfo, "look_up_model_info", unreachable, raising=False)
    yield


@pytest.fixture(autouse=True)
def _no_real_acp_journal(tmp_path, monkeypatch):
    """Keep ACP wire journals out of the real home.

    Every pooled connection opens one (``raven/acp_client/journal.py``), so any
    test that launches a stub server would otherwise write the whole exchange --
    the prompt, every tool result, every stderr line -- under the developer's
    ``~/.raven/traces``, and leave it there after the run.
    """
    from raven.acp_client import journal

    monkeypatch.setattr(journal, "journal_root", lambda: tmp_path / "acp-frames")
    yield


@pytest.fixture(autouse=True)
def _no_real_browser(monkeypatch):
    """Keep the browser opener off the desktop of whoever runs the suite.

    ``web`` and ``serve`` finish by opening the page they just brought up, so a
    test that drives either one without stubbing the opener launches real tabs
    on the machine running pytest -- pointed at a port nothing is listening on,
    since the port under test is a fixture's invention. Raising here turns that
    into a failure of the test that forgot to stub it, instead of a green run
    that hijacks the screen.
    """
    import webbrowser

    def _refuse(url, *_args, **_kwargs):
        raise AssertionError(f"a test opened a real browser at {url}; stub the opener instead")

    for name in ("open", "open_new", "open_new_tab"):
        monkeypatch.setattr(webbrowser, name, _refuse)


@pytest.fixture(autouse=True)
def _unbind_the_acp_turn() -> Iterator[None]:
    """Put the ACP turn's ContextVars back where the test found them.

    ``start_ask_turn`` binds an asker and an autofill for one turn. Called from
    a *sync* test the write lands in the context every later test in the same
    xdist worker inherits, so a neighbouring file asserting the unbound default
    reads the previous file's asker instead. Here rather than in the one file
    that noticed, because the next file to bind one from a sync test would
    reintroduce the leak.

    Restored through the tokens rather than by writing the defaults back: a
    token also carries "this var was never set", which no assignment can
    express.
    """
    from raven.acp_client import asker

    turn_token = asker._TURN.set(asker._TURN.get())
    autofill_token = asker._AUTOFILL.set(asker._AUTOFILL.get())
    try:
        yield
    finally:
        asker._TURN.reset(turn_token)
        asker._AUTOFILL.reset(autofill_token)


@pytest.fixture(autouse=True)
def _unbind_the_permission_turn() -> Iterator[None]:
    """Put the permission turn's ContextVars back where the test found them.

    The same leak as ``_unbind_the_acp_turn``, one module over: a sync test
    that calls ``start_permission_turn`` binds a ``PermissionTurn`` into the
    context every later test in the worker inherits. Later async tests then
    append to that one shared object -- an unanswered ACP question among
    them -- and a turn test further down files it as the last message of its
    own request.
    """
    from raven.permissions import turn

    turn_token = turn._TURN.set(turn._TURN.get())
    call_token = turn._TOOL_CALL_ID.set(turn._TOOL_CALL_ID.get())
    try:
        yield
    finally:
        turn._TURN.reset(turn_token)
        turn._TOOL_CALL_ID.reset(call_token)


@pytest.fixture(autouse=True)
def _no_leaked_everos_binding() -> Iterator[None]:
    """Put the EverOS role binding back where the test found it.

    ``bind_roles_here`` writes the four roles into ``os.environ`` directly,
    records them in ``raven_everos.config._BOUND_HERE`` and publishes that
    record as ``RAVEN_EVEROS_BOUND``; ``monkeypatch`` undoes none of it. It is
    reached by ``EverosBackend.start()`` and by every runtime assembled with
    the memory plugin on -- the launcher, eval-hook, plugin-tool and remote
    file-tool tests among them, fourteen files in one measured run
    (2026-10-15) -- so one test's binding was the next test's environment.
    Which test paid depended on how the suite was dealt into shards: a
    settings test reading a saved endpoint was told the environment outranks
    it (``role_is_env_managed``) and refused the write, in one shard and not
    in another. Tests that assert on the binding read it inside their own
    run; ``tests/_everos_env.py`` says what goes back, and why the set is put
    back as the object the test began with rather than whichever object the
    attribute holds at teardown.
    """
    from tests._everos_env import confined_everos_binding

    with confined_everos_binding():
        yield


def wired_kwarg(kwargs: dict, name: str):
    """Resolve a wiring value from captured AgentLoop kwargs, bundle-aware.

    Entrances pass grouped bundles now; a test that asserts one wire reads it
    through the bundle the field lives in, or straight off the dict for the
    top-level keywords.
    """
    if name in kwargs:
        return kwargs[name]
    from raven.agent.loop.bundles import FIELD_OWNER

    owner = FIELD_OWNER.get(name)
    bundle = kwargs.get(owner) if owner else None
    return getattr(bundle, name, None) if bundle is not None else None


def make_channel_config(channel: str, **overrides):
    """A dispensed channel config for adapter tests: declared defaults, with
    ``overrides`` split between socket fields and cargo (cargo overrides run
    through the admission door, so an invalid test value bites here too)."""
    from raven.channels.registry import discover_specs
    from raven.config.admission import DispensedSlice, admit_slice
    from raven.config.schema import ChannelSocket

    schema = discover_specs()[channel].config_schema or {}
    socket_keys = {"enabled", "allow_from", "workspace"}
    socket = ChannelSocket(**{k: v for k, v in overrides.items() if k in socket_keys})
    cargo = admit_slice(
        schema,
        {k: v for k, v in overrides.items() if k not in socket_keys},
        plugin_id=f"test:{channel}",
    )
    for key, decl in schema.items():
        if key not in cargo and isinstance(decl.get("fields"), dict):
            cargo[key] = admit_slice(decl["fields"], {}, plugin_id=f"test:{channel}.{key}")
    return DispensedSlice(socket, cargo)


def with_channel_fields(view, **overrides):
    """A copy of a dispensed channel config with fields overridden -- the
    test-side mutation path now that the production view is frozen."""
    from raven.config.admission import DispensedSlice

    cargo = dict(object.__getattribute__(view, "_cargo"))
    section = object.__getattribute__(view, "_section")
    socket_keys = {"enabled", "allow_from", "workspace"}
    socket_over = {k: v for k, v in overrides.items() if k in socket_keys}
    if socket_over:
        section = section.model_copy(update=socket_over)
    cargo.update({k: v for k, v in overrides.items() if k not in socket_keys})
    return DispensedSlice(section, cargo)


@pytest.fixture
def supported_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """This computer offers a machine the password login, whatever host the test runs on.

    For a test of the password flow rather than of the host. A machine
    registered with a password is reached through OpenSSH's askpass hook
    (``raven.ops.transport.ssh_env``), and a Windows host refuses the whole
    mode -- the registration itself is refused there, so a test of the flow
    would be asserting the host instead. The pin is on ``sys.platform``, which
    the modules read as they are asked; none of them reads it by value at
    import time.
    """
    monkeypatch.setattr(sys, "platform", "linux")


@pytest.fixture(autouse=True)
def _one_memory_plugin_in_discovery(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the second memory plugin out of entry-point discovery by default.

    The dev environment installs every workspace member, so once the
    ``everos-cloud-memory`` distribution joined the tree, every test that
    walks ``raven onboard``'s memory step through the real registry met the
    backend chooser -- a question those tests never scripted an answer to,
    because they describe an install with one memory plugin. The fixture keeps
    that world for them; a test marked ``everos_cloud`` (the cloud plugin's own
    files carry the mark module-wide) sees both. Only discovery is touched:
    ``import raven_everos_cloud`` and ``find_spec`` answer as installed everywhere.
    """
    if request.node.get_closest_marker("everos_cloud"):
        return
    from importlib import metadata

    real_entry_points = metadata.entry_points

    def _without_the_cloud_plugin(**kwargs):
        eps = real_entry_points(**kwargs)
        if kwargs.get("group") != "raven.plugins":
            return eps
        return metadata.EntryPoints(ep for ep in eps if ep.name != "everos-cloud-memory")

    monkeypatch.setattr(metadata, "entry_points", _without_the_cloud_plugin)


@pytest.fixture(autouse=True)
def _this_process_goes_on() -> Iterator[None]:
    """After a test that ran a host's shutdown, the next test is a process that goes on.

    ``raven.acp_client.remote.leave_agents_running`` is said once by a host
    that is stopping and never unsaid, which is right for a process about to
    end and wrong for a worker that runs more tests: with it still said,
    every later close leaves a stand-in machine's agent with its daemon, and
    the leak check of ``tests/test_subagent_acp_remote.py`` fails for the
    rest of the worker's life (``tests/test_rpc_bootstrap.py`` runs that
    shutdown).

    The dispatches such a shutdown marked as left go too: the mark waits for
    the manager to read it (``raven.acp_client.remote_runs.was_left``), a test
    that drives a backend alone never does, and a later test of the same
    dispatch id would read the earlier test's run as left.
    """
    yield
    remote_runs = sys.modules.get("raven.acp_client.remote_runs")
    if remote_runs is not None:
        remote_runs._LEFT.clear()
    remote = sys.modules.get("raven.acp_client.remote")
    if remote is not None:
        remote.staying()


@pytest.fixture
def no_real_ssh_g(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail a test that runs the computer's own ``ssh -G``.

    It reads the ssh config of whoever runs the suite -- found through the
    passwd entry, which the suite's ``HOME`` does not move -- and a ``Match
    exec`` there runs. A stand-in under the test's own directory, or an ``-F``
    naming the test's config, is what a test resolves with; with no ssh on
    PATH at all nothing runs, and the lookup's own error stands. Used by the
    modules whose code asks ``ssh -G`` (``transport.resolve_with_ssh``).

    It judges the command line ``Popen`` is finally handed, the one that
    execs: a test may swap ``Popen`` for a wrapper that starts its own
    stand-in in place of ``ssh``, and what that wrapper passes on is what
    runs. A subclass, so ``isinstance`` and ``Popen[bytes]`` keep working.
    """
    import subprocess

    class Popen(subprocess.Popen):
        def __init__(self, argv, *args, **kwargs):
            if (
                isinstance(argv, (list, tuple))
                and argv
                and Path(str(argv[0])).stem.lower() == "ssh"
                and "-G" in argv
                and "-F" not in argv
            ):
                found = shutil.which(str(argv[0]), path=(kwargs.get("env") or os.environ).get("PATH"))
                if found is not None and not Path(found).resolve().is_relative_to(tmp_path.resolve()):
                    raise AssertionError(f"the real ssh -G ran against the owner's own config: {found}")
            super().__init__(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Popen)
