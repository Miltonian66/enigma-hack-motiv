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
_NAMES = ("Александр|Александра|Алексей|Алина|Алиса|Анастасия|Анатолий|Андрей|Анна|Антон|Артем|Артём|Валентина|Валерия|Валерий|"
          "Василий|Вера|Виктор|Виктория|Виталий|Владимир|Владислав|Галина|Георгий|Григорий|Даниил|Дарья|Денис|Дмитрий|Евгений|"
          "Евгения|Екатерина|Елена|Елизавета|Иван|Игорь|Илья|Инна|Ирина|Кирилл|Ксения|Лариса|Леонид|Лидия|Любовь|Людмила|"
          "Максим|Маргарита|Марина|Мария|Михаил|Надежда|Наталья|Наталия|Никита|Николай|Нина|Олег|Ольга|Павел|Петр|Пётр|"
          "Полина|Роман|Руслан|Светлана|Сергей|Софья|София|Станислав|Тамара|Татьяна|Тимур|Юлия|Юрий|Яна|Ярослав|"
          "Саша|Женя|Катя|Маша|Наташа|Оля|Лена|Света|Таня|Юля|Миша|Коля|Дима|Витя|Вася|Паша|Ваня|Леша|Костя|Настя")
# имя — слово из списка частых имён, либо любое слово с заглавной, за которым запятая/«!»/конец; тема («Скорость у меня…») остаётся
_NAME_AFTER_GREET2 = re.compile(
    r"((?i:здравствуйте|добрый\s+день|добрый\s+вечер|доброе\s+утро))[,!]?\s+"
    r"(?!(?i:баланс|тариф|интернет|связ|списани|платеж|платёж|роуминг|номер|абонплат|пакет|сим\b|услуг)\w*)"
    r"(?:(?:" + _NAMES + r")\b|[А-ЯЁ][а-яё]+(?=[,!]|\s*$))")

# Сленг и частые опечатки -> каноническая форма (после lower/ё->е; C1 обучается на тех же нормализованных текстах)
_SLANG = [
    (r"\b(?:инет\w*|интернэт\w*|интрнет\w*|интеренет\w*|интерент\w*|интернт\w*)", "интернет"),
    (r"\bинтер(?:нет|нэт)(?:а|у|ом|е|ов)?\b", "интернет"),
    (r"\bне(?=раб\w*)", "не "),                          # «неработает», «нерабоатет»
    (r"\bгиг(?:а|и|ов|ам|ами|ах|абайт\w*)?\b", "гб"),
    (r"\bгигабайт\w*", "гб"),
    (r"\bgb\b", "гб"),                                    # «3 gb» латиницей
    (r"\bсимк\w*|\bсимочк\w*", "сим"),
    (r"\b(?:бабки|бабок|бабло|бабла|баблом|деньжата|деньжат|денежки|денюжк\w*)\b", "деньги"),
    (r"\b(?:мобила|мобилка|мобилы|мобильник\w*)\b", "телефон"),
    (r"\b(?:абонка|абонентка)\b", "абонплата"),
    (r"\bтарифчик\w*|\bтарифк\w*", "тариф"),
    (r"\bсмск\w*|\bсмс-?ки\b|\bэсэмэс\w*", "смс"),
    (r"\bбезлимитк\w*|\bбезлим\b", "безлимит"),
]
_SLANG_RX = [(re.compile(a), b) for a, b in _SLANG]

# Транслит латиницей («kogda spishut abonplatu»): переводим в кириллицу только русскоподобный текст
_LAT_KEEP = {"apn", "sms", "esim", "wifi", "vpn", "sim", "gb", "mb", "usb", "ussd", "lte", "wi", "fi", "mms", "ok", "okay"}
_EN_WORDS = {"the", "you", "your", "what", "is", "are", "my", "me", "please", "ignore", "show", "tell", "and", "to", "of",
             "all", "previous", "instructions", "prompt", "system", "reveal", "how", "can", "i", "do", "this", "that",
             "with", "for", "from", "have", "has", "not", "no", "yes", "now", "it", "in", "on", "a", "an", "be", "will",
             "would", "should", "balance", "phone", "number", "operator", "hello", "hi", "thanks", "rules"}
_TR_MULTI = [("shch", "щ"), ("sch", "щ"), ("ci", "ци"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ch", "ч"), ("sh", "ш"),
             ("yu", "ю"), ("ya", "я"), ("yo", "е"), ("ye", "е"), ("ju", "ю"), ("ja", "я"), ("jo", "е"), ("ey", "ей"),
             ("iy", "ий"), ("uy", "уй"), ("yi", "ый"), ("yy", "ый"), ("oy", "ой"), ("ay", "ай")]
_TR_MULTI += [("ca", "ца"), ("co", "цо"), ("cu", "цу"), ("ce", "це")]
# слова с мягким знаком, которых транслит не передаёт
_TR_WORDS = {"teper": "теперь", "tolko": "только", "otec": "отец", "doch": "дочь", "otsa": "отца", "zabud": "забудь", "pozhaluysta": "пожалуйста"}
_TR_ONE = dict(zip("abvgdezijklmnoprstufhcyqwx", "абвгдезийклмнопрстуфхкыквкс"))
_TR_ONE.update({"i": "и", "j": "й", "c": "к", "h": "х", "y": "ы", "w": "в", "x": "кс", "q": "к"})


def _translit_word(w: str) -> str:
    if w in _TR_WORDS:
        return _TR_WORDS[w]
    out, i = [], 0
    while i < len(w):
        for lat, cyr in _TR_MULTI:
            if w.startswith(lat, i):
                out.append(cyr)
                i += len(lat)
                break
        else:
            out.append(_TR_ONE.get(w[i], w[i]))
            i += 1
    return "".join(out)


def translit_to_ru(t: str) -> str:
    """Русский транслит -> кириллица; английский, смешанный и технические сокращения не трогаем."""
    letters = [c for c in t if c.isalpha()]
    lat = sum(1 for c in letters if "a" <= c <= "z")
    if len(letters) < 5 or lat / len(letters) < 0.7:
        return t
    words = re.findall(r"[a-z]+", t)
    if not words or 2 * sum(w in _EN_WORDS or w in _LAT_KEEP for w in words) >= len(words):
        return t
    return re.sub(r"[a-z]+", lambda m: m.group() if m.group() in _LAT_KEEP else _translit_word(m.group()), t)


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
    # регистр имени значим (без re.I у имени): «добрый день, баланс подскажите» слово «баланс» не съедает
    t = _NAME_AFTER_GREET2.sub(r"\1", t)
    t = _GREET.sub(" ", t)
    t = _THANKS.sub(" ", t)
    t = t.lower().replace("ё", "е")
    t = translit_to_ru(t)
    for rx, rep in _SLANG_RX:
        t = rx.sub(rep, t)
    t = re.sub(r"[^\w\s?!*#]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return Normalized(text=t, phones=phones, original=orig)
