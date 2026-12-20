"""Tool-call serialization and request-time conversion of stored tool history."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Any

from raven.contracts.llm_provider import ToolCallRequest
from raven.utils.messages import INTERRUPTED_TOOL_RESULT


def _safe_call_id(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        return value
    if not value:
        return "call_0"
    return f"call_{hashlib.sha256(value.encode()).hexdigest()[:24]}"


def _is_interruption_placeholder(message: dict[str, Any]) -> bool:
    content = message.get("content")
    if isinstance(content, list) and len(content) == 1:
        block = content[0]
        if isinstance(block, dict) and block.get("type") == "text":
            content = block.get("text")
    return content == INTERRUPTED_TOOL_RESULT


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
    Each call consumes one result. A real result supersedes a placeholder left
    by an incomplete write or a history read.
    """
    used_ids: set[str] = set()
    result_positions: dict[str, int] = {}
    matched_ids: dict[str, str] = {}
    next_occurrence: dict[str, int] = {}
    pending: dict[str, deque[str]] = {}
    pending_refs: dict[str, list[str]] = {}
    converted = []
    for message in messages:
        if message.get("role") == "tool":
            stored_id = message.get("tool_call_id")
            raw = str(stored_id or "")
            key = raw
            if not pending.get(raw) and raw in pending_refs:
                refs = [ref for ref in pending_refs[raw] if pending[ref]]
                if not refs:
                    refs = [ref for ref in pending_refs[raw] if ref in matched_ids]
                if not refs:
                    continue
                key = refs[0]
            if pending.get(key):
                call_id = pending[key].popleft()
                matched_ids[key] = call_id
            elif key in matched_ids:
                call_id = matched_ids[key]
            else:
                call_id = normalize_call_id(raw.partition("|")[0] if split_responses_ids else raw)
            row = message if call_id == stored_id else {**message, "tool_call_id": call_id}
            if (position := result_positions.get(call_id)) is not None:
                if _is_interruption_placeholder(converted[position]) and not _is_interruption_placeholder(message):
                    converted[position] = row
                continue
            result_positions[call_id] = len(converted)
            converted.append(row)
            continue

        calls = message.get("tool_calls")
        if message.get("role") != "assistant" or not isinstance(calls, list) or not calls:
            converted.append(message)
            continue

        # A bare ID from an earlier batch can be an alias for a new call.
        pending = defaultdict(deque)
        pending_refs = defaultdict(list)
        matched_ids.clear()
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
            while call_id in used_ids or call_id in result_positions:
                call_id = normalize_call_id(f"{wire_id}:{occurrence}")
                occurrence += 1
            next_occurrence[base_id] = occurrence
            used_ids.add(call_id)
            pending[raw].append(call_id)
            if sep:
                refs = pending_refs[call_ref]
                if raw not in refs:
                    refs.append(raw)
            if base_id != raw:
                refs = pending_refs[base_id]
                if raw not in refs:
                    refs.append(raw)
            request_id = f"{call_id}{sep}{item_id}" if split_responses_ids and item_id else call_id
            converted_calls.append({**call, "id": request_id})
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
