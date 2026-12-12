"""Non-invasive external proxy over Raven's native AgentLoop HarnessModules + AppWorldExecuteTool.

Wraps an instantiated ``AgentLoop`` (built by ``benchmarks.appworld.agent_cli._build_agent``)
without modifying a single line of the candidate harness code:

- ``planning``      -> ``agent.harness.planning.prepare(...)``
- ``memory``        -> ``agent.harness.memory.shrink(...)`` (and ``assemble`` observation)
- ``capability``    -> ``agent.harness.capability.select(...)``
- ``action``        -> ``agent.harness.action.decide(...)``
- ``tool_execute``  -> ``AppWorldExecuteTool.execute(code)``

Three execution modes:
1. ``normal``: runs live and captures a ``Checkpoint`` at every module boundary.
2. ``fork_replay(target_k)``: re-runs steps ``0 .. target_k - 1`` through the
   *candidate* harness, live (planning, memory, capability and tool code all
   execute; ``POST /execute`` rebuilds the AppWorld DB and REPL state). Only
   the action role's LLM call is served from the source trace, and only when
   the candidate builds a request identical to the recorded one (a cache
   keyed by request digest). The first mismatch marks ``prefix_diverged_at``
   and every later step runs live. From ``target_k`` on, everything is live.
3. ``intervene(target_k, intervention)``: as ``fork_replay``, but the single
   output at ``step_idx == target_k`` is replaced by the counterfactual.

Replaying *outputs* of non-LLM modules would feed the source harness's state
into the candidate (a candidate that reformats tool output would never see its
own formatting before ``target_k``), so those always run live.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Optional

from caho.types import Checkpoint, PerturbationSpec, TokenUsage
from raven.contracts.harness import (
    ActionModule,
    ActionRequest,
    CapabilityModule,
    CapabilityRequest,
    CapabilitySelection,
    HarnessModules,
    MemoryModule,
    PlanningModule,
    PlanningRequest,
    PlanningResult,
    ShrinkResult,
    WindowPressure,
    WindowState,
)
from raven.contracts.llm_provider import (
    ErrorClassification,
    LLMResponse,
    RunMeta,
    ToolCallRequest,
    TruncationInfo,
)
from raven.contracts.tool import Tool

# Mapping from CAHO boundary module names to Raven mutable file areas (for FragilityMap & repair prompts).
MODULE_SOURCE_HINTS: dict[str, tuple[str, ...]] = {
    "planning": (
        "raven/agent/harness/planning.py",
        "benchmarks/appworld/agent_cli.py",
    ),
    "memory": (
        "raven/agent/harness/memory.py",
        "raven/agent/window/shrink.py",
        "raven/agent/window/compaction.py",
        "raven/agent/window/turn_log.py",
    ),
    "capability": (
        "raven/agent/harness/capability.py",
        "benchmarks/appworld/tool.py",
    ),
    "action": (
        "raven/agent/harness/action.py",
        "benchmarks/appworld/agent_cli.py",
        "raven/agent/loop/turn_path.py",
        "raven/agent/loop/no_progress.py",
        "raven/agent/loop/recovery.py",
    ),
    "tool_execute": (
        "benchmarks/appworld/tool.py",
        "raven/agent/loop/failure_streak.py",
        "raven/agent/loop/dead_end.py",
        "raven/agent/loop/recovery.py",
    ),
}


def _json_safe(obj: Any, *, max_str: int = 16000) -> Any:
    """Recursively coerce an object into bounded JSON-serializable data."""
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        if len(obj) > max_str:
            return obj[:max_str] + f"\n...[truncated {len(obj) - max_str} chars]"
        return obj
    if isinstance(obj, (list, tuple)):
        return [_json_safe(x, max_str=max_str) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _json_safe(v, max_str=max_str) for k, v in obj.items()}
    return _json_safe(repr(obj), max_str=max_str)


def _env_digest(executed_codes: list[str], preamble: Optional[str] = None) -> str:
    h = hashlib.sha256()
    if preamble:
        h.update(b"PREAMBLE:")
        h.update(preamble.encode("utf-8"))
        h.update(b"\0")
    for code in executed_codes:
        h.update(code.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()[:16]


# Parts of a Raven request that change on every run of the same harness and
# carry no task meaning. Two requests that differ only here are treated as the
# same request for fork-replay caching; everything else must match exactly.
#  - untrusted-data fence nonces: ``secrets.token_hex(4)`` per fenced block
#    (raven/security/trust.py), on the skill catalog and every tool result
#  - the runtime "Current Time:" line: real wall clock at minute granularity
#    (raven/agent/context/builder.py); AppWorld tasks run on the env's own clock
_FENCE_NONCE_RE = re.compile(r"((?:\[(?:BEGIN|END) UNTRUSTED [^\]\n#]*|tagged )#)[0-9a-f]{8}\b")
_CURRENT_TIME_RE = re.compile(r"Current Time: \d{4}-\d{2}-\d{2} \d{2}:\d{2} \([A-Za-z]+\) \([^)\n]*\)")


def _canonical_request(obj: Any) -> Any:
    """Drop untransmitted keys and mask per-run noise (see the patterns above).

    Underscore keys (``_row_id``, ``_turn_log_seq`` ...) are bookkeeping that no
    provider transport sends (raven/agent/window/turn_log.py), so excluding
    them is exact rather than an approximation.
    """
    if isinstance(obj, str):
        return _CURRENT_TIME_RE.sub("Current Time: <now>", _FENCE_NONCE_RE.sub(r"\1<nonce>", obj))
    if isinstance(obj, dict):
        return {k: _canonical_request(v) for k, v in obj.items() if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(obj, (list, tuple)):
        return [_canonical_request(x) for x in obj]
    return obj


def request_digest(messages: Any, tools: Any, model: Any) -> str:
    """Digest of what the action role sends to the LLM for one call.

    Computed over the full (untruncated) request after
    :func:`_canonical_request`, so two harnesses share a cached response only
    if the model would see the same input up to per-run noise.
    """
    payload = json.dumps(
        _canonical_request({"messages": messages, "tools": tools, "model": model}),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=repr,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _tool_names(tools: Any) -> list[Any]:
    return [
        (t.get("function") or {}).get("name") or t.get("name")
        for t in (tools or [])
        if isinstance(t, dict)
    ]


def _usage_from_llm_dict(usage: dict[str, Any] | None, *, live: bool = True) -> TokenUsage:
    if not isinstance(usage, dict):
        return TokenUsage(live_llm_calls=1 if live else 0, replayed_llm_calls=0 if live else 1)
    prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    cache_read = int(
        usage.get("cache_read_input_tokens")
        or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        or 0
    )
    if live:
        return TokenUsage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cache_read_tokens=cache_read,
            live_llm_calls=1,
        )
    return TokenUsage(
        replayed_llm_calls=1,
        saved_prompt_tokens=prompt,
        saved_completion_tokens=completion,
    )


_ERROR_CLASSIFICATION_FIELDS = frozenset(f.name for f in dataclasses.fields(ErrorClassification))


def _serialize_run_meta(rm: RunMeta | None) -> dict[str, Any] | None:
    if rm is None:
        return None
    trunc = (
        {"at_tokens": rm.truncation.at_tokens, "reason": rm.truncation.reason}
        if rm.truncation is not None
        else None
    )
    return {
        "truncation": trunc,
        "arguments_repaired": bool(rm.arguments_repaired),
        "last_of_turn": bool(rm.last_of_turn),
    }


def _deserialize_run_meta(data: dict[str, Any] | None) -> RunMeta | None:
    if not isinstance(data, dict):
        return None
    trunc_raw = data.get("truncation")
    trunc = (
        TruncationInfo(at_tokens=trunc_raw.get("at_tokens"), reason=trunc_raw.get("reason"))
        if isinstance(trunc_raw, dict)
        else None
    )
    return RunMeta(
        truncation=trunc,
        arguments_repaired=bool(data.get("arguments_repaired", False)),
        last_of_turn=bool(data.get("last_of_turn", False)),
    )


def _serialize_error_classification(ec: ErrorClassification | None) -> dict[str, Any] | None:
    if ec is None:
        return None
    return dataclasses.asdict(ec)


def _deserialize_error_classification(data: dict[str, Any] | None) -> ErrorClassification | None:
    if not isinstance(data, dict):
        return None
    kwargs = {k: v for k, v in data.items() if k in _ERROR_CLASSIFICATION_FIELDS}
    if "category" not in kwargs:
        return None
    return ErrorClassification(**kwargs)


def serialize_llm_response(resp: LLMResponse) -> dict[str, Any]:
    tool_calls: list[dict[str, Any]] = []
    for tc in (resp.tool_calls or []):
        tc_dict: dict[str, Any] = {
            "id": tc.id,
            "name": tc.name,
            "arguments": copy.deepcopy(tc.arguments),
        }
        psf = getattr(tc, "provider_specific_fields", None)
        if psf is not None:
            tc_dict["provider_specific_fields"] = copy.deepcopy(psf)
        fpsf = getattr(tc, "function_provider_specific_fields", None)
        if fpsf is not None:
            tc_dict["function_provider_specific_fields"] = copy.deepcopy(fpsf)
        rm = _serialize_run_meta(getattr(tc, "run_meta", None))
        if rm is not None:
            tc_dict["run_meta"] = rm
        tool_calls.append(tc_dict)
    out: dict[str, Any] = {
        "content": resp.content,
        "tool_calls": tool_calls,
        "finish_reason": resp.finish_reason,
        "usage": dict(resp.usage or {}),
        "reasoning_content": resp.reasoning_content,
        "thinking_blocks": copy.deepcopy(resp.thinking_blocks) if resp.thinking_blocks is not None else None,
        "truncated": bool(resp.truncated),
        "truncation_reason": resp.truncation_reason,
    }
    if getattr(resp, "max_tokens", None) is not None:
        out["max_tokens"] = resp.max_tokens
    if getattr(resp, "reasoning_ms", None) is not None:
        out["reasoning_ms"] = resp.reasoning_ms
    ec = _serialize_error_classification(getattr(resp, "error_classification", None))
    if ec is not None:
        out["error_classification"] = ec
    return out


def deserialize_llm_response(data: dict[str, Any]) -> LLMResponse:
    tool_calls = [
        ToolCallRequest(
            id=str(tc.get("id") or f"caho_tc_{i}"),
            name=str(tc["name"]),
            arguments=copy.deepcopy(tc.get("arguments") or {}),
            provider_specific_fields=(
                copy.deepcopy(tc.get("provider_specific_fields"))
                if tc.get("provider_specific_fields") is not None
                else None
            ),
            function_provider_specific_fields=(
                copy.deepcopy(tc.get("function_provider_specific_fields"))
                if tc.get("function_provider_specific_fields") is not None
                else None
            ),
            run_meta=_deserialize_run_meta(tc.get("run_meta")),
        )
        for i, tc in enumerate(data.get("tool_calls") or [])
    ]
    return LLMResponse(
        content=data.get("content"),
        tool_calls=tool_calls,
        finish_reason=str(data.get("finish_reason") or ("tool_calls" if tool_calls else "stop")),
        usage=dict(data.get("usage") or {}),
        reasoning_content=data.get("reasoning_content"),
        thinking_blocks=copy.deepcopy(data.get("thinking_blocks")) if data.get("thinking_blocks") is not None else None,
        truncated=bool(data.get("truncated", False)),
        truncation_reason=data.get("truncation_reason"),
        max_tokens=data.get("max_tokens"),
        reasoning_ms=data.get("reasoning_ms"),
        error_classification=_deserialize_error_classification(data.get("error_classification")),
    )


def build_intervened_llm_response(payload: dict[str, Any], orig_output: dict[str, Any]) -> LLMResponse:
    """Construct a valid LLMResponse from a counterfactual intervention payload."""
    if "tool_calls" in payload:
        return deserialize_llm_response(
            {
                "content": payload.get("content"),
                "tool_calls": payload["tool_calls"],
                "finish_reason": payload.get("finish_reason") or ("tool_calls" if payload["tool_calls"] else "stop"),
                "usage": {},
                "reasoning_content": payload.get("reasoning_content"),
            }
        )
    if "code" in payload and payload["code"] is not None:
        orig_tcs = orig_output.get("tool_calls") or []
        tc_id = str(orig_tcs[0]["id"]) if orig_tcs else "caho_cf_tc_0"
        return LLMResponse(
            content=payload.get("content") or "",
            tool_calls=[
                ToolCallRequest(
                    id=tc_id,
                    name="execute",
                    arguments={"code": str(payload["code"])},
                )
            ],
            finish_reason="tool_calls",
            usage={},
        )
    return LLMResponse(
        content=str(payload.get("content") or ""),
        tool_calls=[],
        finish_reason="stop",
        usage={},
    )


class StepTracker:
    """Tracks module-boundary checkpoints and drives fork replay / counterfactual intervention."""

    def __init__(
        self,
        *,
        mode: Literal["normal", "fork_replay", "intervene"] = "normal",
        source_checkpoints: Optional[list[Checkpoint]] = None,
        target_step_idx: Optional[int] = None,
        intervention: Optional[dict[str, Any]] = None,
        rng_seed: int = 0,
        perturbation: Optional[PerturbationSpec] = None,
        legacy_prefix_trusted: bool = False,
    ) -> None:
        if mode in ("fork_replay", "intervene"):
            if source_checkpoints is None or target_step_idx is None:
                raise ValueError(f"mode={mode!r} requires source_checkpoints and target_step_idx")
        if mode == "intervene" and intervention is None:
            raise ValueError("mode='intervene' requires an intervention payload")

        self.mode = mode
        self.source_checkpoints: list[Checkpoint] = list(source_checkpoints or [])
        self.target_step_idx = target_step_idx
        self.intervention = dict(intervention) if intervention is not None else None
        self.rng_seed = int(rng_seed)
        self.perturbation = perturbation
        # Source checkpoints written before request digests existed can only be
        # matched on their (truncated) messages; that is sound only when the
        # source trace came from the very same commit (same tool schemas).
        self.legacy_prefix_trusted = bool(legacy_prefix_trusted)

        self.checkpoints: list[Checkpoint] = []
        self.executed_codes: list[str] = []
        self.total_usage = TokenUsage()
        self._step_counter = 0
        self._fork_activated = False
        self.prefix_diverged_at: Optional[int] = None
        self.last_execute_perturbed_at_env: bool = False

    def next_step_idx(self) -> int:
        idx = self._step_counter
        self._step_counter += 1
        return idx

    def source_checkpoint(self, step_idx: int) -> Optional[Checkpoint]:
        if 0 <= step_idx < len(self.source_checkpoints):
            return self.source_checkpoints[step_idx]
        return None

    def in_prefix(self, step_idx: int) -> bool:
        """True while ``step_idx`` is before the fork point and still aligned with the source."""
        if self.mode not in ("fork_replay", "intervene"):
            return False
        assert self.target_step_idx is not None
        if step_idx >= self.target_step_idx:
            self._fork_activated = True
            return False
        return self.prefix_diverged_at is None

    def mark_diverged(self, step_idx: int) -> None:
        if self.prefix_diverged_at is None:
            self.prefix_diverged_at = step_idx

    def cached_action(
        self,
        step_idx: int,
        *,
        digest: str,
        messages_safe: Any,
        tool_names: list[Any],
    ) -> Optional[Checkpoint]:
        """Source action checkpoint whose response may be reused for this request, if any."""
        if not self.in_prefix(step_idx):
            return None
        src = self.source_checkpoint(step_idx)
        if src is None or src.module_name != "action":
            self.mark_diverged(step_idx)
            return None
        recorded = src.agent_state.get("request_digest")
        if recorded is not None:
            match = recorded == digest
        elif self.legacy_prefix_trusted:
            match = (
                _canonical_request(src.agent_state.get("messages")) == _canonical_request(messages_safe)
                and src.agent_state.get("tool_names") == tool_names
            )
        else:
            match = False
        if not match:
            self.mark_diverged(step_idx)
            return None
        return src

    def check_alignment(self, step_idx: int, module_name: str) -> None:
        """A live prefix step that lands on a different module than the source has diverged."""
        if self.in_prefix(step_idx):
            src = self.source_checkpoint(step_idx)
            if src is None or src.module_name != module_name:
                self.mark_diverged(step_idx)

    def should_intervene(self, step_idx: int, module_name: str) -> bool:
        if self.mode != "intervene" or self.target_step_idx is None:
            return False
        if self.prefix_diverged_at is not None:
            return False
        if step_idx != self.target_step_idx:
            return False
        src = self.source_checkpoint(step_idx)
        if src is not None and src.module_name != module_name:
            return False
        self._fork_activated = True
        return True

    def record(
        self,
        *,
        step_idx: int,
        module_name: str,
        agent_state: dict[str, Any],
        module_output: dict[str, Any],
        usage: Optional[TokenUsage] = None,
    ) -> Checkpoint:
        step_usage = usage or TokenUsage()
        self.total_usage.add(step_usage)
        preamble = self.perturbation.operator_preamble if self.perturbation else None
        cp = Checkpoint(
            step_idx=step_idx,
            module_name=module_name,
            agent_state=_json_safe(agent_state),
            env_snapshot_id=_env_digest(self.executed_codes, preamble),
            executed_codes=list(self.executed_codes),
            module_output=_json_safe(module_output, max_str=32000),
            usage=step_usage,
            rng_seed=self.rng_seed,
        )
        self.checkpoints.append(cp)
        return cp


class _InstrumentedPlanning:
    def __init__(self, inner: PlanningModule, tracker: StepTracker) -> None:
        self._inner = inner
        self._tracker = tracker

    async def prepare(self, request: PlanningRequest) -> PlanningResult:
        step_idx = self._tracker.next_step_idx()
        state_snap = {
            "task": request.task,
            "session_key": request.session_key,
            "messages": copy.deepcopy(request.messages),
        }
        if self._tracker.should_intervene(step_idx, "planning"):
            payload = self._tracker.intervention or {}
            if isinstance(payload.get("messages"), list):
                msgs = copy.deepcopy(payload["messages"])
            else:
                msgs = copy.deepcopy(request.messages)
                if note := payload.get("add_instruction"):
                    msgs.append({"role": "user", "content": str(note)})
            self._tracker.record(
                step_idx=step_idx,
                module_name="planning",
                agent_state=state_snap,
                module_output={"messages": msgs, "intervened": True},
            )
            return PlanningResult(messages=msgs)

        self._tracker.check_alignment(step_idx, "planning")
        res = await self._inner.prepare(request)
        self._tracker.record(
            step_idx=step_idx,
            module_name="planning",
            agent_state=state_snap,
            module_output={"messages": copy.deepcopy(res.messages)},
        )
        return res

    async def ask_advice(self, step: Any, participants: Sequence[Any]) -> str | None:
        return await self._inner.ask_advice(step, participants)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _InstrumentedMemory:
    def __init__(self, inner: MemoryModule, tracker: StepTracker) -> None:
        self._inner = inner
        self._tracker = tracker

    @property
    def owns_compaction(self) -> bool:
        return self._inner.owns_compaction

    def candidate_messages(self, session: Any) -> list[dict[str, Any]]:
        return self._inner.candidate_messages(session)

    def token_budget(self, selected_skills: list[Any] | None = None) -> Any:
        return self._inner.token_budget(selected_skills)

    async def assemble(
        self,
        session_key: str,
        session_messages: list[dict[str, Any]],
        budget: Any,
        *,
        turn: Any,
    ) -> Any:
        return await self._inner.assemble(session_key, session_messages, budget, turn=turn)

    async def shrink(
        self,
        messages: list[dict[str, Any]],
        *,
        pressure: WindowPressure,
        state: WindowState,
        model: str | None,
    ) -> ShrinkResult:
        # Only non-trivial pressures are checkpointed, except where the source
        # trace has a memory step at this index (prefix alignment or the
        # intervention point): there the step is recorded even if STANDING.
        peek_idx = self._tracker._step_counter
        src = self._tracker.source_checkpoint(peek_idx)
        force_step = (
            src is not None
            and src.module_name == "memory"
            and (self._tracker.in_prefix(peek_idx) or self._tracker.should_intervene(peek_idx, "memory"))
        )

        if force_step or pressure not in (WindowPressure.STANDING,):
            step_idx = self._tracker.next_step_idx()
            state_snap = {
                "pressure": pressure.value,
                "message_count": len(messages),
                "last_context_used": state.last_context_used,
            }
            if self._tracker.should_intervene(step_idx, "memory"):
                payload = self._tracker.intervention or {}
                if isinstance(payload.get("messages"), list):
                    out_msgs = copy.deepcopy(payload["messages"])
                    changed = True
                else:
                    out_msgs = copy.deepcopy(messages)
                    if note := payload.get("add_note"):
                        out_msgs.append({"role": "user", "content": str(note)})
                    changed = bool(payload.get("changed", True))
                self._tracker.record(
                    step_idx=step_idx,
                    module_name="memory",
                    agent_state=state_snap,
                    module_output={"messages": out_msgs, "changed": changed, "intervened": True},
                )
                return ShrinkResult(messages=out_msgs, changed=changed)

            self._tracker.check_alignment(step_idx, "memory")
            res = await self._inner.shrink(messages, pressure=pressure, state=state, model=model)
            self._tracker.record(
                step_idx=step_idx,
                module_name="memory",
                agent_state=state_snap,
                module_output={"messages": copy.deepcopy(res.messages), "changed": res.changed},
            )
            return res

        return await self._inner.shrink(messages, pressure=pressure, state=state, model=model)

    async def after_turn(self, session_key: str, outcome: dict[str, Any]) -> None:
        await self._inner.after_turn(session_key, outcome)

    async def ask_system_addendum(self, step: Any, participants: Sequence[Any]) -> Any:
        return await self._inner.ask_system_addendum(step, participants)

    async def ask_archive(self, step: Any, reply: str | None, participants: Sequence[Any]) -> Any:
        return await self._inner.ask_archive(step, reply, participants)

    async def ask_intake(self, text: str, step: Any, participants: Sequence[Any]) -> Any:
        return await self._inner.ask_intake(text, step, participants)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def apply_capability_intervention(tools: list[dict[str, Any]], payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the tool view a capability counterfactual shows the model.

    ``{"tools": [...]}`` replaces the view outright; ``{"descriptions":
    {name: text}}`` rewrites the description of the named tools.
    """
    if isinstance(payload.get("tools"), list):
        return copy.deepcopy(payload["tools"])
    out = copy.deepcopy(tools)
    descriptions = payload.get("descriptions") or {}
    if not isinstance(descriptions, dict):
        return out
    for tool in out:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else None
        name = (fn or {}).get("name") or tool.get("name")
        if name in descriptions:
            (fn if fn is not None else tool)["description"] = str(descriptions[name])
    return out


class _InstrumentedCapability:
    def __init__(self, inner: CapabilityModule, tracker: StepTracker) -> None:
        self._inner = inner
        self._tracker = tracker

    async def select(self, request: CapabilityRequest) -> CapabilitySelection:
        step_idx = self._tracker.next_step_idx()
        state_snap = {"iteration": request.iteration, "message_count": len(request.messages)}
        if self._tracker.should_intervene(step_idx, "capability"):
            base = await self._inner.select(request)
            tools = apply_capability_intervention(list(base.tools), self._tracker.intervention or {})
            self._tracker.record(
                step_idx=step_idx,
                module_name="capability",
                agent_state=state_snap,
                module_output={"tools": tools, "tool_names": _tool_names(tools), "intervened": True},
            )
            return CapabilitySelection(tools=tools)

        self._tracker.check_alignment(step_idx, "capability")
        sel = await self._inner.select(request)
        self._tracker.record(
            step_idx=step_idx,
            module_name="capability",
            agent_state=state_snap,
            module_output={"tools": copy.deepcopy(list(sel.tools)), "tool_names": _tool_names(sel.tools)},
        )
        return sel

    async def ask_select_tools(
        self, offered: list[dict[str, Any]], step: Any, participants: Sequence[Any]
    ) -> list[dict[str, Any]] | None:
        return await self._inner.ask_select_tools(offered, step, participants)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _InstrumentedAction:
    def __init__(self, inner: ActionModule, tracker: StepTracker) -> None:
        self._inner = inner
        self._tracker = tracker

    async def decide(self, request: ActionRequest) -> LLMResponse:
        step_idx = self._tracker.next_step_idx()
        names = _tool_names(request.tools)
        digest = request_digest(request.messages, request.tools, request.model)
        state_snap = {
            "model": request.model,
            "message_count": len(request.messages),
            "messages": copy.deepcopy(request.messages),
            "tool_names": names,
            "request_digest": digest,
        }

        src = self._tracker.cached_action(
            step_idx,
            digest=digest,
            messages_safe=_json_safe(request.messages),
            tool_names=names,
        )
        if src is not None:
            resp = deserialize_llm_response(src.module_output)
            replayed_usage = _usage_from_llm_dict(src.module_output.get("usage"), live=False)
            self._tracker.record(
                step_idx=step_idx,
                module_name="action",
                agent_state=state_snap,
                module_output=serialize_llm_response(resp),
                usage=replayed_usage,
            )
            return resp

        if self._tracker.should_intervene(step_idx, "action"):
            src_cp = self._tracker.source_checkpoint(step_idx)
            orig_out = src_cp.module_output if src_cp is not None else {}
            resp = build_intervened_llm_response(self._tracker.intervention or {}, orig_out)
            saved_usage = _usage_from_llm_dict(orig_out.get("usage"), live=False)
            self._tracker.record(
                step_idx=step_idx,
                module_name="action",
                agent_state=state_snap,
                module_output={**serialize_llm_response(resp), "intervened": True},
                usage=saved_usage,
            )
            return resp

        resp = await self._inner.decide(request)
        live_usage = _usage_from_llm_dict(resp.usage, live=True)
        self._tracker.record(
            step_idx=step_idx,
            module_name="action",
            agent_state=state_snap,
            module_output=serialize_llm_response(resp),
            usage=live_usage,
        )
        return resp

    def ask_judge(
        self,
        name: str,
        params: Mapping[str, Any],
        prior: Sequence[tuple[str, Mapping[str, Any]]],
        participants: Sequence[Any] = (),
    ) -> list[str]:
        return self._inner.ask_judge(name, params, prior, participants)

    async def ask_review(self, step: Any, participants: Sequence[Any]) -> Any:
        return await self._inner.ask_review(step, participants)

    async def ask_salvage(self, step: Any, participants: Sequence[Any]) -> Any | None:
        return await self._inner.ask_salvage(step, participants)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _InstrumentedExecuteTool(Tool):
    """Transparent proxy around AppWorldExecuteTool for checkpointing, intervention and perturbation."""

    def __init__(self, inner: Tool, tracker: StepTracker) -> None:
        self._inner = inner
        self._tracker = tracker

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def description(self) -> str:
        return self._inner.description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._inner.parameters

    @property
    def saw_complete_task(self) -> bool:
        return bool(getattr(self._inner, "saw_complete_task", False))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _apply_stdout_perturbation(self, output: str) -> str:
        pert = self._tracker.perturbation
        if pert is None:
            return output
        out = output
        if pert.stdout_prefix:
            out = pert.stdout_prefix + out
        if pert.stdout_suffix:
            out = out + pert.stdout_suffix
        return out

    async def execute(self, code: str = "", **kwargs: Any) -> str:
        step_idx = self._tracker.next_step_idx()
        state_snap = {"code": code, **({"extra_kwargs": kwargs} if kwargs else {})}

        if self._tracker.should_intervene(step_idx, "tool_execute"):
            payload = self._tracker.intervention or {}
            if payload.get("override_code") is not None:
                override_code = str(payload["override_code"])
                self._tracker.last_execute_perturbed_at_env = False
                live_out = await self._inner.execute(code=override_code, **kwargs)
                self._tracker.executed_codes.append(override_code)
                if payload.get("output") is not None:
                    out = str(payload["output"])
                else:
                    out = (
                        live_out
                        if self._tracker.last_execute_perturbed_at_env
                        else self._apply_stdout_perturbation(live_out)
                    )
            else:
                if payload.get("run_original_code", True):
                    await self._inner.execute(code=code, **kwargs)
                    self._tracker.executed_codes.append(code)
                out = str(payload.get("output") or "")
            self._tracker.record(
                step_idx=step_idx,
                module_name="tool_execute",
                agent_state=state_snap,
                module_output={"output": out, "intervened": True},
            )
            return out

        # Prefix and post-fork steps alike run the candidate's own tool code
        # against the live env, so the observation the model sees is the one
        # this harness would really produce.
        self._tracker.check_alignment(step_idx, "tool_execute")
        self._tracker.last_execute_perturbed_at_env = False
        live_out = await self._inner.execute(code=code, **kwargs)
        self._tracker.executed_codes.append(code)
        perturbed_out = (
            live_out
            if self._tracker.last_execute_perturbed_at_env
            else self._apply_stdout_perturbation(live_out)
        )
        self._tracker.record(
            step_idx=step_idx,
            module_name="tool_execute",
            agent_state=state_snap,
            module_output={"output": perturbed_out},
        )
        return perturbed_out


def instrument_agent(agent: Any, exec_tool: Tool, tracker: StepTracker) -> tuple[Any, _InstrumentedExecuteTool]:
    """Attach CAHO external instrumentation proxies to a live Raven AgentLoop + AppWorldExecuteTool."""
    orig_harness: HarnessModules = agent.harness
    agent.harness = HarnessModules(
        memory=_InstrumentedMemory(orig_harness.memory, tracker),
        planning=_InstrumentedPlanning(orig_harness.planning, tracker),
        capability=_InstrumentedCapability(orig_harness.capability, tracker),
        action=_InstrumentedAction(orig_harness.action, tracker),
    )
    wrapped_tool = _InstrumentedExecuteTool(exec_tool, tracker)
    agent.tools.register(wrapped_tool)
    return agent, wrapped_tool


def format_trace_summary(trace_checkpoints: list[Checkpoint], *, max_chars: int = 12000) -> str:
    """Render a compact step-by-step summary of checkpoints for M_meta diagnosis."""
    lines: list[str] = []
    for cp in trace_checkpoints:
        mod = cp.module_name
        if mod == "planning":
            msgs = cp.agent_state.get("messages") or []
            lines.append(f"[step {cp.step_idx}] planning (messages={len(msgs)})")
        elif mod == "memory":
            lines.append(
                f"[step {cp.step_idx}] memory.shrink pressure={cp.agent_state.get('pressure')} "
                f"changed={cp.module_output.get('changed')}"
            )
        elif mod == "action":
            tcs = cp.module_output.get("tool_calls") or []
            if tcs:
                code = str((tcs[0].get("arguments") or {}).get("code") or "")
                snippet = code if len(code) <= 400 else code[:400] + " ..."
                lines.append(f"[step {cp.step_idx}] action -> execute:\n{snippet}")
            else:
                text = str(cp.module_output.get("content") or "")
                snippet = text if len(text) <= 400 else text[:400] + " ..."
                lines.append(f"[step {cp.step_idx}] action -> final:\n{snippet}")
        elif mod == "capability":
            lines.append(f"[step {cp.step_idx}] capability tools={cp.module_output.get('tool_names')}")
        elif mod == "tool_execute":
            out = str(cp.module_output.get("output") or "")
            snippet = out if len(out) <= 500 else out[:500] + " ..."
            lines.append(f"[step {cp.step_idx}] tool_execute stdout:\n{snippet}")
        else:
            lines.append(f"[step {cp.step_idx}] {mod}: {json.dumps(cp.module_output, ensure_ascii=False)[:300]}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        half = max_chars // 2
        text = text[:half] + f"\n\n... [truncated {len(text) - max_chars} chars] ...\n\n" + text[-half:]
    return text
