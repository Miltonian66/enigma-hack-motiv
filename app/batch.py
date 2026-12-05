"""python -m app.batch data/messages.csv > out.csv  ->  id,intent_id,decision (без LLM)."""
import csv
import sys

from app.pipeline import classify
from app.pipeline.decision import decide
from app.pipeline.normalize import normalize


def run_one(text: str) -> tuple:
    n = normalize(text)
    if not n.text:
        return 0, decide(n.text, 0)
    p = classify.predict(n.text)
    intent = p["intent"]
    return intent, decide(n.text, intent)


def main(path: str):
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow(["id", "intent_id", "decision"])
    for r in csv.DictReader(open(path, encoding="utf-8")):
        i, d = run_one(r["text"])
        w.writerow([r["id"], i, d])


if __name__ == "__main__":
    main(sys.argv[1])
