"""Create a managed OpenCode backend with its own ACP pool."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from raven.acp_client.gateway_runtime import GatewayRuntime, OpenCodeBinding
from raven.utils.model_gateway import ContractError, Refusal

if TYPE_CHECKING:
    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.agent.subagent.backends.model_routes import RoutePolicy
    from raven.config.schema import Config, RavenModelRef, ThirdPartyAcpSubagentConfig


class LocalModelGateway(GatewayRuntime):
    """Own a standalone gateway for explicit Host API calls."""

    def opencode(
        self,
        row: ThirdPartyAcpSubagentConfig,
        ref: RavenModelRef,
        config: Config,
        policy: RoutePolicy,
        *,
        subject: str,
        executable: Path,
    ) -> AcpAgentBackend:
        """Create an opt-in backend from the Host's verified draft without launching it."""
        from raven.acp_client.acp_agent import AcpAgentBackend

        if row.machine or row.preset != "opencode" or policy.device != self.device:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        if sys.platform not in ("linux", "darwin") or not executable.is_absolute():
            raise ContractError(Refusal.UNSUPPORTED_BUILD)
        binding = OpenCodeBinding(self, row, ref, config, policy, subject, executable)
        return AcpAgentBackend(
            name=row.name,
            command=row.command,
            preset=row.preset,
            cwd=row.cwd,
            pool=self.pool,
            ready_timeout_ms=row.ready_timeout_ms,
            timeout=row.timeout,
            max_output_chars=row.max_output_chars,
            session_mcp=False,
            gateway_binding=binding,
        )
