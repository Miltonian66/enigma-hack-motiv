"""Правки по проверке на настоящем стенде (05.12): отказ 403 у 12/13, токен WebView, кэш токенов и профиля,
терпимый разбор check/payment, «Переадресация» у 11, STAND_READONLY. Всё на моке, в процессе."""
import asyncio
import json
import time
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app import session as sess
from app.main import app
from app.stand import client as cl
from app.stand.client import CheckParseError, StandClient, StandReadOnly
from stand_mock import server

ASGI = httpx.ASGITransport(app=server.app)
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWJzY3JpYmVyX251bWJlciI6IjkwMDAwMDAwMDUifQ.c2ln"   # похож на JWT; в моке регистрируем вручную


class Rewrite(httpx.AsyncBaseTransport):
    """Мок стенда с подменой JSON-ответа выбранного пути (стенд не описывает форму ответов check/payment)."""
    def __init__(self, path: str, fn):
        self.path, self.fn = path, fn

    async def handle_async_request(self, request):
        resp = await ASGI.handle_async_request(request)
        if request.url.path != self.path:
            return resp
        await resp.aread()
        return httpx.Response(resp.status_code, json=self.fn(json.loads(resp.content)))


@pytest.fixture(autouse=True)
def inproc(monkeypatch):
    server.reset()
    monkeypatch.delenv("STAND_READONLY", raising=False)
    monkeypatch.delenv("PROFILE_TTL", raising=False)
    monkeypatch.delenv("STAND_URL", raising=False)
    monkeypatch.setattr(sess, "stand_factory", lambda m, on, access_token=None: StandClient(
        m, base_url="http://stand", transport=ASGI, on_event=on, access_token=access_token))


def mk(n=11, transport=None, **kw):
    return StandClient(f"90000000{n:02d}", base_url="http://stand", login="team", password="team",
                       transport=transport or ASGI, **kw)


def log(path=None, status=None):
    return [l for l in server.CALL_LOG if (path is None or l["path"] == path) and (status is None or l["status"] == status)]


def web(monkeypatch, tokens: str = "", **env):
    monkeypatch.setenv("SUBSCRIBER_TOKENS", tokens)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    c = TestClient(app)
    c.__enter__()
    return c


def chat(c, text):
    r = c.post("/api/chat", json={"text": text})
    assert r.status_code == 200, r.text
    return json.loads(r.text.strip().split("\n")[-1])


def events(c, dialog_id):
    from app.bus import bus
    return bus.history(dialog_id)


# ---- п.1: 12/13 ----
@pytest.mark.parametrize("n,code,phrase", [(12, 10003, "офис продаж"), (13, 10030, "корпоративн")])
def test_denied_login_once_honest_text(monkeypatch, n, code, phrase):
    c = web(monkeypatch, f"t{n}=90000000{n}")
    c.cookies.set("motiv_token", f"t{n}")
    d = c.post("/api/session", json={}).json()
    fin = chat(c, "У меня не работает интернет, что делать?")
    assert fin["decision"] == "handoff", fin
    assert phrase in fin["text"] and "оператор" in fin["text"].lower()
    assert "Передала" not in fin["text"] and "Ответ придёт в этом чате" not in fin["text"]
    chat(c, "позовите оператора")     # второй ход: тоже без новых входов
    assert len(log("/oauth/token", 403)) == 1, server.CALL_LOG
    assert not log("/handoff") and not log("/profile")
    evs = events(c, d["dialog_id"])
    h = [e for e in evs if e["type"] == "handoff"]
    assert any(e["audience"] == "debug" and e["payload"]["sent"] is False for e in h)
    assert not any(e["audience"] != "debug" for e in h)      # баннер «оператор подключён» не показываем


def test_denied_remembered_between_sessions(monkeypatch):
    c = web(monkeypatch, "t12=9000000012")
    c.cookies.set("motiv_token", "t12")
    for _ in range(3):      # перезагрузка страницы
        c.post("/api/session", json={})
        chat(c, "не работает интернет")
    assert len(log("/oauth/token", 403)) == 1


def test_handoff_failure_text_is_honest(monkeypatch):
    async def boom(self, *a, **k):
        raise cl.StandError("http 503", None, 503)
    monkeypatch.setattr(StandClient, "handoff", boom)
    c = web(monkeypatch)
    c.post("/api/session", json={})
    fin = chat(c, "позовите оператора")
    assert fin["decision"] == "handoff"
    assert "Передала" not in fin["text"] and "не отправлен" in fin["text"] and "оператор" in fin["text"].lower()


def test_handoff_success_text(monkeypatch):
    c = web(monkeypatch)
    c.post("/api/session", json={})
    fin = chat(c, "позовите оператора")
    assert fin["text"].startswith("Передала") and len(server.HANDOFFS) == 1


# ---- п.2: токен WebView ----
def test_webview_jwt_cookie_bearer_and_number_from_profile(monkeypatch):
    server.TOKENS[JWT] = "9000000005"
    c = web(monkeypatch, STAND_MODE="real")
    c.cookies.set("motiv_token", JWT)
    r = c.post("/api/session", json={"msisdn": "9000000001", "subscriber": None})
    assert r.status_code == 200, r.text
    s = sess.store.by_dialog[r.json()["dialog_id"]]
    assert s.msisdn == "9000000005"
    assert not log("/oauth/token"), "паролем не входим"
    assert {l["client"] for l in server.CALL_LOG} == {"9000000005"}
    fin = chat(c, "Сколько у меня на счету?")
    assert "50,00" in json.dumps(fin["cards"], ensure_ascii=False)
    # Authorization: Bearer без cookie
    c2 = web(monkeypatch, STAND_MODE="real")
    r = c2.post("/api/session", json={}, headers={"Authorization": f"Bearer {JWT}"})
    assert r.status_code == 200 and sess.store.by_dialog[r.json()["dialog_id"]].msisdn == "9000000005"
    # ?token= -> cookie -> сессия
    c3 = web(monkeypatch, STAND_MODE="real")
    c3.get(f"/?token={JWT}")
    assert c3.post("/api/session", json={}).status_code == 200


def test_webview_jwt_rejected_by_stand(monkeypatch):
    c = web(monkeypatch, STAND_MODE="real")
    c.cookies.set("motiv_token", JWT)      # стенд такой токен не знает: 401
    r = c.post("/api/session", json={})
    assert r.status_code == 401 and r.json()["error"] == "token_expired" and "заново" in r.json()["message"]
    assert not log("/oauth/token"), "после отказа паролем не входим"


def test_webview_garbage_and_mock_mode(monkeypatch):
    c = web(monkeypatch, STAND_MODE="real")
    c.cookies.set("motiv_token", "garbage")
    assert c.post("/api/session", json={}).status_code == 401
    server.TOKENS[JWT] = "9000000005"
    c = web(monkeypatch, STAND_MODE="mock")    # мок как раньше: только sub1..sub11
    c.cookies.set("motiv_token", JWT)
    assert c.post("/api/session", json={}).status_code == 401
    c = web(monkeypatch, STAND_MODE="mock")
    c.cookies.set("motiv_token", "sub3")
    r = c.post("/api/session", json={})
    assert r.status_code == 200 and sess.store.by_dialog[r.json()["dialog_id"]].msisdn == "9000000003"


def test_jwt_exp_parsed():
    import base64
    seg = base64.urlsafe_b64encode(json.dumps({"exp": 1900000000}).encode()).decode().rstrip("=")
    assert cl.jwt_exp(f"aaaa.{seg}.sig") == 1900000000 and cl.jwt_exp("x") == 0


# ---- п.3: кэш токенов ----
def test_reload_does_not_login_again(monkeypatch):
    c = web(monkeypatch)
    c.cookies.set("motiv_token", "sub8")
    for _ in range(3):
        assert c.post("/api/session", json={}).status_code == 200
        chat(c, "не работает интернет")
    assert len(log("/oauth/token", 200)) == 1, [l for l in server.CALL_LOG if l["path"] == "/oauth/token"]


def test_token_cache_refresh_on_expiry():
    async def go():
        a = mk(8)
        await a.get_profile()
        await a.aclose()
        cl._AUTH[a._key]["expires_at"] = time.time() - 10      # access истёк, refresh жив
        b = mk(8)
        await b.get_profile()
        await b.aclose()
    asyncio.run(go())
    assert len(log("/oauth/token", 200)) == 2       # password + refresh_token, без второго пароля
    assert cl._AUTH[("http://stand", "9000000008")]["expires_at"] > time.time()


def test_stale_cached_token_recovers():
    async def go():
        a = mk(8)
        await a.get_profile()
        await a.aclose()
        server.TOKENS.clear(); server.REFRESH.clear()      # стенд сбросили
        b = mk(8)
        return await b.get_profile()
    assert asyncio.run(go())["owner"]["msisdn"]


# ---- п.4: терпимый разбор ----
@pytest.mark.parametrize("key", ["queryId", "id", "request_id"])
def test_check_query_id_variants(key):
    async def go():
        c = mk(11, Rewrite("/services/check", lambda r: {key: r["query_id"]}))
        qid = await c.request_action(2101, "deactivate")
        await c.aclose()
        return qid
    assert asyncio.run(go()).startswith("q-")


def test_check_without_query_id_is_error():
    async def go():
        c = mk(11, Rewrite("/services/check", lambda r: {"status": "sent"}))
        try:
            await c.request_action(2101, "deactivate")
        finally:
            await c.aclose()
    with pytest.raises(CheckParseError) as e:
        asyncio.run(go())
    assert "status" in str(e.value)      # ключи ответа (без значений) в сообщении


def test_check_without_query_id_goes_to_handoff_via_api(monkeypatch):
    monkeypatch.setattr(sess, "stand_factory", lambda m, on, access_token=None: StandClient(
        m, base_url="http://stand", transport=Rewrite("/services/check", lambda r: {"ok": True}), on_event=on))
    c = web(monkeypatch, "t11=9000000011")
    c.cookies.set("motiv_token", "t11")
    d = c.post("/api/session", json={}).json()
    fin = chat(c, "отключите гороскоп")
    btn = fin["cards"][0]["buttons"][0]["action"]
    r = c.post("/api/action/request", json={"dialog_id": d["dialog_id"], **btn})
    assert r.status_code == 502
    assert len(server.HANDOFFS) == 1 and "query_id" in server.HANDOFFS[0]["summary"]
    txt = [e["payload"]["text"] for e in events(c, d["dialog_id"]) if e["type"] == "action" and e["payload"].get("text")]
    assert txt and "Передала" in txt[-1]


@pytest.mark.parametrize("body,expect", [({"id": "x1", "url": "/pay/x1"}, "https://stand.example/pay/x1"),
                                         ({"link": "pay/x2"}, "https://stand.example/pay/x2"),
                                         ({"url": "https://stand.example/z"}, "https://stand.example/z")])
def test_payment_link_relative_joined_with_stand_url(monkeypatch, body, expect):
    monkeypatch.setenv("STAND_URL", "https://stand.example")
    async def go():
        c = mk(3, Rewrite("/payment/link", lambda r: body))
        u = await c.payment_link(Decimal("193.01"))
        await c.aclose()
        return u
    assert asyncio.run(go()) == expect


def test_payment_link_no_url_is_error():
    async def go():
        c = mk(3, Rewrite("/payment/link", lambda r: {"id": "1"}))
        await c.payment_link(Decimal("10"))
    with pytest.raises(cl.StandError):
        asyncio.run(go())


# ---- п.5: TTL профиля ----
def test_profile_ttl_default_and_env(monkeypatch):
    async def count(ttl, pause=0.0):
        server.CALL_LOG.clear()
        if ttl is not None:
            monkeypatch.setenv("PROFILE_TTL", ttl)
        c = mk(8)
        await c.get_profile()
        await asyncio.sleep(pause)
        await c.get_profile()
        await c.aclose()
        return len(log("/profile"))
    assert asyncio.run(count(None)) == 1
    assert asyncio.run(count("0.05", 0.1)) == 2
    assert asyncio.run(count("0")) == 2


def test_profile_cache_reset_after_confirm_and_payment_link():
    async def go():
        c = mk(11)
        await c.get_profile()
        qid = await c.request_action(113, "deactivate")
        b0 = (await c.get_billing()).services
        await c.confirm_action(qid, server.LAST_SMS["9000000011"])
        n = len(log("/profile"))
        b1 = (await c.get_billing()).services
        assert len(log("/profile")) == n + 1       # после confirm — свежий профиль
        await c.get_profile()
        n = len(log("/profile"))
        await c.payment_link(Decimal("10"))
        await c.get_profile()
        assert len(log("/profile")) == n + 1       # после payment/link — свежий профиль
        await c.aclose()
        return b0, b1
    b0, b1 = asyncio.run(go())
    assert 113 in b0 and 113 not in b1


# ---- п.6: «Переадресация» у 11 ----
def test_subscriber11_offers_forwarding_with_price_and_period(monkeypatch):
    c = web(monkeypatch)
    c.cookies.set("motiv_token", "sub11")
    c.post("/api/session", json={})
    fin = chat(c, "За что с меня списали деньги?")
    blob = json.dumps(fin, ensure_ascii=False)
    assert fin["intent_id"] == 4 and fin["decision"] == "self"
    labels = [b["label"] for cd in fin["cards"] for b in cd["buttons"]]
    assert any("Переадресация" in l for l in labels) and len(labels) == 3, labels
    assert "12,00 ₽ в месяц" in blob


# ---- п.7: STAND_READONLY ----
def test_readonly_client_refuses_actions_with_event(monkeypatch):
    monkeypatch.setenv("STAND_READONLY", "1")
    evs = []
    async def go():
        c = mk(11, on_event=lambda t, p: evs.append((t, p)))
        await c.get_profile()      # чтение работает
        for call in (lambda: c.request_action(113, "deactivate"), lambda: c.confirm_action("q-1", "123456"),
                     lambda: c.payment_link(Decimal("10")), lambda: c.handoff("итог")):
            with pytest.raises(StandReadOnly):
                await call()
        await c.aclose()
    asyncio.run(go())
    assert [l["path"] for l in server.CALL_LOG if l["path"] != "/oauth/token"] == ["/profile"]
    ro = [p for t, p in evs if t == "tool_result" and p.get("readonly")]
    assert {p["method"] for p in ro} == {"check_service_available", "confirm_service", "payment_link", "handoff_to_operator"}
    assert all("STAND_READONLY" in p["error"] for p in ro)


def test_readonly_honest_texts_via_api(monkeypatch):
    c = web(monkeypatch, "t11=9000000011", STAND_READONLY="1")
    c.cookies.set("motiv_token", "t11")
    d = c.post("/api/session", json={}).json()
    fin = chat(c, "позовите оператора")
    assert "Передала" not in fin["text"] and "не отправлен" in fin["text"]
    fin = chat(c, "отключите гороскоп")
    btn = fin["cards"][0]["buttons"][0]["action"]
    r = c.post("/api/action/request", json={"dialog_id": d["dialog_id"], **btn})
    assert r.status_code == 503
    txt = [e["payload"]["text"] for e in events(c, d["dialog_id"]) if e["type"] == "action" and e["payload"].get("text")]
    assert "режиме проверки" in txt[-1]
    assert not log("/handoff") and not log("/services/check") and not log("/payment/link")


def test_readonly_off_by_default():
    async def go():
        c = mk(11)
        qid = await c.request_action(113, "deactivate")
        await c.aclose()
        return qid
    assert asyncio.run(go()).startswith("q-")
