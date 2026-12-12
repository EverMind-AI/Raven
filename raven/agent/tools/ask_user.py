"""ask_user tool — pause the turn to ask the user a question and await the reply.

Blocking interaction: the registry does NOT wrap this in a timeout (the
injected responder manages its own fail-safe). On execute the tool hands the turn's
conversation_id and the prompt to the broker, which emits a ``clarify.request``
notification and blocks until an inbound answer arrives (or the broker's
fail-safe default fires). The returned answer is rendered as a natural-language
tool result; the loop sees no exception from an unanswered question. A stopped
turn is the exception: cancelling the turn's task while it waits raises
``CancelledError`` out of the call, as it would from any other tool.

A batch shares one deadline rather than one per question, and a call whose
shape would waste the user's time -- a single-option question, a repeated
question, more questions than the cap -- is rejected before anything is
rendered, with a message that steers the next attempt.

``execute`` is serialized against an ACP-relayed sub-agent's own ``ask_user``
round trip via ``question_lock`` (shared with ``raven.acp_client.ask_user`` /
``elicitor``): both routes reach the same broker slot for one conversation_id,
and without the same lock the later of the two forces the earlier one's pending
future to its default -- indistinguishable, downstream, from a genuine timeout.
``ask_direct`` deliberately does not take it: the relayed routes call it while
already holding that lock across their whole exchange, and the lock is not
re-entrant, so taking it here again would wait the whole budget out and answer
empty on every relayed question. Its callers own the serialization.
"""

import asyncio
import json
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from raven.acp_client.asker import held_question
from raven.contracts.asking import QuestionResponder, TimedOutAnswer
from raven.contracts.tool import Tool, ToolResult
from raven.permissions.turn import current_tool_call_id, note_unanswered

# Last-resort wait for one whole call when the responder exposes no
# ``default_timeout_s`` of its own. The broker machinery ships the same value;
# duplicated rather than imported so this module names no concrete machine.
DEFAULT_TIMEOUT_S = 600.0


# How many times an argument may be JSON-decoded before it is treated as text.
_MAX_JSON_LAYERS = 3


def _normalize_questions(raw: Any, *, strict_json: bool = False) -> list[dict[str, Any]]:
    """Coerce the model's ``questions`` argument into the documented shape.

    Models routinely emit an array-typed argument as a JSON *string*, and a
    string is iterable, so every ``entry.get(...)`` below would raise
    ``AttributeError`` on a character. That escapes as far as the scheduler and
    kills the whole turn, leaving the user with no reply at all -- so parse what
    was plainly meant and drop what cannot be read, rather than trusting the
    declared schema.
    """
    try:
        raw = _loads(raw, strict_json=strict_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"questions is not valid JSON: {exc}") from exc
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    entries = [q for q in raw if isinstance(q, dict)]
    if entries:
        return entries
    # Nothing object-shaped in the list at all: the model wrote its questions as
    # plain strings. Dropping them returned "requires at least one question" for
    # a question that was perfectly clear, which loses the round for the same
    # kind of formatting quirk this function exists to absorb. Only when no
    # entry is an object, so a mixed list still means "the objects are the
    # questions and the loose string is noise".
    return [{"question": q} for q in raw if isinstance(q, str) and q.strip()]


def _normalize_options(raw: Any, *, keep_unrendered: bool = False) -> list[Any]:
    """Coerce one entry's ``options`` into a list of strings.

    Same declared shape as ``questions`` and the same habit of arriving as a
    JSON string, so it needs the same treatment: iterating a string yields
    characters, and here that reaches the user as one suggested answer per
    letter instead of one per option. A string that is not JSON is one option,
    not its letters.

    ``keep_unrendered`` leaves an object that `_renders_whole` declines as the
    object, for the registry's validator to report; only the model-facing cast
    asks for that, since host-side callers are never validated and must hand
    the broker text.
    """
    if isinstance(raw, str):
        parsed = _loads(raw)
        raw = parsed if parsed is not raw else [raw]
    if raw is None:
        return []
    if not isinstance(raw, list):
        raw = [raw]
    return [o if keep_unrendered and isinstance(o, dict) and not _renders_whole(o) else option_text(o) for o in raw]


_OPTION_TEXT_KEYS = ("option", "label", "text", "value", "title", "name")
_RENDERED_KEYS = frozenset((*_OPTION_TEXT_KEYS, "description", "recommended"))


def _renders_whole(option: dict[str, Any]) -> bool:
    """Whether an option uses only the kernel's accepted rendering fields.

    It reads a name, a description and a flag. Live runs also nested a
    question-level field one level too deep -- a ``question`` on each option, the
    real choices in an ``options`` list inside one -- and rendering those
    dropped exactly what the model meant, so the user was asked something it
    never wrote. An object with neither a name nor a description has no words to
    show at all.
    """
    return set(option) <= _RENDERED_KEYS and any(
        isinstance(option.get(k), str) and option[k].strip() for k in (*_OPTION_TEXT_KEYS, "description")
    )


def option_text(option: Any) -> str:
    """Render an option label for the kernel and product tools.

    The schema says strings; live runs wrote objects instead -- ``{"option": "dark",
    "description": "...", "recommended": true}``, and ``{"description": "...",
    "recommended": false}`` with no name at all -- and ``str()`` put each dict's repr
    on the user's screen as the thing to click. The option is the text under the
    first key that names the answer, with its description after a dash; an object
    that carries only a description is that description. Other fields are not
    rendered. Callers choose whether to accept that loss or reject the object.
    An object with no label or description keeps its historical repr fallback.
    A flag on it is read separately by `_flagged`.
    """
    if not isinstance(option, dict):
        return str(option)
    text = next(
        (option[k].strip() for k in _OPTION_TEXT_KEYS if isinstance(option.get(k), str) and option[k].strip()), ""
    )
    detail = option.get("description")
    detail = detail.strip() if isinstance(detail, str) and detail.strip() else ""
    if text and detail:
        return f"{text} -- {detail}"
    return text or detail or str(option)


def _flagged(raw: Any) -> int | None:
    """The index of the option the model flagged ``recommended`` on the option itself, or None."""
    if isinstance(raw, str):
        raw = _loads(raw)
    if not isinstance(raw, list):
        return None
    for index, option in enumerate(raw):
        if isinstance(option, dict) and option.get("recommended") is True:
            return index
    return None


def _loads(raw: Any, *, strict_json: bool = False) -> Any:
    """``json.loads`` for a string, unchanged for anything else; optionally report invalid JSON.

    The exception list is the point. ``json.loads`` answers deeply nested input
    with ``RecursionError``, which is not a ``ValueError``, so catching only
    ``TypeError``/``ValueError`` let that one escape by exactly the route this
    module exists to close: out of ``display_call``, which only labels a
    transcript row, and on to the scheduler, killing the turn.

    Unwraps repeatedly because the encoding is sometimes applied twice -- a
    JSON string holding a JSON string holding the array -- and one pass leaves
    that as an unusable string. Bounded rather than looped to exhaustion: past
    a couple of layers this is no longer a quirk to absorb, and the bound is
    what keeps a crafted argument from spending the turn on unwrapping.
    """
    for _ in range(_MAX_JSON_LAYERS):
        if not isinstance(raw, str):
            return raw
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            if strict_json:
                raise
            return raw
        except (TypeError, ValueError, RecursionError):
            return raw
        if parsed is raw:
            return raw
        raw = parsed
    return raw


MAX_QUESTIONS = 4
"""Cap on one call. Each question is its own round-trip, so an uncapped
batch is an uncapped number of prompts in front of one user."""

_MAX_HEADER_CHARS = 12


@dataclass(frozen=True)
class _Question:
    """One validated question: what to ask, and what to fall back on."""

    question: str
    header: str
    options: list[str]
    recommended: str
    multi_select: bool


def _dedup(labels: list[str]) -> list[str]:
    seen: set[str] = set()
    return [label for label in labels if not (label in seen or seen.add(label))]


def _prepare(entries: list[dict[str, Any]]) -> tuple[list["_Question"], str]:
    """Validate and normalize the questions, or return why to reject the call.

    Rejection happens before any question reaches a human, so a malformed
    call costs the user nothing and the message is what steers the retry.
    """
    if len(entries) > MAX_QUESTIONS:
        return [], (
            f"Error: ask_user accepts at most {MAX_QUESTIONS} questions per call "
            f"(got {len(entries)}); split them across calls."
        )
    prepared: list[_Question] = []
    seen: set[str] = set()
    for entry in entries:
        question = str(entry.get("question", "")).strip()
        if not question:
            continue
        if question in seen:
            return [], (
                f'Error: ask_user rejected the call -- duplicate question text "{question}". Ask each question once.'
            )
        seen.add(question)
        # A repeated label is a typo with one obvious reading, so drop it; a
        # repeated question would prompt the same human twice, so reject that.
        submitted = _normalize_options(entry.get("options"))
        options = _dedup(submitted)
        if len(options) == 1:
            return [], (
                f'Error: ask_user rejected the call -- question "{question}" has exactly one '
                "option, which is not a decision. Do not retry with a filler second option: "
                "state that single path as the approach you are taking and continue. A question "
                "needs two or more options, or none at all for a free-form answer."
            )
        pick = entry.get("recommended")
        # The index counts the options as submitted, so resolve it before dedup
        # narrows the list. Dedup keeps every distinct label, so the label this
        # resolves to is still one of the choices the surface can mark.
        recommended = (
            submitted[pick]
            if isinstance(pick, int) and not isinstance(pick, bool) and 0 <= pick < len(submitted)
            else ""
        )
        prepared.append(
            _Question(
                question=question,
                header=str(entry.get("header", "")).strip()[:_MAX_HEADER_CHARS],
                options=options,
                recommended=recommended,
                # Meaningless without options to choose among, so a model that
                # set it on a free-form question is silently corrected rather
                # than reaching the broker with a flag the surface cannot use.
                multi_select=bool(entry.get("multi_select")) and bool(options),
            )
        )
    return prepared, ""


def _note_prepared(questions: Any) -> None:
    """Record questions a structurally unavailable call would have asked.

    A call that does not normalize, or that ``_prepare`` rejects, is not one
    of those: there is no question to put to anyone, and the error already
    tells the model to send a different call.
    """
    try:
        entries = _normalize_questions(questions, strict_json=True)
    except ValueError:
        return
    prepared, rejection = _prepare(entries)
    if rejection or not prepared:
        return
    for item in prepared:
        note_unanswered(item.question)


class AskUserTool(Tool):
    """Ask the user a question mid-turn and wait for their answer.

    Wiring: the layer that builds the per-turn tool set must inject a
    :class:`QuestionResponder` (constructor or :meth:`set_broker`) and the turn's
    conversation_id via :meth:`set_context` — the same conversation_id the
    scheduler derives (``req.conversation or f"{channel}:{chat_id}"``).
    """

    blocking_interaction = True

    def __init__(
        self,
        broker: QuestionResponder | None = None,
        conversation_id: str = "",
        timeout_s: float | None = None,
    ) -> None:
        # The broker is the shared transport singleton (not per-turn). The
        # conversation_id is per-turn, so it lives in a ContextVar — a turn runs
        # in its own lane task, so a concurrent turn cannot clobber it. A str is
        # immutable, so a plain set/get is task-isolated without copy-on-write.
        self._broker = broker
        self._cid: ContextVar[str] = ContextVar("ask_user_cid", default=conversation_id)
        # Configured budget for one whole call. It arrives here rather than at
        # the broker because the broker is built before any config is loaded on
        # the TUI transport, and re-reading config there would put a schema
        # failure in the path of the RPC server coming up.
        self._timeout_s = timeout_s
        # A ContextVar, unlike the session-keyed handoff spawn and deliver_files
        # use: their execute may run in a child context, while this tool is a
        # blocking interaction, so the registry awaits execute in the loop's own
        # task and the take_metadata that follows reads it there. A dict keyed
        # by conversation would survive a call whose metadata nobody took and
        # hand that outcome to the next one.
        self._outcome: ContextVar[str | None] = ContextVar("ask_user_outcome", default=None)

    def take_metadata(self) -> dict[str, Any] | None:
        outcome = self._outcome.get()
        self._outcome.set(None)
        return {"ask_user_outcome": outcome} if outcome else None

    def set_broker(self, broker: QuestionResponder | None) -> None:
        """Set the question responder. ``None`` disables the round-trip."""
        self._broker = broker

    def set_context(self, conversation_id: str) -> None:
        """Set the current turn's conversation_id (the broker key, turn-local)."""
        self._cid.set(conversation_id)

    async def ask_direct(
        self,
        prompt: str,
        choices: list[str] | None,
        conversation_id: str,
        timeout_s: float | None = None,
        *,
        index: int = 0,
        total: int = 1,
        batch: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """One host-side question outside a model tool call.

        For host machinery that must confirm with the user before the model
        is even involved, or on behalf of something that has no tool registry
        to look in. Three callers: the graph-level confirm gate, which
        ``AgentLoop._confirm_graph`` puts in front of a whole DAG -- asked
        before the run is billed, so a refusal costs nothing -- the loop's
        ``direct_ask`` grant, through which a plugin tool gate asks from
        inside a tool call, and the turn's `Asker`, through which an ACP
        sub-agent's own question reaches the user.
        Returns ``None`` when the round-trip is structurally unavailable (no
        broker, no conversation) -- the caller decides what that means -- and
        otherwise the user's answer. A timeout comes back as
        :class:`TimedOutAnswer`, a ``str`` subclass whose value is the prompt's
        fail-safe default (normally ``""``); EOF, an undeliverable question and
        an outside cancellation return that default as a plain string.
        Cancelling the calling task itself raises ``CancelledError`` here, as
        the broker does: the caller was stopped, not left unanswered.

        Takes no ``question_lock``: the `Asker` route holds it already, across
        a whole form or round trip, and the lock is not re-entrant. A caller
        that is not under it serializes itself with ``held_question`` (the
        confirm gate and the ``direct_ask`` grant do) so it cannot evict a
        relayed sub-agent's pending question from the broker slot.
        """
        if not self._broker or not conversation_id:
            return None
        return await self._broker.await_question(
            conversation_id,
            prompt=prompt,
            choices=_normalize_options(choices),
            timeout_s=timeout_s,
            index=index,
            total=total,
            batch=batch,
        )

    @property
    def name(self) -> str:
        return "ask_user"

    @property
    def description(self) -> str:
        return (
            "Ask the user one or more questions and wait for their answer — to gather "
            "a preference, clarify an ambiguous request, or decide a choice with real "
            "trade-offs. Reach for it when the answer genuinely depends on the user; "
            "for low-stakes or reversible choices, pick a sensible default instead. "
            "When you can name a few likely answers, pass them as 'options' -- two or "
            "more, or none at all for a free-form question (the user can always type an "
            "answer instead). Point at the one you would pick with 'recommended'. Set "
            "'multi_select' when more than one option can apply at once. Batch "
            f"related questions into one call, up to {MAX_QUESTIONS}; they share one deadline."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "questions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {
                                "type": "string",
                                "description": (
                                    "The full, self-contained question to ask. "
                                    "Phrase it so it stands alone — do not repeat "
                                    "it in a separate title."
                                ),
                            },
                            "header": {
                                "type": "string",
                                "description": (
                                    f"Very short label ({_MAX_HEADER_CHARS} chars or fewer) shown "
                                    "as a chip beside the question, e.g. 'Base branch'. Optional."
                                ),
                            },
                            "options": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": (
                                    "Suggested answers: give two or more, or none at all for a "
                                    "free-form question. One option is not a decision and is "
                                    "rejected. Do not add an 'Other' entry -- the user always "
                                    "has a free-form answer."
                                ),
                            },
                            "recommended": {
                                "type": "integer",
                                "description": (
                                    "0-based index into 'options' of the option you recommend. "
                                    "Omit when you have no preference."
                                ),
                            },
                            "multi_select": {
                                "type": "boolean",
                                "description": (
                                    "Allow the user to choose more than one option; the answer "
                                    "arrives as the chosen options joined with ', '. Only "
                                    "meaningful with 'options'."
                                ),
                            },
                        },
                        "required": ["question"],
                    },
                    "maxItems": MAX_QUESTIONS,
                    "description": f"One to {MAX_QUESTIONS} questions to ask the user",
                }
            },
            "required": ["questions"],
        }

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Normalize before the registry validates, not after it dispatches.

        ``ToolRegistry.execute`` casts, then validates against the declared
        schema, and returns the error without ever calling ``execute``
        (``registry.py:80-85``). ``questions`` is declared ``array`` of
        ``object`` and ``options`` ``array``, so precisely the shapes worth
        absorbing -- the array arriving as a JSON string, an entry that is a
        plain string, ``options`` as a JSON string -- are rejected one step
        before the coercion that would have handled them. Normalizing in
        ``execute`` therefore looked right and never ran on anything.

        This hook is where the registry expects the adjustment, so the schema
        stays honest about what the model should send while a near miss still
        reaches the user. Runs before the registry's schema cast so it can coerce
        the leaves this exposes -- a non-string ``question``, options that are
        not strings -- exactly as it does for a well-formed call. A near miss is
        only what renders without loss: an option object carrying more than a
        name, a description and a flag stays an object, so the validator names
        it rather than the user being shown part of it.
        """
        params = dict(params)
        if "questions" in params:
            entries = []
            for entry in _normalize_questions(params["questions"], strict_json=True):
                entry = dict(entry)
                if "options" in entry:
                    # A flag written on an option is the recommendation when the
                    # model stated no index; read before the options become text.
                    if entry.get("recommended") is None and (flagged := _flagged(entry["options"])) is not None:
                        entry["recommended"] = flagged
                    entry["options"] = _normalize_options(entry["options"], keep_unrendered=True)
                entries.append(entry)
            params["questions"] = entries
        return params

    def display_call(self, args: dict[str, Any]) -> str | None:
        """Show the question itself, not the raw arguments blob. A batch keeps
        every question visible (joined) so the row still says what was asked;
        the UI elides whatever does not fit.

        Keeps its own normalization: this is handed the raw
        ``tool_call.arguments`` at ``loop/main.py`` with no cast or validation
        in between, which is the path that took the whole turn down."""
        entries = _normalize_questions(args.get("questions"))
        questions = [str(q.get("question", "")).strip() for q in entries]
        questions = [q for q in questions if q]
        if not questions:
            return None
        if len(questions) == 1:
            return questions[0]
        return " | ".join(questions)

    async def execute(self, questions: Any, **kwargs: Any) -> "str | ToolResult":
        self._outcome.set(None)
        cid = self._cid.get()
        # A one-shot turn never wires a broker, so this returns before any
        # round trip. The questions are still what the run asked; record the
        # ones that would have been put to someone, then keep the same error.
        if not self._broker or not cid:
            _note_prepared(questions)
            if not self._broker:
                return "Error: ask_user not configured (no question broker)"
            return "Error: ask_user has no conversation context"
        try:
            entries = _normalize_questions(questions, strict_json=True)
        except ValueError as exc:
            return f"Error: ask_user {exc}"
        if not entries:
            return "Error: ask_user requires at least one question"

        prepared, rejection = _prepare(entries)
        if rejection:
            return rejection
        if not prepared:
            return "Error: ask_user requires at least one non-empty question"

        # One budget for the whole batch, not one per question: each question is
        # its own round-trip, so a per-question timeout let three questions hold
        # a turn open for three times the surface's wait.
        budget = float(self._timeout_s or getattr(self._broker, "default_timeout_s", DEFAULT_TIMEOUT_S))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget
        batch = [
            {
                "question": item.question,
                "header": item.header,
                "choices": item.options,
                "recommended": item.recommended,
                "multi_select": item.multi_select,
            }
            for item in prepared
        ]

        told: list[str] = []  # model-facing
        # Human-facing display: one "question -> answer" line per question, so a
        # batch shows which answer belongs to which question. The UI renders each
        # line as its own row.
        picks: list[str] = []
        answered = 0
        missed: list[str] = []
        # Held for the whole batch, not per question, so a multi-question call
        # is never interleaved with an ACP-relayed sub-agent's own question on
        # the same conversation_id -- see the module docstring. The wait for it
        # spends this call's own budget, not a budget of its own: a lock still
        # busy at the deadline leaves ``remaining`` at zero, and every question
        # in the batch answers empty without ever reaching the broker.
        async with held_question(cid, budget):
            for index, item in enumerate(prepared):
                remaining = deadline - loop.time()
                # A spent budget stops the batch rather than opening a fresh wait on
                # every question that is left.
                answer = (
                    await self._broker.await_question(
                        cid,
                        prompt=item.question,
                        choices=item.options,
                        timeout_s=remaining,
                        header=item.header,
                        recommended=item.recommended,
                        multi_select=item.multi_select,
                        index=index,
                        total=len(prepared),
                        batch=batch,
                    )
                    if remaining > 0
                    else TimedOutAnswer("")
                )
                # The broker says why the answer is empty; a later clock read
                # cannot, because the platform's timer may fire inside one
                # coarse resolution tick before this call's deadline.
                timed_out = isinstance(answer, TimedOutAnswer)
                if answer and not timed_out:
                    told.append(f'User answered: "{item.question}" -> "{answer}".')
                    picks.append(f"{item.question} -> {answer}" if len(prepared) > 1 else str(answer))
                    answered += 1
                else:
                    # Naming the option the model recommended is what lets it carry on
                    # the way it intended; without it the only signal is "no answer".
                    hint = f' recommended option was "{item.recommended}";' if item.recommended else ""
                    told.append(f'For "{item.question}": (user did not answer;{hint} proceed with best judgment).')
                    missing = "Timed out waiting for an answer." if timed_out else "No answer received."
                    picks.append(f"{item.question} -> {missing}" if len(prepared) > 1 else missing)
                    missed.append("timed_out" if timed_out else "unanswered")
                    note_unanswered(item.question, tool_call_id=current_tool_call_id())

        # A row-level summary must not claim "no answer" over a batch that did
        # receive one; a mixed batch is partial, and the per-question lines
        # above carry which questions were missed and why.
        if answered and missed:
            outcome = "partial"
        elif missed and all(kind == "timed_out" for kind in missed):
            outcome = "timed_out"
        elif missed:
            outcome = "unanswered"
        else:
            outcome = None
        self._outcome.set(outcome)
        return ToolResult(
            model_text=" ".join(told) + " Continue.",
            display_text=f"answered: {picks[0]}" if len(picks) == 1 and outcome is None else "\n".join(picks),
        )
