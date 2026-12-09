"""Run untrusted editors as an unprivileged uid that cannot read sealed data.

The repair editor (raven-code) executes arbitrary shell commands. Running as
root it can read the sealed test split, blind-test results and every task's
ground truth no matter what its prompt or workspace fence says. This container
has no mount/user namespaces (no CAP_SYS_ADMIN), so isolation is done with
plain Unix permissions:

- ``seal()`` strips group/other access from each sealed path. Processes that
  run as root (the subject harness, the AppWorld servers, the evolver arms)
  keep CAP_DAC_OVERRIDE and are unaffected.
- ``wrap()`` drops to ``uid``/``gid`` with no supplementary groups, no
  capabilities and no_new_privs, so that uid is bound by those permissions.
- ``ensure_ready()`` seals, then *probes as the sandbox uid* and fails closed
  if any sealed path is still readable.

The uv-managed interpreter lives under ``/root`` (mode 0700), which the
sandbox uid cannot traverse; ``ensure_sandbox_python()`` places a copy of the
same CPython build in a world-readable directory and chains it to the project
venv's site-packages.
"""

from __future__ import annotations

import argparse
import fcntl
import tempfile
import os
import shutil
import stat
import subprocess
import sys
import sysconfig
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

SANDBOX_DIR_NAME = ".caho_sandbox"


class SealError(RuntimeError):
    """Sealed data is still reachable by the sandbox uid (fail closed)."""


def _setpriv() -> str:
    exe = shutil.which("setpriv")
    if exe is None:
        raise SealError("setpriv is not installed; cannot drop privileges for the repair editor")
    return exe


@dataclass
class PrivSep:
    uid: int = 65534
    gid: int = 65534
    sealed_paths: list[Path] = field(default_factory=list)
    python_exe: Optional[str] = None

    def resolved_sealed(self) -> list[Path]:
        out: list[Path] = []
        for raw in self.sealed_paths:
            p = Path(raw).expanduser().resolve()
            if p.exists() and p not in out:
                out.append(p)
        return out

    def wrap(self, argv: list[str]) -> list[str]:
        return [
            _setpriv(),
            f"--reuid={self.uid}",
            f"--regid={self.gid}",
            "--clear-groups",
            "--no-new-privs",
            "--inh-caps=-all",
            "--ambient-caps=-all",
            "--",
            *argv,
        ]

    def exposed_paths(self) -> list[Path]:
        """Sealed paths the sandbox uid can still list, traverse or read."""
        exposed: list[Path] = []
        for p in self.resolved_sealed():
            probe = 'test -r "$1" || { test -d "$1" && test -x "$1"; }'
            cp = subprocess.run(self.wrap(["/bin/sh", "-c", probe, "probe", str(p)]), capture_output=True)
            if cp.returncode == 0:
                exposed.append(p)
        return exposed

    def seal(self) -> list[Path]:
        """Remove group/other permissions from every sealed path; return the paths changed."""
        changed: list[Path] = []
        for p in self.resolved_sealed():
            mode = stat.S_IMODE(p.stat().st_mode)
            sealed_mode = mode & 0o700
            if sealed_mode != mode:
                p.chmod(sealed_mode)
                changed.append(p)
        return changed

    def ensure_ready(self) -> list[Path]:
        changed = self.seal()
        exposed = self.exposed_paths()
        if exposed:
            raise SealError(
                "sealed paths are still readable by the sandbox uid "
                f"{self.uid}: {', '.join(map(str, exposed))}"
            )
        return changed

    def grant(self, *paths: Path) -> None:
        """Give the sandbox uid ownership of its own working directories."""
        for root in paths:
            root = Path(root)
            if not root.exists():
                continue
            os.lchown(root, self.uid, self.gid)
            for dirpath, dirnames, filenames in os.walk(root):
                for name in (*dirnames, *filenames):
                    os.lchown(os.path.join(dirpath, name), self.uid, self.gid)

    def reclaim(self, *paths: Path) -> None:
        """Hand directories back to root once the sandboxed process has exited."""
        uid, gid = os.geteuid(), os.getegid()
        for root in paths:
            root = Path(root)
            if not root.exists():
                continue
            os.lchown(root, uid, gid)
            for dirpath, dirnames, filenames in os.walk(root):
                for name in (*dirnames, *filenames):
                    os.lchown(os.path.join(dirpath, name), uid, gid)

    def sandbox_env(self, env: dict[str, str], *, home: Path) -> dict[str, str]:
        """Environment adjustments a non-root process needs in a root-owned repo."""
        out = dict(env)
        if self.python_exe:
            # Keep the venv's bin/ dir un-dereferenced so venv/pyvenv.cfg and
            # _caho_host_site.pth stay active when subprocesses invoke `python`.
            bin_dir = os.path.dirname(os.path.abspath(self.python_exe))
            existing = [p for p in (out.get("PATH") or "").split(os.pathsep) if p and p != bin_dir]
            out["PATH"] = os.pathsep.join([bin_dir, *existing])
        out["HOME"] = str(home)
        out["TMPDIR"] = str(home / "tmp")
        # The repo and its .git belong to root: without this git refuses to run
        # ("dubious ownership"), and optional index refreshes would fail on write.
        out["GIT_CONFIG_COUNT"] = "1"
        out["GIT_CONFIG_KEY_0"] = "safe.directory"
        out["GIT_CONFIG_VALUE_0"] = "*"
        out["GIT_OPTIONAL_LOCKS"] = "0"
        (home / "tmp").mkdir(parents=True, exist_ok=True)
        return out


def _make_world_readable(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        os.chmod(dirpath, stat.S_IMODE(os.stat(dirpath).st_mode) | 0o755)
        for name in filenames:
            fp = os.path.join(dirpath, name)
            if os.path.islink(fp):
                continue
            mode = stat.S_IMODE(os.stat(fp).st_mode)
            os.chmod(fp, mode | 0o444 | (0o111 if mode & 0o100 else 0))


def ensure_sandbox_python(repo_root: Path, *, host_purelib: Optional[str] = None) -> Path:
    """Return a Python the sandbox uid can execute, with the project's packages importable.

    Copies this interpreter's base installation (the same CPython build, so
    compiled wheels in the venv stay ABI-compatible) under
    ``<repo_root>/.caho_sandbox/runtime`` and creates a venv there whose
    ``.pth`` file adds the project venv's site-packages (``.pth`` files in it,
    e.g. editable installs, are processed too). Idempotent.
    """
    runtime = Path(repo_root).resolve() / SANDBOX_DIR_NAME / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    with (runtime / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _prepare_python(runtime, host_purelib)


def _prepare_python(runtime: Path, host_purelib: Optional[str]) -> Path:
    cpython = runtime / "cpython"
    venv = runtime / "venv"
    py = venv / "bin" / "python"
    if not py.exists():
        runtime.mkdir(parents=True, exist_ok=True)
        os.chmod(runtime.parent, 0o755)
        os.chmod(runtime, 0o755)
        binary = f"python{sys.version_info.major}.{sys.version_info.minor}"
        base_py = Path(sys.base_prefix) / "bin" / binary
        probe = subprocess.run(PrivSep().wrap([str(base_py), "-V"]), capture_output=True)
        if probe.returncode:
            base_py = cpython / "bin" / binary
            if not base_py.is_file():
                if cpython.exists():
                    cpython.rename(Path(tempfile.mkdtemp(dir=runtime)) / "incomplete")
                with tempfile.TemporaryDirectory(dir=runtime) as tmp:
                    staged = Path(tmp) / "cpython"
                    shutil.copytree(Path(sys.base_prefix), staged, symlinks=True)
                    staged.rename(cpython)
        subprocess.run([str(base_py), "-m", "venv", "--without-pip", str(venv)], check=True, capture_output=True)
        _make_world_readable(runtime)

    project_venv = runtime.parent.parent / ".venv"
    project_site = Path(sysconfig.get_path("purelib", vars={"base": str(project_venv)}))
    purelib = host_purelib or str(project_site if project_site.is_dir() else sysconfig.get_path("purelib"))
    site_dir = Path(sysconfig.get_path("purelib", vars={"base": str(venv)}))
    link = site_dir / "_caho_host_site.pth"
    expected = f"import site; site.addsitedir({purelib!r})\n"
    if not link.exists() or link.read_text() != expected:
        with tempfile.NamedTemporaryFile("w", dir=site_dir, delete=False) as tmp:
            tmp.write(expected)
        os.chmod(tmp.name, 0o644)
        os.replace(tmp.name, link)
    probe = subprocess.run(PrivSep().wrap([str(py), "-c", "from pydantic import ValidationError"]), capture_output=True)
    if probe.returncode:
        raise SealError("The isolated Raven-Code editor cannot import pydantic. Check the worker's Raven environment.")
    return py


def sealed_paths_from_config(cfg: dict, base_dir: Path) -> list[Path]:
    iso = cfg.get("isolation") or {}
    out = []
    for raw in iso.get("sealed_paths") or []:
        p = Path(raw).expanduser()
        out.append(p if p.is_absolute() else (base_dir / p))
    return out


def privsep_from_config(cfg: dict, base_dir: Path) -> PrivSep:
    iso = cfg.get("isolation") or {}
    return PrivSep(
        uid=int(iso.get("sandbox_uid", 65534)),
        gid=int(iso.get("sandbox_gid", 65534)),
        sealed_paths=sealed_paths_from_config(cfg, base_dir),
    )


def main(argv: Iterable[str] | None = None) -> int:
    """``python -m caho.runtime.privsep --config <yaml> [--apply]``: report (or seal) exposure."""
    import yaml

    ap = argparse.ArgumentParser(prog="caho-privsep")
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--apply", action="store_true", help="seal the configured paths (chmod go-rwx)")
    args = ap.parse_args(list(argv) if argv is not None else None)
    cfg_path = args.config.resolve()
    ps = privsep_from_config(yaml.safe_load(cfg_path.read_text(encoding="utf-8")), cfg_path.parent)
    if args.apply:
        for p in ps.seal():
            print(f"sealed   {p}")
    exposed = set(ps.exposed_paths())
    for p in ps.resolved_sealed():
        print(f"{'EXPOSED' if p in exposed else 'sealed '}  {p}")
    return 1 if exposed else 0


if __name__ == "__main__":
    raise SystemExit(main())
