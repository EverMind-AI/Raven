"""Unit tests for the provider factory (``raven.providers.factory``) and its
assembly helpers.

Currently focused on ``send_probe`` — the shared LLM probe used by
``onboard`` Step 3 and ``doctor --probe``. Provider and config are
stubbed so the test never touches network or disk.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from raven.core.provider_stack import send_probe
from raven.providers import factory as _helpers


@pytest.fixture
def stub_load_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """``load_config`` is lazy-imported inside ``send_probe`` — patch at source."""
    monkeypatch.setattr(
        "raven.config.loader.load_config",
        lambda: object(),
    )


def test_send_probe_success(monkeypatch: pytest.MonkeyPatch, stub_load_config: None) -> None:
    """Happy path: provider returns a normal response → tuple shape correct."""

    class _FakeProvider:
        async def chat_with_retry(self, **_kwargs):
            return SimpleNamespace(
                finish_reason="stop",
                content="Hello world",
                usage={"total_tokens": 42},
            )

    monkeypatch.setattr(_helpers, "make_provider", lambda _config: _FakeProvider())

    text, tokens, elapsed = send_probe()

    assert text == "Hello world"
    assert tokens == 42
    assert elapsed >= 0


def test_send_probe_provider_error_raises(monkeypatch: pytest.MonkeyPatch, stub_load_config: None) -> None:
    """``finish_reason='error'`` → ``send_probe`` raises ``RuntimeError``."""

    class _ErrProvider:
        async def chat_with_retry(self, **_kwargs):
            return SimpleNamespace(
                finish_reason="error",
                content="AuthenticationError: bad key",
                usage=None,
            )

    monkeypatch.setattr(_helpers, "make_provider", lambda _config: _ErrProvider())

    with pytest.raises(RuntimeError, match="bad key"):
        send_probe()


def test_send_probe_timeout_raises(monkeypatch: pytest.MonkeyPatch, stub_load_config: None) -> None:
    """Slow provider trips ``asyncio.TimeoutError`` when ``timeout_s`` elapses."""

    class _SlowProvider:
        async def chat_with_retry(self, **_kwargs):
            await asyncio.sleep(5)
            return SimpleNamespace(finish_reason="stop", content="", usage=None)

    monkeypatch.setattr(_helpers, "make_provider", lambda _config: _SlowProvider())

    with pytest.raises((asyncio.TimeoutError, TimeoutError)):
        send_probe(timeout_s=0.05)


# ---------------------------------------------------------------------------
# make_provider — custom routes through LiteLLM (so it gets streaming)
# ---------------------------------------------------------------------------


def test_make_provider_custom_routes_through_litellm(tmp_path: Path) -> None:
    from raven.config.loader import load_config
    from raven.providers.litellm_provider import LiteLLMProvider

    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "agents": {"defaults": {"model": "my-model", "provider": "custom"}},
                "providers": {"custom": {"apiKey": "sk-x", "apiBase": "http://localhost:9000/v1", "protocol": "chat"}},
            }
        ),
        encoding="utf-8",
    )
    provider = _helpers.make_provider(load_config(p))
    assert isinstance(provider, LiteLLMProvider)


def _model_config(tmp_path: Path) -> Path:
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "agents": {"defaults": {"model": "my-model", "provider": "custom"}},
                "providers": {"custom": {"apiKey": "sk-x", "apiBase": "http://localhost:9000/v1", "protocol": "chat"}},
            }
        ),
        encoding="utf-8",
    )
    return p


def test_make_provider_honours_explicit_model(tmp_path: Path) -> None:
    from raven.config.loader import load_config

    provider = _helpers.make_provider(load_config(_model_config(tmp_path)), "other-model")
    assert provider.get_default_model() == "other-model"


def test_make_provider_defaults_to_the_config_model(tmp_path: Path) -> None:
    from raven.config.loader import load_config

    provider = _helpers.make_provider(load_config(_model_config(tmp_path)))
    assert provider.get_default_model() == "my-model"


def test_make_provider_nvidia_uses_the_hosted_nim_endpoint() -> None:
    from raven.config.schema import Config
    from raven.providers.litellm_provider import LiteLLMProvider

    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": "nvidia-nim/nvidia/nemotron-3-super-120b-a12b",
                    "provider": "nvidia_nim",
                }
            },
            "providers": {"nvidia_nim": {"apiKey": "nvapi-test", "protocol": "chat"}},
        }
    )

    provider = _helpers.make_provider(config)

    assert type(provider) is LiteLLMProvider
    assert provider.api_base == "https://integrate.api.nvidia.com/v1"
    assert provider._resolve_model(provider.default_model) == "nvidia_nim/nvidia/nemotron-3-super-120b-a12b"


# ---------------------------------------------------------------------------
# check_provider_credentials — fail-fast without importing litellm
# ---------------------------------------------------------------------------


def _write_config(tmp_path: Path, *, api_key: str | None) -> Path:
    provider: dict = {"apiBase": "http://localhost:9000/v1"}
    if api_key is not None:
        provider["apiKey"] = api_key
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "agents": {"defaults": {"model": "my-model", "provider": "custom"}},
                "providers": {"custom": provider},
            }
        ),
        encoding="utf-8",
    )
    return p


def test_check_provider_credentials_raises_when_no_key(tmp_path: Path) -> None:
    """Raises rather than printing and exiting: three entry points ask this, and
    only one of them is a terminal. The sentence travels with the exception so
    each renders it in its own idiom."""
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(_write_config(tmp_path, api_key=None)))

    assert "API key" in excinfo.value.summary
    assert excinfo.value.provider


def test_check_provider_credentials_passes_with_key(tmp_path: Path) -> None:
    from raven.config.loader import load_config

    _helpers.check_provider_credentials(load_config(_write_config(tmp_path, api_key="sk-x")))  # no raise


def test_make_lazy_provider_returns_lazy_without_building(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``make_lazy_provider`` returns a LazyProvider that answers ``get_default_model``
    from config without building the real (litellm-importing) provider."""
    from raven.config.loader import load_config
    from raven.providers.lazy import LazyProvider

    # Stub the real build so prewarm never imports litellm.
    monkeypatch.setattr(_helpers, "make_provider", lambda _c: SimpleNamespace(name="real"))

    provider = _helpers.make_lazy_provider(load_config(_write_config(tmp_path, api_key="sk-x")))

    assert isinstance(provider, LazyProvider)
    assert provider.get_default_model() == "my-model"


def test_make_lazy_provider_carries_the_first_endpoint_label_for_a_multi_endpoint_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Session footer reads ``active_endpoint_label`` before the first call, when
    the real (rotor-wrapping) provider has not been built yet. For a section
    with several endpoints, ``make_lazy_provider`` must hand the lazy wrapper
    the first entry's label so that read answers something instead of
    always ``None``."""
    from raven.config.schema import Config
    from raven.providers.lazy import LazyProvider

    monkeypatch.setattr(_helpers, "make_provider", lambda _c: SimpleNamespace(name="real"))
    # Real prewarm races a background thread against this assertion -- disable
    # it so the test observes the pre-materialization state deterministically.
    monkeypatch.setattr(LazyProvider, "prewarm", lambda self: None)
    config = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "endpoints": [
                        {"label": "first", "apiKey": "k1", "apiBase": "https://first.example"},
                        {"label": "second", "apiKey": "k2", "apiBase": "https://second.example"},
                    ]
                }
            },
            "agents": {"defaults": {"model": "my-model", "provider": "custom"}},
        }
    )

    provider = _helpers.make_lazy_provider(config)

    assert isinstance(provider, LazyProvider)
    assert provider.active_endpoint_label == "first"


def test_make_lazy_provider_has_no_endpoint_label_for_a_single_endpoint_section(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A section with only one endpoint (flat or explicit) never rotates, so
    there is nothing for the footer to name -- ``active_endpoint_label`` is
    ``None`` rather than a label nobody will ever see it change from."""
    from raven.providers.lazy import LazyProvider

    monkeypatch.setattr(_helpers, "make_provider", lambda _c: SimpleNamespace(name="real"))
    from raven.config.loader import load_config

    provider = _helpers.make_lazy_provider(load_config(_write_config(tmp_path, api_key="sk-x")))

    assert isinstance(provider, LazyProvider)
    assert provider.active_endpoint_label is None


@pytest.mark.parametrize(
    ("provider", "model", "expected"),
    [
        ("openai_codex", "openai-codex/gpt-5.3-codex", "OpenAICodexProvider"),
        ("minimax_global", "minimax-global/MiniMax-M3", "MiniMaxOAuthProvider"),
        ("azure_openai", "azure_openai/my-deployment", "AzureOpenAIProvider"),
        ("deepseek", "deepseek/deepseek-chat", "OpenAIResponsesProvider"),
    ],
)
def test_which_client_serves_a_provider_is_read_from_the_registry(
    provider: str,
    model: str,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The factory dispatches on the spec, so a family is added by declaring it.

    The name comparisons this replaces had drifted: a Codex model id spelled the
    old way needed its own check beside the resolved provider name.
    """
    from raven.config.schema import Config
    from raven.providers.factory import make_provider

    config = Config.model_validate(
        {
            "providers": {provider: {"apiKey": "k", "apiBase": "https://example.test"}},
            "agents": {"defaults": {"model": model, "provider": provider}},
        }
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    assert type(make_provider(config)).__name__ == expected


def _config_for(tmp_path: Path, provider: str, model: str, section: dict) -> Path:
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "agents": {"defaults": {"model": model, "provider": provider}},
                "providers": {provider: section},
            }
        ),
        encoding="utf-8",
    )
    return p


def test_an_empty_config_section_is_not_a_rejection_for_an_oauth_provider(monkeypatch, tmp_path: Path) -> None:
    """A signed-in OAuth provider passes with nothing in its config section.

    Its credential is a token file, so an empty section is the normal shape and
    must not read as "no API key". Asserted through behaviour: a source scan
    passed while the branch was dead.
    """
    from raven.config.loader import load_config

    monkeypatch.setattr("raven.providers.chatgpt_token.stored_credentials", lambda: {"access_token": "t"})
    cfg = _config_for(tmp_path, "openai_codex", "openai-codex/gpt-5.6-sol", {})

    _helpers.check_provider_credentials(load_config(cfg))  # no raise: the token is not in config


def test_an_oauth_provider_that_was_never_signed_in_is_told_to_sign_in(monkeypatch, tmp_path: Path, capsys) -> None:
    """Missing credentials name the fix, rather than surfacing at the first call.

    This gate used to return early for Codex without checking anything, so an
    agent configured for it started and then failed on the first request with
    whatever the backend said about an absent token.
    """
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    monkeypatch.setattr("raven.providers.chatgpt_token.stored_credentials", lambda: None)
    cfg = _config_for(tmp_path, "openai_codex", "openai-codex/gpt-5.6-sol", {})

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(cfg))

    # Carried on the exception rather than printed: the TUI reaches this same
    # check and a stdout line there goes to a log nobody is reading.
    assert "raven provider login openai-codex" in excinfo.value.summary


def test_the_credential_check_wants_both_halves_of_an_azure_endpoint(tmp_path: Path) -> None:
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    # A key without an address is the half Azure cannot work with, and the generic
    # "no API key" message would not say which half is missing.
    cfg = _config_for(tmp_path, "azure_openai", "my-deployment", {"apiKey": "az-key"})

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(cfg))

    assert excinfo.value.summary_headline == "azure_openai needs an address"
    assert excinfo.value.category == "address"


def test_the_headline_names_every_missing_azure_requirement(tmp_path: Path) -> None:
    """Both halves are named, not just the first one before a terminal command.

    The summary appends the command that fixes each gap, so cutting at the first
    `` -- `` dropped the address and its ``--api-base`` hint when the key was
    missing too. The headline is built from the requirement hints instead.
    """
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    cfg = _config_for(tmp_path, "azure_openai", "my-deployment", {})

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(cfg))

    assert excinfo.value.summary_headline == "azure_openai needs an API key, an address"
    assert excinfo.value.category == "auth"
    assert "an address" in excinfo.value.summary


def test_the_headline_keeps_the_qualifier_a_key_carries(tmp_path: Path) -> None:
    """A key that has to go on an endpoint says so.

    A section with endpoints ignores the flat key, so a headline that named
    only "an API key" would send the reader to a field the gate never reads.
    """
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    cfg = _config_for(
        tmp_path,
        "openrouter",
        "openrouter/gpt-4o",
        {"endpoints": [{"label": "primary", "apiBase": "https://example.test"}]},
    )

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(cfg))

    assert excinfo.value.summary_headline == "openrouter needs an API key on an endpoint"
    # The picker writes the flat key, and a section with endpoints ignores it,
    # so the reader is not sent to a step that cannot close the gap.
    assert excinfo.value.category == "other"


def test_a_sign_in_gap_is_named_as_a_sign_in(monkeypatch, tmp_path: Path) -> None:
    """A provider whose credential is a token file has nothing in its config
    section to report, so the gap is a sign-in and not a missing key.

    The category is what picks the repair, and the two are not the same step:
    a sign-in is not made by setting an address.
    """
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    monkeypatch.setattr("raven.providers.chatgpt_token.stored_credentials", lambda: None)
    cfg = _config_for(tmp_path, "openai_codex", "openai-codex/gpt-5.6-sol", {})

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(cfg))

    assert excinfo.value.summary_headline == "openai_codex needs a sign-in"
    assert excinfo.value.category == "sign_in"


# ---------------------------------------------------------------------------
# make_provider — several endpoints under one section (S3)
# ---------------------------------------------------------------------------


def test_make_provider_builds_a_rotor_over_several_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    """More than one endpoint fans out behind an ``EndpointRotorProvider``,
    one inner ``LiteLLMProvider`` per entry."""
    from raven.config.schema import Config
    from raven.providers.endpoint_rotor import EndpointRotorProvider
    from raven.providers.litellm_provider import LiteLLMProvider

    config = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "endpoints": [
                        {"label": "a", "apiKey": "k1", "apiBase": "https://a.example"},
                        {"label": "b", "apiKey": "k2", "apiBase": "https://b.example"},
                    ]
                }
            },
            "agents": {"defaults": {"model": "my-model", "provider": "custom"}},
        }
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    provider = _helpers.make_provider(config)

    assert isinstance(provider, EndpointRotorProvider)
    assert len(provider._inners) == 2
    assert all(isinstance(inner, LiteLLMProvider) for inner in provider._inners)


def test_make_provider_a_single_endpoint_entry_still_returns_a_plain_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One entry in ``endpoints`` takes the unchanged single-provider path,
    same as the flat ``apiKey``/``apiBase`` fields -- no rotor for one."""
    from raven.config.schema import Config
    from raven.providers.litellm_provider import LiteLLMProvider

    config = Config.model_validate(
        {
            "providers": {"custom": {"endpoints": [{"label": "only", "apiKey": "k1"}]}},
            "agents": {"defaults": {"model": "my-model", "provider": "custom"}},
        }
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    provider = _helpers.make_provider(config)

    assert type(provider) is LiteLLMProvider


def test_make_provider_single_endpoint_entry_credentials_are_not_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A section declaring exactly one entry under ``endpoints`` has nothing in
    the flat ``apiKey``/``apiBase``/``extraHeaders`` fields -- reading those
    instead of the endpoint (the shape this section actually used) silently
    sent an empty key. The single-endpoint path must read the endpoint."""
    from raven.config.schema import Config
    from raven.providers.litellm_provider import LiteLLMProvider

    config = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "endpoints": [
                        {
                            "label": "only",
                            "apiKey": "k-only",
                            "apiBase": "https://only.example",
                            "extraHeaders": {"X-Only": "1"},
                        }
                    ]
                }
            },
            "agents": {"defaults": {"model": "my-model", "provider": "custom"}},
        }
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    provider = _helpers.make_provider(config)

    assert type(provider) is LiteLLMProvider
    # The reverse-case shape a prior review caught live: this must not be empty.
    assert provider.api_key == "k-only"
    assert provider.api_base == "https://only.example"
    assert provider.extra_headers == {"X-Only": "1"}


def test_make_provider_flat_config_is_equivalent_through_the_endpoint_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plain flat ``apiKey``/``apiBase`` section (no ``endpoints`` field) is
    synthesized by ``provider_endpoints`` into a single endpoint and now goes
    through the same single-endpoint-material path as an explicit one. The
    result must match what the flat fields alone produced before this change."""
    from raven.config.schema import Config
    from raven.providers.litellm_provider import LiteLLMProvider

    config = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "apiKey": "k-flat",
                    "apiBase": "https://flat.example",
                    "extraHeaders": {"X-Flat": "1"},
                }
            },
            "agents": {"defaults": {"model": "my-model", "provider": "custom"}},
        }
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    provider = _helpers.make_provider(config)

    assert type(provider) is LiteLLMProvider
    assert provider.api_key == "k-flat"
    assert provider.api_base == "https://flat.example"
    assert provider.extra_headers == {"X-Flat": "1"}


@pytest.mark.parametrize(
    ("provider", "model", "extra_section"),
    [
        ("openai_codex", "openai-codex/gpt-5.3-codex", {}),
        ("minimax_global", "minimax-global/MiniMax-M3", {}),
        ("azure_openai", "azure_openai/my-deployment", {}),
        ("github_copilot", "github_copilot/gpt-6.1-terra", {}),
    ],
)
def test_make_provider_rejects_endpoints_on_providers_that_cannot_rotate(
    provider: str,
    model: str,
    extra_section: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """codex / minimax_oauth / azure need more than a key and an address, and
    an OAuth section connects through one signed-in account -- ``endpoints``
    on any of them is a configuration error at construction time, not a
    silently-ignored field."""
    from raven.config.schema import Config
    from raven.providers.auth import MissingCredentialsError

    section = {
        "endpoints": [{"label": "a", "apiKey": "k1"}, {"label": "b", "apiKey": "k2"}],
        **extra_section,
    }
    config = Config.model_validate(
        {
            "providers": {provider: section},
            "agents": {"defaults": {"model": model, "provider": provider}},
        }
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    with pytest.raises(MissingCredentialsError, match="endpoints"):
        _helpers.make_provider(config)


# ---------------------------------------------------------------------------
# check_provider_credentials — onboard guidance
# ---------------------------------------------------------------------------


def test_no_api_key_error_mentions_onboard(tmp_path: Path) -> None:
    """Zero-provider config: the credentials gate every LLM-needing command
    runs through must point at ``raven onboard`` alongside the provider set
    command. Carried on the exception so the single outlet renders it."""
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    p = tmp_path / "config.json"
    p.write_text("{}", encoding="utf-8")

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(p))

    assert "raven onboard" in f"{excinfo.value.summary} {excinfo.value.remedy}"


def test_azure_missing_key_same_onboard_guidance(tmp_path: Path) -> None:
    """The azure branch flows through the same gate and must carry the same
    ``raven onboard`` guidance as the generic no-key branch, not its own
    hand-edit-config wording."""
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    cfg = _config_for(tmp_path, "azure_openai", "my-deployment", {"apiBase": "https://example.openai.azure.com"})

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(cfg))

    assert "raven onboard" in f"{excinfo.value.summary} {excinfo.value.remedy}"


# ── the first-run verdict vs. a provider Raven carries no field for ──


def test_a_working_extra_provider_is_not_a_first_run(tmp_path: Path) -> None:
    """A credential under an undeclared provider key still counts as configured.

    ``ProvidersConfig`` allows extra keys and serves them from ``get`` -- a
    provider LiteLLM supports but Raven carries no field for is a supported
    shape. Deciding "is anything configured" from ``__dict__`` sees only the
    declared fields, so such a user was told nothing was configured yet and
    sent to the wizard. The model is left at the schema default here, which is
    the only case that reaches this branch at all.
    """
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"providers": {"my-private-vllm": {"apiKey": "sk-real", "apiBase": "http://x/v1"}}}),
        encoding="utf-8",
    )

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(cfg))

    # The specific verdict for the model's own vendor, not the first-run one.
    assert "no provider is configured yet" not in excinfo.value.summary
    assert "API key" in excinfo.value.summary


def test_nothing_configured_at_all_names_the_wizard(tmp_path: Path) -> None:
    """With no credential anywhere and no model chosen, the default model's
    vendor is not the thing to go fix -- the wizard is."""
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"providers": {}}), encoding="utf-8")

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.check_provider_credentials(load_config(cfg))

    assert "no provider is configured yet" in excinfo.value.summary
    assert "raven onboard" in excinfo.value.summary
    # Not a key gap: there is no provider to hold one yet, so the reader is
    # sent to set one up rather than to check a key.
    assert excinfo.value.category == "not_configured"


def test_migration_notices_go_to_stderr_not_stdout(tmp_path, capsys, monkeypatch) -> None:
    """stdout is a command's answer; this is not part of it.

    ``raven doctor --json`` and ``raven import --json`` are documented for
    automation, so a notice appended to their output is not a cosmetic problem
    but an unparseable document -- and the migration only fires once, which is
    exactly the run a CI job would be unlucky enough to hit.
    """
    from raven.cli._helpers import print_config_migration_notices
    from raven.config import loader

    monkeypatch.setattr(loader, "_migration_notices", ["something was rewritten"])

    print_config_migration_notices()

    captured = capsys.readouterr()
    assert "something was rewritten" in captured.err
    assert captured.out == ""


def test_no_notice_prints_nothing_at_all(capsys, monkeypatch) -> None:
    from raven.cli._helpers import print_config_migration_notices
    from raven.config import loader

    monkeypatch.setattr(loader, "_migration_notices", [])

    print_config_migration_notices()

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def _notice(outcome) -> str:
    import io

    from rich.console import Console

    from raven.cli._helpers import report_memory_write_outcome

    buf = io.StringIO()
    report_memory_write_outcome(outcome, Console(file=buf, force_terminal=False, width=200))
    return buf.getvalue()


def test_report_memory_write_outcome_says_nothing_when_every_write_landed() -> None:
    from raven.memory_engine import DrainOutcome

    assert _notice(DrainOutcome(lost=0, in_flight=0)) == ""


def test_report_memory_write_outcome_names_the_turns_that_never_reached_the_service() -> None:
    from raven.memory_engine import DrainOutcome

    assert "2 turn(s) were not written to long-term memory" in _notice(DrainOutcome(lost=2, in_flight=0))


def test_an_unsettled_turn_is_not_announced_as_unwritten() -> None:
    """The drain stopped waiting; it did not watch a write fail.

    Saying the turn was not written -- and blaming a service that may well
    have answered -- asserts the failure this side never observed. The other
    direction is ``test_an_unsettled_turn_is_not_announced_as_landed``; between
    them the notice is pinned to the only honest claim, which is neither.
    """
    from raven.memory_engine import DrainOutcome

    text = _notice(DrainOutcome(lost=0, in_flight=1))
    assert "1 turn(s)" in text
    assert "were not written" not in text
    assert "unavailable" not in text
    assert "not known" in text


def test_an_unsettled_turn_is_not_announced_as_landed() -> None:
    """Being inside ``backend.store()`` when the drain cancelled is not delivery.

    A backend that persists after an await is cancelled mid-await and writes
    nothing. From this side that is indistinguishable from a request the
    service already holds, so the notice may claim neither outcome.
    """
    from raven.memory_engine import DrainOutcome

    text = _notice(DrainOutcome(lost=0, in_flight=1))
    assert "1 turn(s)" in text
    assert "reached long-term memory" not in text


# --- generation settings reach the provider the ordinary assembly paths build ---


def _config_with_idle(seconds: int, first_byte: int = 11):
    from raven.config.schema import Config

    return Config.model_validate(
        {
            "providers": {"openai": {"apiKey": "K-OPENAI"}},
            "agents": {
                "defaults": {
                    "model": "openai/gpt-4o-mini",
                    "streamIdleTimeout": seconds,
                    "llmFirstByteTimeout": first_byte,
                }
            },
        }
    )


def test_make_provider_carries_the_configured_stream_idle_timeout() -> None:
    """``LiteLLMProvider`` reads the idle line off its generation object, and the
    resolving provider set it; the two ordinary assembly paths (CLI/core) did
    not, so a configured value became the 180 s default. Reviewed 2026-09-04:
    ``stream_idle_timeout = 7`` in config, ``180.0`` on the provider."""
    from raven.providers.factory import make_provider

    provider = make_provider(_config_with_idle(7))
    assert provider.generation.stream_idle_timeout == 7
    assert provider.generation.first_byte_timeout == 11
    assert provider.generation.timeout == _config_with_idle(7).agents.defaults.llm_call_timeout


def test_make_lazy_provider_carries_it_on_both_the_wrapper_and_the_built_provider(monkeypatch) -> None:
    from raven.providers import factory as factory_mod
    from raven.providers.lazy import LazyProvider

    # No background import in a unit test: the build is exercised directly.
    monkeypatch.setattr(LazyProvider, "prewarm", lambda self: None)
    lazy = factory_mod.make_lazy_provider(_config_with_idle(7))
    assert lazy.generation.stream_idle_timeout == 7
    assert lazy.generation.first_byte_timeout == 11
    assert lazy._built().generation.stream_idle_timeout == 7
    assert lazy._built().generation.first_byte_timeout == 11


def test_the_first_byte_bound_is_clamped_to_the_call_budget() -> None:
    """A hand-written value above the whole-call budget is a mistake worth
    ignoring, not one worth refusing to boot over -- so it is clamped at read
    rather than rejected at load."""
    from raven.config.schema import Config
    from raven.providers.factory import make_provider
    from raven.providers.first_byte import first_byte_budget

    config = Config.model_validate(
        {
            "providers": {"openai": {"apiKey": "K-OPENAI"}},
            "agents": {
                "defaults": {
                    "model": "openai/gpt-4o-mini",
                    "llmCallTimeout": 60,
                    "llmFirstByteTimeout": 6000,
                }
            },
        }
    )
    provider = make_provider(config)
    assert provider.generation.first_byte_timeout == 6000
    assert first_byte_budget(provider.generation) == 60


def test_a_generation_object_predating_the_field_falls_back_to_the_call_budget() -> None:
    """The same posture the adapters take with ``stream_idle_timeout``: a test
    double or an older settings object must behave as it did before, not crash."""
    from types import SimpleNamespace

    from raven.providers.first_byte import first_byte_budget, httpx_timeout, stream_first_byte_budget

    old = SimpleNamespace(timeout=600.0, stream_idle_timeout=180.0)
    assert first_byte_budget(old) == 0.0, "no bound configured is not a bound at the total"
    assert stream_first_byte_budget(old) == 180.0, "the idle cap is what bounded the first chunk before"
    assert httpx_timeout(old) is None, "nothing to narrow, so the plain float goes as it always did"


_GATEWAY = "https://gateway.example/v1"


@pytest.mark.parametrize(
    "section",
    [
        pytest.param({"apiKey": "k", "apiBase": _GATEWAY}, id="litellm-flat"),
        pytest.param({"endpoints": [{"label": "only", "apiKey": "k", "apiBase": _GATEWAY}]}, id="litellm-one-endpoint"),
        pytest.param(
            {"endpoints": [{"label": "a", "apiKey": "k", "apiBase": _GATEWAY}, {"label": "b", "apiKey": "k"}]},
            id="litellm-rotor",
        ),
        pytest.param({"apiKey": "k", "apiBase": _GATEWAY, "protocol": "responses"}, id="responses"),
        pytest.param({"apiKey": "k", "apiBase": _GATEWAY, "protocol": "anthropic"}, id="anthropic-messages"),
    ],
)
@pytest.mark.parametrize("opted_out", [True, False], ids=["tls-verify-off", "tls-verify-default"])
def test_make_provider_hands_the_sections_tls_verify_to_every_client_it_builds(
    monkeypatch: pytest.MonkeyPatch, section: dict, opted_out: bool
) -> None:
    """The model calls read `tls_verify` off the client the factory built, never off the config."""
    from raven.config.schema import Config

    if opted_out:
        section = {**section, "tlsVerify": False}
    config = Config.model_validate(
        {"providers": {"custom": section}, "agents": {"defaults": {"model": "my-model", "provider": "custom"}}}
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    provider = _helpers.make_provider(config)
    clients = getattr(provider, "_inners", [provider])

    assert clients
    assert [client.tls_verify for client in clients] == [not opted_out] * len(clients)


@pytest.mark.parametrize("opted_out", [True, False], ids=["tls-verify-off", "tls-verify-default"])
def test_make_provider_hands_the_sections_tls_verify_to_the_azure_client(
    monkeypatch: pytest.MonkeyPatch, opted_out: bool
) -> None:
    """`azure` builds its own client, so the factory has to hand the field to it too."""
    from raven.config.schema import Config
    from raven.providers.azure_openai_provider import AzureOpenAIProvider

    section: dict = {"apiKey": "k", "apiBase": _GATEWAY}
    if opted_out:
        section = {**section, "tlsVerify": False}
    config = Config.model_validate(
        {
            "providers": {"azure_openai": section},
            "agents": {"defaults": {"model": "azure/gpt-4o", "provider": "azure_openai"}},
        }
    )
    monkeypatch.setattr("raven.providers.factory.check_provider_credentials", lambda _config, _model=None: None)

    provider = _helpers.make_provider(config)

    assert isinstance(provider, AzureOpenAIProvider)
    assert provider.tls_verify is not opted_out


# ---------------------------------------------------------------------------
# make_provider -- a flat apiKeyEnv is resolved into the built client
# ---------------------------------------------------------------------------

_ENV_BUILD_CASES = [
    pytest.param(
        "chat",
        {"apiBase": "https://gateway.example/v1", "protocol": "chat"},
        "LiteLLMProvider",
        id="chat",
    ),
    pytest.param(
        "responses",
        {"apiBase": "https://gateway.example/v1", "protocol": "responses"},
        "OpenAIResponsesProvider",
        id="responses",
    ),
    pytest.param(
        "anthropic",
        {"apiBase": "https://gateway.example/v1", "protocol": "anthropic"},
        "AnthropicMessagesProvider",
        id="anthropic",
    ),
]


@pytest.mark.parametrize(("protocol_name", "section", "expected"), _ENV_BUILD_CASES)
def test_make_provider_resolves_a_flat_api_key_env_into_the_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol_name: str, section: dict, expected: str
) -> None:
    """The credential a section names by variable reaches the built client.

    The gate counts the declared reference and the build is what resolves it;
    asserting ``effective_api_key`` alone would pass with the factory still
    reading the empty flat field.
    """
    from raven.config.loader import load_config

    env_name = f"RAVEN_TEST_{protocol_name.upper()}_KEY"
    monkeypatch.setenv(env_name, f"sk-from-env-{protocol_name}")
    cfg = _config_for(tmp_path, "custom", "my-model", {**section, "apiKeyEnv": env_name})

    provider = _helpers.make_provider(load_config(cfg))

    assert type(provider).__name__ == expected
    assert provider.api_key == f"sk-from-env-{protocol_name}"


@pytest.mark.parametrize(("protocol_name", "section", "expected"), _ENV_BUILD_CASES)
def test_make_provider_names_an_unset_api_key_env_with_its_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol_name: str, section: dict, expected: str
) -> None:
    """An unset variable fails the build, naming both the variable and the provider.

    Sending an empty key would fail at the API as an auth error; naming the
    exact variable is the whole point of the field.
    """
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError

    env_name = f"RAVEN_TEST_{protocol_name.upper()}_UNSET_KEY"
    monkeypatch.delenv(env_name, raising=False)
    cfg = _config_for(tmp_path, "custom", "my-model", {**section, "apiKeyEnv": env_name})

    with pytest.raises(MissingCredentialsError) as excinfo:
        _helpers.make_provider(load_config(cfg))

    assert env_name in excinfo.value.summary
    assert excinfo.value.provider == "custom"
