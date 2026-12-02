"""L2/L3 — self-evolution e2e: channel weather conversations distil a reusable
agent skill, retrievable through the production recall path.

Several channel-style weather dialogs — each a genuine two-step tool
trajectory (``curl wttr.in`` summary, then a verify query) sharing one
verify-before-report procedure — are written through everos's
``MemoryService`` and flushed so the boundary fires and extraction runs
deterministically (the backend's ``store`` has no flush; that flaky
boundary-by-volume path is covered elsewhere). EverOS extracts a case per
session, clusters them, and distils a single weather skill. We then
assert that:

1. a clustered ``agent_skill`` exists, well-formed, weather-related
   (the authoritative extraction check, mirroring
   ``test_everos_extraction_real_llm``); and
2. the distilled skill is retrievable through the production
   :meth:`EverosBackend.recall` path — the same call ``BackendSkillSource``
   makes to feed the scent menu and ``find_skill`` — returned as ``type==skill``.

everos 1.8 removed the module-level ``everos.service.memorize.memorize``
entry point. The public write use cases are ``MemoryService.add`` (with
``defer_extraction=True``: ingest + buffer, no cut) and
``MemoryService.flush`` (force the boundary), assembled by
``everos.service.build_application``; the two calls replace 1.4's single
``memorize(..., is_final=True)``.

The direct-service ``Application`` owns its memory root for the length of
phase 1 and is closed before phase 2 starts the backend's server: 1.8's
OME engine holds one process-wide file lock per root, so the two cannot
run together.

Assertions are structural + keyword, never exact-string, because LLM
extraction is non-deterministic.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
from collections.abc import AsyncIterator
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from raven.contracts.memory import Memory
from raven.plugins import PluginContext, ServiceLocator
from raven_everos.backend import EverosBackend, _HttpEverosAdapter
from tests.integration.conftest import as_everos_payload

pytestmark = pytest.mark.real_llm

# Descriptive recall query — bare "weather" matches the source cases more
# strongly than the distilled skill; a procedure-style query surfaces the
# skill (and the real agent's query is the user's full, descriptive message).
_RECALL_QUERY = "retrieve and verify the current weather conditions for a city"
_EXPECT_KEYWORDS = ("weather", "wttr", "verify")
# Eight sessions of the same procedure give clustering a strong enough
# signal to reliably mint a weather skill (4 was flaky — the LLM sometimes
# kept the cases as separate size-1 clusters without distilling a skill).
_CITIES = [
    ("Tokyo", "+18C", "Partly cloudy"),
    ("London", "+12C", "Light rain"),
    ("Paris", "+15C", "Sunny"),
    ("Berlin", "+10C", "Overcast"),
    ("Madrid", "+22C", "Clear"),
    ("Oslo", "+3C", "Snow"),
    ("Cairo", "+30C", "Sunny"),
    ("Lima", "+19C", "Cloudy"),
]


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


def _free_tcp_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _backend(tmp_path: Path, *, user_id: str, agent_id: str, base_url: str) -> EverosBackend:
    # Identity comes from the host. Recall below passes agent_id explicitly, so
    # the old `config={"agent_id": ...}` was inert here rather than wrong -- but
    # it is a key the backend now warns about, and nothing reads it.
    be = EverosBackend(
        PluginContext(
            config={"base_url": base_url},
            services=ServiceLocator(workspace=tmp_path, user_id=user_id, agent_id=agent_id),
        )
    )
    assert isinstance(be._adapter, _HttpEverosAdapter), "backend did not bind the HTTP adapter"
    return be


def _weather_session(city: str, temp: str, cond: str, user_id: str) -> list[dict]:
    """A channel weather dialog with a real two-step tool round-trip.

    The same verify-before-report shape across cities is what lets EverOS
    cluster the per-session cases into one reusable weather skill.
    """
    return [
        {"role": "user", "sender_id": user_id, "content": f"What's the weather in {city} right now?"},
        {
            "role": "assistant",
            "content": f"Checking {city} — I'll query wttr.in for a one-line summary.",
            "tool_calls": [
                {
                    "id": f"{city}-1",
                    "type": "function",
                    "function": {"name": "exec", "arguments": f'{{"command": "curl -s wttr.in/{city}?format=3"}}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": f"{city}-1", "content": f"{city}: {cond} {temp}"},
        {
            "role": "assistant",
            "content": "Re-querying condition+temp+wind to verify before reporting.",
            "tool_calls": [
                {
                    "id": f"{city}-2",
                    "type": "function",
                    "function": {
                        "name": "exec",
                        "arguments": f'{{"command": "curl -s wttr.in/{city}?format=%C+%t+%w"}}',
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": f"{city}-2", "content": f"{cond} {temp} 11km/h"},
        {
            "role": "assistant",
            "content": (
                f"It's {cond.lower()} and {temp} in {city}. Procedure: query "
                "wttr.in/<city>?format=3 for a quick summary, then re-query "
                "wttr.in/<city>?format=%C+%t+%w to confirm condition, temperature "
                "and wind before reporting. Always verify with the second query."
            ),
        },
    ]


async def _memorize_weather(service: Any, user_id: str, agent_id: str) -> None:
    """Flush each weather session through everos so extraction runs now."""
    from everos.core.context import resolve_request_id

    for i, (city, temp, cond) in enumerate(_CITIES):
        session_id = f"weather-{city.lower()}-{i}"
        await service.add(
            as_everos_payload(
                session_id,
                _weather_session(city, temp, cond, user_id),
                user_id=user_id,
                agent_id=agent_id,
            ),
            request_id=resolve_request_id(),
            async_mode=False,
            defer_extraction=True,
        )
        await service.flush(session_id=session_id, request_id=resolve_request_id())


async def test_weather_skill_evolves_and_is_recallable(
    l2_runtime: Any,
    ids: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    l2_drain: Any,
) -> None:
    # 1) Drive the channel weather conversations (boundary flushed each turn).
    await _memorize_weather(l2_runtime.service, ids.user_id, ids.agent_id)
    await l2_drain()

    # 2) Authoritative extraction check: a clustered weather skill exists.
    from everos.memory.search.dto import SearchRequest

    data = (await l2_runtime.service.search(SearchRequest(agent_id=ids.agent_id, query=_RECALL_QUERY, top_k=10))).data
    assert data.agent_skills, (
        "expected >=1 clustered agent_skill from the weather demonstrations; "
        "none extracted (prompt/model regression, or clustering changed)"
    )
    skill = max(data.agent_skills, key=lambda s: s.score)
    assert 0.0 <= skill.confidence <= 1.0
    assert 0.0 <= skill.maturity_score <= 1.0
    assert skill.source_case_ids, "skill should reference the cases it clustered from"
    blob = f"{skill.name}\n{skill.description}\n{skill.content}".lower()
    assert any(k in blob for k in _EXPECT_KEYWORDS), (
        f"extracted skill not weather-related; got name={skill.name!r} desc={skill.description[:160]!r}"
    )

    # 3) Retrieve through the production recall path (what BackendSkillSource
    #    uses to feed the scent menu): the distilled skill must come back as
    #    ``type == skill``, not only its source cases.
    #
    #    Close the direct-service application first: everos 1.8's OME engine
    #    takes a single-process lock on the root, so the backend's server
    #    cannot start while it is held.
    await l2_runtime.aclose()
    monkeypatch.setattr("raven_everos.config.everos_root", lambda: tmp_path)
    monkeypatch.setattr("raven_everos.config.everos_owned", lambda: True)
    be = _backend(
        tmp_path,
        user_id=ids.user_id,
        agent_id=ids.agent_id,
        base_url=f"http://127.0.0.1:{_free_tcp_port()}",
    )
    await be.start()
    try:
        hits = await be.recall(_RECALL_QUERY, agent_id=ids.agent_id, top_k=10)
    finally:
        await be.stop()

    assert hits, "production recall returned nothing from the agent track"
    for h in hits:
        assert isinstance(h, Memory)
        assert h.metadata.get("owner_type") == "agent"
        assert h.metadata.get("type") in ("skill", "case")

    skill_hits = [h for h in hits if h.metadata.get("type") == "skill"]
    assert skill_hits, (
        "the distilled weather skill was not surfaced by backend.recall "
        f"(only cases came back: {[h.text[:50] for h in hits]})"
    )
    recalled = " ".join(h.text for h in skill_hits).lower()
    assert any(k in recalled for k in _EXPECT_KEYWORDS), f"recalled skill not weather-related; got:\n{recalled[:400]}"
