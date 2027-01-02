"""Exercise the Host planner, key preparation and a loopback ingress with a synthetic inference callback."""

from __future__ import annotations

import secrets

import aiohttp
import pytest

from raven.agent.subagent.backends.model_routes import RouteCapabilities, RoutePolicy, list_routes
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.config.schema import Config, ThirdPartyAcpSubagentConfig
from raven.node.model_gateway import ContractError, Device
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from raven.providers.gateway_routes import RouteBinding
from raven.providers.model_gateway import ModelGateway

pytestmark = pytest.mark.integration


async def test_prepared_grant_is_the_only_model_visible_to_the_local_agent(tmp_path, monkeypatch):
    device = Device("authority", "install", "lab")
    binding = RouteBinding("custom", "custom/demo", "demo", "chat", "https://models.example.test/v1")
    capabilities = RouteCapabilities(frozenset({"tools"}), 4096, 1024, True)
    policy = RoutePolicy(
        device=device,
        revision=1,
        preset="opencode",
        build="1.18.25",
        authorized=True,
        workspace_isolated=True,
        agent={"chat": capabilities},
        models={binding: capabilities},
        gateway={("chat", "chat"): capabilities},
        allowed=capabilities,
    )
    row = ThirdPartyAcpSubagentConfig.model_validate({**third_party_subagent_preset("opencode"), "machine": "lab"})
    config = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "models": ["demo", "other"],
                    "protocol": "chat",
                    "apiBase": binding.endpoint,
                    "apiKeyEnv": "LAB_TEST_KEY",
                }
            }
        }
    )
    keys = GatewayKeys(tmp_path / "policy.db", authority_id=device.authority_id)
    keys.add(ProviderKeyPolicy("lab-key", binding.provider, "alice", (device,), (binding.stored_model,)))
    (plan,) = list_routes(row, config, policy)
    secret = secrets.token_urlsafe(32)
    monkeypatch.setenv("LAB_TEST_KEY", secret)
    install = keys.issue(
        plan,
        config=config,
        subject="alice",
        device=device,
        dispatch_id="dispatch",
        task="agent",
        grant_id="grant",
    )
    assert install.upstream_key() == secret
    grant = install.grant
    calls = []

    async def infer(current, body):
        calls.append((current, body["model"]))
        return {"model": body["model"], "choices": []}

    gateway = ModelGateway(resolve={grant.target: grant}.get, infer=infer)
    url = await gateway.start()
    try:
        token = gateway.issue(grant).agent_token()
        assert token != secret
        keys.disable("lab-key")
        with pytest.raises(ContractError):
            keys.issue(
                plan, config=config, subject="alice", device=device, dispatch_id="new", task="new", grant_id="new"
            )
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {token}"}) as session:
            async with session.get(url + "/models") as response:
                assert [entry["id"] for entry in (await response.json())["data"]] == ["demo"]
            body = {"model": "demo", "messages": [{"role": "user", "content": "Hello"}]}
            async with session.post(url + "/chat/completions", json=body) as response:
                assert response.status == 200
                assert secret not in await response.text()
            gateway.revoke(grant.target)
            async with session.post(url + "/chat/completions", json=body) as response:
                assert response.status == 401
        assert calls == [(grant, binding.wire_model)]
    finally:
        await gateway.close()
