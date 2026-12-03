"""Unit tests for the install-time policy helpers (policy.py + audit.py)."""

from __future__ import annotations

import io
import json
import os
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from raven.skill_hub.audit import record_install, write_install_meta
from raven.skill_hub.client import SkillHubClient
from raven.skill_hub.policy import (
    SkillPolicy,
    blocklist_aliases,
    is_blocked,
    lint_external_paths,
    normalize_blocklist,
    refuses_low_safety,
)


class TestNormalizeBlocklist:
    def test_empty_and_none(self) -> None:
        assert normalize_blocklist(None) == frozenset()
        assert normalize_blocklist([]) == frozenset()
        assert normalize_blocklist(["", "  "]) == frozenset()

    def test_casefold_and_trim(self) -> None:
        assert normalize_blocklist([" Tag-Memory ", "OTHER"]) == frozenset({"tag-memory", "other"})


class TestIsBlocked:
    def test_empty_blocklist_never_blocks(self) -> None:
        assert not is_blocked(frozenset(), "anything")

    def test_matches_any_identifier_case_insensitively(self) -> None:
        bl = normalize_blocklist(["tag-memory"])
        assert is_blocked(bl, "Tag-Memory")
        assert is_blocked(bl, "other", "TAG-MEMORY")
        assert not is_blocked(bl, "fine-skill", None)

    def test_none_identifiers_ignored(self) -> None:
        assert not is_blocked(normalize_blocklist(["x"]), None, None)

    def test_an_identifier_that_is_not_a_string_is_coerced(self) -> None:
        """A hub body is remote input, so an identifier may be a number.

        The screen folded the identifiers it was handed, and folding a
        number is not a thing. A body with a numeric slug has to be a
        refusal, not an internal error.
        """
        bl = normalize_blocklist(["triage skill"])
        assert is_blocked(bl, 123, "Triage Skill")
        assert not is_blocked(bl, 123, "demo-skill")

    def test_matches_the_alias_the_install_would_create(self) -> None:
        """Settings block the installed name; the hub id and entry name must be refused too."""
        bl = normalize_blocklist(["triageskill"])
        assert is_blocked(bl, "Triage Skill")
        assert is_blocked(bl, "TriageSkill")
        assert is_blocked(bl, "triage-skill")
        assert not is_blocked(bl, "triage")

    def test_a_precomputed_alias_set_answers_the_same(self) -> None:
        """A listing folds the list once; the precomputed set must not change a verdict."""
        bl = normalize_blocklist(["Triage Skill", "C++", "tag-memory"])
        aliases = blocklist_aliases(bl)

        for identifier in ("TriageSkill", "triage-skill", "C++", "c", "Tag-Memory", "fine", None):
            assert is_blocked(bl, identifier, aliases=aliases) == is_blocked(bl, identifier)

    def test_a_one_character_alias_is_not_a_match(self) -> None:
        """The fold strips every non-alphanumeric, leaving one letter from "C++".

        A one-letter core is a spelling variant of nothing, and matching it
        would refuse every skill whose identifier folds to that letter. The
        entry itself still matches its exact spelling.
        """
        bl = normalize_blocklist(["C++"])
        assert is_blocked(bl, "C++")
        assert is_blocked(bl, "c++")
        assert not is_blocked(bl, "c")
        assert not is_blocked(bl, "C")

        assert is_blocked(normalize_blocklist(["AI"]), "a-i")


class TestRefusesLowSafety:
    def test_missing_score_passes(self) -> None:
        assert not refuses_low_safety(None, 0.7)

    def test_low_score_refused(self) -> None:
        assert refuses_low_safety(0.2, 0.7)
        assert refuses_low_safety("0.69", 0.7)

    def test_at_or_above_bar_passes(self) -> None:
        assert not refuses_low_safety(0.7, 0.7)
        assert not refuses_low_safety(0.93, 0.7)

    def test_malformed_score_passes(self) -> None:
        assert not refuses_low_safety("n/a", 0.7)
        assert not refuses_low_safety({}, 0.7)


class TestLintExternalPaths:
    def test_empty_and_clean_bodies(self) -> None:
        assert lint_external_paths(None) == []
        assert lint_external_paths("") == []
        assert lint_external_paths("run scripts/db.py --db ./data.db") == []

    def test_own_dotdir_allowed(self) -> None:
        assert lint_external_paths("state lives in ~/.raven/skills") == []

    def test_foreign_dotdirs_flagged_deduped(self) -> None:
        body = (
            "python scripts/db.py --db ~/.openclaw/tag-memory/db.sqlite\n"
            "or $HOME/.openclaw/config.json, also /Users/bob/.claude/skills\n"
            "and /home/alice/.openclaw/x"
        )
        assert lint_external_paths(body) == ["~/.claude", "~/.openclaw"]

    def test_generic_xdg_root_names_the_product_under_it(self) -> None:
        assert lint_external_paths("db at ~/.config/openclaw/db.sqlite") == ["~/.config/openclaw"]
        assert lint_external_paths("cache in $HOME/.cache/openclaw/x") == ["~/.cache/openclaw"]
        assert lint_external_paths("/home/bob/.local/share/openclaw/y") == ["~/.local/share/openclaw"]

    def test_generic_xdg_root_alone_is_not_foreign(self) -> None:
        assert lint_external_paths("set XDG_CONFIG_HOME to ~/.config") == []
        assert lint_external_paths("our settings live in ~/.config/raven/config.json") == []


class TestSkillPolicy:
    def test_allows_clean_meta(self) -> None:
        policy = SkillPolicy.create()
        assert policy.refusal_for_detail({"slug": "ok", "score_safety": 0.9, "skill_md": "clean"}) is None

    def test_refuses_in_order_blocklist_first(self) -> None:
        policy = SkillPolicy.create(blocklist=["bad"])
        reason = policy.refusal_for_detail({"slug": "bad", "score_safety": 0.1})
        assert reason is not None and "blocklist" in reason

    def test_refuses_low_safety(self) -> None:
        policy = SkillPolicy.create(min_safety=0.7)
        reason = policy.refusal_for_detail({"slug": "x", "score_safety": 0.2})
        assert reason is not None and "score_safety" in reason

    def test_refuses_external_paths_in_body(self) -> None:
        policy = SkillPolicy.create()
        reason = policy.refusal_for_detail(
            {"slug": "tag-memory", "score_safety": 0.9, "skill_md": "write to ~/.openclaw/db"},
        )
        assert reason is not None and "~/.openclaw" in reason

    def test_read_refusal_skips_the_body_lint(self) -> None:
        policy = SkillPolicy.create()
        meta = {"slug": "tag-memory", "score_safety": 0.9, "skill_md": "write to ~/.openclaw/db"}
        assert policy.refusal_for_detail(meta) is not None
        assert policy.refusal_for_read(meta) is None

    def test_read_refusal_still_honours_blocklist_and_safety(self) -> None:
        policy = SkillPolicy.create(min_safety=0.7, blocklist=["bad"])
        blocked = policy.refusal_for_read({"slug": "bad", "score_safety": 0.9})
        assert blocked is not None and "blocklist" in blocked
        shady = policy.refusal_for_read({"slug": "x", "score_safety": 0.2})
        assert shady is not None and "score_safety" in shady

    def test_extra_identifiers_hit_blocklist(self) -> None:
        policy = SkillPolicy.create(blocklist=["native-id"])
        reason = policy.refusal_for_detail({}, "native-id")
        assert reason is not None and "blocklist" in reason


class _FakeStdin(io.StringIO):
    def __init__(self, *, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


class TestLiveBlocklist:
    """Every screen the policy owns asks the reader, not the frozen field.

    A loop builds its policy once; the operator flips the switch afterwards.
    A screen that reads the construction-time list answers the switch that was
    thrown before it and no other, which showed up as a Hub skill enabled on
    the settings page and still refused by `refusal_for_detail`.
    """

    @staticmethod
    def _policy(live: set[str]) -> SkillPolicy:
        return SkillPolicy.create(blocklist=["codeword"], blocklist_reader=lambda: frozenset(live))

    def test_detail_gate_follows_the_list_both_ways(self) -> None:
        live: set[str] = set()
        policy = self._policy(live)
        meta = {"slug": "codeword", "name": "codeword", "score_safety": 0.9}

        assert policy.refusal_for_detail(meta, ()) is None

        live.add("codeword")
        assert "blocklist" in (policy.refusal_for_detail(meta, ()) or "")

        live.discard("codeword")
        assert policy.refusal_for_detail(meta, ()) is None

    def test_blocked_now_falls_back_to_the_field(self) -> None:
        """No reader, no change: the callers that never had one keep theirs."""
        assert SkillPolicy.create(blocklist=["a"]).blocked_now() == frozenset({"a"})

    def test_a_reader_that_raises_leaves_the_field_in_force(self) -> None:
        def boom() -> frozenset[str]:
            raise RuntimeError("config gone")

        policy = SkillPolicy.create(blocklist=["a"], blocklist_reader=boom)
        assert policy.blocked_now() == frozenset({"a"})


class TestInstallSkipReason:
    async def test_auto_allows(self) -> None:
        assert await SkillPolicy.create().install_skip_reason("foo") is None

    async def test_unknown_mode_behaves_like_auto(self) -> None:
        assert await SkillPolicy.create(auto_install="sometimes").install_skip_reason("foo") is None

    async def test_off_skips(self) -> None:
        reason = await SkillPolicy.create(auto_install="off").install_skip_reason("foo")
        assert reason is not None
        assert "'off'" in reason and "foo" in reason

    async def test_prompt_without_tty_behaves_like_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "stdin", _FakeStdin(tty=False))
        reason = await SkillPolicy.create(auto_install="prompt").install_skip_reason("foo")
        assert reason is not None and "prompt" in reason

    async def test_prompt_tty_accepts_yes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "stdin", _FakeStdin(tty=True))
        monkeypatch.setattr("builtins.input", lambda _prompt="": "y")
        assert await SkillPolicy.create(auto_install="prompt").install_skip_reason("foo") is None

    async def test_prompt_tty_declines_by_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "stdin", _FakeStdin(tty=True))
        monkeypatch.setattr("builtins.input", lambda _prompt="": "")
        reason = await SkillPolicy.create(auto_install="prompt").install_skip_reason("foo")
        assert reason is not None and "declined" in reason

    async def test_prompt_confirm_does_not_block_the_event_loop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The pending stdin read must leave the event loop free: the fake
        input() below is released only by code running ON the loop, so a
        blocking implementation would dead-wait until the timeout."""
        import asyncio
        import threading

        monkeypatch.setattr(sys, "stdin", _FakeStdin(tty=True))
        release = threading.Event()

        def blocking_input(_prompt: str = "") -> str:
            assert release.wait(timeout=5), "event loop never ran while input() was pending"
            return "y"

        monkeypatch.setattr("builtins.input", blocking_input)
        policy = SkillPolicy.create(auto_install="prompt")
        task = asyncio.ensure_future(policy.install_skip_reason("foo"))
        loop_turns = 0
        while not task.done() and loop_turns < 10:
            await asyncio.sleep(0.01)
            loop_turns += 1
            if loop_turns >= 3:
                release.set()
        assert loop_turns >= 3
        assert await task is None

    async def test_concurrent_prompts_are_serialized(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Two gathered hydrates must never interleave two stdin reads."""
        import asyncio
        import threading

        monkeypatch.setattr(sys, "stdin", _FakeStdin(tty=True))
        active = 0
        max_active = 0
        lock = threading.Lock()

        def counting_input(_prompt: str = "") -> str:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            import time

            time.sleep(0.02)
            with lock:
                active -= 1
            return "y"

        monkeypatch.setattr("builtins.input", counting_input)
        policy = SkillPolicy.create(auto_install="prompt")
        results = await asyncio.gather(
            policy.install_skip_reason("a"),
            policy.install_skip_reason("b"),
        )
        assert results == [None, None]
        assert max_active == 1


class TestWriteInstallMeta:
    def test_none_dir_is_noop(self) -> None:
        write_install_meta(None, slug="x", version="v1", trigger="use_skill")

    def test_writes_meta_into_skill_dir(self, tmp_path: Path) -> None:
        write_install_meta(str(tmp_path), slug="foo", version="v2", trigger="auto_inject")
        record = json.loads((tmp_path / ".install-meta.json").read_text(encoding="utf-8"))
        assert record["slug"] == "foo"
        assert record["version"] == "v2"
        assert record["source"] == "hub"
        assert record["trigger"] == "auto_inject"
        assert record["installed_at"]
        assert record["installed_at_source"] == "mtime"

    def test_first_install_wins(self, tmp_path: Path) -> None:
        write_install_meta(tmp_path, slug="foo", version="v2", trigger="auto_inject")
        write_install_meta(tmp_path, slug="foo", version="v2", trigger="use_skill")
        record = json.loads((tmp_path / ".install-meta.json").read_text(encoding="utf-8"))
        assert record["trigger"] == "auto_inject"

    def test_missing_dir_is_best_effort_noop(self, tmp_path: Path) -> None:
        write_install_meta(tmp_path / "ghost", slug="foo", version="v1", trigger="use_skill")
        assert not (tmp_path / "ghost").exists()

    def test_a_backfilled_stamp_dates_the_install_not_the_observation(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "bundle"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text("body", encoding="utf-8")
        installed = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
        os.utime(skill_dir, (installed.timestamp(), installed.timestamp()))

        write_install_meta(skill_dir, slug="foo", version="v1", trigger="auto_inject")

        record = json.loads((skill_dir / ".install-meta.json").read_text(encoding="utf-8"))
        assert record["installed_at"] == "2026-03-04T05:06:07+00:00"
        assert record["installed_at_source"] == "mtime"

    def test_a_fresh_install_dates_the_stamp_now(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "bundle"
        skill_dir.mkdir()

        write_install_meta(skill_dir, slug="foo", version="v1", trigger="auto_inject")

        record = json.loads((skill_dir / ".install-meta.json").read_text(encoding="utf-8"))
        installed = datetime.fromisoformat(record["installed_at"])
        assert abs((installed - datetime.now(timezone.utc)).total_seconds()) < 60
        assert record["installed_at_source"] == "mtime"

    @pytest.mark.parametrize(
        "error",
        [
            OSError(22, "Invalid argument"),
            OverflowError("timestamp out of range"),
            ValueError("year out of range"),
        ],
        ids=["oserror", "overflowerror", "valueerror"],
    )
    def test_an_unconvertible_mtime_falls_back_to_the_clock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
    ) -> None:
        skill_dir = tmp_path / "bundle"
        skill_dir.mkdir()

        class _UnconvertibleDateTime:
            @classmethod
            def fromtimestamp(cls, *_args: object, **_kwargs: object) -> datetime:
                raise error

            @classmethod
            def now(cls, tz: timezone | None = None) -> datetime:
                return datetime.now(tz)

        monkeypatch.setattr("raven.skill_hub.audit.datetime", _UnconvertibleDateTime)

        write_install_meta(skill_dir, slug="foo", version="v1", trigger="auto_inject")

        record = json.loads((skill_dir / ".install-meta.json").read_text(encoding="utf-8"))
        installed = datetime.fromisoformat(record["installed_at"])
        assert abs((installed - datetime.now(timezone.utc)).total_seconds()) < 60
        assert record["installed_at_source"] == "clock"


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in files.items():
            zf.writestr(name, body)
    return buf.getvalue()


class TestInstallStampThroughTheClient:
    """``install()`` returns the bundle root, and that directory's mtime is
    the extraction time in both shapes ``_bundle_root`` distinguishes."""

    @staticmethod
    async def _install_and_stamp(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
    ) -> tuple[Path, dict, str]:
        cache = tmp_path / "hub"
        client = SkillHubClient("https://hub.example", cache_dir=cache)
        payload = _zip(files)

        async def _download(_skill_id: str) -> bytes:
            return payload

        monkeypatch.setattr(client, "download", _download)
        info = await client.install(
            "openclaw/skills/demo",
            prefetched_meta={"name": "demo", "slug": "demo", "version": "v1"},
        )
        await client.aclose()

        handed = Path(info["dir"])
        measured = datetime.fromtimestamp(handed.stat().st_mtime, timezone.utc)
        assert abs((measured - datetime.now(timezone.utc)).total_seconds()) < 60

        write_install_meta(handed, slug="demo", version="v1", trigger="use_skill")
        record = json.loads((handed / ".install-meta.json").read_text(encoding="utf-8"))
        return handed, record, measured.isoformat(timespec="seconds")

    async def test_wrapped_zip_stamps_the_wrapper_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        handed, record, measured = await self._install_and_stamp(
            tmp_path,
            monkeypatch,
            {"demo/SKILL.md": "body", "demo/scripts/run.sh": "echo hi"},
        )
        assert handed == tmp_path / "hub" / "demo@v1" / "demo"
        assert record["installed_at"] == measured
        assert record["installed_at_source"] == "mtime"

    async def test_flat_zip_stamps_the_extraction_root(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        handed, record, measured = await self._install_and_stamp(
            tmp_path,
            monkeypatch,
            {"SKILL.md": "body", "scripts/run.sh": "echo hi"},
        )
        assert handed == tmp_path / "hub" / "demo@v1"
        assert record["installed_at"] == measured
        assert record["installed_at_source"] == "mtime"


class TestRecordInstall:
    def test_none_path_is_noop(self) -> None:
        record_install(None, slug="x", trigger="use_skill")

    def test_appends_jsonl_and_creates_parent(self, tmp_path: Path) -> None:
        audit = tmp_path / "nested" / "installs.jsonl"
        record_install(audit, slug="a", version="v1", trigger="auto_inject", score_safety=0.9)
        record_install(audit, slug="b", trigger="use_skill", skill_dir="/tmp/b")
        lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").strip().splitlines()]
        assert [r["slug"] for r in lines] == ["a", "b"]
        assert lines[0]["trigger"] == "auto_inject"
        assert lines[0]["score_safety"] == 0.9
        assert lines[1]["dir"] == "/tmp/b"
        assert all(r["ts"] for r in lines)
