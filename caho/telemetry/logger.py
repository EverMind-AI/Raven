"""Append-only JSONL telemetry logger for CAHO rounds, tokens, and savings."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from caho.types import TokenUsage


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TelemetryLogger:
    """Writes per-round and per-event telemetry records to ``telemetry.jsonl``."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.work_dir / "telemetry.jsonl"
        self.cumulative_frozen = TokenUsage()
        self.cumulative_meta = TokenUsage()
        self._load_cumulative()

    def _load_cumulative(self) -> None:
        if not self.path.is_file():
            return
        for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("event") in ("round_summary", "round_attempt_rejected"):
                if fu := rec.get("cumulative_frozen_usage"):
                    self.cumulative_frozen = TokenUsage.from_dict(fu)
                if mu := rec.get("cumulative_meta_usage"):
                    self.cumulative_meta = TokenUsage.from_dict(mu)

    def record_usage(self, *, frozen: TokenUsage | None = None, meta: TokenUsage | None = None) -> None:
        if frozen is not None:
            self.cumulative_frozen.add(frozen)
        if meta is not None:
            self.cumulative_meta.add(meta)

    def log_event(self, event: str, payload: dict[str, Any]) -> None:
        entry = {
            "at": _utc_now(),
            "event": event,
            **payload,
            "cumulative_frozen_usage": self.cumulative_frozen.to_dict(),
            "cumulative_meta_usage": self.cumulative_meta.to_dict(),
        }
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
