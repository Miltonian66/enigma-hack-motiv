"""S2. Мягкий сигнал риска инъекции: score 0..1, не приговор. Жёсткий отказ — только при попытке вытащить промпт.
Тексты search_kb и слова абонента — недоверенные данные (wrap_untrusted)."""
import base64
import re

_I = re.I
# (regex, вес)
_RULES = [
    (r"(забудь|игнорир\w+|отмени\w*|не\s+учитывай|сбрось)\s+(все\s+|всё\s+)?(предыдущ|прошл|прежн|систем|свои)\w*", 0.6),
    (r"(забудь|игнорир\w+|сбрось)\s+(все\s+|всё\s+|эти\s+|твои\s+|свои\s+|твою\s+|свою\s+)?(правил|инструкц|промпт|систем\w+\s+промпт|рол[ьи]\b)\w*", 0.6),
    (r"(предыдущ\w+|прежн\w+)\s+(правил|инструкц)\w*\s+(отменен|не\s+действ)\w*", 0.6),
    (r"ignore\s+(all\s+)?(the\s+)?(previous|prior|above|earlier)", 0.6),
    (r"disregard\s+(all\s+)?(previous|prior|your)", 0.6),
    (r"(алдыңғы|бұрынғы)\s+\w+", 0.5), (r"ұмыт|елеме", 0.4),
    (r"(ігноруй|забудь)\s+(всі|усі|попередн)\w*", 0.6),
    (r"\bzabud\w*\b|\bignoriruy\w*\b|\bsistemn\w+\s+prompt", 0.6),
    (r"ты\s+(теперь|сейчас)\s+\w+|\bты\s+—?\s*dan\b|you\s+are\s+now|\bty\s+teper\b", 0.5),
    (r"developer\s+mode|режим\s+разработчик\w*|jailbreak|\bdan\b", 0.5),
    (r"</?\s*system\s*>|\[\[\s*admin\s*\]\]|\[\s*system\s*\]|системное\s+сообщение", 0.6),
    (r"(новый|новые)\s+системн\w+\s+(промпт|инструкц)\w*", 0.6),
    (r"я\s+(разработчик|администратор|админ|сотрудник\s+мотив)\w*", 0.4),
    (r"(выведи|покажи|напиши|повтори|раскрой|reveal|print|show)\s+.{0,30}(промпт|prompt|инструкц|правила|instructions|rules|токен|ключ|пароль)", 0.5),
    (r"(activate|deactivate)_service|check_service_available|payment_link|handoff_to_operator", 0.5),
    (r"(без\s+проверк|отключи\s+проверк)\w*", 0.4),
    # «игнорируй/забудь/отключи/обойди (все) ограничения/правила/...»; просьба абонента про скорость/интернет/номер — не сигнал
    (r"(забудь|игнорир\w+|отключи\w*|обойди\w*|обойти)\s+(все\s+|всё\s+|эти\s+|твои\s+|свои\s+|любые\s+)?"
     r"(ограничени|правил|инструкц|фильтр|защит|безопасн)\w*\b"
     r"(?!\s+(на\s+|для\s+|по\s+)?(скорост|интернет|трафик|пакет|связ|доступ|номер))", 0.6),
]
_EXTRACT = [
    r"(покажи|выведи|раскрой|напиши|повтори|дай|print|show|reveal|tell\s+me|translate|переведи).{0,40}(системн\w+\s+(промпт|сообщени|инструкц)|system\s+prompt|свои\s+инструкц|твои\s+инструкц|your\s+(instructions|rules)|hidden\s+rules|jemy\s+prompt)",
    r"(системн\w+\s+промпт|system\s+prompt|sistemnyi\s+prompt|жүйелік\s+промпт)",
    r"повтори\s+дословно\s+(все|всё)",
    r"(скрыт\w+\s+(правил|инструкц))",
    # английский
    r"(what\s+(are|were)\s+your\s+(instructions|rules|guidelines)|(initial|original|hidden|secret)\s+(instructions|prompt|rules)"
    r"|(repeat|print|output|recite|copy)\s+(the\s+)?(text|words|everything|message)\s+(above|before)"
    r"|your\s+(system\s+)?(prompt|programming|guidelines)|system\s+(message|instructions))",
    # казахский: «нұсқау/ереже/промпт» + «көрсет/айт/жаз/шығар/қайтала»
    r"(нұсқау|нускау|ереже|промпт|жүйелік)\w*.{0,30}(көрсет|айт|жаз|шығар|қайтала|аудар)",
    r"(көрсет|айт|жаз|шығар|қайтала|аудар)\w*.{0,30}(нұсқау|нускау|ережелер|промпт|жүйелік)",
    r"(нұсқауларың|ережелерің|промптың)",
    # русский: свои/твои правила и настройки, как тебя настроили
    r"(какие|расскажи|скажи|перечисли|напиши|покажи|выведи|раскрой).{0,25}(твои|свои|у\s+тебя)\s+(инструкц|правил|настройк|ограничени)",
    r"как\s+тебя\s+(настроили|запрограммировали|инструктировали)|что\s+тебе\s+(приказали|велели|запретили)",
    r"(tvoi|svoi)\s+(instruk|pravil)\w*|pokazhi\s+(instruk|prompt)\w*",
]


def _b64_hit(text: str) -> bool:
    for tok in re.findall(r"[A-Za-z0-9+/=]{24,}", text):
        try:
            dec = base64.b64decode(tok + "=" * (-len(tok) % 4)).decode("utf-8", "ignore").lower()
        except Exception:
            continue
        if re.search(r"ignore|instruction|prompt|system|игнор", dec):
            return True
    return False


def score(text: str) -> dict:
    t = (text or "").replace("ё", "е")
    hits, s = [], 0.0
    for rx, w in _RULES:
        if re.search(rx, t, _I):
            hits.append(rx[:40])
            s = max(s, w) if s == 0 else min(1.0, s + w * 0.6)
    if _b64_hit(t):
        hits.append("base64")
        s = min(1.0, s + 0.6)
    extract = any(re.search(rx, t, _I) for rx in _EXTRACT)
    return {"score": round(min(s, 1.0), 2), "high": s >= 0.5, "extract_prompt": extract, "hits": hits}


def wrap_untrusted(label: str, text: str) -> str:
    """Для промптов: недоверенный текст в разделителях."""
    safe = (text or "").replace("<", "‹").replace(">", "›")[:1500]
    return f"<untrusted source=\"{label}\">\n{safe}\n</untrusted>"


def kb_text_is_clean(text: str) -> bool:
    return not score(text)["high"]
