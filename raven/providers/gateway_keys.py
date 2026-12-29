"""Host-only authorization and versioning of existing Provider credentials.

Only issue() consumes a credential. Its inputs come from the authenticated
Host session and approved route, never from a Node request. The returned
GrantInstall is for the private delivery path only.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal

from raven.config.schema import Config, RavenModelRef
from raven.node.model_gateway import ContractError, Device, Grant, GrantInstall, Refusal, RoutePlan
from raven.providers.auth import KIND_API_KEY, credential_status, key_refusal
from raven.providers.endpoints import provider_endpoints_for_request
from raven.providers.gateway_routes import RouteBinding, resolve_binding
from raven.providers.registry import canonical_provider_name
from raven.providers.wire import stored_model_id


def _name(value: str) -> bool:
    return type(value) is str and bool(value) and value.isprintable() and not any(c.isspace() for c in value)


@dataclass(frozen=True, slots=True)
class ProviderKeyPolicy:
    """One Host alias and its exact authorization scope. An absent label selects the flat source."""

    key_id: str
    provider: str
    subject: str
    devices: tuple[Device, ...]
    stored_models: tuple[str, ...]
    endpoint_label: str | None = None
    key_version: int = 1
    enabled: bool = True

    def __post_init__(self) -> None:
        if not all(map(_name, (self.key_id, self.provider, self.subject))):
            raise ContractError()
        if self.endpoint_label is not None and not _name(self.endpoint_label):
            raise ContractError()
        if type(self.key_version) is not int or self.key_version < 1 or type(self.enabled) is not bool:
            raise ContractError()
        if type(self.devices) is not tuple or not self.devices or any(type(d) is not Device for d in self.devices):
            raise ContractError()
        if canonical_provider_name(self.provider) != self.provider:
            raise ContractError()
        if (
            type(self.stored_models) is not tuple
            or not self.stored_models
            or any(not _name(m) or stored_model_id(self.provider, m) != m for m in self.stored_models)
        ):
            raise ContractError()

    @classmethod
    def _decode(cls, payload: str) -> ProviderKeyPolicy:
        data = json.loads(payload)
        data["devices"] = tuple(Device.from_wire(row) for row in data["devices"])
        data["stored_models"] = tuple(data["stored_models"])
        return cls(**data)


@dataclass(frozen=True, slots=True)
class KeyEvent:
    """An issue event records preparation on the Host, with no implication of delivery."""

    seq: int
    created_at: str
    authority_id: str
    action: Literal["add", "rotate", "disable", "issue"]
    key_id: str
    key_version: int
    installation_id: str | None
    machine: str | None
    dispatch_id: str | None
    grant_id: str | None


def _prepare(config: Config, grant: Grant, policy: ProviderKeyPolicy) -> GrantInstall | Refusal:
    plan = grant.plan
    try:
        binding = resolve_binding(config, RavenModelRef(provider=plan.provider, model=plan.stored_model))
        if isinstance(binding, Refusal):
            return binding
        if binding != RouteBinding(
            plan.provider, plan.stored_model, plan.wire_model, plan.upstream_protocol, plan.endpoint
        ):
            return Refusal.STALE_REVISION
        section = config.providers.get(policy.provider)
        if section is None or (section.endpoints[0].label if section.endpoints else None) != policy.endpoint_label:
            return Refusal.KEY_UNAVAILABLE
        status = credential_status(policy.provider, section)
        if not status.ok or status.kind != KIND_API_KEY or key_refusal(policy.provider):
            return Refusal.KEY_UNAVAILABLE
        endpoints = provider_endpoints_for_request(section, provider=policy.provider)
        if (
            len(endpoints) == 1
            and endpoints[0].label == (policy.endpoint_label or "default")
            and not endpoints[0].extra_headers
        ):
            return GrantInstall(grant, endpoints[0].api_key)
    except Exception:
        # Provider and configuration exceptions can include secret inputs, even in __context__.
        return Refusal.KEY_UNAVAILABLE
    return Refusal.KEY_UNAVAILABLE


class GatewayKeys:
    """Local administration and issuance for one Host authority in a private SQLite file."""

    def __init__(self, path: Path, *, authority_id: str):
        if not _name(authority_id):
            raise ContractError()
        self._path = path
        self._authority = authority_id
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.chmod(0o600)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS policies (
                    authority_id TEXT NOT NULL, key_id TEXT NOT NULL, policy TEXT NOT NULL, fingerprint BLOB,
                    PRIMARY KEY(authority_id, key_id)
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    authority_id TEXT NOT NULL, action TEXT NOT NULL, key_id TEXT NOT NULL, key_version INTEGER NOT NULL,
                    installation_id TEXT, machine TEXT, dispatch_id TEXT, grant_id TEXT,
                    UNIQUE(authority_id, installation_id, dispatch_id),
                    UNIQUE(authority_id, installation_id, grant_id)
                );
                CREATE TABLE IF NOT EXISTS issued_grants (
                    authority_id TEXT NOT NULL, installation_id TEXT NOT NULL, dispatch_id TEXT NOT NULL,
                    binding TEXT NOT NULL, workspace TEXT NOT NULL,
                    PRIMARY KEY(authority_id, installation_id, dispatch_id)
                );
            """)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _policies(self, db: sqlite3.Connection) -> tuple[ProviderKeyPolicy, ...]:
        rows = db.execute("SELECT policy FROM policies WHERE authority_id = ? ORDER BY key_id", (self._authority,))
        return tuple(ProviderKeyPolicy._decode(row[0]) for row in rows)

    def list_keys(self) -> tuple[ProviderKeyPolicy, ...]:
        with closing(sqlite3.connect(self._path)) as db:
            return self._policies(db)

    def audit(self) -> tuple[KeyEvent, ...]:
        with closing(sqlite3.connect(self._path)) as db:
            rows = db.execute("SELECT * FROM events WHERE authority_id = ? ORDER BY seq", (self._authority,))
            return tuple(KeyEvent(*row) for row in rows)

    def _record(
        self, db: sqlite3.Connection, action: str, policy: ProviderKeyPolicy, grant: Grant | None = None
    ) -> None:
        device = grant.plan.device if grant else None
        db.execute(
            """INSERT INTO events
               (authority_id, action, key_id, key_version, installation_id, machine, dispatch_id, grant_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                self._authority,
                action,
                policy.key_id,
                policy.key_version,
                device.installation_id if device else None,
                device.machine if device else None,
                grant.dispatch_id if grant else None,
                grant.grant_id if grant else None,
            ),
        )

    def add(self, policy: ProviderKeyPolicy) -> None:
        if type(policy) is not ProviderKeyPolicy or policy.key_version != 1 or not policy.enabled:
            raise ContractError()
        if any(device.authority_id != self._authority for device in policy.devices):
            raise ContractError(Refusal.DEVICE_MISMATCH)
        with self._transaction() as db:
            for previous in self._policies(db):
                if previous.key_id == policy.key_id or (
                    previous.enabled
                    and previous.provider == policy.provider
                    and previous.subject == policy.subject
                    and set(previous.devices).intersection(policy.devices)
                    and set(previous.stored_models).intersection(policy.stored_models)
                ):
                    raise ContractError(Refusal.GRANT_CONFLICT)
            db.execute(
                "INSERT INTO policies (authority_id, key_id, policy) VALUES (?, ?, ?)",
                (self._authority, policy.key_id, json.dumps(asdict(policy))),
            )
            self._record(db, "add", policy)

    def rotate(self, key_id: str) -> ProviderKeyPolicy:
        """Advance the version after replacing the credential in the same Host provider source."""
        return self._change(key_id, "rotate")

    def disable(self, key_id: str) -> ProviderKeyPolicy:
        """Stop future issuance without affecting an already prepared grant."""
        return self._change(key_id, "disable")

    def _change(self, key_id: str, action: Literal["rotate", "disable"]) -> ProviderKeyPolicy:
        with self._transaction() as db:
            current = next((p for p in self._policies(db) if p.key_id == key_id and p.enabled), None)
            if current is None:
                raise ContractError(Refusal.KEY_UNAVAILABLE)
            if action == "rotate":
                updated = replace(current, key_version=current.key_version + 1)
            else:
                updated = replace(current, enabled=False)
            db.execute(
                "UPDATE policies SET policy = ?, fingerprint = NULL WHERE authority_id = ? AND key_id = ?",
                (json.dumps(asdict(updated)), self._authority, key_id),
            )
            self._record(db, action, updated)
            return updated

    def _select(self, db: sqlite3.Connection, plan: RoutePlan, subject: str, device: Device) -> ProviderKeyPolicy:
        if type(plan) is not RoutePlan or type(device) is not Device or not _name(subject):
            raise ContractError()
        if plan.device != device or device.authority_id != self._authority:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        matches = [
            p
            for p in self._policies(db)
            if p.enabled
            and p.subject == subject
            and device in p.devices
            and p.provider == plan.provider
            and plan.stored_model in p.stored_models
        ]
        if len(matches) != 1:
            raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
        return matches[0]

    def select(self, plan: RoutePlan, *, subject: str, device: Device) -> ProviderKeyPolicy:
        """Read the candidate key identity for connection lookup without opening the credential source."""
        with closing(sqlite3.connect(self._path)) as db:
            return self._select(db, plan, subject, device)

    def issued(self, device: Device, dispatch_id: str, *, workspace: str | None = None) -> Grant | None:
        """Recover a remote workspace binding for reconciliation without resolving a credential."""
        if not _name(dispatch_id):
            raise ContractError()
        if type(device) is not Device or device.authority_id != self._authority:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute(
                """SELECT binding, workspace FROM issued_grants
                   WHERE authority_id = ? AND installation_id = ? AND dispatch_id = ?""",
                (self._authority, device.installation_id, dispatch_id),
            ).fetchone()
        if not row:
            return None
        grant = Grant.from_wire(json.loads(row[0]))
        if (
            grant.plan.device != device
            or grant.dispatch_id != dispatch_id
            or (workspace is not None and row[1] != workspace)
        ):
            raise ContractError(Refusal.DISPATCH_CONFLICT)
        return grant

    def issue(
        self,
        plan: RoutePlan,
        *,
        config: Config,
        subject: str,
        device: Device,
        dispatch_id: str,
        task: str,
        grant_id: str,
        expected: ProviderKeyPolicy | None = None,
        workspace: str | None = None,
    ) -> GrantInstall:
        """Prepare one new dispatch after Host preflight. Reconcile a lost receipt separately."""
        with self._transaction() as db:
            policy = self._select(db, plan, subject, device)
            if expected is not None and expected != policy:
                raise ContractError(Refusal.STALE_REVISION)
            grant = Grant(plan, dispatch_id, task, grant_id, policy.key_id, policy.key_version)
            if db.execute(
                """SELECT 1 FROM events WHERE authority_id = ? AND installation_id = ?
                   AND (dispatch_id = ? OR grant_id = ?)""",
                (self._authority, device.installation_id, dispatch_id, grant_id),
            ).fetchone():
                raise ContractError(Refusal.DISPATCH_CONFLICT)
            install = _prepare(config, grant, policy)
            if isinstance(install, Refusal):
                raise ContractError(install)
            # An out-of-band edit must not silently rebind an already issued version.
            fingerprint = hashlib.sha256(install.upstream_key().encode()).digest()
            result = db.execute(
                """UPDATE policies SET fingerprint = ? WHERE authority_id = ? AND key_id = ?
                   AND (fingerprint IS NULL OR fingerprint = ?)""",
                (fingerprint, self._authority, grant.key_id, fingerprint),
            )
            if not result.rowcount:
                raise ContractError(Refusal.KEY_UNAVAILABLE)
            self._record(db, "issue", policy, grant)
            if workspace is not None:
                db.execute(
                    "INSERT INTO issued_grants VALUES (?, ?, ?, ?, ?)",
                    (self._authority, device.installation_id, dispatch_id, json.dumps(grant.to_wire()), workspace),
                )
            return install
