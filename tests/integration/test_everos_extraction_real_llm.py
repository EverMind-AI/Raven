"""L2 — everos extraction quality (real LLM, direct service calls).

This layer bypasses the raven_everos backend and drives everos's
``MemoryService`` directly. Each session is written with ``add`` and then
``flush``ed, which forces a boundary so extraction runs deterministically
(the backend's ``store`` has no flush path — that's covered as
boundary-by-volume in the L3 e2e test). It validates that:

- user-track ingestion yields episodes / profiles whose content matches
  the seeded facts;
- repeated agent demonstrations cluster into an ``agent_skill`` whose
  name / description / content match the demonstrated procedure, with
  well-formed confidence / maturity / source_case_ids.

everos 1.8 removed the module-level ``everos.service.memorize.memorize``
entry point: the public write use cases are ``MemoryService.add`` and
``MemoryService.flush``, which the server assembles on an ``Application``
(``everos.service.build_application``). A forced boundary is two calls —
``add`` with ``defer_extraction=True`` ingests and buffers the messages
without cutting, and ``flush`` then cuts the whole buffer with
``is_final=True`` — where 1.4's single ``memorize(..., is_final=True)``
did both.

The runtime is built here rather than through the shared ``everos_env``
fixture: 1.8's OME engine holds a single-process file lock for the whole
life of an ``Application`` (and the backend's server is a separate
long-lived process), so the direct-service application must own its root
without a server already running on it.

Assertions are intentionally **structural + semantic-keyword**, never
exact-string, because LLM extraction is non-deterministic. Tighten the
keyword sets in ``data/everos_skill_corpus.json`` alongside any prompt
changes; promote to an LLM-judge check (``@pytest.mark.llm_judge``) when
stricter fidelity is needed.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from tests.integration.conftest import as_everos_payload

pytestmark = pytest.mark.real_llm


def _secret_set(value: Any) -> bool:
    secret = value.get_secret_value() if hasattr(value, "get_secret_value") else value
    return bool(secret)


@pytest_asyncio.fixture
async def l2_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Any]:
    """An in-process everos ``Application`` over a per-test memory root."""
    pytest.importorskip("everos")

    from everos.config.settings import load_settings, resolve_root

    load_settings.cache_clear()
    real_root = resolve_root()

    monkeypatch.setenv("EVEROS_ROOT", str(tmp_path))
    monkeypatch.setenv("EVEROS_MEMORY__ROOT", str(tmp_path))
    for name in ("everos.toml", "ome.toml"):
        src = real_root / name
        if src.is_file():
            shutil.copy2(src, tmp_path / name)
    if not (tmp_path / "ome.toml").is_file():
        default_ome = files("everos.config") / "default_ome.toml"
        shutil.copyfile(str(default_ome), str(tmp_path / "ome.toml"))

    monkeypatch.setenv("EVEROS_MEMORIZE__MODE", "agent")
    monkeypatch.setenv("EVEROS_BOUNDARY_DETECTION__HARD_MSG_LIMIT", "6")
    load_settings.cache_clear()

    settings = load_settings()
    missing: list[str] = []
    if not _secret_set(settings.llm.api_key) or not settings.llm.base_url:
        missing.append("llm.api_key/base_url")
    if not settings.embedding.model or not _secret_set(settings.embedding.api_key):
        missing.append("embedding.model/api_key")
    if missing:
        load_settings.cache_clear()
        pytest.skip(
            "everos runtime not configured (missing: "
            + ", ".join(missing)
            + "); set them in ~/.everos/everos.toml, a repo-root .env, "
            "or EVEROS_* env vars",
        )

    from everos.service import build_application

    app = build_application(settings)
    await app.start()
    closed = False

    async def _aclose() -> None:
        nonlocal closed
        if not closed:
            closed = True
            await app.aclose()

    try:
        yield SimpleNamespace(root=tmp_path, app=app, service=app.memory, aclose=_aclose)
    finally:
        await _aclose()
        load_settings.cache_clear()


@pytest.fixture
def l2_drain(l2_runtime: Any, pipeline_drain: Any) -> Any:
    """Block until the OME engine is idle AND the cascade queue is drained."""

    async def _wait(*, deadline_seconds: float = 180.0) -> None:
        engine = l2_runtime.app._engine
        async with asyncio.timeout(deadline_seconds):
            while not await engine.wait_idle(timeout=0.5):
                await asyncio.sleep(0.5)
        await pipeline_drain(deadline_seconds=deadline_seconds)

    return _wait


async def _memorize_session(
    service: Any,
    session_id: str,
    messages: list[dict[str, Any]],
    *,
    user_id: str,
    agent_id: str,
) -> tuple[Any, Any]:
    """Flush one session through everos so extraction runs now.

    ``memorize(payload, is_final=True)`` in 1.4 was a single call that
    ingested the messages and forced a boundary. In 1.8 that is ``add``
    with ``defer_extraction=True`` (ingest + buffer, no cut) followed by
    ``flush`` (force the boundary over the whole buffer).
    """
    from everos.core.context import resolve_request_id

    added = await service.add(
        as_everos_payload(session_id, messages, user_id=user_id, agent_id=agent_id),
        request_id=resolve_request_id(),
        async_mode=False,
        defer_extraction=True,
    )
    flushed = await service.flush(
        session_id=session_id,
        request_id=resolve_request_id(),
    )
    return added, flushed


async def _search(
    service: Any,
    *,
    user_id: str | None = None,
    agent_id: str | None = None,
    query: str,
    top_k: int = 10,
) -> Any:
    from everos.memory.search.dto import SearchRequest

    resp = await service.search(
        SearchRequest(
            user_id=user_id,
            agent_id=agent_id,
            query=query,
            top_k=top_k,
        )
    )
    return resp.data


# ---------------------------------------------------------------------------
# User track — episodes / profiles
# ---------------------------------------------------------------------------


async def test_user_memory_extracted_and_matches(
    l2_runtime: Any,
    ids: Any,
    corpus: dict[str, Any],
    l2_drain: Any,
) -> None:
    facts = corpus["user_facts"]
    added, flushed = await _memorize_session(
        l2_runtime.service,
        ids.session,
        facts["messages"],
        user_id=ids.user_id,
        agent_id=ids.agent_id,
    )
    assert added.status in ("extracted", "accumulated")
    assert flushed.status in ("extracted", "no_extraction")
    await l2_drain()

    data = await _search(l2_runtime.service, user_id=ids.user_id, query="what are the user's preferences")

    # Something landed on the user track.
    assert data.episodes or data.profiles, "expected user episodes or profiles"

    blob = " ".join(
        [getattr(e, "summary", "") + " " + getattr(e, "episode", "") for e in data.episodes]
        + [str(p.profile_data) for p in data.profiles]
    ).lower()
    matched = [k for k in facts["expect_keywords"] if k.lower() in blob]
    assert matched, f"recalled user memory matched none of {facts['expect_keywords']}; got: {blob[:300]!r}"


# ---------------------------------------------------------------------------
# Agent track — clustered skills
# ---------------------------------------------------------------------------


async def test_agent_skill_extracted_and_matches(
    l2_runtime: Any,
    ids: Any,
    corpus: dict[str, Any],
    l2_drain: Any,
) -> None:
    demo = corpus["skill_demo"]

    # Repeat the same procedure across sessions so case clustering fires.
    for i, sess in enumerate(demo["sessions"]):
        await _memorize_session(
            l2_runtime.service,
            f"{ids.session}-{i}",
            sess["messages"],
            user_id=ids.user_id,
            agent_id=ids.agent_id,
        )
    await l2_drain()

    data = await _search(l2_runtime.service, agent_id=ids.agent_id, query=demo["query"], top_k=10)

    # 1) Structural — a clustered skill exists and is well-formed.
    assert data.agent_skills, (
        "expected >=1 clustered agent_skill; none extracted. If everos "
        "extraction is correct but slow to cluster, raise the number of "
        "demonstration sessions in the corpus."
    )
    skill = max(data.agent_skills, key=lambda s: s.score)
    assert 0.0 <= skill.confidence <= 1.0
    assert 0.0 <= skill.maturity_score <= 1.0
    assert skill.score > 0.0
    assert skill.source_case_ids, "skill should reference the cases it clustered from"

    # 2) Semantic — name/description/content relate to the demonstrated task.
    blob = f"{skill.name}\n{skill.description}\n{skill.content}".lower()
    matched = [k for k in demo["expect_keywords"] if k.lower() in blob]
    assert matched, (
        f"extracted skill matched none of {demo['expect_keywords']}; "
        f"got name={skill.name!r} desc={skill.description[:160]!r}"
    )


async def test_agent_cases_recorded(
    l2_runtime: Any,
    ids: Any,
    corpus: dict[str, Any],
    l2_drain: Any,
) -> None:
    """Cases are the raw material skills cluster from — assert they land."""
    demo = corpus["skill_demo"]
    for i, sess in enumerate(demo["sessions"]):
        await _memorize_session(
            l2_runtime.service,
            f"{ids.session}-case-{i}",
            sess["messages"],
            user_id=ids.user_id,
            agent_id=ids.agent_id,
        )
    await l2_drain()

    data = await _search(l2_runtime.service, agent_id=ids.agent_id, query=demo["query"], top_k=10)
    assert data.agent_cases or data.agent_skills, (
        "expected agent cases (or already-clustered skills) on the agent track"
    )
    for case in data.agent_cases:
        assert case.task_intent
        assert 0.0 <= case.quality_score <= 1.0
