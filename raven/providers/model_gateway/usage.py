"""Collect terminal provider observations independently of grant lifetime and replay them by device."""

from __future__ import annotations

import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from raven.providers.model_gateway.storage import private_database
from raven.utils.model_gateway import (
    ContractError,
    Device,
    Grant,
    Refusal,
    TokenUsage,
    UsageAck,
    UsageBatch,
    UsageEvent,
    UsagePull,
)

type Terminal = Literal["completed", "failed", "cancelled", "interrupted"]

_LOG = logging.getLogger(__name__)
_STORAGE_ERRORS = (OSError, sqlite3.Error, OverflowError)


class UsageLog:
    """One writer orders observations and replay without waiting for disk on the inference path."""

    def __init__(self, device: Device, directory: Path | None = None) -> None:
        self._device = device
        self._directory = directory
        self._events: dict[tuple[str, str, int], UsageEvent] = {}
        self._writer = ThreadPoolExecutor(max_workers=1) if directory is not None else None
        self._db: sqlite3.Connection | None = None
        self.degraded = False
        if directory is not None:
            # A crash can lose observations waiting for the writer. Only a clean drain clears this marker.
            try:
                (directory / "usage.incomplete").touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                self.degraded = True
            except OSError:
                self._degrade()
            try:
                self._database()
            except _STORAGE_ERRORS:
                self._degrade()

    def _database(self) -> sqlite3.Connection:
        if self._db is None:
            if self._directory is None:
                raise ContractError(Refusal.OPERATION_DENIED)
            db = private_database(self._directory / "usage.sqlite3")
            try:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS events (
                        seq INTEGER PRIMARY KEY, dispatch_id TEXT NOT NULL, request_id TEXT NOT NULL,
                        attempt INTEGER NOT NULL, payload TEXT, UNIQUE(dispatch_id, request_id, attempt)
                    );
                    CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY, acknowledged INTEGER NOT NULL);
                    INSERT OR IGNORE INTO cursor VALUES (1, 0);
                """)
            except sqlite3.Error:
                db.close()
                raise
            self._db = db
        return self._db

    def _degrade(self) -> None:
        if not self.degraded:
            self.degraded = True
            _LOG.warning("Model gateway usage storage failed. Statistics may be incomplete.")

    @property
    def events(self) -> tuple[UsageEvent, ...]:
        if self._writer is None:
            return tuple(self._events.values())
        return self._writer.submit(self._read, None, -1).result().events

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
        plan = grant.plan
        event = UsageEvent(
            plan.device,
            len(self._events) + 1,
            grant.dispatch_id,
            request_id,
            attempt,
            plan.revision,
            plan.provider,
            plan.wire_model,
            status,
            usage,
            grant.grant_id,
            grant.key_id,
            grant.key_version,
            upstream_unreachable,
        )
        if self._writer is None:
            self._events.setdefault((grant.dispatch_id, request_id, attempt), event)
        else:
            self._writer.submit(self._append, event)

    def _append(self, event: UsageEvent) -> None:
        try:
            payload = event.to_wire()
            del payload["seq"]
            db = self._database()
            with db:
                db.execute(
                    """INSERT INTO events(dispatch_id, request_id, attempt, payload) VALUES (?, ?, ?, ?)
                       ON CONFLICT(dispatch_id, request_id, attempt) DO NOTHING""",
                    (event.dispatch_id, event.request_id, event.attempt, json.dumps(payload)),
                )
        except (OSError, sqlite3.Error, OverflowError, ValueError):
            self._degrade()

    def _check(self, device: Device) -> ThreadPoolExecutor:
        if device != self._device:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        if self._writer is None:
            raise ContractError(Refusal.OPERATION_DENIED)
        return self._writer

    def pull(self, request: UsagePull, *, limit: int = 100) -> UsageBatch:
        if type(limit) is not int or limit <= 0:
            raise ContractError()
        return self._check(request.device).submit(self._read, request, limit).result()

    @staticmethod
    def _bounds(db: sqlite3.Connection) -> tuple[int, int]:
        return db.execute("SELECT acknowledged, (SELECT COALESCE(MAX(seq),0) FROM events) FROM cursor").fetchone()

    def _read(self, request: UsagePull | None, limit: int) -> UsageBatch:
        try:
            db = self._database()
            through, highest = self._bounds(db)
            request = request or UsagePull(self._device, through)
            if not through <= request.after <= highest:
                raise ContractError()
            rows = db.execute(
                "SELECT seq, payload FROM events WHERE seq>? ORDER BY seq LIMIT ?", (request.after, limit)
            )
            try:
                batch = UsageBatch(tuple(UsageEvent.from_wire(dict(json.loads(data), seq=seq)) for seq, data in rows))
                batch.through(request)
            except (TypeError, ValueError, RecursionError):
                self._degrade()
                raise ContractError(Refusal.GATEWAY_UNAVAILABLE) from None
            return batch
        except _STORAGE_ERRORS:
            self._degrade()
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE) from None

    def ack(self, request: UsageAck) -> UsageAck:
        return self._check(request.device).submit(self._ack, request).result()

    def _ack(self, request: UsageAck) -> UsageAck:
        try:
            db = self._database()
            with db:
                through, highest = self._bounds(db)
                if request.through <= through:
                    return request
                if request.through > highest:
                    raise ContractError()
                bounds = (through, request.through)
                count = db.execute("SELECT COUNT(payload) FROM events WHERE seq>? AND seq<=?", bounds).fetchone()[0]
                if count != request.through - through:
                    self._degrade()
                    raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
                # Keep the identity even after ACK so a late observation cannot acquire a new sequence.
                db.execute("UPDATE events SET payload=NULL WHERE seq>? AND seq<=?", bounds)
                db.execute("UPDATE cursor SET acknowledged=?", (request.through,))
            return request
        except _STORAGE_ERRORS:
            self._degrade()
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE) from None

    def close(self) -> None:
        if self._writer is not None:
            self._writer.shutdown()
        try:
            if self._db is not None:
                self._db.close()
            if self._directory is not None and not self.degraded:
                (self._directory / "usage.incomplete").unlink()
        except _STORAGE_ERRORS:
            self._degrade()
