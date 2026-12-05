"""N. Нормализация: чистка шума и поиск телефонных номеров.

Номера не удаляются молча: normalize() возвращает их списком, решение
«чужой номер -> отказ» принимает роутер/guard.
"""
import re
from dataclasses import dataclass, field

# Любая запись номера: 10-11 цифр с разделителями (пробел, точка, дефис, длинное тире, скобки). Проверка длины в find_phones.
_SEP = r"[\s.\-\u2010-\u2015\u2212()]*"
_PHONE = re.compile(r"(?<![\d+])\+?\s*\d(?:" + _SEP + r"\d){9,10}(?!\d)")
_GREET = re.compile(
    r"\b(здравствуйте|здраствуйте|здравствуй|добрый\s+(?:день|вечер)|доброе\s+утро|"
    r"доброй\s+ночи|добрый\s+ночи|приветствую|привет|добрый\s+день|алло)\b[\s,!.]*",
    re.I,
)
_THANKS = re.compile(r"\b(спасибо|пожалуйста|пжлст|плиз|благодарю)\b", re.I)
_MYNAME = re.compile(r"\b(?:меня\s+зовут|я)\s+[А-ЯЁ][а-яё]+[,.]?\s*", re.U)
_FIO = re.compile(
    r"\b[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]*(?:ович|евич|ьич|овна|евна|ична|инична)\b"
)
_NAME_AFTER_GREET = re.compile(r"^[А-ЯЁ][а-яё]+(?=[,!])[,!]?\s*")


@dataclass
class Normalized:
    text: str                      # для классификатора
    phones: list = field(default_factory=list)  # [{"raw","digits"}], digits = 7XXXXXXXXXX
    original: str = ""


def _digits(raw: str) -> str:
    d = re.sub(r"\D", "", raw)
    if len(d) == 11 and d[0] == "8":
        d = "7" + d[1:]
    elif len(d) == 10:
        d = "7" + d
    return d


def find_phones(text: str) -> list:
    out = []
    for m in _PHONE.finditer(text):
        raw = m.group().strip()
        if len(re.sub(r"\D", "", raw)) not in (10, 11):
            continue
        d = _digits(raw)
        if len(d) == 11 and d[0] == "7" and d[1] == "9":
            out.append({"raw": raw, "digits": d})
    return out


def normalize(text: str) -> Normalized:
    orig = text or ""
    t = orig
    phones = find_phones(t)
    for p in phones:
        t = t.replace(p["raw"], " ")
    t = re.sub(r"\(тип:[^)]*\)", " ", t)  # вложения
    t = _FIO.sub(" ", t)
    t = _MYNAME.sub(" ", t) if re.search(r"меня\s+зовут", t, re.I) else t
    t = re.sub(r"меня\s+зовут\s+[А-ЯЁ][а-яё]+", " ", t)
    # имя сразу после приветствия: «Здравствуйте, Ксения мне нужно ...»
    t = re.sub(
        r"(здравствуйте|добрый\s+день|добрый\s+вечер|доброе\s+утро)[,!]?\s+[А-ЯЁ][а-яё]+(?=[,!]|\s+(?:мне|у|я|хочу|подскажите)\b)",
        r"\1", t, flags=re.I)
    t = _GREET.sub(" ", t)
    t = _THANKS.sub(" ", t)
    t = t.lower().replace("ё", "е")
    t = re.sub(r"[^\w\s?!*#]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return Normalized(text=t, phones=phones, original=orig)
