"""Behavioral parity & isolation tests for MiroThinker 2.0 harnesses.

Verifies that:
1. Coding (`agents/raven-code` + 8 RAVEN_* switches) preserves exact v0.2.4 coding
   tool surface, prompt trimming, untrusted fencing, image-in-tool-result, and
   disabled Python lint/exec diagnostics via config.
2. Work (`agents/raven-work` + RAVEN_WORK_MODE=1) preserves exact `feat/raven_work`
   office prompts, unwrapped tool results, office identity/bootstrap/assembler
   behaviour, office tool descriptions, and proxy-resolved web_fetch.
3. Deep Research (`agents/raven-research`) keeps exact ev6/ev6xb research-flow
   behaviour, poisoned-DNS reader fallback, and strict mixed-DNS SSRF refusal
   when RAVEN_WORK_MODE is unset.
4. None of the three domain overrides leak into default Raven or each other.
"""

from __future__ import annotations

import importlib.util
import json
import re
import socket
import sys
from pathlib import Path

import httpx
import pytest

from raven.agent.context.builder import ContextBuilder
from raven.agent.tools import web
from raven.agent.tools.deliver import DeliverFilesTool
from raven.agent.tools.file_search import GrepTool
from raven.agent.tools.shell import ExecTool
from raven.context_engine.assembler import ContextAssembler
from raven.context_engine.segments import render
from raven.context_engine.segments.bootstrap import BootstrapSegmentBuilder
from raven.context_engine.segments.identity import IdentitySegmentBuilder
from raven.contracts.assembled import TokenBudget
from raven.contracts.context import AssemblyContext
from raven.providers import capabilities
from raven.security import network as net

REPO_ROOT = Path(__file__).resolve().parents[1]
HARNESS_DIR = REPO_ROOT / "harnesses" / "mirothinker2"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _defs(*names: str) -> list[dict]:
    return [{"type": "function", "function": {"name": n}} for n in names]


# ---------------------------------------------------------------------------
# 1. Coding parity (v0.2.4 + 8 RAVEN_* switches)
# ---------------------------------------------------------------------------


def test_coding_prompt_and_tool_surface_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAVEN_WORK_MODE", raising=False)
    for var in (
        "RAVEN_SUBAGENT",
        "RAVEN_KEEP_BACKGROUND",
        "RAVEN_TRIM_ABSENT_TOOL_REFS",
        "RAVEN_IMAGE_IN_TOOL_RESULT",
        "RAVEN_READ_FILE_IMAGE_DOC",
        "RAVEN_UNLIMITED_COMPACTION",
        "RAVEN_EMPTY_RETRY_AS_IS",
        "RAVEN_WITHHOLD_TOOL_CALL",
    ):
        monkeypatch.setenv(var, "1")
    monkeypatch.setattr("raven.agent.tools.machine_exec.machines_registered", lambda: False)

    # Identity text trims ask_user and message, keeps UNTRUSTED fence rule.
    ident = render.identity_text(tmp_path)
    assert "ask_user" not in ident
    assert "'message' tool" not in ident
    assert "BEGIN UNTRUSTED" in ident
    assert "nobody is available to ask" in ident

    # Tool results remain fenced in Coding mode (not unwrapped like Work).
    cb = ContextBuilder(tmp_path, start_watcher=False)
    msgs = cb.add_tool_result([], "tc1", "exec", "hello")
    assert "[BEGIN UNTRUSTED" in msgs[0]["content"]

    # Launcher trims machine section from TOOLS.md and ask_user from agent.md.
    code_run = _load_module("raven_code_run_parity", REPO_ROOT / "agents" / "raven-code" / "run.py")
    guide = code_run.render_guide(trim=True, strict=True)
    assert "## exec on another machine" not in guide
    assert "ops_connection_add" not in guide
    conduct = code_run.render_conduct("mirothinker-2.0", trim=True, strict=True)
    assert "ask_user" not in conduct

    # Code-flow tools carry image doc and drop machine/ops_submit references.
    plugin_dir = str(REPO_ROOT / "agents" / "raven-code" / "plugins" / "code-flow")
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    from code_flow.config import FlowConfig
    from code_flow.tools.exec import CodeExecTool
    from code_flow.tools.filesystem import ReadFileTool

    read_desc = ReadFileTool().description
    assert "return the picture itself" in read_desc

    exec_schema = CodeExecTool(working_dir=str(tmp_path), timeout=600, max_timeout=1200).parameters
    assert "machine" not in exec_schema["properties"]
    assert "ops_submit" not in json.dumps(exec_schema)
    assert "'machine'" not in json.dumps(exec_schema)
    assert "keeps running after you finish" in exec_schema["properties"]["run_in_background"]["description"]

    # Grep and DeliverFiles keep Coding/default wording when RAVEN_WORK_MODE is unset.
    assert "'*.py'" in GrepTool().description
    assert "shown in the UI" in json.dumps(DeliverFilesTool(store=None).parameters)

    # Image tool-result capability enabled by switch.
    assert capabilities.supports_image_tool_result(None, "custom/model") is True

    # Eval and sampling configs disable post-v0.2.4 lint & exec diagnostics.
    for cfg_name in ("config.eval.json", "config.sampling.json"):
        cfg = json.loads((HARNESS_DIR / "raven-code" / cfg_name).read_text(encoding="utf-8"))
        flow_cfg = FlowConfig.from_slice(cfg["plugins"]["config"]["code-flow"])
        assert flow_cfg.tools.python_syntax_note is True
        assert flow_cfg.tools.python_lint is False
        assert flow_cfg.tools.exec_python_diagnostics is False

    # Check absent-tool regex parity against the coding evaluation harness check.
    absent = [
        "ask_user",
        "web_fetch",
        "web_search",
        "use_skill",
        "read_skill",
        "find_skill",
        "ops_connection_add",
        "ops_submit",
        "ops_declare",
        "message",
        "spawn",
        "understand_media",
        "tool_search",
        "cron",
        "tool_call",
    ]
    absent_rx = re.compile(r"[`'\"](%s)[`'\"]|\b(%s)\(" % ("|".join(absent), "|".join(absent)))
    machine_rx = re.compile(r"[`'\"]machine[`'\"=]|machine=<|registered machine|machine registry")
    for text in (ident, guide, conduct, read_desc, json.dumps(exec_schema)):
        assert absent_rx.search(text) is None, f"unexpected absent tool ref: {absent_rx.search(text)}"
        assert machine_rx.search(text) is None, f"unexpected machine ref: {machine_rx.search(text)}"


# ---------------------------------------------------------------------------
# 2. Work parity (agents/raven-work + RAVEN_WORK_MODE=1)
# ---------------------------------------------------------------------------


async def test_work_mode_parity_and_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAVEN_WORK_MODE", "1")
    monkeypatch.setenv("RAVEN_IMAGE_IN_TOOL_RESULT", "1")
    monkeypatch.setattr("raven.agent.tools.machine_exec.machines_registered", lambda: False)

    # Work launcher seeds office soul/agent/TOOLS and leaves task text untouched.
    work_run = _load_module("raven_work_run_parity", REPO_ROOT / "agents" / "raven-work" / "run.py")
    assert work_run.PRODUCT == "raven-work"
    assert work_run.build_task("Prepare the quarterly deck.", tmp_path, resuming=False) == "Prepare the quarterly deck."
    assert work_run.build_task("Please continue the task", tmp_path, resuming=True) == "Please continue the task"

    partition = tmp_path / "work_part"
    work_run.seed_guide(partition)
    work_run.seed_soul(partition)
    work_run.seed_conduct(partition, "mirothinker-2.0")
    assert (partition / "TOOLS.md").read_text() == (REPO_ROOT / "agents" / "raven-work" / "TOOLS.md").read_text()
    assert (partition / "agent_memory" / "profile" / "soul.md").read_text() == (
        REPO_ROOT / "agents" / "raven-work" / "soul.md"
    ).read_text()
    assert (partition / "agent_memory" / "profile" / "agent.md").read_text() == (
        REPO_ROOT / "agents" / "raven-work" / "agent.md"
    ).read_text()

    # Tool results are NOT wrapped in UNTRUSTED fences in Work mode.
    cb = ContextBuilder(partition, start_watcher=False)
    msgs = cb.add_tool_result([], "tc1", "exec", "plain output")
    assert msgs[0]["content"] == "plain output"

    # Identity uses soul.md as opening line, omits memory/skills/ask_user/message/UNTRUSTED;
    # Bootstrap excludes soul.md so it is not duplicated.
    ctx = AssemblyContext(
        session_key="s",
        current_message="Make report",
        media=None,
        channel="cli",
        chat_id="direct",
        session_messages=[],
        budget=TokenBudget(262144, 65536, 4096, 4096, 188416),
    )
    id_seg = await IdentitySegmentBuilder(
        partition,
        get_tool_definitions=lambda: _defs("exec", "read_file", "write_file"),
        keeps_memory=False,
    ).build(ctx)
    assert id_seg is not None
    assert "You are Raven-Code, configured for professional office work." in id_seg.text
    assert "Agent home:" not in id_seg.text
    assert "ask_user" not in id_seg.text
    assert "BEGIN UNTRUSTED" not in id_seg.text
    assert "Only use the 'message' tool" not in id_seg.text

    boot_seg = await BootstrapSegmentBuilder(partition).build(ctx)
    assert boot_seg is not None
    assert "## soul.md" not in boot_seg.text
    assert "## agent.md" in boot_seg.text
    assert "## TOOLS.md" in boot_seg.text

    # Assembler drops clock-only runtime context block in Work mode.
    assembler = ContextAssembler([], lambda: _defs("exec", "read_file"))
    user_msg = assembler._build_user(ctx)
    assert user_msg == {"role": "user", "content": "Make report"}

    # Office wording on core tools.
    assert "'*.csv'" in GrepTool().description
    deliver = DeliverFilesTool(store=None)
    assert "shown in the UI" not in json.dumps(deliver.parameters)
    assert "Raven renders" not in deliver.description
    exec_props = ExecTool(working_dir=str(tmp_path)).parameters["properties"]
    assert "ops_submit" not in exec_props["run_in_background"]["description"]
    assert "conversion" in exec_props["timeout"]["description"]

    # Mixed DNS in Work mode keeps public records; proxy mode skips local DNS.
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
                           (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001::1", 0))],
    )
    ok, err, addrs = net.judge_url_target("https://en.wikipedia.org/wiki/Test")
    assert ok and err == "" and addrs == ("93.184.216.34",)

    ok_proxy, _ = net.validate_url_target("https://portal.example.gov/page", resolve=False)
    assert ok_proxy
    ok_local, _ = net.validate_url_target("http://service.internal/x", resolve=False)
    assert not ok_local

    # Transport error wording is never empty on bare httpx timeouts.
    msg = web.describe_transport_failure(httpx.ConnectTimeout(""), target="Serper", proxy="http://proxy:8080")
    assert "ConnectTimeout" in msg and "timed out while connecting" in msg and "web proxy" in msg


# ---------------------------------------------------------------------------
# 3. Deep Research parity & config validation (ev6 / ev6xb / sampling)
# ---------------------------------------------------------------------------


def test_research_configs_and_block_urls_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAVEN_WORK_MODE", raising=False)

    # Without RAVEN_WORK_MODE, mixed public+private DNS is strictly refused (Research invariant).
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
                           (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 0))],
    )
    ok, err = net.validate_url_target("https://intranet.example/admin")
    assert not ok and "10.0.0.7" in err

    # Validate all three research configs parse cleanly into research-flow FlowConfig.
    rf_dir = str(REPO_ROOT / "agents" / "raven-research" / "plugins" / "research-flow")
    if rf_dir not in sys.path:
        sys.path.insert(0, rf_dir)
    from research_flow.config import FlowConfig
    from research_flow.support.benchmark_guard import blocks_url

    eval_cfg = json.loads((HARNESS_DIR / "raven-research" / "config.eval.json").read_text(encoding="utf-8"))
    xbench_cfg = json.loads((HARNESS_DIR / "raven-research" / "config.eval.xbench.json").read_text(encoding="utf-8"))
    samp_cfg = json.loads((HARNESS_DIR / "raven-research" / "config.sampling.json").read_text(encoding="utf-8"))

    ev = FlowConfig.from_slice(eval_cfg["plugins"]["config"]["research-flow"])
    xb = FlowConfig.from_slice(xbench_cfg["plugins"]["config"]["research-flow"])
    sp = FlowConfig.from_slice(samp_cfg["plugins"]["config"]["research-flow"])

    assert ev.max_iterations == 300 and ev.web_cache.enabled is False and ev.benchmark_guard.block_urls == []
    assert xb.max_iterations == 300 and len(xb.benchmark_guard.block_urls) == 4
    assert sp.max_iterations == 150 and sp.verify_restart.max_attempts == 5

    assert blocks_url(
        "https://github.com/huakaibiantian1/inference_rerank/blob/main/vis.ipynb",
        extra=xb.benchmark_guard.block_urls,
    )
    assert not blocks_url(
        "https://en.wikipedia.org/wiki/Python",
        extra=xb.benchmark_guard.block_urls,
    )
