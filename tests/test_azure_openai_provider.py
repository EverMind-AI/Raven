"""Timeout behavior for AzureOpenAIProvider (issue #150).

The Azure path uses a raw httpx client with a per-read timeout, which cannot
bound a backend that trickles bytes. A wall-clock cap wraps the awaited POST so
a stalled endpoint yields a structured, retryable error instead of hanging.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from raven.contracts.llm_provider import GenerationSettings
from raven.providers.azure_openai_provider import AzureOpenAIProvider
from raven.providers.usage import normalize_usage


class _HangingClient:
    """httpx.AsyncClient stand-in whose POST never returns."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "_HangingClient":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def post(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(10)


class _FakeResponse:
    """httpx.Response stand-in carrying just what the non-200 branch reads."""

    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text


def _non_ok_client_cls(status_code: int, text: str) -> type:
    """Build an httpx.AsyncClient stand-in whose POST returns a fixed non-200 response."""

    class _Client:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def post(self, *args: Any, **kwargs: Any) -> _FakeResponse:
            return _FakeResponse(status_code, text)

    return _Client


def _make_provider(timeout: float) -> AzureOpenAIProvider:
    provider = AzureOpenAIProvider(
        api_key="test-key",
        api_base="https://example.openai.azure.com",
        default_model="gpt-4o",
    )
    provider.generation = GenerationSettings(timeout=timeout)
    return provider


@pytest.mark.asyncio
async def test_chat_wall_clock_cap_returns_classified_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "raven.providers.azure_openai_provider.httpx.AsyncClient",
        _HangingClient,
    )
    provider = _make_provider(timeout=0.05)
    resp = await provider.chat(messages=[{"role": "user", "content": "hi"}], model="gpt-4o")
    assert resp.finish_reason == "error"
    assert resp.error_classification is not None
    assert resp.error_classification.category == "network"
    assert resp.error_classification.retryable is True


@pytest.mark.asyncio
async def test_a_rendered_404_body_classifies_as_model_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """The status code is real here (``response.status_code``), unlike the
    swallowed-string path ``classify_error`` degrades to elsewhere -- so this
    is classified from it directly, before the response becomes a string.
    """
    monkeypatch.setattr(
        "raven.providers.azure_openai_provider.httpx.AsyncClient",
        _non_ok_client_cls(404, "Resource not found"),
    )
    provider = _make_provider(timeout=5.0)
    resp = await provider.chat(messages=[{"role": "user", "content": "hi"}], model="gpt-4o")
    assert resp.finish_reason == "error"
    assert resp.error_classification is not None
    assert resp.error_classification.category == "model_unavailable"
    assert resp.error_classification.should_fallback is True
    assert "404" in (resp.content or "")


def test_a_configured_deployment_decides_the_url_path() -> None:
    """The deployment is a connection parameter, not part of the model id.

    It used to be read off the model id, which forced Azure's ids to be spelled
    without the prefix every other provider carries -- a connection detail
    dictating the shape of a stored model id.
    """
    provider = AzureOpenAIProvider(
        api_key="k",
        api_base="https://x.openai.azure.com",
        default_model="azure_openai/gpt-4o",
        deployment="my-prod-deployment",
    )
    url = provider._build_chat_url("azure_openai/gpt-4o")
    assert "/deployments/my-prod-deployment/chat/completions" in url
    assert "azure_openai" not in url


def test_without_a_deployment_the_model_id_still_names_it() -> None:
    """Configs written before the field exists must keep working unchanged."""
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")
    assert "/deployments/my-deployment/chat/completions" in provider._build_chat_url("my-deployment")


def test_the_api_version_comes_from_config_rather_than_the_client() -> None:
    """A tenant on another version had no way to say so while it was hardcoded."""
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com", api_version="2025-01-01")
    assert provider._build_chat_url("d").endswith("?api-version=2025-01-01")


@pytest.mark.asyncio
async def test_a_non_200_renders_the_canonical_error_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """Azure's error content must carry the canonical
    ``Error calling LLM (<category>@<provider>)`` shape: the CLI's
    diagnosis + fix-hint renderer keys off it, and a raw body here renders
    as a fake agent reply with exit 0."""
    from raven.providers.base import parse_llm_error

    monkeypatch.setattr(
        "raven.providers.azure_openai_provider.httpx.AsyncClient",
        _non_ok_client_cls(401, '{"error":{"message":"invalid subscription key","code":"401"}}'),
    )
    provider = _make_provider(timeout=5.0)
    resp = await provider.chat(messages=[{"role": "user", "content": "hi"}], model="gpt-4o")

    assert resp.finish_reason == "error"
    parsed = parse_llm_error(resp.content)
    assert parsed is not None, resp.content
    category, provider_name, detail = parsed
    assert category == "auth"
    assert provider_name == "azure_openai"
    assert "invalid subscription key" in detail
    assert '{"error"' not in (resp.content or "")


@pytest.mark.asyncio
async def test_a_raised_exception_renders_the_canonical_error_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """The swallowed-exception branch must also produce the canonical shape,
    not a raw ``Error calling Azure OpenAI: repr(e)`` string."""
    from raven.providers.base import parse_llm_error

    class _RaisingClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_RaisingClient":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def post(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("connection reset by peer")

    monkeypatch.setattr("raven.providers.azure_openai_provider.httpx.AsyncClient", _RaisingClient)
    provider = _make_provider(timeout=5.0)
    resp = await provider.chat(messages=[{"role": "user", "content": "hi"}], model="gpt-4o")

    assert resp.finish_reason == "error"
    parsed = parse_llm_error(resp.content)
    assert parsed is not None, resp.content
    category, provider_name, detail = parsed
    assert category == "network"
    assert provider_name == "azure_openai"
    assert "connection reset by peer" in detail


def test_an_unparseable_response_shape_renders_the_canonical_error_content() -> None:
    """The response-parsing branch is an error outlet too and must not leak
    a raw ``Error parsing Azure OpenAI response`` string past the renderer."""
    from raven.providers.base import parse_llm_error

    provider = _make_provider(timeout=5.0)
    resp = provider._parse_response({})

    assert resp.finish_reason == "error"
    parsed = parse_llm_error(resp.content)
    assert parsed is not None, resp.content
    assert parsed[1] == "azure_openai"


def test_arguments_that_needed_repair_are_reported_as_such() -> None:
    """A cut mid-arguments arrives as an unclosed blob, and json_repair closes
    it silently -- so the parsed call looks well-formed to everything after.

    Measured against a truncated `write_file` blob: every cut position that
    loses a field leaves JSON that will not parse, which makes the repair the
    one local, certain signal that a call did not finish arriving. It was
    already being performed here; only the fact of it was dropped, leaving this
    transport unable to refuse a cut-off call the way the others can.
    """
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    def response(arguments: str) -> dict:
        return {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [{"id": "c1", "function": {"name": "write_file", "arguments": arguments}}],
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }

    whole = provider._parse_response(response('{"path": "a.py", "content": "done"}'))
    assert whole.tool_calls[0].run_meta is None

    cut = provider._parse_response(response('{"path": "a.py", "content": "import ran'))
    assert cut.tool_calls[0].run_meta is not None
    assert cut.tool_calls[0].run_meta.arguments_repaired is True
    # Still repaired: the signal is additional, not a replacement.
    assert cut.tool_calls[0].arguments["content"] == "import ran"


@pytest.mark.parametrize(
    "choice",
    [{"message": {"content": "hi"}}, {"message": {"content": "hi"}, "finish_reason": None}],
    ids=["absent", "null"],
)
def test_a_missing_finish_reason_reads_unknown(choice: dict) -> None:
    """A choice that names no finish_reason never said how it ended. ``stop`` was
    filled in for it, so a reply cut by the connection read as a finished one."""
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    response = provider._parse_response({"choices": [choice]})

    assert response.content == "hi"
    assert response.finish_reason == "unknown"


def test_reasoning_tokens_are_kept() -> None:
    """The count says a turn that returned nothing still thought; the Chat
    Completions usage block carries it under ``completion_tokens_details``."""
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    response = provider._parse_response(
        {
            "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 900,
                "total_tokens": 1000,
                "completion_tokens_details": {"reasoning_tokens": 812},
            },
        }
    )

    assert response.usage["reasoning_tokens"] == 812
    assert response.usage["completion_tokens"] == 900


def test_a_response_that_reports_no_reasoning_tokens_gets_no_count() -> None:
    """Absent is not zero: a count that was never reported cannot be told apart
    from a turn that did not think once it is written down as 0."""
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    def usage(**extra: object) -> dict:
        body = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, **extra}
        choice = {"message": {"content": "hi"}, "finish_reason": "stop"}
        return provider._parse_response({"choices": [choice], "usage": body}).usage

    assert "reasoning_tokens" not in usage()
    assert "reasoning_tokens" not in usage(completion_tokens_details={})
    assert usage(completion_tokens_details={"reasoning_tokens": 0})["reasoning_tokens"] == 0


def _gpt_payload(
    deployment: str,
    *,
    tools: bool,
    reasoning_effort: str | None = None,
    configured_deployment: str = "",
) -> dict[str, Any]:
    provider = AzureOpenAIProvider(
        api_key="k",
        api_base="https://x.openai.azure.com",
        deployment=configured_deployment,
    )
    tool_list = [{"type": "function", "function": {"name": "f", "parameters": {}}}] if tools else None
    return provider._prepare_request_payload(
        deployment,
        [{"role": "user", "content": "hi"}],
        tools=tool_list,
        reasoning_effort=reasoning_effort,
    )


def test_gpt5_with_tools_defaults_to_no_reasoning() -> None:
    """GPT-5.x chat completions 400 on tools without reasoning_effort=none."""
    payload = _gpt_payload("gpt-5.6-sol", tools=True)
    assert payload["reasoning_effort"] == "none"
    assert "temperature" not in payload


def test_gpt5_tools_force_none_over_configured_effort() -> None:
    payload = _gpt_payload("gpt-5.6-sol", tools=True, reasoning_effort="medium")
    assert payload["reasoning_effort"] == "none"


@pytest.mark.parametrize("deployment", ["gpt-6", "gpt-6.1-sol", "gpt-10"])
def test_gpt6_and_later_with_tools_keep_reasoning_setting(deployment: str) -> None:
    """The gpt-5 tools rule does not extend to newer generations."""
    payload = _gpt_payload(deployment, tools=True)
    assert "reasoning_effort" not in payload
    assert "temperature" not in payload


def test_gpt6_tools_keep_configured_effort() -> None:
    payload = _gpt_payload("gpt-6.1-sol", tools=True, reasoning_effort="medium")
    assert payload["reasoning_effort"] == "medium"
    assert "temperature" not in payload


def test_gpt5_without_tools_keeps_configured_effort() -> None:
    payload = _gpt_payload("gpt-5.6-sol", tools=False, reasoning_effort="medium")
    assert payload["reasoning_effort"] == "medium"


def test_gpt5_without_tools_gets_no_injected_effort() -> None:
    payload = _gpt_payload("gpt-5.6-sol", tools=False)
    assert "reasoning_effort" not in payload


def test_other_deployments_are_untouched() -> None:
    payload = _gpt_payload("gpt-4o", tools=True)
    assert "reasoning_effort" not in payload
    assert payload["temperature"] == 0.7


def test_cached_prompt_tokens_are_kept() -> None:
    """Chat Completions reports prompt-cache hits under ``prompt_tokens_details``;
    dropping them leaves cached input counted as fresh input in usage."""
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    def usage(**extra: object) -> dict:
        body = {"prompt_tokens": 2006, "completion_tokens": 300, "total_tokens": 2306, **extra}
        choice = {"message": {"content": "hi"}, "finish_reason": "stop"}
        return provider._parse_response({"choices": [choice], "usage": body}).usage

    assert usage(prompt_tokens_details={"cached_tokens": 1920})["cache_read_input_tokens"] == 1920
    assert usage(prompt_tokens_details={"cached_tokens": 0})["cache_read_input_tokens"] == 0
    assert "cache_read_input_tokens" not in usage()
    assert "cache_read_input_tokens" not in usage(prompt_tokens_details={})
    # Explicit nulls read as "not reported", the same as an absent key.
    assert "cache_read_input_tokens" not in usage(prompt_tokens_details=None)
    assert "cache_read_input_tokens" not in usage(prompt_tokens_details={"cached_tokens": None})
    # A count of the wrong type is treated as unreported, per ``token_count``.
    assert "cache_read_input_tokens" not in usage(prompt_tokens_details={"cached_tokens": "1920"})
    # End to end: ``prompt_tokens`` already holds the cached count, so
    # normalizing subtracts it instead of counting it twice.
    counts = normalize_usage(usage(prompt_tokens_details={"cached_tokens": 1920}))
    assert counts["input_tokens"] == 86
    assert counts["cache_read_tokens"] == 1920


def test_cached_write_tokens_are_kept() -> None:
    """GPT-5.6 and later also report prompt-cache writes; the LiteLLM and
    Responses paths map the same wire shape, and the direct Azure path must
    record it too. Absent is not zero: only a reported count is written."""
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    def usage(**extra: object) -> dict:
        body = {"prompt_tokens": 2006, "completion_tokens": 300, "total_tokens": 2306, **extra}
        choice = {"message": {"content": "hi"}, "finish_reason": "stop"}
        return provider._parse_response({"choices": [choice], "usage": body}).usage

    assert usage(prompt_tokens_details={"cache_write_tokens": 100})["cache_creation_input_tokens"] == 100
    assert usage(prompt_tokens_details={"cache_write_tokens": 0})["cache_creation_input_tokens"] == 0
    assert "cache_creation_input_tokens" not in usage()
    assert "cache_creation_input_tokens" not in usage(prompt_tokens_details={})
    assert "cache_creation_input_tokens" not in usage(prompt_tokens_details={"cache_write_tokens": None})
    assert "cache_creation_input_tokens" not in usage(prompt_tokens_details={"cache_write_tokens": "100"})


@pytest.mark.parametrize(
    "deployment",
    ["gpt-5", "gpt-5.6-sol", "gpt-6", "gpt-6.1-sol", "GPT-6.x", "gpt-10", "gpt-20", "gpt-36", "gpt-50"],
)
def test_later_gpt_generations_get_no_temperature(deployment: str) -> None:
    payload = _gpt_payload(deployment, tools=False)
    assert "temperature" not in payload


@pytest.mark.parametrize("deployment", ["mygpt-5", "prodgpt-5", "notgpt-5", "agpt-5.6-sol", "mygpt-50"])
def test_gpt5_glued_substring_names_get_no_temperature(deployment: str) -> None:
    """The main substring protection for names containing gpt-5 is preserved."""
    payload = _gpt_payload(deployment, tools=False)
    assert "temperature" not in payload


@pytest.mark.parametrize(
    "deployment",
    ["gpt-4o-gpt-6", "gpt-35-turbo-gpt-6", "gpt-40-gpt-6", "gpt-4o-gpt-10", "gpt-49-gpt-20"],
)
def test_any_gpt5_or_later_token_gets_no_temperature(deployment: str) -> None:
    """Every standalone gpt-<number> token is inspected, past legacy tokens."""
    payload = _gpt_payload(deployment, tools=False)
    assert "temperature" not in payload


@pytest.mark.parametrize("deployment", ["gpt6", "notgpt-6", "agpt-10"])
def test_gpt_names_without_a_token_boundary_or_hyphen_keep_temperature(deployment: str) -> None:
    """Only a standalone ``gpt-<number>`` token is recognized as a generation."""
    payload = _gpt_payload(deployment, tools=False)
    assert payload["temperature"] == 0.7


@pytest.mark.parametrize("deployment", ["gpt-4", "gpt-4o", "gpt-4.1", "gpt-4.5", "my-gpt-4-deployment"])
def test_gpt4_family_keeps_temperature(deployment: str) -> None:
    payload = _gpt_payload(deployment, tools=False)
    assert payload["temperature"] == 0.7


@pytest.mark.parametrize("deployment", ["gpt-40", "gpt-41", "gpt-49"])
def test_gpt4_generation_numbers_keep_temperature_without_reasoning_effort(deployment: str) -> None:
    """Two-digit 40-49 names are GPT-4.x shorthands, so they keep temperature."""
    payload = _gpt_payload(deployment, tools=False)
    assert payload["temperature"] == 0.7
    assert "reasoning_effort" not in payload


@pytest.mark.parametrize("deployment", ["gpt-40", "gpt-41", "gpt-49"])
def test_gpt4_generation_numbers_with_tools_stay_untouched(deployment: str) -> None:
    payload = _gpt_payload(deployment, tools=True)
    assert payload["temperature"] == 0.7
    assert "reasoning_effort" not in payload


@pytest.mark.parametrize("deployment", ["o1", "o3", "o4", "o1-mini", "O4-mini", "azure_openai/o3-mini"])
def test_o_series_names_get_no_temperature(deployment: str) -> None:
    payload = _gpt_payload(deployment, tools=False)
    assert "temperature" not in payload


@pytest.mark.parametrize("configured_deployment", ["demo1", "demo3", "demo4"])
def test_o_series_substrings_in_a_deployment_keep_temperature(configured_deployment: str) -> None:
    payload = _gpt_payload("azure_openai/gpt-4o", tools=False, configured_deployment=configured_deployment)
    assert payload["temperature"] == 0.7


@pytest.mark.parametrize("deployment", ["myo1", "prodo3", "teamo4"])
def test_o_series_tokens_glued_to_letters_keep_temperature(deployment: str) -> None:
    payload = _gpt_payload(deployment, tools=False)
    assert payload["temperature"] == 0.7


@pytest.mark.parametrize("deployment", ["gpt-35-turbo", "gpt-35-turbo-16k", "gpt-35turbo"])
def test_legacy_gpt35_family_keeps_temperature(deployment: str) -> None:
    payload = _gpt_payload(deployment, tools=False)
    assert payload["temperature"] == 0.7


@pytest.mark.parametrize("deployment", ["gpt-35-turbo", "gpt-35turbo"])
def test_legacy_gpt35_with_tools_stays_untouched(deployment: str) -> None:
    payload = _gpt_payload(deployment, tools=True)
    assert payload["temperature"] == 0.7
    assert "reasoning_effort" not in payload


@pytest.mark.parametrize("deployment", ["gpt-4o-gpt-35-turbo", "gpt-35-turbo-gpt-4o", "gpt-40-gpt-49"])
def test_names_with_only_gpt4_or_gpt35_tokens_keep_temperature(deployment: str) -> None:
    payload = _gpt_payload(deployment, tools=False)
    assert payload["temperature"] == 0.7


@pytest.mark.parametrize(
    ("configured_deployment", "model_id", "keeps_temperature"),
    [
        ("gpt-6-eu", "azure_openai/gpt-4o", False),
        ("gpt-20-eu", "azure_openai/gpt-4o", False),
        ("my-prod-deployment", "azure_openai/gpt-6.1-sol", False),
        ("gpt-4-eu", "azure_openai/gpt-4o", True),
        ("gpt-35-turbo", "azure_openai/gpt-35-turbo", True),
    ],
)
def test_the_effective_deployment_decides_temperature(
    configured_deployment: str,
    model_id: str,
    keeps_temperature: bool,
) -> None:
    payload = _gpt_payload(model_id, tools=False, configured_deployment=configured_deployment)
    if keeps_temperature:
        assert payload["temperature"] == 0.7
    else:
        assert "temperature" not in payload


def test_a_configured_gpt6_deployment_with_tools_stays_untouched_by_gpt5_rule() -> None:
    payload = _gpt_payload("azure_openai/gpt-4o", tools=True, configured_deployment="gpt-6-eu")
    assert "reasoning_effort" not in payload
    assert "temperature" not in payload


def test_gpt5_tools_rule_ignores_a_configured_deployment() -> None:
    """The tools rule checks only the passed model id, not the configured deployment."""
    payload = _gpt_payload("azure_openai/gpt-4o", tools=True, configured_deployment="gpt-5-eu")
    assert "reasoning_effort" not in payload
    assert "temperature" not in payload


def test_gpt50_matches_the_existing_gpt5_tools_rule() -> None:
    """The substring check also matches gpt-50; the tools gate is unchanged from main."""
    payload = _gpt_payload("gpt-50", tools=True)
    assert payload["reasoning_effort"] == "none"
    assert "temperature" not in payload


class _OkJsonResponse:
    """httpx.Response stand-in carrying just what the success branch reads."""

    def __init__(self, body: dict[str, Any]) -> None:
        self.status_code = 200
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


@pytest.mark.asyncio
async def test_chat_gates_temperature_on_the_configured_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class _Client:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> _OkJsonResponse:
            seen["url"] = url
            seen["body"] = json
            return _OkJsonResponse({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    monkeypatch.setattr("raven.providers.azure_openai_provider.httpx.AsyncClient", _Client)
    provider = AzureOpenAIProvider(
        api_key="k",
        api_base="https://x.openai.azure.com",
        default_model="azure_openai/gpt-4o",
        deployment="gpt-6-eu",
    )

    response = await provider.chat(
        messages=[{"role": "user", "content": "hi"}],
        model="azure_openai/gpt-4o",
    )

    assert response.finish_reason == "stop"
    assert "/deployments/gpt-6-eu/chat/completions" in seen["url"]
    assert "temperature" not in seen["body"]


def test_refusal_sets_content_and_finish_reason() -> None:
    """Chat Completions returns a model refusal in ``message.refusal`` with
    ``content: null`` and ``finish_reason: "stop"``; surface the refusal text
    and mark ``finish_reason="refusal"`` like LiteLLM and Responses."""
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    for content in (None, ""):
        response = provider._parse_response(
            {
                "choices": [
                    {
                        "message": {"content": content, "refusal": "I cannot assist with that."},
                        "finish_reason": "stop",
                    }
                ]
            }
        )
        assert response.content == "I cannot assist with that."
        assert response.finish_reason == "refusal"


def test_refusal_preserves_existing_content_and_marks_refusal() -> None:
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    response = provider._parse_response(
        {
            "choices": [
                {
                    "message": {"content": "Partial answer", "refusal": "Cannot continue."},
                    "finish_reason": "stop",
                }
            ]
        }
    )

    assert response.content == "Partial answer"
    assert response.finish_reason == "refusal"


def test_empty_or_non_string_refusal_is_ignored() -> None:
    provider = AzureOpenAIProvider(api_key="k", api_base="https://x.openai.azure.com")

    for refusal in (None, "", 123):
        response = provider._parse_response(
            {
                "choices": [
                    {
                        "message": {"content": "hi", "refusal": refusal},
                        "finish_reason": "stop",
                    }
                ]
            }
        )
        assert response.content == "hi"
        assert response.finish_reason == "stop"
