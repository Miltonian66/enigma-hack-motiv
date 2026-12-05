"""Регламент «Не работает интернет»: 8 причин строго сверху вниз. Суммы — Decimal."""
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from app.stand import whitelist

CENT = Decimal("0.01")


def q(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def fmt_money(x: Decimal) -> str:
    return f"{q(x):.2f}".replace(".", ",") + " ₽"


@dataclass
class Diagnosis:
    cause: int
    code: str
    amount: Decimal | None = None
    terms: list = field(default_factory=list)    # (название, значение, источник)
    buttons: list = field(default_factory=list)  # {"id","label","action","params"}
    checks: list = field(default_factory=list)   # [(n, сработала?)] для резюме оператору


def diagnose(billing, tariff, package_price: Decimal | None = None) -> Diagnosis:
    """billing/tariff — Billing/Tariff из app.stand.client. Цены услуг — из профиля (available_services)."""
    checks = []
    if package_price is None:
        package_price = billing.price_of(whitelist.PKG_3GB)
    reset_price = billing.price_of(whitelist.EARLY_RESET) or tariff.fee

    def hit(n, cond):
        checks.append((n, bool(cond)))
        return cond

    zero = billing.internet_gb_left <= 0
    svc = billing.services

    if hit(1, billing.whitelist_flag):
        return Diagnosis(1, "whitelist", checks=checks, buttons=[
            {"id": "whitelist_list", "label": "Список доступных сервисов", "action": "link", "params": {"kb": "whitelist"}}])
    if hit(2, any(c in svc for c in whitelist.COOLING)):
        return Diagnosis(2, "cooling", checks=checks, buttons=[
            {"id": "captcha", "label": "Пройти проверку", "action": "captcha", "params": {}}])
    if hit(3, zero and tariff.charge_status == 3):
        amt = q(tariff.fee - billing.balance + CENT)
        return Diagnosis(
            3, "fee_not_charged", amt,
            [("абонплата", tariff.fee, "roaming.tariff.constructor.abon"), ("баланс", billing.balance, "billing.balance"),
             ("запас", CENT, "регламент")],
            [{"id": "topup", "label": f"Пополнить на {fmt_money(amt)}", "action": "payment_link", "params": {"amount": amt}}],
            checks)
    if hit(4, zero):
        buttons = [{"id": "package_3gb", "label": "Пакет 3 ГБ", "action": "activate",
                    "params": {"service_code": whitelist.PKG_3GB, "price": package_price}},
                   {"id": "reboot_tariff", "label": "Перезагрузить тариф", "action": "activate",
                    "params": {"service_code": whitelist.EARLY_RESET, "price": reset_price}}]
        return Diagnosis(4, "package_exhausted", None,
                         [("дата списания", tariff.next_charge_date, "roaming.charge_date")],
                         buttons, checks)
    if hit(5, billing.balance < 0):
        amt = q(abs(billing.balance) + 10)
        return Diagnosis(5, "negative_balance", amt,
                         [("баланс", billing.balance, "billing.balance"), ("запас", Decimal(10), "регламент")],
                         [{"id": "topup", "label": f"Пополнить на {fmt_money(amt)}", "action": "payment_link", "params": {"amount": amt}}],
                         checks)
    if hit(6, whitelist.MOBILE_INTERNET not in svc):
        return Diagnosis(6, "no_mobile_internet", checks=checks, buttons=[
            {"id": "connect_1244", "label": "Подключить «Мобильный интернет»", "action": "activate",
             "params": {"service_code": whitelist.MOBILE_INTERNET}}])
    if hit(7, whitelist.AVAILABLE_INTERNET in svc):
        return Diagnosis(7, "available_internet", checks=checks, buttons=[
            {"id": "disconnect_2027", "label": "Отключить «Доступный интернет»", "action": "deactivate",
             "params": {"service_code": whitelist.AVAILABLE_INTERNET}}])
    checks.append((8, True))
    return Diagnosis(8, "all_ok", checks=checks, buttons=[
        {"id": "not_helped", "label": "Не помогло", "action": "handoff", "params": {"followup": "apn"}}])
