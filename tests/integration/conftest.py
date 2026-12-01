"""Shared fixtures for everos memory integration tests.

These tests drive a **real** everos runtime (real LLM + embedding +
sqlite/lancedb), gated behind the ``real_llm`` marker; they skip when the
runtime isn't configured. Configure via ``~/.everos/everos.toml``, a
repo-root ``.env``, or ``EVEROS_*`` env vars, then::

    uv run pytest tests/integration -m real_llm

Harness design (mirrors everos's own ``tests/e2e/conftest.py``):

- **Full lifespan init.** everos's schema (sqlite tables, lancedb
  indexes) and its OME extraction engine are created by the FastAPI app
  lifespan, not on first service call. The :func:`everos_env` fixture
  drives ``create_app().router.lifespan_context`` so embedded service
  calls (``memorize`` / ``search``) work in-process.
- **Per-test isolation.** ``EVEROS_MEMORY__ROOT`` points at a per-test
  ``tmp_path`` and everos's module-level singletons (writers, pipelines,
  OME engine, llm client, strategy writers) are nulled so each test
  rebuilds against its own store. The fixture is therefore function
  scoped (real init per test — slow + billable, but correct).
- **Async extraction.** ``memorize`` enqueues work the OME engine runs in
  the background; tests must ``await pipeline_drain()`` before searching
  or the just-written memories won't be visible yet.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

_DATA_DIR = Path(__file__).parent / "data"
_CORPUS_PATH = _DATA_DIR / "everos_skill_corpus.json"

# Load a gitignored repo-root ``.env`` so secrets placed there reach both
# everos (via pydantic-settings) and the resolved-settings gate below.
# Real env vars still win — ``load_dotenv`` does not override.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
except ImportError:  # python-dotenv absent — rely on real env vars only
    pass


def _reset_everos_singletons(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop everos's process-level settings cache for the per-test root.

    everos 1.8 keeps its writers, pipelines and OME engine on the application
    object it builds, not in module-level singletons, so there is nothing left
    to null per module. The settings cache is the one process-level value that
    still has to follow ``EVEROS_ROOT``.
    """
    from everos.config.settings import load_settings

    load_settings.cache_clear()


def _missing_runtime_config(settings: Any) -> list[str]:
    """Which everos LLM/embedding fields are unset across *all* config
    sources (``~/.everos/everos.toml`` + ``.env`` + ``EVEROS_*`` env).

    Checking everos's resolved ``Settings`` rather than raw env vars
    means a user who configures models/keys in ``config.toml`` (not env)
    still un-skips the suite. Empty list == runtime ready.
    """
    missing: list[str] = []
    if settings.llm.api_key is None:
        missing.append("llm.api_key")
    if not settings.embedding.model:
        missing.append("embedding.model")
    if settings.embedding.api_key is None:
        missing.append("embedding.api_key")
    return missing


@pytest_asyncio.fixture
async def everos_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Isolated everos store + full lifespan, in the test's event loop.

    Skips when everos isn't installed or its LLM / embedding runtime
    isn't configured (in toml, .env, or env).
    """
    pytest.importorskip("everos")
    # Snapshot the real root BEFORE redirecting, so we can copy config
    # files that carry LLM / embedding credentials into the isolated dir.
    import shutil

    from everos.config.settings import load_settings, resolve_root

    load_settings.cache_clear()
    real_root = resolve_root()

    # Redirect data root to an isolated tmp dir so each test gets a
    # fresh sqlite + lancedb.
    monkeypatch.setenv("EVEROS_ROOT", str(tmp_path))
    monkeypatch.setenv("EVEROS_MEMORY__ROOT", str(tmp_path))

    for name in ("everos.toml", "ome.toml"):
        src = real_root / name
        if src.is_file():
            shutil.copy2(src, tmp_path / name)

    # mode=agent runs both user-memory and agent-memory pipelines.
    monkeypatch.setenv("EVEROS_MEMORIZE__MODE", "agent")
    # Tighten the boundary so the backend's accumulate-only store() path
    # (no is_final flush) still crosses a boundary by volume in L3.
    monkeypatch.setenv("EVEROS_BOUNDARY_DETECTION__HARD_MSG_LIMIT", "6")
    load_settings.cache_clear()

    missing = _missing_runtime_config(load_settings())
    if missing:
        load_settings.cache_clear()
        pytest.skip(
            "everos runtime not configured (missing: "
            + ", ".join(missing)
            + "); set them in ~/.everos/everos.toml, a repo-root .env, "
            "or EVEROS_* env vars",
        )

    _reset_everos_singletons(monkeypatch)

    # Bring up the everos runtime via the production path:
    # EverosBackend.start() ensures the everos server is running.
    from raven.plugins import PluginContext, ServiceLocator
    from raven_everos.backend import EverosBackend

    be = EverosBackend(
        PluginContext(
            config={},
            services=ServiceLocator(workspace=tmp_path, user_id="default", agent_id="default"),
        )
    )
    await be.start()
    try:
        yield SimpleNamespace(root=tmp_path, backend=be)
    finally:
        await be.stop()
        load_settings.cache_clear()


@pytest.fixture
def pipeline_drain() -> Any:
    """Return an async waiter: blocks until the OME engine is idle AND
    the md_change_state cascade queue is fully drained.

    everos extraction is async/background — ``memorize`` returns before
    the strategies (and their md -> lancedb propagation) finish. Call
    ``await pipeline_drain()`` after memorize/store and before search.
    """

    async def _wait(*, deadline_seconds: float = 180.0, interval: float = 0.5) -> None:
        from everos.config.settings import load_settings
        from everos.infra.persistence import MemoryRoot
        from everos.infra.persistence.sqlite import SqliteDatabase, SqliteRepos

        repos = SqliteRepos.over(SqliteDatabase(MemoryRoot.resolve(), load_settings().sqlite))
        async with asyncio.timeout(deadline_seconds):
            while True:
                summary = await repos.md_change_state.queue_summary()
                if summary.pending == 0:
                    return
                await asyncio.sleep(interval)

    return _wait


@pytest.fixture
def ids() -> Any:
    """Fresh identifiers per test for data isolation.

    ``user_id`` / ``agent_id`` are the bare everos owner identities: what
    ``sender_id`` is stamped with on store, what search filters on, and
    what the host passes to ``backend.recall(user_id=...)`` /
    ``recall(agent_id=...)``.
    """
    tag = uuid.uuid4().hex[:8]
    user_id = f"u-{tag}"
    agent_id = f"a-{tag}"
    return SimpleNamespace(
        user_id=user_id,
        agent_id=agent_id,
        session=f"sess-{tag}",
    )


@pytest.fixture(scope="session")
def corpus() -> dict[str, Any]:
    """The seeded conversation corpus (user facts + skill demonstrations)."""
    return json.loads(_CORPUS_PATH.read_text(encoding="utf-8"))


def as_everos_payload(
    session_id: str,
    messages: list[dict[str, Any]],
    *,
    user_id: str,
    agent_id: str,
    base_ts_ms: int | None = None,
) -> dict[str, Any]:
    """Convert AgentLoop-shape messages into the everos memorize payload.

    Stamps ``sender_id`` by role to match everos's owner model (the L2
    direct-service path mirrors what the backend does on L3):
    ``user`` -> ``user_id``; ``assistant`` / ``tool`` -> ``agent_id``.
    So a later search with ``user_id`` / ``agent_id`` finds these rows.
    Passes through ``tool_calls`` / ``tool_call_id`` when present (agent
    case/skill extraction needs real tool round-trips).
    """
    base = base_ts_ms if base_ts_ms is not None else int(time.time() * 1000)
    out: list[dict[str, Any]] = []
    for i, m in enumerate(messages):
        role = m["role"]
        entry: dict[str, Any] = {
            "sender_id": user_id if role == "user" else agent_id,
            "role": role,
            "timestamp": base + i * 1000,
            "content": m["content"],
        }
        if m.get("tool_calls") is not None:
            entry["tool_calls"] = m["tool_calls"]
        if m.get("tool_call_id") is not None:
            entry["tool_call_id"] = m["tool_call_id"]
        out.append(entry)
    return {"session_id": session_id, "messages": out}
