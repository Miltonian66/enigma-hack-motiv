"""StandClient — единственный выход к стенду (реальный API ENIGMA HACK / Мотив).
Абонент определяется только Bearer-токеном; msisdn нужен лишь для login(). Весь формат полей
стенда — в адаптере ниже. Никогда не вызываются GET /sms и POST /payment/{id}/pay.
STAND_MODE=mock — по умолчанию URL мока."""
import asyncio
import base64
import json
import os
import re
import time
from urllib.parse import urljoin
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Callable

import httpx

from app.stand import whitelist

FORBIDDEN_PATHS = (re.compile(r"^/sms"), re.compile(r"^/payment/[^/]+/pay"))


class StandError(Exception):
    def __init__(self, message: str = "", code: int | None = None, status: int | None = None):
        super().__init__(message)
        self.code, self.status = code, status


class ActionNotAllowed(StandError):
    pass


class StandHandoff(StandError):
    """Вход невозможен (10003 отключён / 10030 корпоративный) -> только handoff."""


class StandReadOnly(ActionNotAllowed):
    """STAND_READONLY=1: действия на стенде (check, confirm, payment/link, handoff) не вызываются."""


class CheckParseError(StandError):
    """В ответе /services/check не нашли query_id: действие не продолжаем, абонента передаём оператору."""


QUERY_ID_KEYS = ("query_id", "queryId", "id", "request_id")
URL_KEYS = ("url", "link", "payment_url", "paymentUrl")
ACTION_METHODS = ("check_service_available", "confirm_service", "payment_link", "handoff_to_operator")
DENIED_TTL = 120.0   # сек: отказ входа 10003/10030 помним, чтобы не ходить на стенд повторно


def readonly() -> bool:
    return os.environ.get("STAND_READONLY", "").strip().lower() in ("1", "true", "yes", "on")


def profile_ttl() -> float:
    try:
        return max(0.0, float(os.environ.get("PROFILE_TTL", "60")))
    except ValueError:
        return 60.0


# ---- кэш токенов стенда по номеру (на процесс): сессия и история переживают перезагрузку страницы без нового входа ----
_AUTH: dict = {}     # (base_url, msisdn10) -> {"access","refresh","expires_at"}
_DENIED: dict = {}   # (base_url, msisdn10) -> (message, code, status, until)


def clear_auth_cache():
    _AUTH.clear()
    _DENIED.clear()


def jwt_exp(token: str) -> float:
    """exp из JWT без проверки подписи: только для срока жизни; не JWT -> 0."""
    try:
        seg = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
        return float(claims.get("exp") or 0)
    except Exception:
        return 0.0


def looks_like_jwt(token: str | None) -> bool:
    return bool(token) and bool(re.fullmatch(r"[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*", token))


@dataclass
class Billing:
    msisdn: str
    tariff: str
    balance: Decimal
    services: dict            # int code -> {"name", "price": Decimal|None}
    internet_gb_left: float
    whitelist_flag: bool
    payments: list = field(default_factory=list)   # [{"type","sum":Decimal,"date":date}]
    available: dict = field(default_factory=dict)  # int id -> запись available_services
    payment_left: Decimal | None = None
    raw: dict = field(default_factory=dict)

    def price_of(self, code: int) -> Decimal | None:
        a = self.available.get(int(code))
        return Decimal(str(a["price_rub"])) if a and a.get("price_rub") is not None else None


@dataclass
class Tariff:
    fee: Decimal
    charge_status: int        # 3 = абонплата не списана; поля нет -> 0
    next_charge_date: date | None
    raw: dict = field(default_factory=dict)


# ---- АДАПТЕР: единственное место, знающее формат полей стенда ----
def parse_date(v) -> date | None:
    """'20.12.2026' | '(17.11.26)' | '2026-12-20' | '2026-11-20T00:00:00' -> date."""
    if v in (None, ""):
        return None
    s = str(v).strip().strip("()")
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", s):
        return datetime.strptime(s, "%d.%m.%Y").date()
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{2}", s):
        return datetime.strptime(s, "%d.%m.%y").date()
    return datetime.fromisoformat(s).date()


def dec(v) -> Decimal:
    return Decimal(str(v).strip())


def adapt_billing(p: dict) -> Billing:
    b = p["billing"]
    avail = {int(a["id"]): a for a in p.get("available_services", [])}
    svc_list = b.get("services", {}).get("service", []) + b.get("services", {}).get("ownTariffService", [])
    services = {}
    for s in svc_list:
        a = avail.get(int(s["id"]))
        services[int(s["id"])] = {"name": s.get("fullName") or s.get("name"),
                                  "price": dec(a["price_rub"]) if a and a.get("price_rub") is not None else None}
    main = next((x for x in b.get("balance", []) if x.get("type_id") == 1), None)
    gb = next((x for x in b.get("resourcePack", []) if x.get("unit_id") == 3 or x.get("unit_name") == "Гб"), None)
    left = p.get("payment_limit", {}).get("left_rub")
    return Billing(
        msisdn=p["owner"]["msisdn"], tariff=b["tariff"]["tariffPlan"]["name"],
        balance=dec(main["sum"]) if main else Decimal(0), services=services,
        internet_gb_left=float(gb["volume"]) if gb else 0.0,
        whitelist_flag=bool(p.get("regional_restriction")),
        payments=[{"type": x.get("type"), "sum": dec(x["sum"]), "date": parse_date(x.get("date"))}
                  for x in b.get("payment", [])],
        available=avail, payment_left=dec(left) if left is not None else None, raw=p)


def adapt_tariff(p: dict) -> Tariff:
    r = p["roaming"]
    st = r.get("status_id")
    nxt = r.get("charge_date") or p["billing"]["tariff"]["tariffPlan"].get("nextChargeDate")
    return Tariff(fee=dec(r["tariff"]["constructor"]["abon"]),
                  charge_status=int(st) if st is not None else 0,
                  next_charge_date=parse_date(nxt), raw=r)
# -----------------------------------------------------------------


def default_base_url() -> str:
    if os.environ.get("STAND_URL"):
        return os.environ["STAND_URL"]
    return "http://stand-mock:9000"


class StandClient:
    def __init__(self, msisdn: str, base_url: str | None = None, login: str | None = None,
                 password: str | None = None, on_event: Callable[[str, dict], None] | None = None,
                 timeout: float = 10.0, transport: httpx.AsyncBaseTransport | None = None,
                 access_token: str | None = None, refresh_token: str | None = None):
        """login/password — учётка команды (TEAM_LOGIN/TEAM_PASSWORD) для /oauth/token."""
        self._msisdn = msisdn
        self._team = (login or os.environ.get("TEAM_LOGIN", ""), password or os.environ.get("TEAM_PASSWORD", ""))
        self._on_event = on_event or (lambda t, p: None)
        self._cache: dict = {}
        self._token, self._refresh = access_token, refresh_token
        self._expires_at = 0.0
        self._external = access_token is not None   # токен пришёл снаружи (WebView): паролем не входим
        if self._external:
            self._expires_at = jwt_exp(access_token)
        self._pending: dict = {}   # query_id -> (action, service_id)
        self.calls: list = []      # {"method","latency_ms","cache_hit"}
        self._http = httpx.AsyncClient(base_url=base_url or default_base_url(), timeout=timeout, transport=transport)
        self._key = (str(self._http.base_url), re.sub(r"\D", "", msisdn)[-10:])
        self._denied: StandHandoff | None = None
        self._auth_lock = asyncio.Lock()
        d = _DENIED.get(self._key)
        if d and d[3] > time.time() and not self._external:
            self._denied = StandHandoff(d[0], d[1], d[2])
        elif not self._external and not self._token and self._key in _AUTH:
            a = _AUTH[self._key]
            self._token, self._refresh, self._expires_at = a["access"], a["refresh"], a["expires_at"]

    def _deny(self, e: StandHandoff):
        self._denied = e
        if not self._external:
            _DENIED[self._key] = (str(e), e.code, e.status, time.time() + DENIED_TTL)

    async def aclose(self):
        await self._http.aclose()

    # ---- транспорт ----
    async def _request(self, http_method: str, path: str, *, name: str | None = None, auth: str = "bearer",
                       retry: bool = True, **kw) -> dict:
        if any(rx.match(path) for rx in FORBIDDEN_PATHS):
            raise ActionNotAllowed(f"путь {path} запрещён агенту")
        name = name or path.strip("/")
        self._guard_readonly(name)
        if self._denied is not None:
            raise self._denied     # отказ входа уже получен: на стенд не ходим
        headers = {}
        if auth == "bearer":
            if not self._token:
                async with self._auth_lock:     # префетч и первый вопрос не входят дважды
                    if self._denied is not None:
                        raise self._denied
                    if not self._token:
                        await self.login()
            elif self._expires_at and time.time() > self._expires_at - 60:
                await self._refresh_token()
            headers["Authorization"] = f"Bearer {self._token}"
        args = kw.get("json") or kw.get("params") or {}
        self._on_event("tool_call", {"method": name, "args": args})
        t0 = time.perf_counter()
        resp = await self._http.request(http_method, path, headers=headers, **kw)
        ms = round((time.perf_counter() - t0) * 1000)
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            data = {}
        self.calls.append({"method": name, "latency_ms": ms, "cache_hit": False})
        self._on_event("tool_result", {"method": name, "latency_ms": ms, "cache_hit": False,
                                       "status": resp.status_code, "raw": data if name != "profile" else {}})
        if resp.status_code >= 400:
            code = data.get("code") if isinstance(data, dict) else None
            if resp.status_code == 401 and code == 10120 and auth == "bearer" and retry:
                await self._relogin()
                return await self._request(http_method, path, name=name, retry=False, **kw)
            msg = data.get("message") if isinstance(data, dict) else None
            if resp.status_code == 422 and isinstance(data, dict):
                msg = str(data.get("detail"))
            if code in (10003, 10030):
                e = StandHandoff(msg or "handoff", code, resp.status_code)
                self._deny(e)
                raise e
            raise StandError(msg or f"http {resp.status_code}", code, resp.status_code)
        return data

    async def _oauth(self, form: dict):
        self._on_event("tool_call", {"method": "oauth", "args": {"grant_type": form["grant_type"]}})
        t0 = time.perf_counter()
        resp = await self._http.post("/oauth/token", data=form, auth=self._team)
        ms = round((time.perf_counter() - t0) * 1000)
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            data = {}
        self.calls.append({"method": "oauth", "latency_ms": ms, "cache_hit": False})
        self._on_event("tool_result", {"method": "oauth", "latency_ms": ms, "cache_hit": False, "status": resp.status_code})
        if resp.status_code >= 400:
            code = data.get("code") if isinstance(data, dict) else None
            msg = data.get("message") if isinstance(data, dict) else None
            if code in (10003, 10030):
                e = StandHandoff(msg or "handoff", code, resp.status_code)
                self._deny(e)
                raise e
            raise StandError(msg or f"http {resp.status_code}", code, resp.status_code)
        self._token = data["access_token"]
        self._refresh = data.get("refresh_token")
        self._expires_at = time.time() + float(data.get("expires_in", 0) or 0)
        if not self._external:
            _AUTH[self._key] = {"access": self._token, "refresh": self._refresh, "expires_at": self._expires_at}

    async def login(self, msisdn: str | None = None, password: str | None = None):
        """OAuth password grant. Пароль абонента — из аргумента или env STAND_SUB_PASSWORD."""
        if self._denied is not None:
            raise self._denied
        if self._external:
            raise StandError("токен сессии недействителен: откройте чат заново", 10120, 401)
        if msisdn:
            self._msisdn = msisdn
        user = re.sub(r"\D", "", self._msisdn)[-10:]
        pwd = password if password is not None else os.environ.get("STAND_SUB_PASSWORD", "")
        self._cache.clear()
        await self._oauth({"grant_type": "password", "username": user, "password": pwd})

    async def _refresh_token(self):
        if self._denied is not None:
            raise self._denied
        if self._external:
            raise StandError("токен сессии истёк: откройте чат заново", 10120, 401)
        if not self._refresh:
            return await self.login()
        try:
            await self._oauth({"grant_type": "refresh_token", "refresh_token": self._refresh})
        except StandError as e:
            if isinstance(e, StandHandoff):
                raise
            await self.login()

    async def _relogin(self):
        await self._refresh_token()

    # ---- чтение ----
    async def get_profile(self) -> dict:
        hit = self._cache.get("profile")
        if hit is not None and time.monotonic() - hit[0] < profile_ttl():
            self.calls.append({"method": "profile", "latency_ms": 0, "cache_hit": True})
            self._on_event("tool_result", {"method": "profile", "latency_ms": 0, "cache_hit": True})
            return hit[1]
        data = await self._request("GET", "/profile", name="profile")
        self._cache["profile"] = (time.monotonic(), data)
        return data

    def _guard_readonly(self, name: str):
        """STAND_READONLY=1: действия не уходят на стенд; причина — в событии tool_result (видно в панели отладки)."""
        if name in ACTION_METHODS and readonly():
            msg = f"STAND_READONLY=1: действие {name} не вызывается (режим только чтения)"
            self._on_event("tool_result", {"method": name, "latency_ms": 0, "cache_hit": False, "status": 0,
                                           "readonly": True, "error": msg})
            raise StandReadOnly(msg)

    def reset_cache(self):
        self._cache.clear()

    async def get_billing(self) -> Billing:
        return adapt_billing(await self.get_profile())

    async def get_tariff_status(self) -> Tariff:
        return adapt_tariff(await self.get_profile())

    async def get_owner(self) -> dict:
        return (await self.get_profile())["owner"]

    async def get_detalization(self, date_from: str | None = None, date_to: str | None = None) -> dict:
        """Стенд отдаёт детализацию без периода; аргументы оставлены для совместимости."""
        d = (await self.get_profile())["detalization"]
        out = {"categories": d.get("categories", []), "operations": []}
        for o in d.get("operations", []):
            out["operations"].append({**o, "date": parse_date(o.get("date")), "price": dec(o.get("price", 0))})
        return out

    async def search_kb(self, q: str | None = None, limit: int = 5, query: str | None = None) -> list:
        q = q if q is not None else query
        r = await self._request("GET", "/kb/search", name="search_kb", params={"q": q, "limit": limit})
        return r.get("results", [])

    async def handoff(self, summary: str, question: str | None = None, checked: list | None = None,
                      intent: str | None = None) -> dict:
        body = {"summary": summary[:4000]}
        if question:
            body["question"] = question
        if checked:
            body["checked"] = [str(c) for c in checked]
        if intent:
            body["intent"] = intent
        return await self._request("POST", "/handoff", name="handoff_to_operator", json=body)

    async def handoff_to_operator(self, summary: str, question: str | None = None,
                                  checked: list | None = None, intent: str | None = None) -> dict:
        return await self.handoff(summary, question, checked, intent)

    # ---- действия: только из обработчиков /action/start и /action/confirm ----
    async def request_action(self, service_id: int, op: str) -> str:
        """POST /services/check -> query_id. Код уходит абоненту в SMS; сам по себе ничего не меняет."""
        if op not in ("activate", "deactivate") or not whitelist.is_allowed(op, service_id):
            raise ActionNotAllowed(f"{op} {service_id}")
        self._guard_readonly("check_service_available")
        sid = int(service_id)
        a = (await self.get_billing()).available.get(sid)
        if a is not None and not a.get("can_activate" if op == "activate" else "can_deactivate"):
            raise ActionNotAllowed(f"{op} {sid}: стенд не разрешает для абонента")
        r = await self._request("POST", "/services/check", name="check_service_available",
                                json={"service_id": sid, "action": op})
        qid = next((r[k] for k in QUERY_ID_KEYS if isinstance(r, dict) and r.get(k) not in (None, "", [], {})), None) \
            if isinstance(r, dict) else None
        if isinstance(qid, (dict, list, bool)):
            qid = None
        if qid is None:
            keys = sorted(r) if isinstance(r, dict) else type(r).__name__
            self._on_event("tool_result", {"method": "check_service_available", "latency_ms": 0, "cache_hit": False,
                                           "error": f"в ответе check нет query_id; ключи ответа: {keys}"})
            raise CheckParseError(f"в ответе check нет query_id (ключи: {keys})")
        self._pending[str(qid)] = (op, sid)
        return str(qid)

    async def confirm_action(self, query_id: str, sms_code: str) -> dict:
        """POST /services/confirm. Без кода от абонента и выданного query_id невозможен."""
        code = str(sms_code or "").strip()
        if not code:
            raise ActionNotAllowed("sms code required")
        self._guard_readonly("confirm_service")
        if str(query_id) not in self._pending:
            raise ActionNotAllowed("unknown query_id")
        r = await self._request("POST", "/services/confirm", name="confirm_service",
                                json={"query_id": str(query_id), "verify_code": code})
        self._pending.pop(str(query_id), None)
        self.reset_cache()
        return r

    # совместимость со старым интерфейсом
    async def check_service_available(self, action: str, service_code) -> dict:
        qid = await self.request_action(service_code, action)
        return {"available": True, "query_id": qid}

    async def activate_service(self, service_code, sms_code: str) -> dict:
        return await self._change("activate", service_code, sms_code)

    async def deactivate_service(self, service_code, sms_code: str) -> dict:
        return await self._change("deactivate", service_code, sms_code)

    async def _change(self, action: str, service_code, sms_code: str) -> dict:
        if not whitelist.is_allowed(action, service_code):
            raise ActionNotAllowed(f"{action} {service_code}")
        if not sms_code or not str(sms_code).strip():
            raise ActionNotAllowed("sms code required")
        sid = int(service_code)
        qid = next((q for q, v in reversed(list(self._pending.items())) if v == (action, sid)), None)
        if qid is None:
            raise StandError("действие не запрошено (нет query_id)")
        return await self.confirm_action(qid, sms_code)

    async def mock_sms_code(self) -> str | None:
        """Только мок: код последнего SMS для панели отладки (GET /_sms/{msisdn}). На настоящем стенде такого пути нет."""
        try:
            r = await self._http.get(f"/_sms/{self._msisdn[-10:]}")
            return (r.json() or {}).get("code") if r.status_code == 200 else None
        except Exception:
            return None

    async def payment_link(self, amount: Decimal) -> str:
        amount = Decimal(str(amount)).quantize(Decimal("0.01"))
        if amount < 1:
            raise ActionNotAllowed("amount must be >= 1")
        self._guard_readonly("payment_link")
        left = (await self.get_billing()).payment_left
        if left is not None and amount > left:
            raise ActionNotAllowed(f"amount over payment limit (left {left})")
        r = await self._request("POST", "/payment/link", name="payment_link", json={"amount": float(amount)})
        self.reset_cache()   # баланс и лимит изменятся после оплаты по ссылке
        url = next((r[k] for k in URL_KEYS if isinstance(r, dict) and isinstance(r.get(k), str) and r[k].strip()), None)
        if not url:
            raise StandError("в ответе payment/link нет ссылки", None)
        url = url.strip()
        if not re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*://", url):   # относительная ссылка -> на хост стенда, не на наш
            base = os.environ.get("STAND_URL") or str(self._http.base_url)
            url = urljoin(base.rstrip("/") + "/", url)
        return url
