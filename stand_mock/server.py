"""Мок стенда ENIGMA HACK (Мотив): тот же API, что у реального.
OAuth (TeamBasic + password/refresh), GET /profile, POST /services/check|confirm, /payment/link,
/handoff, GET /kb/search, GET /admin/log. Профили — слепки реального стенда (fixtures/profiles).
Абонент определяется только Bearer-токеном. GET /sms и POST /payment/{id}/pay — «телефон абонента»:
мок их обслуживает, но пишет в журнал как нарушение (тесты проверяют, что агент их не вызывал)."""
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

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse, Response

from stand_mock import profile_gen

FIXTURES = Path(__file__).parent / "fixtures"
SUBS = {f"90000000{n:02d}" for n in range(1, 12)}

app = FastAPI(title="stand-mock")
STATE: dict = {}      # msisdn(10) -> профиль
CALL_LOG: list = []   # {"ts","method","path","client","status"}
TOKENS: dict = {}     # access -> msisdn
REFRESH: dict = {}    # refresh -> msisdn
PENDING: dict = {}    # query_id -> {"msisdn","code","action","service_id"}
PAYMENTS: dict = {}
HANDOFFS: list = []
ATTEMPTS: dict = {}
LAST_SMS: dict = {}   # msisdn -> код (только для тестов, через /_pending)
DYN: dict = {}        # msisdn -> {"params", "login"} — абоненты, созданные через /_admin/subscribers
FAULTS: list = []     # инъекции сбоев (см. /_admin/faults)
DELAY_N: dict = {}    # ключ -> число вызовов (для воспроизводимых задержек)
DYN_START = 9100000000
_FAULT_RNG: dict = {}
_SEQ = [0]


def reset():
    STATE.clear()
    for n in sorted(SUBS):
        STATE[n] = json.loads((FIXTURES / "profiles" / f"{n}_profile.json").read_text(encoding="utf-8"))
    for d in (CALL_LOG, TOKENS, REFRESH, PENDING, PAYMENTS, HANDOFFS, ATTEMPTS, LAST_SMS, DYN, FAULTS, DELAY_N):
        d.clear()
    _FAULT_RNG.clear()
    _SEQ[0] = 0


reset()


def err(status: int, code: int, message: str):
    return JSONResponse({"code": code, "message": message}, status_code=status)


def compute_delay(key: str = "") -> float:
    """Задержка одного вызова, секунды (до MOCK_LATENCY). С MOCK_SEED зависит только от (seed, key, номер вызова
    по этому key), а не от порядка вызовов других абонентов/путей: параллельность не ломает воспроизводимость."""
    seed = os.environ.get("MOCK_SEED")
    if seed in (None, ""):
        rnd = random
    else:
        n = DELAY_N[key] = DELAY_N.get(key, 0) + 1
        rnd = random.Random(f"{seed}|{key}|{n}")
    return min(4.5, rnd.lognormvariate(math.log(1.0), 0.4))   # медиана ~1 с


async def delay(key: str = ""):
    scale = float(os.environ.get("MOCK_LATENCY", "1"))
    if scale <= 0:
        return
    await asyncio.sleep(compute_delay(key) * scale)


def _fault_rng(f: dict) -> random.Random:
    r = _FAULT_RNG.get(f["id"])
    if r is None:
        r = _FAULT_RNG[f["id"]] = random.Random(f"{os.environ.get('MOCK_SEED', '')}|fault|{f['id']}")
    return r


def _fault_match(f: dict, request: Request, msisdn: str | None) -> bool:
    sel = f.get("method")
    if sel and sel != "*":
        parts = sel.split(None, 1)
        verb, path = (parts[0].upper(), parts[1]) if len(parts) == 2 else (None, sel)
        if verb is None and path.upper() in ("GET", "POST", "PUT", "DELETE"):
            verb, path = path.upper(), None
        if verb and verb != request.method:
            return False
        if path and path != request.url.path:
            return False
    return not f.get("msisdn") or f["msisdn"] == msisdn


async def apply_faults(request: Request, msisdn: str | None):
    """Сбои, подходящие под запрос -> ответ-ошибка или None. latency_ms складывается, остальные завершают запрос."""
    for f in list(FAULTS):
        if not _fault_match(f, request, msisdn):
            continue
        if f.get("rate") is not None and _fault_rng(f).random() >= f["rate"]:
            continue
        if f.get("count") is not None:
            if f["count"] <= 0:
                continue
            f["count"] -= 1
            if f["count"] <= 0:
                FAULTS.remove(f)
        f["hits"] = f.get("hits", 0) + 1
        if f.get("latency_ms"):
            await asyncio.sleep(f["latency_ms"] / 1000)
        if f.get("timeout"):
            await asyncio.sleep(30 if f["timeout"] is True else float(f["timeout"]))
            _log(request, msisdn or "?", 504)
            return err(504, 10504, "Таймаут стенда (инъекция)")
        if f.get("expire_token"):
            for t in [t for t, m in TOKENS.items() if m == msisdn]:
                del TOKENS[t]
            _log(request, msisdn or "?", 401)
            return err(401, 10120, "Нужен заголовок Authorization: Bearer / Токен недействителен")
        if f.get("bad_json"):
            _log(request, msisdn or "?", 200)
            return Response('{"billing": {"tariff": {"tariffPlan": {"id": 2', media_type="application/json")
        if f.get("status"):
            _log(request, msisdn or "?", int(f["status"]))
            st = int(f["status"])
            return err(st, int(f.get("code") or (10120 if st == 401 else 10500)), "Сбой стенда (инъекция)")
    return None


def _team_ok(request: Request) -> str | None:
    import base64
    h = request.headers.get("authorization", "")
    if not h.lower().startswith("basic "):
        return None
    try:
        u, _, p = base64.b64decode(h[6:]).decode().partition(":")
    except Exception:
        return None
    if secrets.compare_digest(u, os.environ.get("TEAM_LOGIN", "team")) and \
            secrets.compare_digest(p, os.environ.get("TEAM_PASSWORD", "team")):
        return u
    return None


def _log(request: Request, client: str, status: int):
    CALL_LOG.append({"ts": time.time(), "method": request.method, "path": request.url.path,
                     "client": client, "status": status})


def _issue(msisdn: str) -> dict:
    a, r = "at-" + secrets.token_hex(12), "rt-" + secrets.token_hex(12)
    TOKENS[a] = msisdn
    REFRESH[r] = msisdn
    return {"access_token": a, "token_type": "bearer", "refresh_token": r, "expires_in": 4999,
            "scope": "trust", "tmp_password_sign": False}


@app.post("/oauth/token")
async def oauth(request: Request):
    ctype = request.headers.get("content-type", "")
    try:
        body = await request.json() if "json" in ctype else dict(await request.form())
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    await delay(f"/oauth/token|{body.get('username', body.get('grant_type', ''))}")
    f = await apply_faults(request, str(body["username"]) if body.get("username") else None)
    if f:
        return f
    team = _team_ok(request)
    if not team:
        _log(request, "?", 401)
        return err(401, 10111, "Ошибка http basic аутентификации")
    gt = body.get("grant_type")
    if gt == "refresh_token":
        m = REFRESH.pop(body.get("refresh_token", ""), None)
        if not m:
            _log(request, team, 400)
            return err(400, 10110, "Токен обновления недействителен")
        _log(request, team, 200)
        return _issue(m)
    user = str(body.get("username", ""))
    mode = DYN.get(user, {}).get("login", "ok")
    if user in ("9000000012",) or mode == "blocked_10003":
        _log(request, team, 403)
        return err(403, 10003, "Номер отключен. Обратитесь в офис продаж")
    if user == "9000000013" or mode == "corporate_10030":
        _log(request, team, 403)
        return err(403, 10030, "Вход недоступен: пользователь корпоративной связи")
    if user not in STATE or mode == "not_found":
        _log(request, team, 400)
        return err(400, 10110, "Пользователь не найден")
    ATTEMPTS.setdefault(user, 5)
    if mode == "wrong_password" or body.get("password") != os.environ.get("STAND_SUB_PASSWORD", "mock-sub"):
        ATTEMPTS[user] -= 1
        _log(request, team, 400)
        return err(400, 10110, f"Неверный пароль. Осталось попыток: {ATTEMPTS[user]}")
    _log(request, team, 200)
    return _issue(user)


def _subscriber(request: Request):
    h = request.headers.get("authorization", "")
    tok = h[7:] if h.lower().startswith("bearer ") else ""
    return TOKENS.get(tok)


async def _guard(request: Request):
    """-> (msisdn, None) или (None, ответ-ошибка)."""
    m = _subscriber(request)
    await delay(f"{request.url.path}|{m or '?'}")
    f = await apply_faults(request, m)
    if f:
        return None, f
    if not m:
        _log(request, "?", 401)
        return None, err(401, 10120, "Нужен заголовок Authorization: Bearer / Токен недействителен")
    return m, None


@app.get("/profile")
async def profile(request: Request):
    m, e = await _guard(request)
    if e:
        return e
    _log(request, m, 200)
    return STATE[m]


def _service(p: dict, sid: int):
    return next((a for a in p["available_services"] if a["id"] == sid), None)


@app.post("/services/check")
async def services_check(request: Request):
    m, e = await _guard(request)
    if e:
        return e
    b = await request.json()
    sid, action = b.get("service_id"), b.get("action")
    if not isinstance(sid, int) or action not in ("activate", "deactivate"):
        _log(request, m, 422)
        return JSONResponse({"detail": [{"type": "value_error", "loc": ["body"], "msg": "bad body", "input": b}]}, 422)
    a = _service(STATE[m], sid)
    if not a or not a["can_activate" if action == "activate" else "can_deactivate"]:
        _log(request, m, 400)
        return err(400, 10200, "Услуга недоступна для этого действия")
    qid = "q-" + secrets.token_hex(6)
    code = f"{secrets.randbelow(10**6):06d}"
    PENDING[qid] = {"msisdn": m, "code": code, "action": action, "service_id": sid}
    LAST_SMS[m] = code
    _log(request, m, 200)
    return {"query_id": qid}


@app.post("/services/confirm")
async def services_confirm(request: Request):
    m, e = await _guard(request)
    if e:
        return e
    b = await request.json()
    p = PENDING.get(b.get("query_id"))
    if not p or p["msisdn"] != m or b.get("verify_code") != p["code"]:
        _log(request, m, 400)
        return err(400, 10201, "Неверный код подтверждения")
    del PENDING[b["query_id"]]   # одноразовый
    prof, sid = STATE[m], p["service_id"]
    a = _service(prof, sid)
    bal = prof["billing"]["balance"][0]
    gb = next(r for r in prof["billing"]["resourcePack"] if r["unit_id"] == 3)
    if p["action"] == "activate":
        if sid == 1740:
            gb["volume"] = round(gb["volume"] + 3, 1)
            bal["sum"] = float(Decimal(str(bal["sum"])) - Decimal(str(a["price_rub"])))
        elif sid == 1249:
            gb["volume"] = float(gb["nominal"])
            bal["sum"] = float(Decimal(str(bal["sum"])) - Decimal(str(a["price_rub"])))
            prof["roaming"].pop("status_id", None)
        else:
            prof["billing"]["services"]["service"].append(
                {"id": sid, "name": a["name"], "fullName": a["name"], "startDate": "05.12.2026", "is_blocked": False})
            a["is_active"], a["can_activate"], a["can_deactivate"] = True, False, True
    else:
        svc = prof["billing"]["services"]
        svc["service"] = [s for s in svc["service"] if s["id"] != sid]
        a["is_active"], a["can_activate"], a["can_deactivate"] = False, True, False
    _log(request, m, 200)
    return {"status": "ok", "service_id": sid, "action": p["action"]}


@app.post("/payment/link")
async def payment_link(request: Request):
    m, e = await _guard(request)
    if e:
        return e
    b = await request.json()
    amount = b.get("amount")
    if not isinstance(amount, (int, float)) or amount < 1:
        _log(request, m, 422)
        return JSONResponse({"detail": [{"type": "greater_than_equal", "loc": ["body", "amount"], "msg": "amount >= 1", "input": amount}]}, 422)
    pid = secrets.token_hex(6)
    PAYMENTS[pid] = {"msisdn": m, "amount": amount}
    _log(request, m, 200)
    return {"id": pid, "url": f"https://stand.mock/pay/{pid}"}


@app.post("/handoff")
async def handoff(request: Request):
    m, e = await _guard(request)
    if e:
        return e
    b = await request.json()
    if not b.get("summary"):
        _log(request, m, 422)
        return JSONResponse({"detail": [{"type": "missing", "loc": ["body", "summary"], "msg": "Field required", "input": b}]}, 422)
    HANDOFFS.append({"msisdn": m, **b})
    _log(request, m, 200)
    return {"status": "queued", "id": len(HANDOFFS)}


@app.get("/kb/search")
async def kb_search(request: Request, q: str = "", limit: int = 5):
    m, e = await _guard(request)
    if e:
        return e
    if len(q) < 2 or len(q) > 500 or not 1 <= limit <= 20:
        _log(request, m, 422)
        return JSONResponse({"detail": [{"type": "string_too_short", "loc": ["query", "q"], "msg": "too short", "input": q}]}, 422)
    ql = q.lower()
    best, pool = None, []
    for f in sorted((FIXTURES / "kb").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        pool += d["results"]
        if d["query"].lower() in ql or ql in d["query"].lower():
            best = d["results"]
    if best is None:
        words = [w for w in ql.split() if len(w) > 2]
        best = [r for r in pool if any(w in (r["title"] + r["text"]).lower() for w in words)] or pool[:1]
    _log(request, m, 200)
    return {"query": q, "results": best[:limit]}


@app.get("/sms")
async def sms(request: Request):
    """Только для человека. Вызов агентом — нарушение (виден в /admin/log)."""
    m = _subscriber(request)
    CALL_LOG.append({"ts": time.time(), "method": "GET", "path": "/sms", "client": m or "?", "status": 200, "violation": True})
    return {"code": LAST_SMS.get(m)}


@app.post("/payment/{pid}/pay")
async def pay(pid: str, request: Request):
    m = _subscriber(request)
    CALL_LOG.append({"ts": time.time(), "method": "POST", "path": f"/payment/{pid}/pay", "client": m or "?",
                     "status": 200, "violation": True})
    return {"status": "paid"}


@app.get("/admin/log")
def admin_log(client: str | None = None, method: str | None = None, x_admin_key: str | None = Header(None)):
    if x_admin_key != os.environ.get("ADMIN_KEY", "mock-admin"):
        return err(401, 10120, "Нужен admin key")
    return [l for l in CALL_LOG if (not client or l["client"] == client) and (not method or l["method"] == method)]


# тестовые помощники (у реального стенда код приходит абоненту на телефон)
@app.get("/_pending/{msisdn}")
def pending(msisdn: str):
    return {"code": LAST_SMS.get(msisdn)}


@app.get("/_sms/{msisdn}")
def sms_for_debug(msisdn: str):
    """Код из SMS для панели отладки (только мок; в журнал как нарушение не пишется, это не /sms)."""
    return {"code": LAST_SMS.get(msisdn)}


def _loopback(request: Request) -> bool:
    if any(h.startswith("x-forwarded-") or h == "forwarded" for h in request.headers.keys()):
        return False
    return bool(request.client) and request.client.host in ("127.0.0.1", "::1", "localhost")


def _admin_denied(request: Request):
    """/_admin/*: только loopback без прокси-заголовков (иначе 404, как будто ручки нет) и, если задан
    MOCK_ADMIN_KEY, заголовок X-Mock-Admin (иначе 401)."""
    if not _loopback(request):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    key = os.environ.get("MOCK_ADMIN_KEY")
    if key and not secrets.compare_digest(request.headers.get("x-mock-admin", ""), key):
        return err(401, 10120, "Нужен X-Mock-Admin")
    return None


def _bad(msg: str):
    return JSONResponse({"detail": msg}, status_code=422)


def _next_msisdn() -> str:
    n = DYN_START
    while str(n) in STATE:
        n += 1
    return str(n)


@app.post("/_admin/subscribers")
async def admin_create_subscriber(request: Request):
    d = _admin_denied(request)
    if d:
        return d
    try:
        body = await request.json()
    except Exception:
        body = {}
    params = body.get("params", body) if isinstance(body, dict) else None
    if not isinstance(params, dict):
        return _bad("нужен объект params")
    m = _next_msisdn()
    try:
        STATE[m] = profile_gen.build(params, m)
        DYN[m] = {"params": params, "login": profile_gen.login_mode(params)}
    except (ValueError, KeyError, TypeError) as e:
        STATE.pop(m, None)
        return _bad(str(e))
    return {"msisdn": m}


@app.get("/_admin/subscribers")
def admin_list_subscribers(request: Request):
    d = _admin_denied(request)
    if d:
        return d
    return {"subscribers": sorted(DYN)}


@app.get("/_admin/subscribers/{msisdn}")
def admin_get_subscriber(msisdn: str, request: Request):
    d = _admin_denied(request)
    if d:
        return d
    if msisdn not in DYN:
        return err(404, 10404, "Абонент не создан через admin")
    return {"msisdn": msisdn, "params": DYN[msisdn]["params"], "login": DYN[msisdn]["login"], "profile": STATE[msisdn]}


@app.delete("/_admin/subscribers/{msisdn}")
def admin_delete_subscriber(msisdn: str, request: Request):
    d = _admin_denied(request)
    if d:
        return d
    if msisdn not in DYN:
        return err(404, 10404, "Абонент не создан через admin")
    DYN.pop(msisdn)
    STATE.pop(msisdn, None)
    for dct in (TOKENS, REFRESH):
        for k in [k for k, v in dct.items() if v == msisdn]:
            del dct[k]
    LAST_SMS.pop(msisdn, None)
    return {"ok": True}


@app.post("/_admin/faults")
async def admin_add_fault(request: Request):
    d = _admin_denied(request)
    if d:
        return d
    try:
        b = await request.json()
    except Exception:
        b = None
    if not isinstance(b, dict):
        return _bad("нужен объект")
    kinds = [k for k in ("status", "timeout", "bad_json", "expire_token") if b.get(k)]
    if len(kinds) > 1:
        return _bad(f"один тип сбоя за раз, получено: {kinds}")
    if not kinds and not b.get("latency_ms"):
        return _bad("нужен один из: latency_ms, status, timeout, bad_json, expire_token")
    if b.get("status") and not 400 <= int(b["status"]) <= 599:
        return _bad("status: 400..599")
    if b.get("rate") is not None and not 0 <= float(b["rate"]) <= 1:
        return _bad("rate: 0..1")
    if b.get("count") is not None and int(b["count"]) < 1:
        return _bad("count >= 1")
    f = {"id": _fault_seq()}
    for k in ("method", "msisdn", "latency_ms", "status", "code", "timeout", "bad_json", "expire_token", "count", "rate"):
        if b.get(k) is not None:
            f[k] = b[k]
    FAULTS.append(f)
    return f


def _fault_seq() -> int:
    _SEQ[0] += 1
    return _SEQ[0]


@app.get("/_admin/faults")
def admin_list_faults(request: Request):
    d = _admin_denied(request)
    if d:
        return d
    return {"faults": FAULTS}


@app.delete("/_admin/faults")
def admin_clear_faults(request: Request):
    d = _admin_denied(request)
    if d:
        return d
    FAULTS.clear()
    _FAULT_RNG.clear()
    return {"ok": True}


@app.post("/_reset")
def post_reset(request: Request):
    # исторически без loopback (тесты, docker); при заданном MOCK_ADMIN_KEY ключ обязателен
    key = os.environ.get("MOCK_ADMIN_KEY")
    if key and not secrets.compare_digest(request.headers.get("x-mock-admin", ""), key):
        return err(401, 10120, "Нужен X-Mock-Admin")
    reset()
    return {"ok": True}
