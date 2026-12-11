"""``identity_text`` carries the Chinese reply style guidance.

This asserts the interpolation point inside ``identity_text``, one layer below
``IdentitySegmentBuilder.build`` and ``ContextAssembler``: the guidance has to
survive composition, not only the helper that writes it, and a directive
``identity_text`` never interpolates reaches no model. What the builder then
does with the rendered text is not asserted here. The expected lines below are
spelled out here rather than read back from ``zh_lexicon``: an expectation
imported from the constant the renderer writes can only prove the constant is
non-empty, and a swapped term or a dropped interpolation would stay green.
"""

from __future__ import annotations

from pathlib import Path

from raven import i18n
from raven.context_engine.segments import render

EXPECTED_GUIDANCE = (
    "In Simplified Chinese replies, translate `agent` as `智能体` and `subagent` as `子智能体`.",
    "Use `“` and `”` for quotations in Simplified Chinese prose, replacing `「` and `」` respectively.",
    "For nested quotations, use `‘` and `’`, replacing `『` and `』` respectively.",
)


def test_identity_text_carries_the_chinese_terms_and_both_quote_levels(tmp_path: Path) -> None:
    i18n.set_language("zh")

    prompt = render.identity_text(tmp_path)

    for line in EXPECTED_GUIDANCE:
        assert line in prompt


def test_identity_text_carries_no_chinese_style_guidance_in_english(tmp_path: Path) -> None:
    i18n.set_language("en")

    prompt = render.identity_text(tmp_path)

    for line in EXPECTED_GUIDANCE:
        assert line not in prompt
