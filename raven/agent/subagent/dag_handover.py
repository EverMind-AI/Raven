"""Extract and render bounded conversation handovers for reassigned DAG nodes."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from html import escape as escape_xml
from pathlib import Path
from typing import Any, Mapping, Sequence

from raven.agent.subagent.dag_store import DagRunStore
from raven.agent.subagent.instance_log import message_rows, transcript_path
from raven.agent.subagent.prompt_errors import DagValidationError
from raven.config.agent_names import canonical_agent_name
from raven.security.trust import wrap_untrusted


@dataclass(frozen=True)
class HandoverTurn:
    agent: str
    user: str
    assistant: str
    steered: bool = False
    """Whether the user row is a steer.

    A steer's provenance is not recorded: the ACP collector writes one for any
    user chunk that differs from the prompt, including a chunk the agent
    process or a remote host emitted. Such a row is carried as data, not as the
    person's words.
    """
    tool_call_texts: tuple[str, ...] = field(default=(), compare=False)
    """Text written on this turn's closing tool-call rows.

    A closing answer written on a tool-call row is not the reply, so such a turn
    reads as ``_NO_ANSWER``. Narration said before a later tool call looks the
    same, so this text proves the attempt finished only when it is the archived
    output of that attempt and no later answer row follows it.
    """
    assistant_texts: tuple[str, ...] = field(default=(), compare=False)
    """Every assistant text row of this turn in order, for archive cross-checks."""


@dataclass(frozen=True)
class RenderedHandover:
    text: str
    carried_turns: int
    omitted_turns: int


@dataclass(frozen=True)
class LoadedHandover:
    turns: tuple[HandoverTurn, ...]
    notices: tuple[str, ...] = ()


class HandoverError(DagValidationError):
    """Required handover history is inconsistent or cannot fit the text limit."""


_ROLE_LABEL = re.compile(r"(?i)(?:\A|(?<=\r)|(?<=\n))([^\S\r\n]*)(user:|assistant:)")
_HANDOVER_TAG = re.compile(r"(?i)<(?=/?handover)")
_HANDOVER_OPEN = re.compile(r"(?i)<handover\b[^>]*>")
_HANDOVER_CLOSE = "</handover>"
_NO_ANSWER = "(no answer)"
_OMITTED_ANSWER = "[answer omitted]"
_RAVEN_NOTICE_MARKER = "\n\n[raven] "
_TRUNCATION_NOTICE = re.compile(
    r"\[raven\] Output truncated: this reply is the first (?P<kept>\d+) of (?P<total>\d+) "
    r"characters \((?P<reason>[A-Za-z_][A-Za-z0-9_]*)=(?P<limit>\d+)\)\. "
    r"The complete output is in this call's record, as out\.md\."
)

# Raven's own words in a rendered handover, never carried content: a placeholder
# for an answer that is missing or dropped by the budget. They stay unfenced --
# fencing them would tell the destination that a raven sentence is data.
_RAVEN_ANSWERS = frozenset({_NO_ANSWER, _OMITTED_ANSWER})


def escape_handover_text(text: str) -> str:
    """Prevent carried text from impersonating a role or handover tag."""
    text = _ROLE_LABEL.sub(lambda match: f"{match[1]}\\{match[2]}", text)
    return _HANDOVER_TAG.sub(lambda _match: "<\\", text)


def _fence_body(text: str) -> str:
    """One escaped carried answer, fenced as the sub-agent output it is.

    The source agent's replies are sub-agent-authored by construction, so they
    reach the destination inside the same nonce-tagged data boundary every other
    sub-agent output crosses (`CONTEXT.md`, the fence rule). Escaping first (at
    the call site) keeps a reply from forging a role line or the handover close;
    the fence then keeps it from reading as an instruction. A raven placeholder
    is not carried content and is left alone.
    """
    if text in _RAVEN_ANSWERS or not text:
        return text
    return wrap_untrusted(text, source="subagent")


def _fence_nested(text: str) -> str:
    """Fence the body of each handover nested in ``text``, without rescanning.

    A single pairing pass rather than one regex over the whole row: the row is
    prompt-sized text a steered author can fill with openers, and a lazy
    open-then-find-close pattern retries from every opener that has no closer,
    which is quadratic on exactly that input. Every scan here starts where the
    previous one stopped; a dangling opener ends the pass once.
    """
    pieces: list[str] = []
    pos = 0
    while True:
        opened = _HANDOVER_OPEN.search(text, pos)
        if opened is None:
            break
        closed = text.find(_HANDOVER_CLOSE, opened.end())
        if closed < 0:
            break
        pieces.append(text[pos : opened.end()])
        pieces.append(wrap_untrusted(text[opened.end() : closed], source="subagent"))
        pos = closed
    pieces.append(text[pos:])
    return "".join(pieces)


def _carried_user(text: str) -> str:
    """One carried user row, with any handover nested inside it fenced as data.

    A moved node's dispatched prompt is itself a handover, and the conversation
    log keeps it verbatim: its assistant lines are sub-agent output that would
    otherwise travel into the next destination as the user's own words. Fencing
    the nested block -- not the whole row -- leaves the task, the person's and
    the main agent's words outside the fence, which is what keeps them readable
    as instructions.
    """
    return escape_handover_text(_fence_nested(text))


def _carried_user_row(turn: HandoverTurn) -> str:
    """One user line as it reaches the destination.

    A steer row is fenced whole. Its provenance is not recorded, and the
    collector writes one for any user chunk that differs from the prompt,
    including a chunk the agent process or a remote host emitted; carrying it
    as the person's words would let that text become an instruction.
    """
    text = _carried_user(turn.user)
    return wrap_untrusted(text, source="subagent") if turn.steered else text


def _text_content(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        blocks = [
            block["text"]
            for block in content
            if isinstance(block, Mapping) and block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        if blocks:
            return "".join(blocks)
    return None


def turns_from_rows(rows: Sequence[Mapping[str, Any]], *, agent: str) -> tuple[HandoverTurn, ...]:
    """Take each user row and its last eligible assistant text from an instance log."""
    turns: list[HandoverTurn] = []
    user: str | None = None
    steered = False
    answer: str | None = None
    tool_texts: list[str] = []
    assistant_texts: list[str] = []
    for row in rows:
        if "_type" in row:
            continue
        role = row.get("role")
        if role == "user":
            if user is not None:
                turns.append(
                    HandoverTurn(
                        agent,
                        user,
                        answer if answer is not None else _NO_ANSWER,
                        steered=steered,
                        tool_call_texts=tuple(tool_texts),
                        assistant_texts=tuple(assistant_texts),
                    )
                )
            user = _text_content(row.get("content")) or ""
            steered = bool(row.get("steer"))
            answer = None
            tool_texts = []
            assistant_texts = []
        elif role == "assistant" and user is not None and row.get("tool_calls"):
            text = _text_content(row.get("content"))
            if text:
                tool_texts.append(text)
                assistant_texts.append(text)
        elif role == "assistant" and user is not None:
            content = _text_content(row.get("content"))
            # Trailing thoughts get a row of their own with no text; it is not the reply.
            if not content and row.get("reasoning_content"):
                continue
            if content is not None and not content.startswith("[failed]"):
                answer = content
                tool_texts = []
                if content:
                    assistant_texts.append(content)
    if user is not None:
        turns.append(
            HandoverTurn(
                agent,
                user,
                answer if answer is not None else _NO_ANSWER,
                steered=steered,
                tool_call_texts=tuple(tool_texts),
                assistant_texts=tuple(assistant_texts),
            )
        )
    return tuple(turns)


async def _read_recorded_follow_ups(store: DagRunStore, node_id: str) -> list[str]:
    """Read follow-ups positionally, so one malformed entry cannot shift a later message."""
    try:
        raw = await store.read_text(store.follow_ups_path(node_id))
    except (FileNotFoundError, KeyError):
        return []
    try:
        recorded = json.loads(raw)
    except ValueError as exc:
        raise HandoverError("handover follow-up history is malformed") from exc
    if not isinstance(recorded, list) or not all(isinstance(message, str) for message in recorded):
        raise HandoverError("handover follow-up history is malformed")
    return recorded


async def read_node_turns(
    store: DagRunStore, node_id: str, *, attempt_agents: Sequence[str]
) -> tuple[HandoverTurn, ...]:
    """Read one logical turn per attempt from the node's own archives."""
    if not attempt_agents:
        raise HandoverError("handover has no recorded attempts")
    try:
        task = await store.read_text(store.prompt_path(node_id))
    except (FileNotFoundError, KeyError) as exc:
        raise HandoverError("handover original prompt is unavailable") from exc
    follow_ups: Sequence[str] = ()
    if len(attempt_agents) > 1:
        follow_ups = await _read_recorded_follow_ups(store, node_id)
    if len(follow_ups) < len(attempt_agents) - 1:
        raise HandoverError("handover follow-up history is incomplete for recorded attempts")
    users = (task, *follow_ups[: len(attempt_agents) - 1])
    turns: list[HandoverTurn] = []
    for attempt, (agent, user) in enumerate(zip(attempt_agents, users, strict=True), start=1):
        try:
            answer = await store.read_text(store.attempt_output_path(node_id, attempt))
        except (FileNotFoundError, KeyError):
            answer = _NO_ANSWER
        turns.append(HandoverTurn(agent, user, answer))
    return tuple(turns)


def read_instance_turns(session_dir: Path, *, agent: str, handle: str) -> tuple[HandoverTurn, ...]:
    """Read visible conversation turns from the source agent's instance log."""
    return turns_from_rows(message_rows(session_dir, agent, handle), agent=agent)


def _instance_log_available(session_dir: Path, *, agent: str, handle: str) -> bool:
    path = transcript_path(session_dir, agent, handle)
    try:
        with path.open(encoding="utf-8") as log:
            records = (json.loads(line) for line in log if line.strip())
            header = next(records)
            if not isinstance(header, dict) or header.get("_type") != "metadata":
                return False
            return all(isinstance(row, dict) and not row.get("_type") and row.get("role") for row in records)
    except (OSError, UnicodeError, ValueError, StopIteration):
        return False


async def _archived_attempt_prompts(store: DagRunStore, node_id: str, *, attempts: int) -> tuple[str, ...] | None:
    """Read every recorded attempt's dispatched prompt, or ``None`` when one is missing."""
    prompts: list[str] = []
    for attempt in range(1, attempts + 1):
        try:
            prompts.append(await store.read_text(store.attempt_prompt_path(node_id, attempt)))
        except (FileNotFoundError, KeyError):
            return None
    return tuple(prompts)


def _attempts_on(prompts: Sequence[str], agents: Sequence[str], agent: str) -> tuple[str, ...]:
    """The archived prompts of the attempts that ran under ``agent``.

    An instance log holds one agent's sessions, so only that agent's attempts
    can be found in it. A node that moved before has earlier attempts in another
    agent's session, and demanding those would report every second hop as an
    incomplete log.
    """
    wanted = canonical_agent_name(agent)
    return tuple(
        prompt
        for prompt, attempt_agent in zip(prompts, agents, strict=True)
        if canonical_agent_name(attempt_agent) == wanted
    )


def _archived_attempt_turns(turns: Sequence[HandoverTurn], prompts: Sequence[str]) -> tuple[int, ...] | None:
    """The log turn of each archived attempt, or ``None`` unless all are there, the latest one last."""
    if not prompts:
        return None
    cursor = 0
    indices: list[int] = []
    for prompt in prompts:
        found = next((index for index in range(cursor, len(turns)) if turns[index].user == prompt), None)
        if found is None:
            return None
        indices.append(found)
        cursor = found + 1
    latest_prompt = prompts[-1]
    # The log carries no attempt identity, so a unique latest prompt followed
    # only by steers of that same attempt is the only proof that this attempt's
    # turn was appended.
    if (
        not all(turn.steered for turn in turns[indices[-1] + 1 :])
        or sum(turn.user == latest_prompt for turn in turns) != 1
    ):
        return None
    return tuple(indices)


def _split_trailing_raven_notices(text: str) -> tuple[str, tuple[str, ...]]:
    """Separate raven's trailing notices from the answer they were appended to."""
    notices: list[str] = []
    while True:
        index = text.rfind(_RAVEN_NOTICE_MARKER)
        if index < 0:
            break
        notices.append(text[index + 2 :])
        text = text[:index]
    notices.reverse()
    return text, tuple(notices)


def _canonical_truncation_notice(kept: int, total: int, limit: int, reason: str) -> str:
    return (
        f"\n\n[raven] Output truncated: this reply is the first {kept} of {total} characters "
        f"({reason}={limit}). The complete output is in this call's record, as out.md."
    )


def _truncated_prefix_matches(body: str, notices: Sequence[str], archived: str) -> bool:
    """Whether a capped reply is the exact canonical prefix of the archived whole."""
    matches = [
        (index, match)
        for index, notice in enumerate(notices)
        if (match := _TRUNCATION_NOTICE.fullmatch(notice.strip())) is not None
    ]
    if len(matches) != 1:
        return False
    index, truncated = matches[0]
    kept = int(truncated["kept"])
    total = int(truncated["total"])
    limit = int(truncated["limit"])
    reason = truncated["reason"]
    if not 0 < kept < total or len(body) != kept:
        return False
    if total != len(archived) or archived[:kept] != body:
        return False
    canonical = _canonical_truncation_notice(kept, total, limit, reason)
    if notices[index].strip() != canonical[2:]:
        return False
    reserved = "".join("\n\n" + notice for notice in notices[index + 1 :])
    expected_kept = limit - len(reserved) - len(_canonical_truncation_notice(limit, total, limit, reason))
    return kept == expected_kept and total + len(reserved) > limit


def _turn_contains_answer(turn: HandoverTurn, archived_body: str, notices: Sequence[str]) -> bool:
    target = archived_body.strip()
    if not target:
        return False
    suppressed = {notice.strip() for notice in notices}
    texts = [text for text in turn.assistant_texts if text.strip() and text.strip() not in suppressed]
    if not texts:
        return False
    stripped = [text.strip() for text in texts]
    return target in stripped or target == "".join(stripped) or target == "".join(texts).strip()


def _answer_matches_archive(logged: str, archived: str, *, ending: HandoverTurn | None = None) -> bool:
    """Whether a logged answer is the archived output, as capped or annotated by raven."""
    if logged.strip() == archived.strip():
        return True
    logged_body, logged_notices = _split_trailing_raven_notices(logged)
    archived_body, archived_notices = _split_trailing_raven_notices(archived)
    if logged_body.strip() == archived_body.strip():
        return True
    if (
        logged_notices
        and not logged_body.strip()
        and archived_body.strip()
        and logged_notices == archived_notices
        and ending is not None
        and _turn_contains_answer(ending, archived_body, logged_notices)
    ):
        return True
    return _truncated_prefix_matches(logged_body, logged_notices, archived_body)


async def _archived_answer_overrides(
    store: DagRunStore,
    node_id: str,
    turns: Sequence[HandoverTurn],
    indices: Sequence[int],
    *,
    agents: Sequence[str],
    source_agent: str,
) -> dict[int, str] | None:
    """Check archived answers against the log, returning tool-call answers to restore.

    Returns ``None`` when the log has no answer for an attempt whose archive
    holds one. A write that stopped between two records leaves every line well
    formed, so only the archive can show that the turn is incomplete.
    """
    wanted = canonical_agent_name(source_agent)
    attempts = [number for number, agent in enumerate(agents, start=1) if canonical_agent_name(agent) == wanted]
    # The span runs to the next attempt's prompt so a steer inside this attempt
    # is visible. Only the attempt's own ending counts: the last of those steers,
    # or the dispatched prompt when none follows it.
    ends = (*indices[1:], len(turns))
    overrides: dict[int, str] = {}
    for attempt, index, end in zip(attempts, indices, ends, strict=True):
        ending_index = _attempt_ending_index(turns, index, end)
        ending = turns[ending_index]
        try:
            archived = await store.read_text(store.attempt_output_path(node_id, attempt))
        except (FileNotFoundError, KeyError):
            continue
        expected = archived.strip()
        if not expected:
            continue
        if ending.assistant != _NO_ANSWER and _answer_matches_archive(ending.assistant, archived, ending=ending):
            continue
        # The archived output is the attempt's last message, so only the closing
        # tool-call row on that same ending, carrying exactly that text, proves
        # the attempt finished.
        if ending.tool_call_texts and ending.tool_call_texts[-1].strip() == expected:
            overrides[ending_index] = archived
            continue
        return None
    return overrides


def _attempt_ending_index(turns: Sequence[HandoverTurn], index: int, end: int) -> int:
    """Index of the turn that can hold this attempt's own closing evidence.

    Steers belong to the attempt, and the closing answer sits on the last of
    them. Narration flushed onto the dispatched prompt before that steer is
    not the ending. A later user row that is not a steer is another
    conversation on the same instance, and its reply is not this attempt's.
    """
    ending = index
    for position in range(index + 1, end):
        if not turns[position].steered:
            break
        ending = position
    return ending


async def load_handover_turns(
    store: DagRunStore,
    node_id: str,
    *,
    session_dir: Path | None,
    source_agent: str,
    source_instance: str | None,
    attempt_agents: Sequence[str],
) -> LoadedHandover:
    """Select the source conversation, disclosing incomplete instance history."""
    if not attempt_agents:
        raise HandoverError("handover has no recorded attempts")
    if source_instance is None:
        return LoadedHandover(await read_node_turns(store, node_id, attempt_agents=attempt_agents))
    if session_dir is not None and _instance_log_available(session_dir, agent=source_agent, handle=source_instance):
        turns = read_instance_turns(session_dir, agent=source_agent, handle=source_instance)
        if turns:
            prompts = await _archived_attempt_prompts(store, node_id, attempts=len(attempt_agents))
            own = _attempts_on(prompts, attempt_agents, source_agent) if prompts is not None else ()
            indices = _archived_attempt_turns(turns, own)
            if indices is not None:
                overrides = await _archived_answer_overrides(
                    store, node_id, turns, indices, agents=attempt_agents, source_agent=source_agent
                )
                if overrides is not None:
                    if overrides:
                        turns = tuple(
                            replace(turn, assistant=overrides[index]) if index in overrides else turn
                            for index, turn in enumerate(turns)
                        )
                    return LoadedHandover(turns)
    return LoadedHandover(
        await read_node_turns(store, node_id, attempt_agents=attempt_agents),
        (
            "Source instance history distrusted; handover contains only this node's archived attempts and is incomplete.",
        ),
    )


def _inner_block(turns: Sequence[HandoverTurn], retained: set[int], answers: Mapping[int, str]) -> str:
    lines: list[str] = []
    omitted_count = 0
    for index, turn in enumerate(turns):
        if index not in retained:
            omitted_count += 1
            continue
        if omitted_count:
            lines.append(f"[{omitted_count} earlier turns omitted]")
            omitted_count = 0
        lines.append(f"User: {_carried_user_row(turn)}")
        lines.append(f"Assistant: {_fence_body(answers[index])}")
    if omitted_count:
        lines.append(f"[{omitted_count} earlier turns omitted]")
    return "\n".join(lines) + "\n"


def _shorten_middle(answer: str, available: int) -> str | None:
    if len(answer) <= available:
        return answer
    if len(answer) < 3:
        return None
    low, high = 2, min(len(answer) - 1, available)
    best: str | None = None
    while low <= high:
        kept = (low + high) // 2
        omitted = len(answer) - kept
        marker = f"[... {omitted} characters omitted ...]"
        if kept + len(marker) <= available:
            front = (kept + 1) // 2
            best = answer[:front] + marker + answer[-(kept - front) :]
            low = kept + 1
        else:
            high = kept - 1
    return best


def render_handover(
    turns: Sequence[HandoverTurn], *, task: str, to_agent: str, next_message: str, max_chars: int = 128000
) -> RenderedHandover:
    """Keep the exact task and newest turn while fitting the emitted inner block."""
    source = list(turns)
    task_index = next((index for index in range(len(source) - 1, -1, -1) if source[index].user == task), None)
    if task_index is None:
        source.insert(0, HandoverTurn(source[0].agent if source else "", task, _NO_ANSWER))
        task_index = 0
    newest_index = len(source) - 1
    retained = {task_index, newest_index}
    answers = {index: escape_handover_text(turn.assistant) for index, turn in enumerate(source)}

    def block() -> str:
        return _inner_block(source, retained, answers)

    if (
        len(block()) > max_chars
        and task_index != newest_index
        and len(_fence_body(answers[task_index])) > len(_OMITTED_ANSWER)
    ):
        answers[task_index] = _OMITTED_ANSWER
    if len(block()) > max_chars:
        newest_answer = answers[newest_index]
        answers[newest_index] = ""
        minimum = len(block())
        available = max_chars - minimum
        # The answer's fence is part of what the block will hold, so it is
        # reserved before the answer itself is fitted into what is left.
        overhead = len(_fence_body(newest_answer)) - len(newest_answer) if newest_answer else 0
        shortened = _shorten_middle(newest_answer, available - overhead)
        if shortened is None:
            raise HandoverError(
                f"handover required text includes a {len(task)}-character task and needs at least "
                f"{minimum} characters inside the block; limit is {max_chars}"
            )
        answers[newest_index] = shortened
    if len(block()) > max_chars:
        raise HandoverError(
            f"handover required text includes a {len(task)}-character task and needs "
            f"{len(block())} characters inside the block; limit is {max_chars}"
        )

    for index in range(len(source) - 1, -1, -1):
        if index in retained:
            continue
        retained.add(index)
        if len(block()) > max_chars:
            retained.remove(index)
            break

    carried = [source[index] for index in sorted(retained)]
    agents = ", ".join(dict.fromkeys(turn.agent for turn in carried))
    inner = block()
    text = (
        f'<handover from="{escape_xml(agents, quote=True)}" to="{escape_xml(to_agent, quote=True)}" '
        f'turns="{len(carried)}">\n{inner}</handover>\n\n'
        f"[Continuing this conversation. The turns above ran under {agents}; "
        f"you are now {to_agent} picking up where it left off. "
        f"Your next user message follows.]\n\n{escape_handover_text(next_message)}"
    )
    return RenderedHandover(text, len(carried), len(source) - len(carried))
