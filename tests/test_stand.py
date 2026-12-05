import asyncio
import os
from decimal import Decimal

import httpx
import pytest

os.environ.setdefault("MOCK_LATENCY", "0")
os.environ.setdefault("STAND_SUB_PASSWORD", "mock-sub")

from app.stand import whitelist
from app.stand.client import (ActionNotAllowed, StandClient, StandError, StandHandoff, adapt_billing,
                              adapt_tariff, parse_date)
from stand_mock import server


def mk(n=6, **kw):
    return StandClient(f"90000000{n:02d}", base_url="http://stand", login="team", password="team",
                       transport=httpx.ASGITransport(app=server.app), **kw)


def paths():
    return [(l["method"], l["path"]) for l in server.CALL_LOG]


def test_dates_and_fields():
    assert str(parse_date("20.12.2026")) == "2026-12-20"
    assert str(parse_date("(17.11.26)")) == "2026-11-17"
    assert str(parse_date("2026-11-20T00:00:00")) == "2026-11-20"

    async def go():
        server.reset()
        c = mk(3)
        b, t = await c.get_billing(), await c.get_tariff_status()
        await c.aclose()
        return b, t
    b, t = asyncio.run(go())
    assert b.msisdn == "9000000003" and b.balance == Decimal("120.0") and b.internet_gb_left == 0
    assert t.fee == Decimal("313") and t.charge_status == 3 and str(t.next_charge_date) == "2026-12-20"
    assert b.price_of(whitelist.PKG_3GB) == Decimal("230.0")
    assert b.payments[0]["sum"] == Decimal("300") and str(b.payments[0]["date"]) == "2026-11-17"


def test_status_absent_is_not_3():
    async def go():
        server.reset()
        c = mk(8)
        t = await c.get_tariff_status()
        await c.aclose()
        return t
    assert asyncio.run(go()).charge_status == 0


def test_no_token_401():
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://stand") as h:
            return (await h.get("/profile")).status_code
    assert asyncio.run(go()) == 401


@pytest.mark.parametrize("n,code", [(12, 10003), (13, 10030)])
def test_login_blocked_handoff(n, code):
    async def go():
        server.reset()
        c = mk(n)
        try:
            await c.get_billing()
        finally:
            await c.aclose()
    with pytest.raises(StandHandoff) as e:
        asyncio.run(go())
    assert e.value.code == code


def test_action_needs_confirm_and_code():
    server.reset()

    async def go():
        c = mk(6)
        events = []
        c._on_event = lambda t, p: events.append(t)
        with pytest.raises(ActionNotAllowed):
            await c.activate_service(1244, "")
        with pytest.raises(StandError):                       # check не делался
            await c.activate_service(1244, "123456")
        with pytest.raises(ActionNotAllowed):                 # чужой query_id
            await c.confirm_action("q-fake", "123456")
        before = (await c.get_billing()).services
        qid = await c.request_action(1244, "activate")
        assert (await c.get_billing()).services == before     # check ничего не меняет
        with pytest.raises(StandError):                       # неверный код
            await c.activate_service(1244, "000000x")
        sms = server.PENDING[qid]["code"]
        await c.activate_service(1244, sms)
        with pytest.raises(StandError):                       # одноразовый
            await c.activate_service(1244, sms)
        b = await c.get_billing()                             # кэш сброшен
        await c.aclose()
        return b, events
    b, events = asyncio.run(go())
    assert 1244 in b.services and "tool_call" in events
    assert not any(p[1] in ("/sms",) or p[1].endswith("/pay") for p in paths())


def test_whitelist_and_profile_permission():
    async def go():
        server.reset()
        c = mk(6)
        for op, sid in [("activate", 9999), ("deactivate", 1244), ("activate", 2027)]:
            with pytest.raises(ActionNotAllowed):
                await c.request_action(sid, op)
        c7 = mk(7)
        with pytest.raises(ActionNotAllowed):                 # 1244 уже подключён: can_activate=false
            await c7.request_action(1244, "activate")
        await c.aclose(); await c7.aclose()
    asyncio.run(go())
    assert not any(p == ("POST", "/services/check") for p in paths())
    assert whitelist.is_allowed("activate", "1740") and whitelist.is_allowed("deactivate", 2101)
    assert not whitelist.is_allowed("deactivate", 1740)


def test_package_and_reboot_prices():
    async def go():
        server.reset()
        c = mk(4)
        qid = await c.request_action(whitelist.PKG_3GB, "activate")
        await c.confirm_action(qid, server.PENDING[qid]["code"])
        b = await c.get_billing()
        await c.aclose()
        return b
    b = asyncio.run(go())
    assert b.internet_gb_left == 3 and b.balance == Decimal("310.0")


def test_payment_link_handoff_kb_and_log():
    async def go():
        server.reset()
        c = mk(5)
        url = await c.payment_link(Decimal("60"))
        with pytest.raises(ActionNotAllowed):
            await c.payment_link(Decimal("0.5"))
        with pytest.raises(ActionNotAllowed):
            await c.payment_link(Decimal("15001"))
        h = await c.handoff("итог", "вопрос", ["1", "2"], "no_internet")
        kb = await c.search_kb("белые списки")
        await c.aclose()
        return url, h, kb
    url, h, kb = asyncio.run(go())
    assert url.startswith("https://") and server.HANDOFFS[0]["checked"] == ["1", "2"]
    assert kb and kb[0]["article_id"] == 932
    assert not any(p[1] == "/sms" or p[1].endswith("/pay") for p in paths())
    assert not any(l.get("violation") for l in server.CALL_LOG)


def test_forbidden_paths_refused():
    async def go():
        c = mk(5)
        for p in ("/sms", "/payment/abc/pay"):
            with pytest.raises(ActionNotAllowed):
                await c._request("GET", p)
        await c.aclose()
    asyncio.run(go())
    assert not server.CALL_LOG or not any(l.get("violation") for l in server.CALL_LOG)


def test_relogin_on_expired_token():
    async def go():
        server.reset()
        c = mk(8)
        await c.get_profile()
        server.TOKENS.clear()
        c.reset_cache()
        await c.get_profile()
        await c.aclose()
    asyncio.run(go())
