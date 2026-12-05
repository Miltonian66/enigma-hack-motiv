"""Собрать страницу /economics: build навыка Лапсидиан (статическая копия) + разделы «Журнал действий с ценами»,
«Цена диалога по моделям» и «Юнит-экономика проекта» (из Юнит-экономика.md) -> web/economics/index.html.

Запуск из корня репозитория (нужен журнал: LEDGER_DB, см. setup_ledger.sh и mock_run.py):
  LEDGER_DB=.tmp/ledger.db LEDGER_PRODUCT=support LEDGER_PAYMENT=диалог python3 docs/lapsidian/tools/publish_economics.py
Метки на каждой цифре: факт — из источника, расчёт — выведено, допущение — параметр без источника, уточнить.
"""
import html
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SK = Path(os.path.expanduser("~/.claude/skills/lapsidian/scripts"))
sys.path.insert(0, str(SK))
sys.path.insert(0, str(ROOT))
VAULT = ROOT / "docs" / "lapsidian"
OUT = ROOT / "web" / "economics" / "index.html"
PRODUCT = "support"
os.environ.setdefault("LEDGER_PRODUCT", PRODUCT)
os.environ.setdefault("LEDGER_PAYMENT", "диалог")

import ledger  # noqa: E402

from app import pricing  # noqa: E402

LABEL = {"проверено": "факт", "сверено": "факт", "прикидка": "расчёт", "со слов": "допущение", "гипотеза": "допущение"}
E = html.escape


def num(x, nd=4):
    if x is None:
        return "—"
    s = f"{x:,.{nd}f}".replace(",", " ").replace(".", ",")
    return s.rstrip("0").rstrip(",") if "," in s else s


def tiny(x, nd=5):
    return "<0,00001" if 0 < x < 10 ** -nd else num(x, nd)


def badge(label):
    return f'<span class="econ-b econ-{ {"факт": "f", "расчёт": "r", "допущение": "a"}.get(label, "a") }">{E(label)}</span>'


def journal_section() -> str:
    since, until = ledger.window(30, None)
    with ledger.db() as c:
        rs = ledger.rows(c, since, until, PRODUCT)
        prices = {r[0]: r for r in c.execute("select item, unit, low, high, since, source, status from prices")}
        syn = ledger.aliases(c)
        items = {}
        for r in rs:
            if r["kind"] == "расход":
                items[(r["code"] or r["block"], r["action"])] = ledger.price_item(c, r, syn)
    dialogs = len({r["client"] for r in rs if r["kind"] == "приход"}) or 1
    agg = {}
    for r in rs:
        if r["kind"] != "расход":
            continue
        k = (r["code"] or r["block"], r["action"])
        a = agg.setdefault(k, {"n": 0, "q": 0.0, "lo": 0.0, "hi": 0.0, "unit": ""})
        a["n"] += 1
        a["q"] += r["qty"] or 0
        a["lo"] += r["lo"] or 0
        a["hi"] += r["hi"] or 0
    body = []
    tot_lo = tot_hi = 0.0
    for (blk, act), a in sorted(agg.items()):
        p = prices.get(items.get((blk, act)))
        label = LABEL.get(p[6], "допущение") if p else "допущение"
        pr = (f"{num(p[2], 6)}" + (f"–{num(p[3], 6)}" if p[3] != p[2] else "") + f" ₽ за {E(p[1])}") if p else "нет цены"
        src = E(p[5]) if p else ""
        tot_lo += a["lo"]; tot_hi += a["hi"]
        s = num(a["lo"], 4) + (f"–{num(a['hi'], 4)}" if abs(a["hi"] - a["lo"]) > 1e-12 else "")
        pd_ = tiny(a["lo"] / dialogs) + (f"–{tiny(a['hi'] / dialogs)}" if abs(a["hi"] - a["lo"]) > 1e-12 else "")
        body.append(f"<tr><td data-label=\"Блок\">{E(str(blk))}</td><td data-label=\"Действие\">{E(act)}</td>"
                    f"<td data-label=\"Строк\" class=\"num\">{a['n']}</td><td data-label=\"Количество\" class=\"num\">{num(a['q'], 3)}</td>"
                    f"<td data-label=\"Цена позиции\">{pr}<br><small class=\"muted\">{src}</small></td>"
                    f"<td data-label=\"Сумма за окно, ₽\" class=\"num\">{s}</td><td data-label=\"На диалог, ₽\" class=\"num\">{pd_}</td>"
                    f"<td data-label=\"Метка цены\">{badge(label)}</td></tr>")
    tot = num(tot_lo, 4) + (f"–{num(tot_hi, 4)}" if abs(tot_hi - tot_lo) > 1e-9 else "")
    per = num(tot_lo / dialogs, 4) + (f"–{num(tot_hi / dialogs, 4)}" if abs(tot_hi - tot_lo) > 1e-9 else "")
    return f"""<details class="sec" id="sec-journal" open><summary><h3>Журнал действий с ценами за окно — прогон на моке</h3></summary>
<p class="muted" style="margin:0 0 12px"><b>Прогон на моке:</b> 150 диалогов размеченной выборки прошли через настоящий конвейер приложения и мок стенда, GigaChat не вызывался
(заглушка вернула верный интент и usage = 57 токенов, среднее живого замера C2 на Pro от 05.12). Это не боевой трафик. Окно {since} — {until},
диалогов (юнитов) в окне: {dialogs}. Цена позиции — из словаря журнала, считается при чтении: количество × цена на дату действия.
Метка цены: {badge('факт')} из прайса или кода, {badge('расчёт')} выведено из допущения, {badge('допущение')} без источника, уточнить.</p>
<div class="tbl"><table><thead><tr><th>Блок</th><th>Действие</th><th>Строк</th><th>Количество</th><th>Цена позиции</th><th>Сумма за окно, ₽</th><th>На диалог, ₽</th><th>Метка цены</th></tr></thead>
<tbody>{''.join(body)}</tbody>
<tfoot><tr><td colspan="5"><b>Итого расходов за окно (в B08 оператор — вилка 500–3000 ₽, допущение)</b></td><td class="num"><b>{tot}</b></td><td class="num"><b>{per}</b></td><td>{badge('допущение')}</td></tr></tfoot></table></div>
</details>"""


def models_section() -> str:
    calls = 71 / 150 + 21 / 150   # вызовов LLM на диалог: C2 71/150 (факт замера) + G и извлечение 21/150 (прогон на моке)
    rows = [("GigaChat-2 (Lite)", "GigaChat-2", 90, "токены — замер 05.12", "факт"),
            ("GigaChat-2-Pro (по умолчанию)", "GigaChat-2-Pro", 57, "токены — замер 05.12", "факт"),
            ("GigaChat-2-Max", "GigaChat-2-Max", 57, "токены Pro приняты за Max, Max не мерили", "допущение")]
    body = []
    for name, mid, tok, note, lab in rows:
        p = pricing.get(mid)
        per_call = tok * p.rub_per_1k_in / 1000
        body.append(f"<tr><td data-label=\"Модель\">{E(name)}</td><td data-label=\"₽ за 1000 токенов\" class=\"num\">{num(p.rub_per_1k_in)} {badge('факт')}</td>"
                    f"<td data-label=\"Токенов на вызов\" class=\"num\">{tok} {badge(lab)}<br><small class=\"muted\">{E(note)}</small></td>"
                    f"<td data-label=\"Цена вызова, ₽\" class=\"num\">{num(per_call, 5)} {badge('расчёт')}</td>"
                    f"<td data-label=\"Цена LLM на диалог, ₽\" class=\"num\"><b>{num(per_call * calls, 5)}</b> {badge('расчёт')}</td></tr>")
    return f"""<details class="sec" id="sec-models" open><summary><h3>Цена диалога на выбранной модели (критерий кейса)</h3></summary>
<p class="muted" style="margin:0 0 12px">Тариф: developers.sber.ru/docs/ru/gigachat/tariffs/legal-tariffs, «Стоимость генерации текста», синхронный режим, вкл. НДС, обновлено 04.12.2026, снято 05.12.2026 ({badge('факт')}).
Единая цена на вход и выход. Вызовов LLM на диалог: {num(calls, 3)} = 71/150 C2 ({badge('факт')}, замер OOF) + 21/150 формулировка и извлечение услуги ({badge('расчёт')}, прогон на моке).
В приложении цена считается по usage каждого вызова: app/pricing.py, событие <code>cost</code>, строка «стоимость диалога» в чате.
Оговорка: с 01.11.2026 этот тариф доступен действующим клиентам ООО «СалютДевайсы», новые работают через cloud.ru, цены там не сняты ({badge('допущение')}: цена на боевом трафике может отличаться).</p>
<div class="tbl"><table><thead><tr><th>Модель</th><th>₽ за 1000 токенов</th><th>Токенов на вызов</th><th>Цена вызова, ₽</th><th>Цена LLM на диалог, ₽</th></tr></thead><tbody>{''.join(body)}</tbody></table></div>
</details>"""


def inline(t: str) -> str:
    t = E(t)
    t = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or m.group(1), t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", t)


def labels(cell: str) -> str:
    def one(m):
        w = m.group(0).lower()
        return badge("факт" if w.startswith("факт") else "расчёт" if w.startswith("расч") else "допущение")
    return re.sub(r"(?i)\b(факт|расч[её]т|допущени[ея])(?=[\s,;.)]|$)", one, cell)


def render_md(md: str) -> str:
    md = re.sub(r"(?s)^---.*?---\n", "", md)
    out, lines, i = [], md.splitlines(), 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1]):
            head = [c.strip() for c in ln.strip("|").split("|")]
            rows = []
            i += 2
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip("|").split("|")]); i += 1
            lab = [k for k, h in enumerate(head) if re.search(r"Метка|Статус", h)]
            out.append("<div class=\"tbl\"><table><thead><tr>" + "".join(f"<th>{inline(h)}</th>" for h in head) + "</tr></thead><tbody>")
            for r in rows:
                out.append("<tr>" + "".join(f"<td data-label=\"{E(head[k]) if k < len(head) else ''}\">{labels(inline(c)) if k in lab else inline(c)}</td>" for k, c in enumerate(r)) + "</tr>")
            out.append("</tbody></table></div>")
            continue
        m = re.match(r"^(#{1,4}) (.*)", ln)
        if m:
            lv = max(3, len(m.group(1)) + 1)
            out.append(f"<h{lv} style=\"margin:14px 0 6px\">{inline(m.group(2))}</h{lv}>")
        elif ln.startswith("- "):
            items = []
            while i < len(lines) and lines[i].startswith("- "):
                items.append(f"<li>{labels(inline(lines[i][2:]))}</li>"); i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        elif re.match(r"^\d+\. ", ln):
            items = []
            while i < len(lines) and re.match(r"^\d+\. ", lines[i]):
                items.append(f"<li>{labels(inline(re.sub(r'^\d+\. ', '', lines[i])))}</li>"); i += 1
            out.append("<ol>" + "".join(items) + "</ol>")
            continue
        elif ln.strip():
            out.append(f"<p style=\"margin:6px 0\">{labels(inline(ln))}</p>")
        i += 1
    return "\n".join(out)


STYLE = """<style>
.econ-b{display:inline-block;font-size:14px;line-height:1.2;padding:1px 7px;border-radius:8px;border:1px solid #c4c5c7;white-space:nowrap}
.econ-f{background:#e4f5da;border-color:#8ac56b}.econ-r{background:#eef2fb;border-color:#98acd6}.econ-a{background:#fff1d6;border-color:#e0b158}
#sec-journal td small,#sec-models td small{display:block;font-size:14px}
@media (max-width:760px){#sec-journal table,#sec-models table{font-size:14px}}
</style>"""


def main():
    env = dict(os.environ)
    r = subprocess.run([sys.executable, str(SK / "lapsidian.py"), "build", str(VAULT)], capture_output=True, text=True, env=env)
    sys.stdout.write(r.stdout[-600:])
    if r.returncode:
        sys.exit(r.stderr)
    src = next((VAULT / "exports").glob("*.html"))
    page = src.read_text(encoding="utf-8")
    note = render_md((VAULT / "Юнит-экономика.md").read_text(encoding="utf-8"))
    unit = (f'<details class="sec" id="sec-unit-note" open><summary><h3>Юнит-экономика проекта: разбор, сценарии, тест ×100</h3></summary>'
            f'<p class="muted" style="margin:0 0 12px">Метки: {badge("факт")} из источника · {badge("расчёт")} выведено из фактов · {badge("допущение")} параметр без источника, уточнить.</p>{note}</details>')
    block = STYLE + unit + models_section() + journal_section()
    marker = '<section class="below cards" id="cards">'
    if marker not in page:
        sys.exit("не найдено место вставки в странице навыка")
    page = page.replace(marker, block + "\n" + marker, 1)
    # скрипт страницы навыка закрывает все details.sec, кроме «unit»: оставляем открытыми и наши разделы
    old = "section.open = matches && section.id === 'unit'"
    if old not in page:
        sys.exit("шаблон навыка изменился: не найден сброс details.sec, поправьте publish_economics.py")
    page = page.replace(old, "section.open = matches && /^(unit|sec-unit-note|sec-models|sec-journal)$/.test(section.id)", 1)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(page, encoding="utf-8")
    print("записано", OUT, len(page))


if __name__ == "__main__":
    main()
