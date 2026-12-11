"""A closing overlay leaves the tab order before its exit finishes, measured in Chromium.

``page.css`` keeps a closing overlay in the layout for ``--exit`` (150ms) so it
can leave rather than cut. During that window ``visibility`` is still
``visible``, and ``pointer-events: none`` blocks the pointer only -- without
``inert`` a reader who presses Tab right after Escape walks into controls that
are on their way out. The global reduced-motion and motion-off overrides zero
``transition-delay`` so that window does not exist at all there.

happy-dom lays nothing out and applies no stylesheet, so the vitest cases pin
which components write ``inert``; this file measures the engine's side: that
``inert`` removes a still-visible closing panel from the tab order, that the
same panel without it is reachable (the defect being fixed, so a passing
measurement is distinguishable from a measurement that sees nothing), and that
both motion-off modes hide the panel at once. It also measures that the session
search card keeps the top its open state gave it through the exit and a reopen.

It is wired to the ``web-browser`` CI job, whose runner ships a system Chrome.
Without a browser it skips with the reason, except under ``CI``, where a skip
would leave the facts unmeasured on every push and so fails instead.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.slow(reason="Launches a real Chromium.")]

REPO = Path(__file__).resolve().parents[2]
SHEET = REPO / "ui-web" / "src" / "styles" / "page.css"

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><style>{sheet}</style>
<style>:root {{ --exit: 5s; }}</style></head>
<body style="margin:0">
<button id="trigger">trigger</button>
<div class="menu" id="menu" data-overlay data-open="true"><button id="menuBtn">menu</button></div>
<span class="chrome-navfly-anch" style="position:relative">
  <div class="chrome-navfly" id="navfly" data-overlay data-open="true"><button id="flyBtn">fly</button></div>
</span>
<div class="pop" id="pop" data-overlay data-open="true"><button id="popBtn">pop</button></div>
<div class="veil" id="veil" data-overlay data-open="true"><div class="sheet"><button id="veilBtn">veil</button></div></div>
<button id="after">after</button>
</body></html>"""

CLOSE = """inert => {
  for (const panel of document.querySelectorAll('[data-overlay]')) {
    panel.dataset.open = 'false'
    if (inert) panel.setAttribute('inert', '')
    else panel.removeAttribute('inert')
  }
  document.getElementById('trigger').focus()
}"""

FIND = """<!doctype html>
<html><head><meta charset="utf-8"><style>{sheet}</style>
<style>:root {{ --exit: 5s; }}</style></head>
<body style="margin:0">
<div class="veil" id="findVeil" data-open="true">
  <div class="chrome-find-card">
    <div class="chrome-find-field"><input id="sfind"></div>
    <div class="chrome-find-count">3</div>
  </div>
</div>
</body></html>"""

SET_OPEN = """open => {
  document.getElementById('findVeil').dataset.open = open ? 'true' : 'false'
}"""

FIND_TOP = "() => document.querySelector('.chrome-find-card').offsetTop"

STATE = """() => {
  const visibility = {}
  for (const panel of document.querySelectorAll('[data-overlay]')) {
    visibility[panel.id] = getComputedStyle(panel).visibility
  }
  const active = document.activeElement
  return {
    visibility,
    active: active ? (active.id || active.tagName) : null,
    inOverlay: !!active && !!active.closest('[data-overlay]'),
  }
}"""


def _unavailable(reason: str) -> NoReturn:
    if os.environ.get("CI"):
        pytest.fail(f"Chromium unavailable under CI, which must measure these facts: {reason}")
    pytest.skip(f"Chromium unavailable: {reason}")


def _chrome_executable() -> str | None:
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as pw:
        try:
            launched = pw.chromium.launch(executable_path=_chrome_executable(), args=["--no-sandbox", "--disable-gpu"])
        except Exception as exc:  # noqa: BLE001 - any launch failure means no browser to measure with
            _unavailable(str(exc))
        yield launched
        launched.close()


@pytest.fixture
def context(browser: Browser) -> Iterator[BrowserContext]:
    made = browser.new_context(viewport={"width": 900, "height": 700})
    yield made
    made.close()


@pytest.fixture
def page(context: BrowserContext) -> Iterator[Page]:
    made = context.new_page()
    made.set_content(PAGE.format(sheet=SHEET.read_text(encoding="utf-8")))
    yield made


def _settle(page: Page) -> None:
    page.evaluate("() => new Promise((resolve) => requestAnimationFrame(() => resolve()))")


def _close(page: Page, *, inert: bool) -> dict:
    page.evaluate(CLOSE, inert)
    return page.evaluate(STATE)


def test_inert_keeps_a_closing_overlay_out_of_the_tab_order(page: Page) -> None:
    _settle(page)
    state = _close(page, inert=True)
    assert state["active"] == "trigger"
    assert set(state["visibility"].values()) == {"visible"}, "the exit is meant to keep running"

    page.keyboard.press("Tab")
    after = page.evaluate(STATE)
    assert after["inOverlay"] is False, after
    assert after["active"] == "after", after


def test_the_same_close_without_inert_is_reachable(page: Page) -> None:
    """The control: the measurement above must be able to see the defect."""
    _settle(page)
    _close(page, inert=False)
    page.keyboard.press("Tab")
    after = page.evaluate(STATE)
    assert after["inOverlay"] is True, after
    assert after["active"] == "menuBtn", after


@pytest.mark.parametrize("mode", ["reduce", "off"])
def test_motion_off_hides_a_closed_overlay_at_once(browser: Browser, mode: str) -> None:
    reduced = mode == "reduce"
    context = browser.new_context(
        viewport={"width": 900, "height": 700}, reduced_motion="reduce" if reduced else "no-preference"
    )
    try:
        page = context.new_page()
        page.set_content(PAGE.format(sheet=SHEET.read_text(encoding="utf-8")))
        if mode == "off":
            page.evaluate("() => { document.documentElement.dataset.motion = 'off' }")
        _settle(page)
        _close(page, inert=False)
        _settle(page)
        state = page.evaluate(STATE)
        assert set(state["visibility"].values()) == {"hidden"}, state

        page.keyboard.press("Tab")
        after = page.evaluate(STATE)
        assert after["inOverlay"] is False, after
        assert after["active"] == "after", after
    finally:
        context.close()


def test_the_search_card_keeps_its_place_through_the_exit(browser: Browser) -> None:
    """The card's top comes from its alignment, which applied only while open.

    The generic veil above is centred and has no open-only rule, so it cannot see
    this: the search card kept its 20vh top while ``data-open`` was true and fell
    back to the grid's centre for the exit, then jumped back on a reopen.
    ``offsetTop`` is the layout position, so the intended entrance transform is
    not part of the measurement.
    """
    context = browser.new_context(viewport={"width": 900, "height": 700})
    try:
        page = context.new_page()
        page.set_content(FIND.format(sheet=SHEET.read_text(encoding="utf-8")))
        _settle(page)
        opened = page.evaluate(FIND_TOP)
        assert opened == pytest.approx(140, abs=1), "20vh in a 700px window"

        page.evaluate(SET_OPEN, False)
        _settle(page)
        assert page.evaluate(FIND_TOP) == pytest.approx(opened, abs=1), "the exit keeps the card where it opened"

        page.evaluate(SET_OPEN, True)
        assert page.evaluate(FIND_TOP) == pytest.approx(opened, abs=1), "a reopen lands on the same spot"
    finally:
        context.close()
