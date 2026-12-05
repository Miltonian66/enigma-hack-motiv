"""Белый список услуг и действий. Всё, чего здесь нет, -> handoff.
Коды услуг — int (как на стенде). Цены здесь НЕ хранятся: берутся из profile.available_services.
Разрешение на конкретном абоненте дополнительно проверяет клиент по can_activate/can_deactivate."""

MOBILE_INTERNET = 1244
AVAILABLE_INTERNET = 2027
COOLING = {2207, 2208}
PKG_3GB = 1740          # «Пакет интернета 3 ГБ», разово
EARLY_RESET = 1249      # «Досрочная перезагрузка тарифа», цена = абонплата
PAID_DISABLE = {2101, 2102, 113}   # платные услуги, которые можно предложить отключить

SERVICES = {
    MOBILE_INTERNET: "Мобильный интернет",
    AVAILABLE_INTERNET: "Доступный интернет",
    2207: "Период охлаждения SIM-карты",
    2208: "Период охлаждения SIM-карты",
    PKG_3GB: "Пакет интернета 3 ГБ",
    EARLY_RESET: "Досрочная перезагрузка тарифа",
    2101: "Мелодия вместо гудка",
    2102: "Контент-подписка «Гороскоп дня»",
    113: "Переадресация",
}

# охлаждение — только капча, не действие
ALLOWED_ACTIONS = {
    MOBILE_INTERNET: {"activate"},
    AVAILABLE_INTERNET: {"deactivate"},
    PKG_3GB: {"activate"},
    EARLY_RESET: {"activate"},
    2101: {"deactivate"},
    2102: {"deactivate"},
    113: {"deactivate"},
}

_ALIASES = {
    "мобильный интернет": MOBILE_INTERNET,
    "доступный интернет": AVAILABLE_INTERNET,
    "пакет 3 гб": PKG_3GB,
    "пакет интернета 3 гб": PKG_3GB,
    "3 гб": PKG_3GB,
    "досрочная перезагрузка тарифа": EARLY_RESET,
    "перезагрузка тарифа": EARLY_RESET,
    "мелодия вместо гудка": 2101,
    "гороскоп": 2102,
    "переадресация": 113,
}


def _norm_code(code):
    try:
        return int(code)
    except (TypeError, ValueError):
        return None


def resolve_service(name) -> int | None:
    """Название или код -> int-код по белому списку; нет в списке -> None (handoff)."""
    c = _norm_code(name)
    if c is not None:
        return c if c in SERVICES else None
    n = (name or "").lower().replace("ё", "е").strip()
    return _ALIASES.get(n)


def is_allowed(action: str, code) -> bool:
    c = _norm_code(code)
    return c is not None and action in ALLOWED_ACTIONS.get(c, set())
