"""Verify live config snapshot consistency across readers and refreshes."""

import asyncio
import threading
from pathlib import Path

import pytest

from raven.config import loader
from raven.config.live import LiveConfig, permissions_config


async def test_pinned_snapshot_keeps_raw_and_readability_together(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    reader = LiveConfig(path)
    second = LiveConfig(path)
    path.write_bytes(b'{"value": 1}')
    first_path, first_snapshot = await reader.refresh_async()

    with reader.use_snapshot(first_path, first_snapshot):
        assert second.raw() == {"value": 1}
        assert second.readable()

        path.write_bytes(b"[]")
        next_path, next_snapshot = await reader.refresh_async()
        assert reader.raw() == {"value": 1}
        assert reader.readable()

    with second.use_snapshot(next_path, next_snapshot):
        path.write_bytes(b'{"value": 2}')
        await second.refresh_async()
        assert reader.raw() == second.raw() == {}
        assert not reader.readable()
        assert not second.readable()

    assert second.raw() == {"value": 2}
    assert second.readable()


async def test_delayed_refresh_cannot_replace_newer_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(b'{"value": "old"}')
    reader = LiveConfig(path)
    loop = asyncio.get_running_loop()
    reading = asyncio.Event()
    release = threading.Event()
    read_bytes = Path.read_bytes
    owner = threading.get_ident()

    def delay_old_read(target: Path) -> bytes:
        data = read_bytes(target)
        if target == path and threading.get_ident() != owner and data == b'{"value": "old"}':
            loop.call_soon_threadsafe(reading.set)
            assert release.wait(5), "stale worker read was never released"
        return data

    monkeypatch.setattr(Path, "read_bytes", delay_old_read)
    delayed = asyncio.create_task(reader.refresh_async())
    try:
        await asyncio.wait_for(reading.wait(), timeout=2)
        path.write_bytes(b'{"value": "new"}')
        assert reader.raw() == {"value": "new"}
        assert not delayed.done()
    finally:
        release.set()
        delayed_path, delayed_snapshot = await delayed

    with reader.use_snapshot(delayed_path, delayed_snapshot):
        assert reader.raw() == {"value": "new"}
        assert reader.readable()


async def test_overlapping_refreshes_keep_config_paths_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path_a = tmp_path / "first.json"
    path_b = tmp_path / "second.json"
    path_a.write_bytes(b'{"value":"first","permissions":{"tools":{"read_file":"deny"}}}')
    path_b.write_bytes(b'{"value":"second","permissions":{"tools":{"list_dir":"deny"}}}')
    reader = LiveConfig()
    second = LiveConfig(path_b)
    active_path = path_a
    monkeypatch.setattr(loader, "get_config_path", lambda: active_path)
    loop = asyncio.get_running_loop()
    reading = asyncio.Event()
    release = threading.Event()
    read_bytes = Path.read_bytes

    def delay_first_read(target: Path) -> bytes:
        data = read_bytes(target)
        if target == path_a:
            loop.call_soon_threadsafe(reading.set)
            assert release.wait(5), "first config read was never released"
        return data

    monkeypatch.setattr(Path, "read_bytes", delay_first_read)
    delayed = asyncio.create_task(reader.refresh_async())
    try:
        await asyncio.wait_for(reading.wait(), timeout=2)
        active_path = path_b
        refreshed_b, snapshot_b = await reader.refresh_async()
        assert refreshed_b == path_b
        assert not delayed.done()
    finally:
        release.set()
        refreshed_a, snapshot_a = await delayed

    assert refreshed_a == path_a
    with reader.use_snapshot(refreshed_a, snapshot_a), reader.use_snapshot(refreshed_b, snapshot_b):
        assert reader.get("value") == second.get("value") == "second"
        assert permissions_config(reader).tools == {"list_dir": "deny"}
        active_path = path_a
        assert reader.get("value") == "first"
        assert permissions_config(reader).tools == {"read_file": "deny"}
        assert second.get("value") == "second"

    for path, value, tool in ((path_a, "first", "read_file"), (path_b, "second", "list_dir")):
        path.write_bytes(b'{"permissions":')
        active_path = path
        assert reader.get("value") == value
        assert permissions_config(reader).tools == {tool: "deny"}
        path.write_bytes(b'{"permissions":{"mode":"invalid"}}')
        assert permissions_config(reader).tools == {tool: "deny"}


@pytest.mark.parametrize("torn_first", [True, False])
async def test_torn_refresh_cannot_discard_valid_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, torn_first: bool
) -> None:
    path = tmp_path / "config.json"
    reader = LiveConfig(path)
    valid = b'{"value": "updated"}'
    torn = b'{"value":'
    gates = {data: (asyncio.Event(), threading.Event()) for data in (valid, torn)}
    loop = asyncio.get_running_loop()
    read_bytes = Path.read_bytes

    def delay_read(target: Path) -> bytes:
        data = read_bytes(target)
        if target == path:
            entered, release = gates[data]
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5), "worker read was never released"
        return data

    monkeypatch.setattr(Path, "read_bytes", delay_read)
    tasks = {}
    try:
        for data in (valid, torn):
            path.write_bytes(data)
            tasks[data] = asyncio.create_task(reader.refresh_async())
            await asyncio.wait_for(gates[data][0].wait(), timeout=2)

        first, second = (torn, valid) if torn_first else (valid, torn)
        gates[first][1].set()
        _, first_snapshot = await asyncio.wait_for(tasks[first], timeout=2)
        updated = ({"value": "updated"}, True)
        assert first_snapshot == (({}, False) if torn_first else updated)
        assert not tasks[second].done()
        gates[second][1].set()
        _, second_snapshot = await asyncio.wait_for(tasks[second], timeout=2)
        assert second_snapshot == updated
    finally:
        for _, release in gates.values():
            release.set()
        await asyncio.gather(*tasks.values())

    assert reader.raw() == {"value": "updated"}
    assert reader.readable()


async def test_pinned_snapshot_does_not_leak_to_detached_tasks(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(b'{"value": "old"}')
    reader = LiveConfig(path)
    pinned_path, snapshot = await reader.refresh_async()
    path.write_bytes(b'{"value": "new"}')

    started = asyncio.Event()
    release = asyncio.Event()

    async def detached() -> tuple[object, object]:
        started.set()
        await release.wait()
        return reader.pinned_snapshot(pinned_path), reader.get("value")

    with reader.use_snapshot(pinned_path, snapshot):
        assert reader.get("value") == "old"
        task = asyncio.create_task(detached())
        await started.wait()

    release.set()
    seen_snapshot, seen_value = await task
    assert seen_snapshot is None
    assert seen_value == "new"
    assert reader.get("value") == "new"


async def test_gather_children_share_active_pin_until_scope_exits(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(b'{"value": "old"}')
    reader = LiveConfig(path)
    pinned_path, snapshot = await reader.refresh_async()
    path.write_bytes(b'{"value": "new"}')

    async def read() -> tuple[object, object]:
        return reader.pinned_snapshot(pinned_path), reader.get("value")

    with reader.use_snapshot(pinned_path, snapshot):
        children = await asyncio.gather(read(), read())
        assert children == [(snapshot, "old"), (snapshot, "old")]

    assert await asyncio.gather(read(), read()) == [(None, "new"), (None, "new")]


async def test_keep_updates_the_outer_pin_until_its_scope_exits(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(b'{"value": "old"}')
    reader = LiveConfig(path)
    pinned_path, old_snapshot = await reader.refresh_async()
    path.write_bytes(b'{"value": "new"}')
    _, new_snapshot = await reader.refresh_async()

    with reader.use_snapshot(pinned_path, old_snapshot):
        assert reader.get("value") == "old"
        with reader.use_snapshot(pinned_path, new_snapshot, keep=True):
            assert reader.get("value") == "new"
        assert reader.pinned_snapshot(pinned_path) == new_snapshot
        assert reader.get("value") == "new"

    assert reader.pinned_snapshot(pinned_path) is None
    with reader.use_snapshot(pinned_path, old_snapshot, keep=True):
        assert reader.get("value") == "old"
    assert reader.pinned_snapshot(pinned_path) is None
    assert reader.get("value") == "new"
