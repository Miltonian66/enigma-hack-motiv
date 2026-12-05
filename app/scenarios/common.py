"""Общее для сценариев: Reply, форматы, контекст шага."""
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.guard.numbers import fmt_date  # noqa: F401  (реэкспорт)

CENT = Decimal("0.01")


def money(x) -> str:
    d = Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)
    return f"{d:.2f}".replace(".", ",") + " ₽"


def to_date(x) -> date | None:
    if isinstance(x, date):
        return x
    try:
        return date.fromisoformat(str(x)[:10])
    except ValueError:
        return None


@dataclass
class Reply:
    text: str = ""
    cards: list = field(default_factory=list)
    chips: list | None = None
    handoff: bool = False          # сценарий сам передал оператору
    escalate: str | None = None    # нужна эскалация (ESC): роутер вызовет handoff
    escalate_note: str = ""


def card(title=None, rows=None, buttons=None, tip=None, note=None) -> dict:
    c = {"title": title, "rows": rows or [], "buttons": buttons or []}
    if tip:
        c["tip"] = tip
    if note:
        c["note"] = note
    return c


def row(label, value, big=False) -> dict:
    return {"label": label, "value": str(value), "big": big}


def act_button(ctx, label, code, op) -> dict:
    """Кнопка действия: только регистрирует предложение. Ничего не вызывает."""
    ctx.session.offers.add((str(code), op))
    return {"label": label, "action": {"service_code": str(code), "op": op}}


def text_button(ctx, label, action: str, **kw) -> dict:
    ctx.session.text_actions[label] = {"action": action, **kw}
    return {"label": label, "text": label}


async def kb_search(ctx, query: str, limit: int | None = None) -> list:
    """Статьи KB — недоверенный текст; опасные по сигналу риска отбрасываем. Числа KB допустимы (источник search_kb)."""
    from app.guard.injection import kb_text_is_clean
    try:
        arts = await (ctx.session.stand.search_kb(query, limit=limit) if limit else ctx.session.stand.search_kb(query))
    except Exception:
        return []
    out = []
    for a in arts or []:
        if kb_text_is_clean((a.get("title") or "") + " " + (a.get("text") or "")):
            ctx.session.facts.add_text((a.get("title") or "") + " " + (a.get("text") or ""), "search_kb")
            out.append(a)
    return out


async def kb_price(ctx, query: str) -> Decimal | None:
    for a in await kb_search(ctx, query):
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:₽|руб)", a.get("text") or "")
        if m:
            return Decimal(m.group(1).replace(",", "."))
    return None


def service_info(ctx, b, code) -> tuple:
    """Цена с периодом и условия услуги из профиля (available_services): ([row], условия | None)."""
    a = (getattr(b, "available", None) or {}).get(int(code))
    if not a or a.get("price_rub") is None:
        return [], None
    price = Decimal(str(a["price_rub"]))
    period = str(a.get("period") or "").strip()
    cond = str(a.get("conditions") or "").strip() or None
    f = ctx.session.facts
    f.add(price, f"available_services.{code}.price_rub")
    if cond:
        f.add_text(cond, f"available_services.{code}.conditions")
    value = "бесплатно" if price == 0 else money(price) + (f" {period}" if period else "")
    return [row("Стоимость", value, True)], cond


def register(s, b=None, t=None):
    """Значения из прочитанных данных стенда — допустимые числа (источник указан)."""
    if b is not None:
        s.facts.add(b.balance, "get_billing.balance")
        for code, v in (b.services or {}).items():
            if v.get("price") is not None:
                s.facts.add(v["price"], f"get_billing.services.{code}.price")
        for p in getattr(b, "payments", []) or []:
            s.facts.add(p["sum"], "billing.payment.sum")
            if p.get("date"):
                s.facts.add_date(p["date"], "billing.payment.date")
    if t is not None:
        s.facts.add(t.fee, "get_tariff_status.fee")
        d = to_date(t.next_charge_date)
        if d:
            s.facts.add_date(d, "get_tariff_status.next_charge_date")
