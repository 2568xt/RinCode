"""Real Gateway assembly with a held AgentLoop adapter and a local outlet."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from rincode.cli import _gateway_spine
from rincode.cli._gateway_spine import ChannelTurnSubmitter, build_gateway
from rincode.cli.gateway_commands import _health_handler
from rincode.spine import (
    AdmissionLimits,
    ChatType,
    Origin,
    SchedulerOverloadedError,
    Source,
    TurnOutcome,
    TurnRequest,
    Usage,
)


class HoldingAgent:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []
        self.finished = 0

    async def run_turn(self, req, emit, drain, *, stream, **kwargs):
        self.calls.append((req, drain))
        self.started.set()
        await self.release.wait()
        return TurnOutcome(usage=Usage(0, 0, 0), explicit_reply=False)

    def _notify_turn_complete(self):
        self.finished += 1


def _req(cid, origin=Origin.USER):
    return TurnRequest(
        origin=origin,
        source=Source(channel="test", chat_id=cid, sender_id="private", chat_type=ChatType.DM),
        text="sensitive contents",
        conversation=cid,
    )


def _gateway(limits):
    agent = HoldingAgent()
    channel = SimpleNamespace(name="test", send=AsyncMock())
    return agent, channel, build_gateway(agent, {"test": channel}, limits=limits)


async def test_user_gets_one_busy_reply_and_stop_can_still_clear_a_full_conversation(monkeypatch):
    clock = [1.0]
    monkeypatch.setattr(_gateway_spine, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    agent, channel, (scheduler, hub, _, sources, close) = _gateway(AdmissionLimits(user=3, conversation=2))
    inbound = ChannelTurnSubmitter(scheduler, hub)
    try:
        req = _req("private-1")
        await inbound.submit(req)
        await agent.started.wait()
        await inbound.submit(req)
        for _ in range(100):
            await inbound.submit(req)
        await hub.wait_idle("test")
        channel.send.assert_awaited_once()
        recipient, content = channel.send.await_args.args
        assert recipient == req.source.chat_id and "未进入队列" in content and "/stop" in content
        assert req.text not in content
        assert len(agent.calls) == 1 and inbound.notices_suppressed == 99
        assert scheduler.admission_snapshot()["rejected"]["conversation"] == 100
        clock[0] += 5
        await inbound.submit(req)
        await hub.wait_idle("test")
        assert channel.send.await_count == 2
        assert scheduler.cancel_conversation("private-1") == 2
        async with asyncio.timeout(2):
            while scheduler.has_pending_or_running("private-1"):
                await asyncio.sleep(0)
        assert not sources and agent.finished == 1
        agent.release.set()
        assert await scheduler.submit(req).result() is not None
    finally:
        await close()
    assert scheduler.admission_snapshot()["lanes"] == 0


async def test_busy_notice_budget_and_stalled_outlet_do_not_consume_runner_slots():
    agent, channel, (scheduler, hub, _, _, close) = _gateway(AdmissionLimits(user=1))
    inbound = ChannelTurnSubmitter(scheduler, hub)
    try:
        await inbound.submit(_req("in-progress"))
        await agent.started.wait()
        for i in range(50):
            await inbound.submit(_req(str(i)))
        await hub.wait_idle("test")
        assert channel.send.await_count == 8
        assert inbound.notices_suppressed == 42
        held = asyncio.Event()
        stalled = ChannelTurnSubmitter(scheduler, SimpleNamespace(dispatch=lambda _: held.wait()))
        async with asyncio.timeout(2):
            await stalled.submit(_req("other"))
        assert stalled.notices_suppressed == 1
        assert scheduler.admission_snapshot()["outstanding"] == {"user": 1, "system": 0}
    finally:
        await close()


async def _get(port, path):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
        await writer.drain()
        header, body = (await reader.read()).split(b"\r\n\r\n", 1)
        assert f"Content-Length: {len(body)}".encode() in header
        return header, json.loads(body)
    finally:
        writer.close()
        await writer.wait_closed()


async def test_loopback_metrics_show_both_pools_without_exposing_source_or_lane_keys():
    agent, _, (scheduler, hub, _, _, close) = _gateway(AdmissionLimits(user=1, system=1))
    inbound = ChannelTurnSubmitter(scheduler, hub)
    try:
        await inbound.submit(_req("private-user"))
        await agent.started.wait()
        scheduler.submit(_req("private-cron", Origin.CRON))
        with pytest.raises(SchedulerOverloadedError, match="system"):
            scheduler.submit(_req("private-agent", Origin.SUBAGENT))
        await inbound.submit(_req("private-other"))
        server = await asyncio.start_server(
            partial(_health_handler, snapshot=scheduler.admission_snapshot), "127.0.0.1", 0
        )
        port = server.sockets[0].getsockname()[1]
        async with server:
            _, health = await _get(port, "/health")
            assert health == {"status": "ok"}
            header, data = await _get(port, "/health/scheduler")
            assert b"200 OK" in header and b"no-store" in header
            assert data["outstanding"] == {"user": 1, "system": 1}
            assert data["rejected"] == {"user": 1, "system": 1, "conversation": 0}
            assert data["lanes"] == 2
            assert "private" not in json.dumps(data) and "sensitive" not in json.dumps(data)
            header, data = await _get(port, "/health/scheduler/unknown")
            assert b"404" in header and "outstanding" not in data
    finally:
        await close()
