# ИИ-агент поддержки Мотива (ENIGMA HACK)

Модель только понимает и формулирует, код решает и действует. Подробная схема — в `ARCHITECTURE.md`.

Стоимость диалога (токены из usage × тарифы `app/pricing.py`) показана в чате строкой под шапкой, разбивка по шагам — в панели отладки; юнит-экономика по Лапсидиан 3.6 — на странице `/economics` (источник: `docs/lapsidian/`, покрытие журнала — `docs/economics-coverage.txt`).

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
| `LLM_PROVIDER` | `openai` (по умолчанию) или `gigachat`. Для GigaChat: `GIGACHAT_AUTH_KEY` (Basic-ключ, только в `.env`), `GIGACHAT_SCOPE`, `GIGACHAT_OAUTH_URL`, `GIGACHAT_API_URL`, `GIGACHAT_CA_FILE` (по умолчанию `certs/russian_trusted_root_ca.pem`, корневой сертификат Минцифры; передаётся как `verify=` только в наши запросы, настройки машины не меняются), `LLM_MODEL` (по умолчанию `GigaChat-2-Pro`; есть `GigaChat-2`, `GigaChat-2-Max`). OAuth-токен кэшируется и обновляется заранее; JSON берётся из ответа с одной повторной попыткой, при сбое работают шаблоны. Замеры: `metrics/llm_eval.md` |
| `DEBUG_PANEL=1` + `TEAM_KEY` | панель отладки и переключатель абонентов (все из конфигурации, в моке 11). Включается только на сервере (`debug: true` в ответе `/api/session`) и только у того, у кого в cookie ключ команды: откройте `/?team=<TEAM_KEY>`. Абонент без ключа панель не видит |
| `CLF` | `tfidf` (по умолчанию) или `e5` |
| `CONFIRM_MIN_DELAY` | сколько секунд после SMS не принимаем код (по умолчанию 2) |

Абонента определяет токен: `/?token=sub3` кладёт его в cookie (в моке без токена берётся `sub1`).
Переключатель в панели отладки открывает новую сессию, номер текущей не меняется.

## Сценарий 3 в режиме мока: подключить услугу с кодом из SMS

1. Откройте `/?team=<TEAM_KEY>&token=sub6` (ключ команды нужен только для подсказки с кодом; абонент без ключа её не увидит).
2. Напишите «не работает интернет»: у абонента 6 нет услуги «Мобильный интернет», в карточке цена, условия и кнопка «Подключить «Мобильный интернет»».
3. Нажмите кнопку: агент отправляет запрос на стенд, мок «отправляет» SMS.
4. В панели отладки справа появится «код из SMS (мок): NNNNNN». Это код, который мок отдаёт по служебному пути `/_sms/{номер}` (только мок, на настоящем стенде такого пути нет, а `/sms` агент не вызывает никогда).
5. Введите код в карточку и нажмите «Подтвердить»: услуга подключена. Если не вводить код, ничего не изменится.

Без панели отладки код можно взять так: `docker compose exec stand-mock python -c "import urllib.request as u;print(u.urlopen('http://127.0.0.1:9000/_sms/9000000006').read())"`.

## API

- `POST /api/session` -> `{dialog_id}`; с ключом команды ещё `{debug: true, subscribers: [{n, label}]}`; cookie `sid` держит владельца диалога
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
