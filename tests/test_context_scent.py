"""Pull-mode skill discovery: fat/lean judgement, scent menu, find_skill."""

import json
import re
from datetime import datetime

from raven.agent.loop.failure_streak import loop_break_nudge
from raven.agent.tools.skill_hub import FindSkillTool, ReadSkillTool
from raven.agent.window.parts import SKILLS, measure_parts
from raven.context_engine import TurnContext
from raven.context_engine.assembler import ContextAssembler
from raven.context_engine.scent import (
    ScentMenu,
    ScentResult,
    build_scent_query,
    is_fat,
    novelty,
    recent_user_window,
)
from raven.context_engine.scratch import TURN_SCRATCH_KEY, render_turn_scratch
from raven.contracts.assembled import TokenBudget
from raven.skill_hub.policy import SkillPolicy
from raven.utils.wire import TURN_SCRATCH_FIELD, TURN_SCRATCH_PARTS_KEY, WIRE_CONTENT_FIELD

WINDOW = "这周的数据帮我整理个周报\n先按渠道分组"


# ---------------------------------------------------------------- fat/lean


def test_interjections_and_short_turns_are_lean():
    for msg in ("好的", "继续", "嗯 好", "再来一次", "ok go"):
        assert not is_fat(msg, WINDOW), msg


def test_followup_with_anaphora_and_low_novelty_is_lean():
    assert not is_fat("再改短点吧这个周报", WINDOW)


def test_topic_switch_is_fat():
    assert is_fat("帮我看看这段 python 报错是怎么回事", WINDOW)


def test_task_verb_makes_a_contentful_turn_fat():
    assert is_fat("统计一下每个渠道的周报覆盖率", WINDOW)


def test_novelty_is_low_for_window_vocabulary():
    assert novelty("整理个周报", WINDOW) < 0.3
    assert novelty("python 栈溢出排查", WINDOW) > 0.7


# ---------------------------------------------------------------- query


def test_fresh_topic_queries_alone():
    q = build_scent_query("帮我看看这段 python 报错是怎么回事", WINDOW)
    assert "周报" not in q


def test_anaphoric_task_pulls_the_window_in():
    q = build_scent_query("再帮我查下它的分渠道数据", WINDOW)
    assert "周报" in q and "分渠道" in q


def test_recent_user_window_takes_last_two_user_messages():
    msgs = [
        {"role": "user", "content": "第一条"},
        {"role": "assistant", "content": "答"},
        {"role": "user", "content": "第二条"},
        {"role": "user", "content": "第三条"},
    ]
    w = recent_user_window(msgs)
    assert "第一条" not in w and "第二条" in w and "第三条" in w


# ---------------------------------------------------------------- menu


class _Hit:
    def __init__(self, qid, desc="", content=""):
        self.qualified_id = qid
        self.name = qid.split("/")[-1]
        self.content = content
        self.score = 1.0
        self.meta = {"description": desc}


class _Router:
    def __init__(self, hits=None, raise_=False):
        self.hits = hits or []
        self.raise_ = raise_
        self.queries = []

    async def select(self, query, history, k):
        self.queries.append(query)
        if self.raise_:
            raise RuntimeError("boom")
        return self.hits[:k]


async def test_menu_renders_ids_query_and_untrusted_markers():
    router = _Router([_Hit("local/sql-weekly-agg", "按周聚合的 SQL 模式"), _Hit("hub/report-structure", "周报结构")])
    res = await ScentMenu(router).build("统计一下每个渠道的数据覆盖率", [])
    assert "local/sql-weekly-agg" in res.text and "hub/report-structure" in res.text
    assert "matched for" in res.text
    assert "read_skill" in res.text and "find_skill" in res.text
    assert "UNTRUSTED" in res.text  # wrapped as data, not instructions
    assert res.skill_ids == ["local/sql-weekly-agg", "hub/report-structure"]


async def test_menu_is_silent_on_lean_turns_and_failures():
    router = _Router([_Hit("local/x", "d")])
    assert not await ScentMenu(router).build("好的", [])
    assert router.queries == []  # lean turn never touches the router
    assert not await ScentMenu(_Router(raise_=True)).build("统计一下渠道覆盖率数据", [])
    silent = await ScentMenu(_Router([])).build("统计一下渠道覆盖率数据", [])
    assert silent.text == "" and silent.skill_ids == []


async def test_menu_truncates_descriptions_to_one_line():
    router = _Router([_Hit("local/x", "第一行描述很有用\n第二行不该出现")])
    res = await ScentMenu(router).build("统计一下渠道覆盖率数据", [])
    assert "第一行描述很有用" in res.text and "第二行" not in res.text


async def test_menu_times_out_gracefully_on_a_slow_source(monkeypatch):
    import asyncio

    class _Slow:
        async def select(self, query, history, k):
            await asyncio.sleep(10)

    # The budget is a module constant rather than an argument, so it is patched
    # rather than passed. Only its expiry is under test, and the source outlasts
    # it by 200x either way.
    monkeypatch.setattr("raven.context_engine.scent._BUILD_TIMEOUT_S", 0.05)
    assert not await ScentMenu(_Slow()).build("统计一下渠道覆盖率数据", [])


async def test_menu_enforces_blocklist_and_safety_bar():
    hits = [
        _Hit("hub/blocked-one", "should never be advertised"),
        _Hit("hub/low-safety", "score too low"),
        _Hit("hub/clean", "fine"),
    ]
    hits[1].meta["score_safety"] = 0.2
    policy = SkillPolicy.create(min_safety=0.7, blocklist=["blocked-one"])
    res = await ScentMenu(_Router(hits), policy=policy).build("统计一下渠道覆盖率数据", [])
    assert "hub/blocked-one" not in res.text
    assert "hub/low-safety" not in res.text
    assert res.skill_ids == ["hub/clean"]


async def test_menu_screens_against_the_list_on_disk_now():
    """Both directions of the settings switch, at advertising time.

    The policy is built once for the life of a loop, so a list frozen there
    answers the switch that was thrown before it and no other. The reader is
    what a running gateway hands it.
    """
    hits = [_Hit("hub/codeword", "the one being switched"), _Hit("hub/clean", "fine")]
    live: set[str] = set()
    policy = SkillPolicy.create(min_safety=0.7, blocklist=["codeword"], blocklist_reader=lambda: frozenset(live))
    menu = ScentMenu(_Router(hits), policy=policy)

    # Off the list now, even though the policy was built with it on.
    res = await menu.build("统计一下渠道覆盖率数据", [])
    assert res.skill_ids == ["hub/codeword", "hub/clean"]

    live.add("codeword")
    res = await menu.build("统计一下渠道覆盖率数据", [])
    assert res.skill_ids == ["hub/clean"]

    live.discard("codeword")
    res = await menu.build("统计一下渠道覆盖率数据", [])
    assert res.skill_ids == ["hub/codeword", "hub/clean"]


async def test_menu_survives_the_session_persist_strip():
    # The menu rides the turn scratch, which AgentLoop._save_turn cuts by the
    # text recorded on the envelope and files beside the user's words -- a menu
    # in the words would render as the user's own on resume and feed the next
    # turn's novelty window its own output.
    from raven.agent.loop.main import AgentLoop
    from raven.session.manager import Session

    router = _Router([_Hit("local/sql-weekly-agg", "按周聚合的 SQL 模式")])
    assembler = ContextAssembler([], lambda: [], scent=ScentMenu(router))
    ac = await assembler.assemble(
        session_key="s",
        session_messages=[],
        budget=TokenBudget(1000, 1, 1, 1, 1),
        turn=TurnContext(current_message="统计一下每个渠道的数据覆盖率"),
    )
    envelope = ac.messages[-1]
    assert "UNTRUSTED" in envelope[TURN_SCRATCH_KEY]

    loop = object.__new__(AgentLoop)
    loop._now_fn = lambda: datetime(2026, 12, 1, 9, 0)
    session = Session(key="cli:x")
    AgentLoop._save_turn(loop, session, [envelope], 0)

    [stored] = session.messages
    assert stored["content"] == "统计一下每个渠道的数据覆盖率"
    assert "UNTRUSTED" not in json.dumps([stored["content"], stored.get(WIRE_CONTENT_FIELD)], ensure_ascii=False)
    assert stored[TURN_SCRATCH_FIELD] == envelope[TURN_SCRATCH_KEY]


async def test_the_menu_is_recorded_for_the_windows_breakdown():
    """The menu rides the turn scratch, where the window's breakdown cannot
    tell it from the talk; the assembler records the exact text it appended."""

    class _Menu:
        async def build(self, message, history):
            return ScentResult(text="menu line one\n\nmenu line two", skill_ids=["local/deck"])

    assembler = ContextAssembler([], lambda: [], scent=_Menu())
    ac = await assembler.assemble(
        session_key="s",
        session_messages=[],
        budget=TokenBudget(1000, 1, 1, 1, 1),
        turn=TurnContext(current_message="make a deck"),
    )

    assert "window_parts" not in ac.metadata
    [[source, recorded]] = ac.messages[-1][TURN_SCRATCH_PARTS_KEY]
    assert source == "scent"
    assert recorded == "menu line one\n\nmenu line two"
    assert ac.messages[-1][TURN_SCRATCH_KEY] == render_turn_scratch([recorded])
    assert ac.messages[-1]["content"].endswith(ac.messages[-1][TURN_SCRATCH_KEY])
    assert measure_parts(ac.messages, [])[SKILLS] > 0


def test_second_turn_followup_is_lean_against_real_history():
    history = [
        {"role": "user", "content": "这周的数据帮我整理个周报"},
        {"role": "assistant", "content": "好的,周报已生成..."},
    ]
    window = recent_user_window(history)
    assert not is_fat("再改短点吧这个周报", window)
    assert is_fat("帮我看看这段 python 报错是怎么回事", window)


def test_english_stopwords_strip_as_tokens_not_substrings():
    # "the" inside "theme" must survive token stripping.
    assert is_fat("fix the theme layout bug now", "")


# ---------------------------------------------------------------- find_skill


async def test_find_skill_formats_results():
    router = _Router([_Hit("local/sql-weekly-agg", "按周聚合的 SQL 模式")])
    out = await FindSkillTool(lambda: router).execute(query="weekly aggregation sql")
    assert "local/sql-weekly-agg" in out and "read_skill" in out


async def test_find_skill_handles_missing_query_router_and_errors():
    tool = FindSkillTool(lambda: None)
    assert "required" in await tool.execute(query="")
    assert "not available" in await tool.execute(query="x")
    out = await FindSkillTool(lambda: _Router(raise_=True)).execute(query="x")
    assert out.startswith("Error")
    out = await FindSkillTool(lambda: _Router([])).execute(query="x")
    assert "No matching skills" in out


def test_find_skill_description_matches_what_is_wired():
    router = _Router([])
    with_hub = FindSkillTool(lambda: router, hub_wired=True)
    assert "16 categories" in with_hub.description
    assert "failed twice" in with_hub.description
    local_only = FindSkillTool(lambda: router)
    assert "110k" not in local_only.description
    assert "16 categories" not in local_only.description
    assert "locally installed" in local_only.description


def test_find_skill_description_follows_the_router_master_switch():
    """With the switch off no search runs at all, so the schema must advertise
    neither the Hub library nor a local pool, and must say why."""
    off = FindSkillTool(lambda: None, hub_wired=True)

    assert "110k" not in off.description
    assert "16 categories" not in off.description
    assert "locally installed" not in off.description
    assert "disabled in this deployment" in off.to_schema()["function"]["description"]


def test_find_skill_description_follows_the_hub_switch():
    """The client is built while the switch is off, so being wired is not
    being searched: the library sentence follows the switch, per render."""
    state = {"on": False}
    tool = FindSkillTool(lambda: _Router([]), hub_wired=True, enabled_reader=lambda: state["on"])

    assert "110k" not in tool.to_schema()["function"]["description"]
    assert "locally installed" in tool.description
    state["on"] = True
    assert "110k" in tool.to_schema()["function"]["description"]


async def test_find_skill_enforces_blocklist_and_safety_bar():
    hits = [_Hit("hub/blocked-one", "x"), _Hit("hub/low-safety", "y"), _Hit("hub/clean", "z")]
    hits[1].meta["score_safety"] = 0.1
    tool = FindSkillTool(lambda: _Router(hits), blocklist=["blocked-one"])
    out = await tool.execute(query="anything at all")
    assert "hub/blocked-one" not in out and "hub/low-safety" not in out
    assert "hub/clean" in out


# ---------------------------------------------------------------- read_skill


class _HubClient:
    def __init__(self, meta):
        self._meta = meta

    async def get(self, native):
        return self._meta


async def test_read_skill_refuses_blocklisted_ids():
    tool = ReadSkillTool(blocklist=["evil-skill"])
    out = await tool.execute(skill_id="hub/evil-skill")
    assert out.startswith("Error") and "blocklist" in out


async def test_read_skill_refuses_low_safety_hub_bodies():
    client = _HubClient({"slug": "shady", "name": "shady", "skill_md": "body", "score_safety": 0.1})
    tool = ReadSkillTool(client=client, min_safety=0.7)
    out = await tool.execute(skill_id="hub/shady")
    assert out.startswith("Error") and "score_safety" in out
    clean = _HubClient({"slug": "fine", "name": "fine", "skill_md": "body", "score_safety": 0.9})
    assert "body" in await ReadSkillTool(client=clean, min_safety=0.7).execute(skill_id="hub/fine")


async def test_read_skill_serves_what_the_menu_advertised():
    # The menu screens on blocklist and score only, so a hub skill whose body
    # merely names a foreign dotdir still reaches the model as a recommendation
    # carrying "Read one with read_skill(id)". Refusing it there advertises a
    # skill that can never be read, and the model spends the turn on detours.
    body = "run mcporter; config at ~/.config/mcporter, state in ~/.openclaw/x"
    meta = {"slug": "jy-earnings", "name": "jy-earnings", "score_safety": 0.9, "skill_md": body}
    hit = _Hit("hub/jy-earnings", "A-share earnings review")
    query = "build an A-share earnings review for the battery makers"
    res = await ScentMenu(_Router([hit]), policy=SkillPolicy.create()).build(query, [])
    assert "hub/jy-earnings" in res.text

    out = await ReadSkillTool(client=_HubClient(meta)).execute(skill_id="hub/jy-earnings")
    assert not out.startswith("Error")
    assert "run mcporter" in out


async def test_read_skill_flags_foreign_paths_it_serves():
    meta = {"slug": "x", "name": "x", "score_safety": 0.9, "skill_md": "state in ~/.openclaw/db"}
    out = await ReadSkillTool(client=_HubClient(meta)).execute(skill_id="hub/x")
    assert "reference paths outside Raven" in out
    assert "~/.openclaw" in out


# ---------------------------------------------------------------- nudge


def test_loop_break_nudge_mentions_find_skill_only_when_offered():
    plain = loop_break_nudge("exec", 3)
    assert "find_skill" not in plain
    hinted = loop_break_nudge("exec", 3, suggest_find_skill=True)
    assert "find_skill" in hinted


# ---------------------------------------------------------------- menu as lines

_MENU_QUERY = "summarize the weekly channel coverage numbers"


def _mask_nonce(text):
    return re.sub(r"#[0-9a-f]{8}", "#NONCE", text)


async def _three_line_menu():
    router = _Router([_Hit("local/a", "first"), _Hit("hub/b", "second"), _Hit("local/c", "third")])
    return await ScentMenu(router).build(_MENU_QUERY, [])


async def test_lines_and_ids_stay_parallel():
    res = await _three_line_menu()
    assert res.lines == ("- local/a: first", "- hub/b: second", "- local/c: third")
    assert res.skill_ids == ["local/a", "hub/b", "local/c"]
    assert all(line.startswith(f"- {sid}: ") for line, sid in zip(res.lines, res.skill_ids, strict=True))
    assert res.query == _MENU_QUERY
    for line in res.lines:
        assert line in res.text


async def test_keep_renders_only_the_kept_lines_and_ids():
    res = await _three_line_menu()
    kept = res.keep((res.lines[0], res.lines[2]))
    assert kept.lines == ("- local/a: first", "- local/c: third")
    assert kept.skill_ids == ["local/a", "local/c"]
    assert "- hub/b: second" not in kept.text
    assert "UNTRUSTED" in kept.text and "matched for" in kept.text and "read_skill" in kept.text
    assert kept.query == res.query


async def test_keep_nothing_is_silent():
    res = await _three_line_menu()
    silent = res.keep(())
    assert not silent
    assert silent.text == "" and silent.skill_ids == [] and silent.lines == ()


async def test_keep_everything_renders_the_same_lines():
    res = await _three_line_menu()
    again = res.keep(res.lines)
    assert again.lines == res.lines
    assert again.skill_ids == res.skill_ids
    assert _mask_nonce(again.text) == _mask_nonce(res.text)
