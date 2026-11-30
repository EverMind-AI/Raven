"""Two paint facts of the Skills & Tools page, measured in Chromium.

The centered detail card floats ``#dClose`` on an absolutely positioned header
whose title is blank -- ``.detail header:has(b:empty)`` in ``page.css`` -- and the
card's identity row (``.skillsTools-dhead``) paints over the same corner. While
both carried ``z-index: 1`` the later element in document order won the hit, so a
click on the close button's centre landed on the header's padding box and the
modal stayed open. happy-dom lays nothing out and applies no stylesheet, so the
unit gates beside the stylesheet can read the declarations but not the hit;
this file renders the modal markup under the two real sheets (in the order
``build.py`` splices them) and asks Chromium which element ``elementFromPoint``
returns, then clicks that point.

The same browser is what can see the dark-theme glow on an active switch: a
computed shadow is produced by a style engine, and ``--set-glow`` has a different
value in the dark blocks, so the page's own sheet is the only source.

It is wired to the ``web-browser`` CI job, whose runner ships a system Chrome.
Without a browser it skips with the reason, except under ``CI``, where a skip
would leave both facts unmeasured on every push and so fails instead.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Browser, Page, sync_playwright  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.slow(reason="Launches a real Chromium.")]

REPO = Path(__file__).resolve().parents[2]
SHEETS = (
    REPO / "ui-web" / "src" / "styles" / "page.css",
    REPO / "ui-web" / "src" / "features" / "skillsTools" / "styles.css",
)

PAGE = """<!doctype html>
<html lang="en" {theme}><head><meta charset="utf-8"><style>{sheet}</style></head>
<body style="margin:0">
<aside class="detail" id="detail" data-open="true" data-owner="skillsTools" role="dialog" aria-modal="true">
  <div class="dpanel">
    <header><b id="dTitle"></b><button class="dx" id="dClose" aria-label="Close">
      <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>
    </button></header>
    <div class="body" id="dBody">
      <div class="skillsTools-sheet" role="document" aria-label="alpha-skill">
        <div class="skillsTools-dglow" aria-hidden="true"></div>
        <div class="skillsTools-dhead">
          <span class="skillsTools-itile" data-tone="amber" data-size="lg" aria-hidden="true"></span>
          <div class="skillsTools-dmeta">
            <h3 class="mono">alpha-skill</h3>
            <div class="skillsTools-ctags"><span class="skillsTools-pill" data-tone="teal">Project</span></div>
          </div>
          <button type="button" id="swi" class="skillsTools-swi" role="switch" aria-checked="true" aria-label="alpha-skill"></button>
        </div>
        <div class="skillsTools-dbody">
          <span id="swiFixed" class="skillsTools-swi skillsTools-swi-fixed" role="switch" aria-checked="true" aria-disabled="true" aria-label="builtin"></span>
        </div>
      </div>
    </div>
  </div>
</aside>
</body></html>"""

MEASURE = """() => {
  const close = document.getElementById('dClose')
  const r = close.getBoundingClientRect()
  const x = r.left + r.width / 2, y = r.top + r.height / 2
  const hit = document.elementFromPoint(x, y)
  const dhead = document.querySelector('.skillsTools-dhead').getBoundingClientRect()
  return {
    point: [x, y],
    closeBox: [r.left, r.top, r.width, r.height],
    dheadBox: [dhead.left, dhead.top, dhead.width, dhead.height],
    pointOverDhead: x >= dhead.left && x <= dhead.right && y >= dhead.top && y <= dhead.bottom,
    hit: hit ? (hit.id ? '#' + hit.id : String(hit.className)) : null,
    hitInClose: hit !== null && close.contains(hit),
    glow: getComputedStyle(document.getElementById('swi')).boxShadow,
    fixedGlow: getComputedStyle(document.getElementById('swiFixed')).boxShadow,
  }
}"""


def _unavailable(reason: str) -> NoReturn:
    if os.environ.get("CI"):
        pytest.fail(f"Chromium unavailable under CI, which must measure these facts: {reason}")
    pytest.skip(f"Chromium unavailable: {reason}")


def _chrome_executable() -> str | None:
    """A system Chrome first, the way the CI runner carries one.

    Locally the playwright package may have its own browser installed instead,
    which is why a missing PATH name falls back to launching without a path.
    """
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    executable = _chrome_executable()
    with sync_playwright() as pw:
        try:
            launched = pw.chromium.launch(executable_path=executable, args=["--no-sandbox", "--disable-gpu"])
        except Exception as exc:  # noqa: BLE001 - any launch failure means no browser to measure with
            _unavailable(str(exc))
        yield launched
        launched.close()


@pytest.fixture
def page(browser: Browser) -> Iterator[Page]:
    context = browser.new_context(viewport={"width": 900, "height": 700}, reduced_motion="reduce")
    yield context.new_page()
    context.close()


def _measure(page: Page, theme: str = "") -> dict:
    sheet = "\n".join(p.read_text(encoding="utf-8") for p in SHEETS)
    page.set_content(PAGE.format(sheet=sheet, theme=theme))
    return page.evaluate(MEASURE)


def test_the_fixture_still_names_the_markup_the_components_write() -> None:
    """The modal markup below is written by hand; a rename must not hollow it.

    The hit test is only about the two sheets, so the fixture is the markup the
    components render today. If a class or id moves in the sources, this fails
    rather than letting the next browser test measure a page that no longer
    exists.
    """
    app = (REPO / "ui-web" / "src" / "App.tsx").read_text(encoding="utf-8")
    modal = (REPO / "ui-web" / "src" / "features" / "skillsTools" / "DetailModal.tsx").read_text(encoding="utf-8")
    parts = (REPO / "ui-web" / "src" / "features" / "skillsTools" / "Parts.tsx").read_text(encoding="utf-8")
    assert 'id="dClose"' in app
    assert 'className="detail"' in app
    assert 'className="skillsTools-dhead"' in modal
    assert 'className="skillsTools-swi"' in parts
    assert "skillsTools-swi-fixed" in parts


def test_the_close_button_takes_the_click_at_its_centre(page: Page) -> None:
    m = _measure(page)

    assert m["closeBox"][2:] == [30, 30], m
    assert m["pointOverDhead"] is True, m
    assert m["hitInClose"] is True, m

    page.evaluate(
        "document.getElementById('dClose').addEventListener('click', () => { document.body.dataset.closed = '1' })"
    )
    page.mouse.click(*m["point"])
    assert page.evaluate("document.body.dataset.closed") == "1", m


def test_the_dark_theme_gives_an_active_switch_its_glow_and_not_a_locked_one(page: Page) -> None:
    m = _measure(page, theme='data-theme="dark"')
    assert m["glow"] == "rgba(233, 180, 76, 0.58) 0px 0px 14px 0px", m
    assert m["fixedGlow"] == "none", m


def test_the_glow_is_only_the_dark_theme(page: Page) -> None:
    m = _measure(page)
    assert m["glow"] == "rgba(252, 191, 78, 0.58) 0px 0px 0px 0px", m
    assert m["fixedGlow"] == "none", m
