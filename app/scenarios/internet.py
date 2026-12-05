"""«Не работает интернет» (1, 7, 13; 3 — проверки 1, 2, 5): регламент 8 причин -> карточка."""
import asyncio

from app.scenarios import diagnose as dg
from app.scenarios.common import Reply, act_button, card, fmt_date, kb_price, kb_search, money, register, row, service_info, text_button, to_date
from app.stand import whitelist

NAMES = {1: "Белые списки", 2: "Период охлаждения SIM", 3: "Абонплата не списана (0 ГБ, статус 3)",
         4: "Пакет исчерпан (0 ГБ)", 5: "Отрицательный баланс", 6: "Нет услуги «Мобильный интернет»",
         7: "Подключён «Доступный интернет»", 8: "Всё в норме"}
NOTES = {1: "флаг белых списков", 2: "услуга 2207/2208", 3: "0 ГБ и статус списания 3", 4: "остаток 0 ГБ",
         5: "баланс меньше нуля", 6: "услуги 1244 нет", 7: "есть услуга 2027", 8: "остальное в порядке"}


def _formula(d) -> str:
    if d.amount is None:
        return ""
    if d.cause == 3:
        return "абонплата − баланс + 0,01 = " + money(d.amount)
    return "|баланс| + 10 = " + money(d.amount)


async def run(ctx, intent: int) -> Reply:
    s = ctx.session
    await s.ready()
    ctx.stage("Проверяю баланс…", "billing")
    b, t = await asyncio.gather(s.stand.get_billing(), s.stand.get_tariff_status())
    register(s, b, t)
    ctx.stage("Проверяю пакет и услуги…", "tariff")
    ctx.stage("Сверяю с регламентом…", "rules")
    d = dg.diagnose(b, t)
    price = None
    if d.cause == 4:
        price = b.price_of(whitelist.PKG_3GB)
        if price is None:
            price = await kb_price(ctx, "пакет 3 ГБ")
        d = dg.diagnose(b, t, price)
    hit = {n for n, h in d.checks if h}
    done = {n for n, _ in d.checks}
    ctx.emit("diagnose", {"checks": [
        {"n": n, "name": NAMES[n], "note": NOTES[n], "hit": n in hit, "skipped": n not in done} for n in range(1, 9)],
        "formula": _formula(d), "cause": d.cause}, stage="rules")
    s.checks.extend(f"№{n} {NAMES[n]}: {'сработала' if h else 'нет'}" for n, h in d.checks)
    for name, val, src in d.terms:
        if hasattr(val, "isoformat"):
            s.facts.add_date(to_date(val), src)
        else:
            s.facts.add(val, src)
    if d.amount is not None:
        s.facts.add(d.amount, "расчёт регламента: " + _formula(d))
        s.topup_amount = d.amount
    if intent == 3 and d.cause not in (1, 2, 5):
        return Reply(escalate="нет связи: проверки 1, 2, 5 ничего не нашли", escalate_note="нет связи")
    return await _reply(ctx, b, t, d, price)


async def _reply(ctx, b, t, d, price) -> Reply:
    c = d.cause
    s = ctx.session
    if c == 1:
        arts = await kb_search(ctx, "белые списки сервисы")
        tip = None
        btns = []
        if arts:
            btns = [text_button(ctx, "Список доступных сервисов", "kb", query="белые списки сервисы")]
        return Reply("Сейчас действуют ограничения: интернет работает только для сервисов из белого списка. "
                     "Срок снятия ограничений назвать не могу.",
                     [card("Белые списки", [row("Ограничения", "действуют")], btns, tip)])
    if c == 2:
        btn = text_button(ctx, "Пройти проверку", "handoff", reason="период охлаждения SIM: нужна проверка (капча), ссылки нет")
        return Reply("После замены SIM действует период охлаждения: интернет ограничен, пока вы не пройдёте проверку.",
                     [card("Период охлаждения SIM", [], [btn])])
    if c == 3:
        amt = money(d.amount)
        btn = act_button(ctx, f"Пополнить на {amt}", "topup", "payment_link")
        return Reply(f"Абонентская плата не списана: на счёте не хватает денег. Пополните на {amt}, "
                     "затем на минуту включите и выключите авиарежим.",
                     [card("Абонентская плата не списана", [
                         row("Абонплата", money(t.fee)), row("Баланс", money(b.balance)),
                         row("Пополнить на", amt, True)], [btn],
                         note=f"Расчёт: абонплата {money(t.fee)} − баланс {money(b.balance)} + 0,01 ₽.")])
    if c == 4:
        date_txt = fmt_date(to_date(t.next_charge_date))
        btns, rows, notes = [], [row("Следующее списание", date_txt, True)], []
        if price is not None:
            s.facts.add(price, "billing.available_services.1740.price_rub")
            btns.append(act_button(ctx, f"Пакет 3 ГБ за {money(price)}", whitelist.PKG_3GB, "activate"))
            r, cond = service_info(ctx, b, whitelist.PKG_3GB)
            rows.append(row("Пакет 3 ГБ", r[0]["value"] if r else money(price)))
            if cond:
                notes.append("Пакет 3 ГБ: " + cond)
        rprice = b.price_of(whitelist.EARLY_RESET) or t.fee
        s.facts.add(rprice, "billing.available_services.1249.price_rub / абонплата")
        btns.append(act_button(ctx, f"Перезагрузить тариф за {money(rprice)}", whitelist.EARLY_RESET, "activate"))
        r, cond = service_info(ctx, b, whitelist.EARLY_RESET)
        rows.append(row("Перезагрузка тарифа", r[0]["value"] if r else money(rprice)))
        notes.append("Перезагрузка тарифа: " + (cond or "дата списания абонплаты сдвигается."))
        return Reply(f"Пакет интернета закончился, скорость снижена до {date_txt}: в этот день спишется абонплата.",
                     [card("Пакет исчерпан", rows, btns, note=" ".join(notes))])
    if c == 5:
        amt = money(d.amount)
        btn = act_button(ctx, f"Пополнить на {amt}", "topup", "payment_link")
        return Reply(f"Баланс ушёл в минус ({money(b.balance)}), поэтому интернет отключён. Пополните на {amt}.",
                     [card("Отрицательный баланс", [row("Баланс", money(b.balance)), row("Пополнить на", amt, True)],
                           [btn], note=f"Расчёт: долг {money(abs(b.balance))} + 10 ₽ запаса.")])
    if c == 6:
        rows, cond = service_info(ctx, b, whitelist.MOBILE_INTERNET)
        return Reply("У вас не подключена услуга «Мобильный интернет», поэтому интернета нет. Её можно подключить.",
                     [card("Нет услуги «Мобильный интернет»", rows,
                           [act_button(ctx, "Подключить «Мобильный интернет»", "1244", "activate")], note=cond)])
    if c == 7:
        rows, cond = service_info(ctx, b, whitelist.AVAILABLE_INTERNET)
        return Reply("У вас подключён «Доступный интернет»: с ним работают только Госуслуги и ВК. Его можно отключить.",
                     [card("«Доступный интернет»", rows,
                           [act_button(ctx, "Отключить «Доступный интернет»", "2027", "deactivate")], note=cond)])
    arts = await kb_search(ctx, "настройка точки доступа APN")
    apn = (arts[0].get("text") or "").strip()[:300] if arts else ""
    ctx.session.followup = "apn"
    tip = apn or "Проверьте настройки точки доступа (APN) и включите и выключите авиарежим."
    return Reply("По вашему номеру всё в порядке: баланс, пакет и услуги в норме. Попробуйте переподключиться к сети.",
                 [card("Всё в порядке", [], [text_button(ctx, "Не помогло", "handoff", reason="интернет не работает, проверки 1-8 ничего не нашли, инструкция APN не помогла")],
                       tip=tip)])
