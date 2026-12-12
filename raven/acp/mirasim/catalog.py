"""What one Mira agent offers, read from the host's ``listClis`` and ``getCatalog`` frames.

Read once when the adapter starts and again when the copy is old, never per
turn. ``listClis`` says whether the agent's CLI is installed and what Mira
calls it; ``getCatalog`` names its models and effort rungs. The menus are
advertised in the shapes Raven already reads off any ACP agent -- the model as
the ``session/new`` config option whose ``category`` is ``model``, and the effort
rungs as the config option whose ``category`` is ``thought_level`` -- so the
model picker and the reasoning-effort selector reach a Mira agent unchanged.
The effort is deliberately not a session mode: that channel carries Raven's
run-intensity tier, and effort on the same channel made the two
indistinguishable.

Three kinds of model share one catalog, told apart by ``routeByModel``: a row
routed ``relay`` runs on the Mira platform's quota, one routed ``direct`` on
a key the user added to Mira (its id is ``profile:<uuid>``), and an unrouted
row is the agent's own, served by its own sign-in. The menu groups them under
those three headings, because the same model can sit in two of them -- a
platform ``deepseek-flash`` and an own-key profile that also reaches DeepSeek --
and the label alone cannot say which one bills where.

The ``prompt`` frame's ``route`` selects platform credit (``cloud``) or the
user's own account (``local``) on a new turn, with ``null`` for Mira's default;
a steer's frame joins the running turn and names no route.
A platform-only model needs ``cloud`` even when Mira's default is the user's
own account. The platform also runs the own models of the
agents in :data:`PLATFORM_ROUTE_AGENTS`, so for those each own model is
offered once per route, the route prefixed to its id -- ``own:`` under the
agent's heading, ``platform:`` under the platform's. The bare id is still taken,
as the model on whichever route Mira picks: it is what a session reports with
nothing chosen, and so what Raven sends back to undo a choice.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from loguru import logger

MODEL_OPTION = "model"
EFFORT_OPTION = "effort"

PLATFORM_GROUP = ("platform", "Mira")
OWN_KEY_GROUP = ("own-key", "Own key")

OWN_ROUTE = "own"
PLATFORM_ROUTE = "platform"
DEFAULT_ROUTE = "default"
"""A session's routes as this adapter names them; ``default`` leaves the session to Mira's own setting."""

WIRE_ROUTES: dict[str, str | None] = {OWN_ROUTE: "local", PLATFORM_ROUTE: "cloud", DEFAULT_ROUTE: None}
"""Each route as a ``prompt`` frame's ``route`` spells it; ``None`` goes out as ``null``, clearing a choice."""

STEER_AGENTS = frozenset({"claude", "codex", "dsh", "pi", "zcode"})
"""The agents whose running turn takes a ``steer``, as ``mirasim ui-cli agents`` reported each one's
``capabilities.steer`` (measured 2026-10-12 on 0.0.465). The host's ``listClis`` rows do not say."""

IMAGE_AGENTS = frozenset({"claude"})
"""The agents measured seeing an image sent as a ``prompt`` frame's ``attachments``.

Measured 2026-10-17: Claude Code on ``glm-5.3-flash`` named the colour of an
attached image. An agent outside this set declares no image support: an image
linked as a local file reaches it as that file's path, which its own tools can
open, and an image sent inline is refused."""

PLATFORM_ROUTE_AGENTS = frozenset({"claude", "codex", "kimi", "zcode"})
"""The agents whose own models the Mira platform runs as well.

Named rather than read off the catalog, which does not say: ``routeByModel``
marks only the rows that take one route -- the platform's own models and the
user's keys -- and leaves every model of the agent's own unmarked, whether the
platform runs it or not.
"""


@dataclass(frozen=True)
class ModelEntry:
    id: str
    """The value the menu offers, and a client sends back."""
    label: str
    route: str = ""
    """``relay``, ``direct``, or empty for the agent's own model."""
    rungs: tuple[str, ...] = ()
    model: str = ""
    """The id Mira runs, where it is not ``id``: the model behind a route prefix."""
    session_route: str = ""
    """The route a session is put on to run this value, ``own`` or ``platform``; empty leaves that to Mira."""
    context_window: int | None = None
    """The model's context window in tokens, as the catalog says; the size a usage update reports against."""


@dataclass(frozen=True)
class AgentCatalog:
    """One agent's facts and menus, as Mira reported them."""

    agent: str
    label: str
    installed: bool
    default_model: str | None = None
    default_effort: str | None = None
    models: tuple[ModelEntry, ...] = ()
    """The menu, in the order it is offered."""
    efforts: tuple[tuple[str, str], ...] = ()
    """The agent-level rungs as ``(id, label)``, which every model's list is drawn from."""
    menus_unread: bool = False
    """This catalog is empty because the read failed, not because the agent offers nothing.

    The two are one shape here -- ``models`` and ``efforts`` both empty -- and
    only one of them is a fact about the agent. A reader that cannot tell them
    apart records the failure as a measurement, and nothing invalidates a
    measurement, so a menu that was never read outlives every restart. Set by
    :func:`read_catalog` from the shape of its second document.
    """
    _by_id: dict[str, ModelEntry] = field(default_factory=dict, compare=False, repr=False)
    """Every value taken: the menu, and the bare ids of models it offers only behind a route."""
    _default_route: str = field(default="", compare=False, repr=False)
    """``routeByModel``'s word for :attr:`default_model`, which the menu need not list."""

    def model(self, model_id: str | None) -> ModelEntry | None:
        return self._by_id.get(model_id or "")

    def mirasim_model(self, choice: str | None) -> str | None:
        """The id Mira runs for ``choice``: the model behind its route prefix, else ``choice`` itself.

        A route-prefixed value the menu no longer lists is Raven's own spelling,
        not an id Mira names, so the model behind the prefix is what goes on the
        wire rather than the prefixed value the host would refuse.
        """
        entry = self.model(choice)
        if entry is not None:
            return entry.model or entry.id
        if choice is not None:
            prefix, sep, rest = choice.partition(":")
            if sep and rest and prefix in (OWN_ROUTE, PLATFORM_ROUTE):
                return rest
        return choice

    def route_for(self, choice: str | None) -> str:
        """The route a turn on ``choice`` runs on.

        ``own`` or ``platform`` for a menu entry that names one, and for a
        default marked ``relay`` even where the menu does not list it. ``default``
        for every other selection, and for a turn with nothing chosen: it goes
        out as an explicit ``null``, the only wire signal that clears a route the
        session kept -- including one kept before a menu could be read.

        A route-prefixed value the menu no longer lists is decided by the model
        behind the prefix, the id :meth:`mirasim_model` puts on the wire: the
        menu may have turned that model into a platform-only row since the
        session chose the prefixed copy, and ``null`` would leave the session on
        a route that model does not run on.
        """
        entry = self.model(choice)
        if entry is not None:
            if entry.route == "relay":
                return PLATFORM_ROUTE
            if entry.session_route:
                return entry.session_route
        elif choice is not None:
            wire = self.mirasim_model(choice)
            if wire != choice:
                return self.route_for(wire)
            # The host may name a default its menu does not list, and
            # ``routeByModel`` may leave that id unmarked. The default still
            # runs on the route the model has by itself -- platform credit for
            # a platform-only model -- so only a relay mark says ``cloud``; an
            # unmarked default is left to Mira rather than guessed.
            if choice == self.default_model and self._default_route == "relay":
                return PLATFORM_ROUTE
        # A selection that reaches here -- neither a platform-only model nor
        # route-prefixed -- is left to Mira, and the explicit null below is the
        # only wire signal that clears a cloud route the session kept from an
        # earlier choice. That null is sent for every such selection, not only
        # for an unlisted default: a model that left the menu is still a
        # selection the session holds, and the menu may have dropped its last
        # relay row along with it, so a menu with no relay row today says nothing
        # about the route an earlier one gave this session. A turn with nothing
        # chosen sends it too: a restored session whose menu could not be read
        # has no model to name, and the route it kept is still the session's.
        return DEFAULT_ROUTE

    def offers_model(self, model_id: str) -> bool:
        return model_id in self._by_id

    def context_window(self, mirasim_model: str | None) -> int | None:
        """The context window of the model Mira names ``mirasim_model`` -- the id a snapshot reports."""
        for entry in self._by_id.values():
            if mirasim_model in (entry.id, entry.model) and entry.context_window:
                return entry.context_window
        return None

    def offers_effort(self, effort: str) -> bool:
        return any(rung == effort for rung, _ in self.efforts)

    def rungs_for(self, model_id: str | None) -> tuple[str, ...]:
        """The effort rungs ``model_id`` takes -- the default model's when none is chosen.

        A model the catalog lists without rungs takes none. One missing from the
        catalog altogether gets the agent-level list: nothing narrower is known.
        """
        entry = self.model(model_id or self.default_model)
        if entry is not None:
            return entry.rungs
        return tuple(rung for rung, _ in self.efforts)

    def model_option(self, current: str | None) -> dict[str, Any] | None:
        """The ``model`` config option with ``current`` selected, or ``None`` when there is no menu."""
        if not self.models:
            return None
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for entry in self.models:
            groups.setdefault(self._group_of(entry), []).append({"value": entry.id, "name": entry.label})
        value = current or self.default_model or self.models[0].id
        return {
            "id": MODEL_OPTION,
            "name": "Model",
            "category": "model",
            "type": "select",
            "currentValue": value,
            "options": [{"group": group, "name": name, "options": opts} for (group, name), opts in groups.items()],
        }

    def effort_option(self, current: str | None, model: str | None = None) -> dict[str, Any] | None:
        """The ``thought_level`` config option for ``model``, ``current`` selected, or ``None`` without rungs.

        Effort used to be advertised as session modes, which put the reasoning
        effort on the same channel as a session mode and made Raven's run-tier
        indistinguishable from it. It is a config option here for the reason
        OpenCode 1.19.4 gives: the model list is models, effort is its own
        ``thought_level`` option, and a client picks one of each.

        Only the rungs ``model`` takes (:meth:`rungs_for`; the default model's
        when none is chosen), because a turn drops any other without a word: a
        menu listing one offers a choice that does nothing.
        """
        takes = self.rungs_for(model)
        offered = [(rung, name) for rung, name in self.efforts if rung in takes]
        ids = [rung for rung, _ in offered]
        if not ids or self.default_effort not in ids:
            # No rungs, or no default to mark as current (ZCode CLI, or a model
            # whose rungs leave the default out). A menu with a guessed current
            # would say the session is on a rung Mira never named, which is
            # worse than no menu.
            return None
        return {
            "id": EFFORT_OPTION,
            "name": "Effort",
            "category": "thought_level",
            "type": "select",
            "currentValue": current if current in ids else self.default_effort,
            "options": [{"value": rung, "name": name} for rung, name in offered],
        }

    def config_options(self, current: str | None, effort: str | None = None) -> list[dict[str, Any]]:
        model = self.model_option(current)
        effort_option = self.effort_option(effort, current)
        return [option for option in (model, effort_option) if option is not None]

    def _group_of(self, entry: ModelEntry) -> tuple[str, str]:
        if entry.route == "relay" or entry.session_route == PLATFORM_ROUTE:
            return PLATFORM_GROUP
        if entry.route == "direct":
            return OWN_KEY_GROUP
        return ("agent", self.label)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _rungs(items: Any) -> tuple[tuple[str, str], ...]:
    if not isinstance(items, list):
        return ()
    out: list[tuple[str, str]] = []
    for item in items:
        rung = _text(item.get("id")) if isinstance(item, dict) else ""
        if rung:
            out.append((rung, _text(item.get("label")) or rung))
    return tuple(out)


def agent_entry(rows: Any, agent: str) -> dict[str, Any] | None:
    """The ``listClis`` row naming ``agent``, or ``None``."""
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, dict) and row.get("id") == agent:
            return row
    return None


def installed_ids(rows: Any) -> list[str]:
    """The ids of the ``listClis`` rows Mira reports installed, in its order."""
    return [
        row["id"]
        for row in (rows if isinstance(rows, list) else ())
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row.get("installed") is True
    ]


def read_catalog(agent: str, row: Any, catalog_doc: Any) -> AgentCatalog:
    """Build an :class:`AgentCatalog` from the agent's ``listClis`` row and its catalog, tolerating a missing catalog.

    Anything not in the expected shape is dropped rather than guessed at: a
    guessed model would be offered to a reader and then refused by Mira.
    """
    row = row if isinstance(row, dict) else {}
    label = _text(row.get("label")) or agent
    installed = bool(row.get("installed"))
    doc = catalog_doc if isinstance(catalog_doc, dict) else {}
    routes = doc.get("routeByModel") if isinstance(doc.get("routeByModel"), dict) else {}
    efforts_by_model = doc.get("effortByModel") if isinstance(doc.get("effortByModel"), dict) else {}
    listed: list[ModelEntry] = []
    seen: set[str] = set()
    for item in doc.get("models") if isinstance(doc.get("models"), list) else ():
        model_id = _text(item.get("id")) if isinstance(item, dict) else ""
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        route = routes.get(model_id)
        window = item.get("contextWindow")
        listed.append(
            ModelEntry(
                id=model_id,
                label=_text(item.get("label")) or model_id,
                route=route if route in ("relay", "direct") else "",
                rungs=tuple(rung for rung, _ in _rungs(efforts_by_model.get(model_id))),
                context_window=window
                if isinstance(window, int) and not isinstance(window, bool) and window > 0
                else None,
            )
        )
    models, unlisted = _menu(agent, listed)
    # Mira's own word even when its menu does not list it: this is what a turn
    # with no --model runs on, and a session restored to it has to land there
    # rather than on whatever the menu happens to list first.
    default_model = _text(doc.get("defaultModel")) or (listed[0].id if listed else None)
    return AgentCatalog(
        agent=agent,
        label=label,
        installed=installed,
        default_model=default_model,
        default_effort=_text(doc.get("defaultEffort")) or None,
        models=tuple(models),
        efforts=_rungs(doc.get("effort")),
        # Not ``not models``: an agent that answered with a well-formed catalog
        # naming no model has offered nothing, and that IS a fact about it. Only
        # a document that never arrived is a read to take again.
        menus_unread=not isinstance(catalog_doc, dict),
        _by_id={entry.id: entry for entry in (*unlisted, *models)},
        _default_route=_text(routes.get(default_model)) if default_model else "",
    )


def _menu(agent: str, listed: list[ModelEntry]) -> tuple[list[ModelEntry], list[ModelEntry]]:
    """``agent``'s menu, and the entries it takes without offering them.

    For an agent the platform also runs, each own model is offered once per
    route, under the agent's heading and then ahead of the platform's own
    models, the order Mira lists the two kinds in; its bare id is taken
    unlisted. Any other agent's menu is the catalog as it stands.
    """
    if agent not in PLATFORM_ROUTE_AGENTS:
        return listed, []
    own = [entry for entry in listed if not entry.route]
    taken = {entry.id for entry in listed}

    def on(route: str) -> list[ModelEntry]:
        offered: list[ModelEntry] = []
        for entry in own:
            value = f"{route}:{entry.id}"
            if value in taken:
                logger.warning(
                    "model {!r} is already a catalog entry, so its route-prefixed copy is not offered", value
                )
                continue
            offered.append(replace(entry, id=value, model=entry.id, session_route=route))
        return offered

    return [*on(OWN_ROUTE), *on(PLATFORM_ROUTE), *(entry for entry in listed if entry.route)], own


__all__ = [
    "DEFAULT_ROUTE",
    "EFFORT_OPTION",
    "IMAGE_AGENTS",
    "MODEL_OPTION",
    "OWN_KEY_GROUP",
    "OWN_ROUTE",
    "PLATFORM_GROUP",
    "PLATFORM_ROUTE",
    "PLATFORM_ROUTE_AGENTS",
    "STEER_AGENTS",
    "WIRE_ROUTES",
    "AgentCatalog",
    "ModelEntry",
    "agent_entry",
    "installed_ids",
    "read_catalog",
]
