"""The shared page build entry: Rune first, legacy React fallback."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "build_web_page.sh"

_WEB_SH = """#!/bin/sh
set -eu
mkdir -p target/web
if [ "${FAKE_RUNE_PARTIAL:-0}" = "1" ]; then
  printf '<html>partial</html>\\n' > target/web/index.html
fi
if [ "${FAKE_RUNE_FAIL:-0}" = "1" ]; then
  exit 1
fi
printf '<html>rune</html>\\n' > target/web/index.html
printf 'export default async () => {};\\n' > target/web/app.js
printf '\\000asm' > target/web/app_bg.wasm
"""

_BUILD_PY = """from pathlib import Path
dist = Path(__file__).resolve().parent / "dist"
dist.mkdir(exist_ok=True)
(dist / "index.html").write_text("react", encoding="utf-8")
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
    (root / "ui-web").mkdir(parents=True)
    _write_script(root / "desktop" / "rune" / "web.sh", _WEB_SH)
    _write_script(root / "ui-web" / "build.py", _BUILD_PY)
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
        "RAVEN_UI": "auto",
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


def test_auto_prefers_rune_when_the_toolchain_is_available(tmp_path: Path) -> None:
    root = _tree(tmp_path)

    result = _run(root, rune=True)

    assert result.returncode == 0, result.stderr
    assert (root / "desktop" / "rune" / "target" / "web" / "app_bg.wasm").is_file()
    assert not (root / "ui-web" / "dist").exists()
    assert not (root / "npm.log").exists()


def test_auto_falls_back_to_react_without_the_rune_toolchain(tmp_path: Path) -> None:
    root = _tree(tmp_path)

    result = _run(root, rune=False)

    assert result.returncode == 0, result.stderr
    assert (root / "ui-web" / "dist" / "index.html").read_text(encoding="utf-8") == "react"
    assert "Rune wasm toolchain not found" in result.stderr


def test_auto_falls_back_to_react_when_the_rune_build_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    out = tmp_path / "page"

    result = _run(
        root,
        rune=True,
        extra_env={"FAKE_RUNE_FAIL": "1", "FAKE_RUNE_PARTIAL": "1"},
        args=["--out", str(out)],
    )

    assert result.returncode == 0, result.stderr
    assert "falling back to the legacy React page" in result.stderr
    assert (out / "index.html").read_text(encoding="utf-8") == "react"
    assert not (root / "desktop" / "rune" / "target" / "web").exists()


def test_react_mode_skips_rune_even_with_the_toolchain(tmp_path: Path) -> None:
    root = _tree(tmp_path)

    result = _run(root, rune=True, extra_env={"RAVEN_UI": "react"})

    assert result.returncode == 0, result.stderr
    assert (root / "ui-web" / "dist" / "index.html").is_file()
    assert not (root / "desktop" / "rune" / "target" / "web").exists()


def test_react_selection_supersedes_an_existing_rune_build(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert _run(root, rune=True).returncode == 0
    result = _run(root, rune=True, extra_env={"RAVEN_UI": "react"})

    assert result.returncode == 0, result.stderr
    target = root / "desktop" / "rune" / "target"
    assert not (target / "web").exists()
    assert next(target.glob("previous-web.*/web/app_bg.wasm")).read_bytes() == b"\0asm"
    assert (root / "ui-web" / "dist" / "index.html").read_text(encoding="utf-8") == "react"


def test_out_does_not_remove_existing_files(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    previous = tmp_path / "notes.txt"
    previous.write_text("keep", encoding="utf-8")
    result = _run(root, rune=True, args=["--out", str(tmp_path)])

    assert result.returncode == 2
    assert previous.read_text(encoding="utf-8") == "keep"


def test_rune_mode_fails_when_rune_is_unavailable(tmp_path: Path) -> None:
    root = _tree(tmp_path)

    result = _run(root, rune=False, extra_env={"RAVEN_UI": "rune"})

    assert result.returncode != 0
    assert not (root / "ui-web" / "dist").exists()


def test_out_copies_the_selected_rune_bundle(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    out = tmp_path / "page"

    result = _run(root, rune=True, args=["--out", str(out)])

    assert result.returncode == 0, result.stderr
    assert (out / "index.html").read_text(encoding="utf-8") == "<html>rune</html>\n"
    assert (out / "app.js").is_file()
    assert (out / "app_bg.wasm").is_file()


def test_unknown_ui_mode_is_rejected(tmp_path: Path) -> None:
    root = _tree(tmp_path)

    result = _run(root, rune=True, extra_env={"RAVEN_UI": "webpack"})

    assert result.returncode == 2
    assert "RAVEN_UI must be auto, rune or react" in result.stderr


def test_make_build_uses_the_shared_page_entry() -> None:
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")

    assert "RAVEN_UI ?= auto" in makefile
    assert "build: build-tui build-bridge build-page" in makefile
    assert "sh scripts/build_web_page.sh" in makefile


def test_docker_uses_the_shared_page_entry_and_keeps_react_fallback() -> None:
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (REPO / ".dockerignore").read_text(encoding="utf-8")

    assert "ARG RAVEN_UI=auto" in dockerfile
    assert "sh scripts/build_web_page.sh --out /build/page-dist" in dockerfile
    assert "COPY --from=web /build/page-dist /app/web-dist" in dockerfile
    assert "RAVEN_DIST_ROOT=/app/web-dist" in dockerfile
    assert "desktop/rune/target" in dockerignore
    assert "COPY desktop/rune ./desktop/rune" in dockerfile
    assert 'docker build --build-arg RAVEN_UI="$(RAVEN_UI)"' in (REPO / "Makefile").read_text(encoding="utf-8")
    nginx = (REPO / "docker/nginx/raven.conf.template").read_text(encoding="utf-8")
    assert "application/wasm wasm" in nginx
    assert "application/manifest+json webmanifest" in nginx
    assert 'add_header Cache-Control "no-cache"' in nginx
