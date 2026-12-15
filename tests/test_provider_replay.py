"""Replay projection: destination identity, wrapper resolution and carriers."""

from __future__ import annotations

import json
from types import SimpleNamespace

from raven.contracts.llm_provider import LLMProvider as ProviderContract
from raven.providers.replay import (
    BLOCKS,
    NO_REASONING,
    TEXT,
    ReplayDestination,
    carrier_for,
    destination_for,
    is_responses_destination,
    responses_destination_identity,
)


class _RaisingWire:
    provider_name = "custom"
    api_base = "https://example.test/v1"

    def wire_model_id(self, model: str) -> str:
        raise RuntimeError("cannot resolve")


class _RaisingWrapper:
    def reasoning_destination(self, model: str | None = None) -> None:
        raise RuntimeError("wrapper cannot resolve")

    def wire_model_id(self, model: str) -> str:
        return model


def test_contract_reasoning_destination_defaults_to_self() -> None:
    target = object()
    assert ProviderContract.reasoning_destination(target) is target


def test_responses_destination_identity_uses_the_default_model() -> None:
    class _Provider:
        provider_name = "deepseek"
        api_base = "https://api.deepseek.com/v1/"
        default_api_base = "https://ignored.example"

        def get_default_model(self) -> str:
            return "deepseek/deepseek-flash"

        def wire_model_id(self, model: str) -> str:
            return model.split("/", 1)[-1]

    provider = _Provider()

    assert responses_destination_identity(provider) == responses_destination_identity(
        provider, "deepseek/deepseek-flash"
    )
    assert json.loads(responses_destination_identity(provider)) == {
        "api_base": "https://api.deepseek.com/v1",
        "gateway": "",
        "provider": "deepseek",
        "wire_model": "deepseek-flash",
    }


def test_responses_destination_identity_without_a_known_model_stays_empty() -> None:
    provider = SimpleNamespace(provider_name="custom", api_base="", default_api_base="https://default.test/")

    assert json.loads(responses_destination_identity(provider, None)) == {
        "api_base": "https://default.test",
        "gateway": "",
        "provider": "custom",
        "wire_model": "",
    }


def test_responses_destination_identity_falls_back_to_the_stored_model_on_resolution_error() -> None:
    payload = json.loads(responses_destination_identity(_RaisingWire(), "stored/model"))

    assert payload["wire_model"] == "stored/model"
    assert payload["api_base"] == "https://example.test/v1"
    assert payload["provider"] == "custom"


def test_responses_destination_identity_uses_the_model_when_no_resolver_is_available() -> None:
    provider = SimpleNamespace(provider_name="custom", api_base="https://example.test/v1")

    payload = json.loads(responses_destination_identity(provider, "model-id"))

    assert payload["wire_model"] == "model-id"
    assert payload["gateway"] == ""


def test_destination_for_is_none_when_no_provider_or_model_is_known() -> None:
    assert destination_for(None, None) is None
    assert destination_for(SimpleNamespace(), None) is None


def test_destination_for_falls_back_when_a_wrapper_cannot_resolve() -> None:
    assert destination_for(_RaisingWrapper(), "gpt-4o") == ReplayDestination(TEXT, None)


def test_carrier_for_returns_none_only_when_the_destination_is_unknown() -> None:
    assert carrier_for(None, None) is None
    assert carrier_for(None, "anthropic/claude-sonnet-4-5") == BLOCKS
    assert carrier_for(None, "gpt-4o") == TEXT


def test_a_codex_named_provider_without_the_flag_is_not_a_responses_destination() -> None:
    for provider in (
        SimpleNamespace(provider_name="openai_codex"),
        SimpleNamespace(provider_name="openai_codex", api_protocol="responses"),
    ):
        assert not is_responses_destination(provider)
        assert destination_for(provider, "gpt-5") == ReplayDestination(NO_REASONING)
