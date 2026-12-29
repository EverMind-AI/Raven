"""Remembered outcomes of explicit subagent availability probes.

Worth keeping, because for a cli agent the free probe can only answer
"installed" while the failures that matter -- a missing provider credential, a
hard runtime-version gate -- are observable only by running the thing.

Worth invalidating, because a remembered verdict becomes a lie the moment the
configuration it measured changes. Every record therefore carries a digest of the
fields that decide how the agent runs, and a verdict whose digest no longer
matches is treated as absent rather than shown as current. Doing it by digest
rather than by hooking the write path is what also covers a hand-edited
``config.json``, an edit no UI hook would ever see.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args

from loguru import logger

_FILENAME = "subagent_test_state.json"

# Only the fields that decide how the agent runs. `name`, `description`, `preset`
# and `enabled` are deliberately absent: renaming an agent or switching it off and
# on does not change whether it works, so neither may discard a verdict that holds.
_CLI_FIELDS = (
    "command",
    "resume_command",
    "id_source",
    "session_id_pattern",
    "output_pattern",
    "transcript_format",
    "cwd",
    "env",
    "timeout",
)
_OPENAI_FIELDS = ("base_url", "model", "api_key")
# An acp entry declares only how to launch its server; everything else about how
# it runs comes from the handshake. Listed separately rather than folded into the
# cli tuple because falling through to that one would read every field as absent
# and give two different acp agents the same digest -- which would hand agent A's
# remembered verdict to agent B.
_ACP_FIELDS = ("command", "cwd", "env", "ready_timeout_ms", "timeout")

_FIELDS_BY_KIND = {"cli": _CLI_FIELDS, "openai": _OPENAI_FIELDS, "acp": _ACP_FIELDS}


def default_state_path() -> Path:
    from raven.config.loader import get_config_path

    return get_config_path().parent / _FILENAME


RemedyKind = Literal[
    "sign_in",
    "setup",
    "api_key",
    "download",
    "model",
    "billing",
    "quota",
    "network",
    "silent",
    "upgrade",
    "exited",
    "runtime",
    "plan",
    "config",
]
_REMEDY_KINDS: frozenset[str] = frozenset(get_args(RemedyKind))


@dataclass(frozen=True)
class Remedy:
    """What the reader has to do before an agent can answer, as data a page can draw.

    The verdict `probe._refusal_detail` spells out in English for the log, the
    CLI and the TUI, in a form a page can put in its reader's language: which
    kind of fix, and the command that makes it on this machine when one is
    known. The English sentence stays the record; this is the same decision,
    not a second one -- both are made from the one classification, so a page
    and a terminal cannot disagree about what a refusal needs.

    ``sign_in`` and ``setup`` are fixed outside the page, in a terminal;
    ``api_key`` is fixed in the page, since the row is an endpoint and a key.
    ``download`` is ``npx`` failing to fetch the agent (`npx_fetch_failure`):
    fixed in the network, the npm registry or the proxy, with the preset's own
    command as the way to fetch it in a terminal, where nothing times it out --
    and no command at all for a row whose command was edited, since that is
    its operator's execution config (`probe._shipped_command`).

    The rest are the agent's model provider answering and refusing, as the agent
    relayed the provider's own HTTP status: ``model`` (404, the model it is set
    to use is not served -- gone from a free tier, or not found), ``billing``
    (402, no credit), ``quota`` (429, rate-limited or a daily quota spent), and
    ``network`` (the provider could not be reached at all). ``silent`` is the
    one without a reason: the agent kept working past the connect's wait and
    said nothing, and ``command`` is what makes it say why. ``upgrade`` is an
    agent too old to know its own ACP flag; ``exited`` is one that quit and
    left its reason on stderr, which the English detail already carries, and
    whose ``command``, when it has one, clears what that reason names: npm's
    own command for an npx cache entry a cut-off download left incomplete.

    Two are about the agent's own account rather than a provider's answer:
    ``plan`` is an account signed in whose plan does not include the agent, with
    the page that sells one as ``command``, and ``config`` is an agent that
    cannot read its own config file, with the command that says where it is
    wrong.

    ``then`` is what to type once ``command`` is running, for an agent whose fix
    is a step inside it rather than the command itself (`presets.SignIn.then`).

    ``runtime`` is an agent that quit on start because the Node.js it was
    launched with is older than its package declares: ``needs`` is that floor
    and ``found`` the version launched, both measured, and ``command`` the
    upgrade when the Node.js's installer is recognisable
    (`node_runtime.node_too_old`).
    """

    kind: RemedyKind
    command: str | None = None
    then: str | None = None
    needs: str | None = None
    found: str | None = None

    def to_wire(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            **({"command": self.command} if self.command else {}),
            **({"then": self.then} if self.command and self.then else {}),
            **({"needs": self.needs} if self.needs else {}),
            **({"found": self.found} if self.found else {}),
        }

    @classmethod
    def from_wire(cls, raw: Any) -> "Remedy | None":
        """A remembered remedy, or ``None`` for anything that is not one."""
        if not isinstance(raw, dict) or raw.get("kind") not in _REMEDY_KINDS:
            return None
        command = raw.get("command")
        command = command if isinstance(command, str) and command else None
        then = raw.get("then")

        def text(key: str) -> str | None:
            value = raw.get(key)
            return value if isinstance(value, str) and value else None

        return cls(
            raw["kind"],
            command,
            then if command and isinstance(then, str) and then else None,
            needs=text("needs"),
            found=text("found"),
        )


@dataclass(frozen=True)
class LastTest:
    """One remembered verdict, already validated against the current config."""

    ok: bool
    detail: str
    tested_at_ms: int
    remedy: Remedy | None = None


def fingerprint(cfg: Any) -> str:
    """A digest of the fields that decide how this agent runs.

    Truncated because this is a change detector, not a security boundary: a
    collision would at worst surface one stale verdict. ``api_key`` is included
    so that fixing a rejected key clears the old failure, and only the digest is
    ever written, never the key.
    """
    kind = getattr(cfg, "kind", None)
    fields = _FIELDS_BY_KIND.get(kind)
    if fields is None:
        # An unrecognised kind has no field list to read, and defaulting to the
        # cli one would read every field as absent and collapse every such kind
        # onto a single digest. The kind name alone at least keeps them apart.
        # Unreachable through the validated config path; here because this
        # function is duck-typed on its argument.
        payload: dict[str, Any] = {"kind": kind}
    else:
        # Deliberately not including `kind` for a known one: adding a key would
        # change every stored digest and silently discard every remembered
        # verdict on upgrade, and the per-kind field names already differ enough
        # that two kinds cannot collide.
        payload = {name: getattr(cfg, name, None) for name in fields}
        if kind == "acp":
            if reference := getattr(cfg, "raven_model", None):
                payload["raven_model"] = reference.model_dump()
                if getattr(cfg, "raven_model_transport", None) == "gateway":
                    payload["raven_model_transport"] = "gateway"
            elif model := getattr(cfg, "model", None):
                payload["model"] = model
        # A key lent or withdrawn changes what the agent can reach; only when
        # set, so every verdict recorded before the field existed holds.
        if getattr(cfg, "lend_keys", None):
            payload["lend_keys"] = list(cfg.lend_keys)
        # The machine a row of any kind runs on, by the same only-when-set rule.
        for field in ("machine", "remote_cwd"):
            if getattr(cfg, field, None):
                payload[field] = getattr(cfg, field)
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class TestStateStore:
    """One JSON file of remembered verdicts, keyed by source and name.

    Stored as a list rather than a keyed object for the reason
    :mod:`raven.agent.subagent.instances` gives for the same choice: a subagent
    name is an arbitrary user string, and a list needs no key escaping.
    """

    # The name starts with pytest's default `python_classes = Test*` prefix, so
    # importing it into a test module makes the collector try to collect it and warn
    # about the constructor. The name is right for the domain -- it stores test
    # state -- so opt the class out of collection rather than rename it.
    __test__ = False

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or default_state_path()

    def _read(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        rows = raw.get("verdicts") if isinstance(raw, dict) else None
        return [row for row in rows or [] if isinstance(row, dict)]

    def _write(self, rows: list[dict[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "verdicts": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._path)

    def record(
        self, cfg: Any, source: str, *, ok: bool, detail: str, tested_at_ms: int, remedy: Remedy | None = None
    ) -> None:
        """Remember one verdict, replacing any previous one for the same agent.

        Takes the config object rather than a precomputed digest so ``record`` and
        ``load`` cannot drift onto different field sets -- the one failure that
        would make invalidation silently stop working. ``tested_at_ms`` is passed
        in rather than read from the clock here so a test can pin it.
        """
        name = getattr(cfg, "name", "") or ""
        rows = [r for r in self._read() if not (r.get("source") == source and r.get("name") == name)]
        rows.append(
            {
                "source": source,
                "name": name,
                "ok": bool(ok),
                "detail": detail,
                "fingerprint": fingerprint(cfg),
                "testedAtMs": int(tested_at_ms),
                **({"remedy": remedy.to_wire()} if remedy is not None else {}),
            }
        )
        try:
            self._write(rows)
        except OSError as e:  # a remembered verdict is a convenience, never a dependency
            logger.warning("subagent test state write failed (verdict not remembered): {}", e)

    def load(self, entries: Sequence[tuple[Any, str]]) -> dict[str, LastTest]:
        """Verdicts still valid for these ``(config, source)`` pairs, keyed ``"source:name"``.

        A verdict whose fingerprint no longer matches its config is skipped, which
        is the whole invalidation mechanism -- nothing has to delete it.
        """
        rows = {(row.get("source"), row.get("name")): row for row in self._read()}
        found: dict[str, LastTest] = {}
        for cfg, source in entries:
            name = getattr(cfg, "name", "") or ""
            row = rows.get((source, name))
            if row is None or row.get("fingerprint") != fingerprint(cfg):
                continue
            found[f"{source}:{name}"] = LastTest(
                ok=bool(row.get("ok")),
                detail=str(row.get("detail") or ""),
                tested_at_ms=int(row.get("testedAtMs") or 0),
                remedy=Remedy.from_wire(row.get("remedy")),
            )
        return found


__all__ = ["LastTest", "Remedy", "RemedyKind", "TestStateStore", "default_state_path", "fingerprint"]
