"""``subagents.*`` RPC handlers: configure third-party sub-agents from the TUI.

Thin adapters only. The config write path, the preset templates, the probe and
the persisted test verdicts all live in ``raven.config`` / ``raven.agent.subagent``,
and the served page reaches them through these same handlers; duplicating any of
that logic here would let the TUI and the page disagree about what "installed"
means or which fields a write is allowed to touch.

The install group is computed here rather than in the client because a client
that computes it is how the rule drifts: a second copy in the TUI, or in the
page, would be one more place for it to go stale. For `kind == "acp"` the rule
is whether the executable -- and, for a shim-launched preset, the agent the shim
drives -- is on the login shell's PATH, which is the same question `ui-web/`'s
agent rows gate on (`probe_status === "missing"`).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, NoReturn

from loguru import logger
from pydantic import ValidationError

from raven.agent.subagent.backends import acp_menus, acp_snapshot_for, agent_meta
from raven.agent.subagent.backends.env import refresh_login_shell_env
from raven.agent.subagent.installer import INSTALL_RECIPES, INSTALLATIONS, installation_status
from raven.agent.subagent.mirasim_presets import MIRASIM_LEGACY_NAMES, holds_legacy_name, mirasim_fallback_row
from raven.agent.subagent.presets import (
    preset_key_for,
    preset_row_for,
    preset_rows,
    third_party_subagent_preset,
    third_party_subagent_presets,
)
from raven.agent.subagent.probe import (
    PingResult,
    ProbeResult,
    capabilities_wanted,
    measure_capabilities,
    ping_agent,
    probe_all,
    record_capabilities,
    run_test,
)
from raven.agent.subagent.probe_state import TestStateStore
from raven.config.agent_names import is_bundled_shim_preset_name, is_known_preset_name, is_mirasim_preset_name
from raven.config.loader import get_config_path
from raven.config.schema import SubagentsConfig
from raven.config.update_subagents import (
    get_agents,
    reject_unsupported_acp_fields,
    reject_unsupported_openai_fields,
    remove_agent,
    set_agents,
    validate_agents,
)
from raven.rpc.errors import (
    ConfigFieldReadonlyError,
    ConfigValidationError,
    SubagentNotFoundError,
    SubagentNotReadyError,
)
from raven.rpc.models import SubagentsInstallParams


async def _ensure_mirasim_roster() -> None:
    from raven.agent.subagent import mirasim_presets

    await mirasim_presets.ensure_agents()


if TYPE_CHECKING:
    from raven.rpc.dispatcher import Dispatcher
    from raven.rpc.methods.session import AgentLoopFactory


def _as_configs(entries: list[dict]) -> list[Any]:
    return list(SubagentsConfig(agents=entries).agents)


def _legacy_taken_names(configured: list[Any]) -> set[str]:
    """The old and current names of every preset a configured row holds by its legacy name.

    A hand-written row may carry a preset's old shipped name without naming the
    preset. The add refuses a second row under that name, so a name-keyed listing
    must treat the preset as taken; a row under the name with another preset is a
    different agent, which the add lets through. The name the preset ships under
    today is returned beside the old one, so the listing withholds the preset by
    whichever name it compares.
    """
    held: set[str] = set()
    for key, legacy in MIRASIM_LEGACY_NAMES.items():
        if not any(
            holds_legacy_name(getattr(cfg, "name", ""), getattr(cfg, "preset", None), key) for cfg in configured
        ):
            continue
        held.add(legacy)
        name = (preset_row_for(key) or {}).get("name")
        if isinstance(name, str):
            held.add(name)
    return held


def _upgrade_transport(cfg: Any, source: str) -> str | None:
    """The transport this entry's preset moved to, or ``None`` when it is current.

    A preset fixes one transport per agent, and that choice can change in a
    release: ``codex`` used to be reached by shelling out to its CLI and is now
    reached over ACP. A configured entry is never rewritten underneath the user --
    its command would change and every session handle bound to it would stop
    meaning anything -- so the mismatch is surfaced here and acted on by hand.

    Only for configured rows: a preset row *is* the current transport.
    """
    if source != "config":
        return None
    preset_name = getattr(cfg, "preset", None)
    preset = preset_row_for(preset_name) if preset_name else None
    if preset is None:
        return None
    preset_kind = preset.get("kind")
    return preset_kind if preset_kind != getattr(cfg, "kind", None) else None


def _group(cfg: Any, probe_status: str) -> str:
    """Which install group a row belongs to.

    An openai entry is keyed off its api key, not the probe: the probe reports
    "api key not set or rejected" for both a missing key and a rejected one, and
    those are different groups needing different user action.

    A built-in row gets a group of its own rather than being sorted into
    installed/uninstalled. There is nothing to install: it is raven's own loop,
    always available, and it has no command to check -- so a row that could only
    ever read "uninstalled" (never probed, so never "ready") would be telling the
    user to go and install something that is already running.
    """
    if getattr(cfg, "kind", None) == "builtin":
        return "builtin"
    if getattr(cfg, "kind", None) == "openai":
        return "installed" if (getattr(cfg, "api_key", "") or "").strip() else "uninstalled"
    if getattr(cfg, "kind", None) == "acp":
        # An acp row reaches "ready" only from a recorded capability snapshot, and
        # ``_test_acp`` records one only for a configured entry: a preset is a
        # template, so testing one deliberately writes nothing. Keying acp on
        # "ready" therefore pinned every acp preset to uninstalled for good, and
        # the overlay's uninstalled section is view-only for an unconfigured row --
        # the Test that was the only way out was unreachable from the only place
        # the row appeared. "attention" already means the executable was found, so
        # the row belongs with the ones a user can act on, and the caveat it
        # carries stays on the row in ``probe_detail``.
        return "uninstalled" if probe_status in ("missing", "unknown") else "installed"
    return "installed" if probe_status == "ready" else "uninstalled"


def _validation_detail(exc: ValidationError) -> str:
    """Build a message from each error's ``loc``/``type`` only.

    ``str(exc)`` embeds pydantic's ``input_value=...`` diagnostic, which for a
    whole-entry failure (e.g. a required field missing) is the *entire* offending
    dict - including a plaintext ``apiKey``. Never touch that; the field path and
    error type are enough to act on and carry no config values at all.
    """
    parts = []
    for err in exc.errors(include_url=False):
        loc = ".".join(str(p) for p in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('type', 'invalid')}" if loc else err.get("type", "invalid"))
    return "; ".join(parts) or "invalid subagent configuration"


def _raise_config_error(exc: Exception) -> NoReturn:
    """Convert a config schema/write-path failure into -32011, never the original.

    Left uncaught, a ``ValueError`` (duplicate name) or pydantic ``ValidationError``
    (malformed entry) would fall through to the dispatcher's catch-all and come
    back as an opaque -32603 ``internal_error`` - and for ``ValidationError`` in
    particular, its ``str()`` can carry a secret (see ``_validation_detail``).
    """
    if isinstance(exc, ValidationError):
        raise ConfigValidationError(_validation_detail(exc)) from exc
    raise ConfigValidationError(str(exc)) from exc


def _clean_name(raw: str | None, *, field: str) -> str | None:
    """Trim a caller-supplied name; ``None`` means "no change" and passes through.

    A value that is blank after trimming is rejected rather than stored or
    silently dropped: stored as-is it would be advertised to the dispatching
    model as an agent nobody can address.
    """
    if raw is None:
        return None
    trimmed = raw.strip()
    if not trimmed:
        raise ConfigValidationError(f"{field} must not be blank", data={"field": field})
    return trimmed


def _routes_payload(cfg: Any, config: Any, raw: dict | None = None) -> list[dict]:
    """Each route on the row with the picture-search readiness the router applies.

    Only ``image_search`` is measured here: it is the one requirement a card can
    explain from the search-vendor picker. ``None`` means the route does not
    declare it.

    ``config`` is the validated host config, which answers the selection and the
    keys; ``raw`` is the host file as written, the input the router and the
    launcher run the inheritance over. A dump of the model is not that file --
    it re-spells keys and fills defaults the launcher never sees -- so the card
    would open a route the router keeps closed.
    """
    import os

    from raven.agent.subagent.vendored_agents import picture_search_ready, product_secret
    from raven.agent.tools.web import SEARCH_PROVIDERS

    selected = "" if config is None else config.tools.web.search.provider

    def key_for(target: str):
        def key(name: str) -> str:
            # A vendor this build does not ship has no key to find: the name may
            # come from a newer raven's manifest, and the missing entry must not
            # take the roster down with it.
            spec = SEARCH_PROVIDERS.get(name)
            return (
                product_secret(target, f"{name.upper()}_API_KEY")
                or (config.effective_web_vendor_key(name) if config is not None else "")
                or (os.environ.get(spec.env_var, "") if spec else "")
            )

        return key

    out: list[dict] = []
    for route in getattr(cfg, "routes", None) or ():
        if isinstance(route, dict):
            to = str(route.get("to") or "")
            needs = tuple(route.get("needs") or ())
        else:
            to = str(getattr(route, "to", "") or "")
            needs = tuple(getattr(route, "needs", None) or ())
        ready = None
        if "image_search" in needs and config:
            try:
                ready = picture_search_ready(to, selected, key_for(to), host=raw)
            except Exception:  # noqa: BLE001 - an unreadable lane must not close the roster
                ready = None
        out.append({"to": to, "image_search_ready": ready})
    return out


async def _rows(*, probe: bool = True) -> list[dict]:
    """Every row the overlay shows: configured entries first, then presets that
    have no configured entry of their own.

    ``probe`` False skips the network availability check entirely: every result
    reports ``probe_status="unknown"``, which is enough to still resolve `group`
    correctly (an openai entry is grouped by its api key, not the probe; a cli
    entry without a "ready" probe is uninstalled) without the up-to-10s-per-entry
    round trip a mutation's follow-up list call has no reason to pay for.
    """
    await _ensure_mirasim_roster()
    try:
        configured_raw = get_agents(config_path=get_config_path())
    except ValidationError as exc:
        _raise_config_error(exc)
    from raven.config.loader import load_config, read_raw_or_raise

    try:
        host = load_config(get_config_path())
        host_raw = read_raw_or_raise(get_config_path())
    except Exception:  # noqa: BLE001 - the roster still renders with an unreadable host config
        host, host_raw = None, None
    configured = _as_configs(configured_raw)
    # A preset is also withheld when a configured row already occupies the name it
    # ships under, which a hand-written row may do without being that preset at
    # all. Two rows of one name is unusable: every verb here addresses a row by
    # name, so the second is unreachable and the model is offered a duplicate.
    #
    # Deliberately here and not in the provenance backfill, which is where this
    # started: `preset` is read at runtime (`session_mcp_for`, the transport
    # upgrade hint), so inferring it from a name would hand one preset's measured
    # policy to a row that only shares its label -- and a name is the field the
    # overlay lets its owner edit. What is a presentation collision stays a
    # presentation rule.
    taken_names = {getattr(c, "name", "") for c in configured} | _legacy_taken_names(configured)
    # A row holds a preset through `_holds_preset` -- its `preset` field, or its
    # name resolved the way an add resolves a selector (the shipped display name,
    # a former one such as ``Kiro CLI``, or the key itself; a Mira preset's
    # pre-rename name counts only for a row that records that preset or none) --
    # so the offer cannot promise a Connect the add would refuse. A row that runs
    # on a registered machine holds the preset there, not here, which is why the
    # local add's guard skips it too; its NAME still counts above, because two
    # rows of one name are unusable on any machine.
    local_rows = [c for c in configured if not str(getattr(c, "machine", "") or "").strip()]
    taken_presets = _held_preset_keys(local_rows)
    presets = [
        p
        for p in third_party_subagent_presets()
        if p.get("preset") not in taken_presets and p.get("name") not in taken_names
    ]
    preset_cfgs = _as_configs(presets)

    # The built-in rows, merged the way the runtime merges them, so this list shows
    # the same table the model dispatches against -- including a user's override of
    # one. They are reported as ``source == "builtin"`` rather than "config",
    # because "configured" drives the delete button and a seed row cannot be
    # deleted: not writing one is what "use the default" means.
    from raven.agent.subagent.builtin_agents import (
        is_builtin_agent_name,
        merge_builtin_seeds,
    )
    from raven.agent.subagent.vendored_agents import (
        discover_product_rows,
        merge_product_seeds,
        product_state,
    )

    # Composed exactly the way ``AgentRegistry.apply`` composes it, and for the
    # same reason the registry exists at all: this list is what a human reads to
    # answer "what can the model dispatch to", so a view assembled from a
    # different subset of the sources is a view that disagrees with the runtime.
    # It did: the discovered rows were on the table and absent here, which reads
    # as "the agents did not install" on the one screen built to tell you they
    # had.
    discovered = discover_product_rows()
    discovered_names = {getattr(c, "name", "") for c in discovered}
    unready = product_state()
    merged = merge_product_seeds(configured, discovered)

    # One merge, so the rows rendered here are the rows the runtime dispatches
    # against -- including an acp row of a built-in name, where the merge fills
    # the host's `raven acp` command and the list must show that command, not the
    # empty one the config file holds. The Test button probes the command it is
    # shown, so a view that keeps the empty one would test a different launch.
    merged_all = merge_builtin_seeds(merged)
    builtin_cfgs = [c for c in merged_all if getattr(c, "kind", None) == "builtin"]
    # Filtered by the rule the table applies, not merely split on kind. A built-in
    # name with a cli / openai kind is ignored at runtime (``merge_builtin_seeds``
    # refuses to displace the mandatory seed), so listing it here put a second row
    # of that name on the roster, indistinguishable from a live agent and reported
    # enabled. An acp row of a built-in name is the supported transport switch and
    # IS live, so it is listed as config.
    external = [
        c
        for c in merged_all
        if getattr(c, "kind", None) != "builtin"
        and not (is_builtin_agent_name(getattr(c, "name", "") or "") and getattr(c, "kind", None) in ("cli", "openai"))
        # A hidden row is reached only through another row's routes; the page
        # shows the roster the model reads, and this row is not on it.
        and not getattr(c, "hidden", False)
    ]
    # The discovered names a stored row redefines, told apart from the switch's
    # own row the way the switch itself tells them (`_is_switch_row`).
    discovered_entries = {getattr(c, "name", ""): c.model_dump(by_alias=True) for c in discovered}
    redefined = {
        e.get("name")
        for e in configured_raw
        if e.get("name") in discovered_entries and not _is_switch_row(e, discovered_entries[e.get("name")])
    }

    entries: list[tuple[Any, str]] = [(c, "builtin") for c in builtin_cfgs]
    # A discovered row is reported as its own source, not as "config": there is no
    # config entry to delete, and the delete button reads ``configured``. Removing
    # one means removing its folder. A row the user has also written by hand is
    # theirs, so it keeps the config source and its delete button. The row the
    # switch writes is not one: listed as config, a switched-off folder offered a
    # delete that puts it back on the roster past the enable gate, and its Test
    # ran that row's empty command.
    # "vendored" is the wire name for a discovered row (the clients and the
    # schema read it); renaming it is a schema change, not a refactor.
    entries += [
        (c, "config" if getattr(c, "name", "") in redefined else "vendored")
        if getattr(c, "name", "") in discovered_names
        else (c, "config")
        for c in external
    ]
    entries += [(c, "preset") for c in preset_cfgs]

    verdicts = TestStateStore().load(entries)
    # Built-in rows are excluded from the probe: there is no command to launch and
    # no endpoint to reach, so probing one would spend its per-entry budget to
    # learn nothing. They report ``unknown`` and are grouped by kind instead.
    probeable = [(cfg, source) for cfg, source in entries if source != "builtin"]
    if probe and probeable:
        probed = dict(
            zip(
                [(cfg.name, source) for cfg, source in probeable],
                await probe_all(probeable, verdicts=verdicts),
                strict=True,
            )
        )
        results = [
            probed.get(
                (cfg.name, source),
                ProbeResult(cfg.name, source, cfg.kind, "unknown", "", "", 0, verdicts.get(f"{source}:{cfg.name}")),
            )
            for cfg, source in entries
        ]
    else:
        results = [
            ProbeResult(cfg.name, source, cfg.kind, "unknown", "", "", 0, verdicts.get(f"{source}:{cfg.name}"))
            for cfg, source in entries
        ]

    rows: list[dict] = []
    for (cfg, source), result in zip(entries, results, strict=True):
        # The probe launches nothing: it checks the command's first token, which
        # for one of these is the interpreter and always exists. So a folder
        # whose launcher or engine is gone would probe "ready" while the roster
        # -- correctly -- refused to advertise it. The readiness verdict
        # overrides the probe for a discovered row, and carries the reason,
        # because "not ready" without "why" sends the reader looking. Always
        # `attention`, never `missing`: `missing` is what the page reads as
        # "offer Install", and no state of a discovered row is installable from
        # here -- a launcher ships with the wheel and an engine installs as a
        # wheel of its own. That is also why a probe miss on a *ready* row is
        # demoted below: readiness checks the command's absolute paths and the
        # probe `which`es its first token, so a relative `SUBAGENT_PYTHON`
        # can be ready by one rule and missing by the other -- and rendering
        # `missing` would offer an Install whose click does nothing.
        if source == "vendored":
            if (verdict := unready.get(cfg.name)) and not verdict.ready:
                result = replace(result, status="attention", detail=verdict.detail)
            elif result.status == "missing":
                result = replace(result, status="attention")
        last = result.last_test
        task = _RUNNING.get(cfg.name)
        # One store read per acp row, handed to `agent_meta` so it is not read
        # twice. Not cached across rows or listings: a cache is what keeps
        # serving a stale verdict after a verify has already fixed it.
        snapshot = acp_snapshot_for(cfg) if cfg.kind == "acp" else None
        meta = agent_meta(cfg, snapshot=snapshot)
        # One of raven's own, whichever way this install registered it: the
        # built-in row, a product discovered under `agents/`, or a config row
        # whose acp handshake named raven -- the shipped installer writes a
        # product as a plain config row, and that row is still raven's.
        own = source in ("builtin", "vendored") or getattr(snapshot, "agent_name", "") == "raven"
        rows.append(
            {
                "name": cfg.name,
                "preset": getattr(cfg, "preset", None),
                "kind": cfg.kind,
                "description": getattr(cfg, "description", "") or "",
                # A built-in row is always on (its switch is the package's, not
                # config's); a preset row has none until it is configured.
                "enabled": bool(getattr(cfg, "enabled", True)) if source != "preset" else False,
                "configured": source == "config",
                # Discovered under ``agents/`` rather than written anywhere.
                # The page needs to tell the two apart: one is deletable, the
                # other is a folder on disk. "vendored" is the wire name.
                "vendored": source == "vendored",
                # Nothing is buildable in the product tree (launchers ship with
                # the wheel; engines install as wheels), so no build is ever in
                # flight. The key stays for wire compatibility.
                "building": False,
                # Read from the same derivation the roster and the DAG pre-check
                # use, never from `kind`: an acp row's statefulness comes from its
                # own capability snapshot and an openai row's from a declaration.
                "stateful": meta.stateful,
                "builtin": source == "builtin",
                "own": own,
                "group": _group(cfg, result.status),
                "upgrade_to": _upgrade_transport(cfg, source),
                "probe_status": result.status,
                "probe_detail": result.detail,
                "installation": INSTALLATIONS.status(
                    getattr(cfg, "preset", None), machine=getattr(cfg, "machine", None), own=own, configuration=cfg
                ),
                # What to install, as the executable the lookup did not find: for
                # a shim preset that is `npx`, which Node.js brings and the
                # agent's own installer does not. Only on a row still `missing`
                # -- a vendored row demoted to `attention` above is not offered
                # an install at all.
                "probe_missing": result.absent if result.status == "missing" else None,
                "has_api_key": bool((getattr(cfg, "api_key", "") or "").strip()),
                # Measured by the handshake, not guessed from the status: an
                # `attention` row is equally "wants a credential" and "installed
                # but never verified", and those ask the reader for opposite
                # things. Always present, never omitted -- a client cannot tell
                # a missing key from a false one, and one day it will mean
                # "this server predates the field".
                # Old capabilities remain useful after a config edit; an old
                # authentication verdict must not disable the edited row.
                "needs_auth": bool(getattr(snapshot, "needs_auth", False)) and not getattr(snapshot, "stale", False),
                "mcps": list(getattr(cfg, "mcps", None) or []),
                "allow_mcp_secrets": bool(getattr(cfg, "allow_mcp_secrets", False)),
                "last_test_ok": None if last is None else last.ok,
                "last_test_detail": None if last is None else last.detail,
                "last_test_remedy": None if last is None or last.remedy is None else last.remedy.to_wire(),
                "last_test_at_ms": None if last is None else last.tested_at_ms,
                "test_running": task is not None and not task.done(),
                "model": getattr(cfg, "model", None),
                "raven_model": cfg.raven_model.model_dump() if getattr(cfg, "raven_model", None) else None,
                "raven_model_transport": getattr(cfg, "raven_model_transport", None),
                **await asyncio.to_thread(_raven_model_menu, cfg, host),
                "model_choices": [{"value": c.value, "name": c.name, "group": c.group} for c in meta.model_choices],
                "effort": getattr(cfg, "effort", None),
                "effort_choices": [{"value": c.value, "name": c.name} for c in meta.effort_choices],
                # The row's editing rule, not ownership: what `subagents.update`
                # accepts for `model` on this row. `own` is the ownership mark.
                "model_source": _model_rule(cfg, snapshot, meta),
                "machine": (getattr(cfg, "machine", None) or "").strip() or None,
                "routes": _routes_payload(cfg, host, host_raw),
            }
        )
    return rows


async def subagents_list(params: dict) -> dict:
    """Every configured sub-agent plus every unconfigured preset, with status.

    ``probe`` (default ``True``) may be set ``False`` to skip the network
    availability check - the overlay does this on the list call it issues right
    after its own mutation, where a fresh probe would only re-measure what it
    already knows it just wrote.

    ``refresh_login_env`` takes the login shell's environment again before the
    probe, instead of reading the one this process captured when it started. An
    agent installed since then is otherwise not found until a restart: its
    installer adds a PATH line to the shell rc, which only a new capture reads.
    The page's "Check again" sends it and no other listing does, since the
    capture runs the user's login shell and can take seconds. It replaces the
    capture every spawn reads too, so the Connect that follows launches with the
    PATH the probe just found the agent on. A Connect and a Test take one of
    their own as well (`_read_the_shell_again`). Read as ``is True`` for the
    reason the ``force`` flags are: a string such as ``"false"`` is truthy in
    Python.
    """
    if params.get("refresh_login_env") is True:
        await asyncio.to_thread(refresh_login_shell_env)
    probe = params.get("probe", True)
    return {"rows": await _rows(probe=bool(probe))}


async def subagents_install(params: dict) -> dict:
    """Request a local preset installation without changing runtime or provider configuration."""
    try:
        parsed = SubagentsInstallParams.model_validate(params, strict=True)
    except ValidationError as exc:
        raise ConfigValidationError(
            "expected only a canonical preset identifier", data={"reason": "invalid_install_request"}
        ) from exc
    status = installation_status(parsed.preset)
    if status["availability"] == "excluded":
        if not is_known_preset_name(parsed.preset):
            raise SubagentNotFoundError("unknown installation preset", data={"preset": parsed.preset})
        raise ConfigValidationError(
            "this preset is excluded from local installation", data={"reason": status["reason"]}
        )
    if parsed.preset not in INSTALL_RECIPES:
        raise SubagentNotFoundError("unknown installation preset", data={"preset": parsed.preset})
    configurations = tuple(cfg for cfg in _as_configs(_read_agents()) if getattr(cfg, "preset", None) == parsed.preset)
    return await INSTALLATIONS.start(parsed.preset, configurations=configurations)


async def subagents_probe(params: dict) -> dict:
    """Re-run the free availability probe. Same shape as ``subagents.list``."""
    return {"rows": await _rows()}


def _hot_apply(agent_loop_factory: "AgentLoopFactory | None") -> None:
    """Push the new roster into the live runtime.

    Skipped silently when there is no loop (the demo runner): the config write
    is the durable part, and refusing the whole call would make the TUI's own
    demo mode unable to configure anything.
    """
    if agent_loop_factory is None:
        return
    loop = agent_loop_factory()
    if loop is None or not hasattr(loop, "apply_agents"):
        return
    try:
        entries = get_agents(config_path=get_config_path())
    except ValidationError as exc:
        # The config is shared with other clients (web UI, hand edits): a
        # concurrent write between our own write and this re-read can leave a
        # malformed entry here even though this call's own mutation succeeded.
        _raise_config_error(exc)
    loop.apply_agents(_as_configs(entries))


def _reject_transport_override(params: dict) -> None:
    # These handlers read raw params. Ignoring a gateway request would launch the direct adapter.
    if "raven_model_transport" in params or "ravenModelTransport" in params:
        raise ConfigValidationError(
            "This RPC does not support a Raven model transport override", data={"field": "raven_model_transport"}
        )


def _check_transport_selection(params: dict) -> None:
    transport = params.get("raven_model_transport")
    binding = params.get("gateway_binding_id")
    if (
        "ravenModelTransport" in params
        or transport not in (None, "gateway", "direct")
        or (transport is not None and params.get("raven_model") is None)
        or (transport == "gateway" and (not isinstance(binding, str) or not binding.strip()))
        or (transport == "gateway" and (params.get("api_key") or params.get("lend_key") or params.get("lend_keys")))
        or (transport != "gateway" and binding is not None)
    ):
        raise ConfigValidationError(
            "Invalid transport override. Select a current model on this device.",
            data={"field": "raven_model_transport"},
        )


async def subagents_add(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Add a configured entry from a preset template.

    Only presentation, credentials and MCP policy fields come from the caller;
    every execution field (command, resumeCommand, idSource, transcriptFormat,
    ...) comes from the preset, which is already correct and version-verified.

    An entry that would land enabled and carries a pinged kind is proved first:
    the same one real prompt `subagents.toggle` sends, through this entry's own
    backend, and a refusal in the agent's own words when nothing answers. So
    this spends one call on that agent's own quota, and can hold the add for up
    to the row's own start window plus `_ENABLE_PING_TIMEOUT_SECONDS`
    (`probe._ping_bounds`), then, for an acp row, up to two start windows more
    for the capability record (`_record_after_the_answer`); while it runs, `subagents.test_cancel` on the name
    the entry would land under stops it, and the add refuses with `cancelled`
    in its data (`_run_once`). `force: true` bypasses it, as on the
    switch. A refusal stores nothing at all -- not the row disabled -- because
    the surface that calls this offers one verb per row: an added row is
    connected, and a row that could not be proved has to stay one Connect away
    rather than becoming a second thing to switch on.
    """
    _check_transport_selection(params)
    await _ensure_mirasim_roster()
    preset_name = _preset_key(params.get("preset"))
    if preset_row_for(preset_name) is None:
        raise SubagentNotFoundError(
            f"unknown preset: {preset_name!r}",
            data={"preset": preset_name, "known": sorted(preset_rows())},
        )
    entry = third_party_subagent_preset(preset_name)
    machine = _clean_name(params.get("machine"), field="machine")
    if machine:
        remote_cwd = params["remote_cwd"].strip() if isinstance(params.get("remote_cwd"), str) else ""
        _refuse_unless_it_can_run_there(entry, machine, remote_cwd=remote_cwd)
        entry["machine"] = machine
        if remote_cwd:
            entry["remoteCwd"] = remote_cwd
    name = _clean_name(params.get("name"), field="name")
    if name:
        entry["name"] = name
    elif machine:
        # One preset is added once per machine it runs on; the shipped name
        # alone would be every one of them, so the machine is in the default.
        entry["name"] = f"{preset_name}@{machine}"
    if params.get("description"):
        entry["description"] = params["description"]
    if (params.get("lend_key") or "").strip():
        entry["lendKeys"] = _lend_keys(entry.get("preset"), [params["lend_key"]])
    # A model the agent itself lists, so an add can be retried on another one
    # when the agent's own default is the thing its provider refuses.
    if isinstance(params.get("model"), str) and params["model"].strip():
        entry["model"] = params["model"].strip()
    if params.get("raven_model") is not None and entry.get("model"):
        raise ConfigValidationError("Choose an agent model or a Raven model, not both", data={"field": "model"})
    if params.get("api_key") is not None:
        entry["apiKey"] = params["api_key"]
    if params.get("mcps") is not None:
        entry["mcps"] = list(params["mcps"])
    if params.get("allow_mcp_secrets") is not None:
        entry["allowMcpSecrets"] = params["allow_mcp_secrets"]
    # Every preset ships `enabled: true`, but an openai entry with no key cannot
    # answer: advertising it to the model would produce a sub-agent that fails on
    # first dispatch. Added disabled instead, so the user enables it once the key
    # is in. A preset of a pinged kind lands enabled because the gate below proves
    # it before the write -- the roster's entry criterion for those kinds is that
    # the agent answers now, and this add establishes it rather than leaving a
    # second, ungated way onto the roster.
    if entry.get("kind") == "openai" and not (entry.get("apiKey") or "").strip():
        entry["enabled"] = False
    # Every refusal the write owes, before the gate spends anything: a name
    # already taken, or an entry the schema will not have. Without this the ping
    # would run for an add that could never land -- and for a duplicate name it
    # would run against the *stored* row of that name, because the schema keeps
    # the first of two, so it would prove a row this call is not writing.
    existing = _read_agents()
    legacy_name = MIRASIM_LEGACY_NAMES.get(preset_name) if not name else None
    # The legacy-name refusal runs first: it answers with the fixed
    # `already configured as '<legacy>'` wording that existing tests pin for a
    # hand-written row under the preset's former name.
    _refuse_mira_name_collision(existing, preset_name, legacy_name)
    if not name:
        _refuse_a_second_entry_there(existing, preset_name, machine or "")
    try:
        reject_unsupported_openai_fields([entry])
        reject_unsupported_acp_fields([entry])
        entries = [*existing, entry]
        validate_agents(entries, config_path=get_config_path())
    except (ValueError, ValidationError) as exc:
        _raise_config_error(exc)
    if params.get("raven_model") is not None:
        _set_raven_model(entry, params)
    elif entry.get("model") and entry.get("kind") == "acp":
        await _refuse_a_model_it_does_not_offer(entry)
    # `force is not True` for the same reason the switch reads it that way: it is
    # declared a boolean, and `"no"` / `"0"` / `"false"` are all truthy in Python
    # while reading as a refusal to whoever sent them.
    if entry.get("enabled") and params.get("force") is not True:
        await _refuse_unless_it_answers(entries, str(entry["name"]), refusal="so it was not added")
    # Re-read after every await above -- the model check, and the readiness
    # ping when it ran -- and before the write: the list read before them
    # would revert every other `subagents.*` write that landed meanwhile. Only
    # this call's own entry is carried across; `force` skips the ping, not this.
    # Both duplicate checks run against this list, so a concurrent add that
    # broke either rule is refused with that rule's own reason.
    existing = _read_agents()
    _refuse_mira_name_collision(existing, preset_name, legacy_name)
    if not name:
        _refuse_a_second_entry_there(existing, preset_name, machine or "")
    if entry.get("ravenModelTransport") == "gateway":
        _set_raven_model(entry, params)
    entries = [*existing, entry]
    try:
        set_agents(entries, config_path=get_config_path())
    except (ValueError, ValidationError) as exc:
        _raise_config_error(exc)
    _hot_apply(agent_loop_factory)
    return {"added": True, "name": entry["name"]}


def _refuse_mira_name_collision(existing: list[dict], preset: str, legacy_name: str | None) -> None:
    # A hand-written row may hold the legacy name without naming the preset.
    # The roster withholds that preset by the same rule (`_legacy_taken_names`);
    # this check keeps the add in step for a direct RPC caller.
    if legacy_name and any(row.get("name") == legacy_name and row.get("preset") in (None, preset) for row in existing):
        raise ConfigValidationError(
            f"preset {preset!r} is already configured as {legacy_name!r}",
            data={"field": "name", "existing": legacy_name},
        )


def _refuse_a_second_entry_there(existing: list[dict], preset_name: str, machine: str) -> None:
    """Refuse a default-named add of a preset the target already carries.

    One preset is added once per target -- this computer, or a registered
    machine, which is what the default name says -- and a target is reached by
    more than one route: the chat's ``raven_config``, the preset's own sheet, the
    machine's sheet. Seen live (2026-10-19): one route had put Claude Code on a
    machine under one name, and the next would have put it there again under the
    default, two rows of one agent on one target with nothing to tell them
    apart. Judged on the preset and where it runs, not the literal entry name,
    since the routes spell the name differently; judged before the ping, so no
    prompt is spent on it; and only under the default name -- a caller that names
    the new entry means a second one (two working directories, say), and is
    allowed it. The entry the target has is named, switched off or not: switched
    off, the fix is to switch it back on rather than to make another.

    The rows are judged through :func:`_holds_preset`, the same predicate the
    roster and the machines sheet read: a row's `preset` field names the preset,
    or its name resolves to one the way an add resolves a selector -- the display
    name the preset ships under, a former one (``Kiro CLI``), or the key itself,
    each read case- and space-insensitively. A Mira preset's pre-rename name
    counts only for a row that records that preset or none, so a row under the
    old name naming another preset is a different agent and does not hold this
    one. Only the rows on the target are judged: a local add reads the rows that
    run here, and a machine add the rows on that machine, so one target's entry
    never refuses the other's. The sheet and the add therefore agree on which
    target holds the preset.
    """
    for row in existing:
        if str(row.get("machine") or "").strip() != machine:
            continue
        if not _holds_preset(row, preset_name):
            continue
        held = str(row.get("name") or "")
        on = row.get("enabled", True)
        where = f"on machine {machine!r}" if machine else "on this computer"
        data = (
            {"field": "machine", "machine": machine, "existing": held}
            if machine
            else {"field": "name", "existing": held}
        )
        raise ConfigValidationError(
            f"preset {preset_name!r} is already {where} as {held!r} "
            + ("(connected); use that entry" if on else "(switched off); switch that entry back on")
            + ", or give this one a name of its own",
            data=data,
        )


def _refuse_unless_it_can_run_there(entry: dict, machine: str, *, remote_cwd: str = "") -> None:
    """Refuse an add on a registered machine before anything is spent on it.

    An acp or cli preset's command is started there by the machine's Raven
    node; an openai preset's endpoint is reached from the machine through an
    ssh tunnel, so it has no directory there, and a ``remote_cwd`` is refused
    with it rather than written and ignored. A built-in agent is Raven's own
    loop in this process and runs on no other machine, and so is a bundled shim
    (the ``mirasim_*`` presets): its command is this host's own interpreter. The machine is judged
    the way a dispatch judges it (:func:`raven.acp_client.remote.machine`):
    the row registered and usable -- each refusal one sentence,
    with no address in it.
    """
    from raven.acp_client import remote

    shown = str(entry.get("preset") or entry.get("name"))
    if entry.get("kind") == "builtin":
        raise ConfigValidationError(
            f"preset {shown!r} is a built-in agent: Raven's own loop in this process, which runs on no other "
            "machine; reach the machine from it with exec instead",
            data={"field": "machine", "machine": machine},
        )
    if is_bundled_shim_preset_name(entry.get("preset")):
        raise ConfigValidationError(
            f"preset {shown!r} is served by Raven's own Mira adapter, started on this host's interpreter, which "
            "runs on no other machine",
            data={"field": "machine", "machine": machine},
        )
    if entry.get("kind") == "openai" and remote_cwd:
        raise ConfigValidationError(
            f"preset {shown!r} is an openai agent, reached from machine {machine!r} through a tunnel: it has no "
            "working directory there, so leave remote_cwd out",
            data={"field": "remote_cwd", "machine": machine},
        )
    try:
        remote.machine(machine)
    except remote.RemoteMachineError as exc:
        raise ConfigValidationError(str(exc), data={"field": "machine", "machine": machine}) from exc


def _lend_keys(preset: Any, providers: list[Any]) -> list[str]:
    """``providers`` as a row's ``lendKeys``, refused unless the preset reads each and Raven holds its key."""
    from raven.agent.subagent.presets import lendable_keys
    from raven.config.self_surface import lookup, read_raw

    readable = lendable_keys(preset if isinstance(preset, str) else None)
    raw = read_raw()
    out: list[str] = []
    for provider in (str(p).strip() for p in providers):
        if not provider or provider in out:
            continue
        if provider not in readable:
            raise ConfigValidationError(
                f"this agent cannot be started with Raven's {provider!r} key"
                + (f"; it reads one for {sorted(readable)}" if readable else "; it reads none Raven can lend"),
                data={"field": "lend_keys", "provider": provider},
            )
        _, key = lookup(raw, f"providers.{provider}.apiKey")
        if not (isinstance(key, str) and key.strip()):
            raise ConfigValidationError(
                f"Raven holds no key for {provider!r} to lend", data={"field": "lend_keys", "provider": provider}
            )
        out.append(provider)
    return out


def _preset_key(asked: Any) -> Any:
    """The preset a caller named, by its key, display name or a former display name.

    Seen live: `{"preset": "CodeBuddy"}` was refused as an unknown preset, and
    the caller went looking for the agent elsewhere. The resolution itself lives
    beside the preset table so the agent side can read it too.
    """
    key = preset_key_for(asked)
    if key != asked or not isinstance(asked, str):
        return key
    wanted = asked.strip().lower()
    return next((key for key, name in MIRASIM_LEGACY_NAMES.items() if name.lower() == wanted), asked)


def _preset_by_key(asked: Any) -> dict[str, Any] | None:
    """The shipped preset a selector names, or None when no preset answers to it."""
    key = _preset_key(asked)
    return preset_row_for(key)


def _row_field(row: Any, key: str) -> Any:
    """One field of a stored row, read as written or as a loaded config object."""
    if isinstance(row, dict):
        return row.get(key)
    return getattr(row, key, None)


def _holds_preset(row: Any, preset_key: str) -> bool:
    """Whether this stored row already occupies the preset ``preset_key``.

    Whichever spelling a selector brings, one rule answers: the row's `preset`
    field names the preset, or its name resolves to it the way an add resolves a
    selector -- the display name the preset ships under, a former one
    (``Kiro CLI``), or the key itself, each read case- and space-insensitively
    (``kiro``, ``KIRO``, `` Kiro ``). A Mira preset's pre-rename name counts only
    when the row records that preset or none at all: a row under that name that
    names another preset is a different agent, which the add lets through. The
    roster, the add's duplicate guard (local and on a machine) and the machines
    sheet read this predicate, so a row cannot be offered while an add refuses
    it, or be marked differently by the sheet.
    """
    preset = _row_field(row, "preset")
    name = _row_field(row, "name")
    return preset == preset_key or preset_key_for(name) == preset_key or holds_legacy_name(name, preset, preset_key)


def _held_preset_keys(rows: list[Any]) -> set[Any]:
    """Every shipped preset key one of these rows occupies, through `_holds_preset`."""
    return {key for key in preset_rows() if any(_holds_preset(row, key) for row in rows)}


def _factory_description(name: str, preset_name: str | None) -> str:
    """The shipped text a cleared description reverts to.

    Tried in the order a row could actually own one: its own preset (the
    add-time provenance field), the agents earlier releases shipped for a Mira
    preset the current roster no longer reports, or a discovered product's
    manifest (a vendored row, which carries no preset). A hand-written entry
    matching none of them has nothing to fall back to, and blanking it is the
    honest answer -- the same fallback ``add`` already uses.

    A built-in row is deliberately not looked up: its factory text is the
    package seed, and ``""`` is the schema's own way of saying "the seed's" --
    the merge drops a field at its default and lets the seed govern. Copying
    today's seed text in would pin it, and the row would stop following the
    package from then on.
    """
    if preset_name and (preset := preset_row_for(preset_name) or mirasim_fallback_row(preset_name)) is not None:
        return str(preset.get("description") or "")
    from raven.agent.subagent.vendored_agents import discover_product_rows

    discovered = next((cfg for cfg in discover_product_rows() if getattr(cfg, "name", None) == name), None)
    return (getattr(discovered, "description", "") or "") if discovered is not None else ""


def _model_rule(cfg: Any, snapshot: Any, meta: Any) -> str:
    """What ``subagents.update`` accepts for ``model`` on this row.

    Defined once and read by both the listing and the write, so the menu the
    page draws is the menu the write offers -- two expressions of it are two
    places for the pair to drift apart. It is the menu, not the whole
    vocabulary: one of raven's own also takes a host-qualified id under either
    rule, since it runs on raven's providers whatever it advertised.

    The rule is the row's, not its kind's: a third-party acp row picks from the
    choices its handshake advertised, and one of raven's own picks from raven's
    own provider catalogue whatever it advertised. An own row runs on this
    host's providers -- a product installed beside this raven inherits them --
    so the catalogue is the live list of what it can serve, while its handshake
    is a launch-time capture of the same list: measured once on a probe
    session, capped per provider, and stale from the first credential edit
    after it. Drawing that capture beside the composer's live picker put two
    different menus on one catalogue. A third party that advertised none is
    taken at its word: its own credentials decide what it can run, and raven's
    ids would be refused by the agent itself.
    """
    if cfg.kind == "builtin":
        return "raven"
    # A product whose folder carries its own chat credential is not on this
    # host's catalogue at all: its launcher takes that key with the provider and
    # model beside it and never reads what the host would have lent. Nothing
    # here can name what it answers with, and a pick made from raven's ids would
    # be pushed at a session whose own config has never heard of them -- so the
    # model is the folder's, the way an openai row's is its section's.
    from raven.agent.subagent.vendored_agents import product_llm_key

    if product_llm_key(getattr(cfg, "name", "") or ""):
        return "fixed"
    if cfg.kind != "acp":
        return "fixed"
    return "raven" if getattr(snapshot, "agent_name", "") == "raven" else "agent"


def _no_such_effort(name: str, proposed: str, choices: list[str]) -> ConfigValidationError:
    """The refusal of an effort the agent's thought_level option does not hold."""
    offered = f"; it offers {', '.join(choices)}" if choices else "; it offers none"
    return ConfigValidationError(
        f"{name!r} has no reasoning effort {proposed!r}{offered}",
        data={"field": "effort", "name": name},
    )


def _no_such_model(name: str, proposed: str, choices: list[str]) -> ConfigValidationError:
    """The refusal of a pick the agent's own menu does not hold, for add and update alike."""
    # Mirrors ``SubagentManager.set_instance_model``'s own message: the values are
    # opaque provider-qualified ids, so a refusal names how many the agent offers
    # rather than leaving a reader to guess at the vocabulary.
    return ConfigValidationError(
        f"{name!r} has no model {proposed!r}" + (f"; it offers {len(choices)}" if choices else "; it offers none"),
        data={"field": "model", "name": name},
    )


async def _refuse_a_model_it_does_not_offer(entry: dict) -> None:
    """Judge an add's model pick on the agent's own menu, as ``subagents.update`` does.

    Before the ping rather than left to it: an agent that refuses the pick goes
    on with its own default, so the ping passes and the row would be stored
    naming a model it never runs. A menu never recorded is read from the
    handshake first, which spends nothing; one of raven's own takes host ids
    too, and is judged where it is dispatched.
    """
    cfg = _as_configs([entry])[0]
    snapshot = acp_snapshot_for(cfg)
    if snapshot is None:
        try:
            snapshot = await record_capabilities(cfg)
        except Exception as exc:  # noqa: BLE001 - judged on what is recorded, as update is
            logger.debug("subagents: {!r} menu not measured for a model pick: {}", cfg.name, exc)
    meta = agent_meta(cfg, snapshot=snapshot)
    if _model_rule(cfg, snapshot, meta) != "agent":
        return
    choices = [c.value for c in meta.model_choices]
    if entry["model"] not in choices:
        raise _no_such_model(str(entry["name"]), entry["model"], choices)


def _raven_model_menu(cfg: Any, host: Any = None) -> dict[str, Any]:
    from raven.agent.subagent.backends.model_reuse import _PROTOCOLS, BLOCKED, model_choices, model_unavailable_reason
    from raven.config.loader import load_config

    if getattr(cfg, "preset", None) not in {*_PROTOCOLS, *BLOCKED}:
        return {}
    try:
        host = host if host is not None else load_config(get_config_path())
    except Exception:
        return {"raven_model_choices": [], "raven_model_unavailable": "Raven provider configuration could not be read."}
    menu = {}
    if cfg.preset == "opencode" and cfg.kind == "acp":
        from raven.agent.subagent.backends.gateway_host import gateway_menu

        menu = gateway_menu(cfg, host)
    if getattr(cfg, "machine", None):
        return {"raven_model_choices": [], **menu}
    direct = (
        cfg.model_copy(update={"raven_model": None, "raven_model_transport": None})
        if getattr(cfg, "raven_model_transport", None) == "gateway"
        else cfg
    )
    return {
        "raven_model_choices": model_choices(direct, host),
        "raven_model_unavailable": model_unavailable_reason(direct, host),
        **menu,
    }


def _apply_model_source(target: dict, params: dict) -> tuple[bool, bool]:
    native = bool(params.get("clear_model") or params.get("model") is not None)
    if params.get("raven_model") is not None:
        if native:
            raise ConfigValidationError("Choose an agent model or a Raven model, not both", data={"field": "model"})
        _set_raven_model(target, params)
    elif native:
        target["ravenModel"] = None
        target["ravenModelTransport"] = None
    return native, native or params.get("raven_model") is not None


def _reapply_model_source(
    target: dict, selection: tuple[str | None, dict | None, str | None] | None, before: dict, params: dict
) -> None:
    """Keep the caller's model choice when merging edits made during the probe."""
    if selection is None:
        return
    if any(target.get(k) != before.get(k) for k in ("machine", "preset", "command")):
        raise ConfigValidationError("The Agent or device changed. Select a model again.", data={"field": "model"})
    target["model"], reference, transport = selection
    if reference is None:
        target.pop("ravenModel", None)
        target.pop("ravenModelTransport", None)
    else:
        target["ravenModel"] = reference
        if transport == "gateway":
            _set_raven_model(target, params)
        elif transport:
            target["ravenModelTransport"] = transport
        else:
            target.pop("ravenModelTransport", None)


def _set_raven_model(target: dict, params: dict) -> None:
    from raven.agent.subagent.backends.model_reuse import ModelReuseError, model_unavailable_reason
    from raven.config.loader import load_config
    from raven.config.schema import RavenModelRef

    if target.get("kind") != "acp":
        raise ConfigValidationError(
            "Only a third-party ACP agent can reuse Raven models", data={"field": "raven_model"}
        )
    try:
        reference = RavenModelRef.model_validate(params["raven_model"])
        transport = params.get("raven_model_transport")
        if transport is None:
            transport = target.get("ravenModelTransport")
            if transport == "gateway":
                raise ModelReuseError("Choose a transport explicitly to replace a gateway binding.")
        selected = {**target, "model": None, "ravenModel": reference.model_dump(), "ravenModelTransport": transport}
        if transport == "gateway":
            if params.get("effort") is not None and not params.get("clear_effort"):
                raise _no_such_effort(str(target["name"]), str(params["effort"]), [])
            selected["effort"] = None
        cfg = _as_configs([selected])[0]
        config = load_config(get_config_path())
        if transport == "gateway":
            from raven.agent.subagent.backends.gateway_host import validate_gateway
            from raven.node.model_gateway import ContractError

            try:
                validate_gateway(cfg, reference, config, binding_id=params["gateway_binding_id"])
            except ContractError as exc:
                raise ModelReuseError(str(exc)) from exc
        elif reason := model_unavailable_reason(cfg, config):
            raise ModelReuseError(reason)
    except ModelReuseError as exc:
        raise ConfigValidationError(str(exc), data={"field": "raven_model"}) from exc
    except (ValueError, OSError) as exc:
        raise ConfigValidationError(
            "The Raven model connection could not be validated safely.", data={"field": "raven_model"}
        ) from exc
    if transport == "gateway":
        target["effort"] = None
    target["ravenModel"] = reference.model_dump()
    target["ravenModelTransport"] = transport
    target["model"] = None


def _host_pair(model: str) -> str | None:
    """The id a built-in row stores for ``model``, or ``None`` when no provider
    of raven's can serve it.

    The built-in row runs in this process, on raven's providers, so its model is
    checked against the pairing the dispatch will make -- ``ProviderPool.bind_pin``
    with the provider the stored id names, read by ``stored_provider_name``, the
    same function the pin reads it with -- rather than against any agent's menu,
    and decided here so a write that lands is a write that runs: the id names a
    provider raven knows, by its prefix or by appearing in a configured section's
    own model list (a passthrough vendor no spec matches, stored naming that
    section, which then serves only the ids it lists), and that provider's
    section holds a usable credential. Answered from config alone. The picker's
    own listing (``model.options``) also asks the codex account and a local
    runtime what they hold, which is seconds of network a write has no reason to
    wait on.

    A config that cannot be read raises out of here: that is the server's
    failure, not a fact about the reader's model or key, and the refusal this
    answer feeds would have blamed both.
    """
    from raven.config.loader import load_config
    from raven.config.schema import section_has_credentials
    from raven.providers.registry import find_by_name, split_model_id
    from raven.providers.wire import stored_model_id, stored_provider_name

    providers = load_config().providers

    def usable(provider: str) -> bool:
        section = providers.get(provider)
        return section is not None and bool(section_has_credentials(section, find_by_name(provider)))

    def listed(provider: str, model_id: str) -> bool:
        return model_id in (getattr(providers.get(provider), "models", None) or [])

    provider = stored_provider_name(model, providers=providers)
    if provider is not None:
        if find_by_name(provider) is None and not listed(provider, split_model_id(model)[1]):
            return None
        return stored_model_id(provider, model) if usable(provider) else None
    names = [*type(providers).model_fields, *(providers.model_extra or {})]
    listing = next((n for n in names if listed(n, model)), None)
    if listing is None or not usable(listing):
        return None
    return stored_model_id(listing, model)


@dataclass(frozen=True)
class _MenuMove:
    """One handshake taken for a row's model move, and what undoing it needs.

    ``key`` is the name the measurement was stored under and ``stamp`` its
    ``measured_at_ms``; ``previous`` is the record a refusal restores under that
    key, ``None`` when there was none to restore. ``destination`` is the
    measurement when it reached the new model's menu, ``None`` when it did not,
    with ``detail`` saying why.
    """

    key: str
    previous: Any
    stamp: int
    destination: Any
    detail: str


async def _measure_the_move(name: str, row_before: dict, target: dict) -> _MenuMove:
    """Measure ``target`` on the model the row moves to.

    ``record_capabilities`` does not raise for a handshake that failed: it answers
    an unusable snapshot, and the record it writes keeps the previous model's
    menus under that verdict. So the measurement only speaks for the new model
    when it is usable and read the menu -- the test ``subagents.refresh_models``
    applies -- and otherwise the move is unmeasured.
    """
    before = acp_snapshot_for(_as_configs([row_before])[0])
    cfg = _as_configs([target])[0]
    try:
        measured = await record_capabilities(cfg)
    except Exception as exc:  # noqa: BLE001 - a move nothing measured is judged as one
        logger.warning("subagents: {!r} effort menu not re-measured after a model move: {}", name, exc)
        return _MenuMove(key=cfg.name, previous=None, stamp=0, destination=None, detail=str(exc) or type(exc).__name__)
    key = str(getattr(measured, "agent", "") or cfg.name)
    reached = _menu_measured(cfg, measured)
    return _MenuMove(
        key=key,
        previous=before if before is not None and getattr(before, "agent", None) == key else None,
        stamp=int(getattr(measured, "measured_at_ms", 0) or 0),
        destination=measured if reached else None,
        detail="" if reached else str(getattr(measured, "detail", "") or getattr(measured, "status", "")),
    )


def _put_the_rows_menu_back(name: str, move: _MenuMove) -> None:
    """Undo a capability measurement taken for a model a refused write never adopted.

    The row keeps the model it had, so the store has to describe that model again
    rather than the one the refused call would have written; with nothing
    recorded under the measurement's key before, the record this call wrote is
    dropped instead.

    By the key the measurement wrote, not by the name the request used: a
    built-in row answers to every name it has had, and a rename measures under
    the new name. Stamped, so a measurement a Test or a refresh recorded in the
    meantime is left to stand.
    """
    from raven.acp_client.capabilities import SnapshotStore

    try:
        SnapshotStore().restore(move.key, move.previous, only_if_stamp=move.stamp)
    except Exception as exc:  # noqa: BLE001 - the refusal is the answer; a cache undo is not
        logger.warning("subagents: {!r} capability menu not put back after a refused model move: {}", name, exc)


async def _apply_the_effort(params: dict, target: dict, name: str, move: _MenuMove | None) -> None:
    """Write this call's ``effort`` or ``clear_effort`` onto ``target``, or refuse it.

    A pick is judged against the menu of the model the row ends this call on:
    ``move``'s measurement when the call moves the row, else the stored record.
    """
    if target.get("kind") != "acp":
        raise ConfigFieldReadonlyError(
            f"effort is not editable for kind {target.get('kind')!r}: only an acp agent advertises a thought_level menu",
            data={"field": "effort", "name": name},
        )
    if params.get("clear_effort"):
        target["effort"] = None
        return
    cfg = _as_configs([target])[0]
    if move is not None:
        if move.destination is None:
            raise _effort_menu_unread(name, target.get("model"), move.detail)
        snapshot = move.destination
    else:
        snapshot = acp_snapshot_for(cfg)
        if snapshot is None:
            # A menu never measured is not "offers none": the thought_level
            # option rides the same session response as the model menu, which
            # the free handshake already takes.
            try:
                snapshot = await record_capabilities(cfg)
            except Exception as exc:  # noqa: BLE001 - judged on what is recorded, as the model pick is
                logger.debug("subagents: {!r} effort menu not measured for a pick: {}", name, exc)
    choices = [c.value for c in agent_meta(cfg, snapshot=snapshot).effort_choices]
    proposed = str(params["effort"])
    if proposed not in choices:
        raise _no_such_effort(name, proposed, choices)
    target["effort"] = proposed


def _drop_an_effort_the_move_lacks(target: dict, move: _MenuMove) -> None:
    """Clear ``target``'s stored effort when the model it moved to does not offer it.

    A native model keeps the stored effort when its menu cannot be read.
    A bound model rejects unsupported efforts at dispatch, so an unchecked
    saved effort must block the move.
    """
    effort = target.get("effort")
    if not effort:
        return
    if move.destination is None:
        if target.get("ravenModel"):
            raise _effort_menu_unread(str(target["name"]), target["ravenModel"]["model"], move.detail)
        return
    offered = agent_meta(_as_configs([target])[0], snapshot=move.destination).effort_choices
    if effort not in [c.value for c in offered]:
        target["effort"] = None


def _effort_menu_unread(name: str, model: Any, detail: str) -> ConfigValidationError:
    """The refusal of an effort picked with a model move whose menu could not be read."""
    on = f"on {model!r}" if model else "on its own model"
    why = f" ({detail})" if detail else ""
    return ConfigValidationError(
        f"could not read {name!r}'s reasoning effort menu {on}{why}, so the effort was not checked "
        "and nothing was changed; test the agent, then pick again",
        data={"field": "effort", "name": name},
    )


def _update_agent_access(target: dict, params: dict, name: str) -> None:
    # Blank/absent means keep the stored key: the caller is never shown it, so
    # an empty field is "unchanged", never "clear it".
    if (params.get("api_key") or "").strip():
        if target.get("ravenModelTransport") == "gateway":
            raise ConfigValidationError("Gateway credentials are managed on the Host.", data={"field": "api_key"})
        target["apiKey"] = params["api_key"]
    if params.get("mcps") is not None:
        target["mcps"] = list(params["mcps"])
    if params.get("allow_mcp_secrets") is not None:
        target["allowMcpSecrets"] = params["allow_mcp_secrets"]
    # Before the model: a key lent in the same call is what lets the agent list
    # that provider's models, and the pick below is judged on that list.
    if params.get("lend_keys") is not None:
        if target.get("kind") != "acp":
            raise ConfigFieldReadonlyError(
                "only an acp agent can be started with Raven's keys", data={"field": "lend_keys", "name": name}
            )
        target["lendKeys"] = _lend_keys(target.get("preset"), list(params["lend_keys"]))


async def subagents_update(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Change editable presentation, credential, MCP policy and model fields."""
    _check_transport_selection(params)
    name = params.get("name")
    await _ensure_mirasim_roster()
    try:
        entries = get_agents(config_path=get_config_path())
    except ValidationError as exc:
        _raise_config_error(exc)
    from raven.agent.subagent.builtin_agents import canonical_agent_name, is_builtin_agent_name

    if is_builtin_agent_name(name or ""):
        # Resolved the way the table resolves it: a seed's override is merged
        # under the canonical name whatever spelling config stored it in, and an
        # acp row of that name is the supported transport switch -- either is
        # the row the reader is editing, and the edit lands on it in place. A
        # cli or openai row of the name is one the table ignores
        # (`merge_builtin_seeds` refuses to displace the seed), so an edit there
        # would change nothing anyone sees, and a second row of the name would
        # not be written beside it either.
        canonical = canonical_agent_name(name or "")
        of_name = [e for e in entries if canonical_agent_name(e.get("name") or "") == canonical]
        target = next((e for e in of_name if e.get("kind") in ("builtin", "acp")), None)
        if target is None and of_name:
            raise ConfigFieldReadonlyError(
                f"{name!r} is a built-in agent, and config holds a {of_name[0].get('kind')!r} row of that name "
                "the table ignores; remove that row before editing the built-in one",
                data={"field": "name", "name": name},
            )
    else:
        target = next((e for e in entries if e.get("name") == name), None)
    shipped = _discovered_entry(str(name or ""))
    # The switch's own row carries the switch alone -- the table reads only its
    # flag -- so an edit written there reached nothing, and a rename moved the
    # switch off its folder, which put the agent back on the roster past the
    # enable gate. The folder's entry takes the edit instead, as it does when
    # there is no row at all, and keeps the switch's "no".
    switch = target if target is not None and shipped is not None and _is_switch_row(target, shipped) else None
    materialized_discovered = target is None or switch is not None
    if switch is not None:
        target = {**shipped, "enabled": bool(switch.get("enabled", False))}
        entries = [target if e is switch else e for e in entries]
    elif target is None:
        if shipped is not None:
            target = dict(shipped)
            entries.append(target)
        elif is_builtin_agent_name(name or ""):
            # A built-in row has no config entry until its first edit -- writing
            # one here is how "retune this agent" is spelled, on the same terms
            # a `skills` override already is (see `builtin_agents.merge_builtin_seeds`).
            from raven.config.schema import BuiltinAgentConfig

            target = BuiltinAgentConfig(name=canonical_agent_name(name)).model_dump(by_alias=True)
            entries.append(target)
        else:
            raise SubagentNotFoundError(f"no configured sub-agent named {name!r}", data={"name": name})
    # Read before anything below moves them: the two fields whose new value the
    # agent has never been asked about. Everything else this call can change is
    # presentation or policy, which cannot alter what the agent answers. The
    # name goes with them because a rename moves it too, and the re-read below
    # has to find the row this call started from under whichever spelling it
    # was stored as.
    key_before = target.get("apiKey")
    model_before = target.get("model")
    raven_model_before = target.get("ravenModel")
    transport_before = target.get("ravenModelTransport")
    name_before = target.get("name")
    row_before = dict(target)
    new_name = _clean_name(params.get("new_name"), field="new_name")
    if new_name:
        if materialized_discovered and new_name != name:
            # A row written here from a shipped launcher or a package seed is
            # bound to it by name; renamed, it would become a second agent.
            raise ConfigFieldReadonlyError(
                "a discovered or built-in sub-agent override cannot be renamed; its name binds it to what it overrides",
                data={"field": "new_name", "name": name},
            )
        target["name"] = new_name
        if new_name != name_before:
            # Refused now rather than at the write: the capability store keys a
            # record by agent name, so a handshake below taken under a name another
            # row holds would write over that row's record.
            try:
                validate_agents(entries, config_path=get_config_path())
            except (ValueError, ValidationError) as exc:
                _raise_config_error(exc)
    if "description" in params:
        description = params["description"]
        # Blank, whitespace-only or explicit ``null`` all revert to the factory
        # text, same as add: a cleared description would otherwise strip the
        # agent's only description from the `spawn` roster the dispatching
        # model reads.
        if description is not None and description.strip():
            target["description"] = description
        else:
            factory = _factory_description(name, target.get("preset"))
            if not factory and is_mirasim_preset_name(target.get("preset")):
                # A dynamic Mira row hidden from the roster has no static text; keep what the row already says.
                factory = str(target.get("description") or "")
            target["description"] = factory
    _update_agent_access(target, params, name)
    native_model_moved, model_moved = _apply_model_source(target, params)
    if native_model_moved:
        cfg_for_meta = _as_configs([target])[0]
        snapshot = acp_snapshot_for(cfg_for_meta) if cfg_for_meta.kind == "acp" else None
        if snapshot is None and cfg_for_meta.kind == "acp" and params.get("model") is not None:
            # Never measured is not "offers none": the menu is in the handshake,
            # which spends nothing, so take it before judging the pick. Seen
            # live: a connected agent never tested was told it had no models,
            # and the caller launched a whole run to make it record some.
            try:
                snapshot = await record_capabilities(cfg_for_meta)
            except Exception as exc:  # noqa: BLE001 - judged on what is recorded, as before
                logger.debug("subagents: {!r} menu not measured for a model pick: {}", name, exc)
        meta = agent_meta(cfg_for_meta, snapshot=snapshot)
        rule = _model_rule(cfg_for_meta, snapshot, meta)
        if rule == "fixed":
            raise ConfigFieldReadonlyError(
                f"model is not editable for kind {cfg_for_meta.kind!r}: it has no menu this call can pick from",
                data={"field": "model", "name": name},
            )
        if params.get("clear_model"):
            target["model"] = None
        else:
            proposed = str(params["model"])
            choices = [c.value for c in meta.model_choices]
            own_acp = cfg_for_meta.kind == "acp" and getattr(snapshot, "agent_name", "") == "raven"
            # An id the agent advertised is one it serves, whichever menu the
            # page drew. Not keyed on the rule: that names the menu, and keying
            # the write to it meant an own row stopped taking its own
            # handshake's ids the moment its menu became raven's catalogue.
            if proposed in choices:
                target["model"] = proposed
            elif rule == "agent" and not own_acp:
                raise _no_such_model(name, proposed, choices)
            else:
                # One of raven's own reaches here under either rule, and so takes
                # either vocabulary: it runs on this host's providers, so a host id
                # is a model it can serve whatever its handshake advertised. The
                # rule the listing showed is a menu, not a gate -- a re-measure
                # that gave the row its menu between the read and the write would
                # otherwise refuse the pick the reader was offered.
                #
                # Stored naming its provider, the way `config.set model` stores the
                # host's: a bare id is claimed by keyword matching at dispatch, and
                # that sends it wherever those rules land rather than to the
                # section the reader picked it under.
                provider = str(params.get("provider") or "").strip()
                if provider:
                    from raven.providers.wire import stored_model_id

                    proposed = stored_model_id(provider, proposed)
                stored = _host_pair(proposed)
                if stored is None and own_acp:
                    raise ConfigValidationError(
                        f"{name!r} has no model {proposed!r}: it is none of the {len(choices)} its handshake "
                        "advertised, and it runs on raven's own providers, none of which can serve it either",
                        data={"field": "model", "name": name},
                    )
                if stored is None:
                    raise ConfigValidationError(
                        f"{name!r} runs on raven's own providers, and none of them can serve {proposed!r}: "
                        "it names no provider raven knows, or that provider has no usable credentials",
                        data={"field": "model", "name": name},
                    )
                target["model"] = stored
    # A row moved to another model is on that model's effort menu, and nothing
    # else marks the record stale: the model is not a launch field, so no read
    # re-measures it. So the move is measured on the model it moves to, and the
    # menu an effort in this same call is judged against, the stored effort the
    # row keeps or drops, and the menu the picker draws next are all that model's.
    #
    # When depends on what the call carries. An effort is judged before the
    # connect gate below spends a prompt on the agent. A move without one is
    # measured after the gate, so an agent that does not start is waited out once,
    # by the gate, rather than by a handshake and then by the gate again.
    #
    # The measurement describes a model this call may still refuse to write, so
    # every step that can refuse runs inside one guard: a refusal puts the
    # previous record back rather than leaving the store describing a model the
    # row never moved to.
    moved_the_row = bool(
        model_moved
        and target.get("kind") == "acp"
        and (
            target.get("model") != model_before
            or target.get("ravenModel") != raven_model_before
            or target.get("ravenModelTransport") != transport_before
        )
    )
    picks_effort = params.get("effort") is not None and not params.get("clear_effort")
    selected_model = (
        (target.get("model"), target.get("ravenModel"), target.get("ravenModelTransport")) if model_moved else None
    )
    move: _MenuMove | None = None

    async def measure_move() -> None:
        nonlocal move
        if move is None:
            move = await _measure_the_move(name, row_before, target)

    committed = False
    try:
        if moved_the_row and picks_effort:
            await measure_move()
        if params.get("clear_effort") or params.get("effort") is not None:
            await _apply_the_effort(params, target, name, move)
        # A form saves every field it shows, so an edit can leave a folder's entry as
        # it found it, and a stored copy would then outlive the manifest it was taken
        # from. What is stored -- the switch, or nothing -- stands.
        if materialized_discovered and shipped is not None and _is_switch_row(target, shipped):
            committed = True
            return {"updated": True, "name": target["name"]}
        # A credential or a model swapped under a row that is already on is a
        # connect nobody gated: the row goes on serving dispatches with something
        # nothing has tried, and the first real task is what discovers the typo. So
        # it is asked here, the same question the switch asks, and only when one of
        # the two actually moved -- the sheet posts whatever is in its field, so an
        # unchanged form would otherwise spend a call on every save. A row that is
        # off is left alone: nothing is serving, and the switch that turns it on is
        # already gated, so asking here would buy the same answer twice.
        if bool(target.get("enabled")) and (
            target.get("apiKey") != key_before
            or target.get("model") != model_before
            or target.get("ravenModel") != raven_model_before
            or target.get("ravenModelTransport") != transport_before
        ):
            # Keep the bound measurement cancellable and save the pre-move snapshot for rollback.
            await _refuse_unless_it_answers(
                entries,
                str(target["name"]),
                refusal="so it was not changed",
                after_answer=measure_move if moved_the_row and target.get("ravenModel") is not None else None,
            )
        if moved_the_row:
            await measure_move()
        # Read again after the last await, whichever ran: the gate's prompt and a
        # move's handshake each give other `subagents.*` writes time to land.
        entries, target = _merged_over_the_awaits(
            target,
            row_before,
            name_before,
            materialized=materialized_discovered,
            shipped=shipped,
            switch_row=switch is not None,
        )
        _reapply_model_source(target, selected_model, row_before, params)
        if move is not None:
            _drop_an_effort_the_move_lacks(target, move)
        try:
            reject_unsupported_openai_fields([target])
            reject_unsupported_acp_fields([target])
            set_agents(entries, config_path=get_config_path())
        except (ValueError, ValidationError) as exc:
            _raise_config_error(exc)
        committed = True
    finally:
        # Not `except Exception`: a cancelled call can leave the same row behind
        # as a refused one, and CancelledError is not an Exception. `committed`
        # separates the two outcomes -- a discarded write restores the record,
        # a landed one keeps the measurement that describes it.
        if not committed and move is not None and move.stamp:
            _put_the_rows_menu_back(name, move)
    _hot_apply(agent_loop_factory)
    return {"updated": True, "name": target["name"]}


def _merged_over_the_awaits(
    target: dict,
    before: dict,
    stored_name: str | None,
    *,
    materialized: bool,
    shipped: dict | None = None,
    switch_row: bool = False,
) -> tuple[list[dict], dict]:
    """Re-read the agent list across the call's awaits, keeping both authors.

    The list read before the gate's ping of up to a minute, or a model move's
    handshake bounded only by the agent's readiness timeout, is stale in two
    ways, and they want different answers. It is read once, after the last of
    them: this call's own fields are worked out against ``before`` every time,
    and a second merge over a list the first had already merged into ``target``
    would replay fields another writer set there.

    Rows this call never touched are simply whatever disk says now, so the list
    is read again -- writing back the one read before the ping would revert
    every other `subagents.*` write that landed during it.

    The row this call *is* editing has two authors by then: this call, whose
    fields are the point of the write, and whoever else wrote to the same row
    while the agent was being asked. Carrying the pre-await copy across keeps
    the first and silently restores the second over the top of a call that has
    already answered success. So only the fields this call actually changed are
    replayed onto the freshly read row. `subagents.update` only ever sets
    fields, never removes one, which is what makes a comparison against the
    pre-mutation copy a complete account of what it did; a removal added later
    would have to be replayed here too.

    A row that is gone under the name this call read it as was renamed or
    removed meanwhile, and there is nothing left to merge onto: the change is
    refused rather than resurrecting a row somebody deleted. The exception is a
    row this call materialized itself -- a discovered folder or a built-in
    getting its first stored entry -- which was never on disk to be found. Under
    a folder's name disk may hold the switch's stub instead, which carries the
    flag and nothing to merge onto: the folder's entry this call built replaces
    it whole, as the write would have without the await.

    The flag is the one field that is never carried from the pre-await copy,
    because it is the one a concurrent `subagents.toggle` writes. A stub still on
    disk when this returns is the switch as it now stands, so its flag wins; a
    stub that is gone was switched ON, which is spelled by removing the row at
    all (the folder governs), and a row put back with the old flag would switch
    the agent off again after that toggle had answered success.
    """
    entries = _read_agents()
    current = next((e for e in entries if e.get("name") == stored_name), None)
    if current is None:
        if materialized:
            if switch_row:
                target["enabled"] = True
            entries.append(target)
            return entries, target
        raise SubagentNotFoundError(
            f"sub-agent {stored_name!r} was renamed or removed while this change was being checked, so it was not changed",
            data={"name": stored_name, "field": "name"},
        )
    if materialized and shipped is not None and _is_switch_row(current, shipped):
        target["enabled"] = bool(current.get("enabled", False))
        return [target if e is current else e for e in entries], target
    current.update({key: value for key, value in target.items() if before.get(key) != value})
    return entries, current


def _is_switch_row(stored: dict, discovered: dict) -> bool:
    """Does this stored row carry nothing but the switch?

    Three ways of telling, because a row has to survive being rewritten by a
    raven that does not know every field in it:

    * ``switchOnly`` says so outright, and is what this build writes.
    * An empty ``command`` says so structurally: the row declares no launcher,
      so it is not a definition of anything. ``command`` is a field every
      version knows, so it comes back unchanged from an older rewrite -- and it
      says nothing about the folder, so a manifest that has moved on cannot
      make the row stop looking like a switch.
    * Being the discovered entry with nothing but its flag changed comes to the
      same thing, and covers a row written before either of the above.
    """
    if stored.get("switchOnly") or stored.get("switch_only"):
        return True
    # `"command" in stored`, not a falsy read of it: an openai row has no
    # command field at all, and reading one as empty made every one of them look
    # like a switch for a folder -- which dropped it from the roster.
    if "command" in stored and not str(stored["command"] or "").strip():
        return True
    drop = {"enabled", "switchOnly", "switch_only"}
    return {k: v for k, v in stored.items() if k not in drop} == {k: v for k, v in discovered.items() if k not in drop}


def _switch_row(name: str, discovered: dict) -> dict:
    """The stored "no" of a discovered folder: its name, its kind and the flag."""
    return {"name": name, "kind": discovered.get("kind", "cli"), "enabled": False, "command": "", "switchOnly": True}


def _discovered_entry(name: str) -> dict | None:
    """One discovered row as a config entry, or ``None`` if nothing is named that.

    Dumped by alias, which is the form ``get_agents`` hands back and
    ``set_agents`` validates -- the two must be the same shape or a materialized
    row would fail the write that stores it.

    The command it carries is already resolved to this machine's paths, exactly
    as each folder's ``install.py`` resolves it: a stored row is a command line,
    and ``merge_product_seeds`` has its own guard (``_launcher_is_gone``) for a
    stored path a later upgrade moved.
    """
    from raven.agent.subagent.vendored_agents import discover_product_rows

    for row in discover_product_rows():
        if row.name == name:
            return row.model_dump(by_alias=True)
    return None


_PINGED_KINDS = ("cli", "acp", "openai")
"""Kinds whose readiness is settled by running them, which is every kind but one.

`builtin` is the only name absent, because it is this process: no command to
launch, no endpoint to reach, and no connect to gate. Every other kind is asked
the same question in the same way -- one prompt, and an answer required -- since
nothing short of that separates an agent that is configured from one that works.

`openai` was exempt on the grounds that the free `/models` probe had already
settled its credential. That probe runs on the listing and on an explicit test,
never on this path, so the key an add carries has not been probed: it did not
exist when the listing last ran. The exemption was reasoning about a check that
happens somewhere else.

The cost is bounded by who reaches the gate: only a write that leaves the row
enabled, which for an endpoint means one that came with a key. A keyless openai
add lands disabled and is never asked.
"""


async def _read_the_shell_again(cfg: Any) -> None:
    """Take the login shell's environment again before launching ``cfg`` to ask it.

    A Connect or a Test pressed again is what follows a fix made in a terminal,
    and the fixes that live in the shell's rc -- a newer Node picked with nvm, a
    proxy, a key the agent reads from the environment -- reach a child only
    through a new capture: every spawn reads the one taken when this process
    started, so without this the page would go on reporting a failure its
    reader had already fixed, until a restart. The same capture the page's
    "Check again" takes (`subagents_list`), for the rows that press cannot reach.

    Only for the kinds that launch a process: an endpoint is called from this
    process, whose own environment a capture does not change. The capture runs
    the user's shell and can take seconds, which a press about to spend a real
    prompt can afford and a listing cannot. Not for an agent on a registered
    machine either: its node starts it in that machine's login environment,
    captured there, and this computer's shell says nothing about it.
    """
    on_machine = bool((getattr(cfg, "machine", None) or "").strip())
    if getattr(cfg, "kind", None) in ("cli", "acp") and not on_machine:
        await asyncio.to_thread(refresh_login_shell_env)


async def _refuse_unless_it_answers(
    entries: list[dict], name: str, *, refusal: str, after_answer: Callable[[], Awaitable[None]] | None = None
) -> None:
    """Layer 2, on the path of every enable it gates: enable only what replies.

    Run live rather than read from a recorded verdict, because the question is
    whether the agent works *now* -- a pass recorded before a token expired would
    put a dead agent back on the roster.

    Composed from ``entries`` -- this call's own post-mutation, in-memory list --
    the same way `subagents_list` composes the roster it renders, rather than a
    fresh disk read: a fresh read only ever sees this call's own resolution as it
    stood *before* this write, which is exactly wrong at the three points this
    gate exists to cover. A discovered folder enabled for the first time has no
    stored row yet, so a fresh read finds nothing and answers "not configured"
    before a ping ever runs. A folder switched off and back on has a stub of
    `command: ""` on disk from the off; this call has already dropped that stub
    from `entries`, but a fresh read still sees it and pings an empty command
    that can never pass. And an add's entry is not on disk at all yet -- the
    whole point of gating it there is that a failure never puts it there.

    ``refusal`` is what this caller did not do, and every caller states it,
    because the two differ in what a failure leaves behind: the switch leaves
    the row it declined to turn on, the add leaves no row at all.
    """
    from raven.agent.subagent.builtin_agents import merge_builtin_seeds
    from raven.agent.subagent.vendored_agents import discover_product_rows, merge_product_seeds

    merged = merge_builtin_seeds(merge_product_seeds(_as_configs(entries), discover_product_rows()))
    cfg = next((c for c in merged if getattr(c, "name", None) == name), None)
    if cfg is None:
        # The merge dropping the row means the roster will not dispatch it
        # either, so there is nothing here to prove -- and refusing would break
        # bookkeeping this helper is not responsible for.
        return
    if getattr(cfg, "kind", None) not in _PINGED_KINDS:
        return
    result = await _run_once(cfg, name, refusal=refusal, after_answer=after_answer)
    if result.ok:
        return
    # `detail` is repeated inside `data` deliberately: the dispatcher fills
    # `data` from `detail` only when a handler passed no `data` of its own, so a
    # call site passing both drops the human-readable half.
    detail = f"sub-agent {name!r} did not answer a test message, {refusal}: {result.detail}"
    # `remedy` beside the sentence: the same verdict as data, for a page that
    # draws the fix in its reader's language instead of printing the English.
    data: dict[str, Any] = {"name": name, "field": "enabled", "detail": detail}
    if result.remedy is not None:
        data["remedy"] = result.remedy.to_wire()
        if result.remedy.kind in {"model", "quota", "billing"} and getattr(cfg, "kind", None) == "acp":
            # A refusal about the model is answered by another one, and the
            # agent names its menu in the handshake the ping already got past:
            # without it the caller ran the agent's CLI four or five times to
            # learn what it could switch to.
            try:
                # A refused change must not publish the candidate's capabilities.
                snapshot = (
                    acp_snapshot_for(cfg) if getattr(cfg, "raven_model", None) else await measure_capabilities(cfg)
                )
                models = [c.value for c in getattr(snapshot, "model_choices", ()) or ()] or list(
                    getattr(snapshot, "available_models", ()) or ()
                )
            except Exception as exc:  # noqa: BLE001 - the refusal stands without the menu
                logger.debug("subagents: {!r} menu not read after a model refusal: {}", name, exc)
                models = []
            if models:
                data["models"] = models[:20]
    raise SubagentNotReadyError(detail, data=data)


async def _record_after_the_answer(cfg: Any, name: str) -> None:
    """Measure an acp row that has just answered the gate's prompt, when its record wants it.

    It answered, so it can be measured: the record its statefulness, menu and
    modes are read from is written now rather than left to the Test button or
    the next restart. Best effort -- the agent has already proved itself, and
    a handshake that fails afterwards is not a reason to refuse the connect. A
    cancel is not a failure of the handshake and is not caught here: it ends
    the run, and the gate refuses as for a cancel during the prompt.
    """
    if getattr(cfg, "kind", None) != "acp" or not capabilities_wanted(cfg):
        return
    try:
        await record_capabilities(cfg)
    except Exception as exc:  # noqa: BLE001 - the connect stands on the ping
        logger.warning("subagents: {!r} answered but its capabilities could not be recorded: {}", name, exc)


async def _run_once(
    cfg: Any, name: str, *, refusal: str, after_answer: Callable[[], Awaitable[None]] | None = None
) -> PingResult:
    """The gate's one real prompt, held in `_RUNNING` under the entry's name while it runs.

    The same map a test's run is held in, so `subagents.test_cancel` reaches
    this run the same way -- the machine form's Cancel is that call, on the
    name the entry lands under -- and the roster's `test_running` says the
    agent is being run whichever press started it. One run per name at a
    time, as for a test: a second would be a second real prompt on the agent's
    own quota, and whichever ended first would take the other's entry out of
    the map, leaving that one uncancellable for the rest of its timeout.

    Cancelled, the gate refuses with `cancelled` in its data and the caller
    writes nothing: a run that was stopped proved nothing either way. Only a
    cancel of this run reads that way. A cancel of the call itself -- its
    connection went, and the transport cancels what that connection had in
    flight -- keeps unwinding, so no frame is composed for a socket that is
    gone; the run is cancelled with it, since the call was awaiting it.

    The login shell's capture is inside the task, as it is for a test, so a
    cancel pressed during it ends the wait too. So is the capability record an
    acp row that answered is measured with (`_record_after_the_answer`): that
    is a second launch and handshake, two requests of up to the preset's start window each, and
    outside the task it ran after the name had left `_RUNNING` -- a cancel then
    answered `cancelled: false` and the caller went on to write. Inside it, the
    whole stretch between the press and the write is one run a cancel reaches.
    """
    live = _RUNNING.get(name)
    if live is not None and not live.done():
        detail = f"sub-agent {name!r} is already running (a test, or a connect proving it), {refusal}; wait for it to end, or stop it"
        raise SubagentNotReadyError(detail, data={"name": name, "field": "enabled", "detail": detail})

    answered = False

    async def _run() -> PingResult:
        nonlocal answered
        await _read_the_shell_again(cfg)
        result = await ping_agent(cfg)
        if result.ok:
            answered = True
            if after_answer is None:
                await _record_after_the_answer(cfg, name)
            else:
                await after_answer()
        return result

    task = asyncio.ensure_future(_run())
    _RUNNING[name] = task
    try:
        return await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
        when = "after it answered, while its capabilities were being recorded" if answered else "before it answered"
        detail = f"the run of sub-agent {name!r} was cancelled {when}, {refusal}"
        raise SubagentNotReadyError(
            detail, data={"name": name, "field": "enabled", "detail": detail, "cancelled": True}
        ) from None
    finally:
        # Identity-checked, as for a test: only this call's own entry comes out.
        if _RUNNING.get(name) is task:
            _RUNNING.pop(name, None)


def _read_agents() -> list[dict]:
    """The editable agent list, or the config error the malformed section is.

    A helper because the toggle and the add both read the list twice -- once to
    compose the row they ping, once to write -- and every read owes the same
    error translation.
    """
    try:
        return get_agents(config_path=get_config_path())
    except ValidationError as exc:
        _raise_config_error(exc)


def _resolve_toggle(entries: list[dict], name: Any, enabled: bool) -> tuple[list[dict], bool]:
    """Apply one switch to a freshly read agent list, in memory only.

    Extracted from ``subagents_toggle`` so it can run twice over two
    independently read lists: the enable gate has to ping before the write, and
    a list held across that await would revert whatever else wrote config in the
    meantime. Each pass mutates only the dicts of the list it was handed, so two
    passes cannot contaminate each other.

    Returns the list to write and the flag that was actually resolved, which is
    not always the flag that was asked for.
    """
    # A built-in row may also exist in config (as a field-level override of the
    # seed), and writing the switch onto that row would report success for a
    # change ``merge_builtin_seeds`` then discards -- a seed row's switch is the
    # package's. The one exception is the acp redeclaration, which is a real
    # config row with its own switch.
    from raven.agent.subagent.builtin_agents import is_builtin_agent_name

    if name and is_builtin_agent_name(name):
        target = next((e for e in entries if e.get("name") == name), None)
        if target is None or target.get("kind") != "acp":
            raise ConfigFieldReadonlyError(
                f"sub-agent {name!r} is a built-in agent and cannot be switched off: an unnamed spawn "
                "and a dag node with no sub-agent both dispatch to it",
                data={"field": "enabled", "name": name},
            )
    target = next((e for e in entries if e.get("name") == name), None)
    discovered = _discovered_entry(str(name or ""))
    if target is None and discovered is None:
        raise SubagentNotFoundError(f"no configured sub-agent named {name!r}", data={"name": name})
    # A discovered folder's switch is asymmetric, and deliberately so.
    #
    # Off writes a row, because there is nowhere else for a "no" to live -- one
    # list, one ``enabled`` field, rather than a second switch in the shipped
    # manifest, which is package content and not a user's decision.
    #
    # On *removes* the row instead of writing ``enabled: true``, because for
    # these rows no row is the answer: the folder governs. A stored row saying
    # true would outlive its folder and override a later readiness failure --
    # putting a name that cannot start back on the dispatch roster.
    #
    # Which row may be dropped is asked two ways, because neither holds alone:
    # the marker the off direction writes survives a manifest that has moved on,
    # where a comparison stops recognising the row; and the comparison survives a
    # raven old enough not to know the field, which drops it silently on the next
    # rewrite of this list. A row that is neither marked nor a copy of the folder
    # is somebody's real override -- an ``install.py`` entry, a hand edit -- and
    # is left where it is.
    if discovered is not None and enabled and (target is None or _is_switch_row(target, discovered)):
        entries = [e for e in entries if e.get("name") != name]
    elif target is None:
        # Name, kind and the flag. Not a copy of the folder's entry: a copy is a
        # definition, and a definition of a vendored agent outlives the manifest
        # it was taken from -- which is how the row came back, after a downgrade
        # had dropped its marker, looking like somebody's override of a folder
        # that had moved on. This row declares no launcher because it defines
        # nothing; the folder still defines the agent, and the merge reads only
        # the flag from here.
        entries.append(_switch_row(name, discovered))
    elif enabled and discovered is None and "command" in target and not str(target["command"] or "").strip():
        # Asked to enable a row that names no launcher and no folder: there is
        # nothing to start, so the switch answers what is true rather than
        # writing a yes the roster would have to overrule. This is a switch stub
        # whose marker an older rewrite dropped and whose folder has since gone.
        target["enabled"] = False
        enabled = False
    else:
        target["enabled"] = enabled
    return entries, enabled


async def subagents_toggle(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Set `enabled` on one entry - the flag the roster filter reads.

    Switching a row *on* first sends one real prompt through that row's own
    backend and refuses the enable, in the agent's own words, when nothing
    answers: the roster's entry criterion is that the agent works now, not that
    it is installed. So this spends one call on that agent's own quota and can
    hold the switch for up to the row's own start window plus
    `_ENABLE_PING_TIMEOUT_SECONDS` (`probe._ping_bounds`), then, for an acp
    row, up to two start windows more for the capability record. Exempt: switching
    off, a `builtin` row (this process, with no backend to reach), and
    `force: true`, the operator's override for an agent whose provider is
    briefly down. A refusal writes nothing.
    """
    _reject_transport_override(params)
    name = params.get("name")
    requested = bool(params.get("enabled"))
    entries, enabled = _resolve_toggle(_read_agents(), name, requested)
    # `force is not True`, not a falsy read of a truthy value: it is declared a
    # boolean and is the one documented way past this gate, and `"no"` / `"0"` /
    # `"false"` are all truthy in Python while reading as a refusal to whoever
    # sent them.
    if enabled and params.get("force") is not True:
        await _refuse_unless_it_answers(entries, str(name), refusal="so it was not switched on")
        # Resolve again over a fresh read. The ping is the only await this
        # handler has, and writing the list read before it would revert every
        # other ``subagents.*`` write that landed during it; re-reading here
        # leaves no await between the read and ``set_agents``, which is what
        # made the pre-gate handler's read-modify-write atomic. The row that
        # was pinged is therefore up to one ping-duration stale -- deliberately,
        # because the ping asks whether the agent is healthy, not what the
        # config bytes currently say.
        entries, enabled = _resolve_toggle(_read_agents(), name, requested)
    try:
        set_agents(entries, config_path=get_config_path())
    except (ValueError, ValidationError) as exc:
        _raise_config_error(exc)
    _hot_apply(agent_loop_factory)
    return {"enabled": enabled}


async def subagents_remove(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Delete one entry. Reports `removed: false` for a name that was not there.

    A discovered folder's row that is off leaves its "no" behind as the switch's
    own row: without the row the folder defines the agent again, and dropping
    the flag with it put the agent back on the roster past the enable gate. The
    switch's row is no definition to delete, so removing one removes nothing.
    """
    name = params.get("name", "")
    try:
        entries = get_agents(config_path=get_config_path())
    except ValidationError as exc:
        _raise_config_error(exc)
    stored = next((e for e in entries if e.get("name") == name), None)
    shipped = _discovered_entry(str(name or "")) if stored is not None and not stored.get("enabled", True) else None
    try:
        if shipped is None:
            removed = remove_agent(name, config_path=get_config_path())
        elif _is_switch_row(stored, shipped):
            removed = False
        else:
            set_agents(
                [_switch_row(name, shipped) if e is stored else e for e in entries], config_path=get_config_path()
            )
            removed = True
    except (ValueError, ValidationError) as exc:
        _raise_config_error(exc)
    if removed:
        _hot_apply(agent_loop_factory)
    return {"removed": removed}


# name -> the agent's in-flight run, so `subagents.test_cancel` can reach it:
# a test's (`subagents_test`), or the one real prompt a connect proves the
# entry with (`_run_once`, under the name the entry has or lands under).
# Cancelling the task is what kills the subprocess: `CliAgentBackend` catches
# `asyncio.CancelledError` and killpg's the whole process group
# (`backends/cli_agent.py:170`), and `run_test` catches only `Exception`, so the
# cancellation is not swallowed on the way out.
_RUNNING: dict[str, asyncio.Task] = {}


async def subagents_build(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Report that there is nothing to build. Kept for wire compatibility.

    The fork-era tree had venvs this method's installer could produce; the
    product tree has none. A launcher ships with the wheel, and a missing
    engine installs as a wheel of its own -- an install this server must not
    perform into its own running environment. The row's readiness detail
    already names the wheel, so this answers with that reason rather than
    starting anything; a client that still calls it learns why in `detail`.
    """
    from raven.agent.subagent.vendored_agents import product_folder, product_state

    name = params.get("name", "")
    # `detail` is repeated inside `data` deliberately: the dispatcher fills
    # `data` from `detail` only when a handler passed no `data` of its own, so a
    # call site passing both drops the human-readable half.
    if product_folder(name) is None:
        detail = f"no discovered sub-agent named {name!r}"
        raise SubagentNotFoundError(detail, data={"name": name, "detail": detail})
    verdict = product_state().get(name)
    if verdict is not None and not verdict.ready:
        return {"building": False, "detail": verdict.detail}
    return {"building": False, "detail": f"nothing to build: {name!r} is ready"}


def _find(name: str, source: str) -> Any:
    """The config object a test should run against, by name and source.

    ``get_third_party_subagents`` re-validates the *whole* on-disk section, so a
    malformed entry anywhere in it (written by any client sharing this config,
    not necessarily this feature) would otherwise raise a bare ``ValidationError``
    out of a request to test one unrelated, perfectly healthy row.

    A discovered row lives in neither pool: its folder is the only place it
    exists, and it is already a config object.

    A preset is resolved through the same selector alias an add uses, so a
    client that still lists the former display name reaches it; a configured
    row is matched by its exact name.
    """
    if source == "vendored":
        from raven.agent.subagent.vendored_agents import discover_product_rows

        cfg = next((c for c in discover_product_rows() if getattr(c, "name", None) == name), None)
        if cfg is None:
            raise SubagentNotFoundError(f"no {source} sub-agent named {name!r}", data={"name": name})
        return cfg
    wanted = _preset_key(name) if source == "preset" else name
    try:
        pool = third_party_subagent_presets() if source == "preset" else get_agents(config_path=get_config_path())
    except ValidationError as exc:
        _raise_config_error(exc)
    entry = next(
        (e for e in pool if e.get("name") == name or (source == "preset" and e.get("preset") == wanted)),
        None,
    )
    if entry is None:
        raise SubagentNotFoundError(f"no {source} sub-agent named {name!r}", data={"name": name})
    return _as_configs([entry])[0]


async def subagents_test(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Dispatch the real agent once and report the verdict.

    This spends the agent's own quota, so it is only ever reached by an explicit
    request. Looked up by name against config or the presets - never by running a
    command supplied by the caller.
    """
    _reject_transport_override(params)
    name = params.get("name", "")
    source = params.get("source", "config")
    await _ensure_mirasim_roster()
    # A preset's run is tracked under the name the preset ships under, whichever
    # spelling its selector used (key, current display name or a former one), so a
    # Test, its cancel and the connect proving the same row (`_run_once`) address
    # one entry. A configured or discovered row keeps its exact name. Resolved
    # before the lookup: a connect holds the preset's name from before its write,
    # so a row that does not exist yet is a run already in flight, not a name
    # nobody has.
    preset = _preset_by_key(name) if source == "preset" else None
    run_key = str(preset.get("name") or name) if preset is not None else name

    # A second call for a name already running is refused rather than started: a
    # concurrent `_RUNNING[name] = task` would silently overwrite the first task's
    # entry, so whichever run finished first would pop the *other* run's entry out
    # from under it, leaving that survivor both undispatchable-a-verdict and
    # uncancellable for up to the full test timeout. Refusing keeps one running
    # test per name, which keeps `subagents.test_cancel` able to reach it. The
    # run in flight may be a connect's proof (`_run_once`) rather than a test.
    existing = _RUNNING.get(run_key)
    if existing is not None and not existing.done():
        return {
            "ok": False,
            "detail": f"{run_key!r} is already running (a test, or a connect proving it)",
            "elapsed_ms": 0,
            "reply": None,
            "cancelled": False,
        }

    cfg = _find(name, source)

    async def _test() -> Any:
        # Inside the task, so a cancel reaches the capture too and a second
        # press is refused by the check above for as long as it runs.
        await _read_the_shell_again(cfg)
        return await run_test(cfg, source=source)

    task = asyncio.ensure_future(_test())
    _RUNNING[run_key] = task
    try:
        result = await task
    except asyncio.CancelledError:
        # Cancelled through `subagents.test_cancel`: report it rather than
        # propagating, so the overlay gets a normal result to render. No verdict
        # is recorded - a cancelled run proves nothing either way.
        return {"ok": False, "detail": "test cancelled", "elapsed_ms": 0, "reply": None, "cancelled": True}
    finally:
        # Identity-checked: only remove this call's own entry, so a future
        # change to this map cannot resurrect the same class of bug where one
        # run's cleanup deletes a different run's still-live task.
        if _RUNNING.get(run_key) is task:
            _RUNNING.pop(run_key, None)

    TestStateStore().record(
        cfg,
        source,
        ok=result.ok,
        detail=result.detail,
        tested_at_ms=int(time.time() * 1000),
        remedy=result.remedy,
    )
    # Exactly the case where `_test_acp` wrote a capability snapshot. What an acp
    # test changes is measured capability, which lives in that store -- and the
    # roster reads `stateful` off a snapshot taken the last time `apply` ran, so
    # leaving the table alone strands the agent on the old measurement:
    # `subagents.list` re-reads the store and reports the new one, while
    # `create_instance` reads the table and refuses the very agent the picker just
    # offered. Same door a build takes after a filesystem change, for the same
    # reason -- a write to durable truth the table has not been re-derived from.
    if result.kind == "acp" and source != "preset":
        try:
            _hot_apply(agent_loop_factory)
        except Exception as exc:  # noqa: BLE001 - the measurement is already recorded
            # The snapshot is on disk, so the verdict the caller asked for is real
            # whatever the table does with it, and the next hot-apply picks it up.
            # Raising would show a successful measurement as a failed test -- and
            # the door re-reads a config file any other client may be writing.
            logger.warning("subagent tested but the agent table was not re-composed: {}", exc)
    return {
        "ok": result.ok,
        "detail": result.detail,
        "elapsed_ms": result.elapsed_ms,
        "reply": result.reply,
        "cancelled": False,
    }


async def subagents_test_cancel(params: dict) -> dict:
    """Cancel the named agent's in-flight run. Only the asyncio task is cancelled here.

    The run is a test's, or the proof prompt a connect sends together with the
    capability record an acp row is measured with once it answers (`_run_once`):
    that connect -- `subagents.add`, `subagents.toggle`, `subagents.update` --
    then refuses with `cancelled` in its data and writes nothing, where a test
    answers `cancelled: true`. What the cancel reaps belongs to the measurement
    it interrupts: a cli run unwinds into the backend, which kills the agent's
    process group; an acp run unwinds into the closes its handshake and its
    ping each hold, and each of those ends the child it launched, on this
    computer or through the machine's node. Neither leaves a process behind.
    The tracked name is the one the Test started under, so a cancel never waits
    on a roster refresh to answer.
    """
    name = params.get("name", "")
    task = _RUNNING.get(name)
    if task is None or task.done():
        # The same key derivation the Test uses (`_preset_by_key`): a preset's run
        # is tracked under the name it ships under, so a cancel spelling the key or
        # a former display name reaches the run a Test started under the current
        # one. The exact name is read first, so a configured row of that name is
        # not shadowed by a preset's run.
        preset = _preset_by_key(name)
        if preset is not None:
            task = _RUNNING.get(str(preset.get("name") or name))
    if task is None or task.done():
        return {"cancelled": False}
    task.cancel()
    return {"cancelled": True}


_MENU_TASKS: dict[tuple[str, str], asyncio.Task[Any]] = {}
"""The menu reads in flight, by (source, agent name), so concurrent asks share one handshake.

The source is part of the key because a config row and a preset may share a
name; one is not the other's stored menu, and a task started for one must not
answer the other."""

_MENU_READ_AT: dict[tuple[str, str], tuple[float, bool, str]] = {}
"""``time.monotonic()``, ``ok`` and ``detail`` of each (source, agent) menu's last read.

Recorded however the read ended, because the failure is what an automatic ask
next has to be told: a failed read keeps the previous menu in the store, and a
picker opening again inside the cooldown is answered from here. Stamped on
failure as well as on success, since launching an agent that has just failed to
start, once per open, is what the cooldown is there to stop -- so the entry has
to carry the outcome too, or suppressing the launch would report the recorded
menu as a fresh read."""

_MENU_REFRESH_COOLDOWN_S = 5.0
"""How long an automatic ask trusts the last read, answered or failed.

A picker opened, closed and opened again is one reader looking at one menu; it
should not launch the agent a second time -- and an agent that just failed to
start should not be launched again inside the same window either. Its answer is
the outcome recorded with the stamp. A manual refresh (`force`) always reads,
because that press means the menu itself moved."""

_MENU_REFRESH_TIMEOUT_S = 60.0
"""How long a menu read may take before the caller is told it did not answer.

Under the Mira presets' own 150 s start budget and over the adapter's 30 s
catalog read, so a slow host still answers where an agent that hung is reported."""


def _wire_choices(choices: Any) -> list[dict[str, str]]:
    """Model choices in the shape ``subagents.list`` sends them."""
    return [{"value": c.value, "name": c.name, "group": c.group} for c in choices or ()]


def _wire_efforts(choices: Any) -> list[dict[str, str]]:
    """Effort choices in the shape ``subagents.list`` sends them."""
    return [{"value": c.value, "name": c.name} for c in choices or ()]


def _recorded_menu(cfg: Any) -> dict[str, Any]:
    """The menu the capability store holds for ``cfg``, in ``subagents.list``'s shape."""
    meta = agent_meta(cfg, snapshot=acp_snapshot_for(cfg))
    return {
        "models": _wire_choices(meta.model_choices),
        "effort_choices": _wire_efforts(getattr(meta, "effort_choices", ())),
    }


def _menu_measured(cfg: Any, snapshot: Any) -> bool:
    """A confirmed bound model can offer effort without an ACP model picker."""
    return bool(
        getattr(snapshot, "usable", False)
        and (
            getattr(snapshot, "model_menu_measured", False)
            or (getattr(cfg, "raven_model", None) is not None and getattr(snapshot, "effort_measured", False))
        )
    )


_READ_BOOKKEEPING = ("measuredAtMs", "elapsedMs", "status", "detail")


def _read_left_the_capabilities_alone(previous: Any, stored: Any) -> bool:
    """Did this read change a capability the composed table derives?

    ``previous`` is the row the store held before the read and ``stored`` the one
    it holds after.

    Compared on the stored row without the read's own bookkeeping -- when it was
    taken, how long it took, and what it said about the attempt -- because every
    other field is what ``_row_for`` builds a row's caps and injectability from.
    A failed read keeps the previous capabilities and rewrites only that
    bookkeeping (``_test_record``), so it belongs here too: recomposing for it
    would replace every backend to show what the table already showed.

    A measurement that cannot produce a stored row (a test double, a shape this
    function does not know) is never called unchanged, so a read is never left
    unsynced on the strength of a shape that is not the real one.
    """
    if previous is None or stored is None:
        return False
    stored_before = getattr(previous, "to_row", None)
    stored_after = getattr(stored, "to_row", None)
    if not callable(stored_before) or not callable(stored_after):
        return False
    left, right = stored_before(), stored_after()
    for key in _READ_BOOKKEEPING:
        left.pop(key, None)
        right.pop(key, None)
    return left == right


async def _read_menu_and_sync(
    key: tuple[str, str], cfg: Any, source: str, agent_loop_factory: "AgentLoopFactory | None"
) -> Any:
    """One menu read, and the table sync that belongs with it.

    The body of the shared task rather than of a waiter: the read is shielded, so
    it completes after every asker has timed out or disconnected, and the store
    still gets the menu it measured. The table has to be recomposed here too, or
    `subagents.list` (which reads the store) and the composed table answer
    different menus until the next apply.

    Recomposed only when the read changed a capability: the picker asks for this
    read every time it opens, and an apply replaces every backend instance. When
    the handshake reports what the row already held there is nothing for the
    table to pick up. The comparison is against the row the store now holds, not
    the handshake's own answer: a failed handshake answers with no capabilities
    at all while the store keeps the previous ones, and read off the answer every
    failure looked like news.

    Stamped for the cooldown however the read ended, with how it ended. A failed
    read leaves the recorded menu standing, and that is what a picker opening
    moments later takes; launching an agent that just failed to start on every
    open is what the cooldown is there to stop, and the outcome recorded with
    the stamp is what the suppressed ask answers with. A press of the refresh
    control still reads.
    """
    previous = acp_snapshot_for(cfg)
    snapshot = await record_capabilities(cfg)
    measured = _menu_measured(cfg, snapshot)
    # Stamped for the cooldown however the read ended, with the outcome: a
    # failed read leaves the recorded menu standing, and that is what a picker
    # opening moments later takes -- told how this read went, so it repeats the
    # reason instead of presenting the old menu as a fresh one. A press of the
    # refresh control still reads.
    _MENU_READ_AT[key] = (time.monotonic(), measured, str(getattr(snapshot, "detail", "") or ""))
    if source != "preset" and not _read_left_the_capabilities_alone(previous, acp_snapshot_for(cfg)):
        # The roster reads `stateful` and the menu from the table built the last
        # time `apply` ran, so a snapshot written now has to reach the table or
        # `subagents.list` and the instance picker answer different menus.
        try:
            _hot_apply(agent_loop_factory)
        except Exception as exc:  # noqa: BLE001 - the measurement is already recorded
            logger.warning("subagent menu refreshed but the agent table was not re-composed: {}", exc)
    return snapshot


async def subagents_refresh_models(params: dict, *, agent_loop_factory: "AgentLoopFactory | None" = None) -> dict:
    """Read an acp agent's model menu from its handshake again, spending no prompt.

    An acp row's menu is a capability snapshot: a launch-config change invalidates
    it, and a Test or a session response re-learns it. But the agent's own menu can
    move while its launch stays identical -- Mira adds the user's provider
    profiles to the catalog it answers with -- and then nothing marks the snapshot
    stale. The picker goes on drawing yesterday's menu until someone runs a whole
    Test, which spends a prompt, or starts a turn through the agent.

    This is that read without the prompt: ``initialize`` plus ``session/new``, the
    free handshake :func:`record_capabilities` records. A session is opened in a
    throwaway directory and never prompted, so it costs no tokens.

    ``force`` separates the two callers. A reader pressing refresh means the menu
    moved since the last read, so it always launches. A picker opening on its own
    does not: a read moments ago is taken as current rather than launching the
    agent again -- and answered as it ended, so a failed one still says why.
    Concurrent asks for one agent share one handshake either way, and
    the sync to the composed table is part of that shared read -- a read that
    outlives its last asker still leaves the store and the table agreeing. A read
    that reports the capabilities the row already held does not recompose at all:
    the rebuild replaces every backend instance, and there is nothing new to show.

    A read that fails keeps the recorded menu in place (``record_capabilities``
    hands a failed measurement to ``_test_record``, which retains the previous
    capabilities) and answers it with ``ok: false``, so the picker can show the old
    list with the reason beside it instead of emptying.

    Unlike a Test or a Connect, this does not take the login shell's environment
    again. Those presses follow a fix made in a terminal; this one reads a menu,
    and the press that follows a fix is still Check again or Test.

    Only an acp row has a menu to read. Every other kind is refused rather than
    answered with an empty one, which would read as an agent that offers nothing.
    """
    _reject_transport_override(params)
    name = params.get("name", "")
    source = params.get("source", "config")
    force = bool(params.get("force", False))
    await _ensure_mirasim_roster()
    cfg = _find(name, source)
    # Tracked under the name the preset ships under, so two spellings of the
    # same selector share one read and one cooldown.
    name = str(getattr(cfg, "name", "") or name)
    if getattr(cfg, "kind", None) != "acp":
        raise ConfigFieldReadonlyError(
            f"sub-agent {name!r} has no model menu to re-read: only an acp agent advertises one",
            data={"field": "model", "name": name},
        )

    gateway_only = params.get("gateway_only") is True
    machine = _clean_name(params.get("machine"), field="machine")
    if machine and (not gateway_only or source != "preset"):
        raise ConfigValidationError("Only a gateway preset draft accepts a device.", data={"field": "machine"})
    if gateway_only or getattr(cfg, "raven_model_transport", None) == "gateway":
        from raven.agent.subagent.backends.gateway_host import refresh_gateway_menu
        from raven.config.loader import load_config

        if cfg.preset != "opencode":
            raise ConfigValidationError("This Agent does not support the gateway.", data={"field": "name"})
        draft = cfg
        if machine:
            entry = cfg.model_dump(by_alias=True)
            _refuse_unless_it_can_run_there(entry, machine)
            draft = _as_configs([{**entry, "machine": machine, "name": f"{cfg.preset}@{machine}"}])[0]
        menu = await refresh_gateway_menu(draft, load_config(get_config_path()))
        if _find(name, source) != cfg:
            return {"ok": False, "detail": "The Agent changed. Refresh again.", "models": [], "gateway_choices": []}
        return {
            "ok": bool(menu.get("gateway_choices")),
            "detail": menu.get("gateway_unavailable", ""),
            **({"models": []} if machine else _recorded_menu(cfg)),
            **menu,
        }

    if getattr(cfg, "raven_model", None) is not None:
        before = acp_snapshot_for(cfg)
        menu = await asyncio.to_thread(_raven_model_menu, cfg)
        current = _find(name, source)
        if current != cfg or acp_snapshot_for(cfg) != before:
            return {
                "ok": False,
                "detail": "The Agent configuration or capabilities changed during this read; refresh again.",
                **_recorded_menu(current),
            }
        if menu.get("raven_model_unavailable"):
            return {
                "ok": False,
                "detail": menu["raven_model_unavailable"],
                **_recorded_menu(cfg),
                "raven_model_choices": menu.get("raven_model_choices", []),
            }

    key = (source, name)
    if getattr(cfg, "raven_model", None) is not None:
        from raven.acp_client.capabilities import snapshot_fingerprint

        key = (source, name + ":" + snapshot_fingerprint(cfg))
    task = _MENU_TASKS.get(key)
    if task is None or task.done():
        last = _MENU_READ_AT.get(key)
        if not force and last is not None and time.monotonic() - last[0] < _MENU_REFRESH_COOLDOWN_S:
            # The read this stands in for, told as it ended: a failed one leaves
            # the recorded menu in the store, and answering `ok` would draw that
            # menu as current and drop the reason the picker was showing.
            return {"ok": last[1], "detail": last[2], **_recorded_menu(cfg)}
        task = asyncio.ensure_future(_read_menu_and_sync(key, cfg, source, agent_loop_factory))
        _MENU_TASKS[key] = task
        task.add_done_callback(lambda done, key=key: _forget_menu_task(key, done))

    try:
        # Shielded: the read is shared, so one asker's budget running out, or its
        # connection closing, must not cancel it under every asker joined to it.
        snapshot = await asyncio.wait_for(asyncio.shield(task), timeout=_MENU_REFRESH_TIMEOUT_S)
    except TimeoutError:
        return {
            "ok": False,
            "detail": f"the agent did not report its menu within {_MENU_REFRESH_TIMEOUT_S:.0f}s",
            **_recorded_menu(cfg),
        }
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - one failed read must not end the connection
        logger.warning("subagents: {!r} menu could not be read: {}", name, exc)
        return {"ok": False, "detail": str(exc) or type(exc).__name__, **_recorded_menu(cfg)}

    measured = _menu_measured(cfg, snapshot)
    # The measured menu is the one just recorded; the store read is only for the
    # paths where a failed read keeps the previous one in place. The effort menu
    # is sent too: for a model-specific option it moves with the model, and the
    # picker that asked for this read is still open on the old rungs.
    recorded = _recorded_menu(cfg)
    if measured:
        # Read the two menus off the snapshot the read just returned rather than
        # through `agent_meta`, which also derives policy a refresh must not
        # re-evaluate (and which test doubles for the handshake do not carry);
        # `acp_menus` is the derivation `agent_meta` itself uses.
        menus = acp_menus(snapshot)
        models = _wire_choices(menus.models)
        effort_choices = _wire_efforts(menus.efforts)
    else:
        models = recorded["models"]
        effort_choices = recorded["effort_choices"]
    return {
        "ok": measured,
        "detail": getattr(snapshot, "detail", "") or "",
        "raven_model_choices": (await asyncio.to_thread(_raven_model_menu, cfg)).get("raven_model_choices", []),
        "models": models,
        "effort_choices": effort_choices,
    }


def _forget_menu_task(key: tuple[str, str], done: asyncio.Task[Any]) -> None:
    """Drop a finished read from the in-flight table, only while it is still this one."""
    if _MENU_TASKS.get(key) is done:
        _MENU_TASKS.pop(key, None)
    if not done.cancelled():
        # A read that outlived its last asker has no one to raise into; marking
        # the exception retrieved keeps the loop from logging it as unhandled.
        done.exception()


async def subagents_presets(params: dict) -> dict:
    """The presets an entry can be made from on a registered machine, and where each already is.

    What the machines tab's "connect an agent on this machine" form chooses
    from. Unlike ``subagents.list``, a preset is listed here whether or not an
    entry already holds it: an entry is one preset on one machine, so a preset
    connected on this computer is still to be had on each machine, under
    the add's default ``<preset>@<machine id>`` -- the roster withholds it only because two
    rows of one NAME would be unusable there. Only the kinds a machine's node
    starts are listed (acp, cli): a built-in agent is this process's own loop,
    a Mira shim runs on this host's interpreter, and an openai endpoint
    takes a key this form does not. The page greys a preset the machine
    already has connected (``on_machines``), offers one it has switched off
    back under its entry's name (``off_on_machines``), and says when this
    computer has it too (``connected_here``), so the add's own refusals are
    not the first word.
    """
    await _ensure_mirasim_roster()
    configured = _as_configs(_read_agents())
    presets: list[dict[str, Any]] = []
    for preset in third_party_subagent_presets():
        key = str(preset.get("preset") or "")
        kind = preset.get("kind")
        if kind not in ("acp", "cli") or is_bundled_shim_preset_name(key):
            continue
        name = str(preset.get("name") or key)
        # The roster's own predicate, so a row saved under a former display name is
        # reported as holding the preset here too, and the add -- local or on a
        # machine -- refuses the same row.
        holders = [c for c in configured if _holds_preset(c, key)]
        # (machine, switched on, entry name) per holder: a machine's entry that
        # is switched off still holds the machine for the add's duplicate rule,
        # so the form has to see it -- as something to switch back on, by name
        # -- rather than count it nowhere.
        wheres = [
            (
                (getattr(c, "machine", None) or "").strip(),
                bool(getattr(c, "enabled", True)),
                str(getattr(c, "name", "")),
            )
            for c in holders
        ]
        presets.append(
            {
                "preset": key,
                "name": name,
                "kind": kind,
                "description": str(preset.get("description") or ""),
                "gateway_menu": key == "opencode" and kind == "acp",
                "connected_here": any(not where for where, _on, _name in wheres),
                "on_machines": sorted({where for where, on, _name in wheres if where and on}),
                "off_on_machines": sorted(
                    ({"machine": where, "name": held} for where, on, held in wheres if where and not on),
                    key=lambda entry: (entry["machine"], entry["name"]),
                ),
            }
        )
    return {"presets": presets}


def register_subagents_methods(
    dispatcher: "Dispatcher",
    *,
    agent_loop_factory: "AgentLoopFactory | None" = None,
) -> None:
    """Register the ``subagents.*`` methods on a dispatcher instance."""
    dispatcher.register("subagents.list", subagents_list)
    dispatcher.register("subagents.install", subagents_install)
    dispatcher.register("subagents.probe", subagents_probe)
    dispatcher.register("subagents.presets", subagents_presets)

    async def _add(params: dict) -> dict:
        return await subagents_add(params, agent_loop_factory=agent_loop_factory)

    async def _update(params: dict) -> dict:
        return await subagents_update(params, agent_loop_factory=agent_loop_factory)

    async def _toggle(params: dict) -> dict:
        return await subagents_toggle(params, agent_loop_factory=agent_loop_factory)

    async def _remove(params: dict) -> dict:
        return await subagents_remove(params, agent_loop_factory=agent_loop_factory)

    async def _build(params: dict) -> dict:
        # Still wrapped like the writes above so the signature stays uniform;
        # nothing is buildable in the product tree, and the handler says so.
        return await subagents_build(params, agent_loop_factory=agent_loop_factory)

    async def _test(params: dict) -> dict:
        # Wrapped like the writes above: an acp test measures capabilities, and
        # the table has to be re-derived from the snapshot it just recorded.
        return await subagents_test(params, agent_loop_factory=agent_loop_factory)

    dispatcher.register("subagents.add", _add)
    dispatcher.register("subagents.update", _update)
    dispatcher.register("subagents.toggle", _toggle)
    dispatcher.register("subagents.remove", _remove)
    dispatcher.register("subagents.build", _build)
    dispatcher.register("subagents.test", _test)
    dispatcher.register("subagents.test_cancel", subagents_test_cancel)

    async def _refresh_models(params: dict) -> dict:
        # Wrapped like the test: the handshake it records feeds the same table.
        return await subagents_refresh_models(params, agent_loop_factory=agent_loop_factory)

    dispatcher.register("subagents.refresh_models", _refresh_models)


__all__ = [
    "subagents_list",
    "subagents_install",
    "subagents_probe",
    "subagents_add",
    "subagents_update",
    "subagents_toggle",
    "subagents_remove",
    "subagents_build",
    "subagents_test",
    "subagents_test_cancel",
    "subagents_refresh_models",
    "register_subagents_methods",
]
