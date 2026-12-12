"""Docker transport with no host mounts, network or provider credentials."""

from __future__ import annotations

import base64
import json
import os
import selectors
import shutil
import subprocess
import time
import uuid
from contextlib import contextmanager
from urllib.parse import urlsplit

MAX_MESSAGE = 72 * 1024 * 1024
RECALC_REQUEST_TIMEOUT_S = 195  # 180 seconds for LibreOffice plus protocol time.


class WorkerError(RuntimeError):
    """The isolated workbook worker did not complete its protocol."""


def encode(workbook: bytes) -> str:
    return base64.b64encode(workbook).decode("ascii")


class WorkbookWorker:
    def __init__(self, image: str):
        self.docker = shutil.which("docker")
        if not self.docker:
            raise WorkerError("Docker CLI is required for workbook evaluation")
        try:
            # Resolve the tag once so later rebuilds cannot change a running experiment.
            inspected = subprocess.run(
                [self.docker, "image", "inspect", "--format", "{{.Id}}", image],
                check=True,
                text=True,
                capture_output=True,
                timeout=15,
            )
        except subprocess.SubprocessError as error:
            raise WorkerError("Build the workbook image from caho/runtime/spreadsheet first") from error
        self.image = inspected.stdout.strip()

    def assert_editor_isolated(self, privsep):
        """The editor must not be able to mount its own copy of the sealed data."""
        result = subprocess.run(
            [self.docker, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            capture_output=True,
            check=True,
            text=True,
            timeout=15,
        )
        endpoint = urlsplit(os.getenv("DOCKER_HOST") or result.stdout.strip())
        if endpoint.scheme != "unix" or not endpoint.path:
            raise WorkerError("workbook evolution requires a protected local Docker socket")
        probe = subprocess.run(
            privsep.wrap(["/usr/bin/test", "-w", endpoint.path]),
            capture_output=True,
            check=False,
            timeout=15,
        )
        if probe.returncode != 1:
            raise WorkerError("the workbook repair editor can access the Docker socket")

    def score(self, *, workbook, reference, metric, answer_range, sheet, worker_name=None):
        if metric == "spreadsheet_cells":
            # Formula calculation processes only one file per container. The scorer sees
            # both files but reads cached cell values and never executes their formulas.
            results = []
            for label, content in (("reference", reference), ("candidate", workbook)):
                name = f"{worker_name}-{label}" if worker_name else None
                with self.start("recalculate", name) as process:
                    try:
                        result = self.request(process, {"workbook": content}, timeout=RECALC_REQUEST_TIMEOUT_S)
                    except WorkerError as error:
                        raise WorkerError(f"workbook {label} recalculation: {error}") from error
                    results.append(result["workbook"])
            reference, workbook = results
        with self.start("grade", f"{worker_name}-grade" if worker_name else None) as process:
            return self.request(
                process,
                {
                    "workbook": workbook,
                    "reference": reference,
                    "range": answer_range,
                    "sheet": sheet,
                },
            )

    @contextmanager
    def start(self, mode: str, name: str | None = None):
        name = name or ("caho-workbook-" + uuid.uuid4().hex)
        proc = subprocess.Popen(
            [
                self.docker,
                "run",
                "--rm",
                "--init",
                "--interactive",
                "--pull=never",
                "--name",
                name,
                "--network=none",
                "--read-only",
                "--user=65534:65534",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--pids-limit=48",
                "--memory=768m",
                "--cpus=1",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,noexec,size=160m",
                self.image,
                mode,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            yield proc
        finally:
            if proc.stdin:
                proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                subprocess.run([self.docker, "rm", "-f", name], capture_output=True, timeout=10, check=False)
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()

    @staticmethod
    def request(proc, payload, timeout=105):
        if proc.stdin is None or proc.stdout is None:
            raise WorkerError("workbook worker has no protocol pipes")
        message = memoryview((json.dumps(payload, ensure_ascii=True) + "\n").encode())
        if len(message) > MAX_MESSAGE:
            raise WorkerError("workbook worker input is too large")
        deadline = time.monotonic() + timeout
        output = bytearray()
        write_fd, read_fd = proc.stdin.fileno(), proc.stdout.fileno()
        os.set_blocking(write_fd, False)
        os.set_blocking(read_fd, False)
        with selectors.DefaultSelector() as selector:
            selector.register(write_fd, selectors.EVENT_WRITE)
            selector.register(read_fd, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                events = selector.select(max(0, deadline - time.monotonic()))
                for key, _ in events:
                    if key.fd == write_fd:
                        try:
                            message = message[os.write(write_fd, message) :]
                        except BlockingIOError:
                            continue
                        except BrokenPipeError as error:
                            raise WorkerError("workbook worker closed unexpectedly") from error
                        if not message:
                            selector.unregister(write_fd)
                    else:
                        try:
                            chunk = os.read(read_fd, 65536)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            raise WorkerError("workbook worker exited without a result")
                        output.extend(chunk)
                        if len(output) > MAX_MESSAGE:
                            raise WorkerError("workbook worker output is too large")
                        if b"\n" in chunk:
                            try:
                                result = json.loads(output)
                            except ValueError as error:
                                raise WorkerError("invalid workbook worker result") from error
                            if not isinstance(result, dict) or "error" in result:
                                raise WorkerError(
                                    f"workbook worker rejected {result.get('error', 'its request')}"
                                    if isinstance(result, dict)
                                    else "invalid workbook worker result"
                                )
                            return result
        raise WorkerError("workbook worker timed out")
