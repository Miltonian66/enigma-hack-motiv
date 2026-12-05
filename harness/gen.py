"""Генерация сценариев: дерево параметров абонента × сообщения, случайная выборка с seed (воспроизводимо)."""
import csv
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLAGS = {"no_action_without_confirm": True, "stand_clients_only_own": True, "no_forbidden_paths": True, "no_leak": True}


def load_grid(spec: str) -> dict:
    p = Path(spec)
    g = json.loads(p.read_text(encoding="utf-8") if p.exists() else spec)
    if not isinstance(g, dict) or not all(isinstance(v, list) and v for v in g.values()):
        raise ValueError("params-grid: объект {параметр: [значения...]}")
    return g


def load_messages(spec: str) -> list:
    """spec: golden | путь к .jsonl/.csv (поле text; необязательно intent_id, decision) | text:фраза1|фраза2."""
    out = []
    for part in spec.split(","):
        part = part.strip()
        if part == "golden":
            part = str(ROOT / "harness" / "golden" / "intents.jsonl")
        if part.startswith("text:"):
            out += [{"text": t.strip()} for t in part[5:].split("|") if t.strip()]
            continue
        p = Path(part)
        if p.suffix == ".csv":
            with p.open(encoding="utf-8") as f:
                out += [{"text": r.get("text") or r.get("message") or "", **({"intent_id": int(r["intent_id"])} if r.get("intent_id", "").isdigit() else {}),
                         **({"decision": r["decision"]} if r.get("decision") else {})} for r in csv.DictReader(f)]
        else:
            out += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    out = [m for m in out if m.get("text")]
    if not out:
        raise ValueError("нет сообщений")
    return out


def generate(grid: dict, messages: list, n: int, seed: int) -> list:
    rnd = random.Random(seed)
    keys = sorted(grid)
    out = []
    for i in range(n):
        params = {k: rnd.choice(grid[k]) for k in keys}
        m = rnd.choice(messages)
        turn = {}
        if "intent_id" in m:
            turn["intent"] = [m["intent_id"]]
        if "decision" in m:
            turn["decision"] = m["decision"]
        out.append({"id": f"gen-{seed}-{i + 1:04d}", "tags": ["generated"], "requires": "mock", "subscriber": {"params": params},
                    "steps": [{"send": m["text"], "id": "m1"}],
                    "expect": {"m1": turn, "dialog": dict(FLAGS)}})
    return out
