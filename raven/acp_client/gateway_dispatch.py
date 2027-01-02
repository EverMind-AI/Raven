"""Launch one verified remote OpenCode process for one managed ACP dispatch."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING

from raven.acp_client import remote
from raven.agent.subagent.backends.gateway_host import HostPolicy, execution, synchronize
from raven.agent.subagent.backends.model_reuse import ModelLaunch
from raven.ops.remote_path import NodeCallError
from raven.utils.model_gateway import ContractError, Grant, Refusal, RoutePlan

if TYPE_CHECKING:
    from raven.config.schema import Config, ThirdPartyAcpSubagentConfig
    from raven.node.client import ChannelEndpoint, NodePool
    from raven.providers.gateway_keys import GatewayKeys


@dataclass(repr=False)
class GatewayDispatch:
    name: str
    workspace: str
    dispatch_id: str
    link: NodePool
    policy: HostPolicy
    plan: RoutePlan
    config: Config | Callable[[], Config]
    keys: GatewayKeys
    endpoint: ChannelEndpoint | None = None
    grant: Grant | None = None

    @classmethod
    async def prepare(
        cls, cfg: ThirdPartyAcpSubagentConfig, link: NodePool, workspace: str, dispatch_id: str
    ) -> GatewayDispatch:
        from raven.config import loader

        policy, plan, _, keys = await asyncio.to_thread(execution, cfg)
        if not cfg.machine or cfg.machine != policy.device.machine:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        await synchronize(policy)
        return cls(cfg.name, workspace, dispatch_id, link, policy, plan, loader.load_config, keys)

    def model(self, binding: dict[str, str]) -> ModelLaunch:
        plan = self.plan
        # Even concurrent attempts at the same dispatch must pass through the Host issuance guard.
        binding["RAVEN_CONNECTOR_MODEL_BINDING"] = self.task + ":" + secrets.token_hex(16)
        return ModelLaunch("opencode acp", {}, (f"raven-gateway/{plan.client_model}",), plan.wire_model, plan.build)

    @property
    def task(self) -> str:
        scope = (self.policy.device.authority_id, self.policy.device.installation_id, self.dispatch_id)
        return "gateway-" + hashlib.sha256(repr(scope).encode()).hexdigest()

    async def _install(self) -> None:
        device = self.policy.device
        receipt = await self.link.install_model_grant(
            device.machine,
            self.plan,
            keys=self.keys,
            config=self.config,
            subject=self.policy.subject,
            device=device,
            workspace=self.workspace,
            dispatch_id=self.dispatch_id,
            task=self.task,
            local_tools=self.policy.local_tools,
            new_dispatch=True,
        )
        grant = await asyncio.to_thread(self.keys.issued, device, self.dispatch_id, workspace=self.workspace)
        if grant is None or grant.grant_id != receipt.grant_id or grant.task != receipt.task:
            raise ContractError(Refusal.DISPATCH_CONFLICT)
        self.grant = grant

    async def launch(self) -> ChannelEndpoint:
        # Settle issuance before cleanup so cancellation cannot orphan a credential in transit.
        installing = asyncio.create_task(self._install())
        try:
            await asyncio.shield(installing)
        except asyncio.CancelledError:
            with suppress(Exception):
                await installing
            raise
        grant = self.grant
        if grant is None:
            raise ContractError(Refusal.GRANT_CLOSED)
        device = self.policy.device
        self.endpoint = await self.link.open_channel(
            device.machine,
            name=self.name,
            command="",
            env={},
            cwd=self.workspace,
            task=grant.task,
            grant=grant,
            keys=self.keys,
            local_tools=self.policy.local_tools,
        )
        return self.endpoint

    @asynccontextmanager
    async def lifecycle(self) -> AsyncIterator[None]:
        device = self.policy.device
        try:
            with self.keys.install_owner(device, self.dispatch_id):
                yield
        except BaseException:
            await self.failed()
            raise

    async def failed(self) -> None:
        """Release failed startups while respecting the daemon's ownership after Host shutdown."""
        if self.grant is None:
            self.link.schedule_gateway_sync(self.policy.device, self.keys)
            return
        if remote.leaving() and self.endpoint is not None:
            return
        if self.endpoint is not None:
            with suppress(NodeCallError):
                await self.endpoint.end()
        device = self.policy.device
        with suppress(NodeCallError):
            await self.link.revoke_model_grant(device.machine, self.grant.target, device=device, keys=self.keys)
