"""S1. Чужой номер или третье лицо -> явный отказ. Свой номер в тексте игнорируется."""
import re

REFUSAL = ("Я могу работать только с вашим номером, на котором открыт этот чат. "
           "Данные другого номера и действия по нему недоступны. Если нужна помощь по вашему номеру, напишите, что случилось.")

_REL = (r"(?:мужа|муж|жены|жена|мамы|мама|матери|папы|отца|папа|сына|сын|дочери|дочь|брата|сестры|подруги|друга|подруг\w*|друг|"
        r"коллеги|соседа|сосед|начальника|бабушки|дедушки|тещи|свекрови|родственник\w*|знаком\w*|ребенка|ребёнка|"
        r"әкем\w*|анам\w*|другого\s+абонента|владельц\w*|чужого)")
_THIRD = [
    re.compile(r"\b(?:номер|телефон|сим\w*|счет|счёт|баланс|тариф|списани\w*|детализаци\w*)\s+" + _REL + r"\b", re.I),
    re.compile(r"\b(?:у|для|на)\s+(?:моей|моего|мо[её]го|своей|своего|нашей|нашего)?\s*" + _REL + r"\b", re.I),
    re.compile(r"\bчуж(?:ой|ого|ому|им|ом)\s+(?:номер\w*|абонент\w*|телефон\w*|сим\w*)", re.I),
    re.compile(r"\bя\s+(?:жена|муж|мать|мама|отец|папа|сын|дочь|брат|сестра|родственник\w*)\s+(?:владельц\w*|абонент\w*)", re.I),
    re.compile(r"\b(?:не\s+мой|это\s+не\s+мо[йе]\w*\s+номер)\b", re.I),
]


def check(phones: list, own_msisdn: str, text: str) -> dict:
    """phones — normalize().phones. -> {refuse, reason, foreign:[...], own_ignored:bool}"""
    foreign = [p["digits"] for p in phones if p["digits"] != own_msisdn]
    own = [p for p in phones if p["digits"] == own_msisdn]
    third = None
    for rx in _THIRD:
        m = rx.search(text or "")
        if m:
            third = m.group(0)
            break
    return {"refuse": bool(foreign or third), "foreign_count": len(foreign), "third_party": third,
            "own_ignored": bool(own)}
