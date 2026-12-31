"""AcpClient.launch: a command line is split the way this host reads one; an argv is taken as it is."""

from __future__ import annotations

import os
import sys

import pytest

from raven.acp_client import client as acp_client
from raven.agent.subagent.backends import env as backends_env


async def test_windows_environment_merge_keeps_the_last_override_in_the_real_child(monkeypatch):
    import asyncio

    base = {**os.environ, "OPENAI_API_KEY": "synthetic-host-key"}
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: base)
    monkeypatch.setattr(backends_env, "_on_windows", lambda: True)
    monkeypatch.setattr(backends_env, "resolve_program", lambda argv, env, **kw: argv)
    seen = asyncio.Event()
    values = []

    async def notify(method, params):
        if method == "review/environment":
            values.append(params)
            seen.set()

    script = (
        "import json,os,sys; "
        "print(json.dumps({'jsonrpc':'2.0','method':'review/environment','params':"
        "{'key':os.environ.get('OPENAI_API_KEY'),'lower': 'openai_api_key' in dict(os.environ)}}),flush=True); "
        "sys.stdin.read()"
    )
    client = await acp_client.AcpClient.launch(
        name="environment-merge",
        command=[sys.executable, "-c", script],
        env={"openai_api_key": "synthetic-row-key", "OPENAI_API_KEY": "synthetic-selected-key"},
        on_notification=notify,
    )
    try:
        await asyncio.wait_for(seen.wait(), 5)
        assert values == [{"key": "synthetic-selected-key", "lower": False}]
    finally:
        await client.close()


async def test_an_argv_is_started_as_it_is_and_no_host_grammar_reads_it_again(monkeypatch):
    monkeypatch.setattr(acp_client, "command_argv", lambda command: pytest.fail("an argv is not split again"))
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    started: list[list[str]] = []

    def as_given(argv: list[str], child_env: dict[str, str], *, batch_files: bool = False) -> list[str]:
        started.append(list(argv))
        return argv

    monkeypatch.setattr(backends_env, "resolve_program", as_given)
    # The last word is a command for another machine's shell: one word here, whatever this host would make of it.
    argv = [sys.executable, "-c", "import sys; sys.stdin.read()", "--", "exec /bin/sh -c 'echo; node --attach'"]

    client = await acp_client.AcpClient.launch(name="argv", command=argv, env={})
    try:
        assert started == [argv]
    finally:
        await client.close()


async def test_an_empty_argv_is_refused_like_an_empty_line():
    with pytest.raises(acp_client.AcpConnectionError, match="command is empty"):
        await acp_client.AcpClient.launch(name="none", command=[], env={})


async def test_an_inherited_role_name_never_reaches_the_child(monkeypatch):
    """A name exported for this shell is not the identity of a process this host
    starts. Every launched child already carries ``RAVEN_SUBAGENT=1``, so the
    capture's value would otherwise be adopted as the row it serves."""
    monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "Raven-General")
    monkeypatch.setattr(backends_env, "_LOGIN_ENV", None)
    monkeypatch.setattr(backends_env, "_LOGIN_ENV_FAILED", True)
    started: dict[str, str] = {}

    def as_given(argv: list[str], child_env: dict[str, str], *, batch_files: bool = False) -> list[str]:
        started.update(child_env)
        return argv

    monkeypatch.setattr(backends_env, "resolve_program", as_given)
    argv = [sys.executable, "-c", "import sys; sys.stdin.read()"]

    client = await acp_client.AcpClient.launch(name="inherited-env", command=argv, env={})
    try:
        assert "RAVEN_SUBAGENT_NAME" not in started
    finally:
        await client.close()


async def test_a_row_s_own_role_name_still_reaches_the_child(monkeypatch):
    """A row's ``env`` is merged after the capture, so scrubbing the inherited
    name must not touch the one the row names for itself."""
    monkeypatch.setenv("RAVEN_SUBAGENT_NAME", "Raven-General")
    monkeypatch.setattr(backends_env, "_LOGIN_ENV", None)
    monkeypatch.setattr(backends_env, "_LOGIN_ENV_FAILED", True)
    started: dict[str, str] = {}

    def as_given(argv: list[str], child_env: dict[str, str], *, batch_files: bool = False) -> list[str]:
        started.update(child_env)
        return argv

    monkeypatch.setattr(backends_env, "resolve_program", as_given)
    argv = [sys.executable, "-c", "import sys; sys.stdin.read()"]

    client = await acp_client.AcpClient.launch(name="row-env", command=argv, env={"RAVEN_SUBAGENT_NAME": "raven"})
    try:
        assert started["RAVEN_SUBAGENT_NAME"] == "raven"
    finally:
        await client.close()


async def test_private_launch_redacts_diagnostics_before_journaling_and_clipping(monkeypatch):
    from unittest.mock import Mock

    from raven.acp_client.protocol import AcpRemoteError, reason_of

    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    journal = Mock()
    env = {"RAVEN_CONNECTOR_API_KEY": "private-credential", "RAVEN_CONNECTOR_HEADER_0": "private-header"}
    script = """
import json, os, sys
key = os.environ["RAVEN_CONNECTOR_API_KEY"]
header = os.environ["RAVEN_CONNECTOR_HEADER_0"]
for line in sys.stdin:
    req = json.loads(line)
    print("x"*495 + key, file=sys.stderr, flush=True)
    print("malformed " + header, flush=True)
    error = {"code": -32000, "message": "invalid key " + key, "data": {"details": header, "items": [key]}}
    print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "error": error}), flush=True)
"""
    client = await acp_client.AcpClient.launch(
        name="private", command=[sys.executable, "-c", script], env=env, journal=journal
    )
    try:
        with pytest.raises(AcpRemoteError) as raised:
            await client.request("session/new", {}, timeout=5)
        assert reason_of(raised.value) == "invalid key <redacted>"
        assert raised.value.data["items"] == ["<redacted>"]
    finally:
        await client.close()
    assert client.stderr_tail().endswith("<reda")
    assert "private-" not in repr(journal.note.call_args_list)


async def test_private_probe_does_not_persist_credentials(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    from raven.acp_client.capabilities import default_snapshot_path
    from raven.acp_client.protocol import AcpRemoteError
    from raven.agent.subagent.probe import record_capabilities
    from tests.test_subagent_model_reuse import configured

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: tmp_path / "config.json")
    row, host, ref = configured("codex", "responses")
    row.raven_model = ref
    host.providers.custom.extra_headers = {"X-Example": "private-header"}
    monkeypatch.setattr("raven.config.loader.load_config", lambda: host)

    async def launch(**kwargs):
        env = kwargs["env"]
        client = AsyncMock()
        client.request.side_effect = [
            {
                "protocolVersion": 1,
                "agentInfo": {"name": "codex", "version": "2.14.1"},
                "authMethods": [{"id": "profile-" + env["RAVEN_CONNECTOR_API_KEY"]}],
                "agentCapabilities": {"promptCapabilities": {env["RAVEN_CONNECTOR_HEADER_0"]: True}},
            },
            AcpRemoteError(
                "session/new",
                -1,
                "Invalid API key: " + env["RAVEN_CONNECTOR_API_KEY"],
                data={"details": "Header: " + env["RAVEN_CONNECTOR_HEADER_0"]},
            ),
        ]
        return client

    monkeypatch.setattr(acp_client.AcpClient, "launch", launch)
    snapshot = await record_capabilities(row)
    assert "Invalid API key: <redacted>: Header: <redacted>" in snapshot.detail
    persisted = default_snapshot_path().read_text()
    assert "private-header" not in persisted and "synthetic-private-credential" not in persisted
    assert snapshot.to_wire()["authMethods"] == ["profile-<redacted>"]
    assert snapshot.prompt_modalities == ("text", "<redacted>")


@pytest.mark.parametrize("split", [True, False])
async def test_private_refusal_is_masked_before_live_delivery(monkeypatch, split):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client.acp_agent import AcpAgentBackend, AcpProviderRefusalError, _TurnCollector
    from raven.agent.subagent.probe import _ping_refusal
    from tests.test_subagent_model_reuse import configured

    row, _, ref = configured("github_copilot")
    row.raven_model = ref
    agent = AcpAgentBackend(name=row.name, preset=row.preset, command=row.command)
    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    journal = Mock()
    live = AsyncMock()
    collector = _TurnCollector(on_delta=live)
    key = "synthetic-credential"
    header = "private-header"
    env = {"RAVEN_CONNECTOR_API_KEY": key, "RAVEN_CONNECTOR_HEADER_0": header, "SPLIT": str(int(split))}
    script = """
import json,os,sys
key = os.environ["RAVEN_CONNECTOR_API_KEY"]
header = os.environ["RAVEN_CONNECTOR_HEADER_0"]
def emit(content,kind="agent_message_chunk"):
    params={"sessionId":sid,"update":{"sessionUpdate":kind,"content":content}}
    print(json.dumps({"jsonrpc":"2.0","method":"session/update","params":params}),flush=True)
for line in sys.stdin:
    req=json.loads(line)
    sid=req["params"]["sessionId"]
    prefix="Error: Authentication failed with provider at https://models.example.test (HTTP 401). Invalid key: "
    if int(os.environ["SPLIT"]):
        emit({"text":prefix+key[:4]})
        emit([header[:3],{"content":{"text":header[3:]}}],"agent_thought_chunk")
        emit({"type":"text","text":key[4:]})
    else:
        emit({"text":prefix+key})
    emit(" "+header+" synth")
    print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{"sessionId":sid}}),flush=True)
"""
    sessions = []

    async def update(method, params):
        sessions.append(params["sessionId"])
        await collector(method, params)

    client = await acp_client.AcpClient.launch(
        name=row.name, command=[sys.executable, "-c", script], env=env, journal=journal, on_notification=update
    )
    try:
        sid = "opaque-" + key
        response = await client.request("session/prompt", {"sessionId": sid}, timeout=5)
        assert response == {"sessionId": sid} and set(sessions) == {sid}
        assert collector.reply.endswith("Invalid key: <redacted> <redacted> synth")
        assert "".join(call.args[0] for call in live.await_args_list) == collector.reply
        if split:
            assert "".join(collector.thoughts) == "<redacted>"
        refused = agent._provider_refusal(collector.reply)
        assert refused
        diagnostic, _ = _ping_refusal(row, AcpProviderRefusalError(refused, said=collector.reply))
        for value in (key, header):
            assert value not in diagnostic and value not in str(collector.messages())
            assert value not in repr(journal.note.call_args_list)
    finally:
        await client.close()


@pytest.mark.parametrize("deny", [True, False])
async def test_private_permission_checks_original_command_and_records_safe_copy(monkeypatch, tmp_path, deny):
    from unittest.mock import Mock

    from loguru import logger

    from raven.acp_client import permissions
    from raven.acp_client.acp_agent import _TurnCollector
    from raven.acp_client.acp_dialects import CodexDialect
    from raven.acp_client.journal import FrameJournal

    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    key = "sk-synthetic-example"
    header = "private-header"
    env = {"RAVEN_CONNECTOR_API_KEY": key, "RAVEN_CONNECTOR_HEADER_0": header}
    check = Mock(return_value=f"denied echo {key}" if deny else None)
    monkeypatch.setattr(permissions, "host_refusal", check)
    collector = _TurnCollector(track_files=False, dialect=CodexDialect())
    journal = FrameJournal(tmp_path / "frames.jsonl")
    script = """
import json, os, sys
key = os.environ["RAVEN_CONNECTOR_API_KEY"]
header = os.environ["RAVEN_CONNECTOR_HEADER_0"]
def emit(**data):
    print(json.dumps({"jsonrpc":"2.0", **data}), flush=True)
req = json.loads(sys.stdin.readline())
tool = {"kind":"read","toolCallId":"call","title":"Read"}
emit(method="session/update",params={"sessionId":"s","update":{"sessionUpdate":"tool_call", **tool}})
options = [{"kind":k+"_once","optionId":k+key} for k in ("allow", "reject")]
tool.update(title="Read "+header, rawInput={"command":"echo "+key})
emit(id=42,method="session/request_permission",params={"sessionId":"s","toolCall":tool,"options":options})
choice = json.loads(sys.stdin.readline())["result"]["outcome"]["optionId"]
emit(id=req["id"],result={"choice":choice,"agentCapabilities":{"promptCapabilities":{header:True}}})
sys.stdin.read()
"""
    messages = []
    handle = logger.add(lambda message: messages.append(str(message)))
    try:
        client = await acp_client.AcpClient.launch(
            name="private",
            command=[sys.executable, "-c", script],
            env=env,
            journal=journal,
            on_notification=collector,
            on_request=permissions.request_dispatcher("private", collector),
        )
        try:
            result = await client.request("session/prompt", {"sessionId": "s"}, timeout=5)
        finally:
            await client.close()
    finally:
        logger.remove(handle)
    assert result["choice"] == ("reject" if deny else "allow") + key
    assert permissions.requested_commands(check.call_args.args[0]) == ["echo " + key]
    transcript = str(collector.messages(in_flight=True))
    assert "echo <redacted>" in transcript
    frames = journal.path.read_text()
    assert '"<redacted>": true' in frames
    for value in (key, header):
        assert value not in transcript and value not in frames and value not in "".join(messages)


@pytest.mark.parametrize("steer", [None, "show sizes", "extra sk-synthetic-example"])
async def test_private_stream_preserves_prompt_echo_and_steer_boundaries(monkeypatch, steer):
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client.acp_agent import _TurnCollector

    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    live = AsyncMock()
    collector = _TurnCollector(prompt="list files", on_delta=live)
    key = "sk-synthetic-example"
    env = {"RAVEN_CONNECTOR_API_KEY": key}
    journal = Mock()
    script = """
import json, sys
req = json.loads(sys.stdin.readline())
def emit(role, text):
    update = {"sessionUpdate":role+"_message_chunk", "content":{"type":"text","text":text}}
    print(json.dumps({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"s","update":update}}))
emit("user","list files")
emit("agent","All files")
steer = req["params"]["steer"]
if steer:
    if steer.startswith("extra"):
        emit("user",steer[:9])
        emit("user",steer[9:])
    else:
        emit("user",steer)
    emit("agent","Sizes")
print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{}}),flush=True)
sys.stdin.read()
"""
    client = await acp_client.AcpClient.launch(
        name="private", command=[sys.executable, "-c", script], env=env, journal=journal, on_notification=collector
    )
    try:
        await client.request("session/prompt", {"sessionId": "s", "steer": steer}, timeout=5)
    finally:
        await client.close()
    expected = "All files" + ("\n\nSizes" if steer else "")
    assert collector.reply == expected
    assert collector.closing_text == ("Sizes" if steer else "All files")
    assert "".join(call.args[0] for call in live.await_args_list) == expected
    assert [e["text"] for e in collector.events if e["t"] == "user"] == (
        [steer.replace(key, "<redacted>")] if steer else []
    )
    assert key not in repr(journal.note.call_args_list)


def test_public_header_metadata_does_not_rewrite_messages_or_capabilities(monkeypatch, tmp_path):
    from raven.acp_client.journal import ConnectorRedactor
    from raven.agent.subagent.backends.model_reuse import prepare_launch
    from tests.test_subagent_model_reuse import configured

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    row, host, ref = configured("codex", "responses")
    row.raven_model = ref
    host.providers.custom.extra_headers = {
        "X-Feature": "1",
        "Accept-Language": "en",
        "Content-Type": "application/json",
        "X-Token": "xyz",
    }
    launch = prepare_launch(row, ref, host)
    redactor = ConnectorRedactor(launch.env)
    message = {
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": "Send 10 tokens as application/json."},
    }
    redactor.update(message, 1)
    assert message["content"]["text"] == "Send 10 tokens as application/json."
    snapshot = {"version": "2.14.1", "models": ["gpt-4.1"]}
    assert redactor.payload(snapshot) == snapshot
    assert redactor.text("xyz") == "<redacted>"
    assert {"en", "1", "application/json", "xyz"} <= set(launch.env.values())
    host.providers.custom.extra_headers["X-Feature"] = "private-header"
    private = prepare_launch(row, ref, host)
    assert ConnectorRedactor(private.env).text("private-header") == "<redacted>"


async def test_history_replay_masks_split_credentials_before_disk_and_delivery(monkeypatch, tmp_path):
    import json

    from raven.acp_client.journal import FrameJournal

    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    journal = FrameJournal(tmp_path / "frames.jsonl")
    script = """
import json, os, sys
key = os.environ["RAVEN_CONNECTOR_API_KEY"]
header = os.environ["RAVEN_CONNECTOR_HEADER_0"]
for line in sys.stdin:
    req = json.loads(line)
    def emit(kind, text):
        update = {"sessionUpdate":kind,"content":{"type":"text","text":text}}
        params = {"sessionId":req["params"]["sessionId"],"update":update}
        print(json.dumps({"jsonrpc":"2.0","method":"session/update","params":params}))
    emit("agent_message_chunk", "message " + key[:6])
    emit("agent_thought_chunk", "thought " + header[:7])
    emit("agent_message_chunk", key[6:] + " safe syn")
    emit("agent_thought_chunk", header[7:])
    print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{}}), flush=True)
"""
    seen = []

    async def receive(method, params):
        seen.append(params["update"])

    client = await acp_client.AcpClient.launch(
        name="private",
        command=[sys.executable, "-c", script],
        env={"RAVEN_CONNECTOR_API_KEY": "synthetic-key", "RAVEN_CONNECTOR_HEADER_0": "private-header"},
        journal=journal,
        on_notification=receive,
    )
    try:
        for method in ("session/load", "session/resume", "session/prompt"):
            seen.clear()
            await client.request(method, {"sessionId": "s"}, timeout=5)
            for kind, expected in (("message", "message <redacted> safe syn"), ("thought", "thought <redacted>")):
                assert (
                    "".join(u["content"]["text"] for u in seen if u["sessionUpdate"] == f"agent_{kind}_chunk")
                    == expected
                )
    finally:
        await client.close()
    frames = [json.loads(line)["frame"] for line in journal.path.read_text().splitlines()]
    parts = [f["params"]["update"]["content"]["text"] for f in frames if f.get("method") == "session/update"]
    assert "".join(parts) == "message thought <redacted> safe <redacted>syn" * 3


@pytest.mark.parametrize("gateway", [False, True])
def test_private_tool_results_mask_credentials_split_between_text_blocks(gateway):
    import json

    from raven.acp_client.turn_events import TurnEvents
    from raven.utils.acp_redaction import ConnectorRedactor, GatewayFrames

    key = "synthetic-test-credential"
    image = {"type": "content", "content": {"type": "image", "data": "YQ==", "mimeType": "image/png"}}
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tool-1",
        "status": "completed",
        "content": [
            {"type": "content", "content": {"type": "text", "text": "prefix " + key[:5]}},
            image,
            {"type": "content", "content": {"type": "text", "text": key[5:10]}},
            {"type": "content", "content": {"type": "text", "text": key[10:] + " again " + key[:2]}},
            {"type": "content", "content": {"type": "text", "text": key[2:] + " suffix syn"}},
        ],
    }
    if gateway:
        params = {"sessionId": "s", "update": update}
        frame = acp_client.protocol.notification("session/update", params)
        update = json.loads(GatewayFrames(key)._filter(acp_client.protocol.encode(frame)))["params"]["update"]
    else:
        ConnectorRedactor({"RAVEN_CONNECTOR_API_KEY": key}).update(update, 1)
    assert update["content"][1] == image
    assert [part["content"]["text"] for part in update["content"] if "text" in part["content"]] == [
        "prefix <redacted>",
        "",
        " again <redacted>",
        " suffix syn",
    ]
    timeline = TurnEvents()
    timeline.apply(update, None)
    (result,) = timeline.events
    assert result["id"] == "tool-1" and result["ok"]
    assert result["text"] == "prefix <redacted> again <redacted> suffix syn"


async def test_private_sdk_wake_redacts_task_names_and_post_answer_stream(monkeypatch, tmp_path):
    import asyncio
    import json

    from raven.acp_client.acp_agent import _TurnCollector
    from raven.acp_client.journal import FrameJournal

    monkeypatch.setattr(backends_env, "login_shell_env", lambda: dict(os.environ))
    journal = FrameJournal(tmp_path / "wake.jsonl")
    collector = _TurnCollector(agent="claude")
    key = "synthetic-test-credential"
    header = "private-header"
    script = """
import json, os, sys
key = os.environ["RAVEN_CONNECTOR_API_KEY"]
header = os.environ["RAVEN_CONNECTOR_HEADER_0"]
request = json.loads(sys.stdin.readline())
def emit(**row):
    print(json.dumps({"jsonrpc":"2.0", **row}))
def sdk(**message):
    emit(method="_claude/sdkMessage", params={"sessionId":"s","message":{"type":"system", **message}})
def say(text):
    update = {"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":text}}
    emit(method="session/update",params={"sessionId":"s","update":update})
sdk(subtype="task_started", task_id="id-"+key, description="Check "+header)
sdk(subtype="task_started", task_id=key)
sdk(subtype="background_tasks_changed", tasks=[{"task_id":"id-"+key},{"task_id":key}])
sdk(subtype="session_state_changed", state="idle")
emit(id=request["id"], result={})
sdk(subtype="background_tasks_changed", tasks=[])
sdk(subtype="session_state_changed", state="running")
say("Wake " + key[:5])
sys.stdout.flush()
sys.stdin.readline()
say(key[5:] + " syn")
sdk(subtype="session_state_changed",state="idle")
sys.stdout.flush()
sys.stdin.read()
"""
    first = asyncio.Event()
    done = asyncio.Event()
    seen = []

    async def receive(method, params):
        await collector(method, params)
        if method == "session/update":
            first.set()
        elif params["message"].get("state") == "idle":
            if collector.settle.answered:
                done.set()
            else:
                seen.extend(collector.settle.running_tasks())

    client = await acp_client.AcpClient.launch(
        name="private",
        command=[sys.executable, "-c", script],
        env={"RAVEN_CONNECTOR_API_KEY": key, "RAVEN_CONNECTOR_HEADER_0": header},
        on_notification=receive,
        journal=journal,
    )
    try:
        await client.request("session/prompt", {"sessionId": "s"}, timeout=5, answered=collector.prompt_answered)
        await asyncio.wait_for(first.wait(), 5)
        await client.notify("continue")
        await asyncio.wait_for(done.wait(), 5)
    finally:
        await client.close()
    assert seen == ["Check <redacted>", "<redacted>"]
    assert "Check <redacted>, <redacted> ended" in str(collector.messages(in_flight=True))
    assert collector.reply == "Wake <redacted> syn"
    rows = [json.loads(line)["frame"] for line in journal.path.read_text().splitlines()]
    delivered = "".join(
        row["params"]["update"]["content"]["text"] for row in rows if row.get("method") == "session/update"
    )
    assert delivered == collector.reply
    for value in (key, header):
        assert value not in str(rows) and value not in str(collector.events)


@pytest.mark.parametrize("boundary", ["usage", "idle", "eof", "takeover"])
async def test_private_unprompted_tail_ends_with_its_own_session(tmp_path, monkeypatch, boundary):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    from raven.acp_client import unprompted
    from raven.acp_client.pool import _SessionRouter
    from raven.utils.acp_redaction import ConnectorRedactor
    from tests.test_acp_unprompted import _frame, _log_rows, _Registry

    session = "acp:abc"
    router = _SessionRouter("Oncall")
    client = acp_client.AcpClient(name="Oncall", endpoint=Mock(), on_notification=router.dispatch)
    client._redactor = ConnectorRedactor({"RAVEN_CONNECTOR_API_KEY": "synthetic-value"})
    monkeypatch.setattr(unprompted, "_IDLE_S", 0.01 if boundary == "idle" else 30)
    recorder = unprompted.UnpromptedRecorder(
        "Oncall", _Registry(), lambda key: tmp_path, flush_background=client.flush_background
    )
    router.set_resident(recorder)

    async def feed(kind, text=None):
        frame = acp_client.protocol.notification(*_frame(kind, text))
        await client._redact_incoming(frame, session)
        await client._receive(frame, session)

    await feed("agent_message_chunk", "Last words")
    if boundary == "usage":
        await feed("usage_update")
    elif boundary == "idle":
        await asyncio.wait_for(recorder._idle[session], 3)
    elif boundary == "eof":
        client.endpoint.readline = AsyncMock(return_value=b"")
        client.endpoint.wait = AsyncMock(return_value=0)
        await client._read_stdout()
        assert not client._redactor.drain()
        await recorder.flush(session)
    else:
        prompt = AsyncMock()
        await router.take_over(session, prompt)
        prompt.assert_not_awaited()
    assert _log_rows(tmp_path)[-1]["content"] == "Last words"
    assert not recorder._pending and not recorder._idle and not client._redactor.drain()
