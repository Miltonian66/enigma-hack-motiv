"""Сессия: cookie sid -> абонент из токена. dialog_id случайный. Debug включает только сервер."""
import asyncio
import os
import re
import secrets
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field

from app.bus import bus
from app.guard.numbers import Facts
from app.stand import whitelist
from app.stand.client import StandClient, StandError, StandHandoff, looks_like_jwt

ACTION_TTL = 300
HISTORY_LIMIT = 40        # сколько последних реплик диалога переживает перезагрузку страницы
HISTORY_SIDS = 2000       # сколько браузерных сессий (sid) помним в памяти процесса


class Transcripts:
    """Лента реплик по sid (cookie браузера): переживает перезагрузку страницы, когда dialog_id новый.
    Читать можно только со своим sid и только записи своего номера; кнопки из карточек вырезаны (в новом диалоге они недействительны)."""
    def __init__(self):
        self.by_sid: OrderedDict = OrderedDict()

    def add(self, sid: str, msisdn: str, role: str, text: str, cards: list | None = None):
        items = self.by_sid.setdefault(sid, [])
        self.by_sid.move_to_end(sid)
        cs = [{**c, "buttons": []} for c in (cards or []) if isinstance(c, dict)]
        if text or cs:
            items.append({"role": role, "text": text or "", "cards": cs, "msisdn": msisdn, "ts": int(time.time() * 1000)})
        del items[:-HISTORY_LIMIT]
        while len(self.by_sid) > HISTORY_SIDS:
            self.by_sid.popitem(last=False)

    def get(self, sid: str | None, msisdn: str, limit: int = HISTORY_LIMIT) -> list:
        if not sid:
            return []
        return [{k: v for k, v in e.items() if k != "msisdn"} for e in self.by_sid.get(sid, []) if e["msisdn"] == msisdn][-limit:]

    def forget_other(self, sid: str, msisdn: str):
        """Тот же браузер, другой абонент: чужую ленту не оставляем."""
        if any(e["msisdn"] != msisdn for e in self.by_sid.get(sid, [])):
            self.by_sid.pop(sid, None)


transcripts = Transcripts()


def stand_mode() -> str:
    return os.environ.get("STAND_MODE") or "mock"


def token_map() -> dict:
    """SUBSCRIBER_TOKENS="tok=msisdn,tok2=msisdn2"; в моке по умолчанию sub1..sub8 -> 7900000000N."""
    m = {}
    for part in os.environ.get("SUBSCRIBER_TOKENS", "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            m[k.strip()] = v.strip()
    if stand_mode() == "mock":
        for i in range(1, 12):
            m.setdefault(f"sub{i}", f"90000000{i:02d}")
    return m


SCENARIO_NAMES = ["Белые списки", "Охлаждение SIM", "Абонплата не списана", "Пакет исчерпан", "Минусовой баланс",
                  "Нет услуги интернета", "«Доступный интернет»", "Всё в норме"]


def subscribers_list() -> list:
    """Все абоненты из конфигурации (для переключателя в панели отладки): [{"n", "label"}]."""
    out = []
    for i, msisdn in enumerate(token_map().values(), 1):
        out.append({"n": i, "label": SCENARIO_NAMES[i - 1] if i <= len(SCENARIO_NAMES) else f"Абонент …{msisdn[-4:]}"})
    return out


def resolve_msisdn(token: str | None) -> str | None:
    tokens = token_map()
    if token and token in tokens:
        return tokens[token]
    if not token and stand_mode() == "mock":
        return tokens.get(os.environ.get("DEFAULT_TOKEN") or "sub1")
    return None


class TokenRejected(Exception):
    """Токен WebView не принят: status — что ответить странице, text — что показать абоненту."""
    def __init__(self, status: int, error: str, text: str):
        super().__init__(error)
        self.status, self.error, self.text = status, error, text


async def identify_external(token: str):
    """Настоящий access_token стенда (JWT): номер узнаём только через GET /profile с этим токеном.
    Номер из клиента и claims токена не принимаем. -> (msisdn10, StandClient с токеном и профилем в кэше)."""
    client = stand_factory("", lambda t, p: None, access_token=token)
    try:
        p = await client.get_profile()
        msisdn = re.sub(r"\D", "", str((p.get("owner") or {}).get("msisdn") or ""))[-10:]
        if len(msisdn) != 10:
            raise TokenRejected(401, "no_owner", "Не удалось определить номер по токену. Откройте чат заново из приложения.")
        return msisdn, client
    except TokenRejected:
        await client.aclose()
        raise
    except StandHandoff as e:
        await client.aclose()
        raise TokenRejected(403, "denied", "Этот номер нельзя обслужить в чате: " + (
            "номер отключён, обратитесь в офис продаж." if e.code == 10003
            else "корпоративный номер, обслуживание идёт через вашего корпоративного менеджера или по договору.")) from e
    except StandError as e:
        await client.aclose()
        if e.status in (401, 403):
            raise TokenRejected(401, "token_expired", "Сессия истекла. Откройте чат заново из приложения.") from e
        raise TokenRejected(502, "stand_unavailable", "Сервис данных сейчас недоступен. Попробуйте через минуту.") from e
    except Exception as e:
        await client.aclose()
        raise TokenRejected(502, "stand_unavailable", "Сервис данных сейчас недоступен. Попробуйте через минуту.") from e


def debug_enabled(team_key: str | None) -> bool:
    key = os.environ.get("TEAM_KEY", "")
    return (os.environ.get("DEBUG_PANEL") == "1" and bool(key) and bool(team_key)
            and secrets.compare_digest(team_key, key))


def default_stand_factory(msisdn: str, on_event, access_token: str | None = None) -> StandClient:
    return StandClient(msisdn, on_event=on_event, access_token=access_token)


stand_factory = default_stand_factory   # тесты подменяют


@dataclass
class Pending:
    id: str
    sid: str
    msisdn: str
    op: str
    code: str
    created: float = field(default_factory=time.time)
    tries: int = 0
    done: bool = False
    query_id: str | None = None
    sms_at: float = field(default_factory=time.time)


class Session:
    def __init__(self, sid: str, token: str | None, msisdn: str, debug: bool, stand=None):
        self.sid, self.token, self.msisdn, self.debug = sid, token, msisdn[-10:], debug
        self.own_digits = "7" + msisdn[-10:]   # как normalize() записывает номера из текста
        self._synced = None
        self.dialog_id = uuid.uuid4().hex
        self.facts = Facts()
        for n in whitelist.SERVICES.values():
            self.facts.add_text(n, "белый список")
        for v in ("10", "0.01"):
            self.facts.add(v, "регламент")
        self.pending: dict = {}
        self.offers: set = set()        # (service_code, op), показанные кнопками в этом диалоге
        self.checks: list = []          # что проверено (для резюме оператору)
        self.followup: str | None = None
        self.topup_amount = None        # считает только код
        self.text_actions: dict = {}    # текст кнопки -> действие
        self.lock = asyncio.Lock()
        self.history: list = []
        self.prefetch: asyncio.Task | None = None
        bus.open(self.dialog_id)
        if stand is not None:     # клиент уже авторизован токеном WebView
            stand._on_event = self._on_stand
            self.stand = stand
        else:
            self.stand = stand_factory(msisdn, self._on_stand)

    def record(self, role: str, text: str, cards: list | None = None):
        transcripts.add(self.sid, self.msisdn, role, text, cards)

    def emit(self, type_, payload, audience="debug", stage=None, latency_ms=None):
        if audience in ("user", "user+debug", "both") and isinstance(payload, dict):
            if type_ == "message":
                self.record("bot", payload.get("text") or "", payload.get("cards"))
            elif type_ == "card":
                self.record("bot", "", [payload])
            elif type_ == "action" and payload.get("text"):
                self.record("bot", payload["text"])
        return bus.publish(self.dialog_id, type_, payload, audience, stage, latency_ms)

    def _on_stand(self, type_: str, p: dict):
        if type_ == "tool_result" and "raw" in p:
            self.facts.add_raw(p["method"], p["raw"])
        args = p.get("args")
        if type_ == "tool_call" and args is not None:
            args = {k: v for k, v in args.items() if k != "msisdn"}
            p = {**p, "args": args}
        self.emit(type_, p, "debug", stage=p.get("method"), latency_ms=p.get("latency_ms"))

    async def sync_facts(self):
        """Профиль стенда -> допустимые числа (профиль кэшируется клиентом, повторный вызов бесплатный)."""
        p = await self.stand.get_profile()
        if self._synced is not p:
            self._synced = p
            self.facts.add_raw("profile", p)
        return p

    async def start_prefetch(self):
        async def go():
            try:
                await self.sync_facts()
            except Exception:
                pass
        self.prefetch = asyncio.create_task(go())

    async def ready(self):
        if self.prefetch:
            await asyncio.shield(self.prefetch)
        await self.sync_facts()

    async def close(self):
        if self.prefetch and not self.prefetch.done():
            self.prefetch.cancel()
        await self.stand.aclose()


class Store:
    def __init__(self):
        self.by_dialog: dict = {}

    def add(self, s: Session):
        self.by_dialog[s.dialog_id] = s

    def owned(self, dialog_id: str, sid: str | None) -> Session | None:
        s = self.by_dialog.get(dialog_id)
        if s and sid and secrets.compare_digest(s.sid, sid):
            return s
        return None

    def latest_for(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        for s in reversed(list(self.by_dialog.values())):
            if secrets.compare_digest(s.sid, sid):
                return s
        return None


store = Store()
