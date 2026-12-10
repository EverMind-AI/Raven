"""RPC method handlers, one module per domain.

Each module exposes a ``register_<domain>_methods()`` helper; the umbrella
:func:`register_aligned_methods` calls every one of them, so a dispatcher
built by any spawn path (the TUI wrapper, ``raven serve``, ``raven acp``)
answers the same method set. The wire schema ``rpc-schema/openrpc.json`` is
the list of record for that set; ``tests/test_rpc_registration.py`` pins the
registered names against it, including the stub names that answer -32012 and
the declared names that answer -32601.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from raven.rpc.methods._stubs import register_stub_methods
from raven.rpc.methods.agent_plugins import register_agent_plugins_methods
from raven.rpc.methods.approval import register_approval_methods
from raven.rpc.methods.browser import register_browser_methods
from raven.rpc.methods.bugreport import register_bugreport_methods
from raven.rpc.methods.cli_dispatch import register_cli_methods
from raven.rpc.methods.clipboard import register_clipboard_methods
from raven.rpc.methods.command_dispatch import register_command_dispatch_methods
from raven.rpc.methods.commands import register_commands_methods
from raven.rpc.methods.config import register_config_methods
from raven.rpc.methods.confirm import register_confirm_methods
from raven.rpc.methods.console import register_console_methods
from raven.rpc.methods.dag import register_dag_methods
from raven.rpc.methods.delegation import register_delegation_methods
from raven.rpc.methods.harness import register_harness_methods
from raven.rpc.methods.import_sync import register_import_methods
from raven.rpc.methods.imported import register_imported_methods
from raven.rpc.methods.input import register_input_methods
from raven.rpc.methods.instances import register_instance_methods
from raven.rpc.methods.knowledge import register_knowledge_methods
from raven.rpc.methods.machines import register_machines_methods
from raven.rpc.methods.memory import register_memory_methods
from raven.rpc.methods.model import register_model_methods
from raven.rpc.methods.playbooks import register_playbooks_methods
from raven.rpc.methods.plughub import register_plughub_methods
from raven.rpc.methods.question import register_question_methods
from raven.rpc.methods.reload import register_reload_methods
from raven.rpc.methods.session import register_session_methods
from raven.rpc.methods.setup import register_setup_methods
from raven.rpc.methods.shell import register_shell_methods
from raven.rpc.methods.skillhub import register_skillhub_methods
from raven.rpc.methods.skills import register_skills_methods
from raven.rpc.methods.slash_routing import register_slash_routing_methods
from raven.rpc.methods.subagent import register_subagent_methods
from raven.rpc.methods.subagents import register_subagents_methods
from raven.rpc.methods.system import register_system_methods
from raven.rpc.methods.tasks import register_tasks_methods
from raven.rpc.methods.terminal import register_terminal_methods
from raven.rpc.methods.trajectory import register_trajectory_methods
from raven.rpc.methods.trajectory_export import register_trajectory_export_methods
from raven.rpc.methods.turn import (
    register_session_interrupt_method,
    register_turn_methods,
)

if TYPE_CHECKING:
    from raven.rpc.approval_broker import ApprovalBroker
    from raven.rpc.confirm_broker import ConfirmBroker
    from raven.rpc.credential_broker import CredentialBroker
    from raven.rpc.dispatcher import Dispatcher
    from raven.rpc.errors import RpcError
    from raven.rpc.methods.session import AgentLoopFactory
    from raven.rpc.question_broker import QuestionBroker
    from raven.rpc.subscriptions import SubscriptionEmitter
    from raven.spine.scheduler import Scheduler


def register_aligned_methods(
    dispatcher: "Dispatcher",
    *,
    emitter: "SubscriptionEmitter | None" = None,
    agent_loop_factory: "AgentLoopFactory | None" = None,
    approval_broker: "ApprovalBroker | None" = None,
    credential_broker: "CredentialBroker | None" = None,
    confirm_broker: "ConfirmBroker | None" = None,
    question_broker: "QuestionBroker | None" = None,
    scheduler: "Scheduler | None" = None,
    turn_ids: "dict[str, str] | None" = None,
    direct_targets: "dict[str, dict[str, str]] | None" = None,
    build_error: "RpcError | None" = None,
    send_frame: "Any" = None,
    default_channel: str = "tui",
    live_usages: "dict[str, dict[str, Any]] | None" = None,
    linked_turn_id: Callable[[str], str | None] | None = None,
) -> None:
    """Register every aligned RPC handler on a dispatcher.

    Used by every spawn path (the TUI wrapper, ``raven serve``, ``raven acp``),
    so one registration point keeps them from drifting.

    ``emitter`` and the build_rpc_spine bundle (``scheduler`` / ``turn_ids`` /
    ``build_error``) are forwarded to :func:`register_turn_methods` — when
    ``emitter`` is ``None`` the ``turn.*`` group is skipped (the demo runner
    path that does not own a streaming subscription channel still works without
    them); ``agent_loop_factory`` is forwarded to the session methods.
    ``confirm_broker`` is forwarded to :func:`register_confirm_methods`;
    ``approval_broker`` gates the shell approval response surface so callers
    without an interactive broker do not expose an unusable approval method.
    ``default_channel`` is stamped on every turn ``turn.send`` submits and must
    match the channel the delivery outlet was registered under.
    """
    register_system_methods(dispatcher)
    register_aligned_methods_except_system(
        dispatcher,
        emitter=emitter,
        agent_loop_factory=agent_loop_factory,
        approval_broker=approval_broker,
        credential_broker=credential_broker,
        confirm_broker=confirm_broker,
        question_broker=question_broker,
        scheduler=scheduler,
        turn_ids=turn_ids,
        direct_targets=direct_targets,
        build_error=build_error,
        send_frame=send_frame,
        default_channel=default_channel,
        live_usages=live_usages,
        linked_turn_id=linked_turn_id,
    )


def register_aligned_methods_except_system(
    dispatcher: "Dispatcher",
    *,
    emitter: "SubscriptionEmitter | None" = None,
    agent_loop_factory: "AgentLoopFactory | None" = None,
    approval_broker: "ApprovalBroker | None" = None,
    credential_broker: "CredentialBroker | None" = None,
    confirm_broker: "ConfirmBroker | None" = None,
    question_broker: "QuestionBroker | None" = None,
    scheduler: "Scheduler | None" = None,
    turn_ids: "dict[str, str] | None" = None,
    direct_targets: "dict[str, dict[str, str]] | None" = None,
    build_error: "RpcError | None" = None,
    send_frame: "Any" = None,
    default_channel: str = "tui",
    ensure_stack: "Callable[[], Awaitable[bool]] | None" = None,
    live_usages: "dict[str, dict[str, Any]] | None" = None,
    linked_turn_id: Callable[[str], str | None] | None = None,
) -> None:
    """Register every aligned RPC handler EXCEPT system.* on a dispatcher.

    The production path (``tui_commands.run_subprocess_with_rpc``) wraps
    ``system.hello`` to latch a handshake event, so it must register
    ``system.{hello,ping,version}`` by hand before delegating the rest of
    the registration here. This helper exists so the production path stays
    in lock-step with the umbrella — any future ``register_*_methods``
    helper added to this module is picked up automatically by production,
    eliminating the registration-drift bug where new handlers worked in
    the demo runner but not in ``raven tui`` subprocess.
    """
    register_cli_methods(dispatcher, confirm_broker=confirm_broker)
    register_setup_methods(dispatcher)
    register_import_methods(dispatcher)
    register_reload_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_config_methods(dispatcher, agent_loop_factory=agent_loop_factory, ensure_stack=ensure_stack)
    register_subagent_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_subagents_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_instance_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_dag_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_tasks_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_session_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_terminal_methods(dispatcher)
    register_stub_methods(dispatcher)
    # model.{options,save_key,disconnect,add_model,remove_model,endpoints,
    # add_endpoint,remove_endpoint}: real handlers
    # must come AFTER register_stub_methods (Dispatcher.register raises on
    # duplicate; the stub group no longer owns these names).
    register_model_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    # harness-command-catalog-dynamic: real ``commands.catalog`` handler;
    # MUST come after ``register_stub_methods`` because the stub list dropped
    # its ``commands.catalog`` entry, and ``Dispatcher.register`` raises on
    # duplicate registration rather than last-wins — keeping this here means
    # the stub group has already finished before we register the real one.
    register_commands_methods(dispatcher)
    # slash.exec / session.status / complete.{slash,path} — must
    # come AFTER register_stub_methods so session.status's real handler
    # supersedes the (now-removed) hermes-only stub entry.
    register_slash_routing_methods(dispatcher, confirm_broker=confirm_broker)
    # The group ui-tui calls but nothing ever backed, so each came back -32601.
    # None of these names is in the stub table, so ordering against
    # ``register_stub_methods`` does not matter -- but they must stay after it
    # for the same reason the two groups above do, if one is ever stubbed.
    register_delegation_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_shell_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_skills_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_clipboard_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_input_methods(dispatcher)
    register_command_dispatch_methods(
        dispatcher,
        agent_loop_factory=agent_loop_factory,
        confirm_broker=confirm_broker,
    )
    # Not gated on ``emitter`` unlike the rest of turn.*: the legacy Ctrl+C path
    # needs no subscription channel, and gating it would leave exactly the
    # configurations that still use it on -32601.
    register_session_interrupt_method(dispatcher, scheduler=scheduler, linked_turn_id=linked_turn_id)
    # Unlike generic stubs, approval.respond is a capability-bearing endpoint.
    # Register it only when this gateway owns an interactive approval broker.
    if approval_broker is not None:
        register_approval_methods(dispatcher, approval_broker=approval_broker)
    # credential.{submit,skip,pending} write a secret, so like approval.respond
    # they exist only where a broker that owns open requests does.
    if credential_broker is not None:
        from raven.rpc.methods.credential import register_credential_methods

        register_credential_methods(dispatcher, credential_broker=credential_broker)
    # turn.{send,subscribe,unsubscribe,cancel}. The handlers
    # need a SubscriptionEmitter to push streaming events; when the caller
    # has not built one (demo runner / production path pre-wire) we skip
    # registration so the dispatcher returns -32601 instead of crashing
    # mid-call. Both the umbrella and the production path forward the same
    # ``emitter`` kwarg, so parity holds whether or not it is passed.
    if emitter is not None:
        register_turn_methods(
            dispatcher,
            emitter=emitter,
            agent_loop_factory=agent_loop_factory,
            scheduler=scheduler,
            turn_ids=turn_ids,
            direct_targets=direct_targets,
            build_error=build_error,
            # A message typed while an ask_user question waits answers it.
            question_broker=question_broker,
            # Must equal the channel ``build_rpc_spine`` registered its outlet
            # under; ``turn.py`` documents that a mismatch drops the reply.
            default_channel=default_channel,
            live_usages=live_usages,
            linked_turn_id=linked_turn_id,
        )
    # confirm.respond — needs a ConfirmBroker to resolve the pending
    # confirm future. Gated like turn.*: when no broker is supplied (demo
    # runner / drift test) the method is skipped so umbrella-vs-production
    # parity holds whether or not the broker is passed.
    if confirm_broker is not None:
        register_confirm_methods(dispatcher, confirm_broker=confirm_broker)
    # clarify.respond — needs a QuestionBroker to resolve the pending ask_user
    # future. Gated like confirm.*: skipped when no broker is supplied, so
    # umbrella-vs-production parity holds whether or not it is passed.
    if question_broker is not None:
        register_question_methods(dispatcher, question_broker=question_broker)
    # ext.list / cron.* / settings.* / channels.status / fs.* — the extension,
    # schedule, settings and workspace surface. Fresh namespaces, so they do
    # not collide with the stub group, and the loop factory is optional: a
    # transport without one still gets the read-only handlers.
    register_console_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    # memory.* — a read-only view onto the memory engine, which shipped
    # without an RPC surface. (A matching subagent.* view waits for the
    # transcript writer that would give it anything to list.)
    register_memory_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_trajectory_methods(dispatcher)
    register_trajectory_export_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_bugreport_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    # imported.* plus the guard that keeps every write off an Imported Session.
    register_imported_methods(dispatcher)
    register_harness_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_knowledge_methods(dispatcher)
    # playbooks.* -- read-only view of the two-layer playbook library, so the
    # page can list what is stored and read one whole spec. Registered
    # unconditionally: the library is files on disk, with no engine behind it.
    register_playbooks_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    # skillhub.* / plughub.* / plug.* — the catalogue half of two things raven
    # already runs: skills (memory_engine.skill_forge) and plugins
    # (raven.plugins). Registered unconditionally so a network failure reads as a
    # handler error a caller can show, not as -32601.
    register_skillhub_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_plughub_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    register_agent_plugins_methods(dispatcher, agent_loop_factory=agent_loop_factory)
    # browser.* — the reader's half of the page the agent's browser tools
    # drive. Registered unconditionally: browser.state is what tells a caller
    # the optional extra is missing, so it has to answer even then. The
    # streaming half (browser.watch) needs the transport's notification sink;
    # a transport without one simply has no live view.
    register_browser_methods(dispatcher, send_frame=send_frame)
    # machines.* -- the Agent Hub's machines tab over the machine registry,
    # the same registry ``raven ops connection`` keeps. Registered
    # unconditionally: the registry is a file, and the node pool is the
    # process's own.
    register_machines_methods(dispatcher)


__all__ = [
    "register_aligned_methods",
    "register_aligned_methods_except_system",
    "register_system_methods",
    "register_cli_methods",
    "register_commands_methods",
    "register_setup_methods",
    "register_import_methods",
    "register_reload_methods",
    "register_config_methods",
    "register_subagent_methods",
    "register_subagents_methods",
    "register_instance_methods",
    "register_dag_methods",
    "register_console_methods",
    "register_knowledge_methods",
    "register_machines_methods",
    "register_memory_methods",
    "register_playbooks_methods",
    "register_agent_plugins_methods",
    "register_plughub_methods",
    "register_session_methods",
    "register_skillhub_methods",
    "register_terminal_methods",
    "register_stub_methods",
    "register_model_methods",
    "register_slash_routing_methods",
    "register_turn_methods",
    "register_session_interrupt_method",
    "register_delegation_methods",
    "register_shell_methods",
    "register_skills_methods",
    "register_clipboard_methods",
    "register_input_methods",
    "register_command_dispatch_methods",
    "register_approval_methods",
    "register_browser_methods",
    "register_confirm_methods",
    "register_question_methods",
]
