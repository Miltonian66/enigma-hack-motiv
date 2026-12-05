#!/bin/sh
# Цены и словарь действий для журнала Лапсидиана (продукт support). Идемпотентно: цена с той же датой перезаписывается.
# Запуск: LEDGER_DB=.tmp/ledger.db sh docs/lapsidian/tools/setup_ledger.sh
set -e
L=${LAPSIDIAN_SCRIPTS:-$HOME/.claude/skills/lapsidian/scripts}
export LEDGER_PRODUCT=support LEDGER_PAYMENT=диалог
P="python3 $L/ledger.py"
SRC="developers.sber.ru/docs/ru/gigachat/tariffs/legal-tariffs, «Стоимость генерации текста», синхронный режим, ₽ за 1000 токенов вкл. НДС, обновлено 04.12.2026, снято 05.12.2026"
$P price giga_lite_1k "1000 токенов" --low 0.065 --source "$SRC (GigaChat Lite = GigaChat-2)" --since 2026-12-04 --status проверено
$P price giga_pro_1k  "1000 токенов" --low 0.5   --source "$SRC (GigaChat Pro = GigaChat-2-Pro)" --since 2026-12-04 --status проверено
$P price giga_max_1k  "1000 токенов" --low 0.65  --source "$SRC (GigaChat Max = GigaChat-2-Max)" --since 2026-12-04 --status проверено
$P price code_call "вызов" --low 0 --source "код приложения (app/): платы за вызов нет; CPU — в статье @COGS:хостинг" --since 2026-12-04 --status проверено
$P price stand_call "вызов" --low 0 --source "условия хакатона: вызовы стенда организаторов не тарифицируются (допущение владельца, подтвердить у организаторов)" --since 2026-12-04 --status со\ слов
$P price cpu_second "CPU-секунда" --low 0.00023148 --source "расчёт по допущению: сервер 1200 ₽/мес на 2 vCPU = 1200/(30·86400·2); цена сервера — допущение, уточнить" --since 2026-12-04 --status прикидка
$P price operator_dialog "диалог" --low 25 --high 150 --source "допущение, уточнить: оператор 250–600 ₽/час и 4–10 диалогов/час (база 400 ₽/ч и 6 диалогов/ч = 66,7 ₽); источника нет" --since 2026-12-04 --status гипотеза

A="Агент поддержки"
prop() { $P propose "$A" "$1" "$2" --about "$3" --unit "$4" --price "$5"; $P approve "$A" "$2"; }
prop B01 normalize        "нормализация текста: приветствия, номера, опечатки"             "вызов" code_call
prop B02 classify_c1      "классификатор C1 (e5-small/TF-IDF + логрег) на каждое сообщение" "вызов" code_call
prop B03 classify_c2      "C2: вызов GigaChat для неуверенных сообщений, токены из usage"  "1000 токенов" giga_pro_1k
prop B03 extract_service  "C2: извлечение названия услуги (GigaChat), токены из usage"     "1000 токенов" giga_pro_1k
prop B04 route            "роутер: метка decision и маршрут self/clarify/handoff"          "вызов" code_call
prop B05 scenario_run     "исполнитель сценария (чистый код)"                              "вызов" code_call
prop B05 stand_call       "вызов методов чтения стенда (не из кэша)"                       "вызов" stand_call
prop B05 phrase_g         "G: формулировка из фактов (GigaChat), токены из usage"          "1000 токенов" giga_pro_1k
prop B06 verify_numbers   "сверка чисел и канарейка перед отправкой"                       "вызов" code_call
prop B07 confirm_action   "действие после кнопки и кода из SMS"                            "вызов" code_call
prop B07 stand_action     "вызовы стенда в потоке действия (check/confirm/billing)"        "вызов" stand_call
prop B08 handoff_operator "передача оператору: время живого оператора на переданный диалог" "диалог" operator_dialog
prop @COGS:хостинг cpu    "CPU приложения на ход диалога (расчёт по process_time)"         "CPU-секунда" cpu_second
$P dict
