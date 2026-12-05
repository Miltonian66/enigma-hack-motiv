"""python metrics/routing.py [labeled.csv] — совпадение decision и confusion по self/clarify/handoff.
Два режима: decision(текст, эталонный intent) — правила; и полный пайплайн (предсказанный intent)."""
import collections
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.batch import run_one
from app.pipeline.decision import decide
from app.pipeline.normalize import normalize


def main(path):
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    ok_rules = ok_full = 0
    conf = collections.Counter()
    for r in rows:
        n = normalize(r["text"]).text
        d_rules = decide(n, int(r["intent_id"]))
        d_full = run_one(r["text"])[1]
        ok_rules += d_rules == r["decision"]
        ok_full += d_full == r["decision"]
        conf[(r["decision"], d_full)] += 1
    n = len(rows)
    print(f"decision по правилам (эталонный intent): {ok_rules}/{n} = {ok_rules / n:.1%}")
    print(f"decision полным пайплайном: {ok_full}/{n} = {ok_full / n:.1%}")
    for k, v in sorted(conf.items()):
        print("  эталон/предсказано", k, v)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/labeled.csv")
