import asyncio
import json

import pytest

import httpx

from app.guard import canary, numbers
from app.pipeline import llm


def run(c):
    return asyncio.run(c)


def with_llm(monkeypatch, handler):
    monkeypatch.setenv("LLM_BASE_URL", "http://llm/v1")
    monkeypatch.setenv("LLM_API_KEY", "x")
    monkeypatch.setattr(llm, "transport", httpx.MockTransport(handler))


def reply(content):
    return lambda req: httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 9}})


def test_disabled_without_key():
    assert run(llm.phrase("x", {"a": "1"}, "{{a}} шаблон")) == "1 шаблон"


def test_phrase_substitutes_placeholders(monkeypatch):
    with_llm(monkeypatch, reply(json.dumps({"text": "Списано {{sum}}."})))
    assert run(llm.phrase("t", {"sum": "3,00 ₽"}, "шаблон")) == "Списано 3,00 ₽."


def test_phrase_rejects_invented_digits_and_placeholders(monkeypatch):
    with_llm(monkeypatch, reply(json.dumps({"text": "Списано 500 рублей {{sum}}"})))
    assert run(llm.phrase("t", {"sum": "3,00 ₽"}, "шаблон {{sum}}")) == "шаблон 3,00 ₽"
    with_llm(monkeypatch, reply(json.dumps({"text": "{{other}}"})))
    assert run(llm.phrase("t", {"sum": "1"}, "шаблон")) == "шаблон"


def test_timeout_falls_back(monkeypatch):
    def boom(req):
        raise httpx.ReadTimeout("t")
    with_llm(monkeypatch, boom)
    assert run(llm.phrase("t", {"a": "1"}, "шаблон")) == "шаблон"
    assert run(llm.classify("не работает")) is None


def test_classify_json_in_garbage(monkeypatch):
    with_llm(monkeypatch, reply('ответ: {"intent": 15, "service": null} конец'))
    assert run(llm.classify("сколько денег"))["intent"] == 15


def test_canary_leak(monkeypatch):
    with_llm(monkeypatch, reply(json.dumps({"text": canary.CANARY})))
    assert run(llm.chat_json("s", "u")) == {"_leak": True}


def test_numbers_formats():
    f = numbers.Facts()
    f.add("230.00", "стенд")
    f.add_text("2026-12-05", "стенд")
    ok, _ = numbers.verify(["230 ₽, 230,00 ₽", "5 декабря"], f)
    assert ok
    ok, ch = numbers.verify(["231 ₽"], f)
    assert not ok and ch[0]["source"] is None


# --- GigaChat ---

def giga(monkeypatch, handler):
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("GIGACHAT_AUTH_KEY", "k")
    monkeypatch.setenv("GIGACHAT_OAUTH_URL", "http://oauth/token")
    monkeypatch.setenv("GIGACHAT_API_URL", "http://giga/v1")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setattr(llm, "transport", httpx.MockTransport(handler))
    llm.reset_token()


def giga_handler(content, log, expires_in=3600, status=200):
    import time

    def h(req):
        if req.url.host == "oauth":
            log.append("oauth")
            assert req.headers["authorization"] == "Basic k" and req.headers["rquid"]
            assert b"scope=" in req.content
            return httpx.Response(200, json={"access_token": f"t{log.count('oauth')}",
                                             "expires_at": int((time.time() + expires_in) * 1000)})
        log.append("chat:" + req.headers["authorization"])
        body = json.loads(req.content)
        assert "response_format" not in body
        c = content.pop(0) if isinstance(content, list) else content
        return httpx.Response(status, json={"choices": [{"message": {"content": c}}], "usage": {"total_tokens": 5}})
    return h


def test_giga_token_cached_and_refreshed(monkeypatch):
    log = []
    giga(monkeypatch, giga_handler('{"intent": 2, "service": null}', log))
    assert run(llm.classify("тариф"))["intent"] == 2
    assert run(llm.classify("тариф"))["intent"] == 2
    assert log.count("oauth") == 1 and log[1] == "chat:Bearer t1"
    llm._token["exp"] = 0  # токен истёк
    run(llm.classify("тариф"))
    assert log.count("oauth") == 2 and log[-1] == "chat:Bearer t2"


def test_giga_token_expiring_soon_is_refreshed(monkeypatch):
    log = []
    giga(monkeypatch, giga_handler('{"intent": 2}', log, expires_in=30))  # меньше REFRESH_MARGIN
    run(llm.classify("x"))
    run(llm.classify("x"))
    assert log.count("oauth") == 2


def test_giga_concurrent_single_oauth(monkeypatch):
    log = []
    giga(monkeypatch, giga_handler('{"intent": 2}', log))

    async def many():
        return await asyncio.gather(*[llm.classify("x") for _ in range(5)])
    assert all(r["intent"] == 2 for r in run(many()))
    assert log.count("oauth") == 1


def test_giga_oauth_error_falls_back(monkeypatch):
    giga(monkeypatch, lambda req: httpx.Response(401, json={"message": "bad"}))
    assert run(llm.classify("x")) is None
    assert run(llm.phrase("t", {"a": "1"}, "шаблон {{a}}")) == "шаблон 1"


def test_giga_garbage_then_retry_ok(monkeypatch):
    log = []
    giga(monkeypatch, giga_handler(["Извините, не знаю", '```json\n{"intent": 7, "service": null}\n```'], log))
    assert run(llm.classify("медленно"))["intent"] == 7
    assert sum(x.startswith("chat") for x in log) == 2


def test_giga_garbage_twice_falls_back(monkeypatch):
    log = []
    giga(monkeypatch, giga_handler("никакого json", log))
    assert run(llm.classify("x")) is None
    assert run(llm.phrase("t", {"a": "1"}, "шаблон {{a}}")) == "шаблон 1"
    assert sum(x.startswith("chat") for x in log) == 4  # по две попытки на вызов


def test_giga_disabled_without_key(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.delenv("GIGACHAT_AUTH_KEY", raising=False)
    assert not llm.enabled()
    assert run(llm.classify("x")) is None


def test_parse_json_first_object():
    assert llm.parse_json('текст {"a": {"b": 1}} и ещё {"c": 2}') == {"a": {"b": 1}}
    assert llm.parse_json("{не json} {\"x\": 1}") == {"x": 1}
    assert llm.parse_json("[1,2]") is None


# --- очередь к провайдеру, повтор 429/503 ---

def _ok_body(content='{"intent": 1, "service": null}'):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 9}})


def _fast(monkeypatch):
    monkeypatch.setattr(llm, "RETRY_DELAY", (0.01, 0.02))


def test_queue_serializes_parallel_calls(monkeypatch):
    """8 одновременных вызовов; провайдер отвечает 429 на второе одновременное соединение."""
    _fast(monkeypatch)
    monkeypatch.setenv("LLM_MAX_CONCURRENCY", "1")
    st = {"inflight": 0, "max": 0, "n": 0, "n429": 0}

    async def handler(req):
        if req.url.host == "oauth":
            return httpx.Response(200, json={"access_token": "t", "expires_at": 4102444800000})
        st["n"] += 1
        st["inflight"] += 1
        st["max"] = max(st["max"], st["inflight"])
        try:
            await asyncio.sleep(0.02)
            if st["inflight"] >= 2:
                st["n429"] += 1
                return httpx.Response(429)
            return _ok_body()
        finally:
            st["inflight"] -= 1

    giga(monkeypatch, handler)
    events = []

    async def go():
        return await asyncio.gather(*[llm.classify(f"сообщение {i}", lambda t, p, **k: events.append((t, p))) for i in range(8)])

    res = run(go())
    assert all(r and r["intent"] == 1 for r in res)
    assert st["max"] == 1 and st["n429"] == 0 and st["n"] == 8
    resp = [p for t, p in events if t == "llm_response"]
    assert len(resp) == 8 and all(p["http_status"] == 200 and not p["failed"] for p in resp)
    assert sum(1 for p in resp if p["queued"]) >= 6 and max(p["queue_ms"] for p in resp) > 0


def test_retry_once_on_429_then_ok(monkeypatch):
    _fast(monkeypatch)
    calls = []

    def handler(req):
        if req.url.host == "oauth":
            return httpx.Response(200, json={"access_token": "t", "expires_at": 4102444800000})
        calls.append(1)
        return httpx.Response(429) if len(calls) == 1 else _ok_body()

    giga(monkeypatch, handler)
    ev = []
    j = run(llm.classify("x", lambda t, p, **k: ev.append((t, p))))
    assert j["intent"] == 1 and len(calls) == 2
    p = [p for t, p in ev if t == "llm_response"][0]
    assert p["http_status"] == 200 and p["retried"] is True


@pytest.mark.parametrize("code", [429, 503])
def test_retry_only_once_and_status_logged(monkeypatch, code):
    _fast(monkeypatch)
    calls = []

    def handler(req):
        if req.url.host == "oauth":
            return httpx.Response(200, json={"access_token": "t", "expires_at": 4102444800000})
        calls.append(1)
        return httpx.Response(code)

    giga(monkeypatch, handler)
    ev = []
    assert run(llm.classify("x", lambda t, p, **k: ev.append((t, p)))) is None
    assert len(calls) == 2   # исходный + ровно один повтор
    p = [p for t, p in ev if t == "llm_response"][0]
    assert p["failed"] and p["http_status"] == code and p["retried"] is True


def test_no_retry_when_budget_spent(monkeypatch):
    monkeypatch.setattr(llm, "TIMEOUT", 0.2)
    monkeypatch.setattr(llm, "RETRY_DELAY", (0.3, 0.5))
    calls = []

    def handler(req):
        if req.url.host == "oauth":
            return httpx.Response(200, json={"access_token": "t", "expires_at": 4102444800000})
        calls.append(1)
        return httpx.Response(429)

    giga(monkeypatch, handler)
    assert run(llm.classify("x")) is None
    assert len(calls) == 1


def test_queue_wait_over_budget_falls_back(monkeypatch):
    monkeypatch.setattr(llm, "QUEUE_WAIT", 0.05)
    monkeypatch.setenv("LLM_MAX_CONCURRENCY", "1")

    async def handler(req):
        if req.url.host == "oauth":
            return httpx.Response(200, json={"access_token": "t", "expires_at": 4102444800000})
        await asyncio.sleep(0.3)
        return _ok_body()

    giga(monkeypatch, handler)
    ev = []

    async def go():
        return await asyncio.gather(llm.classify("a", lambda t, p, **k: ev.append((t, p))), llm.classify("b", lambda t, p, **k: ev.append((t, p))))

    res = run(go())
    assert sorted(r is None for r in res) == [False, True]   # второй не дождался очереди -> шаблон/clarify
    failed = [p for t, p in ev if t == "llm_response" and p["failed"]]
    assert len(failed) == 1 and failed[0]["queue_ms"] >= 40
