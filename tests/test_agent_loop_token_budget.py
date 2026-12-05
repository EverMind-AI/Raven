"""Context assembly budgets and prompt overhead."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import EngineWiring, ToolWiring, TurnPolicy
from raven.context_engine import headroom
from raven.providers.base import LLMProvider, LLMResponse
from raven.providers.binding import ModelBinding


class _StubProvider(LLMProvider):
    def get_default_model(self) -> str:
        return "stub"

    async def chat(self, messages, tools=None, model=None, **kwargs) -> LLMResponse:
        return LLMResponse(content="ok", finish_reason="stop")


@pytest.fixture
def workspace():
    with tempfile.TemporaryDirectory() as td:
        yield Path(td)


def _loop(
    workspace: Path,
    *,
    window: int,
    tools: ToolWiring | None = None,
    engine: EngineWiring | None = None,
) -> AgentLoop:
    agent = AgentLoop(
        provider=_StubProvider(),
        workspace=workspace,
        model="stub",
        policy=TurnPolicy(max_iterations=2),
        tools=tools if tools is not None else ToolWiring(restrict_to_workspace=True),
        engine=engine,
    )
    # The window is the binding's, so the fixture sets it where it lives
    # rather than on the loop -- which no longer has one of its own.
    agent._default_binding = ModelBinding(agent._default_binding.provider, agent._default_binding.model, window)
    return agent


def test_reply_headroom_reuses_overflow_observations_for_the_wire_model(workspace, monkeypatch) -> None:
    class _PrefixingProvider(_StubProvider):
        def wire_model_id(self, model: str) -> str:
            return f"openrouter/{model}"

    monkeypatch.setattr(headroom, "_required", {"openrouter/vendor/thing": 8_000})
    agent = AgentLoop(
        provider=_PrefixingProvider(),
        workspace=workspace,
        model="vendor/thing",
        engine=EngineWiring(context_window_tokens=200_000),
    )

    assert agent._make_token_budget().reserved_output == 8_000


def test_default_reply_headroom_preserves_history(workspace) -> None:
    budget = _loop(workspace, window=200_000)._make_token_budget()

    assert budget.reserved_output == 4096
    assert budget.available_history > 185_000
    # `reserved_tools` is what the old 129_000 bound was really watching, and it
    # is invariant across those same three paths: paid on every turn of every
    # conversation. Asserted directly so a grown tool description trips it for
    # that reason rather than because a worktree sits deeper than the one this
    # was measured on. Trim somewhere before raising it, and say what was
    # traded.
    #
    # Raised from 6_000 (measured 5773) when the eight `browser_*` tools were
    # admitted: their schemas cost ~1100 tokens, measured 7115 here. What was
    # traded for it, and what was trimmed first: every description was cut to
    # the facts a caller cannot infer from the parameters, and the hand-off
    # note (a login or payment is the user's to do) now rides on
    # `browser_navigate` alone rather than on three tools. The remainder is the
    # surface itself -- one tool per verb, because the permission gate rules by
    # tool name and a single `browser(action=...)` tool would put clicking and
    # reading on one tier. The bill is only paid where the browser extra is
    # installed: without playwright the tools report themselves unconfigured
    # and never reach the schema.
    #
    # Raised from 7_400 (measured 7407) when `raven_config` was admitted. What
    # was traded: its first draft listed every action and cost ~540 tokens; the
    # schema now names no setting and no action beyond the enum, and the how-to
    # lives in the raven-self-config skill, read on demand -- ~130 tokens left.
    #
    # Raised from 7_500 (measured 7642) when the compacting history strategy
    # became the default and `context_retrieve` joined the default face. What
    # was traded: the ported schema cost ~300 tokens, with an example ref and a
    # sentence on why the output is still stored; both went, and so did the
    # parameter prose a caller can read off the enum -- ~200 tokens left.
    assert budget.reserved_tools < 7_700, f"tool surface grew: {budget.reserved_tools} tokens reserved"


def test_a_configured_window_below_reply_headroom_keeps_a_nonnegative_budget(workspace) -> None:
    budget = _loop(workspace, window=2_000)._make_token_budget()

    assert budget.context_length == budget.reserved_output == 2_000
    assert budget.available_history == 0


def test_what_enabling_a2a_costs_the_tool_surface(workspace) -> None:
    """`a2a_send` registers only with a peer configured, so the default budget test above
    measures a face that does not carry it. That makes the feature's real cost
    invisible to the bound, which is the opposite of what that bound is for -- so
    the cost is measured here instead of going unmeasured.

    What is asserted is the increment, because that is what this feature controls.
    What is NOT asserted, deliberately: the peer-configured total sits above the
    6_000 line the test above holds for the default face. Whether that line moves
    is a question about the whole tool surface and belongs to whoever owns it, not
    to the feature that happened to arrive when the headroom had run out.
    """
    from raven.config.schema import A2aConfig, A2aPeerConfig

    peers = ToolWiring(
        restrict_to_workspace=True,
        a2a_config=A2aConfig(peers=[A2aPeerConfig(origin="https://peer.example.com")]),
    )
    plain = _loop(workspace, window=200_000)._make_token_budget()
    enabled = _loop(workspace, window=200_000, tools=peers)._make_token_budget()

    cost = enabled.reserved_tools - plain.reserved_tools
    assert 0 < cost < 200, f"a2a_send's schema now costs {cost} tokens on every turn of every conversation"


def test_what_the_task_board_costs_the_tool_surface(workspace, monkeypatch) -> None:
    """`task_board` registers only where the runtime wires `agents.defaults.taskBoard`
    (on by default there), so the face measured above does not carry it -- the same
    position a2a is in. Its cost is measured here instead: the increment it puts on
    every call of every host turn. Its first draft nested the whole update shape and
    cost ~514; that shape now lives in the post-turn instruction, paid once per turn,
    and only an entry's lists and `matters` stay typed here: a provider that builds
    the call's JSON from the model's XML by the schema tells a list or a boolean from
    text by nothing else.
    Not asserted, as with a2a: the total of a face that carries it."""
    from raven.config.schema import TaskBoardConfig

    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)
    on = EngineWiring(task_board_config=TaskBoardConfig())
    plain = _loop(workspace, window=200_000)._make_token_budget()
    enabled = _loop(workspace, window=200_000, engine=on)._make_token_budget()

    cost = enabled.reserved_tools - plain.reserved_tools
    assert 0 < cost < 340, f"task_board's schema now costs {cost} tokens on every call of every host turn"
