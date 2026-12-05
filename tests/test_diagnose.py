import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from app.scenarios.diagnose import diagnose, fmt_money
from app.stand.client import StandClient
from stand_mock import server

FIX = json.loads(server.FIXTURES.read_text(encoding="utf-8"))


def mk(token):
    return StandClient(FIX[token]["msisdn"], base_url="http://stand", login="tester", password="secret-test",
                       transport=httpx.ASGITransport(app=server.app))


async def run(token):
    c = mk(token)
    try:
        return await diagnose_for(c)
    finally:
        await c.aclose()


async def diagnose_for(c):
    return diagnose(await c.get_billing(), await c.get_tariff_status())


@pytest.mark.parametrize("token", sorted(FIX))
def test_cause_8_of_8(token):
    server.reset()
    d = asyncio.run(run(token))
    assert d.cause == FIX[token]["expect_cause"]


def test_amounts():
    server.reset()
    d3 = asyncio.run(run("sub3"))   # 450 - 120.50 + 0.01
    assert d3.amount == Decimal("329.51") and fmt_money(d3.amount) == "329,51 ₽"
    assert {t[0] for t in d3.terms} >= {"абонплата", "баланс"}
    d5 = asyncio.run(run("sub5"))   # 37.40 + 10
    assert d5.amount == Decimal("47.40")
    assert d5.buttons[0]["params"]["amount"] == Decimal("47.40")


def test_order_top_down():
    server.reset()
    server.STATE["sub1"]["services"].append("2207")   # белые списки важнее охлаждения
    assert asyncio.run(run("sub1")).cause == 1
