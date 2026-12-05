"""Белые списки: полный список сервисов из базы знаний (все фрагменты статьи «Белые списки»), поиск сайта в нём
и сжатый ответ по регламенту причины 1: ответ на вопрос, 2-3 строки объяснения, категории с числом, список под спойлером.
Названия сервисов не переписываем: они дословно со стенда."""
import re

from app.pipeline.normalize import translit_to_ru
from app.scenarios.common import Reply, card, kb_search, text_button

TITLE = "Белые списки"
SOURCE = "список из базы знаний Мотива, статья «Белые списки»"
QUERIES = ("белые списки", "белые списки сервисы")
LIMIT = 20
EXPLAIN = "Действуют белые списки: работают только сервисы из списка, срок снятия неизвестен."

# словарь для блока без заголовка (в начале фрагмента): категория -> признаки в названии
_DICT = [
    ("Медицина", ("глюкоз", "мед", "мать и дитя", "подари жизнь", "фитнес", "здоров", "клиник")),
    ("Госуслуги и госсервисы", ("министер", "федеральн", "мчс", "цик", "налогов", "мфц", "госключ", "совет", "палата",
                                "банк российской", "центральный банк", "биометр", "гис ", "государствен", "фгаис",
                                "управление", "росс", "минсельхоз", "россети", "мосбиржа", "ано ")),
]
_STOP = {"интернет", "связь", "тариф", "смс", "sms", "звонки", "звонок", "баланс", "оплата", "пакет", "симка", "сим",
         "роуминг", "услуга", "услуги", "мобильный", "номер", "деньги", "платеж", "платёж", "сайт", "сервис", "сайты", "сервисы"}

_LAT = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i", "й": "y",
        "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
        "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"}
_QWERTY = dict(zip("qwertyuiop[]asdfghjkl;'zxcvbnm,.", "йцукенгшщзхъфывапролджэячсмитьбю"))
_RU2EN = {v: k for k, v in _QWERTY.items()}


def _clean(s: str) -> str:
    s = (s or "").lower().replace("ё", "е")
    s = re.sub(r"[«»\"'“”„.,!?;:()\[\]]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def variants(s: str, layout: bool = False) -> set:
    """Имя в обеих раскладках: как есть, транслит лат->кир и кир->лат. layout=True: ещё и набор не в той раскладке клавиатуры."""
    c = _clean(s)
    out = {c}
    if re.search(r"[a-z]", c):
        out.add(_clean(translit_to_ru(c) if len(c) >= 5 else c))
    if re.search(r"[а-я]", c):
        lat = "".join(_LAT.get(ch, ch) for ch in c)
        out.update({_clean(lat), _clean(lat.replace("ks", "x")), _clean(lat.replace("k", "c"))})
    if layout:
        out.add(_clean("".join(_QWERTY.get(ch, ch) for ch in c)))
        out.add(_clean("".join(_RU2EN.get(ch, ch) for ch in c)))
    return {v for v in out if v}


def _guess(lines: list) -> str:
    score = {}
    for ln in lines:
        low = ln.lower()
        for cat, keys in _DICT:
            if any(k in low for k in keys):
                score[cat] = score.get(cat, 0) + 1
    return max(score, key=score.get) if score else "Прочее"


def parse(fragments: list) -> list:
    """Фрагменты (по id) -> [(категория, [названия])]. Точные дубли строк убраны.
    Заголовок категории — строка «Категория | Название» (название входит в категорию)."""
    cats: dict = {}
    seen: set = set()
    for text in fragments:
        lines = [ln.strip() for ln in (text or "").split("\n") if ln.strip()]
        head, cur = [], None
        for ln in lines:
            if ln in seen:
                continue
            seen.add(ln)
            if "|" in ln:
                cat, _, name = ln.partition("|")
                cur, name = cat.strip(), name.strip()
                if name:
                    cats.setdefault(cur, []).append(name)
                else:
                    cats.setdefault(cur, [])
            elif cur is None:
                head.append(ln)
            else:
                cats.setdefault(cur, []).append(ln)
        if head:
            # блок до первого заголовка во фрагменте: категория по словарю
            cats.setdefault(_guess(head), []).extend(head)
    return [(c, v) for c, v in cats.items() if v]


async def load(ctx) -> dict | None:
    """Все фрагменты раздела «Белые списки» статьи; кэш на сессию. -> {"cats", "total", "url"} или None."""
    s = ctx.session
    cached = getattr(s, "wl_cache", None)
    if cached is not None:
        return cached or None
    frags: dict = {}
    for q in QUERIES:
        for a in await kb_search(ctx, q, limit=LIMIT):
            frags.setdefault(a.get("id"), a)
    main = [a for a in frags.values() if (a.get("section") or "").strip().lower() == TITLE.lower()
            and (a.get("title") or "").strip().lower() == TITLE.lower()]
    ids = {a.get("article_id") for a in main}
    main = [a for a in main if a.get("article_id") in ids]
    main.sort(key=lambda a: (a.get("article_id") or 0, a.get("id") or 0))
    cats = parse([a.get("text") or "" for a in main])
    if not cats:
        s.wl_cache = {}
        return None
    order = [i for i, _ in _ICONS] + ["other"]
    cats.sort(key=lambda cv: order.index(_icon(cv[0])))   # устойчивая сортировка: порядок внутри группы как в статье
    total = sum(len(v) for _, v in cats)
    url = next((a["url"] for a in main if isinstance(a.get("url"), str) and re.match(r"https?://", a["url"])), None)
    data = {"cats": cats, "total": total, "url": url}
    s.wl_cache = data
    f = s.facts
    f.add(total, SOURCE + ": число сервисов")
    for c, v in cats:
        f.add(len(v), SOURCE + f": число в категории «{c}»")
    return data


def _match(q: str, v: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(q) + (r"(?!\w)" if len(q) <= 3 else ""), v))


def find(data: dict, name: str) -> list:
    """Поиск без учёта регистра и в обеих раскладках имени -> [(название, категория)].
    Набор в неверной раскладке клавиатуры пробуем, только если прямой поиск ничего не дал."""
    for layout in (False, True):
        qv = [v for v in variants(name, layout) if len(v) >= 2]
        out = []
        for cat, items in data["cats"]:
            for it in items:
                iv = variants(it)
                if any(_match(q, v) for q in qv for v in iv):
                    out.append((it, cat))
        if out or len(_clean(name)) < 4:
            return out
    return []


def _answer(data: dict, name: str, hits: list) -> str:
    nm = name.strip(" ?!.,«»\"'")
    if hits:
        shown = "; ".join(f"«{n}» ({c})" for n, c in hits[:3])
        return f"Да, есть в списке: {shown}."
    return f"«{nm}» в текущем списке нет."     # источник — подписью карточки, не в тексте


def reply(data: dict | None, name: str | None = None, active: bool = True, ctx=None) -> Reply:
    """Первый ответ диалога: объяснение + карточка (источник подписью, «Открыть список», «Проверить сайт»).
    Повторные: только ответ на вопрос и одна компактная кнопка «Открыть список»."""
    s = ctx.session if ctx is not None else None
    again = bool(s is not None and getattr(s, "wl_explained", False))
    if s is not None:
        s.wl_explained = True
    if data is None:
        if again:
            return Reply("Список сервисов получить не удалось.")
        txt = (EXPLAIN + " Сам список получить не удалось.") if active else \
              "Список сервисов получить не удалось."
        return Reply(txt)
    parts = []
    if name:
        parts.append(_answer(data, name, find(data, name)))
        if ctx is not None:
            ctx.session.facts.add_text(name, "слова абонента")
    if not again:
        parts.append(EXPLAIN if active else "По вашему номеру белые списки сейчас не отмечены, но список сервисов такой.")
    elif not name:
        parts.append("Список сервисов ниже.")
    groups = [{"title": c, "count": len(v), "icon": _icon(c), "items": list(v)} for c, v in data["cats"]]
    if again:
        c = card(None, [], [])
        c["list"] = {"label": "Открыть список", "title": TITLE, "source": SOURCE,
                     "total": data["total"], "groups": groups}
        return Reply("\n".join(parts), [c])
    btns = []
    if ctx is not None:
        btns.append(text_button(ctx, "Проверить сайт", "wl_ask"))
    if data.get("url"):
        btns.append({"label": "Список на сайте", "url": data["url"]})
    c = card(None, [], btns, note="Источник: " + SOURCE + ".")
    c["list"] = {"label": f"Открыть список ({data['total']})", "title": TITLE, "source": SOURCE,
                 "total": data["total"], "groups": groups}
    return Reply("\n".join(parts), [c])


_ICONS = [("gov", ("госуслуг", "госсервис")), ("med", ("медиц",)), ("food", ("еда",)), ("edu", ("образован",)),
          ("bank", ("банк",)), ("transport", ("транспорт",)), ("net", ("провайдер", "интернет"))]


def _icon(cat: str) -> str:
    low = cat.lower()
    return next((i for i, keys in _ICONS if any(k in low for k in keys)), "other")


# ---- вопрос «а где Яндекс» / «работает ли X» / «проверь сайт X»
_PATTERNS = [
    re.compile(r"^(?:а\s+)?проверь(?:те)?\s+(?:мне\s+)?(?:сайт|сервис|приложение)?\s*(?P<n>.+)$"),
    re.compile(r"^(?:а\s+)?(?:работает|открывается|грузится|доступен|доступна|будет\s+работать|есть)\s+ли\s+(?P<n>.+?)(?:\s+в\s+(?:белых\s+)?списк\w*)?$"),
    re.compile(r"^(?:а\s+)?где\s+(?P<n>.+)$"),
    re.compile(r"^(?:а\s+)?(?P<n>.+?)\s+(?:работает|открывается|грузится|доступен|доступна|есть\s+в\s+списке|в\s+списке)$"),
    re.compile(r"^(?:а\s+)?(?P<n>.+?)\s+(?:работает|открывается)\s+(?:у\s+меня\s+)?(?:сейчас|при\s+.*)$"),
]
_TAIL = re.compile(r"\s+(?:при\s+белых\s+списках|в\s+белых\s+списках|в\s+белом\s+списке|сейчас|у\s+меня|в\s+списке)$")
_LIST_WORDS = re.compile(r"бел\w+\s+списк|списк\w+\s+(?:сайт|сервис)")


def extract_name(text: str) -> str | None:
    t = re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip(" ?!.,")
    t = re.sub(r"[?!]+", "", t).strip()
    for p in _PATTERNS:
        m = p.match(t)
        if m:
            n = m.group("n").strip(" ,.«»\"'")
            for _ in range(2):
                n = _TAIL.sub("", n).strip()
            n = re.sub(r"^(?:сайт|сервис|приложение)\s+", "", n)
            if not n or len(n) > 40 or len(n.split()) > 4 or _clean(n) in _STOP or set(_clean(n).split()) <= _STOP:
                return None
            m2 = re.search(re.escape(n).replace("е", "[еёЕЁ]"), text or "", re.I)
            return m2.group(0) if m2 else n     # название в регистре абонента
    return None


def mentions_list(text: str) -> bool:
    return bool(_LIST_WORDS.search((text or "").lower().replace("ё", "е")))
