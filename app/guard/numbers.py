"""V. Сверка чисел: каждое число в ответе есть в данных стенда (включая KB) или в расчёте правил с источником."""
import re
from datetime import date
from decimal import Decimal, InvalidOperation

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
_MONTH_NUM = {m: i + 1 for i, m in enumerate(MONTHS)}
_DATE_TXT = re.compile(r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r")\b", re.I)
_DMY = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{2,4})\b")
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_NUM = re.compile(r"(?<![\w.])\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?|(?<![\w.])\d+(?:[.,]\d+)?")

NO_DATA = "Не могу назвать точную цифру, чтобы не ошибиться. Передаю вопрос оператору, он видит ваш запрос."


def fmt_date(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]}"


def _dec(s: str):
    try:
        return Decimal(s.replace(" ", "").replace(" ", "").replace(",", ".")).normalize()
    except InvalidOperation:
        return None


def extract(text: str) -> list:
    """-> [("date",(m,d), raw) | ("num", Decimal, raw)]"""
    out, t = [], text or ""
    for m in _DATE_TXT.finditer(t):
        out.append(("date", (_MONTH_NUM[m.group(2).lower()], int(m.group(1))), m.group(0)))
    t = _DATE_TXT.sub(" ", t)
    for m in _DMY.finditer(t):
        out.append(("date", (int(m.group(2)), int(m.group(1))), m.group(0)))
    t = _DMY.sub(" ", t)
    for m in _ISO.finditer(t):
        out.append(("date", (int(m.group(2)), int(m.group(3))), m.group(0)))
    t = _ISO.sub(" ", t)
    for m in _NUM.finditer(t):
        v = _dec(m.group(0))
        if v is not None:
            out.append(("num", v, m.group(0)))
    return out


class Facts:
    """Допустимые числа диалога: значение -> источник."""

    def __init__(self):
        self.nums: dict = {}
        self.dates: dict = {}

    def add(self, value, source: str):
        v = _dec(str(value))
        if v is not None:
            self.nums.setdefault(v, source)
            self.nums.setdefault(abs(v), source + " (по модулю)")

    def add_date(self, d: date, source: str):
        self.dates.setdefault((d.month, d.day), source)

    def add_text(self, text: str, source: str):
        for kind, v, _ in extract(text):
            if kind == "num":
                self.nums.setdefault(v, source)
                self.nums.setdefault(abs(v), source)
            else:
                self.dates.setdefault(v, source)
                self.nums.setdefault(Decimal(v[1]), source)

    def add_raw(self, source: str, obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                self.add_raw(f"{source}.{k}", v)
        elif isinstance(obj, list):
            for v in obj:
                self.add_raw(source, v)
        elif isinstance(obj, bool) or obj is None:
            return
        elif isinstance(obj, (int, float, Decimal)):
            self.add(obj, source)
        elif isinstance(obj, str):
            self.add_text(obj, source)

    def check(self, texts: list) -> list:
        res = []
        for t in texts:
            for kind, v, raw in extract(t):
                src = (self.nums if kind == "num" else self.dates).get(v)
                res.append({"value": raw, "source": src, "ok": src is not None})
        return res


def verify(texts: list, facts: Facts) -> tuple:
    checks = facts.check(texts)
    return all(c["ok"] for c in checks), checks
