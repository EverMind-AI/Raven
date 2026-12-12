"""Payload validation for the saved history window and the preceding request."""

from __future__ import annotations

from typing import Any

from raven.context_engine.history.compacting.window import HistoryWindow, request_from_payload


def _window_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "message_count": 1,
        "gates": [True, True],
        "call_args_limit": 1024,
        "rows": [[0, [{"role": "user", "content": "hello"}]]],
        "pruned": [],
        "checkpoint_id": None,
        "checkpoint_message": None,
        "inline_refs": False,
    }
    payload.update(overrides)
    return payload


def test_an_empty_projection_group_is_rejected() -> None:
    """A row entry whose group holds no messages cannot project the ordinal."""
    assert HistoryWindow.from_payload(_window_payload(), message_count=1) is not None
    assert HistoryWindow.from_payload(_window_payload(rows=[[0, []]]), message_count=1) is None


def test_a_request_with_no_messages_is_rejected() -> None:
    """The shared non-empty rule also refuses a preceding request with no messages."""
    request = {
        "messages": [{"role": "system", "content": "hello"}],
        "keys": [["system", "hello"]],
        "model": "stub",
        "tools": None,
    }
    assert request_from_payload(request, message_count=1) is not None
    assert request_from_payload({**request, "messages": [], "keys": []}, message_count=1) is None
