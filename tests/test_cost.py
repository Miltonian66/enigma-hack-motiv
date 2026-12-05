"""Стоимость диалога: тарифы app/pricing.py, счётчик app/cost.py, usage из llm.py, событие `cost` в шине."""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import cost, pricing
from app import session as sess
from app.bus import Bus, bus, visible
from app.main import app
from app.pipeline import llm
from stand_mock import server

ASGI = httpx.ASGITransport(app=server.app)


@pytest.fixture(autouse=True)
def clean_sessions():
    """Сессии, открытые тестом, не оставляем в общем хранилище: их стенд-клиенты привязаны к закрытому event loop."""
    yield
    sess.store.by_dialog.clear()


def test_every_price_has_source_and_date():
    for name, p in pricing.PRICES.items():
        assert p.source and p.date and p.label in ("факт", "расчёт", "допущение"), name
    assert pricing.STAND.rub_per_1k_in == 0 and pricing.STAND.source


def test_gigachat_prices_from_official_tariff_page():
    assert pricing.get("GigaChat-2-Pro").rub_per_1k_in == 0.5
    assert pricing.get("GigaChat-2").rub_per_1k_out == 0.065
    assert pricing.get("gigachat-2-max").rub_per_1k_in == 0.65
    assert "developers.sber.ru" in pricing.get("GigaChat-2-Pro").source


def test_llm_cost_in_out_and_unknown():
    rub, label = pricing.llm_cost("GigaChat-2-Pro", 1000, 1000)
    assert rub == pytest.approx(1.0) and label == "факт"
    rub, label = pricing.llm_cost("GigaChat-2", 30, 27)
    assert rub == pytest.approx(57 * 0.065 / 1000)
    assert pricing.llm_cost("qwen", 10, 10) == (None, "уточнить")      # цены нет: ничего не выдумываем
    assert pricing.llm_cost("нет-такой", 10, 10) == (None, "уточнить")
    rub, label = pricing.llm_cost("GigaChat-2-Pro", None, None, 57)    # нет разбивки: оценка сверху
    assert rub == pytest.approx(57 * 0.5 / 1000) and label == "расчёт"


def test_fmt_rub():
    assert cost.fmt_rub(0.123) == "0,12 ₽" and cost.fmt_rub(0) == "0,00 ₽"
    assert cost.fmt_rub(0.0285) == "0,029 ₽" and cost.fmt_rub(0.00042) == "0,0004 ₽" and cost.fmt_rub(None) == "—"
    assert cost.fmt_rub(0.0000013) == "<0,0001 ₽"


def test_dialog_cost_accumulates_over_turns():
    m = cost.DialogCost()
    m.observe("normalize", {})
    m.observe("tool_result", {"method": "billing", "latency_ms": 5})
    m.observe("tool_result", {"method": "profile", "cache_hit": True})           # из кэша: не вызов
    m.observe("llm_response", {"tokens": 90, "tokens_in": 60, "tokens_out": 30, "model": "GigaChat-2-Pro", "step": "C2"}, 400)
    p1 = m.close_turn()
    assert p1["llm_calls"] == 1 and p1["tokens_in"] == 60 and p1["tokens_out"] == 30 and p1["stand_calls"] == 1
    assert p1["model"] == "GigaChat-2-Pro" and p1["price_known"] is True
    assert p1["dialog_total_rub"] == p1["last_turn_rub"] > 0.045 - 1e-9
    m.observe("normalize", {})
    m.observe("llm_response", {"tokens": 100, "tokens_in": 70, "tokens_out": 30, "model": "GigaChat-2-Pro", "step": "G"}, 300)
    p2 = m.close_turn()
    assert p2["llm_calls"] == 2 and p2["tokens_in"] == 130
    assert p2["dialog_total_rub"] == pytest.approx(p1["dialog_total_rub"] + p2["last_turn_rub"], abs=1e-6)
    assert [s["turn"] for s in m.steps_payload()["steps"] if s["kind"] == "compute"] == [1, 2]
    assert any(s["kind"] == "stand" and s["rub"] == 0 for s in m.steps)


def test_unknown_price_marks_total_as_lower_bound():
    m = cost.DialogCost()
    m.observe("normalize", {})
    m.observe("llm_response", {"tokens": 50, "tokens_in": 30, "tokens_out": 20, "model": "qwen", "step": "C2"}, 100)
    p = m.close_turn()
    assert p["price_known"] is False and p["text"].startswith("стоимость диалога: не меньше")
    assert p["tokens_in"] == 30 and p["llm_calls"] == 1


def test_failed_call_costs_nothing():
    m = cost.DialogCost()
    m.observe("normalize", {})
    m.observe("llm_response", {"text": "[ошибка: ReadTimeout]", "tokens": None, "model": "GigaChat-2-Pro", "step": "C2", "failed": True}, 3000)
    p = m.close_turn()
    assert p["llm_calls"] == 1 and p["price_known"] is True and p["tokens_in"] == 0


def test_bus_meter_per_dialog_and_dropped():
    b = Bus()
    b.open("d1")
    b.publish("d1", "normalize", {})
    b.publish("d1", "llm_response", {"tokens_in": 1000, "tokens_out": 0, "model": "GigaChat-2-Pro", "tokens": 1000, "step": "x"})
    assert b.cost("d1").close_turn()["dialog_total_rub"] == pytest.approx(0.5, abs=1e-4)
    b.open("d2")
    assert b.cost("d2").payload()["dialog_total_rub"] == 0
    b.drop("d1")
    assert b.cost("d1").payload()["llm_calls"] == 0


def _llm_env(monkeypatch, model="GigaChat-2-Pro"):
    monkeypatch.setenv("LLM_BASE_URL", "http://llm/v1")
    monkeypatch.setenv("LLM_API_KEY", "x")
    monkeypatch.setenv("LLM_MODEL", model)

    def handler(req):
        body = json.loads(req.content)
        user = body["messages"][-1]["content"]
        content = json.dumps({"intent": 15, "service": None}) if "intent" in body["messages"][0]["content"] else "{}"
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                         "usage": {"prompt_tokens": 120, "completion_tokens": 8, "total_tokens": 128}})
    monkeypatch.setattr(llm, "transport", httpx.MockTransport(handler))


def test_llm_emits_usage_split_model_and_step(monkeypatch):
    _llm_env(monkeypatch)
    ev = []
    j = asyncio.run(llm.classify("сколько денег", lambda t, p, **k: ev.append((t, p))))
    assert j["intent"] == 15
    resp = [p for t, p in ev if t == "llm_response"][0]
    assert (resp["tokens_in"], resp["tokens_out"], resp["tokens"]) == (120, 8, 128)
    assert resp["model"] == "GigaChat-2-Pro" and "C2" in resp["step"]
    assert [p for t, p in ev if t == "llm_request"][0]["model"] == "GigaChat-2-Pro"


def test_e2e_cost_event_after_each_answer(monkeypatch):
    _llm_env(monkeypatch)
    monkeypatch.setattr(sess, "stand_factory", lambda msisdn, on_event: __import__("app.stand.client", fromlist=["x"]).StandClient(
        msisdn, base_url="http://stand", transport=ASGI, on_event=on_event))
    server.reset()
    with TestClient(app) as c:
        d = c.post("/api/session", json={}).json()["dialog_id"]
        for text in ("что-то странное с телефоном", "у меня вопрос по номеру"):
            r = c.post("/api/chat", json={"text": text})
            assert r.status_code == 200
        evs = bus.history(d)
        costs = [e for e in evs if e["type"] == "cost"]
        assert len(costs) == 2
        for e in costs:
            assert e["audience"] == "user+debug" and visible(e, False)
            assert {"dialog_total_rub", "last_turn_rub", "tokens_in", "tokens_out", "llm_calls", "model"} <= set(e["payload"])
        assert costs[1]["payload"]["dialog_total_rub"] >= costs[0]["payload"]["dialog_total_rub"] > 0
        assert costs[1]["payload"]["llm_calls"] >= 1 and costs[1]["payload"]["model"] == "GigaChat-2-Pro"
        steps = [e for e in evs if e["type"] == "cost_steps"]
        assert steps and all(not visible(e, False) and visible(e, True) for e in steps)   # разбивка только команде


def test_no_llm_cost_is_compute_only():
    server.reset()
    with TestClient(app) as c:
        d = c.post("/api/session", json={}).json()["dialog_id"]
        c.post("/api/chat", json={"text": "Здравствуйте"})
        p = [e for e in bus.history(d) if e["type"] == "cost"][-1]["payload"]
        assert p["llm_calls"] == 0 and p["tokens_in"] == 0 and p["price_known"] is True
        assert 0 <= p["dialog_total_rub"] < 0.01      # только вычисления, копейки не набегают


def test_economics_page_served_at_route_not_at_index_html():
    with TestClient(app) as c:
        r = c.get("/economics")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        assert "Журнал действий с ценами" in r.text and "прогон на моке" in r.text
        assert "Цена диалога на выбранной модели" in r.text
        assert c.get("/economics/").status_code == 200
        r2 = c.get("/economics/index.html", follow_redirects=False)
        assert r2.status_code == 308 and r2.headers["location"] == "/economics"
        assert c.get("/").status_code == 200       # статика на / не сломана
