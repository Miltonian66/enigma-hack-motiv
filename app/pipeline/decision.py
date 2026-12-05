"""D. Метка decision (self/clarify/handoff) — функция текста и намерения по intents.md."""
import re

_REFUND = re.compile(r"верн\w*|возврат\w*|вернут\w*|компенсац\w*|отмен\w*\s+(?:списан|платеж)", re.I)
_CORRECTION = re.compile(r"коррекц\w*|корректир\w*|вручную|сотрудник\w*\s+(?:направил|обещ)", re.I)
_BLOCK_ACTION = re.compile(
    r"(?<!как\s)(?:разблокир\w+|заблокир(?:уйте|уй|овать|овали\s+бы)|блокир(?:уйте|овать))", re.I)
_HOWTO = re.compile(r"\bкак\b", re.I)
_STATUS = re.compile(r"(?:почему|заблокировали\s+номер|заблокирован\w*\s*\?|пришло\s+смс)", re.I)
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
    if intent_id == 0:
        return "clarify" if _is_empty_request(re.sub(r"[^\w\s]", " ", t).strip()) else "handoff"
    if intent_id == 4:
        return "handoff" if _REFUND.search(t) else "self"
    if intent_id == 5:
        return "handoff" if _CORRECTION.search(t) else "self"
    if intent_id == 6:
        if _BLOCK_ACTION.search(t) and not (_HOWTO.search(t) and "заблокировать" in t):
            return "handoff"
        return "self"
    return "self"
