"""Host model gateway key authorization, persistence and credential isolation."""

import hashlib
import json
import secrets
import sqlite3
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from unittest.mock import Mock

import pytest

from raven.config.schema import Config
from raven.node import protocol
from raven.node.model_gateway import ContractError, Device, GrantInstall, Refusal, RoutePlan, public_params
from raven.providers import gateway_keys
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from raven.providers.model_gateway.grants import prepare_grant

DEVICE = Device("host", "install", "lab")
FOREIGN = replace(DEVICE, authority_id="foreign")
PLAN = RoutePlan(
    device=DEVICE,
    revision=42,
    preset="opencode",
    build="1.18.25",
    transport="gateway",
    provider="custom",
    stored_model="custom/demo-text-1",
    wire_model="demo-text-1",
    client_model="demo-text-1",
    agent_protocol="chat",
    upstream_protocol="chat",
    endpoint="https://models.example.test/v1",
    operations=("chat", "models"),
    capabilities=("tools",),
)
POLICY = ProviderKeyPolicy("custom-lab", PLAN.provider, "alice", (DEVICE,), (PLAN.stored_model,))


def config(**fields):
    section = {"apiBase": PLAN.endpoint, "protocol": "chat", "models": [PLAN.wire_model], **fields}
    return Config.model_validate({"providers": {"custom": section, "openai": {"apiKeyEnv": "UNRELATED"}}})


@pytest.fixture
def keys(tmp_path):
    return GatewayKeys(tmp_path / "keys.sqlite", authority_id=DEVICE.authority_id)


@pytest.fixture
def dispatch(monkeypatch):
    monkeypatch.setenv("RAVEN_TEST_GATEWAY_KEY", secrets.token_hex(32))
    return dict(
        plan=PLAN,
        device=DEVICE,
        subject=POLICY.subject,
        config=config(apiKeyEnv="RAVEN_TEST_GATEWAY_KEY"),
        task="task",
        dispatch_id="dispatch",
        grant_id="grant",
    )


@pytest.fixture
def reader(monkeypatch):
    spy = Mock(wraps=gateway_keys.provider_endpoints_for_request)
    monkeypatch.setattr(gateway_keys, "provider_endpoints_for_request", spy)
    return spy


@pytest.mark.parametrize("source", ["flat", "env", "endpoint"])
def test_issuance_rejects_a_key_that_selects_another_gateway(keys, dispatch, source, monkeypatch):
    key = "sk-or-synthetic"
    plan = replace(
        PLAN,
        provider="openai",
        stored_model="openai/gpt-4.1",
        wire_model="gpt-4.1",
        client_model="gpt-4.1",
        endpoint="https://api.openai.com/v1",
    )
    section = {"protocol": "chat", "models": [plan.wire_model]}
    if source == "env":
        monkeypatch.setenv("RAVEN_TEST_GATEWAY_KEY", key)
        section["apiKeyEnv"] = "RAVEN_TEST_GATEWAY_KEY"
    elif source == "endpoint":
        section["endpoints"] = [{"label": "one", "apiKey": key}]
    else:
        section["apiKey"] = key
    host = Config.model_validate({"providers": {"openai": section}})
    host.agents.defaults.model_overrides = {"openrouter": {"temperature": 0.7}}
    label = "one" if source == "endpoint" else None
    keys.add(replace(POLICY, provider=plan.provider, stored_models=(plan.stored_model,), endpoint_label=label))
    with pytest.raises(ContractError, match=Refusal.ENDPOINT_DENIED):
        keys.issue(**dict(dispatch, plan=plan, config=host))
    assert [event.action for event in keys.audit()] == ["add"]


def test_issuance_rotation_disable_and_public_data(keys, dispatch, reader, tmp_path, monkeypatch, caplog):
    old = secrets.token_hex(32)
    new = secrets.token_hex(32)
    monkeypatch.setenv("RAVEN_TEST_GATEWAY_KEY", old)
    keys.add(POLICY)
    assert keys.list_keys() == (POLICY,)
    assert [e.action for e in keys.audit()] == ["add"]
    reader.assert_not_called()
    initial = keys.issue(**dispatch)
    assert isinstance(initial, GrantInstall)
    assert initial.upstream_key() == old
    assert initial.grant.key_id == POLICY.key_id
    assert initial.grant.key_version == 1
    reader.assert_called_once_with(dispatch["config"].providers.custom, provider="custom")

    path = tmp_path / "keys.sqlite"
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600
    reopened = GatewayKeys(path, authority_id=DEVICE.authority_id)
    monkeypatch.setenv("RAVEN_TEST_GATEWAY_KEY", new)
    second = dict(dispatch, dispatch_id="second", task="task2", grant_id="grant2")
    with pytest.raises(ContractError, match=Refusal.KEY_UNAVAILABLE):
        reopened.issue(**second)
    assert reopened.rotate(POLICY.key_id) == replace(POLICY, key_version=2)
    current = keys.issue(**second)
    assert current.upstream_key() == new
    assert current.grant.key_version == 2
    keys.disable(POLICY.key_id)
    assert reopened.list_keys() == (replace(POLICY, key_version=2, enabled=False),)
    reader.reset_mock()
    with pytest.raises(ContractError):
        reopened.issue(**dict(dispatch, dispatch_id="third", grant_id="grant3"))
    reader.assert_not_called()
    assert initial.upstream_key() == old
    assert current.upstream_key() == new
    events = reopened.audit()
    assert [(e.action, e.key_version) for e in events] == [
        ("add", 1),
        ("issue", 1),
        ("rotate", 2),
        ("issue", 2),
        ("disable", 2),
    ]
    assert events[1].installation_id == DEVICE.installation_id
    assert events[1].dispatch_id == dispatch["dispatch_id"]
    assert events[1].grant_id == dispatch["grant_id"]
    assert [event.seq for event in events] == list(range(1, 6))
    metadata = json.dumps([asdict(row) for row in (*events, *keys.list_keys())])
    public = metadata + repr(initial) + repr(current) + json.dumps(initial.grant.to_wire()) + caplog.text
    for value in (old, new):
        assert value not in public
        assert hashlib.sha256(value.encode()).hexdigest() not in public
        assert value.encode() not in path.read_bytes()
    with pytest.raises(TypeError):
        json.dumps(current)
    with pytest.raises(ContractError):
        public_params(protocol.MODEL_GRANT_INSTALL, current, device=DEVICE)


@pytest.mark.parametrize(
    "change",
    [
        {"subject": "bob"},
        {"device": FOREIGN},
        {"device": FOREIGN, "plan": replace(PLAN, device=FOREIGN)},
        {
            "device": replace(DEVICE, installation_id="new"),
            "plan": replace(PLAN, device=replace(DEVICE, installation_id="new")),
        },
        {"device": replace(DEVICE, machine="other"), "plan": replace(PLAN, device=replace(DEVICE, machine="other"))},
        {"plan": replace(PLAN, provider="openai")},
        {"plan": replace(PLAN, stored_model="custom/other")},
        {"plan": replace(PLAN, endpoint="https://other.example.test/v1")},
        {"plan": replace(PLAN, upstream_protocol="responses")},
        {"plan": replace(PLAN, wire_model="other")},
        {"task": "invalid task"},
    ],
)
def test_denied_before_source_resolution(keys, dispatch, reader, change):
    keys.add(POLICY)
    with pytest.raises(ContractError):
        keys.issue(**(dispatch | change))
    reader.assert_not_called()
    assert len(keys.audit()) == 1


@pytest.mark.parametrize("param", ["key_id", "key_version", "api_key", "endpoint_label"])
def test_no_caller_key_selection(keys, dispatch, reader, param):
    keys.add(POLICY)
    with pytest.raises(TypeError):
        keys.issue(**dispatch, **{param: "forced"})
    reader.assert_not_called()


def test_scopes_and_authorities_are_isolated(keys, dispatch, tmp_path, reader):
    keys.add(POLICY)
    with pytest.raises(ContractError, match=Refusal.GRANT_CONFLICT):
        keys.add(replace(POLICY, key_id="ambiguous"))
    other = replace(POLICY, subject="bob", key_id="custom-bob")
    keys.add(other)
    foreign = GatewayKeys(tmp_path / "keys.sqlite", authority_id=FOREIGN.authority_id)
    assert not foreign.list_keys() and not foreign.audit()
    with pytest.raises(ContractError):
        foreign.add(POLICY)
    reader.assert_not_called()
    assert keys.issue(**dict(dispatch, subject="bob")).grant.key_id == other.key_id
    foreign.add(replace(POLICY, devices=(FOREIGN,)))
    issued = foreign.issue(**dict(dispatch, device=FOREIGN, plan=replace(PLAN, device=FOREIGN)))
    assert issued.grant.key_id == POLICY.key_id


@pytest.mark.parametrize("label", ["lab", "default"])
def test_named_endpoint_overrides_flat_source_only_when_selected(keys, dispatch, reader, label):
    selected = secrets.token_hex(32)
    dispatch["config"] = config(apiKeyEnv="IGNORED", endpoints=[{"label": label, "apiKey": selected}])
    keys.add(POLICY)
    with pytest.raises(ContractError, match=Refusal.KEY_UNAVAILABLE):
        keys.issue(**dispatch)
    keys.disable(POLICY.key_id)
    keys.add(replace(POLICY, key_id="named", endpoint_label=label))
    reader.assert_not_called()
    assert keys.issue(**dispatch).upstream_key() == selected


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"apiKeyEnv": "RAVEN_GATEWAY_MISSING_KEY"},
        {"apiKey": "invalid secret"},
        {"apiKey": "flat", "endpoints": [{"label": "default"}]},
        {"apiKey": "flat", "extraHeaders": {"Authorization": "secret-header"}},
        {"apiKey": "flat", "models": ["different"]},
        {"apiKey": "flat", "tlsVerify": False},
        {"endpoints": [{"label": "a", "apiKey": "first"}, {"label": "b", "apiKey": "second"}]},
    ],
)
def test_no_fallback_for_missing_ambiguous_or_unavailable_sources(keys, dispatch, fields, monkeypatch):
    monkeypatch.delenv("RAVEN_GATEWAY_MISSING_KEY", raising=False)
    keys.add(POLICY)
    with pytest.raises(ContractError) as error:
        keys.issue(**dict(dispatch, config=config(**fields)))
    assert error.value.__context__ is None
    assert len(keys.audit()) == 1


def test_provider_exception_has_no_secret_context(keys, dispatch, reader, caplog):
    keys.add(POLICY)
    secret = secrets.token_hex(32)
    reader.side_effect = RuntimeError(secret)
    with pytest.raises(ContractError, match=Refusal.KEY_UNAVAILABLE) as error:
        keys.issue(**dispatch)
    assert error.value.__context__ is error.value.__cause__ is None
    assert secret not in "".join(traceback.format_exception(error.value)) + caplog.text


def test_repeated_dispatch_or_grant_requires_reconciliation(keys, dispatch, reader):
    keys.add(POLICY)
    keys.issue(**dispatch)
    reader.reset_mock()
    for change in ({}, {"grant_id": "other"}, {"dispatch_id": "other"}):
        with pytest.raises(ContractError, match=Refusal.DISPATCH_CONFLICT):
            keys.issue(**(dispatch | change))
    reader.assert_not_called()


def test_concurrent_dispatch_prepares_one_install(keys, dispatch, reader):
    keys.add(POLICY)

    def attempt():
        try:
            return keys.issue(**dispatch).grant.key_id
        except ContractError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(attempt) for _ in range(2)]
        assert {r.result() for r in results} == {POLICY.key_id, Refusal.DISPATCH_CONFLICT}
    reader.assert_called_once()


def test_failed_audit_rolls_back_policy_change(keys, tmp_path):
    keys.add(POLICY)
    with closing(sqlite3.connect(tmp_path / "keys.sqlite")) as db:
        db.execute("CREATE TRIGGER reject BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'failed'); END")
    with pytest.raises(sqlite3.IntegrityError):
        keys.disable(POLICY.key_id)
    assert keys.list_keys() == (POLICY,)


@pytest.mark.parametrize(
    "values",
    [
        {"key_id": ""},
        {"provider": "Custom"},
        {"subject": " "},
        {"endpoint_label": ""},
        {"devices": ()},
        {"stored_models": ("demo-text-1",)},
        {"stored_models": ()},
        {"enabled": False},
        {"key_version": True},
        {"key_version": 2},
    ],
)
def test_invalid_initial_policy_is_not_persisted(keys, values, reader):
    with pytest.raises(ContractError):
        keys.add(replace(POLICY, **values))
    assert keys.list_keys() == keys.audit() == ()
    reader.assert_not_called()


def test_flat_source_reused_only_for_distinct_dispatches(keys, dispatch):
    value = secrets.token_hex(32)
    dispatch["config"] = config(apiKey=value)
    keys.add(POLICY)
    first = keys.issue(**dispatch)
    next_task = keys.issue(**dict(dispatch, task="task2", dispatch_id="dispatch2", grant_id="grant2"))
    assert first.upstream_key() == next_task.upstream_key() == value
    assert first.grant.key_version == next_task.grant.key_version == 1
    keys.disable(POLICY.key_id)
    with pytest.raises(ContractError):
        keys.rotate(POLICY.key_id)
    with pytest.raises(ContractError):
        keys.add(POLICY)


def test_pool_identity_selection_and_issuance_recheck(keys, dispatch, reader):
    keys.add(POLICY)
    scope = dict(subject=POLICY.subject, device=DEVICE)
    candidate = keys.select(PLAN, **scope)
    assert candidate == POLICY
    assert keys.select(PLAN, **scope) == candidate
    assert len(keys.audit()) == 1
    with pytest.raises(ContractError, match=Refusal.DEVICE_UNAUTHORIZED):
        keys.select(PLAN, subject="other", device=DEVICE)
    updated = keys.rotate(POLICY.key_id)
    with pytest.raises(ContractError, match=Refusal.STALE_REVISION):
        keys.issue(**dispatch, expected=candidate)
    assert keys.select(PLAN, **scope) == updated
    keys.disable(POLICY.key_id)
    with pytest.raises(ContractError, match=Refusal.DEVICE_UNAUTHORIZED):
        keys.select(PLAN, **scope)
    with pytest.raises(ContractError, match=Refusal.DEVICE_UNAUTHORIZED):
        keys.issue(**dispatch, expected=updated)
    reader.assert_not_called()


@pytest.mark.parametrize("purpose", ["browse", "sync", "probe", "refresh", "warmup", "test", "connect"])
def test_metadata_operations_never_read_or_issue_a_key(keys, dispatch, reader, purpose):
    dispatch.pop("grant_id")
    keys.add(POLICY)
    for _ in range(3):
        assert prepare_grant(keys, **dispatch, purpose=purpose) is None
        if purpose not in ("test", "connect"):
            assert prepare_grant(keys, **dispatch, purpose=purpose, requires_inference=True) is None
    for change in ({"purpose": "unknown"}, {"purpose": "test", "requires_inference": "yes"}):
        with pytest.raises(ContractError):
            prepare_grant(keys, **dispatch, **change)
    reader.assert_not_called()
    assert [event.action for event in keys.audit()] == ["add"]


@pytest.mark.parametrize("purpose", ["dispatch", "test", "connect"])
def test_explicit_inference_issues_once_for_the_selected_device(keys, dispatch, reader, purpose):
    dispatch.pop("grant_id")
    other = replace(DEVICE, installation_id="other")
    keys.add(replace(POLICY, key_id="other", devices=(other,)))
    keys.add(POLICY)
    expected = keys.select(PLAN, subject=POLICY.subject, device=DEVICE)
    params = dict(dispatch, purpose=purpose, requires_inference=purpose != "dispatch", expected=expected)
    delivery = prepare_grant(keys, **params)
    assert delivery.grant.key_id == POLICY.key_id
    assert delivery.grant.key_version == 1
    assert keys.audit()[-1].grant_id == delivery.grant.grant_id
    with pytest.raises(ContractError, match=Refusal.DISPATCH_CONFLICT):
        prepare_grant(keys, **params)
    reader.assert_called_once()


def test_readonly_shared_source_status_and_provider_side_disable(keys, tmp_path, dispatch):
    peer = replace(DEVICE, installation_id="peer", machine="peer")
    keys.add(POLICY)
    keys.add(replace(POLICY, key_id="peer-key", subject="peer", devices=(peer,)))
    reader = GatewayKeys.readonly(tmp_path / "keys.sqlite", authority_id=DEVICE.authority_id)
    previous = (tmp_path / "keys.sqlite").stat().st_mtime_ns
    assert reader.gateway_status(DEVICE)["shared_key"]
    assert reader.gateway_status(peer)["shared_key"]
    assert reader.select(PLAN, subject=POLICY.subject, device=DEVICE) == POLICY
    assert previous == (tmp_path / "keys.sqlite").stat().st_mtime_ns
    grant = keys.issue(**dispatch, workspace="/workspace").grant
    keys.disable(POLICY.key_id)
    assert reader.gateway_status(DEVICE)["issuance_stopped"]
    assert not reader.gateway_status(peer)["issuance_stopped"]
    assert not reader.gateway_status(DEVICE)["provider_disabled"]
    keys.mark_provider_disabled(POLICY.key_id)
    for device in (DEVICE, peer):
        summary = reader.gateway_status(device)
        assert summary["provider_disabled"] and summary["issuance_stopped"]
        assert summary["revocation"] == "none"
    assert reader.issued(DEVICE, grant.dispatch_id) == grant


def test_revoke_validates_the_issued_identity_and_receipt_even_after_rotation(keys, dispatch):
    from raven.node.model_gateway import GrantReceipt

    keys.add(POLICY)
    old = keys.issue(**dispatch, workspace="/workspace").grant
    keys.rotate(old.key_id)
    new = keys.issue(**dict(dispatch, dispatch_id="other", grant_id="new", task="task2"), workspace="/workspace").grant
    assert new.key_version == 2 and old.key_version == 1
    assert keys.issued(DEVICE, old.dispatch_id) == old
    with pytest.raises(ContractError):
        keys.request_revoke(replace(old.target, grant_id=new.grant_id))
    assert keys.request_revoke(old.target) == old
    with pytest.raises(ContractError):
        keys.confirm_revoke(old.target, GrantReceipt(old.task, old.grant_id, new.key_version, "released"))
    assert keys.pending_revocations(DEVICE) == (old,)
    keys.confirm_revoke(old.target, GrantReceipt(old.task, old.grant_id, old.key_version, "released"))
    assert not keys.pending_revocations(DEVICE)
    assert keys.issued(DEVICE, new.dispatch_id) == new


def test_device_pause_is_durable_and_does_not_rotate_or_disable_a_peer(keys, dispatch, reader, tmp_path):
    peer = replace(DEVICE, installation_id="other", machine="canary")
    keys.add(replace(POLICY, devices=(DEVICE, peer)))
    old = keys.issue(**dispatch, workspace="/work")
    keys.pause_device(DEVICE)
    reopened = GatewayKeys(tmp_path / "keys.sqlite", authority_id=DEVICE.authority_id)
    assert reopened.paused(DEVICE) and not reopened.paused(peer)
    assert reopened.gateway_status(DEVICE)["issuance_stopped"]
    assert not reopened.gateway_status(peer)["issuance_stopped"]
    reader.reset_mock()
    with pytest.raises(ContractError, match="operation_denied"):
        reopened.issue(**{**dispatch, "dispatch_id": "next", "grant_id": "next"})
    reader.assert_not_called()
    other = reopened.issue(**{**dispatch, "device": peer, "plan": replace(PLAN, device=peer)})
    assert old.grant.key_version == other.grant.key_version == 1
    assert old.upstream_key() == other.upstream_key()
    reopened.request_revoke(old.grant.target)
    with pytest.raises(ContractError, match="operation_denied"):
        reopened.resume_device(DEVICE)
    from raven.node.model_gateway import GrantReceipt

    reopened.confirm_revoke(old.grant.target, GrantReceipt(old.grant.task, old.grant.grant_id, 1, "released"))
    reopened.resume_device(DEVICE)
    assert not keys.paused(DEVICE)
    assert keys.select(PLAN, subject=POLICY.subject, device=DEVICE).key_id == POLICY.key_id
