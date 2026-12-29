"""Subagent execution backends.

A spawned sub-agent's *execution* is pluggable: by default it runs an in-process
Raven agent loop (:class:`RavenLoopBackend`); third-party backends (CLI agents
like claude code / codex via :class:`CliAgentBackend`, or OpenAI-compatible HTTP
agents like mirothinker via :class:`OpenAIApiBackend`) plug in behind the same
:class:`SubagentBackend` protocol. The manager's spawn concurrency / rate-limit /
result re-injection stay backend-agnostic.
"""

from collections.abc import Sequence
from typing import Any, NamedTuple

from loguru import logger

from raven.agent.subagent.backends.base import ABORTED_ACTION_RESULT, IN_SUBAGENT_RUN
from raven.agent.subagent.backends.cli_agent import CliAgentBackend
from raven.agent.subagent.backends.openai_api import OpenAIApiBackend
from raven.agent.subagent.backends.raven_loop import RavenLoopBackend, build_subagent_prompt
from raven.agent.subagent.presets import lendable_keys, session_mcp_for
from raven.contracts.subagent_backend import SubagentActionAbortedError, SubagentBackend


class AgentMeta(NamedTuple):
    """One third-party sub-agent as the prompt surfaces advertise it.

    Named rather than a bare tuple because every field here is a *choice the
    model has to make correctly* — which agent, whether an ``instance`` handle
    can carry context, whether a path may be handed over — and positional
    unpacking silently drops the ones a renderer forgets.
    """

    name: str
    description: str
    stateful: bool
    reads_local_files: bool
    live_progress: bool = False
    """Whether this agent reports its work while it runs.

    Advertised because the absence is otherwise indistinguishable from a quiet
    run: a cli agent's work is read out of its transcript after it exits, so an
    empty timeline is a property of the transport rather than a hung task.
    Defaulted so a duck-typed construction cannot claim a capability the
    transport lacks.

    Distinct from ``SubagentBackend.streams``, which a cli agent can have: that
    one is about the reply reaching a human as it forms, and the model is never
    told about it. This one is about the *work* being reportable at all, which
    is what a caller planning around a long-running agent needs to know."""

    owns: str = ""
    """What kind of work this agent owns, or ``""`` when it claims none.

    Unlike the three capabilities above this one is not rendered into the tool
    descriptions: it drives the identity prompt's Delegation section instead, so
    the rule about who does what is stated once, where the model reads it before
    choosing a tool rather than after. That section is conditional on the turn
    holding a tool to delegate *with* -- see ``render._delegation_block`` -- so a
    declaration here is what makes the rule available, not what makes it appear.
    """

    modes: tuple[Any, ...] = ()
    """The operating profiles this agent offers, or ``()`` when it offers none.

    ``raven.acp_client.capabilities.AcpMode`` records, measured at registration
    from the agent's own session response -- only the acp transport has them.
    Unlike the three capabilities above these are not a yes/no about the
    transport but a menu the dispatching model picks from, so they reach the
    spawn schema as an enum rather than the listing as a tag.

    Last, and after ``owns``, because this is a NamedTuple several callers build
    positionally: a field inserted ahead of ``owns`` moves the routing string
    into this slot with nothing raising.
    """

    owns_watched_work: bool = False
    """Whether this agent owns work that has to be run AND watched to an outcome.

    Read off the validated config rather than re-opened from the roster or the
    folder's manifest, so the legacy spellings the schema accepts are honoured
    once, at admission, instead of being taught to a second reader that would
    disagree with the table the loop dispatches against.

    Not rendered into any tool description: it decides which agent a run-and-watch
    request is steered toward, which is a routing question, not a capability the
    model chooses between."""

    model_choices: tuple[Any, ...] = ()
    """The models this agent offers, or ``()`` when it offers no menu.

    ``raven.acp_client.capabilities.AcpModelChoice`` records, measured at
    registration from the agent's own session response, exactly as ``modes`` is.
    LAST, after ``owns_watched_work``, for the reason ``modes`` records two
    fields up: this is a NamedTuple several callers build positionally, so a
    field inserted anywhere but the end moves one of theirs."""

    machine: str = ""
    """The registered machine this agent runs on, by id, or ``""`` for this computer.

    Rendered as a tag so the model can send work to a named machine and knows
    the files it gets back are there, not here. The tag carries the id only.
    A file on the machine is named to a model the way scp writes it, with the
    registry's user, address and port -- ``user@host:/abs``, or
    ``scp://user@host:port//abs`` off port 22 (``remote.shown``) -- and never
    by the id; what a model, a reply, a record and an RPC result never carry
    is the key and the assembled ssh line. Read off every kind: whichever kind
    runs there, the tag is the same. Appended last, for the reason
    ``model_choices`` gives."""

    effort_choices: tuple[Any, ...] = ()
    """The reasoning efforts this agent offers, or ``()`` when it offers none.

    ``raven.acp_client.capabilities.AcpEffortChoice`` records, measured from
    the ``thought_level`` config option in the same session response that gives
    the model menu. Appended after ``machine`` for the reason ``model_choices``
    gives: this is a NamedTuple several callers build positionally."""

    effort_via_modes: bool = False
    """Whether ``effort_choices`` is the mode menu read as effort, sent through ``session/set_mode``.

    Then the row's effort and an instance's mode override share one channel,
    and the dispatch resolver has to rank them rather than send both (see
    ``SubagentManager.session_effort_for``). Last, for the reason
    ``effort_choices`` gives."""


class AcpMenus(NamedTuple):
    """The menus one acp capability snapshot offers, as every reader derives them."""

    models: tuple[Any, ...]
    efforts: tuple[Any, ...]
    effort_via_modes: bool


def acp_menus(snapshot: Any) -> AcpMenus:
    """The model and reasoning-effort menus ``snapshot`` offers, and the channel the effort takes.

    The one derivation behind ``agent_meta`` -- so the roster, the update
    validator and a failed menu read -- and behind a successful
    ``subagents.refresh_models``, which reads the snapshot it just measured
    without the policy ``agent_meta`` also evaluates. Two spellings of it would
    let a refreshed picker and the list that follows it disagree.

    The effort is the agent's ``thought_level`` option when it has one
    (OpenCode 1.19.4). An agent with no such option may still advertise effort
    as its modes -- Pi, Grok, Kimi, DSH -- and ``mode_efforts`` takes those only
    when every mode id is a level name, never a permission or editor mode.
    """
    models = tuple(getattr(snapshot, "model_choices", ()) or ())
    efforts = tuple(getattr(snapshot, "effort_choices", ()) or ())
    if efforts:
        return AcpMenus(models, efforts, False)
    mode_efforts = getattr(snapshot, "mode_efforts", None)
    efforts = tuple(mode_efforts()) if callable(mode_efforts) else ()
    return AcpMenus(models, efforts, bool(efforts))


def agent_meta(cfg: Any, *, snapshot: Any = None) -> AgentMeta:
    """The advertised capabilities of one agent config, any kind.

    "Stateful" means reusing an instance handle continues that agent's
    conversation instead of starting a fresh one, and it is always read from the
    mechanism that would have to deliver it -- never from a wish:

    - ``builtin``: always true. The mechanism is raven's own replay of the stored
      message list (``instance_state.py``), which it owns end to end for an
      in-process loop, so there is no endpoint-specific exception to make. Its
      other two capabilities are likewise structural: the loop runs here, so it
      reads this filesystem, and it reports usage and tool calls as it works
      (``raven_loop.py``), which is what ``live_progress`` advertises.
    - ``cli``: from ``resume_command``. The schema already forces the optional
      ``stateful`` field to agree with it.
    - ``acp``: from the reopening call the agent declared, recorded in a
      capability snapshot at registration -- ``loadSession`` or
      ``sessionCapabilities.resume``, since raven reopens a session with
      whichever of ``session/load`` and ``session/resume`` the agent answers
      (:func:`raven.acp_client.capabilities.reopens_sessions`). Neither alone
      decides: the three agents measured on 2026-09-07 report ``resume`` false
      while loading correctly, and DeepSeek Harness, measured 2026-11-09,
      declares no ``loadSession`` while resuming correctly. An acp config has no
      ``resume_command`` at all, so falling through to the cli rule would report
      every acp agent stateless -- which would strip the ``instance`` parameter
      out of the spawn schema entirely and make the DAG pre-check reject any
      graph that shares a handle.
    - ``openai``: from the config's ``stateful`` field, which defaults to true.
      The delivering mechanism here is raven's own replay of the stored message
      list (``raven/agent/subagent/instance_state.py``), which works against
      every endpoint -- so the mechanism cannot be what distinguishes them, and
      defaulting off would report a capability absent that is in fact present.
      What differs is whether a given endpoint is *meaningful* under replay, and
      that is a fact about the endpoint no probe can reach: mirothinker, for
      one, ignores a system prompt entirely, so replaying a transcript at it
      continues nothing. A false is therefore an endpoint-specific exception a
      preset states, or the operator of a custom endpoint writes by hand; the
      declaration is the only available carrier of a fact raven cannot discover.

    ``machine`` is read off every kind the same way: an entry of any kind that
    names one runs there -- a cli one through the machine's Raven node, an
    openai one through a tunnel to it -- and a built-in row's is cleared by its
    schema, so the roster's tag, the registry's lane gate and the dispatch
    never disagree about where a row runs.

    ``snapshot`` is the already-loaded snapshot for this config, for callers
    handling a batch. Omitted, it is read from the store -- so a caller that
    knows nothing about ACP (the spawn manager, the DAG tool) needs no change.

    Defined once here because three callers derive it -- the spawn manager, the
    DAG tool's roster, and the DAG capability pre-check -- and a split definition
    would let them disagree.
    """
    kind = getattr(cfg, "kind", None)
    if kind == "builtin":
        return AgentMeta(
            getattr(cfg, "name", "") or "",
            getattr(cfg, "description", "") or "",
            True,
            True,
            True,
            getattr(cfg, "owns", None) or "",
            (),
            bool(getattr(cfg, "owns_watched_work", False)),
        )
    modes: tuple[Any, ...] = ()
    menus = AcpMenus((), (), False)
    if kind == "acp":
        if snapshot is None:
            snapshot = acp_snapshot_for(cfg)
        from raven.acp_client.capabilities import mode_effort_choices, reopens_sessions

        # The same reading ``AcpAgentBackend.is_stateful`` makes, so the roster
        # never offers a handle the backend would open fresh every turn.
        stateful = snapshot is not None and reopens_sessions(snapshot)
        # Measured, never declared: the menu offered has to be the one the agent
        # serves, or the model is handed a mode the agent then refuses.
        modes = tuple(getattr(snapshot, "available_modes", ()) or ())
        # Same rule, same reason, for the model and effort menus: the menu
        # offered has to be the one the agent serves, or a reader is handed a
        # value the agent then refuses.
        menus = acp_menus(snapshot)
        if getattr(cfg, "raven_model", None) is not None and getattr(snapshot, "stale", False):
            menus = AcpMenus(menus.models, (), False)
            if mode_effort_choices(modes):
                modes = ()
    elif kind == "openai":
        stateful = bool(getattr(cfg, "stateful", True))
    else:
        stateful = bool(getattr(cfg, "resume_command", None))
    machine = str(getattr(cfg, "machine", None) or "")
    return AgentMeta(
        getattr(cfg, "name", "") or "",
        getattr(cfg, "description", "") or "",
        stateful,
        # An agent on another machine reads that machine's disk, so a path here
        # means nothing to it however its kind would otherwise answer.
        bool(getattr(cfg, "reads_local_files", True)) and not machine,
        # Only the acp transport carries a live event stream. This is a fact about
        # the transport, not about the agent, so it is read from `kind` rather
        # than from anything the agent or the operator says.
        kind == "acp",
        getattr(cfg, "owns", None) or "",
        modes,
        bool(getattr(cfg, "owns_watched_work", False)),
        menus.models,
        machine,
        menus.efforts,
        menus.effort_via_modes,
    )


# Agents already reported as running on an edited launch config, so the notice
# below is printed once per change rather than once per dispatch.
_STALE_SNAPSHOT_SEEN: set[tuple[str, str]] = set()


def session_mcp_delivered(*, session_mcp: bool, snapshot: Any, machine: str | None = None) -> bool:
    """Whether a granted server would actually reach this agent's session.

    The one predicate behind two questions that must not answer differently: what
    a dispatch delivers, and what the playbook generator is told an agent can
    take. Advertising an attachment the dispatch then withholds is worse than
    advertising none -- the generated work order assumes a capability the run
    deliberately does not have, and the degrade is silent by design.

    ``session_mcp`` is the peer's own property, resolved by
    :func:`~raven.agent.subagent.presets.session_mcp_for`; ``snapshot`` carries
    the transitional half. Both are spelled out in
    ``AcpAgentBackend._session_mcp_refused``, which is the reader for why each
    exists and why only one of them is temporary. The host opens a Unix socket
    or an authenticated loopback endpoint: a local row connects its bridge,
    and a row on a ``machine`` has the node carry frames to the same endpoint.
    """
    if not session_mcp:
        return False
    if snapshot is None or snapshot.session_mcp:
        return True
    return "raven" not in (getattr(snapshot, "agent_name", "") or "").lower()


def session_mcp_effective(cfg: Any, *, snapshot: Any = None) -> bool:
    """:func:`session_mcp_delivered` for a config, reading its snapshot if needed.

    ``snapshot`` is passed by a caller that already loaded one, so a roster build
    does not read the store twice per row.
    """
    if snapshot is None:
        snapshot = acp_snapshot_for(cfg)
    return session_mcp_delivered(
        session_mcp=session_mcp_for(cfg), snapshot=snapshot, machine=getattr(cfg, "machine", None)
    )


def acp_snapshot_for(cfg: Any) -> Any:
    """The stored capability snapshot for one acp config, or ``None``.

    Reads the store on every call rather than caching: the setters that need it
    run at startup and on a config hot-apply, so the cost is a small JSON read a
    handful of times, and a cache here would be the thing that keeps serving a
    stale "stateless" after a verify has already fixed it.

    A snapshot measured against an older launch config is taken rather than
    ignored -- see ``SnapshotStore.load`` for why -- and named in the log, since
    the alternative is a capability quietly disappearing with nothing anywhere
    connecting it to the edit that caused it.
    """
    from raven.acp_client.capabilities import SnapshotStore, reopens_sessions

    name = getattr(cfg, "name", "") or ""
    try:
        snapshot = SnapshotStore().load([cfg], allow_stale=True).get(name)
    except Exception as exc:  # noqa: BLE001 - a missing snapshot is a degraded roster, not a crash
        logger.warning("acp capability snapshot read failed for {!r}: {}", name, exc)
        return None

    if snapshot is not None and snapshot.stale:
        seen = (name, snapshot.fingerprint)
        if seen not in _STALE_SNAPSHOT_SEEN:
            _STALE_SNAPSHOT_SEEN.add(seen)
            logger.warning(
                "acp agent {!r}: launch config changed since its capabilities were measured; "
                "still treating it as resume={} -- run a test to re-measure",
                name,
                reopens_sessions(snapshot),
            )
    return snapshot


def format_agent_listing(meta: Sequence[AgentMeta]) -> str:
    """Render the roster for a tool description.

    Shared by ``spawn`` and ``run_subagent_dag`` so the agent reads the same
    roster wherever it picks an agent. A blank description degrades to the bare
    name plus its tags; nameless entries are dropped.

    Every capability renders as an explicit tag, positive or negative, rather
    than only flagging the negative case: the model has to *confirm* an agent is
    stateful before reusing an ``instance`` handle, and "no tag" is indistinguishable
    from "the roster does not say".
    """
    parts: list[str] = []
    for entry in meta:
        if not entry.name:
            continue
        tags = ", ".join(
            (
                "stateful" if entry.stateful else "stateless",
                "local-files" if entry.reads_local_files else "no-local-files",
                "live-progress" if entry.live_progress else "no-progress",
                *((f"on machine {entry.machine}",) if entry.machine else ()),
            )
        )
        head = f"{entry.name} [{tags}]"
        parts.append(f"{head} ({entry.description})" if entry.description else head)
    return "; ".join(parts)


def enabled_agents(configs: Sequence[Any]) -> list[Any]:
    """The subset of agent configs the model may dispatch to.

    Lives here beside ``agent_meta`` and ``format_agent_listing``
    because this module owns how a config is presented to the model, and it is
    applied inside the two consumers rather than at their call sites: five paths
    hand a config list to those setters (three CLI entry points, the AgentLoop's
    construction, and its hot-apply), so filtering at the boundary would be five
    places to keep in step and the sixth would be written without it.

    ``enabled`` is the user's intent and is deliberately not derived from a probe.
    A roster that depended on a PATH lookup or a network call would let an agent
    vanish from the model's options mid-session, and the model would then plan
    around a roster that shrank underneath it -- worse than a spawn that fails
    with a clear error. Missing attribute counts as enabled, so a duck-typed
    caller cannot silently lose agents.
    """
    return [cfg for cfg in configs or [] if getattr(cfg, "enabled", True)]


# Pre-rename spellings. Kept because both are pure functions with call sites
# across the test suite, and a rename that also changes behaviour is a rename
# whose failures are hard to attribute.
third_party_agent_meta = agent_meta
enabled_third_party = enabled_agents


def lent_key_env(cfg: Any) -> dict[str, str]:
    """The variables carrying the keys ``cfg`` borrows from Raven, read from Raven's config now.

    Only a provider the preset reads a key for, and only one Raven holds a key
    for; anything else lends nothing rather than failing the start, and the
    agent then answers with its own credentials or its own refusal.
    """
    wanted = list(getattr(cfg, "lend_keys", None) or [])
    if not wanted:
        return {}
    from raven.config.self_surface import lookup, read_raw

    variables = lendable_keys(getattr(cfg, "preset", None))
    try:
        raw = read_raw()
    except (OSError, ValueError) as exc:
        logger.warning("subagent {!r}: Raven's config could not be read to lend its keys: {}", cfg.name, exc)
        return {}
    env: dict[str, str] = {}
    for provider in wanted:
        _, key = lookup(raw, f"providers.{provider}.apiKey")
        if provider in variables and isinstance(key, str) and key.strip():
            env[variables[provider]] = key.strip()
    return env


def build_third_party_backend(
    cfg: Any,
    *,
    registry: Any = None,
    timeout: int | None = None,
    ready_timeout_ms: int | None = None,
    pool: Any = None,
) -> SubagentBackend:
    """Build a third-party backend from a config object (duck-typed on ``kind``).

    Accepts ThirdPartyCliSubagentConfig / ThirdPartyOpenAISubagentConfig /
    ThirdPartyAcpSubagentConfig; each kind takes the machine its entry names,
    and runs there its own way.

    ``registry``, ``timeout`` and ``ready_timeout_ms`` override the config for one
    call and exist for the availability test in :mod:`raven.agent.subagent.probe`,
    which has to bound a run whose config declares no timeout and has to keep a
    stateful create's handle binding out of the user's real instance file. A caller
    that bounds the run has to bound the handshake too, or a preset declaring a
    longer readiness window than the caller's cap can only be cancelled from
    outside and never gets to say the agent never became ready. Building the
    backend here rather than in the probe keeps one field list: a duplicated one
    would drift the moment a field is added, and the test would then silently
    exercise a different command than a real spawn. ``registry`` is ignored for
    kind ``openai``, which has no session store.

    ``pool`` is the acp transport's equivalent of ``registry``: a caller whose
    turns must not disturb the roster's connections hands in one of its own.
    Ignored for every other kind, none of which pools anything.
    """
    kind = getattr(cfg, "kind", None)
    if kind == "cli":
        return CliAgentBackend(
            name=cfg.name,
            command=cfg.command,
            resume_command=cfg.resume_command,
            id_source=cfg.id_source,
            session_id_pattern=cfg.session_id_pattern,
            output_pattern=cfg.output_pattern,
            transcript_format=cfg.transcript_format,
            cwd=cfg.cwd,
            env=dict(cfg.env),
            timeout=cfg.timeout if timeout is None else timeout,
            max_output_chars=cfg.max_output_chars,
            registry=registry,
            mcps=cfg.mcps,
            allow_mcp_secrets=cfg.allow_mcp_secrets,
            machine=getattr(cfg, "machine", None),
            remote_cwd=getattr(cfg, "remote_cwd", None),
        )
    if kind == "acp":
        from raven.acp_client.acp_agent import AcpAgentBackend
        from raven.acp_client.capabilities import CapabilitySnapshot, snapshot_fingerprint

        snapshot = acp_snapshot_for(cfg)
        return AcpAgentBackend(
            name=cfg.name,
            command=cfg.command,
            cwd=cfg.cwd,
            # Nothing lent to an agent on another machine: the schema drops such
            # a key on load, and this keeps the two from disagreeing.
            env={
                **({} if getattr(cfg, "machine", None) or getattr(cfg, "raven_model", None) else lent_key_env(cfg)),
                **cfg.env,
            },
            ready_timeout_ms=cfg.ready_timeout_ms if ready_timeout_ms is None else ready_timeout_ms,
            timeout=cfg.timeout if timeout is None else timeout,
            max_output_chars=cfg.max_output_chars,
            snapshot=snapshot if isinstance(snapshot, CapabilitySnapshot) else None,
            capability_fingerprint=snapshot_fingerprint(cfg),
            registry=registry,
            mcps=cfg.mcps,
            allow_mcp_secrets=cfg.allow_mcp_secrets,
            session_mcp=session_mcp_for(cfg),
            pool=pool,
            machine=getattr(cfg, "machine", None),
            remote_cwd=getattr(cfg, "remote_cwd", None),
            preset=getattr(cfg, "preset", None),
            raven_model=getattr(cfg, "raven_model", None),
            gateway_config=cfg if getattr(cfg, "raven_model_transport", None) == "gateway" else None,
        )
    if kind == "openai":
        return OpenAIApiBackend(
            name=cfg.name,
            base_url=cfg.base_url,
            model=cfg.model,
            api_key=cfg.api_key,
            system_prompt=cfg.system_prompt,
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
            timeout=cfg.timeout if timeout is None else timeout,
            max_output_chars=cfg.max_output_chars,
            machine=getattr(cfg, "machine", None),
        )
    raise ValueError(f"unknown third-party subagent kind: {kind!r}")


__all__ = [
    "ABORTED_ACTION_RESULT",
    "IN_SUBAGENT_RUN",
    "AcpMenus",
    "AgentMeta",
    "SubagentActionAbortedError",
    "SubagentBackend",
    "acp_menus",
    "acp_snapshot_for",
    "agent_meta",
    "enabled_agents",
    "enabled_third_party",
    "format_agent_listing",
    "session_mcp_delivered",
    "session_mcp_effective",
    "third_party_agent_meta",
    "RavenLoopBackend",
    "CliAgentBackend",
    "OpenAIApiBackend",
    "build_subagent_prompt",
    "build_third_party_backend",
]
