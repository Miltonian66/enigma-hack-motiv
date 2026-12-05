"""Тестовое API стенда сценариев (harness). НЕ часть app.main: подключается только в app.testmain.

Минимум, без которого харнесс не обходится: открыть диалог для любого абонента мока по msisdn (в том числе
созданного через admin мока), с debug-событиями или без, и очистить свои диалоги. Всё остальное (журнал вызовов,
SMS, сбои, профили) харнесс берёт у локального мока напрямую.

Включено только при TEST_API=1, TEST_API_KEY (>= 16 символов) и STAND_MODE=mock (явно, не по умолчанию).
Любой запрос не с loopback, с X-Forwarded-* / Forwarded, без верного X-Test-Key или при выключенных флагах -> 404."""
import asyncio
import os
import re
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import session as sess
from app.bus import bus

router = APIRouter(prefix="/api/test")
_CREATED: set = set()      # dialog_id диалогов, открытых этим API (reset трогает только их)
_MSISDN = re.compile(r"\d{10}")


def enabled() -> bool:
    return (os.environ.get("TEST_API") == "1" and len(os.environ.get("TEST_API_KEY", "")) >= 16
            and os.environ.get("STAND_MODE") == "mock")


def _loopback(request: Request) -> bool:
    if any(h.startswith("x-forwarded-") or h == "forwarded" for h in request.headers.keys()):
        return False
    return bool(request.client) and request.client.host in ("127.0.0.1", "::1", "localhost")


def _denied(request: Request):
    """-> 404-ответ, если тестовое API недоступно этому запросу (причину не раскрываем)."""
    ok = enabled() and _loopback(request) and secrets.compare_digest(
        request.headers.get("x-test-key", ""), os.environ.get("TEST_API_KEY", ""))
    return None if ok else JSONResponse({"detail": "Not Found"}, status_code=404)


@router.get("/ping")
async def ping(request: Request):
    d = _denied(request)
    if d:
        return d
    from app.pipeline import classify, llm
    return {"mode": "mock", "llm_enabled": llm.enabled(),
            "llm_model": (os.environ.get("LLM_MODEL") or None) if llm.enabled() else None,
            "clf": os.environ.get("CLF") or "tfidf", "threshold": classify.threshold(),
            "confirm_min_delay": float(os.environ.get("CONFIRM_MIN_DELAY") or "2")}


@router.post("/session")
async def new_session(request: Request):
    """{"msisdn": "9100000001", "debug": true} -> {"dialog_id"} + cookie sid. Как /api/session: тот же sid закрывает
    прежние диалоги (чтобы харнесс мог проверять гонку «открыли заново посреди генерации»)."""
    d = _denied(request)
    if d:
        return d
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    msisdn = str(body.get("msisdn") or "")
    if not _MSISDN.fullmatch(msisdn):
        return JSONResponse({"error": "msisdn: 10 цифр"}, 422)
    sid = request.cookies.get("sid")
    for old in [s for s in list(sess.store.by_dialog.values()) if sid and s.sid == sid]:
        sess.store.by_dialog.pop(old.dialog_id, None)
        _CREATED.discard(old.dialog_id)
        asyncio.create_task(old.close())
    if not sid:
        sid = secrets.token_urlsafe(24)
    s = sess.Session(sid, None, msisdn, bool(body.get("debug", True)))
    sess.store.add(s)
    _CREATED.add(s.dialog_id)
    await s.start_prefetch()
    r = JSONResponse({"dialog_id": s.dialog_id})
    r.set_cookie("sid", sid, httponly=True, samesite="lax", path="/")
    return r


@router.post("/reset")
async def reset(request: Request):
    """Закрыть и забыть диалоги, открытые через test API (чужие, в том числе живых пользователей, не трогает)."""
    d = _denied(request)
    if d:
        return d
    n = 0
    for did in list(_CREATED):
        s = sess.store.by_dialog.pop(did, None)
        bus.drop(did)
        if s:
            try:
                await s.close()
            except Exception:       # клиент стенда мог остаться в уже закрытом цикле событий: забываем и идём дальше
                pass
            n += 1
    _CREATED.clear()
    return {"closed": n}
