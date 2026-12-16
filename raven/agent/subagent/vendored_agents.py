"""Agent rows discovered from the ``agents/`` product tree.

Raven ships agent products under ``agents/`` -- one folder per product, each a
launcher (``run.py``) that renders the product's config and serves it on the
installed raven, plus a ``subagent.json`` manifest describing how to invoke
it. This module turns that tree into table rows so a raven that *has* the tree
offers them without anyone registering them by hand.

Discovery, deliberately, rather than a hard-coded list: adding a product is
then adding a folder, which is the same reason the onboarding wizard's
discovery scans instead of naming them. And discovery only -- nothing here
writes config. A row is materialized from the manifest on every start, so a
folder whose manifest changes (a new command template after an upgrade) is
picked up without a stored copy of the old one to contradict it.

Every ordinary install has the tree: a wheel carries it at ``raven/agents``,
and :func:`_install_packaged_tree` copies it out to the raven home on first
use, which is why the packaged branch of :func:`agents_root` is live rather
than vestigial. Where it is absent -- a wheel built from an sdist, which has
neither the tree nor a ``.git`` to enumerate it from -- there is nothing to
discover and the table is exactly what it was before this module existed. That
is the intended degradation, not a gap.

**Readiness decides ``enabled``, not whether the row exists.** A folder whose
launcher file is gone, or whose declared engine wheel is not importable,
cannot start: "Registering an agent that cannot start puts a name in the
roster the dispatching model will pick and then fail on." Dropping the row
entirely would hide the folder from the operations view too, where "present
but not set up" is exactly what a user needs to see. So it is listed and
disabled, with the reason on the row. A missing credential is deliberately
*not* a readiness reason any more: the launchers inherit the host's provider
block when the folder holds no key of its own, and a launcher that finds
nothing anywhere refuses loudly at dispatch -- a discovery-time credential
verdict would be a second reader of that fact, free to disagree with the one
that rules.

This module owns the two facts about where the tree is and what state a
folder is in; the onboarding wizard imports them rather than keeping its own
answers. Two readers that disagree about whether a folder is ready would offer
to set up one this refuses to advertise.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any, NamedTuple

from loguru import logger

from raven.config.agent_names import is_builtin_agent_name
from raven.utils.commands import command_tokens, resolve_subagent_command

if TYPE_CHECKING:
    from raven.config.schema import ThirdPartyAcpSubagentConfig, ThirdPartyCliSubagentConfig

__all__ = [
    "agents_root",
    "api_key_var",
    "discover_product_rows",
    "env_prefix",
    "host_can_lend_a_key",
    "merge_product_seeds",
    "product_folder",
    "product_image_key",
    "product_image_pin",
    "product_llm_key",
    "product_secret",
    "product_state",
    "Readiness",
    "ProductLaunch",
    "resolve_product_launch",
]

_PLACEHOLDER_FIELDS = ("command", "resumeCommand", "cwd")
"""The manifest fields carrying ``{SUBAGENT_DIR}`` / ``{PYTHON}``. Exactly the
set each product's own ``install.py`` substitutes, and a field resolved here
but not there would mean a hand-registered row and a discovered one
disagreeing. ``resumeCommand`` is on the list because discovery still accepts
``kind: "cli"`` manifests, and the cli backend executes that field as a
command line exactly the way it executes ``command`` -- left as a template, a
stateful cli product would resume on a literal ``{PYTHON}``. ``cwd`` is on
the list for the acp manifests: an acp entry with no ``cwd`` falls back to
the calling task's workspace, which is part of the pool's launch key -- so
every new workspace would relaunch the server and kill the sessions the old
one was serving."""

_VERSION_STAMP = ".raven-version"
"""The file :func:`_install_packaged_tree` leaves beside the folders it copied
out. Its presence is what makes a home tree count as installed even after every
product folder in it has been removed -- see :func:`_holds_products`."""

_ENGINE_FIELD = "engine"
"""The manifest key declaring the product's engine wheel, as
``{"package": "<import name>", "wheel": "<distribution name>"}``. Declared in
the manifest rather than derived here: the launcher already names its engine
(``ENGINE_PACKAGE`` in its ``run.py``), and a mapping kept in this module
would be a hard-coded product list -- the thing discovery exists to avoid.
The config schema ignores the key, so a stored row never carries a stale copy
of it; the manifest is read fresh on every scan."""


def agents_root() -> Path | None:
    """Where the ``agents/`` product tree is, or ``None`` when this install has none.

    Three places, checked in that order:

    - **under the raven home** (``$RAVEN_HOME`` or ``~/.raven/agents``) -- an
      installed tree. First because it is the only writable one that survives
      an upgrade: a product's ``.env`` credential lives inside its folder, so a
      tree under site-packages loses every key when the wheel is replaced;
    - **beside the package** -- an editable install or a plain checkout leaves
      ``raven/__init__.py`` inside the clone, so the tree is two levels up;
    - **inside the package** -- a wheel carries the tree at ``raven/agents``,
      the same way ``bridge`` is packaged.

    The home copy counts only once raven or a person has put something in it:
    the version stamp the copy-out leaves, or a product manifest. A bare,
    unstamped directory -- an aborted scaffold, a stray ``mkdir`` -- is not a
    tree, and taking it for one shadows the checkout beside the package with a
    place that discovers nothing: every product silently gone from the roster,
    with no error anywhere to say why.

    An install with none of the three has nothing to discover, and that is the
    whole gate: no flag, no setting, and a table byte-identical to what it was
    before discovery existed.
    """
    import raven
    from raven.home import raven_home

    package = Path(raven.__file__).resolve().parent
    installed, packaged = raven_home() / "agents", package / "agents"
    if packaged.is_dir():
        _install_packaged_tree(packaged, installed)
    if installed.is_dir() and _holds_products(installed):
        return installed
    for candidate in (package.parent / "agents", packaged):
        if candidate.is_dir():
            return candidate
    return None


def _holds_products(tree: Path) -> bool:
    """Whether ``tree`` is a populated installed tree rather than a bare directory.

    The stamp is checked as well as the manifests so that a user who removed
    every product under one raven version keeps that decision: the stamp is
    what :func:`_install_packaged_tree` keys its "stays deleted" rule on, and a
    fall-through here would bring the products back through the checkout.

    The manifests are the ones the scanner will read, through the same
    enumerator, so a tree this calls populated is one discovery finds products
    in -- a hidden staging directory counts for neither.
    """
    return (tree / _VERSION_STAMP).is_file() or bool(_product_manifests(tree))


def _product_manifests(root: Path) -> list[Path]:
    """Every ``<folder>/subagent.json`` under ``root`` that names a product, sorted.

    pathlib's glob matches dot-directories, and a hidden folder here is never
    a legitimate agent (every real folder name starts with a letter) -- it is
    crash residue, most likely a scaffold staging directory
    (``.<name>.partial-*``) a SIGKILL orphaned mid-write. Advertising one puts
    an invisible-to-ls row on the roster, and counting one as a product makes
    :func:`agents_root` choose a tree the scanner then finds empty.
    """
    return [manifest for manifest in sorted(root.glob("*/subagent.json")) if not manifest.parent.name.startswith(".")]


def _install_packaged_tree(packaged: Path, installed: Path) -> None:
    """Copy a wheel's own tree out to the raven home, once per raven version.

    The reason this exists at all: a product's ``.env`` credential is written
    into its own folder, and a wheel install is replaced wholesale on every
    upgrade -- so a tree left under site-packages loses every key each time,
    and the agents fall back to inheriting the host's LLM until someone types
    the keys again. Copied out once, the folders sit in a directory no upgrade
    touches.

    Version-stamped rather than content-compared, and the stamp is what makes
    deleting a folder work: within one raven version this is a no-op, so a
    folder the user removed stays removed. An upgrade restores what the new
    release ships, which is the one case where "the release decides" is the
    right answer.

    An existing folder is refreshed in place with its ``.env`` left alone --
    the packaged tree never carries one (the build enumerates git-tracked
    files and refuses secrets), so the copy has nothing to overwrite it with.
    Failure is logged, never raised: not having the products is a smaller
    problem than not starting.
    """
    import shutil

    from raven import __version__

    stamp = installed / _VERSION_STAMP
    try:
        if stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == __version__:
            return
        for folder in sorted(packaged.iterdir()):
            if not (folder / "subagent.json").is_file():
                continue
            shutil.copytree(
                folder,
                installed / folder.name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                dirs_exist_ok=True,
            )
        # After the folders, not before: nothing here may create `installed`
        # ahead of a copy that might fail. An existing directory is what makes
        # `agents_root` choose it, so creating it first turns a failed copy
        # from "degrade to the packaged tree" into "an empty tree and no
        # agents at all".
        installed.mkdir(parents=True, exist_ok=True)
        stamp.write_text(__version__, encoding="utf-8")
        logger.info("Installed the packaged agent products into {}", installed)
    except Exception as exc:  # noqa: BLE001 - the products are optional, starting is not
        logger.warning("Could not install the packaged agent products into {}: {}", installed, exc)


_IMAGE_GATEWAY = "openrouter.ai"
"""The one gateway a picture generator speaks. Spelled here as well as in each
product launcher because the gate deciding whether a lane can draw and the
launcher that gives it the key must not disagree about the address."""


def env_prefix(folder_name: str) -> str:
    """``DESIGN`` for ``raven-design``: the folder name without its ``raven-``
    prefix, upper-cased. The stem every one of a product's own settings is
    spelled with in its ``.env``."""
    stem = folder_name[len("raven-") :] if folder_name.startswith("raven-") else folder_name
    return stem.upper().replace("-", "_")


def api_key_var(folder_name: str) -> str:
    """``DESIGN_API_KEY`` for ``raven-design``. Mirrors the ``REQUIRED_SECRETS``
    name each product's launcher reads from its ``.env``."""
    return env_prefix(folder_name) + "_API_KEY"


def product_secret(row_name: str, suffix: str, root: Path | None = None) -> str:
    """One of a product's own settings, read the way its launcher reads it.

    ``product_secret("Raven-PPT", "IMAGE_API_KEY")`` is the ``PPT_IMAGE_API_KEY``
    that ``agents/raven-ppt/run.py`` resolves through ``env_value`` -- the
    process environment first, then the folder's ``.env``.

    Here so a caller asking *whether a routed lane is equipped* reads the same
    file the lane will be configured from. The host's own credentials answer
    for the host loop, and a product is free to be equipped by its folder alone
    (or to be equipped differently: a key for a vendor the host never selected).

    ``""`` for a name that is not a discovered product, and for a setting the
    folder does not carry -- which is the caller's cue to fall back to whatever
    the launcher would inherit from the host.
    """
    folder = product_folder(row_name, root)
    return "" if folder is None else _folder_setting(folder, suffix)


def _folder_setting(folder: Path, suffix: str) -> str:
    """One setting off an already-located folder, for callers reading several."""
    from raven.config.product_render import env_value

    return (env_value(f"{env_prefix(folder.name)}_{suffix}", env_file=folder / ".env") or "").strip()


def product_llm_key(row_name: str, root: Path | None = None) -> str:
    """The chat credential one product's folder supplies on its own, or ``""``.

    ``<PREFIX>_API_KEY``, read the way the launcher reads it -- the process
    environment first, then the folder's ``.env`` -- because this answers a
    question about what the launcher will do: each product branches on exactly
    this value, taking its own provider and model when it is set and inheriting
    the host's whole LLM block when it is not (``raven.config.product_render``'s
    ``inherit_llm``). ``api_key_var`` is the mirror of the ``REQUIRED_SECRETS``
    name they read it under.

    ``""`` means the product follows the host, which is the common case and the
    one every shipped folder ships in.

    This reads a convention rather than the branch itself, so the two are held
    equal by a contract test over the shipped tree
    (``tests/test_subagent_vendored_agents.py``): a folder offering
    ``<PREFIX>_API_KEY`` in its ``.env.example`` must be one whose launcher
    branches on it, and a launcher that branches must offer it. A product that
    starts taking its own key, or stops, therefore fails that test in its own
    folder rather than quietly disagreeing with this.
    """
    folder = product_folder(row_name, root)
    return "" if folder is None else _folder_setting(folder, "API_KEY")


def product_image_key(row_name: str, root: Path | None = None) -> str:
    """The picture-generation key one product's folder supplies on its own.

    The folder-side half of what ``configure_image_generation`` renders in a
    product launcher, in that function's own precedence: an explicit
    ``<PREFIX>_IMAGE_API_KEY``, else the key that pays for the words, which
    pays for the pictures too -- but only towards OpenRouter, the one gateway
    the generator speaks. Lending a chat credential to an address its owner
    never nominated for pictures is the one thing that backfill must not do,
    so the endpoint is read on both sides: the product's own image base pin,
    and the gateway its provider blocks actually address. A folder pinning its
    pictures to another provider (:func:`product_image_pin`) lends nothing either.

    ``""`` is "only the host can supply one", which is a different answer from
    "cannot draw": the launcher inherits the host's image section where the
    folder is silent, and putting the two together is the caller's job.
    """
    folder = product_folder(row_name, root)
    if folder is None:
        return ""
    if explicit := _folder_setting(folder, "IMAGE_API_KEY"):
        return explicit
    from raven.providers.registry import canonical_provider_name

    pinned_provider = _folder_setting(folder, "IMAGE_PROVIDER")
    if pinned_provider and canonical_provider_name(pinned_provider) != "openrouter":
        return ""
    # The inherit branch has no key of its own to lend: a folder naming none
    # takes the host's, and the host's image section is the caller's other half.
    key = _folder_setting(folder, "API_KEY")
    if not key:
        return ""
    pinned = _folder_setting(folder, "IMAGE_API_BASE")
    if pinned:
        return key if _IMAGE_GATEWAY in pinned else ""
    base = _folder_setting(folder, "API_BASE")
    if base:
        return key if _IMAGE_GATEWAY in base else ""
    return key if _folder_addresses_openrouter(folder) else ""


def product_image_pin(row_name: str, root: Path | None = None) -> tuple[str, str]:
    """The provider and model one agent's folder pins its pictures to, each ``""`` when unset.

    ``<PREFIX>_IMAGE_PROVIDER`` and ``<PREFIX>_IMAGE_MODEL``, read the way the
    launcher reads them. A provider named here moves the pictures off the host's
    image role, so the gate asking whether the lane can draw has to ask about
    that provider instead.
    """
    folder = product_folder(row_name, root)
    if folder is None:
        return "", ""
    return _folder_setting(folder, "IMAGE_PROVIDER"), _folder_setting(folder, "IMAGE_MODEL")


def _product_config(folder: Path) -> dict | None:
    """A product folder's declared ``config.json``, or ``None`` when it does not read."""
    try:
        declared = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return declared if isinstance(declared, dict) else None


def _declared_image_search(declared: dict) -> dict | None:
    """The ``imageSearch`` object a declared config carries, from any plugin slice.

    The engine parses the same keys off its own slice (``EngineConfig``:
    ``provider`` defaults to ``"host"``, ``apiKey`` is Serper's override), so
    this is the host-side reader of that one declaration.
    """
    plugins = declared.get("plugins")
    slices = plugins.get("config") if isinstance(plugins, dict) else None
    for section in slices.values() if isinstance(slices, dict) else ():
        if isinstance(section, dict):
            image_search = section.get("imageSearch")
            if isinstance(image_search, dict):
                return image_search
    return None


def product_picture_slice(row_name: str, root: Path | None = None) -> dict | None:
    """The picture-search declaration a product's folder carries, or ``None``.

    ``plugins.config.<slice>.imageSearch``, read off the folder's own
    ``config.json`` rather than through ``raven_ppt``: the host cannot depend on
    the optional distribution, and these are the keys the engine's config
    parses.
    """
    folder = product_folder(row_name, root)
    if folder is None:
        return None
    declared = _product_config(folder)
    return None if declared is None else _declared_image_search(declared)


def product_picture_vendor(row_name: str, root: Path | None = None) -> str:
    """The web vendor a product's own picture search speaks, or the host's rule.

    Three answers. ``""``: the product keeps the host ``image_search`` tool, so it
    follows the host's vendor rule. ``"host"``: the product has its own picture
    tool, and that tool rides the lane's rendered search selection -- the deck
    engine's declaration -- which also narrows it to the vendors whose hits
    carry dimensions and a source page. A vendor name: the product's own plugin
    is pinned to that vendor.

    The declaration is ``imageSearch`` in any ``plugins.config`` slice, read
    through :func:`raven.agent.tools.web.ppt_image_search_provider` -- the same
    parser the engine's config uses: ``provider`` absent or ``"host"`` means
    the host rule, any other name is a pin, and a value the engine refuses
    (a non-string, an unknown name, an explicit ``""``) raises ``ValueError``
    here rather than reading as the host rule. A folder with no ``imageSearch``
    object at all is the engine default, ``"host"``; its own
    ``tools.web.search.provider`` is then the selection the engine follows, but
    a selection is not this function's answer -- returning it here would report
    a pin for a lane that follows the host. :func:`product_page_search_vendor`
    derives that selection for the readiness probe the way the launcher does.

    Here beside :func:`product_secret` for the same reason: a route asking
    whether a lane can search pictures has to read the lane's contract, not the
    host's selection -- a Tavily host opened the deck engine on Tavily's key
    once, and the engine's picture search never spoke Tavily.
    """
    folder = product_folder(row_name, root)
    if folder is None:
        return ""
    declared = _product_config(folder)
    if declared is None:
        return ""
    image_search = _declared_image_search(declared)
    if image_search is not None:
        from raven.agent.tools.web import ppt_image_search_provider

        return ppt_image_search_provider(image_search)
    tools = declared.get("tools")
    tools = tools if isinstance(tools, dict) else {}
    disabled = tools.get("disabledTools")
    if not isinstance(disabled, list) or "image_search" not in disabled:
        return ""
    return "host"


def product_picture_slice_key(row_name: str, root: Path | None = None) -> str:
    """The deck slice's own Serper key, the override the engine reads first."""
    image_search = product_picture_slice(row_name, root)
    key = image_search.get("apiKey") if image_search is not None else None
    return key if isinstance(key, str) else ""


_OWN_WEB_VENDORS = ("serper", "jina")
"""Vendors whose own key ``agents/raven-ppt/run.py`` resolves to a pre-vendor
leaf (``OWN_WEB_KEYS``). Spelled here so the readiness probe hands the shared
policy the same input the launcher does; a contract test in
``tests/test_agents_ppt_launcher.py`` holds the two tables equal."""

_DECK_PICTURE_VENDORS = ("serpapi", "brave", "firecrawl", "serply")
"""Vendors whose own key the launcher writes into the vendor slot before the
policy reads ownership (``DECK_VENDOR_KEYS``). Only these four are read from
``<PREFIX>_<VENDOR>_API_KEY``: any other vendor's bare name is not a lane key,
and counting one would open a route the launch would not equip."""


def product_page_search_vendor(
    row_name: str,
    host_vendor: str,
    root: Path | None = None,
    *,
    host: dict | None = None,
) -> str:
    """The page-search vendor a routed lane would render with.

    The launcher's inheritance decides this, not the folder's declaration
    alone: a lane naming no choice follows the host only when the host's
    vendor is payable here, and an env-only host key or a lane key for another
    vendor makes the launcher decline. So the probe runs
    :func:`raven.config.product_render.inherit_web_vendors` -- the same
    function, over the same folder config, host config and lane keys -- and
    reads the ``tools.web.search.provider`` it leaves. The deck engine
    resolves its picture vendor through that rendered selection, so anything
    else here is the probe opening a route into a lane that has no picture
    tool.

    ``host`` is the host's raw config, the file the launcher renders from.
    Without it there is no policy to run: the answer falls back to the
    folder's own declaration, else ``host_vendor``.
    """
    folder = product_folder(row_name, root)
    declared = _product_config(folder) if folder is not None else None
    if folder is None or declared is None:
        return host_vendor

    from raven.config.product_render import dig

    if not host:
        return dig(declared, ("tools", "web", "search", "provider")) or host_vendor

    from raven.config.product_render import env_value, inherit_web_vendors
    from raven.config.schema import WEB_VENDOR_ENV_VARS

    prefix = env_prefix(folder.name)
    draft = copy.deepcopy(declared)
    inherit_web_vendors(
        draft,
        host,
        own_keys={vendor: f"{prefix}_{WEB_VENDOR_ENV_VARS[vendor]}" for vendor in _OWN_WEB_VENDORS},
        deck_keys={vendor: f"{prefix}_{WEB_VENDOR_ENV_VARS[vendor]}" for vendor in _DECK_PICTURE_VENDORS},
        lookup=lambda name: env_value(name, env_file=folder / ".env"),
    )
    return dig(draft, ("tools", "web", "search", "provider")) or "serper"


def _folder_search_vendor(row_name: str, root: Path | None = None) -> str:
    """The page-search vendor a product's folder names itself, or ``""``."""
    folder = product_folder(row_name, root)
    declared = _product_config(folder) if folder is not None else None
    if declared is None:
        return ""
    from raven.config.product_render import dig

    return dig(declared, ("tools", "web", "search", "provider"))


def picture_search_report(
    target: str,
    host_vendor: str,
    key_for: Callable[[str], str],
    *,
    host: dict | None = None,
) -> tuple[str, bool, str]:
    """The picture vendor a routed lane would use, whether it has a key, and why.

    The vendor is the effective one, modelled on the deck engine's own
    resolution (``EngineConfig.image_search_vendor`` and ``Plugin.image_search``):
    a lane keeping the host ``image_search`` tool follows that tool's rule
    (Tavily included), a lane declaring ``"host"`` follows the deck rule, and a
    lane pinned to a vendor answers with that vendor while the lane's key
    resolves and with the host rule otherwise.

    ``host_vendor`` is the outer host's ``tools.web.search.provider`` and
    ``host`` its raw config. The rendered selection the engine reads is
    :func:`product_page_search_vendor`'s answer, which runs the launcher's own
    inheritance over both.

    The reason explains a fallback the settings page has to word differently.
    It is judged against the selection the lane is set up to follow -- the
    folder's own ``tools.web.search.provider``, else ``host_vendor``, which is
    the one the page shows -- not against the rendered selection: a launcher
    that declines the host's choice (an env-only host key, a lane key for
    another vendor) leaves the deck on a vendor the page does not show, and
    that is a fallback. ``ok`` when the vendor answering is that selection or
    the deck's own keyed pin, ``fallback_no_key`` when the selection has a
    picture surface but no key the lane can use, ``no_surface`` when it has
    none, and ``not_ready`` when no vendor resolves at all.
    """
    from raven.agent.tools.web import (
        IMAGE_SEARCH_VENDORS,
        PPT_IMAGE_SEARCH_VENDORS,
        image_search_vendor,
        ppt_image_vendor,
    )

    slice_key = product_picture_slice_key(target)
    effective = product_page_search_vendor(target, host_vendor, host=host)

    def key(vendor: str) -> str:
        if vendor == "serper" and slice_key:
            return slice_key
        return key_for(vendor) or ""

    try:
        declared = product_picture_vendor(target)
    except ValueError:
        # The engine refuses this slice outright, so it registers no deck tools
        # at all: the route must not open on a declaration the launch rejects.
        return "", False, "not_ready"
    pinned = False
    if declared == "host":
        surface = PPT_IMAGE_SEARCH_VENDORS
        vendor = ppt_image_vendor(effective, key)
    elif declared:
        surface = PPT_IMAGE_SEARCH_VENDORS
        keyed = bool(key(declared))
        pinned = keyed
        vendor = declared if keyed else ppt_image_vendor(effective, key)
    else:
        surface = IMAGE_SEARCH_VENDORS
        vendor = image_search_vendor(effective, key)

    ready = bool(vendor and key(vendor))
    if not ready:
        return vendor, False, "not_ready"
    configured = _folder_search_vendor(target) or host_vendor
    if pinned or vendor == configured:
        return vendor, True, "ok"
    if configured not in surface:
        return vendor, True, "no_surface"
    return vendor, True, "fallback_no_key"


def picture_search_status(
    target: str,
    host_vendor: str,
    key_for: Callable[[str], str],
    *,
    host: dict | None = None,
) -> tuple[str, bool]:
    """The vendor a routed lane would use for pictures, and whether it has a key."""
    vendor, ready, _reason = picture_search_report(target, host_vendor, key_for, host=host)
    return vendor, ready


def picture_search_ready(
    target: str,
    host_vendor: str,
    key_for: Callable[[str], str],
    *,
    host: dict | None = None,
) -> bool:
    """Whether a routed lane can search pictures under the rule its own tool speaks."""
    return picture_search_status(target, host_vendor, key_for, host=host)[1]


def _folder_addresses_openrouter(folder: Path) -> bool:
    """Whether a folder's own provider blocks reach OpenRouter with no base set.

    A block says which gateway it is two ways and both have to be read: an
    explicit ``apiBase``, else the address the registry ships for the block's
    own name. Reading only the first is what left a launcher's inherit branch
    with no key to draw with, and this is the same walk ``openrouter_key_in_force``
    does over the rendered config.
    """
    from raven.providers.registry import find_by_name

    try:
        declared = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    for name, provider in (declared.get("providers") or {}).items():
        if not isinstance(provider, dict):
            continue
        base = str(provider.get("apiBase") or "")
        if not base:
            spec = find_by_name(name)
            base = spec.usable_default_api_base if spec else ""
        if _IMAGE_GATEWAY in base:
            return True
    return False


def host_can_lend_a_key() -> bool:
    """Whether ``inherit_llm`` in the launchers would find anything to inherit.

    Asks ``inherit_llm`` itself, on the host file the launchers read, so an
    OAuth sign-in counts exactly when a launcher would accept it. An agent
    reaches a sign-in stored under the host's OAuth directory because it
    normally resolves the same home: it is spawned with the host's
    ``RAVEN_HOME`` when the host has one set, and with none set both fall back
    to ``~/.raven``.

    It can still answer True for a launch that is then refused, because the
    agent's environment and config are not this process's. It is spawned with
    the login shell's environment, and with raven's own environment only when
    that shell cannot be captured, so a token-location override
    (``CHATGPT_TOKEN_DIR``, ``CHATGPT_AUTH_FILE``) set only in this process's
    environment reaches it only in that fallback. A ``RAVEN_HOME`` that the
    login profile exports while this process has none, or that the agent's
    stored row carries in ``env`` (merged last, over the host's), sends it to
    that home's config and sign-ins instead of the host's. And a host config
    that names no ``agents.defaults.provider`` leaves an agent's own
    configured provider in force, which this check, reading only the host
    file, does not see; ``raven onboard`` writes the provider before it asks.

    Invalid host settings leave nothing to inherit rather than preventing the
    setup wizard from opening.
    """
    from raven.config.product_render import host_config, inherit_llm

    raw = host_config()
    if not isinstance(raw, dict) or not isinstance(raw.get("providers", {}), dict):
        return False
    agents = raw.get("agents") or {}
    if not isinstance(agents, dict) or not isinstance(agents.get("defaults") or {}, dict):
        return False
    try:
        return bool(inherit_llm({}, raw))
    except (OSError, TypeError, ValueError):
        return False


def _resolved_python() -> str:
    """The interpreter the discovered command invokes.

    ``SUBAGENT_PYTHON`` then this interpreter, which is ``install.py``'s own
    default order minus its ``--python`` flag (there is no flag to pass here).
    The launchers import raven (``raven.config.product_render``) and exec
    ``python -m raven acp``, so the interpreter must be one with raven
    installed -- which this process's own is by definition, and an override
    must be too.
    """
    return os.environ.get("SUBAGENT_PYTHON", "").strip() or sys.executable


class ProductLaunch(NamedTuple):
    """The ACP launcher one discovered product folder declares."""

    name: str
    command: str
    cwd: str | None


class Readiness(NamedTuple):
    """Why a folder cannot run, as a kind the caller can branch on plus the text.

    The text alone was not enough for the fork-era tree, where every reason
    reached the page as one status and the page offered the wrong action for
    half of them. The kind survives that lesson: a client branches on it
    without matching a sentence.
    """

    kind: str
    """"" when the folder is ready; otherwise ``launcher`` / ``engine`` / ``route``."""
    detail: str

    @property
    def ready(self) -> bool:
        return not self.kind


_READY = Readiness("", "")


def _is_absolute_path(token: str) -> bool:
    """Whether a command token is an absolute path, in either OS's spelling.

    Both pure flavors rather than ``token.startswith("/")``: the prefix test
    called every drive-letter token relative, so on native Windows the
    launcher probes below matched no token, checked no file, and reported
    every folder ready -- a product whose launcher was gone still reached the
    roster as exactly the name "the dispatching model will pick and then fail
    on". The pure classes judge the token's shape on any platform, which is
    also what makes the Windows arm testable from POSIX.

    Cross-shape matches are deliberately fail-closed: a Windows-shaped token
    on a POSIX host still goes through the existence check and reads as
    missing, disabling the row rather than advertising a command this host
    cannot run (and symmetrically for ``/``-rooted tokens on Windows).

    Tokens come from ``command_tokens``, which keeps a token whole under
    either quote character, so a spaced path its producer quoted is judged as
    one token. A spaced path written unquoted still arrives as fragments.
    """
    return PureWindowsPath(token).is_absolute() or PurePosixPath(token).is_absolute()


def _launcher_missing(entry: dict) -> str:
    """The first file the resolved command names that is not on disk, or ``""``.

    Read off the command's own tokens rather than a hard-coded filename: a row
    is a command line, and whether the files it names exist is the only
    question that decides whether it can start. A token that is not an
    absolute path (a flag, something on ``PATH``) is not checked -- the
    interpreter and the launcher are the two absolute paths every product
    command carries.
    """
    command = str(entry.get("command") or "")
    tokens = command_tokens(command)
    for token in tokens:
        if _is_absolute_path(token) and not Path(token).exists():
            return token
    return ""


def _declared_engine(entry: dict) -> tuple[str, str]:
    """The engine the manifest declares, as ``(import package, wheel name)``.

    ``("", "")`` for a product whose whole capability is raven's own -- most
    are. A malformed declaration reads as none: the launcher still refuses at
    dispatch, so a manifest typo degrades to a late loud failure rather than a
    scan crash.
    """
    declared = entry.get(_ENGINE_FIELD)
    if not isinstance(declared, dict):
        return "", ""
    package = str(declared.get("package") or "").strip()
    wheel = str(declared.get("wheel") or "").strip() or package
    return package, wheel


def _engine_ready(package: str) -> bool:
    """Whether the declared engine package is importable where raven runs.

    ``find_spec`` rather than an import: the question is presence, and
    importing a whole engine to answer it would pay its import cost on every
    scan. The same probe the launcher's own refusal uses (``run.py`` checks
    ``importlib.util.find_spec(ENGINE_PACKAGE)``), so the roster and the
    launcher cannot disagree about whether the engine is there.
    """
    try:
        return importlib.util.find_spec(package) is not None
    except (ImportError, ValueError):
        return False


def _scan(root: Path | None) -> Iterator[tuple[Path, dict, Readiness]]:
    """Each folder that ships a manifest, with the manifest read and its
    placeholders resolved, plus why it is not ready ("" when it is).

    One scan behind every public reader, so "is this folder ready" cannot get
    two answers -- the roster's ``enabled`` and the operations view's status
    line are the same verdict rendered twice.

    A folder that fails to parse is skipped with a warning: one malformed
    manifest must not take the other products down.
    """
    found = list(_scan_folders(root))
    by_name = {str(entry.get("name") or folder.name): (entry, reason) for folder, entry, reason in found}
    for folder, entry, reason in found:
        yield folder, entry, _routes_ready(entry, by_name) if reason.ready else reason


def _routes_ready(entry: dict, by_name: dict[str, tuple[dict, Readiness]]) -> Readiness:
    """A fronting row is only as ready as the rows it routes to.

    Its roster line claims the targets' work (that claim is what sends the work
    here), and its routing entry silently drops a target that is not on the
    table; a product with nobody behind its door must not report itself ready,
    or every task for the missing half would run on the wrong implementation
    with nothing anywhere to say so.
    """
    for route in entry.get("routes") or []:
        to = str(route.get("to") or "") if isinstance(route, dict) else ""
        if not to:
            continue
        target = by_name.get(to)
        if target is None:
            return Readiness("route", f"routes to {to!r}, which is not a product here")
        target_entry, target_reason = target
        if not target_reason.ready:
            return Readiness("route", f"routes to {to!r}, which is not ready: {target_reason.detail}")
        if not bool(target_entry.get("enabled", True)):
            return Readiness("route", f"routes to {to!r}, which its own manifest switches off")
    return _READY


def _read_route_notes(folder: Path, entry: dict) -> None:
    """Fill each route's ``note`` from the file it names, in place.

    Read here rather than at the gate that appends it: by the time a route
    reaches :class:`~raven.agent.subagent.backends.routing.RoutingBackend` the
    folder is long out of scope, and a config-stored row copies the route list
    as it stands. So the file is a manifest authoring form, and everything
    downstream sees the same route it always saw.

    A note file that is not there **warns and leaves the note empty** rather
    than disabling the folder. The row without its note is the agent running
    with one requirement unstated; the row disabled is the agent gone. Loud in
    the log, and a shipped folder's own file is pinned by a test so a packaging
    miss fails before an install can be missing it.
    """
    for route in entry.get("routes") or []:
        if not isinstance(route, dict):
            continue
        named = str(route.get("noteFile") or route.get("note_file") or "").strip()
        if not named or str(route.get("note") or "").strip():
            # Both declared is a manifest saying one thing twice. Left exactly as
            # written so the model refuses the row and says so once, rather than
            # resolved here into a silent preference for one of them.
            continue
        route.pop("noteFile", None)
        route.pop("note_file", None)
        path = (folder / named).resolve()
        if not path.is_relative_to(folder.resolve()):
            logger.warning("{}: route noteFile {!r} points outside the agent folder; ignored", folder.name, named)
            continue
        try:
            route["note"] = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            logger.warning(
                "{}: route noteFile {!r} could not be read ({}); the route says nothing", folder.name, named, exc
            )


def _scan_folders(root: Path | None) -> Iterator[tuple[Path, dict, Readiness]]:
    """One folder at a time, judged on its own: launcher present, engine importable."""
    root = agents_root() if root is None else root
    if root is None:
        return

    python = _resolved_python()
    for manifest in _product_manifests(root):
        folder = manifest.parent
        try:
            entry = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(entry, dict):
                raise ValueError("manifest is not an object")
            for field in _PLACEHOLDER_FIELDS:
                if template := entry.get(field):
                    entry[field] = resolve_subagent_command(
                        str(template), python=python, subagent_dir=str(folder), quote=field != "cwd"
                    )
            _read_route_notes(folder, entry)
        except Exception as exc:  # noqa: BLE001 - one bad folder must not sink the rest
            logger.warning("Skipping the agent product in {}: {}", folder.name, exc)
            continue

        if missing := _launcher_missing(entry):
            reason = Readiness("launcher", f"launcher file missing: {missing}")
        else:
            package, wheel = _declared_engine(entry)
            if package and not _engine_ready(package):
                reason = Readiness(
                    "engine",
                    f"the {wheel} engine wheel is not installed in this raven's environment"
                    " -- install it where raven is installed, then restart",
                )
            else:
                reason = _READY
        yield folder, entry, reason


def discover_product_rows(
    root: Path | None = None,
) -> list["ThirdPartyCliSubagentConfig | ThirdPartyAcpSubagentConfig"]:
    """Every discovered folder as a config row, name-sorted for a stable roster.

    The name is the manifest's own (``Raven-Code``, not ``raven-code``) so a
    row written by that folder's ``install.py`` collides with the discovered
    one and overrides it instead of appearing twice.

    The manifest's own ``kind`` picks the schema: ``acp`` for a folder that
    serves its agent over ACP (all five shipped products), ``cli`` for one
    spawned per task. Validating an acp manifest as cli would reject it on the
    ``kind`` literal, and the folder would silently vanish from the roster.

    ``enabled`` is the readiness verdict: a folder that cannot start is listed
    and disabled rather than dropped, so it stays visible to the operations
    view while staying out of the roster the dispatching model reads.
    """
    from raven.config.schema import ThirdPartyAcpSubagentConfig, ThirdPartyCliSubagentConfig

    rows: list[ThirdPartyCliSubagentConfig | ThirdPartyAcpSubagentConfig] = []
    for folder, entry, reason in _scan(root):
        try:
            # Both have to hold: a folder that declares itself off stays off, and
            # one that cannot start is off whatever it declares. Reading the
            # manifest's own value was missing at first -- the readiness verdict
            # simply overwrote it, so `"enabled": false` in a manifest was a field
            # the code accepted and ignored.
            declared = bool(entry.get("enabled", True))
            model = ThirdPartyAcpSubagentConfig if entry.get("kind") == "acp" else ThirdPartyCliSubagentConfig
            rows.append(model.model_validate({**entry, "enabled": declared and reason.ready}))
        except Exception as exc:  # noqa: BLE001 - one bad folder must not sink the rest
            logger.warning("Skipping the agent product in {}: {}", folder.name, exc)
    return rows


def product_state(root: Path | None = None) -> dict[str, Readiness]:
    """Row name -> its readiness verdict, from one scan.

    The whole verdict rather than one rendering of it: the operations view
    needs both whether the folder can run and what to say when it cannot, and
    answering each from its own function meant a scan of the tree per
    question, with the answers free to disagree about a folder written to
    between them.
    """
    return {str(entry.get("name") or folder.name): reason for folder, entry, reason in _scan(root)}


def product_folder(name: str, root: Path | None = None) -> Path | None:
    """The folder behind one discovered row's name, or ``None``.

    Looked up rather than derived from the name: the manifest names itself
    (``Raven-Code``) and the folder is spelled differently (``raven-code``),
    and a sixth folder is free to break any mapping between the two.
    """
    for folder, entry, _reason in _scan(root):
        if str(entry.get("name") or folder.name) == name:
            return folder
    return None


def resolve_product_launch(name: str, root: Path | None = None) -> tuple[ProductLaunch | None, str]:
    """Resolve one discovered product name to its ACP launch, or say why not.

    A request may spell the manifest's own name (``Raven-Code``) or the folder's
    (``raven-code``), exact first and then case-insensitive. Only an enabled,
    ready product whose manifest kind is ``acp`` can be handed the ACP channel.
    """
    requested = name.strip()
    if not requested:
        return None, "the name is empty"
    found = list(_scan(root))
    if not found:
        return None, "no agent products are installed under agents/"
    available = sorted({str(entry.get("name") or folder.name) for folder, entry, _reason in found})

    def matches(folded: bool) -> list[tuple[Path, dict, Readiness]]:
        def same(candidate: str) -> bool:
            return candidate.casefold() == requested.casefold() if folded else candidate == requested

        return [item for item in found if same(str(item[1].get("name") or item[0].name)) or same(item[0].name)]

    candidates = matches(folded=False) or matches(folded=True)
    if not candidates:
        return None, f"no agent product named {requested!r} under agents/ (available: {', '.join(available)})"
    if len(candidates) > 1:
        return None, f"agent product name {requested!r} matches more than one folder"

    folder, entry, readiness = candidates[0]
    row_name = str(entry.get("name") or folder.name)
    kind = str(entry.get("kind") or "cli")
    if kind != "acp":
        return None, f"agent product {row_name!r} is kind {kind!r}, not an ACP agent"
    if not bool(entry.get("enabled", True)):
        return None, f"agent product {row_name!r} is disabled in its subagent.json"
    if not readiness.ready:
        return None, f"agent product {row_name!r} is not ready: {readiness.detail}"
    command = str(entry.get("command") or "").strip()
    if not command:
        return None, f"agent product {row_name!r} declares no launch command"
    raw_cwd = entry.get("cwd")
    cwd = str(raw_cwd).strip() if isinstance(raw_cwd, str) and raw_cwd.strip() else None
    return ProductLaunch(row_name, command, cwd), ""


def merge_product_seeds(configs: list[Any] | None, discovered: list[Any] | None) -> list[Any]:
    """Config rows over the discovered rows, in discovery order then config order.

    The same shape as :func:`raven.agent.subagent.builtin_agents.merge_builtin_seeds`
    and for the same reason: a discovered row is a baseline, and a config row of
    the same name is the user's edit of it. Unlike a package seed the whole
    config row wins rather than merging field-by-field -- a stored row for one of
    these folders was written by its ``install.py`` from the same manifest, so it
    is a complete entry, and taking half of each would produce a command line
    neither file contains.

    Discovered rows keep discovery order and stay in place when overridden, so
    the roster does not reshuffle because one folder got a key.
    """
    by_name: dict[str, Any] = {}
    order: list[str] = []
    for row in discovered or []:
        name = getattr(row, "name", None)
        if name:
            by_name[name] = row
            order.append(name)

    for cfg in configs or []:
        name = getattr(cfg, "name", None)
        if not name:
            continue
        marked = bool(getattr(cfg, "switch_only", False))
        # `hasattr`, not a falsy read: an openai row declares no command at all,
        # and reading one as empty made every one of them look like a switch for
        # a folder -- which dropped it from the roster.
        no_launcher = hasattr(cfg, "command") and not str(getattr(cfg, "command", "") or "").strip()
        found = by_name.get(name)
        # An empty command means "switch" only for a name the scan just produced.
        # On its own it means nothing: an acp row is allowed to carry one, and
        # reading that as a switch dropped a configured agent that no folder had
        # anything to do with. The marker still stands alone, because only this
        # switch writes it.
        if no_launcher and found is None and not marked:
            # A row that names no launcher and no folder. It cannot start
            # anything, whoever wrote it and whatever its flag says, so it is
            # carried through disabled rather than dropped: deleting a row nobody
            # asked to delete is not this function's business, and advertising an
            # agent with nothing to run is not either. This is where a switch
            # stub ends up once an older rewrite has taken its marker off and the
            # folder it named has gone. A stub that still has its marker is
            # provably a switch for a folder that is not there, and drops out
            # below instead.
            #
            # One row is exempt: an acp redeclaration of a built-in agent, whose
            # command the host fills in after this merge. For that row an empty
            # command means "not yet" rather than "nothing to run", and its own
            # flag is the operator's -- read as it was written, so switching the
            # agent off stays off.
            if not _waits_for_a_host_command(cfg, name):
                if name not in by_name:
                    order.append(name)
                by_name[name] = _with_enabled(cfg, False)
                continue
        if marked or (found is not None and (no_launcher or _same_but_enabled(cfg, found))):
            # A row that carries nothing but the switch. Three ways of telling,
            # because a row has to survive being rewritten by a raven that does
            # not know every field in it: the marker says so outright; an empty
            # ``command`` says so structurally, in a field every version keeps
            # and that says nothing about the folder; and being the discovered
            # entry with only its flag changed comes to the same thing, for a row
            # written before either.
            #
            # The empty command is what closes the downgrade: a bundled folder
            # travels with the raven that ships it, so a rollback and a
            # re-upgrade drift the manifest at the same time as they drop the
            # marker, and a row that copied the manifest then looked exactly like
            # somebody's override of a folder that had moved on.
            #
            # Only the flag is read, and only to take the row out: readiness and
            # the manifest still have to agree, which is what ``and`` says below.
            # A marked switch for a folder that is gone is a switch for nothing.
            if found is None:
                logger.info("Dropping the stored switch for {!r}: nothing discovered under that name", name)
                continue
            if not getattr(cfg, "enabled", True):
                by_name[name] = _with_enabled(found, False)
            continue
        stale = None
        if name in by_name and _launcher_is_gone(cfg):
            stale = "points at a launcher that no longer exists"
        elif name in by_name and _kind_changed(cfg, by_name[name]):
            stale = "is kind {!r} but its folder now declares {!r}".format(
                getattr(cfg, "kind", None), getattr(by_name[name], "kind", None)
            )
        if stale is not None:
            # A stale row decomposes the way the switch branch above splits a
            # stub: a definition the folder has outgrown, dropped, and the
            # operator's switch, kept. Every fork-era ``install.py`` wrote the
            # off flag onto the full definition row, so discarding the row whole
            # turned each of those stored "no"s into a silent re-enable. Only a
            # "no" carries over -- a stored true must not put a row the folder's
            # readiness refused back on the roster, the same asymmetry the
            # toggle writes ("on removes the row").
            keep_off = not getattr(cfg, "enabled", True)
            logger.info(
                "Stored sub-agent {!r} {}; using the discovered one{}",
                name,
                stale,
                ", kept switched off as the stored row said" if keep_off else "",
            )
            if keep_off:
                by_name[name] = _with_enabled(by_name[name], False)
            continue
        if name not in by_name:
            order.append(name)
        else:
            # The one field taken back off the discovered row when the config row
            # wins. `owns` is a manifest fact about what the agent is for, not a
            # user preference, and config rows written before the field existed
            # carry no answer at all -- without this the section it feeds would
            # stay empty on every install until each agent was reinstalled.
            # `None` is that absence; `""` is the user saying "owns nothing" and
            # is left alone.
            cfg = _fill_routing(_fill_owns(cfg, by_name[name]), by_name[name])
        by_name[name] = cfg

    return [by_name[name] for name in order]


def _waits_for_a_host_command(cfg: Any, name: str) -> bool:
    """Will the host fill this row's command in, after this merge?

    An ``acp`` row that redeclares a built-in agent takes that agent's slot
    wholesale, and the slot's transport comes from the host: the command
    defaults to this install's own ``raven acp``. That default is filled in
    later -- by ``merge_builtin_seeds``, which runs after this merge -- so for
    such a row an empty command means "not yet", not "nothing to run".

    Answered from the name vocabulary alone: the seeds' names are the same
    names the vocabulary keeps, and a row whose name is not one of them is not
    a redeclaration of anything, so nothing will be filled in for it.
    """
    if getattr(cfg, "kind", None) != "acp":
        return False
    return is_builtin_agent_name(name)


def _same_but_enabled(cfg: Any, discovered: Any) -> bool:
    """Is ``cfg`` the discovered row with nothing but its flag changed?

    Then it carries no information beyond that flag, whoever wrote it, and may
    be read as a switch. ``enabled`` and the provenance marker are both excluded
    -- they are the two fields the switch owns.
    """
    dump = getattr(cfg, "model_dump", None)
    other = getattr(discovered, "model_dump", None)
    if dump is None or other is None:
        return False
    drop = {"enabled", "switch_only"}
    return {k: v for k, v in dump().items() if k not in drop} == {k: v for k, v in other().items() if k not in drop}


def _with_enabled(row: Any, enabled: bool) -> Any:
    """``row`` with its ``enabled`` set. Pydantic rows are copied, not mutated:
    the discovered list is built once per scan and shared with its other
    readers."""
    copy = getattr(row, "model_copy", None)
    if copy is not None:
        return copy(update={"enabled": enabled})
    return row


def _fill_owns(cfg: Any, discovered: Any) -> Any:
    """``cfg`` with ``owns`` taken from ``discovered`` when it declares none."""
    if getattr(cfg, "owns", None) is not None:
        return cfg
    found = getattr(discovered, "owns", None)
    if not found:
        return cfg
    try:
        return cfg.model_copy(update={"owns": found})
    except Exception:  # noqa: BLE001 - a duck-typed row must not sink the table
        return cfg


def _fill_routing(cfg: Any, discovered: Any) -> Any:
    """``cfg`` with ``hidden`` and ``routes`` taken from ``discovered``.

    Unconditionally, unlike ``owns``: both are facts about how the folder's
    agent is reached, a stored row has no user meaning for either, and a
    ``False`` cannot be told from "written before the field existed".
    """
    update = {
        "hidden": bool(getattr(discovered, "hidden", False)),
        "routes": list(getattr(discovered, "routes", None) or []),
    }
    try:
        return cfg.model_copy(update=update)
    except Exception:  # noqa: BLE001 - a duck-typed row must not sink the table
        return cfg


def _kind_changed(cfg: Any, discovered: Any) -> bool:
    """Whether a stored row's transport disagrees with what its folder declares now.

    The same class of staleness as :func:`_launcher_is_gone`, replaced for the
    same reason. ``kind`` is not a user preference but a structural fact about how
    the folder is launched -- an acp entry's ``command`` starts a server spawned
    once per connection, a cli entry's starts a process spawned once per task --
    so a row naming the old transport does not launch the agent a different way,
    it fails to launch it as the folder now works.

    Without this, a folder that moves to acp is invisible to every install that
    had already registered it: ``install.py`` wrote a complete cli row, that row
    wins on name, and the manifest an upgrade updated never reaches the roster.
    The alternative was asking each user to re-register by hand, which is a
    migration note nobody reads and no way to tell who is still on the old
    transport.

    A wholesale swap rather than a field merge, for the reason the caller's
    docstring gives: the two kinds carry different fields -- ``resumeCommand`` and
    ``idSource`` on one, ``cwd`` and ``readyTimeoutMs`` on the other -- so there
    is no field-by-field result that is a valid entry of either kind.

    Both sides must actually declare one: a duck-typed row that reports no kind is
    left to the config-wins path rather than replaced on a missing attribute.
    """
    stored, found = getattr(cfg, "kind", None), getattr(discovered, "kind", None)
    return bool(stored and found and stored != found)


def _launcher_is_gone(cfg: Any) -> bool:
    """Whether a stored row's command names a script that is not there.

    Only asked of a row that collides with a discovered one, and it exists
    because the two disagree about *where* after a tree moves. Each folder's
    ``install.py`` bakes an absolute path into the row it writes, so a row written
    against a tree under site-packages keeps naming that path after an upgrade has
    replaced the wheel and the tree has been installed out to the raven home. The
    stored row otherwise wins, which would turn "upgrade" into "every agent
    fails at dispatch with a file-not-found".

    Read off the command's own tokens rather than any recorded provenance: a row
    is a command line, and whether the files it names exist is the only question
    that decides if it can run. A command with no absolute path in it is left
    alone -- a hand-written row invoking something on ``PATH`` is not stale.

    ``all``, not ``any``, and that is the whole guard. Every one of these commands
    names two absolute paths, an interpreter and a launcher
    (``/.../python3 /.../raven-code/run.py ...``), and the interpreter is this
    raven's own -- so it exists whatever happened to the tree. Asking whether
    *some* named file exists therefore answered "not stale" for every row the
    manifests can produce, which is exactly the shape this exists to catch.
    """
    command = str(getattr(cfg, "command", "") or "")
    tokens = command_tokens(command)
    absolute = [token for token in tokens if _is_absolute_path(token)]
    return bool(absolute) and not all(Path(token).exists() for token in absolute)
