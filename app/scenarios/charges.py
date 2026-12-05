"""Сц.2/4: детализация -> объяснение; платная услуга -> предложить отключить. Возврат решает decision -> оператору."""
import asyncio
import re
from decimal import Decimal
from datetime import date, timedelta

from app.pipeline import llm
from app.scenarios.common import Reply, act_button, card, fmt_date, money, register, row, service_info, to_date
from app.stand import whitelist


_TYPE_NAMES = {"fee": "Абонентская плата", "sms": "SMS", "call": "Звонок", "mms": "MMS", "data": "Интернет"}


def _ops(det: dict) -> list:
    """Операции для показа: без нулевых и без номера телефона вместо названия (берём категорию или тип)."""
    cats = {c.get("id"): str(c.get("name") or "") for c in det.get("categories") or []}
    out = []
    for o in det.get("operations") or []:
        amount = o.get("sum", o.get("price"))
        d = to_date(o.get("date"))
        if amount is None or d is None or Decimal(str(amount)) == 0:
            continue
        name = str(o.get("name") or "").strip()
        if not name or re.fullmatch(r"[+\d\s().-]{6,}", name):
            cat = cats.get(o.get("category_id"), "")
            name = cat[:1].upper() + cat[1:] if cat else _TYPE_NAMES.get(o.get("type"), "")
        if not name:
            continue
        out.append({"name": name, "sum": amount, "date": d, "service_id": o.get("service_id")})
    return sorted(out, key=lambda x: x["date"], reverse=True)


async def run(ctx) -> Reply:
    s = ctx.session
    await s.ready()
    ctx.stage("Смотрю детализацию…", "detalization")
    to = date.today()
    try:
        det, b = await asyncio.gather(s.stand.get_detalization((to - timedelta(days=31)).isoformat(), to.isoformat()),
                                      s.stand.get_billing())
    except TypeError:
        det, b = await asyncio.gather(s.stand.get_detalization(), s.stand.get_billing())
    register(s, b)
    ops = _ops(det)
    s.checks.append(f"прочитана детализация: операций {len(ops)}")
    if not ops:
        return Reply(escalate="списаний в детализации не нашла", escalate_note="спор о списании")
    rows = [row(f"{fmt_date(o['date'])} · {o['name']}", money(o["sum"])) for o in ops[:4]]
    for o in ops[:4]:
        s.facts.add(o["sum"], "get_detalization.operations")
        s.facts.add_date(o["date"], "get_detalization.operations.date")
    buttons = []
    paid = []
    for o in ops:
        code = whitelist.resolve_service(o["service_id"] if o.get("service_id") is not None else o["name"])
        if code is not None and whitelist.is_allowed("deactivate", code) and int(code) in b.services:
            paid.append(o)
            if len(buttons) < 2:
                buttons.append(act_button(ctx, f"Отключить «{whitelist.SERVICES[int(code)]}»", code, "deactivate"))
    # платные услуги абонента, которых нет среди последних списаний (например «Переадресация» 113): тоже предлагаем отключить
    extra = []
    shown = {b_["action"]["service_code"] for b_ in buttons}
    for code in sorted(whitelist.PAID_DISABLE):
        a = b.available.get(code)
        if str(code) in shown or code not in b.services or not a or not a.get("can_deactivate"):
            continue
        rows_p, _ = service_info(ctx, b, code)
        if not rows_p or Decimal(str(a["price_rub"])) == 0:
            continue
        name_p = whitelist.SERVICES[code]
        extra.append(row(f"«{name_p}»", rows_p[0]["value"]))
        buttons.append(act_button(ctx, f"Отключить «{name_p}»", code, "deactivate"))
    rows += extra
    top = ops[0]
    facts = {"sum": money(top["sum"]), "name": top["name"], "date": fmt_date(top["date"])}
    template = f"Последнее списание: {facts['date']}, {facts['name']}, {facts['sum']}."
    text = await llm.phrase("Объясни абоненту, за что было последнее списание.", facts,
                            "{{date}} списано {{sum}}: {{name}}.", ctx.emit) if llm.enabled() else template
    if buttons:
        text += " Это платная услуга, если она не нужна, её можно отключить."
    return Reply(text, [card("Списания за последний период", rows, buttons,
                             tip="Если не согласны со списанием, напишите «верните деньги», я передам оператору.")])
