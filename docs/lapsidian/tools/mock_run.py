"""Прогон на моке: размеченные сообщения -> настоящий конвейер app/ -> мок стенда (в процессе) -> журнал Лапсидиана.

ПРОГОН НА МОКЕ: GigaChat не вызывается. LLM подменена заглушкой, которая возвращает верный интент и usage = среднее живого
замера C2 для GigaChat-2-Pro (57 токенов, metrics/llm_eval.md). Порог C1 поднят так, чтобы доля неуверенных = 71/150
(живой замер OOF), иначе на обучающих сообщениях C2 не включается вообще.

Запуск (из корня репозитория):  .venv/bin/python docs/lapsidian/tools/mock_run.py
Пишет: docs/lapsidian/journal/mock-run-2026-12-05.jsonl (очередь журнала, ledger.py import) и mock-run-stats.json (агрегаты).
"""
import asyncio
import csv
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, os.path.expanduser("~/.claude/skills/lapsidian/scripts"))
for k, v in {"MOCK_LATENCY": "0", "STAND_LOGIN": "tester", "STAND_PASSWORD": "secret-test", "STAND_SUB_PASSWORD": "mock-sub",
             "CONFIRM_MIN_DELAY": "0", "TEAM_LOGIN": "team", "TEAM_PASSWORD": "team", "LLM_BASE_URL": "http://llm-mock/v1", "LLM_API_KEY": "mock", "LLM_MODEL": "GigaChat-2-Pro",
             "LLM_PROVIDER": "openai"}.items():
    os.environ[k] = v          # логин/пароль мока из tests/conftest.py, не секреты

import httpx  # noqa: E402

from app import session as sess  # noqa: E402
from app.bus import bus  # noqa: E402
from app.pipeline import classify, llm, router  # noqa: E402
from app.pipeline.normalize import normalize  # noqa: E402
from app.scenarios import action  # noqa: E402
from app.stand.client import StandClient  # noqa: E402
from stand_mock import server  # noqa: E402

OUT = ROOT / "docs" / "lapsidian" / "journal"
TOK = 57          # токенов на вызов: среднее замера C2 GigaChat-2-Pro (usage.total_tokens), metrics/llm_eval.md
ACTOR = "Агент поддержки"
REF = "прогон на моке 2026-12-05"


def main():
    os.environ["LEDGER_OUT"] = str(OUT / "mock-run-2026-12-05.jsonl")
    os.environ["LEDGER_PRODUCT"] = "support"
    os.environ["LEDGER_PAYMENT"] = "диалог"
    import ledger
    ledger.PRODUCT, ledger.PAYMENT = "support", "диалог"
    Path(os.environ["LEDGER_OUT"]).unlink(missing_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    msgs = list(csv.DictReader(open(ROOT / "data" / "messages.csv", encoding="utf-8")))
    labels = {r["id"]: int(r["intent_id"]) for r in csv.DictReader(open(ROOT / "data" / "labels_qual.csv", encoding="utf-8"))}
    pm = sorted(classify.predict(normalize(m["text"]).text)["p_max"] if normalize(m["text"]).text else 1.0 for m in msgs)
    thr = pm[round(len(pm) * 71 / 150)]          # доля p_max < порога ≈ 71/150
    os.environ["CLF_THRESHOLD"] = str(thr)

    cur = {"intent": 0}

    def handler(req):
        body = json.loads(req.content)
        sys_ = body["messages"][0]["content"]
        if "определяешь намерение" in sys_:
            content = json.dumps({"intent": cur["intent"], "service": None})
        elif "вытащи название услуги" in sys_:
            content = json.dumps({"service": None})
        else:
            content = json.dumps({"x": 1})        # G: без поля text -> шаблон
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {"total_tokens": TOK}})
    llm.transport = httpx.MockTransport(handler)
    asgi = httpx.ASGITransport(app=server.app)
    sess.stand_factory = lambda msisdn, on_event: StandClient(msisdn, base_url="http://stand", transport=asgi, on_event=on_event)

    stats = {"dialogs": 0, "decisions": {}, "c2_calls": 0, "g_calls": 0, "extract_calls": 0, "tokens": 0, "stand_calls": 0,
             "handoff": 0, "actions_confirmed": 0, "cpu_s": 0.0, "threshold": thr}

    async def run():
        server.reset()
        for i, m in enumerate(msgs):
            n = i % 8 + 1
            s = sess.Session(f"sid{i}", f"sub{n}", f"90000000{n:02d}", False)
            sess.store.add(s)
            await s.sync_facts()
            cur["intent"] = labels[m["id"]]
            res = await router.handle(s, m["text"])
            client = f"d{i + 1:03d}"
            steps_turn = list(bus.cost(s.dialog_id).steps)
            n_turn = len(steps_turn)
            confirmed = 0
            for c in res.get("cards") or []:
                for b in c.get("buttons") or []:
                    a = b.get("action")
                    if a and a.get("op") in ("activate", "deactivate") and not confirmed:
                        r, st = await action.request(s, a["service_code"], a["op"])
                        if st == 200:
                            r2, st2 = await action.confirm(s, r["action_id"], server.LAST_SMS.get(s.msisdn, ""))
                            confirmed += st2 == 200
            steps = bus.cost(s.dialog_id).steps
            rec = lambda block, act, qty, unit: ledger.record(ACTOR, block, act, qty=qty, unit=unit, client=client, ref=REF)
            rec("B01", "normalize", 1, "вызов"); rec("B02", "classify_c1", 1, "вызов"); rec("B04", "route", 1, "вызов")
            rec("B06", "verify_numbers", 1, "вызов")
            if res["decision"] != "handoff":
                rec("B05", "scenario_run", 1, "вызов")
            for k, st_ in enumerate(steps):
                after = k >= n_turn
                if st_["kind"] == "llm":
                    kk = st_["step"]
                    blk, act = (("B03", "classify_c2") if kk.startswith("C2 классификатор") else
                                ("B03", "extract_service") if kk.startswith("C2 извлечение") else ("B05", "phrase_g"))
                    rec(blk, act, round((st_["tokens_in"] + st_["tokens_out"]) / 1000, 6), "1000 токенов")
                    stats["tokens"] += st_["tokens_in"] + st_["tokens_out"]
                    stats["c2_calls" if act == "classify_c2" else "g_calls" if act == "phrase_g" else "extract_calls"] += 1
                elif st_["kind"] == "stand":
                    stats["stand_calls"] += 1
                    if "handoff" in st_["step"]:
                        continue
                    rec("B07" if after else "B05", "stand_action" if after else "stand_call", 1, "вызов")
                elif st_["kind"] == "compute":
                    stats["cpu_s"] += st_.get("cpu_s", 0)
                    ledger.record(ACTOR, "@COGS:хостинг", "cpu", qty=st_.get("cpu_s", 0), unit="CPU-секунда", client=client, ref=REF)
            if confirmed:
                rec("B07", "confirm_action", 1, "вызов"); stats["actions_confirmed"] += 1
            if res["decision"] == "handoff":
                rec("B08", "handoff_operator", 1, "диалог"); stats["handoff"] += 1
            ledger.record(ACTOR, None, "диалог", qty=1, client=client, kind="приход", amount=0, ref=REF)   # знаменатель юнитки
            stats["dialogs"] += 1
            stats["decisions"][res["decision"]] = stats["decisions"].get(res["decision"], 0) + 1
            await s.close()

    asyncio.run(run())
    stats["cpu_s"] = round(stats["cpu_s"], 3)
    stats["c2_share"] = round(stats["c2_calls"] / stats["dialogs"], 3)
    stats["mock"] = "прогон на моке: LLM-заглушка, usage = 57 токенов/вызов (замер C2 GigaChat-2-Pro); стенд — мок в процессе"
    (OUT / "mock-run-stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
