"""Tests for ``raven.config.loader.load_config``.

Covers the migrations that drop / relocate retired blocks from old
configs, plus the default-config fallback path.
"""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from raven.config.loader import CURRENT_CONFIG_VERSION, _stamp_path, drain_migration_notices, load_config


def _write(path: Path, body: dict) -> None:
    path.write_text(json.dumps(body), encoding="utf-8")


def test_missing_file_uses_defaults(tmp_path: Path) -> None:
    """No file → default Config — loader must not raise."""
    cfg = load_config(tmp_path / "does_not_exist.json")
    # AgentDefaults no longer carries the everos field;
    # check a stable default instead.
    assert cfg.agents.defaults.max_tool_iterations == 40


def test_legacy_cron_forward_channels_stripped(tmp_path: Path) -> None:
    """Old configs may still carry ``cron.forward_channels`` (retired with
    trigger-time delivery routing). Nested schema models ignore extra keys,
    so this is not a crash guard — the strip exists so stale keys don't
    linger silently and the one-time migration is logged."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "cron": {
                "forwardChannels": ["*"],
                "forward_channels": ["telegram"],
                "defaultTimezone": "UTC",
            },
        },
    )
    cfg = load_config(p)
    assert cfg.cron.default_timezone == "UTC"
    assert not hasattr(cfg.cron, "forward_channels")


def test_legacy_everos_block_silently_dropped(tmp_path: Path) -> None:
    """Old configs may still carry ``agents.defaults.everos``. The
    migration strips it so model_validate doesn't reject the file."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "agents": {
                "defaults": {
                    "everos": {"enabled": True, "enableSkill": True},
                },
            },
        },
    )
    cfg = load_config(p)
    assert not hasattr(cfg.agents.defaults, "everos")


def test_legacy_everos_skill_light_relocated_under_agents_defaults(
    tmp_path: Path,
) -> None:
    """Old configs put ``everosSkillLight`` under ``agents.defaults``.
    The migration removes it from that location (the new home is under
    ``skillForge.extraction``; see test_config_raven_loader for the
    receiving side)."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "agents": {
                "defaults": {
                    "everosSkillLight": {"enabled": True},
                },
            },
        },
    )
    cfg = load_config(p)
    assert not hasattr(cfg.agents.defaults, "everosSkillLight")
    assert not hasattr(cfg.agents.defaults, "everos_skill_light")


def test_legacy_everos_skill_light_retired_keys_stripped() -> None:
    """everosSkillLight carrying the retired minMessages/minToolCalls must
    relocate to skillForge.extraction with those keys dropped (ExtractionConfig is
    extra='forbid'), while the surviving fields are kept."""
    from raven.config.loader import _migrate_config

    out = _migrate_config(
        {
            "agents": {
                "defaults": {
                    "everosSkillLight": {
                        "enabled": True,
                        "minMessages": 4,
                        "minToolCalls": 2,
                        "maxSkillsTopK": 5,
                    },
                },
            },
        },
        pop_extension_keys=False,
    )
    block = out["skillForge"]["extraction"]
    assert "minMessages" not in block
    assert "minToolCalls" not in block
    assert block["maxSkillsTopK"] == 5
    assert block["enabled"] is True


def test_legacy_everos_skill_light_retired_keys_stripped_snake_case() -> None:
    """snake_case variant (min_messages / min_tool_calls) is stripped too."""
    from raven.config.loader import _migrate_config

    out = _migrate_config(
        {
            "agents": {
                "defaults": {
                    "everos_skill_light": {
                        "min_messages": 4,
                        "min_tool_calls": 2,
                        "enabled": False,
                    },
                },
            },
        },
        pop_extension_keys=False,
    )
    block = out["skillForge"]["extraction"]
    assert "min_messages" not in block
    assert "min_tool_calls" not in block


def test_corrupted_json_falls_back_to_defaults(tmp_path: Path) -> None:
    """A mid-write race can leave the file half-flushed; tolerate it."""
    p = tmp_path / "config.json"
    p.write_text("{this is not json", encoding="utf-8")
    cfg = load_config(p)
    assert cfg.agents.defaults.max_tool_iterations == 40


def test_schema_validation_error_raises(tmp_path: Path) -> None:
    """A user / programmer config error must NOT silently fall back to
    defaults — that masks misconfig as "feature X did nothing"."""
    p = tmp_path / "config.json"
    # ``max_tool_iterations`` is an int — pass a string to force a
    # pydantic ValidationError, which is a ValueError subclass we
    # explicitly re-raise rather than swallow.
    _write(
        p,
        {
            "agents": {"defaults": {"max_tool_iterations": "not-an-int"}},
        },
    )
    with pytest.raises(ValueError, match="schema validation"):
        load_config(p)


def test_read_raw_or_raise_absent_returns_empty(tmp_path: Path) -> None:
    from raven.config.loader import read_raw_or_raise

    assert read_raw_or_raise(tmp_path / "nope.json") == {}


def test_read_raw_or_raise_valid(tmp_path: Path) -> None:
    from raven.config.loader import read_raw_or_raise

    p = tmp_path / "c.json"
    p.write_text('{"a": 1}', encoding="utf-8")
    assert read_raw_or_raise(p) == {"a": 1}


def test_read_raw_or_raise_malformed_raises(tmp_path: Path) -> None:
    from raven.config.loader import ConfigReadError, read_raw_or_raise

    p = tmp_path / "bad.json"
    p.write_text("{  // comment\n}", encoding="utf-8")
    with pytest.raises(ConfigReadError):
        read_raw_or_raise(p)


def test_load_config_malformed_warns_loudly_and_uses_defaults(tmp_path: Path, capsys) -> None:
    from raven.config.loader import load_config
    from raven.config.schema import Config

    p = tmp_path / "bad.json"
    p.write_text("{  // comment\n}", encoding="utf-8")
    cfg = load_config(p)  # must NOT raise (boot resilience)
    assert isinstance(cfg, Config)
    assert "IGNORING" in capsys.readouterr().err  # loud stderr warning, not silent


def test_read_raw_or_raise_empty_file_is_empty_dict(tmp_path: Path) -> None:
    from raven.config.loader import read_raw_or_raise

    p = tmp_path / "empty.json"
    p.write_text("   \n", encoding="utf-8")
    assert read_raw_or_raise(p) == {}  # empty = no data to lose, not malformed


def test_read_raw_or_raise_reads_a_file_that_is_being_published(tmp_path: Path, monkeypatch) -> None:
    """A config that is being published must be read, not refused.

    The writers publish by replacing the file, and a reader that holds the old
    one is refused with a sharing violation on Windows. The read goes through
    the retrying reader, so the refusal is waited out rather than surfacing
    as a read failure -- the file is not broken, it is in flight.
    """
    from raven.config.loader import read_raw_or_raise

    p = tmp_path / "c.json"
    p.write_text('{"a": 1}', encoding="utf-8")

    real_read_text = Path.read_text
    refused = {"count": 0}

    def flaky_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == p and refused["count"] == 0:
            refused["count"] += 1
            raise PermissionError(13, "Permission denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read_text)

    assert read_raw_or_raise(p) == {"a": 1}
    assert refused["count"] == 1


def test_read_raw_or_raise_names_a_held_file_for_what_it_is(tmp_path: Path, monkeypatch) -> None:
    """A file that cannot be read is not a file that will not parse.

    The refusal that outlives the retry is a reader that lost the race for
    good, and the message says so: "not valid JSON" would send the user to
    fix a file that is fine.
    """
    from raven.config.loader import ConfigReadError, read_raw_or_raise

    p = tmp_path / "c.json"
    p.write_text('{"a": 1}', encoding="utf-8")

    def denied_read_text(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", denied_read_text)

    with pytest.raises(ConfigReadError) as excinfo:
        read_raw_or_raise(p)

    assert "not valid JSON" not in str(excinfo.value)
    assert "could not be read" in str(excinfo.value)


def test_read_raw_or_raise_treats_a_vanished_file_as_absent(tmp_path: Path, monkeypatch) -> None:
    """A config that disappears between the check and the read is absent, not broken.

    A writer can remove the file the check just saw, and there is nothing
    left to lose: the read answers ``{}`` the way it does for a file that was
    never there, rather than raising for a path that no longer exists.
    """
    from raven.config.loader import read_raw_or_raise

    p = tmp_path / "c.json"
    p.write_text('{"a": 1}', encoding="utf-8")

    def vanished_read_text(self: Path, *args: object, **kwargs: object) -> str:
        raise FileNotFoundError(self)

    monkeypatch.setattr(Path, "read_text", vanished_read_text)

    assert read_raw_or_raise(p) == {}


def test_a_failed_load_of_another_path_leaves_the_default_cargo_stash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Secret scanning walks candidate config paths through load_config inside
    a try/except; a malformed candidate must drop only its own cargo slices,
    not the default config's -- a reader that just loaded the real file would
    else dispense empty cargo for a credentialed channel."""
    from raven.config.loader import channel_cargo_slice, get_config_path, load_config

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    cfg = get_config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"channels": {"feishu": {"appId": "cli_1"}}}), encoding="utf-8")
    load_config()

    broken = tmp_path / "candidate.json"
    broken.write_text("{ nope", encoding="utf-8")
    load_config(broken)

    assert channel_cargo_slice("feishu").get("appId") == "cli_1"


def test_a_valid_load_of_another_path_leaves_the_default_cargo_stash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A candidate path that parses must keep its cargo to itself: a successful
    load of another file used to clear the default config's slices, so a reader
    that had just loaded the real file dispensed empty cargo for a channel."""
    from raven.config.loader import channel_cargo_slice, get_config_path, load_config

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    cfg = get_config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"channels": {"feishu": {"appId": "cli_1"}}}), encoding="utf-8")
    load_config()

    other = tmp_path / "candidate.json"
    other.write_text(json.dumps({"channels": {"telegram": {"token": "t-other"}}}), encoding="utf-8")
    load_config(other)

    assert channel_cargo_slice("feishu").get("appId") == "cli_1"


def test_read_raw_or_raise_json_null_is_empty_dict(tmp_path: Path) -> None:
    from raven.config.loader import read_raw_or_raise

    p = tmp_path / "null.json"
    p.write_text("null", encoding="utf-8")
    assert read_raw_or_raise(p) == {}  # valid JSON but not an object -> {} (no AttributeError)


def test_config_read_error_is_not_runtimeerror() -> None:
    # Intentional: the CLI write commands wrap ops in `except RuntimeError`
    # (OAuth-refusal etc.); ConfigReadError must NOT be a RuntimeError so a parse
    # error bypasses those and reaches the single run() handler. Do not "fix"
    # this to RuntimeError.
    from raven.config.loader import ConfigReadError

    assert not issubclass(ConfigReadError, RuntimeError)
    assert issubclass(ConfigReadError, Exception)


# ---------------------------------------------------------------------------
# RAVEN_HOME decides where everything lives, including this
# ---------------------------------------------------------------------------


def test_raven_home_moves_the_config_path(tmp_path, monkeypatch) -> None:
    """Five other places already honoured RAVEN_HOME -- the installer, the node
    runtime lookup, the tracing directory, the serve state file and the file
    server -- and this one did not. Setting it gave a split installation: the
    runtime in one place, the configuration in another."""
    from raven.config.loader import get_config_path

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "elsewhere"))

    assert get_config_path() == tmp_path / "elsewhere" / "config.json"


def test_the_runtime_subdirs_follow_it(tmp_path, monkeypatch) -> None:
    """The cron store and the rest hang off the config path's parent, so moving
    the config has to move them with it or the split is only narrower."""
    from raven.config.paths import get_cron_dir

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "elsewhere"))

    assert get_cron_dir() == tmp_path / "elsewhere" / "cron"


def test_an_explicit_path_still_wins(tmp_path, monkeypatch) -> None:
    """`set_config_path` is how a test or a second instance pins one; an
    environment variable must not override a caller who was specific."""
    from raven.config.loader import get_config_path, set_config_path

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "env"))
    explicit = tmp_path / "explicit" / "config.json"
    set_config_path(explicit)
    try:
        assert get_config_path() == explicit
    finally:
        set_config_path(None)  # type: ignore[arg-type]


def test_an_empty_value_is_not_a_home(tmp_path, monkeypatch) -> None:
    """`RAVEN_HOME=` in a shell profile is unset, not "the current directory"."""
    from pathlib import Path

    from raven.config.loader import get_config_path

    monkeypatch.setenv("RAVEN_HOME", "   ")

    assert get_config_path() == Path.home() / ".raven" / "config.json"


def test_home_implements_the_layout_paper(tmp_path, monkeypatch) -> None:
    """raven.home answers with the paper's vocabulary, not its own copies."""
    from pathlib import Path

    from raven import home
    from raven.contracts.path_policy import (
        CONFIG_FILENAME,
        DEFAULT_HOME_DIRNAME,
        HOME_ENV_VAR,
    )

    monkeypatch.setattr(home, "_current_config_path", None)
    monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path))
    assert home.raven_home() == tmp_path
    assert home.get_config_path() == tmp_path / CONFIG_FILENAME
    monkeypatch.setenv(HOME_ENV_VAR, "   ")
    assert home.raven_home() == Path.home() / DEFAULT_HOME_DIRNAME


def test_the_oauth_store_path_has_one_definition(tmp_path, monkeypatch) -> None:
    """The store's path is computed once, in ``raven.home``.

    The writers ask ``config.paths.oauth_dir``; the redaction pass asks
    ``home.oauth_home``. Both have to answer the same path, or a token is
    written into one directory and the reader looks in another -- the failure
    the single definition exists to prevent. The two answers are compared
    here, so moving one of them without the other fails in this file rather
    than in a redaction test that would pass over it.
    """
    from pathlib import Path

    from raven import home
    from raven.config.paths import oauth_dir

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "elsewhere"))
    assert home.oauth_home() == tmp_path / "elsewhere" / "oauth"
    assert oauth_dir() == home.oauth_home()

    monkeypatch.setenv("RAVEN_HOME", "   ")
    assert home.oauth_home() == Path.home() / ".raven" / "oauth"
    assert oauth_dir() == home.oauth_home()


def test_the_workspace_follows_raven_home_too(tmp_path, monkeypatch) -> None:
    """The half that matters most.

    Sessions, uploads, exports and the skill pool live in the workspace. An
    instance pointed at another home that kept the default workspace read and
    wrote the first installation's conversations -- which is the one thing a
    separate home exists to prevent.
    """
    from raven.config.loader import load_config

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "elsewhere"))

    assert load_config().workspace_path == tmp_path / "elsewhere" / "workspace"


def test_both_derivations_of_the_workspace_agree(tmp_path, monkeypatch) -> None:
    """`Config.workspace_path` is not the only one: `get_workspace_path()` is the
    second, and it is what the CLI session commands and `raven onboard` reach
    for. Moving one and not the other is worse than moving neither -- the
    gateway then writes sessions into a tree the CLI does not read."""
    from raven.config.loader import load_config
    from raven.config.paths import get_workspace_path

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "elsewhere"))

    assert get_workspace_path() == tmp_path / "elsewhere" / "workspace"
    assert get_workspace_path() == load_config().workspace_path


def test_a_named_workspace_still_wins_over_the_home(tmp_path, monkeypatch) -> None:
    """Same rule on this side as on the config's: only the default follows."""
    from raven.config.paths import get_workspace_path

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "elsewhere"))

    assert get_workspace_path(str(tmp_path / "mine")) == tmp_path / "mine"


def test_a_configured_workspace_is_used_as_written(tmp_path, monkeypatch) -> None:
    """Only the default follows the home; somebody who named a path meant it."""
    import json

    from raven.config.loader import get_config_path, load_config

    home = tmp_path / "elsewhere"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({"agents": {"defaults": {"workspace": str(tmp_path / "mine")}}}))
    monkeypatch.setenv("RAVEN_HOME", str(home))

    assert get_config_path() == home / "config.json"
    assert load_config().workspace_path == tmp_path / "mine"


def test_bad_config_warns_exactly_once(tmp_path: Path, capsys) -> None:
    """The user-visible bad-config warning fires once per path per process,
    even across repeated ``load_config`` calls (status/doctor load twice)."""
    p = tmp_path / "config.json"
    p.write_text('{"providers": {},}', encoding="utf-8")
    load_config(p)
    load_config(p)
    captured = capsys.readouterr()
    assert (captured.out + captured.err).count("not valid JSON") == 1


def test_bad_config_warns_again_after_recovery(tmp_path: Path, capsys) -> None:
    """bad -> fixed -> bad again must warn on the second breakage.

    The dedup exists to silence repeated loads of the same broken state
    within one command; in a long-lived process (the TUI RPC server calls
    load_config every turn) a permanent suppression would let a later
    re-breakage run silently on defaults forever."""
    p = tmp_path / "config.json"
    p.write_text('{"providers": {},}', encoding="utf-8")
    load_config(p)
    p.write_text("{}", encoding="utf-8")
    load_config(p)
    p.write_text('{"agents": {},}', encoding="utf-8")
    load_config(p)
    captured = capsys.readouterr()
    assert (captured.out + captured.err).count("not valid JSON") == 2


# ── The retired 65536 context-window pin ────────────────────────────────
#
# Pre-0.1.11 bootstraps dumped every schema default to disk, and back then
# ``contextWindowTokens`` defaulted to 65536. A pin outranks the model's real
# window by design, so on upgraded installs that fossil silently caps every
# model at 64k. It is cleared once, under a watermark kept in a sidecar next to
# the config (see ``_stamp_path``) -- the value itself carries no provenance, so
# the watermark is the only thing separating "we planted this" from "the user
# chose this".


def _defaults(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["agents"]["defaults"]


def test_legacy_context_window_pin_is_dropped_and_stamped(tmp_path: Path) -> None:
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536, "model": "anthropic/claude-opus-4-5"}}})

    cfg = load_config(p)

    assert cfg.agents.defaults.context_window_tokens is None
    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert "contextWindowTokens" not in on_disk["agents"]["defaults"]
    # Untouched neighbours: the write is surgical, not a re-dump of the model.
    assert on_disk["agents"]["defaults"]["model"] == "anthropic/claude-opus-4-5"
    # And no key of ours lands in the user's file -- Config is extra='forbid',
    # so a stamp in there is a hard boot failure for any build without it.
    assert set(on_disk) == {"agents"}
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}


def test_legacy_context_window_pin_dropped_in_snake_case_too(tmp_path: Path) -> None:
    """Configs in the wild use either casing; the schema accepts both."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"context_window_tokens": 65536}}})

    assert load_config(p).agents.defaults.context_window_tokens is None
    assert "context_window_tokens" not in _defaults(p)


def test_context_window_pin_survives_once_stamped(tmp_path: Path) -> None:
    """The user's own 65536 is theirs. Same value, same file -- but the stamp
    says this config already had its one pass, so the pin stands.

    The stamp is the literal a shipped build wrote, not ``CURRENT_CONFIG_VERSION``.
    Written from the constant, this precondition moves every time the mark is
    bumped, so it can only ever test the generation it was run under -- which is
    how the re-run below went unnoticed.
    """
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536}}})
    _stamp_path(p).write_text(json.dumps({"version": 1}), encoding="utf-8")

    assert load_config(p).agents.defaults.context_window_tokens == 65536
    assert _defaults(p)["contextWindowTokens"] == 65536


def test_a_later_generation_does_not_reopen_a_migration_already_run(tmp_path: Path) -> None:
    """The user this protects read our own notice and acted on it.

    0.1.11 cleared their fossil and told them: "Put the line back if you did want
    that number". They did. Their stamp says 1. Bumping the mark to 2 for an
    unrelated migration must not delete it a second time -- and must not print
    the same invitation again.
    """
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536, "model": "anthropic/claude-opus-4-5"}}})
    _stamp_path(p).write_text(json.dumps({"version": 1}), encoding="utf-8")

    drain_migration_notices()
    cfg = load_config(p)

    assert cfg.agents.defaults.context_window_tokens == 65536
    assert _defaults(p)["contextWindowTokens"] == 65536
    assert [n for n in drain_migration_notices() if "contextWindowTokens" in n] == []


def test_the_legacy_leaves_migration_rewrites_the_file_once(tmp_path: Path) -> None:
    """A config stamped 3 carries the three leaves the models stopped accepting;
    the floor moves them (or drops them) in the file, tells the user once, and
    stamps 4 so the next load does not look again."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "skillForge": {"skillsDir": "/srv/skills", "massLibraryDb": "/tmp/old.db"},
            "context": {"engine": "legacy"},
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 3}), encoding="utf-8")

    drain_migration_notices()
    load_config(p)

    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert on_disk["skillForge"] == {"localDirs": [{"path": "/srv/skills"}]}
    assert on_disk["context"] == {}
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = drain_migration_notices()
    assert len([n for n in notices if "skillForge." in n or "context.engine" in n]) == 3

    load_config(p)
    assert drain_migration_notices() == []


def test_the_phantom_knobs_migration_strips_both_spellings(tmp_path: Path) -> None:
    """A config stamped 4 may carry the two knobs nothing ever read; the floor
    drops them in the file, tells the user once, and stamps 5."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "agents": {"defaults": {"thinkingBudget": 2048}},
            "tokenWise": {"smartRouting": {"enabled": True}},
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 4}), encoding="utf-8")

    drain_migration_notices()
    load_config(p)

    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert "thinkingBudget" not in on_disk["agents"]["defaults"]
    assert on_disk["tokenWise"] == {}
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = drain_migration_notices()
    assert len([n for n in notices if "thinkingBudget" in n or "smartRouting" in n]) == 2

    load_config(p)
    assert drain_migration_notices() == []


def test_the_vendored_tree_migration_reaims_rows_and_stamps_six(tmp_path: Path) -> None:
    """A config stamped 5 may hold roster rows written against the retired
    ``subagents/`` tree. A row whose name matches the folder's current manifest
    is re-aimed at ``agents/`` (fork-venv interpreter swapped for the running
    one); a row under a name the products no longer use is left byte-identical
    with an orphan notice; rows naming no vendored folder pass through. One
    cleanup hint rides along, and the stamp moves to 6."""
    import sys

    from raven.home import raven_home

    ppt_old = "/Users/someone/.raven/subagents/raven-ppt"
    research_old = "/Users/someone/.raven/subagents/raven-research"
    untouched_cmd = "/usr/local/bin/claude -p {prompt}"
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "subagents": {
                "agents": [
                    {
                        "name": "Raven-PPT",
                        "kind": "acp",
                        "command": f"{ppt_old}/.venv/bin/python {ppt_old}/run.py --acp",
                        "cwd": f"{ppt_old}/",
                        "everos": {"userId": "raven-ppt", "agentId": "raven-ppt"},
                    },
                    {
                        "name": "Raven-Research",
                        "kind": "acp",
                        "command": f"{research_old}/.venv/bin/python {research_old}/run.py --acp",
                    },
                    {
                        "name": "claude-code",
                        "kind": "cli",
                        "command": untouched_cmd,
                        "description": "writes records under subagents/direct like everyone else",
                    },
                ]
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 5}), encoding="utf-8")

    drain_migration_notices()
    load_config(p)

    on_disk = json.loads(p.read_text(encoding="utf-8"))
    rows = on_disk["subagents"]["agents"]
    new_root = raven_home() / "agents" / "raven-ppt"
    assert rows[0]["command"] == f"{sys.executable} {new_root / 'run.py'} --acp"
    assert rows[0]["cwd"] == str(new_root)
    assert rows[0]["everos"] == {"userId": "raven-ppt", "agentId": "raven-ppt"}
    assert rows[1]["command"] == f"{research_old}/.venv/bin/python {research_old}/run.py --acp"
    assert rows[2]["command"] == untouched_cmd
    assert rows[2]["description"] == "writes records under subagents/direct like everyone else"
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = [n for n in drain_migration_notices() if "vendored" in n or "retired" in n]
    assert len(notices) == 3, notices
    assert any("Raven-PPT" in n and "engine wheel" in n for n in notices)
    assert any("Raven-Research" in n and "re-run onboarding" in n for n in notices)
    assert any("can be deleted" in n for n in notices)

    load_config(p)
    assert drain_migration_notices() == []


def test_the_vendored_tree_migration_handles_windows_and_glued_tokens() -> None:
    """Both separators, a ``--flag=path`` glued token and a trailing-separator
    folder path are all recognized; the rewrite is idempotent because the
    result no longer names the old tree."""
    import sys

    from raven.config.loader import _migrate_vendored_tree_rows
    from raven.home import raven_home

    row = {
        "name": "Raven-PPT",
        "kind": "acp",
        "command": (
            "C:\\Users\\x\\.raven\\subagents\\raven-ppt\\.venv\\Scripts\\python.exe "
            "C:\\Users\\x\\.raven\\subagents\\raven-ppt\\run.py "
            "--config=/Users/x/.raven/subagents/raven-ppt/config.json"
        ),
        "cwd": "C:\\Users\\x\\.raven\\subagents\\raven-ppt\\",
    }
    data = {"subagents": {"agents": [row]}}

    assert _migrate_vendored_tree_rows(data) is True
    root = raven_home() / "agents" / "raven-ppt"
    assert row["command"] == f"{sys.executable} {root / 'run.py'} --config={root / 'config.json'}"
    assert row["cwd"] == str(root)
    assert _migrate_vendored_tree_rows(data) is False


def test_the_vendored_tree_migration_refuses_a_space_split_path() -> None:
    """An unquoted space splits a path across tokens; rewriting the fragment
    would weld half a path onto the new root, so the whole row is left alone
    and the notice says to fix it by hand."""
    from raven.config.loader import _migrate_vendored_tree_rows, _migration_notices

    original = "C:\\Users\\John Doe\\.raven\\subagents\\raven-code\\run.py --acp"
    row = {"name": "Raven-Code", "kind": "acp", "command": original}
    data = {"subagents": {"agents": [row]}}

    _migration_notices.clear()
    assert _migrate_vendored_tree_rows(data, notify=True) is False
    assert row["command"] == original
    assert any("by hand" in n for n in _migration_notices), _migration_notices
    _migration_notices.clear()


def test_the_vendored_tree_migration_reads_the_legacy_spellings() -> None:
    """A config from the thirdParty era migrates the same way."""
    import sys

    from raven.config.loader import _migrate_vendored_tree_rows
    from raven.home import raven_home

    old = "/Users/x/.raven/subagents/raven-oncall"
    row = {"name": "Raven-Oncall", "kind": "acp", "command": f"{old}/.venv/bin/python {old}/run.py"}
    data = {"subagents": {"thirdParty": [row]}}

    assert _migrate_vendored_tree_rows(data) is True
    root = raven_home() / "agents" / "raven-oncall"
    assert row["command"] == f"{sys.executable} {root / 'run.py'}"


def test_the_manifest_name_and_engine_tables_match_the_shipped_manifests() -> None:
    """The migration's two hand-written tables are contract-pinned to the real
    manifests, so a product rename cannot silently disarm the name gate.
    ``raven-research`` is pinned to None, never its manifest name: the fork's
    research rows were cli-kind on a different flow, and the product now holds
    the fork's old display name, so a name match there would re-aim exactly
    the rows the gate exists to refuse."""
    from raven.config.loader import _ENGINE_WHEEL_FOLDERS, _VENDORED_MANIFEST_NAMES

    root = Path(__file__).resolve().parent.parent / "agents"
    manifests = {
        folder.name: json.loads((folder / "subagent.json").read_text(encoding="utf-8"))
        for folder in sorted(root.iterdir())
        if (folder / "subagent.json").is_file()
    }
    expected: dict[str, str | None] = {name: m["name"] for name, m in manifests.items()}
    expected["raven-research"] = None
    assert expected == _VENDORED_MANIFEST_NAMES
    assert manifests["raven-research"]["name"] == "Raven-Research"
    assert {name for name, m in manifests.items() if m.get("engine")} == set(_ENGINE_WHEEL_FOLDERS)


def test_the_vendored_tree_migration_swaps_only_the_interpreter_leaf() -> None:
    """A data file that happens to live under the fork's .venv is a path and
    moves like one; only the python leaf becomes the running interpreter."""
    import sys

    from raven.config.loader import _migrate_vendored_tree_rows
    from raven.home import raven_home

    old = "/h/.raven/subagents/raven-code"
    row = {
        "name": "Raven-Code",
        "kind": "acp",
        "command": (
            f"{old}/.venv/bin/python {old}/run.py --cert={old}/.venv/lib/python3.12/site-packages/certifi/cacert.pem"
        ),
    }
    data = {"subagents": {"agents": [row]}}

    assert _migrate_vendored_tree_rows(data) is True
    root = raven_home() / "agents" / "raven-code"
    assert row["command"] == (
        f"{sys.executable} {root / 'run.py'} --cert={root / '.venv/lib/python3.12/site-packages/certifi/cacert.pem'}"
    )


def test_a_row_tangled_across_two_folders_is_left_alone() -> None:
    """No single launcher can serve a row that references two product folders;
    it keeps its bytes and its notice says so."""
    from raven.config.loader import _migrate_vendored_tree_rows, _migration_notices

    row = {
        "name": "Raven-Code",
        "kind": "acp",
        "command": "/h/.raven/subagents/raven-code/run.py",
        "cwd": "/h/.raven/subagents/raven-ppt",
    }
    data = {"subagents": {"agents": [row]}}

    _migration_notices.clear()
    assert _migrate_vendored_tree_rows(data, notify=True) is False
    assert row["command"] == "/h/.raven/subagents/raven-code/run.py"
    assert any("more than one" in n for n in _migration_notices), _migration_notices
    _migration_notices.clear()


def test_a_neighbouring_name_in_prose_does_not_poison_the_verdict() -> None:
    """``raven-designer`` is not ``raven-design``: a prose mention of a longer
    neighbour must not flip a cleanly migratable row to manual."""
    import sys

    from raven.config.loader import _migrate_vendored_tree_rows
    from raven.home import raven_home

    old = "/h/.raven/subagents/raven-code"
    row = {
        "name": "Raven-Code",
        "kind": "acp",
        "command": f"{old}/run.py",
        "description": "see /elsewhere/subagents/raven-designer/x for the unrelated tool",
    }
    data = {"subagents": {"agents": [row]}}

    assert _migrate_vendored_tree_rows(data) is True
    assert row["command"] == str(raven_home() / "agents" / "raven-code" / "run.py")
    assert row["description"] == "see /elsewhere/subagents/raven-designer/x for the unrelated tool"
    assert sys.executable not in row["command"]


def test_an_orphan_only_config_is_stamped_without_being_touched(tmp_path: Path) -> None:
    """A config whose only tree reference is an orphan row (legacy thirdParty
    spelling included) is told once, byte-identical on disk, and still stamps
    6 so the telling never repeats."""
    old = "/Users/someone/.raven/subagents/raven-research"
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "subagents": {
                "thirdParty": [
                    {"name": "Raven-Research", "kind": "acp", "command": f"{old}/run.py"},
                ]
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 5}), encoding="utf-8")
    before = p.read_bytes()

    drain_migration_notices()
    load_config(p)

    assert p.read_bytes() == before
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = [n for n in drain_migration_notices() if "retired" in n]
    assert len(notices) == 1 and "re-run onboarding" in notices[0], notices

    load_config(p)
    assert drain_migration_notices() == []


def test_the_research_rename_migration_renames_the_ng_row(tmp_path: Path) -> None:
    """A config already stamped six may hold the transition-era row name; floor
    seven renames it to the plain name, tells once, and never repeats."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "subagents": {
                "agents": [
                    {"name": "Raven-Research-NG", "kind": "acp", "command": "/opt/agents/raven-research/run.py"},
                    {"name": "claude-code", "kind": "cli", "command": "/usr/local/bin/claude -p {prompt}"},
                ]
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 6}), encoding="utf-8")

    drain_migration_notices()
    load_config(p)

    rows = json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"]
    assert rows[0]["name"] == "Raven-Research"
    assert rows[1]["name"] == "claude-code"
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = [n for n in drain_migration_notices() if "renamed" in n]
    assert len(notices) == 1 and "-NG suffix retired" in notices[0], notices

    load_config(p)
    assert drain_migration_notices() == []


def test_a_blocked_rename_holds_the_stamp_and_completes_once_the_name_frees(tmp_path: Path) -> None:
    """A fork-era row still holding the plain name blocks the rename: two rows
    under one name would make every by-name verb ambiguous. The blocked pass
    holds the stamp at floor six, so the advisory repeats and the rename
    completes on the load after the blocking row is removed."""
    old = "/Users/someone/.raven/subagents/raven-research"
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "subagents": {
                "agents": [
                    {"name": "Raven-Research", "kind": "cli", "command": f"{old}/run.py"},
                    {"name": "Raven-Research-NG", "kind": "acp", "command": "/opt/agents/raven-research/run.py"},
                ]
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 5}), encoding="utf-8")
    before = p.read_bytes()

    drain_migration_notices()
    load_config(p)

    assert p.read_bytes() == before
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": 6}
    notices = drain_migration_notices()
    assert any("cannot be re-aimed" in n for n in notices), notices
    assert any("keeps its transition-era name" in n for n in notices), notices
    assert not any("is renamed" in n for n in notices), notices

    load_config(p)
    repeat = drain_migration_notices()
    assert any("keeps its transition-era name" in n for n in repeat), repeat
    assert not any("cannot be re-aimed" in n for n in repeat), repeat

    body = json.loads(p.read_text(encoding="utf-8"))
    body["subagents"]["agents"] = [r for r in body["subagents"]["agents"] if r["name"] != "Raven-Research"]
    _write(p, body)
    load_config(p)

    rows = json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"]
    assert [r["name"] for r in rows] == ["Raven-Research"]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert any("is renamed" in n for n in drain_migration_notices())

    load_config(p)
    assert drain_migration_notices() == []


def test_a_second_transition_row_blocks_instead_of_minting_a_duplicate() -> None:
    """Two transition rows must not both take the plain name: the first
    renames, the second draws the advisory, whichever alias list it sits in."""
    from raven.config.loader import _migrate_research_rename, _research_rename_pending

    data = {
        "subagents": {
            "agents": [{"name": "Raven-Research-NG", "kind": "acp", "command": "/opt/a/run.py"}],
            "thirdParty": [{"name": "Raven-Research-NG", "kind": "acp", "command": "/opt/b/run.py"}],
        }
    }
    drain_migration_notices()
    assert _migrate_research_rename(data, notify=True) is True
    assert data["subagents"]["agents"][0]["name"] == "Raven-Research"
    assert data["subagents"]["thirdParty"][0]["name"] == "Raven-Research-NG"
    assert _research_rename_pending(data) is True
    notices = drain_migration_notices()
    blocked = [n for n in notices if "keeps its transition-era name" in n]
    assert len(blocked) == 1, notices
    assert "subagents.thirdParty[Raven-Research-NG]" in blocked[0], blocked
    assert "a row in subagents.agents already holds" in blocked[0], blocked
    assert "remove or rename either row" in blocked[0], blocked


def test_the_research_rename_reads_the_snake_case_spelling() -> None:
    """The oldest configs spell the roster ``third_party``; the rename walks
    that list too."""
    from raven.config.loader import _migrate_research_rename

    data = {"subagents": {"third_party": [{"name": "Raven-Research-NG", "kind": "acp", "command": "/opt/a/run.py"}]}}
    assert _migrate_research_rename(data) is True
    assert data["subagents"]["third_party"][0]["name"] == "Raven-Research"


def test_a_stamped_seven_config_keeps_its_transition_row(tmp_path: Path) -> None:
    """A literal stamp of 7 gates the rename off: a user who deliberately
    named a row back stays named back, whatever CURRENT grows to. The house
    lesson of test_context_window_pin_survives_once_stamped: a stamp written
    from CURRENT_CONFIG_VERSION can only ever test the generation it was run
    under."""
    p = tmp_path / "config.json"
    _write(
        p,
        {"subagents": {"agents": [{"name": "Raven-Research-NG", "kind": "acp", "command": "/opt/a/run.py"}]}},
    )
    _stamp_path(p).write_text(json.dumps({"version": 7}), encoding="utf-8")
    before = p.read_bytes()

    drain_migration_notices()
    load_config(p)

    assert p.read_bytes() == before
    assert drain_migration_notices() == []


def test_the_roster_migrations_skip_mangled_sections_instead_of_crashing() -> None:
    """A stamped config can still be hand-mangled afterwards; the migrations
    must leave the shape complaint to the schema rather than crash the load."""
    from raven.config.loader import (
        _migrate_research_rename,
        _migrate_vendored_tree_rows,
        _research_rename_pending,
    )

    for bad in (
        {"subagents": [{"name": "Raven-Research-NG"}]},
        {"subagents": "oops"},
        {"subagents": {"agents": 5}},
        {},
    ):
        assert _migrate_research_rename(bad) is False
        assert _migrate_vendored_tree_rows(bad) is False
        assert _research_rename_pending(bad) is False


def test_the_research_rename_reads_the_legacy_spellings_and_scans_names_across_them() -> None:
    """The rename walks the thirdParty-era aliases too, and the collision scan
    sees a name held in a different alias list than the row it blocks."""
    from raven.config.loader import _migrate_research_rename

    ng = {"name": "Raven-Research-NG", "kind": "acp", "command": "/opt/agents/raven-research/run.py"}
    data = {"subagents": {"thirdParty": [dict(ng)]}}
    assert _migrate_research_rename(data) is True
    assert data["subagents"]["thirdParty"][0]["name"] == "Raven-Research"

    blocked = {
        "subagents": {
            "agents": [{"name": "Raven-Research", "kind": "cli", "command": "/x/subagents/raven-research/run.py"}],
            "thirdParty": [dict(ng)],
        }
    }
    assert _migrate_research_rename(blocked) is False
    assert blocked["subagents"]["thirdParty"][0]["name"] == "Raven-Research-NG"


def test_a_transition_named_row_into_the_tree_is_an_orphan_not_a_reaim() -> None:
    """The research folder allows no re-aim at all: even the transition name
    over a tree path draws the orphan verdict, because the folder's launcher
    cannot serve what the fork's rows asked of it."""
    from raven.config.loader import _row_verdict

    row = {
        "name": "Raven-Research-NG",
        "kind": "acp",
        "command": "/Users/x/.raven/subagents/raven-research/run.py",
    }
    verdict, folders = _row_verdict(row)
    assert verdict == "orphan" and folders == {"raven-research"}


def test_the_provider_migration_survives_a_legacy_top_level_block(tmp_path: Path) -> None:
    """The probe validates a strict ``Config``, and this migration runs before
    the shims that relocate legacy blocks. A config still carrying a top-level
    ``skillRouter`` used to fail the probe, be skipped with a DEBUG line, and be
    stamped anyway -- so it was never retried. It lands on the oldest configs,
    which are the ones most likely to still say ``auto``.
    """
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "agents": {"defaults": {"model": "claude-opus-4-5", "provider": "auto"}},
            "providers": {"anthropic": {"apiKey": "sk-test"}},
            "skillRouter": {"enabled": True},
        },
    )

    assert load_config(p).agents.defaults.provider == "anthropic"
    assert _defaults(p)["provider"] == "anthropic"


def test_a_later_generation_still_runs_its_own_migration(tmp_path: Path) -> None:
    """The other half of the floor: gen-1 configs are behind on gen 2 and must
    pick it up. Without this, "do not re-run the old one" and "never run the new
    one" look identical from the outside.
    """
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "agents": {"defaults": {"model": "claude-opus-4-5", "provider": "auto"}},
            "providers": {"anthropic": {"apiKey": "sk-test"}},
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 1}), encoding="utf-8")

    assert load_config(p).agents.defaults.provider == "anthropic"
    assert _defaults(p)["provider"] == "anthropic"
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}


def test_other_context_window_pins_are_never_touched(tmp_path: Path) -> None:
    """Only the one retired default is a fossil; every other number was typed
    by someone."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 32768}}})

    assert load_config(p).agents.defaults.context_window_tokens == 32768
    assert _defaults(p)["contextWindowTokens"] == 32768


def test_migration_write_back_keeps_extension_blocks(tmp_path: Path) -> None:
    """The mapping ``load_config`` migrates has the extension blocks popped, so
    writing *that* back would delete the user's memory / plugins / skillForge
    sections. Guards the re-read the persist step does instead."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "agents": {"defaults": {"contextWindowTokens": 65536}},
            "memory": {"backend": "everos"},
            "plugins": {"enabled": ["demo"]},
            "skillForge": {"detect_min_tool_calls": 3},
        },
    )

    load_config(p)

    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert on_disk["memory"] == {"backend": "everos"}
    assert on_disk["plugins"] == {"enabled": ["demo"]}
    assert on_disk["skillForge"] == {"detect_min_tool_calls": 3}


def test_migration_write_back_does_not_materialise_defaults(tmp_path: Path) -> None:
    """``save_config`` dumps every default (~8 KB). Using it here would re-plant
    exactly the kind of fossil this migration pulls out."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536, "model": "x/y"}}})

    load_config(p)

    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert set(on_disk["agents"]["defaults"]) == {"model"}
    assert "tools" not in on_disk


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="POSIX directory permissions are not enforced on Windows or for root",
)
def test_migration_is_correct_even_when_the_file_cannot_be_written(tmp_path: Path) -> None:
    """A read-only home must not brick the boot: the in-memory migration is
    what makes the process correct, the write only keeps the file honest."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536}}})
    tmp_path.chmod(0o500)
    try:
        cfg = load_config(p)
    finally:
        tmp_path.chmod(0o700)

    assert cfg.agents.defaults.context_window_tokens is None
    assert _defaults(p)["contextWindowTokens"] == 65536


def test_migration_notice_is_told_once_per_process(tmp_path: Path) -> None:
    """Several loads per command (status and doctor do; the RPC server reloads
    every turn) owe the user one telling."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536}}})

    drain_migration_notices()
    load_config(p)
    load_config(p)
    notices = drain_migration_notices()

    assert len(notices) == 1
    assert "contextWindowTokens" in notices[0]
    assert drain_migration_notices() == []


def test_no_notice_when_nothing_was_migrated(tmp_path: Path) -> None:
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"model": "x/y"}}})

    drain_migration_notices()
    load_config(p)

    assert drain_migration_notices() == []


def test_config_without_the_fossil_is_left_byte_identical(tmp_path: Path) -> None:
    """The stamp lands only on a file we actually edited. Commands like
    ``provider use`` promise to leave the config alone when they decide not to
    act, and a load-time stamp would quietly break that promise for everyone."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"model": "x/y"}}})
    before = p.read_bytes()

    load_config(p)

    assert p.read_bytes() == before


def test_the_stamp_never_lands_in_the_user_config(tmp_path: Path) -> None:
    """``Config`` is ``extra='forbid'`` and ``load_config`` raises rather than
    falling back, so a key this build knows and an older one does not is a hard
    boot failure for the older build -- a reverted release, a pinned version, or
    a second checkout sharing the same ~/.raven. The watermark is ours to keep in
    a sidecar, not the user's file."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536}}})

    load_config(p)

    assert "configVersion" not in json.loads(p.read_text(encoding="utf-8"))
    assert _stamp_path(p).exists()


def test_a_clean_config_is_stamped_without_being_touched(tmp_path: Path) -> None:
    """Nothing to remove still stamps: the sidecar is ours, so writing it costs
    the user nothing and closes the hole where a 65536 they set by hand later
    would be mistaken for the fossil."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"model": "x/y"}}})
    before = p.read_bytes()

    load_config(p)

    assert p.read_bytes() == before
    assert _stamp_path(p).exists()

    # Their own 65536, set after the stamp, is theirs.
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536}}})
    assert load_config(p).agents.defaults.context_window_tokens == 65536


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes are not available on Windows")
def test_migration_preserves_the_config_file_mode(tmp_path: Path) -> None:
    """``os.replace`` swaps the inode, so a replacing writer owns the mode of
    what it puts there. config.json holds providers.*.apiKey -- a user who
    tightened it to owner-only must not have it widened behind their back."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "agents": {"defaults": {"contextWindowTokens": 65536}},
            "providers": {"anthropic": {"apiKey": "sk-secret"}},
        },
    )
    p.chmod(0o600)

    load_config(p)

    assert p.stat().st_mode & 0o777 == 0o600


def test_migration_rewrite_is_locked_and_leaves_no_residue(tmp_path: Path) -> None:
    """The persist pass rides the locked atomic door (``raven.utils.atomic_io``):
    concurrent migrators serialize on the config's sidecar lock, so the
    process-scoped ``config.json.migrating.<pid>`` temp name the old hand-rolled
    replace needed is gone. Only the config, its stamp and the lock anchors may
    be left behind."""
    p = tmp_path / "config.json"
    _write(p, {"agents": {"defaults": {"contextWindowTokens": 65536}}})

    load_config(p)

    data = json.loads(p.read_text(encoding="utf-8"))
    assert "contextWindowTokens" not in data.get("agents", {}).get("defaults", {})
    leftovers = sorted(f.name for f in tmp_path.iterdir())
    assert leftovers == [".lock", "config.json", "config.migrations.json"]


def test_save_config_writes_only_what_differs_from_the_defaults(tmp_path: Path) -> None:
    """A dump of everything is lossless on reload, but it freezes today's
    defaults into the user's file -- and then a default we improve later never
    reaches anyone who already has one. `contextWindowTokens: 65536` got there
    exactly this way."""
    from raven.config.loader import save_config
    from raven.config.schema import Config

    p = tmp_path / "config.json"
    save_config(Config(), p)

    assert json.loads(p.read_text(encoding="utf-8")) == {}
    assert p.stat().st_size < 100


def test_save_config_keeps_every_value_the_user_chose(tmp_path: Path) -> None:
    from raven.config.loader import save_config
    from raven.config.schema import Config

    p = tmp_path / "config.json"
    chosen = Config.model_validate(
        {"agents": {"defaults": {"model": "x/y"}}, "providers": {"anthropic": {"apiKey": "sk-a"}}}
    )
    save_config(chosen, p)

    written = json.loads(p.read_text(encoding="utf-8"))
    assert written == {"agents": {"defaults": {"model": "x/y"}}, "providers": {"anthropic": {"apiKey": "sk-a"}}}
    # And it reloads to the same config: dropping a value equal to its default
    # is what makes this lossless.
    reloaded = load_config(p)
    assert reloaded.agents.defaults.model == "x/y"
    assert reloaded.providers.get("anthropic").api_key == "sk-a"
    assert reloaded.agents.defaults.max_tool_iterations == Config().agents.defaults.max_tool_iterations


# ── The implicit provider ───────────────────────────────────────────────


def test_an_auto_provider_is_written_down_as_what_it_resolved_to(tmp_path: Path) -> None:
    """``auto`` never detected anything: a bare id walked PROVIDERS in registry
    order and took the first configured claimant, so `gpt-4.1` went to
    openrouter over openai on an array index. The migration writes down the same
    answer -- behaviour unchanged, but now readable and arguable."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "providers": {"anthropic": {"apiKey": "sk-a"}, "openrouter": {"apiKey": "sk-o"}},
            "agents": {"defaults": {"model": "gpt-4.1", "provider": "auto"}},
        },
    )

    assert load_config(p).agents.defaults.provider == "openrouter"
    assert json.loads(p.read_text(encoding="utf-8"))["agents"]["defaults"]["provider"] == "openrouter"


def test_an_absent_provider_is_migrated_too(tmp_path: Path) -> None:
    """Absent meant auto -- the field defaulted to it."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "providers": {"anthropic": {"apiKey": "sk-a"}},
            "agents": {"defaults": {"model": "claude-opus-4-5"}},
        },
    )

    assert load_config(p).agents.defaults.provider == "anthropic"


def test_an_explicit_provider_is_never_rewritten(tmp_path: Path) -> None:
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "providers": {"anthropic": {"apiKey": "sk-a"}, "openrouter": {"apiKey": "sk-o"}},
            "agents": {"defaults": {"model": "gpt-4.1", "provider": "anthropic"}},
        },
    )
    before = p.read_bytes()

    assert load_config(p).agents.defaults.provider == "anthropic"
    assert p.read_bytes() == before


def test_a_provider_that_cannot_be_resolved_is_left_blank(tmp_path: Path) -> None:
    """No configured provider serves that model. Filling the blank with a vendor
    picked to have something there is the guess this whole change removes; an
    empty provider is reported where it is used instead."""
    p = tmp_path / "config.json"
    _write(p, {"providers": {}, "agents": {"defaults": {"model": "some/unknown-model", "provider": "auto"}}})

    assert load_config(p).agents.defaults.provider in ("", "auto")
    assert json.loads(p.read_text(encoding="utf-8"))["agents"]["defaults"]["provider"] == "auto"


def test_the_retired_gateway_web_table_is_dropped_once_with_a_notice():
    """The shim is version-gated like its neighbours: a config behind the floor
    loses the table (in memory and, via _persist_migrations, on disk) and hears
    about it once; a config already at the floor is left alone."""
    from raven.config import loader

    loader._migration_notices.clear()
    data = {"gateway": {"web": {"enabled": True}, "port": 1}}
    loader._migrate_config(data, from_version=2)
    assert "web" not in data["gateway"] and data["gateway"]["port"] == 1
    notices = loader.drain_migration_notices()
    assert len(notices) == 1 and "gateway.web" in notices[0]

    untouched = {"gateway": {"web": {"enabled": True}}}
    loader._migrate_config(untouched, from_version=3)
    assert "web" in untouched["gateway"]
    assert loader.drain_migration_notices() == []


def test_the_retired_deep_research_section_goes_and_its_disabled_entry_stays():
    """Behind the floor a config loses the tool's section and hears about it
    once; its disabled-tools entry stays, because that list is the general name
    denylist and a plugin tool may carry the name; a second pass over the same
    dict has nothing left to say; a config at the floor keeps the lot.

    The floors are literals, not ``CURRENT_CONFIG_VERSION``: written from the
    constant they would move with every bump and only ever test the generation
    they were run under (the lesson of
    test_context_window_pin_survives_once_stamped).
    """
    from raven.config import loader

    loader._migration_notices.clear()
    data = {
        "tools": {
            "deepResearch": {"apiKey": "sk-test"},
            "disabledTools": ["deep_research", "exec"],
            "webSearch": {"provider": "serper"},
        },
        "providers": {"anthropic": {"apiKey": "sk-a"}},
    }
    loader._migrate_config(data, from_version=9)

    assert "deepResearch" not in data["tools"]
    assert data["tools"]["disabledTools"] == ["deep_research", "exec"]
    assert data["tools"]["webSearch"] == {"provider": "serper"}
    assert data["providers"] == {"anthropic": {"apiKey": "sk-a"}}
    notices = loader.drain_migration_notices()
    assert len(notices) == 1 and "tools.deepResearch" in notices[0], notices

    loader._migrate_config(data, from_version=9)
    assert data["tools"] == {"disabledTools": ["deep_research", "exec"], "webSearch": {"provider": "serper"}}
    assert loader.drain_migration_notices() == []

    untouched = {"tools": {"deepResearch": {"apiKey": "sk-test"}, "disabledTools": ["deep_research"]}}
    loader._migrate_config(untouched, from_version=10)
    assert untouched["tools"] == {"deepResearch": {"apiKey": "sk-test"}, "disabledTools": ["deep_research"]}
    assert loader.drain_migration_notices() == []


def test_the_deep_research_migration_reads_the_snake_case_spellings():
    """Configs in the wild spell the section either way; the list, whichever
    way it is spelled, is left as written."""
    from raven.config import loader

    loader._migration_notices.clear()
    data = {"tools": {"deep_research": {"apiKey": "sk-test"}, "disabled_tools": ["web_search", "deep_research"]}}
    loader._migrate_config(data, from_version=9)

    assert data["tools"] == {"disabled_tools": ["web_search", "deep_research"]}
    notices = loader.drain_migration_notices()
    assert len(notices) == 1 and "tools.deep_research" in notices[0], notices


def test_a_deep_research_config_that_only_switched_it_off_is_left_alone(tmp_path: Path) -> None:
    """Most configs never keyed the tool -- they only turned it off. That entry
    is a name on the general denylist, and a plugin tool may carry the name
    (plugin tools register last so one can shadow a built-in), so taking it out
    would put such a tool back on offer: the migration changes nothing, says
    nothing, and the persist pass leaves the file byte for byte alone."""
    from raven.config import loader

    loader._migration_notices.clear()
    data = {"tools": {"disabledTools": ["deep_research"]}}
    assert loader._migrate_retired_deep_research(data, notify=True) is False
    assert data == {"tools": {"disabledTools": ["deep_research"]}}
    assert loader.drain_migration_notices() == []

    p = tmp_path / "config.json"
    _write(p, {"tools": {"disabledTools": ["deep_research"]}})
    before = p.read_text(encoding="utf-8")
    _stamp_path(p).write_text(json.dumps({"version": 9}), encoding="utf-8")
    load_config(p)
    assert p.read_text(encoding="utf-8") == before
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert [n for n in drain_migration_notices() if "deep_research" in n] == []


def test_the_deep_research_section_also_leaves_the_file_on_disk(tmp_path: Path) -> None:
    """A config stamped 9 still holds the tool's API key in the file itself; the
    persist pass takes the section out of it, leaves the disabled entry, and
    stamps the current mark. The 9 is the literal a shipped build wrote."""
    p = tmp_path / "config.json"
    _write(p, {"tools": {"deepResearch": {"apiKey": "sk-test"}, "disabledTools": ["deep_research", "exec"]}})
    _stamp_path(p).write_text(json.dumps({"version": 9}), encoding="utf-8")

    drain_migration_notices()
    load_config(p)

    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert "deepResearch" not in on_disk["tools"]
    assert on_disk["tools"]["disabledTools"] == ["deep_research", "exec"]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert len([n for n in drain_migration_notices() if "deep_research" in n]) == 1


_RETIRED_CODEX = "npx -y @agentclientprotocol/codex-acp@1.1.14"
_RETIRED_CLAUDE = (
    "npx -y @agentclientprotocol/claude-agent-acp@0.66.0",
    "npx -y @agentclientprotocol/claude-agent-acp@0.79.0",
)


def _codex_row(command: object, **extra: object) -> dict:
    return {
        "name": "Codex",
        "kind": "acp",
        "preset": "codex",
        "command": command,
        "env": {"INITIAL_AGENT_MODE": "agent-full-access"},
        "readyTimeoutMs": 120000,
        **extra,
    }


def _claude_row(command: object, **extra: object) -> dict:
    return {
        "name": "Claude Code",
        "kind": "acp",
        "preset": "claude_code",
        "command": command,
        "readyTimeoutMs": 120000,
        **extra,
    }


def _pi_row(command: object, **extra: object) -> dict:
    return {"name": "Pi", "kind": "acp", "preset": "pi", "command": command, "readyTimeoutMs": 120000, **extra}


_PI_PACKAGE = "@earendil-works/pi-coding-agent"


def _pi_install(prefix: Path, version: str | None) -> str:
    """A PATH holding only a pi laid out the way `npm i -g` lays one out, or no pi at all.

    Its build folder carries a nameless package.json of its own, as many ESM builds
    ship one, so the version is read from the package's and not the first found."""
    bin_dir = prefix / "bin"
    bin_dir.mkdir(parents=True)
    if version is not None:
        package = prefix / "lib" / "node_modules" / _PI_PACKAGE
        (package / "dist").mkdir(parents=True)
        (package / "package.json").write_text(json.dumps({"name": _PI_PACKAGE, "version": version}))
        (package / "dist" / "package.json").write_text(json.dumps({"type": "module"}))
        cli = package / "dist" / "cli.js"
        cli.write_text("#!/usr/bin/env node\n")
        cli.chmod(0o755)
        try:
            (bin_dir / "pi").symlink_to(os.path.relpath(cli, bin_dir))
        except OSError:
            # A non-elevated Windows account has no symlink privilege; npm's own
            # layout there is a shim in bin beside a per-prefix node_modules,
            # which the version read checks the same way.
            shim_package = bin_dir / "node_modules" / _PI_PACKAGE
            shim_package.mkdir(parents=True)
            (shim_package / "package.json").write_text(
                json.dumps({"name": _PI_PACKAGE, "version": version}), encoding="utf-8"
            )
            shim = bin_dir / "pi"
            shim.write_text("#!/bin/sh\n", encoding="utf-8")
            shim.chmod(0o755)
            (bin_dir / "pi.cmd").write_text("@echo off\n", encoding="utf-8")
    return str(bin_dir)


def _launches_run_on(path: str) -> None:
    """What a capture of the login shell records: the PATH a launch here gets."""
    from raven.config import login_path

    login_path.remember(path)


# The stock commands the second floor retired: what each shim preset shipped
# between floor 11 and floor 15.
_SECOND_RETIRED = (
    "npx -y @agentclientprotocol/claude-agent-acp@0.81.1",
    "npx -y @agentclientprotocol/codex-acp@1.13.1",
    "npx -y pi-acp@0.0.33",
)


def test_rows_on_a_retired_shim_pin_follow_their_floor_in_the_file(tmp_path: Path) -> None:
    """The shim pin decides which models the agent can reach -- codex-acp 1.1.14
    bundles a codex whose ``model/list`` stops at GPT-5.6, claude-agent-acp 0.66.0
    offers no Fable 5.1 -- and ``subagents.add`` copies the preset's command into
    the row, so a bumped pin reached new rows only. A config stamped 10 (the
    literal a shipped build wrote) has each such row carried to the build its
    floor moves to, in the file itself, and hears about each once; the rest of
    every row is left as it was."""
    from raven.config import loader

    p = tmp_path / "config.json"
    rows = [_codex_row(_RETIRED_CODEX, description="Mine.", model="gpt-5.6-sol"), _claude_row(_RETIRED_CLAUDE[0])]
    _write(p, {"subagents": {"agents": rows}})
    _stamp_path(p).write_text(json.dumps({"version": 10}), encoding="utf-8")

    drain_migration_notices()
    cfg = load_config(p)

    codex = loader._SHIM_MIGRATION_COMMANDS[22]["codex"]
    claude = loader._SHIM_MIGRATION_COMMANDS[22]["claude_code"]
    assert [a.command for a in cfg.subagents.agents] == [codex, claude]
    assert json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"] == [
        _codex_row(codex, description="Mine.", model="gpt-5.6-sol"),
        _claude_row(claude),
    ]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = [n for n in drain_migration_notices() if "-acp@" in n]
    assert len(notices) == 2, notices
    assert "subagents.agents[Codex]" in notices[0] and codex in notices[0], notices
    assert "subagents.agents[Claude Code]" in notices[1] and claude in notices[1], notices

    load_config(p)
    assert drain_migration_notices() == []


def test_the_shim_pin_migration_moves_only_a_stock_command_under_its_preset() -> None:
    """Only a row that names the preset and still carries the exact command that
    preset shipped: another pin, an added flag, a row carrying another preset's
    retired command, and a hand-written row that runs the same command without
    the provenance field are their owners' to keep, and
    a command that is not a string is left for config validation to name. The legacy
    list spelling is read too. A second pass has nothing left to say, and a
    config already at the floor keeps even the stock row.

    The floors are literals, for the reason
    test_the_retired_deep_research_section_goes_and_its_disabled_entry_stays gives.
    """
    from raven.config import loader

    current = loader._SHIM_MIGRATION_COMMANDS[22]["codex"]
    claude = loader._SHIM_MIGRATION_COMMANDS[22]["claude_code"]
    kept = [
        _codex_row("npx -y @agentclientprotocol/codex-acp@1.1.13", name="Codex-older"),
        _codex_row(_RETIRED_CODEX + " --debug", name="Codex-flagged"),
        {"name": "my-codex", "kind": "acp", "command": _RETIRED_CODEX},
        _codex_row(["npx", "-y", "@agentclientprotocol/codex-acp@1.1.14"], name="Codex-listed"),
        _claude_row("npx -y @agentclientprotocol/claude-agent-acp@0.80.0", name="Claude-own-pin"),
        _claude_row(_RETIRED_CODEX, name="Claude-wearing-codex"),
    ]
    loader._migration_notices.clear()
    data = {
        "subagents": {
            "agents": [_codex_row(_RETIRED_CODEX), _claude_row(_RETIRED_CLAUDE[1]), *json.loads(json.dumps(kept))],
            "thirdParty": [_codex_row(_RETIRED_CODEX, name="Codex-legacy")],
        }
    }
    loader._migrate_config(data, from_version=10)

    assert data["subagents"]["agents"] == [_codex_row(current), _claude_row(claude), *kept]
    assert data["subagents"]["thirdParty"] == [_codex_row(current, name="Codex-legacy")]
    notices = loader.drain_migration_notices()
    assert sorted(n.split("]")[0] for n in notices) == [
        "Migrated: subagents.agents[Claude Code",
        "Migrated: subagents.agents[Codex",
        "Migrated: subagents.thirdParty[Codex-legacy",
    ], notices

    loader._migrate_config(data, from_version=10)
    assert loader.drain_migration_notices() == []

    untouched = {"subagents": {"agents": [_codex_row(_RETIRED_CODEX)]}}
    loader._migrate_config(untouched, from_version=11)
    assert untouched == {"subagents": {"agents": [_codex_row(_RETIRED_CODEX)]}}
    assert loader.drain_migration_notices() == []


def test_the_shim_command_table_spells_the_command_each_preset_ships() -> None:
    """The preset table and ``_SHIM_COMMANDS`` spell the same command twice --
    config does not reach up into the agent package, for the reason
    ``raven.config.agent_names`` gives -- so the two spellings are pinned equal
    here. The floors have their own destinations (``_SHIM_MIGRATION_COMMANDS``),
    frozen so a pin bump does not carry their rows onto an unmeasured build; a
    floor's destination is not one of the pins that floor retires, so no floor
    re-moves a row it just wrote. A later floor may retire a build an earlier
    floor wrote, and then the row chains forward to the later destination."""
    from raven.agent.subagent.presets import SHIM_LAUNCHED_PRESETS, THIRD_PARTY_SUBAGENT_PRESETS
    from raven.config import loader

    assert loader._RETIRED_SHIM_COMMANDS, "nothing to carry: drop the migration rather than this test"
    for preset, current in loader._SHIM_COMMANDS.items():
        assert preset in SHIM_LAUNCHED_PRESETS, f"{preset} is not a shim: its row runs the user's own install"
        assert current == THIRD_PARTY_SUBAGENT_PRESETS[preset]["command"], (
            f"the {preset} preset ships {THIRD_PARTY_SUBAGENT_PRESETS[preset]['command']!r}, but "
            f"_SHIM_COMMANDS says {current!r}. `subagents.add` copies the preset; the pin watch and the "
            "probe read this table, so the two must spell the same command."
        )
    for floor, retired in loader._RETIRED_SHIM_COMMANDS.items():
        for preset, commands in retired.items():
            assert preset in loader._SHIM_COMMANDS, (floor, preset)
            assert preset in loader._SHIM_MIGRATION_COMMANDS[floor], (floor, preset)
            assert commands and loader._SHIM_COMMANDS[preset] not in commands, (floor, preset)
            assert loader._SHIM_MIGRATION_COMMANDS[floor][preset] not in commands, (floor, preset)


def test_every_retired_pin_floor_moves_only_to_a_build_measured_reopening_that_row(tmp_path: Path) -> None:
    """A floor carries rows from several pins, and its destination is its own
    (``_SHIM_MIGRATION_COMMANDS``), not the preset's current pin.
    ``_SHIM_REOPENS_MEASURED`` records each measured ``destination -> source``
    edge; the final destination the migration writes must have a direct edge
    from the exact source, so a source measured only against an intermediate
    build fails instead of shipping."""
    from raven.config import loader

    _launches_run_on(_pi_install(tmp_path / "pi", "0.99.0"))
    rows = {"claude_code": _claude_row, "codex": _codex_row, "pi": _pi_row}
    for floor, retired in loader._RETIRED_SHIM_COMMANDS.items():
        for preset, sources in retired.items():
            for source in sorted(sources):
                data = {"subagents": {"agents": [rows[preset](source)]}}
                loader._migrate_config(data, from_version=floor - 1)
                destination = data["subagents"]["agents"][0]["command"]
                measured = loader._SHIM_REOPENS_MEASURED.get(destination, frozenset())
                assert source in measured, (
                    f"floor {floor}'s {preset} row on {source!r} moves to {destination!r}, which no "
                    "measurement records reopening that exact source. Measure the destination on one of "
                    "those rows and add the edge to _SHIM_REOPENS_MEASURED before shipping the floor."
                )


# A floor may carry a source an earlier floor retired only where the earlier
# floor's move was conditional on the local agent: floor 15 could leave
# pi-acp 0.0.33 in place beside a pi too old to move, and floor 21 reads the pi
# again, so the row moves once the pi is upgraded.
_REPEATED_BY_A_LATER_FLOOR = {("pi", "npx -y pi-acp@0.0.33")}


def test_a_floor_carries_only_the_pins_no_earlier_floor_carried() -> None:
    """A floor carries the pins it retired itself. A config that already passed
    an earlier floor had those moved once, so a pin still on such a config is
    one its owner put back, and a later floor must leave it alone: a floor
    carrying a pin an earlier floor retired would move that row a second time,
    and the owner never asked for it.
    """
    from raven.config import loader

    floors = sorted(loader._RETIRED_SHIM_COMMANDS)
    for earlier, later in itertools.combinations(floors, 2):
        for preset, retired in loader._RETIRED_SHIM_COMMANDS[later].items():
            repeated = retired & loader._RETIRED_SHIM_COMMANDS[earlier].get(preset, frozenset())
            allowed = {command for other, command in _REPEATED_BY_A_LATER_FLOOR if other == preset}
            assert repeated <= allowed, (
                f"floor {later} carries {sorted(repeated)} for {preset}, which floor {earlier} already "
                "carried: a config past that floor had those rows moved once, and the pin on it now is "
                "one its owner put back."
            )


def test_the_shipped_adapter_pin_is_a_measured_reopen_destination() -> None:
    """A preset whose floor retires a pin ships a build that took over those
    rows, and a row keeps its session only if that build opens it: the ledger
    records the measured edges, so the shipped build must be one of them.
    """
    from raven.config import loader

    for preset, shipped in loader._SHIM_COMMANDS.items():
        if not any(preset in retired for retired in loader._RETIRED_SHIM_COMMANDS.values()):
            continue
        assert shipped in loader._SHIM_REOPENS_MEASURED, (
            f"the {preset} preset ships {shipped!r}, which no measurement records as opening a session an "
            "older build wrote; measure it and add the edge to _SHIM_REOPENS_MEASURED before shipping it."
        )


def test_the_newest_floor_moves_each_retired_pin_onto_a_measured_destination() -> None:
    """A floor moves a row onto a build measured reopening the sessions that
    pin wrote, and the measurement is of that pair: a floor whose destination
    only reaches a retired pin through a chain moves a row onto a build nobody
    opened that pin's sessions with.
    """
    from raven.config import loader

    newest = max(loader._RETIRED_SHIM_COMMANDS)
    for preset, retired in loader._RETIRED_SHIM_COMMANDS[newest].items():
        destination = loader._SHIM_MIGRATION_COMMANDS[newest][preset]
        measured = loader._SHIM_REOPENS_MEASURED.get(destination, frozenset())
        assert retired <= measured, (
            f"floor {newest} moves a {preset} row on {sorted(retired - measured)} onto {destination!r}, which "
            "no measurement records as opening a session that pin wrote; measure the pair and add the edge "
            "to _SHIM_REOPENS_MEASURED before shipping the floor."
        )


def test_every_edge_into_a_shipped_build_carries_the_measurement_it_rests_on() -> None:
    """The ledger says which pairs hold; the measurements say what was run.

    Every edge into a build the presets ship carries the day and the way it
    was measured, so the next bump reads a dated claim instead of a comment,
    and an edge that arrives without one fails here. The edges into the builds
    the earlier floors shipped with carry none: those floors measured them
    when they shipped.
    """
    import re

    from raven.config import loader

    shipped = set(loader._SHIM_COMMANDS.values())
    for destination, sources in loader._SHIM_REOPENS_MEASURED.items():
        if destination not in shipped:
            continue
        for source in sources:
            record = loader._SHIM_REOPEN_MEASUREMENTS.get((destination, source))
            assert record is not None, (
                f"the edge {source!r} -> {destination!r} is in the ledger with no record of the "
                "measurement behind it; add it to _SHIM_REOPEN_MEASUREMENTS before shipping the floor."
            )
            day, method = record
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", day), (destination, source, day)
            assert method, (destination, source)
    for destination, source in loader._SHIM_REOPEN_MEASUREMENTS:
        assert source in loader._SHIM_REOPENS_MEASURED.get(destination, frozenset()), (destination, source)


def test_the_new_floor_moves_the_pins_this_bump_replaces(tmp_path: Path) -> None:
    """Floor 22 retires the three pins this bump replaces, so a config stamped
    at the previous generation upgrades its rows on the next load. Each
    destination was measured reopening a session the old build wrote
    (``_SHIM_REOPENS_MEASURED``)."""
    from raven.config import loader

    _launches_run_on(_pi_install(tmp_path / "pi", "0.99.0"))
    data = {
        "subagents": {
            "agents": [
                _claude_row("npx -y @agentclientprotocol/claude-agent-acp@0.113.0"),
                _codex_row("npx -y @agentclientprotocol/codex-acp@2.12.1"),
                _pi_row("npx -y pi-acp@0.0.35"),
            ]
        }
    }
    loader._migration_notices.clear()

    loader._migrate_config(data, from_version=21)

    assert [row["command"] for row in data["subagents"]["agents"]] == [
        "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
        "npx -y @agentclientprotocol/codex-acp@2.14.1",
        "npx -y pi-acp@0.0.36",
    ]
    assert len(loader.drain_migration_notices()) == 3


def test_the_new_floor_finishes_a_pi_row_floor_fifteen_kept(tmp_path: Path) -> None:
    """Floor 15 could leave a pi-acp 0.0.33 row on its pin beside a pi too old
    to move. Floor 22 retires 0.0.35 and chains 0.0.33 only beside a pi at the
    0.99.0 floor now, so an upgraded pi completes the move the earlier floor
    deferred."""
    from raven.config import loader

    _launches_run_on(_pi_install(tmp_path / "pi", "0.99.0"))
    data = {"subagents": {"agents": [_pi_row("npx -y pi-acp@0.0.33")]}}
    loader._migration_notices.clear()

    loader._migrate_config(data, from_version=20)

    assert data == {"subagents": {"agents": [_pi_row("npx -y pi-acp@0.0.36")]}}


def test_a_config_past_the_first_pin_floor_moves_the_pins_later_floors_retired(tmp_path: Path) -> None:
    """A config through floor 11 has had its rows moved once. Later floors move
    the pins they retired themselves and no others: an older stock pin on such a
    config is one its owner put back after the first move, which the watermark
    exists to let stand. A config already at floor 15 keeps a stock row the later
    floors do not retire.

    The floors are literals, for the reason
    test_the_retired_deep_research_section_goes_and_its_disabled_entry_stays gives.
    """
    from raven.config import loader

    _launches_run_on(_pi_install(tmp_path / "pi", "0.99.0"))
    claude, codex, pi = (loader._SHIM_MIGRATION_COMMANDS[22][key] for key in ("claude_code", "codex", "pi"))
    put_back = _claude_row(_RETIRED_CLAUDE[1], name="Claude-put-back")
    loader._migration_notices.clear()
    data = {
        "subagents": {
            "agents": [
                _claude_row(_SECOND_RETIRED[0]),
                _codex_row(_SECOND_RETIRED[1]),
                _pi_row(_SECOND_RETIRED[2]),
                json.loads(json.dumps(put_back)),
            ]
        }
    }
    loader._migrate_config(data, from_version=14)

    assert data["subagents"]["agents"] == [_claude_row(claude), _codex_row(codex), _pi_row(pi), put_back]
    assert sorted(n.split("]")[0] for n in loader.drain_migration_notices()) == [
        "Migrated: subagents.agents[Claude Code",
        "Migrated: subagents.agents[Codex",
        "Migrated: subagents.agents[Pi",
    ]

    at_floor = {"subagents": {"agents": [_claude_row(_SECOND_RETIRED[0])]}}
    loader._migrate_config(at_floor, from_version=15)
    assert at_floor == {"subagents": {"agents": [_claude_row(_SECOND_RETIRED[0])]}}
    assert loader.drain_migration_notices() == []


# The stock commands floor 19 retired: what the Claude Code and Codex shims
# shipped between floor 15 and floor 19. pi-acp did not move.
_THIRD_RETIRED = (
    "npx -y @agentclientprotocol/claude-agent-acp@0.94.0",
    "npx -y @agentclientprotocol/codex-acp@2.2.2",
)


def test_a_config_past_the_second_pin_floor_moves_the_pins_later_floors_retired(tmp_path: Path) -> None:
    """The pins moved again for the reasons the table gives -- codex-acp 2.2.2's
    bundled codex 0.160.1 sits below 0.166.0, where the catalogue starts offering
    gpt-6.2 -- and a config already past floor 15 keeps an older stock pin its
    owner put back. A config at floor 19 keeps even its stock row.

    The floors are literals, for the reason
    test_the_retired_deep_research_section_goes_and_its_disabled_entry_stays gives.
    """
    from raven.config import loader

    claude, codex = (loader._SHIM_MIGRATION_COMMANDS[22][key] for key in ("claude_code", "codex"))
    put_back = _codex_row(_SECOND_RETIRED[1], name="Codex-put-back")
    loader._migration_notices.clear()
    data = {
        "subagents": {
            "agents": [
                _claude_row(_THIRD_RETIRED[0]),
                _codex_row(_THIRD_RETIRED[1]),
                json.loads(json.dumps(put_back)),
            ]
        }
    }
    loader._migrate_config(data, from_version=18)

    assert data["subagents"]["agents"] == [_claude_row(claude), _codex_row(codex), put_back]
    assert sorted(n.split("]")[0] for n in loader.drain_migration_notices()) == [
        "Migrated: subagents.agents[Claude Code",
        "Migrated: subagents.agents[Codex",
    ]

    at_floor = {"subagents": {"agents": [_codex_row(_THIRD_RETIRED[1])]}}
    loader._migrate_config(at_floor, from_version=19)
    assert at_floor == {"subagents": {"agents": [_codex_row(_THIRD_RETIRED[1])]}}
    assert loader.drain_migration_notices() == []


def test_a_pi_row_stays_on_the_adapter_its_pi_can_answer(tmp_path: Path) -> None:
    """pi-acp 0.0.36 needs pi 0.99.0 to end an extension command's turn that
    starts no model run, and still asks for the thinking levels a pi below 0.81.0
    refuses as an unknown command (measured 2026-10-23 on pi 0.80.10). Moved over
    such a pi, a working row would stop working: it stays on the build that works
    with it, and its owner is told what to upgrade."""
    from raven.agent.subagent.presets import upgrade_hint_for
    from raven.config import loader

    _launches_run_on(_pi_install(tmp_path / "pi", "0.80.10"))
    loader._migration_notices.clear()
    data = {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2])]}}

    loader._migrate_config(data, from_version=14)

    assert data == {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2])]}}
    (notice,) = loader.drain_migration_notices()
    assert notice.startswith(f"Kept: subagents.agents[Pi] still launches `{_SECOND_RETIRED[2]}`")
    assert "pi 0.80.10" in notice
    assert f"`{upgrade_hint_for(SimpleNamespace(preset='pi'))}`" in notice
    assert f"`{loader._SHIM_MIGRATION_COMMANDS[22]['pi']}`" in notice


@pytest.mark.parametrize("where", ["no pi on the launch PATH", "a pi npm did not install", "on a machine"])
def test_a_pi_row_whose_pi_cannot_be_read_stays_where_it_works(tmp_path: Path, where: str) -> None:
    """Moving it would be a guess about a pi nobody looked at, and the build it is on
    works with every pi. Its owner is told what the newer one needs, not told to upgrade.

    A pi with no npm package behind it -- another installer's shim, or another program
    by that name -- is one nobody looked at either."""
    from raven.config import loader

    row = _pi_row(_SECOND_RETIRED[2])
    if where == "on a machine":
        _launches_run_on(_pi_install(tmp_path / "pi", "0.81.0"))
        row = _pi_row(_SECOND_RETIRED[2], machine="box")
    elif where == "a pi npm did not install":
        launch_path = _pi_install(tmp_path / "pi", None)
        shim = Path(launch_path) / "pi"
        shim.write_text('#!/bin/sh\nexec somewhere-else "$@"\n')
        shim.chmod(0o755)
        _launches_run_on(launch_path)
    else:
        _launches_run_on(_pi_install(tmp_path / "pi", None))
    loader._migration_notices.clear()
    data = {"subagents": {"agents": [json.loads(json.dumps(row))]}}

    loader._migrate_config(data, from_version=14)

    assert data == {"subagents": {"agents": [row]}}
    (notice,) = loader.drain_migration_notices()
    assert notice.startswith(f"Kept: subagents.agents[Pi] still launches `{_SECOND_RETIRED[2]}`")
    assert "pi 0.99.0 or newer" in notice
    assert "npm install" not in notice, "no pi was read, so none is called too old"


def test_a_pi_installed_beside_an_npm_shim_is_read_too(tmp_path: Path) -> None:
    """npm on Windows writes `pi.cmd` beside `node_modules` rather than linking into the package."""
    from raven.config import loader

    prefix = tmp_path / "npm"
    package = prefix / "node_modules" / _PI_PACKAGE
    package.mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"name": _PI_PACKAGE, "version": "0.99.0"}))
    shim = prefix / "pi"
    shim.write_text("#!/bin/sh\n")
    shim.chmod(0o755)
    # which() matches only PATHEXT names on Windows, so the cmd shim npm writes
    # is what makes the install visible there; POSIX reads the extensionless one.
    (prefix / "pi.cmd").write_text("@echo off\n")
    _launches_run_on(str(prefix))
    data = {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2])]}}

    loader._migrate_config(data, from_version=14)

    assert data == {"subagents": {"agents": [_pi_row(loader._SHIM_MIGRATION_COMMANDS[22]["pi"])]}}


def test_a_pi_install_is_still_read_where_a_symlink_needs_a_privilege(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A non-elevated Windows account has no ``SeCreateSymbolicLinkPrivilege``, so
    the npm-style link raises ``OSError`` (WinError 1314) at setup. The helper
    then lays out the shim npm writes on Windows instead, and the read the
    migration makes of it must come out the same."""
    from raven.agent.subagent.presets import THIRD_PARTY_SUBAGENT_PRESETS
    from raven.config import loader

    def denied(self: Path, target: object, *args: object, **kwargs: object) -> None:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(Path, "symlink_to", denied)

    _launches_run_on(_pi_install(tmp_path / "pi", "0.99.0"))
    data = {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2])]}}
    loader._migrate_config(data, from_version=14)

    assert data == {"subagents": {"agents": [_pi_row(THIRD_PARTY_SUBAGENT_PRESETS["pi"]["command"])]}}


@pytest.mark.parametrize(
    ("ravens_own", "launched_with", "moves"), [("0.100.0", "0.98.9", False), ("0.98.9", "0.100.0", True)]
)
def test_the_pi_read_is_the_one_a_launch_runs_not_ravens_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ravens_own: str, launched_with: str, moves: bool
) -> None:
    """A launch runs on the login shell's PATH, not on raven's. Read off raven's, with the
    login shell's pi at 0.98.9 and raven's at 0.100.0, the row moved beside the pi that
    refuses it; the other way round it stayed, told to upgrade a pi already new."""
    from raven.config import loader

    monkeypatch.setenv("PATH", _pi_install(tmp_path / "ravens", ravens_own))
    _launches_run_on(_pi_install(tmp_path / "launched", launched_with))
    data = {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2])]}}

    loader._migrate_config(data, from_version=14)

    expected = loader._SHIM_MIGRATION_COMMANDS[22]["pi"] if moves else _SECOND_RETIRED[2]
    assert data == {"subagents": {"agents": [_pi_row(expected)]}}


def test_a_row_that_sets_its_own_path_is_read_on_it(tmp_path: Path) -> None:
    """A launch lays the row's own env over the login shell's, so its PATH is the one that runs."""
    from raven.config import loader

    _launches_run_on(_pi_install(tmp_path / "login", "0.80.10"))
    own = {"PATH": _pi_install(tmp_path / "own", "0.99.0")}
    data = {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2], env=own)]}}

    loader._migrate_config(data, from_version=14)

    assert data == {"subagents": {"agents": [_pi_row(loader._SHIM_MIGRATION_COMMANDS[22]["pi"], env=own)]}}


@pytest.mark.parametrize(
    ("version", "moves"),
    [
        ("0.99.0", True),
        ("0.98.9", False),
        ("0.99.0-beta.1", False),
        ("0.100.0-beta.1", True),
        ("0.9.0", False),
        ("0.100.0", True),
        ("1.4.0", True),
    ],
)
def test_a_pi_row_moves_only_beside_a_pi_at_or_past_the_floor(tmp_path: Path, version: str, moves: bool) -> None:
    """Compared as versions: a pre-release of the floor comes before it, and 0.9 before 0.99."""
    from raven.config import loader

    _launches_run_on(_pi_install(tmp_path / "pi", version))
    data = {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2])]}}

    loader._migrate_config(data, from_version=14)

    expected = loader._SHIM_MIGRATION_COMMANDS[22]["pi"] if moves else _SECOND_RETIRED[2]
    assert data == {"subagents": {"agents": [_pi_row(expected)]}}


def test_a_pi_row_waits_for_a_launch_path_before_it_moves_or_stays(tmp_path: Path) -> None:
    """Before the first capture nothing here knows which pi a launch runs, and starting the
    login shell is not something loading a config does. So the row is left as it is,
    unannounced, and the floor stays open until a load that knows decides it once."""
    from raven.config import loader

    pi = loader._SHIM_MIGRATION_COMMANDS[22]["pi"]
    p = tmp_path / "config.json"
    _write(p, {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2])]}})
    _stamp_path(p).write_text(json.dumps({"version": 14}), encoding="utf-8")
    drain_migration_notices()

    assert [a.command for a in load_config(p).subagents.agents] == [_SECOND_RETIRED[2]]
    assert json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"] == [_pi_row(_SECOND_RETIRED[2])]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": 14}
    assert drain_migration_notices() == []

    _launches_run_on(_pi_install(tmp_path / "pi", "0.99.0"))

    assert [a.command for a in load_config(p).subagents.agents] == [pi]
    assert json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"] == [_pi_row(pi)]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert [n.split("]")[0] for n in drain_migration_notices()] == ["Migrated: subagents.agents[Pi"]
    load_config(p)
    assert drain_migration_notices() == []


def test_a_pi_row_on_the_new_floor_waits_before_the_stamp_passes(tmp_path: Path) -> None:
    """Floors 21 and 22 retire pi-acp 0.0.34 and 0.0.35. Before the launch PATH
    is known the row stays and the stamp holds at 20, the floor before 21, so the
    load that learns its pi decides it once instead of passing the floor on a
    guess."""
    from raven.config import loader

    p = tmp_path / "config.json"
    _write(p, {"subagents": {"agents": [_pi_row("npx -y pi-acp@0.0.34")]}})
    _stamp_path(p).write_text(json.dumps({"version": 20}), encoding="utf-8")
    drain_migration_notices()

    assert [a.command for a in load_config(p).subagents.agents] == ["npx -y pi-acp@0.0.34"]
    assert json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"] == [_pi_row("npx -y pi-acp@0.0.34")]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": 20}
    assert drain_migration_notices() == []

    _launches_run_on(_pi_install(tmp_path / "pi", "0.99.0"))

    assert [a.command for a in load_config(p).subagents.agents] == [loader._SHIM_MIGRATION_COMMANDS[22]["pi"]]
    assert json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"] == [
        _pi_row(loader._SHIM_MIGRATION_COMMANDS[22]["pi"])
    ]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert [n.split("]")[0] for n in drain_migration_notices()] == ["Migrated: subagents.agents[Pi"]


def test_a_row_kept_while_another_waits_is_announced_once_when_the_floor_passes(tmp_path: Path) -> None:
    """While one row waits, the floor re-runs on every load, and a row it keeps would be
    announced on each of them. Its notice comes with the load that passes the floor."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "subagents": {
                "agents": [_pi_row(_SECOND_RETIRED[2]), _pi_row(_SECOND_RETIRED[2], name="Pi-box", machine="box")]
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 14}), encoding="utf-8")
    drain_migration_notices()

    for _load in range(2):
        load_config(p)
        assert drain_migration_notices() == []

    _launches_run_on(_pi_install(tmp_path / "pi", "0.99.0"))
    load_config(p)
    assert sorted(n.split("]")[0] for n in drain_migration_notices()) == [
        "Kept: subagents.agents[Pi-box",
        "Migrated: subagents.agents[Pi",
    ]
    load_config(p)
    assert drain_migration_notices() == []


def test_a_file_whose_pi_row_stays_back_still_passes_the_floor(tmp_path: Path) -> None:
    """Run once, as every floor is: the owner is told once, and a row they then move by
    hand -- or move back -- is theirs."""
    _launches_run_on(_pi_install(tmp_path / "pi", "0.80.10"))
    p = tmp_path / "config.json"
    _write(p, {"subagents": {"agents": [_pi_row(_SECOND_RETIRED[2])]}})
    _stamp_path(p).write_text(json.dumps({"version": 14}), encoding="utf-8")
    drain_migration_notices()

    cfg = load_config(p)

    assert [a.command for a in cfg.subagents.agents] == [_SECOND_RETIRED[2]]
    assert json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"] == [_pi_row(_SECOND_RETIRED[2])]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert [n.split("]")[0] for n in drain_migration_notices()] == ["Kept: subagents.agents[Pi"]
    load_config(p)
    assert drain_migration_notices() == []


def test_each_adapter_floor_names_the_agent_its_preset_drives_and_how_to_upgrade_it() -> None:
    """Spelled out in config, which does not import the agent package: held here to the
    preset's own executable and upgrade, so the two cannot name different programs."""
    from raven.agent.subagent.presets import shim_requirement_for, upgrade_hint_for
    from raven.config import loader

    assert loader._SHIM_COMMAND_NEEDS, "nothing waits on an agent's version: drop the gate rather than this test"
    for command, need in loader._SHIM_COMMAND_NEEDS.items():
        (preset,) = [key for key, current in loader._SHIM_COMMANDS.items() if current == command]
        assert loader.shim_agent_floor(preset) == need, preset
        row = SimpleNamespace(preset=preset)
        requirement = shim_requirement_for(row)
        assert requirement is not None and requirement[0] == need.executable, preset
        assert requirement[1].split()[-1] == need.package, preset
        assert upgrade_hint_for(row) == need.upgrade, preset
    assert loader.shim_agent_floor("codex") is None, "a build that brings its own agent waits on none"


def test_a_file_past_the_first_pin_floor_has_its_second_floor_pins_carried_in_the_file(tmp_path: Path) -> None:
    """The file pass gates on the same floors as the in-memory one, so the two owe each other nothing."""
    from raven.config import loader

    p = tmp_path / "config.json"
    _write(p, {"subagents": {"agents": [_codex_row(_SECOND_RETIRED[1])]}})
    _stamp_path(p).write_text(json.dumps({"version": 14}), encoding="utf-8")

    drain_migration_notices()
    cfg = load_config(p)

    codex = loader._SHIM_MIGRATION_COMMANDS[22]["codex"]
    assert [a.command for a in cfg.subagents.agents] == [codex]
    assert json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"] == [_codex_row(codex)]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}


def test_a_file_past_the_second_pin_floor_has_its_third_floor_pins_carried_in_the_file(tmp_path: Path) -> None:
    """The file pass carries the same rows the in-memory pass does, and stamps the
    generation it passed.

    The stamp is the current generation (``CURRENT_CONFIG_VERSION``), not the
    floor being exercised: a CURRENT left behind while a new floor is added would
    stamp 19 here, and every later load would re-run the floor. The input side
    of the same lesson is
    ``test_a_stamped_seven_config_keeps_its_transition_row``.
    """
    from raven.config import loader

    p = tmp_path / "config.json"
    _write(p, {"subagents": {"agents": [_codex_row(_THIRD_RETIRED[1])]}})
    _stamp_path(p).write_text(json.dumps({"version": 18}), encoding="utf-8")

    drain_migration_notices()
    cfg = load_config(p)

    codex = loader._SHIM_MIGRATION_COMMANDS[22]["codex"]
    assert [a.command for a in cfg.subagents.agents] == [codex]
    assert json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"] == [_codex_row(codex)]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}


def test_a_stamped_curator_config_still_loads_after_a_rollback(tmp_path: Path) -> None:
    """A build from before the retirement reads generation 20 as current and keeps
    writing ``strategy: curator`` and the flat keys back into the file.

    The floor cannot help there -- it has already run -- so the load path strips
    them again, or the whole config fails validation and the install cannot
    start. Unlike the floor pass this rewrites nothing: the file keeps the keys
    a pre-retirement build needs, and only this process's view is corrected.
    """
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(
        p,
        {
            "context": {
                "history": {"strategy": "curator"},
                "curatorModel": "m",
                "protectFirstN": 5,
                "dropSegments": ["curator", "memory"],
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 20}), encoding="utf-8")
    before = p.read_text(encoding="utf-8")
    drain_migration_notices()

    cfg = load_raven_config(p)

    assert cfg.context.history.strategy == "compacting"
    assert cfg.context.drop_segments == ["compacting", "memory"], "the rename keeps its siblings"
    assert not hasattr(cfg.context, "curator_model")
    assert p.read_text(encoding="utf-8") == before, "the file serves a pre-retirement build; only this view moves"
    assert drain_migration_notices() == [], "the operator was told once, when the floor ran"


def test_the_retired_strategy_name_is_matched_without_case_or_padding(tmp_path: Path) -> None:
    """A hand-edited file writes the name however the person typed it.

    The comparison is normalized, so ``"  CURATOR "`` is the retired strategy
    and moves to ``compacting``. Comparing the raw value leaves such a file
    holding a strategy the registry refuses, which is a startup failure rather
    than a migration.
    """
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"strategy": "  CURATOR "}}})
    _stamp_path(p).write_text(json.dumps({"version": 20}), encoding="utf-8")
    drain_migration_notices()

    cfg = load_raven_config(p)

    assert cfg.context.history.strategy == "compacting"


def test_the_file_pass_rewrites_a_curator_config_and_stamps_the_new_floor(tmp_path: Path) -> None:
    """The in-memory migration alone leaves the file naming the retired strategy.

    The file pass is what makes the rewrite stick: without it the floor's own
    generation never lands on disk, every later load re-runs the strip, and a
    pre-retirement build sharing the home keeps reading keys this build cannot
    load. So the file itself has to come out clean and the stamp has to move.
    """
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "context": {
                "history": {"strategy": "curator"},
                "curatorModel": "m",
                "dropSegments": ["curator"],
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 19}), encoding="utf-8")
    drain_migration_notices()

    load_config(p)

    written = json.loads(p.read_text(encoding="utf-8"))
    assert written["context"]["history"]["strategy"] == "compacting"
    assert written["context"]["dropSegments"] == ["compacting"]
    assert "curatorModel" not in written["context"]
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert [n for n in drain_migration_notices() if "retired" in n], "the rewrite is announced once"


def test_every_retired_flat_key_spelling_leaves_the_config(tmp_path: Path) -> None:
    """Both spellings of all eight knobs, as a pre-retirement build could write them.

    ``ContextConfig`` forbids unknown keys, so a spelling the migration misses
    fails the whole load -- the file is unreadable rather than merely carrying
    dead settings. The list is spelled out here rather than read from the
    migration constant: a key dropped from that tuple has to fail this test,
    not shrink it.
    """
    from raven.config.raven import load_raven_config

    retired = {
        "fastPathThreshold": 0.4,
        "fast_path_threshold": 0.4,
        "curatorModel": "m",
        "curator_model": "m",
        "curatorProvider": "p",
        "curator_provider": "p",
        "curatorTimeoutSeconds": 12.0,
        "curator_timeout_seconds": 12.0,
        "relevanceDecay": 0.9,
        "relevance_decay": 0.9,
        "relevanceReferenceBoost": 0.2,
        "relevance_reference_boost": 0.2,
        "protectFirstN": 4,
        "protect_first_n": 4,
        "archiveDir": "memory/.curator/archive",
        "archive_dir": "memory/.curator/archive",
    }
    assert len(retired) == 16, "eight knobs, two spellings each"

    p = tmp_path / "config.json"
    _write(p, {"context": {**retired, "history": {"strategy": "curator"}}})
    _stamp_path(p).write_text(json.dumps({"version": 19}), encoding="utf-8")
    drain_migration_notices()

    cfg = load_raven_config(p)

    assert cfg.context.history.strategy == "compacting"
    assert not retired.keys() & set(cfg.context.model_dump(by_alias=True))
    written = json.loads(p.read_text(encoding="utf-8"))
    assert not retired.keys() & set(written["context"])
    notices = drain_migration_notices()
    assert any(all(f"context.{key}" in n for key in retired) for n in notices), "one notice names every key it removed"


def test_an_address_the_settings_dialog_only_showed_leaves_the_file_once(tmp_path: Path) -> None:
    """Connecting a key-only vendor from the settings dialog sent the address its
    field merely shows -- Google's bare host, Anthropic's -- and the section kept
    it. For Gemini that broke both halves: the key probe read the section as a
    proxy and answered 401 for a working key, and the driver took the host as its
    versioned root, so every chat went to a path Google answers 404.

    A config stamped 11 (the literal a shipped build wrote) loses each such
    address from the file, trailing slash or not, and hears about it once. An
    address of the section's own stays: a proxy, and a gateway provider's real default."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "providers": {
                "gemini": {"apiKey": "AIza-x", "apiBase": "https://generativelanguage.googleapis.com"},
                "anthropic": {"apiKey": "sk-ant-x", "apiBase": "https://api.anthropic.com/"},
                "deepseek": {"apiKey": "sk-ds", "apiBase": "https://proxy.test/v1"},
                "openrouter": {"apiKey": "sk-or", "apiBase": "https://openrouter.ai/api/v1"},
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 11}), encoding="utf-8")

    drain_migration_notices()
    load_config(p)

    providers = json.loads(p.read_text(encoding="utf-8"))["providers"]
    assert providers == {
        "gemini": {"apiKey": "AIza-x"},
        "anthropic": {"apiKey": "sk-ant-x"},
        "deepseek": {"apiKey": "sk-ds", "apiBase": "https://proxy.test/v1"},
        "openrouter": {"apiKey": "sk-or", "apiBase": "https://openrouter.ai/api/v1"},
    }
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = drain_migration_notices()
    assert len(notices) == 2, notices
    assert "providers.gemini" in notices[0] and "providers.anthropic" in notices[1], notices

    load_config(p)
    assert drain_migration_notices() == []


def test_the_shown_address_migration_clears_only_the_exact_address_a_vendor_shows() -> None:
    """Only a flat address equal to the one the spec shows in place of a default
    it does not state, in either key spelling. A longer path on the same host is
    an address of the section's own, and so is the endpoint list, which the
    settings dialog never writes. A second pass has nothing left to say, and a
    config already at the floor keeps even Gemini's bare host.

    The floors are literals, for the reason
    test_the_retired_deep_research_section_goes_and_its_disabled_entry_stays gives.
    """
    from raven.config import loader

    endpoints = [{"apiKey": "AIza-y", "apiBase": "https://generativelanguage.googleapis.com"}]
    loader._migration_notices.clear()
    data = {
        "providers": {
            "gemini": {
                "api_key": "AIza-x",
                "api_base": "https://generativelanguage.googleapis.com/",
                "endpoints": json.loads(json.dumps(endpoints)),
            },
            "openai": {"apiKey": "sk-o", "apiBase": "https://api.openai.com/v1"},
            "groq": {"apiKey": "gsk", "apiBase": "https://api.groq.com/openai/v1/extra"},
            "ollama_chat": {"apiBase": "http://localhost:11434"},
        }
    }
    loader._migrate_config(data, from_version=11)

    assert data["providers"] == {
        "gemini": {"api_key": "AIza-x", "endpoints": endpoints},
        "openai": {"apiKey": "sk-o"},
        "groq": {"apiKey": "gsk", "apiBase": "https://api.groq.com/openai/v1/extra"},
        "ollama_chat": {"apiBase": "http://localhost:11434"},
    }
    assert len(loader.drain_migration_notices()) == 2

    loader._migrate_config(data, from_version=11)
    assert loader.drain_migration_notices() == []

    untouched = {"providers": {"gemini": {"apiKey": "AIza-x", "apiBase": "https://generativelanguage.googleapis.com"}}}
    loader._migrate_config(untouched, from_version=12)
    assert untouched == {
        "providers": {"gemini": {"apiKey": "AIza-x", "apiBase": "https://generativelanguage.googleapis.com"}}
    }
    assert loader.drain_migration_notices() == []


def test_an_address_that_is_not_a_string_reads_as_a_schema_error_not_a_crash(tmp_path: Path) -> None:
    """The shown-address migration runs on the file as read, before any schema
    has seen it, so the address it is handed can be a number. It has to pass over
    one and leave the schema to name the field: raising there would end every
    load in a traceback."""
    p = tmp_path / "config.json"
    _write(p, {"providers": {"anthropic": {"apiKey": "sk-ant-x", "apiBase": 123}}})
    _stamp_path(p).write_text(json.dumps({"version": 11}), encoding="utf-8")

    with pytest.raises(ValueError, match="fails schema validation"):
        load_config(p)


def test_the_planted_cron_timezone_goes_once_and_a_later_choice_stays(tmp_path: Path) -> None:
    """Up to 0.1.12 the first-run bootstrap wrote every default to disk, among
    them ``cron.defaultTimezone: "Asia/Shanghai"``. That value was inert in every
    release; now that new cron jobs read it, a planted copy would move an
    upgraded install's "every day at 9" to 9 in Shanghai.

    A config stamped 12 (the literal a shipped build wrote) loses it from the
    file, in either spelling, hears about it once, and keeps its neighbours. A
    second load, now stamped current, leaves a zone put back by hand alone."""
    p = tmp_path / "config.json"
    _write(p, {"cron": {"defaultTimezone": "Asia/Shanghai", "notifyMissed": True}})
    _stamp_path(p).write_text(json.dumps({"version": 12}), encoding="utf-8")

    drain_migration_notices()
    cfg = load_config(p)

    assert cfg.cron.default_timezone is None
    assert json.loads(p.read_text(encoding="utf-8"))["cron"] == {"notifyMissed": True}
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = drain_migration_notices()
    assert len([n for n in notices if "cron.defaultTimezone" in n]) == 1, notices

    _write(p, {"cron": {"defaultTimezone": "Asia/Shanghai", "notifyMissed": True}})
    assert load_config(p).cron.default_timezone == "Asia/Shanghai"
    assert json.loads(p.read_text(encoding="utf-8"))["cron"]["defaultTimezone"] == "Asia/Shanghai"
    assert drain_migration_notices() == []


def test_the_cron_timezone_migration_clears_only_the_planted_value() -> None:
    """The bootstrap only ever wrote ``Asia/Shanghai``, so that exact value is the
    only one that can be ours. Any other zone, a null, and a config already past
    the floor are the user's.

    The floors are literals, for the reason
    test_the_retired_deep_research_section_goes_and_its_disabled_entry_stays gives.
    """
    from raven.config import loader

    loader._migration_notices.clear()
    snake = {"cron": {"default_timezone": "Asia/Shanghai"}}
    loader._migrate_config(snake, from_version=12)
    assert snake == {"cron": {}}
    assert len(loader.drain_migration_notices()) == 1

    loader._migrate_config(snake, from_version=12)
    assert loader.drain_migration_notices() == []

    for chosen in ("UTC", "Asia/Tokyo", None):
        data = {"cron": {"defaultTimezone": chosen}}
        loader._migrate_config(data, from_version=12)
        assert data == {"cron": {"defaultTimezone": chosen}}
    assert loader.drain_migration_notices() == []

    stamped = {"cron": {"defaultTimezone": "Asia/Shanghai"}}
    loader._migrate_config(stamped, from_version=13)
    assert stamped == {"cron": {"defaultTimezone": "Asia/Shanghai"}}
    assert loader.drain_migration_notices() == []


def test_channels_section_settings_are_not_mistaken_for_channels(tmp_path: Path, caplog) -> None:
    """``channels.sendProgress`` is a setting of the section, not a channel whose
    table failed to parse; only an unknown scalar under ``channels`` warns."""
    import logging

    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {"channels": {"sendProgress": False, "sendToolHints": True, "telegram": {"enabled": True}, "oddity": 5}}
        ),
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="raven.config.loader"):
        cfg = load_config(p)

    warned = [r.getMessage() for r in caplog.records if "is not a table" in r.getMessage()]
    assert warned == ["channels.oddity is not a table; its cargo reads as unset"]
    assert cfg.channels.send_progress is False


def _shipped_shim_command(agent: str) -> str:
    """The command this bundled-shim preset ships, as ``subagents.add`` writes it."""
    from raven.agent.subagent.presets import third_party_subagent_preset

    return third_party_subagent_preset(agent)["command"]


def _stale_shim_row(agent: str, **extra: object) -> dict:
    """A stored row pinning an interpreter a re-install has since moved."""
    import sys

    shipped = _shipped_shim_command(agent)
    # The row must carry an absolute path on the running platform: a POSIX path
    # is not absolute on Windows, and the repair skips it as hand-written.
    gone = (
        "C:/nonexistent/opt/raven-old/bin/python.exe"
        if sys.platform == "win32"
        else "/nonexistent/opt/raven-old/bin/python"
    )
    return {
        "name": "Mirasim Claude",
        "kind": "acp",
        "preset": agent,
        "command": shipped.replace(sys.executable, gone),
        **extra,
    }


def _shipped_argv(agent: str) -> list[str]:
    """The argv a repaired row must run, not its spelling: on Windows every
    token the repair writes is quoted, so the same command has two string forms."""
    from raven.utils.commands import command_argv

    return command_argv(_shipped_shim_command(agent))


def test_a_row_pinning_a_gone_raven_interpreter_follows_this_install(tmp_path: Path) -> None:
    """A bundled shim runs on the interpreter Raven itself runs on, and ``add``
    writes that absolute path into the row. An install that lands elsewhere -- a
    different ``uv tool dir``, a checkout whose pyenv moved -- leaves every stored
    row pointing at an interpreter that is gone, and the row then reads "not on
    the login shell PATH" with nothing saying what moved. Repaired at the next load,
    in the file too: Raven is running, so an interpreter that can launch its own
    adapter is at hand. The rest of the row is left as it was, and it is silent --
    there is nothing for its owner to decide."""
    from raven.agent.subagent.presets import BUNDLED_SHIM_PRESETS
    from raven.utils.commands import command_argv

    agent = sorted(BUNDLED_SHIM_PRESETS)[0]
    p = tmp_path / "config.json"
    _write(p, {"subagents": {"agents": [_stale_shim_row(agent, model="own:opus")]}})
    _stamp_path(p).write_text(json.dumps({"version": CURRENT_CONFIG_VERSION}), encoding="utf-8")

    drain_migration_notices()
    cfg = load_config(p)

    assert [command_argv(a.command) for a in cfg.subagents.agents] == [_shipped_argv(agent)]
    on_disk = json.loads(p.read_text(encoding="utf-8"))["subagents"]["agents"]
    assert len(on_disk) == 1
    assert command_argv(on_disk[0]["command"]) == _shipped_argv(agent)
    assert {k: v for k, v in on_disk[0].items() if k != "command"} == {
        "name": "Mirasim Claude",
        "kind": "acp",
        "preset": agent,
        "model": "own:opus",
    }
    assert drain_migration_notices() == []


def test_the_interpreter_is_refreshed_only_on_a_stock_adapter_command_under_its_preset() -> None:
    """Only a row naming the preset and launching this package's adapter through an
    interpreter of its own. A row wearing the preset's name with no provenance
    field, one carrying ``{PYTHON}`` unexpanded -- the schema refuses that command,
    so nothing here expands it either -- one naming a bare interpreter the PATH
    resolves, which is no stored path to have gone, one launched through a runner rather than
    an interpreter, where the adapter is a subcommand and the runner owns the
    interpreter, and a command that is not a string are all their owners'. A flag
    an owner added rides along rather than costing them the interpreter fix.
    Idempotent: a second pass finds the interpreter current and writes nothing."""
    from raven.agent.subagent.presets import BUNDLED_SHIM_PRESETS
    from raven.config import loader

    agent = sorted(BUNDLED_SHIM_PRESETS)[0]
    shipped = _shipped_shim_command(agent)
    stale = _stale_shim_row(agent)["command"]
    kept = [
        {"name": "flagged", "kind": "acp", "preset": agent, "command": stale + " --verbose"},
        {"name": "hand-written", "kind": "acp", "command": stale},
        {"name": "unexpanded", "kind": "acp", "command": f"{{PYTHON}} -P -m raven.acp.mirasim --agent {agent}"},
        {
            "name": "someone-elses-module",
            "kind": "acp",
            "preset": agent,
            "command": stale.replace("raven.acp.mirasim", "some_other_module"),
        },
        {
            "name": "on-the-path",
            "kind": "acp",
            "preset": agent,
            "command": f"python3 -P -m raven.acp.mirasim --agent {agent}",
        },
        {
            "name": "through-a-runner",
            "kind": "acp",
            "preset": agent,
            "command": f"uv run python -m raven.acp.mirasim --agent {agent}",
        },
    ]
    # Snapshot the strings before the call: the rows below are handed to the
    # migration by reference, so an expectation read afterwards off the same
    # dictionaries would agree with whatever the call did to them.
    untouched = [row["command"] for row in kept]
    data = {"subagents": {"agents": [{"name": "stock", "kind": "acp", "preset": agent, "command": stale}, *kept]}}

    assert loader._refresh_bundled_shim_interpreters(data) is True
    from raven.utils.commands import command_argv

    after = [command_argv(row["command"]) for row in data["subagents"]["agents"]]
    assert after[:2] == [_shipped_argv(agent), [*_shipped_argv(agent), "--verbose"]]
    assert after[2:] == [command_argv(command) for command in untouched[1:]]
    assert loader._refresh_bundled_shim_interpreters(data) is False


def test_a_row_naming_another_interpreter_that_still_exists_is_left_alone(tmp_path: Path) -> None:
    """Two installs can read one config -- a checkout's venv beside a ``uv tool``
    install, or a worktree's beside the main checkout's. Pointing every row at the
    interpreter of whichever loaded last made each load from the other install
    rewrite the file the first had just written (measured: six loads alternating
    two existing interpreters, five rewrites), and the TUI's server reloads the
    config on every turn. An interpreter that still exists can still launch the
    adapter, so only one that is gone is replaced: the file is written once, by
    the first install to read it after the move, and never again."""
    import sys

    from raven.agent.subagent.presets import BUNDLED_SHIM_PRESETS

    other = tmp_path / "other-install" / "bin" / "python"
    other.parent.mkdir(parents=True)
    other.write_text("")
    other.chmod(0o755)
    agent = sorted(BUNDLED_SHIM_PRESETS)[0]
    command = _shipped_shim_command(agent).replace(sys.executable, str(other))
    assert command != _shipped_shim_command(agent), "the fixture must name another interpreter"
    p = tmp_path / "config.json"
    _write(
        p, {"subagents": {"agents": [{"name": "Mirasim Claude", "kind": "acp", "preset": agent, "command": command}]}}
    )
    _stamp_path(p).write_text(json.dumps({"version": CURRENT_CONFIG_VERSION}), encoding="utf-8")
    before = p.read_bytes()

    cfg = load_config(p)

    assert [a.command for a in cfg.subagents.agents] == [command]
    assert p.read_bytes() == before


def test_the_verdict_switch_goes_and_says_why(tmp_path: Path) -> None:
    """Up to this release `subagentDag.verdictEnabled` could turn node judgement off.
    Judgement is always on now, and the strict config models refuse an unknown key, so
    a config that still carries it would not load at all. The floor drops either
    spelling, tells the user once, and leaves the neighbours alone."""
    p = tmp_path / "config.json"
    _write(p, {"subagentDag": {"verdictEnabled": False, "verdictModel": "cheap/tier"}})
    _stamp_path(p).write_text(json.dumps({"version": 13}), encoding="utf-8")

    drain_migration_notices()
    load_config(p)

    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert on_disk["subagentDag"] == {"verdictModel": "cheap/tier"}
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = drain_migration_notices()
    assert len([n for n in notices if "verdictEnabled" in n]) == 1, notices

    load_config(p)
    assert drain_migration_notices() == []


def test_the_verdict_switch_goes_under_its_snake_spelling_too() -> None:
    from raven.config import loader

    loader._migration_notices.clear()
    snake = {"subagent_dag": {"verdict_enabled": True, "max_continuations": 3}}
    assert loader._migrate_retired_verdict_switch(snake, notify=True) is True
    assert snake == {"subagent_dag": {"max_continuations": 3}}
    assert len(loader.drain_migration_notices()) == 1


@pytest.mark.parametrize("retired", ["auto", "boxlite"])
def test_a_boxlite_sandbox_block_is_rewritten_for_openshell_on_disk(tmp_path: Path, retired: str) -> None:
    """The raw config has readers of its own (the raven_config tool, onboarding), so
    the retired backend and its two keys leave the file, not only the loaded model;
    the neighbours stay, the user is told once, and a second load changes nothing."""
    p = tmp_path / "config.json"
    _write(
        p,
        {
            "tools": {
                "sandbox": {"backend": retired, "debug": {"enabled": True}, "diskSizeGb": 20, "cpus": 4},
                "restrictToWorkspace": True,
            }
        },
    )
    _stamp_path(p).write_text(json.dumps({"version": 15}), encoding="utf-8")

    drain_migration_notices()
    cfg = load_config(p)

    assert cfg.tools.sandbox.backend == "openshell"
    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert on_disk["tools"] == {"sandbox": {"backend": "openshell", "cpus": 4}, "restrictToWorkspace": True}
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = drain_migration_notices()
    assert len([n for n in notices if "tools.sandbox" in n]) == 3, notices

    before = p.read_bytes()
    load_config(p)
    assert p.read_bytes() == before
    assert drain_migration_notices() == []


def test_a_current_sandbox_block_is_left_byte_for_byte() -> None:
    from raven.config import loader

    for block in ({"tools": {"sandbox": {"backend": "openshell", "gateway": "dev"}}}, {"tools": {}}, {}):
        before = json.dumps(block)
        assert loader._migrate_retired_sandbox_backend(block, notify=True) is False
        assert json.dumps(block) == before
    assert loader.drain_migration_notices() == []


def test_the_verdict_switch_is_dropped_from_the_extension_blocks_in_memory_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`load_raven_config` reads the file again for the extension blocks, after the
    base loader has persisted its rewrite. Its pass has to drop the retired switch
    itself: the file it reads may still carry it, and the extension model forbids
    unknown keys, so a pass that only persisted would raise instead of loading."""
    from raven.config import loader
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"subagentDag": {"verdictEnabled": False, "verdictModel": "cheap/tier"}})
    _stamp_path(p).write_text(json.dumps({"version": 13}), encoding="utf-8")
    # The disk rewrite is not what is under test here, and a file left as it is
    # keeps the in-memory pass's own strip the only thing that can make this load.
    monkeypatch.setattr(loader, "_persist_migrations", lambda *args, **kwargs: None)
    drain_migration_notices()

    cfg = load_raven_config(p)

    assert cfg.subagent_dag.verdict_model == "cheap/tier"
    assert json.loads(p.read_text(encoding="utf-8"))["subagentDag"]["verdictEnabled"] is False, (
        "the disk rewrite was switched off, so a load that succeeded proves the in-memory strip"
    )
    assert len([n for n in drain_migration_notices() if "verdictEnabled" in n]) == 1


def test_the_verdict_switch_set_again_after_its_floor_still_loads(tmp_path: Path) -> None:
    """The switch can come back to a config its floor already cleaned: the build before
    this one reads the stamp as current, keeps it, and accepts the key, so a rollback, or
    a second install sharing the home, can write it again. The extension model would then
    refuse the whole config, so the strip holds on every load, without a second notice."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"subagentDag": {"verdictEnabled": False, "verdictModel": "cheap/tier"}})
    _stamp_path(p).write_text(json.dumps({"version": CURRENT_CONFIG_VERSION}), encoding="utf-8")
    drain_migration_notices()

    cfg = load_raven_config(p)

    assert cfg.subagent_dag.verdict_model == "cheap/tier"
    assert [n for n in drain_migration_notices() if "verdictEnabled" in n] == []


def _sandbox_network_floor(
    tmp_path: Path, sandbox: dict, permissions: dict | None = None
) -> tuple[dict, list[str], object]:
    p = tmp_path / "config.json"
    body: dict = {"tools": {"sandbox": {"backend": "openshell", **sandbox}}}
    if permissions is not None:
        body["permissions"] = permissions
    _write(p, body)
    _stamp_path(p).write_text(json.dumps({"version": 16}), encoding="utf-8")
    drain_migration_notices()
    cfg = load_config(p)
    return json.loads(p.read_text(encoding="utf-8")), drain_migration_notices(), cfg


def test_allow_net_true_becomes_the_open_default(tmp_path: Path) -> None:
    on_disk, notices, cfg = _sandbox_network_floor(tmp_path, {"allowNet": True})
    assert "allowNet" not in on_disk["tools"]["sandbox"]
    assert on_disk["permissions"]["network"] == {"default": "open", "rules": []}
    assert cfg.permissions.network.default == "open"
    assert len([n for n in notices if "allowNet" in n]) == 1


def test_an_allowlist_keeps_its_hosts_and_its_two_ports(tmp_path: Path) -> None:
    on_disk, _, cfg = _sandbox_network_floor(tmp_path, {"allowNet": ["pypi.org", "files.pythonhosted.org"]})
    assert on_disk["permissions"]["network"]["default"] == "closed"
    assert [(r["host"], r["ports"]) for r in on_disk["permissions"]["network"]["rules"]] == [
        ("pypi.org", [80, 443]),
        ("files.pythonhosted.org", [80, 443]),
    ]
    assert cfg.permissions.network.default == "closed"


def test_old_allowlist_entries_no_rule_can_hold_are_left_out_and_named(tmp_path: Path) -> None:
    """The old field took any string; a host and port becomes a rule for that port,
    and what is still no host name is left out, which only narrows a closed list."""
    entries = ["localhost:8080", "10.0.0.0/8", "*.io", "https://example.com", "pypi.org"]
    on_disk, notices, cfg = _sandbox_network_floor(tmp_path, {"allowNet": entries})
    assert [(r["host"], r["ports"]) for r in on_disk["permissions"]["network"]["rules"]] == [
        ("localhost", [8080]),
        ("pypi.org", [80, 443]),
    ]
    assert cfg.permissions.network.default == "closed"
    (notice,) = [n for n in notices if "allowNet" in n]
    for left_out in ("10.0.0.0/8", "*.io", "https://example.com"):
        assert left_out in notice


def test_a_star_list_keeps_the_open_default_and_adds_the_rest(tmp_path: Path) -> None:
    on_disk, _, _ = _sandbox_network_floor(tmp_path, {"allow_net": ["*", "example.com"]})
    assert on_disk["permissions"]["network"]["default"] == "open"
    assert [r["host"] for r in on_disk["permissions"]["network"]["rules"]] == ["example.com"]
    assert "allow_net" not in on_disk["tools"]["sandbox"]


def test_an_existing_permissions_network_wins_over_the_old_key(tmp_path: Path) -> None:
    on_disk, notices, _ = _sandbox_network_floor(
        tmp_path, {"allowNet": True}, permissions={"network": {"default": "closed"}}
    )
    assert on_disk["permissions"]["network"] == {"default": "closed"}
    assert "allowNet" not in on_disk["tools"]["sandbox"]
    assert len([n for n in notices if "allowNet" in n]) == 1


def test_the_sandbox_network_floor_runs_once_and_is_silent_the_second_time(tmp_path: Path) -> None:
    _sandbox_network_floor(tmp_path, {"allowNet": False})
    p = tmp_path / "config.json"
    before = p.read_bytes()
    load_config(p)
    assert p.read_bytes() == before
    assert drain_migration_notices() == []


@pytest.mark.parametrize(
    ("value", "default"),
    [("false", "closed"), (0, "closed"), ("true", "open"), (5, "closed"), ({"hosts": []}, "closed"), (None, "closed")],
)
def test_an_allow_net_value_is_read_the_way_the_old_field_read_it(tmp_path: Path, value, default) -> None:
    on_disk, _, cfg = _sandbox_network_floor(tmp_path, {"allowNet": value})
    assert on_disk["permissions"]["network"]["default"] == default
    assert cfg.permissions.network.default == default


def test_a_returning_allow_net_is_still_read_into_permissions_in_memory(tmp_path: Path) -> None:
    p = tmp_path / "config.json"
    _write(p, {"tools": {"sandbox": {"backend": "openshell", "allowNet": False}}})
    _stamp_path(p).write_text(json.dumps({"version": CURRENT_CONFIG_VERSION}), encoding="utf-8")
    assert load_config(p).permissions.network.default == "closed"


_PUSH_ERA_SKILL_FORGE = {
    "discovery": "push",
    "rewriteEnabled": False,
    "rewriteMaxTokens": 4096,
    "injectionMode": "summary",
    "injectMax": 3,
    "llmGateEnabled": True,
    "llmGateMaxSelect": 1,
    "llmGatePoolSize": 12,
    "llmGateModel": "cheap/tier",
    "llmGateProvider": "acme",
    "llmGateTemperature": 0.2,
    "llmGateMaxTokens": 2048,
    "blocklist": ["noisy"],
    "router": {"topK": 4, "rrfK": 20},
}


def test_the_push_discovery_settings_go_and_a_push_config_is_told(tmp_path: Path) -> None:
    """Skills reach the model one way now, so the settings of the other way are
    gone from the strict model. A config still carrying them would not load at
    all; the floor drops every one of them, tells the user once, and leaves the
    rest of the block alone."""
    p = tmp_path / "config.json"
    _write(p, {"skillForge": dict(_PUSH_ERA_SKILL_FORGE, router={"topK": 4, "rrfK": 20})})
    _stamp_path(p).write_text(json.dumps({"version": 15}), encoding="utf-8")

    drain_migration_notices()
    load_config(p)

    on_disk = json.loads(p.read_text(encoding="utf-8"))
    assert on_disk["skillForge"] == {"blocklist": ["noisy"], "router": {"rrfK": 20}}
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    notices = [n for n in drain_migration_notices() if "skillForge" in n]
    assert len(notices) == 1, notices
    assert "`skillForge.discovery`" in notices[0]
    assert "read_skill" in notices[0], "a config that chose push hears how skills arrive now"

    load_config(p)
    assert drain_migration_notices() == []


def test_the_push_discovery_settings_go_under_their_snake_spelling_too() -> None:
    from raven.config import loader

    loader._migration_notices.clear()
    snake = {
        "skill_forge": {
            "discovery": "pull",
            "rewrite_enabled": True,
            "rewrite_max_tokens": 100,
            "injection_mode": "full_body",
            "inject_max": 2,
            "llm_gate_enabled": False,
            "llm_gate_max_select": 1,
            "llm_gate_pool_size": 12,
            "llm_gate_model": "cheap/tier",
            "llm_gate_provider": "acme",
            "llm_gate_temperature": 0.2,
            "llm_gate_max_tokens": 10,
            "always_max": 4,
            "router": {"top_k": 3, "rrf_k": 20},
        }
    }
    assert loader._migrate_retired_push_discovery(snake, notify=True) is True
    assert snake == {"skill_forge": {"always_max": 4, "router": {"rrf_k": 20}}}
    notices = loader.drain_migration_notices()
    assert len(notices) == 1, notices
    assert "`skill_forge.llm_gate_model`" in notices[0]
    assert "read_skill" not in notices[0], "a pull config changes nothing the user chose"


def test_a_config_without_push_settings_is_left_alone() -> None:
    from raven.config import loader

    loader._migration_notices.clear()
    untouched = {"skillForge": {"blocklist": [], "router": {"rrfK": 20}}}
    mangled = {"skillForge": ["not", "a", "table"], "skill_forge": {"router": "nor this"}}
    assert loader._migrate_retired_push_discovery(untouched, notify=True) is False
    assert loader._migrate_retired_push_discovery(mangled, notify=True) is False
    assert untouched == {"skillForge": {"blocklist": [], "router": {"rrfK": 20}}}
    assert loader.drain_migration_notices() == []


def test_the_push_discovery_settings_are_dropped_from_the_extension_block_in_memory_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`load_raven_config` reads the file again for the extension blocks. Its pass
    has to drop the retired settings itself: the file may still carry them, and
    `SkillForgeConfig` forbids unknown keys, so a pass that only persisted would
    raise instead of loading."""
    from raven.config import loader
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"skillForge": dict(_PUSH_ERA_SKILL_FORGE, router={"topK": 4, "rrfK": 20})})
    _stamp_path(p).write_text(json.dumps({"version": 15}), encoding="utf-8")
    monkeypatch.setattr(loader, "_persist_migrations", lambda *args, **kwargs: None)
    drain_migration_notices()

    cfg = load_raven_config(p)

    assert cfg.skill_forge.blocklist == ["noisy"]
    assert cfg.skill_forge.router.rrf_k == 20
    assert json.loads(p.read_text(encoding="utf-8"))["skillForge"]["discovery"] == "push", (
        "the disk rewrite was switched off, so a load that succeeded proves the in-memory strip"
    )
    assert len([n for n in drain_migration_notices() if "skillForge" in n]) == 1


def test_push_discovery_set_again_after_its_floor_still_loads(tmp_path: Path) -> None:
    """A build from before this floor reads the stamp as current, keeps the keys
    and accepts them, so a rollback or a second install sharing the home can
    write them back. The strict model would then refuse the whole config, so
    the strip holds on every load, without a second notice."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"skillForge": {"discovery": "push", "llmGateModel": "cheap/tier", "blocklist": ["noisy"]}})
    _stamp_path(p).write_text(json.dumps({"version": CURRENT_CONFIG_VERSION}), encoding="utf-8")
    drain_migration_notices()

    cfg = load_raven_config(p)

    assert cfg.skill_forge.blocklist == ["noisy"]
    assert [n for n in drain_migration_notices() if "skillForge" in n] == []


# ---------------------------------------------------------------------------
# The compaction shares are configurable; only their defaults moved
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("retain", "tail"), [(0.30, 0.20), (0.40, 0.25), (0.40, 0.30), (0.20, 0.15), (0.10, 0.09)])
def test_an_explicit_pair_is_honored(tmp_path: Path, retain: float, tail: float) -> None:
    """A config that names both shares loads them unchanged. Only the defaults
    moved; the two keys remain the operator's, and a pair that is valid
    against its own retain -- including a tail at or above the new default --
    is never second-guessed."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"retainRatio": retain, "tailKeepRatio": tail}}}})
    before = p.read_bytes()
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (retain, tail)
    assert p.read_bytes() == before, "an explicit pair is never rewritten"
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert drain_migration_notices() == []


def test_a_retain_only_override_keeps_the_default_tail(tmp_path: Path) -> None:
    """The retain key is honored and the absent tail inherits the new default."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"retainRatio": 0.30}}}})
    before = p.read_bytes()
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.30, 0.04)
    assert p.read_bytes() == before
    assert drain_migration_notices() == []


def test_a_config_with_no_shares_loads_the_new_defaults(tmp_path: Path) -> None:
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"tailKeepMessages": 4}}}})
    before = p.read_bytes()
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.10, 0.04)
    assert p.read_bytes() == before
    assert drain_migration_notices() == []


@pytest.mark.parametrize("tail", [0.25, 0.20, 0.10, 0.39, 0.50])
def test_a_tail_at_or_above_the_new_retain_default_is_lowered(tmp_path: Path, tail: float) -> None:
    """A tail the file set at or above the new implicit 0.10 is lowered to the
    shipped share.

    ``ContextCompactionConfig`` requires the tail share to sit strictly below
    the retain ratio. Before this release retain defaulted to 0.40 and now
    defaults to 0.10, so a file that customized only the tail -- values in
    ``[0.10, 0.40)`` were valid before -- would fail startup validation. The
    file carries no retain choice to preserve, so the tail is lowered to the
    shipped share instead of resurrecting the old 0.40 target.
    """
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"tailKeepRatio": tail}}}})
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.10, 0.04)
    written = json.loads(p.read_text(encoding="utf-8"))
    assert written["context"]["history"]["compacting"] == {"tailKeepRatio": 0.04}
    assert json.loads(_stamp_path(p).read_text(encoding="utf-8")) == {"version": CURRENT_CONFIG_VERSION}
    assert len([n for n in drain_migration_notices() if "tailKeepRatio" in n]) == 1

    before = p.read_bytes()
    load_raven_config(p)
    assert drain_migration_notices() == [], "the repair runs once"
    assert p.read_bytes() == before, "the lowered value is stable"


@pytest.mark.parametrize("tail", [0.09, 0.06, 0.04])
def test_a_tail_below_the_new_retain_default_is_kept(tmp_path: Path, tail: float) -> None:
    """A tail the file set below the new implicit 0.10 is left alone, and the
    file gets the new retain default -- not the old implicit 0.40."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"tailKeepRatio": tail}}}})
    before = p.read_bytes()
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.10, tail)
    assert p.read_bytes() == before, "a valid tail is never rewritten"
    assert drain_migration_notices() == []


def test_a_tail_only_config_in_snake_case_is_lowered_in_place(tmp_path: Path) -> None:
    """The writer resolves either spelling, so the lowered value goes back into
    the key the file already uses rather than introducing a second one."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"tail_keep_ratio": 0.25}}}})
    drain_migration_notices()

    cfg = load_raven_config(p)

    assert cfg.context.history.compacting.retain_ratio == 0.10
    assert cfg.context.history.compacting.tail_keep_ratio == 0.04
    written = json.loads(p.read_text(encoding="utf-8"))
    assert written["context"]["history"]["compacting"] == {"tail_keep_ratio": 0.04}


def test_a_large_tail_loads_on_the_extension_pass_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A read-only home must not turn the repair into a startup failure.

    ``load_raven_config`` reads the file again for the extension blocks after
    the base loader's disk rewrite. With that rewrite switched off, the
    in-memory pass is the only thing that can make the file load.
    """
    from raven.config import loader
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"tailKeepRatio": 0.25}}}})
    monkeypatch.setattr(loader, "_persist_migrations", lambda *args, **kwargs: None)
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.10, 0.04)
    written = json.loads(p.read_text(encoding="utf-8"))
    assert written["context"]["history"]["compacting"] == {"tailKeepRatio": 0.25}, "the disk pass was off"
    assert len([n for n in drain_migration_notices() if "tailKeepRatio" in n]) == 1


@pytest.mark.parametrize("tail", [0.05, 0.06])
def test_a_current_stamp_tail_only_config_keeps_the_new_default(tmp_path: Path, tail: float) -> None:
    """A partial config created after the release inherits the new default.

    Its tail is below the new implicit retain, so nothing needs repairing and
    the file is left alone.
    """
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"tailKeepRatio": tail}}}})
    _stamp_path(p).write_text(json.dumps({"version": CURRENT_CONFIG_VERSION}), encoding="utf-8")
    before = p.read_bytes()
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.10, tail)
    assert p.read_bytes() == before, "a valid post-migration file is not rewritten"
    assert drain_migration_notices() == []


def test_a_current_stamp_tail_above_the_new_default_is_lowered_too(tmp_path: Path) -> None:
    """The relation is an invariant, not a one-time migration: a stamped
    config can come back with a tail hand-edited past the default, and the
    next load lowers it and rewrites the file."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"tailKeepRatio": 0.25}}}})
    _stamp_path(p).write_text(json.dumps({"version": CURRENT_CONFIG_VERSION}), encoding="utf-8")
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.10, 0.04)
    written = json.loads(p.read_text(encoding="utf-8"))
    assert written["context"]["history"]["compacting"] == {"tailKeepRatio": 0.04}
    assert len([n for n in drain_migration_notices() if "tailKeepRatio" in n]) == 1


@pytest.mark.parametrize(
    "compacting",
    [{"retainRatio": 0.10, "tailKeepRatio": 0.50}, {"retainRatio": 0.30, "tailKeepRatio": 0.30}],
)
def test_an_inverted_pair_in_a_file_is_repaired(tmp_path: Path, compacting: dict) -> None:
    """A tail that is not below its own retain cannot be compacted into the
    target, so it is lowered to the shipped share and the pair loads."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": compacting}}})
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (compacting["retainRatio"], 0.04)


@pytest.mark.parametrize(
    "compacting",
    [
        {"retainRatio": -0.1},
        # The shipped tail share is not below this retain, so lowering it could
        # not repair the pair; that stays a startup failure.
        {"retainRatio": 0.03, "tailKeepRatio": 0.05},
    ],
)
def test_an_invalid_share_in_a_file_is_refused(tmp_path: Path, compacting: dict) -> None:
    """Out-of-domain values, and a pair the tail repair cannot fix, fail
    startup rather than being silently rewritten into something else."""
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": compacting}}})
    drain_migration_notices()

    with pytest.raises(ValueError, match="context.history.compacting"):
        load_raven_config(p)


def test_a_programmatic_inverted_pair_is_still_refused() -> None:
    """The loader repairs a file; direct construction keeps the model's own
    check, so a caller passing an impossible pair still sees the mistake."""
    from raven.config.raven import ContextCompactionConfig

    with pytest.raises(ValueError, match="tailKeepRatio"):
        ContextCompactionConfig(tail_keep_ratio=0.25)


def test_the_lowering_follows_the_shipped_retain_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The threshold is the shipped retain default, not a second literal.

    Moving the default to 0.06 moves the pair the repair refuses with it: a
    tail of 0.07 is then lowered, where the old 0.10 threshold would have
    kept it.
    """
    from raven.config import raven as raven_config
    from raven.config.raven import load_raven_config

    monkeypatch.setattr(raven_config, "SHIPPED_COMPACTION_RETAIN_RATIO", 0.06)
    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"tailKeepRatio": 0.07}}}})
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.10, 0.04)


def test_a_config_already_carrying_the_default_pair_is_left_alone(tmp_path: Path) -> None:
    from raven.config.raven import load_raven_config

    p = tmp_path / "config.json"
    _write(p, {"context": {"history": {"compacting": {"retainRatio": 0.10, "tailKeepRatio": 0.04}}}})
    before = p.read_bytes()
    drain_migration_notices()

    cfg = load_raven_config(p)

    loaded = cfg.context.history.compacting
    assert (loaded.retain_ratio, loaded.tail_keep_ratio) == (0.10, 0.04)
    assert p.read_bytes() == before
    assert drain_migration_notices() == []
