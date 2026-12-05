"""Сессия: cookie sid -> абонент из токена. dialog_id случайный. Debug включает только сервер."""
import asyncio
import os
import secrets
import time
import uuid
from dataclasses import dataclass, field

from app.bus import bus
from app.guard.numbers import Facts
from app.stand import whitelist
from app.stand.client import StandClient

ACTION_TTL = 300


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


def debug_enabled(team_key: str | None) -> bool:
    key = os.environ.get("TEAM_KEY", "")
    return (os.environ.get("DEBUG_PANEL") == "1" and bool(key) and bool(team_key)
            and secrets.compare_digest(team_key, key))


def default_stand_factory(msisdn: str, on_event) -> StandClient:
    return StandClient(msisdn, on_event=on_event)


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
    def __init__(self, sid: str, token: str | None, msisdn: str, debug: bool):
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
        self.stand = stand_factory(msisdn, self._on_stand)

    def emit(self, type_, payload, audience="debug", stage=None, latency_ms=None):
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
