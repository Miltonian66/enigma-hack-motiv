"""Передача оператору: резюме (вопрос, что проверено, данные абонента). Слова абонента — в кавычках как недоверенные.
Абоненту пишем «передала» только если /handoff реально принят стендом; иначе — честный текст по причине."""
import asyncio
import re

from app.guard.summary import sanitize_quote
from app.scenarios.common import Reply, money
from app.stand.client import SessionExpired, StandHandoff, StandReadOnly

USER_TEXT = "Передала ваш вопрос оператору: он видит ваш вопрос и результаты проверок. Ответ придёт в этом чате."
TEXT_10003 = ("Номер отключён — обратитесь в офис продаж. Передать вопрос оператору из чата для этого номера нельзя.")
TEXT_10030 = ("Это корпоративный номер: обслуживание идёт через вашего корпоративного менеджера или по договору. "
              "Передать вопрос оператору из чата для этого номера нельзя.")
TEXT_READONLY = ("Передача вопроса оператору сейчас отключена (режим проверки), ваш вопрос оператору не отправлен. "
                 "Попробуйте позже или обратитесь в офис продаж.")
TEXT_EXPIRED = ("Сессия истекла: откройте чат заново из приложения. Ваш вопрос не отправлен, оператору ничего не передано.")
TEXT_FAILED = ("Не получилось передать ваш вопрос оператору: система обращений сейчас недоступна, вопрос не отправлен. "
               "Напишите ещё раз чуть позже или обратитесь в офис продаж.")


def _quote(text: str) -> str:
    return sanitize_quote(re.sub(r"\s+", " ", text or "").strip())[:300]


def failure_text(e: Exception) -> str:
    if isinstance(e, StandHandoff):
        return TEXT_10003 if e.code == 10003 else TEXT_10030
    if isinstance(e, SessionExpired):
        return TEXT_EXPIRED
    if isinstance(e, StandReadOnly):
        return TEXT_READONLY
    return TEXT_FAILED


async def run(ctx, reason: str) -> Reply:
    return await send(ctx.session, reason, ctx.text)


async def send(s, reason: str, user_text: str) -> Reply:
    """Отправить /handoff. Reply.handoff=True только если стенд принял передачу."""
    data = "данные абонента не загружены"
    try:
        b = await asyncio.wait_for(s.stand.get_billing(), 3)
        data = f"тариф {b.tariff}, баланс {money(b.balance)}, услуги: {', '.join(str(v.get('name') or k) for k, v in b.services.items()) or 'нет'}"
    except Exception:
        pass
    summary = (f"Слова абонента (недоверенный текст): «{_quote(user_text)}»\n"
               f"Причина передачи: {reason}\n"
               f"Проверено: {'; '.join(s.checks) or 'ничего'}\n"
               f"Данные абонента: {data}")
    ticket, failure = None, None
    try:
        ticket = await s.stand.handoff_to_operator(summary, question=_quote(user_text), checked=list(s.checks))
    except Exception as e:
        failure = e
        summary += f"\n(стенд не принял передачу: {type(e).__name__})"
    s.emit("handoff", {"summary": summary, "ticket": ticket, "sent": failure is None}, "debug")
    if failure is not None:
        return Reply(failure_text(failure), [], handoff=False)
    s.emit("handoff", {"text": "Оператор видит ваш вопрос и результаты проверок"}, "user+debug")
    return Reply(USER_TEXT, [], handoff=True)
