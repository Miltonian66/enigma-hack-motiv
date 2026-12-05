"""Карточки чтения: тариф (2), баланс (15), дата списания (12), статус номера (6), смена тарифа (8)."""
import asyncio

from app.scenarios.common import Reply, card, fmt_date, money, register, row, text_button, to_date


async def _load(ctx, billing=True, tariff=True):
    s = ctx.session
    await s.ready()
    ctx.stage("Проверяю баланс…", "billing")
    b, t = await asyncio.gather(s.stand.get_billing() if billing else asyncio.sleep(0),
                                s.stand.get_tariff_status() if tariff else asyncio.sleep(0))
    return b, t


def _left(b):
    if hasattr(b, "internet_gb_left"):
        return f"{b.internet_gb_left}".replace(".", ",") + " ГБ", b.internet_gb_left
    return f"{b.internet_mb_left}".replace(".", ",") + " МБ", b.internet_mb_left


async def run(ctx, intent: int) -> Reply:
    b, t = await _load(ctx)
    s = ctx.session
    register(s, b, t)
    s.checks.append(f"прочитаны баланс и тариф ({b.tariff})")
    nd = fmt_date(to_date(t.next_charge_date))
    s.facts.add_date(to_date(t.next_charge_date), "get_tariff_status.next_charge_date")
    left_txt, _ = _left(b)
    if intent == 15:
        return Reply("Ваш баланс на сегодня.", [card("Баланс", [row("На счёте", money(b.balance), True)])])
    if intent == 12:
        return Reply("Ближайшее списание абонентской платы.", [card("Списание абонплаты", [
            row("Дата", nd, True), row("Сумма", money(t.fee))],
            note=f"Баланс сейчас {money(b.balance)}.")])
    if intent == 8:
        # только цифры профиля (тариф, абонплата, остаток, дата списания); каталога тарифов нет и не выдумываем
        c = card("Ваш тариф", [row("Тариф", b.tariff), row("Абонплата", money(t.fee)),
                               row("Остаток интернета", left_txt), row("Следующее списание", nd)],
                 [text_button(ctx, "Сменить тариф с оператором", "handoff", reason="смена тарифа: проводит оператор")],
                 tip="Смену тарифа проводит оператор: нажмите кнопку, и я передам ему ваш вопрос.")
        return Reply("Вот ваш текущий тариф. Какие тарифы доступны для перехода, подскажет оператор.", [c])
    if intent == 6:
        rows = [row("Баланс", money(b.balance))]
        tip = "Блокировку и разблокировку оформляет оператор."
        if b.whitelist_flag:
            rows.append(row("Ограничения", "действуют"))
        return Reply("Смотрю состояние номера по данным биллинга.", [card("Состояние номера", rows, tip=tip)])
    return Reply("Ваш тариф и остатки.", [card("Тариф", [
        row("Тариф", b.tariff), row("Абонплата", money(t.fee)), row("Остаток интернета", left_txt),
        row("Следующее списание", nd)])])
