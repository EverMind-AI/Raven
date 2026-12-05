"""Tool-call serialization and request-time conversion of stored tool history."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Any

from raven.contracts.llm_provider import ToolCallRequest


def _safe_call_id(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        return value
    if not value:
        return "call_0"
    return f"call_{hashlib.sha256(value.encode()).hexdigest()[:24]}"


def convert_context_for_model(
    messages: list[dict[str, Any]],
    *,
    normalize_call_id: Callable[[str], str] = _safe_call_id,
    split_responses_ids: bool = False,
) -> list[dict[str, Any]]:
    """Project tool IDs into the target request while preserving stored messages.

    Raven records a tool batch in call order, followed by its results. Match
    the stored IDs within that batch before converting them: two Responses
    calls can share a bare call ID while their stored item IDs differ.
    """
    used_ids: set[str] = set()
    next_occurrence: dict[str, int] = {}
    pending: dict[str, deque[str]] = {}
    pending_refs: dict[str, set[str]] = {}
    converted = []
    for message in messages:
        if message.get("role") == "tool":
            stored_id = message.get("tool_call_id")
            raw = str(stored_id or "")
            matches = pending.get(raw)
            if not matches and "|" not in raw:
                refs = [ref for ref in pending_refs.get(raw, ()) if pending[ref]]
                if len(refs) == 1:
                    matches = pending[refs[0]]
            if matches:
                call_id = matches.popleft()
            else:
                call_id = normalize_call_id(raw.partition("|")[0] if split_responses_ids else raw)
            converted.append(message if call_id == stored_id else {**message, "tool_call_id": call_id})
            continue

        calls = message.get("tool_calls")
        if message.get("role") != "assistant" or not isinstance(calls, list) or not calls:
            converted.append(message)
            continue

        batch: dict[str, deque[str]] = defaultdict(deque)
        batch_refs: dict[str, set[str]] = defaultdict(set)
        converted_calls = []
        for call in calls:
            if not isinstance(call, dict):
                converted_calls.append(call)
                continue
            stored_id = call.get("id")
            raw = str(stored_id or "")
            call_ref, sep, item_id = raw.partition("|")
            wire_id = call_ref if split_responses_ids else raw
            base_id = normalize_call_id(wire_id)
            call_id = base_id
            occurrence = next_occurrence.get(base_id, 1)
            while call_id in used_ids:
                call_id = normalize_call_id(f"{wire_id}:{occurrence}")
                occurrence += 1
            next_occurrence[base_id] = occurrence
            used_ids.add(call_id)
            batch[raw].append(call_id)
            if sep:
                batch_refs[call_ref].add(raw)
            request_id = f"{call_id}{sep}{item_id}" if split_responses_ids and item_id else call_id
            converted_calls.append({**call, "id": request_id})
        pending.update(batch)
        pending_refs.update(batch_refs)
        converted.append({**message, "tool_calls": converted_calls})
    return converted


def openai_tool_call(call: ToolCallRequest) -> dict[str, Any]:
    """Serialize ``call`` to an OpenAI-style tool_call payload."""
    tool_call: dict[str, Any] = {
        "id": call.id,
        "type": "function",
        "function": {
            "name": call.name,
            "arguments": json.dumps(call.arguments, ensure_ascii=False),
        },
    }
    if call.provider_specific_fields:
        tool_call["provider_specific_fields"] = call.provider_specific_fields
    if call.function_provider_specific_fields:
        tool_call["function"]["provider_specific_fields"] = call.function_provider_specific_fields
    return tool_call
