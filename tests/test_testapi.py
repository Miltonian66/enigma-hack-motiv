"""Тестовое API: его нет в app.main ни при каком окружении; в testmain закрыто флагами, loopback и прокси-заголовками."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import session as sess
from app.main import app as main_app
from app import testmain
from stand_mock import server

KEY = "k" * 20
ASGI = httpx.ASGITransport(app=server.app)
ON = {"TEST_API": "1", "TEST_API_KEY": KEY, "STAND_MODE": "mock"}
H = {"X-Test-Key": KEY}


def env(monkeypatch, **kw):
    for k in ("TEST_API", "TEST_API_KEY", "STAND_MODE"):
        monkeypatch.delenv(k, raising=False)
    for k, v in kw.items():
        monkeypatch.setenv(k, v)


def local(app=testmain.app):
    return TestClient(app, client=("127.0.0.1", 40000))


def test_main_has_no_test_routes(monkeypatch):
    env(monkeypatch, **ON)
    paths = [getattr(r, "path", "") for r in main_app.routes]
    assert not [p for p in paths if p.startswith("/api/test")]
    c = local(main_app)
    for m, p in (("get", "/api/test/ping"), ("post", "/api/test/session"), ("post", "/api/test/reset")):
        assert getattr(c, m)(p, headers=H).status_code in (404, 405)


@pytest.mark.parametrize("path,method", [("/api/test/ping", "get"), ("/api/test/session", "post"), ("/api/test/reset", "post")])
def test_testmain_without_flags_404(monkeypatch, path, method):
    env(monkeypatch)
    assert local().request(method.upper(), path, headers=H, json={"msisdn": "9000000008"}).status_code == 404
    env(monkeypatch, TEST_API_KEY=KEY, STAND_MODE="mock")            # нет TEST_API=1
    assert local().request(method.upper(), path, headers=H, json={"msisdn": "9000000008"}).status_code == 404
    env(monkeypatch, TEST_API="1", STAND_MODE="mock")                # нет ключа
    assert local().request(method.upper(), path, headers=H, json={"msisdn": "9000000008"}).status_code == 404
    env(monkeypatch, TEST_API="1", TEST_API_KEY="short", STAND_MODE="mock")   # ключ короче 16
    assert local().request(method.upper(), path, headers={"X-Test-Key": "short"}, json={"msisdn": "9000000008"}).status_code == 404
    env(monkeypatch, TEST_API="1", TEST_API_KEY=KEY)                 # STAND_MODE не задан явно
    assert local().request(method.upper(), path, headers=H, json={"msisdn": "9000000008"}).status_code == 404
    env(monkeypatch, TEST_API="1", TEST_API_KEY=KEY, STAND_MODE="real")
    assert local().request(method.upper(), path, headers=H, json={"msisdn": "9000000008"}).status_code == 404


def test_testmain_proxy_headers_and_remote_404(monkeypatch):
    env(monkeypatch, **ON)
    assert local().get("/api/test/ping", headers=H).status_code == 200
    for hdr in ({"X-Forwarded-For": "1.2.3.4"}, {"X-Forwarded-Proto": "https"}, {"Forwarded": "for=1.2.3.4"}):
        assert local().get("/api/test/ping", headers={**H, **hdr}).status_code == 404
    assert TestClient(testmain.app, client=("203.0.113.5", 1)).get("/api/test/ping", headers=H).status_code == 404
    assert local().get("/api/test/ping").status_code == 404                              # нет ключа
    assert local().get("/api/test/ping", headers={"X-Test-Key": "x" * 20}).status_code == 404   # неверный ключ


def test_testmain_serves_main_app(monkeypatch):
    env(monkeypatch)
    c = local()
    h = c.get("/api/health").json()
    assert h["ok"] is True and h["mode"] in ("mock", "real") and isinstance(h["readonly"], bool) and "provider" in h
    assert not any(k for k in h if "key" in k.lower() or "token" in k.lower() or "secret" in k.lower())
    assert "html" in c.get("/").headers["content-type"]


def test_session_chat_reset(monkeypatch):
    from app.stand.client import StandClient
    env(monkeypatch, **ON)
    server.reset()
    monkeypatch.setattr(sess, "stand_factory",
                        lambda msisdn, on_event: StandClient(msisdn, base_url="http://stand", transport=ASGI, on_event=on_event))
    with local() as c:   # один event loop на все запросы: сессия закрывается в том же цикле, где открыта
        assert c.post("/api/test/session", headers=H, json={"msisdn": "bad"}).status_code == 422
        r = c.post("/api/test/session", headers=H, json={"msisdn": "9000000008"})
        assert r.status_code == 200
        did = r.json()["dialog_id"]
        r = c.post("/api/chat", json={"dialog_id": did, "text": "Сколько у меня на счету?"})
        fin = json.loads(r.text.strip().split("\n")[-1])
        assert fin["intent_id"] == 15
        ev = c.post("/api/test/reset", headers=H).json()
        assert ev["closed"] == 1
        assert c.post("/api/chat", json={"dialog_id": did, "text": "привет"}).status_code == 403
