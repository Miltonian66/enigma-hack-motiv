"""python metrics/intents_f1.py [labeled.csv] — macro-F1 по 16 классам (пайплайн без LLM), decision-accuracy.
Размеченный csv: id,text,intent_id[,decision]. Внимание: на обучающих данных цифры завышены."""
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sklearn.metrics import f1_score, classification_report

from app.batch import run_one


def main(path):
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    y = [int(r["intent_id"]) for r in rows]
    p = [run_one(r["text"])[0] for r in rows]
    print(f"n={len(rows)} macro-F1={f1_score(y, p, average='macro', labels=list(range(16)), zero_division=0):.3f} "
          f"acc={sum(a == b for a, b in zip(y, p)) / len(y):.3f}")
    if "-v" in sys.argv:
        print(classification_report(y, p, zero_division=0))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "data/labeled.csv")
