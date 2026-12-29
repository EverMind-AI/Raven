"""Exercise disconnected model traffic and result replay with a synthetic Chat agent."""

from __future__ import annotations

import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Requires a POSIX node daemon and Linux loopback source binding", allow_module_level=True)

from tests.integration.model_gateway_harness import GatewayLab, read_rows

pytestmark = pytest.mark.integration


@pytest.fixture
async def lab(tmp_path):
    async with GatewayLab(tmp_path).running() as running:
        yield running


@pytest.mark.parametrize(
    ("stage", "requests_before", "tools_before"),
    [
        ("accepted", 0, 0),
        ("stream", 1, 0),
        ("tool", 1, 1),
        ("final", 2, 1),
    ],
)
async def test_node_finishes_while_host_is_down(lab, stage, requests_before, tools_before):
    provider = lab.provider
    tools = lab.workspace / "tools.jsonl"
    async with lab.dispatch(stage) as host:
        assert len(provider.requests) == requests_before
        assert len(read_rows(tools)) == tools_before
    assert host.returncode == 0
    lab.resume()
    assert await lab.finish() == [{"accepted": True}, {"answer": "proof received"}]
    usage = read_rows(lab.workspace / "usage.jsonl")
    assert [event["usage"] for event in usage] == [
        {"input_tokens": 10, "output_tokens": 4},
        {"input_tokens": 20, "output_tokens": 4},
    ]
    assert [peer for peer, _ in provider.requests] == ["127.0.0.2", "127.0.0.2"]
    first, second = [body for _, body in provider.requests]
    assert first["model"] == second["model"] == "demo-text-1"
    assert second["messages"][-1] == {"role": "tool", "tool_call_id": "call-proof", "content": lab.proof}
    assert read_rows(tools) == ["call-proof"]

    dropped = await lab.restart_host(drop_ack=True)
    recovered = await lab.restart_host()
    for report in (dropped, recovered):
        assert report["replayed"] == 1 and report["received"] == 2
        assert report["results"] == {"2": {"answer": "proof received"}}
        assert list(report["usage"].values()) == usage
    assert (dropped["after"], dropped["through"]) == (1, 0)
    assert (recovered["after"], recovered["through"]) == (2, 2)
    caught_up = await lab.restart_host()
    assert caught_up["replayed"] == caught_up["received"] == 0
    assert len(provider.requests) == 2
    assert read_rows(tools) == ["call-proof"]


@pytest.mark.parametrize(("fault", "error"), [(401, "http_401"), (429, "http_429"), ("partial", "incomplete_stream")])
async def test_provider_failure_is_recorded_without_tool_or_retry(lab, fault, error):
    lab.provider.failure = fault
    async with lab.dispatch("accepted"):
        pass
    lab.resume()
    assert (await lab.finish(expected_rc=1))[-1] == {"error": error}
    assert len(lab.provider.requests) == 1
    assert read_rows(lab.workspace / "tools.jsonl") == []
    (event,) = read_rows(lab.workspace / "usage.jsonl")
    assert event["status"] == "failed" and event["usage"] is None


@pytest.mark.parametrize("disconnect_host", [False, True])
async def test_provider_network_loss_after_tool_is_independent_of_host(lab, disconnect_host):
    async with lab.dispatch("tool") as host:
        await lab.provider.site.stop()
        if not disconnect_host:
            lab.resume()
            frames = await lab.finish(expected_rc=1)
            assert host.returncode is None
    if disconnect_host:
        lab.resume()
        frames = await lab.finish(expected_rc=1)
    assert frames[-1] == {"error": "provider_unreachable"}
    assert len(lab.provider.requests) == 1
    assert read_rows(lab.workspace / "tools.jsonl") == ["call-proof"]
    assert [event["status"] for event in read_rows(lab.workspace / "usage.jsonl")] == ["completed", "failed"]
