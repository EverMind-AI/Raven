"""The turn execution path: dispatch, the agent loop, streaming, recovery,
persistence.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
from typing import TYPE_CHECKING

from raven.agent import turn_clock
from raven.agent.context.silence import is_silence, reads_loose_silence, teaches_silence
from raven.agent.loop._shared import (
    _ABORTED_ACTION_REPLY,
    _CONTEXT_PARTS_KEY,
    _CONTEXT_USED_KEY,
    _DELEGATED_KEY,
    _HOOK_INJECTED_KEY,
    _MAX_ITER_STATIC_FALLBACK,
    _MAX_ITER_SYNTHESIS_PROMPT,
    _MID_TURN_USER_KEY,
    _NOTICE_KEY,
    _ORIGIN_KEY,
    _REASONING_MS_KEY,
    _REPLIED_VIA_TOOL_KEY,
    _SILENT_KEY,
    _SKIP_AFTER_SEND_ORIGINS,
    _SKIP_USER_INBOUND_ORIGINS,
    _STALLED_STATIC_FALLBACK,
    _STALLED_SYNTHESIS_PROMPT,
    _TOOL_DIFF_KEY,
    _TOOL_DURATION_MS_KEY,
    _TOOL_FILE_REMOVED_KEY,
    _TOOL_FILE_WRITTEN_KEY,
    _TOOL_METADATA_KEY,
    _TOOL_OK_KEY,
    _TOOL_PREVIEW_MAX_CHARS,
    _WALL_CLOCK_STATIC_FALLBACK,
    POST_TOOL_NUDGE,
    SKIPPED_AFTER_BLOCKED_CALL,
    Any,
    AskUserTool,
    Awaitable,
    Callable,
    ContextBuilder,
    Continuation,
    LLMResponse,
    LoopOutcome,
    MemoryStore,
    MessageTool,
    NoProgressAction,
    NoProgressGuard,
    Origin,
    RecoveryAction,
    Session,
    TurnSynthesisPolicy,
    _appended_by_hook,
    _call_window,
    _display_label,
    _file_change_payload,
    _file_composed_reply,
    _file_removed_payload,
    _file_written_payload,
    _first_line,
    _runtime_origin,
    _stamp_context_used,
    _stamp_reasoning_ms,
    _stamp_replied_via_tool,
    _strip_inline_images,
    append_hook_note,
    asyncio,
    autofill_resolver,
    current_autofill,
    failure_class,
    is_hard_tool_failure,
    is_only_think_debris,
    json,
    logger,
    loop_break_nudge,
    merge_mid_turn,
    monotonic,
    replace,
    semconv,
    stream_llm_call,
    strip_think_blocks,
    time,
    trace,
    turn_ask_kind,
    turn_budgets,
    turn_question,
    turn_synthesis,
    uuid4,
    workdir,
)
from raven.agent.loop.dead_end import NO_RESPONSE_FALLBACK, dead_reasons
from raven.agent.loop.failure_text import attach_full_detail, full_failure_text, response_failure_text
from raven.agent.loop.first_call import FirstCallGuard
from raven.agent.loop.recovery import (
    CONTEXT_WINDOW_CONTINUATION,
    CONTEXT_WINDOW_FAILURE,
    EMPTY_REPLY_FAILURE,
    MAX_CONTINUATIONS,
    NETWORK_CUT_CONTINUATION,
    OUTPUT_LIMIT_CONTINUATION,
    PARTIAL_STREAM_NOTE,
    REFUSAL_EXPLANATION,
    REFUSAL_FAILURE,
    REFUSAL_NO_EXPLANATION,
    THINKING_ONLY_FAILURE,
    THINKING_ONLY_UNRETRIED_FAILURE,
    TRUNCATED_FAILURE,
    TRUNCATED_UNCONTINUED_FAILURE,
    ContinuationGate,
    DraftGate,
    EmptyAttempt,
    RecoveryState,
    ReplyKind,
    SilenceGate,
    cut_reasoning_head,
    decide,
    empty_retry_delay,
    has_thinking_to_refeed,
    leaves_think_block_open,
    looped,
    next_step_down,
    output_limit_retry_base,
    reasoning_excerpt,
    reply_kind,
    resend_budget,
)
from raven.agent.session_effort import of as session_effort_of
from raven.agent.tools.registry import call_failed
from raven.agent.tools.removals import RemovalWatch
from raven.agent.turn_report import REPORT_INSTRUCTION
from raven.agent.window import shrink
from raven.agent.window.images import (
    ATTACHED_IMAGE_KEY,
    ATTACHED_NOTICE_KEY,
    IMAGE_SOURCES_KEY,
    attached_notice_in,
    attached_notice_mark,
    filed_image_note,
    image_sources,
)
from raven.agent.window.parts import ATTACHMENT_NOTES_KEY, measure_parts
from raven.agent.window.turn_log import OPENING_KEY, ROW_ID_KEY, STAND_IN_KEY, TURN_LOG_KEY, TurnLog
from raven.contracts.harness import (
    ActionRequest,
    CapabilityRequest,
    PlanningRequest,
    ShrinkResult,
    WindowPressure,
    WindowState,
)
from raven.contracts.loop_hooks import HookDecision
from raven.observability.purpose import purpose as _llm_purpose
from raven.permissions.turn import set_current_tool_call_id
from raven.providers import usage_record
from raven.providers.base import bound_llm_detail, canonical_llm_error, llm_error_summary, parse_llm_error
from raven.providers.first_byte import first_byte_budget
from raven.providers.reasoning_loop import LOOP_REDIRECT_NOTE, MAX_LOOP_REDIRECTS
from raven.providers.text_tool_calls import recover_text_tool_calls
from raven.providers.tool_calls import openai_tool_call
from raven.session.manager import BUDGET_STOP_TURN_AT, OUTPUT_LIMIT_TURN_AT, SessionWriterConflictError
from raven.session.refs import cap_tool_result, tool_result_view
from raven.session.tool_output import bound_tool_result, direction_for
from raven.session.turn_shape import REPLIED_VIA_TOOL, TakeBack, TakeBackStep
from raven.spine.events import bound_failure_text
from raven.spine.scheduler import describe_failure
from raven.spine.turn import AnswerlessTurnError
from raven.token_wise import usage_context
from raven.token_wise.turn_spend import TurnSpend
from raven.tracing import config as tracing_config
from raven.utils.tokens import estimate_message_tokens, estimate_prompt_tokens

if TYPE_CHECKING:
    from pathlib import Path

    from raven.agent.loop.checkpoint import CheckpointService
    from raven.contracts.token_strategy import UsageSnapshot
    from raven.providers.base import ErrorClassification
    from raven.spine.events import NoticeKind
    from raven.spine.runner import Drain, Emit, TurnOutcome
    from raven.spine.turn import TurnReport, TurnRequest


def _scrubbed_result(arguments: Any, text: str, *, agent_output: bool = False) -> str:
    """Preserve agent content and scrub credentials from local tool results.

    A read of a dotfile config under home loses its key values, and any value
    Raven itself holds is replaced by where it is kept. Applied where the result
    is first read, so the preview logged and sent to the page is the same text
    the model gets.
    """
    from raven.config.held_secrets import scrub_tool_output

    return text if agent_output else scrub_tool_output(arguments, text)


def _scrubbed_blocks(arguments: Any, blocks: Any, *, agent_output: bool = False) -> Any:
    """The image-bearing form of a result, its text parts scrubbed like :func:`_scrubbed_result`."""
    from raven.config.held_secrets import scrub_tool_blocks

    return blocks if agent_output else scrub_tool_blocks(arguments, blocks)


def _llm_failure_category(verdict: ErrorClassification | None) -> str:
    """The category a model call the loop gave up on is recorded by."""
    return verdict.category if verdict is not None else "unknown"


def _llm_failure_detail(content: str | None, verdict: ErrorClassification | None) -> str:
    """The one line a model call the loop gave up on is reported by.

    The error response's own text, which is the provider's account of the
    failure and nothing else -- no setting decides which of two meanings the
    content carries. A response with no text at all still needs a sentence the
    readers of that format can parse.

    A canonical sentence arrives bounded from the constructor that built it; a
    provider that words a failure its own way (the upstream-transport-failure
    account) is bounded here, so every route out of a failed call carries the
    same ceiling.
    """
    text = (content or "").strip()
    if text:
        return text if parse_llm_error(text) is not None else bound_llm_detail(text)
    category = _llm_failure_category(verdict)
    return canonical_llm_error(category, None, "the provider gave no detail")


def _recovery_failure_text(kind: ReplyKind, response: LLMResponse, visible: str | None, spent: RecoveryState) -> str:
    """What a turn is failed with when recovery could not mend a reply of ``kind``, at full length.

    Scrubbed here, ahead of the bounded copy the lane carries, because two of
    the four texts quote the model: its reasoning, or its own refusal.
    ``spent`` is what recovery tried, which the words must not overstate: they
    count only what was asked again about this reply -- its step's asks, of its
    kind -- and not what the turn tried for other replies.
    """
    asked = spent.step_asks[kind]
    if kind is ReplyKind.THINKING_ONLY:
        head = THINKING_ONLY_FAILURE if asked else THINKING_ONLY_UNRETRIED_FAILURE
        excerpt = reasoning_excerpt(response)
        # Hermes appends the excerpt only when the reasoning left text; without
        # it the sentence would end on a colon that leads nowhere.
        text = f"{head}\n\n{excerpt}" if excerpt else head.partition(" Its last reasoning")[0]
    elif kind is ReplyKind.TRUNCATED:
        if response.truncation_reason == "context_window":
            text = CONTEXT_WINDOW_FAILURE
        else:
            text = (
                TRUNCATED_FAILURE.format(n=asked, s="" if asked == 1 else "s")
                if asked
                else TRUNCATED_UNCONTINUED_FAILURE
            )
    elif kind is ReplyKind.REFUSAL:
        explanation = visible or reasoning_excerpt(response)
        text = REFUSAL_FAILURE + (
            REFUSAL_EXPLANATION.format(text=explanation) if explanation else REFUSAL_NO_EXPLANATION
        )
    else:
        text = EMPTY_REPLY_FAILURE
    return full_failure_text(text)


def _drop_trailing_prefills(messages: list[dict[str, Any]]) -> None:
    """Take the prefill rows a step left at the end of ``messages`` back off."""
    while messages and messages[-1].get("role") == "assistant" and messages[-1].get("_recovery_synthetic"):
        messages.pop()


def _marker_failure(reason: str | None) -> str:
    """How a broken turn's marker tells the MODEL the turn failed.

    Separated from ``turn_ended.reason``, which keeps the provider's own
    account for whoever is diagnosing the failure, the way ``notice`` and
    ``origin`` are separated from what the model reads. A vendor body is not
    written for a model: it spends context on a masked key and an account URL,
    and reads as something to answer rather than as the end of the turn.
    """
    parsed = parse_llm_error(reason or "")
    if parsed is not None:
        category, provider, _detail = parsed
        return llm_error_summary(category, provider)
    return reason or "unknown error"


def _without_tool_ok(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` with the loop-only tool verdict removed from a provider payload."""
    out: list[dict[str, Any]] | None = None
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or _TOOL_OK_KEY not in row:
            continue
        if out is None:
            out = list(rows)
        out[index] = {key: value for key, value in row.items() if key != _TOOL_OK_KEY}
    return rows if out is None else out


def _display_tokens(message: dict[str, Any]) -> int:
    """What one row costs the annotator, which reads the display form.

    ``wire_content``, ``wire_after`` and the filed turn scratch are replay-only: the reader-facing body
    is ``content``, so counting the forms the model was sent against this budget
    would trim a tail the annotator never sees.
    """
    from raven.utils.wire import TURN_SCRATCH_FIELD, WIRE_AFTER_FIELD, WIRE_CONTENT_FIELD

    replay_only = (WIRE_CONTENT_FIELD, WIRE_AFTER_FIELD, TURN_SCRATCH_FIELD)
    return estimate_message_tokens({key: value for key, value in message.items() if key not in replay_only})


def _first_turns_within(messages: list[dict[str, Any]], budget: int) -> tuple[list[dict[str, Any]], bool]:
    """The leading whole turns of ``messages`` that fit in ``budget`` tokens.

    The path this step replaces bounded its input by a token budget; without
    one a declined annotation is retried next turn with the tail one turn
    longer, so a tail that was refused for its size is refused larger every
    time and the log stops being written for that session. A tool result
    reaches the annotator as at most a 16k-character view
    (``tool_result_view``), and is counted here as that view, so a handful of
    tool-heavy turns reaches that point.

    Cuts only where a turn ends -- the next ``role == "user"`` -- so the
    annotator still sees whole exchanges. A first turn that alone exceeds the
    budget is still returned whole, because sending nothing would stall the
    cursor on it forever; the second return value says so, and the caller
    needs it. Nothing else records that such a turn was sent, so a refusal
    would otherwise rebuild the same tail and send the same oversized prompt
    on every qualifying turn after it.
    """
    if budget <= 0 or not messages:
        return messages, False
    spent = 0
    cut = 0
    for i, m in enumerate(messages):
        if i and m.get("role") == "user":
            if spent > budget:
                return (messages[:cut], False) if cut else (messages[:i], True)
            cut = i
        if m.get("role") == "tool" and isinstance(m.get("content"), str):
            spent += _display_tokens({**m, "content": tool_result_view(m["content"])})
        else:
            spent += _display_tokens(m)
    if spent <= budget:
        return messages, False
    return (messages[:cut], False) if cut else (messages, True)


def _turns_a_person_opened(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``messages`` without the turns the runtime opened for itself.

    The origin mark rides on the one message that opens a turn -- the user
    entry (``initial_messages[-1]`` at the stamp site) -- and nothing else in
    that turn carries it: the reply the model writes, its tool calls and their
    results are all saved unmarked. Deciding message by message would drop a
    Sentinel turn's question and keep its answer, which is the half that ends
    up in ``episodes.md``, which two Sentinel producers read.

    So the turn decides. A ``role == "user"`` entry opens one and its mark
    rules until the next opens; anything before the first user entry is the
    tail of a turn this slice does not contain, and is kept, because the slice
    starts where the last annotation stopped. A row the harness put there is
    not a person speaking -- a hook's note or re-prompt -- so it opens nothing
    and leaves the turn in progress with whatever verdict it already had.
    """
    out: list[dict[str, Any]] = []
    keep = True
    for m in messages:
        if m.get("role") == "user" and not m.get(_HOOK_INJECTED_KEY):
            keep = not m.get("origin")
        if keep:
            out.append(m)
    return out


def _after_turn_view(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The turn as the after-turn pipeline should read it: its envelope without
    the recall the assembler appended or the records of it (the parts repeat
    the recalled text), and its rows without the scaffolding the model was sent
    after them (``wire_after``: the recovery placeholder, nudge and
    continuation, and the archived pictures a tool result's attachment message
    carried). Both are this turn's input, not its record.

    ``wire_content`` is deliberately left in place: it belongs to the row
    itself, the pipeline reads ``content``, and stripping it would rewrite a
    record for a reader that never looks at the key. What must not reach the
    pipeline -- separate messages and archived bytes -- rides ``wire_after``.
    """
    from raven.context_engine.runtime_context import WIRE_AFTER_FIELD
    from raven.context_engine.scratch import TURN_SCRATCH_KEY, strip_turn_scratch
    from raven.utils.wire import RECALLED_ITEMS_KEY, TURN_SCRATCH_PARTS_KEY

    scratch_records = frozenset({TURN_SCRATCH_KEY, TURN_SCRATCH_PARTS_KEY, RECALLED_ITEMS_KEY})
    out = []
    for m in messages:
        if m.get(TURN_SCRATCH_KEY):
            m = m | {"content": strip_turn_scratch(m) or ""}
        if not scratch_records.isdisjoint(m):
            m = {k: v for k, v in m.items() if k not in scratch_records}
        if WIRE_AFTER_FIELD in m:
            m = {k: v for k, v in m.items() if k != WIRE_AFTER_FIELD}
        out.append(m)
    return out


def _content_digest(content: Any) -> str:
    """What a row said when it was filed, so a rewrite can be told from the
    transforms a save makes on its own (a truncated body, a stripped envelope)."""
    payload = json.dumps(content, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _refs_shape(refs: Any) -> Any:
    """Archived picture refs reduced to their placement and size.

    A picture's data URI never changes after it is captured: the only edit a ref
    list takes is being dropped when the window withdraws the picture (see
    ``without_pictures``). So the block index, the token count and the byte
    length tell two ref lists apart wherever a refile can change them, and a
    digest never re-hashes megabytes of base64 -- ``_filing_batch`` prepares a
    turn's earlier rows again on every write, so hashing those bytes costs the
    square of the turn's length.
    """
    if not isinstance(refs, list):
        return refs
    return [
        (ref.get("at"), ref.get("tokens"), len(url) if isinstance(url := ref.get("url"), str) else 0)
        if isinstance(ref, dict)
        else ref
        for ref in refs
    ]


def _digest_form(value: Any) -> Any:
    """A filed value with its archived picture bytes replaced by their shape."""
    from raven.utils.image_store import IMAGE_REFS_KEY

    if isinstance(value, dict):
        return {key: _refs_shape(item) if key == IMAGE_REFS_KEY else _digest_form(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_digest_form(item) for item in value]
    return value


def _row_digest(entry: dict[str, Any]) -> str:
    """The display and replay forms a row was filed with.

    A row can change only in its wire form -- a withdrawn picture's note is
    rewritten in place -- so the digest covers both, and the rewrite reaches
    the file instead of stopping at a matching display body. Archived picture
    bytes go in by shape rather than by value; see :func:`_refs_shape`.
    """
    from raven.context_engine.runtime_context import WIRE_AFTER_FIELD, WIRE_CONTENT_FIELD

    return _content_digest(
        _digest_form([entry.get("content"), entry.get(WIRE_CONTENT_FIELD), entry.get(WIRE_AFTER_FIELD)])
    )


def _attached_wire_row(message: dict[str, Any]) -> dict[str, Any]:
    """The message carrying a tool result's pictures, as a ``wire_after`` row files it.

    Its pictures are archived the way an inline one's are -- a placeholder in the
    content, the data URI in the private refs -- so the replay can rebuild the
    exact blocks the model was sent, and only for a model that can see them. The
    provenance travels with them, so a later withdrawal still names the tool and
    the round the picture came from.
    """
    from raven.utils.image_store import IMAGE_REFS_KEY, capture_images
    from raven.utils.wire import WIRE_ATTACHED_IMAGE_FIELD, WIRE_IMAGE_PROVENANCE_FIELD

    pictures, image_refs = capture_images(message.get("content"))
    row: dict[str, Any] = {"role": "user", "content": pictures, WIRE_ATTACHED_IMAGE_FIELD: True}
    if image_refs:
        row[IMAGE_REFS_KEY] = image_refs
    if isinstance(sources := message.get(IMAGE_SOURCES_KEY), list):
        row[WIRE_IMAGE_PROVENANCE_FIELD] = list(sources)
    return row


def _meets_an_assistant(messages: list[dict[str, Any]], index: int, before: dict[str, Any]) -> bool:
    """Whether the assistant scaffolding row at ``index`` would replay against another assistant row.

    ``before`` is the row the replay puts in front of it. The assembler merges
    two adjacent plain assistant rows (``_coalesce_assistant``) and leaves two
    that carry reasoning side by side, so such a row cannot come back as it was
    sent: a thinking-only prefill would either be folded into the answer that
    followed it, or replay as a second assistant message beside it. A row with
    nothing after it yet counts as meeting one: what is filed after it is the
    answer, or a broken turn's marker.
    """
    if before.get("role") == "assistant":
        return True
    return index + 1 >= len(messages) or messages[index + 1].get("role") == "assistant"


def _wire_after_rows(messages: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """The replay-only rows each kept row of ``messages`` is followed by, keyed by ``id()`` of that row.

    The model was shown the placeholder and the nudge, and the user message that
    carried a tool result's pictures; the next turn has to see them again. They
    never become display rows: ``history_from_ids`` inserts them after the row
    they followed. An assistant scaffolding row that would replay against
    another assistant row is left out (see ``_meets_an_assistant``): the request
    could not carry it as sent, so the next turn replays the turn as if it had
    not been there, as it did before the wire forms were filed.
    """
    from raven.context_engine.runtime_context import provider_row

    previous: dict[str, Any] | None = None
    after: dict[int, list[dict[str, Any]]] = {}
    for index, message in enumerate(messages):
        if message.get("_recovery_synthetic"):
            if previous is not None:
                row = provider_row(message)
                rows = after.get(id(previous), [])
                before = rows[-1] if rows else previous
                if row.get("role") and not (
                    row["role"] == "assistant" and _meets_an_assistant(messages, index, before)
                ):
                    after.setdefault(id(previous), []).append(row)
            continue
        if message.get(ATTACHED_IMAGE_KEY):
            if previous is not None:
                after.setdefault(id(previous), []).append(_attached_wire_row(message))
            continue
        previous = message
    return after


def _attach_wire_after(messages: list[dict[str, Any]], *, start: int = 0) -> None:
    """Attach the rows a turn sent but does not keep to the kept row they followed, for replay only.

    Only rows from ``start`` on are written to. The rows before it are history
    the turn opened with: a projection made for this request, which files
    nothing, so a mark left there would reach the provider call and nothing
    else.
    """
    from raven.context_engine.runtime_context import WIRE_AFTER_FIELD

    after = _wire_after_rows(messages)
    for message in messages[max(start, 0) :]:
        rows = after.get(id(message))
        if rows:
            message[WIRE_AFTER_FIELD] = rows


def _with_wire_after(message: dict[str, Any], after: dict[int, list[dict[str, Any]]]) -> dict[str, Any]:
    """A copy of ``message`` carrying the replay-only rows ``after`` names for it, if any."""
    from raven.context_engine.runtime_context import WIRE_AFTER_FIELD

    entry = dict(message)
    if rows := after.get(id(message)):
        entry[WIRE_AFTER_FIELD] = rows
    return entry


def _opening_rows(session: Any, opening: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The filed rows an attempt opens with, by ``_row_id``, as they stand before it runs.

    Every write of the attempt prepares these rows again (``_filing_batch``) and
    can refile one: the scaffolding sent after the question rides it as
    ``wire_after``. A rerun that discards the attempt puts them back with
    :func:`_restore_opening_rows`. Held by identity, because a refile replaces
    the stored dict rather than editing it.
    """
    ids = {str(message[ROW_ID_KEY]) for message in opening if message.get(ROW_ID_KEY)}
    return {
        str(row[ROW_ID_KEY]): row for row in getattr(session, "messages", ()) if str(row.get(ROW_ID_KEY) or "") in ids
    }


def _restore_opening_rows(session: Any, before: dict[str, dict[str, Any]]) -> bool:
    """Put back each opening row a discarded attempt refiled; True when one changed.

    Only what the attempt changed goes back: a row it did not refile is still the
    same object and is left alone, and an earlier turn's row is no opening row,
    so its own ``wire_after`` stays. The file is rewritten on the next save.
    """
    restored = False
    filed = getattr(session, "_filed_contents", None)
    for at, row in enumerate(getattr(session, "messages", ())):
        row_id = str(row.get(ROW_ID_KEY) or "")
        original = before.get(row_id)
        if original is None or row is original:
            continue
        session.messages[at] = original
        if filed is not None:
            filed[row_id] = _row_digest(original)
        restored = True
    if restored:
        session._refile_rows = True
    return restored


def _carry_wire_after(rows: list[dict[str, Any]], record: list[dict[str, Any]]) -> None:
    """Give each of ``rows`` the replay-only rows ``record`` shows after it, matched by ``_row_id``.

    ``rows`` is the turn as the closing write files it, scaffolding left out;
    ``record`` is the same turn with the scaffolding still in. Read off the
    record rather than the last window, because a window pass may have replaced
    a row with a copy -- an elided body's stand-in -- and the closing write
    files the original. A row without an identifier is history the turn opened
    with and is left alone.
    """
    from raven.context_engine.runtime_context import WIRE_AFTER_FIELD

    after = _wire_after_rows(record)
    by_row = {
        str(message[ROW_ID_KEY]): after[id(message)]
        for message in record
        if message.get(ROW_ID_KEY) and id(message) in after
    }
    for row in rows:
        row_id = str(row.get(ROW_ID_KEY) or "")
        if not row_id:
            continue
        if row_id in by_row:
            row[WIRE_AFTER_FIELD] = by_row[row_id]


def _is_runtime_context_block(part: Any) -> bool:
    """Whether a content block is the runtime-context prefix assembly prepended."""
    return (
        isinstance(part, dict)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
        and part["text"].startswith(ContextBuilder._RUNTIME_CONTEXT_TAG)
    )


def _wire_content_for_row(role: str, content: Any) -> Any:
    """The body a user or tool row was sent with, before the save rewrites it.

    The runtime block and the scratch are not part of it; both have their own
    replay fields. A user string comes back whole, and ``_save_turn`` replaces it
    with the body after the runtime block when the envelope is present. Pictures
    are archived, so the wire form stores the same placeholders the display form
    does and ``_image_refs`` restores them. A string tool body gets none: the
    only rewrite this save makes to it is the cap, and the capped form is what
    the row files.
    """
    from raven.utils.image_store import capture_images

    if role == "user":
        if isinstance(content, list):
            return capture_images([part for part in content if not _is_runtime_context_block(part)])[0]
        return content
    if role == "tool":
        if isinstance(content, list):
            return capture_images(content)[0]
        # A string body is filed as the save cap bounds it. That cap is the
        # fallback for content no model call bounded, so the bounded form is
        # the record: keeping the whole body beside it stores the result twice
        # and replays bytes the cap removed.
        return None
    return None


def _file_attached_notice(entry: dict[str, Any], mark: Any) -> None:
    """File the notice mark on a tool row while its filed content still holds that notice.

    The cap and the preview can cut a body after the loop wrote its notice; a
    mark that no longer points at the notice is dropped rather than filed, so a
    later replay cannot rewrite whatever text took its place.
    """
    from raven.utils.wire import WIRE_ATTACHED_NOTICE_FIELD

    entry.pop(WIRE_ATTACHED_NOTICE_FIELD, None)
    if (found := attached_notice_in(entry.get("content"), mark)) is not None:
        entry[WIRE_ATTACHED_NOTICE_FIELD] = {"at": found[0], "images": found[1]}


def _cut_sent_scratch(content: Any, scratch: str) -> tuple[Any, tuple[str, int] | None]:
    """``content`` without the turn ``scratch``, and the scratch to file with what followed it.

    What followed is read before the cut, so the replay puts the scratch back in
    place. Content a rewrite had already taken the scratch out of files none, so
    the replay invents nothing the model was not shown.
    """
    from raven.context_engine.scratch import cut_turn_scratch, turn_scratch_tail

    tail = turn_scratch_tail(content, scratch)
    cut = cut_turn_scratch(content, scratch)
    return cut, ((scratch, tail) if cut != content else None)


def _file_turn_scratch(
    entry: dict[str, Any],
    sent: tuple[str, int] | None,
    parts: Any,
    recalled: Any,
) -> None:
    """File the turn scratch a user row was sent with beside its words.

    ``sent`` is what :func:`_cut_sent_scratch` cut, or ``None`` when there is
    nothing to file. The parts are filed by length, since their text is the
    scratch's own, and the item keys as recorded.
    """
    from raven.context_engine.runtime_context import (
        RECALLED_ITEMS_FIELD,
        TURN_SCRATCH_FIELD,
        TURN_SCRATCH_PARTS_FIELD,
        TURN_SCRATCH_TAIL_FIELD,
    )

    if sent is None:
        return
    scratch, tail = sent
    entry[TURN_SCRATCH_FIELD] = scratch
    if tail:
        entry[TURN_SCRATCH_TAIL_FIELD] = tail
    if parts:
        entry[TURN_SCRATCH_PARTS_FIELD] = [[source, len(text)] for source, text in parts]
    if recalled:
        entry[RECALLED_ITEMS_FIELD] = list(recalled)


def _file_wire_content(entry: dict[str, Any], wire_content: Any) -> None:
    """File the sent body beside the display one, or clear it when they agree."""
    from raven.context_engine.runtime_context import WIRE_CONTENT_FIELD

    if wire_content is not None and wire_content != entry.get("content"):
        entry[WIRE_CONTENT_FIELD] = wire_content
    else:
        entry.pop(WIRE_CONTENT_FIELD, None)


def _archive_tool_images(entry: dict[str, Any], content: Any) -> Any:
    """Archive a multimodal tool result's pictures, leaving placeholders in the display content.

    Returns the content the row stores. The save path calls this before the
    character cap, which passes a list through unchanged; a cap that ever learns
    to cut a list must cut this placeholder form, never the data URI a replay
    depends on.
    """
    from raven.utils.image_store import IMAGE_REFS_KEY, capture_images

    if not isinstance(content, list):
        return content
    content, image_refs = capture_images(content)
    entry["content"] = content
    if image_refs:
        entry[IMAGE_REFS_KEY] = image_refs
    return content


def _incremental_upto(messages: list[dict[str, Any]], start: int) -> int | None:
    """Where an incremental write stops, or None when it has nothing to write.

    Every row is fileable now. A picture used to hold the whole tail behind it
    until the window turned the row into a note, and a picture the window keeps
    (the newest ones) held it for the rest of the turn. The writer files an
    inline picture as the ``[image]`` placeholder instead (see ``_save_turn``),
    so the row lands where it happened and nothing after it waits.
    """
    return len(messages) if len(messages) > start else None


def _filing_batch(session: Any, messages: list[dict[str, Any]], skip: int) -> tuple[dict[str, dict], list[dict]]:
    """The rows a write prepares, and the stored row behind each one already filed.

    A row already on disk is never written twice: the incremental writer and the
    closing one can disagree about where the filed prefix ends when the record
    was rewritten mid-turn, and the identifier settles it. The stored row rides
    along, so a row the window rewrote after it was filed can be told from the
    form that reached the file. The per-row filing state is pruned here to the
    rows the copy still holds.

    The append boundary can sit behind a row the turn may still rewrite in place:
    the image window withdraws a picture and puts a note where it was. Every such
    row is prepared again beside the new ones, so its latest version reaches the
    file instead of the first one staying. That makes each write cost the rows
    the turn has filed so far, and a turn's writes together grow with the square
    of its length -- the price of noticing a rewrite wherever it lands.
    """
    already_filed = {str(row.get("_row_id")): row for row in getattr(session, "messages", ()) if row.get("_row_id")}
    for state in (getattr(session, "_filed_contents", None), getattr(session, "_inbound_filed", None)):
        for stale in set(state or ()) - set(already_filed):
            state.pop(stale, None)
    batch = list(messages[skip:])
    if skip and already_filed:
        batch = [m for m in messages[:skip] if str(m.get("_row_id") or "") in already_filed] + batch
    return already_filed, batch


def _stamp_turn_observers(messages: list[dict[str, Any]], metadata: dict[str, Any] | None, turn_base: int) -> None:
    """File the turn's observer record onto its last substantive assistant message.

    The loop_hooks paper files ``metadata["observers"]`` on THE TURN'S message
    at persist time, so the search never crosses ``turn_base``: an answerless
    turn has no seat, and the assembled window can share dict objects with the
    session record, so stamping an earlier message would rewrite filed history
    in place.
    """
    if not metadata:
        return
    observers = metadata.get("observers")
    if not isinstance(observers, dict) or not observers:
        return
    for message in reversed(messages[turn_base:]):
        if message.get("role") == "assistant" and (message.get("content") or message.get("tool_calls")):
            message["observers"] = dict(observers)
            break


# What one log line of model output may carry. The whole reply is already in the
# llm.output artifact; this is the reading copy, so the bound is a paragraph or
# two -- enough to see the intent, short of turning the log into a transcript.
_SAID_LOG_MAX_CHARS = 2000


# The scaffolding a turn raises and does not keep: empty-response recovery marks
# its nudges and prefills, and an attached image rides its own key. They are
# dropped before persistence, so a reader asking what the turn ended on has to
# drop them too, or it answers about a message nobody is going to keep.
_TURN_TRANSIENT_KEYS = ("_recovery_synthetic", ATTACHED_IMAGE_KEY)

# Marks the first synthetic row of a network-cut continuation pair, with the
# value the pair was given. A key rather than the row's identity: the window
# passes rewrite a message as a ``dict(m)`` copy, which keeps this mark, and a
# rollback that could not find the start of the pair would leave the rejected
# prefix in the re-sample. The value is per continuation chain, so an older
# chain the model already acted on is not swept in with the current one.
_CUT_SCAFFOLD_KEY = "_cut_scaffold"

# Tells a wrap-up call that named no cap from one whose turn is explicitly
# unbounded: both would otherwise arrive as ``None``, and the fallback text has
# to say which one the reader got.
_ITERATION_CAP_FROM_LOOP = object()

# A tight window leaves less room for reasoning before the visible wrap-up.
_TIGHT_SYNTHESIS_ROOM_TOKENS = 8_192

#: Keys this loop adds to a row after that row may already be on disk. A
#: turn_meta restates these and nothing else: a stored row is not always the
#: row the loop holds (tool bodies are truncated on the way in).
#: Loop name -> stored name. A row is written under the stored spelling, so a
#: patch restates the key the file (and every reader) knows.
_LATE_STAMP_KEYS = {
    "_replied_via_tool": REPLIED_VIA_TOOL,
    "observers": "observers",
    _REASONING_MS_KEY: "reasoning_ms",
    _TOOL_DURATION_MS_KEY: "duration_ms",
    _CONTEXT_USED_KEY: "context_used",
    _CONTEXT_PARTS_KEY: "context_parts",
}


def _stamp_context_used_on_kept(
    messages: list[dict[str, Any]],
    response: Any,
    parts: dict[str, int] | None = None,
) -> None:
    """Put the reading of a call whose reply is not filed on the newest row that is.

    An empty reply never becomes a row of its own in the session: recovery
    stands scaffolding in for it, the loop gives up on it, or it is filed empty
    and dropped on save. Nor does a provider's error, which is never filed. The
    live gauge still showed that call's window, and the window it measured ends
    at the newest row the turn keeps, so the reading goes there. When that row
    is the turn's question it is already on disk and the stamp never reaches
    it: the turn either files a row of its own later, which takes a newer
    reading, or ends on the marker ``_save_broken_turn`` files, which carries
    it. ``parts`` rides with the reading, for the reason ``_shared`` states.
    """
    used = _call_window(response)
    if used <= 0:
        return
    for message in reversed(messages):
        if not any(message.get(key) for key in _TURN_TRANSIENT_KEYS):
            message[_CONTEXT_USED_KEY] = used
            if parts:
                message[_CONTEXT_PARTS_KEY] = dict(parts)
            return


def _enforced_clock_seconds(one_shot: Any, turn_t0: float, product_clock: float | None) -> int | None:
    """The window this turn actually ran under, in whole seconds.

    A one-shot budget replaces the product's wall clock with its own work
    deadline, so reporting the product's would name a bound the loop never
    used. Zero is the honest reading once that deadline has already passed.
    """
    if one_shot is not None:
        return max(0, int(one_shot.work_until - turn_t0))
    if product_clock:
        return int(product_clock)
    return None


# How a turn reports the model saying nothing with no recovery behind it. The
# texts recovery fails a turn with say what it tried; nothing was tried here,
# and this says why.
_NO_CONTENT_UNRECOVERED = "The model returned no content, and this turn's empty-response recovery is switched off."

# The moves a turn that the message tool has already answered does not take: the three backed-off
# re-asks of the same step, and the failure that follows them.
_GIVEN_UP_ONCE_ANSWERED = frozenset(
    {RecoveryAction.RETRY, RecoveryAction.STEP_DOWN, RecoveryAction.FALLBACK, RecoveryAction.FAIL}
)

# The moves that ask the model again about the reply in hand, counted per step and kind for the failure texts.
_ASKS_AGAIN = frozenset(
    {
        RecoveryAction.REDIRECT,
        RecoveryAction.PREFILL,
        RecoveryAction.NUDGE,
        RecoveryAction.RETRY,
        RecoveryAction.STEP_DOWN,
        RecoveryAction.CONTINUE,
        RecoveryAction.FALLBACK,
    }
)


async def _settle_silence(gate: SilenceGate | None, *, silent: bool, dropped_marker: bool = False) -> None:
    """End the hold on a kept reply's start: dropped when the reply was a marker, shown otherwise.

    ``dropped_marker`` is a continuation that was a marker the reply leaves out: only what the cut
    call before it carried is shown.
    """
    if gate is None:
        return
    if silent:
        gate.discard()
    elif dropped_marker:
        await gate.keep_carried()
    else:
        await gate.release()


def _log_what_the_model_said(response: Any) -> None:
    """Record the assistant's own words and how much it thought.

    A log that lists what a model did and never what it said cannot be read
    back into an intent: a run of 300 identical tool calls looks the same
    whether the model was converging or stuck. Both fields are truncated and
    report their full length, because either can be tens of thousands of chars.
    """

    def _line(label: str, text: str) -> None:
        # One line, so the log stays greppable by line as the tool lines are.
        flat = " ".join(text.split())
        head = flat[:_SAID_LOG_MAX_CHARS]
        logger.info("{} ({} chars): {}{}", label, len(text), head, " ..." if len(flat) > len(head) else "")

    said = response.content if isinstance(getattr(response, "content", None), str) else ""
    if said.strip():
        _line("Assistant", said)
    thought = getattr(response, "reasoning_content", None)
    if isinstance(thought, str) and thought.strip():
        _line("Assistant reasoning", thought)
    spent = (getattr(response, "usage", None) or {}).get("reasoning_tokens")
    if not (isinstance(thought, str) and thought.strip()) and spent:
        logger.info("Assistant thought for {} tokens the provider did not return", spent)


def _reasoning_wire_keys(provider: Any, model: str | None) -> Any:
    """The provider's "what would this effort send" answer, or None.

    None when the provider cannot say -- a test double, or an adapter from
    before the method existed -- and the step-down of a thinking-only reply then
    reads the labels on their own, which is what it did before. Never allowed to
    be the thing that fails: this is asked while recovering a reply that brought
    no answer, and an exception here would replace that reply with an error.
    """
    ask = getattr(provider, "reasoning_wire_keys", None)
    if not callable(ask):
        return None

    def shape(effort: str | None) -> object:
        try:
            return json.dumps(ask(model, effort), sort_keys=True, default=str)
        except Exception:  # noqa: BLE001 - an unanswerable question is not a different request
            return effort

    return shape


def _step_down_synthesis_effort(
    provider: Any,
    model: str | None,
    current: str | None,
    levels: tuple[str, ...] | None,
) -> str | None:
    """The next rung below ``current`` that this model declares, or None to stay.

    The wrap-up borrows Empty-Response Recovery's owner (``next_step_down``)
    instead of inventing a second ordering: a rung is only ever *below* the one
    the call just used, ``None`` (nothing below -- ``low`` is the floor) and an
    unstated effort (the provider's default, not "off") both mean stay, and
    ``wire_keys`` keeps a rung the provider would serialize like ``current``
    from being paid for again. A model that does not declare the rung is not
    sent it: an unreadable table fails open, as it does on every other
    fallback hop.

    ``levels`` is what the model declares -- the turn's own overlay included
    (``_model_effort_levels``), so a model LiteLLM's table does not carry
    still declares the rungs it takes. None is the table being unreadable,
    which fails open.
    """
    if not (isinstance(current, str) and current.strip()):
        return None
    rung = next_step_down(current, _reasoning_wire_keys(provider, model))
    if rung is None:
        return None
    if levels is not None and rung not in levels:
        return None
    return rung


def _file_unanswered(messages: list[dict], skip: int) -> None:
    """Append one notice for unanswered questions with no filed tool result.

    A function rather than a method: ``_save_turn`` is borrowed by stubs that
    are not the loop, and a method those stubs do not have would fail the save
    they are there to exercise.
    """
    from raven.permissions.turn import UNANSWERED_KIND, unanswered_filing

    turn_rows = messages[skip:]
    # Incremental writes can put this turn's tool result before skip.
    reported_by = frozenset(
        row["tool_call_id"]
        for row in messages
        if row.get("role") == "tool"
        and isinstance(row.get("tool_call_id"), str)
        and isinstance(row.get(_TOOL_METADATA_KEY), dict)
        and row[_TOOL_METADATA_KEY].get("ask_user_outcome")
    )
    filing = unanswered_filing(reported_by)
    if filing is None:
        return
    for message in turn_rows:
        notice = message.get(_NOTICE_KEY) or message.get("notice")
        if isinstance(notice, dict) and notice.get("kind") == UNANSWERED_KIND:
            return
    text, notice = filing
    messages.append({"role": "assistant", "content": text, _NOTICE_KEY: notice})


def _delivered_files(turn_rows: list[dict]) -> bool:
    """Whether a tool handed the reader files this turn: a call that left a delivery manifest with files."""
    for row in turn_rows:
        metadata = row.get(_TOOL_METADATA_KEY)
        delivery = metadata.get("raven_delivery") if isinstance(metadata, dict) else None
        if isinstance(delivery, dict) and delivery.get("files"):
            return True
    return False


def _taken_back_whole(messages: list[dict], skip: int) -> bool:
    """Whether the session list and the ACP replay will take back the row that closes this turn.

    Asked of the rule they read a transcript with (``TakeBack``), over the rows as ``_save_turn``
    will store them: a recovery nudge is never stored, and the turn's own rows carry their marks
    under the live names. ``skip`` is where the turn's new rows start; the row that opened it may be
    older, filed by the opening write.
    """
    skip = min(skip, len(messages))
    # Every user row sets the rule's state afresh, so reading from the last one before the turn's new
    # rows reads what the whole transcript would, without walking a long session on every save.
    start = next(
        (
            i
            for i in range(skip - 1, -1, -1)
            if messages[i].get("role") == "user" and not messages[i].get("_recovery_synthetic")
        ),
        0,
    )
    take_back = TakeBack()
    taken = False
    for index, row in enumerate(messages[start:], start):
        if row.get("_recovery_synthetic"):
            continue
        step = take_back.read(
            {
                "role": row.get("role"),
                "origin": row.get(_ORIGIN_KEY) or row.get("origin"),
                "silent": row.get(_SILENT_KEY) or row.get("silent"),
                REPLIED_VIA_TOOL: row.get(_REPLIED_VIA_TOOL_KEY) or row.get(REPLIED_VIA_TOOL),
            }
        )
        if index >= skip and row.get("role") == "assistant":
            taken = step is TakeBackStep.TAKES_BACK
    return taken


def _turn_span() -> trace.Span | None:
    """The ``session.turn`` span this code runs directly inside, when there is one.

    With tracing off, ``instrument`` calls the turn without opening a span or
    touching the current-span slot, so the slot may still hold the span of
    the turn that dispatched this one; the switch is checked first for that.
    """
    if not tracing_config.enabled():
        return None
    span = trace.current_span()
    return span if isinstance(span, trace.Span) and span.name == "session.turn" else None


def _turn_trace_id() -> str | None:
    """The trace id of the ``session.turn`` span this code runs directly inside."""
    span = _turn_span()
    return span.trace_id if span is not None and span.trace_id else None


def _record_turn_end(outcome: LoopOutcome) -> None:
    """Put how the turn ended on its ``session.turn`` span, for a trajectory to be read from."""
    if (span := _turn_span()) is not None:
        semconv.turn_end(span, stopped_by=outcome.stopped_by, failure=outcome.failure)


def _exception_state(exc: BaseException) -> dict[str, Any]:
    """The exception's own ``__dict__``, past a subclass's ``__dict__`` descriptor."""
    return BaseException.__dict__["__dict__"].__get__(exc)


def _is_model_call_fault(exc: BaseException) -> bool:
    """Whether ``exc`` was marked by this turn's model call.

    The mark lives in the instance ``__dict__`` and is read from there
    directly. Reading through the type would take a class-level
    ``_model_call_fault`` attribute -- or a property of that name -- for this
    turn's mark, and a caller-defined subclass owns either. The base
    exception's own descriptor is what reaches the storage even when the
    subclass owns ``__dict__``.
    """
    return _exception_state(exc).get("_model_call_fault", False) is True


class TurnPathMixin:
    """The turn execution path: dispatch, the agent loop, streaming, recovery,
    persistence."""

    @staticmethod
    def _checkpoint_active(policy: str, interactive: bool) -> bool:
        """Resolve ``runtime.checkpoint.policy`` against the call-site's
        ``interactive`` signal. ``"interactive"`` (the default) skips the
        snapshot for one-shot ``-m`` invocations — those have no "next turn"
        to inject recovery into, so paying the snapshot cost there is just
        deadweight. ``"always"`` opts in regardless; ``"never"`` opts out
        regardless."""
        if policy == "never":
            return False
        if policy == "always":
            return True
        return interactive  # policy == "interactive"

    def _turn_checkpoint(self) -> "CheckpointService | None":
        """The shadow-git service for the directory the running turn works in.

        Keyed on the bound directory rather than on a session key: ``run_turn``
        already resolved and validated it once for the whole turn, and
        re-resolving here would both repeat the sandbox-mount check and race a
        workdir override changed mid-turn (the web UI can rewrite it).

        Nothing bound means no turn is running, so there is nothing to
        snapshot and the answer is ``None``. Deriving a directory here instead
        would reintroduce both hazards the binding exists to avoid -- a
        mount-check refusal raised at end of turn, and an empty session key
        materializing the ``ws/_`` fallback directory.

        One service per directory: CheckpointService puts its git dir inside
        the directory it protects, so sharing one across working directories
        would cross-contaminate their edited-file sets.
        """
        target = workdir.current()
        if target is None:
            return None
        return self._checkpoint_for(target)

    def _checkpoint_for(self, target: Path) -> "CheckpointService | None":
        """The shadow-git service for ``target``, made on first use; ``None`` when off."""
        if not self._checkpoint_enabled:
            return None
        if target not in self._checkpoints:
            from raven.agent.loop.checkpoint import CheckpointService

            try:
                self._checkpoints[target] = CheckpointService(
                    target,
                    shadow_dir=self.runtime_config.checkpoint.shadow_dir,
                )
            except ValueError as exc:
                logger.warning("runtime.checkpoint disabled for {} -- {}", target, exc)
                self._checkpoints[target] = None
        return self._checkpoints[target]

    def _command_shadow(self, root: Path) -> "CheckpointService | None":
        """The shadow repo a command run in ``root`` is measured against (``ExecTool``).

        The turn's own, and only where it covers ``root``: a ``working_dir``
        outside it has no copy of what its files held. Outside a turn -- a
        session being opened and warmed -- nothing is bound, and ``root`` is the
        session's directory itself.
        """
        repo = self._checkpoint_for(workdir.current() or root)
        return repo if repo is not None and repo.covers(root) else None

    def _stash_recovery(self, session_key: str, outcome: "LoopOutcome") -> None:
        """Remember an interrupted turn's snapshot so the next turn in this
        session gets a recovery prompt. No-op unless checkpoint is enabled
        and the turn was actually interrupted with something to recover.

        Status filter is intentional: only ``"interrupted"`` triggers a
        recovery prompt. ``"error"`` turns still get a per-turn shadow
        commit (useful for audit), but they don't usually have a partial-
        edits trajectory to resume (provider 400 etc.) and surfacing
        "Files modified last turn" for them would be misleading.
        """
        if self._turn_checkpoint() is None or outcome.status != "interrupted":
            return
        if outcome.edited_files or outcome.checkpoint_id:
            self._pending_recovery[session_key] = {
                "checkpoint_id": outcome.checkpoint_id,
                "files": outcome.edited_files,
            }

    def _inject_recovery_block(self, session_key: str, messages: list[dict]) -> None:
        """Prepend a recovery notice to the current user message when the
        previous turn for this session was interrupted. Consumed once on
        successful injection; if the current message's content has an
        unexpected shape (None / dict / etc.) the pending entry is kept so
        a later assembly with a normal content can still inject it."""
        recovery = self._pending_recovery.get(session_key)
        if not recovery or not messages:
            return
        last = messages[-1]
        if last.get("role") != "user":
            # Last message isn't the user turn — keep the recovery pending so
            # the next assembly (which does end with the user message) injects it.
            return
        content = last.get("content")
        files = recovery.get("files") or []
        cid = recovery.get("checkpoint_id")
        lines = ["[Recovery — the previous turn was interrupted before finishing]"]
        if files:
            lines.append("Files modified last turn: " + ", ".join(files))
        if cid:
            lines.append(f"Checkpoint: {cid}")
        lines.append("Verify the current state of these files before continuing.")
        block = "\n".join(lines)
        # Mutate first, pop second — atomic from the caller's perspective. If
        # we can't safely write to ``content`` (unknown shape) the recovery
        # stays pending instead of being silently dropped on the floor.
        if isinstance(content, str):
            last["content"] = f"{block}\n\n{content}"
        elif isinstance(content, list):
            last["content"] = [{"type": "text", "text": block}] + content
        else:
            return  # unexpected content shape → keep pending
        self._pending_recovery.pop(session_key, None)

    @staticmethod
    def _strip_think(text: str | None) -> str | None:
        """Remove <think>…</think> blocks that some models embed in content.

        Paired blocks are removed. What is left is then checked for being
        nothing but tag debris: when a backend inlines its reasoning and the
        turn is cut off inside it, content arrives as a lone closing tag with
        no opener to pair against, so the substitution above finds nothing and
        an eleven-character string reads as a real answer. Recovery is skipped
        and the tag is what the user sees.

        The check is on residue, not on vendor spellings -- it does not matter
        which prefix a backend picked. Text that merely mentions a tag keeps
        its other words and is returned untouched.
        """
        if not text:
            return None
        cleaned = strip_think_blocks(text)
        if is_only_think_debris(cleaned):
            return None
        return cleaned or None

    @staticmethod
    def _tool_hint(tool_calls: list) -> str:
        """Format tool calls as concise hint, e.g. 'web_search("query")'."""

        def _fmt(tc):
            args = (tc.arguments[0] if isinstance(tc.arguments, list) else tc.arguments) or {}
            val = next(iter(args.values()), None) if isinstance(args, dict) else None
            if not isinstance(val, str):
                return tc.name
            return f'{tc.name}("{val[:40]}…")' if len(val) > 40 else f'{tc.name}("{val}")'

        return ", ".join(_fmt(tc) for tc in tool_calls)

    @staticmethod
    def _build_usage_snapshot(response, model: str, session_key: str) -> "UsageSnapshot":
        """Build the same reported usage that tracing consumes."""
        from raven.contracts.token_strategy import UsageSnapshot
        from raven.providers.usage import normalize_usage

        usage = normalize_usage(response.usage)
        usage.pop("total_tokens")
        if looped(response) and not response.usage:
            # Stopped by closing its stream, before the usage frame came: what the
            # call read and wrote is unknown, and a zero would book it as free.
            usage.update(input_tokens=None, output_tokens=None)
        return UsageSnapshot(model=model, session_key=session_key or None, **usage)

    @trace.instrument("llm.call", extract=semconv.llm_call_stream)
    async def _llm_call_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        model: str | None,
        on_token_delta: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_delta: Callable[[str], Awaitable[None]] | None = None,
        *,
        hand_back_partial: bool = False,
        fallback_first: bool = False,
        **generation: Any,
    ) -> LLMResponse:
        """Stream LLM response via ``provider.chat_stream`` + accumulate to LLMResponse.

        When a turn caller wires ``on_token_delta``, AgentLoop diverts here
        instead of to ``chat_with_retry``. The work itself lives in
        ``raven.providers.streaming`` — a sub-agent backend answering a direct
        chat drives the same call and must not drift from it. This method stays
        as the loop's own entry point (its span, its reconnect budget).

        ``hand_back_partial`` is asked for by the one call that can ask the model
        to go on from a cut answer: the loop's answering call, made through the
        Action role in ``_run_agent_loop``. The other calls that come through
        here -- the wrap-up an exhausted turn asks for, the watch-work judgement
        -- have no continuation behind them and would deliver the fragment as
        their whole reply, so for them a stream that died after its words fails as
        it always did. A named parameter and not part of ``generation``, which
        reaches ``chat_stream`` unchanged.

        ``fallback_first`` is set by the answering call while a fallback model
        remains in the turn's chain.

        Generation parameters travel only as the turn's ``gen_overrides``: the
        session's pinned reasoning effort under a hook's rollback override.
        With none, ``chat_stream``'s own signature defaults stand, as they
        always have. See ``generation_kwargs`` for the callers that build their
        own.
        """
        limits = self._recovery_limits
        try:
            return await stream_llm_call(
                self.provider,
                messages=messages,
                tools=tools,
                model=model,
                on_token_delta=on_token_delta,
                on_reasoning_delta=on_reasoning_delta,
                max_reconnects=self._MAX_STREAM_RECONNECTS,
                retry_delays=tuple(limits.llm_error_retry_delays),
                retry_after_output=bool(limits.llm_retry_after_output),
                fallback_first=fallback_first,
                hand_back_partial=hand_back_partial,
                **generation,
            )
        except Exception as exc:
            # Everything this call raises is a fault of the model call's own
            # path -- a provider error, a timeout, a broken transport, a relay
            # host that refused the request or ended the stream on an unknown
            # frame, a delta callback this turn wired, a local bug in the
            # accumulation -- and none of it is evidence about the sandbox. The
            # executor and the stdio servers it holds are not the suspect, so
            # ``run_turn`` keeps them. Write through the base exception's own
            # descriptor so neither a subclass's ``__setattr__`` nor its
            # ``__dict__`` descriptor can raise in place of the fault being
            # marked.
            _exception_state(exc)["_model_call_fault"] = True
            raise

    async def _synthesize_final_on_exhaustion(
        self,
        messages: list[dict],
        model: str | None,
        fallback_models: list[str] | None,
        on_token_delta: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_delta: Callable[[str], Awaitable[None]] | None = None,
        reasoning_effort: str | None = None,
        prompt: str = _MAX_ITER_SYNTHESIS_PROMPT,
        fallback: str | None = None,
        synthesis_policy: TurnSynthesisPolicy | None = None,
        iteration_cap: Any = _ITERATION_CAP_FROM_LOOP,
    ) -> str:
        """Wrap up an interrupted turn with tools withheld from the model.

        Instead of returning a canned apology, ask the model to summarize what
        it accomplished and deliver its best partial answer. Tools are withheld
        (``tools=None``) so it cannot start another tool call — or an
        ``ask_user`` — at the cliff edge. Falls back to a static message if the
        call errors or comes back empty, so the turn never ends with nothing.
        A Silence Marker is a reply the model wrote, and comes back as written
        for the caller to read as one.

        A product may add its own guidance and request one format repair. Those
        calls are buffered until a final text is chosen so the streamed reply
        and the persisted reply agree.

        When the turn caller wired streaming callbacks, this synthesized reply
        must stream too — otherwise it never reaches a streaming outlet: the
        run_turn boundary only emits a closing ``Text`` when nothing streamed,
        so a non-streamed wrap-up after an already-streamed turn gets dropped.

        ``prompt`` and ``fallback`` are the caller's because the reason differs
        and the reason is model-visible: a turn stopped on a repeating call has
        not used up its budget, and told that it had, it summarizes the wrong
        thing. ``iteration_cap`` is the cap the turn actually hit, so the static
        fallback names that number; omitted, the loop's own default answers.
        """
        cap = self.max_iterations if iteration_cap is _ITERATION_CAP_FROM_LOOP else iteration_cap
        if synthesis_policy is not None:
            prompt = f"{prompt}\n\n{synthesis_policy.guidance}"
        # The turn's own conversation plus one instruction: the main line, not a
        # side question, so its input reads as a continuation and its output as
        # the turn's last word.
        synth_messages = messages + [{"role": "user", "content": prompt}]
        # The wrap-up is a model call of the same turn, so it pays the turn's
        # effort, sent the way the turn's other calls send it: None included,
        # which is the provider's own default rather than the copy it took at
        # boot (``gen_overrides`` in ``_run_agent_loop`` says why).
        effort_kwargs: dict[str, Any] = {"reasoning_effort": reasoning_effort}
        if synthesis_policy is not None:
            if synthesis_policy.reasoning_effort is not None:
                effort_kwargs["reasoning_effort"] = synthesis_policy.reasoning_effort
            if synthesis_policy.max_tokens:
                effort_kwargs["max_tokens"] = synthesis_policy.max_tokens
        # What this model declares, the turn's own overlay included: a model
        # LiteLLM's table does not carry still declares the rungs it takes, and
        # a rung it does not declare is never sent to it.
        levels = self._model_effort_levels(model or "", getattr(self.provider, "provider_name", "") or "")
        room = self.context_window_tokens - estimate_prompt_tokens(synth_messages)
        if synthesis_policy is not None and synthesis_policy.max_tokens:
            room = min(room, synthesis_policy.max_tokens)
        if room <= _TIGHT_SYNTHESIS_ROOM_TOKENS:
            tighter = _step_down_synthesis_effort(self.provider, model, effort_kwargs["reasoning_effort"], levels)
            if tighter is not None:
                effort_kwargs["reasoning_effort"] = tighter

        async def _invoke(
            rows: list[dict],
            call_kwargs: dict[str, Any],
            *,
            stream: bool,
            stream_reasoning: bool = True,
        ) -> LLMResponse:
            with _llm_purpose("main"):
                if stream:
                    return await self._llm_call_stream(
                        messages=rows,
                        tools=None,
                        model=model,
                        on_token_delta=on_token_delta,
                        on_reasoning_delta=on_reasoning_delta if stream_reasoning else None,
                        **call_kwargs,
                    )
                return await self.provider.chat_with_retry(
                    messages=rows,
                    tools=None,
                    model=model,
                    fallback_models=fallback_models,
                    **call_kwargs,
                )

        def _visible_text(response: LLMResponse) -> str:
            # A looped stream stops with its unclosed inline thought still in
            # content; that is dropped thought, not a wrap-up to deliver.
            if response.finish_reason == "error" or looped(response):
                return ""
            return self._strip_think(response.content) or ""

        async def _call_with_length_retry(rows: list[dict], *, stream: bool) -> tuple[LLMResponse, str]:
            response = await _invoke(rows, effort_kwargs, stream=stream)
            text = _visible_text(response)
            # A context-window cut is not the output ceiling: less thinking
            # cannot make the prompt fit, so that re-ask only bills it again.
            if not text and response.finish_reason == "length" and response.truncation_reason != "context_window":
                rung = _step_down_synthesis_effort(self.provider, model, effort_kwargs.get("reasoning_effort"), levels)
                if rung is not None:
                    logger.warning(
                        "Early-exit synthesis hit length with no visible text (reasoning_effort={}); stepping down to {}",
                        effort_kwargs.get("reasoning_effort"),
                        rung,
                    )
                    retry_kwargs = {**effort_kwargs, "reasoning_effort": rung}
                    # The first attempt's reasoning was already shown; a second
                    # copy of it would read as the model thinking twice.
                    response = await _invoke(rows, retry_kwargs, stream=stream, stream_reasoning=False)
                    text = _visible_text(response)
            return response, text

        if synthesis_policy is not None:

            async def _call(rows: list[dict]) -> str:
                _, result_text = await _call_with_length_retry(rows, stream=False)
                return result_text

            try:
                text = await _call(synth_messages)
            except Exception as exc:
                logger.warning("Early-exit synthesis call failed: {}", exc)
                text = ""
            if text and synthesis_policy.repair_prompt is not None:
                repair = synthesis_policy.repair_prompt(text)
                if repair:
                    try:
                        revised = await _call(
                            synth_messages
                            + [{"role": "assistant", "content": text}, {"role": "user", "content": repair}]
                        )
                        if revised:
                            text = revised
                    except Exception as exc:
                        logger.warning("Early-exit synthesis repair failed: {}", exc)
            if not text and synthesis_policy.salvage is not None:
                try:
                    text = await synthesis_policy.salvage(messages) or ""
                except Exception as exc:
                    logger.warning("Early-exit synthesis salvage failed: {}", exc)
            if not text:
                text = fallback or _MAX_ITER_STATIC_FALLBACK.format(n=cap or "unbounded")
                if synthesis_policy.format_fallback is not None:
                    try:
                        text = synthesis_policy.format_fallback(text)
                    except Exception as exc:
                        logger.warning("Early-exit synthesis fallback formatting failed: {}", exc)
            if on_token_delta is not None:
                await on_token_delta(text)
            return text
        try:
            response, text = await _call_with_length_retry(
                synth_messages,
                stream=on_token_delta is not None or on_reasoning_delta is not None,
            )
            if response.finish_reason != "error" and text:
                return text
            logger.warning(
                "Early-exit synthesis returned no usable content (finish_reason={})",
                response.finish_reason,
            )
        except Exception as exc:
            logger.warning("Early-exit synthesis call failed: {}", exc)
        if fallback is None:
            fallback = _MAX_ITER_STATIC_FALLBACK.format(n=cap or "unbounded")
        # The streamed-success path already delivered its text through
        # ``on_token_delta``; this fallback did not. Push it through the stream
        # too, or the run_turn boundary — which suppresses the closing ``Text``
        # once anything has streamed — would drop it on a streaming outlet.
        if on_token_delta is not None:
            await on_token_delta(fallback)
        return fallback

    def _flush_autofill(self, messages: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
        """Write what raven answered for the user into the turn, as a tool call.

        A live row only reaches the screen; a reloaded transcript is rebuilt
        from the persisted ``tool_calls`` and their results, so without this the
        account of what raven decided is gone by the next session.

        Not written where the decision was made. A sub-agent's question arrives
        while its spawn tool is still executing -- after the assistant message
        carrying ``tool_calls`` is in the list and before its ``tool`` results
        are -- and a message spliced into that window breaks the pairing
        documented at the ``add_assistant_message`` call site below, which Chat
        Completions rejects with a 400. Here the loop owns the list on its own
        task with every result already in, which is why ``drain`` merges its
        injected messages at the same point.

        Only host-minted fields go into the arguments. The sub-agent's own
        wording would arrive here unfenced -- ``add_tool_result`` wraps the
        summary below, nothing wraps an assistant message's ``tool_calls`` --
        and that message is read by the next model call and by the next
        autofill's snapshot. The summary names every question regardless.
        """
        for row in rows:
            call_id = f"autofill-{uuid4().hex[:8]}"
            self.context.add_assistant_message(
                messages,
                None,
                [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": autofill_resolver.TOOL_NAME,
                            "arguments": json.dumps(
                                {"agent": row.get("agent", ""), "instance": row.get("instance", "")},
                                ensure_ascii=False,
                            ),
                        },
                    }
                ],
            )
            self.context.add_tool_result(messages, call_id, autofill_resolver.TOOL_NAME, row.get("summary", ""))
            messages[-1]["content"] = cap_tool_result(messages[-1]["content"], self._TOOL_RESULT_MAX_CHARS)

    def _answered_by_tool(self, turn_rows: list[dict]) -> bool:
        """Whether this turn's tools already handed the reader its answer.

        Two tools answer for the model: the message tool's send and ``deliver_files``' manifest. Both
        are live verdicts for this turn, so every reader of "already answered" asks this one question
        -- the give-up escape, the answerless exit, and the ``replied_via_tool`` mark filed below.
        """
        message_tool = self.tools.get("message")
        if isinstance(message_tool, MessageTool) and message_tool.sent_in_turn:
            return True
        return _delivered_files(turn_rows)

    def _taken_at_its_word(
        self, status: str, kind: ReplyKind, text: str | None, *, log: TurnLog | None, messages: list[dict], start: int
    ) -> tuple[str, str | None]:
        """How a reply with nothing in it is recorded when recovery is switched off.

        The loop takes it at its word and the caller fails the turn on it, so
        it is named as the failure recovery would have reported had it been
        on: the name is the failure's, not the configuration's. A reply a tool
        answered for is not a failure -- the delivery was the answer. A turn a
        budget or the host's request then ends is recorded by that instead:
        the exhaustion path clears what is named here.
        """
        if text is not None:
            return status, None
        if self._answered_by_tool((log.messages() if log is not None else messages)[start:]):
            return status, None
        return "error", kind.name.lower()

    async def _run_agent_loop(  # noqa: C901 (cc 100: pre-existing, above the ceiling)
        self,
        initial_messages: list[dict],
        on_progress: Callable[..., Awaitable[None]] | None = None,
        session_key: str | None = None,
        model: str | None = None,
        fallback_models: list[str] | None = None,
        injected_skill_ids: list[str] | None = None,
        on_token_delta: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_delta: Callable[[str], Awaitable[None]] | None = None,
        on_tool_event: Callable[[str, dict], Awaitable[None]] | None = None,
        on_episode_start: Callable[[int], Awaitable[None]] | None = None,
        on_notice: Callable[[NoticeKind, str], Awaitable[None]] | None = None,
        usage_sink: dict[str, Any] | None = None,
        drain: Drain | None = None,
        hook_metadata: dict[str, Any] | None = None,
        session_history: list[dict[str, Any]] | None = None,
        origin: "Origin | None" = None,
        turn_started_at: float | None = None,
        attempt: int = 1,
        rerun_pending: "Callable[[str | None, list[dict], str], bool] | None" = None,
        spend: TurnSpend | None = None,
        turn_log: TurnLog | None = None,
        rungs_used: set[str] | None = None,
        reply_awaited: bool = False,
        window_reading: dict[str, Any] | None = None,
        silence_taught: bool = False,
        turn_start_idx: int = 0,
        session_effort: str | None = None,
        surface: str | None = None,
        on_step: Callable[[], None] | None = None,
        report: "TurnReport | None" = None,
    ) -> tuple[str | None, list[str], list[dict], LoopOutcome]:
        """Run the agent iteration loop.

        ``origin`` is the turn's: the watch-work judgement reads the owner's
        request off the messages, and a turn the runtime re-injected has none
        to read (``watch_work.asked_for``). With ``silence_taught``, whether
        the turn's prompt taught the marker, it also picks the silence rule a
        reply is read by -- unless ``reply_awaited`` says the caller waits on
        the turn's text, as an inbound A2A call's peer does: such a turn takes
        no part in the silence protocol, so nothing is held back for a marker
        and a marker comes back as the text it is.

        ``drain``, when wired, is called at the top of each iteration to pull
        any user messages injected mid-turn (BusyPolicy.INJECT) and merge them
        as user turns before the next LLM call.

        ``session_key`` is the turn's real session key. It labels the
        checkpoint commit only; usage attribution deliberately carries an
        empty session key, since widening it would start filling per-session
        cost buckets that have always been empty.

        ``session_history`` is the filed record of the session this turn
        persists into -- still ending with the previous turn -- stamped once
        onto the iteration hook context. The caller owns which record that is.

        ``surface`` is the front end the turn's request declared; the note after
        a dispatch receipt reads it, since the terminal and the page share a
        channel and only the page draws the board.

        ``turn_started_at`` is when the caller's turn began, on the clock
        :func:`monotonic` reads. A caller that may run this loop more than once
        for one user turn passes it, so that the wall-clock budget and the
        elapsed time recorded at the end both measure the turn rather than the
        attempt; omitted, the attempt is the turn and the clock starts here.

        ``attempt`` is which run of the loop this is, counting from 1. It rides
        the turn's end record so a reader can tell the scope of the count beside
        it -- the iterations there are this attempt's, while the elapsed time is
        the turn's. Nothing in the loop branches on it.

        ``rerun_pending`` lets a caller that budgets reruns say this attempt is
        about to be run again, given ``(final_content, messages, status)``. It is
        asked only when the turn ended with nothing to show, and a yes means the
        terminal seam is skipped: the answer a gate would manufacture there is
        one the rerun discards, and the minutes spent making it come out of the
        turn's own clock. Omitted, the seam fires for every answerless turn,
        which is what every agent that budgets no rerun sees.

        ``spend`` is the turn's cost, which outlives this loop the way the
        clock above does: a rerun is a second attempt at one turn and bills
        into the same scope. A caller that opened no scope gets one for this
        loop alone, which bills its own calls and takes no delegated ones.

        ``turn_log`` is the record the caller persists this attempt from. The
        returned list is the window as the last call saw it, which the window
        passes may have summarised or elided; the log follows every list they
        hand back and keeps what the turn actually said. A caller that passes
        none gets one opened here, so the rerun question below is still asked of
        the turn rather than of the window.

        ``rungs_used`` is the reasoning efforts this turn has already stepped a
        thinking-only reply down to, each asked for once. A caller that may run
        the loop again for one turn hands every run the same set; omitted, this
        run keeps a set of its own.

        ``window_reading``, when given, is kept at ``context_used`` with the
        newest window a call of this loop measured. It outlives the loop the way
        ``spend`` does: a turn that fails or is stopped files it on its marker,
        which can be the only row the turn adds.

        ``session_effort`` is the reasoning effort the session picked for its
        own model calls (``raven.agent.session_effort``), read off its record
        by the caller the way the model is. It outranks a mode's effort and
        the configured default; a hook's rollback override still outranks it.
        """
        spend = spend if spend is not None else TurnSpend(session_key)
        messages = initial_messages
        log = turn_log if turn_log is not None else TurnLog(initial_messages, len(initial_messages))
        iteration = 0
        final_content = None
        tools_used: list[str] = []
        last_tool_defs: list[dict] | None = None
        last_model: str | None = None
        last_effort: str | None = None
        effective_model = model or self.model

        # Track whether the turn was a normal exit or a max-iter interruption.
        # ``status`` labels the shadow-git commit and, with ``error_detail`` --
        # the loop's own words for a model call it gave up on -- stamps the
        # ``LoopOutcome`` the caller fails the turn on. Both the provider-error
        # exit and the exhausted empty-response exit set the pair: a turn that
        # ran out of ways to get a word back has no answer either, and it is the
        # caller that knows whether a tool has already delivered one.
        status = "completed"
        error_detail: str | None = None
        error_full: str | None = None
        failure: str | None = None
        # Set with the failure when the model produced nothing at all, which is
        # what tells a caller an empty run from one that failed in some other way.
        no_output = False
        # Set when the loop ended a turn the message tool had already answered, on a
        # reply with nothing in it: that is not running out of budget, so the wrap-up
        # that fills a turn which did is not asked for this one.
        ended_answered = False
        # Set when the turn's last reply is a silence marker: the model's own choice to say
        # nothing, which the caller does not deliver.
        silent = False
        # What the silence gates have put in front of the reader in the step drawn now: one model
        # call with its cut answer's continuations, or the wrap-up. A reply read as the marker
        # reports it (``LoopOutcome.shown``), for a client to take back that much and no more.
        step_shown: list[str] = []

        async def _shown(delta: str) -> None:
            step_shown.append(delta)
            if on_token_delta is not None:
                await on_token_delta(delta)

        # The turn's window bookkeeping: the last billed context size, the retry
        # budgets every shrink draws on, and the picture window. Held here and
        # handed to the Memory role each time it is asked to make the window
        # smaller, because that role outlives the turn. A budget of 0 in the
        # settings means no standing image pass: ``None`` here, and the window
        # only starts to act once a refusal has closed it a notch.
        window = WindowState(
            image_window=shrink.IMAGE_WINDOW_RECENT_MESSAGES,
            image_budget=self._recovery_limits.image_window_budget_bytes or None,
            session_key=session_key or "",
        )

        async def _shrink(
            pressure: WindowPressure, at_model: str | None, *, refused_output_limit: int | None = None
        ) -> ShrinkResult:
            # The log reads the list on both sides of the pass: before, so the
            # pass's copies of this turn's messages carry the log's stamp; after,
            # so the list it hands back is the one the log follows.
            log.follow(messages)
            window.refused_output_limit = refused_output_limit
            result = await self.harness.memory.shrink(messages, pressure=pressure, state=window, model=at_model)
            log.follow(result.messages)
            return result

        # The preview each over-budget tool result is sent as, keyed by the call
        # and by the body it bounded so every call of the turn sends the same
        # bytes. The body is part of the key because a step can advertise two
        # calls under one ``tool_call_id``; keying on the id alone let the later
        # result evict the earlier one, and every call then re-filed both under
        # a fresh managed path. The message itself keeps the full body: hooks and
        # observers read the transcript, not the payload, and several research
        # gates decide a fetch's success by parsing that body. Only the
        # projection below, and the persist that closes the turn, carry the
        # preview.
        bounded_results: dict[tuple[str, str], str] = {}
        # What a call actually carried for each of this turn's tool rows, by
        # the record's stamp: the preview the row was sent as, or the stand-in
        # a window pass left in its place. A preview in the cache is not proof
        # a call sent it: proactive shrink protects paired fresh exchanges and
        # folds a fresh row with a missing or blank call id into the preceding
        # assistant ``tool_calls`` batch by position; any other fresh row that
        # pairs with no call -- a usable id matching no declared call, or a row
        # with no batch before it -- is its own exchange, so the oldest of
        # several can still be elided before its first projection; filing that
        # preview would store bytes no model read, and name a managed file no
        # call used.
        sent_tool_rows: dict[str, str] = {}
        elided_tool_rows: dict[str, str] = {}
        # None of the three is evicted; a turn with no iteration cap grows them
        # by one entry per over-budget row until it ends. A stamp cannot come
        # back: ``TurnLog.drop`` only removes the current iteration, and a row
        # a call carried was appended in an earlier one -- the call that first
        # projects it runs before anything of its own iteration is added.

        def _model_preview(row: dict[str, Any]) -> str | None:
            """The content the model reads for one tool row, or ``None`` when no call reads a preview."""
            content = row.get("content")
            call_id = row.get("tool_call_id")
            if not isinstance(content, str) or not isinstance(call_id, str):
                return None
            # The stamp is the row's identity: a body already in history is left
            # as stored, even when a fresh call reuses its ``tool_call_id``.
            if not log.owns(row) or row.get(STAND_IN_KEY):
                return None
            cached = bounded_results.get((call_id, content))
            if cached is not None:
                return cached
            preview = bound_tool_result(
                content,
                self.workspace,
                limits=self._TOOL_OUTPUT_LIMITS,
                direction=direction_for(row.get("name")),
                readers=tuple(name for name in ("read_file", "grep") if self.tools.get(name) is not None),
            )
            if preview == content:
                return None
            bounded_results[(call_id, content)] = preview
            return preview

        def _model_facing(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            """``rows`` as the model reads them: an over-budget tool result carries its preview."""
            out: list[dict[str, Any]] | None = None
            for index, row in enumerate(rows):
                if not isinstance(row, dict) or row.get("role") != "tool":
                    continue
                seq = row.get(TURN_LOG_KEY)
                content = row.get("content")
                if row.get(STAND_IN_KEY):
                    if isinstance(seq, str) and isinstance(content, str):
                        elided_tool_rows[seq] = content
                    continue
                preview = _model_preview(row)
                if isinstance(seq, str) and isinstance(content, str):
                    sent_tool_rows[seq] = preview if preview is not None else content
                if preview is None:
                    continue
                if out is None:
                    out = list(rows)
                out[index] = {**row, "content": preview}
            return _without_tool_ok(rows if out is None else out)

        def _filed_tool_result(row: dict[str, Any]) -> str | None:
            """The body the session files for a recorded tool row.

            The call decides, not the projection: a row a call carried is filed
            as the preview or body that call sent, and a row a window pass
            replaced before any call projected it is filed as the stand-in the
            call read. Only a row no call carried -- a blocked or stalled turn
            -- falls back to bounding it here, so an early exit cannot file an
            unbounded body.
            """
            seq = row.get(TURN_LOG_KEY)
            if isinstance(seq, str):
                sent = sent_tool_rows.get(seq)
                if sent is not None:
                    return sent
                elided = elided_tool_rows.get(seq)
                if elided is not None:
                    return elided
            return _model_preview(row)

        # A row the window elided is kept by the log as it was, so the persist
        # has to reach it through the record rather than through the last list.
        log.bind_projection(_filed_tool_result)

        # Retryable model errors that outlasted the provider's own ladder: how many
        # of the loop's longer waits this turn has spent.
        error_waits = 0
        # The loop's own pre-request awaits, bounded: a provider timeout cannot
        # fire before the call is entered, and 2026-09-10 stalled before that.
        first_call = FirstCallGuard(
            first_byte_budget(getattr(self.provider, "generation", None)),
            model=effective_model,
        )
        # Tool-failure-loop break: track consecutive hard failures of the
        # same tool *with the same kind of error* across iterations; nudge once
        # per fresh streak, bounded/turn.
        loop_fail_key: tuple[str, str] | None = None
        loop_fail_streak = 0
        loop_nudges = 0
        # No-progress ladder: nudge, then refuse the call, then end the turn.
        # Owns its own per-turn counters; see ``no_progress.NoProgressGuard``.
        no_progress = NoProgressGuard(
            nudge_at=self._NO_PROGRESS_THRESHOLD,
            refuse_at=self._NO_PROGRESS_REFUSE,
            max_nudges=self._NO_PROGRESS_MAX,
            max_refusals=self._NO_PROGRESS_REFUSALS_MAX,
        )
        # Set to the tool's name when the ladder's last step fires, which ends
        # the turn the way an exhausted iteration budget does.
        stalled_tool: str | None = None
        # What this turn has written, so a later call that removes one of those
        # files is seen. Per turn for the reason the counters above are: the loop
        # is a singleton and another session's turn is running beside this one.
        removal_watch = RemovalWatch()
        # A session opened by its first message (a channel's) was never warmed
        # as it opened: warm its directory here instead. Once per directory.
        if (target := workdir.current()) is not None and (warm := getattr(self.tools.get("exec"), "warm", None)):
            await warm(target)
        # Empty-response recovery state, local to the turn — the AgentLoop is a
        # long-lived singleton shared across sessions, so per-instance counters
        # would leak across turns; resetting here gives clean per-turn budgets.
        prev_had_tool_calls = False
        recovery = RecoveryState(rungs_used=set() if rungs_used is None else rungs_used)
        # Set when a prefill re-feeds reasoning the ceiling cut: the next call
        # continues mid-thought, and its opening fragment is not content.
        cut_continuation = False
        # Set when a stream cut mid-answer is about to be continued: the next call
        # carries on the step the cut one opened rather than starting another.
        merge_episode = False
        # The silence gate of the call a cut answer is being continued from: what it held is not
        # shown at the cut, because the reply the turn ends on may still be a marker.
        carried_gate: SilenceGate | None = None
        # The mark on the first row of the current network-cut continuation chain.
        # A rollback after a continuation drops that chain's scaffolding with the
        # rejected prefix, or the re-sample reads the rejected draft back as
        # context. The mark, not the row's identity, is what is found: a window
        # pass that rewrote the row as a copy keeps it. One value per chain, so a
        # chain the model already acted on keeps its own older mark and is not
        # swept in with the current one.
        cut_scaffold_mark: str | None = None
        # The first resend of an empty streamed reply asks without streaming (``unstreamed_next``),
        # once a turn (``unstreamed_spent``): a stream can come back empty where the same call made
        # plainly would not -- a stream wrapper that drops a chunk whose only payload is a refusal, a
        # gateway whose streams fail while its plain calls work.
        unstreamed_next = False
        unstreamed_spent = False
        # Sticky across a turn's step-downs: once the descent reaches a rung, the
        # next one must not read the turn's own effort again and hand back the
        # value that already came up thinking and nothing else.
        step_down_effort: str | None = None
        # Whether the call goes through the stream path. Mirrors the test the
        # Action role applies: that is the path with no fallback chain of its own
        # and the only one a reply can be cut mid-answer on.
        streamed_call = on_token_delta is not None or on_reasoning_delta is not None
        # The model the turn is on and the fallbacks it has not tried. A switch is
        # for the rest of the turn -- every later call asks the model that last
        # answered -- and the chain handed to the provider is what is left, so it
        # never walks back onto a model the loop has already given up.
        active_model = effective_model
        fallbacks_left = list(fallback_models or [])
        # The watch-work judgement's state, owned by this turn: the loop is a
        # singleton and turns from other sessions run concurrently, so anything
        # on `self` here would let one session's dispatch silence another's
        # nudge and one session's verdict answer for another's request.
        from raven.agent.subagent import watch_work as _watch_work

        watch_state = _watch_work.TurnWatch()
        watch_request = _watch_work.asked_for(initial_messages, origin=origin)
        # Local to this run of the loop for the same reason (a retried attempt runs it
        # again): the first task-work call settles the hand-it-over note
        # (render.work_tool_note) either way, and a process launched to do one task never
        # earns one, so it never asks.
        from raven.agent.subagent.role import is_subagent_process

        work_note_due = not is_subagent_process()

        # Read once, here: a mode switched mid-turn lands on the next turn.
        policy = self.session_policy(session_key or "")
        pinned = policy.max_iterations if policy.max_iterations is not None else self.max_iterations
        if pinned is not None and pinned < 0:
            # A negative pin is a bad value, not a request for no cap: fall back
            # to the loop's own cap rather than lifting every bound.
            pinned = self.max_iterations
        iteration_cap = pinned if pinned is None or pinned > 0 else None
        # The effort this turn's own calls run at, short of a hook's rollback
        # override: the session's own pick over its mode's word over the
        # configured default as the file has it now -- ``session_effort.in_force``,
        # the one rule ``session.info`` reports from too. The pick is bounded
        # against ``model``, the id this loop will actually call: a router can
        # hand the turn a model other than the session's binding, and that is
        # the model whose declaration bounds the word.
        turn_effort = self.session_reasoning_effort(session_key, session_effort, model)
        # The other bound on this turn, and the only one a product supplies rather
        # than the loop: whatever a hook left under ``TURN_BUDGETS_KEY``. Read here
        # for the same reason the cap is, and defaulting to unbounded, so an agent
        # that writes nothing runs exactly as it did before this existed.
        budgets = turn_budgets(hook_metadata)
        # The caller's clock when it has one: a turn that may be re-run hands the
        # same start to every attempt, so one budget covers the turn instead of
        # each attempt receiving a fresh copy of it.
        turn_t0 = turn_started_at if turn_started_at is not None else monotonic()
        one_shot_budget = turn_clock.one_shot_budget()
        wrapping_up = False
        phase_end = one_shot_budget.wrap_up_at if one_shot_budget is not None else None
        # Every turn sets it, including the unbounded one: a value left by an
        # earlier turn in this task must not shorten this turn's commands.
        work_deadline = (
            one_shot_budget.work_until
            if one_shot_budget is not None
            else turn_t0 + budgets.wall_clock_seconds
            if budgets.wall_clock_seconds is not None
            else None
        )
        turn_clock.set_deadline(phase_end if phase_end is not None else work_deadline)
        turn_clock.set_session(session_key or "")
        turn_clock.set_execution_id(report.execution_id if report else None)
        stopped_by: str | None = None
        # The session's effort rides every model call of the turn as an explicit
        # argument. Omitted, not None, when the policy names none: an explicit
        # None would override the provider's sentinel and switch its configured
        # default off.

        # The iteration hook chain's context for this whole turn; None when no
        # hook is registered, so a default install pays nothing here.
        from raven.agent.hook import AgentHookContext

        # One metadata dict serves the whole turn: the entrance seeds it at the
        # inbound phase and reads it after the send, so what a hook stashes in
        # one phase group is still there in the next. The mode keys are the
        # loop's own and overwrite whatever a caller seeded under those names.
        turn_meta = hook_metadata if hook_metadata is not None else {}
        turn_meta["mode"] = policy.mode
        turn_meta["mode_overlay"] = dict(policy.mode_overlay)
        hook_ctx = (
            AgentHookContext(
                session_key=session_key or "",
                turn_question=turn_question(initial_messages),
                turn_base=max(0, len(initial_messages) - 1),
                session_history=session_history,
                max_iterations=iteration_cap,
                context_window_tokens=self.context_window_tokens,
                metadata=turn_meta,
                min_reply_headroom_tokens=self.context_config.headroom.min_tokens,
            )
            if len(self.hooks) > 0
            else None
        )
        hook_rollbacks = 0
        # Whether anything installed can send a response back. Only then are the
        # deltas worth holding: holding coalesces the reply into one delta, which
        # costs the reader the answer typing out, and a hook that never rolls
        # back would pay that for nothing. Read off the hook's own declaration
        # rather than from the override: overriding the phase only says a hook
        # watches it, and eval_engine's judge overrides it, awaits an LLM call
        # inside it, and promises never to interrupt the reply.
        holds_drafts = hook_ctx is not None and any(
            getattr(hook, "rolls_back_iterations", False) for hook in self.hooks
        )
        iter_msg_base = 0
        pending_gen_overrides: dict[str, Any] | None = None
        # The overrides an output-limit continuation set, compared by identity: an unchanged
        # resend carries the same dict on, and a hook's rollback brings a dict of its own.
        output_limit_overrides: dict[str, Any] | None = None

        async def _announce_wait(detail: str) -> None:
            """Say the loop is waiting before it asks the model again, as the status line the next output replaces.

            Only a category or a fixed word, never the vendor's own body: that can carry
            a masked key and an account URL, and this text is read by everyone watching
            the turn. Staged like the episode boundary: a bounded outlet queue with a
            wedged worker behind it would park the turn here for the whole wait, and
            the notice is a status hint -- losing one is a silent wait, not a turn lost.
            """
            if on_notice is None:
                return
            from raven.spine.events import NoticeKind as _NoticeKind

            await first_call.stage(
                "the retry-notice emit",
                on_notice(_NoticeKind.LLM_RETRY, detail),
                iteration=iteration,
                fallback=None,
            )

        def _land_hook_note(decision) -> None:
            """Honor a hook's ``append_note``: the note joins the last message
            the model is about to read, except after a tool round, where the
            last message is a fenced tool result and the note becomes a message
            of its own. A body shape the loop does not know drops the note with
            a warning rather than guessing it into place."""
            if decision.append_note and not append_hook_note(messages, decision.append_note):
                logger.warning("Hook note dropped: no transcript message to land it on")

        def _hook_rollback(decision) -> bool:
            """Honor a hook's rollback: pop everything this iteration appended
            and re-sample without consuming an iteration. Message helpers
            mutate-and-return the same list, so truncating at the iteration
            watermark removes exactly this iteration's products."""
            nonlocal iteration, hook_rollbacks, pending_gen_overrides
            if not decision.rollback:
                return False
            if hook_rollbacks >= self._MAX_HOOK_ROLLBACKS:
                if hook_ctx is not None:
                    hook_ctx.metadata["rollbacks_refused"] = hook_ctx.metadata.get("rollbacks_refused", 0) + 1
                logger.warning("Hook rollback cap ({}) reached; proceeding without rollback", self._MAX_HOOK_ROLLBACKS)
                return False
            requested = decision.rollback_overrides or {}
            overrides = {k: v for k, v in requested.items() if k in self._ROLLBACK_OVERRIDE_KEYS}
            if len(overrides) != len(requested):
                logger.warning(
                    "Hook rollback overrides dropped (not in allowlist): {}", sorted(set(requested) - set(overrides))
                )
            hook_rollbacks += 1
            if hook_ctx is not None:
                # The honoured count beside the refused one: a gate scoped to the
                # turn boundary (ask_user) needs to know the iteration number it
                # sees is a re-sample, and only the loop knows that.
                hook_ctx.metadata["hook_rollbacks"] = hook_rollbacks
            log.drop(messages[iter_msg_base:])
            del messages[iter_msg_base:]
            for m in decision.rollback_inject or ():
                entry = dict(m)
                # A hook may hand back a copy of a message this turn already
                # wrote; it is a new message, not a rewrite of that one.
                entry.pop(TURN_LOG_KEY, None)
                entry.pop(OPENING_KEY, None)
                entry.setdefault("timestamp", self._now_fn().isoformat())
                entry[_HOOK_INJECTED_KEY] = True
                messages.append(entry)
            iteration -= 1
            pending_gen_overrides = overrides or None
            logger.info(
                "Hook rollback {}/{}: popped iteration messages, re-sampling (overrides={})",
                hook_rollbacks,
                self._MAX_HOOK_ROLLBACKS,
                sorted(overrides) or None,
            )
            return True

        async def _switch_to_next_model() -> str | None:
            """Put the rest of the turn on its next fallback model, and return the model it leaves.

            The prefill rows at the end of ``messages`` come off: they are the thought of the model
            being left, and a request ending on one is what a prefill-refusing model rejects. The
            rest of the recovery scaffolding stays, so a nudge or a ceiling continuation written
            for the model being left still reaches the new one, ending the request on a user row.
            Whatever the reason for the switch -- an empty reply's FALLBACK or a streamed error --
            the same holds.

            The turn's window stays with the prompt: the messages in hand were assembled
            and trimmed against the window of the model being left, and replacing it here
            would size the output reserve, an overflow shrink and the wrap-up against a
            window no message was cut to. The request's own decisions keep reading the
            figure the messages were fitted to; the usage branch withholds it once
            ``call_model`` names another model, and a real re-trim is a separate change
            rather than something this switch can claim.
            """
            nonlocal active_model
            previous, active_model = active_model, fallbacks_left.pop(0)
            recovery.fallbacks_used += 1
            _drop_trailing_prefills(messages)
            return previous

        async def _end_on_the_partial(last: LLMResponse) -> str:
            """End the turn on a cut answer no continuation will finish, and return what it ends on.

            The continuation failed, or the turn has no iteration or time left to ask for it. What
            streamed is the answer, the note says it is not the whole of it, and the turn is
            ``interrupted``. Nothing more is asked for: a wrap-up would stream onto the partial and be
            all the record kept. When what streamed is the model's marker, the turn ends silent as any
            marker does: nothing shown, no note. The reply carries the window ``last``, the turn's
            newest call, measured, as every reply does.
            """
            nonlocal messages, status, silent
            final = self._strip_think("".join(recovery.parts)) or ""
            held = carried_gate.handed_over() if carried_gate is not None else None
            silent = not reply_awaited and is_silence(final, origin, taught=silence_taught)
            if silent:
                if held is not None:
                    held.discard()
            else:
                note = "\n\n" + PARTIAL_STREAM_NOTE
                final = final + note if final else PARTIAL_STREAM_NOTE
                status = "interrupted"
                if held is not None:
                    await held.release()
                if on_token_delta is not None:
                    await on_token_delta(note)
            messages = self.context.add_assistant_message(messages, final)
            if silent:
                messages[-1][_SILENT_KEY] = True
            _stamp_context_used(messages, last, measured_parts)
            return final

        # The breakdown measured for the response in hand, carried to every
        # stamp of it. Declared before the loop because the partial-reply path
        # closes over it: a continuation that raises ends the turn on the cut
        # answer from the iteration before, whose measurement this still holds.
        measured_parts: dict[str, int] | None = None
        if one_shot_budget is not None:
            await turn_clock.record_phase("work", turn_t0)
        while iteration_cap is None or iteration < iteration_cap:
            if report and report.requested.is_set():
                stopped_by = "report_now"
                break
            # Checked here and not mid-generation for the turn's own budget:
            # cancelling a call in flight discards a finished generation and
            # leaves no answer, and a deadline landing between a tool result and
            # the model reading it produces a trajectory nothing can interpret.
            # The cost is an overrun of at most one iteration. A one-shot budget
            # is the one exception: its wrap-up moment ends the call in flight
            # (``call_timeout`` below) so the reserved time is actually left for
            # reporting and persistence.
            now = monotonic()
            if work_deadline is not None and now >= work_deadline:
                stopped_by = "wall_clock"
                logger.warning("Wall-clock budget reached after {} iterations; wrapping up", iteration)
                break
            if one_shot_budget is not None and not wrapping_up and now >= one_shot_budget.wrap_up_at:
                wrapping_up = True
                phase_end = one_shot_budget.work_until
                turn_clock.set_deadline(phase_end)
                await turn_clock.record_phase("wrap_up", turn_t0)
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "<system-reminder>\nThe turn is nearing its deadline. Finish and save the required deliverables "
                            "with the tools still available. Run short checks on the files that will be delivered. "
                            "Avoid starting work that cannot finish in the remaining time. Report any missing deliverables "
                            "or checks.\n</system-reminder>"
                        ),
                        _HOOK_INJECTED_KEY: True,
                    }
                )
            iteration += 1
            logger.info(
                "Iteration {}/{} model={}",
                iteration,
                iteration_cap if iteration_cap is not None else "unbounded",
                active_model,
            )

            # Mark the episode boundary (one per model call) so an outlet can
            # group this call's reasoning + text + tools into a single step. Not
            # for the continuation of a cut answer: a boundary there would show
            # the reader one answer as two steps.
            if not merge_episode:
                step_shown.clear()
            if on_episode_start is not None and not merge_episode:
                # A bounded per-outlet queue with a wedged worker behind it parks
                # here forever; the boundary is a grouping hint, so losing one is
                # a step drawn wrong, not a turn lost.
                await first_call.stage(
                    "the episode-boundary emit",
                    on_episode_start(iteration - 1),
                    iteration=iteration,
                    fallback=None,
                )
            merge_episode = False

            # Take any INJECT-ed user messages (BusyPolicy.INJECT) into this
            # iteration before its LLM call. Media-carrying injects keep their
            # file paths in the text so nothing is silently dropped. They are
            # appended one per message here and labelled for the provider at the
            # call seam below, so every reader of ``messages`` sees the shape
            # they arrived in.
            if drain is not None:
                for inj in drain():
                    inj_text = inj.text or ""
                    # Only the paths the message does not already name. A send
                    # from the page bakes its own attachment note into the text
                    # and derives ``media`` from it, so naming them again put a
                    # second, raw copy of the path into the reader's own bubble
                    # once the stored entry was drawn.
                    inj_paths = [m.path for m in inj.media if m.path not in inj_text]
                    if inj_paths:
                        prefix = inj_text + "\n" if inj_text else ""
                        inj_text = f"{prefix}[injected message; attached files: {', '.join(inj_paths)}]"
                    if inj_text:
                        # Marked because the queue has now given this up: it was
                        # delivered once, to a turn that may yet be thrown away and
                        # run again. The mark is what lets the rerun carry it.
                        messages.append(
                            {
                                "role": "user",
                                "content": inj_text,
                                # When it arrived, not when the turn happened to
                                # reach a gap: the wait is the whole point of an
                                # inject, and a long turn is where they are sent.
                                "timestamp": inj.received_at or self._now_fn().isoformat(),
                                _MID_TURN_USER_KEY: True,
                            }
                        )
                        logger.info("inject: merged a mid-turn user message")

            # The two window passes, before the snapshot and the hooks below so
            # every reader of ``messages`` this iteration sees the list the model
            # will. The Memory role decides whether the transcript is near its
            # line and what to give up; this loop rebinds what it hands back.
            # Compaction rebinds ``messages``, which is why it sits above the
            # autofill publish: a snapshot published before the rebind would go
            # quietly stale.
            ahead = await _shrink(WindowPressure.PROACTIVE, active_model)
            messages = ahead.messages
            # The standing image window: the notes it writes are the transcript
            # from here on rather than a per-request rewrite.
            standing = await _shrink(WindowPressure.STANDING, active_model)
            messages = standing.messages

            # Same seam and the same reason as the drain above: only the loop's
            # own task may touch ``messages``, and only here is every tool
            # result already in. Reading the turn's autofill is safe at this
            # point -- unlike at question time, where the ACP connection pool
            # carries the wrong turn's ContextVars -- because ``_run_agent_loop``
            # runs below the ``start_ask_turn`` binding in ``RpcTurnRunner.run``.
            auto = current_autofill()
            if auto is not None:
                # Flush before publishing, so a sub-agent asking a second time
                # this turn sees what raven already answered for the first.
                self._flush_autofill(messages, auto.pending_rows())
                # The flush appends after both window passes followed the list;
                # unstamped rows would reach this iteration's call whole.
                log.follow(messages)
                # Every iteration, not once: the overflow and image-demotion
                # recoveries below rebind ``messages`` to a fresh list, so the
                # object published last time can stop being the one the turn is
                # building, and a snapshot of it would go quietly stale.
                auto.set_snapshot(messages)

            refresh = getattr(self.tools, "refresh_live_config", None)
            with await refresh() if callable(refresh) else contextlib.nullcontext():
                capability = await self.harness.capability.select(
                    CapabilityRequest(messages=messages, iteration=iteration)
                )
            tool_defs = capability.tools
            iter_msg_base = len(messages)

            if hook_ctx is not None:
                hook_ctx.iteration = iteration
                hook_ctx.messages = messages
                hook_ctx.tools = tool_defs
                hook_ctx.response = None
                # CompositeHook survives a hook that raises and has nothing to
                # say about one that never returns. A neutral decision is what
                # "no hook ran" already means everywhere else here.
                decision = await first_call.stage(
                    "the before_iteration hooks",
                    self.hooks.before_iteration(hook_ctx),
                    iteration=iteration,
                    fallback=HookDecision(),
                )
                if decision.short_circuit_result is not None:
                    final_content = str(decision.short_circuit_result)
                    messages = self.context.add_assistant_message(messages, final_content)
                    break
                _land_hook_note(decision)
                # Taken from the decision, not from ``hook_ctx.tools``: the two
                # happen to be the same object today, and relying on that would
                # make the rule stop firing silently the day get_definitions
                # returns a cached list. The registry itself is never touched.
                if decision.modified_tools is not None:
                    tool_defs = decision.modified_tools

            # Nothing to switch off here any more. When CacheOptimizer runs it
            # stamps the request it marked, and the provider reads that stamp on
            # the way out, so the two cannot both place breakpoints on the same
            # request -- including on a pool-built provider a session switched
            # onto mid-conversation, which is what this block was added for.
            #
            # The switch it used to set lived on the provider *object* and was
            # never unset, so every later consumer of that object -- a subagent,
            # Sentinel, the session titler -- kept sending with no breakpoints
            # at all. That was named as known residue when this block landed;
            # asking the request instead is what retires it.

            # TokenWise before-hook: strategies may rewrite messages, tools,
            # or model (e.g. CacheOptimizer marks cache_control blocks).
            # The session's effort first, a hook's rollback override on top: a
            # mode that asks for more thinking, or the session's own pick, sets
            # the turn's default, and a gate re-sampling one call may still
            # move that one call.
            gen_overrides = {
                # The effort in force (``turn_effort``), a hook's rollback
                # override on top. Always sent, None included: the provider's
                # own copy of the key is frozen at construction (see
                # ``default_reasoning_effort``), so a key left out of the call
                # let a default cleared on a running gateway keep running at
                # the word the gateway booted with. An explicit None is the
                # provider's own default, nothing on the wire.
                "reasoning_effort": turn_effort,
                **(pending_gen_overrides or {}),
            }
            # Kept for an unchanged resend: it asks again with whatever rode this call.
            call_overrides = pending_gen_overrides
            pending_gen_overrides = None
            call_reasoning_effort = gen_overrides.get("reasoning_effort")
            last_tool_defs, last_model, last_effort = tool_defs, active_model, call_reasoning_effort
            # Before the strategies, not after: a strategy that re-shapes a
            # message's content (CacheOptimizer wraps the tail into a
            # text-block list) would hide the tool row from a projection that
            # ran later, so the full body would go on the wire while the
            # session filed the preview. The transcript keeps the full body;
            # only this payload carries the preview.
            projected_messages = _model_facing(messages)
            # The turn's rows reach the file here, not at the top of the
            # iteration: every tool row this call carries now has the form it is
            # sent in, so the write files the bytes the model reads, and the
            # previous round's results are on disk before the call that reads them.
            if on_step is not None:
                on_step()
            call_messages, call_tools, call_model = await first_call.stage(
                "the before_llm_call strategies",
                self.strategies.before_llm_call(
                    projected_messages,
                    tool_defs,
                    active_model,
                ),
                iteration=iteration,
                fallback=(projected_messages, tool_defs, active_model),
            )
            # On the payload only, after the strategies: they decide against the
            # shape the messages arrived in, and the prompt-cache prefix stays
            # stable because the same arrivals always fold the same way.
            call_messages = merge_mid_turn(call_messages, replay=True)
            if call_overrides is not None and call_overrides is output_limit_overrides:
                room = self.context_window_tokens - estimate_prompt_tokens(call_messages, call_tools)
                gen_overrides["max_tokens"] = max(1, min(gen_overrides["max_tokens"], room))
            # A reply that is a silence marker is shown to no one, so the start of one is
            # held until the loop has read the reply. A turn that reads the loose rule holds the
            # whole call, because its marker may close a report and only the end of the call
            # shows that. The gates below deliver into this one.
            if on_token_delta is None or reply_awaited:
                silence_gate = None
            elif carried_gate is not None:
                silence_gate = carried_gate.handed_over()
            else:
                silence_gate = SilenceGate(_shown, hold_all=reads_loose_silence(origin, taught=silence_taught))
            downstream = silence_gate or on_token_delta
            # A hook can send this whole response back, and a rollback pops the
            # history the stream has already left -- so where hooks are installed
            # the deltas are held until something keeps the response. The draft
            # gate owns the continuation head cut in that case: holding the whole
            # text cuts it exactly, so the two gates never stack.
            draft = (
                DraftGate(downstream, cut_head=cut_continuation) if downstream is not None and holds_drafts else None
            )
            gate = (
                ContinuationGate(downstream) if draft is None and cut_continuation and downstream is not None else None
            )
            # Every provider call ``decide`` makes reaches the provider seam, and
            # an Action may make more than one (best-of-n, a critic pass: see
            # ActionRequest), so none of them is claimed here. The session and
            # the sink are both bound so the seam bills each call to this turn's
            # conversation and to this loop's own registry -- a caller entering
            # below ``run_turn`` has bound neither for it, and the sink is bound
            # per turn because a candidate generation is built while the one it
            # replaces may still be serving.
            with (
                usage_record.bind(self.strategies),
                usage_context.bind(session_key) if session_key else contextlib.nullcontext(),
            ):
                unstreamed, unstreamed_next = unstreamed_next, False
                call_fallbacks = [] if unstreamed else list(fallbacks_left)
                continuing = bool(recovery.parts)
                call_timeout = asyncio.timeout(max(0.0, phase_end - monotonic())) if phase_end is not None else None
                try:
                    request = ActionRequest(
                        provider=self.provider,
                        messages=call_messages,
                        tools=call_tools,
                        model=call_model,
                        # An unstreamed resend is still the streamed turn's call: the provider's
                        # own chain is not walked, and a model switch stays the loop's to make.
                        fallback_models=call_fallbacks,
                        # The one streaming call that asks for a cut answer back: a
                        # continuation (``ReplyKind.NETWORK_CUT``) follows it. The
                        # wrap-up and the watch-work judgement call the same method
                        # and have nothing to follow them.
                        stream_call=functools.partial(
                            self._llm_call_stream, hand_back_partial=True, fallback_first=bool(call_fallbacks)
                        ),
                        # Spliced here rather than inside the module: the gates are
                        # the shell's own, and which sink a delta reaches is not a
                        # strategy decision. The module reads the field it is handed,
                        # so the stream/retry branch stays exactly the one the loop
                        # took -- no gate is built unless ``on_token_delta``
                        # already is, so the spliced value is None on exactly the
                        # turns the raw sink was, and a reasoning sink alone still
                        # streams.
                        on_token_delta=None if unstreamed else (draft or gate or downstream),
                        on_reasoning_delta=None if unstreamed else on_reasoning_delta,
                        generation_overrides=gen_overrides,
                    )
                    async with call_timeout or contextlib.nullcontext():
                        response = await self.harness.action.decide(request)
                except Exception as exc:
                    if call_timeout is not None and call_timeout.expired() and isinstance(exc, TimeoutError):
                        if draft is not None:
                            draft.discard()
                        if wrapping_up:
                            stopped_by = "wall_clock"
                            break
                        if continuing:
                            final_content = await _end_on_the_partial(response)
                            break
                        # The cancelled call produced nothing, so it must not spend
                        # an iteration: the next pass is the one that injects the
                        # wrap-up reminder, and an iteration cap reached here would
                        # skip it and report the stop as the cap.
                        iteration -= 1
                        continue
                    if not continuing:
                        raise
                    # A continuation can fail by raising rather than by answering with an error
                    # (``LiteLLMProvider.chat_stream`` raises its HTTP errors), once the stream's
                    # own reconnects are spent. The reader holds the answer so far either way, so
                    # either way the turn ends on it, as a continuation that errored does.
                    logger.warning(
                        "empty-recovery: the continuation of a cut answer raised; ending the turn on the "
                        "{} chars that streamed: {}",
                        sum(len(part) for part in recovery.parts),
                        exc,
                    )
                    final_content = await _end_on_the_partial(response)
                    break
                # Read inside the bind: the count belongs to it and ends with it.
                recorded_at_seam = usage_record.recorded_inbound()
            shown = response.content
            if not looped(response) and (recovered := recover_text_tool_calls(response, call_tools)) is not None:
                logger.warning(
                    "text-tool-calls: read {} <use_mcp_tool> block(s) in the reply as calls to {}",
                    len(recovered.tool_calls),
                    ", ".join(call.name for call in recovered.tool_calls),
                )
                response = recovered
                shown = self._strip_think(response.content)
                # A streamed reply already sits in the draft with its blocks; an unstreamed one
                # reaches the draft only below, so restating it too would show it twice.
                if draft is not None and not unstreamed:
                    draft.restate(shown)
            if unstreamed and response.finish_reason != "error":
                # What the stream would have shown, shown once the whole reply is in and through the
                # same sinks: the thought first, then the words, which pass the gates a streamed
                # delta passes, so a marker is still held and a reply still reaches the reader once.
                if on_reasoning_delta is not None and response.reasoning_content:
                    await on_reasoning_delta(response.reasoning_content)
                if (sink := draft or gate or downstream) is not None and shown:
                    await sink(shown)
            if response.finish_reason != "error" and (note := getattr(self.context_engine, "note_request", None)):
                # What went out and was answered, for a history strategy that
                # summarises by replaying it (its prefix is what is cached).
                try:
                    note(session_key or "", call_messages, model=call_model or effective_model, tools=call_tools)
                except Exception:
                    logger.opt(exception=True).error("the context engine failed to note a request")
            # Assigned, not latched: the fact this carries is that the turn's
            # own last word was cut, so a call that recovers clears it. Latching
            # would report a cut to a reader whose question is what the turn
            # delivered, and an earlier iteration that was cut and then answered
            # in full delivered it. Read off `response.truncated` rather than
            # `finish_reason`, because an upstream can answer a ceiling hit with
            # a success claim instead.
            if hook_metadata is not None:
                hook_metadata["output_limited"] = bool(getattr(response, "truncated", False))
            if cut_continuation:
                cut_continuation = False
                if gate is not None:
                    await gate.finish()
                response.content = cut_reasoning_head(response.content)
            if response.tool_calls and draft is None and silence_gate is not None:
                # A preamble beside tool calls is not the answer a hook holds back
                # as final, nor a reply a marker could be, and holding it would
                # park it for the whole tool run. A held draft waits only for the
                # hooks that read the calls before they run (released there): one
                # of them can still end the turn on a reply in the preamble's place.
                await silence_gate.release()
            _log_what_the_model_said(response)
            # TokenWise after-hook: strategies observe the response for
            # usage tracking, budget enforcement, etc. Errors are swallowed.
            usage_snapshot = self._build_usage_snapshot(response, call_model, session_key or "")
            # A call behind this response was recorded at the seam and this row
            # would be a second copy of one of them; with no sink bound (a test,
            # an embedder) nothing was recorded and this row is the only one.
            if not recorded_at_seam:
                await self.strategies.after_llm_call(
                    {
                        "content": response.content,
                        "finish_reason": response.finish_reason,
                        "usage": response.usage,
                    },
                    usage_snapshot,
                )
            spend.note(usage_snapshot.cost_usd)
            # The stream caller (turn.* handler) may want the
            # final-iteration usage to populate `message.complete.payload.usage`
            # on the wire. Use the wire-contract TurnUsage
            # fields (prompt_tokens / completion_tokens / total_tokens) — not
            # the agent-internal snapshot with model / cache / cost fields.
            if response.usage:
                prompt_tokens = int(response.usage.get("prompt_tokens", 0) or 0)
                completion_tokens = int(response.usage.get("completion_tokens", 0) or 0)
                # One reading for every consumer: the sink gauge below, the
                # proactive compaction trigger at the top of the next
                # iteration, and the reply that stands for this call, which
                # keeps it for a resume (``_stamp_context_used``). They differ
                # in their thresholds, not in what they measure -- and what
                # they measure is how full the window is, which is not what
                # the prompt was billed as (see ``_window_reading``), and a
                # call can give none (see ``_call_window``).
                context_used = _call_window(response)
                # The window divided, measured on the request this reading came
                # from: the stored reply carries it so a resume can draw the
                # card's parts without a live report.
                measured_parts = (
                    measure_parts(
                        call_messages,
                        call_tools,
                        self._last_window_parts,
                        provider=self.provider,
                        model=call_model,
                    )
                    if context_used > 0
                    else None
                )
                if context_used > 0:
                    window.last_context_used = context_used
                    if window_reading is not None:
                        window_reading["context_used"] = context_used
                        if measured_parts is not None:
                            window_reading["context_parts"] = measured_parts
            if usage_sink is not None and response.usage and context_used <= 0 and usage_sink.get("context_used"):
                # No reading -- a block of zeros, or an account ``_call_window``
                # does not take as one -- so the gauge stays on the call before
                # it, as the reading the turn files does (``window_reading``
                # above moves on the same terms). The cost is the turn's, a
                # flow, and moves on regardless. With no reading to keep, the
                # branch below fills the sink: an answered turn sends it whole.
                usage_sink["cost_usd"] = spend.cost_usd
                usage_sink["cost_missing_calls"] = spend.cost_missing_calls
            elif usage_sink is not None and response.usage:
                # The window this call was sized with, held for the turn at its
                # first consumer (``_prepare_turn_window``). Not a second lookup
                # keyed by ``call_model``: that path can answer a different
                # figure than the one the trimmer used -- a daemon's default
                # address, a live catalogue row -- and the gauge would then
                # report a window this turn never divided. An explicit
                # ``contextWindowTokens`` rides on the same binding, so it still
                # wins outright.
                #
                # A figure is only reported when it is provably the budget the
                # messages just sent were fitted to. The sink keeps its existing
                # "unknown" value (zero) otherwise, rather than put a number on a
                # window this turn did not divide:
                #
                # - the held window belongs to a model other than the one
                #   called: a visible fallback or a before_llm_call strategy can
                #   move ``call_model`` while the prompt stays the one assembled
                #   and trimmed for the window on the left. The held figure
                #   describes those messages, not the model now called;
                # - a non-streaming call was handed a non-empty fallback chain.
                #   The provider walks that chain itself (``chat_with_retry``),
                #   and nothing at this seam can name the hop that answered -- a
                #   success on the first hop and a success after one are the same
                #   response here. That is an unattributable reading, not a
                #   confirmed hop, and re-trimming per hop is another change.
                #
                # An explicit ``contextWindowTokens`` is none of these: it sizes
                # the prompt whatever model serves it, so the budget it names is
                # still the one the turn divided.
                window_model = self.context_window_model
                pinned = self.context_window_pinned
                attributable = pinned or window_model is None or window_model == call_model
                if attributable and not pinned and call_fallbacks and not streamed_call:
                    attributable = False
                context_max = self.context_window_tokens if attributable else 0
                usage_sink.clear()
                usage_sink["prompt_tokens"] = prompt_tokens
                usage_sink["completion_tokens"] = completion_tokens
                usage_sink["total_tokens"] = int(response.usage.get("total_tokens", 0) or 0)
                # The counts above are this call's: what they feed is a gauge --
                # how full the window is now. The cost is the turn's: it is a
                # flow, so it sums every iteration this turn ran and every call
                # its delegations made while it ran. Billing the final call
                # alone reported a fifth of what a delegating turn spent.
                usage_sink["cost_usd"] = spend.cost_usd
                usage_sink["cost_missing_calls"] = spend.cost_missing_calls
                usage_sink["context_max"] = context_max
                usage_sink["context_used"] = context_used
                usage_sink["context_percent"] = round(100 * context_used / context_max) if context_max else 0
                # The window divided, so a reader can be told what is filling it
                # and not only how full it is. Measured on the request that was
                # sent, which is the one the count above belongs to.
                usage_sink["context_parts"] = (
                    measured_parts
                    if measured_parts is not None
                    else measure_parts(
                        call_messages,
                        call_tools,
                        self._last_window_parts,
                        provider=self.provider,
                        model=call_model,
                    )
                )

            # Recoveries that retry this iteration. The classifier on the response
            # says what kind of refusal this was; the Memory role says whether it
            # has a move left for it and makes it. ``continue`` re-enters the
            # iteration at the top, so the hooks and the standing passes see the
            # retry as they saw the attempt, and ``iteration`` is not billed for
            # a call that did no work.
            cls_ = response.error_classification
            refused = response.finish_reason == "error" and cls_ is not None
            retry_model = call_model or active_model
            if refused and cls_.should_compress:
                shrunk = await _shrink(WindowPressure.OVERFLOW, retry_model, refused_output_limit=response.max_tokens)
                messages = shrunk.messages
                if shrunk.changed:
                    iteration -= 1
                    continue
            if refused and cls_.should_drop_tool_images:
                demoted = await _shrink(WindowPressure.TOOL_IMAGES_REFUSED, retry_model)
                messages = demoted.messages
                if demoted.changed:
                    # Cached so the rest of the process stops paying for the
                    # attempt: the static table in ``capabilities`` guessed wrong
                    # about this endpoint, and this is how it self-corrects.
                    self._image_tool_result_ok[retry_model] = False
                    iteration -= 1
                    continue
            if refused and cls_.strip_images:
                withdrawn = await _shrink(WindowPressure.IMAGES_TOO_LARGE, retry_model)
                messages = withdrawn.messages
                if withdrawn.changed:
                    iteration -= 1
                    continue

            if response.has_tool_calls:
                # A reply that does something ends the run of empty ones, and a
                # cut answer the model went on to act on is no longer the start of
                # the one it gives after the tools, which starts with no
                # continuation of its own. It is what this step said beside its
                # call, which the reader saw, so the call's row keeps it, as it came:
                # joined, it is what one uncut call would have said.
                said_beside = (
                    ("".join(recovery.parts) + (response.content or "")) if recovery.parts else response.content
                )
                recovery.empty_streak.clear()
                recovery.parts.clear()
                carried_gate = None
                cut_scaffold_mark = None
                recovery.step_asks.clear()
                if hook_ctx is not None:
                    hook_ctx.messages = messages
                    hook_ctx.response = response
                    decision = await self.hooks.before_execute_tools(hook_ctx)
                    if _hook_rollback(decision):
                        if draft is not None:
                            draft.discard()
                        continue
                    _land_hook_note(decision)
                    if decision.short_circuit_result is not None:
                        # The tool-call response is dropped entirely: persisting
                        # an assistant message whose tool_calls never executed
                        # leaves dangling calls that strict providers reject.
                        final_content = str(decision.short_circuit_result)
                        replacement = decision.short_circuit_result
                        if draft is not None:
                            # The preamble was held, so the reader is given the reply
                            # the turn keeps in its place, as the record is.
                            if isinstance(replacement, str):
                                draft.restate(replacement, as_written=True)
                            await draft.release()
                            if silence_gate is not None:
                                await silence_gate.release()
                        elif isinstance(replacement, str) and downstream is not None:
                            # Nothing held it: the preamble has streamed, and a streamed
                            # turn sends no closing text, so the reply follows it.
                            await downstream(("\n\n" if (said_beside or "").strip() else "") + replacement)
                        messages = self.context.add_assistant_message(messages, final_content)
                        _stamp_context_used(messages, response, measured_parts)
                        break
                # The loop redirect is owed per step, like the asks above: a step
                # that acted gets its own note when its next thought loops. The
                # reset waits for the hook so a rolled-back proposal keeps it spent.
                recovery.redirects = 0
                if draft is not None:
                    await draft.release()
                    if silence_gate is not None:
                        await silence_gate.release()
                # Blocking a call is handled where the call is: the
                # branch below refuses it and cancels the siblings the
                # model wrote beside it. The only answer that has to
                # leave that branch is the one about the turn, and this
                # is it. Every refusal asks for ABORT_TURN today; the
                # point of naming it separately is that the one which
                # should not can say so without touching this loop.
                continuation = Continuation.CONTINUE
                abort_reason = ""
                if on_progress:
                    thought = self._strip_think(response.content)
                    if thought:
                        await on_progress(thought)
                    await on_progress(self._tool_hint(response.tool_calls), tool_hint=True)

                # Images this transport cannot carry inside a tool result.
                # Collected across the whole batch and attached once *after* the
                # last tool result: a user message sitting between two tool
                # results leaves an assistant tool_call unanswered at the point
                # the API validates the sequence. Measured on gpt-4o, 2026-07-31,
                # two tool calls with the picture from the first:
                #   tool(c1), user, tool(c2) -> 400 "An assistant message with
                #     'tool_calls' must be followed by tool messages responding
                #     to each 'tool_call_id'"
                #   tool(c1), tool(c2), user -> 200, and the model named the
                #     image's colour
                # Anthropic accepts both, so this only bites on Chat Completions
                # -- which is the only transport that takes this path at all.
                pending_images: list[dict[str, Any]] = []
                pending_sources: list[dict[str, Any]] = []
                tool_call_dicts = [openai_tool_call(tc) for tc in response.tool_calls]
                messages = self.context.add_assistant_message(
                    messages,
                    said_beside,
                    tool_call_dicts,
                    reasoning_content=response.reasoning_content,
                    thinking_blocks=response.thinking_blocks,
                )
                _stamp_reasoning_ms(messages, response)
                _stamp_context_used(messages, response, measured_parts)
                # The call is on disk before it runs: a kill during the tool
                # leaves a call readers can repair, not a step nobody can see.
                if on_step is not None:
                    on_step()

                for tool_call_index, tool_call in enumerate(response.tool_calls):
                    report_requested = report is not None and report.requested.is_set()
                    phase_ended = phase_end is not None and monotonic() >= phase_end
                    if report_requested or phase_ended:
                        for skipped in response.tool_calls[tool_call_index:]:
                            reason = (
                                "Skipped because the host requested a final reply."
                                if report_requested
                                else "Skipped because the deadline for this phase was reached."
                            )
                            messages = self.context.add_tool_result(messages, skipped.id, skipped.name, reason)
                            if messages:
                                messages[-1][_TOOL_OK_KEY] = False
                        if report_requested:
                            stopped_by = "report_now"
                        break
                    tools_used.append(tool_call.name)
                    args_str = json.dumps(tool_call.arguments, ensure_ascii=False)
                    logger.info("Tool call: {}({})", tool_call.name, args_str[:200])
                    # Skip the message tool: turn.py emits its tool.complete; a
                    # second emit here would double it.
                    emit_tool_event = on_tool_event is not None and tool_call.name != "message"
                    call_args = tool_call.arguments if isinstance(tool_call.arguments, dict) else {}
                    producing_tool = self.tools.get(tool_call.name)
                    owner_of = getattr(producing_tool, "metadata_owner", None)
                    with await self.tools.refresh_live_config():
                        is_blocking = (
                            self.tools.is_blocking(tool_call.name, tool_call.arguments) if emit_tool_event else False
                        )
                        produced = owner_of(call_args) if owner_of is not None else None
                    if emit_tool_event:
                        _tool = self.tools.get(tool_call.name)
                        await on_tool_event(
                            "start",
                            {
                                "tool_call_id": tool_call.id,
                                "name": tool_call.name,
                                "arguments": tool_call.arguments,
                                "blocking": is_blocking,
                                # Tool-authored call label; None -> UI derives one.
                                "display": _display_label(_tool, tool_call.arguments),
                            },
                        )
                    # A tool whose output also reaches the UI on a side channel
                    # (exec's inline diff, run_subagent_dag's progress events)
                    # needs this call's id to correlate with the row the UI drew.
                    if (setter := getattr(self.tools.get(tool_call.name), "set_tool_call_id", None)) is not None:
                        setter(tool_call.id)
                    set_current_tool_call_id(tool_call.id)
                    tool_t0 = time.monotonic()
                    tool_called_at = self._now_fn().isoformat()
                    tracker = self.strategies.get("usage_tracker")
                    if tracker is not None:
                        await tracker.record_tool_call(tool_call.name, tool_call.id)
                    preempted = ""
                    produced_name = produced.name if produced is not None else tool_call.name
                    if produced_name == "ask_user":
                        from raven.agent.subagent import watch_work as _ww

                        forward = getattr(producing_tool, "forwarded_params", None)
                        params = forward(call_args) if forward is not None else call_args
                        preempted = _ww.preempt_owner_ask(watch_state, params)
                    # Not asked of a preempted call: the branch below wins, so
                    # the refusal would be spent on something the model never sees.
                    stalled_verdict, stalled_answer = (
                        (NoProgressAction.RUN, "")
                        if preempted
                        else no_progress.check(tool_call.name, tool_call.arguments)
                    )
                    if preempted:
                        # The owner registered this answer so they would not be
                        # asked for it; the question never reaches them, and the
                        # reply arrives where the model expected the owner's.
                        result = "This question was not sent to the owner."
                        watch_note = preempted
                        duration_ms = int((time.monotonic() - tool_t0) * 1000)
                    elif stalled_verdict is not NoProgressAction.RUN:
                        # The call is established: it has already answered the
                        # same thing often enough that running it again is known
                        # not to change the answer. Answered rather than run, so
                        # what the model reads is an error it has to deal with
                        # instead of the success the nudge was appended to.
                        # A result is still appended for it either way -- an
                        # advertised tool_call id with no result is a 400 from
                        # every strict provider, including on the way out.
                        result = stalled_answer
                        watch_note = ""
                        duration_ms = int((time.monotonic() - tool_t0) * 1000)
                        if stalled_verdict is NoProgressAction.END_TURN:
                            stalled_tool = tool_call.name
                    else:
                        from raven.agent.subagent.delegate import current_delegate

                        table_before = current_delegate()
                        tool_timeout = (
                            asyncio.timeout(max(0.0, phase_end - monotonic())) if phase_end is not None else None
                        )
                        try:
                            async with tool_timeout or contextlib.nullcontext():
                                with await self.tools.refresh_live_config():
                                    result = await self.tools.execute(
                                        tool_call.name, tool_call.arguments, run_meta=tool_call.run_meta
                                    )
                        except TimeoutError:
                            if tool_timeout is None or not tool_timeout.expired():
                                raise
                            result = "Error: the tool was stopped at the deadline for this phase."
                        duration_ms = int((time.monotonic() - tool_t0) * 1000)
                        # The result itself is left alone: the note is the
                        # system's own line and is placed by add_tool_result AFTER
                        # the untrusted fence closes, so the model reads it as this
                        # system speaking rather than as data it must not obey.
                        # The judgement can be a model call of its own; bounded by the
                        # phase like the tool above, so it cannot carry the turn past
                        # the deadline that is meant to leave room to checkpoint.
                        note_timeout = (
                            asyncio.timeout(max(0.0, phase_end - monotonic())) if phase_end is not None else None
                        )
                        try:
                            async with note_timeout or contextlib.nullcontext():
                                watch_note = await self._note_watch_work(
                                    watch_state,
                                    tool_call.name,
                                    tool_call.arguments,
                                    _scrubbed_result(
                                        tool_call.arguments,
                                        str(result),
                                        agent_output=getattr(result, "agent_output", False),
                                    ),
                                    watch_request,
                                    reasoning_effort=turn_effort,
                                )
                        except TimeoutError:
                            if note_timeout is None or not note_timeout.expired():
                                raise
                            logger.warning(
                                "watch-work judgement stopped at its phase deadline; the turn goes on unjudged"
                            )
                            watch_note = ""
                        # A call that bound a Worker Table (load_playbook) moved the
                        # dispatch enums under an identity assembled before it.
                        with await self.tools.refresh_live_config():
                            from raven.context_engine.segments import render

                            if (table := current_delegate()) and table is not table_before:
                                dispatch_tools = render.live_dispatch_tools(self.tools.get_definitions)
                                watch_note += render.worker_table_note(dispatch_tools)
                            # Read off the tool the call reached, as take_metadata is: through
                            # tool_call, the only route to a run_subagent_dag the fold hides,
                            # a dispatch's receipt comes back under tool_call's name.
                            called = self.tools.get(tool_call.name)
                            reached = called.metadata_owner(tool_call.arguments or {}) if called is not None else None
                            if reached is not None and reached.name in render.DISPATCH_TOOLS:
                                channel = (session_key or "").partition(":")[0]
                                watch_note += render.reply_rules_note(
                                    board_shown=render.board_on_page(self._task_board_config.enabled, channel, surface)
                                )
                            if work_note_due and reached is not None:
                                forward_to = getattr(called, "forwarded_params", None)
                                reached_args = forward_to(call_args) if forward_to is not None else call_args
                                # Classified first: the dispatch paths are read off the whole tool
                                # list, too much to rebuild for a call that does no work. The first
                                # work call settles it: the paths do not change within the run, so
                                # a call that earned no note is followed by none that would.
                                if render.is_work_call(reached.name, reached_args):
                                    work_note_due = False
                                    dispatch_tools = render.live_dispatch_tools(self.tools.get_definitions)
                                    watch_note += render.work_tool_note(
                                        reached.name,
                                        reached_args,
                                        dispatch_tools,
                                    )
                    # The registry already unwrapped any ToolResult: `result` is
                    # the model-facing text, with the optional display string
                    # riding along on it (ToolOutput). The model always gets the
                    # model text; the UI preview prefers the display string.
                    agent_output = getattr(result, "agent_output", False)
                    model_text = _scrubbed_result(tool_call.arguments, str(result), agent_output=agent_output)
                    display_text = getattr(result, "display_text", None)
                    display_src = (
                        _scrubbed_result(tool_call.arguments, display_text, agent_output=agent_output)
                        if display_text
                        else model_text
                    )
                    # The log stays one line; the UI event keeps newlines so a
                    # tool that reports several items (e.g. ask_user's
                    # question -> answer pairs) renders one row each.
                    #
                    # 200 was a row's worth, and the row is not where this ends
                    # up: the detail card shows the same string, where 200 chars
                    # cut an ordinary error message mid-sentence and left the
                    # reader to guess the rest. The cap is what a card can show
                    # without becoming a file viewer, not what a row can.
                    preview = display_src[:_TOOL_PREVIEW_MAX_CHARS]
                    logger.bind(agent_output=agent_output).info(
                        "Tool result: {} duration={}ms result={}",
                        tool_call.name,
                        duration_ms,
                        preview.replace("\n", " ")[:200],
                    )
                    with await self.tools.refresh_live_config():
                        tool_metadata = self.tools.take_metadata(tool_call.name, tool_call.arguments)
                        # The result belongs to the tool that produced it: through
                        # tool_call the model names a target, and the window reads
                        # this name to tell a skill's bytes from the talk that read
                        # them.
                        arguments = tool_call.arguments if isinstance(tool_call.arguments, dict) else {}
                        producing = self.tools.get(tool_call.name)
                        owner = producing.metadata_owner(arguments) if producing is not None else None
                    result_name = owner.name if owner is not None else tool_call.name
                    if produced_name == "ask_user" and tool_metadata:
                        tool_metadata = {**tool_metadata, "ask_user_preview": preview}
                    if agent_output:
                        # Overwritten, not merged: the key is derived from the
                        # result's own provenance and the spec it ran under, and
                        # a tool answering its own ``take_metadata`` with a
                        # different value is answering about the payload it
                        # hands the UI, not about whose words the result holds.
                        # Merging would let a tool's own dict unscrub the
                        # preview; the derivation stays the only writer.
                        tool_metadata = {**(tool_metadata or {}), "agent_output": True}
                    elif isinstance(tool_metadata, dict) and "agent_output" in tool_metadata:
                        tool_metadata = {key: value for key, value in tool_metadata.items() if key != "agent_output"}
                    # What the tool saw go, plus what this turn wrote and can no
                    # longer find. Settled before this call's own write is noted,
                    # so the file it just wrote is not stat'ed to say it exists.
                    tool_removed = removal_watch.settle(getattr(result, "removed", ()))
                    removal_watch.note_write(getattr(result, "file_change", None))
                    tool_written = _file_written_payload(getattr(result, "written", ()))
                    if emit_tool_event:
                        await on_tool_event(
                            "complete",
                            {
                                "tool_call_id": tool_call.id,
                                "result_preview": preview,
                                "truncated": len(display_src) > _TOOL_PREVIEW_MAX_CHARS,
                                "metadata": tool_metadata,
                                # The tool's own verdict, with the registry's
                                # failure text kept as the backstop for a result
                                # that carried none. See ToolEvent.ok.
                                "ok": not call_failed(result),
                                # The one hop the diff has to make by hand: the
                                # registry attaches it to the result, and only
                                # this event reaches a UI.
                                "diff": getattr(result, "diff", None),
                                # Alongside it, for a surface that renders the
                                # change itself rather than a unified diff of it.
                                "file_change": _file_change_payload(getattr(result, "file_change", None)),
                                # The deletions, which no tool reports as its
                                # result: a command's own watch plus the turn's.
                                "file_removed": _file_removed_payload(tool_removed),
                                # And what a command wrote, which its output never
                                # names: the tool reads it off the directory.
                                "file_written": tool_written,
                            },
                        )
                    result_blocks = _scrubbed_blocks(
                        tool_call.arguments, getattr(result, "blocks", None), agent_output=agent_output
                    )
                    model_text, blocks, attach_blocks = self._route_result_images(
                        model_text, result_blocks, call_model or active_model
                    )
                    # Provenance for the pictures, taken here where the tool, the
                    # round and the captions are all still in one place. The
                    # window reads it back when it withdraws them.
                    sources = image_sources(tool_call.name, result_blocks or [], iteration) if result_blocks else []
                    provenance = {"agent_output": True} if agent_output else {}
                    if blocks:
                        messages = self.context.add_tool_result(
                            messages,
                            tool_call.id,
                            result_name,
                            model_text,
                            blocks,
                            trusted_note=watch_note,
                            **provenance,
                        )
                        if sources:
                            messages[-1][IMAGE_SOURCES_KEY] = sources
                    else:
                        # Keep the long-standing 4-arg call for text results so no
                        # existing caller or test double sees a signature change.
                        messages = self.context.add_tool_result(
                            messages, tool_call.id, result_name, model_text, trusted_note=watch_note, **provenance
                        )
                        if attach_blocks and messages:
                            mark = attached_notice_mark(messages[-1].get("content"), model_text, len(attach_blocks))
                            if mark is not None:
                                messages[-1][ATTACHED_NOTICE_KEY] = mark
                    if messages:
                        # Dispatch to result, on the entry that answers the call.
                        # The live tool event was its only carrier, so a restored
                        # transcript had to either invent a number or say nothing
                        # about a call that took two minutes.
                        messages[-1][_TOOL_DURATION_MS_KEY] = duration_ms
                        messages[-1]["timestamp"] = tool_called_at
                        messages[-1][_TOOL_OK_KEY] = not call_failed(result)
                        if tool_metadata:
                            messages[-1][_TOOL_METADATA_KEY] = tool_metadata
                    if (tool_diff := getattr(result, "diff", None)) and messages:
                        # Underscore-keyed while the turn is live so no provider
                        # payload grows a field mid-turn; `_save_turn` renames it
                        # to `diff` on the stored entry. Without this the diff
                        # exists only on the live tool event, and a reloaded page
                        # can never number a change it no longer has.
                        messages[-1][_TOOL_DIFF_KEY] = tool_diff
                    if tool_removed and messages:
                        # The same underscore-then-rename convention as the diff
                        # above, and line counts rather than bodies: a removed
                        # file's text is what the live event carries, while what
                        # a reloaded page needs is that the file went and how big
                        # the hole is.
                        messages[-1][_TOOL_FILE_REMOVED_KEY] = [
                            {"path": removal.path, "del": len((removal.before or "").splitlines())}
                            for removal in tool_removed
                        ]
                    if tool_written and messages:
                        # Same underscore-then-rename convention, and here the
                        # stored shape is the live one: what it carries is already
                        # a count and a size rather than a body.
                        messages[-1][_TOOL_FILE_WRITTEN_KEY] = tool_written
                    if attach_blocks:
                        pending_images.extend(attach_blocks)
                        pending_sources.extend(sources)
                    if getattr(result, "blocks_call", False):
                        continuation = getattr(result, "continuation", Continuation.ABORT_TURN)
                        # The blocking tool's own words, kept for the reader: the
                        # canned reply below says an operation stopped but never
                        # which one, so without this the user is told a thing
                        # happened and given no way to find out what.
                        abort_reason = _first_line(model_text)
                        # A single assistant message may contain several parallel
                        # tool calls (for example ``rm`` followed by a Python
                        # fallback). Once policy terminates the action, none of
                        # the siblings may execute. We must nevertheless append
                        # one result for every advertised call id: OpenAI-style
                        # providers reject conversation history containing an
                        # assistant tool call without its matching tool result.
                        for skipped_call in response.tool_calls[tool_call_index + 1 :]:
                            messages = self.context.add_tool_result(
                                messages,
                                skipped_call.id,
                                skipped_call.name,
                                SKIPPED_AFTER_BLOCKED_CALL,
                            )
                            messages[-1]["content"] = cap_tool_result(
                                messages[-1]["content"], self._TOOL_RESULT_MAX_CHARS
                            )
                        break
                    # Track consecutive same-tool deterministic failures
                    # (transient errors excluded — a retry would clear those).
                    if is_hard_tool_failure(model_text):
                        failure_key = (tool_call.name, failure_class(model_text))
                        if failure_key == loop_fail_key:
                            loop_fail_streak += 1
                        else:
                            loop_fail_key, loop_fail_streak = failure_key, 1
                    else:
                        loop_fail_key, loop_fail_streak = None, 0
                    # Counted for every call, failures included: a call failing
                    # identically is stuck too, and the branch above just has an
                    # earlier threshold for that shape. Not for a call the ladder
                    # answered itself, which ran nothing and so answered nothing.
                    # The routed blocks, not the raw ones: what the model receives is
                    # what decides whether this call answered anything new.
                    if stalled_verdict is NoProgressAction.RUN:
                        no_progress.record(tool_call.name, tool_call.arguments, model_text, blocks or attach_blocks)

                if stopped_by == "report_now":
                    break
                if continuation is Continuation.ABORT_TURN:
                    # A normal tool result starts another model iteration. That
                    # is specifically unsafe here: the next plan can translate
                    # the rejected operation into an equivalent interpreter,
                    # script, or tool call. Finish the turn in runtime code and
                    # expose only the non-destructive continuation question.
                    # The model must read this, so it goes into the history as an
                    # assistant message -- but it goes to the CLIENT as a notice.
                    # Pushed down the token stream instead, it arrived as the
                    # model's own prose: glued to whatever the model had just
                    # narrated (nothing separates two segments in one buffer),
                    # dressed in the answer's copy and branch actions, and always
                    # in English no matter what language the turn was in.
                    from raven.spine.events import NoticeKind as _NoticeKind

                    messages = self.context.add_assistant_message(messages, _ABORTED_ACTION_REPLY)
                    if messages:
                        messages[-1][_NOTICE_KEY] = {
                            "kind": _NoticeKind.ACTION_BLOCKED.value,
                            **({"detail": abort_reason} if abort_reason else {}),
                        }
                    final_content = _ABORTED_ACTION_REPLY
                    stopped_by = "action_blocked"
                    if on_notice is not None:
                        # Not staged the way the retry notice is: this notice IS
                        # the turn's answer, so abandoning it on a wedged outlet
                        # queue would end the turn saying nothing at all.
                        await on_notice(_NoticeKind.ACTION_BLOCKED, abort_reason)
                    elif on_token_delta is not None:
                        # A channel with no notice outlet still has to say
                        # something, and silence is the worse failure.
                        await on_token_delta(_ABORTED_ACTION_REPLY)
                    break

                # The no-progress ladder's last step. Placed with the aborted
                # action rather than with the nudges below: no further model
                # call happens, so an appended nudge would be read by nobody and
                # a pending picture would be shown to nobody. The batch this
                # call sat in was allowed to finish first -- every advertised
                # tool_call id therefore has its result, which is what strict
                # providers validate on the way out too.
                if stalled_tool is not None:
                    logger.warning(
                        "`{}` repeated with an identical result past the refusal budget; ending the turn",
                        stalled_tool,
                    )
                    break

                # Failure-loop break: the same tool failed deterministically
                # `threshold` times running → append a change-approach nudge to
                # the last tool result so the model stops repeating a dead call.
                if (
                    loop_fail_streak >= self._LOOP_BREAK_THRESHOLD
                    and loop_nudges < self._LOOP_BREAK_MAX
                    and messages
                    and messages[-1].get("role") == "tool"
                ):
                    loop_nudges += 1
                    messages[-1]["content"] = (
                        str(messages[-1].get("content", ""))
                        + "\n\n"
                        + loop_break_nudge(
                            loop_fail_key[0],
                            loop_fail_streak,
                            loop_fail_key[1],
                            suggest_find_skill=self.tools.offers_by_name("find_skill"),
                        )
                    )
                    loop_fail_streak = 0  # fire once per fresh streak
                # And the other stuck shape: the call works, and keeps saying the
                # same thing. Second, because the failure nudge is the more
                # specific advice and reaches its threshold first. Taken only
                # here, where the tool result it belongs to is still the last
                # message -- the guard holds it armed until then.
                elif messages and messages[-1].get("role") == "tool" and (nudge := no_progress.take_nudge()):
                    messages[-1]["content"] = str(messages[-1].get("content", "")) + "\n\n" + nudge
                # After the nudge above, which needs the last message to still be
                # the tool result it appends to. Also after the blocked-call
                # branch, which ends the turn in runtime code -- there is no
                # further model call to show a picture to, so an aborted action
                # deliberately drops it rather than leaving it dangling.
                if pending_images:
                    messages.append(
                        {
                            "role": "user",
                            "content": pending_images,
                            ATTACHED_IMAGE_KEY: True,
                            IMAGE_SOURCES_KEY: pending_sources,
                        }
                    )
                # Dispatched before prev_had_tool_calls is set: a rollback means
                # this iteration never happened, so the empty-response classifier
                # must see the pre-iteration state on the re-sample.
                if hook_ctx is not None:
                    hook_ctx.messages = messages
                    hook_ctx.response = response
                    decision = await self.hooks.after_iteration(hook_ctx)
                    if _hook_rollback(decision):
                        continue
                    _land_hook_note(decision)
                    if decision.short_circuit_result is not None:
                        final_content = str(decision.short_circuit_result)
                        # The step's words went out before its calls ran, and a streamed
                        # turn sends no closing text: the reply that ends the turn follows
                        # them for the reader, as it follows them in the record.
                        if isinstance(decision.short_circuit_result, str) and downstream is not None:
                            await downstream(("\n\n" if (said_beside or "").strip() else "") + final_content)
                        messages = self.context.add_assistant_message(messages, final_content)
                        break
                prev_had_tool_calls = True
            else:
                # A looped stream leaves its unclosed inline thought in content;
                # that is dropped thought, not a reply to deliver or persist.
                clean = None if looped(response) else self._strip_think(response.content)
                # Don't persist error responses to session history — they can
                # poison the context and cause permanent 400 loops.
                if response.finish_reason == "error":
                    if recovery.parts:
                        # The continuation of a cut answer failed. The reader holds the answer so far, and a
                        # wait or another model would only ask for more of it again, so the turn ends here as
                        # an exhausted continuation does: what streamed, said to be partial, and no failure.
                        logger.warning(
                            "empty-recovery: the continuation of a cut answer failed; ending the turn on the "
                            "{} chars that streamed: {}",
                            sum(len(part) for part in recovery.parts),
                            (clean or "")[:160],
                        )
                        final_content = await _end_on_the_partial(response)
                        break
                    # The provider's ladder is seconds long and has already run. A
                    # gateway serving error pages for a few minutes outlasts it, and
                    # ending the turn here threw away an hour of work on a 40-second
                    # outage. So a retryable failure waits out a longer ladder before
                    # the turn is given up -- the messages are untouched (nothing was
                    # appended for the failed call), so asking again is the same ask.
                    verdict = response.error_classification
                    if verdict is None and (classify := getattr(self.provider, "classify_error", None)) is not None:
                        verdict = classify(content=clean or None)
                    # A streamed call whose error came back as a response goes to the
                    # next fallback model before the turn waits. That is every failure
                    # that arrives without an exception; a raised one a caller recovers
                    # from itself, such as a stall or a ``strip_images`` verdict; and a
                    # raised one that produced nothing and whose verdict says another
                    # model may answer -- ``stream_llm_call`` hands that one back rather
                    # than spending its reconnect ladder on the model that just failed.
                    # A raised error that produced output, or that no other model can
                    # answer, never reaches here: the stream runs its ladder itself
                    # (``retry_delays``) and the error fails the turn. A plain call walks
                    # ``[model, *fallbacks]`` inside the provider's own retry layer, and
                    # has already been through it by the time it comes back an error.
                    if streamed_call and fallbacks_left and verdict is not None and verdict.should_fallback:
                        previous = await _switch_to_next_model()
                        logger.warning(
                            "LLM error [{}] on {}; trying fallback model {}: {}",
                            verdict.category,
                            previous,
                            active_model,
                            (clean or "")[:160],
                        )
                        iteration -= 1  # the failed call did no work; don't bill it
                        continue
                    ladder = self._recovery_limits.llm_error_retry_delays
                    if verdict is not None and verdict.retryable and error_waits < len(ladder):
                        delay = ladder[error_waits]
                        error_waits += 1
                        logger.warning(
                            "LLM error [{}] outlasted the provider's retries; asking again in {:.0f}s (wait {}/{}): {}",
                            verdict.category,
                            delay,
                            error_waits,
                            len(ladder),
                            (clean or "")[:160],
                        )
                        await _announce_wait(verdict.category)
                        iteration -= 1  # the failed call did no work; don't bill it
                        await asyncio.sleep(delay)
                        continue
                    logger.error("LLM returned error: {}", (clean or "")[:200])
                    final_content = clean or "Sorry, I encountered an error calling the AI model."
                    status = "error"
                    failure = _llm_failure_category(verdict)
                    error_detail = _llm_failure_detail(clean, verdict)
                    error_full = response_failure_text(clean, response.call_record)
                    _stamp_context_used_on_kept(messages, response, measured_parts)
                    break

                if recovery.parts:
                    # A cut answer that, joined to what continued it, says nothing but a thought is
                    # the reply an uncut stream would have given: it is read as that one -- the
                    # thinking-only moves, then the failure -- rather than as an answer with no text.
                    so_far = "".join(recovery.parts)
                    tail = "" if looped(response) else (response.content or "")
                    joins = leaves_think_block_open(so_far) or clean
                    whole = (so_far + tail) if joins else so_far
                    if not self._strip_think(whole):
                        response = replace(response, content=whole)
                        clean = None
                        recovery.parts.clear()
                        carried_gate = None
                        cut_scaffold_mark = None

                if not (clean or "").strip():
                    _stamp_context_used_on_kept(messages, response, measured_parts)

                # Empty-response recovery. A reply with no tool call is read for
                # what it is (``reply_kind``) and ``decide`` names the move; an
                # empty assistant turn would otherwise end here as a turn with no
                # answer, which fails. Synthetic scaffolding is marked
                # ``_recovery_synthetic`` and stripped before persistence /
                # extraction so it can't poison future context.
                limits = self._recovery_limits
                kind = reply_kind(
                    response,
                    clean,
                    origin=origin,
                    prev_had_tool_calls=prev_had_tool_calls,
                    streamed=streamed_call,
                    reply_awaited=reply_awaited,
                    silence_taught=silence_taught,
                )
                if kind in (ReplyKind.EMPTY, ReplyKind.POST_TOOL_EMPTY):
                    recovery.empty_streak.append(EmptyAttempt.of(response, call_model))
                else:
                    recovery.empty_streak.clear()
                # Asked of the provider for the model this call went to: a
                # prefill-refusing vendor (Anthropic with thinking on) must never
                # be handed a request ending on an assistant message.
                supports_prefill = getattr(self.provider, "supports_assistant_prefill", None)
                resends_allowed = resend_budget(response, limits)
                # Asked of the provider, not of the ladder: two labels can be one
                # request. ``reasoning_wire_keys`` says what a rung would actually
                # send, so a rung the wire cannot tell apart from the one that
                # just came back thinking is skipped instead of paid for again.
                next_rung = (
                    next_step_down(
                        step_down_effort or call_reasoning_effort,
                        _reasoning_wire_keys(self.provider, call_model),
                        used=recovery.rungs_used,
                    )
                    if kind is ReplyKind.THINKING_ONLY
                    else None
                )
                action = decide(
                    kind,
                    recovery,
                    limits,
                    prefill_supported=supports_prefill is None or supports_prefill(call_model),
                    thinking_to_refeed=has_thinking_to_refeed(response),
                    next_rung=next_rung,
                    fallback_left=bool(fallbacks_left),
                    resend_budget=resends_allowed,
                    looping=looped(response),
                )
                answered_by_tool = False
                if action in _GIVEN_UP_ONCE_ANSWERED:
                    turn_rows = turn_log.messages() if turn_log is not None else messages
                    answered_by_tool = self._answered_by_tool(turn_rows[turn_start_idx:])
                if answered_by_tool:
                    # The reader already has the answer, sent or delivered by a tool. A
                    # reply the instant moves (prefill, nudge, continuation) did not
                    # mend is not worth a backed-off re-ask of the same step, a model
                    # switch, or a verdict on a turn that answered: it ends answered,
                    # with no text of its own, as it did before recovery could tell
                    # the difference.
                    logger.info(
                        "empty-recovery: a tool already answered this turn; ending it on a {} reply instead of {}",
                        kind.name,
                        action.name,
                    )
                    action = RecoveryAction.COMPLETE
                if action in _ASKS_AGAIN:
                    recovery.step_asks[kind] += 1
                if action is RecoveryAction.REDIRECT:
                    recovery.redirects += 1
                    logger.warning(
                        "empty-recovery: reasoning went in circles; dropping it and asking for the next step {}/{}",
                        recovery.redirects,
                        MAX_LOOP_REDIRECTS,
                    )
                    # The looping thought is not carried: re-fed, it is continued. The
                    # (empty) assistant keeps the note from following a tool result.
                    _drop_trailing_prefills(messages)
                    messages = self.context.add_assistant_message(messages, "(empty)")
                    messages[-1]["_recovery_synthetic"] = True
                    messages.append({"role": "user", "content": LOOP_REDIRECT_NOTE, "_recovery_synthetic": True})
                    prev_had_tool_calls = False
                    await _announce_wait("thinking_only")
                    iteration -= 1
                    continue
                if action is RecoveryAction.PREFILL:
                    recovery.prefills += 1
                    logger.warning(
                        "empty-recovery: thinking-only prefill {}/{}",
                        recovery.prefills,
                        limits.thinking_prefill_max_retries,
                    )
                    # Re-feed the model its own reasoning (not stripped) so it
                    # continues into the body. Marked synthetic → dropped before
                    # persistence/extraction; the reasoning fields are stripped
                    # from the wire request by the provider's key allowlist.
                    messages = self.context.add_assistant_message(
                        messages,
                        response.content,
                        reasoning_content=response.reasoning_content,
                        thinking_blocks=response.thinking_blocks,
                    )
                    messages[-1]["_recovery_synthetic"] = True
                    prev_had_tool_calls = False
                    # Reasoning that ended on the ceiling was cut mid-thought, so
                    # the continuation opens on the rest of that thought.
                    cut_continuation = response.finish_reason == "length"
                    continue
                if action is RecoveryAction.NUDGE:
                    recovery.nudges += 1
                    logger.warning("empty-recovery: post-tool empty nudge")
                    # The (empty) assistant must sit between the tool result and
                    # the nudge — a bare tool→user sequence is a 400 on most APIs.
                    messages = self.context.add_assistant_message(messages, "(empty)")
                    messages[-1]["_recovery_synthetic"] = True
                    messages.append({"role": "user", "content": POST_TOOL_NUDGE, "_recovery_synthetic": True})
                    prev_had_tool_calls = False
                    continue
                if action is RecoveryAction.RETRY:
                    # Nothing in a plain empty reply says what to change, and each
                    # guess made here once -- a lower effort, down to a `minimal`
                    # that Codex refuses with a 400 -- was a request some provider
                    # rejected or repeated at full price. The request goes back as
                    # it was, after a wait: a backend that answered nothing is
                    # given a moment, and this is not a fresh step, so no
                    # iteration is billed.
                    recovery.resends += 1
                    delay = empty_retry_delay(recovery.resends)
                    logger.warning(
                        "empty-recovery: resending the request unchanged {}/{} in {:.1f}s",
                        recovery.resends,
                        resends_allowed,
                        delay,
                    )
                    pending_gen_overrides = call_overrides
                    if streamed_call and kind is ReplyKind.EMPTY and not unstreamed_spent:
                        unstreamed_next = unstreamed_spent = True
                    await _announce_wait("empty_reply")
                    iteration -= 1
                    await asyncio.sleep(delay)
                    continue
                if action is RecoveryAction.STEP_DOWN:
                    # A thinking-only reply is a call whose thinking spent the output
                    # ceiling before the answer began (measured: five in a row, each
                    # cut at exactly the ceiling), so the request that has to change
                    # is the one saying how much of it thinking may take. The descent
                    # rides the loop's per-call override lane (``pending_gen_overrides``,
                    # which a hook rollback uses to re-sample one call) and is spent on
                    # this re-ask only -- a call that answers leaves the turn's own
                    # effort standing. Each rung is asked for once.
                    recovery.rungs_used.add(next_rung)
                    step_down_effort = next_rung
                    delay = empty_retry_delay(len(recovery.rungs_used))
                    logger.warning(
                        "empty-recovery: thinking-only reply, asking again at reasoning_effort {} (was {}) in {:.1f}s",
                        next_rung,
                        call_reasoning_effort or "unstated",
                        delay,
                    )
                    # The prefills were the continuation of a thought that is being
                    # given up: left in, the request would end on an assistant
                    # message, which a prefill-refusing provider rejects.
                    _drop_trailing_prefills(messages)
                    pending_gen_overrides = {"reasoning_effort": next_rung}
                    await _announce_wait("thinking_only")
                    iteration -= 1
                    await asyncio.sleep(delay)
                    continue
                if action is RecoveryAction.FALLBACK:
                    # The same step asked again, of the next model, so no iteration is billed.
                    previous = await _switch_to_next_model()
                    # A refusal is switched on once: the next model's own refusal is
                    # the upstream's verdict again, and ends the turn.
                    recovery.refusal_fell_back = recovery.refusal_fell_back or kind is ReplyKind.REFUSAL
                    logger.warning(
                        "empty-recovery: {} reply on {}; trying fallback model {}", kind.name, previous, active_model
                    )
                    iteration -= 1
                    continue
                if action is RecoveryAction.CONTINUE and kind is ReplyKind.NETWORK_CUT:
                    # The stream broke mid-answer. What arrived is kept and the model
                    # is asked to go on from it. Kept as it came, think tags and the
                    # space at the cut included: a cut can split a think block or two
                    # words, and the reply is read once, whole.
                    recovery.continuations += 1
                    recovery.parts.append(response.content or "")
                    logger.warning(
                        "empty-recovery: stream cut mid-answer after {} chars; continuation {}/{}",
                        len(clean or ""),
                        recovery.continuations,
                        MAX_CONTINUATIONS,
                    )
                    # What streamed is the answer so far, and a reader whose deltas
                    # were held back for a hook is shown it before the rest follows --
                    # unless it may still be a marker: the silence gate keeps holding it,
                    # and the continuation's deltas join it there, until the reply the
                    # turn ends on is read.
                    if draft is not None:
                        await draft.release()
                    if silence_gate is not None:
                        silence_gate.carry()
                        carried_gate = silence_gate
                    messages = self.context.add_assistant_message(messages, clean)
                    messages[-1]["_recovery_synthetic"] = True
                    if cut_scaffold_mark is None:
                        cut_scaffold_mark = uuid4().hex
                        messages[-1][_CUT_SCAFFOLD_KEY] = cut_scaffold_mark
                    messages.append({"role": "user", "content": NETWORK_CUT_CONTINUATION, "_recovery_synthetic": True})
                    prev_had_tool_calls = False
                    merge_episode = True
                    continue
                if action is RecoveryAction.CONTINUE and kind is ReplyKind.TRUNCATED:
                    if response.truncation_reason == "context_window":
                        shrunk = await _shrink(
                            WindowPressure.OVERFLOW,
                            call_model or active_model,
                            refused_output_limit=response.max_tokens,
                        )
                        messages = shrunk.messages
                        if shrunk.changed:
                            recovery.continuations += 1
                            logger.warning(
                                "empty-recovery: reply cut at the context window with nothing in it; "
                                "shrank context and continuing ({}/{})",
                                recovery.continuations,
                                MAX_CONTINUATIONS,
                            )
                            messages = self.context.add_assistant_message(messages, "(empty)")
                            messages[-1]["_recovery_synthetic"] = True
                            messages.append(
                                {"role": "user", "content": CONTEXT_WINDOW_CONTINUATION, "_recovery_synthetic": True}
                            )
                            prev_had_tool_calls = False
                            continue
                        logger.error(
                            "empty-recovery: reply cut at the context window and context could not be shrunk; "
                            "ending the turn as an error"
                        )
                        error_full = _recovery_failure_text(kind, response, clean, recovery)
                        error_detail = bound_failure_text(error_full)
                        no_output = False
                        final_content = error_detail
                        status = "error"
                        failure = kind.name.lower()
                        break
                    # The provider can omit usage when it truncates a reply. Even
                    # then the recovery has to change the limit on the next call.
                    recovery.continuations += 1
                    if recovery.max_tokens_base is None:
                        recovery.max_tokens_base = output_limit_retry_base(response)
                    retry_limit = recovery.max_tokens_base * 2**recovery.continuations
                    pending_gen_overrides = output_limit_overrides = {"max_tokens": retry_limit}
                    logger.warning(
                        "empty-recovery: reply cut at the output ceiling with nothing in it; continuation {}/{} (max_tokens {})",
                        recovery.continuations,
                        MAX_CONTINUATIONS,
                        retry_limit,
                    )
                    # Same assistant-then-user shape as the nudge, for the same reason.
                    messages = self.context.add_assistant_message(messages, "(empty)")
                    messages[-1]["_recovery_synthetic"] = True
                    messages.append({"role": "user", "content": OUTPUT_LIMIT_CONTINUATION, "_recovery_synthetic": True})
                    prev_had_tool_calls = False
                    continue
                if action is RecoveryAction.FAIL:
                    # Same shape as the provider-error exit above, because it is
                    # the same kind of outcome: the turn produced nothing and the
                    # caller has to be able to act on that. What it buys is the
                    # label every surface puts on the turn -- the web page, the
                    # terminal, ``raven agent -p``'s exit code and a channel's
                    # reply -- plus the marker filed in the session and the
                    # failure a cron record and a trajectory reader keep. It is
                    # not about ACP's stop reason: that answers ``end_turn`` with
                    # the failure as text for every failed turn by design.
                    # The words are per kind, because the reader who has to
                    # decide what to do next is a person or a judging model, and
                    # neither can see this log line.
                    logger.error(
                        "empty-recovery: {} reply after {} prefill(s), {} nudge(s), {} resend(s), "
                        "{} continuation(s); ending the turn as an error",
                        kind.name,
                        recovery.prefills,
                        recovery.nudges,
                        recovery.resends,
                        recovery.continuations,
                    )
                    error_full = _recovery_failure_text(kind, response, clean, recovery)
                    error_detail = bound_failure_text(error_full)
                    no_output = kind in (ReplyKind.EMPTY, ReplyKind.POST_TOOL_EMPTY)
                    # Kept as the returned content too. Nothing delivers it: the caller fails
                    # the turn on ``error``, and a turn the message tool had answered never
                    # reaches this branch.
                    final_content = error_detail
                    status = "error"
                    failure = kind.name.lower()
                    break

                # A continuation that came back a marker on its own has nothing to add.
                own_marker = action is RecoveryAction.SILENT
                if recovery.parts:
                    # The answer is what streamed across every call, joined, read as a reply with
                    # no cut is: closed think blocks out of the whole, since a cut can split one,
                    # and one never closed left in as text. A
                    # continuation inside a block the cut left open is read only that way, as the
                    # rest of a thought and not a reply of its own. Otherwise one that came back
                    # empty, as think-tag debris or as a marker leaves the partial as it was.
                    so_far = "".join(recovery.parts)
                    in_a_thought = leaves_think_block_open(so_far)
                    own_marker = own_marker and not in_a_thought
                    adds = (
                        (response.content or "")
                        if not looped(response) and (in_a_thought or clean) and not own_marker
                        else ""
                    )
                    clean = self._strip_think(so_far + adds) or ""
                # The reply the turn ends on is read for silence once it is whole: a cut is
                # continued rather than judged on its fragment, so after one -- or when one can
                # no longer be continued -- the joined text is what may be the marker.
                if recovery.parts or kind is ReplyKind.NETWORK_CUT:
                    ends_silent = not reply_awaited and is_silence(clean, origin, taught=silence_taught)
                    if own_marker and not ends_silent and not reply_awaited:
                        # Dropping a continuation that is only the marker rests on the reader already
                        # holding what streamed, which a turn holding its whole call never showed. So
                        # the marker is read with what came before it, on its own line, as the same
                        # reply uncut would be; only the loose rule can find it there.
                        with_marker = clean + "\n" + (response.content or "").strip()
                        if is_silence(with_marker, origin, taught=silence_taught):
                            clean, ends_silent = with_marker, True
                else:
                    ends_silent = action is RecoveryAction.SILENT
                dropped_marker = own_marker and not ends_silent

                # Before the text is persisted, so a short-circuit replaces it
                # without leaving the replaced draft in history and a rollback
                # discards-and-re-samples it. The stream is held to match: a
                # rollback pops history, and only the draft gate can keep the
                # reader from having seen what history no longer has. The hooks
                # read the reply the turn keeps: after a continuation, the whole
                # answer rather than the last call's fragment of it.
                if hook_ctx is not None:
                    hook_ctx.messages = messages
                    hook_ctx.response = replace(response, content=clean) if recovery.parts else response
                    decision = await self.hooks.after_iteration(hook_ctx)
                    if _hook_rollback(decision):
                        if draft is not None:
                            draft.discard()
                        # The hook rejected the joined answer: drop the recovery state
                        # and the cut scaffolding, or the re-sample would join the
                        # rejected draft back in. Bytes already sent to the stream
                        # cannot be recalled.
                        recovery.parts.clear()
                        carried_gate = None
                        if cut_scaffold_mark is not None:
                            # By the row's mark, not its identity: a pass that
                            # rewrote the row as a dict copy keeps the mark, and
                            # the rejected prefix has to go with it either way.
                            at = next(
                                (i for i, m in enumerate(messages) if m.get(_CUT_SCAFFOLD_KEY) == cut_scaffold_mark),
                                None,
                            )
                            if at is not None and at < iter_msg_base:
                                # Stop at the iteration base: the rollback's injected
                                # messages were just appended there and must be kept.
                                # A mid-turn arrival is a real user message recorded
                                # inside the range: only the recovery scaffolding
                                # comes out, as persistence would drop it.
                                stale = [m for m in messages[at:iter_msg_base] if m.get("_recovery_synthetic")]
                                if stale:
                                    log.drop_rows(stale)
                                    gone = {id(m) for m in stale}
                                    messages[at:iter_msg_base] = [
                                        m for m in messages[at:iter_msg_base] if id(m) not in gone
                                    ]
                            cut_scaffold_mark = None
                        continue
                    if draft is not None:
                        # A reply a hook replaced reaches the reader as replaced: a streamed
                        # turn sends no closing text, so what is held is all the reader gets.
                        if isinstance(decision.short_circuit_result, str):
                            draft.restate(decision.short_circuit_result, as_written=True)
                        await draft.release()
                    await _settle_silence(silence_gate, silent=ends_silent, dropped_marker=dropped_marker)
                    _land_hook_note(decision)
                    if decision.short_circuit_result is not None:
                        final_content = str(decision.short_circuit_result)
                        messages = self.context.add_assistant_message(messages, final_content)
                        _stamp_context_used(messages, response, measured_parts)
                        break
                else:
                    await _settle_silence(silence_gate, silent=ends_silent, dropped_marker=dropped_marker)

                if kind is ReplyKind.NETWORK_CUT and action is RecoveryAction.COMPLETE and not ends_silent:
                    # Cut, and nothing will ask the model to go on: the continuations are
                    # spent, or recovery is switched off, which is the same with none made.
                    # The reader gets what there is, and the note says it is not the whole
                    # of it. Pushed after the hooks above, so a rolled-back reply never
                    # carries it.
                    note = "\n\n" + PARTIAL_STREAM_NOTE
                    clean += note
                    status = "interrupted"
                    sink = draft or on_token_delta
                    if sink is not None:
                        await sink(note)
                messages = self.context.add_assistant_message(
                    messages,
                    clean,
                    reasoning_content=response.reasoning_content,
                    thinking_blocks=response.thinking_blocks,
                )
                _stamp_reasoning_ms(messages, response)
                _stamp_context_used(messages, response, measured_parts)
                # Kept in the history, as the row it is, and filed as a marker so a
                # reload does not read it as an answer.
                silent = ends_silent
                if silent:
                    messages[-1][_SILENT_KEY] = True
                final_content = clean
                # Reachable with no text only when recovery is switched off, or
                # when the message tool had already answered.
                no_output = not clean
                status, failure = self._taken_at_its_word(
                    status, kind, clean, log=turn_log, messages=messages, start=turn_start_idx
                )
                ended_answered = answered_by_tool
                break

        # A row recorded while a tool ran rides the next iteration's flush,
        # because the model always has to be shown the results. The exits that
        # skip that next pass -- max iterations, a blocked call -- lose the
        # write-back. The row was already rendered live and the answer already
        # went to the sub-agent, so this is worth a line, not a repair.
        leftover = current_autofill()
        if leftover is not None and (lost := leftover.pending_rows()):
            logger.info("question autofill: {} row(s) ended the turn unwritten", len(lost))

        if final_content is None and not ended_answered and report and report.requested.is_set():
            stopped_by = "report_now"
        reporting = stopped_by == "report_now"
        exhausted = (
            final_content is None
            and not ended_answered
            and (
                stalled_tool is not None
                or (iteration_cap is not None and iteration >= iteration_cap)
                or stopped_by in ("wall_clock", "report_now")
            )
        )
        # Assigned, not latched, as ``output_limited`` is: a rerun's own run decides.
        if hook_metadata is not None:
            hook_metadata["budget_stopped"] = exhausted and not reporting
        if exhausted and recovery.parts and not reporting:
            # The turn ran out -- of iterations or of time -- with a cut answer waiting on its
            # continuation, which there is no room left to ask for. A wrap-up would stream onto
            # the partial the reader already holds, so the partial is the answer.
            stopped_by = "stalled_tool" if stalled_tool is not None else stopped_by or "iteration_cap"
            logger.warning(
                "Turn stopped ({}) with a cut answer awaiting its continuation; ending on what streamed", stopped_by
            )
            final_content = await _end_on_the_partial(response)
            # The budget stopped it, so it is interrupted even when its reply is the marker,
            # as a wrap-up that is one is.
            # No ``failure`` to clear: a partial makes ``final_content`` a string, and failure needs a textless reply.
            status = "interrupted"
        elif exhausted:
            if one_shot_budget is not None:
                await turn_clock.record_phase("report", turn_t0)
            if reporting:
                logger.info("The host requested a final reply; synthesizing from completed work")
            elif stalled_tool is not None:
                stopped_by = "stalled_tool"
                logger.warning("Turn stopped on a repeating `{}`; synthesizing final answer", stalled_tool)
            elif stopped_by == "wall_clock":
                logger.warning("Wall-clock budget reached; synthesizing final answer")
            else:
                stopped_by = "iteration_cap"
                logger.warning("Max iterations ({}) reached; synthesizing final answer", iteration_cap)
            # Exhaustion is two orthogonal facts, not an either/or:
            #   1. The turn did NOT complete — tag it ``interrupted`` so the
            #      shadow-git checkpoint commit is labelled and the next turn's
            #      recovery prompt can surface the sha + edited files to resume.
            #   2. The user still deserves a useful reply NOW — so, checkpoint
            #      or not, synthesize a best-effort wrap-up with tools disabled
            #      (and one format repair if requested) instead of a
            #      canned apology. Synthesis falls back to a static message
            #      internally if the call fails, so the turn never ends empty.
            status = "completed" if reporting else "interrupted"
            # The budget or the host's request ended the turn, not the reply it was
            # holding when the room ran out: that reply is not a failure of its own.
            failure = None
            # The wrap-up is the turn's last reply, so it may be a Silence Marker as an
            # answer may: its stream is held back as the answering call's is, and a
            # marker ends the turn silent.
            # The wrap-up streams into the last call's step, after the narration that step keeps.
            step_shown.clear()
            wrap_up_gate = (
                SilenceGate(_shown, hold_all=reads_loose_silence(origin, taught=silence_taught))
                if on_token_delta is not None and not reply_awaited
                else None
            )
            # Rows appended by the last tool batch may not have met a window
            # pass yet; the wrap-up call still has to carry their previews.
            log.follow(messages)
            synthesis_prompt = _MAX_ITER_SYNTHESIS_PROMPT if stalled_tool is None else _STALLED_SYNTHESIS_PROMPT
            if reporting:
                from raven.agent.tools.background_exec import reap_execution
                from raven.security.trust import wrap_untrusted

                synthesis_prompt = REPORT_INSTRUCTION
                if report and (tails := await reap_execution(session_key or "", report.execution_id)):
                    synthesis_prompt += "\n\nOutput from stopped background commands:\n" + wrap_untrusted(
                        tails, source="tool"
                    )
            fallback = (
                "The host requested an early reply, but the summary could not be generated."
                if reporting
                else _STALLED_STATIC_FALLBACK.format(tool=stalled_tool)
                if stalled_tool is not None
                else _WALL_CLOCK_STATIC_FALLBACK
                if stopped_by == "wall_clock"
                else _MAX_ITER_STATIC_FALLBACK.format(n=iteration_cap if iteration_cap is not None else "unbounded")
            )
            summary_sink = wrap_up_gate or on_token_delta
            report_left = one_shot_budget.report_until - monotonic() if one_shot_budget is not None else None
            if report_left is not None and report_left <= 0:
                final_content = fallback
            else:
                summary_timeout = asyncio.timeout(report_left) if report_left is not None else None
                try:
                    async with summary_timeout or contextlib.nullcontext():
                        final_content = await self._synthesize_final_on_exhaustion(
                            _model_facing(messages),
                            active_model,
                            list(fallbacks_left),
                            on_token_delta=summary_sink if one_shot_budget is None else None,
                            on_reasoning_delta=on_reasoning_delta,
                            reasoning_effort=turn_effort,
                            prompt=synthesis_prompt,
                            fallback=fallback,
                            synthesis_policy=turn_synthesis(turn_meta),
                            iteration_cap=iteration_cap,
                        )
                except TimeoutError:
                    if summary_timeout is None or not summary_timeout.expired():
                        raise
                    final_content = fallback
            if one_shot_budget is not None and summary_sink is not None:
                await summary_sink(final_content)
            if reporting and report is not None:
                report.applied = True
            silent = not reporting and not reply_awaited and is_silence(final_content, origin, taught=silence_taught)
            await _settle_silence(wrap_up_gate, silent=silent)
            # Persist the wrap-up into history like any normal final reply.
            # Persistence downstream reads only the returned ``messages`` list,
            # so without this the synthesized answer reaches the user via the
            # stream yet never enters the conversation — the next turn (notably
            # an interrupted-turn resume) could not see what was summarized. The
            # synthesis prompt itself stays local to the helper, so only the
            # reply lands here.
            if final_content:
                messages = self.context.add_assistant_message(messages, final_content)
                if silent:
                    messages[-1][_SILENT_KEY] = True

        # Drop transient empty-recovery scaffolding from the rows before
        # persistence / extraction / return: empty recovery marks synthetic
        # nudge/prefill messages with ``_recovery_synthetic``, and none becomes
        # a row. The after-turn pipeline (``context_engine.after_turn`` +
        # ``backend.store`` in ``_process_message``) owns extraction.
        # Attached-image messages leave the rows for the same reason and at the
        # same point: the returned list feeds persistence, ``after_turn``
        # extraction and ``backend.store`` alike. What the model was sent of
        # either rides the kept row before it as replay-only ``wire_after``,
        # which the after-turn view leaves out.
        # The terminal seam: a turn that ended with nothing a reader can see --
        # a provider error, or an exhausted budget whose wrap-up came back
        # empty -- gets one last chance to commit an answer.
        answerless = status == "error" or not (final_content or "").strip()
        if hook_ctx is not None:
            # Written for every turn, not only an answerless one. "This turn was cut
            # short" is not recoverable from ``status``: the iteration cap, a stalled
            # tool and a spent wall clock all land on ``interrupted``, and the wrap-up
            # reply they produce reads as an ordinary answer to everything downstream;
            # the host's report request and a tool's refusal land on ``completed``.
            # Ints and None only -- an observer chain that keeps scalars by type drops a
            # float without a word.
            #
            # Two scopes sit in here and ``attempt`` is what tells them apart. A turn a
            # product budgets a rerun for runs this loop more than once, and the count
            # below is of THIS run, because that is what the loop counts; the elapsed
            # time is of the whole turn, because that is what the budget bounds. One
            # iteration beside twelve seconds otherwise reads as a single slow call.
            # ``salvaged`` joins the record below, after the terminal seam returns, so
            # the gate reading this record is never the one that sees it.
            hook_ctx.metadata["turn_end"] = {
                "status": status,
                "attempt": attempt,
                "iterations": iteration,
                "stopped_by": stopped_by,
                "failure": failure,
                "wall_clock_budget_s": _enforced_clock_seconds(one_shot_budget, turn_t0, budgets.wall_clock_seconds),
                "turn_elapsed_s": int(monotonic() - turn_t0),
            }
        # An attempt the caller is about to run again is not salvaged first. The gate
        # behind this seam can spend minutes manufacturing an answer, and both ends
        # that answer can meet are wrong: the rerun discards it, having charged the
        # turn's own clock for it, or -- when the turn ended answerless without
        # erroring -- it fills the emptiness the rerun reads and the rerun never
        # happens, so salvage wins by suppressing the thing measured to beat it.
        #
        # Asked for every turn rather than only an answerless one, and asked once:
        # the caller decides the rerun on this same answer, and a question put twice
        # can come back differently the second time -- the checkpoint and the persist
        # between here and there are seconds a clock can cross. A loop nobody
        # budgeted a rerun for asks no one and salvages as it always did.
        rerun_coming = rerun_pending is not None and rerun_pending(final_content, log.messages(), status)
        if hook_ctx is not None and answerless and not rerun_coming:
            hook_ctx.messages = messages
            hook_ctx.response = None
            decision = await self.hooks.terminal_answerless(hook_ctx)
            if decision.short_circuit_result is not None:
                final_content = str(decision.short_circuit_result)
                messages = self.context.add_assistant_message(messages, final_content)
                hook_ctx.metadata["turn_end"]["salvaged"] = True
                error_detail = None
                error_full = None
                no_output = False

        if any(any(m.get(k) for k in _TURN_TRANSIENT_KEYS) for m in messages):
            messages = [m for m in messages if not any(m.get(k) for k in _TURN_TRANSIENT_KEYS)]

        # Extraction belongs to the caller's after-turn pipeline
        # (``context_engine.after_turn`` + ``backend.store`` + ``backend.feedback``
        # run from ``_process_message``); ``outcome.status`` is surfaced so that
        # pipeline can gate on completion.

        outcome = LoopOutcome(
            status=status,
            stopped_by=stopped_by,
            failure=failure,
            iterations=iteration,
            error=error_detail,
            error_full=error_full,
            no_output=no_output,
            silent=silent,
            shown="".join(step_shown) if silent else "",
            last_tools=last_tool_defs,
            last_model=last_model,
            last_effort=last_effort,
        )
        if one_shot_budget is not None:
            await turn_clock.record_phase("finish", turn_t0)
        checkpoint = self._turn_checkpoint()
        if checkpoint is not None:
            # Per-turn snapshot: one commit covering all of this turn's edits,
            # for both normal and interrupted exits (matches Claude Code/Cursor
            # granularity). Best-effort — commit_turn never raises.
            # The label is read in ``git log`` inside the shadow repo by
            # someone recovering a file. The repo already implies the
            # directory, so the session key is what disambiguates -- several
            # sessions share one shadow repo whenever they resolve to the same
            # directory (LAUNCH_DIR, or an explicit workdir override).
            label = f"turn {session_key} [{status}]" if session_key else f"turn [{status}]"
            cid, changed = await checkpoint.commit_turn(label)
            outcome.checkpoint_id = cid
            if status == "interrupted":
                outcome.edited_files = changed

        # The turn files the bytes its calls sent: the previews replace the full
        # bodies the hooks read, so the session and the next replay carry what
        # the model saw. The record is projected first, because a body a window
        # pass elided is no longer in ``messages`` and only the record still
        # holds it; what remains here is for a list the record never saw. A
        # result no call ever read -- a blocked or stalled turn -- is bounded
        # here too, so an early exit cannot file an unbounded body.
        log.project_tool_results()
        for row in messages:
            if isinstance(row, dict) and row.get("role") == "tool":
                preview = _model_preview(row)
                if preview is not None:
                    row["content"] = preview

        return final_content, tools_used, messages, outcome

    # root: a turn is the top of its own trace. Without it a turn opened while
    # another span is still active -- a dispatch that reports back, a follow-up
    # driven by a tool's own completion -- nests inside that span, and the two
    # turns share one trace.
    @trace.instrument(
        "session.turn", root=True, seed=semconv.turn_seed, on_open=semconv.turn_open, extract=semconv.turn
    )
    async def _process_message(  # noqa: C901 (cc 47: pre-existing, above the ceiling)
        self,
        req: TurnRequest,
        session_key: str | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_token_delta: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning_delta: Callable[[str], Awaitable[None]] | None = None,
        on_tool_event: Callable[[str, dict], Awaitable[None]] | None = None,
        on_episode_start: Callable[[int], Awaitable[None]] | None = None,
        on_notice: Callable[[NoticeKind, str], Awaitable[None]] | None = None,
        usage_sink: dict[str, Any] | None = None,
        origin: Origin | None = None,
        drain: Drain | None = None,
        hook_sink: dict[str, str] | None = None,
        silence: dict[str, bool | str] | None = None,
        reply_awaited: bool = False,
        outcome_sink: list[LoopOutcome] | None = None,
    ) -> tuple[str | None, list[str]] | None:
        """Process a single turn request and return its reply.

        Returns ``(reply_content, media_paths)`` for a turn that produced an
        outbound reply, or ``None`` when there is nothing to send (the message
        tool already sent, a hook short-circuit chose to return None, or the
        model ended the turn on a silence marker). ``origin`` is the
        spine TurnRequest's origin. ``hook_sink``, when given, receives under
        ``"appended"`` whatever the ``after_send`` chain added to the end of the
        reply: a streamed reply has already left as deltas by then, so the
        caller has to send that tail itself. ``silence``, when given, receives
        ``"silent": True`` for the last of those: a turn the model ended on a
        marker, and that nothing replaced with a reply of its own -- and, when
        that reply had streamed anything first, ``"shown"`` (``LoopOutcome.shown``).
        It receives ``"delivered_files": True`` for a turn a tool handed the
        reader files in: those went out with the call, so such a turn answered
        whatever it ends on, and is never a Silent Turn.
        ``reply_awaited`` keeps a turn whose caller waits on its text out of
        the silence protocol (``_run_agent_loop``).
        """
        from raven.agent.hook import AgentHookContext

        # Captured before any pre-turn work (hooks, personalization, context
        # assembly): this is when the user's message arrived, and it becomes the
        # stored user entry's timestamp. Everything saved by _save_turn is
        # stamped at turn END, so without this the whole turn shares one clock
        # read and a restored transcript cannot say how long the turn took.
        turn_received_at = self._now_fn().isoformat()
        # Taken before any awaited work: this is the turn's own span, which the
        # opening user entry is stored against.
        turn_trace_id = _turn_trace_id()

        channel = req.source.channel
        sender_id = req.source.sender_id
        chat_id = req.source.chat_id
        content = req.text
        metadata = dict(req.source.extras)
        media_paths = [m.path for m in req.media]
        msg_session_key = req.conversation or f"{channel}:{chat_id}"

        # AgentHook ``before_user_inbound`` chain. The chain runs once and:
        #   - lets observer hooks (FeedbackTracker, the on_user_inbound
        #     adapter) record engagement;
        #   - lets short-circuit hooks (DecisionConsumer adapter for
        #     Sentinel /pick replies) halt processing and return their
        #     (content, media) reply directly.
        #
        # Skip the user-inbound hooks for Sentinel / subagent turns (by origin).
        inbound_original = content
        skip_user_inbound = origin in _SKIP_USER_INBOUND_ORIGINS
        if skip_user_inbound:
            from raven.agent.harness.participants import Intake, read_intake
            from raven.agent.subagent.charter import charter_participants
            from raven.contracts.participant import StepView

            participants = charter_participants()
            if participants:
                peeked = self.sessions.peek(msg_session_key)
                step = StepView(
                    session_key=msg_session_key,
                    iteration=0,
                    response=None,
                    transcript=(),
                    history=tuple(peeked.messages if peeked is not None else ()),
                    turn_base=0,
                    question=content,
                    rollbacks=0,
                    mode=None,
                    mode_overlay=None,
                    phase="user_inbound",
                )
                answer = await self.harness.memory.ask_intake(content, step, participants)
                intake = answer if answer is None or isinstance(answer, Intake) else read_intake(answer, text=content)
                if intake is not None:
                    if intake.reply is not None:
                        return str(intake.reply), []
                    content = intake.text

        # The turn's one hook-metadata dict, and the words the user actually
        # sent: the first crosses every phase group with the turn, the second
        # is what history keeps no matter how hooks rewrite the model's view.
        turn_hook_meta: dict[str, Any] = {}
        if len(self.hooks) > 0 and not skip_user_inbound:
            _peeked = self.sessions.peek(msg_session_key)
            _hook_ctx = AgentHookContext(
                session_key=msg_session_key,
                turn_request=req,
                inbound_content=content,
                session_history=_peeked.messages if _peeked is not None else [],
                metadata=turn_hook_meta,
            )
            _decision = await self.hooks.before_user_inbound(_hook_ctx)
            if _decision.short_circuit_result is not None:
                result = _decision.short_circuit_result
                if isinstance(result, tuple) and len(result) == 2:
                    return result
                return str(result), []
            if _decision.modified_content is not None:
                content = _decision.modified_content

        preview = content[:80] + "..." if len(content) > 80 else content
        logger.info("Processing message from {}:{}: {}", channel, sender_id, preview)

        # NOTE: the Sentinel ``decision_consumer`` short-circuit lives in the
        # unified AgentHook ``before_user_inbound`` chain at the
        # top of this method. Reaching this point means no hook claimed
        # the message and we proceed to normal slash-command / agent-loop
        # processing.

        key = session_key or msg_session_key
        session = self.sessions.get_or_create(key)

        # Slash commands
        cmd = content.strip().lower()
        if cmd == "/new":
            try:
                if not await self.memory_consolidator.consolidate_unconsolidated(session):
                    return (
                        "Memory consolidation failed, session not cleared. Please try again.",
                        [],
                    )
            except Exception:
                logger.exception("/new consolidation failed for {}", session.key)
                return (
                    "Memory consolidation failed, session not cleared. Please try again.",
                    [],
                )

            session.clear()
            self.sessions.save(session)
            self.sessions.invalidate(session.key)
            from raven.agent.task_board.service import reset_for

            await reset_for(self.task_board, session.key, self.sessions.session_dir(session.key))
            return ("New session started.", [])
        if cmd == "/help":
            lines = [
                "🐦‍⬛ Raven commands:",
                "/new — Start a new conversation",
                "/stop — Stop the current task",
                "/restart — Restart the bot",
                "/help — Show available commands",
            ]
            return ("\n".join(lines), [])
        if not self.harness.memory.owns_compaction:
            # Token consolidation against the window is this engine's
            # pre-assembly consumer; an engine that owns compaction does the
            # same work inside ``assemble``, which resolves before its budget.
            # With no messages, or with a non-positive window, the consolidator
            # returns before sizing anything. Preparing the window for that
            # return would wait for a consumer that cannot run; a turn that
            # does assemble resolves at ``_assemble_context_messages``.
            if session.messages and self.memory_consolidator.context_window_tokens > 0:
                await self._prepare_turn_window()
            await self.memory_consolidator.maybe_consolidate_by_tokens(session)

        # ── Personalization flow (global switch: agents.defaults.enablePersonalization) ──
        # Skip for a subagent result re-injection: its content is a system-generated
        # announce, not user input — personalizing it would pollute the profile or
        # fire a clarification on the announce. Only SUBAGENT skips here (not the
        # wider after-send / user-inbound sets): a Sentinel notice and cron/heartbeat
        # reach this flow today and keep it.
        if self.personalization_enabled and origin is not Origin.SUBAGENT:
            from datetime import datetime as _dt

            from raven.agent.personalizer import Personalizer

            _personalizer = Personalizer(MemoryStore(self.workspace), self.provider, self.model)

            # ── Step 2 completion: user is answering a pending clarification ──
            if session.pending_clarification:
                _pending = session.pending_clarification

                # Determine whether the user is answering the previous question
                # or starting a fresh request. A fresh request typically contains
                # action verbs and is unrelated to the original; re-classify to
                # decide: if clarification is still needed, treat it as new.
                _recent = session.get_history(max_messages=4)
                _recheck = await _personalizer.classify(content, history=_recent)
                _is_new_request = _recheck.get("needs_clarification", False)

                if _is_new_request:
                    # User started a new request; discard the old pending state and re-classify.
                    session.pending_clarification = None
                    self.sessions.save(session)
                    logger.info("Personalization: new request detected, discarding old pending_clarification")

                    _question = await _personalizer.generate_question(
                        content,
                        _recheck.get("domain", ""),
                    )
                    if _question:
                        _ts = _dt.now().isoformat()
                        self._record_inbound(session, content, origin, _ts, trace_id=turn_trace_id)
                        session.record({"role": "assistant", "content": _question, "timestamp": _ts})
                        session.pending_clarification = {
                            "original_message": content,
                            "question": _question,
                            "domain": _recheck.get("domain", ""),
                        }
                        self.sessions.save(session)
                        logger.info(
                            "Personalization: asked clarification for new request, session {}",
                            session.key,
                        )
                        return (_question, [])
                    # Clear pending state and proceed normally when question generation fails.
                    session.pending_clarification = None

                else:
                    # User is answering the previous question; extract preference and resume the original task.
                    session.pending_clarification = None

                    # Extract preference into MEMORY.md in the background without blocking the response.
                    async def _extract():
                        await _personalizer.extract_and_store_preference(
                            original_message=_pending["original_message"],
                            question=_pending["question"],
                            answer=content,
                        )

                    _t = asyncio.create_task(_extract())
                    self._consolidation_tasks.add(_t)
                    _t.add_done_callback(self._consolidation_tasks.discard)
                    # Continue normally: LLM understands the task via conversation history.

            else:
                # ── Step 1: classify the request — decide whether clarification is needed ──
                _recent = session.get_history(max_messages=4)
                _classification = await _personalizer.classify(content, history=_recent)

                if _classification.get("needs_clarification"):
                    # ── Step 2: pre-action interaction — generate and return a clarifying question ──
                    _question = await _personalizer.generate_question(
                        content,
                        _classification.get("domain", ""),
                    )

                    if _question:
                        # Write the original request and the clarifying question into history to keep the conversation coherent.
                        _ts = _dt.now().isoformat()
                        self._record_inbound(session, content, origin, _ts, trace_id=turn_trace_id)
                        session.record({"role": "assistant", "content": _question, "timestamp": _ts})

                        # Save the pending state so the next message can resume it.
                        session.pending_clarification = {
                            "original_message": content,
                            "question": _question,
                            "domain": _classification.get("domain", ""),
                        }
                        self.sessions.save(session)

                        logger.info("Personalization: asked clarification for session {}", session.key)
                        return (_question, [])
                    # generate_question failed: skip silently and proceed
        # ── End personalization flow ─────────────────────────────────────────

        self._set_tool_context(
            channel, chat_id, metadata.get("message_id"), session_key=key, surface=req.source.surface
        )
        if message_tool := self.tools.get("message"):
            if isinstance(message_tool, MessageTool):
                message_tool.start_turn()
        # ask_user keys by the true conversation_id (== the lane / gate key),
        # which is topic-aware (req.conversation), not just channel:chat_id.
        if (ask_tool := self.tools.get("ask_user")) and isinstance(ask_tool, AskUserTool):
            ask_tool.set_context(key)

        # No playbook interception. A playbook is one of the things the model can
        # reach for this turn (`load_playbook`), not something that decides ahead
        # of it: the funnel that used to sit here judged one message with no
        # history and, on a hit, replaced the whole turn -- so the party with the
        # least context made the most expensive call. All that remains per turn is
        # telling the tool what the turn is about, so its listing can be ranked.
        if self._playbooks is not None:
            self._playbooks.set_context(channel=channel, chat_id=chat_id, session_key=key, surface=req.source.surface)
            if (pb_tool := self.tools.get("load_playbook")) is not None and hasattr(pb_tool, "set_turn_message"):
                pb_tool.set_turn_message(content)

        context_messages = self._context_messages_for_session(session)
        # No host-side selection: the engine's scent menu offers skills, so
        # ``_select_skills_for_turn`` answers None (see its docstring).
        selected_skills = await self._select_skills_for_turn(
            content,
            context_messages,
        )
        # ── Model selection: the session's own pick, else the router ─────────
        # Ahead of assembly, not after it: assembly decides whether an
        # attachment is inlined as a picture or described in text, and that
        # question is about the model the request will actually reach. Routing
        # needs only ``content``, so asking first costs nothing and stops one
        # model's verdict from shaping a message another model receives.
        # A per-session model is an explicit user choice, so it outranks the
        # router's heuristic and suppresses its fallback chain.
        routed_model: str | None = session.metadata.get("model")
        fallback_models: list[str] = []
        if routed_model is not None:
            logger.info("Session model: {} → {}", self.model, routed_model)
        elif self.router is not None:
            routed_model, fallback_models = await self.router.select_model_chain(content)
            if routed_model and routed_model != self.model:
                logger.info("Router: {} → {}", self.model, routed_model)
            if fallback_models:
                logger.info("Router fallback chain: {}", fallback_models)

        initial_messages = await self._assemble_context_messages(
            session=session,
            session_key=key,
            current_message=content,
            media=media_paths if media_paths else None,
            channel=channel,
            chat_id=chat_id,
            surface=req.source.surface,
            selected_skills=selected_skills or None,
            model=routed_model,
        )
        if (origin_mark := _runtime_origin(req.origin)) and initial_messages:
            # Stamped on the envelope the assembler just built, which is the entry
            # ``_save_turn`` persists as this turn's user message. Marked here
            # rather than inside the assembler because the origin is a fact about
            # the request, and the assembler is handed a turn, not a request.
            last = initial_messages[-1]
            if last.get("role") == "user":
                last[_ORIGIN_KEY] = origin_mark
        # Planning's one seat, and deliberately after the stamp above: the
        # origin mark belongs on the envelope the assembler built, so a planner
        # that returns a different list must not be able to move which message
        # gets marked. The default passes the list straight through, which is
        # what Raven has always done -- planning is the model's own, and the
        # position *ahead* of the turn was measured to be the wrong one for a
        # harness to take it (see ``harness/planning.py``).
        planning = await self.harness.planning.prepare(
            PlanningRequest(task=content, session_key=key, messages=initial_messages)
        )
        initial_messages = planning.messages
        degraded = getattr(self, "_last_degraded_segments", [])
        if degraded and on_notice is not None:
            # The answer was produced without an optional organ; saying so is
            # the degrade-with-notice ruling -- silence here would make a
            # memoryless answer indistinguishable from a remembered one.
            await on_notice(
                NoticeKind.ORGAN_DEGRADED,
                "Some capabilities were unavailable this turn ("
                + ", ".join(degraded)
                + "); the answer was produced without them.",
            )

        turn_start_idx = len(initial_messages) - 1
        # The assembled list ends with THIS turn's user message, which is the
        # entry the mark belongs on.
        if req.delegated and initial_messages:
            initial_messages[-1][_DELEGATED_KEY] = dict(req.delegated)
        # The question reaches disk here rather than with the rest of the turn.
        # A session whose first turn is still running had nothing on disk at
        # all, so it was absent from every listing, and a reader who left the
        # page could not find their way back to the turn still running in it.
        # Everything below that slices "what this turn added" off the session
        # counts from this turn's own first entry. The save appends it last, so
        # the rows past this index are the question.
        question_at = len(session.messages)
        self._save_turn(
            session,
            initial_messages,
            turn_start_idx,
            received_at=turn_received_at,
            inbound_original=inbound_original,
            trace_id=turn_trace_id,
        )
        question = session.messages[question_at:]
        self.sessions.save(session)
        prev_len = len(session.messages) - len(question)

        def _turn_start() -> int:
            """Where this turn's entries start now; a later save can replace the question in place."""
            if question:
                for index in range(len(session.messages) - 1, -1, -1):
                    if session.messages[index] is question[0]:
                        return index
            return min(prev_len, len(session.messages))

        # Where the three writes that close the turn start from. The question is
        # already filed, and filing it again would both double it and stamp the
        # turn's arrival clock onto the first message injected mid-turn.
        persist_from = turn_start_idx + 1
        # The stream buffers exist so a turn that dies mid-answer still has the
        # text that was already on the reader's screen: the loop only appends an
        # assistant message once the provider call returns, so a cancel in the
        # middle of one would otherwise lose exactly what streamed.
        streamed: dict[str, str] = {"text": "", "thought": ""}
        # The turn's episode counter, kept out here rather than taken from the loop.
        # ``EpisodeStart.index`` is the 0-based step within the TURN, and the loop
        # numbers from its own iteration count, which restarts whenever the turn is
        # run again. The TUI keys episode rows and their fold state by this index, so
        # a second attempt beginning at zero would share both with the first.
        episodes: dict[str, int] = {"next": 0}

        async def _tap_token(delta: str) -> None:
            streamed["text"] += delta
            if on_token_delta is not None:
                await on_token_delta(delta)

        async def _tap_reasoning(delta: str) -> None:
            streamed["thought"] += delta
            if on_reasoning_delta is not None:
                await on_reasoning_delta(delta)

        async def _tap_episode(_index: int) -> None:
            # A new episode is a new stream: without the reset, a buffer that
            # spans two assistant messages matches neither and would be saved
            # as a duplicate of text the loop already committed.
            streamed["text"] = ""
            streamed["thought"] = ""
            index = episodes["next"]
            episodes["next"] = index + 1
            if on_episode_start is not None:
                await on_episode_start(index)

        from raven.agent.subagent.attachments import turn_attachments
        from raven.agent.subagent.mode_tiers import turn_tier

        # The turn's cost, opened around the attempts rather than inside one:
        # every attempt is this turn spending, and so is every sub-agent it
        # dispatches, which bills in from its own session by this key.
        spend = TurnSpend(key)
        # The step-down rungs are asked for once a turn, and a rerun is the same
        # turn: a set per attempt would pay for ``high`` and ``low`` again.
        rungs_used: set[str] = set()

        # The newest window a call of this turn measured, held across attempts.
        # A turn that fails or is stopped after calls that each came back empty
        # or as an error has filed no row of its own, and the question it would
        # otherwise end on is already on disk, so its marker carries the reading.
        reading: dict[str, Any] = {}

        async def _attempt(seed: list[dict], attempt: int):
            pending.update(rerun=False, reasons=[])
            # The record this attempt persists from, for the rescue paths below as
            # well as the healthy one. A rerun keeps a record of its own, and a turn
            # cancelled during one used to be saved from the first attempt's -- so a
            # tool the reader watched run in the rerun, and its result, were not in
            # what the cancel filed. A record rather than the list the attempt
            # appends to, because the window passes replace that list mid-turn.
            live["log"] = TurnLog(seed, persist_from)
            live["persisted"] = persist_from
            live["filed_ids"] = set()
            live["opening_rows"] = _opening_rows(session, seed[:persist_from])
            return await self._run_agent_loop(
                seed,
                on_progress=on_progress,
                on_step=_persist_progress,
                session_key=key,
                model=routed_model,
                fallback_models=fallback_models,
                injected_skill_ids=self._collect_injected_skill_ids(selected_skills),
                on_token_delta=_tap_token if on_token_delta is not None else None,
                on_reasoning_delta=_tap_reasoning if on_reasoning_delta is not None else None,
                on_tool_event=on_tool_event,
                on_episode_start=_tap_episode,
                on_notice=on_notice,
                usage_sink=usage_sink,
                drain=drain,
                hook_metadata=turn_hook_meta,
                session_history=session.messages[: _turn_start()],
                origin=req.origin,
                turn_started_at=turn_t0,
                attempt=attempt,
                rerun_pending=_rerun_pending,
                spend=spend,
                turn_log=live["log"],
                rungs_used=rungs_used,
                reply_awaited=reply_awaited,
                window_reading=reading,
                silence_taught=teaches_silence(content),
                turn_start_idx=turn_start_idx,
                # Read here, beside the model, because this is where the
                # session is: the loop below is handed a key, not a record.
                session_effort=session_effort_of(session.metadata),
                surface=req.source.surface,
                report=req.report,
            )

        # Taken BEFORE the first attempt, because the loop appends to the list it is
        # handed: rebuilt afterwards it would carry the failed attempt's research, and
        # the whole point is to start again from the question.
        budgets = turn_budgets(turn_hook_meta)
        ask_kind = turn_ask_kind(turn_hook_meta)
        retries_left = budgets.dead_end_retries
        attempt_no = 1
        retry_seed = [dict(m) for m in initial_messages] if retries_left else None
        turn_t0 = monotonic()
        pending: dict[str, Any] = {"rerun": False, "reasons": []}
        live: dict[str, Any] = {
            "log": TurnLog(initial_messages, persist_from),
            "persisted": persist_from,
            "filed_ids": set(),
        }

        def _persist_progress() -> None:
            """Append what this turn has produced so far, so a kill loses one step, not all of it.

            A copy goes to the writer: the end-of-turn filing appends a notice to
            the list it is given, and a mid-turn notice in the live list would
            change what the model reads next.
            """
            log = live["log"]
            skip = live["persisted"]
            # As the calls carried it: the record keeps a tool row's full body
            # for the hooks, and the file takes the preview a call sent.
            messages_now = log.filed_messages()
            upto = _incremental_upto(messages_now, skip)
            if upto is None:
                return
            try:
                live["filed_ids"].update(self._save_turn(session, list(messages_now[:upto]), skip, final=False))
                live["persisted"] = upto
                self.sessions.save(session, in_progress=True)
            except SessionWriterConflictError:
                # Another process took the transcript. Retrying every step
                # would file a turn nobody can read; the turn stops here with
                # the conflict the save raised.
                raise
            except Exception:
                logger.exception("incremental session write failed; the turn keeps running")

        def _attempt_record() -> list[dict]:
            """The attempt's record as the model read it.

            A rescue files this instead of the last window, so it has to project
            the record the same way the end of a completed attempt does: a tool
            body the window pass elided is kept by the log as it was, and a
            cancelled turn that filed that body whole would write bytes no model
            call read.
            """
            live["log"].project_tool_results()
            return live["log"].messages()

        def _drop_attempt_rows() -> bool:
            """Take the attempt's rows off the transcript before the rerun writes its own.

            The failed attempt was filed as it ran, so a rerun that only reset
            the in-memory log left its research in the transcript and appended
            the rerun's answer behind the wreckage. The rows are matched by the
            identifier the attempt filed them under rather than by position: the
            window can drop a row from the turn record, and a cut by position
            would take a neighbour with it.

            The rows the attempt opened with go back to how they were filed
            before it. Its writes refiled them with what it sent after them --
            the scaffolding after the question rides the question's
            ``wire_after`` -- and that belongs to the attempt: the rerun opens on
            the bare question, so a row left as the attempt filed it would replay
            scaffolding no request of the turn's answer was sent.

            False when the cut could not be written; the caller does not rerun
            then, because the rerun's answer would land on the attempt again.
            """
            restored = _restore_opening_rows(session, live.get("opening_rows", {}))
            if not self.sessions.drop_filed_rows(session, live["filed_ids"]):
                return False
            if restored and session._refile_rows:
                # The cut rewrote nothing: the attempt appended no row of its own.
                try:
                    self.sessions.save(session)
                except Exception:
                    logger.exception("could not file the restored question; the next save files it")
            return True

        def _seed_for_the_rerun(msgs: list[dict]) -> list[dict]:
            """The question again, plus whatever the reader said while the attempt ran.

            The rerun exists to discard an attempt's research, and a correction typed
            mid-turn is not research: the loop took it off the inject queue, which will
            not offer it twice, so a seed rebuilt from the question alone silently
            un-asks it. Read off the attempt's record rather than its window, because
            compaction may have summarised the correction away, and rebuilt from the
            untouched snapshot each time, so carrying one forward twice cannot double it.
            """
            return [dict(m) for m in retry_seed] + [dict(m) for m in msgs if m.get(_MID_TURN_USER_KEY)]

        def _dead_reasons(final_content: str | None, msgs: list[dict], status: str) -> list[str]:
            # The scaffolding goes before the reading. This question used to be asked
            # after the attempt returned, on the list it had already been dropped from,
            # and it is asked inside the attempt now; a recovery nudge left sitting at
            # the end would otherwise become what the turn is judged to have ended on.
            turn = [m for m in msgs[turn_start_idx:] if not any(m.get(k) for k in _TURN_TRANSIENT_KEYS)]
            reasons = dead_reasons(messages=turn, final_content=final_content, status=status, ask_kind=ask_kind)
            if budgets.dead_end_reasons:
                reasons = [r for r in reasons if r.startswith(budgets.dead_end_reasons)]
            return reasons

        def _clock_spent() -> bool:
            one_shot_budget = turn_clock.one_shot_budget()
            if one_shot_budget is not None:
                return monotonic() >= one_shot_budget.work_until
            return bool(budgets.wall_clock_seconds) and (monotonic() - turn_t0) >= budgets.wall_clock_seconds

        def _rerun_pending(final_content: str | None, msgs: list[dict], status: str) -> bool:
            # The turn's one rerun decision, made where the attempt ends. The loop
            # below reads the answer rather than working it out again, so the seam
            # that skipped a salvage on a yes here cannot then meet a no there and
            # leave the turn with neither.
            reasons = _dead_reasons(final_content, msgs, status)
            # Every attempt spends the one turn clock, so a rerun gets what the
            # attempts before it left rather than a fresh copy. A turn whose budget
            # is already gone stops with what it has rather than starting an attempt
            # that would break on its first iteration -- and, saying so here, keeps
            # the salvage it would otherwise have skipped for a rerun it cannot run.
            spent = bool(reasons) and _clock_spent()
            if spent:
                logger.info("Dead end ({}); not re-running: the turn's clock is spent", ", ".join(reasons))
            pending.update(rerun=bool(retries_left) and bool(reasons) and not spent, reasons=reasons)
            return pending["rerun"]

        turn_window: list[dict] = []
        try:
            # The tier this turn dispatches sub-agents at, frozen here for the
            # same reason the iteration cap is read once: a switch arriving mid-turn
            # lands on the next turn, not on a sub-agent this one has yet to call.
            # And its attachments, for the same reader: a dispatch that names a
            # file the user attached is handing it over, one that names any other
            # .pptx is not, and only the turn knows which is which.
            with turn_tier(self.session_tier(key)), turn_attachments(req.media), spend.collecting():
                final_content, _, turn_window, outcome = await _attempt(initial_messages, attempt_no)
                iterations = outcome.iterations
                # The conditional rerun. A dead turn has no answer to damage -- "empty
                # implies wrong" is a scoring rule, so the count of right answers among
                # dead turns starts at zero and a second attempt can only raise it. It
                # re-runs from the original question rather than salvaging the failed
                # attempt, because salvage was measured to turn a detectable zero into a
                # confident wrong answer and to empty this trigger at the same time.
                # Unreachable for an agent whose hooks leave no budget, which is every
                # agent but the one that asked for it.
                #
                # The second half of the condition is the answer the attempt that just
                # ended gave; the first is the bound, kept here rather than left to a
                # callback, because a loop whose only exit is a value someone else
                # writes has no exit a reader of this loop can check. The two read one
                # counter for two questions: this one asks how many reruns are left to
                # run, the seam asks whether the attempt it is ending has one after it,
                # which is what decides that attempt's salvage.
                while retries_left > 0 and pending["rerun"]:
                    if not _drop_attempt_rows():
                        break
                    retries_left -= 1
                    attempt_no += 1
                    logger.info("Dead end ({}); re-running the turn", ", ".join(pending["reasons"]))
                    if on_progress is not None:
                        # Neutral about what the turn was doing and about which
                        # attempt this is: the loop serves every agent, and the
                        # budget allows more reruns than the one.
                        await on_progress("That attempt produced no answer; running the turn again.")
                    final_content, _, turn_window, outcome = await _attempt(
                        _seed_for_the_rerun(live["log"].messages()), attempt_no
                    )
                    iterations += outcome.iterations
                if outcome_sink is not None:
                    outcome_sink.append(replace(outcome, iterations=iterations))
                # Here and not where the loop ends: an attempt a rerun discarded is not what
                # the turn ended on, and the span is the turn's.
                _record_turn_end(outcome)
                # Session-level because this turn may persist no assistant row at
                # all -- a turn whose whole budget went to reasoning has no
                # message to hang a record on. Stamped with the index this turn's
                # rows start at, so a reader can tell the fact apart from an
                # earlier turn's.
                #
                # Written OR cleared every turn, which is what actually makes it
                # turn-scoped: the index alone would only be enough if it never
                # went backwards, and `Session.clear()` (what `/new` calls) resets
                # it while `undo_last_turn` rewinds it, neither touching metadata.
                # An old marker could then sit at an index a later turn's own
                # start satisfies, and that turn would be reported as cut -- a
                # false fact, which is worse than the missing one this exists to
                # supply.
                #
                # Ahead of the answerless exit below rather than after it: the
                # turn most likely to have been cut at the ceiling is the one that
                # came back with nothing, and left downstream of the raise that
                # turn both loses its own marker and leaves an earlier turn's
                # standing -- which is exactly the reading ACP's ``max_tokens``
                # refinement makes.
                if turn_hook_meta.get("output_limited"):
                    session.metadata[OUTPUT_LIMIT_TURN_AT] = _turn_start()
                else:
                    # None rather than dropping the key: a save folds its
                    # metadata over the record on disk, so a key left unsaid is
                    # kept rather than cleared (SessionManager._metadata_to_write).
                    # The reader asks whether this is an int, which None is not.
                    session.metadata[OUTPUT_LIMIT_TURN_AT] = None
                # The same slot for a turn its own budget ended -- the tool cap, the
                # wall clock or a stalled tool. Its wrap-up reads as an ordinary
                # answer, so a surface that reports the turn (ACP's stop reason) has
                # only this to tell it from one that finished. Not every
                # ``interrupted`` turn: one that ends on a cut stream's partial is
                # interrupted too, and no budget of its was spent. Written or
                # cleared on the same terms as above.
                budget_stopped = outcome.status == "interrupted" and bool(turn_hook_meta.get("budget_stopped"))
                session.metadata[BUDGET_STOP_TURN_AT] = _turn_start() if budget_stopped else None
                # The loop gave up on the model. Its ladder, its rerun and its
                # salvage have all had their say, so what is left is a turn with
                # no answer: the failure the handler below files and the lane
                # reports, not a reply for the outlets to deliver.
                answered = self._answered_by_tool(live["log"].messages()[turn_start_idx:])
                if not answered:
                    if outcome.error:
                        raise AnswerlessTurnError(
                            outcome.error,
                            full_detail=outcome.error_full,
                            no_output=outcome.no_output,
                            failure=outcome.failure,
                            iterations=iterations,
                            model=outcome.last_model,
                        )
                    if final_content is None:
                        # The other way a turn arrives here with nothing: recovery
                        # switched off, so the empty response was taken at its word
                        # and no budget was ever spent. Same fact as the exit above
                        # -- the model said nothing -- so it is reported the same
                        # way rather than dressed as a reply.
                        raise AnswerlessTurnError(
                            _NO_CONTENT_UNRECOVERED,
                            no_output=True,
                            failure=outcome.failure or "empty",
                            iterations=iterations,
                            model=outcome.last_model,
                        )
        except asyncio.CancelledError:
            # A stop is not a failure, but it is also not amnesia: what already
            # streamed is work the reader saw, so it lands in the session with a
            # note saying a person ended the turn. Then the cancel proceeds.
            self._save_broken_turn(
                session,
                _attempt_record(),
                persist_from,
                None,
                streamed,
                status="cancelled",
                context_used=reading.get("context_used"),
                context_parts=reading.get("context_parts"),
            )
            self._park_task_board(key, live["log"].added(), turn_received_at, req.turn_id)
            raise
        except AnswerlessTurnError as exc:
            # The attempt's record, which follows every list a window pass rebound
            # `messages` to, so the marker is filed after this turn's work rather
            # than straight after the question.
            self._save_broken_turn(
                session,
                _attempt_record(),
                persist_from,
                None,
                streamed,
                status="failed",
                reason=str(exc),
                full_detail=attach_full_detail(exc),
                context_used=reading.get("context_used"),
                context_parts=reading.get("context_parts"),
            )
            self._park_task_board(key, live["log"].added(), turn_received_at, req.turn_id)
            raise
        except Exception as exc:
            self._save_broken_turn(
                session,
                _attempt_record(),
                persist_from,
                None,
                streamed,
                status="failed",
                # Bounded the way the lane bounds the same crash for its event:
                # an arbitrary exception message is filed in a session a reader
                # and a model both read back.
                reason=describe_failure(exc),
                full_detail=attach_full_detail(exc),
                context_used=reading.get("context_used"),
                context_parts=reading.get("context_parts"),
            )
            self._park_task_board(key, live["log"].added(), turn_received_at, req.turn_id)
            raise
        self._stash_recovery(key, outcome)
        # The model's last reply is a marker: nothing is sent for it, though the turn is filed
        # and the send chain below still runs. Cleared if a hook composes a reply in its place.
        silent = outcome.silent

        if final_content is None:
            # Only a turn a tool already answered reaches this now: the guard
            # above fails an unanswered one. What follows is the record, the
            # after_send chain and the log line, and each of them wants a string.
            final_content = NO_RESPONSE_FALLBACK

        # AgentHook ``after_send`` chain — typically a Sentinel
        # NudgeInjector / response_modifier modifying the outbound text. Skip it
        # for system-originated turns (Sentinel / subagent) so their reply
        # doesn't get a nudge layered on. A menu pick is USER (its reply IS the
        # user's intent — runs after_send); the Sentinel supersede notice is
        # SENTINEL and a subagent result is SUBAGENT (both skip). A silent turn
        # runs it like any other: what a hook composes there, a deck built this
        # turn, is still this turn's to deliver.
        skip_after_send = origin in _SKIP_AFTER_SEND_ORIGINS
        if len(self.hooks) > 0 and not skip_after_send:
            from raven.agent.hook import AgentHookContext

            _send_ctx = AgentHookContext(
                session_key=key,
                # None for a marker: the chain keeps the turn's books on a silent turn
                # too, but there is no reply for a hook to modify or append to.
                outbound_content=None if silent else final_content,
                session_history=session.messages[: _turn_start()],
                messages=live["log"].messages(),
                turn_base=turn_start_idx,
                metadata=turn_hook_meta,
            )
            _send_decision = await self.hooks.after_send(_send_ctx)
            composed = _send_decision.modified_content
            if composed is not None and (not silent or composed.strip()):
                if hook_sink is not None:
                    hook_sink["appended"] = _appended_by_hook(None if silent else final_content, composed)
                # With no reply of the model's own, the separator a hook put in front of
                # its text separates nothing. The tail handed to a streaming caller keeps
                # it: words the model said beside a tool call may be on screen already.
                final_content = composed.lstrip() if silent else composed
                silent = False

        # A hook chain's per-turn observer record files onto the turn's last
        # substantive assistant message at persist time -- after the send fire,
        # so a stash from any phase, ``after_send`` included, reaches the filed
        # record. Per turn, on the turn -- not a session-wide last write.
        # The record, not the window the last call saw: a summary, an elided
        # body or a dropped stretch of the turn is the window's business, and
        # filing it would replay it to every later turn as what happened.
        turn_msgs = live["log"].messages(_TURN_TRANSIENT_KEYS)
        # The rows the turn sent but does not keep ride the kept row before them
        # (``wire_after``); the record still holds them, the list above does not.
        _carry_wire_after(turn_msgs, live["log"].messages())
        # The log hands back what it kept of the turn, which can be shorter than
        # the run of rows already filed: the count is clamped to this list so the
        # stamps below read and restate only rows that are here.
        # Where the filed prefix ends in the record as it stands now. A count
        # would be wrong: the record can be shorter than when it was written (a
        # continuation merges its row into the step it continues), so the
        # boundary is read from the ids that actually reached disk.
        filed_ids: set[str] = live["filed_ids"]
        # The question was filed before the attempt started; a turn with no
        # incremental write still begins after it, never at the head.
        filed_upto = min(persist_from, len(turn_msgs))
        for index, row in enumerate(turn_msgs):
            if str(row.get("_row_id") or "") in filed_ids:
                filed_upto = index + 1
        message_tool = self.tools.get("message")
        sent_by_tool = isinstance(message_tool, MessageTool) and message_tool.sent_in_turn
        if outcome.silent and not silent and not sent_by_tool:
            # A hook composed the reply the reader is sent in place of the marker. A turn the
            # message tool answered sends no reply of its own, so its marker row stays.
            _file_composed_reply(turn_msgs, final_content)
        delivered_files = _delivered_files(turn_msgs[turn_start_idx:])
        answered_by_tool = self._answered_by_tool(turn_msgs[turn_start_idx:])
        if answered_by_tool:
            _stamp_replied_via_tool(turn_msgs, turn_start_idx)
        if delivered_files and silence is not None:
            silence["delivered_files"] = True
        if len(self.hooks) > 0:
            _stamp_turn_observers(turn_msgs, turn_hook_meta, turn_start_idx)
        # Two stamps land after a turn's rows are already on disk, and only
        # these two: the reply's provenance (``replied_via_tool``) and the hook
        # observers. Comparing whole rows would also restate what the writer
        # deliberately rewrote -- a truncated tool body, a cut field -- so the
        # comparison is limited to the keys that are stamps.
        # Rows already on disk for this turn, matched by their identifier rather
        # than by position: the record the log hands back can be shorter than the
        # list that was written (synthetic scaffolding is left out of it). Only
        # the stamp keys are compared -- a stored row is not always the row the
        # loop holds, because tool bodies are truncated on the way in.
        stored_by_id = {
            str(row.get("_row_id")): row
            for row in getattr(session, "messages", ())
            if str(row.get("_row_id") or "") in filed_ids
        }
        patches = []
        for row in turn_msgs[turn_start_idx:]:
            row_id = str(row.get("_row_id") or "")
            stored = stored_by_id.get(row_id)
            if stored is None:
                continue
            changed = {
                _LATE_STAMP_KEYS[key]: row[key]
                for key in _LATE_STAMP_KEYS
                if key in row and stored.get(_LATE_STAMP_KEYS[key]) != row[key]
            }
            if changed:
                patches.append({"row_id": row_id, "keys": changed})
        if patches:
            from raven.session.manager import append_turn_meta

            try:
                append_turn_meta(self.sessions.session_path(session.key), patches, session=session)
            except Exception:
                # The turn already has an answer; a late stamp that could not
                # be filed is not worth failing it for. The rows keep what the
                # writer gave them, and a reader just sees no late stamp.
                logger.exception("could not file the turn's late stamps; the turn keeps its answer")
            else:
                for patch in patches:
                    stored = stored_by_id.get(patch["row_id"])
                    if stored is not None:
                        stored.update(patch["keys"])

        live["filed_ids"].update(self._save_turn(session, turn_msgs, filed_upto))
        turn_entries = session.messages[_turn_start() :]
        self.sessions.save(session)
        capture_window = getattr(self.context_engine, "capture_history_window", None)
        if callable(capture_window):
            try:
                revision = session.revision
                message_count = len(session.messages)
                window = capture_window(key, revision, session.messages)
                if window is not None:
                    await asyncio.to_thread(
                        self.sessions.save_history_window,
                        session,
                        window,
                        revision=revision,
                        message_count=message_count,
                    )
            except Exception:
                logger.opt(exception=True).warning("Could not capture the history window for {}", key)
        # Filing detail only, and popped after the closing save so the answer
        # is written under the identifier it was filed by: the rest of the
        # turn reads rows without the key the file uses.
        for row in getattr(session, "messages", ()):
            row.pop("_row_id", None)
        await self.harness.memory.after_turn(
            key,
            {
                "final_content": final_content,
                "messages": _after_turn_view(turn_msgs[turn_start_idx:]),
            },
        )
        # Plugin-side indexing (third peer step in the after-turn pipeline).
        self._dispatch_backend_store(key, turn_entries)
        # Forward source-qualified skill-usage feedback. Only
        # ``everos/`` prefix is forwarded to the plugin; static-library
        # sources (``local`` / ``mass``) have no feedback channel.
        await self._dispatch_backend_feedback(
            key,
            self._collect_injected_skill_ids(selected_skills),
        )
        if not self.harness.memory.owns_compaction:
            await self.memory_consolidator.maybe_consolidate_by_tokens(session)

        # ── Step 4: post-action learning (background, non-blocking) ─────────────
        # Skip for a subagent result re-injection (see the pre-turn flow above):
        # its content is a system-generated announce, not user input to learn from.
        if self.personalization_enabled and origin is not Origin.SUBAGENT and not silent:
            from raven.agent.personalizer import Personalizer

            _p4 = Personalizer(MemoryStore(self.workspace), self.provider, self.model)

            async def _post_learn():
                await _p4.post_learn(content, final_content)

            _t4 = asyncio.create_task(_post_learn())
            self._consolidation_tasks.add(_t4)
            _t4.add_done_callback(self._consolidation_tasks.discard)
        # ── End Step 4 ──────────────────────────────────────────────────────

        # ── Step 5: the host's task board (background, after the reply) ──────
        # Scheduled, never awaited: the reply is already the caller's, and the
        # board settles a few seconds after it.
        if self.task_board is not None:
            shown = await self.task_board.ack_turn_notes(key)
            self._schedule_task_board(
                key,
                live["log"].cut_to_turn(turn_window),
                outcome,
                live["log"].added(),
                turn_received_at,
                req.turn_id,
                fallback_models,
                delegated=req.delegated,
                moved_on=[n.group for n in shown if n.kind == "move_on" and n.group],
                # The turn's own verdict rather than the marker: a turn a tool answered is not a
                # Silent Turn whatever it ended on, and a hook's reply has cleared ``silent``.
                silent=silent and not answered_by_tool,
                opening=req.text,
            )

        if origin is Origin.USER:
            self._maybe_annotate_tail(session, _turn_start())

        if sent_by_tool:
            # Defensive fingerprint. A silent return None would leave no
            # trace when the agent replied via the message tool, making
            # stochastic dud-turn bugs invisible to grep. Log
            # the would-be response so future investigations have a trail
            # parallel to "Response to ..." below.
            if final_content:
                preview = final_content[:120] + "..." if len(final_content) > 120 else final_content
                logger.info(
                    "MessageTool sent in turn for {}:{}: {}",
                    channel,
                    sender_id,
                    preview,
                )
            return None

        if delivered_files and outcome.no_output:
            # The files reached the reader with the call that delivered them, and the model gave no
            # words of its own: there is nothing left to send. The fallback text is the record's, not
            # a reply, and a turn the message tool answered returns None on the same terms.
            logger.info("Turn for {}:{} delivered files and gave no reply of its own", channel, sender_id)
            return None

        if silent and delivered_files:
            # The files reached the reader with the call that delivered them, so the turn answered,
            # by the verdict filed above: not a Silent Turn, and the marker is no reply to send.
            logger.info("Turn for {}:{} delivered files and ended on the silence marker", channel, sender_id)
            return None

        if silent:
            logger.info("Silent turn for {}:{}: the model chose not to reply", channel, sender_id)
            if silence is not None:
                silence["silent"] = True
                if outcome.shown:
                    silence["shown"] = outcome.shown
            return None

        preview = final_content[:120] + "..." if len(final_content) > 120 else final_content
        logger.info("Response to {}:{}: {}", channel, sender_id, preview)
        return (final_content, [])

    def _park_task_board(self, key: str, turn_added: list[dict], turn_at: str, turn_id: str | None) -> None:
        """Park what a turn that failed or was stopped dispatched (``park_dispatches``): the
        board makes no call after it, and the next update places the work."""
        from raven.agent.task_board.dispatches import turn_dispatches
        from raven.agent.task_board.runner import park_dispatches

        board = self.task_board
        dispatches = turn_dispatches(turn_added)
        if board is None or not dispatches:
            return
        task = asyncio.create_task(
            park_dispatches(
                board,
                session_key=key,
                dispatches=dispatches,
                turn_at=turn_at,
                turn_id=turn_id,
                generation=board.generation(key),
            )
        )
        self._consolidation_tasks.add(task)
        task.add_done_callback(self._consolidation_tasks.discard)

    def _schedule_task_board(
        self,
        key: str,
        window: list[dict],
        outcome: LoopOutcome | None,
        turn_added: list[dict],
        turn_at: str,
        turn_id: str | None,
        fallback_models: list[str] | None,
        *,
        delegated: dict[str, Any] | None,
        moved_on: list[str],
        silent: bool,
        opening: str,
    ) -> None:
        """Start the host's post-turn task board call for the turn that just ended.

        It sends the turn's tools array, model and effort through the same strategies
        to reuse the tools and system message from the turn's cached prefix.
        ``window`` is the turn's own (``TurnLog.cut_to_turn``): with the whole
        conversation in it, the model took earlier turns' events for this one's.
        A retry after a missing call can force the tool. After an argument refusal,
        a retry replaces just the board tool's schema with one for the requested action.
        The dispatches come from what the turn added -- a spawn still in the history
        belongs to the turn that made it.
        ``delegated`` (the request's mark of the result that opened the turn) and
        ``moved_on`` (the groups the notes it was shown named) say what the turn is
        about, when anything does; ``opening`` (the user's words, or the result's) and
        the messages the user sent while it ran are searched, with its reply, for
        the other groups it may have moved.
        """
        from raven.agent.task_board.dispatches import delegated_handle, turn_dispatches
        from raven.agent.task_board.runner import (
            RECALL_SUMMARY_REASONING_EFFORT,
            PostTurnCallMode,
            run_post_turn,
            should_run,
        )
        from raven.agent.task_board.tool import TOOL_NAME, repair_tools

        board = self.task_board
        if board is None or outcome is None:
            return
        if outcome.status != "completed":
            # A turn whose provider failed after a tool had answered returns rather than
            # raises, and so does one cut short; neither makes the call, and what it
            # dispatched waits in unassigned as the exits that raise park it.
            self._park_task_board(key, turn_added, turn_at, turn_id)
            return
        dispatches = turn_dispatches(turn_added)
        if outcome.last_tools is None or not window:
            return
        if not should_run(outcome.status, dispatches, silent=silent):
            return
        tools, model = outcome.last_tools, outcome.last_model or self.model
        # The turn's own effort, None included, as the turn sends it: a key left out
        # lets the provider fill it from the copy frozen at its construction.
        effort = outcome.last_effort
        # A turn whose array lacked the tool -- withheld by a deploy's disabledTools --
        # leaves the model nothing to answer the instruction with.
        if not any((t.get("function") or {}).get("name") == TOOL_NAME for t in tools):
            return

        async def call(rows: list[dict], mode: PostTurnCallMode) -> LLMResponse:
            with _llm_purpose("task_board"), usage_context.bind(key):
                request_tools = repair_tools(tools, mode) if mode in ("update", "carry") else tools
                call_messages, call_tools, call_model = await self.strategies.before_llm_call(
                    rows, request_tools, model
                )
                return await self.provider.chat_with_retry(
                    messages=_without_tool_ok(merge_mid_turn(call_messages, replay=True)),
                    tools=call_tools,
                    model=call_model,
                    fallback_models=fallback_models,
                    reasoning_effort=effort,
                    tool_choice={"type": "function", "function": {"name": TOOL_NAME}} if mode == "named" else None,
                )

        async def summarize(rows: list[dict]) -> str:
            with _llm_purpose("task_board"), usage_context.bind(key):
                call_messages, _, call_model = await self.strategies.before_llm_call(rows, [], model)
                response = await self.provider.chat_with_retry(
                    messages=_without_tool_ok(call_messages),
                    tools=[],
                    model=call_model,
                    fallback_models=fallback_models,
                    # A recall summary is mechanical, not the turn's own work.
                    reasoning_effort=RECALL_SUMMARY_REASONING_EFFORT,
                )
            return "" if response.finish_reason == "error" else response.content or ""

        message_tool = self.tools.get("message")
        answered = message_tool.answered_calls_in_turn if isinstance(message_tool, MessageTool) else frozenset()

        task = asyncio.create_task(
            run_post_turn(
                board,
                session_key=key,
                call=call,
                window=list(window),
                dispatches=dispatches,
                turn_at=turn_at,
                turn_id=turn_id,
                now_ms=board.now_ms,
                generation=board.generation(key),
                reply_rows=turn_added,
                delegated=[handle] if (handle := delegated_handle(delegated)) else [],
                moved_on=moved_on,
                opening=opening,
                mid_turn_messages=[m for m in turn_added if m.get(_MID_TURN_USER_KEY)],
                answered_message_calls=answered,
                summarize=summarize,
            )
        )
        self._consolidation_tasks.add(task)
        task.add_done_callback(self._consolidation_tasks.discard)

    def _save_broken_turn(
        self,
        session: Session,
        messages: list[dict],
        skip: int,
        received_at: str | None,
        streamed: dict[str, str],
        *,
        status: str,
        reason: str | None = None,
        full_detail: str | None = None,
        inbound_original: str | None = None,
        context_used: int | None = None,
        context_parts: dict[str, int] | None = None,
    ) -> None:
        """Persist what a cancelled or failed turn got as far as producing.

        The rows arrive as the model read them: the caller projects the
        attempt's record before handing it over, so a tool body the window
        elided is filed as the preview its calls sent, never the full body.
        The tail of the turn plus two kinds of repair, then one closing marker:

        - an assistant message whose tool calls never got results gains a
          synthetic ``[interrupted]`` result per open call, because a stored
          history with an unanswered tool call is one strict providers reject
          on the next turn;
        - the text that streamed after the last committed message is saved as
          its own assistant message -- it was on the reader's screen, and the
          loop only commits a message once the provider call returns;
        - the marker entry carries ``turn_ended`` so a client can say WHY the
          transcript stops there, and readable text so the model knows the same.
          The two are worded for their own reader: ``turn_ended.reason`` keeps
          the provider's account for the person diagnosing it, while the text
          the model reads back names the category only (see
          ``_marker_failure``).
          ``turn_ended.full_detail`` is the long account beside the bounded
          ``reason``, filed only when there is more to it.
          ``context_used`` is the newest window the turn measured, filed on the
          marker because it is the newest row: a resume reads the window from
          there, and a turn whose calls left no row of their own has no other.
          ``context_parts`` rides beside it, measured on the same request, so
          the card's breakdown survives the same resume.

        ``received_at`` and ``inbound_original`` describe the turn's question,
        which ``_process_message`` files before the attempt starts and hands
        this one a ``skip`` that begins after it: both arrive as None from
        there. They stay on the signature because what this rescues is the tail
        of an arbitrary message list, and a caller whose list still opens on an
        unfiled inbound needs them the way the healthy path does -- a hook's
        ``modified_content`` rewrite shapes only what the model saw, and a
        cancelled turn must not be the door through which the rewritten
        envelope enters the persisted history.

        The row just before ``skip`` rides the save when it now holds replay-only
        rows: the attempt's scaffolding after the question has to reach the row
        the question was filed as, or the next turn replays bytes the model never
        received.

        Never raises: this runs on the way out of a dying turn, and a rescue
        that throws replaces one loss with another.
        """
        try:
            from raven.context_engine.runtime_context import WIRE_AFTER_FIELD
            from raven.session.manager import repair_dangling_tool_calls

            _attach_wire_after(messages, start=skip - 1)
            start = skip - 1 if 0 < skip <= len(messages) and messages[skip - 1].get(WIRE_AFTER_FIELD) else skip
            tail: list[dict] = [dict(m) for m in messages[start:]]
            tail = repair_dangling_tool_calls(tail)
            text = (streamed.get("text") or "").strip()
            # A recovery row does not count as committed: it is scaffolding that is
            # dropped below, and the partial of a cut answer is one -- a continuation
            # that died before saying anything leaves the reader's words as exactly
            # that row's text.
            if text and not any(
                m.get("role") == "assistant"
                and not m.get("_recovery_synthetic")
                and str(m.get("content") or "").strip() == text
                for m in tail
            ):
                partial: dict[str, Any] = {"role": "assistant", "content": streamed["text"]}
                if (thought := (streamed.get("thought") or "").strip()) and not any(
                    str(m.get("reasoning_content") or "").strip() == thought for m in tail
                ):
                    partial["reasoning_content"] = streamed["thought"]
                tail.append(partial)
            word = "cancelled by the user" if status == "cancelled" else f"failed: {_marker_failure(reason)}"
            marker: dict[str, Any] = {
                "role": "assistant",
                "content": f"(turn {word})",
                "turn_ended": {
                    "status": status,
                    **({"reason": reason} if reason else {}),
                    **({"full_detail": full_detail} if full_detail else {}),
                },
            }
            if context_used:
                marker[_CONTEXT_USED_KEY] = context_used
                if context_parts:
                    marker[_CONTEXT_PARTS_KEY] = dict(context_parts)
            tail.append(marker)
            self._save_turn(session, tail, 0, received_at=received_at, inbound_original=inbound_original)
            self.sessions.save(session)
        except Exception:  # noqa: BLE001 - see docstring
            logger.opt(exception=True).warning("could not persist the broken turn for {}", session.key)

    def _record_inbound(
        self,
        session: Session,
        content: str,
        origin: "Origin | None",
        timestamp: str,
        *,
        trace_id: str | None = None,
    ) -> None:
        """Persist the inbound entry of a turn that answers before ``_save_turn``.

        The personalization flow can reply with a clarifying question and return,
        so the envelope the assembler would have marked is never built and the
        turn's user entry reaches disk from here instead. Both paths that do it
        go through this one, because two copies of the same write is how one of
        them came to be marked and the other not.

        Writes ``origin`` rather than ``_origin``: the underscore exists so a
        mark stays out of the live provider payload until ``_save_turn`` renames
        it, and nothing here is going to a provider.
        """
        entry: dict[str, Any] = {"role": "user", "content": content, "timestamp": timestamp}
        if mark := _runtime_origin(origin):
            entry["origin"] = mark
        if trace_id:
            entry["trace_id"] = trace_id
        session.record(entry)

    def _maybe_annotate_tail(self, session: Session, prev_len: int) -> None:
        """Hand the unannotated tail to the consolidator once enough user turns piled up.

        Detached from the turn, under the consolidator's per-session lock so it
        cannot interleave with the ``/new`` path. The tail is sliced inside the
        lock: a task that waited re-reads the cursor the holder wrote and finds
        nothing left to do. Its cursor is ``annotated_through`` in the session's
        metadata, patched rather than saved so a task that lands mid-turn cannot
        drop keys the turn wrote in between. A session seen for the first time is
        seeded at ``prev_len``, the message count before the turn that just
        ended: history is never back-filled, so an upgraded install or a fork
        does not hand its past to one call, while a new session counts from its
        first turn. Truncation (``clear``, ``undo_last_turn``) moves the cursor
        itself; the clamp here only covers a file edited by hand.
        """
        every = self.memory_config.annotate_every_turns
        if every <= 0:
            return
        # Read here, not in the task: this is the end of a turn, so it is a turn
        # boundary. A task that waited for the lock would otherwise slice to a
        # length the next turn has already grown, ending the tail on a user
        # message whose answer has not arrived.
        end = len(session.messages)
        # Both read here, for the same reason: a task can sit queued behind
        # another annotation on the same session, and a truncation that lands
        # while it waits has already moved the counter by the time it takes
        # the lock. Read together, they describe one moment -- the end of this
        # turn -- and disagree with the session if anything cut it since.
        before = session.truncations

        async def _run() -> None:
            try:
                async with self.memory_consolidator.get_lock(session.key):
                    stored = session.metadata.get("annotated_through")
                    if stored is None:
                        stored = prev_len
                        self._set_annotated_through(session, min(prev_len, len(session.messages)))
                    start = min(int(stored), end, len(session.messages))
                    if start >= end or session.truncations != before:
                        return
                    tail = _turns_a_person_opened(session.messages[start:end])
                    if sum(1 for m in tail if m.get("role") == "user") < every:
                        return
                    # Half the window, the share the token path consolidated
                    # down to. What is left over rides the next qualifying
                    # turn, so the cursor keeps moving and a tail refused for
                    # its size is not retried larger.
                    capped, oversized = _first_turns_within(tail, self.memory_consolidator.context_window_tokens // 2)
                    if len(capped) != len(tail):
                        # Located by identity, not equality: two messages in
                        # one slice can be equal down to the timestamp, and a
                        # search by value would answer with the earlier one,
                        # leaving the cursor short of what was sent.
                        sent = session.messages[start:end]
                        last = next(i for i, m in enumerate(sent) if m is capped[-1]) + 1
                        end_for_this_pass = start + last
                        logger.info(
                            "episodic annotate for {}: tail trimmed to {} of {} messages for this pass",
                            session.key,
                            len(capped),
                            len(tail),
                        )
                    else:
                        end_for_this_pass = end
                    tail = capped
                    wrote = await self.memory_consolidator.consolidate_messages(tail)
                    if not wrote and not oversized:
                        logger.warning("episodic annotate for {} declined; cursor kept at {}", session.key, start)
                        return
                    # The reader may undo or clear while the annotator runs,
                    # and both leave the indices this task sliced against
                    # pointing at other messages. The cursor's value cannot
                    # carry that: a cut below it leaves it alone, and turns
                    # arriving after the cut take the length back past where it
                    # was. The counter moves on every truncation, so it can.
                    if session.truncations != before:
                        logger.info(
                            "episodic annotate for {}: truncated while it ran; cursor left at {}",
                            session.key,
                            session.metadata.get("annotated_through"),
                        )
                        return
                    self._set_annotated_through(session, min(end_for_this_pass, len(session.messages)))
                    if not wrote:
                        # The one refusal the cursor has to absorb: this turn
                        # is larger than the whole budget, so every later pass
                        # would build the same tail and send the same prompt
                        # again. Keeping the cursor here repeats the call
                        # rather than retrying it.
                        logger.warning(
                            "episodic annotate for {} declined a turn larger than the bound; cursor moved past it to {}",
                            session.key,
                            end_for_this_pass,
                        )
                        return
                    await self.memory_consolidator.maybe_refresh_hot_tags()
            except Exception:
                logger.exception("episodic annotate for {} failed", session.key)

        task = asyncio.create_task(_run())
        self._consolidation_tasks.add(task)
        task.add_done_callback(self._consolidation_tasks.discard)

    def _set_annotated_through(self, session: Session, n: int) -> None:
        session.metadata["annotated_through"] = n
        if not self.sessions.append_metadata_patch(session.key, {"annotated_through": n}):
            logger.debug("episodic cursor for {} not persisted: no session file yet", session.key)

    def _save_turn(
        self,
        session: Session,
        messages: list[dict],
        skip: int,
        *,
        inbound_original: str | None = None,
        received_at: str | None = None,
        trace_id: str | None = None,
        final: bool = True,
    ) -> list[str]:
        """Save new-turn messages into session, cutting any tool result still over the char cap.

        The loop hands this method the persisted view of the turn: an over-budget
        tool result already carries the bounded preview the model was sent, and
        the managed file that holds its full body. The character cap below is the
        fallback for a result that never passed through the loop -- a turn whose
        attempt died before its last iteration, or an entry a caller files
        directly -- so the model and the replay still read the same bytes on the
        paths the loop completed.

        Returns the ``_row_id`` of every row it appended, so the turn can tell
        which of its rows are already on disk. A row already there that this
        write replaces in place is not one of them: the turn did not write it,
        and the rerun cut takes back exactly what the turn wrote.

        ``received_at`` is the wall clock at which the turn's inbound message
        arrived, and it is the opening write that passes one: the turn's other
        writes run after work that took time, so stamping every entry "now"
        would give the user message and the final answer the same timestamp --
        and a restored transcript reads the gap between those two as the turn's
        duration. ``trace_id`` travels with it and marks the same entry, so a
        selection of turns can find each turn's messages in the record.
        """
        # Deferred: ``raven.context_engine`` imports back out of this tier.
        from raven.context_engine.runtime_context import (
            RUNTIME_CONTEXT_FIELD,
            RUNTIME_CONTEXT_KEY,
            WIRE_CONTENT_FIELD,
            carries_runtime_context,
            has_agent_roster_notice,
        )
        from raven.context_engine.scratch import TURN_SCRATCH_KEY
        from raven.utils.image_store import IMAGE_REFS_KEY, capture_images
        from raven.utils.wire import RECALLED_ITEMS_KEY, TURN_SCRATCH_PARTS_KEY

        # Both exits that persist a turn come through here, so a question noted
        # on the turn is filed once whichever exit runs. The early inbound write
        # also comes through, before any question, and files nothing. A turn the
        # session list and the ACP replay take back whole files none: a notice
        # after its marker would outlive the take-back as an orphan.
        if final and not _taken_back_whole(messages, skip):
            _file_unanswered(messages, skip)
        # Read off the list rather than written into it: the rows before ``skip``
        # include the history this turn opened with, which the live window
        # shares with the provider call.
        wire_after = _wire_after_rows(messages)
        written_ids: list[str] = []
        already_filed, batch = _filing_batch(session, messages, skip)
        filed_contents = getattr(session, "_filed_contents", None)
        inbound_filed = getattr(session, "_inbound_filed", None)
        first_user_pending = received_at is not None
        # The turn's first user entry is the inbound message; hooks and
        # participants may have rewritten what the model saw (a memo prepended,
        # a reminder or a staging block appended). The display form keeps the
        # words the user sent, and the rewritten body is filed beside it as the
        # wire form, which every later turn replays. That is deliberate: the
        # next request opens with the bytes this one sent, so the provider's
        # cached prefix runs past this question. The cost is that each turn's
        # rewrite stays in the history for good -- the history grows by one
        # rewrite a turn, and text written for one turn is read again in every
        # turn after it. Block-shaped inbounds pass through as built: a list
        # keeps its hook text and attachment notes in the display row, because
        # replacing it with the string inbound would lose the image placeholders
        # and their refs. Only a string inbound's display is restored to the
        # user's words.
        inbound_rewrite_pending = inbound_original is not None
        for m in batch:
            # The identifier a later turn_meta names this row by. Kept on the
            # live dict too: the turn's stamps land on these objects, and the
            # file already holds a copy.
            if not m.get("_row_id"):
                m["_row_id"] = uuid4().hex[:16]
            row_id = str(m["_row_id"])
            stored = already_filed.get(row_id)
            entry = _with_wire_after(m, wire_after)
            role, content = entry.get("role"), entry.get("content")
            # This row was filed in the user's words before a hook's view was
            # stripped. Preparing it again must strip the same view, not file
            # the memo or the reminder over what the user sent. It is restored
            # below, after the sent form is read: the row is prepared from the
            # live one (as on the opening write, where nothing is restored
            # yet), so the wire form it keeps is the body the model received.
            restored = inbound_filed.get(row_id) if stored is not None and inbound_filed else None
            if role not in ("tool", "user") and isinstance(content, list):
                # The two paths below archive a picture's bytes; a row of any
                # other role keeps no refs, so it gets the placeholder-only
                # projection. Inline images must never reach the display
                # content: a single one adds megabytes that are then replayed
                # on every resume and re-fed to the model, and unlike a code
                # bug that is not revertible once written.
                content = entry["content"] = _strip_inline_images(content)
            if first_user_pending and role == "user":
                entry.setdefault("timestamp", received_at)
                if trace_id:
                    entry["trace_id"] = trace_id
                first_user_pending = False
            entry.pop(TURN_LOG_KEY, None)
            entry.pop(OPENING_KEY, None)
            slot_parts = entry.pop(TURN_SCRATCH_PARTS_KEY, None)
            recalled = entry.pop(RECALLED_ITEMS_KEY, None)
            runtime_lines = entry.pop(RUNTIME_CONTEXT_KEY, None)
            # Whether the model's own view carried the envelope. A hook can
            # rewrite the assembled question past it (or remove it), so this is
            # read from the live body, not from the display form the save keeps.
            saw_runtime = bool(runtime_lines) and carries_runtime_context(content, runtime_lines)
            sent_scratch: tuple[str, int] | None = None
            if (scratch := entry.pop(TURN_SCRATCH_KEY, None)) and role == "user":
                # The turn scratch (recalled memory, routed skills) is filed
                # beside the user's words, never in them: every reader of
                # ``content`` -- the transcript, memory extraction, the store --
                # must not take recall for something the user said. Cut before
                # the rewrites below, which compare against the words.
                content, sent_scratch = _cut_sent_scratch(content, scratch)
                if content is None:
                    continue
                entry["content"] = content
            if entry.get("_recovery_synthetic"):
                continue  # #1a synthetic recovery nudge — never persist scaffolding
            if entry.get(ATTACHED_IMAGE_KEY):
                # Already filtered upstream; kept because this is the last gate
                # before a write that cannot be undone, unlike the code above it.
                continue
            if role == "assistant" and not content and not entry.get("tool_calls"):
                continue  # skip empty assistant messages — they poison session context
            if turn_origin := entry.pop(_ORIGIN_KEY, None):
                entry["origin"] = turn_origin
            if delegated := entry.pop(_DELEGATED_KEY, None):
                # Same rename as the origin below, for the same reason: without
                # it a reload draws a delegated result as a question the user
                # asked, fence and all. The origin says WHO opened the turn;
                # the delegated identity says WHICH run came back, so the two
                # coexist.
                entry["delegated"] = delegated
            if entry.pop(_MID_TURN_USER_KEY, None):
                # Same rename as the origin above: the underscore kept it out of
                # the provider payload, the plain name is what session.resume
                # puts on the wire so a reload draws this message inside the
                # turn it was merged into rather than as one of its own.
                entry["mid_turn"] = True
            if notice := entry.pop(_NOTICE_KEY, None):
                # Same rename as the diff below, for the same reason. Without
                # it a reload draws this runtime prose as the model's answer,
                # so the live view and the restored one disagree about who
                # spoke.
                entry["notice"] = notice
            if entry.pop(_SILENT_KEY, None):
                # Same rename as the notice above, for the same reason: without
                # it a reload cannot tell a marker the model wrote from an answer.
                entry["silent"] = True
            if entry.pop(_REPLIED_VIA_TOOL_KEY, None):
                # Same rename again: a stored reader asks whether the message tool
                # answered the turn, and only the live turn could tell.
                entry["replied_via_tool"] = True
            if tool_diff := entry.pop(_TOOL_DIFF_KEY, None):
                # Renamed for storage: the private spelling kept it out of the
                # live provider payload, the plain one is what session.resume
                # maps onto the wire so a reloaded page can renumber the change.
                entry["diff"] = tool_diff
            if tool_removed := entry.pop(_TOOL_FILE_REMOVED_KEY, None):
                # Renamed for storage for the same reason as the diff above: the
                # plain name is what session.resume puts on the wire, so a
                # reloaded page draws the deletion the live view drew.
                entry["file_removed"] = tool_removed
            if tool_written := entry.pop(_TOOL_FILE_WRITTEN_KEY, None):
                # Renamed for storage for the reason the removals above are: what
                # a command wrote has no other record, so without this a reloaded
                # page shows a turn whose commands changed nothing.
                entry["file_written"] = tool_written
            if tool_metadata := entry.pop(_TOOL_METADATA_KEY, None):
                entry["metadata"] = tool_metadata
            entry.pop(_TOOL_OK_KEY, None)
            # Provenance of pictures is turn-only; the pictures are filed below.
            entry.pop(IMAGE_SOURCES_KEY, None)
            attached_notice = entry.pop(ATTACHED_NOTICE_KEY, None)
            # The body the model was sent, before the save rewrites the display
            # form. The runtime block is not part of it; the replay joins that
            # back from its own field.
            wire_content: Any = _wire_content_for_row(role, content)
            # A withdrawn picture's note is filed without this turn's reasons: on
            # the tool-result transport the message outlives the turn, and a
            # resumed session would otherwise replay "this turn's pictures outgrew
            # their budget" as current.
            if isinstance(content, list):
                content = entry["content"] = [
                    {**part, "text": filed_image_note(part["text"])}
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
                    else part
                    for part in content
                ]
            for private_key, stored_key in (
                (_REASONING_MS_KEY, "reasoning_ms"),
                (_TOOL_DURATION_MS_KEY, "duration_ms"),
                (_CONTEXT_USED_KEY, "context_used"),
                (_CONTEXT_PARTS_KEY, "context_parts"),
            ):
                # Renamed for the same reason as the diff above. A duration or a
                # window reading is a property of the part it measures, so it is
                # written down with it: a clock started when a page loads, or a
                # count of the stored log, can only ever guess.
                if (took := entry.pop(private_key, None)) is not None:
                    entry[stored_key] = took
            if role == "tool":
                # A multimodal result is archived before the cap, which passes
                # a list through unchanged; the loop already bounded what the
                # model read, and the cap is the fallback for a body that never
                # passed through it.
                content = _archive_tool_images(entry, content)
                entry["content"] = cap_tool_result(content, self._TOOL_RESULT_MAX_CHARS)
                _file_attached_notice(entry, attached_notice)
            elif role == "user":
                if isinstance(content, str) and content.startswith(ContextBuilder._RUNTIME_CONTEXT_TAG):
                    # Strip the runtime-context prefix, keep only the user text.
                    # The filed wire form starts at the body after the envelope,
                    # not at the envelope: assembly rebuilds it every turn, so
                    # storing the sent envelope would replay a stale one. A
                    # rewrite a hook makes *inside* the envelope, or a whole
                    # duplicated envelope, is therefore outside what this form
                    # captures -- a known limit, accepted because the
                    # alternative files the rebuilt envelope.
                    parts = content.split("\n\n", 1)
                    if len(parts) > 1 and parts[1].strip():
                        entry["content"] = parts[1]
                        wire_content = parts[1]
                    else:
                        continue
                files_the_inbound = inbound_rewrite_pending
                if files_the_inbound:
                    inbound_rewrite_pending = False
                    if isinstance(entry.get("content"), str) and entry["content"] != inbound_original:
                        # The user's own words, without what assembly put
                        # around them -- and without the attachment notes
                        # assembly appended. The record goes with them: a mark
                        # whose text is no longer in the message would count
                        # files the next request never carried.
                        entry["content"] = inbound_original
                        entry.pop(ATTACHMENT_NOTES_KEY, None)
                if isinstance(content, list):
                    filtered, image_refs = capture_images(content, drop=_is_runtime_context_block)
                    if not filtered:
                        continue
                    entry["content"] = filtered
                    if image_refs:
                        entry[IMAGE_REFS_KEY] = image_refs
                if files_the_inbound and inbound_filed is not None:
                    # The form this write files, not the words the user typed:
                    # a question carrying a picture is filed as blocks and a
                    # placeholder, and the closing write prepares the row again
                    # from the live one. Handed back the string, it would
                    # rewrite a multimodal question as text and lose the
                    # placeholder.
                    inbound_filed[row_id] = entry.get("content")
            if restored is not None:
                # Back to the display form now that the sent form is read: the
                # wire body above is the live row's, so restoring first would
                # leave nothing for it to be read from on a string inbound.
                entry["content"] = restored
                entry.pop(ATTACHMENT_NOTES_KEY, None)
            _file_wire_content(entry, wire_content)
            # Filed beside the user's words only when the model saw the block
            # and the form that will replay does not already carry it. A hook
            # that rewrote the envelope away must not get one invented on the
            # next turn, and a hook that moved it into the wire body already
            # has it. A roster notice keeps its record as provenance even when
            # the wire body already carries the block.
            replayed_form = entry[WIRE_CONTENT_FIELD] if WIRE_CONTENT_FIELD in entry else entry.get("content")
            if (
                role == "user"
                and runtime_lines
                and saw_runtime
                and (
                    has_agent_roster_notice(runtime_lines) or not carries_runtime_context(replayed_form, runtime_lines)
                )
            ):
                entry[RUNTIME_CONTEXT_FIELD] = runtime_lines
            else:
                entry.pop(RUNTIME_CONTEXT_FIELD, None)
            _file_turn_scratch(entry, sent_scratch, slot_parts, recalled)
            if stored is not None:
                self._refile_stored_row(session, row_id, entry, stored)
                continue
            entry.setdefault("timestamp", self._now_fn().isoformat())
            session.record(entry)
            if filed_contents is not None:
                filed_contents[row_id] = _row_digest(entry)
            if entry.get("_row_id"):
                written_ids.append(str(entry["_row_id"]))
        session.updated_at = self._now_fn()
        return written_ids

    def _refile_stored_row(self, session: Session, row_id: str, entry: dict, stored: dict) -> bool:
        """Replace a filed row whose turn-side content has changed.

        The image window rewrites a row in place after it reached disk -- a
        withdrawn picture becomes a note -- so an append boundary past it would
        keep the first version in the transcript. The stored row is replaced by
        its new form under the same identifier, and the file is rewritten on the
        next save. False when the content is unchanged or the stored copy is no
        longer in this session.
        """
        digest = _row_digest(entry)
        filed = getattr(session, "_filed_contents", None)
        if filed is None or filed.get(row_id) == digest:
            return False
        at = next((index for index, row in enumerate(session.messages) if row is stored), None)
        if at is None:
            return False
        entry.setdefault("timestamp", stored.get("timestamp") or self._now_fn().isoformat())
        session.messages[at] = entry
        filed[row_id] = digest
        session._refile_rows = True
        return True

    async def _run_turn(
        self,
        req: TurnRequest,
        emit: Emit,
        drain: Drain,
        *,
        stream: bool = True,
        usage_sink: dict[str, Any] | None = None,
        text_sink: dict[str, Any] | None = None,
        reply_awaited: bool = False,
    ) -> "TurnOutcome":
        """Spine-native turn entry: consume a TurnRequest, fan the agent's output
        onto the single ``emit``, return a TurnOutcome. Collapses the legacy
        output paths (a str return + the five callbacks) onto one boundary.

        Named ``run_turn`` rather than ``run``: ``run`` is the runtime keep-alive
        (executor / debug server / MCP up, then idle). A spine runner calls the
        public ``run_turn`` to satisfy the TurnRunner protocol.

        ``stream`` is the reply-assembly switch: a streaming outlet (TUI) wires
        it True so the reply goes out as StreamDelta and dissolves with no
        trailing Text; a non-streaming outlet (REPL) wires it False so the reply
        is one Text. It gates both LLM callbacks (the loop streams when either is
        wired) and the message-tool routing, so the whole reply travels one way.

        Exceptions propagate so the lane turns them into TurnFailed — run_turn
        does not catch sandbox-init to return an error string (the legacy direct
        path did; the spine surfaces it as a TurnFailed event instead).

        ``usage_sink`` lets a caller observe the turn's full token accounting
        (cost / context, richer than the three-field LoopOutcome.usage): pass a
        dict and it is filled. The TUI passes one to attach the rich usage to
        message.complete; the REPL omits it and uses LoopOutcome.usage.

        ``text_sink`` is its sibling for the reply text: pass a dict and the
        final reply lands in text_sink["text"] (the reply still goes out via
        emit — this is an observation copy, not a second delivery). cron passes
        one so its system event can tell the heartbeat what the run produced.
        Both sinks are transitional, to retire together when taps lands (a
        read-only observer of the turn's output).

        ``drain`` pulls user messages injected mid-turn (BusyPolicy.INJECT); it
        is threaded into the agent loop and consumed at the top of each iteration.

        ``reply_awaited`` is for a caller that waits on the reply's text, as an
        inbound A2A call's peer does: the turn takes no part in the silence
        protocol, so a Silence Marker is delivered as the text it is, whatever
        the request's origin.
        """
        from raven.agent.subagent.direct_chat import DirectChatError
        from raven.proactive_engine.schedulers.cron.tool import CronTool
        from raven.spine.events import (
            EpisodeStart,
            MediaOut,
            Notice,
            NoticeKind,
            Reasoning,
            StreamDelta,
            Text,
            ToolEvent,
            ToolPhase,
            Usage,
        )
        from raven.spine.message import Media
        from raven.spine.runner import TurnOutcome

        cid = req.conversation or f"{req.source.channel}:{req.source.chat_id}"

        # Direct sub-agent turn (direct_target -- see TurnRequest). Deliberately
        # asymmetric with the deliver_text branch below: that one persists to the
        # session before emitting, this one persists nothing. The whole purpose
        # of a direct chat is that the main agent's transcript does not carry it;
        # the turn's evidence is its record directory, and what the main agent
        # eventually learns is the handoff block, not these messages.
        if req.direct_target is not None:
            agent, handle = req.direct_target
            # The lane is this instance's, so that a direct chat runs concurrently
            # with the main agent's turn and with every other instance's. Records,
            # the instance registry and the handoff are the *session's* though --
            # keyed by the lane they would scatter one instance's history into a
            # directory of its own and land the handoff on a conversation nobody
            # reads. The request retains that original session independently.
            from raven.spine import session_key_for

            session_key = session_key_for(req)
            streamed_direct = False

            async def on_direct_delta(text: str) -> None:
                # Text only, never Reasoning: the wire tags an instance on four
                # event types and thinking.delta is not one of them, so a direct
                # chat's reasoning would be rendered into the main transcript.
                nonlocal streamed_direct
                if not text:
                    return
                streamed_direct = True
                await emit(StreamDelta(delta=text))

            try:
                reply, meta = await self.subagents.chat(
                    session_key=session_key,
                    agent=agent,
                    handle=handle,
                    text=req.text,
                    media=req.media,
                    # The session's working directory, the same one this turn's
                    # own tools would get and the same one `spawn` captures. The
                    # binding is not set here -- `workdir.bind` wraps the main
                    # turn body further down, which this branch returns before
                    # reaching -- so it is resolved rather than read. Omitting it
                    # fell back to agent home (`~/.raven/workspace`), which is
                    # raven's memory and skills rather than the work: a direct
                    # chat about the checkout the user is sitting in ran `git
                    # status` against raven's own home and answered about that.
                    workspace=self.session_workdir(session_key),
                    # A non-streaming outlet (the REPL) gets no deltas to
                    # assemble, exactly as it gets none from a normal turn.
                    on_delta=on_direct_delta if stream else None,
                )
            except DirectChatError as exc:
                self._direct_handoff.record(session_key, exc.meta)
                raise
            self._direct_handoff.record(session_key, meta)
            # Same rule as the main path below: what streamed is
            # already on screen, so a closing Text would render the reply twice.
            # An instance whose transport cannot stream never sets the flag and
            # is delivered whole, which is what every direct chat did before.
            if not streamed_direct:
                await emit(Text(content=reply))
            return TurnOutcome(
                usage=Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
                explicit_reply=True,
            )

        # Verbatim delivery (deliver_text — see TurnRequest). Persist before
        # emit, mirroring the normal turn's save-then-reply order, so a save
        # failure never leaves the user a delivered message no turn recorded.
        # The after-turn work a normal turn does in _process_message is reduced
        # to what a no-model delivery needs: backend.store indexes the message;
        # after_turn is a no-op without a turn_id; the history strategy reclaims
        # space on its next assemble.
        if req.deliver_text is not None:
            session = self.sessions.get_or_create(cid)
            msg = {"role": "assistant", "content": req.deliver_text}
            prev_len = len(session.messages)
            self._save_turn(session, [msg], 0)
            added = session.messages[prev_len:]
            self.sessions.save(session)
            self._dispatch_backend_store(cid, added)
            await emit(Text(content=req.deliver_text))
            return TurnOutcome(
                usage=Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
                explicit_reply=True,
            )

        # A direct chat is invisible to the main agent by design, so this is
        # where it finds out one happened: pointers to what was asked and
        # answered, never the text. Take-and-clear, so a segment is reported
        # once. Nothing pending returns immediately -- this runs on every turn.
        handoff = self._direct_handoff.take(cid)
        if handoff is not None:
            req = replace(req, text=f"{handoff}\n\n{req.text}")

        streamed = False
        hook_sink: dict[str, str] = {}
        silence: dict[str, bool | str] = {}

        async def on_token(text: str) -> None:
            nonlocal streamed
            if not text:
                return
            streamed = True
            await emit(StreamDelta(delta=text))

        async def on_reasoning(text: str) -> None:
            if text:
                await emit(Reasoning(content=text))

        async def on_episode(index: int) -> None:
            await emit(EpisodeStart(index=index))

        async def on_tool(phase: str, info: dict[str, Any]) -> None:
            if phase == "start":
                await emit(
                    ToolEvent(
                        phase=ToolPhase.START,
                        tool_call_id=info["tool_call_id"],
                        name=info["name"],
                        arguments=info["arguments"],
                        blocking=bool(info.get("blocking")),
                        display=info.get("display"),
                    )
                )
            else:
                await emit(
                    ToolEvent(
                        phase=ToolPhase.COMPLETE,
                        tool_call_id=info["tool_call_id"],
                        result_preview=info["result_preview"],
                        truncated=info["truncated"],
                        ok=bool(info.get("ok", True)),
                        metadata=info.get("metadata"),
                        diff=info.get("diff"),
                        file_change=info.get("file_change"),
                        file_removed=info.get("file_removed"),
                        file_written=info.get("file_written"),
                    )
                )

        async def on_progress(text: str, tool_hint: bool = False) -> None:
            # Keep the progress/tool-hint distinction so an outlet can gate each on
            # its own config flag (send_progress vs send_tool_hints), as the bus
            # path did — tool-hint text rides NoticeKind.TOOL_HINT, progress rides
            # PROGRESS. Outlets that don't render either eat both kinds anyway.
            if text:
                await emit(
                    Notice(
                        kind=NoticeKind.TOOL_HINT if tool_hint else NoticeKind.PROGRESS,
                        detail=text,
                    )
                )

        async def on_notice(kind: NoticeKind, detail: str) -> None:
            await emit(Notice(kind=kind, detail=detail or None))

        async def _emit_media(paths: list[str]) -> None:
            await emit(
                MediaOut(media=tuple(Media(path=p, mime="application/octet-stream", kind="file") for p in paths))
            )

        # Route the message tool's reply through the token stream so a
        # tool-driven reply streams like the main response; _process_message
        # then returns None, so the boundary below emits nothing for it. The
        # callback is turn-local (a ContextVar in MessageTool), so a concurrent
        # turn cannot clobber this turn's routing — no save/restore needed.
        message_tool = self.tools.get("message")
        if isinstance(message_tool, MessageTool):

            async def _route_to_stream(content: str, media: list[str]) -> None:
                # A message-tool reply can attach media; emit it independently so
                # it is not dropped (_process_message returns None for a tool reply
                # so the boundary below never sees it). The content follows the same
                # stream switch as the main reply: StreamDelta when streaming, one
                # Text otherwise — else a non-streaming outlet would eat the delta.
                if media:
                    await _emit_media(media)
                if text_sink is not None and content:
                    text_sink["text"] = content
                if stream:
                    await on_token(content)
                elif content:
                    await emit(Text(content=content))

            message_tool.set_send_callback(_route_to_stream)

        # A CRON turn must not let the agent schedule new cron jobs mid-run. The
        # CronTool guards via a ContextVar; set it here, in the lane task that runs
        # the turn, so it propagates to the tool — the cron callback sets it in a
        # different task that never reaches this one.
        cron_tool = self.tools.get("cron")
        cron_token = None
        if req.origin is Origin.CRON and isinstance(cron_tool, CronTool):
            cron_token = cron_tool.set_cron_context(True)

        outcome_sink: list[LoopOutcome] = []
        if usage_sink is None:
            usage_sink = {}
        try:
            # Resolve inside the try so a bad persisted override (deleted
            # directory, permission change) still releases the cron token
            # below via the outer finally, instead of stranding it.
            try:
                turn_workdir = self.session_workdir(cid)
            except Exception as exc:
                raise RuntimeError(
                    "Session working directory is invalid; clear this session's working "
                    "directory override from the web UI to recover."
                ) from exc
            # Bind the session's working directory around the whole turn body (not
            # just the _set_tool_context call inside _process_message) so every
            # path-aware tool sees it, including on the exception and cancellation
            # paths below -- workdir.bind's finally always resets the ContextVar.
            from raven.token_wise import usage_context

            with (
                workdir.bind(turn_workdir),
                usage_context.bind(cid, self.sessions.get_or_create(cid).metadata.get("usage_owner", {})),
            ):
                try:
                    await self._start_executor()
                    # Fire and forget: a turn must not wait on a handshake, and
                    # every host that serves turns without run() reaches MCP
                    # through here (the TUI has no other path at all, and this is
                    # also the reconnect after close_mcp and the retry after a
                    # prewarm that failed). Idempotent, so an in-flight connect is
                    # not restarted. Once connected, the reconcile beside it picks
                    # up an out-of-band edit of tools.mcpServers the same way --
                    # the turn boundary is the one place every host passes.
                    self.prewarm_mcp()
                    self.reconcile_mcp_from_live()
                    out = await self._process_message(
                        req,
                        session_key=cid,
                        on_progress=on_progress,
                        on_token_delta=on_token if stream else None,
                        on_reasoning_delta=on_reasoning if stream else None,
                        on_tool_event=on_tool,
                        on_episode_start=on_episode if stream else None,
                        on_notice=on_notice,
                        usage_sink=usage_sink,
                        origin=req.origin,
                        drain=drain,
                        hook_sink=hook_sink,
                        silence=silence,
                        reply_awaited=reply_awaited,
                        outcome_sink=outcome_sink,
                    )
                except AnswerlessTurnError:
                    # A turn the loop gave up on is not a crash: the executor and
                    # the servers it holds are fine, and the next turn needs them.
                    raise
                except Exception as exc:
                    # Marked by ``_llm_call_stream``: the failure came out of this
                    # turn's model call, so it says nothing about the executor and
                    # the servers it holds. Tearing them down here is what lost a
                    # healthy stdio server until the agent restarted.
                    if _is_model_call_fault(exc):
                        raise
                    # Before the executor goes: the prewarm this turn started is
                    # still running, and a stdio handshake inside it is spawned
                    # into that executor. Closing under it lands the server in
                    # `error`, which no reload retries.
                    await self.reap_mcp_prewarm()
                    await self.close_executor()
                    raise
        finally:
            if cron_token is not None and isinstance(cron_tool, CronTool):
                cron_tool.reset_cron_context(cron_token)

        # Single return->emit boundary. MediaOut is independent of the
        # stream and precedes Text (the current order is media-first).
        if out is not None:
            reply_content, reply_media = out
            if reply_media:
                await _emit_media(reply_media)
            if not streamed and reply_content:
                await emit(Text(content=reply_content))
            elif streamed and hook_sink.get("appended"):
                # The reply left as deltas before the after_send chain ran, so what a
                # hook appended -- a deck engine's "Deck: / Preview: / MEDIA:" lines,
                # a nudge -- reached no streaming surface: not the web page, not the
                # TUI, not an ACP client. Sent as one more delta, ahead of
                # message.complete, so the reply the client holds is the reply.
                await emit(StreamDelta(delta=hook_sink["appended"]))
            if text_sink is not None and reply_content:
                text_sink["text"] = reply_content
        silent = silence.get("silent", False) is True
        if silent:
            # Named so a client that drew the reply's think block takes back that and no more.
            shown = silence.get("shown")
            await emit(Notice(kind=NoticeKind.SILENT_TURN, detail=shown if isinstance(shown, str) and shown else None))

        usage = Usage(
            prompt_tokens=int(usage_sink.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage_sink.get("completion_tokens", 0) or 0),
            total_tokens=int(usage_sink.get("total_tokens", 0) or 0),
        )
        # A message-tool reply returns None from _process_message but did reply,
        # so it counts as an explicit reply too, and so do files a tool delivered.
        sent_by_tool = isinstance(message_tool, MessageTool) and message_tool.sent_in_turn
        replied_via_tool = sent_by_tool or silence.get("delivered_files") is True
        outcome = outcome_sink[-1] if outcome_sink else None
        return TurnOutcome(
            usage=usage,
            explicit_reply=out is not None or replied_via_tool,
            silent=silent,
            status=outcome.status if outcome else "completed",
            stopped_by=outcome.stopped_by if outcome else None,
            failure=outcome.failure if outcome else None,
            iterations=outcome.iterations if outcome else None,
            model=outcome.last_model if outcome else None,
        )
