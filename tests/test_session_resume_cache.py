"""Tests for session tail reads, metadata-only peeks, and the warm resume cache."""

import json
from pathlib import Path

import pytest

from raven.session.manager import SessionManager, read_session_tail


def _write(path: Path, n: int, nl: str = "\n", *, key: str | None = "tui:a") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i} h\u00e9llo"} for i in range(n)]
    meta = {
        "_type": "metadata",
        **({"key": key} if key is not None else {}),
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {"channel": "tui", "chat_id": "a", "title": "T"},
        "last_consolidated": 0,
    }
    lines = [json.dumps(r, ensure_ascii=False) for r in rows] + [json.dumps(meta)]
    path.write_bytes((nl.join(lines) + nl).encode("utf-8"))


def test_tail_slice_total_and_utf8(tmp_path):
    p = tmp_path / "a.jsonl"
    _write(p, 700)
    v = read_session_tail(p, 5)
    assert [m["content"] for m in v.messages][-1] == "m699 h\u00e9llo"
    assert len(v.messages) == 5 and v.total == 700 and v.oldest_index == 695 and v.has_more
    assert v.metadata["title"] == "T"


def test_tail_crlf_small_and_corrupt(tmp_path):
    p = tmp_path / "a.jsonl"
    _write(p, 3, "\r\n")
    v = read_session_tail(p, 50)
    assert len(v.messages) == 3 and not v.has_more and v.total == 3
    with open(p, "ab") as f:
        f.write(b'{"role": "user", "conte\n')
    v2 = read_session_tail(p, 50)
    assert len(v2.messages) == 3 and v2.total == 3 and v2.oldest_index == 0


def test_tail_matches_full_read_with_prefix_corrupt_and_dangling_tool_call(tmp_path):
    from raven.session.manager import read_session_file

    p = tmp_path / "corrupt_repair.jsonl"
    meta = {
        "_type": "metadata",
        "key": "tui:c",
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {"channel": "tui", "chat_id": "c", "title": "C"},
        "last_consolidated": 0,
    }
    lines = [
        json.dumps(meta),
        json.dumps({"role": "user", "content": "m0"}),
        '{"role": "user", "content": "broken json line',
        json.dumps(
            {
                "role": "assistant",
                "content": "call",
                "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "ls", "arguments": "{}"}}],
            }
        ),
        json.dumps({"role": "user", "content": "m1"}),
        json.dumps({"role": "assistant", "content": "m2"}),
        json.dumps({"role": "user", "content": "m3"}),
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    full = read_session_file(p, "tui:c")
    assert full is not None
    tail = read_session_tail(p, 2)
    assert tail is not None
    assert tail.total == len(full.messages)
    assert tail.oldest_index == len(full.messages) - len(tail.messages)
    assert tail.messages == full.messages[tail.oldest_index :]
    assert full.messages[: tail.oldest_index] + tail.messages == full.messages


def test_tail_early_fallback_keeps_the_stored_key(tmp_path, monkeypatch):
    import raven.session.manager as mgr_mod

    seen: list[str] = []

    def _fallback(data, path, key, limit, stamp):
        seen.append(key)
        return None

    monkeypatch.setattr(mgr_mod, "_tail_from_data", _fallback)
    for name, bad_line in (("list", b"[1, 2]"), ("bad_utf8", b'{"role": "user", "content": "\xff"}')):
        p = tmp_path / f"{name}.jsonl"
        _write(p, 2)
        lines = p.read_bytes().split(b"\n")
        lines.insert(-1, bad_line)
        p.write_bytes(b"\n".join(lines))
        assert read_session_tail(p, 2) is None
    assert seen == ["tui:a", "tui:a"]


def test_tail_fallback_keeps_the_stored_key_for_an_unterminated_corrupt_tail(tmp_path):
    p = tmp_path / "a.jsonl"
    _write(p, 3)
    p.write_bytes(p.read_bytes() + b'{"role": "user", "content": "\xff"}')
    v = read_session_tail(p, 2)
    assert v is not None and v.key == "tui:a"
    assert v.total == 3 and len(v.messages) == 2


def test_tail_dangling_tool_call_inside_tail_matches_full_read(tmp_path):
    from raven.session.manager import read_session_file

    p = tmp_path / "tail_repair.jsonl"
    meta = {
        "_type": "metadata",
        "key": "tui:d",
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {"channel": "tui", "chat_id": "d", "title": "D"},
        "last_consolidated": 0,
    }
    lines = [
        json.dumps(meta),
        json.dumps({"role": "user", "content": "m0"}),
        json.dumps({"role": "assistant", "content": "m1"}),
        json.dumps({"role": "user", "content": "m2"}),
        json.dumps(
            {
                "role": "assistant",
                "content": "call",
                "tool_calls": [{"id": "tc2", "type": "function", "function": {"name": "ls", "arguments": "{}"}}],
            }
        ),
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    full = read_session_file(p, "tui:d")
    assert full is not None
    tail = read_session_tail(p, 2)
    assert tail is not None
    assert tail.total == len(full.messages)
    assert tail.oldest_index == len(full.messages) - len(tail.messages)
    assert full.messages[: tail.oldest_index] + tail.messages == full.messages


def test_peek_metadata_reads_newest_record_without_full_parse(tmp_path, monkeypatch):
    import raven.session.manager as mgr_mod

    m = SessionManager(tmp_path)
    p = tmp_path / "sessions" / "tui" / "meta.jsonl"
    _write(p, 50)
    with open(p, "a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "_type": "metadata",
                    "key": "tui:meta",
                    "metadata": {"title": "Updated", "knowledge_bases": ["kb-9"], "reasoning_effort": "max"},
                }
            )
            + "\n"
        )

    def _boom(*_args, **_kwargs):
        raise AssertionError("peek_metadata should not parse the transcript")

    monkeypatch.setattr(mgr_mod, "read_session_file", _boom)
    monkeypatch.setattr(mgr_mod, "_read_session_stream", _boom)
    meta = m.peek_metadata("tui:meta")
    assert meta == {"title": "Updated", "knowledge_bases": ["kb-9"], "reasoning_effort": "max"}
    # Second call hits metadata cache at matching stamp.
    assert m.peek_metadata("tui:meta") == meta


def test_manager_lru_running_pin_reconfigure_and_invalidate(tmp_path):
    m = SessionManager(tmp_path)
    for k in "abc":
        _write(tmp_path / "sessions" / "tui" / f"{k}.jsonl", 10)
    m.configure_resume_cache(2, 4)
    keys = []
    for k in "abc":
        s = m.session_path(f"tui:{k}")
        keys.append(s)
        m._keep_tail(f"tui:{k}", 4, read_session_tail(s, 4))
    assert list(m._tails) == ["tui:b", "tui:c"]  # X=2 evicts the oldest
    m.configure_resume_cache(1, 4)
    assert list(m._tails) == ["tui:c"]  # shrink evicts live
    m.configure_resume_cache(1, 3)
    assert not m._tails  # Y change drops stale tails
    m.is_running = lambda key: key == "tui:a"
    assert m._keep_tail("tui:a", 3, read_session_tail(keys[0], 3)) is False
    assert not m._tails  # running never occupies a warm slot


def test_external_write_invalidates(tmp_path):
    m = SessionManager(tmp_path)
    p = tmp_path / "sessions" / "tui" / "a.jsonl"
    _write(p, 10)
    m.configure_resume_cache(5, 3)
    assert m.peek_tail("tui:a", 3).total == 10
    _write(p, 12)
    assert m.peek_tail("tui:a", 3).total == 12


def test_y_zero_and_x_zero(tmp_path):
    m = SessionManager(tmp_path)
    _write(tmp_path / "sessions" / "tui" / "a.jsonl", 4)
    m.configure_resume_cache(0, 0)
    assert m.warm_recent_tails() == 0
    m.configure_resume_cache(3, 2)
    assert m.warm_recent_tails() == 1 and "tui:a" in m._tails


def test_save_and_metadata_patch_write_through(tmp_path):
    m = SessionManager(tmp_path)
    _write(tmp_path / "sessions" / "tui" / "a.jsonl", 6)
    m.configure_resume_cache(5, 3)
    m._keep_tail("tui:a", 3, read_session_tail(m.session_path("tui:a"), 3))
    assert "tui:a" in m._tails
    s = m.get_or_create("tui:a")
    s.add_message("user", "new")
    m.save(s)
    assert "tui:a" not in m._tails
    m._keep_tail("tui:a", 3, read_session_tail(m.session_path("tui:a"), 3))
    m.append_metadata_patch("tui:a", {"title": "R"})
    assert "tui:a" not in m._tails
    m._keep_tail("tui:a", 3, read_session_tail(m.session_path("tui:a"), 3))
    m.delete("tui:a")
    assert "tui:a" not in m._tails


def test_running_session_is_pinned_in_memory_and_unpins_when_done(tmp_path):
    import raven.session.manager as mod

    m = SessionManager(tmp_path)
    running = {"tui:r0"}
    m.is_running = lambda key: key in running
    first = m.get_or_create("tui:r0")
    for i in range(mod._CACHE_LIMIT + 5):
        m.get_or_create(f"tui:x{i}")
    assert m._cache.get("tui:r0") is first  # pinned while answering
    running.clear()  # turn ended, errored or was cancelled: nothing to clean up
    m.get_or_create("tui:y")
    assert "tui:r0" not in m._cache


def test_non_dict_metadata_reads_as_empty_in_peek_and_tail(tmp_path):
    m = SessionManager(tmp_path)
    for key, bad in (("tui:peek_str", "bad"), ("tui:peek_int", 7)):
        p = m.session_path(key)
        _write(p, 3, key=key)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"_type": "metadata", "key": key, "metadata": bad}) + "\n")
        assert m.peek_metadata(key) == {}
        assert m.peek_metadata(key) == {}
        tail = read_session_tail(p, 2)
        assert tail is not None and tail.metadata == {}
        assert len(tail.messages) == 2 and tail.total == 3

    for key, bad in (("tui:cached_str", "bad"), ("tui:cached_int", 7)):
        p = m.session_path(key)
        _write(p, 3, key=key)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"_type": "metadata", "key": key, "metadata": bad}) + "\n")
        tail = m.peek_tail(key, 2)
        assert tail is not None and tail.metadata == {}
        assert key in m._tails
        assert m.peek_metadata(key) == {}


def test_non_dict_metadata_exact_fallback_reads_as_empty(tmp_path):
    for name, bad in (("str", "bad"), ("int", 7)):
        p = tmp_path / f"{name}.jsonl"
        meta = {
            "_type": "metadata",
            "key": f"tui:{name}",
            "created_at": "2026-01-01T00:00:00",
            "updated_at": "2026-01-01T00:00:00",
            "metadata": bad,
            "last_consolidated": 0,
        }
        lines = [
            json.dumps(meta),
            json.dumps({"role": "user", "content": "m0"}),
            json.dumps(
                {
                    "role": "assistant",
                    "content": "call",
                    "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "ls", "arguments": "{}"}}],
                }
            ),
            json.dumps({"role": "tool", "tool_call_id": "tc1", "name": "ls", "content": "ok"}),
            json.dumps({"role": "user", "content": "m1"}),
            json.dumps({"role": "assistant", "content": "m2"}),
        ]
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tail = read_session_tail(p, 2)
        assert tail is not None and tail.metadata == {}
        assert tail.total == 5 and tail.oldest == 3
        assert [m["content"] for m in tail.messages] == ["m1", "m2"]


def test_non_dict_metadata_scans_as_empty_for_listing_and_patches(tmp_path):
    m = SessionManager(tmp_path)
    p = m.session_path("tui:bad")
    _write(p, 2, key="tui:bad")
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps({"_type": "metadata", "key": "tui:bad", "metadata": "bad"}) + "\n")

    entries = m.list_sessions(channel="tui")
    assert [entry["key"] for entry in entries] == ["tui:bad"]
    assert entries[0]["metadata"] == {}
    assert m.find_most_recent_chat_id("tui") == "bad"
    assert m.append_metadata_patch("tui:bad", {"title": "Patched"}) is True
    assert m.peek_metadata("tui:bad") == {"title": "Patched"}


def test_peek_tail_cached_hit_returns_empty_for_non_positive_limit(tmp_path):
    m = SessionManager(tmp_path)
    p = m.session_path("tui:a")
    _write(p, 5)
    m.configure_resume_cache(5, 3)
    assert m.peek_tail("tui:a", 3).messages[-1]["content"].startswith("m4")
    assert "tui:a" in m._tails
    for limit in (0, -1):
        cached = m.peek_tail("tui:a", limit)
        assert cached is not None
        assert cached.messages == []
        assert cached.total == 5 and cached.oldest == 5 and cached.oldest_index == 5
        assert cached.metadata["title"] == "T"


def test_peek_tail_cold_non_positive_limit_skips_warm_cache(tmp_path):
    m = SessionManager(tmp_path)
    _write(m.session_path("tui:a"), 5)
    _write(m.session_path("tui:b"), 4, key="tui:b")
    m.configure_resume_cache(1, 3)
    first = m.peek_tail("tui:a", 3)
    assert first is not None and first.total == 5
    assert list(m._tails) == ["tui:a"]
    for limit in (0, -1):
        view = m.peek_tail("tui:b", limit)
        assert view is not None and view.messages == []
        assert view.total == 4 and view.oldest == 4 and view.oldest_index == 4
        assert view.metadata["title"] == "T"
        assert list(m._tails) == ["tui:a"]
    positive = m.peek_tail("tui:b", 2)
    assert positive is not None and positive.total == 4 and len(positive.messages) == 2
    assert "tui:b" in m._tails


def test_warm_up_keys_by_the_stored_session_key(tmp_path):
    m = SessionManager(tmp_path, project_slug="-project")
    p = m.session_path("tui:a")
    _write(p, 4)
    assert m.key_from_path(p) != "tui:a"
    m.configure_resume_cache(3, 2)
    assert m.warm_recent_tails() == 1
    assert list(m._tails) == ["tui:a"]


def test_warm_up_uses_the_path_key_for_a_keyless_metadata_record(tmp_path):
    m = SessionManager(tmp_path)
    p = tmp_path / "sessions" / "tui" / "legacy.jsonl"
    _write(p, 4, key=None)
    m.configure_resume_cache(3, 2)
    assert m.warm_recent_tails() == 1
    assert list(m._tails) == ["tui:legacy"]
    view = m.peek_tail("tui:legacy", 2)
    assert view is not None and view.total == 4 and view.metadata["title"] == "T"


def test_warm_recent_does_not_count_a_refused_tail(tmp_path):
    import os

    m = SessionManager(tmp_path)
    older = m.session_path("tui:a")
    newer = m.session_path("tui:b")
    _write(older, 4)
    _write(newer, 4, key="tui:b")
    base = 1_700_000_000_000_000_000
    os.utime(older, ns=(base, base))
    os.utime(newer, ns=(base + 1_000_000_000, base + 1_000_000_000))
    m.configure_resume_cache(1, 2)
    m.is_running = lambda key: key == "tui:b"
    assert m.warm_recent_tails() == 1
    assert list(m._tails) == ["tui:a"]


def test_peek_metadata_reads_an_escaped_type_key(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    p = m.session_path("tui:a")
    _write(p, 2)
    line = (
        '{"\\u005ftype": "metadata", "key": "tui:a", "metadata": {"title": "ESCAPED"}, '
        '"created_at": "2026-01-01T00:00:00"}'
    )
    assert '"_type"' not in line
    p.write_bytes(p.read_bytes() + line.encode() + b"\n")
    assert read_session_file(p, "tui:a").metadata["title"] == "ESCAPED"
    assert m.peek_metadata("tui:a")["title"] == "ESCAPED"


def test_peek_metadata_matches_full_read_on_invalid_utf8(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    terminated = m.session_path("tui:terminated")
    _write(terminated, 3, key="tui:terminated")
    terminated.write_bytes(terminated.read_bytes() + b'{"role": "user", "content": "\xff"}\n')
    assert read_session_file(terminated, "tui:terminated") is None
    assert m.peek_metadata("tui:terminated") is None

    unterminated = m.session_path("tui:unterminated")
    _write(unterminated, 3, key="tui:unterminated")
    unterminated.write_bytes(unterminated.read_bytes() + b'{"role": "user", "content": "\xff"}')
    full = read_session_file(unterminated, "tui:unterminated")
    assert full is not None and full.metadata["title"] == "T"
    meta = m.peek_metadata("tui:unterminated")
    assert meta is not None and meta["title"] == "T"


def test_peek_metadata_skips_damage_before_the_newest_record(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    for name, bad_line in (
        ("bad_utf8", b'{"role": "user", "content": "\xff"}'),
        ("non_dict", b"[1, 2]"),
    ):
        p = m.session_path(f"tui:{name}")
        _write(p, 2, key=f"tui:{name}")
        lines = p.read_bytes().split(b"\n")
        lines.insert(2, bad_line)
        p.write_bytes(b"\n".join(lines))
        assert read_session_file(p, f"tui:{name}") is None
        assert m.peek_metadata(f"tui:{name}")["title"] == "T"


def test_resume_cache_lives_on_the_raven_config_and_is_writable():
    from raven.config.raven import RavenConfig
    from raven.rpc.methods import console

    c = RavenConfig.model_validate({"sessions": {"warmRecent": 3, "resumeTail": 7}})
    assert (c.sessions.warm_recent, c.sessions.resume_tail) == (3, 7)
    assert (
        "sessions.warmRecent" in console._SETTINGS_SIMPLE_KEYS
        and "sessions.resumeTail" in console._SETTINGS_SIMPLE_KEYS
    )


def test_tail_total_matches_full_read_with_braced_malformed_prefix_line(tmp_path):
    from raven.session.manager import read_session_file

    p = tmp_path / "a.jsonl"
    _write(p, 6)
    data = p.read_bytes().split(b"\n")
    data.insert(1, b'{"role": "user", "content": broken}')
    p.write_bytes(b"\n".join(data))
    v = read_session_tail(p, 2)
    full = read_session_file(p, "tui:a")
    assert v.total == len(full.messages) and v.oldest_index == len(full.messages) - 2
    assert v.messages == full.messages[-2:]


def test_tail_invalid_utf8_prefix_matches_full_read(tmp_path):
    from raven.session.manager import read_session_file

    p = tmp_path / "a.jsonl"
    _write(p, 6)
    p.write_bytes(b'{"role": "user", "content": "\xff"}\n' + p.read_bytes())
    v = read_session_tail(p, 2)
    full = read_session_file(p, "tui:a")
    got = (v.total, v.oldest_index) if v else None
    want = (len(full.messages), len(full.messages) - 2) if full else None
    assert got == want


def test_tail_applies_turn_meta_oldest_first(tmp_path):
    p = tmp_path / "a.jsonl"
    _write(p, 2)
    rows = p.read_bytes().decode().splitlines()
    rows[1] = json.dumps({"role": "assistant", "content": "x", "_row_id": "r1"})
    for val in (1, 2):
        rows.append(json.dumps({"_type": "turn_meta", "patches": [{"row_id": "r1", "keys": {"context_used": val}}]}))
    p.write_text("\n".join(rows) + "\n", encoding="utf-8")
    v = read_session_tail(p, 5)
    assert next(m for m in v.messages if m.get("content") == "x")["context_used"] == 2


def test_cache_misses_on_same_size_replacement_and_rejects_stale_fill(tmp_path):
    import os

    m = SessionManager(tmp_path)
    p = m.session_path("tui:a")
    _write(p, 4)
    m.configure_resume_cache(5, 3)
    first = m.peek_tail("tui:a", 3)
    assert "tui:a" in m._tails
    st = os.stat(p)
    other = p.with_name("other.jsonl")
    p.with_name("other.jsonl").write_bytes(p.read_bytes().replace(b"m3", b"zz"))
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(other, p)
    second = m.peek_tail("tui:a", 3)
    assert second.messages[-1]["content"].startswith("zz") and first.messages[-1]["content"].startswith("m3")
    # a read that began before an invalidation cannot fill the cache after it
    epoch = m._epoch
    m.invalidate("tui:a")
    m._tails.clear()
    m._keep_tail("tui:a", 3, read_session_tail(p, 3), epoch)
    assert "tui:a" not in m._tails


def test_keep_tail_caps_rows_at_resume_tail(tmp_path):
    m = SessionManager(tmp_path)
    p = m.session_path("tui:a")
    _write(p, 10)
    m.configure_resume_cache(5, 3)
    m._keep_tail("tui:a", 8, read_session_tail(p, 8))
    limit, view = m._tails["tui:a"]
    assert limit == 3 and len(view.messages) == 3 and view.oldest_index == 7


def test_escaped_tool_calls_key_keeps_tail_and_earlier_page_aligned(tmp_path):
    from raven.session.manager import read_session_file

    p = tmp_path / "a.jsonl"
    _write(p, 6)
    call = (
        r'{"role": "assistant", "content": "c", "tool_\u0063alls": '
        '[{"id": "t1", "type": "function", "function": {"name": "ls", "arguments": "{}"}}]}'
    )
    lines = p.read_bytes().decode().split("\n")
    lines.insert(1, call)
    p.write_bytes("\n".join(lines).encode())
    full = read_session_file(p, "tui:a").messages
    v = read_session_tail(p, 3)
    assert v.total == len(full) and v.messages == full[-3:]
    assert full[v.oldest_index : v.oldest_index + 3] == v.messages


def test_mid_file_bom_line_is_skipped_like_the_full_reader(tmp_path):
    from raven.session.manager import read_session_file

    p = tmp_path / "a.jsonl"
    _write(p, 6)
    lines = p.read_bytes().split(b"\n")
    lines.insert(2, b"\xef\xbb\xbf" + b'{"role": "user", "content": "bom"}')
    p.write_bytes(b"\n".join(lines))
    full = read_session_file(p, "tui:a").messages
    assert all(m["content"] != "bom" for m in full)
    v = read_session_tail(p, 2)
    assert v.total == len(full) and v.messages == full[-2:] and v.oldest_index == len(full) - 2


async def test_mid_file_bom_resume_paging_has_no_gap_or_overlap(tmp_path, monkeypatch):
    from raven.config.raven import RavenConfig
    from raven.config.schema import Config
    from raven.rpc.methods import session as sm
    from raven.session.manager import read_session_file

    cfg = Config()
    cfg.agents.defaults.workspace = str(tmp_path)
    p = tmp_path / "sessions" / "tui" / "20260610_143052_bbbbbb.jsonl"
    _write(p, 8)
    lines = p.read_bytes().split(b"\n")
    lines.insert(2, b"\xef\xbb\xbf" + b'{"role": "user", "content": "bom"}')
    lines[-3] = lines[-3].replace(b"}", b', "context_used": 5}')  # the tail carries a stored reading
    p.write_bytes(b"\n".join(lines))
    monkeypatch.setattr(sm, "load_config", lambda: cfg)
    monkeypatch.setattr(sm, "load_raven_config", lambda: RavenConfig())
    key = "tui:20260610_143052_bbbbbb"
    full = [m["content"] for m in read_session_file(p, key).messages]
    tail = await sm.session_resume({"session_id": key, "limit": 3})
    earlier = await sm.session_resume({"session_id": key, "before": tail["oldest_index"], "limit": 100})
    got = [m["text"] for m in earlier["messages"]] + [m["text"] for m in tail["messages"]]
    assert got == full and tail["total_messages"] == len(full)


async def test_lone_cr_line_endings_keep_resume_paging_aligned(tmp_path, monkeypatch):
    from raven.config.raven import RavenConfig
    from raven.config.schema import Config
    from raven.rpc.methods import session as sm
    from raven.session.manager import read_session_file

    cfg = Config()
    cfg.agents.defaults.workspace = str(tmp_path)
    p = tmp_path / "sessions" / "tui" / "20260610_143052_cccccc.jsonl"
    _write(p, 8)
    lines = p.read_bytes().split(b"\n")
    lines[5] = lines[5].replace(b"}", b', "context_used": 5}')
    lines[6] = lines[6].replace(b"}", b', "context_used": 5}')
    lines[7] = lines[7].replace(b"}", b', "context_used": 5}')  # m7, outside the CR-joined block
    p.write_bytes(b"\n".join(lines[:3]) + b"\r" + b"\r".join(lines[3:7]) + b"\n" + b"\n".join(lines[7:]))
    monkeypatch.setattr(sm, "load_config", lambda: cfg)
    monkeypatch.setattr(sm, "load_raven_config", lambda: RavenConfig())
    key = "tui:20260610_143052_cccccc"
    full = [m["content"] for m in read_session_file(p, key).messages]
    tail = await sm.session_resume({"session_id": key, "limit": 2})
    earlier = await sm.session_resume({"session_id": key, "before": tail["oldest_index"], "limit": 100})
    got = [m["text"] for m in earlier["messages"]] + [m["text"] for m in tail["messages"]]
    assert got == full and tail["total_messages"] == len(full)


def test_mid_file_bom_metadata_line_is_ignored_by_cold_peek_metadata(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    p = m.session_path("tui:a")
    _write(p, 3)
    meta = {"_type": "metadata", "key": "tui:a", "metadata": {"title": "BOM"}, "created_at": "2026-01-01T00:00:00"}
    p.write_bytes(p.read_bytes() + b"\xef\xbb\xbf" + json.dumps(meta).encode() + b"\n")
    assert read_session_file(p, "tui:a").metadata["title"] == "T"
    assert m.peek_metadata("tui:a")["title"] == "T"


def test_nbsp_wrapped_prefix_row_counts_like_the_full_reader(tmp_path):
    from raven.session.manager import read_session_file

    p = tmp_path / "a.jsonl"
    _write(p, 6)
    lines = p.read_bytes().split(b"\n")
    nb = "\u00a0".encode()
    lines[1] = nb + lines[1] + nb
    lines[5] = lines[5].replace(b"}", b', "context_used": 5}')
    p.write_bytes(b"\n".join(lines))
    full = read_session_file(p, "tui:a").messages
    v = read_session_tail(p, 2)
    assert v.total == len(full) and v.oldest_index == len(full) - 2 and v.messages == full[-2:]


def test_peek_metadata_finds_type_key_past_byte_64(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    p = m.session_path("tui:a")
    _write(p, 3)
    meta = {"key": "tui:a", "pad": "x" * 200, "_type": "metadata", "metadata": {"title": "LATE"}}
    meta["created_at"] = "2026-01-01T00:00:00"
    line = json.dumps(meta)
    assert line.index('"_type"') > 64
    p.write_bytes(p.read_bytes() + line.encode() + b"\n")
    assert read_session_file(p, "tui:a").metadata["title"] == "LATE"
    assert m.peek_metadata("tui:a")["title"] == "LATE"


def test_cold_tail_with_prefix_tool_calls_does_not_read_the_transcript_again(tmp_path, monkeypatch):
    from raven.session.manager import read_session_file

    p = tmp_path / "tool_prefix.jsonl"
    meta = {
        "_type": "metadata",
        "key": "tui:tools",
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {"channel": "tui", "chat_id": "tools", "title": "T"},
        "last_consolidated": 0,
    }
    lines = [
        json.dumps(meta),
        json.dumps({"role": "user", "content": "m0"}),
        json.dumps(
            {
                "role": "assistant",
                "content": "call",
                "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "ls", "arguments": "{}"}}],
            }
        ),
        json.dumps({"role": "tool", "tool_call_id": "tc1", "name": "ls", "content": "ok"}),
        json.dumps({"role": "user", "content": "m1"}),
        json.dumps({"role": "assistant", "content": "m2"}),
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    full = read_session_file(p, "tui:tools").messages
    import raven.session.manager as mgr_mod

    def _boom(*_args, **_kwargs):
        raise AssertionError("a cold tail must use the bytes it already read")

    monkeypatch.setattr(mgr_mod, "read_session_file", _boom)
    view = read_session_tail(p, 2)
    assert view is not None
    assert view.total == len(full)
    assert view.oldest_index == len(full) - 2
    assert view.messages == full[-2:]


def test_warm_skips_a_transcript_that_disappears_before_its_stat(tmp_path, monkeypatch):
    m = SessionManager(tmp_path)
    _write(m.session_path("tui:a"), 4)
    gone = m.session_path("tui:gone")
    _write(gone, 4)
    m.configure_resume_cache(5, 2)
    real_stat = Path.stat

    def stat(path_self, *args, **kwargs):
        if path_self.name == "gone.jsonl":
            raise FileNotFoundError(str(path_self))
        return real_stat(path_self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert m.warm_recent_tails() == 1
    assert "tui:a" in m._tails


def test_warm_isolates_a_transcript_that_cannot_be_read(tmp_path, monkeypatch):
    m = SessionManager(tmp_path)
    _write(m.session_path("tui:a"), 4)
    _write(m.session_path("tui:b"), 4)
    import raven.session.manager as mgr_mod

    real_tail = mgr_mod.read_session_tail

    def tail(path, limit):
        if path.name == "b.jsonl":
            raise OSError("vanished")
        return real_tail(path, limit)

    monkeypatch.setattr(mgr_mod, "read_session_tail", tail)
    m.configure_resume_cache(5, 2)
    assert m.warm_recent_tails() == 1
    assert "tui:a" in m._tails


def test_warm_skips_the_subagent_channel_by_its_stored_key(tmp_path):
    m = SessionManager(tmp_path, project_slug="-project")
    for key, text in (("tui:host", "hello"), ("sub:child", "work")):
        session = m.get_or_create(key)
        session.add_message("user", text)
        m.save(session)
    m.configure_resume_cache(10, 2)
    assert m.warm_recent_tails() == 1
    assert "tui:host" in m._tails
    assert "sub:child" not in m._tails


def test_peek_metadata_skips_a_repaired_torn_line(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    p = m.session_path("tui:repaired")
    _write(p, 3, key="tui:repaired")
    with p.open("ab") as f:
        f.write(b'{"role": "user", "content": "\xff"}\n')
        f.write(b"\n")
        f.write(b'{"_type": "repair"}\n')
    full = read_session_file(p, "tui:repaired")
    assert full is not None and full.metadata["title"] == "T"
    meta = m.peek_metadata("tui:repaired")
    assert meta is not None and meta["title"] == "T"


def test_peek_metadata_does_not_excuse_two_torn_lines_with_one_marker(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    p = m.session_path("tui:repaired_two")
    _write(p, 3, key="tui:repaired_two")
    with p.open("ab") as f:
        f.write(b'{"role": "user", "content": "\xff"}\n')
        f.write(b'{"role": "user", "content": "\xff"}\n')
        f.write(b'{"_type": "repair"}\n')
    assert read_session_file(p, "tui:repaired_two") is None
    assert m.peek_metadata("tui:repaired_two") is None


@pytest.mark.parametrize(
    "case",
    [
        "metadata_bad_timestamp_newest",
        "metadata_bad_timestamp_prefix",
        "metadata_nonstring_timestamp_tail",
        "turn_meta_bad_patches_tail",
        "turn_meta_list_patches_tail",
        "turn_meta_bad_patches_prefix",
        "assistant_non_iterable_tool_calls_tail",
    ],
)
def test_tail_matches_full_read_on_malformed_records(tmp_path, case):
    from raven.session.manager import read_session_file

    key = f"tui:{case}"
    meta = {
        "_type": "metadata",
        "key": key,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {"channel": "tui", "chat_id": case, "title": "T"},
        "last_consolidated": 0,
    }
    rows = [
        json.dumps({"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}", "context_used": 10 + i})
        for i in range(6)
    ]
    meta_line = json.dumps(meta)
    if case == "metadata_bad_timestamp_newest":
        lines = rows + [json.dumps({**meta, "created_at": "not a date"})]
    elif case == "metadata_bad_timestamp_prefix":
        lines = [json.dumps({**meta, "created_at": "not a date"}), rows[0], meta_line] + rows[1:]
    elif case == "metadata_nonstring_timestamp_tail":
        lines = rows + [json.dumps({**meta, "created_at": 7})]
    elif case == "turn_meta_bad_patches_tail":
        lines = rows + [meta_line, json.dumps({"_type": "turn_meta", "patches": 5})]
    elif case == "turn_meta_list_patches_tail":
        lines = rows + [meta_line, json.dumps({"_type": "turn_meta", "patches": ["not-a-dict"]})]
    elif case == "turn_meta_bad_patches_prefix":
        lines = rows[:4] + [json.dumps({"_type": "turn_meta", "patches": {"a": 1}}), meta_line] + rows[4:]
    else:
        bad_call = json.dumps({"role": "assistant", "content": "call", "tool_calls": 5, "context_used": 99})
        lines = rows + [meta_line, bad_call]
    p = tmp_path / f"{case}.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert read_session_file(p, key) is None
    assert read_session_tail(p, 2) is None


def test_peek_metadata_matches_full_read_on_bad_metadata_timestamp(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    key = "tui:bad_ts"
    p = m.session_path(key)
    _write(p, 3, key=key)
    with p.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "_type": "metadata",
                    "key": key,
                    "created_at": "not a date",
                    "metadata": {"channel": "tui", "chat_id": "bad_ts", "title": "T"},
                }
            )
            + "\n"
        )
    assert read_session_file(p, key) is None
    assert m.peek_metadata(key) is None


def test_peek_metadata_matches_full_read_on_bad_turn_meta_patches(tmp_path):
    from raven.session.manager import read_session_file

    m = SessionManager(tmp_path)
    for case, patches in (("scalar", 5), ("list", ["not-a-dict"])):
        key = f"tui:bad_turn_meta_{case}"
        p = m.session_path(key)
        _write(p, 3, key=key)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"_type": "turn_meta", "patches": patches}) + "\n")
        assert read_session_file(p, key) is None
        assert m.peek_metadata(key) is None


def test_tail_skips_tagged_records_in_tail_and_prefix(tmp_path):
    from raven.session.manager import read_session_file

    key = "tui:tagged"
    meta = {
        "_type": "metadata",
        "key": key,
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
        "metadata": {"channel": "tui", "chat_id": "tagged", "title": "T"},
        "last_consolidated": 0,
    }
    rows = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(6)]
    lines = [
        json.dumps(rows[0]),
        json.dumps({"_type": "other", "role": "user", "content": "tagged"}),
        json.dumps(rows[1]),
        json.dumps(rows[2]),
        json.dumps(rows[3]),
        json.dumps(rows[4]),
        json.dumps({"_type": "repair"}),
        json.dumps(rows[5]),
        json.dumps(meta),
    ]
    p = tmp_path / "tagged.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    full = read_session_file(p, key)
    assert full is not None
    assert [m["content"] for m in full.messages] == [f"m{i}" for i in range(6)]
    tail = read_session_tail(p, 3)
    assert tail is not None
    assert tail.total == len(full.messages) == 6
    assert tail.oldest_index == 3
    assert tail.messages == full.messages[3:]
