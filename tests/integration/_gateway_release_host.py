"""Start or recover a synthetic dispatch in a disposable Host process."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from raven.acp_client import remote, remote_resume, remote_runs
from raven.acp_client.pool import AcpConnectionPool
from raven.agent.subagent.backends import build_third_party_backend
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.config import loader
from raven.config.schema import Config
from raven.node import bundle, client, protocol
from raven.node.model_gateway import ConfigApply, Device, RoutePlan
from raven.ops import remote_path
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy


async def main(home: Path, phase: str) -> None:
    settings = json.loads((home / "lab.json").read_text())
    target = remote.Machine("lab", "lab", {})
    device = Device("host", "instance-b", "lab")
    plan = RoutePlan(
        device,
        1,
        "opencode",
        "1.18.25",
        "gateway",
        "custom",
        "custom/demo",
        "demo",
        "demo",
        "chat",
        "chat",
        "https://models.invalid/v1",
        ("chat", "models"),
        ("tools", "streaming"),
        65536,
        4096,
    )
    directory = home / "model-gateway"
    keys = GatewayKeys(directory / "keys.sqlite3", authority_id=device.authority_id)
    section = {"apiBase": plan.endpoint, "models": ["demo"], "protocol": "chat"}
    if phase == "start":
        section["apiKey"] = input()
        keys.add(ProviderKeyPolicy("fixture", "custom", "owner", (device,), ("custom/demo",)))
        entry = {"catalogue": ConfigApply(device, 1, (plan,)).to_wire(), "local_tools": ["read"]}
        (directory / "host.json").write_text(json.dumps({"subject": "owner", "devices": [entry]}))
    config = Config.model_validate(
        {
            "providers": {"custom": section},
            "subagents": {
                "agents": [
                    {
                        **third_party_subagent_preset("opencode"),
                        "machine": "lab",
                        "remoteCwd": settings["work"],
                        "ravenModel": {"provider": "custom", "model": "custom/demo"},
                        "ravenModelTransport": "gateway",
                    }
                ]
            },
        }
    )
    loader.load_config = lambda *args, **kwargs: config
    remote.machine = lambda machine: target
    pool = AcpConnectionPool()
    link = client.NodePool(strict_host_key=True)
    remote_path.use_nodes(lambda: link)
    link._prepare = lambda machine: (
        target,
        home / "relay.log",
        settings["argv"],
        {"HOME": str(home), "PATH": os.defpath},
        bundle.install_name(),
    )
    agent = build_third_party_backend(config.subagents.agents[0], pool=pool)
    if phase == "start":
        confirm = client.ChannelEndpoint.confirm_prompt

        def accepted(endpoint, status):
            confirm(endpoint, status)
            assert status.status == "accepted"
            keys.pause_device(device)
            assert keys.gateway_status(device)["issuance_stopped"]
            (home / "accepted").touch()
            print("ACCEPTED", flush=True)

        client.ChannelEndpoint.confirm_prompt = accepted
        await agent.run(
            "Read proof.txt",
            task_id="dispatch",
            workspace=home,
            instance="instance",
            session_key="release",
            executor=None,
        )
        raise AssertionError("Host was expected to stop before the answer")

    keys.pause_device(device)
    (issue,) = (event for event in keys.audit() if event.action == "issue")
    grant = keys.issued(device, issue.dispatch_id)
    assert grant is not None
    if phase == "drop":
        original = link._call_node

        async def drop(node_id, node, method, params, **kwargs):
            if method in (protocol.USAGE_ACK, protocol.RESULT_ACK):
                (home / method.replace("/", "-")).touch()
                raise client.NodeError("simulated lost ACK")
            return await original(node_id, node, method, params, **kwargs)

        link._call_node = drop
    try:
        status = await link.dispatch_status("lab", grant.target, device=device)
        assert status.grant_status == "released" and status.status == "completed", status
        pending = remote_runs.pending()
        if phase == "drop":
            (run,) = pending
            answer = await remote_resume.pick_up(run, agent, pool=link)
            assert answer.status == "ok" and answer.reply.count("GW_RELEASE_OK") == 1, answer.status
            with (home / "displayed").open("x") as stream:
                stream.write("GW_RELEASE_OK")
            remote_runs.conclude(run)
        else:
            assert not pending
        if link._sync_tasks:
            await asyncio.gather(*list(link._sync_tasks))
        try:
            await link.sync_model_gateway("lab", device=device, keys=keys)
        except client.NodeError:
            if phase != "drop":
                raise
        assert (home / "displayed").read_text() == "GW_RELEASE_OK"
        events = keys.usage(device)
        assert [e.seq for e in events] == [1, 2]
        assert all(e.status == "completed" and e.usage.input_tokens == 4 and e.usage.output_tokens == 2 for e in events)
        assert len(keys.audit()) == 2
        assert bool(keys.pending_results(device)) == (phase == "drop")
        if phase == "confirm":
            try:
                await link.require_gateway_downgrade_ready("lab", device=device, keys=keys, config=config)
            except client.NodeError as exc:
                assert "migrate" in str(exc)
            else:
                raise AssertionError("A stored managed row must block downgrade")
            await link.require_gateway_downgrade_ready("lab", device=device, keys=keys, config=Config())
        print(phase, "result=1 usage=2 grants=1 released", flush=True)
    finally:
        await pool.close_all()
        await link.close_all()


if __name__ == "__main__":
    asyncio.run(main(Path(os.environ["RAVEN_HOME"]), sys.argv[1]))
