"""Configuration loading utilities."""

import json
import logging
import os
import re
import shutil
import sys
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Literal, NamedTuple

from pydantic import ValidationError

from raven.config import login_path
from raven.config.schema import Config
from raven.home import get_config_path, raven_home, set_config_path
from raven.sandbox.config import RETIRED_BACKENDS, RETIRED_KEYS
from raven.utils.atomic_io import atomic_read_text, atomic_replace, atomic_update

# Generation counter for the run-once config migrations below. Bump it, and add
# the matching rule, when a migration must run exactly once per config rather
# than on every load -- the watermark is what lets a user re-set by hand
# whatever a migration cleared. Kept out of the schema on purpose: see
# ``_stamp_path``.
CURRENT_CONFIG_VERSION = 22

# The generation that introduced each run-once migration. Each is gated on its
# own floor rather than on "is this config current", because those are not the
# same question: a config stamped at 1 is behind the current mark while having
# already been through generation 1. Gating the pair on one shared mark meant
# raising it to 2 for the provider migration re-opened the context-window one
# on every config that went through 0.1.11/0.1.12 -- deleting a
# ``contextWindowTokens: 65536`` the user had put back by hand, after our own
# notice invited them to. Adding a migration means adding a floor here.
# The stamp is a scalar: while the research rename holds it at six
# (_research_rename_pending), or a pi row waits to learn which pi its launch
# runs and holds it below that floor (_shim_pins_waiting), every later floor
# re-runs on each load too, so a new floor must keep the standing discipline --
# idempotent, and silent when it changes nothing.
_CONTEXT_WINDOW_MIGRATION = 1
_AUTO_PROVIDER_MIGRATION = 2
_RETIRED_GATEWAY_WEB_MIGRATION = 3
_LEGACY_LEAVES_MIGRATION = 4
_PHANTOM_KNOBS_MIGRATION = 5
_VENDORED_TREE_MIGRATION = 6
_RESEARCH_RENAME_MIGRATION = 7
_EMBEDDING_HOME_MIGRATION = 8
_EMBEDDING_SHAPE_MIGRATION = 9
_RETIRED_DEEP_RESEARCH_MIGRATION = 10
_SHIM_PIN_MIGRATION = 11
_DISPLAY_ONLY_ADDRESS_MIGRATION = 12
_PLANTED_CRON_TIMEZONE_MIGRATION = 13
_RETIRED_VERDICT_SWITCH_MIGRATION = 14
_SHIM_PIN_REFRESH_MIGRATION = 15
_RETIRED_SANDBOX_BACKEND_MIGRATION = 16
_SANDBOX_NETWORK_MIGRATION = 17
_RETIRED_PUSH_DISCOVERY_MIGRATION = 18
_SHIM_PIN_REFRESH_2_MIGRATION = 19
_RETIRED_CURATOR_MIGRATION = 20
_SHIM_PIN_REFRESH_3_MIGRATION = 21
_SHIM_PIN_REFRESH_4_MIGRATION = 22

# The context window every pre-0.1.11 bootstrap wrote to disk verbatim: back
# then ``AgentDefaults.context_window_tokens`` defaulted to this number and
# ``save_config`` dumped every default. A pin is honoured over the model's real
# window by design, so on an upgraded install this exact value silently caps
# every model at 64k -- see ``_migrate_legacy_context_window``.
LEGACY_CONTEXT_WINDOW_TOKENS = 65_536

# The cron zone the same pre-0.1.13 bootstrap dump planted: ``CronConfig``
# defaulted to it while nothing read the field. New cron jobs now capture the
# field, so a planted copy would move every upgraded install's reminders onto
# this zone -- see ``_migrate_planted_cron_timezone``.
PLANTED_CRON_TIMEZONE = "Asia/Shanghai"

# Single source of truth for Raven extension block keys.
# Both _migrate_config (pop before base Config validates) and
# load_raven_config (extract into overrides) reference this.
# Add new extension blocks here — one place, no duplication.
EXTENSION_KEYS = (
    "context",
    "sentinel",
    "tokenWise",
    "skillForge",
    "token_wise",
    "skill_forge",
    # Each key is listed in both camelCase (preferred
    # by config files) and snake_case (preferred by Python).
    "plugins",
    "memory",
    # Runtime block: checkpoint policy etc.
    "runtime",
    # In-tree observability tracing (raven.tracing).
    "tracing",
    # Model-generated session titles (raven.session.title). Absent from this
    # tuple the block is not merely ignored: the base loader forbids extras, so
    # a config file carrying it fails validation and takes the whole config
    # down with it -- including the documented way to turn the feature off.
    "sessionTitle",
    "session_title",
    # DAG node judging: verdict model/timeout, evidence budget, adjudication
    # (raven.agent.subagent). Same consequence as sessionTitle above if
    # omitted: the block fails base Config validation instead of being read.
    "subagentDag",
    "subagent_dag",
    "subagentQuestions",
    "subagent_questions",
    # Eval Engine judge hooks (raven.eval_engine), off by default. Same
    # consequence as sessionTitle above if omitted: the documented way to turn
    # the engine on would fail base Config validation.
    "evalEngine",
    "eval_engine",
    "translate",
    # The model that reads a picture (raven.knowledge describes figures with
    # it). Same consequence as sessionTitle above if omitted: a config carrying
    # the block would fail base Config validation instead of being read.
    "vision",
    "knowledge",
    # Raven's own embedding endpoint, used by the knowledge base. Same
    # consequence as sessionTitle above if omitted: a config carrying the
    # block would fail base Config validation instead of being read.
    "embedding",
    # Session housekeeping the settings page controls (raven.rpc.methods.session).
    # Same consequence as sessionTitle above if omitted.
    "sessions",
    # Portable Agent Plugins 1.0 packages (raven.agent_plugins). Same
    # consequence as sessionTitle above if omitted: a config carrying the
    # block would fail base Config validation instead of being read.
    "agentPlugins",
    "agent_plugins",
)

# Paths already warned about as malformed in this process; repeated
# load_config calls (status/doctor load more than once) warn only once.
__all__ = [
    "ConfigReadError",
    "get_config_path",
    "load_config",
    "raven_home",
    "read_raw_or_raise",
    "set_config_path",
]

_warned_paths: set[str] = set()

# User-facing lines produced by a migration that actually changed something,
# waiting to be printed by whichever CLI entry point owns the terminal.
# Migrations run inside the loader, which has no console of its own and whose
# logs land in a file nobody reads; a config the user can see us edit has to be
# announced where the user is looking. Drained, not read, so N loads per
# process yield one telling.
_migration_notices: list[str] = []


class ConfigReadError(Exception):
    """An existing config file could not be parsed. Callers doing a
    read-modify-write MUST NOT proceed: overwriting would replace the user's
    whole config with just their section (data loss). Only a genuinely-absent
    file is safe to create fresh.

    Deliberately NOT a RuntimeError: the CLI write commands wrap their ops in a
    broad ``except RuntimeError`` (for provider OAuth-refusal etc.), and we want
    a parse error to bypass those and reach the single ``run()`` handler (or a
    caller's explicit ``except ConfigReadError``), not be swept up implicitly."""


def read_raw_or_raise(path: Path) -> dict[str, Any]:
    """Read a config file as raw JSON for a read-modify-write cycle.

    Returns ``{}`` ONLY when the file is absent. A present-but-unreadable file
    raises :class:`ConfigReadError` rather than returning ``{}`` -- returning
    ``{}`` and then writing was the bug that wiped a real config over a lone
    JSON syntax error (e.g. a // comment). The single read path for every
    ``update_*`` write module.

    The read goes through the retrying reader, because the writers publish by
    replacing the file: on Windows a reader that holds the old file is refused
    with a sharing violation, and a refusal there would be a false one -- the
    file is being published, not broken.
    """
    if not path.exists():
        return {}
    try:
        text = atomic_read_text(path)
        if text is None:
            return {}  # vanished between the check and the read: absent, like above
        if not text.strip():
            return {}  # empty file: no data to lose, safe to create fresh (like absent)
        data = json.loads(text)
        # A valid-JSON non-object (null / list / scalar) is not a usable config;
        # return {} so callers get a mapping (not None) without an AttributeError.
        return data if isinstance(data, dict) else {}
    except PermissionError as exc:
        # The retry has already given the writer time to finish, so this is a
        # reader that lost the race for good -- a file held open by someone
        # else, not a file that will not parse. Saying "not valid JSON" would
        # blame the file for the reader's timing.
        raise ConfigReadError(
            f"{path} could not be read ({exc}); another process holds it open. Your config was left unchanged."
        ) from exc
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
        raise ConfigReadError(
            f"{path} is not valid JSON ({exc}). Fix it first (JSON allows no comments or "
            "trailing commas); your config was left unchanged."
        ) from exc


def drain_migration_notices() -> list[str]:
    """Take the pending migration notices, clearing them.

    Drained rather than read so that a process loading the config several times
    (status and doctor do; the TUI RPC server reloads every turn) tells the user
    once. Callers own the console they print them to.
    """
    notices = list(_migration_notices)
    _migration_notices.clear()
    return notices


def _stamp_path(config_path: Path) -> Path:
    """Where the migration watermark for ``config_path`` lives.

    Deliberately NOT inside the config: ``Config`` is ``extra='forbid'`` and
    ``load_config`` raises on a validation error, so a key this build knows and
    an older one does not turns every older build into a hard boot failure --
    a reverted release, a pinned older version, or just a second checkout
    sharing the same ~/.raven. A sidecar is ours to write and invisible to any
    build that has never heard of it, which also keeps a revert of this change
    clean.

    Sibling of the config so a ``--config`` path or a second instance gets its
    own watermark rather than borrowing the default one's.
    """
    return config_path.with_name(config_path.stem + ".migrations.json")


def _migration_version(config_path: Path) -> int:
    """Which generation of stamped migrations ``config_path`` has been through.

    Absent / unreadable / malformed all mean generation 0: the migrations are
    written to be safe to re-run, so erring towards running them beats trusting
    a file we could not parse.
    """
    try:
        data = json.loads(_stamp_path(config_path).read_text(encoding="utf-8"))
        return int(data["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _write_migration_version(config_path: Path, version: int = CURRENT_CONFIG_VERSION) -> None:
    """Record that this config has been through the current migrations.

    Written even when nothing needed changing -- this is our file, not the
    user's, so stamping it costs the user nothing and buys the guarantee that
    matters: from here on, a ``contextWindowTokens`` the user sets by hand is
    never second-guessed, whatever its value. ``version`` lets a pass whose
    work is blocked (the research rename waiting on a freed name) hold the
    stamp at the floor below, so that one pass retries on later loads.
    """
    stamp = _stamp_path(config_path)
    try:
        atomic_replace(stamp, json.dumps({"version": version}) + "\n")
    except OSError as exc:
        logging.getLogger(__name__).debug("Could not write the migration stamp %s: %s", stamp, exc)


def _migrate_legacy_context_window(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Clear the retired 65536 context-window pin. True when ``data`` changed.

    Callers gate this on ``_CONTEXT_WINDOW_MIGRATION`` -- its own floor, not the
    current mark -- because the value carries no provenance: 65536 written by the
    old bootstrap and 65536 chosen by a user are the same three bytes. Running it
    once means we clear what we planted; from then on the number is the user's,
    and the ladder in ``providers.rates.effective_context_window`` honours it like
    any other pin. A later generation must not bring this back: the user we would
    hit is the one who read our notice and put the line back on purpose.

    ``notify`` is for the caller that has a user to tell -- the persist pass
    re-runs this on the raw file and must not double-announce.
    """
    agents = data.get("agents")
    defaults = agents.get("defaults") if isinstance(agents, dict) else None
    if not isinstance(defaults, dict):
        return False

    changed = False
    for legacy_key in ("contextWindowTokens", "context_window_tokens"):
        if defaults.get(legacy_key) == LEGACY_CONTEXT_WINDOW_TOKENS:
            defaults.pop(legacy_key)
            changed = True
            logging.getLogger(__name__).info(
                "Migrated: dropped agents.defaults.%s (the retired 65536 default)",
                legacy_key,
            )

    if not changed:
        return False

    notice = (
        f"Removed the leftover `contextWindowTokens: {LEGACY_CONTEXT_WINDOW_TOKENS}` from your config (an old "
        "default, written there by earlier versions). The context window now follows each model's real size. "
        "Put the line back if you did want that number -- for an endpoint served with a smaller window, for "
        "instance."
    )
    # Deduped, not just drained: the extension loader migrates its own read of
    # the same file, so one command can walk this path twice before anything is
    # printed.
    if notify and notice not in _migration_notices:
        _migration_notices.append(notice)
    return True


def _migrate_auto_provider(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Write down the vendor an ``auto`` config was in fact resolving to.

    ``agents.defaults.provider: "auto"`` never detected anything. For a bare
    model id it walked ``PROVIDERS`` in registry order and took the first
    configured one that claimed the id -- so with both anthropic and openrouter
    keyed, ``gpt-4.1`` went to openrouter over openai because openrouter sits
    third in a list and openai eighth. Which vendor's key paid for a call was
    decided by an array index.

    So the value is resolved once, here, and written down. Behaviour does not
    change -- the answer is exactly what the old derivation would have given --
    but it becomes something the user can read in their own file and argue
    with. A config the resolution cannot answer for (no configured provider
    serves that model) is left alone: an empty provider is reported where it is
    used, which is a better failure than a vendor picked to fill the blank.
    """
    agents = data.get("agents")
    defaults = agents.get("defaults") if isinstance(agents, dict) else None
    if not isinstance(defaults, dict):
        return False
    current = defaults.get("provider")
    if current not in (None, "", "auto"):
        return False

    try:
        # Keep only what ``Config`` declares, by field name or alias. ``Config``
        # is extra='forbid', and this runs before the shims that relocate legacy
        # top-level blocks, so a config still carrying ``skillRouter`` would fail
        # the probe -- and be stamped anyway, so it would never be retried. That
        # lands on the oldest configs, which are the ones most likely to still
        # say ``auto``. A name filter rather than a pop list: the next shim adds
        # a legacy key without having to remember this one.
        allowed = {name for name in Config.model_fields}
        allowed |= {f.alias for f in Config.model_fields.values() if f.alias}
        probe = {k: v for k, v in data.items() if k in allowed}
        probe_agents = dict(agents or {})
        probe_defaults = dict(defaults)
        probe_defaults["provider"] = "auto"
        probe_agents["defaults"] = probe_defaults
        probe["agents"] = probe_agents
        resolved = Config.model_validate(probe)._match_provider()[1]
    except Exception as exc:
        logging.getLogger(__name__).debug("could not resolve the implicit provider: %s", exc)
        return False
    if not resolved:
        return False

    defaults["provider"] = resolved
    logging.getLogger(__name__).info("Migrated: agents.defaults.provider %r -> %r", current, resolved)
    notice = (
        f"Wrote `provider: {resolved}` into your config. It was unset, which used to mean "
        "'pick one by walking a list' -- the same vendor you were already getting, now "
        "written down instead of inferred. Change it if that is not the one you meant."
    )
    if notify and notice not in _migration_notices:
        _migration_notices.append(notice)
    return True


def _persist_migrations(path: Path, from_version: int = 0, *, refresh_interpreters: bool = False) -> None:
    """Apply the stamped migrations to the file itself, then stamp. Best effort.

    Re-reads the raw file instead of reusing the mapping ``load_config`` already
    migrated: that one has the extension blocks popped (see
    ``pop_extension_keys``), so writing it back would delete the user's memory /
    plugins / skillForge sections. ``save_config`` is no use here either -- it
    dumps every default (~8 KB), re-planting the very kind of fossil this
    migration exists to pull out. So: surgical edit, atomic replace.

    A config that needed no edit is left byte for byte alone; only the sidecar
    stamp is written. Commands like ``provider use`` promise not to touch a
    config they decided against changing, and that promise is theirs to keep,
    not ours to spend.

    Silent on failure (read-only home): the in-memory migration already made
    this process correct, and the write only serves to keep the file from
    disagreeing with it.
    """

    rename_pending = False
    pins_waiting: int | None = None
    final = _shim_pin_final_destinations(from_version)

    def _apply(_text: str | None) -> tuple[str | None, bool]:
        nonlocal rename_pending, pins_waiting
        # Re-read inside the transaction so the migrated content is exactly
        # what is on disk while the lock is held -- an update_* writer cannot
        # slip an edit in between this read and the replace.
        try:
            raw = read_raw_or_raise(path)
        except ConfigReadError:
            return None, False

        changed = False
        if raw:
            # Gated on the same per-migration floors the in-memory pass used, so the
            # file and the loaded config owe each other nothing: persisting a
            # migration the load path skipped would write an edit this process is
            # not running on.
            if from_version < _CONTEXT_WINDOW_MIGRATION:
                changed = _migrate_legacy_context_window(raw) or changed
            if from_version < _AUTO_PROVIDER_MIGRATION:
                changed = _migrate_auto_provider(raw) or changed
            if from_version < _RETIRED_GATEWAY_WEB_MIGRATION:
                changed = _migrate_retired_gateway_web(raw) or changed
            if from_version < _LEGACY_LEAVES_MIGRATION:
                changed = _migrate_legacy_leaves(raw) or changed
            if from_version < _PHANTOM_KNOBS_MIGRATION:
                changed = _migrate_phantom_knobs(raw) or changed
            if from_version < _VENDORED_TREE_MIGRATION:
                changed = _migrate_vendored_tree_rows(raw) or changed
            if from_version < _RESEARCH_RENAME_MIGRATION:
                changed = _migrate_research_rename(raw) or changed
                rename_pending = _research_rename_pending(raw)
            if from_version < _EMBEDDING_HOME_MIGRATION:
                changed = _migrate_embedding_home(raw, config_path=path) or changed
            if from_version < _EMBEDDING_SHAPE_MIGRATION:
                changed = _migrate_embedding_shape(raw, config_path=path) or changed
            if from_version < _RETIRED_DEEP_RESEARCH_MIGRATION:
                changed = _migrate_retired_deep_research(raw) or changed
            if from_version < _SHIM_PIN_MIGRATION:
                changed = _migrate_retired_shim_pins(raw, _RETIRED_SHIM_COMMANDS[_SHIM_PIN_MIGRATION], final) or changed
            if from_version < _DISPLAY_ONLY_ADDRESS_MIGRATION:
                changed = _migrate_display_only_addresses(raw) or changed
            if from_version < _PLANTED_CRON_TIMEZONE_MIGRATION:
                changed = _migrate_planted_cron_timezone(raw) or changed
            if from_version < _RETIRED_VERDICT_SWITCH_MIGRATION:
                changed = _migrate_retired_verdict_switch(raw) or changed
            if from_version < _SHIM_PIN_REFRESH_MIGRATION:
                retired = _RETIRED_SHIM_COMMANDS[_SHIM_PIN_REFRESH_MIGRATION]
                changed = _migrate_retired_shim_pins(raw, retired, final) or changed
                if _shim_pins_waiting(raw, retired, final):
                    pins_waiting = _SHIM_PIN_REFRESH_MIGRATION
            if from_version < _RETIRED_SANDBOX_BACKEND_MIGRATION:
                changed = _migrate_retired_sandbox_backend(raw) or changed
            if from_version < _SANDBOX_NETWORK_MIGRATION:
                changed = _migrate_sandbox_network(raw) or changed
            if from_version < _RETIRED_PUSH_DISCOVERY_MIGRATION:
                changed = _migrate_retired_push_discovery(raw) or changed
            if from_version < _SHIM_PIN_REFRESH_2_MIGRATION:
                changed = (
                    _migrate_retired_shim_pins(raw, _RETIRED_SHIM_COMMANDS[_SHIM_PIN_REFRESH_2_MIGRATION], final)
                    or changed
                )
            if from_version < _SHIM_PIN_REFRESH_3_MIGRATION:
                retired = _RETIRED_SHIM_COMMANDS[_SHIM_PIN_REFRESH_3_MIGRATION]
                changed = _migrate_retired_shim_pins(raw, retired, final) or changed
                if _shim_pins_waiting(raw, retired, final):
                    pins_waiting = min(pins_waiting or _SHIM_PIN_REFRESH_3_MIGRATION, _SHIM_PIN_REFRESH_3_MIGRATION)
            if from_version < _SHIM_PIN_REFRESH_4_MIGRATION:
                retired = _RETIRED_SHIM_COMMANDS[_SHIM_PIN_REFRESH_4_MIGRATION]
                changed = _migrate_retired_shim_pins(raw, retired, final) or changed
                if _shim_pins_waiting(raw, retired, final):
                    pins_waiting = min(pins_waiting or _SHIM_PIN_REFRESH_4_MIGRATION, _SHIM_PIN_REFRESH_4_MIGRATION)
            if from_version < _RETIRED_CURATOR_MIGRATION:
                changed = _migrate_retired_curator(raw) or changed
            # Ungated like the interpreter refresh below: a relation, not a
            # generation, so a stamped file that broke it is rewritten too.
            changed = _repair_compaction_tail_ratio(raw) or changed
            if refresh_interpreters:
                changed = _refresh_bundled_shim_interpreters(raw) or changed
        if not changed:
            return None, True
        return json.dumps(raw, indent=2, ensure_ascii=False), True

    try:
        parsed = atomic_update(path, _apply)
    except OSError as exc:
        logging.getLogger(__name__).debug("Could not persist config migration to %s: %s", path, exc)
        return

    if parsed:
        target = CURRENT_CONFIG_VERSION
        if pins_waiting is not None:
            target = pins_waiting - 1
        if rename_pending:
            target = _RESEARCH_RENAME_MIGRATION - 1
        _write_migration_version(path, version=target)


# The raw channel sections, exactly as the file spells them (sparse: only what
# the user set). The delivery path reads cargo from here through the admission
# door, so declared defaults -- not the central model's -- own an absent key.
# Keyed by config path, so loads of different files never clobber each other;
# a malformed section yields an empty slice and a warning rather than taking
# the load down (the socket half still validates).
_channel_slices: dict[str, dict[str, dict]] = {}


def channel_cargo_slice(name: str) -> dict:
    """The sparse, file-true cargo slice for one channel (empty when unset)."""
    return dict(_channel_slices.get(str(get_config_path()), {}).get(name, {}))


def _stash_channel_slices(data: dict, path: Path) -> None:
    entry = _channel_slices.setdefault(str(path), {})
    entry.clear()
    channels = data.get("channels")
    if not isinstance(channels, dict):
        return
    for name, section in channels.items():
        if isinstance(section, dict):
            entry[name] = dict(section)
        elif name not in _CHANNELS_SECTION_FIELDS:
            logging.getLogger(__name__).warning("channels.%s is not a table; its cargo reads as unset", name)


def _channels_section_fields() -> frozenset[str]:
    """The section-wide scalar keys of ``channels`` (``sendProgress`` and its
    kin), in both spellings, so a setting is never mistaken for a channel
    whose cargo failed to parse."""
    from pydantic.alias_generators import to_camel

    from raven.config.schema import ChannelsConfig

    names = set(ChannelsConfig.model_fields)
    return frozenset(names | {to_camel(n) for n in names})


_CHANNELS_SECTION_FIELDS = _channels_section_fields()


def load_config(config_path: Path | None = None) -> Config:
    """
    Load configuration from file or create default.

    Args:
        config_path: Optional path to config file. Uses default if not provided.

    Returns:
        Loaded configuration object.
    """
    path = config_path or get_config_path()

    # A load that boots on defaults drops only its own path's cargo slices:
    # stale cargo must not stay authoritative for a defaults model, and a
    # failed probe of an unrelated path (secret scanning walks candidate
    # configs) must not wipe this file's slices either.
    _channel_slices.pop(str(path), None)
    config: Config | None = None
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError(f"Config at {path} must be a JSON object")
            # Read the watermark before the migrations run, and let it gate
            # them: once stamped, this costs one small sidecar read per load
            # (the TUI RPC server reloads every turn) and nothing else.
            from_version = _migration_version(path)
            unstamped = from_version < CURRENT_CONFIG_VERSION
            # Ungated, unlike the migrations below it: this one corrects a path
            # that follows the running install, so it has to reach a config this
            # same build wrote, not only one an older build left behind. Run here
            # rather than left to ``_migrate_config`` so its own answer -- did a
            # row move? -- is what decides whether the file is rewritten.
            reinterpreted = _refresh_bundled_shim_interpreters(data)
            # Ungated for the same reason: the relation must hold for a config
            # this build wrote too, so a stamped file that came back out of
            # range is repaired here and rewritten by the persist call below.
            tail_repaired = _repair_compaction_tail_ratio(data, notify=True)
            data = _migrate_config(data, from_version=from_version, config_path=path)
            _stash_channel_slices(data, path)
        except json.JSONDecodeError as e:
            # Boot on defaults for a malformed file (a transient mid-write race
            # shouldn't brick callers) but warn LOUDLY -- a persistent syntax
            # error would else revert every setting with no visible cause.
            # Raising instead needs atomic save_config first (separate change).
            msg = (
                f"config at {path} is not valid JSON ({e}) -- IGNORING it and running on "
                "DEFAULTS. Fix the file (JSON allows no comments or trailing commas) and restart."
            )
            # Single user-visible channel: the stderr print (visible under any
            # loguru sink config). The log-file trace uses stdlib logging, NOT
            # loguru — loguru's default sink echoes DEBUG to stderr, which
            # would re-duplicate the warning on plain CLI runs; the stdlib
            # record reaches the file sink via the CLI's logging intercept.
            if str(path) not in _warned_paths:
                _warned_paths.add(str(path))
                print(f"WARNING: {msg}", file=sys.stderr)
            logging.getLogger(__name__).debug(msg)
        else:
            # A clean parse re-arms the warning: the dedup exists to silence
            # repeated loads of the same broken state within one command, not
            # to spend the one warning a long-lived process (the TUI RPC
            # server reloads every turn) gets for a later re-breakage.
            _warned_paths.discard(str(path))
            tools_raw = data.get("tools")
            if isinstance(tools_raw, dict):
                from raven.utils.plugin_ledger import stamp_catalog_sources

                for k in ("mcpServers", "mcp_servers"):
                    if isinstance(tools_raw.get(k), dict):
                        tools_raw[k] = stamp_catalog_sources(tools_raw[k])
            try:
                config = Config.model_validate(data)
            except ValidationError as e:
                # Schema mismatch is a user/programmer error — surface
                # loudly rather than masking with defaults. Silently
                # using defaults makes "feature X did nothing" debug
                # take 24h instead of 24s.
                raise ValueError(
                    f"Config at {path} fails schema validation:\n{e}",
                ) from e
            # Only once the migrated data is known to validate: a file we
            # cannot load is a file we have no business rewriting.
            if unstamped or reinterpreted or tail_repaired:
                # The shim rows' interpreter follows this install, not the
                # watermark: a config already stamped still has to be rewritten
                # when one of those rows names an interpreter that moved.
                _persist_migrations(path, from_version, refresh_interpreters=reinterpreted)

    if config is None:
        config = Config()

    return config


def save_config(config: Config, config_path: Path | None = None) -> None:
    """
    Save configuration to file.

    Only what differs from the defaults is written. A dump of everything is
    lossless on reload either way -- a value equal to its default reloads as
    that default -- but it freezes today's defaults into the user's file, and
    then a default we change later never reaches anyone who already has one.
    That is not hypothetical: ``contextWindowTokens: 65536`` was written this
    way, and every upgraded install stayed capped at 64k on a 1M model until a
    migration went and took it out again. Writing less means the next default
    we improve simply applies.

    It also leaves a file a person can read: the handful of lines they chose,
    rather than eight kilobytes of settings they have never heard of.

    Args:
        config: Configuration to save.
        config_path: Optional path to save to. Uses default if not provided.
    """
    path = config_path or get_config_path()

    data = config.model_dump(by_alias=True, exclude_defaults=True)
    atomic_replace(path, json.dumps(data, indent=2, ensure_ascii=False))


def _migrate_retired_gateway_web(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Drop the retired ``gateway.web`` table.

    The web channel it configured is gone: the gateway's control plane needs
    no configuration (loopback, per-boot token, endpoint published in the
    lock), and proactive output that ``enabled: true`` used to route to a
    channel with no clients now reaches the IM channels and the page.
    Run once per config through the version floor, and persisted like its
    two predecessors, so the file loses the key and the notice fires once.
    """
    gateway = data.get("gateway")
    if not isinstance(gateway, dict) or "web" not in gateway:
        return False
    gateway.pop("web")
    notice = (
        "Removed `gateway.web` from your config: the web channel is retired. The gateway control "
        "plane needs no settings (it binds loopback with a per-boot token), and proactive replies that "
        "`web.enabled` used to send to the web channel now reach your IM channels and the page."
    )
    if notify and notice not in _migration_notices:
        _migration_notices.append(notice)
    return True


def _migrate_phantom_knobs(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Retire the two knobs that were written and never read.

    ``agents.defaults.thinkingBudget`` had a settings key on the wire and no
    reader anywhere -- the loop never saw it (the schema carries no such field,
    so the loaded config dropped it silently). ``tokenWise.smartRouting`` was a
    config class whose only reference was a test asserting its default. Both
    leave the file through the floor, told once, so the strict models need no
    shim for them.
    """
    changed = False
    defaults = (data.get("agents") or {}).get("defaults") or {}
    for spelling in ("thinkingBudget", "thinking_budget"):
        if spelling in defaults:
            defaults.pop(spelling)
            changed = True
            notice = f"Migrated: dropped agents.defaults.{spelling} (written by the settings page, read by nothing)"
            if notify and notice not in _migration_notices:
                _migration_notices.append(notice)
    tw = data.get("tokenWise") or data.get("token_wise") or {}
    for spelling in ("smartRouting", "smart_routing"):
        if spelling in tw:
            tw.pop(spelling)
            changed = True
            notice = f"Migrated: dropped tokenWise.{spelling} (a router this build never consulted)"
            if notify and notice not in _migration_notices:
                _migration_notices.append(notice)
    return changed


def _migrate_retired_verdict_switch(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Drop ``subagentDag.verdictEnabled``: node judgement is always on.

    The key stopped meaning anything -- the switch had one reader and it is gone --
    and the config models forbid unknown keys, so leaving it in a file would fail
    the whole load rather than be ignored.
    """
    changed = False
    for block_key in ("subagentDag", "subagent_dag"):
        block = data.get(block_key)
        if not isinstance(block, dict):
            continue
        for spelling in ("verdictEnabled", "verdict_enabled"):
            if spelling not in block:
                continue
            was = block.pop(spelling)
            changed = True
            notice = (
                f"Removed `{block_key}.{spelling}` from your config: a finished DAG node is always judged "
                f"now. Routing a decision node depends on that judgement, so it is no longer optional."
                if was is False
                else f"Removed `{block_key}.{spelling}` from your config: a finished DAG node is always judged now."
            )
            if notify and notice not in _migration_notices:
                _migration_notices.append(notice)
    return changed


def _migrate_retired_sandbox_backend(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Point a boxlite-era ``tools.sandbox`` block at OpenShell, the only sandbox now.

    ``SandboxConfig`` maps the same values on every load, so a block that comes
    back after this floor ran still loads; the floor is what makes the file
    agree with the runtime for the readers of the raw config (the ``raven_config``
    tool, onboarding).
    """
    tools = data.get("tools")
    sandbox = tools.get("sandbox") if isinstance(tools, dict) else None
    if not isinstance(sandbox, dict):
        return False
    notices: list[str] = []
    backend = sandbox.get("backend")
    if backend in RETIRED_BACKENDS:
        sandbox["backend"] = "openshell"
        notices.append(
            f'Changed `tools.sandbox.backend` from "{backend}" to "openshell" in your config: the boxlite '
            "backend is retired, and sandboxed commands run in OpenShell."
        )
    for key in RETIRED_KEYS:
        if key in sandbox:
            sandbox.pop(key)
            notices.append(
                f"Removed `tools.sandbox.{key}` from your config: it applied to the retired boxlite backend."
            )
    if notify:
        _migration_notices.extend(n for n in notices if n not in _migration_notices)
    return bool(notices)


def _allow_net_rules(entries: Iterable[Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """The ``permissions.network`` rules an old allowlist's entries become, and the entries none can hold.

    The old field took any string. ``host:port`` becomes a rule for that port;
    anything else a rule refuses (a range, a scheme, a two-label wildcard) is
    left out, which only narrows a list that names what is allowed.
    """
    from raven.config.schema import NetworkRule

    rules: list[dict[str, Any]] = []
    left_out: list[str] = []
    for entry in entries:
        host, ports = str(entry.host).strip(), list(entry.ports)
        name, colon, port = host.rpartition(":")
        if colon and name and ":" not in name and port.isdigit():
            host, ports = name, [int(port)]
        try:
            rule = NetworkRule(host=host, ports=ports)
        except ValidationError:
            left_out.append(str(entry.host))
            continue
        rules.append({"host": rule.host, "ports": list(rule.ports)})
    return rules, left_out


def _migrate_sandbox_network(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Move ``tools.sandbox.allowNet`` into ``permissions.network``.

    Network reach is part of the one permission set every agent and sandbox
    reads, so it no longer lives with the sandbox's runtime settings. An existing
    ``permissions.network`` wins; the old key leaves the file either way.
    """
    tools = data.get("tools")
    sandbox = tools.get("sandbox") if isinstance(tools, dict) else None
    if not isinstance(sandbox, dict):
        return False
    keys = [key for key in ("allowNet", "allow_net") if key in sandbox]
    if not keys:
        return False
    value = sandbox[keys[0]]
    for key in keys:
        sandbox.pop(key)
    permissions = data.setdefault("permissions", {})
    if isinstance(permissions, dict) and "network" not in permissions:
        from pydantic import TypeAdapter

        from raven.sandbox.network_policy import network_from_allow_net

        # Read as the old ``bool | list[str]`` field read it, so "false" still
        # closes; a value that field would have refused closes the network too.
        try:
            allow_net = TypeAdapter(bool | list[str]).validate_python(value)
        except ValidationError:
            allow_net = False
        network = network_from_allow_net(allow_net)
        rules, left_out = _allow_net_rules(network.rules)
        permissions["network"] = {"default": network.default, "rules": rules}
        notice = (
            f"Moved `tools.sandbox.{keys[0]}` to `permissions.network`: what sandboxes may reach is now part of "
            "the permission set every agent and sandbox shares."
        )
        if left_out:
            notice += (
                f" Left out {', '.join(repr(entry) for entry in left_out)}: a rule names a host, with its ports "
                "under `ports`, and a wildcard covers three labels or more."
            )
    else:
        notice = (
            f"Removed `tools.sandbox.{keys[0]}` from your config: `permissions.network` already sets what "
            "sandboxes may reach."
        )
    if notify and notice not in _migration_notices:
        _migration_notices.append(notice)
    return True


# The skillForge settings of the retired push pipeline (rewriter, gate, bodies in
# the system prefix), in both spellings. Skills reach the model through the scent
# menu and the skill tools only, so nothing reads these, and ``SkillForgeConfig``
# forbids unknown keys.
_RETIRED_PUSH_SKILL_FORGE_KEYS = (
    "discovery",
    "rewriteEnabled",
    "rewrite_enabled",
    "rewriteMaxTokens",
    "rewrite_max_tokens",
    "injectionMode",
    "injection_mode",
    "injectMax",
    "inject_max",
    "llmGateEnabled",
    "llm_gate_enabled",
    "llmGateMaxSelect",
    "llm_gate_max_select",
    "llmGatePoolSize",
    "llm_gate_pool_size",
    "llmGateModel",
    "llm_gate_model",
    "llmGateProvider",
    "llm_gate_provider",
    "llmGateTemperature",
    "llm_gate_temperature",
    "llmGateMaxTokens",
    "llm_gate_max_tokens",
)


def _migrate_retired_push_discovery(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Drop the settings of the retired skill push pipeline.

    Covers both spellings of the ``skillForge`` block, and ``topK`` both in its
    ``router`` and in a legacy top-level ``skillRouter`` block: that block is
    nested into ``skillForge.router`` in memory only, after this runs, so the
    file and the load would otherwise disagree about the key. A config that
    chose ``discovery: "push"`` is told that skills now arrive as a menu; any
    other leftover is reported as unread.
    """
    changed = False
    dropped: list[str] = []
    chose_push = False
    for block_key in ("skillForge", "skill_forge"):
        block = data.get(block_key)
        if not isinstance(block, dict):
            continue
        for spelling in _RETIRED_PUSH_SKILL_FORGE_KEYS:
            if spelling not in block:
                continue
            was = block.pop(spelling)
            changed = True
            dropped.append(f"{block_key}.{spelling}")
            if spelling == "discovery" and was == "push":
                chose_push = True
    for router_path in (("skillForge", "router"), ("skill_forge", "router"), ("skillRouter",), ("skill_router",)):
        router: Any = data
        for part in router_path:
            router = router.get(part) if isinstance(router, dict) else None
        if not isinstance(router, dict):
            continue
        for spelling in ("topK", "top_k"):
            if spelling in router:
                router.pop(spelling)
                changed = True
                dropped.append(f"{'.'.join(router_path)}.{spelling}")
    if not changed:
        return False
    named = ", ".join(f"`{key}`" for key in dropped)
    if chose_push:
        notice = (
            f"Removed {named} from your config. Skills now always reach the model as a short menu, "
            "and it reads the ones it needs with read_skill, so choosing them costs a turn no model calls."
        )
    else:
        notice = (
            f"Removed {named} from your config. They tuned the old way of choosing skills, "
            "which this version no longer has."
        )
    if notify and notice not in _migration_notices:
        _migration_notices.append(notice)
    return True


# The flat ``context.*`` knobs the curator strategy read, in both spellings the
# config accepts. The compacting strategy has its own block under
# ``context.history.compacting``; none of these has a reader left.
_RETIRED_CURATOR_CONTEXT_KEYS = (
    "fastPathThreshold",
    "fast_path_threshold",
    "curatorModel",
    "curator_model",
    "curatorProvider",
    "curator_provider",
    "curatorTimeoutSeconds",
    "curator_timeout_seconds",
    "relevanceDecay",
    "relevance_decay",
    "relevanceReferenceBoost",
    "relevance_reference_boost",
    "protectFirstN",
    "protect_first_n",
    "archiveDir",
    "archive_dir",
)


def _migrate_retired_curator(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Retire the curator history strategy and the keys only it read.

    ``context.history.strategy`` moves to ``compacting`` when it still names
    ``curator``, and ``dropSegments`` follows the builder rename so a product
    that dropped the history slot keeps dropping it. The flat ``context.*``
    knobs go because ``ContextConfig`` forbids unknown keys: a file that kept
    them would fail the whole load rather than run without the strategy they
    configured.
    """
    context = data.get("context")
    if not isinstance(context, dict):
        return False
    changed = False
    notices: list[str] = []

    history = context.get("history")
    if isinstance(history, dict):
        was = history.get("strategy")
        if isinstance(was, str) and was.strip().lower() == "curator":
            history["strategy"] = "compacting"
            changed = True
            notices.append(
                'Changed `context.history.strategy` from "curator" to "compacting" in your config: '
                "the curator history strategy is retired, and compacting has been the default since 0.2.6."
            )

    dropped: list[str] = []
    for spelling in _RETIRED_CURATOR_CONTEXT_KEYS:
        if spelling in context:
            context.pop(spelling)
            changed = True
            dropped.append(f"context.{spelling}")
    if dropped:
        notices.append(
            "Removed "
            + ", ".join(f"`{key}`" for key in dropped)
            + " from your config. The curator history strategy that read these keys is retired; the "
            "compacting strategy summarises on the turn's model unless `context.history.compacting.summary.model` names one."
        )

    for spelling in ("dropSegments", "drop_segments"):
        names = context.get(spelling)
        if not isinstance(names, list) or "curator" not in names:
            continue
        renamed: list[str] = []
        for name in names:
            name = "compacting" if name == "curator" else name
            if name not in renamed:
                renamed.append(name)
        context[spelling] = renamed
        changed = True
        notices.append(
            f'Renamed the "curator" entry in `context.{spelling}` to "compacting": the history slot\'s '
            "builder is named for its strategy."
        )

    if notify:
        for notice in notices:
            if notice not in _migration_notices:
                _migration_notices.append(notice)
    return changed


def _repair_compaction_tail_ratio(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Lower a compaction tail share that does not sit below its retain share.

    ``ContextCompactionConfig`` requires ``tailKeepRatio < retainRatio``: a
    protected tail at or above the target can never be compacted into it. The
    retain default is now 0.10, so a file that set the tail to 0.10 or more --
    a value that used to be valid against the pre-0.10 implicit 0.40 -- would
    fail startup. The tail is lowered to the shipped share instead, which
    keeps the file loading and the target the meaning this release gives it.

    The comparison uses the retain the file would actually get: an explicit
    ``retainRatio`` when present, the shipped default otherwise. A legal
    explicit pair such as 0.40 with 0.30 is therefore left alone; only a tail
    that cannot coexist with its own retain is replaced. When the shipped tail
    share is not below that retain, the relation cannot be repaired here and
    the pair is left for the model to refuse.

    Runs on every load rather than once per generation: a hand edit or another
    writer can produce the same shape on an already-stamped config, and the
    value the model receives has to satisfy the relation either way. Silent,
    and False, when it changes nothing.
    """
    context = data.get("context")
    if not isinstance(context, dict):
        return False
    history = context.get("history")
    if not isinstance(history, dict):
        return False
    compacting = history.get("compacting")
    if not isinstance(compacting, dict):
        return False
    tail_key = "tailKeepRatio" if "tailKeepRatio" in compacting else "tail_keep_ratio"
    if tail_key not in compacting:
        return False
    retain_key = "retain_ratio" if tail_key == "tail_keep_ratio" else "retainRatio"
    tail = compacting[tail_key]
    explicit_retain = compacting.get(retain_key)
    if isinstance(tail, bool) or not isinstance(tail, (int, float)):
        return False
    if explicit_retain is not None and (
        isinstance(explicit_retain, bool) or not isinstance(explicit_retain, (int, float))
    ):
        return False

    # Local import: raven.config.raven imports this module at module level.
    from raven.config.raven import SHIPPED_COMPACTION_RETAIN_RATIO, SHIPPED_COMPACTION_TAIL_KEEP_RATIO

    retain = float(explicit_retain) if explicit_retain is not None else SHIPPED_COMPACTION_RETAIN_RATIO
    shipped_tail = SHIPPED_COMPACTION_TAIL_KEEP_RATIO
    if tail < retain or shipped_tail >= retain:
        return False
    compacting[tail_key] = shipped_tail

    notice = (
        f"Lowered `context.history.compacting.{tail_key}` from {tail:g} to {shipped_tail:g} in your config: "
        f"a tail share at or above the retain ratio ({retain:g}) can never be compacted into the target. "
        "Set a larger retainRatio if you need a larger protected tail."
    )
    if notify and notice not in _migration_notices:
        _migration_notices.append(notice)
    return True


# A path token that reaches into the retired vendored tree, on either separator.
# Only the five product folders count: the word "subagents" alone also names the
# session-records directory and the config section, neither of which is a path
# into the tree. The head stops at whitespace, quotes and "=" so a token embedded
# in --flag=... or a quoted argv is matched from its own start.
_VENDORED_TOKEN_RE = re.compile(
    r"[^\s'\"=]*[\\/]subagents[\\/](?P<folder>raven-(?:code|design|oncall|ppt|research))"
    r"(?P<rest>[\\/][^\s'\"]*)?(?=[\s'\"]|$)"
)

#: The row name a re-aim is allowed for, per product folder. A stored row is
#: re-aimed only when its name matches this table, so the rewritten row is one
#: the folder's launcher can actually serve. ``raven-research`` maps to None --
#: never re-aim: the fork's research rows were cli-kind on a different flow,
#: and the product now holds the fork's old display name (the transition-era
#: ``Raven-Research-NG`` retired with the tree), so a name match there would
#: select exactly the rows the gate exists to refuse.
_VENDORED_MANIFEST_NAMES: dict[str, str | None] = {
    "raven-code": "Raven-Code",
    "raven-design": "Raven-Design",
    "raven-oncall": "Raven-Oncall",
    "raven-ppt": "Raven-PPT",
    "raven-research": None,
}

#: Products whose manifest declares an engine wheel a bare runtime install may
#: lack; the re-aim notice names the caveat instead of probing readiness here.
_ENGINE_WHEEL_FOLDERS = ("raven-design", "raven-ppt")


def _looks_path_rooted(token: str) -> bool:
    """Whether a matched token starts at a path root rather than mid-path.

    A path containing an unquoted space splits across tokens, and the tail
    fragment still matches the tree pattern; rewriting it would weld half a
    path onto the new root. A genuine stored path is absolute (install.py
    resolved it) or a template placeholder, so anything else is a fragment.
    """
    return bool(re.match(r"^(?:[\\/]|~|\{|[A-Za-z]:[\\/])", token))


def _reaim_vendored_token(match: "re.Match[str]") -> str:
    """One rewritten path token: fork-venv interpreters become the running one."""
    folder = match.group("folder")
    rest = match.group("rest") or ""
    if re.search(r"[\\/]\.venv[\\/](?:bin|Scripts)[\\/]python[\w.]*(?:\.exe)?$", rest):
        # The fork carried its own interpreter; the agents/ launcher is
        # stdlib-only and runs on whatever interpreter runs raven. Only the
        # interpreter leaf itself is swapped: any other path through a .venv
        # (a cert bundle, a data file) is still a path and moves like one.
        return sys.executable
    target = raven_home() / "agents" / folder
    if rest.strip("\\/"):
        target = target / Path(rest.replace("\\", "/").lstrip("/"))
    return str(target)


def _walk_strings(node: Any):
    """Yield (container, key, value) for every string under ``node``."""
    if isinstance(node, dict):
        items: Any = list(node.items())
    elif isinstance(node, list):
        items = list(enumerate(node))
    else:
        return
    for key, value in items:
        if isinstance(value, str):
            yield node, key, value
        elif isinstance(value, (dict, list)):
            yield from _walk_strings(value)


def _row_verdict(row: dict) -> tuple[str, set[str]]:
    """(verdict, folders): "clean" (no tree paths), "reaim", "orphan" or "manual"."""
    folders: set[str] = set()
    rooted = True
    for _, _, value in _walk_strings(row):
        for match in _VENDORED_TOKEN_RE.finditer(value):
            folders.add(match.group("folder"))
            if not _looks_path_rooted(match.group(0)):
                rooted = False
        if re.search(
            r"[\\/]subagents[\\/]raven-(?:code|design|oncall|ppt|research)(?=[\\/\s'\"]|$)", value
        ) and not _VENDORED_TOKEN_RE.search(value):
            rooted = False
    if not folders:
        return "clean", folders
    if not rooted:
        return "manual", folders
    name = str(row.get("name") or "")
    if len(folders) > 1:
        return "tangled", folders
    if _VENDORED_MANIFEST_NAMES[next(iter(folders))] == name:
        return "reaim", folders
    return "orphan", folders


def _migrate_vendored_tree_rows(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Re-aim stored roster rows from the retired vendored tree to ``agents/``.

    A row a product's ``install.py`` wrote before the retirement carries
    absolute paths into ``<home>/subagents/<folder>/``, and its interpreter
    token usually names the fork's own ``.venv``, which the thin ``agents/``
    launchers do not have. A row is re-aimed only when its name still matches
    the folder's current manifest name, so the rewritten row is one the
    launcher can actually serve; a row the products no longer name (the
    research fork's old name) and a row whose paths this migration cannot
    rewrite whole (an unquoted space splits the token) are left byte-identical,
    each with a notice saying what to do instead. Rows that name no vendored
    folder pass through untouched. The old copies on disk stay the user's to
    delete -- one notice says so once.
    """

    def _tell(notice: str) -> None:
        if notify and notice not in _migration_notices:
            _migration_notices.append(notice)

    changed = False
    for alias, rows in _subagent_alias_rows(data):
        for row in rows:
            if not isinstance(row, dict):
                continue
            verdict, folders = _row_verdict(row)
            name = str(row.get("name") or "?")
            if verdict == "clean":
                continue
            if verdict == "manual":
                _tell(
                    f"Migrated: subagents rows updated, except [{name}]: its path into the retired "
                    "vendored subagents tree could not be rewritten whole (an unquoted space splits "
                    "it); edit the row by hand or re-run onboarding"
                )
                continue
            if verdict == "tangled":
                _tell(
                    f"Migrated: subagents rows updated, except [{name}]: it references more than one "
                    "retired product folder, which no single launcher can serve; edit the row by hand "
                    "or re-run onboarding"
                )
                continue
            if verdict == "orphan":
                _tell(
                    f"Migrated: subagents.{alias}[{name}] still points at the retired vendored "
                    "subagents tree and cannot be re-aimed onto the current product; it keeps "
                    "running only while the old copy remains on disk -- re-run onboarding "
                    "(raven onboard) to register the current product, then remove this row"
                )
                continue
            for container, key, value in _walk_strings(row):
                new_value = _VENDORED_TOKEN_RE.sub(_reaim_vendored_token, value)
                if new_value != value:
                    container[key] = new_value
                    changed = True
            folder = next(iter(folders))
            notice = (
                f"Migrated: subagents.{alias}[{name}] now launches from the agents tree (vendored subagents/ retired)"
            )
            if folder in _ENGINE_WHEEL_FOLDERS:
                notice += "; the product declares an engine wheel, which onboarding installs if missing"
            _tell(notice)
    if changed:
        _tell(
            "Migrated: the vendored subagents tree is retired; leftover copies under "
            f"{raven_home() / 'subagents'} can be deleted to reclaim space"
        )
    return changed


def _subagent_alias_rows(data: dict[str, Any]) -> "Iterator[tuple[str, list]]":
    """The roster lists under every alias spelling, malformed shapes skipped.

    A config a stamp says is current can still be hand-mangled afterwards; a
    migration that crashes on it would take the load down before the schema
    could say what is wrong. Yields the alias with the list so a notice can
    name the spelling the row actually sits under.
    """
    section = data.get("subagents")
    if not isinstance(section, dict):
        return
    for alias in ("agents", "thirdParty", "third_party"):
        rows = section.get(alias)
        if isinstance(rows, list):
            yield alias, rows


def _research_rename_pending(data: dict[str, Any]) -> bool:
    """Whether a ``Raven-Research-NG`` row is still waiting for its rename.

    True after a blocked pass: the stamp is then held at floor six so the
    rename retries on later loads and completes once the name frees.
    """
    return any(
        isinstance(row, dict) and row.get("name") == "Raven-Research-NG"
        for _alias, rows in _subagent_alias_rows(data)
        for row in rows
    )


def _migrate_research_rename(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Rename registered ``Raven-Research-NG`` rows to ``Raven-Research``.

    The ``-NG`` suffix existed to coexist with the vendored fork's own row;
    the fork retired with floor six, so the product reclaims the plain name.
    Display name only: the machine id ``raven-research-ng`` (state root, ACP
    home, everos identity, the ``RESEARCH_NG_*`` variables) is a stable key
    and stays -- renaming it would strand the agent's memory and state.

    A row already holding ``Raven-Research`` (a fork-era registration this
    build never rewrites) blocks the rename: renaming beside it would mint two
    rows under one name, and every by-name verb (remove, toggle, dispatch)
    would then hit both. A blocked rename is the one migration that retries:
    the persist pass holds the stamp at floor six while a transition row
    remains (``_research_rename_pending``), so clearing either side -- the
    row holding the name, or the transition row itself -- lets a later load
    converge. The orphan advisories stay one-shot because no later pass could
    complete them; this one can.
    """

    def _tell(notice: str) -> None:
        if notify and notice not in _migration_notices:
            _migration_notices.append(notice)

    old_name, new_name = "Raven-Research-NG", "Raven-Research"
    holder: dict[str, str] = {}
    for alias, rows in _subagent_alias_rows(data):
        for row in rows:
            if isinstance(row, dict):
                holder.setdefault(str(row.get("name") or ""), alias)
    changed = False
    for alias, rows in _subagent_alias_rows(data):
        for row in rows:
            if not (isinstance(row, dict) and row.get("name") == old_name):
                continue
            if new_name in holder:
                _tell(
                    f"Migrated: subagents.{alias}[{old_name}] keeps its transition-era "
                    f"name for now: a row in subagents.{holder[new_name]} already holds "
                    f"'{new_name}'; remove or rename either row (or re-run onboarding) "
                    "and the roster converges on a later load"
                )
                continue
            row["name"] = new_name
            holder[new_name] = alias
            changed = True
            _tell(
                f"Migrated: subagents.{alias}[{old_name}] is renamed to {new_name}; "
                "the transition-era -NG suffix retired with the fork tree"
            )
    return changed


def _migrate_legacy_leaves(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Retire the three leaves the schema kept accepting after their meaning left.

    ``skillForge.skillsDir`` becomes the first ``skillForge.localDirs`` entry (the
    model used to convert it on every load, with a DeprecationWarning nobody
    saw); ``skillForge.massLibraryDb`` is dropped (the mass pool is retired; the
    remote library is the Hub source); ``context.engine`` is dropped (one context
    engine exists, the selector had no effect). Run once per config through the
    version floor and persisted, so the file loses the keys and the model needs
    no shim for them.
    """
    changed = False
    notices: list[str] = []
    for key in ("skillForge", "skill_forge"):
        block = data.get(key)
        if not isinstance(block, dict):
            continue
        for old in ("skills_dir", "skillsDir"):
            if old not in block:
                continue
            path = block.pop(old)
            changed = True
            if path and "local_dirs" not in block and "localDirs" not in block:
                block["localDirs" if key == "skillForge" else "local_dirs"] = [{"path": path}]
                notices.append(
                    f"Moved `{key}.{old}` in your config to `{key}.localDirs`: the single skills directory "
                    "became a list of local skill sources."
                )
        for old in ("mass_library_db", "massLibraryDb"):
            if old in block:
                block.pop(old)
                changed = True
                notices.append(
                    f"Removed `{key}.{old}` from your config: the mass pool is retired. The remote skill "
                    "library is the Hub source, configured at `skillForge.router.hub`."
                )
    context = data.get("context")
    if isinstance(context, dict) and "engine" in context:
        context.pop("engine")
        changed = True
        notices.append(
            "Removed `context.engine` from your config: there is one context engine now, so the selector had no effect."
        )
    if notify:
        for notice in notices:
            if notice not in _migration_notices:
                _migration_notices.append(notice)
    return changed


def _provider_serving(base_url: str, config_path: Path | None) -> str | None:
    """Which configured provider answers at ``base_url``. Migration-local.

    Imported inside the call because ``update_providers`` reads config through
    this module, and the migration runs while that read is in flight -- which
    is also why the path travels rather than being looked up again.
    """
    try:
        from raven.config.update_providers import provider_serving_at

        return provider_serving_at(base_url, config_path=config_path)
    except Exception:  # noqa: BLE001 - nothing to match against is not a migration failure
        return None


def _migrate_embedding_shape(data: dict, *, notify: bool = False, config_path: Path | None = None) -> bool:
    """Take the address and key the block used to carry itself.

    `EmbeddingConfig` forbids extras, so a config still holding them does not
    load at all -- every command that reads the extension blocks ends in a
    traceback rather than in a degraded feature.

    Its own generation rather than the one that moved the block: generation 8
    shipped without this repair, so an install that already consumed 8 carries
    both the stamp and the shape that cannot load, and a repair gated on 8
    would never reach it.
    """
    import logging as _logging

    _log = _logging.getLogger(__name__)
    block = data.get("embedding") if isinstance(data, dict) else None
    if not isinstance(block, dict) or not any(k in block for k in ("baseUrl", "base_url", "apiKey", "api_key")):
        return False

    address = str(block.pop("baseUrl", None) or block.pop("base_url", None) or "")
    block.pop("apiKey", None)
    block.pop("base_url", None)
    block.pop("api_key", None)
    # Adopted onto the provider that answers at that address, when one is
    # configured. Failing that the whole block goes: a model left with no
    # provider is a pin every reader resolves to nothing while every screen
    # reads it as configured, which is the state this repair exists to end.
    served_by = _provider_serving(address, config_path) if address else None
    if served_by:
        block.setdefault("provider", served_by)
        if notify:
            _log.info("Migrated: embedding endpoint %s -> provider %r", address, served_by)
    elif not block.get("provider"):
        data.pop("embedding", None)
        if notify:
            _log.warning(
                "Migrated: dropped the embedding endpoint at %s -- no configured provider answers "
                "there, so there is nowhere for its key to live. Pick an embedding model in "
                "settings to configure one again.",
                address or "(no address)",
            )
    return True


def _migrate_embedding_home(data: dict, *, notify: bool = False, config_path: Path | None = None) -> bool:
    """Move the endpoint and the extraction block to the names they earned.

    Two renames, one generation, because they are the same edit seen twice: a
    setting filed under whoever happened to read it first.

    ``knowledge.embedding{Model,Provider}`` becomes the top-level ``embedding``
    block. One endpoint, because a knowledge base and the memory store that
    embed with different models cannot be compared, and two places to change it
    is one place to forget.

    ``skillForge.everos`` becomes ``skillForge.extraction``. The block
    configures the local pipeline that distils skills out of finished turns; it
    calls no service and needs no plugin, and the old name said the opposite.

    Moved rather than read through an alias: both models forbid extras, so a
    config still carrying the old spelling would fail to load at all.
    """
    import logging as _logging

    _log = _logging.getLogger(__name__)
    changed = False

    for know_key in ("knowledge", "knowledge_config"):
        know = data.get(know_key) if isinstance(data, dict) else None
        if not isinstance(know, dict):
            continue
        moved: dict[str, Any] = {}
        for old, new_name in (
            ("embeddingModel", "model"),
            ("embedding_model", "model"),
            ("embeddingProvider", "provider"),
            ("embedding_provider", "provider"),
        ):
            value = know.pop(old, None)
            if value is not None and new_name not in moved:
                moved[new_name] = value
        if not moved:
            continue
        changed = True
        block = data.setdefault("embedding", {})
        if not isinstance(block, dict):
            if notify:
                _log.info("Migrated: dropped %s.embedding* (an embedding block was already set)", know_key)
            continue
        for key, value in moved.items():
            block.setdefault(key, value)
        if notify:
            _log.info("Migrated: %s.embedding* -> embedding.%s", know_key, "/".join(sorted(moved)))

    for sf_key in ("skillForge", "skill_forge"):
        forge = data.get(sf_key) if isinstance(data, dict) else None
        if not isinstance(forge, dict):
            continue
        legacy_block = forge.pop("everos", None)
        if legacy_block is None:
            continue
        changed = True
        if "extraction" in forge:
            if notify:
                _log.info("Migrated: dropped %s.everos (extraction was already set)", sf_key)
        else:
            forge["extraction"] = legacy_block
            if notify:
                _log.info("Migrated: %s.everos -> %s.extraction", sf_key, sf_key)

    return changed


def _migrate_retired_deep_research(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Drop the retired ``deep_research`` tool's own config section.

    The tool is gone: research runs on the Raven-Research agent and the
    MiroThinker sub-agent, which carry their own settings. What it leaves
    behind is a section nothing reads -- and it held an API key, the more
    reason to clear it. A ``deep_research`` entry in ``tools.disabledTools``
    is left alone on purpose: that list is the general name denylist and a
    plugin tool may carry the name (plugin tools register last so one can
    shadow a built-in), so dropping the entry would put such a tool back on
    offer.

    Silent, and False, when it changes nothing. This one has to be: the
    research rename parks the stamp below its own floor, so for those configs
    every later migration re-runs on each load, and ``raven.config.raven``
    calls it a third time without ever writing the stamp.
    """
    tools = data.get("tools")
    if not isinstance(tools, dict):
        return False

    changed = False
    for spelling in ("deepResearch", "deep_research"):
        if spelling in tools:
            tools.pop(spelling)
            changed = True
            notice = (
                f"Removed `tools.{spelling}` from your config: the deep_research tool is retired. "
                "Research now runs through the Raven-Research agent and the MiroThinker sub-agent, "
                "each configured in its own right."
            )
            if notify and notice not in _migration_notices:
                _migration_notices.append(notice)

    return changed


# The command each shim preset ships now, by preset key. Spelled out rather than
# read off the preset table because config does not import the agent package
# (``raven.config.agent_names`` says why); tests/test_config_loader.py pins each
# to the preset's own, so the two spellings cannot drift.
_SHIM_COMMANDS: dict[str, str] = {
    "claude_code": "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
    "codex": "npx -y @agentclientprotocol/codex-acp@2.14.1",
    "pi": "npx -y pi-acp@0.0.36",
}

# Where each retired-pin floor moves its rows, by floor. Its own table, not read
# from _SHIM_COMMANDS: a floor's destination must reopen the sessions its rows
# already hold, and raising a pin measures nothing against the older sources
# those floors carry. Keyed by floor. A destination a later floor retires is a
# chain link, not a destination of its own: _shim_pin_final_destinations chains
# a row forward through the floors it passes, so floor 11's 0.66.0 row lands on
# floor 22's 0.117.1. A destination no later floor retires -- floor 22's pins --
# is final, and needs a measured edge from each source an earlier floor carries;
# a chain link only has to be a command a later floor retires.
# The pi floor takes the new pin because 0.0.36 was measured against sessions
# 0.0.33, 0.0.34 and 0.0.35 wrote; the claude and codex floors reach a new pin
# only through a new floor added beside its measurement in
# _SHIM_REOPENS_MEASURED.
_SHIM_MIGRATION_COMMANDS: dict[int, dict[str, str]] = {
    _SHIM_PIN_MIGRATION: {
        "claude_code": "npx -y @agentclientprotocol/claude-agent-acp@0.108.0",
        "codex": "npx -y @agentclientprotocol/codex-acp@2.7.0",
    },
    _SHIM_PIN_REFRESH_MIGRATION: {
        "claude_code": "npx -y @agentclientprotocol/claude-agent-acp@0.108.0",
        "codex": "npx -y @agentclientprotocol/codex-acp@2.7.0",
        "pi": "npx -y pi-acp@0.0.35",
    },
    _SHIM_PIN_REFRESH_2_MIGRATION: {
        "claude_code": "npx -y @agentclientprotocol/claude-agent-acp@0.108.0",
        "codex": "npx -y @agentclientprotocol/codex-acp@2.7.0",
    },
    _SHIM_PIN_REFRESH_3_MIGRATION: {
        "claude_code": "npx -y @agentclientprotocol/claude-agent-acp@0.113.0",
        "codex": "npx -y @agentclientprotocol/codex-acp@2.12.1",
        "pi": "npx -y pi-acp@0.0.35",
    },
    _SHIM_PIN_REFRESH_4_MIGRATION: {
        "claude_code": "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
        "codex": "npx -y @agentclientprotocol/codex-acp@2.14.1",
        "pi": "npx -y pi-acp@0.0.36",
    },
}

# The reopen measurements, as ``destination -> sources``: the destination build
# loaded a session each source build wrote. Every floor source must have a
# direct edge to the final destination the migration writes; the test checks
# that pair, not a path through other edges, so a source measured only against
# an intermediate build fails instead of shipping. This is a human record of
# live ``session/load`` runs: the test can require an edge, not prove the run.
# What each edge into a shipped build was measured on, and how, is data in
# _SHIM_REOPEN_MEASUREMENTS; the edges into the builds the earlier floors
# shipped with are the ones those floors measured when they shipped.
_SHIM_REOPENS_MEASURED: dict[str, frozenset[str]] = {
    "npx -y @agentclientprotocol/claude-agent-acp@0.81.1": frozenset(
        {
            "npx -y @agentclientprotocol/claude-agent-acp@0.66.0",
            "npx -y @agentclientprotocol/claude-agent-acp@0.79.0",
        }
    ),
    "npx -y @agentclientprotocol/claude-agent-acp@0.94.0": frozenset(
        {"npx -y @agentclientprotocol/claude-agent-acp@0.81.1"}
    ),
    "npx -y @agentclientprotocol/claude-agent-acp@0.108.0": frozenset(
        {"npx -y @agentclientprotocol/claude-agent-acp@0.94.0"}
    ),
    "npx -y @agentclientprotocol/claude-agent-acp@0.113.0": frozenset(
        {
            "npx -y @agentclientprotocol/claude-agent-acp@0.66.0",
            "npx -y @agentclientprotocol/claude-agent-acp@0.79.0",
            "npx -y @agentclientprotocol/claude-agent-acp@0.81.1",
            "npx -y @agentclientprotocol/claude-agent-acp@0.94.0",
            "npx -y @agentclientprotocol/claude-agent-acp@0.108.0",
        }
    ),
    "npx -y @agentclientprotocol/codex-acp@1.13.1": frozenset({"npx -y @agentclientprotocol/codex-acp@1.1.14"}),
    "npx -y @agentclientprotocol/codex-acp@2.2.2": frozenset({"npx -y @agentclientprotocol/codex-acp@1.13.1"}),
    "npx -y @agentclientprotocol/codex-acp@2.7.0": frozenset({"npx -y @agentclientprotocol/codex-acp@2.2.2"}),
    "npx -y @agentclientprotocol/codex-acp@2.12.1": frozenset(
        {
            "npx -y @agentclientprotocol/codex-acp@1.1.14",
            "npx -y @agentclientprotocol/codex-acp@1.13.1",
            "npx -y @agentclientprotocol/codex-acp@2.2.2",
            "npx -y @agentclientprotocol/codex-acp@2.7.0",
        }
    ),
    "npx -y pi-acp@0.0.34": frozenset({"npx -y pi-acp@0.0.33"}),
    "npx -y pi-acp@0.0.35": frozenset({"npx -y pi-acp@0.0.33", "npx -y pi-acp@0.0.34"}),
    "npx -y @agentclientprotocol/claude-agent-acp@0.117.1": frozenset(
        {
            "npx -y @agentclientprotocol/claude-agent-acp@0.66.0",
            "npx -y @agentclientprotocol/claude-agent-acp@0.79.0",
            "npx -y @agentclientprotocol/claude-agent-acp@0.81.1",
            "npx -y @agentclientprotocol/claude-agent-acp@0.94.0",
            "npx -y @agentclientprotocol/claude-agent-acp@0.108.0",
            "npx -y @agentclientprotocol/claude-agent-acp@0.113.0",
        }
    ),
    "npx -y @agentclientprotocol/codex-acp@2.14.1": frozenset(
        {
            "npx -y @agentclientprotocol/codex-acp@1.1.14",
            "npx -y @agentclientprotocol/codex-acp@1.13.1",
            "npx -y @agentclientprotocol/codex-acp@2.2.2",
            "npx -y @agentclientprotocol/codex-acp@2.7.0",
            "npx -y @agentclientprotocol/codex-acp@2.12.1",
        }
    ),
    "npx -y pi-acp@0.0.36": frozenset({"npx -y pi-acp@0.0.33", "npx -y pi-acp@0.0.34", "npx -y pi-acp@0.0.35"}),
}

# What each measurement into a build the presets ship was, as data: the edge,
# the day it was taken and the way it was taken. The ledger above says which
# pairs hold; this says what was run, so the next bump reads a dated claim
# instead of a comment and a new edge that arrives without one fails the test.
# The edges into the builds the earlier floors shipped with carry none: those
# floors measured them when they shipped, and their dates live in those PRs.
_SHIM_REOPEN_MEASUREMENTS: dict[tuple[str, str], tuple[str, str]] = {
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.113.0",
        "npx -y @agentclientprotocol/claude-agent-acp@0.94.0",
    ): ("2026-11-29", "session/load"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.113.0",
        "npx -y @agentclientprotocol/claude-agent-acp@0.108.0",
    ): ("2026-11-30", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.113.0",
        "npx -y @agentclientprotocol/claude-agent-acp@0.66.0",
    ): ("2026-11-30", "session/load"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.113.0",
        "npx -y @agentclientprotocol/claude-agent-acp@0.79.0",
    ): ("2026-11-30", "session/load"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.113.0",
        "npx -y @agentclientprotocol/claude-agent-acp@0.81.1",
    ): ("2026-11-30", "session/load"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.12.1",
        "npx -y @agentclientprotocol/codex-acp@1.1.14",
    ): ("2026-11-30", "session/load"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.12.1",
        "npx -y @agentclientprotocol/codex-acp@1.13.1",
    ): ("2026-11-29", "session/load"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.12.1",
        "npx -y @agentclientprotocol/codex-acp@2.2.2",
    ): ("2026-11-30", "session/load"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.12.1",
        "npx -y @agentclientprotocol/codex-acp@2.7.0",
    ): ("2026-11-30", "session/load after a turn in the old build"),
    ("npx -y pi-acp@0.0.35", "npx -y pi-acp@0.0.33"): ("2026-11-29", "session/load"),
    ("npx -y pi-acp@0.0.35", "npx -y pi-acp@0.0.34"): ("2026-11-30", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
        "npx -y @agentclientprotocol/claude-agent-acp@0.66.0",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
        "npx -y @agentclientprotocol/claude-agent-acp@0.79.0",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
        "npx -y @agentclientprotocol/claude-agent-acp@0.81.1",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
        "npx -y @agentclientprotocol/claude-agent-acp@0.94.0",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
        "npx -y @agentclientprotocol/claude-agent-acp@0.108.0",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/claude-agent-acp@0.117.1",
        "npx -y @agentclientprotocol/claude-agent-acp@0.113.0",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.14.1",
        "npx -y @agentclientprotocol/codex-acp@1.1.14",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.14.1",
        "npx -y @agentclientprotocol/codex-acp@1.13.1",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.14.1",
        "npx -y @agentclientprotocol/codex-acp@2.2.2",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.14.1",
        "npx -y @agentclientprotocol/codex-acp@2.7.0",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    (
        "npx -y @agentclientprotocol/codex-acp@2.14.1",
        "npx -y @agentclientprotocol/codex-acp@2.12.1",
    ): ("2026-12-12", "session/load after a turn in the old build"),
    ("npx -y pi-acp@0.0.36", "npx -y pi-acp@0.0.33"): ("2026-12-12", "session/load"),
    ("npx -y pi-acp@0.0.36", "npx -y pi-acp@0.0.34"): ("2026-12-12", "session/load"),
    ("npx -y pi-acp@0.0.36", "npx -y pi-acp@0.0.35"): ("2026-12-12", "session/load"),
}

# The stock commands each floor retired, by preset key -- each for a pin whose
# successor reopens the old one's sessions, the property the migration below
# rests on, so not every pin that ever moved. A floor carries only the pins it
# retired itself: a config already past an earlier floor had those moved once,
# and an older stock pin on it now is one its owner put back. Floor 21 also
# carries pi-acp 0.0.33, which floor 15 could leave in place beside a pi too old
# to move; floor 21 reads the pi again, so an old pi keeps it once more. Floor 22
# carries 0.0.35 under the 0.99.0 pi floor, so a pi between the two floors keeps
# the build that still works. The
# destination is ``_SHIM_MIGRATION_COMMANDS``, the floor's own targets rather
# than the preset's current pin; ``_SHIM_REOPENS_MEASURED`` records the measured
# reopen edges, and the test pins these sets and requires a direct edge from
# every source to the final destination the migration writes.
_RETIRED_SHIM_COMMANDS: dict[int, dict[str, frozenset[str]]] = {
    _SHIM_PIN_MIGRATION: {
        "claude_code": frozenset(
            {
                "npx -y @agentclientprotocol/claude-agent-acp@0.66.0",
                "npx -y @agentclientprotocol/claude-agent-acp@0.79.0",
            }
        ),
        "codex": frozenset({"npx -y @agentclientprotocol/codex-acp@1.1.14"}),
    },
    _SHIM_PIN_REFRESH_MIGRATION: {
        "claude_code": frozenset({"npx -y @agentclientprotocol/claude-agent-acp@0.81.1"}),
        "codex": frozenset({"npx -y @agentclientprotocol/codex-acp@1.13.1"}),
        "pi": frozenset({"npx -y pi-acp@0.0.33"}),
    },
    _SHIM_PIN_REFRESH_2_MIGRATION: {
        "claude_code": frozenset({"npx -y @agentclientprotocol/claude-agent-acp@0.94.0"}),
        "codex": frozenset({"npx -y @agentclientprotocol/codex-acp@2.2.2"}),
    },
    _SHIM_PIN_REFRESH_3_MIGRATION: {
        "claude_code": frozenset({"npx -y @agentclientprotocol/claude-agent-acp@0.108.0"}),
        "codex": frozenset({"npx -y @agentclientprotocol/codex-acp@2.7.0"}),
        "pi": frozenset({"npx -y pi-acp@0.0.33", "npx -y pi-acp@0.0.34"}),
    },
    _SHIM_PIN_REFRESH_4_MIGRATION: {
        "claude_code": frozenset({"npx -y @agentclientprotocol/claude-agent-acp@0.113.0"}),
        "codex": frozenset({"npx -y @agentclientprotocol/codex-acp@2.12.1"}),
        "pi": frozenset({"npx -y pi-acp@0.0.35"}),
    },
}


class AgentFloor(NamedTuple):
    """The local agent an adapter build drives, and the oldest release of it the build works with."""

    executable: str
    package: str
    """The npm package the executable belongs to, whose ``package.json`` gives its version."""
    oldest: tuple[int, int, int]
    upgrade: str
    """The command that moves the agent to its latest release, as the preset table gives it."""


# Adapter builds that need their local agent at a version, by the stock command
# that launches the build. A row moves onto one only beside an agent that new:
# moved over an older one, a working row becomes one that opens no session.
# Spelled out for the reason ``_SHIM_COMMANDS`` is, and held to the preset's own
# executable and upgrade by tests/test_config_loader.py.
_SHIM_COMMAND_NEEDS: dict[str, AgentFloor] = {
    # 0.0.36 ends the turn of an extension command that starts no model run
    # through pi's prompt disposition, which pi answers from 0.99.0; on an older
    # pi that turn never ends (read from the commit that raised the requirement,
    # 2026-12-09). It still asks pi for its model's thinking levels as a session
    # opens, so the older 0.81.0 floor is below the one that matters. Keyed by
    # the command that ships now: a row on an older pi pin moves under the floor
    # that retires it (floor 22 carries 0.0.35), and a row on a pin no floor
    # retires keeps the pin its owner left it on.
    "npx -y pi-acp@0.0.36": AgentFloor(
        "pi", "@earendil-works/pi-coding-agent", (0, 99, 0), "npm install -g @earendil-works/pi-coding-agent@latest"
    ),
}


def shim_agent_floor(preset: str) -> AgentFloor | None:
    """What the adapter build ``preset`` ships needs of its local agent, or ``None`` when it needs nothing.

    The one statement of that floor: the probe's reading of an agent below it is
    worded from here.
    """
    return _SHIM_COMMAND_NEEDS.get(_SHIM_COMMANDS.get(preset, ""))


# A version as npm writes one: major.minor.patch, then an optional pre-release.
_PACKAGE_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.-]+)?")


def _npm_package_version(executable: str, package: str, path: str) -> str | None:
    """The version ``package`` gives itself where ``executable`` on ``path`` comes from, or ``None``.

    Off the package's own ``package.json`` rather than ``--version``, since loading
    a config starts no process: found from the real path of the bin npm links, the
    way ``raven.agent.subagent.node_runtime`` finds an agent's ``engines`` floor, or
    in the ``node_modules`` beside the shim npm writes on Windows instead of a link.
    """
    found = shutil.which(executable, path=path)
    if found is None:
        return None
    for folder in (*Path(os.path.realpath(found)).parents, Path(found).parent / "node_modules" / package):
        try:
            package_json = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(package_json, dict) or package_json.get("name") != package:
            continue
        version = package_json.get("version")
        return version if isinstance(version, str) else None
    return None


def _ranked(version: str) -> tuple[int, int, int, int] | None:
    """``version`` in the order npm ranks it, a pre-release before the release it leads to."""
    match = _PACKAGE_VERSION.match(version)
    if match is None:
        return None
    major, minor, patch = (int(part) for part in match.groups()[:3])
    return major, minor, patch, 0 if match.group(4) else 1


def _pin_verdict(row: dict[str, Any], command: str) -> tuple[Literal["move", "keep", "wait"], str]:
    """Whether ``row`` moves onto ``command`` now, stays (with why, to end a sentence), or waits.

    The agent is read on the PATH the row's launch gets: the row's own ``env`` one,
    else the login shell's as its last capture recorded it (`login_path`). Before
    any capture neither is known, so which agent a launch runs is not known either,
    and the row waits rather than being moved or kept on a guess. A row on a
    registered machine runs that machine's agent, which nothing here can look at.
    """
    need = _SHIM_COMMAND_NEEDS.get(command)
    if need is None:
        return "move", ""
    name, oldest = need.executable, ".".join(str(part) for part in need.oldest)
    unread = (
        f"needs {name} {oldest} or newer, and which {name} it runs could not be read here; with {name} "
        f"{oldest} or newer, change its command to `{command}`."
    )
    if str(row.get("machine") or "").strip():
        return "keep", unread
    env = row.get("env")
    own = env.get("PATH") if isinstance(env, dict) else None
    path = own if isinstance(own, str) and own else login_path.recall()
    if path is None:
        return "wait", ""
    version = _npm_package_version(name, need.package, path)
    ranked = _ranked(version) if version is not None else None
    if ranked is None:
        return "keep", unread
    if ranked >= (*need.oldest, 1):
        return "move", ""
    return "keep", (
        f"needs {name} {oldest} or newer, and this computer has {name} {version}: upgrade it with "
        f"`{need.upgrade}`, then change its command to `{command}`."
    )


def _shim_pin_final_destinations(from_version: int) -> dict[tuple[str, str], str]:
    """Each retired command this config has not passed, and where its floors finally move it.

    The floors run oldest first and a destination can be the next floor's retired
    command, so one load would otherwise move a row through intermediate pins and
    announce each. Resolving the active chain once keeps the move and its notice
    single, and gates the row on the build it actually lands on.
    """
    active = [
        (floor, _RETIRED_SHIM_COMMANDS[floor], _SHIM_MIGRATION_COMMANDS[floor])
        for floor in sorted(_RETIRED_SHIM_COMMANDS)
        if from_version < floor
    ]
    final: dict[tuple[str, str], str] = {}
    for _floor, retired, _destinations in active:
        for preset, commands in retired.items():
            for command in commands:
                current = command
                for _later, later_retired, later_destinations in active:
                    if current in later_retired.get(preset, frozenset()):
                        current = later_destinations[preset]
                final[(preset, command)] = current
    return final


def _shim_pins_waiting(
    data: dict[str, Any], retired: Mapping[str, frozenset[str]], final: Mapping[tuple[str, str], str]
) -> bool:
    """Whether a row on a pin ``retired`` names still waits to learn which agent its launch runs."""
    for _alias, rows in _subagent_alias_rows(data):
        for row in rows:
            if not isinstance(row, dict):
                continue
            preset = str(row.get("preset") or "")
            command = row.get("command")
            if isinstance(command, str) and command in retired.get(preset, frozenset()):
                if _pin_verdict(row, final[(preset, command)])[0] == "wait":
                    return True
    return False


def _migrate_retired_shim_pins(
    data: dict[str, Any],
    retired: Mapping[str, frozenset[str]],
    final: Mapping[tuple[str, str], str],
    *,
    notify: bool = False,
) -> bool:
    """Carry a preset row still on a pin ``retired`` names to the build its floor moves to.

    A shim is the adapter ``npx`` fetches in front of an agent, pinned in
    ``raven.agent.subagent.presets``, and the Claude Code and Codex shims carry
    their agent with them, so the pin decides which models a row can reach:
    ``codex-acp`` 1.1.14 lists models up to GPT-5.6 after the GPT-6 family
    shipped, and ``claude-agent-acp`` 0.66.0 offers no Fable 5.1.
    ``subagents.add`` copies the preset's command into the row, so a bumped pin
    reached the rows added after it and no others. ``retired`` is one floor's
    set (`_RETIRED_SHIM_COMMANDS`), and ``final`` is where the active floors
    finally move each of those commands (`_shim_pin_final_destinations`).

    Carried here rather than surfaced for a remove-and-add the way a transport
    change is (``_upgrade_transport``): that one is manual because the row's
    session handles would stop meaning anything, while a pin move keeps them --
    the destination is a build directly measured reopening the sessions the
    retired pin wrote (``_SHIM_REOPENS_MEASURED``; the test requires that exact
    source-to-destination edge). The destination is fixed per floor
    (``_SHIM_MIGRATION_COMMANDS``), not read from the preset's current pin: a
    bump changes what new rows get, and an old row may move only onto a build
    with that measurement. A new pin reaches the floors through a new floor
    added beside its edge in the ledger. The new command is also a new snapshot
    fingerprint, so the boot backfill re-measures the menu instead of serving
    the old build's.

    Only a row that names the preset and still carries the exact stock command:
    an edited command is its owner's pin, and a hand-written row running the
    same string without the provenance field is its owner's too. Silent, and
    False, when it changes nothing, for the reason
    ``_migrate_retired_deep_research`` gives.

    A build that needs its local agent at a version (`_SHIM_COMMAND_NEEDS`) is
    taken only beside an agent that new, read on the PATH the row's launch gets
    (`_pin_verdict`). A row whose agent is older, or could not be read -- on a
    registered machine, or one npm did not install -- stays on the build it works
    with, and its owner is told what the newer one needs; once told, the owner
    moves the row by hand. A row whose launch PATH nothing has recorded yet is
    left untouched and unannounced, and the file pass holds the floor open
    (`_shim_pins_waiting`) until a load that knows it decides. Every load re-runs
    the floor until then, so a row it keeps is announced by the load that passes
    it, not by each of those.
    """
    changed = False
    waiting = _shim_pins_waiting(data, retired, final)
    for alias, rows in _subagent_alias_rows(data):
        for row in rows:
            if not isinstance(row, dict):
                continue
            preset = str(row.get("preset") or "")
            command = row.get("command")
            if not isinstance(command, str) or command not in retired.get(preset, frozenset()):
                continue
            current = final[(preset, command)]
            name = row.get("name") or "?"
            verdict, why = _pin_verdict(row, current)
            if verdict == "wait" or (verdict == "keep" and waiting):
                continue
            if verdict == "keep":
                notice = (
                    f"Kept: subagents.{alias}[{name}] still launches `{command}`. The build the pin floors "
                    f"move to, `{current}`, {why}"
                )
            else:
                row["command"] = current
                changed = True
                notice = (
                    f"Migrated: subagents.{alias}[{name}] now launches `{current}`, the build the pin floors "
                    f"move to, in place of `{command}`. Put the old command back if you pinned it on purpose."
                )
            if notify and notice not in _migration_notices:
                _migration_notices.append(notice)
    return changed


def _migrate_display_only_addresses(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Clear a provider's address where it is only the one its settings field shows.

    The settings dialog seeded its address with what ``model.options`` hands over
    for display, and sent it on Connect from forms that draw no address field
    for a key-only vendor. The section kept it, and for Gemini that broke both
    halves: the provider probe took the section for a proxy and was refused 401
    for a working key, and the driver took the bare host as its versioned root,
    so every chat went to a path Google answers 404.

    Only the flat field, and only that exact address (``ProviderSpec.is_display_only``):
    the endpoint list is written by hand, and any other address -- a proxy, a
    versioned root on the vendor's own host -- is the section's own. Silent, and
    False, when it changes nothing, for the reason
    ``_migrate_retired_deep_research`` gives.
    """
    from raven.providers.registry import find_by_name

    providers = data.get("providers")
    if not isinstance(providers, dict):
        return False
    changed = False
    for name, section in providers.items():
        spec = find_by_name(name) if isinstance(section, dict) else None
        if spec is None:
            continue
        for key in ("apiBase", "api_base"):
            address = section.get(key)
            if not spec.is_display_only(address):
                continue
            del section[key]
            changed = True
            notice = (
                f"Removed `providers.{name}.{key}` ({address}) from your config: it is only the address the "
                f"settings dialog shows for {spec.label}, and stored there it was sent as an override. "
                f"{spec.label} is reached at its own endpoint without it."
            )
            if notify and notice not in _migration_notices:
                _migration_notices.append(notice)
    return changed


def _migrate_planted_cron_timezone(data: dict[str, Any], *, notify: bool = False) -> bool:
    """Clear the cron zone an old bootstrap wrote. True when ``data`` changed.

    Gated on its own floor for the reason ``_migrate_legacy_context_window``
    gives: a planted ``Asia/Shanghai`` and a chosen one are the same string, so
    running once clears what we planted and leaves any later choice standing.
    Removing it costs no one a behaviour: until new cron jobs read the field,
    no release scheduled anything by it. Silent, and False, when it changes
    nothing, for the reason ``_migrate_retired_deep_research`` gives.
    """
    cron = data.get("cron")
    if not isinstance(cron, dict):
        return False
    changed = False
    for key in ("defaultTimezone", "default_timezone"):
        if cron.get(key) != PLANTED_CRON_TIMEZONE:
            continue
        del cron[key]
        changed = True
        notice = (
            f"Removed the leftover `cron.{key}: {PLANTED_CRON_TIMEZONE}` from your config (an old default, "
            "written there by earlier versions, which never affected scheduling). New cron jobs without a "
            "timezone keep following this machine's local time. Put the line back if you do want them on "
            f"{PLANTED_CRON_TIMEZONE} time."
        )
        if notify and notice not in _migration_notices:
            _migration_notices.append(notice)
    return changed


def _migrate_config(  # noqa: C901 (cc 45: pre-existing, above the ceiling)
    data: dict,
    *,
    pop_extension_keys: bool = True,
    from_version: int = CURRENT_CONFIG_VERSION,
    config_path: Path | None = None,
) -> dict:
    """Migrate old config formats to current.

    ``pop_extension_keys``: when True (default, used by ``load_config``),
    strip extension block keys so the base ``Config(extra='forbid')``
    doesn't reject them. Set to False when the caller needs to read
    extension blocks from the migrated data (``load_raven_config``).

    ``from_version``: the generation this config has already been through, which
    gates the run-once migrations individually. Defaults to the current mark, so
    a caller that cannot read the watermark runs none of them; only the caller
    holding the config path -- the one that can also write the mark back -- passes
    a real value. The shims below are idempotent and always run.
    """
    import logging as _logging

    _log = _logging.getLogger(__name__)

    if from_version < _CONTEXT_WINDOW_MIGRATION:
        _migrate_legacy_context_window(data, notify=True)
    if from_version < _AUTO_PROVIDER_MIGRATION:
        _migrate_auto_provider(data, notify=True)
    if from_version < _RETIRED_GATEWAY_WEB_MIGRATION:
        _migrate_retired_gateway_web(data, notify=True)
    if from_version < _LEGACY_LEAVES_MIGRATION:
        _migrate_legacy_leaves(data, notify=True)
    if from_version < _PHANTOM_KNOBS_MIGRATION:
        _migrate_phantom_knobs(data, notify=True)
    if from_version < _VENDORED_TREE_MIGRATION:
        _migrate_vendored_tree_rows(data, notify=True)
    if from_version < _RESEARCH_RENAME_MIGRATION:
        _migrate_research_rename(data, notify=True)

    # Move tools.exec.restrictToWorkspace → tools.restrictToWorkspace
    tools = data.get("tools", {})
    exec_cfg = tools.get("exec", {})
    if "restrictToWorkspace" in exec_cfg and "restrictToWorkspace" not in tools:
        tools["restrictToWorkspace"] = exec_cfg.pop("restrictToWorkspace")
    # Relocate any legacy ``agents.defaults.{everos,everosSkillLight,
    # everos_skill_light}`` block to ``skillForge.extraction`` (the current
    # home for the embedded extraction pipeline). The retired plain
    # ``agents.defaults.everos`` block from the EverOS-HTTP era is also
    # dropped — old configs may still carry it but the runtime no
    # longer accepts it under agents.defaults.
    agents = data.get("agents", {})
    defaults = agents.get("defaults") if isinstance(agents, dict) else None
    if isinstance(defaults, dict):
        legacy_esl = defaults.pop("everosSkillLight", None)
        if legacy_esl is None:
            legacy_esl = defaults.pop("everos_skill_light", None)
        dropped_everos = defaults.pop("everos", None)
        if dropped_everos is not None:
            _log.info("Migrated: dropped agents.defaults.everos (retired)")
        if legacy_esl is not None:
            # Strip retired everosSkillLight keys that ExtractionConfig
            # (extra='forbid') no longer accepts; the per-turn gate is now
            # sourced from skill_forge.detect_min_tool_calls. snake_case and
            # camelCase both, since user configs may use either.
            for legacy_key in (
                "minMessages",
                "min_messages",
                "minToolCalls",
                "min_tool_calls",
            ):
                if legacy_key in legacy_esl:
                    legacy_esl.pop(legacy_key)
                    _log.info(
                        "Migrated: dropped everosSkillLight.%s (retired; use skill_forge.detect_min_tool_calls)",
                        legacy_key,
                    )
            if "skillForge" in data and isinstance(data["skillForge"], dict):
                sf_key = "skillForge"
            elif "skill_forge" in data and isinstance(data["skill_forge"], dict):
                sf_key = "skill_forge"
            else:
                sf_key = "skillForge"
                data[sf_key] = {}
            skill_forge = data[sf_key]
            if "extraction" not in skill_forge and "everos" not in skill_forge:
                skill_forge["extraction"] = legacy_esl
                _log.info(
                    "Migrated: agents.defaults.everosSkillLight -> skillForge.extraction",
                )

    if from_version < _EMBEDDING_HOME_MIGRATION:
        _migrate_embedding_home(data, notify=True, config_path=config_path)
    if from_version < _EMBEDDING_SHAPE_MIGRATION:
        _migrate_embedding_shape(data, notify=True, config_path=config_path)
    if from_version < _RETIRED_DEEP_RESEARCH_MIGRATION:
        _migrate_retired_deep_research(data, notify=True)
    final = _shim_pin_final_destinations(from_version)
    if from_version < _SHIM_PIN_MIGRATION:
        _migrate_retired_shim_pins(
            data,
            _RETIRED_SHIM_COMMANDS[_SHIM_PIN_MIGRATION],
            final,
            notify=True,
        )
    if from_version < _DISPLAY_ONLY_ADDRESS_MIGRATION:
        _migrate_display_only_addresses(data, notify=True)
    if from_version < _PLANTED_CRON_TIMEZONE_MIGRATION:
        _migrate_planted_cron_timezone(data, notify=True)
    if from_version < _RETIRED_VERDICT_SWITCH_MIGRATION:
        _migrate_retired_verdict_switch(data, notify=True)
    elif _migrate_retired_verdict_switch(data):
        # The key can come back after its floor ran: the build before this one reads the
        # stamp as current, keeps it, and accepts the key, so a rollback or a second install
        # sharing the home can write it again. ``SubagentDagConfig`` forbids it, so it goes
        # on every load; the user was told once, when the floor ran.
        _log.info("Migrated: dropped the retired subagentDag.verdictEnabled switch again")
    if from_version < _SHIM_PIN_REFRESH_MIGRATION:
        _migrate_retired_shim_pins(
            data,
            _RETIRED_SHIM_COMMANDS[_SHIM_PIN_REFRESH_MIGRATION],
            final,
            notify=True,
        )
    if from_version < _SHIM_PIN_REFRESH_2_MIGRATION:
        _migrate_retired_shim_pins(
            data,
            _RETIRED_SHIM_COMMANDS[_SHIM_PIN_REFRESH_2_MIGRATION],
            final,
            notify=True,
        )
    if from_version < _SHIM_PIN_REFRESH_3_MIGRATION:
        _migrate_retired_shim_pins(
            data,
            _RETIRED_SHIM_COMMANDS[_SHIM_PIN_REFRESH_3_MIGRATION],
            final,
            notify=True,
        )
    if from_version < _SHIM_PIN_REFRESH_4_MIGRATION:
        _migrate_retired_shim_pins(
            data,
            _RETIRED_SHIM_COMMANDS[_SHIM_PIN_REFRESH_4_MIGRATION],
            final,
            notify=True,
        )
    if from_version < _RETIRED_SANDBOX_BACKEND_MIGRATION:
        _migrate_retired_sandbox_backend(data, notify=True)
    if from_version < _SANDBOX_NETWORK_MIGRATION:
        _migrate_sandbox_network(data, notify=True)
    elif _migrate_sandbox_network(data):
        # The key can come back after the floor ran: an older build reads the
        # stamp as current and writes allowNet again. The loaded config must
        # still run under it, so it is read into permissions on every load.
        _log.info("Migrated: read a returning tools.sandbox.allowNet into permissions.network")
    if from_version < _RETIRED_PUSH_DISCOVERY_MIGRATION:
        _migrate_retired_push_discovery(data, notify=True)
    elif _migrate_retired_push_discovery(data):
        # Same return path as the verdict switch above: a build from before this
        # floor reads the stamp as current and accepts the keys, so a rollback or
        # a second install sharing the home can write them back.
        _log.info("Migrated: dropped the retired skill push settings again")
    if from_version < _RETIRED_CURATOR_MIGRATION:
        _migrate_retired_curator(data, notify=True)
    elif _migrate_retired_curator(data):
        # Same return path: a pre-retirement build reads the stamp as current,
        # keeps ``strategy: curator`` and the flat keys, and ``ContextConfig``
        # would then refuse the whole load. Strip them on every load; the user
        # was told once, when the floor ran.
        _log.info("Migrated: dropped the retired curator history strategy settings again")
    # Ungated: the relation is an invariant, not a generation, so a hand edit
    # or another writer that broke it on a stamped config is repaired here too.
    _repair_compaction_tail_ratio(data, notify=True)

    # Same for the session-title gate, which changed both name and unit:
    # ``min_input_chars`` counted code points, ``min_input_width`` counts
    # display columns. The old key is not carried over -- 8 of one is not 8 of
    # the other -- it is dropped so the new default applies. Worth the six
    # lines because ``SessionTitleConfig`` forbids extras and this model is
    # loaded by the gateway, the TUI and doctor: a stale key left in a
    # hand-edited config stops those from starting at all, rather than merely
    # skipping a title.
    for block_key in ("sessionTitle", "session_title"):
        session_title = data.get(block_key) if isinstance(data, dict) else None
        if not isinstance(session_title, dict):
            continue
        for legacy_key in ("min_input_chars", "minInputChars"):
            if legacy_key in session_title:
                session_title.pop(legacy_key)
                _log.info(
                    "Migrated: dropped %s.%s (renamed to minInputWidth, and the unit changed)",
                    block_key,
                    legacy_key,
                )

    # Strip retired sentinel keys that ``SentinelConfig(extra='forbid')``
    # would otherwise reject. Listed in both snake_case and camelCase
    # since user configs may use either.
    sentinel = data.get("sentinel") if isinstance(data, dict) else None
    if isinstance(sentinel, dict):
        for legacy_key in (
            "monitors",  # dropped: never had a reader
            "task_discovery_forward_channels",  # collapsed into task_discovery_targets
            "taskDiscoveryForwardChannels",
            "auto_enabled",  # retired sentinel.auto subsystem
            "autoEnabled",
        ):
            if legacy_key in sentinel:
                sentinel.pop(legacy_key)
                _log.info(
                    "Migrated: dropped sentinel.%s (retired field)",
                    legacy_key,
                )

    # Strip retired cron keys so stale config entries don't linger silently
    # (schema models default to extra='ignore', so they would load — this
    # strip exists for the one-time migration log, not to prevent a crash).
    # forward_channels died with trigger-time delivery routing
    # (fire-at-origin binds the target at creation).
    cron = data.get("cron") if isinstance(data, dict) else None
    if isinstance(cron, dict):
        for legacy_key in ("forward_channels", "forwardChannels"):
            if legacy_key in cron:
                cron.pop(legacy_key)
                _log.info(
                    "Migrated: dropped cron.%s (retired field)",
                    legacy_key,
                )

    # Nest the legacy top-level ``skillRouter`` / ``skill_router`` block
    # into ``skillForge.router`` — the router is now a SkillForge sub-block,
    # not a sibling top-level key. Explicit ``skillForge.router`` wins.
    router_block = data.pop("skillRouter", None)
    if router_block is None:
        router_block = data.pop("skill_router", None)
    if router_block is not None:
        if isinstance(data.get("skillForge"), dict):
            sf_key = "skillForge"
        elif isinstance(data.get("skill_forge"), dict):
            sf_key = "skill_forge"
        else:
            sf_key = "skillForge"
            data[sf_key] = {}
        sf = data[sf_key]
        if isinstance(sf, dict) and "router" not in sf:
            sf["router"] = router_block
            _log.info("Migrated: top-level skillRouter → skillForge.router")

    # Drop the retired ``mass`` source block from the router — the Skill
    # Hub source replaces it. (Removed field; would trip extra='forbid'.)
    for sf_key in ("skillForge", "skill_forge"):
        sf = data.get(sf_key)
        if isinstance(sf, dict) and isinstance(sf.get("router"), dict):
            if sf["router"].pop("mass", None) is not None:
                _log.info("Migrated: dropped skillForge.router.mass (retired; use skillForge.router.hub)")
            # ``hub.prefetch_bodies`` retired: a Hub body is fetched when the
            # model reads the skill, so the knob has no reader.
            hub = sf["router"].get("hub")
            if isinstance(hub, dict):
                # An explicit falsy endpoint was how a config written before
                # the URL had a default kept the Hub off; the switch carries
                # that intent now.
                if "endpoint" in hub and not hub["endpoint"]:
                    hub.pop("endpoint")
                    hub["enabled"] = False
                    _log.info("Migrated: an explicit null skillForge.router.hub.endpoint became enabled: false")
                for legacy_key in ("prefetch_bodies", "prefetchBodies"):
                    if hub.pop(legacy_key, None) is not None:
                        _log.info(
                            "Migrated: dropped skillForge.router.hub.%s "
                            "(retired; a Hub body is fetched when the skill is read)",
                            legacy_key,
                        )

    # ── Pop extension keys before base Config validates ──────────────
    if pop_extension_keys:
        for ek in EXTENSION_KEYS:
            data.pop(ek, None)

    return data


def _refresh_bundled_shim_interpreters(data: dict[str, Any]) -> bool:
    """Point a bundled-shim row whose interpreter is gone at this Raven's. True when changed.

    Those rows launch ``python -m raven.acp.mirasim`` and ``subagents.add`` writes
    the interpreter's absolute path into the row, because the table the presets
    come from cannot know where this install puts Python. An install that lands
    elsewhere -- a different ``uv tool dir``, a checkout whose interpreter moved --
    leaves every stored row naming an interpreter that is gone, and the row then
    reads "not on the login shell PATH": true, and about nothing the reader can act
    on. Repaired here rather than surfaced for a remove-and-add because there is
    nothing to decide: Raven is running, so an interpreter that can launch its own
    adapter is at hand, and the row is otherwise untouched -- a model, a key and a
    session handle all keep meaning what they meant.

    Only an interpreter that is gone, not every one that differs from this
    process's. Two installs can read one config -- a checkout's venv beside a
    ``uv tool`` install -- and pointing the rows at whichever loaded last made each
    load from the other install rewrite the file the first had just written, while
    the TUI's server reloads the config on every turn. An interpreter that still
    exists can still launch the adapter, so the file is written once, by the first
    install to read it after the move.

    Only a row that names the preset and launches this package's adapter through an
    interpreter of its own, the way ``_migrate_retired_shim_pins`` reads the same
    rows for the pin. A hand-written row keeps its command; so does one whose first
    token is no interpreter -- ``uv run``, ``poetry run`` -- where the adapter is a
    subcommand of a runner that owns the interpreter itself, and putting one in its
    place would break the command rather than fix it. Everything after the first
    token is carried over untouched, so a flag its owner added rides along.
    Silently, and False, when it changes nothing.
    """
    from raven.config.agent_names import BUNDLED_SHIM_PRESET_NAMES
    from raven.utils.commands import command_quote, command_tokens

    # The vocabulary from ``agent_names`` and this interpreter from ``sys``, the
    # same pair ``raven.cli.agents_commands._resolved_python`` uses: config does
    # not import the agent package (see ``agent_names``), so the preset table and
    # the roster's own resolver are both out of reach from here.
    python = os.environ.get("SUBAGENT_PYTHON", "").strip() or sys.executable
    changed = False
    for _alias, rows in _subagent_alias_rows(data):
        for row in rows:
            if not isinstance(row, dict) or str(row.get("preset") or "") not in BUNDLED_SHIM_PRESET_NAMES:
                continue
            command = row.get("command")
            if not isinstance(command, str) or not command.strip():
                continue
            try:
                tokens = command_tokens(command)
            except ValueError:
                continue
            if not tokens or tokens[0] == python or not Path(tokens[0]).name.startswith("python"):
                continue
            if "raven.acp.mirasim" not in tokens:
                continue
            # `exists` follows a link, so a venv whose base interpreter was removed
            # under it -- a dangling `bin/python` -- counts as gone too.
            if not Path(tokens[0]).is_absolute() or Path(tokens[0]).exists():
                continue
            row["command"] = " ".join(command_quote(token) for token in (python, *tokens[1:]))
            changed = True
    return changed
