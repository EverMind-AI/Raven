"""Verify stored OpenCode rows use only approved Host routes and stable device-specific selections."""

import json
import os
import secrets
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from raven.acp_client.capabilities import snapshot_fingerprint
from raven.acp_client.pool import AcpConnectionPool
from raven.agent.subagent.backends import build_third_party_backend
from raven.agent.subagent.backends.gateway_host import gateway_menu, refresh_gateway_menu, validate_gateway
from raven.agent.subagent.backends.model_reuse import ModelReuseError, prepare_launch
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.agent.subagent.probe import _probe_acp, measure_capabilities
from raven.config.schema import Config, RavenModelRef
from raven.ops import remote_path
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from raven.rpc.models import SubagentGatewayChoice, SubagentGatewayStatus
from raven.utils.model_gateway import ConfigApply, ContractError, Device, RoutePlan

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="OpenCode gateway uses a POSIX private home")


def _host(tmp_path, monkeypatch, machine=None):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("SYNTHETIC_LAB", secrets.token_hex(32))
    device = Device("authority", "installation", machine or "local")
    plan = RoutePlan(
        device,
        4,
        "opencode",
        "1.18.25",
        "gateway",
        "custom",
        "custom/demo",
        "demo",
        "demo",
        "chat",
        "chat",
        "https://models.invalid/v1",
        ("chat", "models"),
        ("streaming", "tools"),
        65536,
        4096,
    )
    row = {
        **third_party_subagent_preset("opencode"),
        "ravenModelTransport": "gateway",
        "machine": machine,
        "ravenModel": {"provider": "custom", "model": "custom/demo"},
    }
    host = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "apiKeyEnv": "SYNTHETIC_LAB",
                    "apiBase": plan.endpoint,
                    "protocol": "chat",
                    "models": ["demo"],
                }
            },
            "subagents": {"agents": [row]},
        }
    )
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)
    root = tmp_path / "model-gateway"
    keys = GatewayKeys(root / "keys.sqlite3", authority_id=device.authority_id)
    keys.add(ProviderKeyPolicy("test-key", "custom", "owner", (device,), ("custom/demo",)))
    entry = {"catalogue": ConfigApply(device, 4, (plan,)).to_wire(), "executable": sys.executable}
    (root / "host.json").write_text(json.dumps({"subject": "owner", "devices": [entry]}))
    return host, host.subagents.agents[0], keys, plan


def test_local_gateway_probe_uses_private_executable_without_claiming_native_installation(tmp_path, monkeypatch):
    from raven.rpc.methods.subagents import _as_configs

    monkeypatch.setenv("HOME", str(tmp_path))
    host, row, keys, _ = _host(tmp_path, monkeypatch)
    preset = _as_configs([third_party_subagent_preset("opencode")])[0]
    before = keys.audit()
    assert gateway_menu(preset, host)["gateway_choices"]
    for cfg, source in [(preset, "preset"), (row, "config")]:
        result = _probe_acp(cfg, source=source, path=str(tmp_path))
        assert result.status == "attention"
        assert result.target == sys.executable
    assert _probe_acp(preset, source="config", path=str(tmp_path)).status == "missing"
    assert keys.audit() == before
    keys.disable("test-key")
    assert _probe_acp(preset, source="preset", path=str(tmp_path)).status == "missing"


def test_gateway_status_only_reports_selected_model_and_key_version(tmp_path, monkeypatch):
    from raven.utils.model_gateway import UsageBatch, UsageEvent

    host, row, keys, plan = _host(tmp_path, monkeypatch)
    device = plan.device
    keys.add(ProviderKeyPolicy("other", "openai", "owner", (device,), ("openai/gpt-4.1",)))
    keys.mark_provider_disabled("other")
    status = gateway_menu(row, host)["gateway_status"]
    assert status["key_id"] == "test-key"
    assert not status["provider_disabled"] and not status["issuance_stopped"]
    other = row.model_copy(update={"raven_model": RavenModelRef(provider="openai", model="openai/gpt-4.1")})
    disabled = gateway_menu(other, host)["gateway_status"]
    assert disabled["key_id"] == "other" and disabled["provider_disabled"] and disabled["issuance_stopped"]

    grant = keys.issue(
        plan,
        config=host,
        subject="owner",
        device=device,
        dispatch_id="dispatch",
        grant_id="grant",
        task="agent",
        workspace="/work",
    ).grant
    keys.request_revoke(grant.target)
    event = UsageEvent(
        device,
        1,
        "dispatch",
        "request",
        1,
        plan.revision,
        plan.provider,
        plan.wire_model,
        "failed",
        None,
        upstream_unreachable=True,
    )
    keys.ingest(keys.usage_pull(device), UsageBatch((event,)))
    active = gateway_menu(row, host)["gateway_status"]
    assert (active["upstream"], active["revocation"]) == ("unreachable", "pending")
    for cfg in [other, row.model_copy(update={"raven_model": None, "raven_model_transport": None})]:
        unrelated = gateway_menu(cfg, host)["gateway_status"]
        assert unrelated["last_sync_ms"] == active["last_sync_ms"]
        assert (unrelated["upstream"], unrelated["revocation"]) == ("unknown", "none")
    keys.rotate("test-key")
    rotated = gateway_menu(row, host)["gateway_status"]
    assert (rotated["key_version"], rotated["upstream"], rotated["revocation"]) == (2, "unknown", "none")
    assert keys.gateway_status(device)["revocation"] == "pending"


async def test_local_draft_and_measurement_never_issue_or_fall_back(tmp_path, monkeypatch):
    host, row, keys, plan = _host(tmp_path, monkeypatch)
    menu = gateway_menu(row, host)
    choice = SubagentGatewayChoice.model_validate(menu["gateway_choices"][0])
    status = SubagentGatewayStatus.model_validate(menu["gateway_status"])
    assert status.key_id == choice.key_id == "test-key"
    assert validate_gateway(row, row.raven_model, host, binding_id=choice.binding_id) == plan
    assert os.environ["SYNTHETIC_LAB"] not in json.dumps(menu)
    assert (await measure_capabilities(row)).usable
    assert snapshot_fingerprint(row) != snapshot_fingerprint(row.model_copy(update={"raven_model_transport": "direct"}))
    with pytest.raises(ModelReuseError):
        prepare_launch(row, row.raven_model, host)
    pool = AcpConnectionPool()
    try:
        backend = build_third_party_backend(row, pool=pool)
        first, other = {}, {}
        launch, _ = await backend._model_options(None, first, tmp_path, str(tmp_path))
        assert launch.env == {}
        assert len(keys.audit()) == 1
        keys.rotate("test-key")
        with pytest.raises(ContractError, match="stale_revision"):
            validate_gateway(row, row.raven_model, host, binding_id=choice.binding_id)
        await backend._model_options(None, other, tmp_path, str(tmp_path))
        assert first != other and len(pool.model_gateways) == 1
        keys.disable("test-key")
        with pytest.raises(ContractError):
            await backend._model_options(None, {}, tmp_path, str(tmp_path))
        assert not gateway_menu(row, host)["gateway_choices"]
    finally:
        await pool.close_all()


async def test_remote_menu_requires_same_installation_and_invalidates_failed_sync(tmp_path, monkeypatch):
    host, row, keys, plan = _host(tmp_path, monkeypatch, "lab")
    pool = Mock(apply_model_config=AsyncMock(), require_managed_gateway=AsyncMock(), live=lambda: ["lab"])
    monkeypatch.setattr(remote_path, "gateway_nodes", lambda: pool)
    assert not gateway_menu(row, host)["gateway_choices"]
    menu = await refresh_gateway_menu(row, host)
    (choice,) = menu["gateway_choices"]
    assert validate_gateway(row, row.raven_model, host, binding_id=choice["binding_id"]) == plan
    assert len(keys.audit()) == 1
    pool.require_managed_gateway.side_effect = remote_path.NodeCallError("offline")
    refused = await refresh_gateway_menu(row, host)
    assert refused["gateway_status"]["connection"] == "disconnected"
    assert refused["gateway_status"]["upstream"] == "unknown"
    with pytest.raises(ContractError, match="stale_revision"):
        validate_gateway(row, row.raven_model, host, binding_id=choice["binding_id"])
    assert not gateway_menu(row, host)["gateway_choices"]
    assert len(keys.audit()) == 1


async def test_network_loss_is_reported_separately_from_the_host_link(tmp_path, monkeypatch):
    from raven.providers.model_gateway.credentials import CredentialStore
    from raven.providers.model_gateway.transport import ChatTransport, UpstreamError
    from raven.utils.model_gateway import UsageBatch

    host, _, keys, plan = _host(tmp_path, monkeypatch, "lab")
    device = plan.device
    delivery = keys.issue(
        plan,
        config=host,
        subject="owner",
        device=device,
        dispatch_id="dispatch",
        grant_id="grant",
        task="agent",
        workspace="/work",
    )
    store = CredentialStore(device)
    store.install(delivery)
    monkeypatch.setattr("raven.providers.model_gateway.transport.approve_endpoint", AsyncMock(side_effect=OSError))
    transport = ChatTransport(
        store.credential,
        observe=store.observe,
        observe_unreachable=lambda *args: store.observe(*args, upstream_unreachable=True),
    )
    try:
        attempt = await transport(delivery.grant, {"model": "demo"})
        with pytest.raises(UpstreamError, match="upstream_unavailable"):
            await anext(attempt.chunks)
        keys.ingest(keys.usage_pull(device), UsageBatch(store.usage))
        assert keys.gateway_status(device)["upstream"] == "unreachable"
    finally:
        store.close()
        await transport.close()


async def test_remote_probe_rechecks_key_policy_without_another_connection(tmp_path, monkeypatch):
    from raven.acp_client import remote
    from raven.agent.subagent.probe import record_capabilities

    host, row, keys, plan = _host(tmp_path, monkeypatch, "lab")
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: tmp_path / "config.json")
    pool = Mock(apply_model_config=AsyncMock(), require_managed_gateway=AsyncMock(), live=lambda: ["lab"])
    monkeypatch.setattr(remote_path, "gateway_nodes", lambda: pool)
    monkeypatch.setattr(remote_path, "nodes", lambda: None)
    monkeypatch.setattr(remote, "machine", lambda mid: remote.Machine(mid, mid, {}))
    await record_capabilities(row)
    assert _probe_acp(row, source="config", path="").status == "ready"
    keys.pause_device(plan.device)
    assert _probe_acp(row, source="config", path="").status == "attention"
    keys.resume_device(plan.device)
    assert _probe_acp(row, source="config", path="").status == "ready"
    keys.disable("test-key")
    assert _probe_acp(row, source="config", path="").status == "attention"
    assert not gateway_menu(row, host)["gateway_choices"]
    pool.apply_model_config.assert_awaited_once()


@pytest.mark.parametrize("clear", [False, True])
async def test_switch_to_gateway_drops_previous_models_effort(tmp_path, monkeypatch, clear):
    from raven.rpc.methods import subagents

    host, row, keys, _ = _host(tmp_path, monkeypatch)
    native = row.model_copy(
        update={"enabled": False, "raven_model": None, "raven_model_transport": None, "effort": "high"}
    )
    host.subagents.agents = [native]
    path = tmp_path / "config.json"
    path.write_text(host.model_dump_json(by_alias=True))
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: path)
    monkeypatch.setattr("raven.config.loader.load_config", lambda *args: host)
    monkeypatch.setattr(subagents, "get_config_path", lambda: path)
    monkeypatch.setattr(subagents, "_ensure_mirasim_roster", AsyncMock())
    (choice,) = gateway_menu(native, host)["gateway_choices"]
    params = {
        "name": native.name,
        "raven_model": row.raven_model.model_dump(),
        "raven_model_transport": "gateway",
        "gateway_binding_id": choice["binding_id"],
    }
    before = path.read_bytes()
    with pytest.raises(subagents.ConfigValidationError):
        await subagents.subagents_update({**params, "effort": "high"})
    assert path.read_bytes() == before
    await subagents.subagents_update({**params, "clear_effort": clear})
    (saved,) = Config.model_validate_json(path.read_text()).subagents.agents
    assert saved.raven_model_transport == "gateway" and saved.effort is None
    assert saved.raven_model == row.raven_model and len(keys.audit()) == 1
