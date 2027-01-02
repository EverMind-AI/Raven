"""Host-only authorization and versioning of existing Provider credentials.

Only issue() consumes a credential. Its inputs come from the authenticated
Host session and approved route, never from a Node request. The returned
GrantInstall is for the private delivery path only.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from threading import Lock
from typing import Literal

from raven.config.schema import Config, RavenModelRef
from raven.providers.auth import KIND_API_KEY, credential_status, key_refusal
from raven.providers.endpoints import provider_endpoints_for_request
from raven.providers.gateway_routes import RouteBinding, resolve_binding
from raven.providers.registry import canonical_provider_name, find_gateway
from raven.providers.wire import stored_model_id
from raven.utils.model_gateway import (
    ContractError,
    Device,
    Grant,
    GrantInstall,
    GrantReceipt,
    GrantTarget,
    Refusal,
    RoutePlan,
    UsageAck,
    UsageBatch,
    UsageEvent,
    UsagePull,
)

# Local observations do not share the Node replay cursor. Menu readers open a separate registry.
_LOCAL_UPSTREAM: OrderedDict[tuple[Path, Device, str, str, str, int], str] = OrderedDict()
_LOCAL_LOCK = Lock()
_MAX_LOCAL_ROUTES = 256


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
            # Only issuance knows whether the resolved key would select another gateway.
            key = endpoints[0].api_key
            gateway = find_gateway(plan.provider, key, plan.endpoint)
            if gateway is not None and gateway.name != plan.provider:
                return Refusal.ENDPOINT_DENIED
            return GrantInstall(grant, key)
    except Exception:
        # Provider and configuration exceptions can include secret inputs, even in __context__.
        return Refusal.KEY_UNAVAILABLE
    return Refusal.KEY_UNAVAILABLE


class GatewayKeys:
    """Local administration and issuance for one Host authority in a private SQLite file."""

    def __init__(self, path: Path, *, authority_id: str, _readonly: bool = False):
        if not _name(authority_id):
            raise ContractError()
        self._path = path
        self._authority = authority_id
        self._readonly = _readonly
        if _readonly:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.chmod(0o600)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS paused_devices (
                    authority_id TEXT NOT NULL, installation_id TEXT NOT NULL,
                    PRIMARY KEY(authority_id, installation_id)
                );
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
                CREATE TABLE IF NOT EXISTS pending_installs (
                    authority_id TEXT NOT NULL, installation_id TEXT NOT NULL, dispatch_id TEXT NOT NULL,
                    PRIMARY KEY(authority_id, installation_id, dispatch_id)
                );
                CREATE TABLE IF NOT EXISTS delivery (
                    authority_id TEXT NOT NULL, installation_id TEXT NOT NULL, dispatch_id TEXT NOT NULL,
                    revoke TEXT NOT NULL DEFAULT 'none', frames INTEGER, stderr INTEGER, delivered INTEGER DEFAULT 0,
                    acked INTEGER DEFAULT 0, PRIMARY KEY(authority_id, installation_id, dispatch_id)
                );
                CREATE TABLE IF NOT EXISTS usage_events (
                    authority_id TEXT NOT NULL, installation_id TEXT NOT NULL, seq INTEGER NOT NULL,
                    dispatch_id TEXT NOT NULL, request_id TEXT NOT NULL, attempt INTEGER NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(authority_id, installation_id, seq),
                    UNIQUE(authority_id, installation_id, dispatch_id, request_id, attempt)
                );
                CREATE TABLE IF NOT EXISTS usage_roots (
                    authority_id TEXT NOT NULL, installation_id TEXT NOT NULL, dispatch_id TEXT NOT NULL,
                    session_key TEXT NOT NULL, task_id TEXT NOT NULL,
                    PRIMARY KEY(authority_id, installation_id, dispatch_id)
                );
                CREATE TABLE IF NOT EXISTS gateway_sync (
                    authority_id TEXT NOT NULL, installation_id TEXT NOT NULL, synced INTEGER NOT NULL,
                    PRIMARY KEY(authority_id, installation_id)
                );
                CREATE TABLE IF NOT EXISTS provider_disabled (
                    authority_id TEXT NOT NULL, key_id TEXT NOT NULL, key_version INTEGER NOT NULL,
                    PRIMARY KEY(authority_id, key_id, key_version)
                );
            """)

    @classmethod
    def readonly(cls, path: Path, *, authority_id: str) -> GatewayKeys:
        """Inspect public metadata without creating files or migrating a database."""
        return cls(path, authority_id=authority_id, _readonly=True)

    def _connect(self) -> sqlite3.Connection:
        if self._readonly:
            return sqlite3.connect(self._path.resolve().as_uri() + "?mode=ro", uri=True)
        return sqlite3.connect(self._path)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _policies(self, db: sqlite3.Connection) -> tuple[ProviderKeyPolicy, ...]:
        rows = db.execute("SELECT policy FROM policies WHERE authority_id = ? ORDER BY key_id", (self._authority,))
        return tuple(ProviderKeyPolicy._decode(row[0]) for row in rows)

    def list_keys(self) -> tuple[ProviderKeyPolicy, ...]:
        with closing(self._connect()) as db:
            return self._policies(db)

    def audit(self) -> tuple[KeyEvent, ...]:
        with closing(self._connect()) as db:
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

    def _paused(self, db: sqlite3.Connection, device: Device) -> bool:
        if (
            self._readonly
            and not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paused_devices'").fetchone()
        ):
            return False
        return (
            db.execute(
                "SELECT 1 FROM paused_devices WHERE authority_id=? AND installation_id=?", self._scope(device)
            ).fetchone()
            is not None
        )

    def paused(self, device: Device) -> bool:
        with closing(self._connect()) as db:
            return self._paused(db, device)

    def pause_device(self, device: Device) -> None:
        """Stop new grants on this installation without disturbing running tasks or shared sources."""
        with self._transaction() as db:
            db.execute("INSERT OR IGNORE INTO paused_devices VALUES(?,?)", self._scope(device))

    def resume_device(self, device: Device) -> None:
        """Resume only after pending revocations are reconciled."""
        scope = self._scope(device)
        with self._transaction() as db:
            if db.execute(
                "SELECT 1 FROM delivery WHERE authority_id=? AND installation_id=? AND revoke='pending'", scope
            ).fetchone():
                raise ContractError(Refusal.OPERATION_DENIED)
            db.execute("DELETE FROM paused_devices WHERE authority_id=? AND installation_id=?", scope)

    def _select(self, db: sqlite3.Connection, plan: RoutePlan, subject: str, device: Device) -> ProviderKeyPolicy:
        if type(plan) is not RoutePlan or type(device) is not Device or not _name(subject):
            raise ContractError()
        if plan.device != device or device.authority_id != self._authority:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        if self._paused(db, device):
            raise ContractError(Refusal.OPERATION_DENIED)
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
        with closing(self._connect()) as db:
            return self._select(db, plan, subject, device)

    def issued(self, device: Device, dispatch_id: str, *, workspace: str | None = None) -> Grant | None:
        """Recover a remote workspace binding for reconciliation without resolving a credential."""
        if not _name(dispatch_id):
            raise ContractError()
        if type(device) is not Device or device.authority_id != self._authority:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        with closing(self._connect()) as db:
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
        track_install: bool = False,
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
                if track_install:
                    db.execute(
                        "INSERT INTO pending_installs VALUES(?,?,?)",
                        (*self._scope(device), dispatch_id),
                    )
            return install

    @contextmanager
    def install_owner(self, device: Device, dispatch_id: str) -> Iterator[None]:
        """Only an abandoned startup may be reconciled, including after a Host crash."""
        from raven.utils.portable_lock import LockTimeoutError, file_lock

        scope = (*self._scope(device), dispatch_id)
        anchor = self._path.parent / ("install-" + hashlib.sha256(repr(scope).encode()).hexdigest() + ".lock")
        try:
            with file_lock(anchor, blocking=False, cleanup=True):
                yield
        except LockTimeoutError:
            raise ContractError(Refusal.DISPATCH_CONFLICT) from None

    def abandoned_installs(self, device: Device) -> tuple[Grant, ...]:
        scope = self._scope(device)
        abandoned = []
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT dispatch_id FROM pending_installs WHERE authority_id=? AND installation_id=?", scope
            ).fetchall()
            for (dispatch_id,) in rows:
                try:
                    with self.install_owner(device, dispatch_id):
                        if db.execute(
                            "SELECT 1 FROM pending_installs WHERE authority_id=? AND installation_id=? AND dispatch_id=?",
                            (*scope, dispatch_id),
                        ).fetchone():
                            abandoned.append(dispatch_id)
                except ContractError as exc:
                    if exc.code != Refusal.DISPATCH_CONFLICT:
                        raise
            return tuple(self._binding(db, device, dispatch_id) for dispatch_id in abandoned)

    def _finish_install(self, db: sqlite3.Connection, grant: Grant) -> None:
        db.execute(
            "DELETE FROM pending_installs WHERE authority_id=? AND installation_id=? AND dispatch_id=?",
            (*self._scope(grant.plan.device), grant.dispatch_id),
        )

    def finish_install(self, grant: Grant) -> None:
        with self._transaction() as db:
            if self._binding(db, grant.plan.device, grant.dispatch_id) != grant:
                raise ContractError(Refusal.GRANT_CONFLICT)
            self._finish_install(db, grant)

    def _scope(self, device: Device) -> tuple[str, str]:
        if type(device) is not Device or device.authority_id != self._authority:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        return self._authority, device.installation_id

    def _binding(self, db: sqlite3.Connection, device: Device, dispatch_id: str) -> Grant:
        row = db.execute(
            "SELECT binding FROM issued_grants WHERE authority_id=? AND installation_id=? AND dispatch_id=?",
            (*self._scope(device), dispatch_id),
        ).fetchone()
        if row:
            grant = Grant.from_wire(json.loads(row[0]))
            if grant.plan.device == device and grant.dispatch_id == dispatch_id:
                return grant
        raise ContractError(Refusal.DISPATCH_CONFLICT)

    def _delivery(self, db: sqlite3.Connection, target: GrantTarget) -> Grant:
        grant = self._binding(db, target.device, target.dispatch_id)
        if grant.target != target:
            raise ContractError(Refusal.GRANT_CONFLICT)
        db.execute(
            "INSERT OR IGNORE INTO delivery(authority_id, installation_id, dispatch_id) VALUES(?,?,?)",
            (*self._scope(target.device), target.dispatch_id),
        )
        return grant

    def request_revoke(self, target: GrantTarget) -> Grant:
        """Persist intent before attempting SSH, including when the Machine is offline."""
        with self._transaction() as db:
            grant = self._delivery(db, target)
            db.execute(
                """UPDATE delivery SET revoke='pending' WHERE authority_id=? AND installation_id=?
                   AND dispatch_id=? AND revoke='none'""",
                (*self._scope(target.device), target.dispatch_id),
            )
            return grant

    def confirm_revoke(self, target: GrantTarget, receipt: GrantReceipt) -> None:
        with self._transaction() as db:
            grant = self._delivery(db, target)
            if receipt != GrantReceipt(grant.task, grant.grant_id, grant.key_version, "released"):
                raise ContractError(Refusal.GRANT_CONFLICT)
            self._finish_install(db, grant)
            db.execute(
                "UPDATE delivery SET revoke='revoked' WHERE authority_id=? AND installation_id=? AND dispatch_id=?",
                (*self._scope(target.device), target.dispatch_id),
            )

    def pending_revocations(self, device: Device) -> tuple[Grant, ...]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT dispatch_id FROM delivery WHERE authority_id=? AND installation_id=? AND revoke='pending'",
                self._scope(device),
            )
            return tuple(self._binding(db, device, row[0]) for row in rows)

    def note_result(
        self, grant: Grant, *, counts: tuple[int, int] | None = None, delivered: bool = False, acked: bool = False
    ) -> None:
        """Exit and delivery may arrive in either order. Both must precede a result ACK."""
        with self._transaction() as db:
            if grant != self._delivery(db, grant.target):
                raise ContractError(Refusal.GRANT_CONFLICT)
            frames, stderr = counts or (None, None)
            db.execute(
                """UPDATE delivery SET frames=coalesce(?,frames), stderr=coalesce(?,stderr),
                   delivered=max(delivered,?), acked=max(acked,?)
                   WHERE authority_id=? AND installation_id=? AND dispatch_id=?""",
                (frames, stderr, delivered, acked, *self._scope(grant.plan.device), grant.dispatch_id),
            )

    def result_delivered(self, grant: Grant) -> bool:
        with closing(self._connect()) as db:
            if self._binding(db, grant.plan.device, grant.dispatch_id) != grant:
                raise ContractError(Refusal.DISPATCH_CONFLICT)
            return db.execute(
                "SELECT delivered FROM delivery WHERE authority_id=? AND installation_id=? AND dispatch_id=?",
                (*self._scope(grant.plan.device), grant.dispatch_id),
            ).fetchone() == (1,)

    @staticmethod
    def pending_sync_devices(path: Path) -> tuple[Device, ...]:
        """Discover outstanding Node work even if no recovery record exists."""
        if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
            return ()
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                """SELECT DISTINCT authority_id, installation_id, machine FROM (
                       SELECT authority_id, installation_id, dispatch_id FROM delivery
                       WHERE revoke='pending' OR (delivered=1 AND acked=0)
                       UNION ALL SELECT authority_id, installation_id, dispatch_id FROM pending_installs
                   ) JOIN events USING (authority_id, installation_id, dispatch_id)
                   WHERE action='issue' AND machine!='local'"""
            )
            return tuple(Device(*row) for row in rows)

    def has_pending_sync(self, device: Device) -> bool:
        """A live install is checked for abandonment only under its ownership lock."""
        return bool(self.pending_results(device) or self.pending_revocations(device) or self.abandoned_installs(device))

    def pending_results(self, device: Device) -> tuple[tuple[Grant, int | None, int | None], ...]:
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT dispatch_id, frames, stderr FROM delivery WHERE authority_id=? AND installation_id=?
                   AND delivered=1 AND acked=0""",
                self._scope(device),
            )
            return tuple((self._binding(db, device, row[0]), row[1], row[2]) for row in rows)

    def note_session(self, grant: Grant, session_key: str, task_id: str) -> None:
        """Remember where delegated attempts belong even after the run record is removed."""
        with self._transaction() as db:
            if grant != self._binding(db, grant.plan.device, grant.dispatch_id):
                raise ContractError(Refusal.GRANT_CONFLICT)
            self._finish_install(db, grant)
            db.execute(
                "INSERT OR IGNORE INTO usage_roots VALUES(?,?,?,?,?)",
                (*self._scope(grant.plan.device), grant.dispatch_id, session_key, task_id),
            )

    def usage(self, device: Device) -> tuple[UsageEvent, ...]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT payload FROM usage_events WHERE authority_id=? AND installation_id=? ORDER BY seq",
                self._scope(device),
            )
            return tuple(UsageEvent.from_wire(json.loads(row[0])) for row in rows)

    def _cursor(self, db: sqlite3.Connection, device: Device) -> int:
        return db.execute(
            "SELECT coalesce(max(seq),0) FROM usage_events WHERE authority_id=? AND installation_id=?",
            self._scope(device),
        ).fetchone()[0]

    def usage_pull(self, device: Device) -> UsagePull:
        with closing(self._connect()) as db:
            return UsagePull(device, self._cursor(db, device))

    def ingest(
        self, pull: UsagePull, batch: UsageBatch, *, bookings: list[tuple[UsageEvent, str, str]] | None = None
    ) -> UsageAck:
        """Commit a contiguous batch before returning its ACK, accepting only identical replay."""
        device = pull.device
        through = batch.through(pull)
        inserted: list[tuple[UsageEvent, str, str]] = []
        scope = self._scope(device)
        with self._transaction() as db:
            cursor = self._cursor(db, device)
            if pull.after > cursor:
                raise ContractError()
            for event in batch.events:
                grant = self._binding(db, device, event.dispatch_id)
                plan = grant.plan
                if (
                    (event.provider, event.wire_model, event.revision)
                    != (plan.provider, plan.wire_model, plan.revision)
                    or event.grant_id is not None
                    and (event.grant_id, event.key_id, event.key_version)
                    != (grant.grant_id, grant.key_id, grant.key_version)
                ):
                    raise ContractError(Refusal.GRANT_CONFLICT)
                payload = json.dumps(event.to_wire())
                if event.seq <= cursor:
                    existing = db.execute(
                        "SELECT payload FROM usage_events WHERE authority_id=? AND installation_id=? AND seq=?",
                        (*scope, event.seq),
                    ).fetchone()
                    if existing != (payload,):
                        raise ContractError()
                    continue
                try:
                    db.execute(
                        "INSERT INTO usage_events VALUES(?,?,?,?,?,?,?)",
                        (*scope, event.seq, event.dispatch_id, event.request_id, event.attempt, payload),
                    )
                except sqlite3.IntegrityError:
                    raise ContractError() from None
                if bookings is not None:
                    root = db.execute(
                        "SELECT session_key, task_id FROM usage_roots WHERE authority_id=? AND installation_id=? AND dispatch_id=?",
                        (*scope, event.dispatch_id),
                    ).fetchone()
                    if root:
                        inserted.append((event, root[0], root[1]))
            db.execute("INSERT OR REPLACE INTO gateway_sync VALUES(?,?,?)", (*scope, time.time_ns() // 1_000_000))
        if bookings is not None:
            bookings.extend(inserted)
        return UsageAck(device, through)

    def mark_provider_disabled(self, key_id: str) -> None:
        """Record a confirmed provider-side disable across aliases using the same source."""
        with self._transaction() as db:
            policies = self._policies(db)
            key = next((p for p in policies if p.key_id == key_id), None)
            if key is None:
                raise ContractError(Refusal.KEY_UNAVAILABLE)
            for policy in policies:
                if (policy.provider, policy.endpoint_label) != (key.provider, key.endpoint_label):
                    continue
                db.execute(
                    "INSERT OR IGNORE INTO provider_disabled VALUES(?,?,?)",
                    (self._authority, policy.key_id, policy.key_version),
                )
                if policy.enabled:
                    db.execute(
                        "UPDATE policies SET policy=? WHERE authority_id=? AND key_id=?",
                        (json.dumps(asdict(replace(policy, enabled=False))), self._authority, policy.key_id),
                    )
                    self._record(db, "disable", policy)

    def observe_local(self, grant: Grant, *, completed: bool, unreachable: bool) -> None:
        plan = grant.plan
        if plan.device.machine != "local" or plan.device.authority_id != self._authority:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        scope = (self._path, plan.device, plan.provider, plan.stored_model, grant.key_id, grant.key_version)
        state = "unreachable" if unreachable else "reachable" if completed else "unknown"
        with _LOCAL_LOCK:
            _LOCAL_UPSTREAM[scope] = state
            _LOCAL_UPSTREAM.move_to_end(scope)
            if len(_LOCAL_UPSTREAM) > _MAX_LOCAL_ROUTES:
                _LOCAL_UPSTREAM.popitem(last=False)

    def gateway_status(
        self, device: Device, *, subject: str | None = None, model: RavenModelRef | None = None
    ) -> dict[str, object]:
        """Scope menu observations to the selected route. Administrators can request a device summary."""
        scope = self._scope(device)
        with closing(self._connect()) as db:
            policies = self._policies(db)
            selected = [p for p in policies if device in p.devices]
            if subject is not None:
                selected = [
                    p
                    for p in selected
                    if model
                    and p.subject == subject
                    and p.provider == model.provider
                    and model.model in p.stored_models
                ]
                selected = [p for p in selected if p.enabled] or selected
            shared = any(
                len(p.devices) > 1
                or any(q != p and (q.provider, q.endpoint_label) == (p.provider, p.endpoint_label) for q in policies)
                for p in selected
            )
            summary: dict[str, object] = {
                "shared_key": shared,
                "issuance_stopped": self._paused(db, device)
                or ((subject is None or model is not None) and not any(p.enabled for p in selected)),
                "provider_disabled": False,
                "last_sync_ms": None,
                "revocation": "none",
                "upstream": "unknown",
            }
            key = selected[0] if subject is not None and len(selected) == 1 else None
            if subject is not None:
                summary.update(key_id=key.key_id if key else "", key_version=key.key_version if key else None)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery'").fetchone():
                return summary
            summary["provider_disabled"] = any(
                db.execute(
                    "SELECT 1 FROM provider_disabled WHERE authority_id=? AND key_id=? AND key_version=?",
                    (self._authority, p.key_id, p.key_version),
                ).fetchone()
                for p in selected
            )
            sync = db.execute(
                "SELECT synced FROM gateway_sync WHERE authority_id=? AND installation_id=?", scope
            ).fetchone()
            if sync:
                summary["last_sync_ms"] = sync[0]
            if subject is not None and not key:
                return summary
            route = ""
            params: tuple = scope
            if key and model:
                route = """
                    AND EXISTS (
                        SELECT 1 FROM issued_grants AS g WHERE g.authority_id=r.authority_id
                        AND g.installation_id=r.installation_id AND g.dispatch_id=r.dispatch_id
                        AND json_extract(binding, '$.key_id')=? AND json_extract(binding, '$.key_version')=?
                        AND json_extract(binding, '$.plan.provider')=? AND json_extract(binding, '$.plan.stored_model')=?
                    )"""
                params += (key.key_id, key.key_version, model.provider, model.model)
            revoked = db.execute(
                "SELECT revoke FROM delivery AS r WHERE authority_id=? AND installation_id=? AND revoke!='none'"
                + route
                + " ORDER BY revoke='pending' DESC, rowid DESC LIMIT 1",
                params,
            ).fetchone()
            if revoked:
                summary["revocation"] = revoked[0]
            last = db.execute(
                "SELECT payload FROM usage_events AS r WHERE authority_id=? AND installation_id=?"
                + route
                + " ORDER BY seq DESC LIMIT 1",
                params,
            ).fetchone()
            if last:
                event = json.loads(last[0])
                if event.get("upstream_unreachable"):
                    summary["upstream"] = "unreachable"
                elif event["status"] == "completed" and not summary["provider_disabled"]:
                    summary["upstream"] = "reachable"
            if device.machine == "local" and key and model and key.enabled:
                local = (self._path, device, model.provider, model.model, key.key_id, key.key_version)
                with _LOCAL_LOCK:
                    if local in _LOCAL_UPSTREAM:
                        summary["upstream"] = _LOCAL_UPSTREAM[local]
            return summary
