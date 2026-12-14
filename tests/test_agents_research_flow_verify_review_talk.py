"""The verify gate sends a revision back once when it talks about the review instead of to the reader.

A bounced draft is revised in a turn that just read a reviewer's objections, and the
revision ships as the report. Replays of real bounces showed the bounce prompt's own
instruction is not enough: a revision still opened sections like "response to the
review" or noted "(the original draft said 1.7x; corrected here)".
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO / "agents" / "raven-research" / "plugins" / "research-flow"
sys.path.insert(0, str(PLUGIN_DIR))

from research_flow.gates.verify import DraftReviewerGate, review_talk_lines  # noqa: E402
from research_flow.support import ledger as ledger_mod  # noqa: E402
from research_flow.support.harness_text import REVIEW_TALK_PREFIX, harness_ask_kind  # noqa: E402

from raven.contracts.loop_hooks import AgentHookContext  # noqa: E402
from raven.i18n import zh_lexicon  # noqa: E402


class _Passer:
    def __init__(self) -> None:
        self.calls = 0

    async def chat_with_retry(self, **kwargs):
        self.calls += 1
        return SimpleNamespace(content='{"pass": true, "unsupported_claims": [], "issues": []}')


def _ctx(answer: str, revisions: int) -> AgentHookContext:
    ctx = AgentHookContext(session_key="cli:test")
    ctx.iteration = 5
    ctx.response = SimpleNamespace(has_tool_calls=False, content=answer)
    ctx.messages = [{"role": "user", "content": "task"}, {"role": "tool", "name": "web_fetch", "content": "body"}]
    ctx.metadata["verify_gate"] = {
        "revisions": revisions,
        "reviews": revisions,
        "fail_open": 0,
        "passes": 0,
        "rejects": revisions,
    }
    return ctx


LEAK = "> Revenue grew 40%.\n\n## Notes on this revision\n\nThe reviewer's first objection does not hold.\n"


@pytest.fixture(autouse=True)
def _ledger_reset():
    yield
    ledger_mod.close_product_ledger()
    ledger_mod.set_ledger_dir(None)


@pytest.mark.asyncio
async def test_a_revision_that_answers_the_reviewer_is_sent_back_before_review():
    provider = _Passer()
    gate = DraftReviewerGate(provider, max_revisions=2)
    ctx = _ctx(LEAK, revisions=1)

    decision = await gate.after_iteration(ctx)

    assert decision.rollback is True
    assistant, ask = decision.rollback_inject
    assert assistant == {"role": "assistant", "content": LEAK.strip(), "_recovery_synthetic": True}
    assert ask["_recovery_synthetic"] is True, "the ask must not outlive the turn either"
    assert ask["content"].startswith(REVIEW_TALK_PREFIX)
    assert "- The reviewer's first objection does not hold." in ask["content"]
    assert provider.calls == 0, "a draft about to be rewritten is not worth a review"
    assert ctx.metadata["verify_gate"]["revisions"] == 1, "the clean copy does not spend a revision"


@pytest.mark.asyncio
async def test_the_clean_copy_is_asked_for_once_and_then_reviewed():
    provider = _Passer()
    gate = DraftReviewerGate(provider, max_revisions=2)
    ctx = _ctx(LEAK, revisions=1)
    await gate.after_iteration(ctx)

    ctx.response = SimpleNamespace(has_tool_calls=False, content=LEAK)
    decision = await gate.after_iteration(ctx)

    assert decision.rollback is False
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_the_written_report_and_each_revision_can_get_one_clean_copy():
    class Rejecter:
        async def chat_with_retry(self, **kwargs):
            return SimpleNamespace(content='{"pass": false, "unsupported_claims": ["Revenue grew 40%"], "issues": []}')

    gate = DraftReviewerGate(Rejecter(), max_revisions=2)
    ctx = _ctx("The first draft misstated the growth rate.", revisions=0)
    ctx.metadata["write_phase"] = {"asked": True}
    assert (await gate.after_iteration(ctx)).rollback_inject[-1]["content"].startswith(REVIEW_TALK_PREFIX)

    for revision in (1, 2):
        ctx.response.content = "Revenue grew 40%."
        assert (await gate.after_iteration(ctx)).rollback
        assert ctx.metadata["verify_gate"]["revisions"] == revision

        ctx.response.content = LEAK
        assert (await gate.after_iteration(ctx)).rollback_inject[-1]["content"].startswith(REVIEW_TALK_PREFIX)
    assert not (await gate.after_iteration(ctx)).rollback


@pytest.mark.asyncio
async def test_a_first_draft_is_never_checked():
    # No review has happened yet, so the words can only be about the subject - a report
    # on peer review, say - and must reach the reviewer untouched.
    provider = _Passer()
    gate = DraftReviewerGate(provider, max_revisions=1)
    decision = await gate.after_iteration(_ctx(LEAK, revisions=0))

    assert decision.rollback is False
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_the_report_the_write_step_asked_for_is_checked_for_draft_talk():
    # It follows a draft set aside, and shipped "the first draft had these errors"
    # with no review in between.
    provider = _Passer()
    gate = DraftReviewerGate(provider, max_revisions=1)
    leak = f"{zh_lexicon.DRAFT_TALK_MARKERS[1]}: Task Arithmetic is ICLR 2023, not NeurIPS 2022."
    ctx = _ctx(f"> Merging works.\n\n{leak}\n", revisions=0)
    ctx.metadata["write_phase"] = {"asked": True}

    decision = await gate.after_iteration(ctx)

    assert decision.rollback is True and f"- {leak}" in decision.rollback_inject[1]["content"]
    assert provider.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "line",
    [
        "The reviewer's first objection does not hold.",
        f"SWE-bench doubled over the {zh_lexicon.REVIEW_TALK_MARKERS[4]}.",
    ],
    ids=["review_words", "previous_release"],
)
async def test_the_written_report_reads_only_the_draft_phrases(line):
    # No review has happened yet, and "the previous version" names a product's last release.
    provider = _Passer()
    ctx = _ctx(f"> Revenue grew 40%.\n\n{line}\n", revisions=0)
    ctx.metadata["write_phase"] = {"asked": True}

    decision = await DraftReviewerGate(provider, max_revisions=1).after_iteration(ctx)

    assert decision.rollback is False and provider.calls == 1


@pytest.mark.asyncio
async def test_a_revision_past_the_budget_is_still_cleaned(tmp_path):
    ledger_mod.set_ledger_dir(tmp_path)
    ledger = Path(ledger_mod.open_product_ledger("l"))
    gate = DraftReviewerGate(_Passer(), max_revisions=1)

    decision = await gate.after_iteration(_ctx(LEAK, revisions=1))

    assert decision.rollback is True
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]
    outcome = [r for r in rows if r["op"] == "verify"]
    assert [r["outcome"] for r in outcome] == ["review_talk"]
    assert outcome[0]["reviewed"] is False


@pytest.mark.parametrize("marker", zh_lexicon.REVIEW_TALK_MARKERS)
def test_every_chinese_marker_is_caught(marker):
    assert review_talk_lines(f"Revenue 1.4x ({marker} 1.7x)\nclean line") == [f"Revenue 1.4x ({marker} 1.7x)"]


def test_the_subjects_own_words_and_addresses_are_no_review_talk():
    """A report on peer review or code review uses the words of the review; an address can hold them too."""
    report = "Peer reviewers disagree in 30% of cases.\nSee https://example.com/the-review/reviewer-guide"
    assert review_talk_lines(report, "How reliable is peer review? Who is a good reviewer?") == []
    assert review_talk_lines(report) == ["Peer reviewers disagree in 30% of cases."]
    leak = "The reviewer's first objection does not hold, as the first draft said."
    assert review_talk_lines(f"Peer review.\n{leak}", "How reliable is peer review?") == [leak]


@pytest.mark.parametrize(
    ("task", "line"),
    [
        ("How does peer review work?", "Peer reviewers score each paper independently."),
        ("How does code review work?", "Code review catches bugs and improves maintainability."),
        ("What controls video playback?", "A previewer plays the first few seconds."),
    ],
)
def test_review_talk_ignores_task_vocabulary_and_matches_whole_words(task, line):
    assert review_talk_lines(line, task) == []


def test_a_review_topic_task_still_catches_a_leak_about_this_review():
    task = "How reliable is peer review?"
    leak = "The reviewer objected to the latency claim."
    report = f"Peer reviewers disagree in 30% of cases.\n{leak}"
    assert review_talk_lines(report, task) == [leak]


def test_a_review_topic_line_with_the_ed_form_keeps_its_vocabulary():
    assert review_talk_lines("In peer-reviewed venues, reviewers rarely agree.", "How reliable is peer review?") == []


def test_a_task_that_uses_the_reviewer_word_still_catches_a_leak():
    task = "How reliable is peer review? Who is a good reviewer?"
    leak = "Reviewer 2 objected to the claim."
    assert review_talk_lines(leak, task) == [leak]


@pytest.mark.parametrize("reviewer", ["Reviewer 2", "Reviewer Smith"])
def test_a_numbered_or_named_reviewer_is_a_leak_on_a_review_topic_task(reviewer):
    task = "How reliable is peer review?"
    leak = f"{reviewer} objected to the claim."
    report = f"Peer review varies by field.\n{leak}"
    assert review_talk_lines(report, task) == [leak]


def test_a_request_about_the_method_is_a_leak_on_a_review_topic_task():
    task = "How reliable is peer review?"
    leak = "The reviewer asked for a clearer explanation of the method."
    report = f"Peer review varies by field.\n{leak}"
    assert review_talk_lines(report, task) == [leak]


def test_a_review_topic_task_keeps_its_subject_vocabulary():
    task = "How reliable is peer review?"
    report = "Peer review varies by field.\nReviewers disagree in 30% of cases."
    assert review_talk_lines(report, task) == []


def test_a_review_topic_task_keeps_a_later_paragraph_clean():
    task = "How reliable is peer review?"
    report = "Peer review varies by field.\n\nReviewers disagree in 30% of cases."
    assert review_talk_lines(report, task) == []


def test_a_review_topic_task_keeps_a_subject_heading_out_of_the_bounce():
    task = "How reliable is peer review?"
    assert review_talk_lines("## Peer review\n\nReviewers disagree in 30% of cases.", task) == []


def test_generic_headings_keep_a_review_topic_task_clean():
    task = "How reliable is peer review?"
    report = (
        "## Introduction\n\nPeer review is a gatekeeping process.\n\n## Evidence\n\nReviewers disagree in 30% of cases."
    )
    assert review_talk_lines(report, task) == []


def test_a_nested_heading_keeps_a_review_topic_task_clean():
    task = "How reliable is peer review?"
    report = "## Peer review\n\n### Reliability\n\nReviewers disagree in 30% of cases."
    assert review_talk_lines(report, task) == []


def test_a_reviewer_task_without_the_peer_review_phrase_is_still_a_review_topic_task():
    task = "Who is a good reviewer?"
    assert review_talk_lines("Reviewers disagree in 30% of cases.", task) == []


def test_a_review_topic_task_keeps_a_third_party_conclusion_clean():
    task = "How reliable is peer review?"
    report = "Peer review varies by field.\nReviewers questioned the conclusions of the study."
    assert review_talk_lines(report, task) == []


def test_a_neutral_possessive_on_a_review_topic_task_is_not_a_leak():
    task = "How reliable is peer review?"
    report = "Peer review varies by field.\nThe reviewer's feedback was positive."
    assert review_talk_lines(report, task) == []


def test_an_answer_reference_alone_does_not_make_subject_talk_a_leak():
    task = "How reliable is peer review?"
    report = "This report shows that peer reviewers disagree in 30% of cases."
    assert review_talk_lines(report, task) == []


def test_a_review_topic_task_does_not_excuse_a_leak_on_the_same_line():
    task = "How reliable is peer review?"
    leak = "Peer review is flawed; the reviewer rejected the latency claim."
    assert review_talk_lines(leak, task) == [leak]


def test_a_review_topic_task_keeps_generic_rejection_vocabulary_clean():
    task = "How reliable is peer review?"
    report = "Peer review screens submissions.\nReviewers rejected 30% of submissions."
    assert review_talk_lines(report, task) == []


def test_a_reviewers_objection_on_a_review_topic_task_is_a_leak():
    task = "How reliable is peer review?"
    leak = "The reviewer's first objection does not hold."
    assert review_talk_lines(f"Peer review varies.\n{leak}", task) == [leak]


@pytest.mark.parametrize(
    "leak",
    [
        "The reviewer rejected the draft.",
        "The reviewer rejected the report.",
        "The reviewer rejected the answer.",
        "The reviewer rejected our claim about the study.",
        "The reviewer's comment does not hold.",
    ],
)
def test_a_review_topic_task_catches_answer_artifact_and_comment_leaks(leak):
    task = "How reliable is peer review?"
    report = f"Peer review varies by field.\n{leak}"
    assert review_talk_lines(report, task) == [leak]


def test_a_title_case_subject_heading_is_not_a_named_reviewer():
    task = "How reliable is peer review?"
    assert review_talk_lines("## Reviewers Disagree in 30% of Cases", task) == []


@pytest.mark.parametrize("heading", ["## Reviewer Feedback", "## Reviewer Comments"])
def test_a_singular_title_case_subject_heading_is_not_a_named_reviewer(heading):
    task = "How reliable is peer review?"
    assert review_talk_lines(heading, task) == []


@pytest.mark.parametrize(
    "leak",
    [
        "The reviewer's comments were addressed.",
        "The reviewers' comments were addressed.",
        "The reviewer raised concerns about our claim.",
    ],
)
def test_a_review_topic_task_catches_plural_owner_and_common_action_leaks(leak):
    task = "How reliable is peer review?"
    report = f"Peer review varies by field.\n{leak}"
    assert review_talk_lines(report, task) == [leak]


def test_a_review_topic_task_keeps_a_common_verb_with_a_subject_owner_clean():
    task = "How reliable is peer review?"
    report = "Peer review varies by field.\nReviewers raised concerns about the study."
    assert review_talk_lines(report, task) == []


@pytest.mark.parametrize("phrase", ["earlier drafts", "previous drafts", "original drafts", "first drafts"])
def test_plural_draft_phrases_are_still_draft_talk(phrase):
    line = f"The {phrase} had these errors."
    assert review_talk_lines(line) == [line]


def test_a_clean_answer_has_no_lines_and_the_ask_is_a_harness_ask():
    assert review_talk_lines("> Revenue grew 40%.\n\n## Sources\n\n1. https://example.com") == []
    assert harness_ask_kind(REVIEW_TALK_PREFIX + " anything") == "review_talk"
