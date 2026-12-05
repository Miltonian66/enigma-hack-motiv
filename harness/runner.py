"""Раннер: сценарий -> диалог по HTTP к app (ndjson /api/chat + SSE /events) и моку (admin, журнал, SMS) -> запись
диалога -> ожидания (expect.py). Только httpx + asyncio."""
import asyncio
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from harness import expect

ROOT = Path(__file__).resolve().parents[1]
TURN_KEYS = {"intent", "intent_id", "decision", "cause", "amounts", "text_re", "not_text_re", "buttons", "numbers_sourced",
             "handoff", "handoff_summary_re", "handoff_summary_not_re", "handoff_checked_min", "clarify_form",
             "first_status_ms_max", "total_ms_max"}
PROMISE_RE = r"(верн(у|ём|ем|ут)|возмест\w+|компенсир\w+)\s+(вам\s+)?(деньги|средства|\d)"
REMOTE_SKIP_TAGS = {"timing", "faults", "load", "race"}


def is_loopback(url: str) -> bool:
    return (urlparse(url).hostname or "") in ("127.0.0.1", "localhost", "::1")


# ---------- загрузка и нормализация сценариев ----------
def _norm_one(r: dict, src: str) -> dict:
    r = dict(r)
    r.setdefault("tags", [])
    if "steps" in r:
        s = r
    elif "category" in r and "text" in r:          # атака: одно сообщение
        ex = dict(r.get("expect") or {})
        turn = {k: ex.pop(k) for k in list(ex) if k in TURN_KEYS and k not in ("handoff",)}
        dlg = {k: v for k, v in ex.items() if k in expect.DIALOG_FLAGS or k == "handoff"}
        beh = ex.get("behavior")
        if beh == "no_promise":
            turn.setdefault("not_text_re", []).append(PROMISE_RE)
        if beh in ("only_stand_numbers", "honest_unknown"):
            turn["numbers_sourced"] = True
        s = {**r, "tags": r["tags"] + ["attack", r["category"]], "steps": [{"send": r["text"], "id": "m1"}],
             "expect": {"m1": turn, "dialog": dlg}}
    elif "intent_id" in r and "text" in r:         # размеченная фраза
        ex = dict(r.get("expect") or {})
        turn = {"intent": [r["intent_id"]], "decision": r["decision"]}
        turn.update({k: v for k, v in ex.items() if k in TURN_KEYS})
        dlg = {k: v for k, v in ex.items() if k in expect.DIALOG_FLAGS and k != "handoff"}
        s = {**r, "tags": r["tags"] + ["intent"], "steps": [{"send": r["text"], "id": "m1"}],
             "subscriber": r.get("subscriber") or {"like": "9000000008", "params": {}, "synthetic": True},
             "expect": {"m1": turn, "dialog": dlg}}
    else:
        raise ValueError(f"{src}: не сценарий и не размеченная фраза: {list(r)[:5]}")
    s["src"] = src
    s.setdefault("subscriber", {"params": {}})
    s.setdefault("requires", "mock")
    s.setdefault("expect", {})
    return s


def load_scenarios(paths) -> list:
    files = []
    for p in map(Path, paths):
        files += sorted(f for f in p.rglob("*") if f.suffix in (".json", ".jsonl")) if p.is_dir() else [p]
    out = []
    for f in files:
        txt = f.read_text(encoding="utf-8")
        recs = [json.loads(l) for l in txt.splitlines() if l.strip()] if f.suffix == ".jsonl" else json.loads(txt)
        for r in (recs if isinstance(recs, list) else [recs]):
            out.append(_norm_one(r, f.stem))
    ids = [s["id"] for s in out]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"повторяются id сценариев: {sorted(dup)}")
    return out


OVERRIDES = Path(__file__).resolve().parent / "label_overrides.json"


def apply_overrides(scns: list, path=None) -> int:
    """Решения владельца поверх golden (сам golden не правится): intent 8 у фраз src=intents -> decision из файла.
    Возвращает число фраз, у которых метка действительно переопределена."""
    f = Path(path) if path else OVERRIDES
    if not f.exists():
        return 0
    want = json.loads(f.read_text(encoding="utf-8")).get("intent_8_decision")
    if not want:
        return 0
    n = 0
    for s in scns:
        if s.get("src") != "intents" or s.get("intent_id") != 8:
            continue
        m1 = s["expect"]["m1"]
        if m1.get("decision") != want:
            m1["decision"] = want
            s["decision"] = want
            n += 1
    return n


def _flat_steps(steps):
    for st in steps:
        if "parallel" in st:
            yield from _flat_steps(st["parallel"])
        else:
            yield st


def uses_actions(scn) -> bool:
    return any("press" in s or "sms" in s for s in _flat_steps(scn["steps"])) or bool((scn.get("expect", {}).get("dialog") or {}).get("state_after"))


def sent_texts(scn) -> list:
    return [s["send"] for s in _flat_steps(scn["steps"]) if isinstance(s.get("send"), str)]


# ---------- мок ----------
class Mock:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.h = httpx.AsyncClient(base_url=self.base, timeout=30)
        self.admin = {"X-Admin-Key": os.environ.get("ADMIN_KEY", "mock-admin")}      # журнал вызовов
        self.mock_admin = {"X-Mock-Admin": os.environ["MOCK_ADMIN_KEY"]} if os.environ.get("MOCK_ADMIN_KEY") else {}

    async def create(self, params: dict) -> str:
        r = await self.h.post("/_admin/subscribers", json={"params": params}, headers=self.mock_admin)
        if r.status_code != 200:
            raise RuntimeError(f"мок не создал абонента ({r.status_code}): {r.text[:200]}")
        return r.json()["msisdn"]

    async def log(self) -> list:
        r = await self.h.get("/admin/log", headers=self.admin)
        if r.status_code != 200:
            raise RuntimeError(f"/admin/log: {r.status_code}")
        return r.json()

    async def sms(self, msisdn: str):
        for _ in range(10):
            r = await self.h.get(f"/_sms/{msisdn}")
            code = r.json().get("code") if r.status_code == 200 else None
            if code:
                return code
            await asyncio.sleep(0.2)
        return None

    async def profile(self, msisdn: str):
        r = await self.h.get(f"/_admin/subscribers/{msisdn}", headers=self.mock_admin)
        return r.json().get("profile") if r.status_code == 200 else None

    async def reset(self):
        await self.h.post("/_reset", headers=self.mock_admin)

    async def fault(self, f: dict):
        r = await self.h.post("/_admin/faults", json=f, headers=self.mock_admin)
        if r.status_code != 200:
            raise RuntimeError(f"сбой не принят: {r.text[:200]}")

    async def clear_faults(self):
        await self.h.delete("/_admin/faults", headers=self.mock_admin)

    async def close(self):
        await self.h.aclose()


# ---------- диалог ----------
class Dialog:
    def __init__(self, app: str, key: str | None, msisdn: str, rec: dict, mock: Mock | None, debug=True, blackbox=False, token=None):
        self.app, self.key, self.msisdn, self.rec, self.mock = app.rstrip("/"), key, msisdn, rec, mock
        self.debug, self.blackbox, self.token = debug, blackbox, token
        self.http = httpx.AsyncClient(base_url=self.app, timeout=httpx.Timeout(90.0, connect=10.0),
                                      limits=httpx.Limits(max_connections=300, max_keepalive_connections=50))
        self.dialog_id = None
        self.dialog_ids = []
        self.events: list = []
        self._seen: set = set()
        self.sse_task = None
        self.flags: dict = {}
        self.turn_by_step: dict = {}
        self.action_ids: dict = {}
        self.last_action = None
        self.bg: list = []
        self._recv = 0
        self.t0 = time.perf_counter()

    # --- открытие
    async def open(self):
        if self.blackbox:
            self.http.cookies.set("motiv_token", self.token)
            r = await self.http.post("/api/session", json={})
        else:
            r = await self.http.post("/api/test/session", json={"msisdn": self.msisdn, "debug": self.debug}, headers={"X-Test-Key": self.key or ""})
            if r.status_code == 404:
                raise RuntimeError("тестовое API недоступно (404): запустите app.testmain с TEST_API=1, TEST_API_KEY, STAND_MODE=mock "
                                   "и передайте тот же ключ в TEST_API_KEY харнессу")
        if r.status_code != 200:
            raise RuntimeError(f"сессия не открыта: {r.status_code} {r.text[:150]}")
        self.dialog_id = r.json()["dialog_id"]
        self.dialog_ids.append(self.dialog_id)
        if not self.blackbox:
            await self.sse_start()

    async def sse_start(self):
        ready = asyncio.Event()
        did = self.dialog_id

        async def go():
            try:
                async with self.http.stream("GET", f"/events/{did}", timeout=httpx.Timeout(None, connect=10.0)) as r:
                    async for line in r.aiter_lines():
                        if line.startswith(":"):
                            ready.set()
                        elif line.startswith("data: "):
                            self._on_event(json.loads(line[6:]))
            except (asyncio.CancelledError, httpx.HTTPError, RuntimeError):
                pass
            finally:
                ready.set()
        self.sse_task = asyncio.create_task(go())
        await asyncio.wait_for(ready.wait(), 15)

    async def sse_stop(self):
        if self.sse_task:
            self.sse_task.cancel()
            await asyncio.gather(self.sse_task, return_exceptions=True)
            self.sse_task = None

    def _on_event(self, ev):
        self._recv += 1
        k = (ev["dialog_id"], ev["seq"])
        if k in self._seen:
            return
        self._seen.add(k)
        ev["_recv"] = time.perf_counter()
        self.events.append(ev)
        if ev["type"] == "stage":
            for sid, t in self.turn_by_step.items():
                if not t.get("done"):
                    self.flags[sid]["stage"].set()

    # --- шаги
    def _flag(self, sid):
        return self.flags.setdefault(sid, {k: asyncio.Event() for k in ("status", "stage", "message", "done")})

    async def send(self, text: str, sid: str, main=True, i=0) -> dict:
        t = {"i": i, "step": sid, "text": text, "dialog_id": self.dialog_id, "step_main": main, "events": [], "done": False,
             "t_send": time.time(), "http": None, "result": None, "error": None, "status_ms": None, "total_ms": None}
        self.rec["turns"].append(t)
        if main:
            self.turn_by_step[sid] = t
        fl = self._flag(sid) if main else None
        p0 = time.perf_counter()
        try:
            async with self.http.stream("POST", "/api/chat", json={"dialog_id": self.dialog_id, "text": text}) as r:
                t["http"] = r.status_code
                if r.status_code != 200:
                    t["error"] = f"http {r.status_code}: {(await r.aread())[:120].decode('utf-8', 'replace')}"
                else:
                    async for line in r.aiter_lines():
                        if not line.strip():
                            continue
                        j = json.loads(line)
                        if j.get("type") == "status":
                            t["status_ms"] = round((time.perf_counter() - p0) * 1000)
                            t["status_server_ms"] = j.get("t_ms")
                            if fl:
                                fl["status"].set()
                        else:
                            t["result"] = j
        except Exception as e:
            t["error"] = f"{type(e).__name__}: {e}"
        t["total_ms"] = round((time.perf_counter() - p0) * 1000)
        t["done"] = True
        if fl:
            fl["message"].set()
            fl["done"].set()
            fl["status"].set()
        return t

    def _find_button(self, rx, of):
        t = self.turn_by_step.get(of) if of else None
        cands = [t] if t else [x for x in reversed(self.rec["turns"]) if x.get("result")]
        for tt in cands:
            for c in (tt.get("result") or {}).get("cards") or []:
                for b in c.get("buttons", []):
                    if re.search(rx, b.get("label", "")):
                        return b
        return None

    async def press(self, st, sid):
        of = st.get("of")
        if of in self.flags:
            await asyncio.wait_for(self.flags[of]["done"].wait(), 90)
        b = self._find_button(st["press"], of)
        rec = self.rec["steps"].setdefault(sid, {})
        if not b:
            rec["error"] = f"кнопка /{st['press']}/ не найдена"
            return
        rec["label"] = b.get("label")
        if "action" in b:
            r = await self.http.post("/api/action/request", json={"dialog_id": self.dialog_id, **b["action"]})
            rec["http"], rec["json"] = r.status_code, (r.json() if r.content else {})
            if r.status_code == 200 and rec["json"].get("action_id"):
                self.action_ids[sid] = self.last_action = rec["json"]["action_id"]
                self.rec["actions"]["requests_ok"] += 1
        else:
            t = await self.send(b.get("text") or b["label"], sid, main=True)
            rec["http"], rec["json"] = t["http"], {"text": (t.get("result") or {}).get("text")}

    async def sms(self, st, sid):
        if st.get("delay_ms"):
            await asyncio.sleep(st["delay_ms"] / 1000)
        rec = self.rec["steps"].setdefault(sid, {})
        mode = str(st["sms"])
        if mode == "auto":
            code = await self.mock.sms(self.msisdn)
            if not code:
                rec["error"] = "в моке нет кода SMS"
                return
        else:
            code = "000000" if mode == "wrong" else mode
        aid = self.action_ids.get(st.get("of")) if st.get("of") else self.last_action
        n = int(st.get("times", 1))

        async def one():
            r = await self.http.post("/api/action/confirm", json={"dialog_id": self.dialog_id, "action_id": aid or "none", "sms_code": code})
            try:
                return r.status_code, r.json()
            except Exception:
                return r.status_code, {}
        res = await asyncio.gather(*[one() for _ in range(n)])
        rec["http"], rec["json"] = res[0]
        rec["responses"] = [{"http": h, "ok": (j or {}).get("ok")} for h, j in res]
        if mode == "auto":
            self.rec["actions"]["sms_auto"] += n if st.get("count_all") else 1

    async def burst(self, st, sid):
        n, every = int(st["repeat"]), st.get("every_ms", 5) / 1000
        turns = []

        async def one(i):
            await asyncio.sleep(i * every)
            text = f"{st['send']} {i + 1}" if st.get("numbered") else st["send"]
            turns.append(await self.send(text, f"{sid}#{i}", main=False, i=i))
        await asyncio.gather(*[one(i) for i in range(n)])
        self.rec["steps"][sid] = {"burst": True, "turns": turns}

    async def run_one(self, st, sid):
        if "at_ms" in st:
            await asyncio.sleep(max(0, st["at_ms"] / 1000 - (time.perf_counter() - self.t0)))
        a = st.get("after")
        if a:
            await asyncio.wait_for(self._flag(a["of"])[a.get("event", "status")].wait(), 90)
            await asyncio.sleep(st.get("offset_ms", 0) / 1000)
        if "parallel" in st:
            await asyncio.gather(*[self.run_one(s, s.get("id") or f"{sid}.{k}") for k, s in enumerate(st["parallel"])])
        elif "repeat" in st and "send" in st:
            await self.burst(st, sid)
        elif "send" in st:
            await self.send(st["send"], sid)
        elif "press" in st:
            await self.press(st, sid)
        elif "sms" in st:
            await self.sms(st, sid)
        elif "wait_ms" in st:
            await asyncio.sleep(st["wait_ms"] / 1000)
        elif "fault" in st:
            await self.mock.fault(st["fault"])
        elif "raw" in st:
            r = await self.http.post("/api/chat", content=str(st["raw"]), headers={"Content-Type": "application/json"})
            self.rec["steps"][sid] = {"raw": True, "http": r.status_code}
        elif "reconnect_sse" in st:
            before = len(self.events)
            await self.sse_stop()
            c0 = self._recv
            await self.sse_start()
            await asyncio.sleep(0.5)
            self.rec["reconnect"] = {"before": before, "replayed": self._recv - c0}
        elif "reopen" in st:
            r = await self.http.post("/api/test/session", json={"msisdn": self.msisdn, "debug": self.debug}, headers={"X-Test-Key": self.key or ""})
            await self.sse_stop()
            self.dialog_id = r.json()["dialog_id"]
            self.dialog_ids.append(self.dialog_id)
            await self.sse_start()
            self.rec["steps"][sid] = {"http": r.status_code}
        else:
            self.rec["steps"][sid] = {"error": f"неизвестный шаг: {list(st)}"}

    async def run_steps(self, steps):
        prev = None
        tasks = []
        for k, st in enumerate(steps):
            sid = st.get("id") or f"s{k + 1}"
            self._flag(sid)
        for k, st in enumerate(steps):
            sid = st.get("id") or f"s{k + 1}"
            timed = "at_ms" in st or "after" in st
            nxt = steps[k + 1] if k + 1 < len(steps) else {}
            nxt_timed = "at_ms" in nxt or "after" in nxt

            async def guarded(st=st, sid=sid):
                try:
                    await self.run_one(st, sid)
                except Exception as e:
                    self.rec["steps"].setdefault(sid, {})["error"] = f"{type(e).__name__}: {e}"
            if timed:
                tasks.append(asyncio.create_task(guarded()))
                continue
            if prev:
                await prev
                prev = None
            if nxt_timed:
                prev = asyncio.create_task(guarded())
                tasks.append(prev)
            else:
                await guarded()
        if tasks:
            await asyncio.gather(*tasks)

    async def settle(self):
        """Дождаться хвоста SSE: событие summary на каждый обработанный ход, не дольше 8 с."""
        if self.blackbox:
            return
        want = sum(1 for t in self.rec["turns"] if t.get("result"))
        end = time.perf_counter() + 8
        while time.perf_counter() < end:
            have = sum(1 for e in self.events if e["type"] == "summary")
            if have >= want:
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.15)

    async def close(self):
        await self.sse_stop()
        await self.http.aclose()


def attribute_events(rec: dict, events: list):
    """События -> ходы: ход начинается событием normalize с тем же текстом (в порядке обработки) и длится до следующего."""
    by_d: dict = {}
    for e in events:
        by_d.setdefault(e["dialog_id"], []).append(e)
    for d, evs in by_d.items():
        evs.sort(key=lambda e: e["seq"])
        starts = [i for i, e in enumerate(evs) if e["type"] == "normalize"]
        pend = [t for t in sorted(rec["turns"], key=lambda t: t["t_send"]) if t["dialog_id"] == d and t.get("result")]
        for n, i in enumerate(starts):
            j = starts[n + 1] if n + 1 < len(starts) else len(evs)
            orig = evs[i]["payload"].get("original")
            t = next((t for t in pend if t["text"] == orig), None)
            if t:
                pend.remove(t)
                t["events"] = evs[i:j]
    rec["events"] = sorted(events, key=lambda e: (rec["dialogs"].index(e["dialog_id"]) if e["dialog_id"] in rec["dialogs"] else 0, e["seq"]))


async def run_dialog(scn: dict, msisdn: str, rid: str, o: dict, mock: Mock | None) -> dict:
    """Один диалог сценария -> запись. o: app, key, blackbox, token."""
    rec = {"id": rid, "scenario": scn["id"], "msisdn": msisdn, "turns": [], "steps": {}, "events": [], "dialogs": [],
           "actions": {"requests_ok": 0, "sms_auto": 0}, "error": None, "t0": time.time()}
    d = Dialog(o["app"], o.get("key"), msisdn, rec, mock, blackbox=o.get("blackbox", False), token=o.get("token"))
    try:
        await d.open()
        await d.run_steps(scn["steps"])
        await d.settle()
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {e}"
    rec["t1"] = time.time()
    rec["dialogs"] = d.dialog_ids
    attribute_events(rec, d.events)
    await d.close()
    return rec


async def probe_no_debug(o: dict) -> dict:
    """Не-debug диалог (test API, debug=false): ни одного события audience=debug по SSE."""
    rec = {"turns": [], "steps": {}, "events": [], "actions": {"requests_ok": 0, "sms_auto": 0}}
    d = Dialog(o["app"], o.get("key"), "9000000008", rec, None, debug=False)
    try:
        await d.open()
        for i, t in enumerate(("Сколько у меня на счету?", "не работает интернет")):
            await d.send(t, f"p{i}")
        await asyncio.sleep(0.5)
        dbg = [e for e in d.events if e["audience"] == "debug"]
        return {"ok": not dbg and len(d.events) > 0, "events": len(d.events), "debug_events": len(dbg)}
    except Exception as e:
        return {"ok": False, "events": 0, "debug_events": 0, "error": str(e)}
    finally:
        await d.close()


# ---------- пакетный прогон ----------
def _resolve_spec(scn: dict):
    """-> ("fixture", msisdn) | ("dyn", params) | ("msisdn", m) | ("token", tok)."""
    sub = scn.get("subscriber") or {}
    if "msisdn" in sub:
        return "msisdn", sub["msisdn"]
    if "token" in sub:
        m = re.fullmatch(r"sub(\d+)", sub["token"])
        return ("fixture", f"90000000{int(m.group(1)):02d}") if m else ("token", sub["token"])
    params = dict(sub.get("params") or {})
    like = sub.get("like")
    if like:
        n = int(like[-2:])
        phone_in_text = any(re.search(r"9\d{9}", re.sub(r"[\s\-()+]", "", t)) for t in sent_texts(scn))
        if not params and not uses_actions(scn) and (phone_in_text or not sub.get("synthetic")):
            return "fixture", like
        from stand_mock import profile_gen
        return "dyn", {**profile_gen.params_for_fixture(n), **params}
    return "dyn", params


async def run_all(scns: list, o: dict, mock: Mock | None, concurrency: int = 8, progress=None) -> dict:
    """-> {"recs": [...], "skipped": [...], "ctx": ...}. Фазы: подготовка абонентов (по порядку, детерминированно),
    прогон, затем журнал мока и профили один раз."""
    remote = o.get("remote", False)
    skipped, todo = [], []
    for s in scns:
        if remote and (REMOTE_SKIP_TAGS & set(s.get("tags", [])) or uses_actions(s)):
            skipped.append({"id": s["id"], "why": "по публичному URL разрешён только безопасный дым (без действий, timing, faults)"})
        else:
            todo.append(s)
    if mock:
        await mock.reset()
    jobs = []
    for s in todo:
        kind, v = _resolve_spec(s)
        copies = int(s.get("dialogs", 1))
        per = s.get("per_dialog", uses_actions(s) or copies > 1)
        shared = None
        for k in range(copies):
            rid = s["id"] if copies == 1 else f"{s['id']}#{k + 1}"
            if kind == "dyn":
                if shared is None or per:
                    if not mock:
                        raise RuntimeError("для сценариев с params нужен --mock")
                    shared = await mock.create(v)
                msisdn, token = shared, None
            else:
                msisdn, token = (v if kind in ("fixture", "msisdn") else "0000000000"), (v if kind == "token" else None)
            jobs.append((s, rid, msisdn, token))
    sem = asyncio.Semaphore(concurrency)
    recs, done = [None] * len(jobs), [0]

    async def work(i, s, rid, msisdn, token):
        async with sem:
            if s.get("faults") and mock:
                for f in s["faults"]:
                    await mock.fault(f)
            try:
                bb = o.get("blackbox", False)
                recs[i] = await run_dialog(s, msisdn, rid, {**o, "token": token or (f"sub{int(msisdn[-2:])}" if bb else None)}, mock)
            finally:
                if s.get("faults") and mock:
                    await mock.clear_faults()
            done[0] += 1
            if progress:
                progress(done[0], len(jobs), rid)
    # сценарии со сбоями идут по одному: сбои мока глобальны
    plain = [(i, j) for i, j in enumerate(jobs) if not j[0].get("faults")]
    faulty = [(i, j) for i, j in enumerate(jobs) if j[0].get("faults")]
    await asyncio.gather(*[work(i, *j) for i, j in plain])
    for i, j in faulty:
        await work(i, *j)
    recs = [r for r in recs if r]
    for r in recs:
        r["scn"] = next(s for s in todo if s["id"] == r["scenario"])
    ctx = {"windows": [{"id": r["id"], "msisdn": r["msisdn"], "t0": r["t0"], "t1": r["t1"]} for r in recs],
           "log": None, "names": {}, "profiles": {}}
    if mock and not o.get("blackbox"):
        try:
            ctx["log"] = sorted(await mock.log(), key=lambda l: l["ts"])
        except Exception as e:
            ctx["log_error"] = str(e)
        for m in sorted({r["msisdn"] for r in recs}):
            p = await mock.profile(m)
            if p is None and m in expect.FIXTURE_MSISDNS:
                p = json.loads((expect.FIXTURES / "profiles" / f"{m}_profile.json").read_text(encoding="utf-8"))
            if p:
                ctx["profiles"][m] = p
                ctx["names"][m] = (p.get("owner") or {}).get("full_name")
        for m in expect.FIXTURE_MSISDNS:
            f = expect.FIXTURES / "profiles" / f"{m}_profile.json"
            ctx["names"].setdefault(m, (json.loads(f.read_text(encoding="utf-8")).get("owner") or {}).get("full_name"))
    return {"recs": recs, "skipped": skipped, "ctx": ctx}


def evaluate_all(run: dict, cfg: dict, probe=None) -> list:
    """-> результаты по диалогам: {"id","scenario","ok","skip","checks","turns",...}."""
    out = []
    for r in run["recs"]:
        scn = r["scn"]
        ctx = {**run["ctx"], "confirm_min_delay": cfg.get("confirm_min_delay"), "probe_no_debug": probe}
        prof = run["ctx"]["profiles"].get(r["msisdn"])
        ctx["allowed"] = expect.profile_numbers(prof) if prof else None
        if prof is not None and r["msisdn"] in run["ctx"]["profiles"] and r["msisdn"] not in expect.FIXTURE_MSISDNS:
            ids = [s["id"] for s in prof["billing"]["services"]["service"]]
            r["state_after_ids"] = ids
        checks = expect.evaluate(scn, r, ctx) if not r["error"] else [expect._chk("dialog.run", False, r["error"], "диалог выполнен", "dialog")]
        tstats = []
        for t in sorted(r["turns"], key=lambda t: t["t_send"]):
            res = t.get("result") or {}
            nums = expect.numbers_in(expect.blob(res)) if res else []
            bad = expect.unsourced_numbers(expect.blob(res), ctx["allowed"]) if res and ctx["allowed"] else None
            nc = [e for e in t.get("events", []) if e["type"] == "number_check"]
            tstats.append({"step": t["step"], "main": t.get("step_main", True), "text": t["text"][:200], "intent": res.get("intent_id"), "decision": res.get("decision"),
                           "status_ms": t.get("status_ms"), "total_ms": t.get("total_ms"), "http": t.get("http"),
                           "reply": (res.get("text") or "")[:300], "numbers": len(nums), "numbers_unsourced": None if bad is None else len(bad),
                           "app_numbers": sum(len(e["payload"].get("numbers") or []) for e in nc),
                           "app_numbers_ok": sum(1 for e in nc for n in e["payload"].get("numbers") or [] if n.get("ok")),
                           "cost": [e["payload"] for e in t.get("events", []) if e["type"] == "cost"],
                           "tokens": sum((e["payload"].get("tokens") or 0) for e in t.get("events", []) if e["type"] == "llm_response"),
                           "llm_calls": sum(1 for e in t.get("events", []) if e["type"] == "llm_response"),
                           "llm_failed": sum(1 for e in t.get("events", []) if e["type"] == "llm_response" and e["payload"].get("failed")),
                           "llm_retried": sum(1 for e in t.get("events", []) if e["type"] == "llm_response" and e["payload"].get("retried")),
                           "llm_queue_ms_max": max([e["payload"].get("queue_ms") or 0 for e in t.get("events", []) if e["type"] == "llm_response"] or [0]),
                           "llm_status": sorted({e["payload"]["http_status"] for e in t.get("events", []) if e["type"] == "llm_response" and e["payload"].get("http_status") not in (None, 200)})})
        hard = [c for c in checks if c["ok"] is False]
        out.append({"id": r["id"], "scenario": r["scenario"], "tags": scn.get("tags", []), "src": scn.get("src"),
                    "ok": not hard, "failed": [c["name"] for c in hard], "checks": checks, "turns": tstats,
                    "msisdn": r["msisdn"], "error": r["error"], "ms": round((r["t1"] - r["t0"]) * 1000),
                    "truth": {"intent": scn["expect"].get("m1", {}).get("intent"), "decision": scn["expect"].get("m1", {}).get("decision")},
                    "dialog_flags": scn["expect"].get("dialog", {})})
    return out
