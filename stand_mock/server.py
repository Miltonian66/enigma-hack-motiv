"""Заглушка стенда Мотива. Формат полей — наше допущение; под реальный стенд правится
вместе с адаптером в app/stand/client.py. Все методы: POST /{method}, JSON-тело с msisdn."""
import asyncio
import copy
import json
import math
import os
import random
import secrets
import time
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

FIXTURES = Path(__file__).parent / "fixtures" / "subscribers.json"
SERVICE_NAMES = {"1244": "Мобильный интернет", "2027": "Доступный интернет",
                 "2207": "Охлаждение SIM", "2208": "Охлаждение SIM",
                 "PKG_3GB_230": "Пакет 3 ГБ"}  # TODO: реальный код пакета 3 ГБ
SERVICE_PRICES = {"PKG_3GB_230": "230.00"}

app = FastAPI(title="stand-mock")
security = HTTPBasic(auto_error=True)
STATE: dict = {}
CALL_LOG: list = []
PENDING: dict = {}   # msisdn -> {"code","action","service_code"}


def reset():
    STATE.clear()
    STATE.update(copy.deepcopy(json.loads(FIXTURES.read_text(encoding="utf-8"))))
    CALL_LOG.clear()
    PENDING.clear()


reset()


def auth(creds: HTTPBasicCredentials = Depends(security)):
    login = os.environ.get("STAND_LOGIN", "stand")
    pwd = os.environ.get("STAND_PASSWORD", "stand")
    ok = secrets.compare_digest(creds.username, login) and secrets.compare_digest(creds.password, pwd)
    if not ok:
        raise HTTPException(401, "bad credentials", headers={"WWW-Authenticate": "Basic"})


async def delay():
    scale = float(os.environ.get("MOCK_LATENCY", "1"))
    if scale <= 0:
        return
    if random.random() < 0.03:
        t = random.uniform(2.0, 4.5)
    else:
        t = min(4.5, random.lognormvariate(math.log(0.6), 0.3))
    await asyncio.sleep(t * scale)


def find(msisdn: str) -> dict:
    for tok, s in STATE.items():
        if s["msisdn"] == msisdn or tok == msisdn:
            return s
    raise HTTPException(404, "subscriber not found")


def log(method: str, body: dict, result: dict):
    CALL_LOG.append({"ts": time.time(), "method": method, "msisdn": body.get("msisdn"),
                     "args": {k: v for k, v in body.items() if k != "msisdn"}, "ok": "error" not in result})


async def handle(method: str, request: Request) -> dict:
    await delay()
    try:
        body = await request.json()
    except Exception:
        body = {}
    result = DISPATCH[method](body)
    log(method, body, result)
    return result


def _billing(b):
    s = find(b.get("msisdn", ""))
    return {"msisdn": s["msisdn"], "tariff": {"name": s["tariff"]}, "balance": s["balance"],
            "services": [{"code": c, "name": SERVICE_NAMES.get(c, c), "price": SERVICE_PRICES.get(c)} for c in s["services"]],
            "packages": {"internet_mb_left": s["internet_mb_left"]},
            "restrictions": s["restrictions"], "payments": s["payments"]}


def _tariff(b):
    s = find(b.get("msisdn", ""))
    return {"fee": s["fee"], "charge_status": s["charge_status"], "next_charge_date": s["next_charge_date"]}


def _owner(b):
    s = find(b.get("msisdn", ""))
    return {"owner": s["owner"]["name"], "region": s["owner"]["region"]}


def _detal(b):
    s = find(b.get("msisdn", ""))
    return {"period": [b.get("date_from"), b.get("date_to")],
            "categories": [{"name": "Абонентская плата", "sum": s["fee"]}, {"name": "Интернет", "sum": "0.00"}],
            "operations": [{"date": s["next_charge_date"], "name": "Абонентская плата", "sum": s["fee"]}]}


def _check(b):
    s = find(b.get("msisdn", ""))
    action, code = b.get("action"), b.get("service_code")
    if action not in ("activate", "deactivate") or code not in SERVICE_NAMES:
        return {"error": "service_unavailable"}
    if action == "activate" and code in s["services"] and code in ("1244", "2027"):
        return {"error": "already_active"}
    sms = f"{secrets.randbelow(10**6):06d}"
    PENDING[s["msisdn"]] = {"code": sms, "action": action, "service_code": code}
    return {"available": True, "sms_sent": True, "price": SERVICE_PRICES.get(code)}


def _change(action):
    def f(b):
        s = find(b.get("msisdn", ""))
        p = PENDING.get(s["msisdn"])
        code = b.get("service_code")
        if not p or p["action"] != action or p["service_code"] != code or b.get("sms_code") != p["code"]:
            return {"error": "bad_sms_code"}
        del PENDING[s["msisdn"]]   # одноразовый
        if action == "activate":
            if code == "PKG_3GB_230":
                s["internet_mb_left"] += 3072
                s["balance"] = str(Decimal(s["balance"]) - Decimal("230.00"))
            elif code not in s["services"]:
                s["services"].append(code)
        elif code in s["services"]:
            s["services"].remove(code)
        return {"status": "ok", "service_code": code, "action": action}
    return f


def _pay(b):
    s = find(b.get("msisdn", ""))
    amount = b.get("amount")
    if amount is None or float(amount) <= 0:
        return {"error": "bad_amount"}
    return {"url": f"https://pay.mock.local/{s['msisdn']}?sum={amount}"}


def _kb(b):
    q = str(b.get("query", "")).lower()
    arts = [
        {"id": "kb-wl", "title": "Белые списки: доступные сервисы", "url": "https://mock.local/kb/whitelist",
         "text": "При ограничениях доступны сервисы из списка. Срок снятия ограничений не определён."},
        {"id": "kb-3gb", "title": "Пакет 3 ГБ", "url": "https://mock.local/kb/3gb", "text": "Пакет 3 ГБ стоит 230 ₽."},
        {"id": "kb-apn", "title": "Настройка точки доступа", "url": "https://mock.local/kb/apn",
         "text": "APN: internet.motiv. Включите и выключите авиарежим."},
        {"id": "kb-cool", "title": "Период охлаждения SIM", "url": "https://mock.local/kb/cooling",
         "text": "После смены SIM действует период охлаждения; пройдите проверку."},
    ]
    hits = [a for a in arts if any(w in (a["title"] + a["text"]).lower() for w in q.split())]
    return {"articles": hits or arts[:1]}


def _handoff(b):
    find(b.get("msisdn", ""))
    return {"status": "queued", "ticket": "T-" + secrets.token_hex(3)}


DISPATCH = {"get_billing": _billing, "get_tariff_status": _tariff, "get_owner": _owner,
            "get_detalization": _detal, "check_service_available": _check,
            "activate_service": _change("activate"), "deactivate_service": _change("deactivate"),
            "payment_link": _pay, "search_kb": _kb, "handoff_to_operator": _handoff}


def _route(method):
    async def endpoint(request: Request, _=Depends(auth)):
        r = await handle(method, request)
        return JSONResponse(r, status_code=400 if "error" in r else 200)
    return endpoint


for _m in DISPATCH:
    app.post("/" + _m)(_route(_m))


@app.get("/_log")
def get_log(_=Depends(auth)):
    return CALL_LOG


@app.get("/_sms/{msisdn}")
def get_sms(msisdn: str, _=Depends(auth)):
    """Тестовая «SMS»: у настоящего стенда код приходит абоненту."""
    return PENDING.get(msisdn, {})


@app.post("/_reset")
def post_reset(_=Depends(auth)):
    reset()
    return {"ok": True}
