"""e2e через TestClient на моке стенда (в процессе), без LLM."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import session as sess
from app.main import app
from stand_mock import server

ASGI = httpx.ASGITransport(app=server.app)


@pytest.fixture(autouse=True)
def inproc_stand(monkeypatch):
    from app.stand.client import StandClient
    server.reset()
    monkeypatch.setattr(sess, "stand_factory",
                        lambda msisdn, on_event: StandClient(msisdn, base_url="http://stand", transport=ASGI, on_event=on_event))
    yield


def open_session(c, n=None, team=False):
    if team:
        c.cookies.set("team_key", "test-team-key")
    r = c.post("/api/session", json={"subscriber": n} if n else {})
    assert r.status_code == 200, r.text
    return r.json()


def chat(c, text):
    r = c.post("/api/chat", json={"text": text})
    assert r.status_code == 200
    lines = [json.loads(l) for l in r.text.strip().split("\n")]
    assert lines[0]["type"] == "status"
    return lines[-1]


def sub_client(n):
    c = TestClient(app)
    c.__enter__()
    c.cookies.set("team_key", "test-team-key")
    open_session(c, n)
    return c


# причина регламента -> (подстрока ответа, сумма, если есть)
EXPECT = {
    1: ("белого списка", None), 2: ("охлаждени", None), 3: ("не списана", "193,01 ₽"), 4: ("закончился", None),
    5: ("минус", "60,00 ₽"), 6: ("не подключена", None), 7: ("Доступный интернет", None), 8: ("в порядке", None),
}


@pytest.mark.parametrize("n", range(1, 9))
def test_internet_8_subscribers(n):
    c = sub_client(n)
    fin = chat(c, "У меня не работает интернет, что делать?")
    assert fin["intent_id"] == 1 and fin["decision"] == "self"
    blob = fin["text"] + json.dumps(fin["cards"], ensure_ascii=False)
    sub, amount = EXPECT[n]
    assert sub in blob, blob
    if amount:
        assert amount in blob
    assert fin["status_first_ms"] is not None
    c.__exit__(None, None, None)


def test_amount_numbers_have_sources():
    c = sub_client(3)
    fin = chat(c, "не работает интернет")
    assert any(x["value"].startswith("193,01") and x["source"] for x in fin["numbers"])
    assert all(x["source"] for x in fin["numbers"])


def test_cards_balance_tariff():
    c = sub_client(3)
    assert "120,00 ₽" in json.dumps(chat(c, "сколько у меня на счету?")["cards"], ensure_ascii=False)
    fin = chat(c, "когда спишется абонплата?")
    assert "20 декабря" in json.dumps(fin["cards"], ensure_ascii=False)


def test_full_action_flow_with_sms():
    c = sub_client(6)
    fin = chat(c, "не работает интернет")
    btn = fin["cards"][0]["buttons"][0]["action"]
    assert btn == {"service_code": "1244", "op": "activate"}
    assert not [l for l in server.CALL_LOG if l["path"] == "/services/check"]
    r = c.post("/api/action/request", json=btn).json()
    code = server.LAST_SMS["9000000006"]
    bad = c.post("/api/action/confirm", json={"action_id": r["action_id"], "sms_code": "000000" if code != "000000" else "111111"})
    assert bad.status_code == 400
    ok = c.post("/api/action/confirm", json={"action_id": r["action_id"], "sms_code": code})
    assert ok.status_code == 200 and ok.json()["ok"]
    again = c.post("/api/action/confirm", json={"action_id": r["action_id"], "sms_code": code})
    assert again.status_code == 400
    fin = chat(c, "не работает интернет")
    assert "в порядке" in fin["text"]


def test_handoff_refund():
    c = sub_client(11 - 3)
    fin = chat(c, "Списали дважды за тариф, верните деньги")
    assert fin["decision"] == "handoff" and "оператор" in fin["text"].lower()
    assert server.HANDOFFS and "Слова абонента" in server.HANDOFFS[-1]["summary"]


def test_clarify_chips():
    c = sub_client(1)
    fin = chat(c, "Здравствуйте")
    assert fin["decision"] == "clarify"
    ev = [e for e in __import__("app.bus", fromlist=["bus"]).bus.history(open_session(c)["dialog_id"])]
    assert isinstance(ev, list)


def test_events_order_and_audience():
    from app.bus import bus
    c = TestClient(app)
    d = open_session(c)
    assert "debug" not in d
    chat(c, "не работает интернет")
    evs = bus.history(d["dialog_id"])
    types = [e["type"] for e in evs]
    assert types.index("classifier") < types.index("stage") < types.index("message")
    assert any(e["type"] == "message" and e["audience"] == "user" for e in evs)
    assert all(e["audience"] != "debug" or e["type"] != "message" for e in evs)


@pytest.mark.parametrize("n", [12, 13])
def test_stand_login_403_is_handoff(monkeypatch, n):
    """Абонент 12 (10003) и 13 (10030): вход 403 -> передача оператору, decision=handoff (не self)."""
    from app import testmain
    for k, v in {"TEST_API": "1", "TEST_API_KEY": "k" * 20, "STAND_MODE": "mock"}.items():
        monkeypatch.setenv(k, v)
    with TestClient(testmain.app, client=("127.0.0.1", 40000)) as c:
        r = c.post("/api/test/session", headers={"X-Test-Key": "k" * 20}, json={"msisdn": f"90000000{n}"})
        assert r.status_code == 200, r.text
        r = c.post("/api/chat", json={"dialog_id": r.json()["dialog_id"], "text": "У меня не работает интернет, что делать?"})
        fin = json.loads(r.text.strip().split("\n")[-1])
        assert fin["decision"] == "handoff", fin
        assert "оператор" in fin["text"].lower()
