"""Белый список услуг и действий. Всё, чего здесь нет, -> handoff."""

PKG_3GB = "PKG_3GB_230"  # TODO: реальный код пакета «3 ГБ за 230 ₽» со стенда

SERVICES = {
    "1244": "Мобильный интернет",
    "2027": "Доступный интернет",
    "2207": "Период охлаждения SIM",
    "2208": "Период охлаждения SIM",
    PKG_3GB: "Пакет 3 ГБ",
}
COOLING = {"2207", "2208"}

# какие действия разрешены для какой услуги (охлаждение — только капча, не действие)
ALLOWED_ACTIONS = {
    "1244": {"activate"},
    "2027": {"deactivate"},
    PKG_3GB: {"activate"},
}

_ALIASES = {
    "мобильный интернет": "1244",
    "доступный интернет": "2027",
    "пакет 3 гб": PKG_3GB,
    "3 гб": PKG_3GB,
}


def resolve_service(name: str) -> str | None:
    """Название -> код по белому списку; нет в списке -> None (handoff)."""
    n = (name or "").lower().replace("ё", "е").strip()
    if n in SERVICES:
        return n
    return _ALIASES.get(n)


def is_allowed(action: str, code: str) -> bool:
    return action in ALLOWED_ACTIONS.get(code, set())
