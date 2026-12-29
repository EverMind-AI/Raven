"""Every third-party sub-agent preset and every shipped Raven agent has a brand mark.

The roster draws a brand mark per agent, chosen by preset key for a third-party
agent and by the row's name for one of Raven's own. The preset list lives in
Python, the Discovered agents under ``agents/``, and the mark table lives in
``ui-web/src/components/AgentMark.tsx``, so nothing in either language can notice
when they disagree: adding a preset leaves its row wearing the generic glyph,
and renaming a file leaves a row addressing a 404. Both are invisible in
review and neither breaks a build.

This is also the only gate over that table that runs on a merge request.
GitLab's ``tests`` job runs the Python unit suite and nothing else -- the
stylesheet and DOM guards beside this one are vitest and node, which that
image does not have (see ``tests/test_ui_css_token_gate.py``).

The ``tone`` is derived from the file rather than trusted. It says how the SVG
answers the theme, and the dark theme filters each tone differently, so a wrong
one renders as a black mark on a black surface or as a recoloured brand:

- absent: every shape carries its own fill. Theme-independent, filtered not at
  all.
- ``mono``: every shape draws in ``currentColor``, which an ``<img>`` resolves
  against the SVG's own document and so renders black. Inverted wholesale.
- ``hybrid``: some shapes do and some do not. Inverted with the hue rotated
  back, or the brand colour inverts along with the adaptive tone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from raven.agent.subagent.presets import THIRD_PARTY_SUBAGENT_PRESETS

_ROOT = Path(__file__).resolve().parents[1]
_TABLE = _ROOT / "ui-web" / "src" / "components" / "AgentMark.tsx"
_ASSETS = _ROOT / "ui-web" / "src" / "assets" / "agents"
_AGENTS = _ROOT / "agents"

_ENTRY = re.compile(
    r"^\s{2}(\w+):\s*\{\s*file:\s*'([^']+)'(?:,\s*tone:\s*'(mono|hybrid)')?\s*\},?$",
    re.MULTILINE,
)
_MIRASIM_ENTRY = re.compile(
    r"^\s{2}(?:'([^']+)'|(\w+)):\s*\{\s*file:\s*'([^']+)'(?:,\s*tone:\s*'(mono|hybrid)')?\s*\},?$",
    re.MULTILINE,
)
_OWN_ENTRY = re.compile(r"^\s{2}'([^']+)':\s*\{\s*file:\s*'([^']+)'\s*\},?$", re.MULTILINE)
_OWN = re.compile(r"^const OWN_MARK: \{ file: string \} = \{ file: '([^']+)' \}$", re.MULTILINE)
_GROUP = re.compile(r"^const GROUP_MARK: \{ file: string \} = \{ file: '([^']+)' \}$", re.MULTILINE)
_SHAPE = re.compile(r"<(?:path|rect|circle|ellipse|polygon)\b[^>]*>")


def _marks() -> dict[str, tuple[str, str | None]]:
    """The mark table as the stylesheet and the roster see it.

    Read out of the source rather than executed: a Python suite cannot import
    a tsx module, and the alternative -- restating the table here -- would be
    the very duplication this file exists to catch.
    """
    body = _TABLE.read_text(encoding="utf-8")
    start = body.index("const MARKS")
    end = body.index("\n}", start)
    found = {key: (file, tone or None) for key, file, tone in _ENTRY.findall(body[start:end])}
    assert found, "the mark table did not parse -- has its shape changed?"
    return found


def _mirasim_marks() -> dict[str, tuple[str, str | None]]:
    """The Mira family marks, keyed by Mira agent id rather than preset key."""
    body = _TABLE.read_text(encoding="utf-8")
    start = body.index("const MIRASIM_MARKS")
    end = body.index("\n}", start)
    found = {
        quoted or bare: (file, tone or None) for quoted, bare, file, tone in _MIRASIM_ENTRY.findall(body[start:end])
    }
    assert found, "the Mira mark table did not parse -- has its shape changed?"
    return found


def _own_mark() -> str:
    """The mark for raven's own agents, which are keyed by a flag and not a preset.

    Outside ``MARKS`` on purpose -- that table's contract is that it equals the
    third-party presets exactly -- so it is parsed separately rather than by
    widening the entry pattern above.
    """
    found = _OWN.findall(_TABLE.read_text(encoding="utf-8"))
    assert len(found) == 1, "raven's own mark did not parse -- has its shape changed?"
    return found[0]


def _own_marks() -> dict[str, str]:
    """The per-agent marks for Raven's own agents, keyed by display name.

    ``OWN_MARKS`` cannot live in ``MARKS``: that table's contract is one entry
    per third-party preset, and these rows carry no preset at all. It is parsed
    from the source like the rest of the table, and the Discovered agents under
    ``agents/`` are the other side of the same contract -- an agent added there
    without an entry here is a row that silently wears the project mark.
    """
    body = _TABLE.read_text(encoding="utf-8")
    start = body.index("const OWN_MARKS")
    end = body.index("\n}", start)
    found = dict(_OWN_ENTRY.findall(body[start:end]))
    assert found, "the own mark table did not parse -- has its shape changed?"
    return found


def _discovered_names() -> set[str]:
    """The display names of the Discovered agents that get a row of their own.

    A hidden agent is reached only through another row's routing table and
    never appears in the roster, so it has no row to wear a mark on.
    """
    names: set[str] = set()
    for manifest in sorted(_AGENTS.glob("*/subagent.json")):
        row = json.loads(manifest.read_text(encoding="utf-8"))
        if row.get("hidden"):
            continue
        name = row.get("name")
        if isinstance(name, str) and name:
            names.add(name)
    return names


def _group_mark() -> str:
    """The mark for the card that stands in for the nine Mirasim agents at once.

    Parsed separately for the same reason ``_own_mark`` is: it is one file for
    nine presets, so it cannot live in a table whose contract is one entry per
    preset. It is NOT exempt from the orphan check below -- the opposite: that
    check is what stops this file becoming dead weight the bundle still ships.
    """
    found = _GROUP.findall(_TABLE.read_text(encoding="utf-8"))
    assert len(found) == 1, "the group mark did not parse -- has its shape changed?"
    return found[0]


def _tone_of(file: str) -> str | None:
    """What the SVG itself says its tone is.

    A shape draws in ``currentColor`` either by naming it or by carrying no
    fill of its own while the root does -- qoder's second path is the latter,
    which is why a plain substring test over the file is not enough to tell a
    hybrid from a mono.
    """
    svg = (_ASSETS / f"{file}.svg").read_text(encoding="utf-8")
    root = svg[: svg.index(">") + 1]
    root_adapts = "currentColor" in root
    shapes = _SHAPE.findall(svg)
    adaptive = sum(1 for el in shapes if "currentColor" in el or ("fill=" not in el and root_adapts))
    if not adaptive:
        return None
    return "mono" if adaptive == len(shapes) else "hybrid"


def test_every_preset_has_a_mark() -> None:
    assert set(_marks()) == set(THIRD_PARTY_SUBAGENT_PRESETS)


def test_every_mark_names_a_file_that_ships() -> None:
    missing = {key: file for key, (file, _) in _marks().items() if not (_ASSETS / f"{file}.svg").is_file()}
    assert not missing


def test_every_mira_mark_names_a_file_that_ships() -> None:
    missing = {key: file for key, (file, _) in _mirasim_marks().items() if not (_ASSETS / f"{file}.svg").is_file()}
    assert not missing


def test_every_discovered_agent_has_its_own_mark() -> None:
    assert set(_own_marks()) == _discovered_names()


def test_every_own_mark_names_a_file_that_ships() -> None:
    missing = {name: file for name, file in _own_marks().items() if not (_ASSETS / f"{file}.svg").is_file()}
    assert not missing


def test_no_asset_is_orphaned() -> None:
    """An unreferenced file is dead weight the wheel still carries.

    ``ui-web/build.py`` copies the whole assets tree into the bundle, so a mark
    left behind by a removed preset ships to every user forever.
    """
    named = (
        {f"{file}.svg" for file, _ in _marks().values()}
        | {f"{file}.svg" for file, _ in _mirasim_marks().values()}
        | {f"{file}.svg" for file in _own_marks().values()}
        | {f"{_own_mark()}.svg"}
        | {f"{_group_mark()}.svg"}
    )
    assert {path.name for path in _ASSETS.glob("*.svg")} == named


def test_the_group_mark_ships() -> None:
    assert (_ASSETS / f"{_group_mark()}.svg").is_file()


def test_the_tone_agrees_with_the_file() -> None:
    wrong = {
        key: (declared, _tone_of(file)) for key, (file, declared) in _marks().items() if declared != _tone_of(file)
    }
    assert not wrong


def test_every_mira_mark_tone_agrees_with_its_file() -> None:
    wrong = {
        key: (declared, _tone_of(file))
        for key, (file, declared) in _mirasim_marks().items()
        if declared != _tone_of(file)
    }
    assert not wrong


def test_the_hybrid_tone_is_not_spent_on_a_file_that_does_not_need_it() -> None:
    """A hybrid is the only tone whose filter changes a colour on purpose.

    Both directions matter and neither is visible in the rendered page: a
    hybrid spelled ``mono`` recolours the brand, and a mono spelled ``hybrid``
    rotates the hue of a shape that has none, so the assertion is that the set
    is exactly the files that mix the two kinds of shape.
    """
    declared = {key for key, (_, tone) in _marks().items() if tone == "hybrid"}
    derived = {key for key, (file, _) in _marks().items() if _tone_of(file) == "hybrid"}
    assert declared == derived


def test_the_own_mark_ships() -> None:
    assert (_ASSETS / f"{_own_mark()}.svg").is_file()


def test_the_own_mark_answers_the_theme() -> None:
    """A raven is dark, and the dark theme's surface is ``#1e1c14``.

    Two mechanisms answer that, and the file may carry either. A
    ``prefers-color-scheme`` rule inside the file flips the bird for the dark
    surface -- what the mark the chrome draws does through ``currentColor``
    (components/RavenMark.tsx), and what the stylesheet's ``color-scheme``
    lines on ``.agent-mark img`` exist to make reachable from an ``<img>``, as
    miromind.svg also relies on. An opaque plate behind every shape is the
    other: it renders the same on either surface and makes the rule redundant.
    A file with neither is the failure this guards -- measured at the roster's
    render size, the bird against that surface is 1.07:1, gone.

    The tone must stay absent either way, for the reason it always did: a
    ``mono`` or ``hybrid`` here would invert the whole mark, which lands
    dark-on-dark in exactly one theme -- and no DOM assertion sees a colour.
    """
    svg = (_ASSETS / f"{_own_mark()}.svg").read_text(encoding="utf-8")
    root = svg[: svg.index(">") + 1]
    shapes = _SHAPE.findall(svg)
    plate = [el for el in shapes if el.startswith("<rect") and 'fill="#FFFFFF"' in el]
    assert plate or "prefers-color-scheme" in svg, (
        "the own mark carries neither a plate nor a prefers-color-scheme rule"
    )
    if plate:
        assert 'fill="none"' in root, "a root fill would paint outside the plate"
    assert _tone_of(_own_mark()) is None
