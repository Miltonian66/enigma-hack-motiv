"""Мок стенда: генератор абонентов, admin-API, сбои, воспроизводимость задержек.
Генератор сверяется с файлами фикстур (НЕ через app.scenarios.diagnose)."""
import asyncio
import json
import os
import time
from pathlib import Path

import httpx
import pytest

os.environ.setdefault("MOCK_LATENCY", "0")
os.environ.setdefault("STAND_SUB_PASSWORD", "mock-sub")

from stand_mock import profile_gen, server

FIX = Path(server.FIXTURES) / "profiles"
LOCAL = ("127.0.0.1", 50000)


def fixture(n):
    return json.loads((FIX / f"90000000{n:02d}_profile.json").read_text(encoding="utf-8"))


def key_fields(p):
    b = p["billing"]
    return {
        "balance": b["balance"][0]["sum"],
        "abon": p["roaming"]["tariff"]["constructor"]["abon"],
        "status_id": p["roaming"].get("status_id"),
        "packs": {r["unit_id"]: (r["volume"], r["nominal"]) for r in b["resourcePack"]},
        "service_ids": sorted(s["id"] for s in b["services"]["service"]),
        "own_ids": sorted(s["id"] for s in b["services"]["ownTariffService"]),
        "regional": p["regional_restriction"],
        "limit": p["payment_limit"],
        "catalog": [(a["id"], a["price_rub"], a["period"], a["is_active"], a["can_activate"], a["can_deactivate"])
                    for a in p["available_services"]],
        "categories": {c["id"]: c["sum"] for c in p["detalization"]["categories"]},
        "ops": sorted((o["type"], o["category_id"], o["price"], o.get("service_id")) for o in p["detalization"]["operations"]),
        "fee_dates": sorted(o["date"] for o in p["detalization"]["operations"] if o["type"] == "fee" and "service_id" not in o),
        "tariff": b["tariff"]["tariffPlan"],
        "payments": b["payment"],
        "region": p["owner"]["region"],
        "charge_date": p["roaming"]["charge_date"],
    }


@pytest.mark.parametrize("n", range(1, 12))
def test_generator_matches_fixture(n):
    got = profile_gen.build(profile_gen.params_for_fixture(n), f"90000000{n:02d}")
    assert key_fields(got) == key_fields(fixture(n))
    assert got["owner"]["msisdn"] == f"90000000{n:02d}"


def test_generator_deterministic_and_partial():
    a = profile_gen.build({"balance": 5, "seed": 7}, "9100000001")
    assert a == profile_gen.build({"balance": 5, "seed": 7}, "9100000001")
    assert a["billing"]["balance"][0]["sum"] == 5.0
    base = profile_gen.build({}, "9100000002")
    assert key_fields(base) == key_fields(fixture(8))          # пустые params = «всё в норме»
    with pytest.raises(ValueError):
        profile_gen.build({"nope": 1})
    with pytest.raises(ValueError):
        profile_gen.build({"login": "x"})


def test_generator_invariants():
    p = profile_gen.build({"fee": 1000, "paid_services": [2101, {"id": 3001, "name": "Тест", "price": 9, "period": "в сутки"}],
                           "noise_ops": 10, "blocked_services": [1244], "payment_limit_left": 100, "payments": 3,
                           "fee_charged_this_month": False})
    ops = p["detalization"]["operations"]
    for c in p["detalization"]["categories"]:
        assert c["sum"] == round(sum(o["price"] for o in ops if o["category_id"] == c["id"]), 2)
    cat = {a["id"]: a for a in p["available_services"]}
    assert cat[1249]["price_rub"] == 1000.0 and p["roaming"]["tariff"]["constructor"]["abon"] == "1000"
    assert cat[2101]["is_active"] and cat[3001]["price_rub"] == 9.0 and not cat[113]["is_active"]
    assert p["payment_limit"] == {"limit_rub": 15000.0, "topped_up_rub": 14900.0, "left_rub": 100.0}
    assert len(p["billing"]["payment"]) == 3 and len(ops) >= 10
    assert next(s for s in p["billing"]["services"]["service"] if s["id"] == 1244)["is_blocked"] is True
    assert sum(1 for o in ops if o["type"] == "fee" and "service_id" not in o) == 2   # без «этого месяца»


# ---------- HTTP ----------

def run(coro_fn, client=LOCAL):
    async def go():
        server.reset()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app, client=client),
                                     base_url="http://mock") as c:
            return await coro_fn(c)
    return asyncio.run(go())


async def login(c, user, password="mock-sub"):
    return await c.post("/oauth/token", auth=("team", "team"),
                        data={"grant_type": "password", "username": user, "password": password})


async def token(c, user):
    r = await login(c, user)
    assert r.status_code == 200, r.text
    return r.json()


def bearer(t):
    return {"Authorization": f"Bearer {t['access_token']}"}


def test_admin_create_get_delete_and_login():
    async def go(c):
        r = await c.post("/_admin/subscribers", json={"params": {"balance": -10, "charge_unpaid": True}})
        assert r.status_code == 200
        m = r.json()["msisdn"]
        assert 9100000000 <= int(m) < 9100001000
        m2 = (await c.post("/_admin/subscribers", json={"params": {}})).json()["msisdn"]
        assert m2 != m
        g = (await c.get(f"/_admin/subscribers/{m}")).json()
        assert g["profile"]["billing"]["balance"][0]["sum"] == -10.0 and g["profile"]["roaming"]["status_id"] == 3
        t = await token(c, m)
        prof = (await c.get("/profile", headers=bearer(t))).json()
        assert prof["owner"]["msisdn"] == m
        assert (await c.post("/_admin/subscribers", json={"params": {"zzz": 1}})).status_code == 422
        assert (await c.delete(f"/_admin/subscribers/{m}")).status_code == 200
        assert (await c.get("/profile", headers=bearer(t))).status_code == 401
        assert (await login(c, m)).status_code == 400
        assert (await c.get(f"/_admin/subscribers/{m}")).status_code == 404
    run(go)


def test_login_modes():
    async def go(c):
        for mode, st, code in (("blocked_10003", 403, 10003), ("corporate_10030", 403, 10030),
                               ("not_found", 400, 10110), ("wrong_password", 400, 10110)):
            m = (await c.post("/_admin/subscribers", json={"params": {"login": mode}})).json()["msisdn"]
            r = await login(c, m)
            assert (r.status_code, r.json()["code"]) == (st, code), mode
    run(go)


def test_reset_clears_dynamic_and_faults():
    async def go(c):
        m = (await c.post("/_admin/subscribers", json={"params": {}})).json()["msisdn"]
        await c.post("/_admin/faults", json={"method": "/profile", "status": 500})
        assert (await c.post("/_reset")).status_code == 200
        assert (await c.get("/_admin/faults")).json() == {"faults": []}
        assert (await login(c, m)).status_code == 400
        assert (await login(c, "9000000008")).status_code == 200
    run(go)


def test_fault_status_count():
    async def go(c):
        t = await token(c, "9000000008")
        f = await c.post("/_admin/faults", json={"method": "/profile", "status": 503, "count": 2})
        assert f.status_code == 200
        codes = [(await c.get("/profile", headers=bearer(t))).status_code for _ in range(4)]
        assert codes == [503, 503, 200, 200]
        assert (await c.get("/_admin/faults")).json() == {"faults": []}      # исчерпанный сбой снят
        # другой путь не затронут
        await c.post("/_admin/faults", json={"method": "/kb/search", "status": 500})
        assert (await c.get("/profile", headers=bearer(t))).status_code == 200
        assert (await c.get("/kb/search", params={"q": "интернет"}, headers=bearer(t))).status_code == 500
        assert (await c.delete("/_admin/faults")).status_code == 200
        assert (await c.get("/kb/search", params={"q": "интернет"}, headers=bearer(t))).status_code == 200
    run(go)


def test_fault_latency_timeout_bad_json_expire():
    async def go(c):
        t = await token(c, "9000000008")
        await c.post("/_admin/faults", json={"method": "GET /profile", "latency_ms": 300, "count": 1})
        t0 = time.monotonic()
        assert (await c.get("/profile", headers=bearer(t))).status_code == 200
        assert time.monotonic() - t0 >= 0.28
        await c.post("/_admin/faults", json={"method": "/profile", "timeout": 0.2, "count": 1})
        t0 = time.monotonic()
        assert (await c.get("/profile", headers=bearer(t))).status_code == 504
        assert time.monotonic() - t0 >= 0.18
        await c.post("/_admin/faults", json={"method": "/profile", "bad_json": True, "count": 1})
        r = await c.get("/profile", headers=bearer(t))
        assert r.status_code == 200
        with pytest.raises(json.JSONDecodeError):
            r.json()
        # expire_token: access умирает, refresh работает
        await c.post("/_admin/faults", json={"method": "/profile", "expire_token": True, "count": 1})
        assert (await c.get("/profile", headers=bearer(t))).status_code == 401
        assert (await c.get("/profile", headers=bearer(t))).status_code == 401
        r = await c.post("/oauth/token", auth=("team", "team"),
                         data={"grant_type": "refresh_token", "refresh_token": t["refresh_token"]})
        assert r.status_code == 200
        assert (await c.get("/profile", headers=bearer(r.json()))).status_code == 200
    run(go)


def test_fault_rate_and_msisdn_filter():
    async def go(c):
        a, b = await token(c, "9000000008"), await token(c, "9000000005")
        await c.post("/_admin/faults", json={"method": "/profile", "msisdn": "9000000005", "status": 500, "rate": 1})
        assert (await c.get("/profile", headers=bearer(a))).status_code == 200
        assert (await c.get("/profile", headers=bearer(b))).status_code == 500
        await c.delete("/_admin/faults")
        await c.post("/_admin/faults", json={"method": "/profile", "status": 500, "rate": 0.5})
        n = [(await c.get("/profile", headers=bearer(a))).status_code for _ in range(40)]
        assert 5 < n.count(500) < 35
        for bad in ({}, {"status": 200}, {"status": 500, "bad_json": True}, {"status": 500, "rate": 2},
                    {"status": 500, "count": 0}):
            assert (await c.post("/_admin/faults", json=bad)).status_code == 422, bad
    run(go)


# ---------- доступ ----------

ADMIN_CALLS = [("POST", "/_admin/subscribers", {"params": {}}), ("GET", "/_admin/subscribers", None),
               ("GET", "/_admin/subscribers/9100000000", None), ("DELETE", "/_admin/subscribers/9100000000", None),
               ("POST", "/_admin/faults", {"status": 500}), ("GET", "/_admin/faults", None),
               ("DELETE", "/_admin/faults", None)]


def test_admin_not_available_outside_loopback():
    async def go(c):
        for method, path, body in ADMIN_CALLS:
            r = await c.request(method, path, json=body)
            assert r.status_code == 404, (path, r.status_code)
        assert not server.DYN and not server.FAULTS
    run(go, client=("10.1.2.3", 5555))


def test_admin_not_available_behind_proxy_headers():
    async def go(c):
        r = await c.post("/_admin/subscribers", json={"params": {}}, headers={"X-Forwarded-For": "1.2.3.4"})
        assert r.status_code == 404
        r = await c.get("/_admin/faults", headers={"X-Forwarded-Host": "enigma.example"})
        assert r.status_code == 404
    run(go)


def test_admin_key(monkeypatch):
    monkeypatch.setenv("MOCK_ADMIN_KEY", "k-test-123")

    async def go(c):
        assert (await c.get("/_admin/faults")).status_code == 401
        assert (await c.get("/_admin/faults", headers={"X-Mock-Admin": "bad"})).status_code == 401
        assert (await c.get("/_admin/faults", headers={"X-Mock-Admin": "k-test-123"})).status_code == 200
        assert (await c.post("/_reset")).status_code == 401
        assert (await c.post("/_reset", headers={"X-Mock-Admin": "k-test-123"})).status_code == 200
    run(go)
    # без ключа в окружении заголовок не нужен
    monkeypatch.delenv("MOCK_ADMIN_KEY")
    run(lambda c: _ok(c))


async def _ok(c):
    assert (await c.get("/_admin/faults")).status_code == 200


def test_existing_helpers_still_work():
    async def go(c):
        assert (await c.get("/_sms/9000000008")).status_code == 200
        assert (await c.get("/_pending/9000000008")).status_code == 200
        assert (await c.get("/admin/log", headers={"x-admin-key": "mock-admin"})).status_code == 200
    run(go, client=("10.1.2.3", 5555))     # не-loopback: старые ручки не затронуты


# ---------- MOCK_SEED ----------

def delays(seed, order):
    server.reset()
    os.environ["MOCK_SEED"] = seed
    try:
        return {k: [server.compute_delay(k) for _ in range(3)] for k in order}
    finally:
        os.environ.pop("MOCK_SEED", None)


def test_seed_reproducible_independent_of_interleaving():
    keys = ["/profile|9000000001", "/profile|9000000002", "/kb/search|9000000001"]
    a = delays("42", keys)
    b = delays("42", list(reversed(keys)))       # другой порядок вызовов -> те же числа по каждому ключу
    c = delays("43", keys)
    assert a == b
    assert a != c
    assert all(0 < x <= 4.5 for v in a.values() for x in v)
    assert len({x for v in a.values() for x in v}) == 9      # числа разные между вызовами


def test_seed_applies_to_real_calls(monkeypatch):
    slept = []
    real_sleep = asyncio.sleep

    async def fake(t):
        slept.append(round(t, 6))
        await real_sleep(0)

    def once():
        slept.clear()

        async def go(c):
            t = await token(c, "9000000008")
            for _ in range(2):
                await c.get("/profile", headers=bearer(t))
        monkeypatch.setattr(server.asyncio, "sleep", fake)
        run(go)
        return list(slept)

    monkeypatch.setenv("MOCK_LATENCY", "1")
    monkeypatch.setenv("MOCK_SEED", "7")
    x, y = once(), once()
    assert x == y and len(x) == 3
    monkeypatch.setenv("MOCK_SEED", "8")
    assert once() != x
