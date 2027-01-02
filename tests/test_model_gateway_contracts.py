"""Executable examples for the inactive gateway wire and its credential boundary."""

import json
import pickle
import secrets
import subprocess
import sys
from dataclasses import FrozenInstanceError, asdict, replace

import pytest
from pydantic import ValidationError

from raven.config.schema import ThirdPartyAcpSubagentConfig
from raven.node import protocol
from raven.node.model_gateway import (
    ConfigApplied,
    ConfigApply,
    ContractError,
    Device,
    DispatchStatus,
    Grant,
    GrantInstall,
    GrantReceipt,
    GrantTarget,
    LocalToken,
    Refusal,
    RoutePlan,
    UsageAck,
    UsageBatch,
    UsageEvent,
    UsagePull,
    public_params,
)

DEVICE = Device("host-demo", "install-demo", "lab")
OTHER = replace(DEVICE, installation_id="reinstalled")
REF = {"provider": "custom", "model": "custom/demo-text-1"}
ROW = {"name": "OpenCode", "command": "opencode acp", "ravenModel": REF}


@pytest.fixture
def plan():
    return {
        "device": DEVICE.to_wire(),
        "revision": 42,
        "preset": "opencode",
        "build": "1.18.25",
        "transport": "gateway",
        "provider": "custom",
        "stored_model": "custom/demo-text-1",
        "wire_model": "demo-text-1",
        "client_model": "demo-text-1",
        "agent_protocol": "chat",
        "upstream_protocol": "chat",
        "endpoint": "https://models.example.test/v1",
        "operations": ["chat", "models"],
        "capabilities": ["tools"],
        "context_window_tokens": 32768,
        "max_output_tokens": 4096,
    }


@pytest.fixture
def grant(plan):
    return {
        "plan": plan,
        "dispatch_id": "dispatch-demo-01",
        "task": "task-demo-01",
        "grant_id": "grant-demo-01",
        "key_id": "custom-lab",
        "key_version": 3,
    }


@pytest.fixture
def event():
    return {
        "device": DEVICE.to_wire(),
        "seq": 1,
        "dispatch_id": "dispatch-demo-01",
        "request_id": "request-demo-01",
        "attempt": 1,
        "revision": 42,
        "provider": "custom",
        "wire_model": "demo-text-1",
        "status": "completed",
        "usage": {"input_tokens": 10, "output_tokens": 4},
    }


def test_node_contracts_need_only_the_standard_library():
    subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            "import sys, raven.node.model_gateway; assert 'raven.providers' not in sys.modules",
        ],
        check=True,
    )
    assert protocol.PROTOCOL == 6
    assert protocol.MODEL_GATEWAY_PROTOCOL == 7
    assert protocol.MODEL_GATEWAY_CAPABILITY == "modelGatewayV1"


@pytest.mark.skipif(sys.platform == "win32", reason="Raven node needs a POSIX daemon")
async def test_current_node_neither_advertises_nor_dispatches_gateway_methods():
    from raven.node import bundle, server

    hello = await server.handle({"jsonrpc": "2.0", "id": 1, "method": protocol.HELLO, "params": {"protocol": 6}})
    assert hello["result"]["digest"] == bundle.digest()
    assert protocol.MODEL_GATEWAY_CAPABILITY not in json.dumps(hello)
    for method in (
        protocol.MODEL_CONFIG_APPLY,
        protocol.MODEL_GRANT_INSTALL,
        protocol.MODEL_GRANT_REVOKE,
        protocol.DISPATCH_STATUS,
        protocol.USAGE_PULL,
        protocol.USAGE_ACK,
    ):
        reply = await server.handle({"jsonrpc": "2.0", "id": 2, "method": method, "params": {}})
        assert reply["error"]["code"] == -32601


def test_legacy_direct_and_explicit_direct():
    legacy = ThirdPartyAcpSubagentConfig.model_validate(ROW)
    assert "ravenModelTransport" not in legacy.model_dump(by_alias=True)
    explicit = ThirdPartyAcpSubagentConfig.model_validate({**ROW, "raven_model_transport": "direct"})
    assert explicit.raven_model == legacy.raven_model
    assert explicit.model_dump(by_alias=True)["ravenModelTransport"] == "direct"


@pytest.mark.parametrize(
    "change",
    [
        {"machine": "lab"},
        {"machine": "lab", "ravenModelTransport": "direct"},
        {"machine": "lab", "ravenModelTransport": "gateway", "lendKeys": ["custom"]},
        {"ravenModelTransport": "gateway", "model": "native"},
        {"raven_model_transport": "gateway", "ravenModel": None},
        {"ravenModelTransport": "direct", "raven_model_transport": "gateway"},
        {"ravenModelTransport": "auto"},
        {"ravenModelTransport": "direct", "model": "native"},
        {"ravenModelTransport": "direct", "ravenModel": None},
        {"ravenModel": {**REF, "apiKey": "forbidden"}},
    ],
)
def test_transport_never_downgrades(change):
    with pytest.raises(ValidationError):
        ThirdPartyAcpSubagentConfig.model_validate({**ROW, **change})


@pytest.mark.parametrize("machine", [None, "lab"])
@pytest.mark.parametrize("field", ["ravenModelTransport", "raven_model_transport"])
def test_gateway_round_trip_preserves_explicit_selection(machine, field):
    cfg = ThirdPartyAcpSubagentConfig.model_validate({**ROW, "machine": machine, field: "gateway"})
    assert cfg.machine == machine
    assert cfg.model_dump(by_alias=True)["ravenModelTransport"] == "gateway"


def test_plan_is_a_snapshot_and_never_carries_a_secret(plan):
    snapshot = RoutePlan.from_wire(plan)
    assert snapshot.to_wire() == plan
    assert replace(snapshot, context_window_tokens=None, max_output_tokens=None).revision == 42
    plan["capabilities"].append("streaming")
    assert snapshot.capabilities == ("tools",)
    with pytest.raises(FrozenInstanceError):
        snapshot.revision = 43
    assert replace(snapshot, endpoint="http://127.0.0.1:8000/v1").revision == 42
    assert replace(snapshot, endpoint="http://[::1]/v1").revision == 42
    bridge = replace(snapshot, agent_protocol="responses", operations=("responses",))
    assert bridge.upstream_protocol == "chat"


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://user:credential@models.example.test",
        "https://models.example.test?key=private",
        "https://models.example.test/v1#private",
        "https://models.example.test:/v1",
        "https://models.example.test:0/v1",
        "https://models.example.test:99999/v1",
        "https://[::1]other:443/v1",
        "https://[::1/v1",
        "https://bad\\host/v1",
        "https://bad%40host/v1",
        "http://models.example.test",
        "file:///tmp/models",
    ],
)
def test_endpoint_never_embeds_credentials_or_ambiguous_authority(endpoint, plan):
    with pytest.raises(ContractError, match="endpoint_denied"):
        RoutePlan.from_wire({**plan, "endpoint": endpoint})


@pytest.mark.parametrize(
    "change",
    [
        {"transport": "direct"},
        {"revision": True},
        {"revision": 0},
        {"operations": ["responses"]},
        {"operations": ["chat", "chat"]},
        {"operations": ["chat", "*"]},
        {"operations": "chat"},
        {"capabilities": ["parallel_tools"]},
        {"capabilities": ["unknown"]},
        {"agent_protocol": "auto"},
        {"upstream_protocol": "auto"},
        {"context_window_tokens": 0},
        {"max_output_tokens": 32769},
        {"provider": " "},
        {"api_key": "forbidden"},
        {"local_token": "forbidden"},
        {"device": {**DEVICE.to_wire(), "api_key": "forbidden"}},
    ],
)
def test_rejected_plan_examples(change, plan):
    with pytest.raises(ContractError):
        RoutePlan.from_wire({**plan, **change})


def test_replace_or_clear_a_catalogue(plan):
    receipt = ConfigApplied(DEVICE, 42)
    for plans in ([plan], []):
        params = {**receipt.to_wire(), "plans": plans}
        request = public_params(protocol.MODEL_CONFIG_APPLY, params, device=DEVICE)
        assert isinstance(request, ConfigApply)
        assert request.to_wire() == params
        assert ConfigApplied.from_wire(receipt.to_wire()) == receipt
    for conflict in ({"revision": 43}, {"device": OTHER.to_wire()}, {"endpoint": "https://other.example.test"}):
        with pytest.raises(ContractError):
            ConfigApply.from_wire({**receipt.to_wire(), "plans": [plan, {**plan, **conflict}]})


def test_dedicated_install_and_process_token_never_serialize(grant):
    key, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    params = {**grant, "api_key": key}
    delivery = GrantInstall.from_sensitive_params(params, device=DEVICE)
    local = LocalToken(delivery.grant, token)
    assert delivery.upstream_key() == key
    assert local.agent_token() == token
    assert delivery.grant.to_wire() == grant
    assert delivery.grant == local.grant
    assert not hasattr(local, "upstream_key")
    for secret in (delivery, local):
        for value in (key, token):
            assert value not in repr(secret) + str(secret) + json.dumps(secret.grant.to_wire())
        for serialize in (vars, pickle.dumps, asdict, json.dumps):
            with pytest.raises(TypeError):
                serialize(secret)
    with pytest.raises(ContractError):
        public_params(protocol.MODEL_GRANT_INSTALL, params, device=DEVICE)
    with pytest.raises(ContractError):
        Grant.from_wire(params)
    with pytest.raises(ContractError, match="device_mismatch"):
        GrantInstall.from_sensitive_params(params, device=OTHER)


@pytest.mark.parametrize(
    "change",
    [
        {"ttl": 1},
        {"budget": 0},
        {"offline_calls": 1},
        {"renew_after": 2},
        {"expires_at": 0},
        {"task": "../x"},
        {"grant_id": ""},
        {"key_version": -1},
        {"key_version": True},
        {"dispatch_id": None},
        {"key_id": []},
        {"api_key": ""},
        {"api_key": "bad\nvalue"},
        {"agent_token": "forbidden"},
    ],
)
def test_install_refusals_are_safe_and_closed(change, grant):
    key = secrets.token_urlsafe(32)
    with pytest.raises(ContractError) as exc:
        GrantInstall.from_sensitive_params({**grant, "api_key": key, **change}, device=DEVICE)
    assert key not in repr(exc.value)
    assert exc.value.code == Refusal.INVALID_MESSAGE


def test_grant_receipts_do_not_acknowledge_dispatch(grant):
    binding = Grant.from_wire(grant)
    target = GrantTarget(DEVICE, binding.dispatch_id, binding.grant_id)
    assert target == binding.target
    installed = GrantReceipt(binding.task, binding.grant_id, binding.key_version, "installed")
    assert set(installed.to_wire()) == {"grant_id", "key_version", "task", "status"}
    status = DispatchStatus(target, binding.task, "pending", "installed")
    assert DispatchStatus.from_wire(status.to_wire()) == status
    assert replace(status, status="accepted").grant_status == "installed"
    assert replace(status, status="unknown", task=None).task is None
    with pytest.raises(ContractError):
        replace(status, status="accepted", grant_status="pending")
    with pytest.raises(ContractError):
        replace(status, task=None)
    released = replace(installed, status="released")
    assert GrantReceipt.from_wire(released.to_wire()) == released
    with pytest.raises(ContractError):
        GrantReceipt.from_wire({**installed.to_wire(), "api_key": "forbidden"})


@pytest.mark.parametrize(
    "method,params",
    [
        (protocol.MODEL_CONFIG_APPLY, ConfigApply(DEVICE, 42, ())),
        (protocol.MODEL_GRANT_REVOKE, GrantTarget(DEVICE, "dispatch-demo-01", "grant-demo-01")),
        (protocol.DISPATCH_STATUS, GrantTarget(DEVICE, "dispatch-demo-01", "grant-demo-01")),
        (protocol.USAGE_PULL, UsagePull(DEVICE, 0)),
        (protocol.USAGE_ACK, UsageAck(DEVICE, 2)),
    ],
)
def test_public_methods_require_the_confirmed_peer_and_exact_fields(method, params):
    wire = params.to_wire()
    assert public_params(method, wire, device=DEVICE) == params
    for other in (OTHER, replace(DEVICE, authority_id="other"), replace(DEVICE, machine="other")):
        with pytest.raises(ContractError, match="device_mismatch"):
            public_params(method, wire, device=other)
    for field in ("api_key", "apiKey", "local_token", "headers", "env", "body"):
        with pytest.raises(ContractError):
            public_params(method, {**wire, field: "forbidden"}, device=DEVICE)


def test_usage_replays_preserve_unknown_counts_and_contiguous_cursor(event):
    first = UsageEvent.from_wire(event)
    second = replace(first, seq=2, attempt=2, usage=None, status="failed")
    batch = UsageBatch((first, second))
    pull = UsagePull(DEVICE, 0)
    replay = UsageBatch.from_wire(json.loads(json.dumps(batch.to_wire())))
    assert replay == batch
    assert replay.events[1].usage is None
    assert UsageAck(DEVICE, replay.through(pull)) == UsageAck(DEVICE, 2)
    assert UsageBatch(()).through(UsagePull(DEVICE, 2)) == 2
    for invalid in ((second,), (first, first), (replace(first, device=OTHER),)):
        with pytest.raises(ContractError):
            UsageBatch(invalid).through(pull)


@pytest.mark.parametrize(
    "change",
    [
        {"seq": 0},
        {"attempt": False},
        {"revision": -1},
        {"usage": {"input_tokens": -1, "output_tokens": 4}},
        {"usage": {"input_tokens": 0}},
        {"status": "running"},
        {"body": "forbidden"},
        {"api_key": "forbidden"},
    ],
)
def test_usage_is_observation_only(event, change):
    with pytest.raises(ContractError):
        UsageEvent.from_wire({**event, **change})
