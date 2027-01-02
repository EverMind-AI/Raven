"""Own model grants and upstream credentials on a single execution gateway's event loop."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Literal

from raven.providers.model_gateway.storage import GrantJournal
from raven.providers.model_gateway.usage import Terminal, UsageLog
from raven.utils.model_gateway import (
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
    TokenUsage,
    UsageAck,
    UsageBatch,
    UsageEvent,
    UsagePull,
)

if TYPE_CHECKING:
    from raven.providers.model_gateway.ingress import ModelGateway


@dataclass(slots=True)
class _Entry:
    grant: Grant
    delivery: GrantInstall | None
    issuer: tuple[ModelGateway, asyncio.AbstractEventLoop] | None = None
    status: Literal["pending", "accepted"] | Terminal = "pending"

    def receipt(self) -> GrantReceipt:
        return GrantReceipt(
            self.grant.task,
            self.grant.grant_id,
            self.grant.key_version,
            "installed" if self.delivery else "released",
        )


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _revoke(gateway: ModelGateway, owner: asyncio.AbstractEventLoop, target: GrantTarget) -> None:
    # ACP abort can run on a different thread, including after the owner loop has exited.
    if _running_loop() is owner:
        gateway.revoke(target)
    else:
        try:
            owner.call_soon_threadsafe(gateway.revoke, target)
        except RuntimeError:
            if not owner.is_closed():
                raise
            # The token is removed before cancellation touches the closed loop.
            with suppress(RuntimeError):
                gateway.revoke(target)


class CredentialStore:
    """Hold one credential per remote task or local ACP connection. Only install checks the current catalogue."""

    def __init__(
        self,
        device: Device,
        *,
        verify: Callable[[RoutePlan], None] | None = None,
        directory: Path | None = None,
    ) -> None:
        self._device = device
        self._verify = verify
        self._entries: dict[str, _Entry] = {}
        self._grants: set[str] = set()
        self._tasks: set[str] = set()
        self._revision = 0
        self._versions: dict[str, tuple[int, bytes]] = {}
        self._journal = GrantJournal(directory, device) if directory is not None else None
        self._log = UsageLog(device, self._journal.directory if self._journal else None)
        self._closed = False
        self._lifecycle = Lock()

    def _lookup(self, target: GrantTarget) -> _Entry | None:
        if target.device != self._device:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        entry = self._entries.get(target.dispatch_id)
        if entry is not None and entry.grant.grant_id != target.grant_id:
            raise ContractError(Refusal.DISPATCH_CONFLICT)
        if entry is None and target.grant_id in self._grants:
            raise ContractError(Refusal.GRANT_CONFLICT)
        return entry

    def _active(self, target: GrantTarget) -> _Entry:
        entry = self._lookup(target)
        if entry is None or entry.delivery is None:
            raise ContractError(Refusal.GRANT_CLOSED)
        return entry

    def install(self, delivery: GrantInstall) -> GrantReceipt:
        """Install once. An identical replay confirms the active grant even after rotation."""
        with self._lifecycle:
            return self._install(delivery)

    def _install(self, delivery: GrantInstall) -> GrantReceipt:
        if self._closed:
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
        if type(delivery) is not GrantInstall:
            raise ContractError()
        grant = delivery.grant
        existing = self._lookup(grant.target)
        if existing is not None:
            if existing.delivery is None:
                raise ContractError(Refusal.GRANT_CLOSED)
            if existing.grant != grant or existing.delivery.upstream_key() != delivery.upstream_key():
                raise ContractError(Refusal.GRANT_CONFLICT)
            return existing.receipt()
        if grant.task in self._tasks:
            raise ContractError(Refusal.DISPATCH_CONFLICT)
        version, previous = self._versions.get(grant.key_id, (0, b""))
        if grant.key_version < version or grant.plan.revision < self._revision:
            raise ContractError(Refusal.STALE_REVISION)
        fingerprint = hashlib.sha256(delivery.upstream_key().encode()).digest()
        if grant.key_version == version and fingerprint != previous:
            raise ContractError(Refusal.GRANT_CONFLICT)
        if self._verify is not None:
            self._verify(grant.plan)

        if self._journal:
            self._journal.install(grant)
        entry = _Entry(grant, GrantInstall(grant, delivery.upstream_key()))
        self._entries[grant.dispatch_id] = entry
        self._grants.add(grant.grant_id)
        self._tasks.add(grant.task)
        self._revision = grant.plan.revision
        self._versions[grant.key_id] = (grant.key_version, fingerprint)
        return entry.receipt()

    def status(self, target: GrantTarget) -> DispatchStatus:
        with self._lifecycle:
            entry = self._lookup(target)
            if entry is None:
                if self._journal and (previous := self._journal.previous(target)):
                    return previous[0]
                return DispatchStatus(target, None, "unknown", "unknown")
            return DispatchStatus(target, entry.grant.task, entry.status, entry.receipt().status)

    def resolve(self, target: GrantTarget) -> Grant | None:
        entry = self._lookup(target)
        return entry.grant if entry and entry.delivery else None

    def credential(self, grant: Grant) -> str:
        entry = self._lookup(grant.target)
        delivery = entry.delivery if entry else None
        if delivery is None:
            raise ContractError(Refusal.GRANT_CLOSED)
        if delivery.grant != grant:
            raise ContractError(Refusal.GRANT_CONFLICT)
        return delivery.upstream_key()

    def issue(self, grant: Grant, gateway: ModelGateway) -> LocalToken:
        with self._lifecycle:
            entry = self._active(grant.target)
            if entry.grant != grant or entry.issuer is not None:
                raise ContractError(Refusal.GRANT_CONFLICT)
            try:
                owner = _running_loop()
                if owner is None:
                    raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
                token = gateway.issue(grant)
                entry.issuer = (gateway, owner)
                return token
            except BaseException:
                entry.delivery = None
                entry.status = "failed"
                if self._journal:
                    self._journal.update(grant, entry.status)
                raise

    def accept(self, target: GrantTarget) -> DispatchStatus:
        """Record confirmation of the actual prompt separately from process startup."""
        with self._lifecycle:
            entry = self._active(target)
            if entry.issuer is None:
                raise ContractError(Refusal.OPERATION_DENIED)
            entry.status = "accepted"
            if self._journal:
                self._journal.update(entry.grant, entry.status)
        return self.status(target)

    def complete(self, target: GrantTarget) -> DispatchStatus:
        """A local connection can serve another prompt. A remote dispatch owns its process exclusively."""
        if self._device.machine != "local":
            self.release(target, "completed")
        return self.status(target)

    def release(self, target: GrantTarget, status: Terminal = "cancelled") -> GrantReceipt:
        """Close the task or local connection on completion, startup failure, cancellation or revocation."""
        if status not in ("completed", "failed", "cancelled", "interrupted"):
            raise ContractError()
        with self._lifecycle:
            entry = self._lookup(target)
            if entry is None:
                if self._journal and (previous := self._journal.previous(target)):
                    return previous[1]
                raise ContractError(Refusal.GRANT_CLOSED)
            if entry.delivery is None:
                return entry.receipt()
            entry.status = status
            entry.delivery = None
            issuer, entry.issuer = entry.issuer, None
            if self._journal:
                self._journal.update(entry.grant, status)
        if issuer is not None:
            _revoke(*issuer, target)
        return entry.receipt()

    def close(self) -> None:
        with self._lifecycle:
            if self._closed:
                return
            self._closed = True
        for entry in self._entries.values():
            if entry.delivery is not None:
                self.release(entry.grant.target, "interrupted")

        try:
            self._log.close()
        finally:
            if self._journal:
                self._journal.close()

    def observe(
        self,
        grant: Grant,
        request_id: str,
        status: Terminal,
        usage: TokenUsage | None,
        *,
        attempt: int = 1,
        upstream_unreachable: bool = False,
    ) -> None:
        # Cancellation can report its terminal event after release has discarded the credential.
        entry = self._entries.get(grant.dispatch_id)
        if entry and entry.grant == grant:
            self._log.observe(
                grant, request_id, status, usage, attempt=attempt, upstream_unreachable=upstream_unreachable
            )

    def pull(self, request: UsagePull, *, limit: int = 100) -> UsageBatch:
        return self._log.pull(request, limit=limit)

    def ack(self, request: UsageAck) -> UsageAck:
        return self._log.ack(request)

    @property
    def usage_degraded(self) -> bool:
        return self._log.degraded

    @property
    def usage(self) -> tuple[UsageEvent, ...]:
        return self._log.events
