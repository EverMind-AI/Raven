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

INSTALL_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><style>{sheet}</style></head>
<body style="margin:0">
<dialog class="skillsTools-dlg" open>
  <div class="skillsTools-dlg-box">
    <header class="skillsTools-dlg-head">
      <div class="skillsTools-dlg-meta"><h2 class="skillsTools-dlg-title">sql-style</h2></div>
    </header>
    <div class="skillsTools-dlg-body" id="dlgBody">
      <fieldset class="skillsTools-choices">
        <label class="skillsTools-choice">
          <input type="radio" name="scope" value="global" checked>
          <div>
            <div class="skillsTools-choice-t">Global</div>
            <div class="skillsTools-choice-p mono">~/.raven/workspace/skills/sql-style</div>
            <div class="skillsTools-choice-h">Install into the workspace pool</div>
          </div>
        </label>
        <label class="skillsTools-choice" id="projChoice">
          <input type="radio" id="projRadio" name="scope" value="project">
          <div>
            <div class="skillsTools-choice-t">Project</div>
            <div class="skillsTools-choice-p mono">/work/raven/.agents/skills/sql-style</div>
            <div class="skillsTools-choice-h">Install into the chosen project</div>
            <div class="skillsTools-choice-proj">
              <div class="skillsTools-proj-picker">
                <button type="button" class="skillsTools-btn skillsTools-btn-sm" id="pickerBtn">Change folder</button>
                <div class="skillsTools-proj-pop" id="pop" role="dialog" aria-label="Choose a project folder" tabindex="-1">
                  <div class="skillsTools-proj-browser">
                    <div class="skillsTools-proj-bnav">
                      <button type="button" class="skillsTools-proj-navbtn" id="homeBtn" title="Home" aria-label="Home">H</button>
                      <button type="button" class="skillsTools-proj-navbtn" id="upBtn" title="Up" aria-label="Up" disabled>U</button>
                      <input class="skillsTools-proj-binput mono" type="text" value="/work/raven" title="/work/raven" aria-label="Folder path">
                    </div>
                    <div class="skillsTools-proj-blist">
                      <ul class="skillsTools-proj-brows">
                        <li><button type="button" class="skillsTools-proj-brow"><span class="skillsTools-proj-bname">.agents</span></button></li>
                        <li><button type="button" class="skillsTools-proj-brow"><span class="skillsTools-proj-bname">src</span></button></li>
                      </ul>
                    </div>
                    <div class="skillsTools-proj-bfoot">
                      <button type="button" class="skillsTools-btn skillsTools-btn-ghost">Back</button>
                      <button type="button" class="skillsTools-btn skillsTools-btn-primary" id="useBtn" disabled>Use this folder</button>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </label>
      </fieldset>
    </div>
  </div>
</dialog>
</body></html>"""

MEASURE_INSTALL = """() => {
  const body = document.getElementById('dlgBody')
  const pop = document.getElementById('pop')
  const home = document.getElementById('homeBtn')
  const radio = document.getElementById('projRadio')
  const effectiveOpacity = (el) => {
    let o = 1
    for (let n = el; n instanceof Element; n = n.parentElement) o *= Number(getComputedStyle(n).opacity)
    return o
  }
  const br = body.getBoundingClientRect()
  const pr = pop.getBoundingClientRect()
  const openOpacity = effectiveOpacity(pop)
  radio.disabled = true
  const radioDisabledOpacity = effectiveOpacity(pop)
  radio.disabled = false
  /* The body scrolls vertically to reach the open popover; horizontal
     scrollLeft stays at zero and cannot recover a left overhang. */
  body.scrollTop = body.scrollHeight
  const hr = home.getBoundingClientRect()
  const hit = document.elementFromPoint(hr.left + hr.width / 2, hr.top + hr.height / 2)
  return {
    bodyBox: [br.left, br.right],
    popBox: [pr.left, pr.right],
    bodyVertical: [br.top, br.bottom],
    popVertical: [pr.top, pr.bottom],
    homeBox: [hr.left, hr.top, hr.width, hr.height],
    hit: hit ? (hit.id ? '#' + hit.id : String(hit.className)) : null,
    bodyOverflowX: getComputedStyle(body).overflowX,
    scrollLeft: body.scrollLeft,
    scrollTop: body.scrollTop,
    homeHit: hit !== null && (hit === home || home.contains(hit)),
    openOpacity,
    radioDisabledOpacity,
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


def _measure_install(page: Page, width: int | None = None) -> dict:
    sheet = "\n".join(p.read_text(encoding="utf-8") for p in SHEETS)
    if width is not None:
        page.set_viewport_size({"width": width, "height": 700})
    page.set_content(INSTALL_PAGE.format(sheet=sheet))
    return page.evaluate(MEASURE_INSTALL)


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
    hub = (REPO / "ui-web" / "src" / "features" / "skillsTools" / "HubTab.tsx").read_text(encoding="utf-8")
    project = (REPO / "ui-web" / "src" / "features" / "skillsTools" / "ProjectSection.tsx").read_text(encoding="utf-8")
    assert 'id="dClose"' in app
    assert 'className="detail"' in app
    assert 'className="skillsTools-dhead"' in modal
    assert 'className="skillsTools-swi"' in parts
    assert "skillsTools-swi-fixed" in parts
    assert 'className="skillsTools-dlg-body"' in hub
    assert 'className="skillsTools-choice-proj"' in hub
    assert 'className="skillsTools-proj-picker"' in hub
    assert 'className="skillsTools-proj-pop"' in project
    assert 'className="skillsTools-proj-bnav"' in project
    assert 'className="skillsTools-proj-navbtn"' in project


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


def test_the_install_picker_popover_stays_inside_the_dialog_body(page: Page) -> None:
    """The dialog body scrolls vertically, so a popover aligned to its trigger's
    right edge overhangs the body's left clip edge where no scroll can reach it."""
    m = _measure_install(page)

    assert m["bodyOverflowX"] == "auto", m
    assert m["scrollLeft"] == 0, m
    assert m["popBox"][0] >= m["bodyBox"][0], m
    assert m["popBox"][1] <= m["bodyBox"][1], m
    assert m["homeHit"] is True, m


def test_the_install_picker_popover_is_not_dimmed_by_disabled_controls(page: Page) -> None:
    """A disabled Up/Use button or the disabled project radio must not multiply
    the choice's dimming onto the open popover."""
    m = _measure_install(page)

    assert m["openOpacity"] == 1, m
    assert m["radioDisabledOpacity"] == 1, m


def test_the_install_picker_popover_fits_the_dialog_body_on_a_narrow_viewport(page: Page) -> None:
    m = _measure_install(page, width=375)

    assert m["popBox"][0] >= m["bodyBox"][0], m
    assert m["popBox"][1] <= m["bodyBox"][1], m
    assert 0 <= m["popBox"][0] <= m["popBox"][1] <= 375, m
    assert m["homeHit"] is True, m
