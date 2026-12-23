"""Run an installation under a resource lock owned beyond its requesting process."""

from __future__ import annotations

import json
import ntpath
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import portalocker

_TAIL_BYTES = 65536


_POSIX_OWNER = """import json, os, pathlib, signal, subprocess, sys, threading
status, lock = pathlib.Path(sys.argv[1]), int(sys.argv[2])
if sys.stdin.buffer.read(1) != b'1':
    raise SystemExit(1)
released = threading.Event()
tail = bytearray()
def stop():
    if sys.stdin.buffer.read(1) == b'1':
        os.killpg(0, signal.SIGKILL)
    released.set()
try:
    child = subprocess.Popen(sys.argv[3:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, pass_fds=(lock,))
    def drain():
        while chunk := child.stdout.read(8192):
            tail.extend(chunk)
            del tail[:-65536]
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    threading.Thread(target=stop, daemon=True).start()
    code = child.wait()
    reader.join(2)
    try:
        sys.stdout.buffer.write(bytes(tail[-65536:]))
        sys.stdout.buffer.flush()
    except OSError:
        pass
    pending = status.with_suffix('.partial')
    pending.write_text(json.dumps(code))
    os.replace(pending, status)
    released.wait()
finally:
    os.killpg(0, signal.SIGKILL)
"""


def _installer_code(proc: subprocess.Popen[bytes], status: Path) -> int | None:
    if os.name == "nt":
        return proc.poll()
    try:
        return int(json.loads(status.read_text(encoding="utf-8")))
    except FileNotFoundError:
        if proc.poll() is not None:
            raise OSError("installation supervisor exited without publishing the installer result") from None
        return None


def _finish_installer(proc: subprocess.Popen[bytes], job: Any) -> None:
    if os.name == "nt":
        try:
            if job is not None:
                job.close()
        finally:
            if proc.poll() is None:
                proc.wait(timeout=5)
        return
    if proc.stdin is not None and not proc.stdin.closed:
        try:
            proc.stdin.write(b"1")
            proc.stdin.flush()
        except OSError:
            pass
        finally:
            proc.stdin.close()
    proc.wait(timeout=5)


@dataclass
class InstallProcess:
    """A detached lock owner; its receipt is progress, not a recoverable task queue."""

    process: subprocess.Popen
    directory: Path

    def status(self) -> dict[str, Any]:
        try:
            result = json.loads((self.directory / "result.json").read_text(encoding="utf-8"))
            if result.get("state") in ("queued", "running") and self.process.poll() is not None:
                result = json.loads((self.directory / "result.json").read_text(encoding="utf-8"))
                if result.get("state") in ("queued", "running"):
                    return {
                        "state": "failed",
                        "returncode": self.process.returncode,
                        "detail": "installation worker exited without a terminal receipt",
                    }
            return result
        except (OSError, ValueError):
            code = self.process.poll()
            return {
                "state": "queued" if code is None else "failed",
                "returncode": code,
                "detail": "waiting for the lock owner"
                if code is None
                else "installation worker exited without a receipt",
            }

    def stop(self) -> None:
        (self.directory / "stop").touch()


def _same_executable(found: str, expected: str, *, windows: bool | None = None) -> bool:
    on_windows = os.name == "nt" if windows is None else windows
    if on_windows:
        return ntpath.normcase(ntpath.abspath(found)) == ntpath.normcase(ntpath.abspath(expected))
    return Path(found).absolute() == Path(expected).absolute()


def start_install_process(
    argv: list[str],
    *,
    env: dict[str, str],
    cwd: str | None,
    resource: Path,
    complete_file: Path | None = None,
    timeout: float | None = 600,
    output: IO[bytes] | None = None,
    validation: dict[str, Any] | None = None,
    reuse_complete: bool = True,
) -> InstallProcess:
    """Start a lock-owning worker without persisting its environment or credentials."""
    resource = resource.resolve()
    cwd = str(Path(cwd).resolve()) if cwd is not None else None
    complete_file = complete_file.resolve() if complete_file is not None else None
    if validation is not None:
        validation = dict(validation)
        for key in (
            "manifest",
            "executable",
            "entry_manifest",
            "pending_file",
            "boundary",
            "repair_tree",
            "resolved_entry",
            "native_root",
        ):
            if key in validation:
                validation[key] = os.path.abspath(validation[key])
        if "executables" in validation:
            validation["executables"] = [os.path.abspath(path) for path in validation["executables"]]
        if "packages" in validation:
            validation["packages"] = [os.path.abspath(path) for path in validation["packages"]]
    resource.parent.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=".install-", dir=resource.parent))
    spec = {
        "argv": argv,
        "cwd": cwd,
        "resource": str(resource),
        "complete_file": str(complete_file) if complete_file else None,
        "timeout": timeout,
        "validation": validation,
        "reuse_complete": reuse_complete,
    }
    path = directory / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), str(path)],
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=output or subprocess.DEVNULL,
        stderr=output or subprocess.DEVNULL,
        start_new_session=os.name != "nt",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    return InstallProcess(proc, directory)


def resource_busy(resource: Path) -> bool:
    """Check a known lock anchor without creating an installation or a cache entry."""
    if not resource.exists():
        return False
    with resource.open("a+b") as handle:
        try:
            portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
        except portalocker.exceptions.LockException:
            return True
    return False


def _replace(source: str | Path, destination: Path) -> None:
    for attempt in range(10):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == 9:
                raise
            # Windows readers briefly deny replacement while polling a published file.
            time.sleep(0.02)


def _receipt(directory: Path, **fields: Any) -> None:
    path = directory / "result.json"
    pending = path.with_suffix(".partial")
    pending.write_text(json.dumps(fields), encoding="utf-8")
    _replace(pending, path)


def _scrub(text: str) -> str:
    from raven.security.redact import redact

    for key, value in os.environ.items():
        if len(value) >= 8 and any(word in key.lower() for word in ("token", "secret", "password", "api_key")):
            text = text.replace(value, "[REDACTED]")
    return redact(text, truncated=True)


def _write_detail(detail: str) -> None:
    if detail:
        try:
            sys.stdout.buffer.write(detail.encode("utf-8", errors="replace"))
            sys.stdout.buffer.flush()
        except OSError:
            try:
                with open(os.devnull, "wb") as sink:
                    os.dup2(sink.fileno(), sys.stdout.fileno())
            except (OSError, ValueError):
                pass


def _worker(path: Path) -> int:
    try:
        return _worker_owned(path)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        detail = _scrub(f"installation_initialization: {exc}")
        try:
            _receipt(path.parent, state="failed", returncode=1, detail=detail)
        except OSError:
            pass
        _write_detail(detail)
        return 1


def _worker_owned(path: Path) -> int:
    spec = json.loads(path.read_text(encoding="utf-8"))
    directory = path.parent
    deadline = time.monotonic() + spec["timeout"] if spec["timeout"] is not None else None
    stopped = threading.Event()
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    tail = bytearray()
    handle = None
    completed = False
    status_file = directory / "installer-exit.json"
    proc: subprocess.Popen[bytes] | None = None
    job = None
    code, detail = 1, "installation did not start"
    try:
        handle = open(spec["resource"], "a+b")
        _receipt(directory, state="queued", returncode=None, detail="waiting for the installation resource")
        while True:
            if stopped.is_set() or (directory / "stop").exists():
                raise InterruptedError("installation stopped while waiting")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("installation resource wait timed out")
            try:
                portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                break
            except portalocker.exceptions.LockException:
                time.sleep(0.05)
        validation = spec.get("validation")
        warm = bool(spec["complete_file"] and Path(spec["complete_file"]).is_file() and target_complete(validation))
        if spec["reuse_complete"] and warm:
            _receipt(directory, state="succeeded", returncode=0, detail="installation target already complete")
            return 0
        if validation and validation.get("reject_conflict"):
            resolved = shutil.which(validation["command"], path=os.environ.get("PATH"))
            if resolved and not _same_executable(resolved, validation["executable"]):
                raise ValueError("existing_installation: a different executable has PATH priority")
            if Path(validation["manifest"]).exists():
                conflict = not target_identity_matches(validation)
            else:
                conflict = Path(validation["executable"]).exists()
                native = validation.get("native")
                if (
                    conflict
                    and os.name == "nt"
                    and isinstance(native, dict)
                    and native.get("system") == "win32"
                    and isinstance(validation.get("native_root"), str)
                ):
                    from raven.utils.native_install import recoverable

                    conflict = not recoverable(
                        Path(validation["native_root"]), validation["native"], Path(validation["executable"])
                    )
            if conflict:
                raise ValueError("version_conflict: an existing managed target cannot be replaced")
        if (
            validation
            and validation.get("repair_tree")
            and validation.get("require_bins")
            and Path(validation["manifest"]).exists()
            and not target_identity_matches(validation)
        ):
            raise ValueError("cache_conflict: adapter cache has an unexpected package identity or version")
        if validation and validation.get("pending_file"):
            pending_marker = Path(validation["pending_file"])
            pending_marker.parent.mkdir(parents=True, exist_ok=True)
            if pending_marker.is_symlink():
                raise ValueError("path_conflict: installation pending marker is redirected")
            descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=pending_marker.parent)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write("incomplete")
                _replace(temporary, pending_marker)
            finally:
                Path(temporary).unlink(missing_ok=True)
        if validation and validation.get("repair_tree") and not warm:
            tree = Path(validation["repair_tree"])
            boundary = Path(validation["boundary"]).resolve()
            if tree.is_symlink() or not tree.resolve().is_relative_to(boundary) or tree.name != "node_modules":
                raise ValueError("cache_conflict: adapter repair must stay inside its download cache")
            if tree.exists():
                tree.rename(directory / "previous_modules")
        if validation and "project" in validation:
            spec["argv"][1] = "update" if warm else "install"
            manifest = Path(validation["manifest"])
            pending = manifest.with_suffix(".partial")
            pending.write_text(json.dumps(validation["project"]), encoding="utf-8")
            _replace(pending, manifest)
        status_file.unlink(missing_ok=True)
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            from raven.utils.windows_job import JobObject

            job = JobObject()
            # The gated launcher cannot start the installer before its job owns it.
            gate = "import subprocess,sys; sys.stdin.buffer.read(1)==b'1' or sys.exit(1); sys.exit(subprocess.call(sys.argv[1:]))"
            argv = [sys.executable, "-I", "-c", gate, *spec["argv"]]
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            # A live owner terminates its own group; a reaped installer PID is never signalled.
            argv = [sys.executable, "-I", "-c", _POSIX_OWNER, str(status_file), str(handle.fileno()), *spec["argv"]]
            kwargs.update(pass_fds=(handle.fileno(),), start_new_session=True)
        proc = subprocess.Popen(
            argv,
            cwd=spec["cwd"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **kwargs,
        )
        if job is not None:
            job.assign(proc.pid)
        proc.stdin.write(b"1")
        proc.stdin.flush()
        if job is not None:
            proc.stdin.close()
        _receipt(directory, state="running", returncode=None, detail="installing", pid=proc.pid)

        def drain() -> None:
            while chunk := proc.stdout.read(8192):
                tail.extend(chunk)
                del tail[:-_TAIL_BYTES]

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        while (result := _installer_code(proc, status_file)) is None:
            if stopped.is_set() or (directory / "stop").exists():
                raise InterruptedError("installation was stopped")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("installation timed out")
            time.sleep(0.05)
        code = result
        _finish_installer(proc, job)
        completed = True
        reader.join(2)
        detail = _scrub(tail.decode("utf-8", errors="replace"))
        check = dict(spec["validation"]) if spec["validation"] is not None else None
        if check is not None:
            check.pop("pending_file", None)
        if code == 0 and not target_complete(check):
            code, detail = 1, "installer exited successfully but the expected package/version/executable is missing"
        # npm owns the npx root manifest; only Raven-owned receipts are published here.
        if code == 0 and spec["validation"] and not spec["validation"].get("require_bins") and spec["complete_file"]:
            marker = Path(spec["complete_file"])
            marker.parent.mkdir(parents=True, exist_ok=True)
            partial = marker.with_suffix(".partial")
            partial.write_text(json.dumps(spec["validation"].get("project", spec["validation"])), encoding="utf-8")
            _replace(partial, marker)
        if code == 0 and validation and validation.get("pending_file"):
            Path(validation["pending_file"]).unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        detail = _scrub(str(exc))
        code = 124 if isinstance(exc, TimeoutError) else 1
    finally:
        try:
            if proc is not None and not completed:
                _finish_installer(proc, job)
        except (OSError, subprocess.SubprocessError) as exc:
            code, detail = 1, _scrub(f"installation_cleanup: {exc}")
        finally:
            if handle is not None:
                handle.close()
    try:
        _receipt(directory, state="succeeded" if code == 0 else "failed", returncode=code, detail=detail)
    except OSError as exc:
        code, detail = 1, _scrub(f"receipt_publish: {exc}")
    _write_detail(detail)
    return code if 0 <= code <= 255 else 1


def target_identity_matches(target: dict[str, Any]) -> bool:
    """Check package ownership/version without treating a damaged entry as a new version."""
    try:
        metadata = json.loads(Path(target["manifest"]).read_text(encoding="utf-8"))
        return metadata.get("name") == target["name"] and (
            target.get("version") is None or metadata.get("version") == target["version"]
        )
    except (OSError, ValueError, AttributeError, TypeError, RuntimeError):
        return False


def target_complete(target: dict[str, Any] | None) -> bool:
    """Verify an expected package identity and entry without launching it."""
    if target is None:
        return True
    from raven.utils.install_components import components_complete, files_complete

    try:
        if target.get("pending_file") and Path(target["pending_file"]).exists():
            return False
        if "native" in target:
            from raven.utils.native_install import ready

            return ready(Path(target["native_root"]), target["native"], Path(target["executable"]))
        if target.get("boundary") and not Path(target["manifest"]).resolve().is_relative_to(
            Path(target["boundary"]).resolve()
        ):
            return False
        metadata = json.loads(Path(target["manifest"]).read_text(encoding="utf-8"))
        if "project" in target:
            if metadata != target["project"]:
                return False
            for (name, version), path in zip(
                target["project"]["dependencies"].items(), target["packages"], strict=True
            ):
                package = json.loads(Path(path).read_text(encoding="utf-8"))
                if package.get("name") != name or not package.get("version"):
                    return False
                if re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?", version) and package["version"] != version:
                    return False
                bins = package.get("bin")
                entries = [bins] if isinstance(bins, str) else list(bins.values()) if isinstance(bins, dict) else []
                if not entries:
                    return False
                root = Path(path).parent.resolve()
                if any(
                    not isinstance(entry, str)
                    or not (root / entry).is_file()
                    or not (root / entry).stat().st_size
                    or not (root / entry).resolve().is_relative_to(root)
                    for entry in entries
                ):
                    return False
                if not components_complete(
                    Path(path).parent,
                    target.get("package_components", {}).get(name, []),
                    Path(target.get("boundary", Path(path).parent)),
                ):
                    return False
            return True
        identity = metadata.get("name") == target["name"] and (
            target.get("version") is None or metadata.get("version") == target["version"]
        )
        owner = Path(target["manifest"]).parent
        boundary = Path(target.get("boundary", owner))
        if not files_complete(owner, target.get("files", []), boundary=boundary):
            return False
        if not files_complete(boundary, target.get("executables", []), executable=True):
            return False
        if (
            target.get("resolved_entry")
            and Path(target["executable"]).resolve() != Path(target["resolved_entry"]).resolve()
        ):
            return False
        if not components_complete(owner, target.get("components", []), boundary):
            return False
        if target.get("require_bins"):
            bins = metadata.get("bin")
            entries = [bins] if isinstance(bins, str) else list(bins.values()) if isinstance(bins, dict) else []
            package = Path(target["manifest"]).parent
            return (
                identity
                and bool(entries)
                and Path(target["entry_manifest"]).is_file()
                and components_complete(package, target.get("components", []), Path(target.get("boundary", package)))
                and all(
                    isinstance(entry, str)
                    and (package / entry).is_file()
                    and (package / entry).stat().st_size > 0
                    and (package / entry).resolve().is_relative_to(package.resolve())
                    for entry in entries
                )
            )
        return (
            identity
            and Path(target["executable"]).is_file()
            and (os.name == "nt" or os.access(target["executable"], os.X_OK))
        )
    except (OSError, ValueError, AttributeError, TypeError, RuntimeError):
        return False


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    raise SystemExit(_worker(Path(sys.argv[1])))
