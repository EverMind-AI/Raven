"""The two budgets a product may put on a turn: a wall clock, and a rerun.

Both are supplied as data on the turn's hook metadata rather than read from any
config the loop knows, because the loop serves every agent and must not know one
of them. So the first thing each test does is say what a product asked for, and
the last thing several of them check is that an agent asking for nothing is
bounded exactly as it was before either budget existed.

The rerun is the conditional one: a turn that produced no answer is run again
from the original question. It never salvages the failed attempt -- squeezing an
answer out of the wreckage was measured to turn a detectable zero into a
confident wrong one, and to empty this trigger while doing it.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from raven.agent.loop import (
    TURN_ASK_KIND_KEY,
    TURN_BUDGETS_KEY,
    AgentLoop,
    TurnBudgets,
    turn_ask_kind,
    turn_budgets,
    turn_path,
)
from raven.agent.loop.bundles import EngineWiring, HostWiring, ToolWiring, TurnPolicy
from raven.agent.loop.recovery import EMPTY_REPLY_FAILURE, OUTPUT_LIMIT_CONTINUATION
from raven.config.raven import CheckpointConfig, RuntimeConfig
from raven.contracts.loop_hooks import AgentHook, HookDecision
from raven.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from raven.spine.message import ChatType, Source
from raven.spine.turn import AnswerlessTurnError, Origin, TurnRequest


class _Budgeted(AgentHook):
    """A product asking the loop for bounds, the way the research flow does."""

    def __init__(self, **budgets) -> None:
        self._budgets = budgets

    @property
    def name(self) -> str:
        return "Budgeted"

    async def before_user_inbound(self, ctx) -> HookDecision:
        ctx.metadata[TURN_BUDGETS_KEY] = dict(self._budgets)
        return HookDecision()


class _Watches(_Budgeted):
    """A product's hook that also keeps the turn's end record. ``after_send`` is
    handed the turn's own metadata dict, which is where the loop leaves it."""

    def __init__(self, **budgets) -> None:
        super().__init__(**budgets)
        self.turn_end: dict = {}

    async def after_send(self, ctx) -> HookDecision:
        self.turn_end = dict(ctx.metadata.get("turn_end") or {})
        return HookDecision()


class _Present(AgentHook):
    """Registered and does nothing. The turn's metadata record is written for hooks
    to read, so a loop with none has nobody to write it for."""

    @property
    def name(self) -> str:
        return "Present"


class _Scripted(LLMProvider):
    """Answers from a script of attempts, each a fixed list of replies.

    One plan is consumed per attempt and the next begins where the last ended, so
    ``attempts_used`` counts how many times the turn actually ran rather than how
    many calls it made. The seed each plan opened on is recorded, which is how the
    "starts from the question" test reads what the rerun re-ran, and so is the
    reasoning effort each call asked for.
    """

    def __init__(self, *attempts: list[LLMResponse]) -> None:
        super().__init__(api_key="test")
        self._attempts = list(attempts)
        self._plan = 0
        self._step = 0
        self.calls = 0
        self.seeds: list[list[dict]] = []
        self.efforts: list[str | None] = []

    @property
    def attempts_used(self) -> int:
        return self._plan + (1 if self._step else 0)

    async def chat(self, messages, tools=None, model=None, max_tokens=4096, temperature=0.7, **_kw):
        self.calls += 1
        self.efforts.append(_kw.get("reasoning_effort"))
        plan = self._attempts[min(self._plan, len(self._attempts) - 1)]
        if self._step == 0:
            self.seeds.append([dict(m) for m in messages])
        out = plan[min(self._step, len(plan) - 1)]
        self._step += 1
        if self._step >= len(plan):
            self._plan += 1
            self._step = 0
        if isinstance(out, BaseException):
            # Counted before it is raised: an attempt that dies mid-flight is still
            # an attempt that ran, and the tests below read that count.
            raise out
        return out

    def get_default_model(self) -> str:
        return "stub"


#: How many empty replies the loop's own empty-response recovery spends before it
#: gives up: the call and the three resends it allows. A turn that spends them
#: ends with ``status="error"`` and no answer, which is the shape every dead-end
#: test below needs.
_RECOVERY_BUDGET = 4


def _dead() -> list[LLMResponse]:
    """An attempt that answers nothing at all and exhausts empty-response recovery."""
    return [LLMResponse(content="", finish_reason="stop")] * _RECOVERY_BUDGET


def _thinks_and_says_nothing() -> list[LLMResponse]:
    """The same dead attempt, reached through the recovery path that leaves scaffolding.

    A reply that is all reasoning and no body sends recovery down its prefill branch,
    which feeds the model back its own thinking as an assistant message of the loop's
    own making. Six is more than the two prefills and two step-downs recovery will
    spend, so the attempt ends the way ``_dead`` does -- with one of those synthetic
    messages sitting at the end of the list.
    """
    return [LLMResponse(content="", reasoning_content="Let me weigh it.", finish_reason="stop")] * 6


def _answers(text: str) -> list[LLMResponse]:
    return [LLMResponse(content=text, finish_reason="stop")]


def _loop(tmp_path, provider, hooks=(), max_iterations: int = 10) -> AgentLoop:
    loop = AgentLoop(
        provider=provider,
        workspace=tmp_path,
        model="stub",
        policy=TurnPolicy(max_iterations=max_iterations),
        host=HostWiring(hooks=list(hooks)),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=EngineWiring(runtime_config=RuntimeConfig(checkpoint=CheckpointConfig(policy="never"))),
    )

    async def _noop(**_kw) -> None:
        return None

    loop._start_executor = _noop
    loop._connect_mcp = _noop
    return loop


def _req(text: str = "who won?") -> TurnRequest:
    return TurnRequest(
        origin=Origin.USER,
        source=Source(channel="cli", chat_id="c1", sender_id="u", chat_type=ChatType.DM),
        text=text,
    )


async def _run_answerless(agent: AgentLoop, req: TurnRequest | None = None, **kwargs) -> str:
    """Run a turn whose last attempt answers nothing, and return its failure text.

    A turn with no answer fails rather than returning one, so the tests below
    that end on ``_dead()`` read what the turn reported instead of what it
    replied. What each of them is about -- how many attempts ran, and why -- is
    unchanged.
    """
    with pytest.raises(AnswerlessTurnError) as failed:
        await agent._process_message(req if req is not None else _req(), session_key="s1", **kwargs)
    return str(failed.value)


@pytest.mark.asyncio
async def test_a_dead_turn_runs_again_and_the_second_answer_wins(tmp_path):
    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    out = await agent._process_message(_req(), session_key="s1")

    assert out[0] == "Alice Smith won it."
    assert provider.attempts_used == 2, "the turn ran twice"


@pytest.mark.asyncio
async def test_the_rerun_tells_the_reader_the_turn_is_starting_over(tmp_path):
    """The reader has already watched one attempt produce nothing, so silence while
    the whole turn runs again reads as a hang. What the line may not do is name the
    one product that asked for the budget, because the loop serves every agent, or
    call this the first attempt, because the budget allows more reruns than one.
    """
    notes: list[str] = []

    async def _progress(text: str) -> None:
        notes.append(text)

    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await agent._process_message(_req(), session_key="s1", on_progress=_progress)

    spoken = [n for n in notes if "again" in n]
    assert len(spoken) == 1, f"the rerun said nothing, or said it twice: {notes}"
    assert "research" not in spoken[0].lower(), "the loop names no agent"
    assert "first attempt" not in spoken[0].lower(), "nor a rerun number it cannot know"


@pytest.mark.asyncio
async def test_a_live_turn_is_never_re_run(tmp_path):
    """The budget is a ceiling on dead turns, not a repeat count."""
    provider = _Scripted(_answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    out = await agent._process_message(_req(), session_key="s1")

    assert out[0] == "Alice Smith won it."
    assert provider.attempts_used == 1


@pytest.mark.asyncio
async def test_an_agent_that_asks_for_nothing_is_never_re_run(tmp_path):
    """Every other agent on this loop. A dead turn stays dead, exactly as before."""
    provider = _Scripted(_dead())
    agent = _loop(tmp_path, provider)

    failure = await _run_answerless(agent)

    assert provider.attempts_used == 1
    assert failure == EMPTY_REPLY_FAILURE, "the dead turn was reported as it was"


@pytest.mark.asyncio
async def test_switching_it_off_restores_the_old_behaviour(tmp_path):
    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=0)])

    await _run_answerless(agent)

    assert provider.attempts_used == 1


@pytest.mark.asyncio
async def test_the_budget_is_a_ceiling_not_a_loop(tmp_path):
    """Three dead attempts, one retry allowed: the turn stops after the second."""
    provider = _Scripted(_dead(), _dead(), _dead())
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    failure = await _run_answerless(agent)

    assert provider.attempts_used == 2
    assert failure == EMPTY_REPLY_FAILURE, "still dead after the one retry it was allowed"


@pytest.mark.asyncio
async def test_the_retry_starts_from_the_question_not_from_the_wreckage(tmp_path):
    """The whole value of a rerun is a fresh start. Handed the failed attempt's
    transcript it would inherit the dead end it is meant to escape, so the seed is
    copied before the first attempt rather than rebuilt from a list the loop has
    since appended to."""
    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await agent._process_message(_req(), session_key="s1")

    first, second = provider.seeds[0], provider.seeds[-1]
    # Whole messages, not a shape: the seed is copied one dict deep, so a first
    # attempt that reached into one of them would leave the rerun opening on a
    # transcript that matches this on role and length and not on what it says.
    assert second == first, "the rerun opened on something other than the question"
    assert not any(m.get("role") == "tool" for m in second)


@pytest.mark.asyncio
async def test_the_reason_filter_narrows_the_trigger(tmp_path):
    """A product that only wants stranded turns re-run must not get every dead one."""
    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1, dead_end_reasons=["refusal_string"])])

    await _run_answerless(agent)

    assert provider.attempts_used == 1, "no reason matched, so nothing was re-run"


@pytest.mark.asyncio
async def test_a_spent_wall_clock_stops_the_retry(tmp_path, monkeypatch):
    """A turn whose budget is already gone stops with what it has rather than
    starting an attempt that would break on its own first iteration.

    The clock is a counter rather than a wait: one tick per reading, which puts the
    loop's own per-iteration readings inside the budget and the turn-level one past
    it. That split is the whole branch, and it cannot be reached by waiting for real
    seconds in a test.
    """
    ticks = iter(range(1000))
    monkeypatch.setattr(turn_path, "monotonic", lambda: float(next(ticks)))
    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1, wall_clock_seconds=5.0)])

    await _run_answerless(agent)

    assert provider.attempts_used == 1, "the spent clock stopped the rerun"
    # Not vacuous: the first attempt must have run to empty-response exhaustion. If
    # the loop's own clock had cut it short instead, the turn would have wrapped up
    # with an answer and there would have been no dead end to decline to re-run.
    assert provider.calls == _RECOVERY_BUDGET


@pytest.mark.asyncio
async def test_the_rerun_continues_the_turn_s_episode_numbering(tmp_path):
    """``EpisodeStart.index`` is the 0-based step within the TURN, and the loop
    numbers episodes from an iteration count that restarts every time the turn is
    run again. The TUI keys episode rows and their fold state by this index, so two
    attempts numbering from zero would not merely look odd: the rerun's first step
    would collide with the first attempt's and share its rendering state.
    """
    seen: list[int] = []

    async def _episode(index: int) -> None:
        seen.append(index)

    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await agent._process_message(_req(), session_key="s1", on_episode_start=_episode)

    assert provider.attempts_used == 2, "the rerun ran, so both attempts are in there"
    assert seen == list(range(len(seen))), f"the rerun restarted the numbering: {seen}"


@pytest.mark.asyncio
async def test_the_rerun_spends_the_turn_s_clock_not_a_fresh_copy(tmp_path, monkeypatch):
    """Three-second model calls, a thirteen-second budget, and two dead attempts. Given a
    clock per attempt the turn runs to twenty-four seconds -- nearly two budgets -- because
    the first attempt stopped just under the limit and the rerun started a new one. The
    documented overrun is one budget plus at most one iteration, and it is the turn that
    is bounded, not the attempt.

    The clock reads off the work done rather than off how many times it is read, so the
    test says what a model call costs and nothing depends on how often the loop looks.
    """
    provider = _Scripted(_dead(), _dead())
    monkeypatch.setattr(turn_path, "monotonic", lambda: 3.0 * provider.calls)
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1, wall_clock_seconds=13.0)])

    await agent._process_message(_req(), session_key="s1")

    assert provider.attempts_used == 2, "the rerun did start, so the clock was under test"
    # Six calls: the first attempt's four, which reach twelve seconds and die there; the
    # one iteration the rerun was still entitled to begin at twelve, which is the overrun
    # the budget documents; and the wrap-up that overrun produces. Given a clock per
    # attempt the rerun instead receives thirteen fresh seconds, spends its own four
    # calls, and the turn returns at twenty-four.
    assert provider.calls == 6, f"the rerun was handed a fresh budget: the turn ran to {3.0 * provider.calls}s"


@pytest.mark.asyncio
async def test_a_budget_that_is_not_set_does_not_block_the_retry(tmp_path):
    """The other direction of the same branch: no clock is not a spent clock."""
    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await agent._process_message(_req(), session_key="s1")

    assert provider.attempts_used == 2


@pytest.mark.asyncio
async def test_a_spent_wall_clock_wraps_up_rather_than_going_silent(tmp_path):
    """A deadline must not be a way for a turn to end with nothing. It leaves through
    the same wrap-up path the iteration cap uses, so the reader gets the best partial
    answer rather than silence."""
    provider = _Scripted([LLMResponse(content="", finish_reason="stop")])
    agent = _loop(tmp_path, provider, [_Present()])
    meta: dict = {TURN_BUDGETS_KEY: {"wall_clock_seconds": 0.0001}}

    final, _used, _msgs, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "interrupted"
    assert final, "the turn is never silent"
    assert "time limit" in final
    assert meta["turn_end"]["stopped_by"] == "wall_clock"
    assert meta["turn_end"]["wall_clock_budget_s"] == 0


@pytest.mark.asyncio
async def test_a_one_shot_turn_reports_the_window_it_enforced(tmp_path, monkeypatch):
    """A one-shot budget replaces the product's clock, so the turn-end record
    has to name the work window the loop actually ran under."""
    from raven.agent import turn_clock

    now = 1_000.0
    budget = turn_clock.OneShotBudget(now + 30, now + 60, now + 65)
    monkeypatch.setattr(turn_path, "monotonic", lambda: now)
    provider = _Scripted(_answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Present()])
    meta: dict = {}

    with turn_clock.one_shot_budget_scope(budget):
        final, _used, _msgs, outcome = await agent._run_agent_loop(
            [{"role": "user", "content": "who won?"}], hook_metadata=meta
        )

    assert final == "Alice Smith won it."
    assert outcome.status == "completed"
    assert meta["turn_end"]["stopped_by"] is None
    assert meta["turn_end"]["wall_clock_budget_s"] == 60


@pytest.mark.asyncio
async def test_a_one_shot_turn_past_its_work_deadline_reports_zero(tmp_path, monkeypatch):
    """Once the one-shot work deadline has passed, zero is the honest window;
    a negative or stale product clock would misname the bound."""
    from raven.agent import turn_clock

    now = 1_000.0
    budget = turn_clock.OneShotBudget(now - 3, now - 2, now - 1)
    monkeypatch.setattr(turn_path, "monotonic", lambda: now)
    provider = _Scripted(_answers("unused"))
    agent = _loop(tmp_path, provider, [_Present()])
    meta: dict = {}

    with turn_clock.one_shot_budget_scope(budget):
        final, _used, _msgs, outcome = await agent._run_agent_loop(
            [{"role": "user", "content": "who won?"}], hook_metadata=meta
        )

    assert final, "the turn is never silent"
    assert outcome.status == "interrupted"
    assert meta["turn_end"]["stopped_by"] == "wall_clock"
    assert meta["turn_end"]["wall_clock_budget_s"] == 0


@pytest.mark.asyncio
async def test_a_turn_with_no_budget_records_no_stop(tmp_path):
    """Every other agent on this loop: no budget written, nothing bounded, and
    ``stopped_by`` says the model finished on its own."""
    provider = _Scripted(_answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Present()])
    meta: dict = {}

    final, _used, _msgs, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert final == "Alice Smith won it."
    assert outcome.status == "completed"
    assert meta["turn_end"]["stopped_by"] is None
    assert meta["turn_end"]["wall_clock_budget_s"] is None
    assert meta["turn_end"]["attempt"] == 1, "the turn ran once, and the record says which run"


@pytest.mark.asyncio
async def test_the_iteration_cap_names_itself(tmp_path):
    """``stopped_by`` exists because ``status`` cannot answer this: the cap and a
    spent clock both land on ``interrupted`` and both produce a wrap-up that reads
    like an ordinary answer.

    The turn thinks and never answers: each prefill is a step of its own, where a
    resend of an empty reply is the same step asked again and never reaches the cap."""
    provider = _Scripted([LLMResponse(content="", reasoning_content="thinking it over", finish_reason="stop")])
    agent = _loop(tmp_path, provider, [_Present()], max_iterations=2)
    meta: dict = {}

    _final, _used, _msgs, outcome = await agent._run_agent_loop(
        [{"role": "user", "content": "who won?"}], hook_metadata=meta
    )

    assert outcome.status == "interrupted"
    assert meta["turn_end"]["stopped_by"] == "iteration_cap"


@pytest.mark.asyncio
async def test_the_turn_end_record_says_which_attempt_it_counted(tmp_path, monkeypatch):
    """The record holds two scopes at once, deliberately: ``iterations`` is this
    attempt's, because that is what the loop counts, while ``turn_elapsed_s`` spans
    the turn, because that is what the budget bounds. ``attempt`` is what lets a
    reader tell them apart -- one iteration beside twelve seconds otherwise reads as
    a single very slow call.
    """
    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    monkeypatch.setattr(turn_path, "monotonic", lambda: 3.0 * provider.calls)
    hook = _Watches(dead_end_retries=1, wall_clock_seconds=3600)
    agent = _loop(tmp_path, provider, [hook])

    await agent._process_message(_req(), session_key="s1")

    assert hook.turn_end["attempt"] == 2, "the record is the rerun's"
    assert hook.turn_end["iterations"] == 1, "which ran one iteration of its own"
    assert hook.turn_end["turn_elapsed_s"] == 3 * (_RECOVERY_BUDGET + 1), "the dead attempt's calls count"


@pytest.mark.asyncio
async def test_the_turn_end_record_carries_only_scalars_a_reader_keeps(tmp_path):
    """Ints, not floats. An observer chain that keeps values by type drops a float
    without a word, so a budget recorded as one would simply not be there."""
    provider = _Scripted(_answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [_Present()])
    meta: dict = {TURN_BUDGETS_KEY: {"wall_clock_seconds": 3600.5}}

    await agent._run_agent_loop([{"role": "user", "content": "who won?"}], hook_metadata=meta)

    record = meta["turn_end"]
    assert isinstance(record["wall_clock_budget_s"], int)
    assert isinstance(record["turn_elapsed_s"], int)
    assert all(v is None or isinstance(v, (int, str, bool)) for v in record.values())


# --------------------------------------------------------------------------- #
# The terminal seam: what an attempt with a rerun coming does not pay for      #
# --------------------------------------------------------------------------- #


class _Salvages(_Budgeted):
    """A product's terminal gate, which manufactures an answer for a turn that ended
    with none. The research chain's does exactly this and may spend minutes on it, so
    ``costs`` is what one call takes off the turn's clock.
    """

    answer = "Here is what I managed to gather."

    def __init__(self, clock: dict | None = None, costs: float = 0.0, **budgets) -> None:
        super().__init__(**budgets)
        self._clock = clock
        self._costs = costs
        self.calls = 0

    async def terminal_answerless(self, ctx) -> HookDecision:
        self.calls += 1
        if self._clock is not None:
            self._clock["now"] += self._costs
        return HookDecision(short_circuit_result=self.answer)


_FINALIZE_ASK = "[finalize] The research budget for this turn is spent. Write the report now."


def _drafts_then_dies() -> list[LLMResponse]:
    """An attempt that says something once, then answers nothing at all.

    The first reply is what gives a gate an iteration to bounce: ``after_iteration``
    fires on a response, so an attempt that is empty from its first call never
    reaches one, and the ask this file is about would land on the rerun instead of
    on the turn that died.
    """
    return [LLMResponse(content="A first pass.", finish_reason="stop"), *_dead()]


def _names_the_ask(content: object) -> str | None:
    """A product's labeller for its own asks, the way the research flow's is."""
    return "finalize" if str(content or "").startswith("[finalize]") else None


class _AsksOnce(_Budgeted):
    """A product's gate that bounces one iteration with a question of its own.

    The research chain's finalize, checkpoint and verify gates all land this way:
    ``rollback`` with ``rollback_inject``, which the loop appends carrying its
    injected-message marker.
    """

    def __init__(self, ask_kind=None, **budgets) -> None:
        super().__init__(**budgets)
        self._ask_kind = ask_kind
        self.asked = False

    async def before_user_inbound(self, ctx) -> HookDecision:
        await super().before_user_inbound(ctx)
        if self._ask_kind is not None:
            ctx.metadata[TURN_ASK_KIND_KEY] = self._ask_kind
        return HookDecision()

    async def after_iteration(self, ctx) -> HookDecision:
        if self.asked:
            return HookDecision()
        self.asked = True
        return HookDecision(rollback=True, rollback_inject=[{"role": "user", "content": _FINALIZE_ASK}])


@pytest.mark.asyncio
async def test_a_product_that_names_its_ask_can_narrow_the_rerun_to_it(tmp_path):
    """The three names a product can give its asks have to be reachable.

    ``stranded_of`` takes the labeller from the turn's metadata, so a product that
    leaves one there gets its own name for the question the turn died on. Without
    the seam wired every harness ask reads as ``stranded:harness_ask_unknown``, and
    an operator narrowing the rerun to one of them matches nothing -- switching off
    the rerun they meant to narrow.
    """
    hook = _AsksOnce(_names_the_ask, dead_end_retries=1, dead_end_reasons=("stranded:finalize",))
    provider = _Scripted(_drafts_then_dies(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [hook])

    out = await agent._process_message(_req(), session_key="s1")

    assert hook.asked, "the gate never got to ask, so this pins nothing"
    assert provider.attempts_used == 2, "the turn died on the ask but the filter did not match its name"
    assert out[0] == "Alice Smith won it."


@pytest.mark.asyncio
async def test_a_product_that_names_nothing_still_re_runs_on_the_structure(tmp_path):
    """The boolean may not depend on the seam, only the sub-label.

    An agent that leaves no labeller is every other agent on this loop: the ask is
    still recognised structurally, so a rerun budgeted on ``stranded`` alone fires
    exactly as it did before the key existed.
    """
    hook = _AsksOnce(None, dead_end_retries=1, dead_end_reasons=("stranded",))
    provider = _Scripted(_drafts_then_dies(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [hook])

    out = await agent._process_message(_req(), session_key="s1")

    assert provider.attempts_used == 2
    assert out[0] == "Alice Smith won it."


class _Timed(_Scripted):
    """A scripted provider whose calls cost the turn's clock. It lets a test say what
    the research took and what the gate took as two separate numbers, which is the
    whole question when one of them is paid for work about to be discarded.
    """

    def __init__(self, clock: dict, costs: float, *attempts: list[LLMResponse]) -> None:
        super().__init__(*attempts)
        self._clock = clock
        self._costs = costs

    async def chat(self, *args, **kwargs):
        self._clock["now"] += self._costs
        return await super().chat(*args, **kwargs)


@pytest.mark.asyncio
async def test_the_attempt_with_a_rerun_coming_is_not_salvaged_first(tmp_path):
    """Two dead attempts and one gate. The gate is for the turn, not for an attempt
    the turn is about to abandon, so it is offered the second and not the first.
    """
    hook = _Salvages(dead_end_retries=1)
    provider = _Scripted(_dead(), _dead())
    agent = _loop(tmp_path, provider, [hook])

    out = await agent._process_message(_req(), session_key="s1")

    assert provider.attempts_used == 2, "the rerun ran, so there were two seams to offer"
    assert hook.calls == 1, f"the seam fired on both attempts, or on neither: {hook.calls}"
    assert out[0] == _Salvages.answer, "and the attempt with nothing after it kept its salvage"


@pytest.mark.asyncio
async def test_a_salvaged_answer_cannot_empty_the_rerun_s_own_trigger(tmp_path):
    """The stranded test asks whether the trajectory ended on the model's own prose,
    and a salvage ends it on exactly that. Run first, it answers the question the
    rerun is about to ask, and the turn ships the manufactured answer instead of the
    researched one -- salvage winning by suppressing the thing measured to beat it.
    """
    hook = _Salvages(dead_end_retries=1, dead_end_reasons=("stranded",))
    provider = _Scripted(_dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [hook])

    out = await agent._process_message(_req(), session_key="s1")

    assert provider.attempts_used == 2, "the salvage answered the rerun's question for it"
    assert out[0] == "Alice Smith won it."
    assert hook.calls == 0, "and no seam fired: the rerun's own answer is not answerless"


@pytest.mark.asyncio
async def test_the_salvage_a_rerun_would_discard_does_not_spend_the_turn_s_clock(tmp_path, monkeypatch):
    """A hundred-second turn, ten seconds a model call, and a gate that takes the two
    hundred and forty the shipped one is allowed. Paid before the rerun decision, that
    single call overruns the turn on its own, and the rerun it was going to be thrown
    away for never starts.
    """
    clock = {"now": 0.0}
    monkeypatch.setattr(turn_path, "monotonic", lambda: clock["now"])
    hook = _Salvages(clock=clock, costs=240.0, dead_end_retries=1, wall_clock_seconds=100.0)
    provider = _Timed(clock, 10.0, _dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [hook])

    out = await agent._process_message(_req(), session_key="s1")

    assert hook.calls == 0, "the turn bought an answer it was about to throw away"
    assert out[0] == "Alice Smith won it."
    assert clock["now"] < 100.0, f"the turn overran its budget on salvage: {clock['now']}s"


@pytest.mark.asyncio
async def test_the_last_attempt_keeps_the_salvage_the_clock_denies_it_a_rerun_for(tmp_path, monkeypatch):
    """The other side of that branch. A spent clock is a no to the rerun, so it has to
    be a yes to the seam: skipping both is the one outcome that leaves a dead turn
    with nothing at all.

    Ten seconds a call against a thirty-five second turn, and the fourth call -- the
    last one empty-response recovery has -- both ends the attempt with no answer and
    carries the clock past the budget, which is the only way the two conditions meet.
    """
    clock = {"now": 0.0}
    monkeypatch.setattr(turn_path, "monotonic", lambda: clock["now"])
    hook = _Salvages(dead_end_retries=1, wall_clock_seconds=35.0)
    provider = _Timed(clock, 10.0, _dead(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [hook])

    out = await agent._process_message(_req(), session_key="s1")

    assert provider.attempts_used == 1, "the first attempt was meant to spend the clock"
    assert hook.calls == 1, "the turn had no rerun coming and was not salvaged"
    assert out[0] == _Salvages.answer


@pytest.mark.asyncio
async def test_the_dead_end_reading_drops_the_recovery_scaffolding_first(tmp_path):
    """Where a turn ended is read off the trajectory it leaves behind, and the loop's
    own recovery messages are not part of that: they are dropped before anything is
    persisted. The reading used to happen after the drop, because it happened after
    the attempt returned. It happens inside the attempt now, so it has to do the drop
    itself -- or a product that re-runs turns ending on the question is told they
    ended on a prefill the loop wrote, and never re-runs one.
    """
    hook = _Budgeted(dead_end_retries=1, dead_end_reasons=("stranded:question",))
    provider = _Scripted(_thinks_and_says_nothing(), _answers("Alice Smith won it."))
    agent = _loop(tmp_path, provider, [hook])

    out = await agent._process_message(_req(), session_key="s1")

    assert provider.attempts_used == 2, "the scaffolding was read as where the turn ended"
    assert out[0] == "Alice Smith won it."


@pytest.mark.asyncio
async def test_each_rung_is_used_once_across_a_research_rerun(tmp_path):
    """A thinking-only reply is asked again at ``high`` and then at ``low``, once each a turn.

    The rerun is the same turn, so the first attempt spending both leaves the second none: after its
    prefills there is nothing to step down to, and it ends where it stands. A rung per attempt would
    pay for each of them twice.
    """
    provider = _Scripted(_thinks_and_says_nothing(), _thinks_and_says_nothing())
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await _run_answerless(agent)

    assert provider.attempts_used == 2, "the rerun ran, so the second attempt had its chance at the rungs"
    assert provider.efforts == [None, None, None, "high", "low", None, None, None]


@pytest.mark.asyncio
async def test_an_agent_that_budgets_no_rerun_is_salvaged_exactly_as_before(tmp_path):
    """Every other agent on this loop. Nothing decides against the seam, so it fires
    on the one dead attempt there is.
    """
    hook = _Salvages()
    provider = _Scripted(_dead())
    agent = _loop(tmp_path, provider, [hook])

    out = await agent._process_message(_req(), session_key="s1")

    assert provider.attempts_used == 1
    assert hook.calls == 1
    assert out[0] == _Salvages.answer


# --------------------------------------------------------------------------- #
# What a rerun must not throw away with the attempt it discards                #
# --------------------------------------------------------------------------- #


def _typed_mid_turn(text: str) -> TurnRequest:
    """A message the reader sends while the turn is already running, which the
    scheduler merges into it (``BusyPolicy.INJECT``) rather than queueing."""
    return TurnRequest(
        origin=Origin.USER,
        source=Source(channel="cli", chat_id="c1", sender_id="u", chat_type=ChatType.DM),
        text=text,
    )


def _persisted(workspace) -> list[dict]:
    """Everything the turn filed, markers included."""
    files = sorted((workspace / "sessions").rglob("*.jsonl"))
    assert files, "the turn filed nothing at all"
    records = [json.loads(line) for f in files for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in records if r.get("_type") != "metadata"]


@pytest.mark.asyncio
async def test_a_correction_typed_while_the_attempt_ran_survives_the_rerun(tmp_path):
    """The rerun throws the attempt's research away and asks the question again.
    A correction the reader typed mid-turn is not research: the loop took it off the
    inject queue, which does not offer it twice, so a seed rebuilt from the original
    question alone silently un-asks it -- and the model answers the question the
    reader had already corrected.
    """
    waiting = [_typed_mid_turn("Correction: Bob Jones, not Alice.")]
    provider = _Scripted(_dead(), _answers("Bob Jones won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await agent._process_message(
        _req("who won, Alice?"), session_key="s1", drain=lambda: [waiting.pop()] if waiting else []
    )

    assert provider.attempts_used == 2, "the rerun ran, so there was a seed to check"
    rerun_seed = provider.seeds[1]
    assert any("Bob Jones, not Alice" in str(m.get("content")) for m in rerun_seed), (
        "the rerun re-asked a question the reader had already corrected"
    )


@pytest.mark.asyncio
async def test_the_correction_the_rerun_carried_is_in_what_the_turn_files(tmp_path):
    """The other half of the same loss. Persistence reads the list the last attempt
    returned, so a correction dropped from the rerun's seed is missing from the
    session too -- and the next turn's history says the reader never sent it.
    """
    waiting = [_typed_mid_turn("Correction: Bob Jones, not Alice.")]
    provider = _Scripted(_dead(), _answers("Bob Jones won it."))
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await agent._process_message(
        _req("who won, Alice?"), session_key="s1", drain=lambda: [waiting.pop()] if waiting else []
    )

    filed = _persisted(tmp_path)
    assert any("Bob Jones, not Alice" in str(m.get("content")) for m in filed), (
        "the session does not record a correction the reader sent and the model was shown"
    )


@pytest.mark.asyncio
async def test_a_cancel_during_the_rerun_files_the_rerun_s_own_work(tmp_path):
    """A rerun runs on a list of its own. The rescue that files a cancelled turn was
    handed the first attempt's list, so a tool the reader watched the rerun run --
    and its result -- reached the screen and then nothing: the record stopped at
    work that had already been discarded.
    """
    provider = _Scripted(
        _dead(),
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRequest(id="call-a", name="list_dir", arguments={"path": "."})],
                finish_reason="tool_calls",
            ),
            asyncio.CancelledError(),
        ],
    )
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    with pytest.raises(asyncio.CancelledError):
        await agent._process_message(_req("look around"), session_key="s1")

    filed = _persisted(tmp_path)
    assert filed[-1].get("turn_ended", {}).get("status") == "cancelled"
    calls = [c["id"] for m in filed for c in (m.get("tool_calls") or [])]
    assert "call-a" in calls, "the rerun's tool call is not in what the cancel filed"
    results = {str(m.get("tool_call_id")) for m in filed if m.get("role") == "tool"}
    assert set(calls) <= results, "every filed tool call still needs a filed result"


@pytest.mark.asyncio
async def test_an_image_question_survives_the_dead_end_rerun(tmp_path):
    """The question row belongs to the turn, not to the attempt the rerun discards.

    A question carrying a picture is filed at the opening write as blocks plus
    the ``[image]`` placeholder. The closing write prepares that row again from
    the live message, so restoring the words the user typed would rewrite it as
    text -- and a rewrite of an already-filed row was counted among the rows the
    attempt wrote. The cut that clears the attempt then took the user's own
    question with it, and a turn that ended dead left only its marker on disk.
    """
    from PIL import Image

    from raven.spine.message import Media

    image = tmp_path / "shot.png"
    Image.new("RGB", (48, 36), (10, 120, 90)).save(image, format="PNG")
    request = replace(_req("what is this?"), media=(Media(path=str(image), mime="image/png", kind="image"),))
    provider = _Scripted(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRequest(id="call-look", name="list_dir", arguments={"path": "."})],
                finish_reason="tool_calls",
            ),
            *_dead(),
            *_dead(),
        ],
        _answers("Alice Smith won it."),
    )
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await agent._process_message(request, session_key="s1")

    assert provider.attempts_used == 2, "the rerun did not run, so the cut was not under test"
    filed = _persisted(tmp_path)
    assert "call-look" not in json.dumps(filed), "the attempt's rows were not cut, so nothing was dropped"
    question = next((row for row in filed if row.get("role") == "user"), None)
    assert question is not None, "the rerun took the user's question off the transcript"
    assert "[image]" in json.dumps(question["content"]), "the question's picture placeholder was lost"


@pytest.mark.asyncio
async def test_the_rerun_takes_the_failed_attempt_s_rows_off_disk(tmp_path):
    """The rerun starts fresh on disk, not only in memory.

    The failed attempt's call and result were appended as it ran. Resetting the
    log reset the in-memory record only, so the rerun's answer was appended
    behind the wreckage and the next turn read the discarded attempt as history.
    """
    provider = _Scripted(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRequest(id="call-wreck", name="list_dir", arguments={"path": "."})],
                finish_reason="tool_calls",
            ),
            *_dead(),
            *_dead(),
        ],
        _answers("Alice Smith won it."),
    )
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await agent._process_message(_req("look around"), session_key="s1")

    filed = _persisted(tmp_path)
    calls = [call["id"] for m in filed for call in (m.get("tool_calls") or [])]
    assert "call-wreck" not in calls, "the discarded attempt's call is still on disk"
    assert not any(m.get("role") == "tool" for m in filed), "the discarded attempt's result is still on disk"
    assert any(m.get("content") == "Alice Smith won it." for m in filed), "the rerun's answer was not filed"


@pytest.mark.asyncio
async def test_a_cut_that_could_not_be_written_is_not_followed_by_a_rerun(tmp_path, monkeypatch):
    """No rerun runs over an attempt whose rows are still on disk.

    The rerun's answer would be appended behind the wreckage it exists to clear,
    and the next turn would read the discarded attempt as history. A failed cut
    ends the turn on the attempt it has instead.
    """
    from raven.session.manager import SessionManager

    cuts: list[set[str]] = []

    def _cannot_cut(self, session, row_ids):
        cuts.append(set(row_ids))
        return False

    monkeypatch.setattr(SessionManager, "drop_filed_rows", _cannot_cut)
    provider = _Scripted(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRequest(id="call-kept", name="list_dir", arguments={"path": "."})],
                finish_reason="tool_calls",
            ),
            *_dead(),
            *_dead(),
        ],
        _answers("Alice Smith won it."),
    )
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await _run_answerless(agent, _req("look around"))

    assert cuts, "the rerun was never asked for, so the refusal was not under test"
    filed = _persisted(tmp_path)
    assert not any(m.get("content") == "Alice Smith won it." for m in filed), (
        "a rerun ran although the attempt's rows could not be taken off disk"
    )


# --------------------------------------------------------------------------- #
# The budget reader: a loop reading a dict a plugin wrote must not break on it  #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "metadata",
    [None, {}, {TURN_BUDGETS_KEY: None}, {TURN_BUDGETS_KEY: "unbounded"}, {TURN_BUDGETS_KEY: []}],
)
def test_nothing_readable_means_unbounded(metadata):
    """The default is what every agent that writes nothing gets, so it has to be the
    behaviour those agents had before this key existed."""
    assert turn_budgets(metadata) == TurnBudgets()


@pytest.mark.parametrize(
    "raw",
    [
        {"wall_clock_seconds": True, "dead_end_retries": True},
        {"wall_clock_seconds": "3600", "dead_end_retries": "1"},
        {"wall_clock_seconds": 0, "dead_end_retries": 0},
        {"wall_clock_seconds": -5, "dead_end_retries": -1},
    ],
)
def test_a_value_that_is_not_a_budget_leaves_the_turn_unbounded(raw):
    """``bool`` is an ``int``, so a switch left in a number's place would otherwise
    read as one retry or a one-second deadline: a misconfiguration that ENDS turns
    rather than one that is ignored. The same goes for a zero or a negative, which
    name no budget."""
    assert turn_budgets({TURN_BUDGETS_KEY: raw}) == TurnBudgets()


def test_a_well_formed_budget_is_read_whole():
    budgets = turn_budgets(
        {TURN_BUDGETS_KEY: {"wall_clock_seconds": 3600, "dead_end_retries": 2, "dead_end_reasons": ["stranded"]}}
    )

    assert budgets == TurnBudgets(wall_clock_seconds=3600.0, dead_end_retries=2, dead_end_reasons=("stranded",))


@pytest.mark.parametrize(
    "metadata",
    [None, {}, {TURN_ASK_KIND_KEY: None}, {TURN_ASK_KIND_KEY: "finalize"}, {TURN_ASK_KIND_KEY: ["finalize"]}],
)
def test_a_labeller_that_is_not_callable_leaves_the_ask_unnamed(metadata):
    """The other side of the same tolerance, and it matters more than the budget's.

    What this key names is a measurement, and an instrument may not end the turn it
    measures: handed a string, a reader that returned it unchecked would have the loop
    call it mid-turn. Unnamed is the reading every agent that writes nothing gets.
    """
    assert turn_ask_kind(metadata) is None


def test_a_callable_labeller_is_handed_back_as_it_is():
    assert turn_ask_kind({TURN_ASK_KIND_KEY: _names_the_ask}) is _names_the_ask


# ---------------------------------------------------------------------------
# A discarded attempt takes the scaffolding it filed on the question with it
# ---------------------------------------------------------------------------


def _cut() -> LLMResponse:
    """A reply cut at the output ceiling with nothing in it.

    Recovery answers it with an ``(empty)`` placeholder and the output-limit
    continuation right after the question, which the attempt's next write files
    on the question row as its ``wire_after``.
    """
    return LLMResponse(content="", finish_reason="length", truncated=True, max_tokens=4096)


class _Recording(_Scripted):
    """``_Scripted`` keeping every request the loop sends, as it was sent."""

    def __init__(self, *attempts: list) -> None:
        super().__init__(*attempts)
        self.requests: list[list[dict]] = []

    async def chat(self, messages, tools=None, **kwargs):
        import copy

        self.requests.append(copy.deepcopy(messages))
        return await super().chat(messages, tools=tools, **kwargs)


def _questions(agent: AgentLoop) -> list[dict]:
    path = agent.sessions.session_path("s1")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [row for row in rows if row.get("_type") != "metadata" and row.get("role") == "user"]


class _ReadsTheFile(_Budgeted):
    """``_Budgeted`` that reads the filed questions at the top of every iteration:
    what the session file holds if the process dies right there."""

    def __init__(self, **budgets) -> None:
        super().__init__(**budgets)
        self.agent: AgentLoop | None = None
        self.seen: list[list[dict]] = []

    async def before_iteration(self, ctx) -> HookDecision:
        if self.agent is not None and self.agent.sessions.session_path("s1").exists():
            self.seen.append(_questions(self.agent))
        return HookDecision()


async def _broken_turn(agent: AgentLoop) -> None:
    with pytest.raises((asyncio.CancelledError, AnswerlessTurnError)):
        await agent._process_message(_req(), session_key="s1")


@pytest.mark.asyncio
@pytest.mark.parametrize("rerun_ends", ["cancelled", "failed"])
async def test_a_discarded_attempt_leaves_no_scaffolding_on_the_question(tmp_path, rerun_ends):
    """The rerun drops the attempt's rows, and the scaffolding it filed on the question goes too.

    The first attempt's replies are cut with nothing in them, so the question
    carries three placeholder-and-continuation pairs as ``wire_after``. The
    rerun opens on the bare question and is cancelled on its first call, or
    fails without a write of its own. The question used to keep the discarded
    pairs, and every later turn replayed them ahead of the marker -- bytes no
    request after the rerun began was ever sent. The earlier turn's question
    is no row of this turn and keeps its own pair.
    """
    rerun = [asyncio.CancelledError()] if rerun_ends == "cancelled" else _dead()
    provider = _Recording(
        [_cut(), *_answers("The first answer.")],
        [_cut()] * _RECOVERY_BUDGET,
        rerun,
        _answers("The next answer."),
    )
    reader = _ReadsTheFile(dead_end_retries=1)
    agent = _loop(tmp_path, provider, [reader])
    await agent._process_message(_req("first?"), session_key="s1")
    reader.agent = agent

    await _broken_turn(agent)

    assert provider.attempts_used == 3, "the earlier turn once, then the broken turn twice"
    on_disk = reader.seen[-1][-1]
    assert "wire_after" not in on_disk, "the rerun ran over a file still holding the discarded scaffolding"
    earlier, question = _questions(agent)
    assert [row["content"] for row in earlier["wire_after"]] == ["(empty)", OUTPUT_LIMIT_CONTINUATION]
    assert "wire_after" not in question, "the discarded attempt's scaffolding stayed on the question"

    await agent._process_message(_req("and now?"), session_key="s1")

    sent = provider.requests[-1]
    at = next(n for n, m in enumerate(sent) if m.get("role") == "user" and "who won?" in str(m.get("content")))
    assert sent[at + 1]["role"] == "assistant"
    assert str(sent[at + 1]["content"]).startswith("(turn "), "something was replayed between question and marker"


@pytest.mark.asyncio
async def test_the_reruns_own_scaffolding_stays_on_the_question(tmp_path):
    """Only what the discarded attempt filed goes: the rerun's own pair, sent
    before it was cancelled, is what the question keeps."""
    provider = _Recording(
        [_cut()] * _RECOVERY_BUDGET,
        [_cut(), asyncio.CancelledError()],
    )
    agent = _loop(tmp_path, provider, [_Budgeted(dead_end_retries=1)])

    await _broken_turn(agent)

    [question] = _questions(agent)
    assert [row["content"] for row in question["wire_after"]] == ["(empty)", OUTPUT_LIMIT_CONTINUATION]
