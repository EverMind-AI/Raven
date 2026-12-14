"""Regressions for report length, layout and highlight matching."""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agents/raven-research/plugins/research-flow"))

from research_flow.support.report_bold import body_spans  # noqa: E402
from research_flow.support.report_file import (  # noqa: E402
    _headings,
    body_length,
    length_bound,
    length_verdict,
    measure_report,
)
from research_flow.support.report_highlights import _Report  # noqa: E402
from research_flow.support.report_html import _subheaded, render_page  # noqa: E402
from research_flow.support.report_markdown import Block, Span, parse_blocks, parse_inline, span_text  # noqa: E402


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("1,500-2000 words", (1500, 2000)),
        ("2,000 words\u4ee5\u5185", (None, 2000)),
        ("Compare Claude-3.5-4.0 words alone", None),
        ("within 2,000 words", None),
        ("Compare Claude-3.5-4.0 words\u4ee5\u5185", None),
    ],
)
def test_length_bound_reads_whole_quantities(task, bound):
    assert length_bound(task) == bound


def test_zero_ceiling_still_limits_the_report():
    assert "9000 over its ceiling" in length_verdict(9000, (None, 0))


REPORT_WITH_EXAMPLE = "## Body\n~~~md\n## Sources\n~~~\n" + "word " * 240


def test_measure_report_keeps_text_after_example_in_body():
    assert body_length(measure_report(REPORT_WITH_EXAMPLE)) == 243


def test_draft_headings_exclude_fenced_examples():
    assert _headings(REPORT_WITH_EXAMPLE) == {"Body"}


def test_long_invalid_fence_opener_is_fast():
    start = time.perf_counter()
    (block,) = parse_blocks("```" + "a" * 25000 + "`")
    assert block.kind == "paragraph"
    assert time.perf_counter() - start < 0.5


def test_inline_code_does_not_close_emphasis():
    (strong,) = parse_inline("**compute `2**8` fast**")
    assert strong == Span("strong", children=(Span("text", "compute "), Span("code", "2**8"), Span("text", " fast")))


def test_table_keeps_pipes_inside_code_cells():
    (table,) = parse_blocks("| Example | Comment |\n| --- | --- |\n| `a|b` | works |")
    assert table.rows[1] == ("`a|b`", "works")


def test_heading_after_table_ends_the_table():
    table, heading = parse_blocks("| A | B |\n| --- | --- |\n## A | B")
    assert table.rows == (("A", "B"),)
    assert heading == Block("heading", "A | B", level=2)


@pytest.mark.parametrize(("kind", "mark"), [("quote", "> "), ("list", "- ")])
@pytest.mark.parametrize("count", [63, 64, 65, 500])
def test_deep_nesting_stops_at_the_limit_and_keeps_the_rest(kind, mark, count):
    (block,) = parse_blocks(mark * count + "body")
    depth = 0
    while block.kind == kind:
        (block,) = block.children if kind == "quote" else block.items[0]
        depth += 1
    kept = min(count, 64)
    assert depth == kept
    assert block == Block("paragraph", (mark * (count - kept) + "body").strip())


@pytest.mark.parametrize(("value", "embedded"), [("5%", "15%"), ("202", "2024")])
def test_highlight_requires_the_whole_number(value, embedded):
    assert not _Report(parse_blocks(f"Accuracy reached {embedded}.")).holds("Accuracy", value)
    assert _Report(parse_blocks(f"Accuracy reached {value}.")).holds("Accuracy", value)


def test_bold_leaves_crlf_fenced_code_alone():
    first = "First paragraph long enough to be considered for the report bold pass."
    code = "Example code text long enough to pass the prose length threshold."
    last = "Last paragraph long enough to be considered for the report bold pass."
    report = f"## Body\n\n{first}\n\n```md\n{code}\n```\n\n{last}\n"
    for newline in ("\n", "\r\n"):
        text = report.replace("\n", newline)
        assert [text[start:end].strip() for start, end in body_spans(text)] == [first, last]


@pytest.mark.parametrize("name", ["1.1 overview", "1.1\u6982\u89c8"])
def test_bold_numbered_subheading_admits_lowercase_and_cjk(name):
    assert _subheaded(Block("paragraph", f"**{name}**")) == [Block("heading", name, level=3)]


@pytest.mark.parametrize("unit", ["s", "ms", "kg", "km/h"])
def test_bold_decimal_figure_with_unit_stays_in_paragraph(unit):
    block = Block("paragraph", f"**1.5 {unit}** was measured.")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize("unit", ["V", "A", "W", "MHz", "GB", "\u00b0C"])
def test_bold_decimal_figure_with_uppercase_unit_stays_in_paragraph(unit):
    block = Block("paragraph", f"**1.5 {unit}** was measured.")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    "text",
    [
        "**1.5 ms**: measured latency.",
        "**1.5 ms:** measured latency.",
        "**1.5 ms**\uff1a measured latency.",
        "**1.5 V under load** was measured.",
        "**1.5 ms under load** was measured.",
    ],
)
def test_bold_decimal_figure_with_colon_or_qualifier_stays_in_paragraph(text):
    block = Block("paragraph", text)
    assert _subheaded(block) == [block]


@pytest.mark.parametrize("lead", ["1.5 ms", "1.5 km/h", "1.5 V", "1.5 GB", "1.5 MB/s"])
def test_bold_decimal_figure_alone_stays_in_paragraph(lead):
    block = Block("paragraph", f"**{lead}**")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    "text", ["**1.5 Hz**", "**1.5 Hz**\nNext line text.", "**1.5 L**", "**1.5 L**\nNext line text."]
)
def test_bold_decimal_capitalised_unit_stays_in_paragraph(text):
    block = Block("paragraph", text)
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    "text, name, rest",
    [
        ("**2.1 CI/CD Pipeline**\nText.", "2.1 CI/CD Pipeline", "Text."),
        ("**3.1 I/O Performance** text", "3.1 I/O Performance", "text"),
        ("**1.2 TCP/IP Stack**", "1.2 TCP/IP Stack", ""),
        ("**2.1 A/B Testing** Results vary.", "2.1 A/B Testing", "Results vary."),
        ("**1.3 W Series**", "1.3 W Series", ""),
        ("**2.2 A/B**", "2.2 A/B", ""),
        ("**2.1 A brief history** Text", "2.1 A brief history", "Text"),
        ("**3.2 A new approach**: text", "3.2 A new approach", "text"),
        ("**2.1 A per-capita view** Text", "2.1 A per-capita view", "Text"),
        ("**3.1 A peak-load model** Text", "3.1 A peak-load model", "Text"),
    ],
)
def test_bold_capitalised_subheading_that_opens_like_a_unit(text, name, rest):
    assert _subheaded(Block("paragraph", text)) == [Block("heading", name, level=3)] + (
        [Block("paragraph", rest)] if rest else []
    )


@pytest.mark.parametrize("name", ["1.1 overview", "1.1 Overview"])
def test_bold_numbered_subheading_with_prose_on_the_next_line(name):
    block = Block("paragraph", f"**{name}**\nDetails on the next line.")
    assert _subheaded(block) == [
        Block("heading", name, level=3),
        Block("paragraph", "Details on the next line."),
    ]


@pytest.mark.parametrize("unit", ["bar", "psi"])
def test_bold_decimal_pressure_stays_in_paragraph(unit):
    block = Block("paragraph", f"**1.5 {unit}** of pressure.")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize("lead", ["1.5 rpm", "1.5 fps", "1.5 widgets/s"])
def test_bold_decimal_quantity_with_a_single_unit_stays_in_paragraph(lead):
    block = Block("paragraph", f"**{lead}** at idle.")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    ("figure", "rest"),
    [
        ("1.5 rpm at idle", "was the reported reading."),
        ("1.5 knots at low throttle", "was the reported speed."),
        ("1.5 fps under load", "was the reported frame rate."),
        ("1.5 miles from shore", "was the reported distance."),
        ("1.5 miles from shore", "marked the boundary."),
        ("1.5 mmol of glucose", "was measured."),
    ],
)
def test_bold_decimal_quantity_with_qualifier_stays_in_paragraph(figure, rest):
    block = Block("paragraph", f"**{figure}** {rest}")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    "text",
    [
        "**1.50 meters** (measured at noon) separated the samples.",
        "**1.1 overview** Details.",
        "**1.1\u6982\u89c8** Details.",
    ],
)
def test_bold_lead_without_colon_keeps_same_line_prose(text):
    block = Block("paragraph", text)
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    "text",
    [
        "**1.1 overview**: Details.",
        "**1.1 overview:** Details.",
        "**1.1\u6982\u89c8**\uff1aDetails.",
        "**1.5 volts:** at the pin.",
        "**1.5 points:** above the baseline.",
    ],
)
def test_bold_lowercase_or_adjacent_cjk_lead_before_prose_stays_in_paragraph(text):
    block = Block("paragraph", text)
    assert _subheaded(block) == [block]


def test_bold_capitalised_subheading_with_body_text():
    assert _subheaded(Block("paragraph", "**1.1 A/B testing**: Details.")) == [
        Block("heading", "1.1 A/B testing", level=3),
        Block("paragraph", "Details."),
    ]


@pytest.mark.parametrize(
    "lead",
    [
        "1.5\u79d2\u7684\u5ef6\u8fdf",
        "1.5\u4e07\u5143",
        "1.5\u4ebf\u5143",
        "1.5\u500d\u7684\u589e\u957f",
        "1.5 percent",
        "1.5 watts",
        "1.5 bytes",
        "1.5 sec",
        "1.5 mins",
        "1.5 to 2.5",
        "1.5 and 2.5",
    ],
)
def test_bold_decimal_quantity_alone_before_a_colon_stays_in_paragraph(lead):
    block = Block("paragraph", f"**{lead}:**")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    "text",
    [
        "**1.5 meters:** wide.",
        "**2.1 million users:** active.",
        "**1.5 KB:** per request.",
        "**1.5 THz:** band.",
        "**1.5 A under load:** drawn.",
        "**1.5 mA:** idle.",
        "**1.5 W:** drawn.",
        "**1.5 ml:** measured.",
        "**1.5 times faster:** than baseline.",
        "**1.5\u500d:** faster.",
        "**1.5\u79d2:** latency.",
        "**1.5\u7c73:** wide.",
        "**1.5\u4e07:** users.",
    ],
)
def test_bold_decimal_quantity_before_a_colon_stays_in_paragraph(text):
    block = Block("paragraph", text)
    assert _subheaded(block) == [block]


@pytest.mark.parametrize("name", ["1.1\u6982\u89c8", "1.3\u5206\u6790", "1.1 overview"])
def test_bold_decimal_name_on_its_own_line_is_still_a_heading(name):
    assert _subheaded(Block("paragraph", f"**{name}:**\nText.")) == [
        Block("heading", name, level=3),
        Block("paragraph", "Text."),
    ]


def test_bold_capitalised_name_after_the_article_is_still_a_heading():
    assert _subheaded(Block("paragraph", "**2.1 A brief history:** Text.")) == [
        Block("heading", "2.1 A brief history", level=3),
        Block("paragraph", "Text."),
    ]


def test_unclosed_inline_code_runs_scan_in_linear_time():
    text = " ".join("`" * width + "a" for width in range(1, 780))
    start = time.perf_counter()
    parse_inline(text)
    assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize("lead", ["1.5 volts:", "1.5 volts", "1.5 mmol of glucose", "1.5 megahertz", "1.5 points"])
@pytest.mark.parametrize("rest", ["", "\nDetails on the next line."])
def test_bold_decimal_quantity_outside_the_unit_list_stays_in_paragraph(lead, rest):
    block = Block("paragraph", f"**{lead}**{rest}")
    assert _subheaded(block) == [block]


def test_bold_sentence_case_name_that_opens_like_a_unit_is_a_heading():
    assert _subheaded(Block("paragraph", "**1.3 W series compatibility**\nDetails.")) == [
        Block("heading", "1.3 W series compatibility", level=3),
        Block("paragraph", "Details."),
    ]


@pytest.mark.parametrize("name", ["2.1 A to Z guide", "2.1 A for effort", "2.1 A in depth look", "2.1 A of two halves"])
def test_bold_name_after_the_article_and_a_preposition_is_a_heading(name):
    assert _subheaded(Block("paragraph", f"**{name}**\nDetails.")) == [
        Block("heading", name, level=3),
        Block("paragraph", "Details."),
    ]


@pytest.mark.parametrize(
    "task",
    [
        "Find mentions within 10 words of the marker and write a detailed analysis",
        "Split the input into at most 512 wordpieces",
        "Find matches within 512 word2vec vectors.",
        "Split the input into at most 512 word2vec vectors.",
        "Find mentions within 10 words either side of the marker",
        "Quote the text within 10 words surrounding the marker",
    ],
)
def test_length_bound_ignores_proximity_and_longer_words(task):
    assert length_bound(task) is None


@pytest.mark.parametrize("link", ["<https://example.com/a`b>", "[a](https://example.com/a`b)"])
def test_link_target_backtick_does_not_open_a_code_span(link):
    spans = parse_inline(f"**{link}** followed by `code`.")
    assert "**" not in span_text(spans)


def test_numeric_highlight_is_bounded_before_spacing_is_ignored():
    held = _Report(parse_blocks("| Edition | Year | Event |\n|---|---|---|\n| 3 | 2024 | Product launches |"))
    assert held.holds("2024", "Product launches")
    assert not held.holds("202", "Product launches")


@pytest.mark.parametrize("window", ["either side of", "surrounding"])
def test_length_bound_reads_the_report_limit_past_a_search_window(window):
    task = f"Find mentions within 10 words {window} the marker. Keep the report at most 500 words."
    assert length_bound(task) == (None, 500)


@pytest.mark.parametrize("lead", ["1.5 data points", "1.5\u5ea6", "1.5\u5ea6\u7684\u5347\u5e45"])
def test_bold_standalone_quantity_is_not_a_subsection(lead):
    block = Block("paragraph", f"**{lead}**")
    assert _subheaded(block) == [block]


def test_bold_title_with_a_unit_shaped_initial_and_for_is_a_heading():
    assert _subheaded(Block("paragraph", "**1.2 V for Vendetta**")) == [Block("heading", "1.2 V for Vendetta", level=3)]


def test_unmatched_backtick_in_a_link_label_stays_in_the_label():
    (table,) = parse_blocks("| A | B |\n| --- | --- |\n| [API `v1](https://example.com) | `sample code` |")
    assert table.rows[1:] == (("[API `v1](https://example.com)", "`sample code`"),)
    spans = parse_inline("**[API `v1](https://example.com)** and `sample code`.")
    assert "**" not in span_text(spans)


@pytest.mark.parametrize("numbers", ["1,000-1,200", "1000-1200"])
@pytest.mark.parametrize(
    "tail", ["of the marker", "either side of the marker", "surrounding the marker", "on each side of it"]
)
def test_search_range_does_not_override_the_report_ceiling(numbers, tail):
    task = f"Find terms within {numbers} words {tail}. Keep the report at most 500 words."
    assert length_bound(task) == (None, 500)


@pytest.mark.parametrize(
    "task",
    [
        "Stay within 1,000-1,200 words.",
        "Within 1,000-1,200 words, cover it.",
        "Write a report within 1000-1200 words on the market.",
        "Keep it within 1,000-1,200 words in total",
    ],
)
def test_within_range_without_a_proximity_word_still_bounds_the_report(task):
    assert length_bound(task) == (1000, 1200)


def test_unmatched_backtick_stays_in_its_table_cell():
    (table,) = parse_blocks("| A | B |\n| --- | --- |\n| Unmatched `marker | `ready` |\n| `a|b` | works |")
    assert table.rows[1:] == (("Unmatched `marker", "`ready`"), ("`a|b`", "works"))
    (table,) = parse_blocks("| Unmatched `marker | `ready` |\n| --- | --- |")
    assert table.rows == (("Unmatched `marker", "`ready`"),)


@pytest.mark.parametrize(
    "lead", ["1.2\u5428", "1.2\u5428\u8d27\u7269\uff1a", "1.2\u74e6", "1.2 V under sustained load"]
)
def test_standalone_quantity_stays_prose(lead):
    block = Block("paragraph", f"**{lead}**")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize("name", ["1.2 V in Popular Culture", "1.2 W in Typography", "1.2 V in Roman numerals"])
def test_title_after_a_unit_shaped_letter_is_a_heading(name):
    assert _subheaded(Block("paragraph", f"**{name}**")) == [Block("heading", name, level=3)]


@pytest.mark.parametrize(
    "task",
    [
        "Write within 1000-1200 words of analysis.",
        "Summarize within 1000-1200 words of the main findings.",
        "Write within 1000-1200 words of a brief overview.",
        "Write within 1000-1200 words of the topic.",
    ],
)
def test_within_range_of_subject_keeps_report_bound(task):
    assert length_bound(task) == (1000, 1200)


@pytest.mark.parametrize(
    "task",
    [
        "Find sentences within 1000-1200 words to either side of the marker. Keep the report at most 500 words.",
        "Find terms within 1000-1200 words\nof the marker. Keep the report at most 500 words.",
        "Find terms within 1000-1200 words, before or after the marker. Keep the report at most 500 words.",
    ],
)
def test_proximity_range_with_newline_comma_or_to_either_side_is_skipped(task):
    assert length_bound(task) == (None, 500)


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        ("Take at most 512 word-pieces for the search.", None),
        ("Take at most 512 word-pieces for the search. Keep the report at most 500 words.", (None, 500)),
    ],
)
def test_hyphenated_unit_lookalike_is_ignored(task, expected):
    assert length_bound(task) == expected


def test_unmatched_backtick_in_table_with_surplus_column_or_balanced_code_pipe():
    (table,) = parse_blocks("| Note | Status |\n| --- | --- |\n| Before `open | `ready` | surplus |")
    assert table.rows[1:] == (("Before `open", "`ready`"),)
    (table,) = parse_blocks("| Expr | Note | Status |\n| --- | --- | --- |\n| `a | b` | Before `open | `ready` |")
    assert table.rows[1:] == (("`a | b`", "Before `open", "`ready`"),)


@pytest.mark.parametrize("lead", ["1.7 results per query", "1.7\u5468\u7684\u5ef6\u8fdf"])
def test_standalone_decimal_measurement_with_heading_word_or_cjk_unit_stays_prose(lead):
    block = Block("paragraph", f"**{lead}**")
    assert _subheaded(block) == [block]


def test_numeric_highlight_does_not_span_separate_table_cells():
    report = _Report(parse_blocks("| Event | A | B |\n| --- | --- | --- |\n| Launch | 20 | 24 |"))
    assert not report.holds("Launch", "2024")
    real = _Report(parse_blocks("| Event | Year |\n| --- | --- |\n| Launch | 2024 |"))
    assert real.holds("Launch", "2024")


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("Find terms within 1,000-1,200 words of ALPHA. Keep it at most 500 words.", (None, 500)),
        ("Find terms within 1,000-1,200 words of ALPHA.", None),
        ("Search within 1000-1200 words of the marker.", None),
        ("Write within 1000-1200 words of the requested analysis. Include at least 100 words on costs.", (1000, 1200)),
        ("Find the sources, then write within 1000-1200 words of the analysis.", (1000, 1200)),
    ],
)
def test_length_range_follows_the_clause_it_governs(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    ("row", "cells"),
    [
        ("| Note `open | State `pending |", ("Note `open", "State `pending")),
        ("| Note `open | State `pending | extra |", ("Note `open", "State `pending")),
        ("| 5` | 6` |", ("5`", "6`")),
        ("| it`s | don`t |", ("it`s", "don`t")),
        ("| `a | b` | c | extra |", ("`a | b`", "c")),
    ],
)
def test_two_unmatched_ticks_keep_their_cells(row, cells):
    table = parse_blocks("| Note | State |\n| --- | --- |\n" + row)[0]
    assert table.rows[1] == cells


def test_mid_word_ticks_in_three_column_row_keep_their_cells():
    (table,) = parse_blocks("| A | B | C |\n| --- | --- | --- |\n| a`b | c`d | e |")
    assert table.rows[1] == ("a`b", "c`d", "e")


def test_mid_word_ticks_in_two_column_row_with_surplus_keep_their_cells():
    source = "| A | B |\n| --- | --- |\n| a`b | c`d | e |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == ("a`b", "c`d")
    page = render_page(source)
    assert "<td>a`b</td><td>c`d</td>" in page
    assert "<code>b | c</code>" not in page


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("see`a|b`here", ("see`a|b`here", "x")),
        ("see`a | b`", ("see`a | b`", "x")),
        ("`a | b`here", ("`a | b`here", "x")),
    ],
)
def test_word_adjacent_code_span_with_pipe_keeps_next_cell(cell, expected):
    source = f"| A | B |\n| --- | --- |\n| {cell} | x |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == expected


def test_unpadded_mid_word_ticks_keep_their_cells():
    source = "| A | B |\n| --- | --- |\n|it`s|don`t|x|"
    (table,) = parse_blocks(source)
    assert table.rows[1] == ("it`s", "don`t")
    assert "<code>s|don</code>" not in render_page(source)


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("see`a | b`here", ("see`a | b`here", "x")),
        ("see`a |b`here", ("see`a |b`here", "x")),
        ("see`a| b`here", ("see`a| b`here", "x")),
    ],
)
def test_word_adjacent_code_span_with_spaces_around_pipe_keeps_next_cell(cell, expected):
    source = f"| A | B |\n| --- | --- |\n| {cell} | x |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == expected


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("see` a | b `here", ("see` a | b `here", "x")),
        ("see` a |b`here", ("see` a |b`here", "x")),
        ("see` a| b `here", ("see` a| b `here", "x")),
    ],
)
def test_padded_word_adjacent_code_span_with_space_inside_ticks_keeps_next_cell(cell, expected):
    source = f"| A | B |\n| --- | --- |\n| {cell} | x |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == expected


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("see`a | b `here", ("see`a | b `here", "x")),
        ("see`a | b`here", ("see`a | b`here", "x")),
    ],
)
def test_unpadded_word_adjacent_code_span_with_space_inside_ticks_keeps_next_cell(cell, expected):
    source = f"| A | B |\n| --- | --- |\n| {cell} | x |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == expected


@pytest.mark.parametrize("lead", ["1.2 results for each query", "1.2\u78c5\u91cd"])
def test_standalone_decimal_quantity_stays_prose(lead):
    block = Block("paragraph", f"**{lead}**")
    assert _subheaded(block) == [block]


def test_sentence_case_title_with_a_unit_initial_is_a_heading():
    assert _subheaded(Block("paragraph", "**1.2 V in pop culture**")) == [
        Block("heading", "1.2 V in pop culture", level=3)
    ]


@pytest.mark.parametrize("space", [" ", "\u202f"])
def test_grouped_number_copied_from_the_report_is_held(space):
    assert _Report(parse_blocks(f"Shipments totaled 1{space}500 with delays.")).holds(f"1{space}500")
    split = _Report(parse_blocks("| Event | A | B |\n| --- | --- | --- |\n| Launch | 1 | 500 |"))
    assert not split.holds("Launch", f"1{space}500")


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        (
            "Find a phrase within 10 words of the marker. Include at least 100 words on costs. Keep the full report to at most 500 words.",
            (None, 500),
        ),
        ("Cover costs in 100-150 words. Write within 1,000-1,200 words.", (1000, 1200)),
        ("Find relevant sources, write within 1000-1200 words.", (1000, 1200)),
        (
            "Write a report about what you find within 80-120 words of ALPHA. Keep the report at most 500 words.",
            (None, 500),
        ),
    ],
)
def test_length_bound_scopes_report_clauses(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    ("row", "cells"),
    [
        ("| Draft` | State` | extra |", ("Draft`", "State`")),
        ("| `pending|`unknown | extra |", ("`pending", "`unknown")),
        ("| `a | b` | c | extra |", ("`a | b`", "c")),
    ],
)
def test_unmatched_ticks_with_surplus_cell_keep_declared_columns(row, cells):
    table = parse_blocks("| Draft | State |\n| --- | --- |\n" + row)[0]
    assert table.rows[1] == cells


@pytest.mark.parametrize("lead", ["1.2 results each", "1.2\u6761\u8fd4\u56de\u7ed3\u679c"])
def test_standalone_decimal_count_noun_or_classifier_stays_prose(lead):
    block = Block("paragraph", f"**{lead}**")
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    ("lead", "rest"),
    [
        ("1.2 V in Roman numerals", "Examples follow."),
        ("1.2 V in Popular Culture", "Examples follow."),
        ("1.2 V in pop culture", "Examples follow."),
    ],
)
def test_explicit_same_line_unit_initial_subsection_is_a_heading(lead, rest):
    assert _subheaded(Block("paragraph", f"**{lead}**: {rest}")) == [
        Block("heading", lead, level=3),
        Block("paragraph", rest),
    ]


@pytest.mark.parametrize("space", [" ", "\u202f"])
def test_highlight_rejects_partial_match_within_grouped_number(space):
    report = _Report(parse_blocks(f"Imported shipments totaled 1{space}500."))
    assert not report.holds("Imported shipments", "500")
    assert not report.holds("Imported shipments", "1")
    assert report.holds("Imported shipments", f"1{space}500")


def test_highlight_matches_four_digit_number_before_three_digit_number():
    report = _Report(parse_blocks("Latency fell in 2024 500 responses were logged."))
    assert report.holds("Latency fell", "2024")
    grouped = _Report(parse_blocks("Traffic reached 1 500 responses."))
    assert not grouped.holds("Traffic reached", "1")
    large = _Report(parse_blocks("Traffic reached 1 500 000 responses."))
    assert not large.holds("Traffic reached", "1 500")


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        (
            "Write a report with an introduction of 100-150 words. Keep the whole report at most 500 words.",
            (None, 500),
        ),
        ("Keep each section to 100-150 words.", None),
        ("Keep sections to at most 150 words.", None),
        ("Write 100-150 words per section.", None),
        ("Include at least 3 sources, write 1000-1200 words.", (1000, 1200)),
        ("Write 800-1000 words, with a conclusion.", (800, 1000)),
        ("Write a report with three sections in 1500-2000 words.", (1500, 2000)),
        ("Include 3 sections, 1000-1200 words.", (1000, 1200)),
        ("Cover the tradeoffs in 800-1000 words.", (800, 1000)),
        ("Write a report of 800-1000 words on sections 3 and 4 of the manual.", (800, 1000)),
        ("Cover costs in 100-150 words. Write within 1,000-1,200 words.", (1000, 1200)),
        ("Write a report. Devote 200-300 words to the conclusion.", None),
        ("Spend 100-150 words on the introduction.", None),
        ("Allocate at most 300 words to each section.", None),
        ("Spend 100-150 words on the final section.", None),
        ("Write 800-1000 words in sections with descriptive headings.", (800, 1000)),
        ("Write 800-1000 words in paragraphs.", (800, 1000)),
        ("Use 100-150 words for each substantive section. Write 800-1000 words total.", (800, 1000)),
        ("Use 100-150 words in section 2. Keep the full report to at most 900 words.", (None, 900)),
        ("Use 100-150 words in Section III. Keep the full report to at most 900 words.", (None, 900)),
        ("Section 2 should be 100-150 words. Keep the full report to at most 900 words.", (None, 900)),
        ("Section III should be 100-150 words. Keep the full report at most 500 words.", (None, 500)),
        ("Explain section 230 in at most 500 words.", (None, 500)),
    ],
)
def test_length_bound_leaves_out_limits_on_one_part(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("Write 200-300 words on the conclusion. Keep the report at most 500 words.", (None, 500)),
        ("Draft 200-300 words on the introduction. Keep the report at most 500 words.", (None, 500)),
        ("Write 200-300 words on the report's conclusion.", None),
        ("Write 200-300 words on its conclusion.", None),
        ("Include at most 100 words on costs.", None),
        ("Cover the tradeoffs in 800-1000 words for a general audience.", (800, 1000)),
        ("Cover the topic in 800-1000 words about the outlook.", (800, 1000)),
        ("Write 200-300 words on the 3 sections of the manual.", (200, 300)),
        ("Write 200-300 words on sections 3 and 4 of the manual.", (200, 300)),
        ("Write 200-300 words on section 2 of the manual. Keep the report at most 500 words.", (200, 300)),
    ],
)
def test_length_on_a_named_part_is_local_but_a_numbered_section_is_not(task, bound):
    assert length_bound(task) == bound


def test_two_code_spans_with_pipes_stay_in_their_cell():
    source = "| A | B |\n| --- | --- |\n| `a | b` and `c | d` | keep |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == ("`a | b` and `c | d`", "keep")
    page = render_page(source)
    assert "<td><code>a | b</code> and <code>c | d</code></td>" in page
    assert "<td>keep</td>" in page


def test_padded_code_span_followed_by_another_keeps_the_next_cell():
    source = "| A | B |\n| --- | --- |\n| Note `a | b ` plus `c | d` | Done |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == ("Note `a | b ` plus `c | d`", "Done")
    page = render_page(source)
    assert "<code>c | d</code></td><td>Done</td>" in page


def test_escaped_backtick_does_not_merge_table_cells():
    source = "| A | B |\n| --- | --- |\n| \\`draft | State` | extra |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == ("\\`draft", "State`")
    page = render_page(source)
    assert "<td>`draft</td>" in page
    assert "<td>State`</td>" in page


def test_balanced_code_span_in_short_table_row_is_preserved():
    source = "| A | B | C |\n| --- | --- | --- |\n| `left|right` | done |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == ("`left|right`", "done", "")
    page = render_page(source)
    assert "<td><code>left|right</code></td><td>done</td><td></td>" in page


@pytest.mark.parametrize(
    ("row", "cells"),
    [
        ("| Try `red|blue` | ready |", "<td>Try <code>red|blue</code></td><td>ready</td><td></td>"),
        ("| (`red|blue`). | ready |", "<td>(<code>red|blue</code>).</td><td>ready</td><td></td>"),
        ("| `red|blue` | it`s | don`t |", "<td><code>red|blue</code></td><td>it`s</td><td>don`t</td>"),
    ],
)
def test_code_span_merge_survives_the_stray_tick_fallback(row, cells):
    assert cells in render_page("| A | B | C |\n| --- | --- | --- |\n" + row)


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("Include at most 100 words about costs.", None),
        ("Include at most 100 words for costs.", None),
        ("Cover the tradeoffs in 800-1000 words for a general audience.", (800, 1000)),
        ("Write 5-7.5k words.", (5000, 7500)),
    ],
)
def test_handout_verb_about_for_and_scale_sharing(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("Spend 800-1000 words for the whole report.", (800, 1000)),
        ("Include 800-1000 words for the whole report.", (800, 1000)),
        ("Spend 800-1000 words on the report.", (800, 1000)),
        ("Include 800-1000 words for the document.", (800, 1000)),
        ("Spend at most 500 words on the body.", (None, 500)),
        ("Spend 800-1000 words for the entire research report.", (800, 1000)),
        ("Spend 800-1000 words for a complete report.", (800, 1000)),
        ("Spend 800-1000 words for the whole of the report.", (800, 1000)),
        ("Spend 800-1000 words on the report in English.", (800, 1000)),
        ("Include 800-1000 words for the report body.", (800, 1000)),
    ],
)
def test_handout_verb_report_target_keeps_whole_report_bound(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    "task",
    [
        "Spend at most 200 words on the report's methodology.",
        "Include 200-300 words about the report's conclusion.",
        "Cover 200-300 words on the report's findings.",
        "Spend 200-300 words on the report conclusions.",
        "Include at most 200 words about the report summary.",
    ],
)
def test_report_part_possessive_or_compound_is_not_whole_report_bound(task):
    assert length_bound(task) is None


@pytest.mark.parametrize(
    "task",
    [
        "Write 200-300 words on the report's methodology.",
        "Write 200-300 words about the report's conclusion.",
        "Draft 200-300 words on the report summary.",
        "Produce 200-300 words about the report's findings.",
        "Compose 200-300 words on the report conclusions.",
    ],
)
def test_write_or_draft_report_part_target_is_not_whole_report_bound(task):
    assert length_bound(task) is None


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("Write 200-300 words on the report.", (200, 300)),
        ("Draft 800-1000 words about the report.", (800, 1000)),
        ("Produce 800-1000 words for the whole report.", (800, 1000)),
        ("Compose 800-1000 words for the document.", (800, 1000)),
    ],
)
def test_write_or_draft_whole_report_target_keeps_whole_report_bound(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("Spend 800-1000 words on the report describing the findings.", (800, 1000)),
        ("Spend 800-1000 words on the 2024 report.", (800, 1000)),
        ("Spend 800-1000 words on the 50-page report.", (800, 1000)),
    ],
)
def test_report_target_keeps_continuation_and_number_modifier(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    "task",
    [
        "Spend at most 200 words on the whole of the report's methodology.",
        "Spend at most 200 words on the report 's methodology.",
        "Include 200-300 words about the report\u2019s conclusion.",
        "Spend 200-300 words for the total of the report's findings.",
    ],
)
def test_report_possessive_bypass_is_not_whole_report_bound(task):
    assert length_bound(task) is None


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        (
            "Write a report. The introduction will be 100-150 words. Keep the whole report at most 900 words.",
            (None, 900),
        ),
        ("The introduction needs to be 100-150 words. Keep the report at most 900 words.", (None, 900)),
        ("The introduction can be 100-150 words. Keep the report at most 900 words.", (None, 900)),
        ("The introduction would be 100-150 words. Keep the report at most 900 words.", (None, 900)),
        ("The conclusion of the report is 100-150 words. Keep the report at most 900 words.", (None, 900)),
        ("Each of the sections should be 100-150 words. Keep the report at most 900 words.", (None, 900)),
        ("Target 100-150 words for the summary. Keep the whole report 800-1000 words.", (800, 1000)),
    ],
)
def test_part_modals_and_report_scoped_range_preference(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        (
            "Find terms within approximately 1,000-1,200 words of the marker. Keep the report at most 500 words.",
            (None, 500),
        ),
        (
            "Find terms within an estimated 1,000-1,200 words of the marker. Keep the report at most 500 words.",
            (None, 500),
        ),
        ("Stay within approximately 1,000-1,200 words.", (1000, 1200)),
    ],
)
def test_within_search_window_anchored_by_clause(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    "lead",
    [
        "**1.5 \u03a9** was measured.",
        "**1.5 ohm** was measured.",
        "**1.5 \u00b5g** was measured.",
        "**1.5 GW** was measured.",
        "**1.5 Pa** was measured.",
        "**1.5 RPM** was measured.",
    ],
)
def test_uppercase_and_non_ascii_units_stay_paragraphs(lead):
    html = render_page(f"# Title\n\n## Results\n\n{lead}\n")
    assert "<h3>" not in html


def test_highlight_decimal_ending_in_three_digits_matches_before_space_number():
    report = _Report(parse_blocks("The ratio was 1.234 500 samples in 2024 500 runs."))
    assert report.holds("The ratio was", "1.234")
    assert report.holds("The ratio was", "2024")


@pytest.mark.parametrize(
    "task",
    [
        "Write 800-1000 words on the overall market.",
        "Write 800-1000 words on the total cost of ownership.",
        "Write 800-1000 words on the body language of CEOs.",
        "Spend 800-1000 words on the overall market.",
        "Spend 800-1000 words on the body language of CEOs.",
    ],
)
def test_general_report_topics_keep_whole_report_bound(task):
    assert length_bound(task) == (800, 1000)


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("Write 200-300 words on the whole of the market.", (200, 300)),
        ("Write 200-300 words on the whole of the report summary.", None),
        ("Write 800-1000 words on the whole of the report.", (800, 1000)),
    ],
)
def test_whole_of_phrase_requires_a_report_target(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    ("task", "bound"),
    [
        ("Write 800-1000 words on the competitive landscape.", (800, 1000)),
        ("Spend 800-1000 words on the competitive landscape.", (800, 1000)),
        ("Include 800-1000 words on the competitive landscape.", (800, 1000)),
        ("Cover 800-1000 words on the competitive landscape.", (800, 1000)),
        ("Write 800-1000 words for a general audience.", (800, 1000)),
        ("Spend 800-1000 words for a general audience.", (800, 1000)),
        ("Include 800-1000 words for a general audience.", (800, 1000)),
        ("Cover 800-1000 words for a general audience.", (800, 1000)),
        ("Spend 800-1000 words on the market.", (800, 1000)),
        ("Include at most 100 words on costs.", None),
        ("Include at most 100 words about costs.", None),
        ("Include at most 100 words for costs.", None),
    ],
)
def test_topic_targets_follow_report_scope_across_verbs(task, bound):
    assert length_bound(task) == bound


@pytest.mark.parametrize(
    "task",
    [
        "Spend at most 200 words on the report opening section.",
        "Write at most 300 words on the report detailed findings.",
        "Draft 200-300 words on the report concluding section.",
    ],
)
def test_report_compound_part_after_ing_or_ed_word_is_local(task):
    assert length_bound(task) is None


def test_report_participial_continuation_still_keeps_whole_report_bound():
    task = "Spend 800-1000 words on the report reporting the findings."
    assert length_bound(task) == (800, 1000)


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("see` a | b `", ("see` a | b `", "x")),
        ("see` a | b ` plus", ("see` a | b ` plus", "x")),
        ("see` a | b `, note", ("see` a | b `, note", "x")),
        ("see` a | b `). note", ("see` a | b `). note", "x")),
        ("see` a | b `; note", ("see` a | b `; note", "x")),
    ],
)
def test_padded_word_adjacent_code_span_ending_before_space_keeps_next_cell(cell, expected):
    source = f"| A | B |\n| --- | --- |\n| {cell} | x |"
    (table,) = parse_blocks(source)
    assert table.rows[1] == expected


@pytest.mark.parametrize("name", ["1.1 key findings", "1.1 market overview", "1.1 executive summary"])
def test_bold_numbered_lowercase_subheading_allows_common_phrases(name):
    assert _subheaded(Block("paragraph", f"**{name}**\nDetails.")) == [
        Block("heading", name, level=3),
        Block("paragraph", "Details."),
    ]


@pytest.mark.parametrize("lead", ["**1.5 \u79d2** was measured.", "**1.5 \u4e07\u5143** was measured."])
def test_bold_cjk_unit_after_space_stays_in_paragraph(lead):
    block = Block("paragraph", lead)
    assert _subheaded(block) == [block]


@pytest.mark.parametrize(
    "task",
    [
        "Spend at most 200 words about the article conclusion.",
        "Include at most 200 words about the document summary.",
        "Write at most 200 words about the paper conclusion.",
        "Draft 200-300 words on the document introduction.",
        "Cover 200-300 words on the article findings.",
        "Spend 200-300 words on the paper methodology.",
    ],
)
def test_report_noun_compounds_outside_report_are_local(task):
    assert length_bound(task) is None


@pytest.mark.parametrize("verb", ["Include", "Cover"])
def test_body_language_topic_stays_whole_report_bound(verb):
    assert length_bound(f"{verb} 800-1000 words on the body language of CEOs.") == (800, 1000)


@pytest.mark.parametrize("verb", ["Spend", "Include", "Cover"])
@pytest.mark.parametrize("part", ["section 2", "sections 3 and 4"])
def test_topic_verbs_keep_numbered_section_after_on_as_report_subject(verb, part):
    assert length_bound(f"{verb} 200-300 words on {part} of the manual.") == (200, 300)
