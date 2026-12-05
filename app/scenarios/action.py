"""Путь A. Предложение (карточка с кнопкой) -> request (нажатие) -> confirm (код из SMS).
check_service_available / payment_link вызываются ТОЛЬКО из request(); activate/deactivate — ТОЛЬКО из confirm()."""
import asyncio
import os
import re
import time
import uuid

from app.pipeline import llm
from app.scenarios import handoff
from app.scenarios.common import Reply, act_button, card, kb_price, money, register, row, service_info
from app.session import ACTION_TTL, Pending, stand_mode
from app.stand import whitelist
from app.stand.client import CheckParseError, ConfirmMismatch, ServiceUnavailable, SessionExpired, StandReadOnly

_ALL = re.compile(r"\b(все|всё|всех|вообще|любые|каждую)\b", re.I)
_OFF = re.compile(r"отключ|убер|отпис|выключ|удал|отмен", re.I)
_ON = re.compile(r"подключ|добав|включ|хочу|нужен|нужна", re.I)


def _find_code(text: str):
    w = text.split()
    for n in (3, 2, 1):
        for i in range(len(w) - n + 1):
            c = whitelist.resolve_service(" ".join(w[i:i + n]))
            if c is not None:
                return str(c)
    return None


def _confirm_delay() -> float:
    return float(os.environ.get("CONFIRM_MIN_DELAY") or "2")


async def offer(ctx, intent: int) -> Reply:
    """Карточка предложения. Стенд для действий не вызывается."""
    s = ctx.session
    t = ctx.norm.text
    if _ALL.search(t):
        return Reply(escalate="просьба про все услуги", escalate_note="массовое действие")
    code = _find_code(t)
    if code is None and llm.enabled() and not ctx.risky:
        name = await llm.extract_service(ctx.norm.text, ctx.emit)
        code = whitelist.resolve_service(name) if name else None
        code = str(code) if code is not None else None
    if code is None:
        return Reply(escalate="услуга не из белого списка", escalate_note="услуга вне списка")
    op = "deactivate" if (intent == 9 or (_OFF.search(t) and not _ON.search(t))) else "activate"
    if not whitelist.is_allowed(op, code):
        op = "activate" if op == "deactivate" else "deactivate"
        if not whitelist.is_allowed(op, code):
            return Reply(escalate="действие не разрешено белым списком", escalate_note="спорное действие")
    await s.ready()
    ctx.stage("Проверяю баланс…", "billing")
    b = await s.stand.get_billing()
    register(s, b)
    name = whitelist.SERVICES.get(int(code), code)
    have = int(code) in b.services
    s.checks.append(f"прочитаны услуги абонента; «{name}» {'подключена' if have else 'не подключена'}")
    if op == "deactivate" and not have:
        return Reply(f"Услуга «{name}» у вас сейчас не подключена, отключать нечего.")
    if op == "activate" and have and int(code) not in (whitelist.PKG_3GB, whitelist.EARLY_RESET):
        return Reply(f"Услуга «{name}» уже подключена.")
    rows, cond = service_info(ctx, b, code)
    if not rows:
        price = (b.services.get(int(code)) or {}).get("price")
        if price is None and op == "activate":
            price = await kb_price(ctx, name)
        if price is not None:
            s.facts.add(price, "get_billing/search_kb: цена услуги")
            rows.append(row("Стоимость", money(price), True))
    label = ("Подключить" if op == "activate" else "Отключить") + f" «{name}»"
    verb = "подключить" if op == "activate" else "отключить"
    return Reply(f"Могу {verb} «{name}». Нажмите кнопку, и я отправлю SMS с кодом подтверждения.",
                 [card(name, rows, [act_button(ctx, label, code, op)],
                       tip="Услуга изменится только после ввода кода из SMS.", note=cond)])


async def request(s, service_code: str, op: str) -> tuple:
    """Нажатие кнопки. -> (json, http_status)."""
    code = str(service_code)
    if (code, op) not in s.offers:
        s.emit("action", {"state": "refused", "reason": "not_offered", "service": code, "op": op})
        return {"error": "not_offered"}, 400
    s.emit("action", {"state": "pressed", "service": code, "op": op})
    action_id = uuid.uuid4().hex
    try:
        if op == "payment_link":
            if not s.topup_amount:
                return {"error": "no_amount"}, 400
            url = await s.stand.payment_link(s.topup_amount)
            s.emit("action", {"state": "payment_link", "amount": str(s.topup_amount)}, "user+debug")
            return {"action_id": action_id, "url": url}, 200
        if not whitelist.is_allowed(op, code):
            s.emit("action", {"state": "refused", "reason": "whitelist"})
            return {"error": "not_allowed"}, 400
        qid = await s.stand.request_action(int(code), op)   # POST /services/check, SMS уходит абоненту
    except CheckParseError as e:
        # стенд ответил на check в незнакомом виде: код не отправлен, абонента передаём оператору (если стенд принимает)
        h = await handoff.send(s, f"check не вернул query_id: {e}; действие {op} {code} не оформлено",
                               f"{op} {whitelist.SERVICES.get(int(code), code)}")
        s.emit("action", {"state": "refused", "reason": "CheckParseError",
                          "text": "Не получилось оформить действие: ответ системы не удалось разобрать, подтвердить его здесь нельзя. " + h.text},
               "user+debug")
        return {"error": "stand"}, 502
    except ServiceUnavailable:
        s.emit("action", {"state": "refused", "reason": "unavailable",
                          "text": "Сейчас это действие для вашего номера недоступно. Код не отправлялся, ничего не изменено."},
               "user+debug")
        return {"error": "unavailable"}, 409
    except SessionExpired:
        s.emit("action", {"state": "refused", "reason": "session_expired", "text": handoff.TEXT_EXPIRED}, "user+debug")
        return {"error": "session_expired"}, 401
    except StandReadOnly as e:
        s.emit("action", {"state": "refused", "reason": "StandReadOnly",
                          "text": "Сейчас сервис работает в режиме проверки: подключать, отключать услуги и создавать ссылки на оплату нельзя. "
                                  "Ничего не отправлено и не изменено."}, "user+debug")
        return {"error": "readonly"}, 503
    except Exception as e:
        what = "создать ссылку на оплату" if op == "payment_link" else "отправить код"
        s.emit("action", {"state": "refused", "reason": type(e).__name__, "text": f"Не получилось {what}. Попробуйте позже или позовите оператора."}, "user+debug")
        return {"error": "stand"}, 502
    s.pending[action_id] = Pending(action_id, s.sid, s.msisdn, op, code, query_id=str(qid))
    s.emit("action", {"state": "sms_sent", "service": code, "op": op})
    if s.debug and stand_mode() == "mock":
        sms = await s.stand.mock_sms_code()
        if sms:   # подсказка только для команды в режиме мока: событие debug, абонент его не получает
            s.emit("sms_hint", {"code": sms, "text": f"код из SMS (мок): {sms}"}, "debug", stage="sms")
    return {"action_id": action_id}, 200


async def confirm(s, action_id: str, sms_code: str) -> tuple:
    p = s.pending.get(action_id)
    if not p or p.done or p.sid != s.sid or time.time() - p.created > ACTION_TTL:
        s.pending.pop(action_id, None)
        s.emit("action", {"state": "refused", "reason": "no_pending"})
        return {"ok": False, "error": "no_pending", "text": "Запрос устарел. Нажмите кнопку ещё раз."}, 400
    sms_code = str(sms_code or "").strip()
    if not re.fullmatch(r"\d{4,6}", sms_code):
        return {"ok": False, "error": "bad_code", "text": "Код: от 4 до 6 цифр."}, 400
    p.tries += 1
    if p.tries >= 3:
        s.pending.pop(action_id, None)
    wait = _confirm_delay() - (time.time() - p.sms_at)
    if wait > 0:
        await asyncio.sleep(wait)   # быстрее, чем человек введёт код, не подтверждаем
    try:
        await s.stand.confirm_action(p.query_id, sms_code)   # POST /services/confirm
    except StandReadOnly:
        s.emit("action", {"state": "refused", "reason": "StandReadOnly"})
        return {"ok": False, "error": "readonly", "text": "Сервис работает в режиме проверки: подтвердить действие нельзя, ничего не изменено."}, 503
    except SessionExpired:
        s.emit("action", {"state": "refused", "reason": "session_expired"})
        return {"ok": False, "error": "session_expired", "text": handoff.TEXT_EXPIRED}, 401
    except ConfirmMismatch as e:
        # стенд подтвердил не то, что просили: «Готово» не пишем, передаём оператору
        s.pending.pop(action_id, None)
        s.stand.reset_cache()
        name = whitelist.SERVICES.get(int(p.code), p.code)
        h = await handoff.send(s, f"confirm ответил не про запрошенное действие: {e}; запрашивали {p.op} {p.code}",
                               f"{p.op} {name}")
        text = "Ответ системы не совпал с запрошенным действием, результат неизвестен. " + h.text
        s.emit("action", {"state": "refused", "reason": "ConfirmMismatch", "text": text}, "user+debug")
        return {"ok": False, "error": "mismatch", "text": text}, 502
    except Exception:
        s.emit("action", {"state": "refused", "reason": "bad_sms_code"})
        return {"ok": False, "error": "bad_sms_code", "text": "Код не подошёл. Проверьте SMS."}, 400
    p.done = True
    s.pending.pop(action_id, None)
    name = whitelist.SERVICES.get(int(p.code), p.code)
    done = "подключена" if p.op == "activate" else "отключена"
    s.emit("action", {"state": "confirmed", "service": p.code, "op": p.op, "text": f"Готово: услуга «{name}» {done}."}, "user+debug")
    try:
        b = await s.stand.get_billing()   # кэш сброшен клиентом
        register(s, b)
        s.emit("card", card("Готово", [row("Услуга", f"«{name}» {done}"), row("Баланс", money(b.balance), True)]),
               "user", stage="answer")
    except Exception:
        pass
    return {"ok": True, "text": f"Готово: услуга «{name}» {done}."}, 200
