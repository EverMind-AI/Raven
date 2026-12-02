"""Tests for ``raven.config.schema.AgentDefaults.context_window_tokens``,
``AgentDefaults.compaction``, ``AgentDefaults.empty_retry_cost_threshold_usd``,
``ProviderConfig.endpoints`` and the ``ProviderConfig`` key-source rule.

The context-window tests: None (or 0) means "figure it out" against the
model's real window; a positive value pins it. See
``raven.providers.rates.effective_context_window`` for the ladder that reads
this field.

The endpoints tests: ``ProviderEndpoint`` is the S1 data shape for a provider
section holding several url/key/header groups. See
``raven.providers.endpoints.provider_endpoints`` for the read point that
resolves it against the older flat/``api_key_list`` shapes.

The key-source tests: a section holds a literal ``apiKey`` or names an
``apiKeyEnv`` variable, never both, so the resolution in
``ProviderConfig.effective_api_key`` has exactly one source to read.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from raven.agent.loop.recovery import limits_from_defaults
from raven.config.schema import (
    AgentDefaults,
    CompactionConfig,
    MCPServerConfig,
    ProviderConfig,
    ProviderEndpoint,
    ToolsConfig,
)


def test_context_window_tokens_defaults_to_none() -> None:
    assert AgentDefaults().context_window_tokens is None


def test_context_window_tokens_explicit_value_round_trips() -> None:
    defaults = AgentDefaults(context_window_tokens=200_000)
    assert defaults.context_window_tokens == 200_000


def test_context_window_tokens_camel_alias_round_trips() -> None:
    defaults = AgentDefaults.model_validate({"contextWindowTokens": 200_000})
    assert defaults.context_window_tokens == 200_000
    assert defaults.model_dump(by_alias=True)["contextWindowTokens"] == 200_000


def test_provider_endpoints_defaults_to_empty_list() -> None:
    assert ProviderConfig().endpoints == []


def test_provider_endpoint_round_trips_with_camel_alias() -> None:
    endpoint = ProviderEndpoint.model_validate(
        {"label": "us-east", "apiKey": "sk-1", "apiBase": "https://a.example", "extraHeaders": {"X-Region": "us"}}
    )
    assert endpoint.label == "us-east"
    assert endpoint.api_key == "sk-1"
    assert endpoint.api_base == "https://a.example"
    assert endpoint.extra_headers == {"X-Region": "us"}

    dumped = endpoint.model_dump(by_alias=True)
    assert dumped["apiKey"] == "sk-1"
    assert dumped["apiBase"] == "https://a.example"
    assert dumped["extraHeaders"] == {"X-Region": "us"}


def test_provider_endpoint_defaults() -> None:
    endpoint = ProviderEndpoint(label="only")
    assert endpoint.api_key == ""
    assert endpoint.api_base is None
    assert endpoint.extra_headers is None


def test_provider_config_endpoints_round_trip_with_camel_alias() -> None:
    section = ProviderConfig.model_validate(
        {"endpoints": [{"label": "primary", "apiKey": "sk-1"}, {"label": "backup", "apiKey": "sk-2"}]}
    )
    assert [e.label for e in section.endpoints] == ["primary", "backup"]

    dumped = section.model_dump(by_alias=True)
    assert dumped["endpoints"][0]["apiKey"] == "sk-1"
    assert dumped["endpoints"][1]["label"] == "backup"


def test_api_key_env_loads_from_camel_and_round_trips() -> None:
    section = ProviderConfig.model_validate({"apiKeyEnv": "MY_VENDOR_KEY"})
    assert section.api_key_env == "MY_VENDOR_KEY"
    assert section.api_key == ""
    assert section.model_dump(by_alias=True, exclude_none=True)["apiKeyEnv"] == "MY_VENDOR_KEY"


def test_a_section_states_exactly_one_key_source() -> None:
    """``apiKey`` and ``apiKeyEnv`` are mutually exclusive, so neither masks the other."""
    with pytest.raises(ValidationError, match="not both"):
        ProviderConfig.model_validate({"apiKey": "sk-literal", "apiKeyEnv": "MY_VENDOR_KEY"})
    with pytest.raises(ValidationError, match="not both"):
        ProviderConfig(api_key="sk-literal", api_key_env="MY_VENDOR_KEY")
    assert ProviderConfig(api_key="sk-literal").api_key_env is None
    assert ProviderConfig(api_key_env="MY_VENDOR_KEY").api_key == ""


def test_endpoint_strategy_defaults_to_sticky() -> None:
    assert ProviderConfig().endpoint_strategy == "sticky"


def test_endpoint_strategy_accepts_round_robin_with_camel_alias() -> None:
    section = ProviderConfig.model_validate({"endpointStrategy": "round_robin"})
    assert section.endpoint_strategy == "round_robin"


def test_endpoint_strategy_rejects_an_unknown_value() -> None:
    with pytest.raises(ValidationError):
        ProviderConfig.model_validate({"endpointStrategy": "random"})


def test_empty_endpoint_label_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ProviderEndpoint(label="")


def test_duplicate_endpoint_labels_are_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicate endpoint label"):
        ProviderConfig.model_validate(
            {"endpoints": [{"label": "primary", "apiKey": "sk-1"}, {"label": "primary", "apiKey": "sk-2"}]}
        )


def test_distinct_endpoint_labels_are_accepted() -> None:
    section = ProviderConfig.model_validate(
        {"endpoints": [{"label": "primary", "apiKey": "sk-1"}, {"label": "backup", "apiKey": "sk-2"}]}
    )
    assert [e.label for e in section.endpoints] == ["primary", "backup"]


def test_ask_user_timeout_is_configurable_per_surface() -> None:
    """The wait belongs to the surface: a chat channel and a rendered page sit
    out a silent user very differently, and 600s was hardcoded for both."""
    from raven.config.schema import AskUserToolConfig, ToolsConfig

    assert ToolsConfig().ask_user.timeout == 600
    assert AskUserToolConfig(timeout=90).timeout == 90


def test_ask_user_timeout_must_be_positive() -> None:
    from raven.config.schema import AskUserToolConfig

    with pytest.raises(ValidationError):
        AskUserToolConfig(timeout=0)


def test_compaction_defaults_to_factory_off() -> None:
    cfg = AgentDefaults().compaction
    assert cfg.enabled is False
    assert cfg.prune is True
    assert cfg.reserved_tokens is None
    assert cfg.trigger_ratio is None
    assert cfg.preserve_recent_tokens is None


def test_compaction_knobs_round_trip_with_camel_aliases() -> None:
    cfg = CompactionConfig.model_validate(
        {"enabled": True, "reservedTokens": 12_000, "triggerRatio": 0.8, "preserveRecentTokens": 4_000, "prune": False}
    )
    assert cfg.enabled is True
    assert cfg.prune is False
    assert cfg.reserved_tokens == 12_000
    assert cfg.trigger_ratio == 0.8
    assert cfg.preserve_recent_tokens == 4_000


def test_compaction_tolerates_foreign_and_legacy_keys() -> None:
    """A saved config from the capability's origin carries ``auto`` as its
    main knob and may carry a retired ``model`` key; both are extras here --
    accepted and ignored, and neither flips the factory-off default."""
    cfg = CompactionConfig.model_validate({"auto": True, "model": "some/model"})
    assert cfg.enabled is False
    assert not hasattr(cfg, "auto")


def test_compaction_slice_reaches_agent_defaults() -> None:
    defaults = AgentDefaults.model_validate({"compaction": {"enabled": True}})
    assert defaults.compaction.enabled is True


def test_the_cost_threshold_is_read_from_config() -> None:
    assert AgentDefaults.model_validate({"emptyRetryCostThresholdUsd": 0.5}).empty_retry_cost_threshold_usd == 0.5
    assert AgentDefaults().empty_retry_cost_threshold_usd == 0.25
    assert (
        AgentDefaults(empty_retry_cost_threshold_usd=0.5).model_dump(by_alias=True)["emptyRetryCostThresholdUsd"] == 0.5
    )
    assert limits_from_defaults(AgentDefaults()).empty_retry_cost_threshold_usd == 0.25
    configured = AgentDefaults.model_validate({"emptyRetryCostThresholdUsd": 0.5})
    assert limits_from_defaults(configured).empty_retry_cost_threshold_usd == 0.5


@pytest.mark.parametrize("threshold", [0, -0.25])
def test_the_cost_threshold_must_be_positive(threshold: float) -> None:
    with pytest.raises(ValidationError):
        AgentDefaults.model_validate({"emptyRetryCostThresholdUsd": threshold})


def test_a_source_marker_this_code_knows_is_kept() -> None:
    """A marker the composer states is the server's provenance."""
    assert MCPServerConfig.model_validate({"command": "npx", "source": "package"}).source == "package"


@pytest.mark.parametrize("spelling", ["carried", "plugin", "", 5, None])
def test_a_source_marker_this_code_does_not_know_is_no_marker(spelling) -> None:
    """A marker from a newer Raven, or a typo, must not fail a configuration
    that used to load: the server keeps the meaning the key had before the
    field existed."""
    assert MCPServerConfig.model_validate({"command": "npx", "source": spelling}).source == "host"


def test_a_stanza_with_an_unknown_marker_still_loads() -> None:
    """The section loads whole, so a configuration file that spells a marker
    this code does not know is still a configuration and not a broken one."""
    tools = ToolsConfig.model_validate({"mcpServers": {"files": {"command": "npx", "source": "carried"}}})

    assert tools.mcp_servers["files"].source == "host"


# --- permissions.network -----------------------------------------------------


def test_network_defaults_to_open_with_no_rules():
    from raven.config.schema import PermissionsConfig

    network = PermissionsConfig().network
    assert network.default == "open"
    assert network.rules == []


@pytest.mark.parametrize(
    ("rule", "field"),
    [
        ({"host": "*"}, "host"),
        ({"host": "**"}, "host"),
        ({"host": "*.com"}, "host"),
        # A wildcard is a whole label: matched against a refused host, a partial
        # one would never name it, and a deny rule would refuse nothing.
        ({"host": "api*.example.com"}, "host"),
        ({"host": "*api.example.com"}, "host"),
        ({"host": "a.b**c.example.com"}, "host"),
        ({"host": "https://example.com"}, "host"),
        ({"host": "example.com:443"}, "host"),
        ({"host": ""}, "host"),
        ({"host": "example.com", "ports": [0]}, "ports"),
        ({"host": "example.com", "ports": [70000]}, "ports"),
        ({"host": "example.com", "binary": "curl"}, "binary"),
    ],
)
def test_unenforceable_hosts_and_ports_are_rejected_with_the_rule_index(rule, field):
    from pydantic import ValidationError

    from raven.config.schema import PermissionsConfig

    with pytest.raises(ValidationError, match=rf"network\.rules\.1\.{field}"):
        PermissionsConfig.model_validate({"network": {"rules": [{"host": "pypi.org"}, rule]}})


def test_three_label_wildcards_and_exact_hosts_are_accepted():
    from raven.config.schema import PermissionsConfig

    rules = [
        {"host": "example.com"},
        {"host": "*.example.com", "ports": [443]},
        {"host": "**.*.*"},
        {"host": "10.0.0.5", "ports": [8080], "binary": "/usr/bin/curl"},
        {"host": "evil.example.com", "tier": "deny"},
    ]
    network = PermissionsConfig.model_validate({"network": {"default": "closed", "rules": rules}}).network
    assert network.default == "closed"
    assert [(r.host, r.tier) for r in network.rules][-1] == ("evil.example.com", "deny")
    assert network.rules[0].ports == [] and network.rules[0].binary == ""


def test_a_negative_tool_iteration_cap_is_refused_at_load() -> None:
    """Unbounded is asked for with null or zero; a negative is a mistake.

    Reading -1 as "no cap" was fail-open: an invalid value silently removed
    every bound. The config door refuses it instead, so the mistake is
    reported when the config loads rather than at the end of a runaway turn.
    """
    with pytest.raises(ValidationError):
        AgentDefaults(max_tool_iterations=-1)
    assert AgentDefaults(max_tool_iterations=0).max_tool_iterations == 0
    assert AgentDefaults(max_tool_iterations=None).max_tool_iterations is None


def test_a_negative_mode_cap_is_refused_too() -> None:
    """The same flaw had a second door: a mode declaration's own cap, which
    the loop resolves per session and would read as unbounded."""
    from raven.config.schema import AcpModeConfig

    with pytest.raises(ValidationError):
        AcpModeConfig(name="fast", max_tool_iterations=-1)
    assert AcpModeConfig(name="fast", max_tool_iterations=0).max_tool_iterations == 0
    assert AcpModeConfig(name="fast").max_tool_iterations is None


def test_a_media_tool_borrows_an_environment_backed_openrouter_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key the media tools borrow may live in the environment.

    Reading the OpenRouter section's flat key answered "" for a section that
    names a variable, so a configured OpenRouter key reached the chat tools
    and not the image or video ones.
    """
    from raven.config.schema import Config

    monkeypatch.setenv("RAVEN_OPENROUTER_KEY", "sk-or-env")
    payload = {
        "tools": {"media": {"image": {"model": "m"}}},
        "providers": {"openrouter": {"apiKeyEnv": "RAVEN_OPENROUTER_KEY"}},
    }

    media = Config.model_validate(payload).effective_media_config()

    assert media.image.api_key == "sk-or-env"


def test_a_media_tool_borrows_nothing_when_the_variable_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """A variable named but unset is no key: the tool keeps its own fallback."""
    from raven.config.schema import Config

    monkeypatch.delenv("RAVEN_OPENROUTER_KEY", raising=False)
    payload = {
        "tools": {"media": {"image": {"model": "m"}}},
        "providers": {"openrouter": {"apiKeyEnv": "RAVEN_OPENROUTER_KEY"}},
    }

    media = Config.model_validate(payload).effective_media_config()

    assert media.image.api_key == ""


def test_the_default_model_is_described_by_the_catalog_and_the_litellm_default_agrees() -> None:
    import inspect

    from raven.providers.catalog import SOURCE_SNAPSHOT, describe
    from raven.providers.litellm_shape import LiteLLMShape
    from raven.providers.registry_data import catalogue_for

    default = AgentDefaults().model
    provider, _, model = default.partition("/")
    provider_default = inspect.signature(LiteLLMShape.__init__).parameters["default_model"].default
    assert provider_default == default
    assert model in catalogue_for(provider), f"{default} is not served by {provider} in the bundled catalog"
    row = describe(provider, model)
    assert row.source == SOURCE_SNAPSHOT, f"{default} is not described by the bundled catalog"
