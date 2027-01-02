"""A focus-raised hover pill carries a whole url, measured in Chromium.

The prose renderer puts a markdown link's destination on the shared hover pill
(`data-tip`, lib/prose.ts), and the placer marks a pill raised by focus with
`data-focus` (state/tooltip.ts). The pointer's form is one line and clips an
address wider than the pill; the focus form must instead wrap, so a reader who
cannot hover can read the whole url (`.tipp[data-focus]`, page.css).

happy-dom lays nothing out, so the unit cases can only pin the marker. This file
renders the pill's real markup under the real page.css and compares the boxes
Chromium draws: the focus pill has to break the url into more than one line and
leave none of it outside its box, while the pointer pill stays one clipped line.
A clamp, a max-height or a lost overflow-wrap added to the focus rule fails
here.

It is wired to the ``web-browser`` CI job, whose runner ships a system Chrome.
Without a browser it skips with the reason, except under ``CI``, where a skip
would leave this promise unmeasured on every push and so fails instead.
"""

from __future__ import annotations

import html
import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NoReturn

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Browser, Page, sync_playwright  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.slow(reason="Launches a real Chromium.")]

REPO = Path(__file__).resolve().parents[2]
SHEET = REPO / "ui-web" / "src" / "styles" / "page.css"

# Wider than the focus pill's 360px cap at any of the page's sans-serif sizes,
# so a one-line pill must clip it and a wrapped pill must take more than one
# line.
URL = (
    "https://github.com/EverMind-AI/Raven/pull/1593/files"
    "#diff-6b0d2f4a8c1e5f7a9b2d4c6e8f0a1b3c5d7e9f1a2b4c6d8e0f1a3b5c7d9e1f3a"
    "4b6c8d0e2f4a6b8c0d2e4f6a8b0c2d4e6f8a0b2c4d6e8f0a2b4c6d8e0f1a3b5c7d9e1f3a5"
)

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><style>{sheet}</style></head>
<body style="margin:0">
<div class="tipp" data-on="true" data-focus="{focus}" data-wrap="false" data-card="false"
     style="left:0;top:20px">{text}</div>
</body></html>"""

MEASURE = """() => {
  const pill = document.querySelector('.tipp')
  const cs = getComputedStyle(pill)
  const box = pill.getBoundingClientRect()
  const range = document.createRange()
  range.selectNodeContents(pill)
  const rects = [...range.getClientRects()]
  return {
    text: pill.textContent,
    width: box.width, height: box.height,
    clientWidth: pill.clientWidth, clientHeight: pill.clientHeight,
    scrollWidth: pill.scrollWidth, scrollHeight: pill.scrollHeight,
    whiteSpace: cs.whiteSpace, overflowWrap: cs.overflowWrap,
    overflow: cs.overflow, textOverflow: cs.textOverflow,
    lines: new Set(rects.map((r) => Math.round(r.top))).size,
    inside: rects.every((r) => r.left >= box.left - 0.5 && r.right <= box.right + 0.5),
    viewport: document.documentElement.clientWidth,
  }
}"""


def _unavailable(reason: str) -> NoReturn:
    if os.environ.get("CI"):
        pytest.fail(f"Chromium unavailable under CI, which must measure the pill: {reason}")
    pytest.skip(f"Chromium unavailable: {reason}")


WINDOWS_INSTALLS = (
    ("Google", "Chrome", "Application", "chrome.exe"),
    ("Microsoft", "Edge", "Application", "msedge.exe"),
)


def _chrome_executable() -> str | None:
    """The browser to measure with, by PATH name first and then by install path.

    A Linux host answers to `google-chrome` or `chromium` on PATH. Windows ships
    neither name -- the binary is `chrome.exe`, and the installer leaves it under
    Program Files without adding that directory to PATH. Looking the install
    paths up unconditionally keeps one code path for every host: on Linux they
    simply do not exist, and the PATH name above is what answers.
    """
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    for root in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
        if not root:
            continue
        for install in WINDOWS_INSTALLS:
            candidate = Path(root, *install)
            if candidate.is_file():
                return str(candidate)
    return None


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    executable = _chrome_executable()
    if executable is None:
        _unavailable("no google-chrome, chromium, chrome or msedge on PATH or under Program Files")
    with sync_playwright() as pw:
        try:
            launched = pw.chromium.launch(executable_path=executable, args=["--no-sandbox", "--disable-gpu"])
        except Exception as exc:  # noqa: BLE001 - any launch failure means no browser to measure with
            _unavailable(str(exc))
        yield launched
        launched.close()


@pytest.fixture
def new_page(browser: Browser) -> Iterator[Callable[[int, int], Page]]:
    contexts = []

    def make(width: int, height: int) -> Page:
        context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
        contexts.append(context)
        return context.new_page()

    yield make
    for context in contexts:
        context.close()


def _measure(page: Page, *, focus: bool) -> dict:
    sheet = SHEET.read_text(encoding="utf-8")
    page.set_content(PAGE.format(sheet=sheet, focus=str(focus).lower(), text=html.escape(URL)))
    return page.evaluate(MEASURE)


def test_the_focus_pill_wraps_the_whole_url(new_page: Callable[[int, int], Page]) -> None:
    page = new_page(1200, 800)
    m = _measure(page, focus=True)
    assert m["text"] == URL
    assert m["whiteSpace"] == "normal", m
    assert m["overflowWrap"] == "anywhere", m
    assert m["width"] == pytest.approx(min(360.0, m["viewport"] - 32), abs=0.5), m
    assert m["lines"] >= 2, m
    assert m["scrollWidth"] <= m["clientWidth"], m
    assert m["scrollHeight"] <= m["clientHeight"], m
    assert m["inside"], m


def test_the_focus_pill_wraps_inside_a_narrow_window(new_page: Callable[[int, int], Page]) -> None:
    page = new_page(320, 480)
    m = _measure(page, focus=True)
    # The pill keeps a 16px room edge on both sides, so its cap is viewport - 32.
    assert m["width"] == pytest.approx(min(360.0, m["viewport"] - 32), abs=0.5), m
    assert m["lines"] >= 2, m
    assert m["scrollWidth"] <= m["clientWidth"], m
    assert m["scrollHeight"] <= m["clientHeight"], m
    assert m["inside"], m


def test_the_pointer_pill_stays_one_clipped_line(new_page: Callable[[int, int], Page]) -> None:
    page = new_page(320, 480)
    m = _measure(page, focus=False)
    assert m["whiteSpace"] == "nowrap", m
    assert m["overflow"] == "hidden", m
    assert m["textOverflow"] == "ellipsis", m
    assert m["lines"] == 1, m
    assert m["scrollWidth"] > m["clientWidth"], m
