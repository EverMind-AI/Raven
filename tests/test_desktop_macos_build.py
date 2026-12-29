"""Verify the native Rune app metadata, signing and CI deployment target."""

import plistlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNE = REPO / "desktop" / "rune"


def test_the_compiled_app_and_bundle_declare_the_same_version() -> None:
    build = (RUNE / "build.sh").read_text(encoding="utf-8")
    plist = plistlib.loads((RUNE / "Info.plist").read_bytes())
    assert f"MACOSX_DEPLOYMENT_TARGET={plist['LSMinimumSystemVersion']} cargo build --locked" in build
    assert f"Contents/MacOS/{plist['CFBundleExecutable']}" in build
    assert "codesign --verify --deep --strict" in build


def test_ci_checks_the_packaged_native_binary() -> None:
    workflow = (REPO / ".github/workflows/desktop.yml").read_text(encoding="utf-8")
    plist = plistlib.loads((RUNE / "Info.plist").read_bytes())
    assert "sh build.sh" in workflow
    assert "/usr/bin/vtool -show-build" in workflow
    assert f"minos {plist['LSMinimumSystemVersion']}" in workflow
    assert f"Contents/MacOS/{plist['CFBundleExecutable']}" in workflow
