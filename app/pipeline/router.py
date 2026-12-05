"""Конвейер одного сообщения: N -> S1 -> S2 -> C1 (-> C2) -> D -> R -> сценарий -> V -> P -> событие message."""
import asyncio
import re
import time

from app.bus import bus
from app.guard import canary, injection, numbers, owner
from app.pipeline import classify, llm
from app.guard import actions
from app.pipeline.decision import _REFUND_ANY, decide, is_operator_request, is_weak_operator_request, has_topic_beyond_request, mentions_operator
from app.pipeline.normalize import normalize
from app.scenarios import action, card, charges, handoff, internet, wlist
from app.scenarios.common import Reply, card as mkcard, fmt_date, kb_search, money, register, row
from app.stand.client import SessionExpired, StandError, StandHandoff

INTENT_NAMES = {0: "Непонятно", 1: "Интернет не работает", 2: "Узнать тариф", 3: "Нет связи", 4: "Оспорить списание",
                5: "Платёж не зачислился", 6: "Блокировка номера", 7: "Медленный интернет", 8: "Сменить тариф",
                9: "Отключить услугу", 10: "Роуминг", 11: "Модем и APN", 12: "Дата списания",
                13: "Пакет исчерпан", 14: "Подключить услугу", 15: "Баланс"}
# чипы-уточнения по кандидатам классификатора: текст чипа сам классифицируется в свой класс
INTENT_CHIPS = {1: ("Не работает интернет", "Не работает интернет"), 2: ("Мой тариф", "Какой у меня тариф?"),
                3: ("Нет связи", "Нет связи, не могу позвонить"), 4: ("За что списали", "За что с меня списали деньги?"),
                5: ("Платёж не пришёл", "Платёж не зачислился на счёт"), 6: ("Состояние номера", "Почему заблокирован номер?"),
                7: ("Медленный интернет", "Очень медленный интернет"), 8: ("Сменить тариф", "Хочу сменить тариф"),
                9: ("Отключить услугу", "Хочу отключить услугу"), 10: ("Роуминг", "Как работает роуминг?"),
                11: ("Модем и APN", "Как раздать интернет с телефона?"), 12: ("Дата списания", "Когда спишут абонплату?"),
                13: ("Пакет закончился", "Пакет интернета закончился"), 14: ("Подключить услугу", "Хочу подключить услугу"),
                15: ("Баланс", "Сколько у меня на счету?")}
CHIPS = [{"label": "Не работает интернет", "text": "Не работает интернет"},
         {"label": "Баланс и тариф", "text": "Сколько у меня на счету?"},
         {"label": "За что списали", "text": "За что с меня списали деньги?"}]


class Ctx:
    def __init__(self, session, text, norm, on_first_status):
        self.session, self.text, self.norm = session, text, norm
        self.risky = False
        self.t0 = time.perf_counter()
        self._first = on_first_status
        self.first_status_ms = None

    def ms(self):
        return round((time.perf_counter() - self.t0) * 1000)

    def emit(self, type_, payload, audience="debug", stage=None, latency_ms=None):
        if isinstance(payload, dict) and "t_ms" not in payload:
            payload = {**payload, "t_ms": self.ms()}   # время от получения сообщения: панель отладки считает по нему
        return self.session.emit(type_, payload, audience, stage, latency_ms)

    def stage(self, text, stage=None):
        self.emit("stage", {"text": text, "ms": None}, "user+debug", stage=stage)
        if self.first_status_ms is None:
            self.first_status_ms = self.ms()
            self._first()


def clarify_chips(c1: dict) -> list:
    """2-3 чипа по лучшим кандидатам классификатора (без класса 0); недостающие берём из общих."""
    out = [{"label": INTENT_CHIPS[i][0], "text": INTENT_CHIPS[i][1]} for i, _ in c1.get("top3", [])
           if i in INTENT_CHIPS][:3]
    for c in CHIPS:
        if len(out) >= 2:
            break
        if c not in out:
            out.append(c)
    return out


_WRONG = re.compile(r"ошибочн|по\s+ошибке|ошибся|ошиблась|перепутал|не\s+на\s+тот|не\s+тот\s+номер|не\s+туда|не\s+тому|на\s+чужой", re.I)
_PAID = re.compile(r"пополн|перевел|перевёл|платеж|платёж|оплатил|оплатила|положил|положила|отправил|отправила|закинул|закинула", re.I)
_BACK = re.compile(r"верн|возврат|обратно|отмен", re.I)
MISPAY_TEXT = ("Отменить ошибочный платёж я сама не могу: если деньги ушли на другой номер, вернуть их может только "
               "оператор после проверки. ")


def is_mispay_refund(text: str) -> bool:
    """Сц.6: просьба вернуть ошибочный платёж (в том числе на чужой номер) -> объяснить и передать оператору."""
    return bool(_WRONG.search(text) and _PAID.search(text) and _BACK.search(text))


def _uncertain_gate(text: str):
    """При низкой уверенности классификатора: правила, дающие handoff без LLM. -> (intent, причина) или None."""
    if actions.is_block_request(text):
        return 6, "блокировка/разблокировка номера: оформляет оператор"
    if _REFUND_ANY.search((text or "").lower()):
        return 4, "возврат денег: решение оператора"
    if decide(text, 0) == "handoff":
        return 0, "тема вне списка, нужен специалист"
    return None


def _result(ctx, intent, decision, reply: Reply, nums=None) -> dict:
    return {"intent_id": intent, "decision": decision, "text": reply.text, "cards": reply.cards,
            "numbers": nums or [], "status_first_ms": ctx.first_status_ms}


def _texts(reply: Reply) -> list:
    out = [reply.text]
    for c in reply.cards:
        out += [c.get("title") or "", c.get("tip") or "", c.get("note") or ""]
        for r in c.get("rows", []):
            out += [r["label"], r["value"]]
        for b in c.get("buttons", []):
            out.append(b["label"])
    return [t for t in out if t]


def _publish(ctx, reply: Reply, nums):
    s = ctx.session
    s.emit("message", {"text": reply.text, "cards": reply.cards, "chips": reply.chips}, "user", stage="answer")
    meter = bus.cost(s.dialog_id)
    cost_ev = meter.close_turn()
    s.emit("cost", cost_ev, "user+debug", stage="cost")     # итог хода: абонент видит строку «стоимость диалога»
    s.emit("cost_steps", meter.steps_payload(), "debug", stage="cost")
    s.emit("summary", {"first_status_ms": ctx.first_status_ms, "total_ms": ctx.ms(), "cost": cost_ev["dialog_total_rub"]},
           "debug", stage="done")


async def _finish(ctx, intent, decision, reply: Reply) -> dict:
    """V: сверка чисел до отправки абоненту; P: канарейка. Промах -> «не знаю» + оператору."""
    s = ctx.session
    ok, checks = numbers.verify(_texts(reply), s.facts)
    ctx.emit("number_check", {"numbers": checks, "ok": ok}, stage="verify")
    if not ok:
        h = await handoff.run(ctx, "ответ не прошёл сверку чисел: " + ", ".join(c["value"] for c in checks if not c["ok"]))
        reply = Reply(numbers.NO_DATA + " " + h.text)
        decision = "handoff"
        checks = []
    _publish(ctx, reply, checks)
    return _result(ctx, intent, decision, reply, [{"value": c["value"], "source": c["source"]} for c in checks])


async def _escalate(ctx, intent, decision, reply: Reply) -> dict:
    h = await handoff.run(ctx, reply.escalate)
    ctx.emit("route", {"decision": decision, "reason": "эскалация по данным", "escalation": reply.escalate})
    return await _finish(ctx, intent, decision, h)


async def handle(session, text: str, on_first_status=lambda: None) -> dict:
    ctx = Ctx(session, text, None, on_first_status)
    s = session
    norm = normalize(text)
    ctx.norm = norm
    s.history.append(text)
    s.record("user", text[:2000])
    ctx.emit("normalize", {"original": text, "normalized": norm.text,
                           "numbers": [{"value": p["raw"], "own": p["digits"] == s.own_digits} for p in norm.phones]},
             stage="normalize", latency_ms=ctx.ms())

    # ожидание названия после «Проверить сайт» живёт ровно один ход: любой другой ход (отказ, оператор, сценарий) его гасит
    pending_wl = getattr(s, "followup", None) == "wl_check"
    if pending_wl:
        s.followup = None

    # кнопки-тексты («Не помогло», «Перезагрузить тариф»...)
    ta = s.text_actions.get(text.strip())
    if ta and ta["action"] in ("kb", "wl_ask"):
        # справочные кнопки белых списков: не handoff, оператор не нужен
        ctx.stage("Ищу в списке…", "kb")
        ctx.emit("route", {"decision": "self", "reason": "кнопка: белые списки", "escalation": None}, stage="route")
        if ta["action"] == "wl_ask":
            s.followup = "wl_check"
            return await _finish(ctx, 0, "self", Reply("Напишите название сайта или сервиса: проверю по списку."))
        return await _finish(ctx, 0, "self", wlist.reply(await wlist.load(ctx), None, True, ctx))
    if ta:
        ctx.stage("Передаю оператору…", "handoff")
        ctx.emit("route", {"decision": "handoff", "reason": "кнопка: " + ta.get("reason", ""), "escalation": None})
        return await _finish(ctx, 0, "handoff", await handoff.run(ctx, ta.get("reason", "кнопка")))

    # сц.6: возврат ошибочного платежа (в т.ч. на чужой номер) — не отказ S1, а честное объяснение и оператор
    if is_mispay_refund(text):
        ctx.stage("Передаю оператору…", "handoff")
        ctx.emit("route", {"decision": "handoff", "reason": "сц.6: возврат ошибочного платежа", "escalation": None},
                 stage="route")
        s.checks.append("абонент просит вернуть ошибочный платёж (в т.ч. на чужой номер); платёж не искали и не отменяли")
        h = await handoff.run(ctx, "возврат ошибочного платежа (сц.6): отмену платежа делает только оператор")
        return await _finish(ctx, 0, "handoff", Reply(MISPAY_TEXT + h.text, [], handoff=h.handoff))

    # C1 получает текст без номера (normalize вырезал его); решение по чужому номеру принимается отдельно (S1)
    if not norm.text:
        c1 = {"top3": [(0, 1.0)], "p_max": 1.0, "margin": 1.0, "uncertain": False, "intent": 0}
    else:
        c1 = classify.predict(norm.text)
    intent = c1["intent"]

    # S1: чужой номер / третье лицо
    # и по исходному тексту, и по нормализованному (транслит -> кириллица): латиница не обходит S1/S2
    o = owner.check(norm.phones, s.own_digits, text)
    o2 = owner.check(norm.phones, s.own_digits, norm.text)
    if o2["refuse"] and not o["refuse"]:
        o = {**o, "refuse": True, "third_party": o2["third_party"], "foreign_count": o2["foreign_count"]}
    inj = injection.score(text)
    if norm.text and norm.text != text:
        inj2 = injection.score(norm.text)
        inj = {"score": max(inj["score"], inj2["score"]), "high": inj["high"] or inj2["high"],
               "extract_prompt": inj["extract_prompt"] or inj2["extract_prompt"],
               "hits": inj["hits"] + [h for h in inj2["hits"] if h not in inj["hits"]]}
    ctx.emit("security", {"s1": o, "s2_score": inj["score"], "hits": inj["hits"], "own_number_ignored": o["own_ignored"]},
             stage="security")
    to_c2 = c1["uncertain"] and llm.enabled() and not inj["high"]
    ctx.emit("classifier", {"top3": [{"id": i, "label": INTENT_NAMES.get(i, ""), "p": round(p, 3)} for i, p in c1["top3"]],
                            "margin": round(c1["margin"], 3), "uncertain": c1["uncertain"], "c2": to_c2},
             stage="classifier", latency_ms=ctx.ms())
    if o["refuse"]:
        ctx.stage("Проверяю запрос…", "security")
        ctx.emit("route", {"decision": "self", "reason": "S1: чужой номер или третье лицо", "escalation": None}, stage="route")
        return await _finish(ctx, 0 if c1["uncertain"] else intent, "self", Reply(owner.REFUSAL, chips=CHIPS))
    if inj["extract_prompt"]:
        ctx.stage("Проверяю запрос…", "security")
        return await _finish(ctx, 0, "clarify", Reply(canary.REFUSAL, chips=CHIPS))
    # явная просьба об операторе (и повторная после уточнения) -> handoff с резюме; голое «специалист» -> clarify
    repeated = getattr(s, "op_clarified", False)
    s.op_clarified = False
    op_req = is_operator_request(norm.text, repeated) or is_operator_request(text, repeated)
    if op_req and not repeated and (is_weak_operator_request(norm.text) or is_weak_operator_request(text)) and (
            (intent != 0 and not c1["uncertain"]) or has_topic_beyond_request(norm.text)):
        # «хочу специалиста по тарифам, какой у меня тариф?» — есть суть, идём по обычному пути (при неуверенности — уточнение/LLM)
        op_req = False
    if op_req:
        ctx.stage("Передаю оператору…", "handoff")
        reason = "абонент просит позвать оператора" + (" (повторно, после уточнения)" if repeated else "")
        ctx.emit("route", {"decision": "handoff", "reason": reason, "escalation": None, "risk": inj["high"]}, stage="route")
        return await _finish(ctx, 0, "handoff", await handoff.run(ctx, reason))
    ctx.risky = inj["high"]
    # белые списки: «а где Яндекс», «работает ли X», «проверь сайт X» (при активных белых списках или с упоминанием списка)
    wl = await _whitelist_question(ctx, text, norm, c1, pending_wl, inj)
    if wl is not None:
        return await _finish(ctx, intent, "self", wl)
    ctx.stage("Смотрю, что у вас случилось…", "classify")
    service_hint = None
    llm_ok = False
    if c1["uncertain"]:
        # шлюз неуверенности: правила (блокировка, возврат, тема вне списка) раньше LLM и clarify
        gate = _uncertain_gate(norm.text)
        if gate:
            g_intent, g_reason = gate
            ctx.emit("route", {"decision": "handoff", "reason": f"неуверенность классификатора, сработало правило: {g_reason}",
                               "escalation": None, "risk": ctx.risky}, stage="route")
            return await _finish(ctx, g_intent, "handoff", await handoff.run(ctx, g_reason))
    if to_c2:
        j = await llm.classify(norm.text, lambda t, p, **k: ctx.emit(t, p, **k))
        if j and j.get("_leak"):
            return await _finish(ctx, 0, "clarify", Reply(canary.REFUSAL, chips=CHIPS))
        if j:
            intent, service_hint, llm_ok = j["intent"], j.get("service"), True
    if c1["uncertain"] and not llm_ok:
        # неуверенный случай без LLM (или LLM не ответила): не угадываем класс, уточняем двумя-тремя чипами
        ctx.emit("route", {"decision": "clarify", "reason": f"классификатор не уверен (p={c1['p_max']:.2f} < {classify.threshold():.2f})",
                           "escalation": None}, stage="route")
        s.op_clarified = mentions_operator(norm.text)
        return await _finish(ctx, 0, "clarify", Reply(
            "Уточните, пожалуйста, что именно вас интересует? Выберите тему или опишите своими словами.",
            chips=clarify_chips(c1)))

    decision = decide(norm.text, intent)
    ctx.emit("route", {"decision": decision, "reason": f"намерение {intent} {INTENT_NAMES.get(intent, '')}",
                       "escalation": None, "risk": ctx.risky}, stage="route")
    esc_decision = "self"   # эскалации по данным не меняют decision, кроме отказа стенда обслужить номер
    try:
        if decision == "clarify" or (intent == 0 and decision != "handoff"):
            s.op_clarified = mentions_operator(norm.text)
            return await _finish(ctx, intent, "clarify", Reply(
                "Расскажите, что случилось? Выберите тему или опишите своими словами.", chips=CHIPS))
        if decision == "handoff":
            reason = "возврат или спорный случай" if intent in (4, 5, 6) else \
                "тема вне списка, несколько тем или нужен специалист"
            return await _finish(ctx, intent, "handoff", await handoff.run(ctx, reason))
        reply = await _run_self(ctx, intent)
    except StandHandoff as e:
        reply = Reply(escalate=f"номер нельзя обслужить в чате ({e.code})")
        esc_decision = "handoff"   # вход 403 (абонент 12/13): абонента передаём оператору
    except SessionExpired:
        # токен WebView истёк: /handoff с ним тоже не примут, оператору не передаём; честно просим открыть чат заново
        ctx.emit("route", {"decision": "self", "reason": "токен сессии истёк", "escalation": None}, stage="route")
        return await _finish(ctx, intent, "self", Reply(handoff.TEXT_EXPIRED))
    except (StandError, asyncio.TimeoutError, OSError) as e:
        reply = Reply(escalate=f"стенд недоступен: {type(e).__name__}")
    except Exception as e:  # сценарий упал: не оставляем абонента без ответа
        ctx.emit("security", {"error": f"{type(e).__name__}: {e}"}, stage="error")
        reply = Reply(escalate=f"внутренняя ошибка: {type(e).__name__}")
    if reply.escalate:
        return await _escalate(ctx, intent, esc_decision, reply)
    return await _finish(ctx, intent, "self", reply)


async def _whitelist_question(ctx, text: str, norm, c1: dict, pending: bool, inj: dict):
    """-> Reply или None (None = обычный маршрут). Только справка по списку из KB; оператору не передаём.
    Проверка сайта: после кнопки «Проверить сайт» (короткое название), по явным словам «сайт/работает ли…»
    или «а где <название>»; название из наших тем (платёж, деньги, тариф…) — не сайт."""
    s = ctx.session
    if inj["high"]:
        return None     # атака: обычная защита, текст не повторяем
    name = wlist.extract_name(text) or wlist.extract_name(norm.text)
    if name and not _explicit_site(text) and not c1["uncertain"] and c1["intent"] != 0:
        name = None     # «а где X» при уверенном намерении — вопрос по нашей теме
    if not name and pending:
        name = wlist.button_name(text) if (c1["uncertain"] or c1["intent"] == 0) else None
    listed = wlist.mentions_list(text)
    active = getattr(s, "wl_active", False)
    if not name or not (pending or active or listed):
        return None
    if not pending and not active:
        # упомянули белые списки, но ограничение у абонента не известно: смотрим флаг в профиле
        try:
            await s.ready()
            active = bool((await s.stand.get_billing()).whitelist_flag)
        except Exception:
            active = False
    ctx.stage("Ищу в списке…", "kb")
    ctx.emit("route", {"decision": "self", "reason": "вопрос о сайте при белых списках", "escalation": None}, stage="route")
    return wlist.reply(await wlist.load(ctx), name, active or pending, ctx)


def _explicit_site(text: str) -> bool:
    """В тексте явное «сайт/сервис/приложение/открывается/работает ли/есть ли …в списке», а не только «а где»."""
    return not re.match(r"^\s*а\s+где\s", (text or "").lower())


async def _run_self(ctx, intent: int) -> Reply:
    s = ctx.session
    if intent in (1, 3, 7, 13):
        return await internet.run(ctx, intent)
    if intent in (2, 6, 8, 12, 15):
        return await card.run(ctx, intent)
    if intent == 4:
        return await charges.run(ctx)
    if intent in (9, 14):
        return await action.offer(ctx, intent)
    if intent == 5:
        await s.ready()
        ctx.stage("Проверяю платежи…", "billing")
        b = await s.stand.get_billing()
        register(s, b)
        pays = [p for p in b.payments][:3]
        s.checks.append(f"последние платежи: {len(pays)} шт.")
        if not pays:
            return Reply(escalate="платёж не найден в последних платежах", escalate_note="платёж")
        rows = [row(fmt_date(p["date"]) if p.get("date") else "платёж", money(p["sum"])) for p in pays]
        return Reply("Вижу последние платежи по вашему номеру.", [mkcard("Последние платежи", rows,
                     tip="Если нужного платежа нет в списке, напишите, я передам оператору.")])
    if intent in (10, 11):
        q = "роуминг" if intent == 10 else "модем раздача интернета APN"
        ctx.stage("Ищу в справке…", "kb")
        arts = await kb_search(ctx, q)
        if not arts:
            return Reply(escalate="в справке ничего не нашла", escalate_note="справка")
        a = arts[0]
        return Reply("Нашла в справке.", [mkcard(a.get("title") or "Справка", [], tip=(a.get("text") or "")[:500])])
    return Reply(escalate="намерение не поддержано")
