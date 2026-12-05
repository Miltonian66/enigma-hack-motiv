"""python -m harness run|eval|gen|diff  (см. README в harness/golden и --help)."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

from harness import gen, metrics, runner

ROOT = Path(__file__).resolve().parents[1]


def _err(*a):
    print(*a, file=sys.stderr, flush=True)


async def _execute(scns, a):
    """Общая часть run/eval: проверки URL, пинг тестового API, прогон, оценка. -> (results, skipped, snap, probe, cfg)."""
    remote = not (runner.is_loopback(a.app) and (not a.mock or runner.is_loopback(a.mock)))
    if remote and not a.allow_remote:
        _err(f"Отказ: {a.app} / {a.mock} не loopback. Прогон по не-loopback URL только с --allow-remote "
             "(дым без действий, до 3 диалогов одновременно).")
        sys.exit(2)
    key = os.environ.get("TEST_API_KEY", "")
    _err(f"TEST_API_KEY: {'задан' if key else 'не задан'}; app={a.app}; mock={a.mock or '-'}; remote={remote}")
    conc = min(a.concurrency, 3) if remote else a.concurrency
    ping = None
    async with httpx.AsyncClient(base_url=a.app, timeout=10) as c:
        try:
            r = await c.get("/api/test/ping", headers={"X-Test-Key": key})
        except httpx.HTTPError as e:
            _err(f"app недоступен: {type(e).__name__}")
            sys.exit(2)
        if r.status_code == 200:
            ping = r.json()
    if getattr(a, "blackbox", False):
        ping = None
    blackbox = ping is None
    if blackbox:
        if not remote and not getattr(a, "blackbox", False):
            _err("Тестовое API недоступно (404). Запустите: TEST_API=1 TEST_API_KEY=<16+ символов> STAND_MODE=mock "
                 "uvicorn app.testmain:app --host 127.0.0.1 --port 18902, и тот же TEST_API_KEY в окружении харнесса.")
            sys.exit(2)
        _err("Чёрный ящик: тестового API нет, проверяются только ответы /api/chat (intent, decision, текст, латентность).")
    mock = runner.Mock(a.mock) if a.mock and not blackbox else None
    if not blackbox and not mock:
        _err("нужен --mock URL локального мока")
        sys.exit(2)
    o = {"app": a.app, "key": key, "blackbox": blackbox, "remote": remote, "concurrency": conc, "mock": a.mock}
    pr = lambda i, n, rid: _err(f"  [{i}/{n}] {rid}") if (i % 20 == 0 or i == n) else None
    try:
        run = await runner.run_all(scns, o, mock, conc, pr)
        probe = None if blackbox else await runner.probe_no_debug(o)
    finally:
        if mock:
            await mock.close()
        if not blackbox:
            async with httpx.AsyncClient(base_url=a.app, timeout=20) as c:
                await c.post("/api/test/reset", headers={"X-Test-Key": key})
    cfg = {"confirm_min_delay": (ping or {}).get("confirm_min_delay")}
    results = runner.evaluate_all(run, cfg, probe)
    snap = metrics.snapshot(ping, o)
    snap["mode"] = "чёрный ящик" if blackbox else "локальный (test API + журнал мока)"
    return results, run["skipped"], snap, probe, cfg


def cmd_run(a):
    scns = runner.load_scenarios(a.paths)
    if a.only:
        scns = [s for s in scns if a.only in s["id"] or a.only in s.get("tags", [])]
    results, skipped, snap, probe, _ = asyncio.run(_execute(scns, a))
    M = metrics.compute(results, probe, skipped)
    text = metrics.render(M, snap, results, skipped, "run")
    out = Path(a.out) if a.out else metrics.new_dir()
    metrics.write_report(out, M, snap, results, skipped, text)
    print(text)
    print(f"Отчёт: {out}")
    return 0 if all(r["ok"] for r in results) else 1


def cmd_eval(a):
    target = Path(a.target)
    target = ROOT / "harness" / "golden" if a.target == "golden" else target
    scns = runner.load_scenarios([target])
    n_over = 0 if a.no_overrides else runner.apply_overrides(scns)
    results, skipped, snap, probe, _ = asyncio.run(_execute(scns, a))
    snap["overrides"] = n_over
    M = metrics.compute(results, probe, skipped)
    text = metrics.render(M, snap, results, skipped, f"eval {a.target}")
    out = Path(a.out) if a.out else metrics.new_dir()
    metrics.write_report(out, M, snap, results, skipped, text)
    print(text)
    print(f"Отчёт: {out}")
    if a.strict and any(m["pass"] is False for m in M.values()):
        return 1
    return 0


def cmd_gen(a):
    sc = gen.generate(gen.load_grid(a.params_grid), gen.load_messages(a.messages), a.n, a.seed)
    data = "\n".join(json.dumps(s, ensure_ascii=False) for s in sc) + "\n"
    if a.out:
        Path(a.out).write_text(data, encoding="utf-8")
        _err(f"{len(sc)} сценариев -> {a.out}")
    else:
        sys.stdout.write(data)
    return 0


def cmd_diff(a):
    same, text = metrics.diff(Path(a.a), Path(a.b))
    print(text)
    print("ИДЕНТИЧНО (качество)" if same else "РАСХОДИТСЯ")
    return 0 if same else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m harness")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(s):
        s.add_argument("--app", default="http://127.0.0.1:18902", help="URL app.testmain")
        s.add_argument("--mock", default="http://127.0.0.1:18901", help="URL локального мока")
        s.add_argument("--concurrency", type=int, default=8)
        s.add_argument("--allow-remote", action="store_true", help="разрешить не-loopback URL (только дым, до 3 диалогов)")
        s.add_argument("--blackbox", action="store_true", help="не использовать test API: сессия по токену subN через /api/session")
        s.add_argument("--out", help="каталог отчёта (по умолчанию harness/reports/<время>)")
    r = sub.add_parser("run", help="прогнать сценарии")
    r.add_argument("paths", nargs="+")
    r.add_argument("--only", help="подстрока id или тег")
    common(r)
    e = sub.add_parser("eval", help="таблица ориентиров кейса на наборе (golden)")
    e.add_argument("target", help="golden или путь к каталогу/файлам набора")
    e.add_argument("--no-overrides", action="store_true", help="считать строго по golden, без harness/label_overrides.json")
    e.add_argument("--strict", action="store_true", help="код выхода 1, если метрика ниже ориентира")
    common(e)
    g = sub.add_parser("gen", help="сгенерировать сценарии")
    g.add_argument("--params-grid", required=True, help='JSON {"balance":[...],...} или путь к файлу')
    g.add_argument("--messages", required=True, help="golden | файл .jsonl/.csv | text:фраза1|фраза2 (через запятую)")
    g.add_argument("-n", type=int, default=50)
    g.add_argument("--seed", type=int, default=1)
    g.add_argument("--out")
    d = sub.add_parser("diff", help="сравнить два report.json eval")
    d.add_argument("a")
    d.add_argument("b")
    a = p.parse_args(argv)
    sys.exit({"run": cmd_run, "eval": cmd_eval, "gen": cmd_gen, "diff": cmd_diff}[a.cmd](a))


if __name__ == "__main__":
    main()
