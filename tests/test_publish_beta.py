"""Publish-boundary gate for the beta wheel.

``_verify_wheel`` is the last thing between a mis-built wheel and the channel
testers install from. Each check exists for an artifact that degrades quietly:
a missing bundle or page still installs and still starts, a missing sub-agent
tree just reports an empty installation, and a leaked secrets file is invisible
until someone unzips the wheel.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from scripts.publish_beta import PublishError, _verify_wheel

_COMPLETE = (
    "raven/__init__.py",
    "raven/ui-tui/dist/entry.js",
    "raven/ui/dist/index.html",
    "raven/ui/dist/app.js",
    "raven/ui/dist/app_bg.wasm",
    "raven/ui/dist/manifest.webmanifest",
    "raven/ui/dist/sw.js",
    "raven/ui/dist/pwa/icon-192.png",
    "raven/ui/dist/pwa/icon-512.png",
    "raven/ui/dist/Inter-Regular.ttf",
    "raven/ui/dist/snippets/rune/src/platform/web/bridge.js",
    "raven/agents/raven-code/run.py",
    "raven/agents/raven-code/subagent.json",
    "raven/agents/raven-code/.env.example",
)


def _wheel(tmp_path: Path, names: tuple[str, ...]) -> Path:
    path = tmp_path / "raven-0.0.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, "x")
    return path


def test_a_complete_wheel_passes(tmp_path: Path) -> None:
    _verify_wheel(_wheel(tmp_path, _COMPLETE))


@pytest.mark.parametrize(
    ("dropped", "message"),
    [
        ("raven/ui-tui/dist/entry.js", "entry.js missing"),
        ("raven/ui/dist/index.html", "index.html missing"),
        ("raven/ui/dist/app.js", "page assets missing"),
        ("raven/ui/dist/app_bg.wasm", "Rune wasm missing"),
        ("raven/ui/dist/sw.js", "Rune PWA file missing"),
        ("raven/ui/dist/pwa/icon-192.png", "Rune PWA file missing"),
        ("raven/ui/dist/snippets/rune/src/platform/web/bridge.js", "page assets missing"),
        ("raven/agents/raven-code/subagent.json", "agent products missing"),
    ],
)
def test_each_missing_artifact_is_refused(tmp_path: Path, dropped: str, message: str) -> None:
    names = tuple(name for name in _COMPLETE if name != dropped)

    with pytest.raises(PublishError, match=message):
        _verify_wheel(_wheel(tmp_path, names))


def test_a_leaked_secrets_file_is_refused(tmp_path: Path) -> None:
    """The tree is read from git's index so this cannot happen upstream. It is
    still refused here: the cost of that rule being wrong once is a provider key
    published to everyone who installs the build."""
    names = (*_COMPLETE, "raven/agents/raven-code/.env")

    with pytest.raises(PublishError, match="secrets leaked"):
        _verify_wheel(_wheel(tmp_path, names))


def test_the_template_beside_it_is_not_mistaken_for_one(tmp_path: Path) -> None:
    """``.env.example`` carries no value and ships; the check must not eat it,
    or every correctly built wheel is refused."""
    _verify_wheel(_wheel(tmp_path, _COMPLETE))

    with pytest.raises(PublishError, match="secrets leaked"):
        _verify_wheel(_wheel(tmp_path, (*_COMPLETE, "raven/agents/raven-code/.env.local")))


def test_node_modules_is_still_refused(tmp_path: Path) -> None:
    names = (*_COMPLETE, "raven/ui-tui/node_modules/react/index.js")

    with pytest.raises(PublishError, match="node_modules leaked"):
        _verify_wheel(_wheel(tmp_path, names))


def test_the_plugin_list_names_each_wheel_by_its_distribution(tmp_path: Path) -> None:
    """The upgrade helper installs `name @ url` lines; the name is derived from
    the wheel filename so the list can only name what was built."""
    from scripts.publish_beta import _plugin_list

    wheels = [tmp_path / "everos_memory-1.2.0-py3-none-any.whl", tmp_path / "ppt_engine-0.2.0-py3-none-any.whl"]

    text = _plugin_list(wheels, "https://gitlab.example/generic/raven/0.1.4b1")

    assert text == (
        "everos-memory @ https://gitlab.example/generic/raven/0.1.4b1/everos_memory-1.2.0-py3-none-any.whl\n"
        "ppt-engine @ https://gitlab.example/generic/raven/0.1.4b1/ppt_engine-0.2.0-py3-none-any.whl\n"
    )
