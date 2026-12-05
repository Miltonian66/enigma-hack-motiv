"""Тарифная таблица: модель -> ₽ за 1000 токенов вход/выход. У каждой цены источник и дата.
Значение None = цена не известна из источника («уточнить»): ничего не выдумываем, стоимость вызова тогда не считается,
а в событии `cost` стоит признак price_known=false.

Статус цифры (метка для страницы /economics): факт = из официального прайса; расчёт = выведено из фактов;
допущение = параметр, который задаёт человек и который надо уточнить.
"""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    rub_per_1k_in: float | None
    rub_per_1k_out: float | None
    source: str
    date: str          # дата, на которую цена снята с источника
    label: str         # факт | расчёт | допущение
    note: str = ""


_GIGA_SRC = ("developers.sber.ru/docs/ru/gigachat/tariffs/legal-tariffs — «Стоимость генерации текста», синхронный режим, "
             "цена за 1000 токенов вкл. НДС, страница обновлена 04.12.2026 (единая цена на вход и выход)")
_GIGA_NOTE = ("Тариф pay-as-you-go для действующих клиентов ООО «СалютДевайсы»; новые корпоративные клиенты работают "
              "через cloud.ru (цены там — уточнить). Физлица: freemium-пакеты токенов (в деньгах 0, но это не цена модели).")

GIGACHAT_LITE = Price(0.065, 0.065, _GIGA_SRC, "2026-12-05", "факт", _GIGA_NOTE)
GIGACHAT_PRO = Price(0.5, 0.5, _GIGA_SRC, "2026-12-05", "факт", _GIGA_NOTE)
GIGACHAT_MAX = Price(0.65, 0.65, _GIGA_SRC, "2026-12-05", "факт", _GIGA_NOTE)

# ID модели в запросе -> цена (ID — из той же таблицы прайса)
PRICES: dict[str, Price] = {
    "GigaChat": GIGACHAT_LITE, "GigaChat-2": GIGACHAT_LITE,
    "GigaChat-Pro": GIGACHAT_PRO, "GigaChat-2-Pro": GIGACHAT_PRO,
    "GigaChat-Max": GIGACHAT_MAX, "GigaChat-2-Max": GIGACHAT_MAX,
    # GigaChat-3-Ultra: в прайсе юрлиц цены нет (только freemium-пакет) -> уточнить
    "GigaChat-3-Ultra": Price(None, None, "developers.sber.ru/docs/ru/gigachat/tariffs/legal-tariffs: строки Ultra нет",
                              "2026-12-05", "допущение", "уточнить"),
    # OpenAI-совместимый LLM (qwen и др.): цена зависит от хостинга, источника нет
    "qwen": Price(None, None, "нет источника: свой/внешний OpenAI-совместимый сервер", "2026-12-05", "допущение", "уточнить"),
}

# Вызовы стенда организаторов: по условиям хакатона бесплатны.
STAND = Price(0.0, 0.0, "условия хакатона: стенд организаторов, вызовы не тарифицируются (кейс, kb/hack-case-motiv.txt)",
              "2026-12-05", "допущение", "подтвердить у организаторов")

# Вычисления (CPU/хостинг). Все параметры — допущения, переопределяются переменными окружения.
HOST_RUB_MONTH = float(os.environ.get("HOST_RUB_MONTH") or 1200.0)   # аренда сервера, ₽ в месяц (допущение, уточнить)
HOST_VCPU = float(os.environ.get("HOST_VCPU") or 2.0)                # число vCPU сервера (допущение, уточнить)
HOST_NOTE = ("допущение, уточнить: сервер ~1200 ₽/мес на 2 vCPU; цена 1 CPU-секунды = HOST_RUB_MONTH / (30·86400·HOST_VCPU); "
             "CPU-секунды диалога — измерение time.process_time (расчёт)")


def rub_per_cpu_second() -> float:
    return HOST_RUB_MONTH / (30 * 86400 * HOST_VCPU)


def get(model: str | None) -> Price | None:
    """Цена по ID модели; регистр не важен. Неизвестная модель -> None."""
    if not model:
        return None
    if model in PRICES:
        return PRICES[model]
    low = {k.lower(): v for k, v in PRICES.items()}
    return low.get(model.lower())


def llm_cost(model: str | None, tokens_in: int | None, tokens_out: int | None,
             tokens_total: int | None = None) -> tuple[float | None, str]:
    """-> (₽, метка). None, если цена модели не известна. Нет разбивки вход/выход, но есть total — берём
    большую из двух цен (оценка сверху), метка «расчёт»."""
    p = get(model)
    if p is None or p.rub_per_1k_in is None or p.rub_per_1k_out is None:
        return None, "уточнить"
    if tokens_in is not None and tokens_out is not None:
        return (tokens_in * p.rub_per_1k_in + tokens_out * p.rub_per_1k_out) / 1000.0, p.label
    if tokens_total is not None:
        return tokens_total * max(p.rub_per_1k_in, p.rub_per_1k_out) / 1000.0, "расчёт"
    return 0.0, p.label
