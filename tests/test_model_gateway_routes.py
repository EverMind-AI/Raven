"""Check Host planning, explicit provider identity and credential-free catalogue reads."""

import json
import socket
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from raven.agent.subagent.backends.model_routes import RouteCapabilities, RoutePolicy, list_routes, plan_route
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.config.schema import Config, ProviderConfig, ProviderEndpoint, RavenModelRef, ThirdPartyAcpSubagentConfig
from raven.node.model_gateway import ConfigApply, Device, Refusal, RoutePlan
from raven.providers.gateway_routes import RouteBinding, resolve_binding

BASE = "https://models.example.test/v1"
REF = RavenModelRef(provider="custom", model="demo-text-1")
BINDING = RouteBinding("custom", "custom/demo-text-1", "demo-text-1", "chat", BASE)
FULL = RouteCapabilities(frozenset({"tools", "streaming", "parallel_tools"}), 65536, 8192, True)


@pytest.fixture
def row():
    return ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("opencode"))


@pytest.fixture
def config():
    return Config.model_validate(
        {
            "providers": {
                "custom": {
                    "apiKeyEnv": "DEMO_KEY",
                    "apiBase": BASE + "/",
                    "protocol": "chat",
                    "models": [REF.model, BINDING.stored_model],
                }
            }
        }
    )


@pytest.fixture
def policy():
    return RoutePolicy(
        device=Device("host", "installation", "local"),
        revision=42,
        preset="opencode",
        build="1.18.25",
        authorized=True,
        workspace_isolated=True,
        agent={"chat": FULL},
        models={BINDING: FULL},
        gateway={("chat", "chat"): FULL},
        allowed=FULL,
    )


@pytest.mark.parametrize("source", ["env", "flat", "endpoint"])
def test_catalogue_and_preflight_are_pure(source, row, config, policy, monkeypatch):
    secret = "synthetic-private-provider-key"
    section = config.providers.custom
    monkeypatch.setenv("DEMO_KEY", secret)
    if source != "env":
        section.api_key_env = None
        if source == "flat":
            section.api_key = secret
        else:
            section.endpoints = [ProviderEndpoint(label="one", api_key=secret, api_base=BASE)]
            section.api_base = "https://wrong.example.test"

    def forbidden(*args, **kwargs):
        pytest.fail("planning touched a secret or performed I/O")

    for cls in (ProviderConfig, ProviderEndpoint):
        monkeypatch.setattr(cls, "api_key", property(forbidden), raising=False)
    monkeypatch.setattr("raven.providers.endpoints.resolve_api_key_env", forbidden)
    monkeypatch.setattr("raven.providers.endpoints.provider_endpoints_for_request", forbidden)
    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    monkeypatch.setattr(Path, "write_text", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    assert resolve_binding(config, REF) == BINDING
    selected = plan_route(row, REF, config, policy)
    assert isinstance(selected, RoutePlan)
    assert selected.operations == ("chat", "models")
    assert selected.wire_model == selected.client_model == REF.model
    assert selected.endpoint == BASE
    for _ in range(2):
        assert list_routes(row, config, policy) == (selected,)
    catalogue = ConfigApply(policy.device, 42, (selected,))
    assert secret not in json.dumps(catalogue.to_wire())
    assert "DEMO_KEY" not in repr(catalogue)


def test_same_model_different_accounts_and_invalid_neighbors(row, config, policy):
    config.providers.custom.models.extend(["bad model", "", "custom/", "unknown"])
    config.providers.openai = ProviderConfig(protocol="chat", models=[REF.model], api_key_env="OTHER_KEY")
    config.providers.anthropic = ProviderConfig(api_base="https://user:secret@example.test", models=["claude-x"])
    other = RouteBinding("openai", "openai/demo-text-1", REF.model, "chat", "https://api.openai.com/v1")
    policy = replace(policy, models={BINDING: FULL, other: FULL})
    assert [p.provider for p in list_routes(row, config, policy)] == ["custom", "openai"]
    config.providers.custom.models.clear()
    assert plan_route(row, REF, config, policy) is Refusal.MODEL_UNAVAILABLE
    for provider in ["auto", "missing", "deepseek"]:
        assert (
            plan_route(row, RavenModelRef(provider=provider, model=REF.model), config, policy)
            is Refusal.MODEL_UNAVAILABLE
        )
    config.agents.defaults.provider = "custom"
    config.agents.defaults.model = REF.model
    assert resolve_binding(config, REF) == BINDING
    config.agents.defaults.provider = "auto"
    assert resolve_binding(config, REF) is Refusal.MODEL_UNAVAILABLE


def test_nested_wire_id_provider_alias_and_protocol_override(config):
    section = config.providers.custom
    section.models = ["openai/gpt-test"]
    section.model_protocols = {"gpt-test": "responses"}
    assert resolve_binding(config, RavenModelRef(provider="CUSTOM", model="openai/gpt-test")) == RouteBinding(
        "custom", "custom/openai/gpt-test", "openai/gpt-test", "responses", BASE
    )
    config.providers.zai = ProviderConfig(protocol="chat", models=["glm-test"])
    alias = resolve_binding(config, RavenModelRef(provider="zhipu", model="zhipu/glm-test"))
    assert isinstance(alias, RouteBinding)
    assert (alias.provider, alias.stored_model, alias.wire_model) == ("zai", "zai/glm-test", "glm-test")


@pytest.mark.parametrize(
    "change",
    [
        {"api_base": "https://user:secret@example.test"},
        {"api_base": "https://example.test/v1?key=secret"},
        {"api_base": "http://example.test"},
        {"api_base": None},
        {"tls_verify": False},
        {"extra_headers": {"X-Key": "secret"}},
        {"endpoints": [ProviderEndpoint(label="one"), ProviderEndpoint(label="two")]},
        {"endpoints": [ProviderEndpoint(label="one", extra_headers={"X-Key": "secret"})]},
    ],
)
def test_endpoint_restrictions(config, change):
    config.providers.custom = config.providers.custom.model_copy(update=change)
    assert resolve_binding(config, REF) is Refusal.ENDPOINT_DENIED


def test_model_override_and_detected_foreign_gateway_are_rejected(config):
    config.agents.defaults.model_overrides = {REF.model: {"api_base": BASE}}
    assert resolve_binding(config, REF) is Refusal.UNSUPPORTED_CAPABILITY
    config.agents.defaults.model_overrides = {}
    config.providers.openai = ProviderConfig(api_base="https://openrouter.ai/api/v1", models=["gpt-test"])
    assert resolve_binding(config, RavenModelRef(provider="openai", model="gpt-test")) is Refusal.ENDPOINT_DENIED


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"authorized": False}, Refusal.DEVICE_UNAUTHORIZED),
        ({"workspace_isolated": False}, Refusal.OPERATION_DENIED),
        ({"build": "unknown"}, Refusal.UNSUPPORTED_BUILD),
        ({"preset": "antigravity"}, Refusal.UNSUPPORTED_BUILD),
        ({"gateway": {}}, Refusal.UNSUPPORTED_PROTOCOL),
        ({"models": {}}, Refusal.UNSUPPORTED_CAPABILITY),
        ({"allowed": RouteCapabilities(frozenset())}, Refusal.UNSUPPORTED_CAPABILITY),
        ({"required": frozenset({"strict_tools"})}, Refusal.UNSUPPORTED_CAPABILITY),
    ],
)
def test_verified_build_and_policy_required(row, config, policy, change, code):
    assert plan_route(row, REF, config, replace(policy, **change)) is code


def test_direct_and_native_sources_stay_separate(row, config, policy):
    for change in [{"model": "native"}, {"raven_model": REF}, {"lend_keys": ["openai"]}]:
        assert plan_route(row.model_copy(update=change), REF, config, policy) is Refusal.UNSUPPORTED_TRANSPORT
    row.command = "other acp"
    assert plan_route(row, REF, config, policy) is Refusal.UNSUPPORTED_BUILD


def test_machine_and_workspace_are_specific_to_the_selection(row, config, policy):
    row.machine = "local"
    assert plan_route(row, REF, config, policy) is Refusal.DEVICE_MISMATCH
    row.machine = "lab"
    assert plan_route(row, REF, config, policy) is Refusal.DEVICE_MISMATCH
    policy = replace(policy, device=replace(policy.device, machine="lab"))
    assert isinstance(plan_route(row, REF, config, policy), RoutePlan)
    for address in (
        "http://127.0.0.1:8080/v1",
        "https://[::ffff:127.0.0.1]",
        "https://api.localhost.",
        "https://0.0.0.0",
    ):
        config.providers.custom.api_base = address
        assert plan_route(row, REF, config, policy) is Refusal.ENDPOINT_DENIED
    config.subagents.agents = [row.model_copy(update={"preset": "codex"})]
    assert plan_route(row, REF, config, policy) is Refusal.DISPATCH_CONFLICT


def test_intersection_across_agent_provider_gateway_and_policy(row, config, policy):
    policy = replace(
        policy,
        agent={"chat": replace(FULL, context_window_tokens=32768)},
        models={BINDING: replace(FULL, max_output_tokens=4096)},
        gateway={("chat", "chat"): replace(FULL, capabilities=frozenset({"tools", "streaming"}))},
        allowed=replace(FULL, capabilities=frozenset({"tools", "parallel_tools"}), list_models=False),
    )
    plan = plan_route(row, REF, config, policy)
    assert isinstance(plan, RoutePlan)
    assert plan.operations == ("chat",)
    assert plan.capabilities == ("tools",)
    assert (plan.context_window_tokens, plan.max_output_tokens) == (32768, 4096)
    assert (
        plan_route(row, REF, config, replace(policy, required=frozenset({"streaming"})))
        is Refusal.UNSUPPORTED_CAPABILITY
    )


def test_prefer_matching_protocol_and_never_chain_bridges(row, config, policy):
    policy = replace(
        policy, agent={"responses": FULL, "chat": FULL}, gateway={("responses", "chat"): FULL, ("chat", "chat"): FULL}
    )
    plan = plan_route(row, REF, config, policy)
    assert isinstance(plan, RoutePlan)
    assert plan.agent_protocol == "chat"
    codex = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("codex"))
    policy = replace(policy, preset="codex", build="2.14.1")
    bridge = plan_route(codex, REF, config, policy)
    assert isinstance(bridge, RoutePlan)
    assert (bridge.agent_protocol, bridge.upstream_protocol) == ("responses", "chat")
    assert bridge.operations == ("responses", "models")
    chained = replace(policy, gateway={("responses", "anthropic"): FULL, ("anthropic", "chat"): FULL})
    assert plan_route(codex, REF, config, chained) is Refusal.UNSUPPORTED_PROTOCOL
    config.providers.custom.protocol = None
    assert plan_route(codex, REF, config, policy) is Refusal.UNSUPPORTED_PROTOCOL


def test_claude_model_restriction(config, policy):
    claude = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("claude_code"))
    policy = replace(
        policy, preset="claude_code", build="0.117.1", agent={"anthropic": FULL}, gateway={("anthropic", "chat"): FULL}
    )
    assert plan_route(claude, REF, config, policy) is Refusal.MODEL_UNAVAILABLE


@pytest.mark.parametrize("limit", [None, 0, -1])
def test_bad_model_limits_do_not_hide_other_verified_bindings(row, config, policy, limit):
    config.providers.custom.models.insert(0, "bad")
    bad = replace(BINDING, stored_model="custom/bad", wire_model="bad")
    policy = replace(policy, models={BINDING: FULL, bad: replace(FULL, max_output_tokens=limit)})
    ref = RavenModelRef(provider="custom", model="bad")
    assert plan_route(row, ref, config, policy) is Refusal.UNSUPPORTED_CAPABILITY
    assert list_routes(row, config, policy) == (plan_route(row, REF, config, policy),)


def test_endpoint_and_config_changes_require_new_measurements(row, config, policy):
    config.providers.custom.api_base = "https://another.example.test/v1"
    assert plan_route(row, REF, config, policy) is Refusal.UNSUPPORTED_CAPABILITY
    assert not list_routes(row, config, policy)
    config.providers.custom.api_base = BASE
    row.env = {"OPENCODE_CONFIG_CONTENT": "user-override"}
    assert plan_route(row, REF, config, policy) is Refusal.OPERATION_DENIED
    assert not list_routes(row, config, policy)


@pytest.mark.parametrize("model", ["custom/", "custom//foo", "../foo", "bad model"])
def test_invalid_model_cannot_enter_a_route(model, config):
    config.providers.custom.models.append(model)
    assert resolve_binding(config, RavenModelRef(provider="custom", model=model)) is Refusal.MODEL_UNAVAILABLE
