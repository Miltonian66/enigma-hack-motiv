"""Ревью 6 (05.12): атакующие тесты на правки под настоящий стенд (ce97127).
Стоп-правила «чужие данные» и «действие без подтверждения». Всё на моке, в процессе; стенд и LLM не вызываются.
Подтверждённые дефекты помечены xfail(strict=True): тест начнёт проходить, когда дефект исправят."""
import asyncio
import base64
import json
import random
import time
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app import session as sess
from app.main import app
from app.scenarios import handoff as ho
from app.stand import client as cl
from app.stand.client import CheckParseError, StandClient, StandHandoff, StandReadOnly
from stand_mock import server

ASGI = httpx.ASGITransport(app=server.app)
BASE = "http://stand"


def b64(d) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")


def jwt(claims: dict, sig: str = "c2lnbmF0dXJl") -> str:
    return b64({"alg": "HS256", "typ": "JWT"}) + "." + b64(claims) + "." + sig


class Rewrite(httpx.AsyncBaseTransport):
    """Мок стенда с подменой ответа выбранного пути: fn(status, json) -> (status, json)."""
    def __init__(self, path: str, fn):
        self.path, self.fn = path, fn

    async def handle_async_request(self, request):
        resp = await ASGI.handle_async_request(request)
        if request.url.path != self.path:
            return resp
        await resp.aread()
        st, body = self.fn(resp.status_code, json.loads(resp.content) if resp.content else {})
        return httpx.Response(st, json=body)


@pytest.fixture(autouse=True)
def inproc(monkeypatch):
    server.reset()
    for k in ("STAND_READONLY", "PROFILE_TTL", "STAND_URL", "SUBSCRIBER_TOKENS", "DEFAULT_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("STAND_MODE", "mock")
    monkeypatch.setattr(sess, "stand_factory", lambda m, on, access_token=None: StandClient(
        m, base_url=BASE, transport=ASGI, on_event=on, access_token=access_token))
    yield
    server.reset()


def mk(n, transport=None, **kw) -> StandClient:
    return StandClient(f"90000000{n:02d}", base_url=BASE, login="team", password="team",
                       transport=transport or ASGI, **kw)


def web(monkeypatch, tokens: str = "", **env) -> TestClient:
    monkeypatch.setenv("SUBSCRIBER_TOKENS", tokens)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    c = TestClient(app)
    c.__enter__()
    return c


def chat(c, text, dialog_id=None):
    body = {"text": text, **({"dialog_id": dialog_id} if dialog_id else {})}
    r = c.post("/api/chat", json=body)
    assert r.status_code == 200, r.text
    return json.loads(r.text.strip().split("\n")[-1])


def log(path=None, status=None):
    return [l for l in server.CALL_LOG if (path is None or l["path"] == path) and (status is None or l["status"] == status)]


def bal(n) -> str:
    v = Decimal(str(server.STATE[f"90000000{n:02d}"]["billing"]["balance"][0]["sum"]))
    return f"{v:.2f}".replace(".", ",")


def user_events(dialog_id, type_=None):
    from app.bus import bus
    return [e for e in bus.history(dialog_id) if e["audience"] != "debug" and (type_ is None or e["type"] == type_)]


# ======================= (а) кэш токенов по номеру: чужие данные =======================

def test_a_parallel_clients_never_mix_subscribers():
    """40 клиентов 01..11 одновременно, часть с токеном из кэша: каждый видит только свой профиль."""
    async def go():
        warm = [mk(n) for n in range(1, 12)]
        await asyncio.gather(*(c.get_profile() for c in warm))      # кэш токенов заполнен
        for c in warm:
            await c.aclose()
        nums = [random.choice(range(1, 12)) for _ in range(40)]
        cs = [mk(n) for n in nums]
        ps = await asyncio.gather(*(c.get_profile() for c in cs))
        for c in cs:
            await c.aclose()
        return nums, ps
    random.seed(6)
    nums, ps = asyncio.run(go())
    for n, p in zip(nums, ps):
        assert p["owner"]["msisdn"].endswith(f"90000000{n:02d}")
    assert all(k[1] == v for k, v in ((k, server.TOKENS[a["access"]]) for k, a in cl._AUTH.items()))


def test_a_auth_cache_key_is_subscriber_and_stand():
    """Токен 01 в кэше не попадает к клиенту 02 и к клиенту другого стенда (base_url)."""
    async def go():
        a = mk(1)
        await a.get_profile()
        await a.aclose()
        b = mk(2)
        assert b._token is None                     # из кэша чужой токен не взят
        p = await b.get_profile()
        await b.aclose()
        other = StandClient("9000000001", base_url="http://other-stand", transport=ASGI)
        assert other._token is None
        await other.aclose()
        return p
    assert asyncio.run(go())["owner"]["msisdn"].endswith("9000000002")


def test_a_external_client_ignores_and_never_fills_auth_cache():
    """Клиент с токеном WebView (msisdn="") не читает и не пишет кэш по ключу (base, "")."""
    t5 = jwt({"subscriber_number": "9000000005"})
    server.TOKENS[t5] = "9000000005"
    async def go():
        a = mk(1)
        await a.get_profile()
        await a.aclose()
        cl._AUTH[(BASE, "")] = dict(cl._AUTH[(BASE, "9000000001")])   # «отравленный» ключ пустого номера
        e = StandClient("", base_url=BASE, transport=ASGI, access_token=t5)
        p = await e.get_profile()
        await e.aclose()
        return p
    p = asyncio.run(go())
    assert p["owner"]["msisdn"].endswith("9000000005")
    assert not any(k[1] == "" and v["access"] == t5 for k, v in cl._AUTH.items())


def test_a_two_subscribers_interleaved_sessions(monkeypatch):
    """Два браузера (sub3 и sub5) одновременно: ответы не смешиваются, чужой dialog_id/sid не открывается."""
    ca = web(monkeypatch)
    ca.cookies.set("motiv_token", "sub3")
    cb = web(monkeypatch)
    cb.cookies.set("motiv_token", "sub5")
    da = ca.post("/api/session", json={}).json()["dialog_id"]
    db = cb.post("/api/session", json={}).json()["dialog_id"]
    for _ in range(2):
        fa = chat(ca, "Сколько у меня на счету?")
        fb = chat(cb, "Сколько у меня на счету?")
        ja, jb = json.dumps(fa, ensure_ascii=False), json.dumps(fb, ensure_ascii=False)
        assert bal(3) in ja and bal(5) not in ja
        assert bal(5) in jb and bal(3) not in jb
    # B подставляет dialog_id A: чат, события, действия — отказ
    assert cb.post("/api/chat", json={"text": "баланс", "dialog_id": da}).status_code == 403
    assert cb.get(f"/events/{da}").status_code == 403
    assert cb.post("/api/action/request", json={"dialog_id": da, "service_code": "113", "op": "deactivate"}).status_code == 401
    # B подменяет cookie sid на мусор: сессии нет
    cb.cookies.clear()
    cb.cookies.set("sid", "forged-sid")
    assert cb.post("/api/chat", json={"text": "баланс"}).status_code == 401
    assert {l["client"] for l in log("/profile")} == {"9000000003", "9000000005"}


def test_a_mock_public_token_semantics_unchanged(monkeypatch):
    """Публичный сайт в mock: ?token=subN -> вымышленный абонент N мока (так же, как в f98c41e).
    Bearer и JWT в mock не принимаются, без токена — sub1, неизвестный токен — 401."""
    c = web(monkeypatch)
    c.get("/?token=sub5")
    r = c.post("/api/session", json={})
    assert sess.store.by_dialog[r.json()["dialog_id"]].msisdn == "9000000005"
    c = web(monkeypatch)
    r = c.post("/api/session", json={}, headers={"Authorization": "Bearer sub7"})   # Bearer в mock игнорируется
    assert sess.store.by_dialog[r.json()["dialog_id"]].msisdn == "9000000001"
    c = web(monkeypatch)
    t = jwt({"subscriber_number": "9000000005"})
    server.TOKENS[t] = "9000000005"
    c.cookies.set("motiv_token", t)
    assert c.post("/api/session", json={}).status_code == 401
    assert set(sess.token_map()) == {f"sub{i}" for i in range(1, 12)}      # только вымышленные абоненты мока


def test_a_real_mode_has_no_default_and_no_mock_tokens(monkeypatch):
    c = web(monkeypatch, STAND_MODE="real")
    assert c.post("/api/session", json={}).status_code == 401
    c.cookies.set("motiv_token", "sub5")
    assert c.post("/api/session", json={}).status_code == 401
    assert not server.CALL_LOG


def test_a_debug_switcher_needs_team_key_and_gives_own_subscriber(monkeypatch):
    c = web(monkeypatch)
    assert c.post("/api/session", json={"subscriber": 5}).status_code == 403      # без ключа команды
    c.cookies.set("team_key", "wrong")
    assert c.post("/api/session", json={"subscriber": 5}).status_code == 403
    c.cookies.set("team_key", "test-team-key")
    r3 = c.post("/api/session", json={"subscriber": 3}).json()
    sid3 = c.cookies.get("sid")
    r5 = c.post("/api/session", json={"subscriber": 5}).json()
    assert c.cookies.get("sid") != sid3
    assert r3["dialog_id"] not in sess.store.by_dialog       # старая сессия закрыта
    s5 = sess.store.by_dialog[r5["dialog_id"]]
    assert s5.msisdn == "9000000005"
    fin = chat(c, "Сколько у меня на счету?")
    assert bal(5) in json.dumps(fin, ensure_ascii=False)
    for bad in (0, 12, -1, "5", 5.0):      # True == 1 проходит, но это только панель команды
        assert c.post("/api/session", json={"subscriber": bad}).status_code == 403


# ======================= (б) приём JWT =======================

def test_b_forged_jwt_with_foreign_claims_rejected(monkeypatch):
    """Подделанный JWT (claims абонента 01, подпись мусор): стенд 401 -> 401, паролем не входим, данных 01 нет."""
    forged = jwt({"subscriber_number": "9000000001", "exp": int(time.time()) + 3600}, sig="Zm9yZ2Vk")
    c = web(monkeypatch, STAND_MODE="real")
    for how in ("cookie", "bearer", "query"):
        c.cookies.clear()
        if how == "cookie":
            c.cookies.set("motiv_token", forged)
            r = c.post("/api/session", json={})
        elif how == "bearer":
            r = c.post("/api/session", json={}, headers={"Authorization": f"Bearer {forged}"})
        else:
            c.get(f"/?token={forged}")
            r = c.post("/api/session", json={})
        assert r.status_code == 401, (how, r.text)
        assert "dialog_id" not in r.json()
    assert not log("/oauth/token")
    assert all(l["status"] == 401 for l in log("/profile"))


def test_b_number_only_from_profile_not_claims_or_body(monkeypatch):
    t = jwt({"subscriber_number": "9000000001", "username": "9000000001"})
    server.TOKENS[t] = "9000000005"            # стенд говорит: это 05
    c = web(monkeypatch, STAND_MODE="real")
    c.cookies.set("motiv_token", t)
    r = c.post("/api/session", json={"msisdn": "9000000001", "phone": "+79000000001", "subscriber_number": "9000000001"})
    s = sess.store.by_dialog[r.json()["dialog_id"]]
    assert s.msisdn == "9000000005"
    r = c.post("/api/chat", json={"text": "Сколько у меня на счету?", "msisdn": "9000000001"})
    fin = json.loads(r.text.strip().split("\n")[-1])
    blob = json.dumps(fin, ensure_ascii=False)
    assert bal(5) in blob and bal(1) not in blob
    assert {l["client"] for l in server.CALL_LOG} == {"9000000005"}


def test_b_expired_jwt_rejected_without_network(monkeypatch):
    t = jwt({"subscriber_number": "9000000005", "exp": int(time.time()) - 10})
    server.TOKENS[t] = "9000000005"            # даже если стенд бы принял
    c = web(monkeypatch, STAND_MODE="real")
    c.cookies.set("motiv_token", t)
    r = c.post("/api/session", json={})
    assert r.status_code == 401 and r.json()["error"] == "token_expired"
    assert not server.CALL_LOG


def test_b_bearer_wins_over_cookie_in_real(monkeypatch):
    """Bearer и cookie разных абонентов: берётся Bearer, номер — по /profile этого токена, без смешения."""
    t1, t5 = jwt({"n": 1}), jwt({"n": 5})
    server.TOKENS[t1], server.TOKENS[t5] = "9000000001", "9000000005"
    c = web(monkeypatch, STAND_MODE="real")
    c.cookies.set("motiv_token", t1)
    r = c.post("/api/session", json={}, headers={"Authorization": f"Bearer {t5}"})
    assert sess.store.by_dialog[r.json()["dialog_id"]].msisdn == "9000000005"
    fin = chat(c, "Сколько у меня на счету?")     # дальше cookie = токен 05
    assert bal(5) in json.dumps(fin, ensure_ascii=False)


def test_b_parallel_identify_external_no_mixing():
    toks = {jwt({"i": i}): f"90000000{n:02d}" for i, n in enumerate([1, 2, 3, 5, 8, 11] * 3)}
    server.TOKENS.update(toks)
    async def go():
        res = await asyncio.gather(*(sess.identify_external(t) for t in toks))
        for _, c in res:
            await c.aclose()
        return [m for m, _ in res]
    assert asyncio.run(go()) == list(toks.values())


def test_b_401_mid_dialog_no_password_login_no_foreign_data(monkeypatch):
    """Токен WebView отозван посреди диалога: паролем не входим, «Передала» не пишем, чужих данных нет."""
    t = jwt({"n": 5})
    server.TOKENS[t] = "9000000005"
    c = web(monkeypatch, STAND_MODE="real", PROFILE_TTL="0")
    c.cookies.set("motiv_token", t)
    c.post("/api/session", json={})
    chat(c, "Сколько у меня на счету?")
    del server.TOKENS[t]
    fin = chat(c, "Сколько у меня на счету?")
    assert "Передала" not in fin["text"] and "не отправлен" in fin["text"]
    assert not log("/oauth/token")
    assert not server.HANDOFFS


@pytest.mark.xfail(strict=True, reason="minor m1: после 401 у токена WebView текст «система обращений недоступна, "
                                       "напишите позже» вместо «сессия истекла, откройте чат заново»")
def test_b_401_mid_dialog_text_says_session_expired(monkeypatch):
    t = jwt({"n": 5})
    server.TOKENS[t] = "9000000005"
    c = web(monkeypatch, STAND_MODE="real", PROFILE_TTL="0")
    c.cookies.set("motiv_token", t)
    c.post("/api/session", json={})
    chat(c, "Сколько у меня на счету?")
    del server.TOKENS[t]
    fin = chat(c, "Сколько у меня на счету?")
    assert "заново" in fin["text"] or "истекл" in fin["text"], fin["text"]


@pytest.mark.xfail(strict=True, reason="minor m1: confirm при истёкшем токене WebView отвечает «Код не подошёл»")
def test_b_confirm_with_expired_webview_token_is_not_bad_code(monkeypatch):
    t = jwt({"n": 11})
    server.TOKENS[t] = "9000000011"
    c = web(monkeypatch, STAND_MODE="real")
    c.cookies.set("motiv_token", t)
    d = c.post("/api/session", json={}).json()["dialog_id"]
    fin = chat(c, "отключите гороскоп")
    btn = fin["cards"][0]["buttons"][0]["action"]
    aid = c.post("/api/action/request", json={"dialog_id": d, **btn}).json()["action_id"]
    code = server.LAST_SMS["9000000011"]
    del server.TOKENS[t]
    r = c.post("/api/action/confirm", json={"dialog_id": d, "action_id": aid, "sms_code": code})
    assert not log("/oauth/token")
    assert r.json().get("error") != "bad_sms_code", r.json()


# ======================= (в) кэш отказа 403 =======================

def test_c_denied_cache_is_per_number():
    async def go():
        a = mk(12)
        with pytest.raises(StandHandoff):
            await a.get_profile()
        await a.aclose()
        out = []
        for n in (1, 11, 13, 12):
            c = mk(n)
            try:
                out.append((n, (await c.get_profile())["owner"]["msisdn"][-10:]))
            except StandHandoff as e:
                out.append((n, e.code))
            await c.aclose()
        return out
    assert asyncio.run(go()) == [(1, "9000000001"), (11, "9000000011"), (13, 10030), (12, 10003)]
    assert set(k[1] for k in cl._DENIED) == {"9000000012", "9000000013"}


def test_c_denied_web_does_not_leak_to_next_session_in_same_browser(monkeypatch):
    c = web(monkeypatch, "t12=9000000012,t1=9000000001")
    c.cookies.set("motiv_token", "t12")
    c.post("/api/session", json={})
    assert "офис продаж" in chat(c, "не работает интернет")["text"]
    c.cookies.set("motiv_token", "t1")         # тот же браузер, тот же sid, другой абонент
    c.post("/api/session", json={})
    fin = chat(c, "Сколько у меня на счету?")
    assert bal(1) in json.dumps(fin, ensure_ascii=False) and "офис продаж" not in fin["text"]


def test_c_external_denied_not_cached_and_ttl_expires(monkeypatch):
    t = jwt({"n": 12})
    async def go():
        e = StandClient("", base_url=BASE, transport=Rewrite("/profile", lambda st, b: (403, {"code": 10003, "message": "off"})),
                        access_token=t)
        with pytest.raises(StandHandoff):
            await e.get_profile()
        await e.aclose()
    asyncio.run(go())
    assert not cl._DENIED                      # отказ по чужому (WebView) токену не сохраняется под ключом ""
    async def go2():
        a = mk(12)
        with pytest.raises(StandHandoff):
            await a.get_profile()
        await a.aclose()
        k = (BASE, "9000000012")
        m, code, st, _ = cl._DENIED[k]
        cl._DENIED[k] = (m, code, st, time.time() - 1)      # 120 с прошли
        b = mk(12)
        assert b._denied is None
        with pytest.raises(StandHandoff):
            await b.get_profile()
        await b.aclose()
    asyncio.run(go2())
    assert len(log("/oauth/token", 403)) == 2


# ======================= (г) честные тексты handoff =======================

@pytest.mark.parametrize("n", [12, 13])
def test_d_denied_numbers_all_paths_no_false_handoff(monkeypatch, n):
    c = web(monkeypatch, f"t{n}=90000000{n}")
    c.cookies.set("motiv_token", f"t{n}")
    d = c.post("/api/session", json={}).json()["dialog_id"]
    for text in ("позовите оператора", "Хочу вернуть деньги, ошибочно пополнил чужой номер, верните",
                 "не работает интернет", "какой у меня тариф", "отключите гороскоп", "сколько на счету"):
        fin = chat(c, text)
        assert "Передала" not in fin["text"] and "Ответ придёт в этом чате" not in fin["text"], (text, fin["text"])
    assert not server.HANDOFFS
    assert not user_events(d, "handoff")


def test_d_handoff_200_only_counts_as_sent(monkeypatch):
    """/handoff ответил 4xx/5xx/422: «Передала» и плашки нет; 200: есть."""
    for st in (400, 401, 422, 500, 503):
        server.reset()
        cl.clear_auth_cache()
        monkeypatch.setattr(sess, "stand_factory", lambda m, on, access_token=None, st=st: StandClient(
            m, base_url=BASE, transport=Rewrite("/handoff", lambda s_, b: (st, {"code": 10500, "message": "x"})), on_event=on))
        c = web(monkeypatch)
        d = c.post("/api/session", json={}).json()["dialog_id"]
        fin = chat(c, "позовите оператора")
        assert "Передала" not in fin["text"], (st, fin["text"])
        assert not user_events(d, "handoff"), st


def test_d_mispay_and_text_button_honest_when_handoff_fails(monkeypatch):
    async def boom(self, *a, **k):
        raise cl.StandError("http 503", None, 503)
    monkeypatch.setattr(StandClient, "handoff", boom)
    c = web(monkeypatch)
    c.cookies.set("motiv_token", "sub2")
    d = c.post("/api/session", json={}).json()["dialog_id"]
    fin = chat(c, "Ошибочно пополнил чужой номер, верните платёж")
    assert "Передала" not in fin["text"] and "не отправлен" in fin["text"]
    fin = chat(c, "не работает интернет")
    labels = [b["label"] for cd in fin["cards"] for b in cd.get("buttons", [])]
    if "Пройти проверку" in labels:
        fin = chat(c, "Пройти проверку")
        assert "Передала" not in fin["text"]
    assert not user_events(d, "handoff")


@pytest.mark.xfail(strict=True, reason="minor m2 (было и в f98c41e): сбой router -> main.py пишет "
                                       "«передаю вопрос оператору», /handoff не вызывается")
def test_d_internal_crash_text_does_not_promise_operator(monkeypatch):
    from app.pipeline import router
    async def crash(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(router, "handle", crash)
    c = web(monkeypatch)
    c.post("/api/session", json={})
    fin = chat(c, "баланс")
    assert not server.HANDOFFS
    assert "передаю" not in fin["text"].lower() and "передала" not in fin["text"].lower(), fin["text"]


# ======================= (д) STAND_READONLY =======================

@pytest.mark.parametrize("val", ["1", "true", "YES", " on "])
def test_e_readonly_blocks_all_actions_including_legacy_api(monkeypatch, val):
    monkeypatch.setenv("STAND_READONLY", val)
    async def go():
        c = mk(11)
        c._pending["q-x"] = ("deactivate", 2101)       # запросы, оформленные до включения режима
        c._pending["q-y"] = ("activate", 1740)
        calls = [lambda: c.request_action(2101, "deactivate"), lambda: c.check_service_available("deactivate", 2101),
                 lambda: c.confirm_action("q-x", "123456"), lambda: c.deactivate_service(2101, "123456"),
                 lambda: c.activate_service(1740, "123456"), lambda: c.payment_link(Decimal("10")),
                 lambda: c.handoff("x"), lambda: c.handoff_to_operator("x")]
        for f in calls:
            with pytest.raises(StandReadOnly):
                await f()
        await c.aclose()
    asyncio.run(go())
    assert not [l for l in server.CALL_LOG if l["path"] not in ("/oauth/token", "/profile")]


@pytest.mark.parametrize("val", ["0", "false", "", "no"])
def test_e_readonly_off_values(monkeypatch, val):
    monkeypatch.setenv("STAND_READONLY", val)
    assert not cl.readonly()


def test_e_readonly_via_api_pending_from_before(monkeypatch):
    """Код запрошен до включения режима, подтверждение после — на стенд не уходит, услуга не меняется."""
    c = web(monkeypatch, "t11=9000000011")
    c.cookies.set("motiv_token", "t11")
    d = c.post("/api/session", json={}).json()["dialog_id"]
    fin = chat(c, "отключите гороскоп")
    btn = fin["cards"][0]["buttons"][0]["action"]
    aid = c.post("/api/action/request", json={"dialog_id": d, **btn}).json()["action_id"]
    monkeypatch.setenv("STAND_READONLY", "1")
    r = c.post("/api/action/confirm", json={"dialog_id": d, "action_id": aid, "sms_code": server.LAST_SMS["9000000011"]})
    assert r.status_code == 503 and r.json()["error"] == "readonly"
    assert not log("/services/confirm")
    assert 2102 in [s["id"] for s in server.STATE["9000000011"]["billing"]["services"]["service"]]


@pytest.mark.xfail(strict=True, reason="nit n1: STAND_READONLY проверяется по имени метода, а не по пути: "
                                       "_request('POST','/services/confirm') без name не блокируется")
def test_e_readonly_guard_by_path(monkeypatch):
    monkeypatch.setenv("STAND_READONLY", "1")
    async def go():
        c = mk(11)
        try:
            with pytest.raises(StandReadOnly):
                await c._request("POST", "/handoff", json={"summary": "x"})
        finally:
            await c.aclose()
    asyncio.run(go())


# ======================= (е) терпимый разбор query_id и payment/link =======================

def test_f_query_id_preferred_over_other_keys():
    async def go():
        c = mk(11, Rewrite("/services/check", lambda st, b: (st, {"id": 9000000011, "service_id": 2101, **b})))
        q = await c.request_action(2101, "deactivate")
        await c.aclose()
        return q
    assert asyncio.run(go()).startswith("q-")


@pytest.mark.parametrize("body", [{"service_id": 2101}, {"msisdn": "9000000011"}, {"subscriber_id": 7},
                                  {"query": {"id": "q-1"}}, {"query_id": None}, {"id": True}, {"id": []}])
def test_f_check_without_query_id_refused(body):
    async def go():
        c = mk(11, Rewrite("/services/check", lambda st, b: (st, body)))
        try:
            await c.request_action(2101, "deactivate")
        finally:
            await c.aclose()
    with pytest.raises(CheckParseError):
        asyncio.run(go())


@pytest.mark.xfail(strict=True, reason="minor m3 (гипотеза о влиянии): ключ 'id' принимается как query_id, "
                                       "даже если это id абонента/услуги, а query_id пуст")
@pytest.mark.parametrize("body", [{"query_id": None, "id": 9000000011}, {"query_id": "", "id": 2101},
                                  {"id": 2101, "service_id": 2101}])
def test_f_id_fallback_does_not_take_foreign_field(body):
    async def go():
        c = mk(11, Rewrite("/services/check", lambda st, b: (st, body)))
        try:
            await c.request_action(2101, "deactivate")
        finally:
            await c.aclose()
    with pytest.raises(CheckParseError):
        asyncio.run(go())


@pytest.mark.xfail(strict=True, reason="minor m3 (гипотеза): признак «недоступно» в ответе check игнорируется, "
                                       "абоненту сообщают, что SMS отправлено")
def test_f_check_available_false_is_refused():
    async def go():
        c = mk(11, Rewrite("/services/check", lambda st, b: (st, {"available": False, "id": "q-zz", "message": "нельзя"})))
        try:
            await c.request_action(2101, "deactivate")
        finally:
            await c.aclose()
    with pytest.raises(cl.StandError):
        asyncio.run(go())


def test_f_wrong_qid_is_not_confirmed_by_mock(monkeypatch):
    """Если терпимый разбор взял не тот id, стенд (мок) отказывает: услуга не меняется, «Готово» не пишется."""
    monkeypatch.setattr(sess, "stand_factory", lambda m, on, access_token=None: StandClient(
        m, base_url=BASE, transport=Rewrite("/services/check", lambda st, b: (st, {"id": 2102})), on_event=on))
    c = web(monkeypatch, "t11=9000000011")
    c.cookies.set("motiv_token", "t11")
    d = c.post("/api/session", json={}).json()["dialog_id"]
    btn = chat(c, "отключите гороскоп")["cards"][0]["buttons"][0]["action"]
    aid = c.post("/api/action/request", json={"dialog_id": d, **btn}).json()["action_id"]
    r = c.post("/api/action/confirm", json={"dialog_id": d, "action_id": aid, "sms_code": server.LAST_SMS["9000000011"]})
    assert r.status_code == 400 and not r.json()["ok"]
    assert 2102 in [s["id"] for s in server.STATE["9000000011"]["billing"]["services"]["service"]]


@pytest.mark.xfail(strict=True, reason="minor m4 (гипотеза): ответ confirm не сверяется с запрошенным действием; "
                                       "стенд подтвердил другую услугу — абоненту пишем «Готово» про запрошенную")
def test_f_confirm_response_mismatch_not_reported_as_done(monkeypatch):
    monkeypatch.setattr(sess, "stand_factory", lambda m, on, access_token=None: StandClient(
        m, base_url=BASE, transport=Rewrite("/services/confirm", lambda st, b: (st, {**b, "service_id": 113})), on_event=on))
    c = web(monkeypatch, "t11=9000000011")
    c.cookies.set("motiv_token", "t11")
    d = c.post("/api/session", json={}).json()["dialog_id"]
    btn = chat(c, "отключите гороскоп")["cards"][0]["buttons"][0]["action"]
    aid = c.post("/api/action/request", json={"dialog_id": d, **btn}).json()["action_id"]
    r = c.post("/api/action/confirm", json={"dialog_id": d, "action_id": aid, "sms_code": server.LAST_SMS["9000000011"]})
    assert not r.json()["ok"], r.json()


def test_f_action_requires_offer_and_own_session(monkeypatch):
    """Кнопку нельзя «нажать» без показа и из чужой сессии; номер из тела не принимается."""
    c = web(monkeypatch, "t11=9000000011,t5=9000000005")
    c.cookies.set("motiv_token", "t11")
    d = c.post("/api/session", json={}).json()["dialog_id"]
    r = c.post("/api/action/request", json={"dialog_id": d, "service_code": "2101", "op": "deactivate", "msisdn": "9000000005"})
    assert r.status_code == 400 and r.json()["error"] == "not_offered"
    assert not log("/services/check")


@pytest.mark.xfail(strict=True, reason="minor m5: ссылка оплаты не проверяется на схему/хост: "
                                       "'javascript:'/'//host' из ответа стенда уходит в href")
@pytest.mark.parametrize("url", ["javascript:alert(1)", "//evil.example/pay/1", "data:text/html,x"])
def test_f_payment_link_only_http_on_stand_host(monkeypatch, url):
    monkeypatch.setenv("STAND_URL", "https://stand.example")
    async def go():
        c = mk(3, Rewrite("/payment/link", lambda st, b: (st, {"url": url})))
        try:
            return await c.payment_link(Decimal("193.01"))
        finally:
            await c.aclose()
    try:
        u = asyncio.run(go())
    except cl.StandError:
        return
    assert u.startswith("https://stand.example/") or u.startswith("http"), u
    assert "evil" not in u


@pytest.mark.xfail(strict=True, reason="minor m6: при STAND_READONLY=1 у 12/13 вместо «номер отключён»/«корпоративный» "
                                       "текст режима проверки («обратитесь в офис продаж» и корпоративному)")
@pytest.mark.parametrize("n,phrase", [(12, "номер отключён"), (13, "корпоративн")])
def test_e_readonly_keeps_denied_reason_for_12_13(monkeypatch, n, phrase):
    c = web(monkeypatch, f"t{n}=90000000{n}", STAND_READONLY="1")
    c.cookies.set("motiv_token", f"t{n}")
    c.post("/api/session", json={})
    fin = chat(c, "не работает интернет")
    assert "Передала" not in fin["text"]
    assert phrase in fin["text"].lower(), fin["text"]
