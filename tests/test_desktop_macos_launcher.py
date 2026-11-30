"""The macOS app's launcher, against a fake `raven` CLI.

The launcher used to probe the gateway itself and run `raven web --stop` when
the probe came back empty -- which is also what a gateway that is still booting
looks like. It now hands the whole lifecycle to `raven web --print-url`, so the
contract worth testing is small: pass the mode through, print what the CLI
printed, and never signal a gateway from here.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "desktop" / "macos" / "scripts" / "launch.sh"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or not Path("/bin/sh").exists(),
    reason="the launcher is a POSIX shell script",
)


def _fake_raven(home: Path, *, stdout: str = "", stderr: str = "", code: int = 0, bin_dir: Path | None = None) -> None:
    """A `raven` on the launcher's search path, recording its arguments and cwd."""
    bin_dir = bin_dir or home / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    cli = bin_dir / "raven"
    cli.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$@" > "$HOME/raven-args"\n'
        'pwd -P > "$HOME/raven-cwd"\n'
        'printf \'%s\' "${RAVEN_HOME-__unset__}" > "$HOME/raven-home"\n'
        f"printf '%s' '{stdout}'\n"
        f"printf '%s' '{stderr}' >&2\n"
        f"exit {code}\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)


def _run(
    tmp_path: Path,
    *,
    path: str = "/usr/bin:/bin",
    cwd: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {
        "HOME": str(home),
        "PATH": path,
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["/bin/sh", str(LAUNCHER)],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=10,
        check=False,
    )


def test_it_prints_the_url_the_cli_minted(tmp_path: Path) -> None:
    url = "http://127.0.0.1:18792/auth#nonce"
    _fake_raven(tmp_path / "home", stdout=url)

    result = _run(tmp_path)

    assert result.returncode == 0
    assert result.stdout == url, "the window is handed exactly what the CLI minted"


def test_it_asks_for_the_url_and_nothing_else(tmp_path: Path) -> None:
    _fake_raven(tmp_path / "home", stdout="http://127.0.0.1:18792/auth#nonce")

    result = _run(tmp_path)

    assert result.returncode == 0
    args = (tmp_path / "home" / "raven-args").read_text(encoding="utf-8").splitlines()
    assert args == ["web", "--print-url"], "the launcher stopped driving the gateway itself"
    assert "--stop" not in args


def test_a_failed_launch_keeps_stdout_empty_and_the_reason_on_stderr(tmp_path: Path) -> None:
    _fake_raven(tmp_path / "home", stderr="No page is built.", code=1)

    result = _run(tmp_path)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "No page is built." in result.stderr


def test_a_missing_cli_is_reported_before_running_anything(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    result = _run(tmp_path)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "raven CLI not found" in result.stderr
    assert not (home / "raven-args").exists()


def test_the_caller_path_wins_over_the_fallback_directory(tmp_path: Path) -> None:
    """A stale uv-tool install in ~/.local/bin must not shadow the chosen CLI."""
    home = tmp_path / "home"
    _fake_raven(home, stdout="http://127.0.0.1:1000/auth#fallback")
    caller_bin = tmp_path / "caller-bin"
    caller_bin.mkdir()
    _fake_raven(home, stdout="http://127.0.0.1:2000/auth#chosen", bin_dir=caller_bin)

    result = _run(tmp_path, path=f"{caller_bin}:/usr/bin:/bin")

    assert result.returncode == 0
    assert result.stdout == "http://127.0.0.1:2000/auth#chosen"


@pytest.mark.parametrize("launch_cwd", ["/", "home"])
def test_a_launch_from_an_unusable_directory_moves_to_the_scratch_root(tmp_path: Path, launch_cwd: str) -> None:
    """`/` and `$HOME` are refused as serve session roots, so the launcher moves."""
    _fake_raven(tmp_path / "home", stdout="http://127.0.0.1:18792/auth#nonce")
    cwd = "/" if launch_cwd == "/" else str(tmp_path / launch_cwd)

    result = _run(tmp_path, cwd=cwd)

    assert result.returncode == 0
    assert result.stdout == "http://127.0.0.1:18792/auth#nonce"
    seen = (tmp_path / "home" / "raven-cwd").read_text(encoding="utf-8").strip()
    expected = (tmp_path / "home" / ".raven" / "tmp").resolve()
    assert Path(seen).resolve() == expected, f"{cwd} was kept as an unusable session root"


def test_a_project_launch_directory_is_left_alone(tmp_path: Path) -> None:
    """Sessions opened from a real project belong in that project, not the scratch root."""
    _fake_raven(tmp_path / "home", stdout="http://127.0.0.1:18792/auth#nonce")
    project = tmp_path / "project"
    project.mkdir()

    result = _run(tmp_path, cwd=str(project))

    assert result.returncode == 0
    seen = (tmp_path / "home" / "raven-cwd").read_text(encoding="utf-8").strip()
    assert Path(seen).resolve() == project.resolve()


def test_raven_home_outranks_the_default_instance_directory(tmp_path: Path) -> None:
    """An explicit RAVEN_HOME keeps its scratch root beside that instance."""
    _fake_raven(tmp_path / "home", stdout="http://127.0.0.1:18792/auth#nonce")
    custom = tmp_path / "custom-home"

    result = _run(tmp_path, cwd="/", extra_env={"RAVEN_HOME": str(custom)})

    assert result.returncode == 0
    seen = (tmp_path / "home" / "raven-cwd").read_text(encoding="utf-8").strip()
    assert Path(seen).resolve() == (custom / "tmp").resolve()


def test_a_relative_raven_home_survives_the_working_directory_change(tmp_path: Path) -> None:
    """The CLI must keep resolving the same RAVEN_HOME after the launcher moves."""
    home = tmp_path / "home"
    custom = home / "custom-home"
    _fake_raven(home, stdout="http://127.0.0.1:18792/auth#nonce")

    result = _run(tmp_path, cwd=str(home), extra_env={"RAVEN_HOME": "custom-home"})

    assert result.returncode == 0
    seen = (home / "raven-home").read_text(encoding="utf-8")
    assert Path(seen) == custom.resolve()


def test_a_tilde_raven_home_is_expanded_before_the_working_directory_change(tmp_path: Path) -> None:
    """A literal `~/` becomes `$HOME/`, not a directory named `~` under it."""
    home = tmp_path / "home"
    _fake_raven(home, stdout="http://127.0.0.1:18792/auth#nonce")

    result = _run(tmp_path, cwd=str(home), extra_env={"RAVEN_HOME": "~/custom-home"})

    assert result.returncode == 0
    seen = (home / "raven-home").read_text(encoding="utf-8")
    assert Path(seen).resolve() == (home / "custom-home").resolve()


def test_a_symlinked_home_is_resolved_before_the_unusable_directory_check(tmp_path: Path) -> None:
    """`pwd -P` is physical, so a home reached through a symlink must match too."""
    real = tmp_path / "real-home"
    real.mkdir()
    link = tmp_path / "home-link"
    link.symlink_to(real, target_is_directory=True)
    _fake_raven(real, stdout="http://127.0.0.1:18792/auth#nonce")

    result = _run(tmp_path, cwd=str(link), extra_env={"HOME": str(link)})

    assert result.returncode == 0
    seen = (real / "raven-cwd").read_text(encoding="utf-8").strip()
    assert Path(seen).resolve() == (real / ".raven" / "tmp").resolve()


def test_a_symlinked_raven_home_is_resolved_before_the_unusable_directory_check(tmp_path: Path) -> None:
    real = tmp_path / "real-instance"
    real.mkdir()
    link = tmp_path / "instance-link"
    link.symlink_to(real, target_is_directory=True)
    _fake_raven(tmp_path / "home", stdout="http://127.0.0.1:18792/auth#nonce")

    result = _run(tmp_path, cwd=str(link), extra_env={"RAVEN_HOME": str(link)})

    assert result.returncode == 0
    seen = (tmp_path / "home" / "raven-cwd").read_text(encoding="utf-8").strip()
    assert Path(seen).resolve() == (real / "tmp").resolve()


def test_a_relative_path_entry_survives_the_working_directory_change(tmp_path: Path) -> None:
    """The CLI is resolved to an absolute path before the launcher moves."""
    home = tmp_path / "home"
    _fake_raven(home, stdout="http://127.0.0.1:18792/auth#nonce", bin_dir=home / "bin")

    result = _run(tmp_path, path="bin:/usr/bin:/bin", cwd=str(home))

    assert result.returncode == 0
    assert result.stdout == "http://127.0.0.1:18792/auth#nonce"
