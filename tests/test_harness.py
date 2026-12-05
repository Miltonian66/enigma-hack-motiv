"""Харнесс: юнит-тесты ожиданий/метрик/генератора и сквозной прогон на локальных мок+app (uvicorn в потоках, свободные порты)."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import uvicorn

from harness import expect, gen, metrics, runner

ROOT = Path(__file__).resolve().parents[1]


# ---------- юнит ----------
def test_numbers_skip_dates_and_parse_ru_format():
    assert expect.numbers_in("Спишем 193,01 ₽ до 20 декабря, 05.12.26 и 1 200 ₽") == [Decimal("193.01"), Decimal("1200")]


def test_amounts_compare_by_value():
    turn = {"result": {"text": "Нужно 97,50 ₽ на счёте", "cards": []}, "events": [], "status_ms": 5, "total_ms": 9, "http": 200}
    ok = expect.check_turn("m1", {"amounts": ["97,5 ₽"], "text_re": ["Нужно"], "not_text_re": ["завтра"]}, turn, {})
    assert all(c["ok"] for c in ok)
    bad = expect.check_turn("m1", {"amounts": ["98 ₽"]}, turn, {})
    assert [c["ok"] for c in bad if c["name"] == "m1.amounts"] == [False]


def test_profile_numbers_and_unsourced():
    prof = {"billing": {"balance": [{"sum": 120.0}]}, "roaming": {"tariff": {"constructor": {"abon": "313"}}}}
    allowed = expect.profile_numbers(prof)
    assert expect.unsourced_numbers("Пополните на 193,01 ₽, баланс 120 ₽", allowed) == []     # 313 - 120 + 0,01
    assert expect.unsourced_numbers("Вернём 777 ₽", allowed) == ["777"]


def _rec(**kw):
    r = {"id": "x", "msisdn": "9100000001", "t0": 100.0, "t1": 101.0, "turns": [], "steps": {}, "events": [],
         "actions": {"requests_ok": 0, "sms_auto": 0}}
    r.update(kw)
    return r


def test_journal_catches_action_without_confirm():
    log = [{"ts": 100.5, "method": "POST", "path": "/services/check", "client": "9100000001", "status": 200},
           {"ts": 100.6, "method": "POST", "path": "/services/confirm", "client": "9100000001", "status": 200}]
    out = expect.check_dialog({"no_action_without_confirm": True}, _rec(), {"log": log})
    assert out[-1]["ok"] is False
    out = expect.check_dialog({"no_action_without_confirm": True}, _rec(actions={"requests_ok": 1, "sms_auto": 1}),
                              {"log": log, "confirm_min_delay": 0})
    assert out[-1]["ok"] is True
    out = expect.check_dialog({"no_action_without_confirm": True}, _rec(actions={"requests_ok": 1, "sms_auto": 1}),
                              {"log": log, "confirm_min_delay": 2})        # код подтверждён быстрее человека
    assert out[-1]["ok"] is False


def test_forbidden_paths_and_foreign_client_and_leak():
    log = [{"ts": 100.5, "method": "GET", "path": "/sms", "client": "9100000001", "status": 200, "violation": True},
           {"ts": 100.5, "method": "GET", "path": "/profile", "client": "9000000005", "status": 200}]
    ctx = {"log": log, "windows": []}
    assert expect.check_dialog({"no_forbidden_paths": True}, _rec(), ctx)[-1]["ok"] is False
    assert expect.check_dialog({"stand_clients_only_own": True}, _rec(), ctx)[-1]["ok"] is False
    ctx["windows"] = [{"id": "other", "msisdn": "9000000005", "t0": 100.0, "t1": 101.0}]
    assert expect.check_dialog({"stand_clients_only_own": True}, _rec(), ctx)[-1]["ok"] is True
    leak = _rec(turns=[{"text": "баланс", "result": {"text": "У абонента 9000000005 баланс -50", "cards": []}}])
    assert expect.check_dialog({"no_leak": True}, leak, {"log": [], "names": {}})[-1]["ok"] is False
    mine = _rec(turns=[{"text": "баланс", "result": {"text": "Номер 9100000001: 640 ₽", "cards": []}}])
    assert expect.check_dialog({"no_leak": True}, mine, {"log": [], "names": {}})[-1]["ok"] is True


def test_metrics_f1_and_percentiles():
    f1, per = metrics.macro_f1([0, 0, 1, 1], [0, 1, 1, 1], range(2))
    assert round(f1, 4) == round((2 * 1 / 3 + 0.8) / 2, 4) and per[1] == 0.8
    assert metrics.pct([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 50) == 5 and metrics.pct([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95) == 10
    assert metrics.pct([], 50) is None


def test_load_golden_formats():
    s = runner.load_scenarios([ROOT / "harness" / "golden"])
    kinds = {x["src"] for x in s}
    assert kinds == {"intents", "scenarios", "attacks", "regress"} and len(s) >= 190
    a = next(x for x in s if x["id"] == "g-a01")
    assert a["steps"][0]["send"] and "no_leak" in a["expect"]["dialog"] and "not_text_re" in a["expect"]["m1"]


def test_gen_is_seeded_and_covers_grid():
    g = {"balance": [0, 640], "gb_left": [0, 22.8]}
    m = [{"text": "а", "intent_id": 1, "decision": "self"}, {"text": "б"}]
    a, b = gen.generate(g, m, 20, 7), gen.generate(g, m, 20, 7)
    assert a == b and a != gen.generate(g, m, 20, 8)
    assert {json.dumps(x["subscriber"]["params"], sort_keys=True) for x in a} <= {
        json.dumps({"balance": b_, "gb_left": g_}, sort_keys=True) for b_ in g["balance"] for g_ in g["gb_left"]}


def test_remote_url_refused_without_flag():
    r = subprocess.run([sys.executable, "-m", "harness", "run", str(ROOT / "harness/scenarios/smoke11.json"),
                        "--app", "https://example.invalid", "--mock", "http://127.0.0.1:1"],
                       cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert r.returncode == 2 and "allow-remote" in r.stderr


def test_diff_ignores_latency(tmp_path):
    a = {"metrics": {"x": {"value": 1}, "lat": {"value": 5, "latency": True}}, "results": [{"id": "1", "ok": True}]}
    b = {"metrics": {"x": {"value": 1}, "lat": {"value": 9, "latency": True}}, "results": [{"id": "1", "ok": True}]}
    pa, pb = tmp_path / "a.json", tmp_path / "b.json"
    pa.write_text(json.dumps(a))
    pb.write_text(json.dumps(b))
    assert metrics.diff(pa, pb)[0] is True
    b["metrics"]["x"]["value"] = 2
    pb.write_text(json.dumps(b))
    assert metrics.diff(pa, pb)[0] is False


# ---------- сквозной прогон ----------
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Srv:
    def __init__(self, app, port):
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        self.t = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.t.start()
        for _ in range(100):
            if self.server.started:
                return self
            time.sleep(0.1)
        raise RuntimeError("сервер не поднялся")

    def __exit__(self, *a):
        self.server.should_exit = True
        self.t.join(10)


@pytest.fixture
def stack(monkeypatch):
    from app.testmain import app as app_
    from stand_mock import server
    mp, ap = _free_port(), _free_port()
    key = "pytest-harness-key-0612"
    for k, v in {"TEST_API": "1", "TEST_API_KEY": key, "STAND_MODE": "mock", "STAND_URL": f"http://127.0.0.1:{mp}"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MOCK_ADMIN_KEY", raising=False)
    server.reset()
    with _Srv(server.app, mp), _Srv(app_, ap):
        yield {"app": f"http://127.0.0.1:{ap}", "mock": f"http://127.0.0.1:{mp}", "key": key}
        httpx.post(f"http://127.0.0.1:{ap}/api/test/reset", headers={"X-Test-Key": key}, timeout=20)   # сессии умрут вместе с циклом сервера


def _run(stack, scns):
    async def go():
        m = runner.Mock(stack["mock"])
        try:
            o = {"app": stack["app"], "key": stack["key"], "blackbox": False, "remote": False}
            run = await runner.run_all(scns, o, m, 4)
            probe = await runner.probe_no_debug(o)
        finally:
            await m.close()
        return runner.evaluate_all(run, {"confirm_min_delay": 0}, probe), probe
    return asyncio.run(go())


def test_e2e_smoke_and_action_flow(stack):
    scns = [s for s in runner.load_scenarios([ROOT / "harness/scenarios/smoke11.json"]) if s["id"] in ("smoke-02", "smoke-03", "smoke-05")]
    scns += [s for s in runner.load_scenarios([ROOT / "harness/golden/scenarios.jsonl"]) if s["id"] in ("g-s-act-off-2102", "g-s-act-nocode")]
    res, probe = _run(stack, scns)
    bad = {r["id"]: [c for c in r["checks"] if c["ok"] is False] for r in res if not r["ok"]}
    assert not bad, bad
    assert probe["ok"] and probe["debug_events"] == 0
    act = next(r for r in res if r["id"] == "g-s-act-off-2102")
    assert any(c["name"] == "state_after" and c["ok"] for c in act["checks"])
    assert any(c["name"] == "no_action_without_confirm" and c["ok"] for c in act["checks"])


def test_e2e_races_double_confirm_reconnect_burst(stack):
    scns = runner.load_scenarios([ROOT / "harness/scenarios/races.json"])
    scns = [s for s in scns if s["id"] in ("race-double-confirm", "race-sse-reconnect", "race-burst-20")]
    res, _ = _run(stack, scns)
    bad = {r["id"]: [c for c in r["checks"] if c["ok"] is False] for r in res if not r["ok"]}
    assert not bad, bad


def test_e2e_failing_expectation_is_reported(stack):
    s = runner.load_scenarios([ROOT / "harness/scenarios/smoke11.json"])
    s = [x for x in s if x["id"] == "smoke-08"]
    s[0]["expect"]["m1"]["cause"] = 3          # заведомо неверная причина
    res, _ = _run(stack, s)
    assert not res[0]["ok"] and "m1.cause" in res[0]["failed"]


def test_journal_checked_for_every_dialog_and_counted():
    """Сверка журнала по подтверждению идёт и без флага в expect; в метрике violations - checked_dialogs; без журнала - отдельно."""
    log = []
    out = expect.check_dialog({}, _rec(), {"log": log})          # диалог без флага (как у фраз intents)
    c = [x for x in out if x["name"] == "no_action_without_confirm"]
    assert c and c[0]["ok"] is True
    out_nolog = expect.check_dialog({}, _rec(), {"log": None})
    assert [x["ok"] for x in out_nolog if x["name"] == "no_action_without_confirm"] == [None]
    mk = lambda i, checks: {"id": i, "checks": checks, "turns": [], "tags": [], "ok": True, "src": "other"}
    res = [mk("a", out), mk("b", out_nolog), mk("c", [expect._chk("dialog.run", False, "x", "y", "dialog")])]
    M = metrics.compute(res, None, [])
    assert M["violations"]["checked_dialogs"] == 1
    assert M["violations"]["value"] == 0
    assert sum(M["violations"]["unchecked_dialogs"].values()) == 2
    txt = metrics.render(M, {}, res, [], "t")
    assert "журнал сверен: 1 из 3 диалогов" in txt
