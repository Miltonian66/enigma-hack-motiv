import asyncio
import json

import httpx
import pytest

from app.stand.client import ActionNotAllowed, StandClient, StandError
from stand_mock import server

FIX = json.loads(server.FIXTURES.read_text(encoding="utf-8"))


def mk(token="sub6", **kw):
    return StandClient(FIX[token]["msisdn"], base_url="http://stand", login="tester", password="secret-test",
                       transport=httpx.ASGITransport(app=server.app), **kw)


def test_basic_auth_required():
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://stand") as h:
            return (await h.post("/get_billing", json={})).status_code
    assert asyncio.run(go()) == 401


def test_action_needs_sms_code():
    server.reset()

    async def go():
        c = mk()
        events = []
        c._on_event = lambda t, p: events.append(t)
        with pytest.raises(ActionNotAllowed):
            await c.activate_service("1244", "")
        with pytest.raises(StandError):                       # код не выдан
            await c.activate_service("1244", "123456")
        await c.check_service_available("activate", "1244")
        with pytest.raises(StandError):                       # неверный код
            await c.activate_service("1244", "000000x")
        sms = server.PENDING[FIX["sub6"]["msisdn"]]["code"]
        await c.get_billing()
        await c.activate_service("1244", sms)
        with pytest.raises(StandError):                       # одноразовый
            await c.activate_service("1244", sms)
        b = await c.get_billing()                             # кэш сброшен
        await c.aclose()
        return b, events
    b, events = asyncio.run(go())
    assert "1244" in b.services and "tool_call" in events


def test_whitelist_blocks_unknown():
    async def go():
        c = mk()
        with pytest.raises(ActionNotAllowed):
            await c.check_service_available("activate", "9999")
        with pytest.raises(ActionNotAllowed):
            await c.deactivate_service("1244", "123456")
        await c.aclose()
    asyncio.run(go())


def test_log_and_cache_and_msisdn():
    server.reset()

    async def go():
        c = mk("sub3")
        await c.get_billing(); await c.get_billing(); await c.get_tariff_status()
        await c.aclose()
        return c.calls
    calls = asyncio.run(go())
    assert [x["cache_hit"] for x in calls] == [False, True, False]
    log = server.CALL_LOG
    assert [l["method"] for l in log] == ["get_billing", "get_tariff_status"]
    assert all(l["msisdn"] == FIX["sub3"]["msisdn"] for l in log)
    assert not any(l["method"] in ("activate_service", "deactivate_service", "check_service_available", "payment_link") for l in log)
