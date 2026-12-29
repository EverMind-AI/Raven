"""The shared page build entry: publish only a complete Rune bundle."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "build_web_page.sh"

_WEB_SH = """#!/bin/sh
set -eu
test "$1" = --out
mkdir -p "$2"
cd "$2"
if [ "${FAKE_RUNE_PARTIAL:-0}" = "1" ]; then
  printf '<html>partial</html>\\n' > index.html
  exit 0
fi
if [ "${FAKE_RUNE_FAIL:-0}" = "1" ]; then
  exit 1
fi
printf '<html>rune</html>\\n' > index.html
printf 'export default async () => {};\\n' > app.js
printf '\\000asm' > app_bg.wasm
"""


def _write_script(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(SCRIPT, root / "scripts" / "build_web_page.sh")
    (root / "desktop" / "rune").mkdir(parents=True)
    _write_script(root / "desktop" / "rune" / "web.sh", _WEB_SH)
    return root


def _bin(root: Path, *, rune: bool) -> Path:
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    script = '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$NPM_LOG"\nexit 0\n'
    _write_script(bin_dir / "npm", script)
    if rune:
        _write_script(bin_dir / "cargo", "#!/bin/sh\nexit 0\n")
        _write_script(bin_dir / "wasm-bindgen", "#!/bin/sh\nexit 0\n")
        _write_script(
            bin_dir / "rustup",
            '#!/bin/sh\ntest "${PWD##*/}" = rune || exit 1\ncase "$*" in\n  "target list --installed") echo wasm32-unknown-unknown ;;\nesac\nexit 0\n',
        )
    return bin_dir


def _run(root: Path, *, rune: bool, extra_env: dict[str, str] | None = None, args: list[str] | None = None):
    bin_dir = _bin(root, rune=rune)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "NPM_LOG": str(root / "npm.log"),
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["/bin/sh", str(root / "scripts" / "build_web_page.sh"), *(args or [])],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_builds_rune_when_the_toolchain_is_available(tmp_path: Path) -> None:
    root = _tree(tmp_path)

    result = _run(root, rune=True)

    assert result.returncode == 0, result.stderr
    assert (root / "desktop" / "rune" / "target" / "web" / "app_bg.wasm").is_file()
    assert not (root / "npm.log").exists()


def test_missing_toolchain_reports_requirements(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    result = _run(root, rune=False)
    assert result.returncode != 0
    assert "wasm32-unknown-unknown" in result.stderr
    assert not (root / "npm.log").exists()


def test_failure_or_partial_output_keeps_the_previous_build(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert _run(root, rune=True).returncode == 0
    out = tmp_path / "page"
    for flag, reason in (("FAIL", "Rune page build failed"), ("PARTIAL", "missing app.js")):
        result = _run(root, rune=True, extra_env={f"FAKE_RUNE_{flag}": "1"}, args=["--out", str(out)])
        assert result.returncode != 0
        assert reason in result.stderr
        assert not list(out.iterdir())
        assert (root / "desktop/rune/target/web/index.html").read_text() == "<html>rune</html>\n"
        assert not (root / "npm.log").exists()


def test_out_does_not_remove_existing_files(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    previous = tmp_path / "notes.txt"
    previous.write_text("keep", encoding="utf-8")
    result = _run(root, rune=True, args=["--out", str(tmp_path)])

    assert result.returncode == 2
    assert previous.read_text(encoding="utf-8") == "keep"


def test_out_copies_the_selected_rune_bundle(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    out = tmp_path / "page"

    result = _run(root, rune=True, args=["--out", str(out)])

    assert result.returncode == 0, result.stderr
    assert (out / "index.html").read_text(encoding="utf-8") == "<html>rune</html>\n"
    assert (out / "app.js").is_file()
    assert (out / "app_bg.wasm").is_file()


def test_make_build_uses_the_shared_page_entry() -> None:
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")

    assert "build-rune: build-page" in makefile
    assert "build: build-tui build-bridge build-page" in makefile
    assert "sh scripts/build_web_page.sh" in makefile


def test_docker_uses_the_shared_page_entry_and_installs_rune() -> None:
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (REPO / ".dockerignore").read_text(encoding="utf-8")

    assert "rustup target add wasm32-unknown-unknown" in dockerfile
    assert "sh scripts/build_web_page.sh --out /build/page-dist" in dockerfile
    assert "desktop/rune/target" in dockerignore
    assert "COPY desktop/rune ./desktop/rune" in dockerfile
    assert "COPY i18n ./i18n" in dockerfile
