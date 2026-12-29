"""Bind a verified local OpenCode process to one private model gateway grant."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from raven.acp_client import leftovers
from raven.acp_client.client import _READER_LIMIT, _ProcessEndpoint
from raven.acp_client.pool import AcpConnectionPool
from raven.acp_client.protocol import AcpConnectionError
from raven.agent.subagent.backends.model_reuse import ModelLaunch, ModelReuseError
from raven.agent.subagent.backends.model_routes import RoutePolicy, plan_route
from raven.node.model_gateway import ContractError, Device, Grant, Refusal, RoutePlan
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from raven.providers.model_gateway import ModelGateway
from raven.providers.model_gateway.credentials import CredentialStore
from raven.providers.model_gateway.grants import prepare_grant
from raven.providers.model_gateway.outbound import approve_endpoint
from raven.providers.model_gateway.transport import ChatTransport

if TYPE_CHECKING:
    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.config.schema import Config, RavenModelRef, ThirdPartyAcpSubagentConfig


_AUTH_VARIABLE = "RAVEN_LOCAL_MODEL_TOKEN"


class LocalModelGateway:
    """Own a listener and its ACP pool for one local device and event loop."""

    def __init__(
        self,
        device: Device,
        keys: GatewayKeys,
        *,
        local_endpoints: frozenset[str] = frozenset(),
        directory: Path | None = None,
    ):
        if device.machine != "local":
            raise ContractError(Refusal.DEVICE_MISMATCH)
        self.device = device
        self.keys = keys
        self.pool = AcpConnectionPool()
        self.store = CredentialStore(device, directory=directory)
        self._local = frozenset(local_endpoints)
        self._transport = ChatTransport(self.store.credential, observe=self.store.observe, local_endpoints=self._local)
        self._gateway = ModelGateway(resolve=self.store.resolve, infer=self._transport)
        self._generation = secrets.token_hex(16)
        self._closed = False
        self._owner: asyncio.AbstractEventLoop | None = None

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

    async def close(self) -> None:
        self._closed = True
        async with AsyncExitStack() as cleanup:
            # Drain active transport callbacks before closing their usage writer.
            cleanup.push_async_callback(asyncio.to_thread, self.store.close)
            cleanup.push_async_callback(self._transport.close)
            cleanup.push_async_callback(self._gateway.close)
            await self.pool.close_all()


@dataclass(frozen=True, repr=False)
class OpenCodeBinding:
    runtime: LocalModelGateway
    row: ThirdPartyAcpSubagentConfig
    ref: RavenModelRef
    config: Config
    policy: RoutePolicy
    subject: str
    executable: Path

    async def prepare(self, binding: dict[str, str], cwd: str) -> PreparedOpenCode:
        runtime = self.runtime
        if runtime._closed:
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
        loop = asyncio.get_running_loop()
        if runtime._owner is None:
            runtime._owner = loop
        if runtime._owner is not loop:
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
        plan = plan_route(self.row, self.ref, self.config, self.policy)
        if isinstance(plan, Refusal):
            raise ContractError(plan)
        if plan.agent_protocol != "chat" or plan.upstream_protocol != "chat" or "streaming" not in plan.capabilities:
            raise ContractError(Refusal.UNSUPPORTED_PROTOCOL)
        if "{" in plan.client_model or "}" in plan.client_model:
            raise ContractError(Refusal.MODEL_UNAVAILABLE)
        key = await asyncio.to_thread(runtime.keys.select, plan, subject=self.subject, device=runtime.device)
        data = [runtime._generation, str(self.executable), plan.to_wire(), self.subject, key.key_id, key.key_version]
        identity = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        binding["RAVEN_CONNECTOR_MODEL_BINDING"] = identity
        alias = f"raven-{identity[:16]}"
        launch = ModelLaunch(self.row.command, {}, (f"{alias}/{plan.client_model}",), plan.wire_model, plan.build)
        return PreparedOpenCode(self, plan, key, launch, cwd)


@dataclass(frozen=True, repr=False)
class PreparedOpenCode:
    source: OpenCodeBinding
    plan: RoutePlan
    key: ProviderKeyPolicy
    launch: ModelLaunch
    cwd: str

    async def spawn(self) -> _GatewayEndpoint:
        """Called by the pool only on a miss, after its launch reservation."""
        source = self.source
        runtime = source.runtime
        await leftovers.sweep_before_first_launch()
        if not Path(self.cwd).is_dir() or not source.executable.is_file():
            raise ModelReuseError("OpenCode requires an installed executable and an available workspace.")
        await approve_endpoint(self.plan.endpoint, local_endpoints=runtime._local)
        root = Path(tempfile.mkdtemp(prefix="raven-opencode-"))
        grant = None
        try:
            env = _private_env(root)
            await _verify_build(source.executable, env, root, self.plan.build)
            if runtime._closed:
                raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
            url = await runtime._gateway.start()
            env["OPENCODE_CONFIG_CONTENT"] = _settings(self.plan, self.launch.models[0], url)
            if runtime._closed:
                raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
            delivery = await asyncio.to_thread(
                prepare_grant,
                runtime.keys,
                self.plan,
                config=source.config,
                subject=source.subject,
                device=runtime.device,
                dispatch_id=secrets.token_hex(16),
                task=secrets.token_hex(16),
                expected=self.key,
            )
            if delivery is None:
                raise ContractError(Refusal.KEY_UNAVAILABLE)
            runtime.store.install(delivery)
            grant = delivery.grant
            token = runtime.store.issue(grant, runtime._gateway).agent_token()
            env[_AUTH_VARIABLE] = token
            env.update(leftovers.launch_env())
            argv = leftovers.bind_to_host([str(source.executable), "acp"], env, self.cwd)
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self.cwd,
                env=env,
                start_new_session=True,
                limit=_READER_LIMIT,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            leftovers.record(proc.pid, source.row.name)
            return _GatewayEndpoint(proc, runtime.store, grant, root, token)
        except BaseException:
            if grant is not None:
                runtime.store.release(grant.target, "failed")
            shutil.rmtree(root, ignore_errors=True)
            raise


def _private_env(root: Path) -> dict[str, str]:
    return {
        "PATH": os.defpath,
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_STATE_HOME": str(root / "state"),
        "OPENCODE_CONFIG_DIR": str(root / "config" / "opencode"),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true",
    }


async def _verify_build(executable: Path, env: dict[str, str], root: Path, expected: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        str(executable),
        "--version",
        env=env,
        cwd=root,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), 10)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode or stdout.strip() != expected.encode():
        raise AcpConnectionError("OpenCode build mismatch. No gateway credential was issued.")


def _settings(plan: RoutePlan, model: str, url: str) -> str:
    alias = model.partition("/")[0]
    return json.dumps(
        {
            "model": model,
            "small_model": model,
            "enabled_providers": [alias],
            "autoupdate": False,
            "provider": {
                alias: {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Raven",
                    "options": {"baseURL": url, "apiKey": "{env:" + _AUTH_VARIABLE + "}"},
                    "models": {
                        plan.client_model: {
                            "name": plan.client_model,
                            "limit": {"context": plan.context_window_tokens, "output": plan.max_output_tokens},
                        }
                    },
                }
            },
        }
    )


class _GatewayEndpoint(_ProcessEndpoint):
    """Release a local grant with the process, including EOF before explicit close."""

    def __init__(self, proc: asyncio.subprocess.Process, store: CredentialStore, grant: Grant, root: Path, token: str):
        super().__init__(proc, proc.pid)
        self._store = store
        self._target = grant.target
        self._build = grant.plan.build
        self._root = root
        self._token = token.encode()
        self.gateway_sessions: dict[tuple[str, str], str] | None = None

    def verify_gateway_build(self, initialize: object) -> None:
        from raven.acp_client.capabilities import handshake_of, verify_model_agent_build

        try:
            verify_model_agent_build(self._build, initialize)
            if handshake_of(initialize).can_load:
                self.gateway_sessions = {}
        except AcpConnectionError:
            self._store.release(self._target, "failed")
            raise

    def gateway_active(self) -> bool:
        return self._store.resolve(self._target) is not None

    async def readerr(self) -> bytes:
        return (await super().readerr()).replace(self._token, b"<redacted>")

    async def readline(self) -> bytes:
        try:
            raw = await super().readline()
        except BaseException:
            self._store.release(self._target, "interrupted")
            raise
        if not raw:
            self._store.release(self._target, "interrupted")
        return raw.replace(self._token, b"<redacted>")

    async def end(self) -> None:
        self._store.release(self._target, "completed")
        await super().end()

    def release(self) -> None:
        self._store.release(self._target, "interrupted")
        try:
            super().release()
        finally:
            shutil.rmtree(self._root, ignore_errors=True)
