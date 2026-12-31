"""Cleanup rules for a model-answered session title."""

from __future__ import annotations

from typing import Any

import pytest

from raven.session.title import (
    TITLE_BUDGET,
    TITLE_DISCARD_FACTOR,
    _matches_request,
    build_title_prompt,
    clean_model_title,
    clip_auto_title,
    collapse_to_line,
    extract_title,
    generate_title,
    title_tool_schema,
)
from raven.utils.text import CJK_RE


class _Call:
    def __init__(self, arguments: object) -> None:
        self.arguments = arguments


class _Response:
    def __init__(self, tool_calls: list[_Call] | None = None, content: str | None = None) -> None:
        self.tool_calls = tool_calls or []
        self.content = content


class _Provider:
    def __init__(self, title: str) -> None:
        self.title = title

    async def chat_with_retry(self, **_: Any) -> _Response:
        return _Response([_Call({"title": self.title})])


def test_prompt_and_tool_keep_the_request_language_and_task() -> None:
    opening = "Quoi de neuf dans la version 2 ?"
    system, user = build_title_prompt(opening, budget=17)
    tool = title_tool_schema(budget=17)[0]["function"]
    description = tool["parameters"]["properties"]["title"]["description"]

    assert user == {"role": "user", "content": opening}
    assert "Match the language of the request" in system["content"]
    assert "Do not translate" in system["content"]
    assert "Preserve names and acronyms" in system["content"]
    assert "specific action, issue or metric" in system["content"]
    assert "at most 17 characters" in system["content"]
    assert "17 characters in the language of the request" in description
    assert "Name the specific task or question" in description
    for instruction in (system["content"], description):
        assert "English" not in instruction
        assert "Chinese" not in instruction
        assert not CJK_RE.search(instruction)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('"Fix the login redirect"', "Fix the login redirect"),
        ("Title: Fix the login redirect", "Fix the login redirect"),
        ("**Fix the login redirect**", "Fix the login redirect"),
        ('**"Fix the login redirect"**', "Fix the login redirect"),
        ("Fix the login redirect.", "Fix the login redirect"),
        ("Fix the\nlogin redirect", "Fix the login redirect"),
    ],
)
def test_recoverable_decoration_is_stripped_not_refused(raw: str, expected: str) -> None:
    """A label, wrapping quotes, emphasis or a trailing stop is formatting noise.

    Refusing these would throw away a title that is otherwise exactly right,
    which is the whole content of the answer.
    """
    assert clean_model_title(raw) == expected


def test_answer_within_budget_is_kept_whole() -> None:
    title = "x" * TITLE_BUDGET
    assert clean_model_title(title) == title


def test_answer_over_budget_is_clamped() -> None:
    assert clean_model_title("y" * (TITLE_BUDGET + 4)) == "y" * TITLE_BUDGET


@pytest.mark.parametrize(
    ("raw", "budget", "expected"),
    [
        ("Check Skylark / Pine status", TITLE_BUDGET, "Check Skylark / Pine"),
        ("Ship Skylark Build Today", TITLE_BUDGET, "Ship Skylark Build Today"),
        ("Ship Skylark Build Today safely", TITLE_BUDGET, "Ship Skylark Build Today"),
        ("Check Skylark / Pine status", 17, "Check Skylark"),
        ("Fix checkout timeout", 13, "Fix checkout"),
        ("Inspect src/features/ layout", 24, "Inspect src/features"),
        ("Check ABC- DEF ghi", 12, "Check ABC"),
    ],
)
def test_clamp_keeps_complete_words(raw: str, budget: int, expected: str) -> None:
    assert clean_model_title(raw, budget=budget) == expected


@pytest.mark.parametrize(
    ("raw", "budget", "expected"),
    [
        ("Fix https://example.com/very/long/path", TITLE_BUDGET, "Fix https://example.com"),
        ("Fix src/features/composer/store.ts", TITLE_BUDGET, "Fix src/features/compose"),
        (
            "Please investigate src/features/composer/store.ts error",
            40,
            "Please investigate src/features/composer",
        ),
        ("Fix checkout https://example.com/very/long/path", TITLE_BUDGET, "Fix checkout"),
        ("Check Skylark-Web latency", 14, "Check Skylark"),
    ],
)
def test_clamp_hard_cuts_when_the_word_boundary_keeps_less_than_half_the_budget(
    raw: str, budget: int, expected: str
) -> None:
    """A short first word before a long path or token must not collapse the title."""
    assert clean_model_title(raw, budget=budget) == expected


@pytest.mark.parametrize(
    ("raw", "budget", "expected"),
    [
        ("-" * 41, 40, "-" * 40),
        ("/" * 41, 40, "/" * 40),
        (" " * 41, 40, " " * 40),
        ("-" * 8 + " " + "x" * 40, 10, "-" * 8 + " x"),
        ("-" * 7 + " " + "-" * 40, 8, "-" * 7 + " "),
    ],
)
def test_clip_keeps_the_unstripped_cut_when_stripping_empties_it(raw: str, budget: int, expected: str) -> None:
    """A cut made only of separator characters must not collapse to empty."""
    assert clip_auto_title(raw, budget) == expected


def test_answer_past_the_discard_line_is_refused_rather_than_clamped() -> None:
    """Past the discard line the model plainly ignored the instruction.

    Clamping there would publish the opening fragment of a sentence as if it
    were a name; the caller's mechanical title is the better of the two.
    """
    assert clean_model_title("z" * (TITLE_BUDGET * TITLE_DISCARD_FACTOR + 1)) is None


@pytest.mark.parametrize("raw", ["", "   ", "\n\n", '""', "Title:"])
def test_answers_with_nothing_in_them_are_refused(raw: str) -> None:
    assert clean_model_title(raw) is None


def test_collapse_folds_every_run_of_whitespace() -> None:
    assert collapse_to_line("  a \n\t b   c  ") == "a b c"


def test_extract_reads_the_tool_call_arguments_as_json_string() -> None:
    assert extract_title(_Response([_Call('{"title": "Ship it"}')])) == "Ship it"


def test_extract_reads_the_tool_call_arguments_as_dict() -> None:
    assert extract_title(_Response([_Call({"title": "Ship it"})])) == "Ship it"


def test_extract_skips_a_call_whose_arguments_are_not_json() -> None:
    """One unparseable call must not hide a usable one behind it."""
    assert extract_title(_Response([_Call("not json"), _Call({"title": "Ship it"})])) == "Ship it"


def test_prose_is_not_salvaged_when_the_model_skipped_the_tool_call() -> None:
    """Preamble is invisible to the cleanup, which anchors its label at the start.

    "Sure! Here's a title: Fix the login redirect" is 43 codepoints, under the
    discard line, and would be published as "Sure! Here's a title: Fi".
    """
    assert extract_title(_Response(content="Sure! Here's a title: Fix the login redirect")) is None
    assert extract_title(_Response(content="Ship it")) is None


def test_extract_returns_none_when_there_is_nothing_to_read() -> None:
    assert extract_title(_Response(content="   ")) is None


@pytest.mark.parametrize(
    ("title", "opening", "expected"),
    [
        ("Skylark", "Why did the Skylark build fail?", False),
        ("Skylark Build Failure", "Why did the Skylark build fail?", True),
        ("Skylark", "Skylark", True),
        ("Skylark", "Skylark-Web", True),
        ("Skylark", "Check Skylark-Web latency", True),
        ("Skylark-Web", "Check Skylark-Web latency", False),
        ("Error", "Fix the login timeout", True),
        ("Error", "Fix the Error timeout", False),
        ("Fix login redirect", "\u4fee\u590d\u767b\u5f55\u8df3\u8f6c", True),
        ("\u53d1\u5e03\u65b0\u7248\u672c", "\u4fee\u590d\u767b\u5f55\u8df3\u8f6c", True),
        ("Skylark \u7248\u672c\u8bf4\u660e", "Summarize the Skylark release notes", False),
        ("Skylark \u6784\u5efa", "Skylark \u6784\u5efa\u5931\u8d25", True),
    ],
)
def test_matches_request_boundaries(title: str, opening: str, expected: bool) -> None:
    """The guard rejects only a Han-script title under a request without Han
    characters, or a single non-Han token lifted from a longer request.

    It does not judge translation or meaning: an English title for a Chinese
    request, an unrelated Chinese title for a Chinese request, and a single
    token absent from the request are all accepted. A hyphenated token is
    matched whole, so ``Skylark`` passes against ``Skylark-Web``. These gaps
    are recorded as current policy rather than tightened here.
    """
    assert _matches_request(title, opening) is expected


@pytest.mark.asyncio
async def test_rejected_title_is_logged_without_the_title(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []
    monkeypatch.setattr("raven.session.title.logger.debug", messages.append)

    assert await generate_title(_Provider("\u53d1\u5e03\u8bf4\u660e"), "Summarize the release notes") is None
    assert messages == ["session title: model answered in a script the request did not use; keeping fallback"]
    assert "\u53d1\u5e03\u8bf4\u660e" not in messages[-1]

    messages.clear()
    assert await generate_title(_Provider("Skylark"), "Why did the Skylark build fail?") is None
    assert messages == ["session title: model repeated one word of the request; keeping fallback"]
    assert "Skylark" not in messages[-1]


@pytest.mark.asyncio
async def test_multi_word_title_is_matched_before_it_is_clipped_to_one_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: list[str] = []
    monkeypatch.setattr("raven.session.title.logger.debug", lambda msg, *args: messages.append(msg.format(*args)))

    title = await generate_title(
        _Provider("Internationalization problems"),
        "Fix internationalization issues",
        budget=TITLE_BUDGET,
    )

    assert title == "Internationalization"
    assert messages == []
