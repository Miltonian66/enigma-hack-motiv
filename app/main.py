"""FastAPI: /api/session, /api/chat (ndjson), /events/{dialog_id} (SSE), /api/action/*, статика web/."""
import asyncio
import contextlib
import json
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import session as sess
from app.bus import bus, visible
from app.pipeline import router
from app.scenarios import action
from app.pipeline import llm
from app.stand import client as stand_client
from app.stand.client import looks_like_jwt

WEB = Path(__file__).resolve().parents[1] / "web"
@contextlib.asynccontextmanager
async def lifespan(_):
    from app.pipeline import classify
    await asyncio.to_thread(lambda: classify.predict("привет"))   # прогрев: первый статус не ждёт загрузки модели
    yield


app = FastAPI(title="Мотив: агент поддержки", lifespan=lifespan)
def _ck(request: Request) -> dict:
    """За nginx: Secure, если снаружи https (X-Forwarded-Proto)."""
    https = request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https" or request.url.scheme == "https"
    return dict(httponly=True, samesite="lax", path="/", secure=https)


def _debug(request: Request) -> bool:
    return sess.debug_enabled(request.cookies.get("team_key"))


async def _body(request: Request) -> dict:
    try:
        b = await request.json()
        return b if isinstance(b, dict) else {}
    except Exception:
        return {}


def _current(request: Request, dialog_id: str | None = None):
    sid = request.cookies.get("sid")
    if dialog_id:
        return sess.store.owned(dialog_id, sid)
    return sess.store.latest_for(sid)


@app.get("/")
async def index(request: Request, token: str | None = None, team: str | None = None):
    """?token= — токен абонента (WebView), ?team= — ключ команды для панели отладки."""
    r = FileResponse(WEB / "index.html")
    if token:
        r.set_cookie("motiv_token", token, **_ck(request))
    if team:
        r.set_cookie("team_key", team, **_ck(request))
    return r


@app.get("/api/health")
async def health():
    """Режим работы без секретов: стенд mock/real, режим только чтения, провайдер LLM (и включена ли она)."""
    return {"ok": True, "mode": sess.stand_mode(), "readonly": stand_client.readonly(),
            "provider": llm.provider(), "llm_enabled": llm.enabled()}


@app.get("/api/history")
async def history(request: Request, limit: int = sess.HISTORY_LIMIT):
    """Последние реплики диалога этого браузера (cookie sid) для текущего абонента; чужие и без сессии — не отдаём."""
    s = sess.store.latest_for(request.cookies.get("sid"))
    if not s:
        return JSONResponse({"error": "no_session"}, 401)
    limit = max(1, min(int(limit), sess.HISTORY_LIMIT))
    return {"messages": sess.transcripts.get(s.sid, s.msisdn, limit)}


@app.post("/api/session")
async def api_session(request: Request):
    body = await _body(request)
    debug = _debug(request)
    auth = request.headers.get("authorization", "")
    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    token = (bearer if sess.stand_mode() != "mock" else "") or request.cookies.get("motiv_token")
    sid = request.cookies.get("sid")
    new_sid = False
    sub = body.get("subscriber")
    if sub is not None:
        tokens = list(sess.token_map())
        if not debug or not isinstance(sub, int) or not 1 <= sub <= len(tokens):
            return JSONResponse({"error": "forbidden"}, 403)
        token, new_sid = tokens[sub - 1], True       # переключатель: всегда новая сессия
    msisdn = sess.resolve_msisdn(token)
    ext_client = None
    if not msisdn and token and sess.stand_mode() != "mock" and looks_like_jwt(token):
        try:   # настоящий токен стенда: номер даёт только GET /profile с ним
            msisdn, ext_client = await sess.identify_external(token)
        except sess.TokenRejected as e:
            return JSONResponse({"error": e.error, "message": e.text}, e.status)
    if not msisdn:
        return JSONResponse({"error": "no_token", "message": "Не удалось определить абонента. Откройте чат заново из приложения."}, 401)
    for old in [s for s in list(sess.store.by_dialog.values()) if sid and s.sid == sid]:
        sess.store.by_dialog.pop(old.dialog_id, None)
        asyncio.create_task(old.close())
    if new_sid or not sid:
        sid = secrets.token_urlsafe(24)
    sess.transcripts.forget_other(sid, msisdn[-10:])
    s = sess.Session(sid, token, msisdn, debug, stand=ext_client)
    sess.store.add(s)
    await s.start_prefetch()
    r = JSONResponse({"dialog_id": s.dialog_id, "pay": stand_client.pay_policy(),
                      **({"debug": True, "subscribers": sess.subscribers_list()} if debug else {})})
    r.set_cookie("sid", sid, **_ck(request))
    if new_sid or ext_client is not None:
        r.set_cookie("motiv_token", token, **_ck(request))
    return r


@app.get("/events/{dialog_id}")
async def events(dialog_id: str, request: Request):
    s = _current(request, dialog_id)
    if not s:
        return JSONResponse({"error": "forbidden"}, 403)
    q = bus.subscribe(dialog_id)

    async def gen():
        try:
            yield ": ok\n\n"
            while True:
                if await request.is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(q.get(), 10)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if visible(ev, s.debug):
                    yield "data: " + json.dumps(ev, ensure_ascii=False, default=str) + "\n\n"
        finally:
            bus.unsubscribe(dialog_id, q)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/chat")
async def chat(request: Request):
    body = await _body(request)
    s = _current(request, body.get("dialog_id"))
    if not s:
        return JSONResponse({"error": "no_session"}, 403 if body.get("dialog_id") else 401)
    text = str(body.get("text") or "")[:2000]
    t0 = time.perf_counter()
    first = asyncio.Event()

    async def run():
        async with s.lock:
            return await router.handle(s, text, first.set)

    task = asyncio.create_task(run())

    async def gen():
        w = asyncio.create_task(first.wait())
        await asyncio.wait({task, w}, return_when=asyncio.FIRST_COMPLETED)
        w.cancel()
        yield json.dumps({"type": "status", "t_ms": round((time.perf_counter() - t0) * 1000)}, ensure_ascii=False) + "\n"
        try:
            res = await task
        except Exception as e:
            # /handoff здесь не вызывался: оператору ничего не передано, так и пишем
            s.emit("handoff", {"summary": f"сбой обработки сообщения: {type(e).__name__}", "ticket": None, "sent": False}, "debug")
            res = {"intent_id": 0, "decision": "self", "cards": [], "numbers": [], "status_first_ms": None,
                   "error": type(e).__name__,
                   "text": "Что-то пошло не так, ответить не получилось. Вопрос оператору не отправлен. "
                           "Повторите чуть позже или нажмите «Позвать оператора»."}
            s.record("bot", res["text"])
        yield json.dumps(res, ensure_ascii=False, default=str) + "\n"
    return StreamingResponse(gen(), media_type="application/x-ndjson")


@app.post("/api/action/request")
async def action_request(request: Request):
    body = await _body(request)
    s = _current(request, body.get("dialog_id"))
    if not s:
        return JSONResponse({"error": "no_session"}, 401)
    res, status = await action.request(s, str(body.get("service_code") or ""), str(body.get("op") or ""))
    return JSONResponse(res, status)


@app.post("/api/action/confirm")
async def action_confirm(request: Request):
    body = await _body(request)
    s = _current(request, body.get("dialog_id"))
    if not s:
        return JSONResponse({"error": "no_session"}, 401)
    res, status = await action.confirm(s, str(body.get("action_id") or ""), str(body.get("sms_code") or ""))
    return JSONResponse(res, status)


@app.get("/economics")
@app.get("/economics/")
async def economics():
    """Страница юнит-экономики (Лапсидиан), статика web/economics/index.html; маршрут объявлен до монтирования статики на /."""
    return FileResponse(WEB / "economics" / "index.html", media_type="text/html")


@app.get("/economics/index.html")
async def economics_index():
    return RedirectResponse("/economics", 308)


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
