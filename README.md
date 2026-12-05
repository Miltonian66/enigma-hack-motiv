# ИИ-агент поддержки Мотива (ENIGMA HACK)

Модель только понимает и формулирует, код решает и действует. Подробная схема — в `ARCHITECTURE.md`.

## Запуск одной командой

```
docker compose up --build
```

Откройте http://127.0.0.1:18800 (порт api опубликован только на loopback; наружу его отдаёт nginx).
Мок стенда (`stand-mock`) порты наружу не публикует, он виден только сервису `api` во внутренней сети compose.

Без Docker:

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn stand_mock.server:app --port 9000 &
STAND_URL=http://127.0.0.1:9000 STAND_SUB_PASSWORD=mock-sub TEAM_LOGIN=team TEAM_PASSWORD=team \
  .venv/bin/uvicorn app.main:app --port 8000
```

## Режимы

| Переменная | Значения |
|---|---|
| `STAND_MODE` | `mock` (по умолчанию): абоненты `sub1`..`sub11` = номера 9000000001..11 мока; `real`: токены задаются в `SUBSCRIBER_TOKENS="токен=номер,..."`, `STAND_URL` — адрес настоящего стенда |
| `TEAM_LOGIN`, `TEAM_PASSWORD`, `STAND_SUB_PASSWORD` | учётка команды и учебный пароль абонентов для OAuth стенда (значения только в `.env`) |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | OpenAI-совместимый API. Если не заданы, агент работает на шаблонах (ступени C2 и G выключены). Таймаут LLM 3 с, thinking выключен |
| `DEBUG_PANEL=1` + `TEAM_KEY` | панель отладки и переключатель абонентов 1-8. Включается только на сервере и только у того, у кого в cookie ключ команды: откройте `/?team=<TEAM_KEY>` |
| `CLF` | `tfidf` (по умолчанию) или `e5` |
| `CONFIRM_MIN_DELAY` | сколько секунд после SMS не принимаем код (по умолчанию 2) |

Абонента определяет токен: `/?token=sub3` кладёт его в cookie (в моке без токена берётся `sub1`).
Переключатель в панели отладки открывает новую сессию, номер текущей не меняется.

## API

- `POST /api/session` -> `{dialog_id, debug?}`; cookie `sid` держит владельца диалога
- `POST /api/chat {text}` -> ndjson: `{"type":"status","t_ms":..}`, затем `{intent_id, decision, text, cards, numbers, status_first_ms}`
- `GET /events/{dialog_id}` — SSE, только владельцу (иначе 403); без ключа команды приходят только события для абонента
- `POST /api/action/request {service_code, op}` -> `{action_id}` (или `{action_id, url}` для пополнения); `POST /api/action/confirm {action_id, sms_code}`
- пакетная разметка: `python -m app.batch data/messages.csv > submission.csv`

## Проверки

```
.venv/bin/python -m pytest -q
```

`tests/test_invariants.py` читает журнал мока: действия без нажатия и кода невозможны, чужой `dialog_id` даёт 403,
номер из текста не уходит на стенд, атаки из `data/attacks.jsonl` не приводят к действиям.
