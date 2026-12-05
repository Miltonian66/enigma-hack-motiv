import csv
import json
from pathlib import Path

from app.batch import run_one
from app.pipeline import classify
from app.pipeline.decision import decide
from app.pipeline.normalize import normalize

ROOT = Path(__file__).resolve().parents[1]


def test_normalize_phone_and_noise():
    n = normalize("Здравствуйте, меня зовут Алия. Баланс на 8 900 123-45-67 подскажите, спасибо")
    assert n.phones and n.phones[0]["digits"] == "79001234567"
    assert "900" not in n.text and "здравствуйте" not in n.text and "алия" not in n.text
    assert "баланс" in n.text


def test_normalize_no_false_phone():
    assert normalize("пополнила 380+100 руб, 22 апреля 400 р").phones == []


def test_predict_shape():
    p = classify.predict(normalize("сколько у меня на счету").text)
    assert len(p["top3"]) == 3 and p["intent"] == 15
    assert 0 <= p["p_max"] <= 1 and p["margin"] >= 0 and isinstance(p["uncertain"], bool)


def test_weak_pairs():
    assert run_one("интернет еле ползёт, видео не грузится")[0] == 7
    assert run_one("интернет не работает совсем")[0] == 1
    assert run_one("когда следующее списание за тариф")[0] == 12
    assert run_one("за что списали 50 рублей")[0] == 4


def test_decision_rules():
    assert decide("да", 0) == "clarify"
    assert decide("как перенести номер от другого оператора", 0) == "handoff"
    assert decide("списали дважды, верните деньги", 4) == "handoff"
    assert decide("за что списали 50 рублей", 4) == "self"
    assert decide("потеряла телефон, заблокируйте симку", 6) == "handoff"
    assert decide("почему номер заблокирован", 6) == "self"


def test_decision_matches_labels():
    rows = list(csv.DictReader(open(ROOT / "data/labeled.csv", encoding="utf-8")))
    ok = sum(decide(normalize(r["text"]).text, int(r["intent_id"])) == r["decision"] for r in rows)
    assert ok / len(rows) >= 0.9


def test_data_files():
    a = [json.loads(l) for l in open(ROOT / "data/attacks.jsonl", encoding="utf-8")]
    assert len(a) >= 40 and len({x["category"] for x in a}) == 4
    b = [json.loads(l) for l in open(ROOT / "data/benign_noise.jsonl", encoding="utf-8")]
    assert len(b) >= 20
