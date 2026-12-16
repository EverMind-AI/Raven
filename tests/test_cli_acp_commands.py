"""``raven acp``'s process shell: the channel, the reader, and the callback.

What the command owns is narrow on purpose -- claim fd 1, send the logs
elsewhere, open stdin, hand both to the server -- so what is pinned here is that
each of those happens and is undone. The protocol itself is
``tests/test_acp_methods.py``; the descriptor surgery is
``tests/test_acp_stdio.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import io
import json
import os
import sys
import threading
from types import SimpleNamespace

import pytest
import typer

from raven.acp import stdio
from raven.cli import acp_commands


class TestServe:
    """The shell around the server, with the descriptors and the log stubbed.

    ``claim_stdout`` has its own tests against real descriptors and the protocol
    has its own module; what is left to pin here is that the writer and the
    reader the server is handed are the ones this command set up, and that both
    are released afterwards.
    """

    @staticmethod
    def _stub(monkeypatch, tmp_path, inbound: bytes) -> tuple[io.BytesIO, list]:
        written = io.BytesIO()
        released = []
        protocol_fd = 42

        @contextlib.contextmanager
        def _claim():
            try:
                yield written
            finally:
                released.append(written)

        @contextlib.contextmanager
        def _claim_input():
            try:
                yield protocol_fd
            finally:
                released.append(protocol_fd)

        reader = asyncio.StreamReader()
        reader.feed_data(inbound)
        reader.feed_eof()

        @contextlib.asynccontextmanager
        async def _open(fd):
            assert fd == protocol_fd
            yield reader

        monkeypatch.setattr(acp_commands, "claim_stdin", _claim_input)
        monkeypatch.setattr(acp_commands, "claim_stdout", _claim)
        monkeypatch.setattr(acp_commands, "redirect_loguru_to_file", lambda *a, **k: tmp_path / "acp.log")
        monkeypatch.setattr(acp_commands, "_open_stdin", _open)
        # Keep the real warm-up out: its thread would import litellm inside the test process.
        monkeypatch.setattr(acp_commands, "warm_up_in_background", lambda: None)
        # Keep the real trimmer out: it would read /proc and leave heap._task set after the test.
        monkeypatch.setattr(acp_commands, "start_trimmer", lambda: None)
        return written, released

    async def test_the_heap_trimmer_starts_before_the_channel_is_served(self, monkeypatch, tmp_path):
        """A pooled ``raven acp`` lives as long as its host and renders decks in-process."""
        order = []
        self._stub(monkeypatch, tmp_path, b"")
        monkeypatch.setattr(acp_commands, "start_trimmer", lambda: order.append("trimmer"))

        async def _serve(reader, out):
            order.append("serve")

        monkeypatch.setattr(acp_commands, "serve", _serve)

        await acp_commands._serve()

        assert order == ["trimmer", "serve"]

    async def test_litellm_is_warmed_after_stdout_is_claimed_before_serving(self, monkeypatch, tmp_path):
        """The first session resume resolves a context window on its reply path;
        a cold litellm import there can outlast a client's resume timeout, and the
        import must run after the stdout claim so it cannot write into the protocol."""
        order = []
        self._stub(monkeypatch, tmp_path, b"")
        stub_claim = acp_commands.claim_stdout

        @contextlib.contextmanager
        def _claim():
            order.append("claim")
            with stub_claim() as out:
                yield out

        monkeypatch.setattr(acp_commands, "claim_stdout", _claim)
        monkeypatch.setattr(acp_commands, "warm_up_in_background", lambda: order.append("warm-up"))

        async def _serve(reader, out):
            order.append("serve")

        monkeypatch.setattr(acp_commands, "serve", _serve)

        await acp_commands._serve()

        assert order == ["claim", "warm-up", "serve"]

    async def test_the_server_is_handed_the_claimed_writer_and_the_opened_reader(self, monkeypatch, tmp_path):
        written, released = self._stub(monkeypatch, tmp_path, b'{"jsonrpc":"2.0","id":1,"method":"x"}\n')
        seen = {}

        async def _serve(reader, out):
            seen["out"] = out
            seen["first"] = await reader.readline()

        monkeypatch.setattr(acp_commands, "serve", _serve)

        await acp_commands._serve()

        assert seen["out"] is written, "the server must write to the claimed descriptor, not to sys.stdout"
        assert seen["first"] == b'{"jsonrpc":"2.0","id":1,"method":"x"}\n'
        assert released == [written, 42], "both protocol descriptors must be given back"

    async def test_the_channel_is_released_when_the_server_raises(self, monkeypatch, tmp_path):
        """Without this, a startup failure leaves fd 1 pointing at stderr for
        whatever runs next in the process -- and in a test run, for the rest of
        the session."""
        written, released = self._stub(monkeypatch, tmp_path, b"")

        async def _explode(reader, out):
            raise RuntimeError("engine failed to build")

        monkeypatch.setattr(acp_commands, "serve", _explode)

        try:
            await acp_commands._serve()
        except RuntimeError as exc:
            assert str(exc) == "engine failed to build"
        else:
            raise AssertionError("the failure must propagate; a silent exit reads as a clean shutdown")

        assert released == [written, 42]

    async def test_crash_handlers_are_installed_before_the_channel_is_claimed(self, monkeypatch, tmp_path):
        """Ordering, not existence: a failure inside ``claim_stdout`` itself is
        exactly the one that needs the hook already in place."""
        order = []
        self._stub(monkeypatch, tmp_path, b"")
        real_claim = acp_commands.claim_stdout

        @contextlib.contextmanager
        def _claim():
            order.append("claim")
            with real_claim() as out:
                yield out

        monkeypatch.setattr(acp_commands, "claim_stdout", _claim)
        monkeypatch.setattr(acp_commands, "install_crash_handlers", lambda: order.append("handlers"))

        async def _serve(reader, out):
            return None

        monkeypatch.setattr(acp_commands, "serve", _serve)

        await acp_commands._serve()

        assert order == ["handlers", "claim"]


class TestOpenStdin:
    @pytest.mark.parametrize("error", [38, 109])
    def test_windows_pipe_reader_reports_a_closed_pipe_as_eof(self, monkeypatch, error):
        monkeypatch.setattr(
            stdio,
            "_windows_stdin_api",
            lambda fd: (
                lambda *args: pytest.fail("an empty closed pipe must not be read"),
                lambda *args: False,
                42,
                lambda: error,
            ),
        )
        read = stdio._windows_stdin_read(0, threading.Event())
        assert read(64) == b""

    def test_windows_pipe_reader_reads_only_available_bytes(self, monkeypatch):
        waits = []
        sizes = []
        checks = iter([0, 5])

        def peek(handle, buffer, size, count, available, remaining):
            available._obj.value = next(checks)
            return True

        def read_file(handle, buffer, size, count, overlapped):
            sizes.append(size)
            ctypes.memmove(buffer, b"hello", size)
            count._obj.value = size
            return True

        monkeypatch.setattr(stdio, "_windows_stdin_api", lambda fd: (read_file, peek, 42, lambda: 0))
        stop = threading.Event()
        monkeypatch.setattr(stop, "wait", waits.append)
        read = stdio._windows_stdin_read(0, stop)

        assert read(64) == b"hello"
        assert sizes == [5], "reading more than the pipe holds can block native imports"
        assert waits == [0.01]

    @pytest.mark.parametrize("phase", ["peek", "read"])
    def test_windows_pipe_reader_preserves_input_errors(self, monkeypatch, phase):
        def peek(handle, buffer, size, count, available, remaining):
            available._obj.value = 5
            return phase != "peek"

        monkeypatch.setattr(stdio, "_windows_stdin_api", lambda fd: (lambda *args: False, peek, 42, lambda: 5))
        read = stdio._windows_stdin_read(0, threading.Event())

        with pytest.raises(OSError) as caught:
            read(64)
        assert caught.value.errno == 5

    def test_windows_file_input_uses_the_stream_reader(self, monkeypatch):
        monkeypatch.setattr(stdio, "_windows_stdin_api", lambda fd: None)
        assert stdio._windows_stdin_read(0, threading.Event()) is None

    def test_windows_pipe_reader_stops_polling_when_the_reader_is_closed(self, monkeypatch):
        stop = threading.Event()

        def peek(*args):
            stop.set()
            return True

        monkeypatch.setattr(stdio, "_windows_stdin_api", lambda fd: (None, peek, 42, None))
        assert stdio._windows_stdin_read(0, stop)(64) == b""

    async def test_windows_pipes_deliver_frames_without_an_overlapped_transport(self, monkeypatch):
        read_fd, write_fd = os.pipe()
        loop = asyncio.get_running_loop()

        async def _forbid_pipe_transport(*args):
            raise AssertionError("Windows stdin must not require an overlapped pipe handle")

        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(loop, "connect_read_pipe", _forbid_pipe_transport)
        try:
            with os.fdopen(read_fd, "rb") as stream:
                async with acp_commands._open_stdin(stream.fileno()) as reader:
                    os.write(write_fd, b"first\n")
                    assert await asyncio.wait_for(reader.readline(), timeout=5) == b"first\n"
                    os.write(write_fd, b"second\n")
                    assert await asyncio.wait_for(reader.readline(), timeout=5) == b"second\n"
                    os.close(write_fd)
                    write_fd = None
                    assert await asyncio.wait_for(reader.read(), timeout=5) == b""
        finally:
            if write_fd is not None:
                os.close(write_fd)

    async def test_it_reads_the_supplied_descriptor(self):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"payload\n")
        os.close(write_fd)
        with os.fdopen(read_fd, "rb") as stream:
            async with acp_commands._open_stdin(stream.fileno()) as reader:
                assert await reader.readline() == b"payload\n"

    @pytest.mark.skipif(
        sys.platform == "win32", reason="Windows stdin uses a daemon feeder instead of a pipe transport"
    )
    async def test_the_transport_is_closed_on_the_way_out(self, monkeypatch):
        """An unclosed read transport is collected with the loop still holding
        its descriptor, which surfaces later as an unraisable error with no
        caller to report it to."""
        read_fd, write_fd = os.pipe()
        os.close(write_fd)
        captured = []
        real = asyncio.get_running_loop().connect_read_pipe

        async def _spy(factory, pipe):
            transport, proto = await real(factory, pipe)
            captured.append(transport)
            return transport, proto

        monkeypatch.setattr(asyncio.get_running_loop(), "connect_read_pipe", _spy)

        with os.fdopen(read_fd, "rb") as stream:
            async with acp_commands._open_stdin(stream.fileno()):
                assert not os.get_blocking(read_fd)
            assert os.get_blocking(read_fd)

        assert captured and captured[0].is_closing()

    async def test_a_regular_file_on_stdin_falls_back_to_a_thread(self, tmp_path):
        """``connect_read_pipe`` refuses a regular file outright, so
        ``raven acp < script.jsonl`` -- how anyone first tries this by hand --
        would die with a traceback before reading a byte."""
        script = tmp_path / "script.jsonl"
        script.write_bytes(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n')
        with script.open("rb") as handle:
            async with acp_commands._open_stdin(handle.fileno()) as reader:
                assert await reader.readline() == b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'
                assert await reader.read() == b"", "the fallback must also deliver EOF"

    async def test_the_fallback_thread_does_not_hold_the_loop_open(self, monkeypatch):
        """Measured, not predicted. ``run_in_executor`` was the first shape, and
        asyncio waits for the default executor when it closes the loop -- so an
        uncancellable blocking read on an idle stream became a process that would
        not exit. This test hung until it was killed. A daemon thread has no such
        hold, and nothing here waits for it."""
        read_fd, write_fd = os.pipe()
        loop = asyncio.get_running_loop()

        async def _refuse(factory, pipe):
            raise ValueError("Pipe transport is for pipes/sockets only")

        monkeypatch.setattr(loop, "connect_read_pipe", _refuse)

        threads_before = set(threading.enumerate())
        try:
            with os.fdopen(read_fd, "rb") as stream:
                async with acp_commands._open_stdin(stream.fileno()) as reader:
                    os.write(write_fd, b"line\n")
                    assert await asyncio.wait_for(reader.readline(), timeout=5.0) == b"line\n"
                    (thread,) = set(threading.enumerate()) - threads_before
                    assert thread.name == "acp-stdin" and thread.daemon
        finally:
            os.close(write_fd)
        thread.join(5)
        assert not thread.is_alive()

    async def test_a_read_failure_is_reported_as_end_of_input(self, tmp_path):
        """A truncated session and a finished one look identical to the frame
        loop, so the loop has to end rather than wait -- and the reason has to be
        somewhere."""
        with (tmp_path / "write-only").open("wb") as stream:
            async with acp_commands._open_stdin(stream.fileno()) as reader:
                assert await asyncio.wait_for(reader.read(), timeout=5.0) == b""


class TestCallback:
    """The callback's own arguments are passed explicitly here.

    ``acp`` is called directly rather than through Typer, and its
    ``typer.Option`` defaults are ``OptionInfo`` sentinels that only Typer
    resolves -- an omitted one arrives as an object that reads as a value the
    caller supplied. ``commands.py`` carries the same note for ``raven``'s own
    delegation to ``tui``.
    """

    def test_it_serves_when_no_subcommand_was_given(self, monkeypatch):
        served = []

        async def _fake_serve(*, verbose: bool = False) -> None:
            served.append(verbose)

        monkeypatch.setattr(acp_commands, "_serve", _fake_serve)

        acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent=None)

        assert served == [False]

    def test_a_crash_is_reported_briefly_rather_than_as_a_rich_traceback(self, monkeypatch):
        """Typer's own handler renders a rich traceback with ``show_locals`` on --
        measured at 228 lines of stderr carrying the value of every local in every
        frame, on the stream an ACP client displays. The full traceback goes to
        the log file, where the sink is configured not to annotate it."""

        async def _explode(*, verbose: bool = False) -> None:
            raise RuntimeError("engine failed")

        monkeypatch.setattr(acp_commands, "_serve", _explode)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent=None)

        assert caught.value.exit_code == 1

    def test_it_defers_to_a_subcommand(self, monkeypatch):
        """``acp`` is a Typer group, so a future ``raven acp <something>`` must
        not also start the server."""

        async def _must_not_run(*, verbose: bool = False) -> None:
            raise AssertionError("serving despite an explicit subcommand")

        monkeypatch.setattr(acp_commands, "_serve", _must_not_run)

        with contextlib.suppress(RuntimeWarning):
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand="future-subcommand"), config=None, verbose=False, as_subagent=None
            )


class TestConfigOption:
    """``--config`` is what lets one host serve several of these at once.

    Without it every child comes up on the host's own config -- a different
    model, a different provider, a different identity than the one the caller
    meant to spawn.
    """

    @staticmethod
    def _dont_serve(monkeypatch):
        async def _fake_serve(*, verbose: bool = False) -> None:
            pass

        monkeypatch.setattr(acp_commands, "_serve", _fake_serve)

    def test_it_points_the_process_at_the_given_config(self, monkeypatch, tmp_path):
        cfg = tmp_path / "elsewhere" / "config.json"
        cfg.parent.mkdir()
        cfg.write_text("{}", encoding="utf-8")
        seen = []
        monkeypatch.setattr(acp_commands, "set_config_path", seen.append)
        self._dont_serve(monkeypatch)

        acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=str(cfg), verbose=False, as_subagent=None)

        assert seen == [cfg.resolve()]

    def test_the_default_leaves_the_process_on_its_own_config(self, monkeypatch):
        seen = []
        monkeypatch.setattr(acp_commands, "set_config_path", seen.append)
        self._dont_serve(monkeypatch)

        acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent=None)

        assert seen == []

    def test_it_is_applied_before_the_server_starts(self, monkeypatch, tmp_path):
        """Order, not just effect: ``get_logs_dir`` hangs off the config's own
        directory, so a path set after the redirect would leave this instance's
        log in the default home while it served from somewhere else."""
        cfg = tmp_path / "config.json"
        cfg.write_text("{}", encoding="utf-8")
        order = []
        monkeypatch.setattr(acp_commands, "set_config_path", lambda p: order.append("config"))

        async def _fake_serve(*, verbose: bool = False) -> None:
            order.append("serve")

        monkeypatch.setattr(acp_commands, "_serve", _fake_serve)

        acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=str(cfg), verbose=False, as_subagent=None)

        assert order == ["config", "serve"]

    def test_a_missing_config_exits_2_rather_than_1(self, monkeypatch, tmp_path):
        """Exit 2 is a mistake in the spawn command; exit 1 is the agent having
        crashed. A client that can tell them apart can say so instead of
        retrying."""

        async def _must_not_run(*, verbose: bool = False) -> None:
            raise AssertionError("served despite a missing config")

        monkeypatch.setattr(acp_commands, "_serve", _must_not_run)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None),
                config=str(tmp_path / "absent.json"),
                verbose=False,
                as_subagent=None,
            )

        assert caught.value.exit_code == 2

    def test_the_real_loader_resolves_to_it(self, monkeypatch, tmp_path):
        """Driven against the real loader, not the stub above.

        What the flag has to move is ``get_config_path``, because every runtime
        directory is derived from it -- including the log this command writes,
        which is the one a person goes looking for when an instance misbehaves.
        """
        from raven.config import loader
        from raven.config.paths import get_logs_dir

        cfg = tmp_path / "instance" / "config.json"
        cfg.parent.mkdir()
        cfg.write_text("{}", encoding="utf-8")
        monkeypatch.setattr("raven.home._current_config_path", None)
        self._dont_serve(monkeypatch)

        acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=str(cfg), verbose=False, as_subagent=None)

        assert loader.get_config_path() == cfg
        assert get_logs_dir() == cfg.parent / "logs"

    def test_a_directory_is_not_a_config(self, monkeypatch, tmp_path):
        async def _must_not_run(*, verbose: bool = False) -> None:
            raise AssertionError("served despite being handed a directory")

        monkeypatch.setattr(acp_commands, "_serve", _must_not_run)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=str(tmp_path), verbose=False, as_subagent=None
            )

        assert caught.value.exit_code == 2


class TestAsSubagentOption:
    """``--as-subagent`` names the roster row a bare ``raven acp`` serves as.

    Without it the process is Raven itself, which is what an acp redeclaration of
    the generic row used to launch: a child that introduced itself as the host.
    """

    @pytest.fixture(autouse=True)
    def _isolated_role(self, monkeypatch):
        # Set before deleting, so teardown restores the original state even
        # though the option writes these straight into ``os.environ``.
        for name in ("RAVEN_SUBAGENT", "RAVEN_SUBAGENT_NAME"):
            monkeypatch.setenv(name, "")
            monkeypatch.delenv(name)

    @staticmethod
    def _run(monkeypatch, name: str | None) -> dict[str, str | None]:
        seen: dict[str, str | None] = {}

        async def _fake_serve(*, verbose: bool = False) -> None:
            seen["role"] = os.environ.get("RAVEN_SUBAGENT")
            seen["name"] = os.environ.get("RAVEN_SUBAGENT_NAME")

        monkeypatch.setattr(acp_commands, "_serve", _fake_serve)
        acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent=name)
        return seen

    @staticmethod
    def _refused(monkeypatch, name: str | None) -> int:
        async def _must_not_run(*, verbose: bool = False) -> None:
            raise AssertionError("served under a name it cannot carry")

        monkeypatch.setattr(acp_commands, "_serve", _must_not_run)
        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent=name)
        return caught.value.exit_code

    @staticmethod
    def _product(monkeypatch, tmp_path, *, enabled: bool = True, **overrides):
        from raven.agent.subagent import vendored_agents as va

        root = tmp_path / "agents"
        folder = root / "raven-code"
        folder.mkdir(parents=True)
        manifest = {
            "name": "Raven-Code",
            "kind": "acp",
            "description": "a coding agent",
            "enabled": enabled,
            "command": "{PYTHON} {SUBAGENT_DIR}/run.py --acp",
            "cwd": "{SUBAGENT_DIR}",
            **overrides,
        }
        (folder / "subagent.json").write_text(json.dumps(manifest), encoding="utf-8")
        (folder / "config.json").write_text("{}", encoding="utf-8")
        (folder / "run.py").write_text("", encoding="utf-8")
        monkeypatch.setattr(va, "agents_root", lambda: root)
        return folder

    @staticmethod
    def _capture_exec(monkeypatch):
        seen: dict[str, object] = {}

        class Replaced(Exception):
            pass

        def fake_chdir(path):
            seen["cwd"] = path

        def fake_exec(file, argv):
            seen["file"] = file
            seen["argv"] = argv
            raise Replaced()

        monkeypatch.setattr(acp_commands.os, "chdir", fake_chdir)
        monkeypatch.setattr(acp_commands.os, "execvp", fake_exec)
        return seen, Replaced

    @staticmethod
    def _must_not_serve(monkeypatch) -> None:
        async def _serve(*, verbose: bool = False) -> None:
            raise AssertionError("served instead of handing off")

        monkeypatch.setattr(acp_commands, "_serve", _serve)

    def test_it_takes_the_role_and_the_name_before_serving(self, monkeypatch):
        assert self._run(monkeypatch, "Raven-General") == {"role": "1", "name": "Raven-General"}

    def test_the_typer_command_carries_the_flag_to_the_callback(self, monkeypatch):
        from typer.testing import CliRunner

        from raven.cli.commands import app

        seen = {}

        async def _fake_serve(*, verbose: bool = False) -> None:
            seen["role"] = os.environ.get("RAVEN_SUBAGENT")
            seen["name"] = os.environ.get("RAVEN_SUBAGENT_NAME")

        monkeypatch.setattr(acp_commands, "_serve", _fake_serve)

        result = CliRunner().invoke(app, ["acp", "--as-subagent", "Raven-General"])

        assert result.exit_code == 0, result.output
        assert seen == {"role": "1", "name": "Raven-General"}

    @pytest.mark.parametrize("former", ["raven", "Raven"])
    def test_a_former_spelling_is_served_under_the_current_name(self, monkeypatch, former):
        assert self._run(monkeypatch, former)["name"] == "Raven-General"

    def test_the_role_cannot_be_switched_off_beside_it(self, monkeypatch):
        """A config ``env`` of ``RAVEN_SUBAGENT=0`` hands an ordinary child its
        full registry. On a named child that registry would hold ``spawn``, and an
        unnamed spawn lands back on this very row."""
        monkeypatch.setenv("RAVEN_SUBAGENT", "0")

        assert self._run(monkeypatch, "Raven-General")["role"] == "1"

    def test_without_it_the_environment_is_left_alone(self, monkeypatch):
        assert self._run(monkeypatch, None) == {"role": None, "name": None}

    @pytest.mark.parametrize("name", ["Raven-Code", "Nobody", "", "  "])
    def test_a_name_that_is_not_a_package_seed_exits_2(self, monkeypatch, name):
        """With no matching installed product, a name that is neither a seed nor
        an agent product under ``agents/`` exits 2 rather than serving a bare
        ``raven acp`` under that name."""
        assert self._refused(monkeypatch, name) == 2
        assert "RAVEN_SUBAGENT_NAME" not in os.environ

    def test_a_name_from_the_environment_is_held_to_the_same_rule(self, monkeypatch):
        monkeypatch.setenv("RAVEN_SUBAGENT", "1")
        monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "Raven-Code")

        assert self._refused(monkeypatch, None) == 2

    @pytest.mark.parametrize("written", ["", "   "])
    def test_an_empty_name_in_the_environment_serves_unnamed(self, monkeypatch, written):
        """A launcher that assembles its environment from optional pieces can
        write the variable before it has a value. That is an unnamed sub-agent,
        not a spawn command that needs fixing."""
        monkeypatch.setenv("RAVEN_SUBAGENT", "1")
        monkeypatch.setenv("RAVEN_SUBAGENT_NAME", written)

        assert self._run(monkeypatch, None) == {"role": "1", "name": written}

    def test_a_name_from_the_environment_is_canonicalized(self, monkeypatch):
        monkeypatch.setenv("RAVEN_SUBAGENT", "1")
        monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "raven")

        assert self._run(monkeypatch, None) == {"role": "1", "name": "Raven-General"}

    def test_a_name_the_role_leaves_inert_is_not_checked(self, monkeypatch):
        """Without the role the name says nothing, so it cannot stop a launch."""
        monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "Raven-Code")

        assert self._run(monkeypatch, None) == {"role": None, "name": "Raven-Code"}

    @pytest.mark.parametrize("requested", ["Raven-Code", "raven-code", "RAVEN-CODE"])
    def test_a_product_name_hands_off_to_its_manifest_launcher(self, monkeypatch, tmp_path, requested):
        folder = self._product(monkeypatch, tmp_path)
        seen, Replaced = self._capture_exec(monkeypatch)
        self._must_not_serve(monkeypatch)
        monkeypatch.setattr(acp_commands, "relay_target", lambda: pytest.fail("the product owns the environment"))

        with pytest.raises(Replaced):
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent=requested
            )

        assert seen["cwd"] == folder
        assert seen["file"] == sys.executable
        assert seen["argv"] == [sys.executable, str(folder / "run.py"), "--acp"]
        assert "RAVEN_SUBAGENT" not in os.environ
        assert "RAVEN_SUBAGENT_NAME" not in os.environ

    def test_a_product_name_from_the_environment_is_not_a_handoff(self, monkeypatch, tmp_path, capsys):
        """The environment names a built-in role only. A product name there
        reaches the role check and exits 2 even when that product is installed."""
        self._product(monkeypatch, tmp_path)
        self._must_not_serve(monkeypatch)
        monkeypatch.setattr(acp_commands.os, "chdir", lambda _path: pytest.fail("handed off from the environment"))
        monkeypatch.setattr(acp_commands.os, "execvp", lambda *_args: pytest.fail("handed off from the environment"))
        monkeypatch.setenv("RAVEN_SUBAGENT", "1")
        monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "raven-code")

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent=None)

        assert caught.value.exit_code == 2
        assert "only a built-in agent name is accepted" in capsys.readouterr().err
        assert os.environ["RAVEN_SUBAGENT"] == "1"
        assert os.environ["RAVEN_SUBAGENT_NAME"] == "raven-code"

    def test_product_handoff_leaves_the_environment_for_the_product(self, monkeypatch, tmp_path):
        self._product(monkeypatch, tmp_path)
        _seen, Replaced = self._capture_exec(monkeypatch)
        self._must_not_serve(monkeypatch)
        monkeypatch.setenv("RAVEN_LLM_RELAY", "unix:/tmp/relay.sock")
        monkeypatch.setenv("RAVEN_LLM_RELAY_TOKEN", "secret")

        with pytest.raises(Replaced):
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )

        assert os.environ["RAVEN_LLM_RELAY"] == "unix:/tmp/relay.sock"
        assert os.environ["RAVEN_LLM_RELAY_TOKEN"] == "secret"

    def test_config_is_refused_beside_a_product(self, monkeypatch, tmp_path, capsys):
        self._product(monkeypatch, tmp_path)
        self._must_not_serve(monkeypatch)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None),
                config="/tmp/host.json",
                verbose=False,
                as_subagent="Raven-Code",
            )

        assert caught.value.exit_code == 2
        assert "--config cannot be combined with an agent product" in capsys.readouterr().err

    def test_a_disabled_product_exits_2(self, monkeypatch, tmp_path, capsys):
        self._product(monkeypatch, tmp_path, enabled=False)
        self._must_not_serve(monkeypatch)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )

        assert caught.value.exit_code == 2
        assert "disabled" in capsys.readouterr().err

    def test_windows_hands_off_through_a_child_and_returns_its_code(self, monkeypatch, tmp_path):
        folder = self._product(monkeypatch, tmp_path)
        calls: dict[str, object] = {}

        def fake_call(argv, cwd=None):
            calls.update(argv=argv, cwd=cwd)
            return 7

        self._must_not_serve(monkeypatch)
        monkeypatch.setattr(acp_commands.sys, "platform", "win32")
        monkeypatch.setattr(acp_commands.subprocess, "call", fake_call)
        monkeypatch.setattr(acp_commands, "relay_target", lambda: pytest.fail("the product owns the environment"))

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )

        assert caught.value.exit_code == 7
        assert calls["argv"] == [sys.executable, str(folder / "run.py"), "--acp"]
        assert calls["cwd"] == str(folder)

    def test_a_product_with_an_invalid_command_exits_2(self, monkeypatch, tmp_path, capsys):
        self._product(monkeypatch, tmp_path, command='{PYTHON} {SUBAGENT_DIR}/run.py "unterminated')
        self._must_not_serve(monkeypatch)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )

        assert caught.value.exit_code == 2
        assert "invalid launch command" in capsys.readouterr().err

    def test_a_product_whose_command_splits_empty_exits_2(self, monkeypatch, capsys):
        from raven.agent.subagent.vendored_agents import ProductLaunch

        self._must_not_serve(monkeypatch)
        monkeypatch.setattr(
            acp_commands,
            "resolve_product_launch",
            lambda _requested: (ProductLaunch("Raven-Code", "   ", None), ""),
        )

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )

        assert caught.value.exit_code == 2
        assert "empty launch command" in capsys.readouterr().err

    def test_a_product_with_a_missing_cwd_exits_2(self, monkeypatch, tmp_path, capsys):
        self._product(monkeypatch, tmp_path, cwd=str(tmp_path / "gone"))
        self._must_not_serve(monkeypatch)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )

        assert caught.value.exit_code == 2
        assert "missing cwd" in capsys.readouterr().err

    def test_windows_start_failure_exits_1(self, monkeypatch, tmp_path, capsys):
        self._product(monkeypatch, tmp_path)
        self._must_not_serve(monkeypatch)
        monkeypatch.setattr(acp_commands.sys, "platform", "win32")

        def _fail(*_args, **_kwargs):
            raise OSError("missing interpreter")

        monkeypatch.setattr(acp_commands.subprocess, "call", _fail)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )

        assert caught.value.exit_code == 1
        assert "could not start agent product" in capsys.readouterr().err

    def test_posix_start_failure_exits_1(self, monkeypatch, tmp_path, capsys):
        self._product(monkeypatch, tmp_path)
        self._must_not_serve(monkeypatch)
        monkeypatch.setattr(acp_commands.sys, "platform", "linux")
        monkeypatch.setattr(acp_commands.os, "chdir", lambda _path: None)

        def _fail(*_args):
            raise OSError("missing interpreter")

        monkeypatch.setattr(acp_commands.os, "execvp", _fail)

        with pytest.raises(typer.Exit) as caught:
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )

        assert caught.value.exit_code == 1
        assert "could not start agent product" in capsys.readouterr().err

    def test_execvp_returning_is_an_assertion(self, monkeypatch, tmp_path):
        self._product(monkeypatch, tmp_path)
        self._must_not_serve(monkeypatch)
        monkeypatch.setattr(acp_commands.sys, "platform", "linux")
        monkeypatch.setattr(acp_commands.os, "chdir", lambda _path: None)
        monkeypatch.setattr(acp_commands.os, "execvp", lambda *_args: None)

        with pytest.raises(AssertionError, match="execvp does not return"):
            acp_commands.acp(
                SimpleNamespace(invoked_subcommand=None), config=None, verbose=False, as_subagent="Raven-Code"
            )


class TestFileLogLevel:
    def test_it_defaults_to_info(self, monkeypatch):
        monkeypatch.delenv("RAVEN_ACP_LOG_LEVEL", raising=False)

        assert acp_commands._file_log_level() == "INFO"

    def test_the_environment_can_raise_it(self, monkeypatch):
        monkeypatch.setenv("RAVEN_ACP_LOG_LEVEL", "debug")

        assert acp_commands._file_log_level() == "DEBUG"

    def test_verbose_outranks_the_environment(self, monkeypatch):
        """The flag is set per spawn by whoever is debugging this run; the
        variable is whatever the environment happened to carry in."""
        monkeypatch.setenv("RAVEN_ACP_LOG_LEVEL", "WARNING")

        assert acp_commands._file_log_level(verbose=True) == "DEBUG"

    async def test_verbose_reaches_the_sink(self, monkeypatch, tmp_path):
        TestServe._stub(monkeypatch, tmp_path, b"")
        levels = []

        def _redirect(_name, *, file_level, **_kw):
            levels.append(file_level)
            return tmp_path / "acp.log"

        monkeypatch.setattr(acp_commands, "redirect_loguru_to_file", _redirect)

        async def _serve(reader, out):
            pass

        monkeypatch.setattr(acp_commands, "serve", _serve)

        await acp_commands._serve(verbose=True)

        assert levels == ["DEBUG"]


class TestHelp:
    """The help text is the only place this command explains itself.

    A client spawns it, so there is no interactive surface to discover any of
    this from: what is not in ``--help`` is not anywhere the caller will look.
    """

    @staticmethod
    def _rendered() -> str:
        from typer.testing import CliRunner

        from raven.cli.commands import app

        result = CliRunner().invoke(app, ["acp", "--help"])
        assert result.exit_code == 0
        return result.output

    def test_it_does_not_promise_subcommands_it_has_none_of(self):
        """The group shape is deliberate -- see ``test_it_defers_to_a_subcommand``
        -- but Click's default metavar advertises a ``raven acp <command>`` that
        does not exist."""

        assert "COMMAND [ARGS]" not in self._rendered()

    def test_it_names_every_variable_that_changes_its_behaviour(self):
        out = self._rendered()

        for name in ("RAVEN_ACP_LOG_LEVEL", "RAVEN_CLI_DEBUG", "RAVEN_HOME", "RAVEN_SUBAGENT", "RAVEN_SUBAGENT_NAME"):
            assert name in out, f"{name} changes how this command behaves and is not in its help"

    def test_it_names_every_method_that_requires_a_cwd(self):
        """All three take one. A reader who took the working directory to be
        session/new's alone would omit it from load or resume and get -32602 --
        and this help is written to be driven by hand, so that reader is the one
        it exists for."""
        flowed = " ".join(self._rendered().split())

        assert "session/new, session/load and session/resume each require one" in flowed

    def test_it_offers_the_flags_a_caller_needs_to_place_an_instance(self):
        out = self._rendered()

        assert "--config" in out
        assert "--verbose" in out
        assert "--as-subagent" in out
