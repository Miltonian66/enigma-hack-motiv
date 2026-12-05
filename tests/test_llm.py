import asyncio
import json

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
