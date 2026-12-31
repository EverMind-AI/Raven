"""Local-agent model references preserve provider identity and isolate credentials."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from raven.acp_client.capabilities import select_raven_model
from raven.agent.subagent.backends.model_reuse import (
    _PROTOCOLS,
    BLOCKED,
    ModelReuseError,
    model_agent_version,
    model_choices,
    model_unavailable_reason,
    prepare_launch,
    unsupported_reason,
)
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.config.schema import Config, RavenModelRef, ThirdPartyAcpSubagentConfig


@pytest.fixture(autouse=True)
def installed_reference_build(monkeypatch):
    from raven.agent.subagent.backends.model_reuse import _MODEL_BUILDS

    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse._OPENCLAW_HOST_SUPPORTED", True)
    monkeypatch.setattr(
        "raven.agent.subagent.backends.model_reuse.model_agent_version", lambda cfg: _MODEL_BUILDS[cfg.preset][1]
    )


def configured(preset="opencode", protocol="chat", model="gpt-4.1"):
    if preset == "antigravity":
        model = "gemini-3.1-flash-lite"
    agent = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset(preset))
    host = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "provider": "custom",
                    "model": model,
                    "contextWindowTokens": 32768,
                }
            },
            "providers": {
                ("gemini" if protocol == "gemini" else "custom"): {
                    "apiBase": "https://models.example.test"
                    if protocol == "gemini"
                    else "https://models.example.test/v1",
                    "apiKey": "synthetic-private-credential",
                    "models": [model],
                    "protocol": "chat" if protocol == "gemini" else protocol,
                }
            },
        }
    )
    return agent, host, RavenModelRef(provider="gemini" if protocol == "gemini" else "custom", model=model)


def menu(current, *values):
    return {
        "configOptions": [
            {
                "id": "model",
                "category": "model",
                "type": "select",
                "currentValue": current,
                "options": [{"value": value, "name": value} for value in values],
            }
        ]
    }


@pytest.mark.parametrize("preset", [*_PROTOCOLS, *BLOCKED])
def test_all_sixteen_presets_have_an_explicit_compatibility_verdict(preset):
    agent = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset(preset))
    from raven.agent.subagent.backends.model_reuse import _OPENCLAW_HOST_SUPPORTED

    assert bool(unsupported_reason(agent)) == (
        preset in BLOCKED or (preset == "openclaw" and not _OPENCLAW_HOST_SUPPORTED)
    )
    assert len({*_PROTOCOLS, *BLOCKED}) == 16


@pytest.mark.parametrize(
    "preset,variable",
    [
        ("claude_code", "anthropic_api_key"),
        ("codex", "openai_api_key"),
        ("pi", "pi_coding_agent_dir"),
        ("qwen_code", "openai_base_url"),
        ("github_copilot", "copilot_provider_api_key"),
        ("opencode", "opencode_config_content"),
        ("kimi_code", "kimi_model_api_key"),
        ("dsh", "dsh_home"),
        ("grok", "grok_models_list_url"),
        ("hermes", "hermes_home"),
        ("codebuddy", "codebuddy_base_url"),
        ("minimax_code", "minimax_data_dir"),
        ("openclaw", "openclaw_config_path"),
        ("antigravity", "google_gemini_base_url"),
    ],
)
def test_windows_rejects_case_variants_of_private_route_variables(preset, variable, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    protocol = _PROTOCOLS[preset][0]
    agent, host, ref = configured(preset, protocol, "claude-sonnet-4-5" if protocol == "anthropic" else "gpt-4.1")
    agent.env[variable] = "synthetic-user-override"
    monkeypatch.setattr("raven.agent.subagent.backends.env._on_windows", lambda: True)
    with pytest.raises(ModelReuseError, match="environment") as error:
        prepare_launch(agent, ref, host)
    assert "synthetic-user-override" not in str(error.value)


def test_posix_keeps_distinct_environment_names(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.agent.subagent.backends.env._on_windows", lambda: False)
    agent, host, ref = configured("codex", "responses")
    agent.env["openai_api_key"] = "separate-posix-variable"
    assert prepare_launch(agent, ref, host).env["OPENAI_API_KEY"] == "synthetic-private-credential"


@pytest.mark.parametrize("ready", [True, False])
def test_windows_antigravity_uses_the_installer_receipt_for_a_copied_alias(ready, tmp_path, monkeypatch):
    import sys
    from dataclasses import asdict

    from raven.agent.subagent import installer
    from raven.agent.subagent.native_assets import NATIVE_ASSETS

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    alias = tmp_path / "tools/npm/agy.exe"
    alias.parent.mkdir(parents=True)
    alias.write_bytes(b"synthetic native alias")
    alias.chmod(0o755)
    agent, _, _ = configured("antigravity", "gemini")
    agent.env["PATH"] = str(alias.parent)
    asset = next(a for a in NATIVE_ASSETS if a.preset == "antigravity" and a.system == "win32")
    calls = []

    def inspect(root, pin, executable):
        calls.append((root, pin, executable))
        return ready

    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", model_agent_version)
    monkeypatch.setattr("raven.agent.subagent.backends.env.login_shell_env", lambda: {})
    monkeypatch.setattr("raven.agent.subagent.backends.env.resolve_program", lambda *a, **kw: [str(alias)])
    monkeypatch.setattr("shutil.which", lambda *a, **kw: str(alias))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(installer, "_native_candidate", lambda recipe: asset)
    monkeypatch.setattr("raven.utils.native_install.ready", inspect)
    assert model_agent_version(agent) == ("1.6.1" if ready else "")
    assert calls == [(tmp_path / "tools/native/antigravity", json.loads(json.dumps(asdict(asset))), alias)]


@pytest.mark.parametrize(
    ("preset", "protocol"), [(preset, protocol) for preset, protocols in _PROTOCOLS.items() for protocol in protocols]
)
def test_each_adapter_keeps_keys_out_of_profiles_and_uses_the_selected_connection(
    preset, protocol, tmp_path, monkeypatch
):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven"))
    model = "claude-sonnet-4-5" if protocol == "anthropic" else "gpt-4.1"
    agent, host, ref = configured(preset, protocol, model)
    original = tmp_path / "original-settings.json"
    original.write_text('{"provider":"unchanged"}')
    before = original.read_bytes()

    launch = prepare_launch(agent, ref, host)

    assert "synthetic-private-credential" in launch.env.values()
    assert "synthetic-private-credential" not in launch.command
    assert "synthetic-private-credential" not in launch.identity
    assert "synthetic-private-credential" not in repr(launch)
    for path in (tmp_path / "raven").rglob("*"):
        if path.is_file():
            assert "synthetic-private-credential" not in path.read_text()
    assert original.read_bytes() == before
    assert launch.wire_model == ref.model
    assert model_choices(agent, host)


def test_a_model_reference_never_resolves_on_the_main_models_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured()
    host.agents.defaults.provider = "openai"
    host.providers.openai.api_key = "wrong-main-account"
    launch = prepare_launch(agent, ref, host)
    assert "wrong-main-account" not in launch.env.values()
    content = json.loads(launch.env["OPENCODE_CONFIG_CONTENT"])
    provider = next(iter(content["provider"].values()))
    assert provider["options"]["baseURL"] == "https://models.example.test/v1"
    assert launch.env["RAVEN_CONNECTOR_API_KEY"] == "synthetic-private-credential"


def test_key_environment_is_resolved_again_for_each_launch(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured()
    host.providers.custom.api_key = ""
    host.providers.custom.api_key_env = "MODEL_REUSE_TEST_KEY"
    monkeypatch.setenv("MODEL_REUSE_TEST_KEY", "synthetic-first")
    first = prepare_launch(agent, ref, host)
    monkeypatch.setenv("MODEL_REUSE_TEST_KEY", "synthetic-second")
    second = prepare_launch(agent, ref, host)
    assert first.identity != second.identity
    assert second.env["RAVEN_CONNECTOR_API_KEY"] == "synthetic-second"
    monkeypatch.delenv("MODEL_REUSE_TEST_KEY")
    assert not model_choices(agent, host)
    with pytest.raises(ModelReuseError, match="unavailable"):
        prepare_launch(agent, ref, host)


@pytest.mark.parametrize("change", ["model_removed", "provider_removed", "key_removed", "protocol_changed"])
def test_a_changed_bound_connection_is_reported_without_rebinding(change, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, _ = configured("codex", "responses")
    data = host.model_dump(by_alias=True)
    data["providers"]["acme"] = data["providers"].pop("custom")
    host = Config.model_validate(data)
    ref = RavenModelRef(provider="acme", model="gpt-4.1")
    agent.raven_model = ref
    assert not model_unavailable_reason(agent, host)
    if change == "model_removed":
        host.providers.model_extra["acme"]["models"] = []
    elif change == "provider_removed":
        host.providers.model_extra.pop("acme")
    elif change == "key_removed":
        host.providers.model_extra["acme"]["apiKey"] = ""
    else:
        host.providers.model_extra["acme"]["protocol"] = "chat"
    assert model_unavailable_reason(agent, host)
    with pytest.raises(ModelReuseError):
        prepare_launch(agent, ref, host)
    assert agent.raven_model == ref
    assert not (tmp_path / "tmp" / "agent-models").exists()


@pytest.mark.parametrize("change", ["base", "protocol"])
def test_changed_provider_settings_get_a_new_launch_without_rewriting_the_old_profile(change, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("opencode")
    first = prepare_launch(agent, ref, host)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    if change == "base":
        host.providers.custom.api_base = "https://replacement.example.test/v1"
    else:
        host.providers.custom.protocol = "responses"
    second = prepare_launch(agent, ref, host)
    assert first.identity != second.identity
    assert first.env["OPENCODE_CONFIG_CONTENT"] != second.env["OPENCODE_CONFIG_CONTENT"]
    assert all(p.read_bytes() == content for p, content in before.items())


def test_a_curated_removal_keeps_an_explicit_raven_default_configured():
    agent, host, ref = configured()
    agent.raven_model = ref
    host.providers.custom.models = []
    assert not model_unavailable_reason(agent, host)
    host.agents.defaults.model = "another-model"
    assert "not configured" in model_unavailable_reason(agent, host)


@pytest.mark.parametrize(
    "change", ["protocol", "multiple", "oauth", "unlisted", "custom_command", "remote", "headers", "conflict"]
)
def test_unsupported_combinations_are_hidden_and_cannot_be_submitted(change, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("github_copilot")
    if change == "protocol":
        agent = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("claude_code"))
        host.providers.custom.protocol = "chat"
    elif change == "multiple":
        from raven.config.schema import ProviderEndpoint

        host.providers.custom.endpoints = [
            ProviderEndpoint(label="one", api_key="one"),
            ProviderEndpoint(label="two", api_key="two"),
        ]
    elif change == "oauth":
        ref = RavenModelRef(provider="openai_codex", model="gpt-4.1")
        host.providers.custom.models = []
        host.agents.defaults.model = "unlisted"
    elif change == "unlisted":
        ref = RavenModelRef(provider="custom", model="not-configured")
        host.providers.custom.models = []
        host.agents.defaults.model = "not-a-tool-model"
    elif change == "custom_command":
        agent.command = "custom-wrapper grok"
    elif change == "remote":
        agent.machine = "other-computer"
    elif change == "headers":
        host.providers.custom.extra_headers = {"X-Private": "synthetic-header"}
    else:
        agent.env = {"COPILOT_PROVIDER_BASE_URL": "https://other.test/v1"}
    assert not model_choices(agent, host)
    with pytest.raises((ModelReuseError, ValueError)):
        prepare_launch(agent, ref, host)


def test_same_model_on_different_providers_keeps_both_choices():
    agent, host, _ = configured()
    host.providers.openai.api_key = "synthetic-other-account"
    host.providers.openai.models = ["gpt-4.1"]
    host.providers.openai.protocol = "chat"
    choices = model_choices(agent, host)
    assert {item["provider"] for item in choices} >= {"custom", "openai"}
    assert all("key" not in key for item in choices for key in item)


@pytest.mark.parametrize(
    "address",
    [
        "https://account:synthetic-url-credential@models.example.test/v1",
        "https://models.example.test/v1?api_key=synthetic-url-credential",
        "https://models.example.test/v1#synthetic-url-credential",
        "file:///tmp/provider",
        "https://[synthetic-url-credential]/v1",
    ],
)
def test_credentials_in_provider_addresses_never_enter_profiles(address, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured()
    host.providers.custom.api_base = address
    assert model_choices(agent, host) == []
    with pytest.raises(ModelReuseError, match="provider address"):
        prepare_launch(agent, ref, host)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("preset", "variable"),
    [
        ("codex", "CODEX_HOME"),
        ("qwen_code", "OPENAI_API_KEY"),
        ("github_copilot", "COPILOT_PROVIDER_HEADERS"),
        ("claude_code", "CLAUDE_CONFIG_DIR"),
        ("kimi_code", "KIMI_CODE_CUSTOM_HEADERS"),
        ("dsh", "DSH_HOME"),
        ("grok", "GROK_HOME"),
        ("hermes", "HERMES_HOME"),
        ("codebuddy", "CODEBUDDY_AUTH_TOKEN"),
    ],
)
def test_explicit_agent_configuration_conflicts_are_hidden_before_selection(preset, variable):
    protocol = _PROTOCOLS[preset][0]
    model = "claude-sonnet-4-5" if preset == "claude_code" else "gpt-4.1"
    agent, host, ref = configured(preset, protocol, model)
    agent.env = {variable: "existing-user-value"}
    assert model_choices(agent, host) == []
    with pytest.raises(ModelReuseError, match="conflicts"):
        prepare_launch(agent, ref, host)


@pytest.mark.parametrize(
    "change", ["tls", "override", "no_key", "non_claude", "native_driver", "native_driver_v1", "no_route"]
)
def test_provider_features_that_cannot_be_reproduced_are_not_exported(change, monkeypatch):
    agent, host, ref = configured()
    if change == "tls":
        host.providers.custom.tls_verify = False
    elif change == "override":
        host.agents.defaults.model_overrides = {"gpt-4.1": {"temperature": 0.2}}
    elif change == "no_key":
        host.providers.custom.api_key = ""
    elif change == "non_claude":
        agent = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("claude_code"))
        host.providers.custom.protocol = "anthropic"
    elif change in {"native_driver", "native_driver_v1"}:
        monkeypatch.setattr(
            "raven.agent.subagent.backends.model_reuse.find_by_name",
            lambda name: SimpleNamespace(is_oauth=False, client="litellm", is_local=True),
        )
        host.providers.custom.api_base = (
            "https://models.example.test/v1" if change.endswith("v1") else "https://models.example.test"
        )
    else:
        monkeypatch.setattr("raven.providers.factory.section_route", lambda *args: (False, None))
    assert model_choices(agent, host) == []
    with pytest.raises(ModelReuseError):
        prepare_launch(agent, ref, host)


def test_a_symlinked_private_profile_is_refused_without_touching_the_target(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("pi")
    prepare_launch(agent, ref, host)
    profile = next(tmp_path.rglob("models.json"))
    target = tmp_path / "user-models.json"
    target.write_text("user-owned")
    profile.unlink()
    try:
        profile.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable for this account")
    with pytest.raises(ModelReuseError, match="symbolic link"):
        prepare_launch(agent, ref, host)
    assert target.read_text() == "user-owned"


async def test_switch_requires_a_matching_acknowledgement():
    requests = []

    async def request(method, params, **kwargs):
        requests.append((method, params))
        return menu("selected", "default", "selected")

    client = SimpleNamespace(request=request)
    result = await select_raven_model(client, "s", menu("default", "default", "selected"), ("selected",), budget=1)
    assert result["configOptions"][0]["currentValue"] == "selected"
    assert requests == [("session/set_config_option", {"sessionId": "s", "configId": "model", "value": "selected"})]


@pytest.mark.parametrize("answer", [{}, menu("default", "default", "selected")])
async def test_an_empty_or_wrong_model_acknowledgement_never_permits_a_prompt(answer):
    from raven.acp_client.protocol import AcpConnectionError

    async def request(*args, **kwargs):
        return answer

    with pytest.raises(AcpConnectionError, match="did not confirm"):
        await select_raven_model(
            SimpleNamespace(request=request), "s", menu("default", "selected"), ("selected",), budget=1
        )


async def test_a_missing_model_never_falls_back_to_the_agents_default():
    from raven.acp_client.protocol import AcpConnectionError

    async def request(*args, **kwargs):
        pytest.fail("No request is permitted for an unadvertised model")

    with pytest.raises(AcpConnectionError, match="did not advertise"):
        await select_raven_model(
            SimpleNamespace(request=request), "s", menu("default", "default"), ("selected",), budget=1
        )


async def test_codex_uses_a_host_title_instead_of_its_fixed_auxiliary_model():
    from raven.acp_client.acp_agent import AcpAgentBackend

    calls = []

    async def request(method, params, **kwargs):
        calls.append((method, params))
        return {"title": params["title"]}

    backend = AcpAgentBackend(name="Codex", command="test-agent", preset="codex")
    client = SimpleNamespace(request=request, raven_model_ids=("gpt-4.1",), session_identity=("title-test",))
    backend._note_session_model(client, "selected", menu("gpt-4.1", "gpt-4.1"))
    await backend._set_model(client, "selected", None, budget=1)
    await backend._set_model(client, "selected", None, budget=1)
    assert calls == [("session/set_title", {"sessionId": "selected", "title": "Codex"})]


async def test_an_instance_native_override_never_inherits_the_rows_raven_connection():
    from raven.acp_client.acp_agent import AcpAgentBackend

    backend = AcpAgentBackend(
        name="native-override", command="test", raven_model=RavenModelRef(provider="custom", model="gpt-4.1")
    )
    binding = {}
    assert await backend._model_launch("native-model", binding) is None
    assert binding == {}


@pytest.mark.parametrize("probe", [True, False])
@pytest.mark.parametrize("row_env", [{}, {"npm_config_registry": "https://registry.example.test"}])
async def test_model_credentials_skip_package_resolution_and_fetch(probe, row_env, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from raven.acp_client import npx_fetch
    from raven.acp_client.pool import AcpConnectionPool
    from raven.acp_client.protocol import AcpConnectionError
    from raven.agent.subagent.backends import build_third_party_backend, env
    from raven.agent.subagent.probe import measure_capabilities

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("codex", "responses")
    host.providers.custom.extra_headers = {"X-Client": "synthetic-header"}
    agent.env = row_env
    agent.raven_model = ref
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)
    monkeypatch.setattr(env, "login_shell_env", lambda: {})
    fetch = AsyncMock()
    mirror = AsyncMock(side_effect=lambda argv, *_: argv)
    monkeypatch.setattr(npx_fetch, "ensure_fetched", fetch)
    monkeypatch.setattr(npx_fetch.mirrors, "package_launch_async", mirror)
    child = {}

    def capture(argv, environ, **kwargs):
        child.update(environ)
        raise AcpConnectionError("stopped before launch")

    monkeypatch.setattr(env, "resolve_program", capture)
    if probe:
        assert not (await measure_capabilities(agent)).usable
    else:
        pool = AcpConnectionPool()
        backend = build_third_party_backend(agent, pool=pool)
        try:
            with pytest.raises(AcpConnectionError, match="stopped before launch"):
                await backend.run("task", task_id="task", workspace=tmp_path, executor=None)
        finally:
            await pool.close_all()
    assert fetch.await_count == (1 if probe else 2)
    assert all(call.kwargs["env"] == row_env for call in fetch.await_args_list)
    assert mirror.await_count == 1 and mirror.await_args.args[1] == env.merge_env(row_env)
    assert child["CODEX_API_KEY"] == child["OPENAI_API_KEY"] == child["RAVEN_CONNECTOR_API_KEY"]
    assert child["CODEX_API_KEY"] == "synthetic-private-credential"
    assert child["RAVEN_CONNECTOR_HEADER_0"] == "synthetic-header"


@pytest.mark.parametrize(
    "provider,wire",
    [
        ("zai", "glm-4.6"),
        ("dashscope", "qwen-plus"),
        ("groq", "openai/gpt-oss-120b"),
        ("cerebras", "gpt-oss-120b"),
    ],
)
def test_provider_qualified_limits_survive_wire_prefix_removal(provider, wire, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, _, _ = configured()
    host = Config.model_validate({"providers": {provider: {"apiKey": "synthetic", "models": [wire]}}})
    stored = f"{provider}/{wire}"
    monkeypatch.setattr(
        "raven.providers.rates.tool_model_limits", lambda model: (65536, 8192) if model == stored else None
    )
    assert any(choice["model"] == stored and choice["provider"] == provider for choice in model_choices(agent, host))
    ref = RavenModelRef(provider=provider, model=stored)
    launch = prepare_launch(agent, ref, host)
    assert launch.wire_model == wire
    profile = next(iter(json.loads(launch.env["OPENCODE_CONFIG_CONTENT"])["provider"].values()))
    assert profile["models"][wire]["limit"] == {"context": 65536, "output": 8192}


@pytest.mark.parametrize("listed", [True, False])
def test_only_an_unlisted_route_may_inherit_the_wire_limits(listed, monkeypatch):
    from raven.providers import rates

    monkeypatch.setattr(rates, "tool_model_limits", lambda model: (8192, 4096) if model == "demo" else None)
    entry = {"supports_function_calling": False} if listed else None
    monkeypatch.setattr(rates, "_table_entry", lambda name: entry if name == "custom/demo" else None)
    assert rates.tool_route_limits("custom/demo", "demo") == (None if listed else (8192, 4096))


@pytest.mark.parametrize("bound,native", [(False, True), (True, True), (True, False)])
async def test_pi_lends_only_to_the_native_agent_after_package_fetch(bound, native, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from raven.acp_client import npx_fetch
    from raven.acp_client.pool import AcpConnectionPool
    from raven.acp_client.protocol import AcpConnectionError
    from raven.agent.subagent.backends import build_third_party_backend, env

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("pi")
    agent.lend_keys = ["openai"]
    agent.raven_model = ref if bound else None
    config = {"providers": {"openai": {"apiKey": "synthetic-lent-key"}}}
    monkeypatch.setattr("raven.config.self_surface.read_raw", lambda: config)
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)
    monkeypatch.setattr(env, "login_shell_env", lambda: {})
    fetch = AsyncMock()
    monkeypatch.setattr(npx_fetch, "ensure_fetched", fetch)
    mirror = AsyncMock(side_effect=lambda argv, *_: argv)
    monkeypatch.setattr(npx_fetch.mirrors, "package_launch_async", mirror)
    pool = AcpConnectionPool()
    backend = build_third_party_backend(agent, pool=pool)
    if bound:
        config["providers"]["openai"]["apiKey"] = "synthetic-rotated-key"
    child = {}

    def capture(argv, environ, **kwargs):
        child.update(environ)
        raise AcpConnectionError("stopped before launch")

    monkeypatch.setattr(env, "resolve_program", capture)
    try:
        with pytest.raises(AcpConnectionError, match="stopped before launch"):
            await backend.run(
                "task",
                task_id="task",
                workspace=tmp_path,
                executor=None,
                session_model="openai/gpt-4.1" if native else None,
            )
    finally:
        await pool.close_all()
    assert fetch.await_count == 2
    assert all(call.kwargs["env"] == agent.env for call in fetch.await_args_list)
    assert mirror.await_args.args[1] == env.merge_env(agent.env)
    if native:
        assert child["OPENAI_API_KEY"] == config["providers"]["openai"]["apiKey"]
        assert "RAVEN_CONNECTOR_API_KEY" not in child and "PI_CODING_AGENT_DIR" not in child
    else:
        assert "OPENAI_API_KEY" not in child
        assert child["RAVEN_CONNECTOR_API_KEY"] == "synthetic-private-credential"
        assert child["PI_CODING_AGENT_DIR"]


async def test_direct_probe_uses_the_candidate_launcher_and_live_provider(tmp_path, monkeypatch):
    from raven.agent.subagent.backends import build_third_party_backend

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured()
    agent.raven_model = ref
    agent.raven_model_transport = "direct"
    managed = agent.model_copy(update={"raven_model_transport": "gateway"})
    host.subagents.agents = [managed]
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)
    backend = build_third_party_backend(agent)
    host.providers.custom.api_key = "synthetic-replacement"
    launch = await backend._model_launch(None, {})
    assert launch.env["RAVEN_CONNECTOR_API_KEY"] == "synthetic-replacement"
    host.subagents.agents = [agent]
    with pytest.raises(ModelReuseError, match="gateway launcher"):
        await build_third_party_backend(managed)._model_launch(None, {})
    changed = agent.model_copy(update={"command": "custom acp"})
    with pytest.raises(ModelReuseError, match="custom agent command"):
        await build_third_party_backend(changed)._model_launch(None, {})


def test_native_package_build_is_read_without_executing_the_agent(tmp_path, monkeypatch):
    agent, host, _ = configured("qwen_code")
    package = tmp_path / "package.json"
    package.write_text(json.dumps({"name": "@qwen-code/qwen-code", "version": "0.30.5"}))
    executable = tmp_path / ("qwen.exe" if os.name == "nt" else "qwen")
    executable.write_text("This file must never be executed")
    executable.chmod(0o755)
    agent.env = {"PATH": str(tmp_path)}
    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", model_agent_version)
    assert model_agent_version(agent) == "0.30.5"
    assert model_choices(agent, host)
    package.write_text(json.dumps({"name": "@qwen-code/qwen-code", "version": "0.31.0"}))
    assert not model_choices(agent, host)
    assert "build" in unsupported_reason(agent)


@pytest.mark.parametrize("change", ["version", "commit", "missing_stamp"])
def test_hermes_requires_the_bundle_receipt_and_runtime_stamp_to_agree(tmp_path, monkeypatch, change):
    agent, host, _ = configured("hermes")
    bundle = tmp_path / "bundle"
    executable = bundle / "bin" / ("hermes.exe" if os.name == "nt" else "hermes")
    executable.parent.mkdir(parents=True)
    executable.write_text("This file must never be executed")
    executable.chmod(0o755)
    commit = "a6a705983d77be85fa50121eb5f7768f4f6c321d"
    (bundle / "manifest.json").write_text(json.dumps({"ref": commit}))
    stamp = bundle / "hermes-agent" / "install-stamp.json"
    stamp.parent.mkdir()
    stamp.write_text(json.dumps({"commit": commit, "baseVersion": "1.0.8"}))
    agent.env = {"PATH": str(executable.parent)}
    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", model_agent_version)
    assert model_agent_version(agent) == "1.0.8"
    if change == "missing_stamp":
        stamp.rename(stamp.with_suffix(".saved"))
    else:
        stamp.write_text(
            json.dumps(
                {
                    "commit": "unknown" if change == "commit" else commit,
                    "baseVersion": "1.0.9" if change == "version" else "1.0.8",
                }
            )
        )
    assert model_choices(agent, host) == []
    assert "build" in unsupported_reason(agent)


def test_an_unreported_or_changed_runtime_build_is_refused():
    from raven.acp_client.capabilities import verify_model_agent_build
    from raven.acp_client.protocol import AcpConnectionError

    for version in ("", "2.15.0"):
        with pytest.raises(AcpConnectionError, match="no prompt"):
            verify_model_agent_build("2.14.1", {"agentInfo": {"name": "codex-acp", "version": version}})
    verify_model_agent_build("2.14.1", {"agentInfo": {"name": "codex-acp", "version": "2.14.1"}})


def test_a_vendor_metadata_version_is_checked_when_the_standard_field_is_absent():
    from raven.acp_client.capabilities import verify_model_agent_build
    from raven.acp_client.protocol import AcpConnectionError

    verify_model_agent_build("1.0.112", {"_meta": {"agentVersion": "1.0.112"}})
    with pytest.raises(AcpConnectionError, match="no prompt"):
        verify_model_agent_build("1.0.112", {"_meta": {"agentVersion": "1.0.113"}})


def test_a_hermes_gateway_is_isolated_when_its_credential_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("hermes")
    first = prepare_launch(agent, ref, host)
    original = (Path(first.env["HERMES_HOME"]) / "config.yaml").read_bytes()
    host.providers.custom.api_key = "synthetic-rotated-credential"
    second = prepare_launch(agent, ref, host)
    assert first.env["HERMES_HOME"] != second.env["HERMES_HOME"]
    assert (Path(first.env["HERMES_HOME"]) / "config.yaml").read_bytes() == original
    assert second.env["HERMES_DISABLE_LAZY_INSTALLS"] == "1"


def test_a_codebuddy_project_model_conflict_is_hidden_without_changing_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven"))
    agent, host, ref = configured("codebuddy")
    project = tmp_path / "project" / ".codebuddy" / "models.json"
    project.parent.mkdir(parents=True)
    content = '{"models":[{"id":"gpt-4.1","url":"https://project-owned.test"}]}'
    project.write_text(content)
    agent.cwd = str(project.parent.parent)
    assert model_choices(agent, host) == []
    assert "project models" in unsupported_reason(agent)
    with pytest.raises(ModelReuseError, match="project models"):
        prepare_launch(agent, ref, host)
    assert project.read_text() == content


async def test_the_actual_task_workspace_is_checked_before_starting_codebuddy(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.acp_client.client import AcpClient
    from raven.acp_client.pool import AcpConnectionPool

    agent, host, ref = configured("codebuddy")
    host.subagents.agents = [agent]
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)
    project = tmp_path / ".codebuddy" / "models.json"
    project.parent.mkdir()
    project.write_text('{"models":[]}')
    launch = AsyncMock(side_effect=AssertionError("A conflicting workspace must receive no credential"))
    monkeypatch.setattr(AcpClient, "launch", launch)
    pool = AcpConnectionPool()
    backend = AcpAgentBackend(name=agent.name, preset=agent.preset, command=agent.command, pool=pool, raven_model=ref)
    with pytest.raises(ModelReuseError, match="project models"):
        await backend.run("task", task_id="conflict", workspace=tmp_path, executor=None)
    launch.assert_not_called()
    await pool.close_all()


@pytest.mark.parametrize("advertised", [True, False])
async def test_legacy_model_state_must_confirm_the_selected_model_without_a_fake_switch_ack(advertised):
    from unittest.mock import AsyncMock

    from raven.acp_client.protocol import AcpConnectionError

    client = SimpleNamespace(request=AsyncMock(return_value={}))
    legacy = {"models": {"currentModelId": "chosen", "availableModels": [{"modelId": "chosen"}] if advertised else []}}
    if advertised:
        assert await select_raven_model(client, "session", legacy, ("chosen",), budget=1) == legacy
        client.request.assert_not_called()
    else:
        with pytest.raises(AcpConnectionError, match="no prompt"):
            await select_raven_model(client, "session", legacy, ("chosen",), budget=1)


async def test_an_empty_stable_model_option_cannot_be_bypassed_by_legacy_state():
    from raven.acp_client.protocol import AcpConnectionError

    response = menu("chosen")
    response["models"] = {"currentModelId": "chosen", "availableModels": [{"modelId": "chosen"}]}
    with pytest.raises(AcpConnectionError, match="no prompt"):
        await select_raven_model(SimpleNamespace(), "session", response, ("chosen",), budget=1)


def test_display_tags_alone_do_not_authorize_a_tool_model(monkeypatch):
    agent, host, _ = configured()
    monkeypatch.setattr("raven.providers.rates.tool_model_limits", lambda model: None)
    assert not model_choices(agent, host)


@pytest.mark.parametrize("preset", list(_PROTOCOLS))
def test_runtime_capacity_is_exported_through_the_agents_supported_fields(preset, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.providers.rates.tool_model_limits", lambda model: (32768, 4096))
    agent, host, ref = configured(
        preset, _PROTOCOLS[preset][0], "claude-sonnet-4-5" if preset == "claude_code" else "gpt-4.1"
    )
    launch = prepare_launch(agent, ref, host)
    if preset == "opencode":
        provider = next(iter(json.loads(launch.env["OPENCODE_CONFIG_CONTENT"])["provider"].values()))
        assert provider["models"][ref.model]["limit"] == {"context": 32768, "output": 4096}
    elif preset == "pi":
        model = next(
            iter(
                json.loads((__import__("pathlib").Path(launch.env["PI_CODING_AGENT_DIR"]) / "models.json").read_text())[
                    "providers"
                ].values()
            )
        )["models"][0]
        assert (model["contextWindow"], model["maxTokens"]) == (32768, 4096)
    elif preset == "qwen_code":
        settings = json.loads(next(tmp_path.rglob("settings.json")).read_text())
        generation = next(iter(settings["modelProviders"].values()))[0]["generationConfig"]
        assert generation["contextWindowSize"] == 32768
    elif preset == "github_copilot":
        registry = json.loads(next(tmp_path.rglob("providers.json")).read_text())
        assert registry["models"][0]["maxPromptTokens"] == 28672
        assert registry["models"][0]["maxOutputTokens"] == 4096
    elif preset == "codex":
        assert json.loads(launch.env["CODEX_CONFIG"])["model_context_window"] == 32768
    elif preset in {"kimi_code", "grok"}:
        import tomllib

        settings = tomllib.loads(next(tmp_path.rglob("config.toml")).read_text())
        section = next(iter(settings["models" if preset == "kimi_code" else "model"].values()))
        assert section["max_context_size" if preset == "kimi_code" else "context_window"] == 32768
        assert section["max_output_size" if preset == "kimi_code" else "max_completion_tokens"] == 4096
    elif preset == "dsh":
        settings = json.loads(next(tmp_path.rglob("cordis.patch.yml")).read_text())
        model = next(iter(settings[0]["config"]["providers"].values()))["models"][0]
        assert (model["contextWindow"], model["maxTokens"]) == (32768, 4096)
    elif preset == "codebuddy":
        settings = json.loads(next(tmp_path.rglob("models.json")).read_text())
        assert settings["models"][0]["maxInputTokens"] == 28672
        assert settings["models"][0]["maxOutputTokens"] == 4096
    elif preset == "minimax_code":
        settings = json.loads(next(tmp_path.rglob("config.yaml")).read_text())
        model = next(iter(next(iter(settings["custom_provider"].values()))["models"].values()))
        assert model["limit"] == {"context": 32768, "output": 4096}
        assert settings["defaultLightModel"] == settings["defaultModel"]
    elif preset == "openclaw":
        settings = json.loads(next(tmp_path.rglob("openclaw.json")).read_text())
        provider = next(iter(settings["models"]["providers"].values()))
        assert provider["models"][0]["contextWindow"] == 32768
        assert provider["models"][0]["maxTokens"] == 4096
        assert not settings["cron"]["enabled"]
        assert settings["agents"]["defaults"]["heartbeat"]["every"] == "0m"
    elif preset == "antigravity":
        assert launch.env["AGY_LLM_GATEWAY_MODELS"] == "gemini-3.1-flash-lite"
    elif preset == "hermes":
        settings = json.loads(next(tmp_path.rglob("config.yaml")).read_text())
        assert settings["_config_version"] == 60
        assert settings["model"]["context_length"] == 32768
    else:
        assert launch.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"


def test_environment_for_another_agent_is_preserved_without_blocking_a_choice(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured()
    agent.env = {"CODEX_HOME": "/user/owned/codex"}
    assert model_choices(agent, host)
    assert "CODEX_HOME" not in prepare_launch(agent, ref, host).env


def test_changed_header_names_get_an_immutable_private_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("pi")
    host.providers.custom.extra_headers = {"X-First": "synthetic-header"}
    first = prepare_launch(agent, ref, host)
    before = {str(p): p.read_bytes() for p in tmp_path.rglob("models.json")}
    host.providers.custom.extra_headers = {"X-Second": "synthetic-header"}
    second = prepare_launch(agent, ref, host)
    assert first.env["PI_CODING_AGENT_DIR"] != second.env["PI_CODING_AGENT_DIR"]
    assert all(Path(path).read_bytes() == content for path, content in before.items())


def test_standalone_binary_uses_fresh_handshake_version_without_needing_native_login(tmp_path, monkeypatch):
    from raven.acp_client.capabilities import CapabilitySnapshot, SnapshotStore, snapshot_fingerprint

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven"))
    executable = tmp_path / ("opencode.exe" if os.name == "nt" else "opencode")
    executable.write_text("not executable test contents")
    executable.chmod(0o755)
    agent, host, _ = configured()
    agent.env = {"PATH": str(tmp_path)}
    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", model_agent_version)
    SnapshotStore().record(
        CapabilitySnapshot(
            agent=agent.name,
            fingerprint=snapshot_fingerprint(agent),
            status="attention",
            detail="Native login unavailable",
            measured_at_ms=1,
            agent_version="1.18.25",
        )
    )
    assert model_choices(agent, host)
    executable.write_text("a different executable build")
    assert not model_choices(agent, host)


@pytest.mark.parametrize("preset", ["opencode", "claude_code"])
async def test_raven_probe_keeps_native_menu_and_uses_one_private_connection(preset, tmp_path, monkeypatch):
    from raven.acp_client.capabilities import AcpModelChoice, CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.agent.subagent.probe import record_capabilities

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured(
        preset,
        "anthropic" if preset == "claude_code" else "chat",
        "claude-sonnet-4-5" if preset == "claude_code" else "gpt-4.1",
    )
    native = CapabilitySnapshot(
        agent=agent.name,
        fingerprint=snapshot_fingerprint(agent),
        status="ready",
        detail="native",
        measured_at_ms=1,
        model_choices=(AcpModelChoice(value="user-native"),),
        model_menu_measured=True,
    )
    SnapshotStore().record(native)
    agent.raven_model = ref
    monkeypatch.setattr("raven.config.loader.load_config", lambda *a, **kw: host)
    seen = []

    async def verify(cfg, **kwargs):
        seen.append(kwargs)
        return CapabilitySnapshot(
            agent=cfg.name,
            fingerprint="temporary",
            status="ready",
            detail="Raven",
            measured_at_ms=2,
            model_choices=(AcpModelChoice(value="private-only"),),
            model_menu_measured=True,
        )

    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", verify)
    measured = await record_capabilities(agent)
    assert measured.model_choices == native.model_choices
    assert measured.fingerprint == snapshot_fingerprint(agent)
    assert seen[0]["expected_models"]
    assert seen[0]["expected_version"] == ("0.117.1" if preset == "claude_code" else "1.18.25")
    assert seen[0]["session_meta"] == (
        {"claudeCode": {"options": {"settingSources": [], "settings": {"apiKeyHelper": ""}}}}
        if preset == "claude_code"
        else {}
    )
    assert seen[0]["env"]["RAVEN_CONNECTOR_API_KEY"] == "synthetic-private-credential"
    assert "synthetic-private-credential" not in repr(SnapshotStore().load([agent]))


@pytest.mark.parametrize("preset", ["pi", "opencode", "dsh", "openclaw", "kimi_code"])
@pytest.mark.parametrize("reasoning", [False, True])
def test_model_profiles_export_reasoning_capabilities(preset, reasoning, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured(preset, model="gpt-5.5" if reasoning else "gpt-4.1")
    launch = prepare_launch(agent, ref, host)
    assert bool(launch.effort_levels) is reasoning
    if preset == "opencode":
        document = json.loads(launch.env["OPENCODE_CONFIG_CONTENT"])
        entry = next(iter(next(iter(document["provider"].values()))["models"].values()))
    elif preset == "pi":
        document = json.loads((Path(launch.env["PI_CODING_AGENT_DIR"]) / "models.json").read_text())
        entry = next(iter(document["providers"].values()))["models"][0]
    elif preset == "openclaw":
        document = json.loads(Path(launch.env["OPENCLAW_CONFIG_PATH"]).read_text())
        entry = next(iter(document["models"]["providers"].values()))["models"][0]
    elif preset == "dsh":
        document = json.loads((Path(launch.env["DSH_HOME"]) / "cordis.patch.yml").read_text())
        entry = next(iter(document[0]["config"]["providers"].values()))["models"][0]
        assert entry["reasoningEfforts"] == ({level: level for level in launch.effort_levels} if reasoning else False)
        return
    else:
        import tomllib

        document = tomllib.loads((Path(launch.env["KIMI_CODE_HOME"]) / "config.toml").read_text())
        entry = next(iter(document["models"].values()))
        assert entry.get("support_efforts", []) == list(launch.effort_levels)
        assert ("support_efforts" in entry) is reasoning
        assert ("thinking" in entry["capabilities"]) is reasoning
        return
    assert entry["reasoning"] is reasoning


def test_model_overlay_controls_effort_export_and_connection_identity(tmp_path, monkeypatch):
    from raven.config.schema import ModelOverlay

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("pi", model="gpt-5.5")
    first = prepare_launch(agent, ref, host)
    host.providers.custom.model_overlay[ref.model] = ModelOverlay(reasoning_efforts=["low", "high", "xhigh"])
    second = prepare_launch(agent, ref, host)
    assert second.effort_levels == ("low", "high", "xhigh")
    assert first.identity != second.identity
    assert first.env["PI_CODING_AGENT_DIR"] != second.env["PI_CODING_AGENT_DIR"]
    document = json.loads((Path(second.env["PI_CODING_AGENT_DIR"]) / "models.json").read_text())
    mapping = next(iter(document["providers"].values()))["models"][0]["thinkingLevelMap"]
    assert mapping["xhigh"] == "xhigh"
    assert mapping["max"] is None and mapping["minimal"] is None


@pytest.mark.parametrize("preset", ["pi", "dsh"])
@pytest.mark.parametrize("model,adaptive", [("claude-opus-4-6", True), ("claude-sonnet-4-5", False)])
def test_anthropic_thinking_mode_comes_from_ravens_existing_catalogue(preset, model, adaptive, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured(preset, "anthropic", model)
    launch = prepare_launch(agent, ref, host)
    if preset == "pi":
        document = json.loads((Path(launch.env["PI_CODING_AGENT_DIR"]) / "models.json").read_text())
        entry = next(iter(document["providers"].values()))["models"][0]
    else:
        document = json.loads((Path(launch.env["DSH_HOME"]) / "cordis.patch.yml").read_text())
        entry = next(iter(document[0]["config"]["providers"].values()))["models"][0]
    assert bool(entry.get("compat", {}).get("forceAdaptiveThinking")) is adaptive


@pytest.mark.parametrize("preset", ["qwen_code", "hermes", "codebuddy", "openclaw"])
@pytest.mark.parametrize("reasoning", [False, True])
async def test_bound_probe_filters_generic_efforts_without_reviving_old_capabilities(
    preset, reasoning, tmp_path, monkeypatch
):
    from raven.acp_client.capabilities import (
        AcpEffortChoice,
        AcpModelChoice,
        CapabilitySnapshot,
        SnapshotStore,
        snapshot_fingerprint,
    )
    from raven.agent.subagent.probe import record_capabilities

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured(preset, model="gpt-5.5" if reasoning else "gpt-4.1")
    agent.raven_model = ref
    previous = CapabilitySnapshot(
        agent=agent.name,
        fingerprint=snapshot_fingerprint(agent),
        status="ready",
        detail="native",
        measured_at_ms=1,
        model_choices=(AcpModelChoice(value="native"),),
        model_menu_measured=True,
        effort_choices=(AcpEffortChoice(value="ultra", name="Ultra"),),
        effort_option="old_option",
    )
    SnapshotStore().record(previous)
    monkeypatch.setattr("raven.config.loader.load_config", lambda *a, **kw: host)

    async def verify(cfg, **kwargs):
        return CapabilitySnapshot(
            agent=cfg.name,
            fingerprint="private",
            status="ready",
            detail="Raven",
            measured_at_ms=2,
            model_menu_measured=False,
            effort_choices=tuple(
                AcpEffortChoice(value=value, name=value) for value in ("default", "low", "high", "ultra")
            ),
            effort_option="thought_level",
        )

    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", verify)
    measured = await record_capabilities(agent)
    assert [choice.value for choice in measured.effort_choices] == (["default", "low", "high"] if reasoning else [])
    assert measured.effort_option == ("thought_level" if reasoning else "")
    assert measured.model_choices == previous.model_choices
    assert SnapshotStore().load([agent])[agent.name].effort_choices == measured.effort_choices


def test_unreadable_reasoning_catalogue_refuses_model_export(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.providers.effort_levels.levels_for", lambda *a, **kw: None)
    agent, host, ref = configured()
    with pytest.raises(ModelReuseError, match="reasoning capabilities"):
        prepare_launch(agent, ref, host)


@pytest.mark.parametrize("destination", ["raven", "native", "rollback"])
async def test_late_bound_measurement_does_not_replace_a_newer_menu(destination, tmp_path, monkeypatch):
    import asyncio

    from raven.acp_client.capabilities import AcpEffortChoice, CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.agent.subagent.probe import record_capabilities

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("opencode", "responses", "gpt-5.5")
    host.providers.custom.models.append("gpt-4.1")
    agent.raven_model = ref
    newer = agent.model_copy(
        update={"raven_model": None if destination == "native" else RavenModelRef(provider="custom", model="gpt-4.1")}
    )
    original = CapabilitySnapshot(
        agent=agent.name,
        fingerprint=snapshot_fingerprint(agent),
        status="ready",
        detail="original",
        measured_at_ms=1,
        effort_choices=(AcpEffortChoice("high", "High"),),
        effort_option="effort",
        model_menu_measured=True,
    )
    store = SnapshotStore()
    store.record(original)
    started, release = asyncio.Event(), asyncio.Event()

    async def verify(cfg, **kwargs):
        old = "gpt-5.5" in kwargs.get("env", {}).get("OPENCODE_CONFIG_CONTENT", "")
        if old:
            started.set()
            await release.wait()
        return CapabilitySnapshot(
            agent=cfg.name,
            fingerprint=snapshot_fingerprint(cfg),
            status="attention" if not old and destination == "rollback" else "ready",
            detail="failed new model" if destination == "rollback" else "measured",
            measured_at_ms=10 if old else 20,
            effort_choices=(AcpEffortChoice("high" if old else "low", "Effort"),),
            effort_option="effort",
            model_menu_measured=True,
        )

    monkeypatch.setattr("raven.config.loader.load_config", lambda *a, **kw: host)
    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", verify)
    pending = asyncio.create_task(record_capabilities(agent))
    await started.wait()
    try:
        latest = await record_capabilities(newer)
        if destination == "rollback":
            store.restore(agent.name, original, only_if_stamp=latest.measured_at_ms)
        expected = store.load([agent], allow_stale=True)[agent.name].to_row()
    finally:
        release.set()
    obsolete = await pending
    assert not obsolete.usable
    assert store.load([agent], allow_stale=True)[agent.name].to_row() == expected


def test_grok_uses_the_same_model_identity_for_its_catalogue_and_sampling(tmp_path, monkeypatch):
    import tomllib

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("grok", model="gpt-5.5")
    launch = prepare_launch(agent, ref, host)
    document = tomllib.loads((Path(launch.env["GROK_HOME"]) / "config.toml").read_text())
    assert list(document["model"]) == [ref.model]
    entry = document["model"][ref.model]
    assert entry["model"] == document["models"]["default"] == ref.model
    assert [choice["value"] for choice in entry["reasoning_efforts"]] == list(launch.effort_levels)
    assert launch.models == (ref.model,)


async def test_bound_probe_drops_off_only_modes_even_when_duplicated_in_an_option(tmp_path, monkeypatch):
    from raven.acp_client.capabilities import AcpEffortChoice, AcpMode, CapabilitySnapshot
    from raven.agent.subagent.backends import agent_meta
    from raven.agent.subagent.probe import record_capabilities

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("pi")
    agent.raven_model = ref
    monkeypatch.setattr("raven.config.loader.load_config", lambda *a, **kw: host)

    async def verify(cfg, **kwargs):
        return CapabilitySnapshot(
            agent=cfg.name,
            fingerprint="private",
            status="ready",
            detail="",
            measured_at_ms=1,
            available_modes=(AcpMode(id="off", name="Off"),),
            effort_option="thought_level",
            effort_choices=(AcpEffortChoice(value="off", name="Off"),),
        )

    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", verify)
    snapshot = await record_capabilities(agent)
    assert not agent_meta(agent, snapshot=snapshot).effort_choices


@pytest.mark.parametrize("preset,program", [("pi", "pi"), ("dsh", "dsh"), ("codebuddy", "codebuddy")])
@pytest.mark.parametrize(
    "change",
    [
        "valid",
        "unrelated_shim",
        "missing_entry",
        "wrong_package",
        "unknown_version",
        "malformed_manifest",
        "upper_case_entry",
    ],
)
def test_windows_npm_shim_checks_its_actual_package(preset, program, change, tmp_path, monkeypatch):
    from raven.agent.subagent.backends.model_reuse import _MODEL_BUILDS

    package, version = _MODEL_BUILDS[preset]
    owner = tmp_path / "node_modules" / package
    owner.mkdir(parents=True)
    (owner / "package.json").write_text(
        json.dumps(
            {
                "name": package if change != "wrong_package" else "other",
                "version": version if change != "unknown_version" else "99.0.0",
                "bin": {program: "bin.js"},
            }
        )
    )
    if change != "missing_entry":
        (owner / "bin.js").write_text("synthetic runtime")
    if change == "malformed_manifest":
        (owner / "package.json").write_text("[]")
    shim = tmp_path / ((program.upper() + ".CMD") if change == "upper_case_entry" else (program + ".cmd"))
    reference = ("node_modules/" + package + "/bin.js").replace("/", "\\")
    shim.write_text('"%dp0%\\' + (reference if change != "unrelated_shim" else "other.js") + '"')
    shim.chmod(0o755)
    agent, host, _ = configured(preset)
    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", model_agent_version)
    monkeypatch.setattr("raven.agent.subagent.backends.env.resolve_program", lambda *a, **kw: [str(shim)])
    assert bool(model_choices(agent, host)) == (change in {"valid", "upper_case_entry"})


def test_model_listing_checks_build_once_and_normalizes_membership_linearly(monkeypatch):
    from raven.agent.subagent.backends import model_reuse

    agent, host, _ = configured("qwen_code")
    host.providers.custom.models = [f"unregistered-model-{i}" for i in range(100)]
    original = model_reuse.stored_model_id
    calls = []
    builds = []

    def stored(provider, model):
        calls.append(model)
        return original(provider, model)

    monkeypatch.setattr(model_reuse, "stored_model_id", stored)
    monkeypatch.setattr(model_reuse, "model_agent_version", lambda cfg: builds.append(cfg.name) or "0.30.5")
    assert model_choices(agent, host)
    assert len(builds) == 1
    assert len(calls) < 400


def test_claude_private_session_disables_external_settings_and_inherited_routes(tmp_path, monkeypatch):
    from raven.agent.subagent.backends.model_reuse import _CLAUDE_ROUTE_ENV, model_session_meta

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("claude_code", "anthropic", "claude-sonnet-4-5")
    launch = prepare_launch(agent, ref, host)
    assert all(launch.env[key] == value for key, value in _CLAUDE_ROUTE_ENV.items())
    assert model_session_meta("claude_code")["claudeCode"]["options"] == {
        "settingSources": [],
        "settings": {"apiKeyHelper": ""},
    }
    assert "synthetic-private-credential" not in json.dumps(model_session_meta("claude_code"))
    assert model_session_meta("qwen_code") == {}


def test_private_session_options_preserve_raw_sdk_message_reporting():
    from raven.acp_client.acp_dialects.claude_code import ClaudeCodeDialect
    from raven.agent.subagent.backends.model_reuse import model_session_meta

    base = ClaudeCodeDialect().session_open_meta()
    private = model_session_meta("claude_code", base)
    assert private["claudeCode"]["emitRawSDKMessages"] == base["claudeCode"]["emitRawSDKMessages"]
    assert private["claudeCode"]["options"]["settingSources"] == []
    assert "options" not in base["claudeCode"]
    assert model_session_meta(None, base) == base


@pytest.mark.parametrize("preset", ["minimax_code", "openclaw"])
def test_new_adapters_refuse_unverified_headers_before_listing(preset):
    agent, host, _ = configured(preset)
    host.providers.custom.extra_headers = {"X-Private": "synthetic-header"}
    assert model_choices(agent, host) == []


def test_openclaw_connections_keep_private_homes_for_workspace_binding_and_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("openclaw")
    first = prepare_launch(agent, ref, host, workspace=tmp_path / "a", binding={"RAVEN_PARENT_MODEL": "one"})
    other = prepare_launch(agent, ref, host, workspace=tmp_path / "b", binding={"RAVEN_PARENT_MODEL": "one"})
    rebound = prepare_launch(agent, ref, host, workspace=tmp_path / "a", binding={"RAVEN_PARENT_MODEL": "two"})
    host.providers.custom.api_key = "synthetic-rotated"
    rotated = prepare_launch(agent, ref, host, workspace=tmp_path / "a", binding={"RAVEN_PARENT_MODEL": "one"})
    assert len({x.env["OPENCLAW_STATE_DIR"] for x in (first, other, rebound, rotated)}) == 4


def test_openclaw_models_are_not_offered_on_an_unverified_host(monkeypatch):
    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse._OPENCLAW_HOST_SUPPORTED", False)
    agent, host, _ = configured("openclaw")
    assert "Linux or macOS" in unsupported_reason(agent)
    assert not model_choices(agent, host)


@pytest.mark.parametrize("change", ["pro_model", "api_version_path", "headers", "plain_remote_http", "other_provider"])
def test_antigravity_only_offers_the_verified_native_gemini_route(change):
    agent, host, ref = configured("antigravity", "gemini")
    if change == "pro_model":
        host.providers.gemini.models = ["gemini-2.5-flash"]
        host.agents.defaults.model = "gemini-2.5-flash"
    elif change == "api_version_path":
        host.providers.gemini.api_base += "/v1beta"
    elif change == "headers":
        host.providers.gemini.extra_headers = {"X-Routing": "unverified"}
    elif change == "plain_remote_http":
        host.providers.gemini.api_base = "http://192.0.2.1"
    else:
        host.providers.gemini.models = []
        host.agents.defaults.provider = "custom"
        host.agents.defaults.model = "gpt-4.1"
        host.providers.custom.api_base = "https://example.test/v1"
        host.providers.custom.api_key = "synthetic"
        host.providers.custom.models = ["gpt-4.1"]
    assert model_choices(agent, host) == []


def test_antigravity_default_gemini_origin_and_secret_free_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("antigravity", "gemini")
    host.providers.gemini.api_base = None
    launch = prepare_launch(agent, ref, host)
    assert launch.env["GOOGLE_GEMINI_BASE_URL"] == "https://generativelanguage.googleapis.com"
    assert launch.env["AGY_LLM_GATEWAY_MODELS"] == ref.model
    assert launch.env["AGY_ADC_AUTH"] == ""
    assert "synthetic-private-credential" not in launch.command
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert b"synthetic-private-credential" not in file.read_bytes()


def test_hermes_gateway_host_locks_follow_the_private_credential_generation(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "native-locks"))
    agent, host, ref = configured("hermes")
    first = prepare_launch(agent, ref, host)
    host.providers.custom.api_key = "synthetic-rotated"
    rotated = prepare_launch(agent, ref, host)
    for launch in (first, rotated):
        assert Path(launch.env["HERMES_GATEWAY_LOCK_DIR"]) == Path(launch.env["HERMES_HOME"]) / "gateway-locks"
    assert first.env["HERMES_GATEWAY_LOCK_DIR"] != rotated.env["HERMES_GATEWAY_LOCK_DIR"]
    assert not (tmp_path / "native-locks").exists()
    agent.env["HERMES_GATEWAY_LOCK_DIR"] = str(tmp_path / "native-locks")
    assert model_choices(agent, host) == []


@pytest.mark.parametrize("source_kind", ["native", "corrupt", "foreign", "mirror", "symlink", "oversized"])
def test_hermes_catalog_reuse_preserves_age_and_excludes_profile_state(source_kind, tmp_path, monkeypatch):
    import os

    from raven.agent.subagent.backends.model_reuse import _seed_hermes_catalog

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("hermes")
    first = prepare_launch(agent, ref, host)
    home = Path(first.env["HERMES_HOME"])
    source = home / "models_dev_cache.json"
    catalog = {"openai": {"models": {"gpt-4.1": {"id": "gpt-4.1", "limit": {"context": 1047576}}}}}
    source.write_text(json.dumps(catalog))
    os.utime(source, (1000, 1000))
    if source_kind == "native":
        probe = home / "link-probe"
        try:
            os.link(source, probe)
        except (OSError, NotImplementedError):
            pytest.skip("Hard links are unavailable on this filesystem")
        finally:
            probe.unlink(missing_ok=True)
    (home / "auth.json").write_text('{"token":"synthetic-native-state"}')
    if source_kind == "corrupt":
        source.write_text("not a catalogue")
    elif source_kind in {"foreign", "mirror"}:
        profile = home / "config.yaml"
        data = json.loads(profile.read_text())
        data.update(
            {"_config_version": 0} if source_kind == "foreign" else {"models_dev": {"url": "https://example.test"}}
        )
        profile.write_text(json.dumps(data))
    elif source_kind == "symlink":
        original = home / "catalog-original.json"
        source.rename(original)
        try:
            source.symlink_to(original)
        except (OSError, NotImplementedError):
            pytest.skip("Symbolic links are unavailable on this host")
    elif source_kind == "oversized":
        with source.open("w") as stream:
            stream.truncate(17 * 1024 * 1024)
    host.providers.custom.api_key = "synthetic-rotated"
    rotated = prepare_launch(agent, ref, host)
    target_home = Path(rotated.env["HERMES_HOME"])
    target = target_home / source.name
    _seed_hermes_catalog(target_home)
    assert not (target_home / "auth.json").exists()
    if source_kind == "native":
        assert target.read_bytes() == source.read_bytes()
        assert target.stat().st_mtime == source.stat().st_mtime == 1000
        target.unlink()
        target.write_text('{"provider":{"models":{}}}')
        prepare_launch(agent, ref, host)
        _seed_hermes_catalog(target_home)
        assert target.read_text() == '{"provider":{"models":{}}}'
        assert json.loads(source.read_text()) == catalog
    else:
        assert not target.exists()


@pytest.mark.parametrize("failure", [NotImplementedError, PermissionError])
def test_hermes_catalog_reuse_is_optional_on_unsupported_filesystems(failure, tmp_path, monkeypatch):
    from raven.agent.subagent.backends.model_reuse import _seed_hermes_catalog

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, ref = configured("hermes")
    first = prepare_launch(agent, ref, host)
    source = Path(first.env["HERMES_HOME"]) / "models_dev_cache.json"
    source.write_text('{"provider":{"models":{}}}')
    host.providers.custom.api_key = "synthetic-rotated"
    target = prepare_launch(agent, ref, host)

    def refused(*args, **kwargs):
        raise failure("Catalogue links are unavailable")

    monkeypatch.setattr("os.link", refused)
    _seed_hermes_catalog(Path(target.env["HERMES_HOME"]))
    assert not (Path(target.env["HERMES_HOME"]) / source.name).exists()


@pytest.fixture
def bound_probe(tmp_path, monkeypatch):
    agent, host, ref = configured()
    agent.enabled = True
    agent.raven_model = ref
    host.subagents.agents = [agent]
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.config.loader.load_config", lambda *a, **kw: host)
    return agent, host


@pytest.mark.parametrize("previous_status", [None, "stale", "attention"])
async def test_startup_verifies_the_bound_profile_and_filters_its_capabilities(
    bound_probe, monkeypatch, previous_status
):
    from raven.acp_client import capabilities as caps
    from raven.agent.subagent import probe

    agent, _ = bound_probe
    store = caps.SnapshotStore()
    if previous_status:
        store.record(
            caps.CapabilitySnapshot(
                agent=agent.name,
                fingerprint="old" if previous_status == "stale" else caps.snapshot_fingerprint(agent),
                status="attention" if previous_status == "attention" else "ready",
                detail="previous",
                measured_at_ms=1,
                model_choices=(caps.AcpModelChoice("native"),),
                effort_choices=(caps.AcpEffortChoice("ultra"),),
                effort_option="thought_level",
            )
        )
    seen = []

    async def verify(cfg, **kwargs):
        seen.append(kwargs)
        return caps.CapabilitySnapshot(
            agent=cfg.name,
            fingerprint=caps.snapshot_fingerprint(cfg),
            status="ready",
            detail="private",
            measured_at_ms=2,
            model_choices=(caps.AcpModelChoice("private"),),
            effort_choices=(caps.AcpEffortChoice("ultra"),),
            effort_option="thought_level",
            available_modes=(caps.AcpMode("ultra"),),
        )

    monkeypatch.setattr(caps, "verify_agent", verify)
    refreshed = []
    manager = SimpleNamespace(refresh_agents=lambda: refreshed.append(True))
    await probe._verify_missing_snapshots(manager, [SimpleNamespace(name=agent.name, config=agent)])
    private = json.loads(seen[0]["env"]["OPENCODE_CONFIG_CONTENT"])
    assert private["model"].endswith("/gpt-4.1")
    assert seen[0]["expected_models"] == (private["model"],)
    assert seen[0]["expected_version"] == "1.18.25"
    assert seen[0]["env"]["RAVEN_CONNECTOR_API_KEY"] == "synthetic-private-credential"
    stored = store.load([agent])[agent.name]
    assert stored.status == "ready"
    assert not stored.effort_choices and not stored.available_modes and not stored.effort_option
    assert [c.value for c in stored.model_choices] == (["native"] if previous_status else [])
    assert refreshed == [True]
    assert "synthetic-private-credential" not in repr(stored.to_row())


async def test_bound_startup_does_not_replace_a_newer_manual_measurement(bound_probe, monkeypatch):
    import asyncio

    from raven.acp_client import capabilities as caps
    from raven.agent.subagent import probe

    agent, _ = bound_probe
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def verify(cfg, **kwargs):
        first = not calls
        calls.append(kwargs)
        if first:
            started.set()
            await release.wait()
        return caps.CapabilitySnapshot(
            agent=cfg.name,
            fingerprint=caps.snapshot_fingerprint(cfg),
            status="ready",
            detail="boot" if first else "manual",
            measured_at_ms=30 if first else 20,
        )

    monkeypatch.setattr(caps, "verify_agent", verify)
    task = asyncio.create_task(
        probe._verify_missing_snapshots(SimpleNamespace(), [SimpleNamespace(name=agent.name, config=agent)])
    )
    await started.wait()
    try:
        await probe.record_capabilities(agent)
    finally:
        release.set()
        await task
    assert caps.SnapshotStore().load([agent])[agent.name].detail == "manual"
    assert all(call.get("expected_models") for call in calls)


@pytest.mark.parametrize("failure", ["key", "provider", "model"])
async def test_unavailable_binding_returns_and_records_a_failed_test(bound_probe, monkeypatch, failure):
    from unittest.mock import AsyncMock

    from raven.acp_client import capabilities as caps
    from raven.agent.subagent import probe
    from raven.agent.subagent.probe_state import TestStateStore
    from raven.rpc.methods import subagents

    agent, host = bound_probe
    if failure == "key":
        host.providers.custom.api_key = ""
    elif failure == "provider":
        agent.raven_model = RavenModelRef(provider="removed", model="gpt-4.1")
    else:
        host.providers.custom.models = []
        host.agents.defaults.model = "other"
    monkeypatch.setattr(subagents, "_find", lambda *a: agent)
    monkeypatch.setattr(subagents, "_read_the_shell_again", AsyncMock())
    monkeypatch.setattr(subagents, "_hot_apply", lambda *a: None)
    verify = AsyncMock(side_effect=AssertionError("An unavailable binding must not launch the native profile"))
    ping = AsyncMock(side_effect=AssertionError("An unavailable binding must not prompt"))
    monkeypatch.setattr(caps, "verify_agent", verify)
    monkeypatch.setattr(probe, "ping_agent", ping)
    result = await subagents.subagents_test({"name": agent.name, "source": "config"})
    assert result["ok"] is False and result["detail"]
    assert "synthetic-private-credential" not in result["detail"]
    assert TestStateStore().load([(agent, "config")])[f"config:{agent.name}"].ok is False
    verify.assert_not_called()
    ping.assert_not_called()


async def test_cancelling_bound_verification_records_no_test_verdict(bound_probe, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from raven.agent.subagent.backends.model_reuse import ModelLaunch
    from raven.agent.subagent.probe_state import TestStateStore
    from raven.rpc.methods import subagents

    agent, _ = bound_probe
    monkeypatch.setattr(subagents, "_find", lambda *a: agent)
    monkeypatch.setattr(subagents, "_read_the_shell_again", AsyncMock())
    monkeypatch.setattr(ModelLaunch, "warm_catalog", AsyncMock(side_effect=asyncio.CancelledError))
    result = await subagents.subagents_test({"name": agent.name, "source": "config"})
    assert result["cancelled"] is True
    assert f"config:{agent.name}" not in TestStateStore().load([(agent, "config")])


@pytest.mark.parametrize("modes", [False, True])
@pytest.mark.parametrize("reasoning", [False, True])
async def test_failed_binding_keeps_native_models_without_inheriting_efforts(
    bound_probe, monkeypatch, modes, reasoning
):
    from raven.acp_client import capabilities as caps
    from raven.agent.subagent import probe
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods.subagents import _apply_the_effort

    agent, host = bound_probe
    if reasoning:
        host.providers.custom.models = ["gpt-5.5"]
        host.agents.defaults.model = "gpt-5.5"
        agent.raven_model = RavenModelRef(provider="custom", model="gpt-5.5")
    native = caps.CapabilitySnapshot(
        agent=agent.name,
        fingerprint="native",
        status="ready",
        detail="native",
        measured_at_ms=1,
        model_choices=(caps.AcpModelChoice("native"),),
        effort_choices=(caps.AcpEffortChoice("ultra"),) if not modes else (),
        effort_option="thought_level" if not modes else "",
        available_modes=(caps.AcpMode("ultra"),) if modes else (),
    )
    caps.SnapshotStore().record(native)

    async def verify(cfg, **kwargs):
        return caps.CapabilitySnapshot(
            agent=cfg.name, fingerprint="private", status="attention", detail="handshake failed", measured_at_ms=2
        )

    monkeypatch.setattr(caps, "verify_agent", verify)
    measured = await probe.record_capabilities(agent)
    stored = caps.SnapshotStore().load([agent])[agent.name]
    assert measured.to_row() == stored.to_row()
    assert stored.model_choices == native.model_choices
    assert not stored.effort_choices and not stored.available_modes and not stored.effort_option
    assert not stored.effort_measured and probe.capabilities_wanted(agent)
    with pytest.raises(ConfigValidationError):
        await _apply_the_effort({"effort": "ultra"}, agent.model_dump(by_alias=True), agent.name, None)

    async def recovered(cfg, **kwargs):
        return caps.CapabilitySnapshot(
            agent=cfg.name,
            fingerprint="private",
            status="ready",
            detail="recovered",
            measured_at_ms=3,
            effort_choices=(caps.AcpEffortChoice("high"),),
            effort_option="thought_level",
            available_modes=(caps.AcpMode("high"),),
        )

    monkeypatch.setattr(caps, "verify_agent", recovered)
    restored = await probe.record_capabilities(agent)
    assert restored.effort_measured
    assert [c.value for c in restored.effort_choices] == (["high"] if reasoning else [])
    assert [m.id for m in restored.available_modes] == (["high"] if reasoning else [])


@pytest.mark.parametrize("provider", ["my-relay", "my_relay"])
def test_default_only_custom_provider_uses_the_same_identity_as_launch(provider, tmp_path, monkeypatch):
    from raven.providers.wire import stored_model_id

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, host, _ = configured()
    data = host.model_dump(by_alias=True)
    data["providers"][provider] = data["providers"].pop("custom")
    data["providers"][provider]["models"] = []
    data["agents"]["defaults"]["provider"] = provider
    host = Config.model_validate(data)
    choices = model_choices(agent, host)
    assert [(row["provider"], row["model"]) for row in choices] == [(provider, stored_model_id(provider, "gpt-4.1"))]
    assert (
        prepare_launch(agent, RavenModelRef(provider=provider, model=choices[0]["model"]), host).wire_model == "gpt-4.1"
    )


@pytest.mark.parametrize("session_model", [None, ""])
async def test_empty_model_override_retains_the_private_binding(bound_probe, session_model):
    from raven.acp_client.acp_agent import AcpAgentBackend

    agent, _ = bound_probe
    agent.model = ""
    agent = ThirdPartyAcpSubagentConfig.model_validate(agent.model_dump(by_alias=True))
    backend = AcpAgentBackend(
        name=agent.name, command=agent.command, preset=agent.preset, raven_model=agent.raven_model
    )
    binding = {}
    launch = await backend._model_launch(session_model, binding)
    assert launch is not None
    assert launch.env["RAVEN_CONNECTOR_API_KEY"] == "synthetic-private-credential"
    assert binding["RAVEN_CONNECTOR_MODEL_BINDING"] == launch.identity


@pytest.mark.parametrize("preset", sorted(_PROTOCOLS))
async def test_all_bound_presets_use_private_launch_for_startup(preset, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from raven.acp_client import capabilities as caps
    from raven.agent.subagent import probe
    from raven.agent.subagent.backends.model_reuse import ModelLaunch

    protocol = {"claude_code": "anthropic", "codex": "responses", "antigravity": "gemini"}.get(preset, "chat")
    agent, host, ref = configured(preset, protocol, "claude-sonnet-4-5" if preset == "claude_code" else "gpt-4.1")
    agent.enabled = True
    agent.raven_model = ref
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.config.loader.load_config", lambda *a, **kw: host)
    monkeypatch.setattr(ModelLaunch, "warm_catalog", AsyncMock())
    verified = []

    async def verify(cfg, **kwargs):
        verified.append(kwargs)
        return caps.CapabilitySnapshot(
            agent=cfg.name, fingerprint="private", status="ready", detail="verified", measured_at_ms=2
        )

    monkeypatch.setattr(caps, "verify_agent", verify)
    await probe._verify_missing_snapshots(SimpleNamespace(), [SimpleNamespace(name=agent.name, config=agent)])
    assert len(verified) == 1
    expected = prepare_launch(agent, ref, host)
    assert verified[0]["expected_models"] == expected.models
    assert verified[0]["expected_version"] == expected.agent_version
    assert verified[0]["env"]["RAVEN_CONNECTOR_API_KEY"] == "synthetic-private-credential"
    assert caps.SnapshotStore().load([agent])[agent.name].status == "ready"


@pytest.mark.parametrize("modes", [False, True])
async def test_startup_rechecks_legacy_bound_snapshots_without_invalidating_native_ones(
    bound_probe, monkeypatch, modes
):
    from unittest.mock import AsyncMock

    from raven.acp_client import capabilities as caps
    from raven.agent.subagent import probe
    from raven.agent.subagent.backends import agent_meta
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods.subagents import _apply_the_effort

    agent, _ = bound_probe
    native = agent.model_copy(update={"raven_model": None})
    assert caps.snapshot_fingerprint(native) == "662e24417b04e344"
    store = caps.SnapshotStore()
    store.record(
        caps.CapabilitySnapshot(
            agent=agent.name,
            fingerprint="38659c52dd38735c",
            status="ready",
            detail="legacy native verification",
            measured_at_ms=1,
            model_choices=(caps.AcpModelChoice("native"),),
            effort_choices=(caps.AcpEffortChoice("ultra"),) if not modes else (),
            effort_option="thought_level" if not modes else "",
            available_modes=(caps.AcpMode("ultra"),) if modes else (),
        )
    )
    legacy = store.load([agent], allow_stale=True)[agent.name]
    assert legacy.stale
    meta = agent_meta(agent, snapshot=legacy)
    assert meta.model_choices == legacy.model_choices
    assert not meta.effort_choices
    if modes:
        assert not meta.modes
    assert agent_meta(native, snapshot=legacy).effort_choices
    with pytest.raises(ConfigValidationError):
        await _apply_the_effort({"effort": "ultra"}, agent.model_dump(by_alias=True), agent.name, None)
    verify = AsyncMock(
        return_value=caps.CapabilitySnapshot(
            agent=agent.name,
            fingerprint=caps.snapshot_fingerprint(agent),
            status="ready",
            detail="private verification",
            measured_at_ms=2,
        )
    )
    monkeypatch.setattr(caps, "verify_agent", verify)
    await probe._verify_missing_snapshots(SimpleNamespace(), [SimpleNamespace(name=agent.name, config=agent)])
    assert verify.await_args.kwargs["env"]["RAVEN_CONNECTOR_API_KEY"] == "synthetic-private-credential"
    assert store.load([agent])[agent.name].detail == "private verification"


@pytest.mark.parametrize("change_binding", [False, True])
async def test_transient_binding_failure_preserves_only_the_same_launch_transport(
    bound_probe, monkeypatch, change_binding
):
    from raven.acp_client import capabilities as caps
    from raven.agent.subagent import probe
    from raven.agent.subagent.backends import agent_meta

    agent, host = bound_probe

    async def ready(cfg, **kwargs):
        return caps.CapabilitySnapshot(
            agent=cfg.name,
            fingerprint="private",
            status="ready",
            detail="ready",
            measured_at_ms=1,
            can_load=True,
            mcp_http=True,
            available_modes=(caps.AcpMode("plan"),),
        )

    monkeypatch.setattr(caps, "verify_agent", ready)
    await probe.record_capabilities(agent)
    if change_binding:
        host.providers.custom.models.append("gpt-5.5")
        agent = agent.model_copy(update={"raven_model": RavenModelRef(provider="custom", model="gpt-5.5")})

    async def failed(cfg, **kwargs):
        return caps.CapabilitySnapshot(
            agent=cfg.name, fingerprint="private", status="attention", detail="temporary failure", measured_at_ms=2
        )

    monkeypatch.setattr(caps, "verify_agent", failed)
    snapshot = await probe.record_capabilities(agent)
    assert snapshot.can_load is not change_binding
    assert snapshot.mcp_http is not change_binding
    assert agent_meta(agent, snapshot=snapshot).stateful is not change_binding
    assert [m.id for m in snapshot.available_modes] == ([] if change_binding else ["plan"])
    assert not snapshot.effort_choices and not snapshot.effort_measured


@pytest.mark.parametrize("first_timeout", [False, True])
async def test_standalone_version_survives_binding_changes_and_retries(tmp_path, monkeypatch, first_timeout):
    from raven.acp_client import capabilities as caps
    from raven.agent.subagent import probe

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven"))
    executable = tmp_path / ("opencode.exe" if os.name == "nt" else "opencode")
    executable.write_text("standalone fixture")
    executable.chmod(0o755)
    agent, host, ref = configured()
    agent.env = {"PATH": str(tmp_path)}
    host.providers.custom.models.append("gpt-5.5")
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)
    monkeypatch.setattr("raven.agent.subagent.backends.model_reuse.model_agent_version", model_agent_version)
    store = caps.SnapshotStore()
    store.record(
        caps.CapabilitySnapshot(
            agent.name,
            caps.snapshot_fingerprint(agent),
            "ready",
            "native",
            1,
            agent_version="1.18.25",
            can_load=True,
            effort_choices=(caps.AcpEffortChoice("high"),),
        )
    )
    calls = []

    async def verify(cfg, **kwargs):
        calls.append(kwargs["expected_models"])
        if first_timeout and len(calls) == 1:
            return caps.CapabilitySnapshot(cfg.name, "private", "attention", "timeout", 2)
        return caps.CapabilitySnapshot(cfg.name, "private", "ready", "verified", 3, agent_version="1.18.25")

    monkeypatch.setattr(caps, "verify_agent", verify)
    agent.raven_model = ref
    first = await probe.record_capabilities(agent)
    assert first.usable is not first_timeout
    assert not first.can_load and not first.effort_choices
    if first_timeout:
        assert (await probe.record_capabilities(agent)).usable
    agent.raven_model = RavenModelRef(provider="custom", model="gpt-5.5")
    assert not store.load([agent])
    assert (await probe.record_capabilities(agent)).usable
    assert calls[-1][0].endswith("/gpt-5.5")
    executable.write_text("a different standalone build")
    assert not model_agent_version(agent)
    assert not (await probe.record_capabilities(agent)).usable
    assert not model_agent_version(agent)


@pytest.mark.parametrize("failure", ["decode", "permission"])
async def test_unreadable_private_profile_records_a_safe_test_failure(tmp_path, monkeypatch, failure):
    from unittest.mock import AsyncMock

    from raven.agent.subagent.probe_state import TestStateStore
    from raven.rpc.methods import subagents

    agent, host, ref = configured("pi")
    agent.raven_model = ref
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)
    monkeypatch.setattr(subagents, "_find", lambda *a: agent)
    monkeypatch.setattr(subagents, "_read_the_shell_again", AsyncMock())
    launch = prepare_launch(agent, ref, host)
    path = Path(launch.env["PI_CODING_AGENT_DIR"]) / "models.json"
    if failure == "decode":
        path.write_bytes(b"private-data\xff")
    else:
        read = Path.read_text

        def denied(self, *args, **kwargs):
            if self == path:
                raise PermissionError("private-data")
            return read(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", denied)
    verify = AsyncMock(side_effect=AssertionError("An unreadable profile must not launch an agent"))
    monkeypatch.setattr("raven.acp_client.capabilities.verify_agent", verify)
    result = await subagents.subagents_test({"name": agent.name})
    assert not result["ok"] and "profile" in result["detail"]
    assert "private-data" not in result["detail"] and str(tmp_path) not in result["detail"]
    assert not TestStateStore().load([(agent, "config")])[f"config:{agent.name}"].ok
    verify.assert_not_called()


def test_private_profiles_are_isolated_by_preset_even_with_the_same_name(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    pi, host, ref = configured("pi")
    buddy, _, _ = configured("codebuddy")
    buddy.name = pi.name
    first = Path(prepare_launch(pi, ref, host).env["PI_CODING_AGENT_DIR"])
    before = (first / "models.json").read_bytes()
    second = Path(prepare_launch(buddy, ref, host).env["CODEBUDDY_CONFIG_DIR"])
    assert first != second
    assert (first / "models.json").read_bytes() == before


def test_invalid_extra_provider_reports_safe_launch_error(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, _, _ = configured("codex", "responses")
    config = Config.model_validate({"providers": {"previous": {"apiKey": {"broken": "sensitive-key"}}}})
    ref = RavenModelRef(provider="previous", model="previous/gpt-4.1")
    agent.raven_model = ref
    with pytest.raises(ModelReuseError, match="configuration is invalid") as caught:
        prepare_launch(agent, ref, config)
    assert "sensitive-key" not in str(caught.value)
    assert model_unavailable_reason(agent, config) == str(caught.value)


@pytest.mark.parametrize(
    "protocol,pattern,blocked",
    [
        ("chat", "OPENAI/gpt-4.1", True),
        ("chat", "gpt-4.1", True),
        ("chat", "unrelated/gpt-4.1", False),
        ("responses", "custom/gpt-4.1", True),
        ("responses", "openai/gpt-4.1", False),
    ],
)
def test_model_overrides_follow_the_runtime_route_in_both_transports(protocol, pattern, blocked, tmp_path, monkeypatch):
    from raven.providers.gateway_routes import RouteBinding, resolve_binding
    from raven.utils.model_gateway import Refusal

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, config, ref = configured(protocol=protocol)
    config.agents.defaults.model_overrides = {pattern: {"temperature": 0.3}}
    route = resolve_binding(config, ref)
    if blocked:
        assert route is Refusal.UNSUPPORTED_CAPABILITY
        assert not model_choices(agent, config)
        with pytest.raises(ModelReuseError, match="overrides"):
            prepare_launch(agent, ref, config)
    else:
        assert isinstance(route, RouteBinding)
        assert model_choices(agent, config)
        assert prepare_launch(agent, ref, config).wire_model == route.wire_model == "gpt-4.1"


@pytest.mark.parametrize("levels", [(), ("low",)])
async def test_native_session_relearns_models_without_replacing_private_effort_modes(tmp_path, monkeypatch, levels):
    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.acp_client.capabilities import AcpMode, CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods.subagents import _apply_the_effort

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    agent, _, ref = configured("pi")
    agent.raven_model = ref
    snapshot = CapabilitySnapshot(
        agent.name,
        snapshot_fingerprint(agent),
        "ready",
        "private",
        1,
        available_modes=tuple(AcpMode(level) for level in levels),
    )
    store = SnapshotStore()
    store.record(snapshot)
    backend = AcpAgentBackend(
        name=agent.name, command=agent.command, preset=agent.preset, snapshot=snapshot, raven_model=ref
    )
    native = menu("native", "native")
    native["modes"] = {"availableModes": [{"id": "low"}, {"id": "high"}]}
    backend._relearn_menus(native, client=SimpleNamespace())
    updated = store.load([agent])[agent.name]
    assert [m.value for m in updated.model_choices] == ["native"]
    assert updated.available_modes == snapshot.available_modes
    with pytest.raises(ConfigValidationError, match="no reasoning effort"):
        await _apply_the_effort({"effort": "high"}, agent.model_dump(by_alias=True), agent.name, None)


@pytest.mark.parametrize("provider, model", [("custom", "moonshotai.kimi-k2.5"), ("openrouter", "qwen/qwen3")])
def test_direct_launch_refuses_vendor_parameters_it_cannot_reproduce(provider, model, tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    row, config, _ = configured()
    section = config.providers.get(provider)
    section.models = [model]
    section.protocol = "chat"
    section.api_key = "synthetic-provider-key"
    ref = RavenModelRef(provider=provider, model=model)
    with pytest.raises(ModelReuseError, match="request overrides"):
        prepare_launch(row, ref, config)
