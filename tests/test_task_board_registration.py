"""Only the Raven host keeps a Task Board: where the tool is registered, and where it is not."""

from __future__ import annotations

import json
from pathlib import Path

from raven.agent.loop import AgentLoop
from raven.agent.loop.bundles import EngineWiring, ToolWiring, TurnPolicy
from raven.agent.task_board.board import Board, Dispatch, apply_update
from raven.agent.task_board.service import TaskBoardService
from raven.agent.task_board.store import save_board
from raven.agent.task_board.tool import TaskBoardTool
from raven.config.schema import AgentDefaults, TaskBoardConfig
from raven.providers.base import LLMProvider, LLMResponse

REPO = Path(__file__).resolve().parents[1]


class _StubProvider(LLMProvider):
    def get_default_model(self) -> str:
        return "stub"

    async def chat(self, messages, tools=None, model=None, **kwargs) -> LLMResponse:
        return LLMResponse(content="ok", finish_reason="stop")


def _loop(workspace: Path, engine: EngineWiring | None = None) -> AgentLoop:
    """A loop wired the way the runtime wires it: with `agents.defaults.taskBoard`."""
    return AgentLoop(
        provider=_StubProvider(),
        workspace=workspace,
        model="stub",
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
        engine=engine if engine is not None else EngineWiring(task_board_config=TaskBoardConfig()),
    )


def test_a_loop_built_without_the_config_keeps_no_board(tmp_path, monkeypatch):
    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)

    agent = AgentLoop(
        provider=_StubProvider(),
        workspace=tmp_path,
        model="stub",
        policy=TurnPolicy(max_iterations=2),
        tools=ToolWiring(restrict_to_workspace=True),
    )

    assert agent.tools.get("task_board") is None and agent.task_board is None


def test_the_host_registers_the_board_and_its_service(tmp_path, monkeypatch):
    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)

    agent = _loop(tmp_path)

    assert isinstance(agent.tools.get("task_board"), TaskBoardTool)
    assert isinstance(agent.task_board, TaskBoardService)


def _board_with_a_run_on_two_groups(agent: AgentLoop, handle: str = "spawn:locate_login_bug") -> tuple[str, str]:
    run = Dispatch(handle, "A run that advances both matters")
    board = apply_update(
        Board([], []),
        {
            "steps": [
                {
                    "new_title": "Fix bug A",
                    "new_summary": "A subagent is locating it",
                    "title": "Sent a subagent",
                    "summary": "Dispatched it.",
                    "status": "running",
                    "tasks": [run.handle],
                },
                {
                    "new_title": "Release notes",
                    "new_summary": "The notes ride on the fix",
                    "title": "Sent a subagent",
                    "summary": "Dispatched it.",
                    "status": "running",
                    "tasks": [run.handle],
                },
            ]
        },
        [run],
        turn_at="T0",
        turn_id=None,
        now_ms=1,
    )
    save_board(agent.task_board.session_dir("web:alpha"), board)
    return board.groups[0].id, board.groups[1].id


def test_the_manager_resolves_every_group_that_placed_a_run(tmp_path, monkeypatch):
    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)
    agent = _loop(tmp_path)
    g_a, g_b = _board_with_a_run_on_two_groups(agent)

    lookup = agent.subagents._group_lookup
    assert lookup is not None
    assert lookup("web:alpha", "spawn:locate_login_bug") == [(g_a, "Fix bug A"), (g_b, "Release notes")]


def test_a_descendant_run_resolves_to_the_groups_that_placed_its_root(tmp_path, monkeypatch):
    from raven.agent.subagent.history import dag_root

    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)
    agent = _loop(tmp_path)
    g_a, g_b = _board_with_a_run_on_two_groups(agent, "dag:20260101T000000Z-root")
    runs = dag_root(agent.task_board.session_dir("web:alpha"))
    (runs / "20260101T000000Z-root").mkdir(parents=True)
    (runs / "20260101T000000Z-root" / "graph.json").write_text(
        json.dumps({"replan": {"run_id": "20260101T000000Z-next"}}), encoding="utf-8"
    )

    lookup = agent.subagents._group_lookup
    assert lookup is not None
    assert lookup("web:alpha", "dag:20260101T000000Z-next") == [(g_a, "Fix bug A"), (g_b, "Release notes")]


def test_a_disabled_board_leaves_the_manager_no_lookup(tmp_path, monkeypatch):
    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)
    agent = _loop(tmp_path, EngineWiring(task_board_config=TaskBoardConfig(enabled=False)))

    assert agent.subagents._group_lookup is None
    assert agent._board_groups_for_run("web:alpha", "spawn:locate_login_bug") == []


def test_a_sub_agent_process_has_neither(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_SUBAGENT", "1")

    agent = _loop(tmp_path)

    assert agent.tools.get("task_board") is None
    assert agent.task_board is None


def test_a_disabled_board_has_neither(tmp_path, monkeypatch):
    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)

    agent = _loop(tmp_path, EngineWiring(task_board_config=TaskBoardConfig(enabled=False)))

    assert agent.tools.get("task_board") is None
    assert agent.task_board is None


def test_every_product_config_switches_the_board_off():
    configs = sorted((REPO / "agents").glob("*/config.json"))

    assert len(configs) >= 5
    for path in configs:
        defaults = json.loads(path.read_text(encoding="utf-8"))["agents"]["defaults"]
        assert defaults["taskBoard"]["enabled"] is False, path


def test_the_config_holds_only_the_switch():
    # The post-turn call runs at the main model's own settings, so the board has
    # no model or effort of its own to configure.
    assert set(TaskBoardConfig.model_fields) == {"enabled"}
    assert AgentDefaults().task_board == TaskBoardConfig(enabled=True)
    assert AgentDefaults.model_validate({"taskBoard": {"enabled": False}}).task_board == TaskBoardConfig(enabled=False)


def test_a_config_still_carrying_an_effort_loads():
    defaults = AgentDefaults.model_validate({"taskBoard": {"enabled": True, "reasoningEffort": "max"}})

    assert defaults.task_board == TaskBoardConfig(enabled=True)


def test_the_turn_binds_the_board_to_its_session(tmp_path, monkeypatch):
    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)
    agent = _loop(tmp_path)

    agent._set_tool_context("web", "alpha", None, session_key="web:alpha")

    assert agent.tools.get("task_board")._session_key.get() == "web:alpha"


def test_the_turn_hands_its_surface_to_the_tools_that_dispatch(tmp_path, monkeypatch):
    """A run's result comes back as a turn of its own; the surface it was dispatched
    from is what tells that turn whether its reader has the board."""
    monkeypatch.delenv("RAVEN_SUBAGENT", raising=False)
    agent = _loop(tmp_path)

    agent._set_tool_context("tui", "c1", None, session_key="tui:c1", surface="tui")

    assert agent.tools.get("spawn")._cur().surface == "tui"
    assert agent.tools.get("run_subagent_dag").turn_origin()["surface"] == "tui"
