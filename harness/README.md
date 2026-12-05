# harness: стенд сценариев

Прогоняет диалоги по HTTP к app и локальному моку, проверяет ожидания по ответам, шине событий и журналу мока.
Golden (`harness/golden/`) заморожен, его не правим (формат — в `harness/golden/README.md`).

## Запуск локально (порт 18800 не трогать)
```
# 1. мок (воспроизводимые задержки)
MOCK_SEED=1 TEAM_LOGIN=team TEAM_PASSWORD=team STAND_SUB_PASSWORD=mock-sub \
  .venv/bin/python -m uvicorn stand_mock.server:app --host 127.0.0.1 --port 18901
# 2. app: ОТДЕЛЬНАЯ точка входа app.testmain (в Dockerfile/compose её нет); LLM выключен, если нет LLM_*/GIGACHAT_*
STAND_MODE=mock STAND_URL=http://127.0.0.1:18901 TEAM_LOGIN=team TEAM_PASSWORD=team STAND_SUB_PASSWORD=mock-sub \
  TEST_API=1 TEST_API_KEY=<16+ символов> CONFIRM_MIN_DELAY=2 \
  .venv/bin/python -m uvicorn app.testmain:app --host 127.0.0.1 --port 18902
# 3. харнесс (тот же ключ в окружении; печатается только «задан/нет»)
export TEST_API_KEY=<тот же ключ> MOCK_SEED=1
.venv/bin/python -m harness run harness/scenarios/smoke11.json harness/scenarios/races.json --app http://127.0.0.1:18902 --mock http://127.0.0.1:18901
.venv/bin/python -m harness eval golden            # таблица ориентиров кейса (без сводного балла)
.venv/bin/python -m harness diff A/report.json B/report.json   # два прогона: качество должно совпасть
.venv/bin/python -m harness gen --params-grid '{"balance":[-50,120,640],"gb_left":[0,22.8]}' --messages golden -n 50 --seed 1 > .tmp/gen.jsonl
```
Отчёт: `harness/reports/<время>/report.json` + `report.txt` (`--out` — свой каталог). Код выхода `run`: 1, если есть провал;
`eval --strict`: 1, если метрика ниже ориентира. Базовая линия: `harness/reports/baseline/`.

## Безопасность
- Тестовое API (`/api/test/*`) есть только в `app.testmain`: нужны `TEST_API=1`, `TEST_API_KEY` (>=16), `STAND_MODE=mock`;
  не-loopback и любые `X-Forwarded-*`/`Forwarded` дают 404. В `app.main` его нет ни при каком окружении (тест).
- Харнесс отказывается работать по не-loopback URL без `--allow-remote`. С флагом: до 3 диалогов одновременно,
  режим чёрного ящика (нет test API): только `send`, проверяются intent/decision/текст/латентность; сценарии с press/sms,
  `timing`, `faults`, `race`, `load` пропускаются.
- Журнал вызовов, SMS, сбои и профили харнесс берёт у локального мока напрямую (`/admin/log`, `/_sms`, `/_admin/*`).

## Сценарий (кроме формата golden)
Шаги: `send`, `press` (регулярка по подписи кнопки, `of` — ход), `sms` (`auto`|`wrong`|цифры, `delay_ms`, `times`),
`wait_ms`, `fault` (сбой мока посреди диалога), `reconnect_sse`, `reopen` (тот же sid, новый диалог), `raw` (тело как есть),
`parallel: [шаги]`, `repeat`+`every_ms`+`numbered` (пачка сообщений в один диалог). Тайминг: `at_ms` от старта диалога или
`after: {event: status|stage|message|done, of: id}` + `offset_ms`; без тайминга шаг идёт после ответа предыдущего.
Сценарий: `faults: [{...}]` (сбои мока на время сценария; такие сценарии идут по одному), `dialogs: N`, `per_dialog`.
Абонент: `{"like": "90000000NN", "params": {}}` — без params и без действий это сам абонент-фикстура NN (читается),
с действиями или params — динамическая копия из `profile_gen` (изолирована); `{"params": {...}}`; `{"msisdn": ...}`.
Ожидания диалога сверх golden: `all_answered`, `order_kept`, `no_duplicate_actions`, `double_confirm_once`,
`sse_reconnect_replay`, `http_in`; всегда проверяется отсутствие 5xx.

## Что проверяется и как (метки: Ф факт, Р расчёт, Г гипотеза)
- intent/decision/cause/amounts/text_re/buttons/handoff — по ndjson `/api/chat` и событиям SSE (`diagnose`, `handoff`, `message`).
- `numbers_sourced`: `number_check.ok` от app И независимая сверка: числа ответа (без дат) есть в профиле абонента,
  статьях KB и константах регламента (+ два расчёта: абонплата - баланс + 0,01; |баланс| + 10).
- Нет действий без подтверждения: по журналу мока SMS-запросов не больше нажатий кнопки, подтверждений не больше шагов
  с кодом абонента, подтверждение не раньше `CONFIRM_MIN_DELAY` после запроса кода; нет `/sms` и `/payment/*/pay`.
- Чужие клиенты в журнале мока считаются нарушением, если нет другого сценария этого абонента в то же время.
- `no_debug_for_user`: ОДНА проба на прогон (отдельный не-debug диалог), а не по каждому сценарию.
- Латентность на моке синтетическая [Г]; «первый статус» считается на клиенте от отправки до первой строки ndjson.

## Не покрыто
Режим real (стенд организаторов), LLM-ветка (прогон качества основной без LLM), часы (TTL токена, смена месяца),
оракул причин по params (эталон — golden и kb/hack-stand.md), нагрузка 100 абонентов разом (есть `repeat` и `dialogs`,
готовых суит нет).
