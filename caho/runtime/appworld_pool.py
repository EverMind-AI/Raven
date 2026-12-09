"""Managed pool of dedicated AppWorld HTTP environment servers (e.g. ports 8640-8643)."""

from __future__ import annotations

import os
import queue
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


class AppWorldServerPool:
    """Starts and owns ``conc`` AppWorld env servers on ``[base_port .. base_port + conc - 1]``."""

    def __init__(
        self,
        *,
        appworld_root: Path,
        base_port: int = 8640,
        conc: int = 4,
        appworld_bin: Optional[Path] = None,
        log_dir: Optional[Path] = None,
        startup_timeout_s: float = 45.0,
    ) -> None:
        self.appworld_root = Path(appworld_root).resolve()
        self.base_port = int(base_port)
        self.conc = int(conc)
        self.appworld_bin = Path(appworld_bin or (self.appworld_root / "appworld-venv" / "bin" / "appworld")).resolve()
        self.log_dir = Path(log_dir) if log_dir else None
        self.startup_timeout_s = float(startup_timeout_s)

        self._procs: dict[int, subprocess.Popen[bytes]] = {}
        self._log_handles: list[Any] = []
        self._available: queue.Queue[str] = queue.Queue()
        self._started = False

    @property
    def ports(self) -> list[int]:
        return [self.base_port + i for i in range(self.conc)]

    def start(self) -> None:
        if self._started:
            return
        if not self.appworld_bin.is_file():
            raise FileNotFoundError(f"appworld binary not found: {self.appworld_bin}")
        for port in self.ports:
            if _port_open(port):
                raise RuntimeError(f"AppWorld port {port} is already in use; refusing to collide with another run")

        env = dict(os.environ)
        env["APPWORLD_ROOT"] = str(self.appworld_root)
        if self.log_dir is not None:
            self.log_dir.mkdir(parents=True, exist_ok=True)

        try:
            for port in self.ports:
                if self.log_dir is not None:
                    fh = open(self.log_dir / f"envserver-{port}.log", "wb")
                    self._log_handles.append(fh)
                    stdout = fh
                else:
                    stdout = subprocess.DEVNULL
                proc = subprocess.Popen(
                    [str(self.appworld_bin), "serve", "environment", "--port", str(port)],
                    cwd=str(self.appworld_root),
                    env=env,
                    stdout=stdout,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                self._procs[port] = proc

            deadline = time.monotonic() + self.startup_timeout_s
            pending = set(self.ports)
            while pending and time.monotonic() < deadline:
                for port in list(pending):
                    proc = self._procs[port]
                    if proc.poll() is not None:
                        raise RuntimeError(f"AppWorld env server on port {port} exited prematurely (rc={proc.returncode})")
                    if _port_open(port):
                        pending.remove(port)
                if pending:
                    time.sleep(0.4)
            if pending:
                raise TimeoutError(f"Timed out waiting for AppWorld env servers on ports {sorted(pending)}")

            for port in self.ports:
                self._available.put(f"http://127.0.0.1:{port}")
            self._started = True
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        for port, proc in list(self._procs.items()):
            try:
                if proc.poll() is None:
                    proc.terminate()
            except OSError:
                pass
        deadline = time.monotonic() + 5.0
        for port, proc in list(self._procs.items()):
            remaining = max(0.1, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        self._procs.clear()
        for fh in self._log_handles:
            try:
                fh.close()
            except Exception:
                pass
        self._log_handles.clear()
        while not self._available.empty():
            try:
                self._available.get_nowait()
            except queue.Empty:
                break
        self._started = False

    @contextmanager
    def lease(self) -> Iterator[str]:
        if not self._started:
            self.start()
        url = self._available.get()
        try:
            yield url
        finally:
            self._available.put(url)

    def __enter__(self) -> "AppWorldServerPool":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()
