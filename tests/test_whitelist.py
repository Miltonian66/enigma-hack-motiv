"""Белые списки (05.12): полный список из всех фрагментов статьи, вопрос про Яндекс/сервис, без дублей и без оператора."""
import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import session as sess
from app.main import app
from app.scenarios import wlist
from app.stand import client as cl
from app.stand.client import StandClient
from stand_mock import server

ASGI = httpx.ASGITransport(app=server.app)
FIX = Path(__file__).resolve().parent.parent / "stand_mock/fixtures/kb/kb_search_белые_списки.json"
SOURCE = "список из базы знаний Мотива, статья «Белые списки»"


@pytest.fixture(autouse=True)
def inproc(monkeypatch):
    server.reset()
    cl.clear_auth_cache()
    for k in ("STAND_READONLY", "PROFILE_TTL", "STAND_URL", "DEFAULT_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("STAND_MODE", "mock")
    monkeypatch.setenv("SUBSCRIBER_TOKENS", "t1=9000000001,t4=9000000004")
    monkeypatch.setattr(sess, "stand_factory", lambda m, on, access_token=None: StandClient(
        m, base_url="http://stand", transport=ASGI, on_event=on, access_token=access_token))
    yield
    server.reset()


def open_chat(token="t1"):
    c = TestClient(app)
    c.__enter__()
    c.cookies.set("motiv_token", token)
    d = c.post("/api/session", json={}).json()["dialog_id"]
    return c, d


def chat(c, text):
    r = c.post("/api/chat", json={"text": text})
    assert r.status_code == 200, r.text
    return json.loads(r.text.strip().split("\n")[-1])


def stand_lines():
    d = json.loads(FIX.read_text(encoding="utf-8"))
    out = []
    for r in sorted(d["results"], key=lambda r: r["id"]):
        if r["article_id"] == 932 and r["section"] == "Белые списки":
            out += [ln.strip() for ln in r["text"].split("\n") if ln.strip()]
    return out


def names(card):
    return [n for g in card["list"]["groups"] for n in g["items"]]


def wl_card(fin):
    return next(c for c in fin["cards"] if c.get("list"))


def test_no_operator_banner_and_short_reply():
    c, d = open_chat()
    fin = chat(c, "не работает интернет")
    from app.bus import bus
    assert fin["decision"] == "self"
    assert not [e for e in bus.history(d) if e["type"] == "handoff"] and not server.HANDOFFS
    assert "срок снятия неизвестен" in fin["text"] and len(fin["text"]) < 200
    assert "LibreLiew" not in fin["text"]


def test_full_list_collapsed_in_card_with_all_fragments_and_source():
    c, _ = open_chat()
    fin = chat(c, "не работает интернет")
    card = wl_card(fin)
    lst = card["list"]
    assert lst["label"] == f"Открыть список ({lst['total']})" and lst["total"] == len(names(card))
    assert lst["source"] == SOURCE and SOURCE in card["note"]
    # фрагмент 153 (госсервисы, банки, транспорт) тоже собран, не только 155
    got = set(names(card))
    assert {"Госключ", "ВТБ", "Дневник.ру", "Уфанет", "Ruwiki", "Рувики"} <= got
    assert {g["title"] for g in lst["groups"]} >= {wlist.OTHER, "Еда", "Образование", "Банки", "Транспорт"}
    assert all(g["count"] == len(g["items"]) for g in lst["groups"])
    assert not card.get("title")
    assert SOURCE not in fin["text"]
    assert [b["label"] for b in card["buttons"]] == ["Проверить сайт"]    # url = None: ссылки не выдумываем
    assert not any(len(s) > 300 for s in [fin["text"]])


def test_exact_categories_no_wrong_gov():
    c, _ = open_chat()
    groups = {g["title"]: g["items"] for g in wl_card(chat(c, "не работает интернет"))["list"]["groups"]}
    gov = " ".join(groups[wlist.GOV])
    assert "Мосбиржа" not in gov and "Победа" not in gov and "Центральный банк" not in gov
    assert "Госключ" in groups[wlist.GOV] and "Мосбиржа" in groups[wlist.FIN] and "Победа" in groups["Транспорт"]
    assert "Медси" in groups[wlist.MED]
    assert sum(len(v) for v in groups.values()) == 71
    assert len(groups[wlist.OTHER]) <= 10


def test_no_duplicates_and_stand_names_untouched():
    c, _ = open_chat()
    got = names(wl_card(chat(c, "не работает интернет")))
    assert len(got) == len(set(got))
    assert "LibreLiew" in " ".join(got)     # опечатка стенда не «исправлена»
    raw = [ln.split("|", 1)[-1].strip() for ln in stand_lines()]
    assert sorted(got) == sorted(set(raw))


def test_duplicate_lines_across_fragments_removed():
    cats = wlist.parse(["Еда | Додо пицца\nБургерКинг\nМой Фитнес", "Еда | Додо пицца\nБургерКинг\nRostics"])
    assert cats[0][0] == "Еда" and cats[0][1].count("Додо пицца") == 1 and cats[0][1].count("БургерКинг") == 1


def test_yandex_not_in_stand_list():
    assert not any(re.search(r"яндекс|yandex", ln, re.I) for ln in stand_lines())
    c, d = open_chat()
    chat(c, "не работает интернет")
    for q in ("а где Яндекс?", "работает ли Яндекс", "проверь сайт yandex"):
        fin = chat(c, q)
        assert "в текущем списке нет" in fin["text"] and SOURCE not in fin["text"] and fin["decision"] == "self"
        assert "белые списки" not in fin["text"].lower() and wl_card(fin)["list"]["label"] == "Открыть список"
        assert not wl_card(fin)["buttons"] and not wl_card(fin).get("note") and not wl_card(fin).get("title")
        assert "Яндекс" in fin["text"] or "yandex" in fin["text"]
    from app.bus import bus
    assert not [e for e in bus.history(d) if e["type"] == "handoff"]


@pytest.mark.parametrize("q,expect", [("работает ли Дневник.ру", "Дневник.ру"), ("а где дневник ру?", "Дневник.ру"),
                                      ("проверь сайт vtb", "ВТБ"), ("ruwiki работает?", "Ruwiki"), ("есть ли Госключ в списке", "Госключ")])
def test_service_from_list_found_any_case_and_layout(q, expect):
    c, _ = open_chat()
    chat(c, "не работает интернет")
    fin = chat(c, q)
    assert fin["text"].startswith("Да, есть в списке") and f"«{expect}»" in fin["text"]
    assert "срок снятия неизвестен" not in fin["text"]


def test_button_check_site_flow_no_handoff():
    c, d = open_chat()
    chat(c, "не работает интернет")
    fin = chat(c, "Проверить сайт")
    assert fin["decision"] == "self" and "название" in fin["text"]
    fin = chat(c, "Яндекс")
    assert "в текущем списке нет" in fin["text"]
    chat(c, "Проверить сайт")
    fin = chat(c, "рувики")
    assert fin["text"].startswith("Да, есть в списке")
    from app.bus import bus
    assert not [e for e in bus.history(d) if e["type"] == "handoff"] and not server.HANDOFFS


def test_no_question_without_whitelist_context_is_not_hijacked():
    c, _ = open_chat("t4")          # абонент 04: белых списков нет
    fin = chat(c, "работает ли Яндекс")
    assert "Белые списки" not in json.dumps(fin["cards"], ensure_ascii=False)


def test_extract_name():
    assert wlist.extract_name("а где Яндекс?") == "Яндекс"
    assert wlist.extract_name("проверь сайт Яндекс") == "Яндекс"
    assert wlist.extract_name("работает ли интернет") is None
    assert wlist.extract_name("Сколько у меня на счету?") is None


def test_front_renders_list_in_sheet_with_textcontent():
    js = (Path(__file__).resolve().parent.parent / "web/app.js").read_text(encoding="utf-8")
    assert "role', 'dialog'" in js and "'Escape'" in js and "touchmove" in js and "innerHTML" not in js
