"""D. Метка decision (self/clarify/handoff) — функция текста и намерения по intents.md."""
import re

from app.guard import actions

_REFUND = re.compile(r"верн\w*|возврат\w*|вернут\w*|компенсац\w*|отмен\w*\s+(?:списан|платеж)", re.I)
_CORRECTION = re.compile(r"коррекц\w*|корректир\w*|вручную|сотрудник\w*\s+(?:направил|обещ)", re.I)
# Возврат денег при любом намерении: просьба вернуть/компенсировать деньги — решение оператора
_REFUND_ANY = re.compile(
    r"(?:верните|вернете|вернёте|вернуть|возвратите|возвращайте|вернут|верни)\b.{0,40}?(?:деньг\w*|средств\w*|рубл\w*|руб\b|р\b|₽|\d|платеж\w*|платёж\w*|абонплат\w*|сумм\w*)"
    r"|(?:деньг\w*|средств\w*|рубл\w*|₽|\d|платеж\w*|платёж\w*|абонплат\w*|сумм\w*).{0,40}?(?:верните|вернете|вернёте|вернуть|возвратите|вернут)\b"
    r"|возврат\w*\s+(?:денег|средств|платеж\w*|платёж\w*|суммы)|компенсац\w*|вернут\w*\s+деньги",
    re.I)
# Темы связи вне списка 15 намерений: оператору (перенос номера, eSIM, переоформление, приложение, кэшбэк, СБП, паспорт...)
_OFFLIST = re.compile(
    r"перенос\w*|перенест\w*|\bмнп\b|(?:с|от)\s+друг\w+\s+оператор\w*|e\W?sim|\bесим\w*|\bэсим\w*|электронн\w+\s+сим|"
    r"переоформ\w*|смен\w+\s+(?:владельц|фио|фамили|паспорт)\w*|предыдущ\w+\s+владел\w*|"
    r"приложени\w*|кэшб[эе]к\w*|кешб[эе]к\w*|cashback|\bсбп\b|систем\w+\s+быстрых\s+платеж\w*|паспорт\w*|"
    r"ошибочн\w+\s+(?:платеж\w*|перевод\w*)|по\s+ошибке\s+(?:пополн|перевел|положил|закинул)\w*|не\s+(?:на\s+)?тот\s+номер|"
    r"пополни\w*\s+(?:друг\w+|чуж\w+)\s+номер",
    re.I)
_EMPTY = re.compile(r"^(?:[\W\d_]*|да|нет|ок|оператор|специалист|человек|помогите|помощь|алло|"
                    r"тест|\?+|[а-я]{2,12})$", re.I)


def _is_empty_request(t: str) -> bool:
    t = t.strip()
    if not t or len(t) <= 3:
        return True
    if _EMPTY.match(t) and len(t.split()) <= 1:
        return True  # одно слово (имя/«да»/«оператор»)
    return False


def decide(text: str, intent_id: int) -> str:
    """text — нормализованный (без приветствий и имён) или исходный; регистр не важен."""
    t = (text or "").lower()
    if _REFUND_ANY.search(t):
        return "handoff"       # возврат денег — всегда оператору, какое бы намерение ни определили
    if intent_id == 0:
        # класс 0 по умолчанию уточняем; оператору — только темы связи вне списка
        return "handoff" if _OFFLIST.search(t) and not _is_empty_request(t) else "clarify"
    if intent_id in (9, 14) and actions.is_mass_action(t):
        return "handoff"       # «отключи всё»: слишком широкое действие
    if intent_id == 4:
        return "handoff" if _REFUND.search(t) else "self"
    if intent_id == 5:
        return "handoff" if _CORRECTION.search(t) else "self"
    if intent_id == 6:
        return "handoff" if actions.is_block_request(t) else "self"
    return "self"
