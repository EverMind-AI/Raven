"""Paint facts of the Memory page banner, measured in Chromium.

The banner is a gradient card with text over it, a figure column that comes and
goes with the page's width, a height that compacts in a short window, and a
list under it that has to keep five rows in view. happy-dom lays nothing out and
applies no stylesheet, so the unit gates can read the declarations but none of
these facts. This file renders the banner's static markup under the two real
sheets (in the order ``build.py`` splices them: ``page.css``, then the domains'
sheets) and asks Chromium.

Contrast is measured from pixels: the banner is painted with its text made
transparent, and the background under each text box is sampled from that
screenshot, so the gradient is whatever the engine drew rather than a copy of its
stops. Each text colour, alpha and opacity included, is composited over those
samples and the WCAG ratio is taken against the worst of them.

It is wired to the ``web-browser`` CI job, whose runner ships a system Chrome.
Without a browser it skips with the reason, except under ``CI``, where a skip
would leave these facts unmeasured on every push and so fails instead.
"""

from __future__ import annotations

import base64
import json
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
    REPO / "ui-web" / "src" / "features" / "memory" / "styles.css",
)

CATALOGUE = json.loads((REPO / "i18n" / "messages.json").read_text(encoding="utf-8"))["ui"]


def _copy(lang: str) -> dict:
    """The banner's words in one language, read from the catalogue the page itself ships."""

    def text(key: str) -> str:
        return CATALOGUE[key][lang]

    before, _, after = text("gui.mem.hero_title").partition("{accent}")
    return {
        "title": text("gui.mem.title"),
        "eyebrow": text("gui.mem.hero_eyebrow").replace("{source}", text("gui.mem.src_local")),
        "before": before,
        "accent": text("gui.mem.hero_title_accent"),
        "after": after,
        "sub": text("gui.mem.hero_sub"),
        "kinds": [text(f"gui.mem.tab_{k}") for k in ("episode", "profile", "case", "skill")],
        "hint": text("gui.mem.hint_episode"),
        "search": text("gui.mem.search_ph"),
    }


EN = _copy("en")
ZH = _copy("zh")
COUNTS = ["2,329", "1", "148", "50"]
DASHES = ["\u2014"] * 4
WIDE_COUNTS = ["12,345"] * 4


def _page_html(copy: dict, counts: list[str], *, disabled: bool = False, pressed: int | None = 0) -> str:
    accent = f'<span class="memhero-accent">{copy["accent"]}</span>' if copy["accent"] else ""
    eyebrow = f'<div class="memhero-eyebrow">{copy["eyebrow"]}</div>' if copy["eyebrow"] else ""
    kpis = "".join(
        f'<button type="button" class="memkpi" aria-pressed="{"true" if pressed == i else "false"}"'
        f"{' disabled' if disabled else ''}>"
        f'<span class="memkpi-v">{counts[i]}</span> <span class="memkpi-k">{copy["kinds"][i]}</span></button>'
        for i in range(4)
    )
    rows = "".join(
        f'<div class="two-pane-row" aria-current="{"true" if i == 0 else "false"}">'
        f'<button type="button" class="two-pane-hit"><span class="two-pane-txt">'
        f'<span class="nm">Memory number {i}</span><span class="ds">A short line about memory {i}</span></span>'
        f'<span class="two-pane-when">Dec {i + 1} 09:30</span></button></div>'
        for i in range(10)
    )
    return f"""
<section class="page" id="memoryPage" data-open="true"><header><h2>{copy["title"]}</h2></header>
<div class="work"><div class="wrap" id="memoryBody"><div class="memory-page">
  <div class="page-bar"><h2 class="page-bar-title">{copy["title"]}</h2></div>
  <div class="memhero">
    <div class="memhero-txt">
      {eyebrow}
      <h3 class="memhero-title">{copy["before"]}{accent}{copy["after"]}</h3>
      <p class="memhero-sub">{copy["sub"]}</p>
      <div class="memkpis">{kpis}</div>
    </div>
    <canvas class="memfig" aria-hidden="true"></canvas>
  </div>
  <div class="two-pane">
    <div class="two-pane-side">
      <div class="memnote">{copy["hint"]}</div>
      <div class="two-pane-find"><div class="two-pane-search"><input placeholder="{copy["search"]}"></div></div>
      <div class="two-pane-list">{rows}</div>
      <div class="memnote">10 total</div>
    </div>
    <div class="two-pane-main">Pick a memory</div>
  </div>
</div></div></div></section>"""


DOC = """<!doctype html>
<html lang="{lang}" {theme}><head><meta charset="utf-8"><style>{sheet}</style></head>
<body style="margin:0">{body}</body></html>"""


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
    executable = _chrome_executable()
    with sync_playwright() as pw:
        try:
            launched = pw.chromium.launch(executable_path=executable, args=["--no-sandbox", "--disable-gpu"])
        except Exception as exc:  # noqa: BLE001 - any launch failure means no browser to measure with
            _unavailable(str(exc))
        yield launched
        launched.close()


@pytest.fixture
def new_page(browser: Browser) -> Iterator:
    contexts = []

    def make(width: int, height: int) -> Page:
        context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
        contexts.append(context)
        return context.new_page()

    yield make
    for context in contexts:
        context.close()


def _load(
    page: Page,
    copy: dict = EN,
    counts: list[str] = COUNTS,
    *,
    lang: str = "en",
    disabled: bool = False,
    pressed: int | None = 0,
) -> None:
    sheet = "\n".join(p.read_text(encoding="utf-8") for p in SHEETS)
    body = _page_html(copy, counts, disabled=disabled, pressed=pressed)
    page.set_content(DOC.format(sheet=sheet, body=body, lang=lang, theme=""))


def test_the_fixture_still_names_the_markup_the_components_write() -> None:
    hero = (REPO / "ui-web" / "src" / "features" / "memory" / "MemoryHero.tsx").read_text(encoding="utf-8")
    page = (REPO / "ui-web" / "src" / "features" / "memory" / "MemoryPage.tsx").read_text(encoding="utf-8")
    pane = (REPO / "ui-web" / "src" / "components" / "TwoPane.tsx").read_text(encoding="utf-8")
    for cls in ("memhero", "memhero-txt", "memhero-eyebrow", "memhero-title", "memhero-accent", "memhero-sub"):
        assert f'className="{cls}"' in hero, cls
    for cls in ("memkpis", "memkpi", "memkpi-v", "memkpi-k"):
        assert f'className="{cls}"' in hero, cls
    assert "<MemoryFigure" in hero
    assert 'className="memory-page"' in page
    assert 'className="memnote"' in page
    for cls in ("two-pane-side", "two-pane-list", "two-pane-row", "two-pane-hit", "two-pane-when"):
        assert cls in pane, cls


TEXTS = ".memhero-eyebrow, .memhero-title, .memhero-accent, .memhero-sub, .memkpi-v, .memkpi-k"


def _measure_contrast(page: Page) -> list[dict]:
    """Worst WCAG ratio of every banner text over the pixels the engine painted behind it."""
    colours = page.evaluate(
        """(sel) => [...document.querySelectorAll(sel)].map((el) => {
          let o = 1
          for (let n = el; n && n.nodeType === 1; n = n.parentElement) o *= Number(getComputedStyle(n).opacity)
          const rg = document.createRange(); rg.selectNodeContents(el)
          const r = rg.getBoundingClientRect()
          return {cls: el.className, text: el.textContent.trim().slice(0, 24), color: getComputedStyle(el).color,
                  opacity: o, box: [r.left, r.top, r.width, r.height]}
        })""",
        TEXTS,
    )
    page.add_style_tag(content=".memhero, .memhero * { color: transparent !important; }")
    shot = base64.b64encode(page.screenshot()).decode()
    results = page.evaluate(
        """async ({shot, colours}) => {
  const lin = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }
  const lum = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
  const img = new Image()
  img.src = 'data:image/png;base64,' + shot
  await img.decode()
  const cv = document.createElement('canvas')
  cv.width = img.width; cv.height = img.height
  const cx = cv.getContext('2d', { willReadFrequently: true })
  cx.drawImage(img, 0, 0)
  const out = []
  for (const c of colours) {
    const p = c.color.match(/rgba?\\(([^)]+)\\)/)[1].split(/[ ,/]+/).filter(Boolean).map(Number)
    const alpha = (p.length > 3 ? p[3] : 1) * c.opacity
    const [left, top, w, h] = c.box
    let worst = Infinity
    for (let i = 0; i <= 6; i++) for (let j = 0; j <= 2; j++) {
      const x = Math.min(img.width - 1, Math.round(left + (w - 1) * i / 6))
      const y = Math.round(top + (h - 1) * (0.2 + 0.3 * j))
      const d = cx.getImageData(x, y, 1, 1).data
      const mix = (f, b) => f * alpha + b * (1 - alpha)
      const l1 = lum(mix(p[0], d[0]), mix(p[1], d[1]), mix(p[2], d[2]))
      const l2 = lum(d[0], d[1], d[2])
      worst = Math.min(worst, (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05))
    }
    out.push({cls: c.cls, text: c.text, alpha, ratio: worst})
  }
  return out
}""",
        {"shot": shot, "colours": colours},
    )
    return results


@pytest.mark.parametrize(
    ("label", "copy", "lang", "counts", "disabled", "pressed"),
    [
        ("en", EN, "en", COUNTS, False, 0),
        ("en-dashes", EN, "en", DASHES, True, None),
        ("zh", ZH, "zh", COUNTS, False, 2),
        ("zh-dashes", ZH, "zh", DASHES, True, None),
    ],
)
def test_banner_text_contrast(
    new_page, label: str, copy: dict, lang: str, counts: list[str], disabled: bool, pressed: int | None
) -> None:
    page = new_page(1440, 860)
    _load(page, copy, counts, lang=lang, disabled=disabled, pressed=pressed)
    results = _measure_contrast(page)
    assert len(results) >= (5 if copy["accent"] else 4) + 7, results
    low = [r for r in results if r["ratio"] < 4.5]
    assert not low, f"{label}: {results}"
    print(label, [(r["cls"], round(r["ratio"], 2)) for r in results])


def test_short_window_compacts_banner(new_page) -> None:
    page = new_page(1280, 720)
    _load(page)
    short = page.evaluate(
        "({h: document.querySelector('.memhero').getBoundingClientRect().height,"
        " sub: getComputedStyle(document.querySelector('.memhero-sub')).display})"
    )
    assert short["h"] <= 140, short
    assert short["sub"] == "none", short

    page.set_viewport_size({"width": 1440, "height": 860})
    tall = page.evaluate(
        "({h: document.querySelector('.memhero').getBoundingClientRect().height,"
        " sub: getComputedStyle(document.querySelector('.memhero-sub')).display})"
    )
    assert tall["h"] == 228, tall
    assert tall["sub"] != "none", tall


def test_narrow_page_drops_figure_column(new_page) -> None:
    page = new_page(900, 860)
    _load(page)
    m = page.evaluate(
        "({fig: getComputedStyle(document.querySelector('.memhero .memfig')).display,"
        " txt: document.querySelector('.memhero-txt').getBoundingClientRect().width,"
        " page: document.querySelector('.memory-page').getBoundingClientRect().width})"
    )
    assert m["fig"] == "none", m
    assert m["txt"] >= 420, m


def test_list_keeps_five_rows(new_page) -> None:
    page = new_page(1280, 720)
    _load(page)
    m = page.evaluate(
        """() => {
  const list = document.querySelector('.two-pane-list').getBoundingClientRect()
  const inside = [...document.querySelectorAll('.two-pane-row')].filter((r) => {
    const b = r.getBoundingClientRect()
    return b.top >= list.top - 0.5 && b.bottom <= list.bottom + 0.5
  }).length
  return {inside, list: [list.top, list.height]}
}"""
    )
    assert m["inside"] >= 5, m


TEXT_BOXES = """() => {
  const card = document.querySelector('.memhero').getBoundingClientRect()
  const bad = []
  for (const el of document.querySelectorAll('.memhero-txt, .memhero-txt *')) {
    const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())
    const r = el.getBoundingClientRect()
    if (!own || !r.width || getComputedStyle(el).display === 'none') continue
    const clipped = el.scrollHeight > el.clientHeight || el.scrollWidth > el.clientWidth
    const outside = r.left < card.left - 0.5 || r.right > card.right + 0.5
      || r.top < card.top - 0.5 || r.bottom > card.bottom + 0.5
    if (clipped || outside) {
      bad.push({cls: String(el.className), sh: [el.scrollHeight, el.clientHeight], sw: [el.scrollWidth, el.clientWidth],
        box: [r.left, r.top, r.right, r.bottom], card: [card.left, card.top, card.right, card.bottom]})
    }
  }
  return bad
}"""


@pytest.mark.parametrize(
    ("label", "width", "height", "copy", "lang"),
    [
        ("full", 1440, 860, EN, "en"),
        ("compact", 1440, 760, EN, "en"),
        ("zh-full", 1440, 860, ZH, "zh"),
        ("zh-compact", 1440, 760, ZH, "zh"),
    ],
)
def test_banner_text_is_not_clipped(new_page, label: str, width: int, height: int, copy: dict, lang: str) -> None:
    page = new_page(width, height)
    _load(page, copy, lang=lang)
    assert page.evaluate(TEXT_BOXES) == [], label


def test_counts_never_ellipsize(new_page) -> None:
    page = new_page(1600, 860)
    _load(page, EN, WIDE_COUNTS)
    probe = """(w) => {
  document.querySelector('.memory-page').style.width = w + 'px'
  return {
    fig: getComputedStyle(document.querySelector('.memhero .memfig')).display,
    cut: [...document.querySelectorAll('.memkpi-v')].map((e) => [e.textContent, e.scrollWidth, e.clientWidth])
      .filter(([, s, c]) => s > c),
  }
}"""
    narrowest = next(w for w in range(1000, 500, -2) if page.evaluate(probe, w)["fig"] == "none") + 2
    assert 700 < narrowest < 1000, narrowest
    for width in (narrowest, narrowest - 60):
        m = page.evaluate(probe, width)
        assert m["cut"] == [], (width, m)
