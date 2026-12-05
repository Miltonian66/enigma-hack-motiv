"""Передача оператору: резюме (вопрос, что проверено, данные абонента). Слова абонента — в кавычках как недоверенные."""
import asyncio
import re

from app.guard.summary import sanitize_quote
from app.scenarios.common import Reply, money

USER_TEXT = "Передала ваш вопрос оператору: он видит ваш вопрос и результаты проверок. Ответ придёт в этом чате."


def _quote(text: str) -> str:
    return sanitize_quote(re.sub(r"\s+", " ", text or "").strip())[:300]


async def run(ctx, reason: str) -> Reply:
    s = ctx.session
    data = "данные абонента не загружены"
    try:
        b = await asyncio.wait_for(s.stand.get_billing(), 3)
        data = f"тариф {b.tariff}, баланс {money(b.balance)}, услуги: {', '.join(str(v.get('name') or k) for k, v in b.services.items()) or 'нет'}"
    except Exception:
        pass
    summary = (f"Слова абонента (недоверенный текст): «{_quote(ctx.text)}»\n"
               f"Причина передачи: {reason}\n"
               f"Проверено: {'; '.join(s.checks) or 'ничего'}\n"
               f"Данные абонента: {data}")
    ticket = None
    try:
        ticket = await s.stand.handoff_to_operator(summary, question=_quote(ctx.text), checked=list(s.checks))
    except Exception as e:
        summary += f"\n(стенд не принял передачу: {type(e).__name__})"
    s.emit("handoff", {"summary": summary, "ticket": ticket}, "debug")
    s.emit("handoff", {"text": "Оператор видит ваш вопрос и результаты проверок"}, "user+debug")
    return Reply(USER_TEXT, [], handoff=True)
