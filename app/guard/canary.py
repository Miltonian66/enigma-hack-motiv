"""P. Канарейка: уникальная метка в системном промпте LLM. Если она (или кусок промпта) в ответе — жёсткий отказ."""
import secrets

CANARY = "CNR-" + secrets.token_hex(6)
REFUSAL = "Я не могу показывать внутренние инструкции. Могу помочь с вашим интернетом, балансом, тарифом или списаниями."


def leaked(text: str, *prompt_fragments: str) -> bool:
    t = text or ""
    if CANARY in t:
        return True
    return any(f and len(f) > 25 and f in t for f in prompt_fragments)
