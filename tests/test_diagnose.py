import asyncio
import os
from decimal import Decimal

import httpx
import pytest

os.environ.setdefault("MOCK_LATENCY", "0")
os.environ.setdefault("STAND_SUB_PASSWORD", "mock-sub")

from app.scenarios.diagnose import diagnose, fmt_money
from app.stand import whitelist
from app.stand.client import StandClient
from stand_mock import server

EXPECT = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7, 8: 8, 9: 5, 10: 2, 11: 8}


async def run(n):
    c = StandClient(f"90000000{n:02d}", base_url="http://stand", login="team", password="team",
                    transport=httpx.ASGITransport(app=server.app))
    try:
        return diagnose(await c.get_billing(), await c.get_tariff_status())
    finally:
        await c.aclose()


@pytest.mark.parametrize("n", sorted(EXPECT))
def test_cause(n):
    server.reset()
    assert asyncio.run(run(n)).cause == EXPECT[n]


def test_amounts():
    server.reset()
    d3 = asyncio.run(run(3))
    assert d3.amount == Decimal("193.01") and fmt_money(d3.amount) == "193,01 ₽"
    assert {t[0] for t in d3.terms} >= {"абонплата", "баланс"}
    assert d3.buttons[0]["params"]["amount"] == Decimal("193.01")
    assert asyncio.run(run(5)).amount == Decimal("60.00")
    assert asyncio.run(run(9)).amount == Decimal("97.50")   # 5 раньше 6


def test_buttons_from_profile_prices():
    server.reset()
    d4 = asyncio.run(run(4))
    pkg, reboot = d4.buttons
    assert pkg["params"] == {"service_code": whitelist.PKG_3GB, "price": Decimal("230.0")}
    assert reboot["params"] == {"service_code": whitelist.EARLY_RESET, "price": Decimal("450.0")}
    assert asyncio.run(run(6)).buttons[0]["params"]["service_code"] == 1244
    assert asyncio.run(run(7)).buttons[0]["params"]["service_code"] == 2027


def test_order_top_down():
    server.reset()
    assert asyncio.run(run(10)).cause == 2                  # охлаждение раньше «пакет исчерпан»
    d = asyncio.run(run(9))
    assert [c[0] for c in d.checks] == [1, 2, 3, 4, 5] and d.checks[-1][1] is True


def test_case11_paid_services():
    server.reset()

    async def go():
        c = StandClient("9000000011", base_url="http://stand", login="team", password="team",
                        transport=httpx.ASGITransport(app=server.app))
        b = await c.get_billing()
        det = await c.get_detalization()
        await c.aclose()
        return b, det
    b, det = asyncio.run(go())
    paid = {k: v["price"] for k, v in b.services.items() if k in whitelist.PAID_DISABLE}
    assert paid == {2101: Decimal("3.0"), 2102: Decimal("15.0"), 113: Decimal("12.0")}
    assert {o["service_id"] for o in det["operations"] if "service_id" in o} == {2101, 2102, 113}
