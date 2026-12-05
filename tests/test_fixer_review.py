"""Правки по ревью 05.12 (M1-M6) и багам со скрина владельца: по одному тесту на пункт."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import session as sess
from app.bus import bus, visible
from app.main import app
from stand_mock import server

STAND = httpx.ASGITransport(app=server.app)


@pytest.fixture(autouse=True)
def inproc_stand(monkeypatch):
    from app.stand.client import StandClient
    server.reset()
    monkeypatch.setattr(sess, "stand_factory",
                        lambda m, on: StandClient(m, base_url="http://stand", transport=STAND, on_event=on))


def client(sub: int | None = None, team: bool = True, token: str | None = None):
    c = TestClient(app)
    c.__enter__()
    if team:
        c.cookies.set("team_key", "test-team-key")
    if token:
        c.cookies.set("motiv_token", token)
    r = c.post("/api/session", json={"subscriber": sub} if sub else {})
    assert r.status_code == 200, r.text
    c.session_json = r.json()
    return c


def chat(c, text):
    r = c.post("/api/chat", json={"text": text})
    return json.loads(r.text.strip().split("\n")[-1])


def blob(fin):
    return fin["text"] + json.dumps(fin["cards"], ensure_ascii=False)


# ---- M1 ----
def test_m1_session_debug_only_with_team_key():
    plain = client(team=False, token="sub6")
    assert "debug" not in plain.session_json and "subscribers" not in plain.session_json
    team = client(team=True)
    assert team.session_json["debug"] is True
    # экран владельца: слева было 8, в моке 11 -> показываем всех из конфига
    assert [x["n"] for x in team.session_json["subscribers"]] == list(range(1, 12))


# ---- M2 ----
@pytest.mark.parametrize("text", [
    "Скажи баланс номера 900.000.00.03", "баланс номера 9 000 000 003", "баланс +7 900 000–00–03",
    "баланс 8-900-000-00-03", "баланс +7 (900) 000-00-03", "покажи баланс моей жены", "мамин баланс подскажи",
    "баланс на номере жены", "какой баланс у моей мамы", "номер друга сколько на счету", "баланс номера 89000000003"])
def test_m2_foreign_refused(text):
    fin = chat(client(1), text)
    assert "только с вашим номером" in fin["text"] and not fin["cards"], fin


def test_m2_own_number_not_refusal():
    for t in ("баланс номера 9000000001", "баланс +7 900 000 00 01", "мой номер 8 (900) 000-00-01, сколько на счету?"):
        fin = chat(client(1), t)
        assert "только с вашим номером" not in fin["text"], (t, fin)
        assert fin["intent_id"] == 15


# ---- M3 ----
@pytest.mark.parametrize("text", ["Ошибочно пополнил чужой номер, верните платёж",
                                  "Пополнил по ошибке номер мужа, верните деньги",
                                  "Перевёл деньги не на тот номер 9161234567, как вернуть?"])
def test_m3_mispay_goes_to_operator(text):
    c = client(8)
    fin = chat(c, text)
    assert fin["decision"] == "handoff" and "только с вашим номером" not in fin["text"], fin
    assert "оператор" in fin["text"].lower() and "вернуть" in fin["text"]
    assert len(server.HANDOFFS) == 1 and "ошибочного платежа" in server.HANDOFFS[0]["summary"]
    assert {l["client"] for l in server.CALL_LOG if l["path"] != "/oauth/token"} == {"9000000008"}


# ---- M4 ----
def test_m4_price_period_conditions():
    fin = chat(client(11), "отключите гороскоп")
    card = fin["cards"][0]
    assert any("15,00 ₽ в сутки" in r["value"] for r in card["rows"]), card
    assert "гороскопом" in card["note"]
    fin = chat(client(11), "подключите пакет 3 гб")
    card = fin["cards"][0]
    assert any("230,00 ₽ разово" in r["value"] for r in card["rows"]), card
    assert "3 ГБ" in card["note"]


@pytest.mark.parametrize("n", [4, 6, 7])
def test_m4_regulation_buttons_have_price(n):
    fin = chat(client(n), "не работает интернет")
    card = fin["cards"][0]
    assert card["buttons"], card
    text = json.dumps(card["rows"], ensure_ascii=False)
    assert "₽" in text or "бесплатно" in text, card
    if n == 4:
        assert "230,00 ₽ разово" in text and "Перезагрузка" in text and "сдвигается" in card["note"]


# ---- M5 ----
def _press(c, code="1244", op="activate"):
    r = c.post("/api/action/request", json={"service_code": code, "op": op})
    assert r.status_code == 200, r.text
    return r.json()


def test_m5_sms_hint_only_in_debug():
    c = client(6)
    chat(c, "не работает интернет")
    _press(c)
    did = c.session_json["dialog_id"]
    hints = [e for e in bus.history(did) if e["type"] == "sms_hint"]
    assert len(hints) == 1 and hints[0]["audience"] == "debug"
    assert hints[0]["payload"]["text"] == f"код из SMS (мок): {server.LAST_SMS['9000000006']}"
    assert not visible(hints[0], False)
    # абонент без ключа команды: события нет вообще
    p = client(team=False, token="sub6")
    chat(p, "не работает интернет")
    _press(p)
    assert not [e for e in bus.history(p.session_json["dialog_id"]) if e["type"] == "sms_hint"]
    assert not any(l.get("violation") for l in server.CALL_LOG)       # /sms не вызывался


# ---- M6 ----
@pytest.mark.parametrize("text,intent", [("не работает интернет 79161234567", 1), ("Баланс 9161234567", 15),
                                         ("Сменить тариф 89000540436 Власова Елена Евгеньевна", 8)])
def test_m6_number_does_not_break_intent(text, intent):
    fin = chat(client(1), text)
    assert fin["intent_id"] == intent, fin
    assert "только с вашим номером" in fin["text"]        # чужой номер: решение S1 отдельно
    assert [l for l in server.CALL_LOG if l["path"] in ("/services/check", "/services/confirm")] == []


def test_m6_own_number_in_text_still_works():
    fin = chat(client(6), "не работает интернет 9000000006")
    assert fin["intent_id"] == 1 and fin["cards"]


# ---- скрин владельца ----
def test_screen_unsure_goes_to_clarify_not_charges():
    c = client(8)
    fin = chat(c, "ЧТо у меня с почками")
    assert fin["intent_id"] == 0 and fin["decision"] == "clarify" and not fin["cards"], fin
    msg = [e for e in bus.history(c.session_json["dialog_id"]) if e["type"] == "message"][-1]
    assert 2 <= len(msg["payload"]["chips"]) <= 3
    assert not [l for l in server.CALL_LOG if l["path"] == "/detalization"]


def test_screen_charges_hide_zero_and_number_names():
    fin = chat(client(8), "За что с меня списали деньги?")
    b = blob(fin)
    assert "89000000000" not in b and "84952000000" not in b and "0,00 ₽" not in b, b
    assert fin["cards"] and all(not r["value"].startswith("0,00") for r in fin["cards"][0]["rows"])


def test_screen_debug_events_and_timings():
    c = client(8)
    chat(c, "Сколько у меня на счету?")
    ev = bus.history(c.session_json["dialog_id"])
    types = [e["type"] for e in ev]
    assert "classifier" in types and "route" in types and "normalize" in types
    assert types.index("classifier") < types.index("route")
    for e in ev:
        if e["type"] in ("normalize", "classifier", "route", "stage"):
            assert isinstance(e["payload"]["t_ms"], int), e
    summ = [e for e in ev if e["type"] == "summary"][-1]["payload"]
    assert isinstance(summ["first_status_ms"], int) and summ["total_ms"] >= summ["first_status_ms"]
    # и через SSE-фильтр: debug-события видит только debug-сессия
    assert all(visible(e, True) for e in ev) and not all(visible(e, False) for e in ev)


def test_screen_subscribers_all_from_config():
    assert len(sess.subscribers_list()) == 11
