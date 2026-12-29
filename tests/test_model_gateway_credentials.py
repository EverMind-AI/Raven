"""Check execution-machine model grant replay, task isolation and terminal observations."""

import asyncio
import json
import secrets
import subprocess
import sys
import time
from dataclasses import replace
from unittest.mock import Mock

import pytest
from aiohttp import ClientSession

from raven.node.model_gateway import (
    ContractError,
    Device,
    DispatchStatus,
    Grant,
    GrantInstall,
    GrantReceipt,
    Refusal,
    RoutePlan,
    TokenUsage,
)
from raven.providers.model_gateway.credentials import CredentialStore
from raven.providers.model_gateway.ingress import ModelGateway

DEVICE = Device("authority", "installation", "lab")
PLAN = RoutePlan(
    device=DEVICE,
    revision=3,
    preset="opencode",
    build="1.18.25",
    transport="gateway",
    provider="custom",
    stored_model="custom/internal",
    wire_model="internal",
    client_model="public",
    agent_protocol="chat",
    upstream_protocol="chat",
    endpoint="https://models.example.test/v1",
    operations=("chat", "models"),
    capabilities=("tools",),
)
GRANT = Grant(PLAN, "dispatch", "agent", "grant", "alias", 2)
NEXT = replace(GRANT, dispatch_id="next", task="next", grant_id="next")


@pytest.fixture
def delivery():
    return GrantInstall(GRANT, secrets.token_hex(32))


def test_repeated_install_confirms_receipt_without_accepting_prompt_or_reading_new_config(delivery, caplog):
    verify = Mock()
    store = CredentialStore(DEVICE, verify=verify)
    target = GRANT.target
    assert store.status(target) == DispatchStatus(target, None, "unknown", "unknown")
    receipt = store.install(delivery)
    assert receipt == GrantReceipt("agent", "grant", 2, "installed")
    verify.side_effect = ContractError(Refusal.STALE_REVISION)
    replay = GrantInstall.from_sensitive_params({**GRANT.to_wire(), "api_key": delivery.upstream_key()}, device=DEVICE)
    assert store.install(replay) == receipt
    verify.assert_called_once_with(PLAN)
    assert store.status(target) == DispatchStatus(target, "agent", "pending", "installed")
    with pytest.raises(ContractError, match=Refusal.OPERATION_DENIED):
        store.accept(target)
    with pytest.raises(ContractError, match=Refusal.STALE_REVISION):
        store.install(GrantInstall(NEXT, delivery.upstream_key()))
    assert store.resolve(NEXT.target) is None
    assert store.credential(GRANT) == delivery.upstream_key()
    released = store.release(target)
    assert released == store.release(target) == GrantReceipt("agent", "grant", 2, "released")
    assert store.status(target) == DispatchStatus(target, "agent", "cancelled", "released")
    assert store.resolve(target) is None
    for action in (lambda: store.install(replay), lambda: store.credential(GRANT), lambda: store.accept(target)):
        with pytest.raises(ContractError, match=Refusal.GRANT_CLOSED):
            action()
    public = json.dumps([receipt.to_wire(), released.to_wire(), store.status(target).to_wire()])
    assert delivery.upstream_key() not in public + repr(store) + caplog.text


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        (replace(GRANT, plan=replace(PLAN, device=replace(DEVICE, installation_id="other"))), Refusal.DEVICE_MISMATCH),
        (replace(GRANT, grant_id="other"), Refusal.DISPATCH_CONFLICT),
        (replace(GRANT, dispatch_id="other"), Refusal.GRANT_CONFLICT),
        (replace(GRANT, task="other"), Refusal.GRANT_CONFLICT),
        (replace(GRANT, plan=replace(PLAN, endpoint="https://other.example.test")), Refusal.GRANT_CONFLICT),
        (replace(GRANT, key_id="other"), Refusal.GRANT_CONFLICT),
        (replace(GRANT, key_version=3), Refusal.GRANT_CONFLICT),
        (replace(NEXT, task=GRANT.task), Refusal.DISPATCH_CONFLICT),
        (replace(NEXT, key_version=1), Refusal.STALE_REVISION),
        (replace(NEXT, plan=replace(PLAN, revision=2)), Refusal.STALE_REVISION),
        (GRANT, Refusal.GRANT_CONFLICT),
        (NEXT, Refusal.GRANT_CONFLICT),
    ],
)
def test_reject_conflicting_replay_stale_grant_or_key_substitution(delivery, changed, code):
    store = CredentialStore(DEVICE)
    store.install(delivery)
    with pytest.raises(ContractError, match=code):
        store.install(GrantInstall(changed, secrets.token_hex(32)))
    if changed != GRANT:
        with pytest.raises(ContractError):
            store.credential(changed)
    assert store.credential(GRANT) == delivery.upstream_key()


def test_rotation_keeps_existing_grant_across_offline_time_and_usage(delivery, monkeypatch):
    store = CredentialStore(DEVICE)
    receipt = store.install(delivery)
    current = replace(NEXT, key_version=3, plan=replace(PLAN, revision=4))
    rotated = secrets.token_hex(32)
    store.install(GrantInstall(current, rotated))
    future = time.time() + 60 * 60 * 24 * 60
    monkeypatch.setattr(time, "time", lambda: future)
    for index in range(1024):
        store.observe(GRANT, str(index), "completed", TokenUsage(10**12, 10**12))
        assert store.credential(GRANT) == delivery.upstream_key()
    assert store.install(delivery) == receipt
    assert store.credential(current) == rotated
    assert store.complete(GRANT.target).status == "completed"
    assert store.resolve(GRANT.target) is None
    assert store.credential(current) == rotated
    store.close()
    assert store.status(current.target).status == "interrupted"
    assert store.resolve(current.target) is None
    with pytest.raises(ContractError, match=Refusal.GATEWAY_UNAVAILABLE):
        store.install(delivery)
    assert CredentialStore(DEVICE).resolve(GRANT.target) is None
    assert len(store.usage) == 1024


async def test_startup_failure_releases_install_without_acceptance(delivery):
    store = CredentialStore(DEVICE)
    store.install(delivery)
    with pytest.raises(ContractError, match=Refusal.GATEWAY_UNAVAILABLE):
        store.issue(GRANT, ModelGateway(resolve=store.resolve))
    assert store.status(GRANT.target) == DispatchStatus(GRANT.target, "agent", "failed", "released")
    assert store.resolve(GRANT.target) is None


@pytest.mark.parametrize("machine", ["local", "lab"])
async def test_completion_boundary_is_connection_for_local_and_task_for_remote(machine):
    device = replace(DEVICE, machine=machine)
    grant = replace(GRANT, plan=replace(PLAN, device=device))
    store = CredentialStore(device)
    delivery = GrantInstall(grant, secrets.token_hex(32))
    store.install(delivery)
    gateway = ModelGateway(resolve=store.resolve)
    url = await gateway.start() + "/models"
    try:
        token = store.issue(grant, gateway)
        assert token.agent_token() != delivery.upstream_key()
        assert store.status(grant.target).status == "pending"
        with pytest.raises(ContractError, match=Refusal.GRANT_CONFLICT):
            store.issue(grant, gateway)
        assert store.accept(grant.target).status == "accepted"
        async with ClientSession(headers={"Authorization": f"Bearer {token.agent_token()}"}) as client:
            assert (await client.get(url)).status == 200
            status = store.complete(grant.target)
            if machine == "local":
                assert status.grant_status == "installed"
                assert (await client.get(url)).status == 200
                store.release(grant.target, "completed")
            assert store.status(grant.target).status == "completed"
            assert store.resolve(grant.target) is None
            assert (await client.get(url)).status == 401
    finally:
        store.close()
        await gateway.close()


async def test_revoke_cancels_inflight_and_records_usage_after_release(delivery):
    store = CredentialStore(DEVICE)
    store.install(delivery)
    started = asyncio.Event()

    async def infer(grant, body):
        started.set()
        try:
            await asyncio.Future()
        finally:
            store.observe(grant, "request", "cancelled", None)

    gateway = ModelGateway(resolve=store.resolve, infer=infer)
    url = await gateway.start() + "/chat/completions"
    try:
        token = store.issue(GRANT, gateway)
        body = {"model": PLAN.client_model, "messages": [{"role": "user", "content": "private"}]}
        async with (
            ClientSession(headers={"Authorization": f"Bearer {token.agent_token()}"}) as client,
            asyncio.timeout(3),
        ):
            task = asyncio.create_task(client.post(url, json=body))
            await started.wait()
            await asyncio.to_thread(store.release, GRANT.target)
            assert (await task).status == 403
            assert (await client.post(url, json=body)).status == 401
        store.observe(GRANT, "request", "cancelled", None)
        store.observe(replace(GRANT, task="other"), "unknown", "failed", None)
        (event,) = store.usage
        assert (event.seq, event.request_id, event.attempt, event.status, event.usage) == (
            1,
            "request",
            1,
            "cancelled",
            None,
        )
        assert (event.revision, event.wire_model, event.provider) == (PLAN.revision, PLAN.wire_model, PLAN.provider)
        for secret in ("private", delivery.upstream_key(), token.agent_token()):
            assert secret not in json.dumps(event.to_wire())
    finally:
        store.close()
        await gateway.close()


def test_execution_credentials_import_without_host_dependencies():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, raven.providers.model_gateway.credentials; "
            "assert not {'litellm', 'raven.config.schema', 'raven.providers.gateway_keys', 'raven.agent'} "
            "& sys.modules.keys()",
        ],
        check=True,
    )


def test_release_on_aborted_owner_loop_is_idempotent(delivery):
    store = CredentialStore(DEVICE)
    store.install(delivery)
    gateway = Mock()

    async def issue():
        store.issue(GRANT, gateway)

    asyncio.run(issue())
    gateway.revoke.side_effect = RuntimeError("Event loop is closed")
    assert store.release(GRANT.target) == store.release(GRANT.target)
    assert store.resolve(GRANT.target) is None
    gateway.revoke.assert_called_once_with(GRANT.target)
