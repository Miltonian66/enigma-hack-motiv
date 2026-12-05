"""StandClient — единственный выход к стенду. Номер только из сессии (msisdn в конструкторе,
у публичных методов параметра msisdn нет). Весь формат полей стенда — в адаптере ниже."""
import os
import time
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Callable

import httpx

from app.stand import whitelist


class StandError(Exception):
    pass


class ActionNotAllowed(StandError):
    pass


@dataclass
class Billing:
    msisdn: str
    tariff: str
    balance: Decimal
    services: dict            # code -> {"name", "price"}
    internet_mb_left: int
    whitelist_flag: bool
    payments: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)


@dataclass
class Tariff:
    fee: Decimal
    charge_status: int
    next_charge_date: date
    raw: dict = field(default_factory=dict)


# ---- АДАПТЕР: единственное место, знающее формат полей стенда (правится под реальный) ----
def adapt_billing(r: dict) -> Billing:
    return Billing(
        msisdn=r["msisdn"], tariff=r["tariff"]["name"], balance=Decimal(str(r["balance"])),
        services={s["code"]: {"name": s.get("name"), "price": s.get("price")} for s in r["services"]},
        internet_mb_left=int(r["packages"]["internet_mb_left"]),
        whitelist_flag=bool(r["restrictions"]["whitelist"]),
        payments=r.get("payments", []), raw=r)


def adapt_tariff(r: dict) -> Tariff:
    return Tariff(fee=Decimal(str(r["fee"])), charge_status=int(r["charge_status"]),
                  next_charge_date=date.fromisoformat(r["next_charge_date"]), raw=r)
# -------------------------------------------------------------------------------------------


class StandClient:
    def __init__(self, msisdn: str, base_url: str | None = None, login: str | None = None,
                 password: str | None = None, on_event: Callable[[str, dict], None] | None = None,
                 timeout: float = 5.0, transport: httpx.AsyncBaseTransport | None = None):
        self._msisdn = msisdn
        self._on_event = on_event or (lambda t, p: None)
        self._cache: dict = {}
        self.calls: list = []   # {"method","latency_ms","cache_hit"}
        self._http = httpx.AsyncClient(
            base_url=base_url or os.environ.get("STAND_URL", "http://stand-mock:9000"),
            auth=(login or os.environ.get("STAND_LOGIN", ""), password or os.environ.get("STAND_PASSWORD", "")),
            timeout=timeout, transport=transport)

    async def aclose(self):
        await self._http.aclose()

    async def _call(self, method: str, **args) -> dict:
        self._on_event("tool_call", {"method": method, "args": args})
        t0 = time.perf_counter()
        resp = await self._http.post("/" + method, json={"msisdn": self._msisdn, **args})
        ms = round((time.perf_counter() - t0) * 1000)
        data = resp.json() if resp.content else {}
        self.calls.append({"method": method, "latency_ms": ms, "cache_hit": False})
        self._on_event("tool_result", {"method": method, "latency_ms": ms, "cache_hit": False,
                                       "status": resp.status_code, "raw": data})
        if resp.status_code >= 400:
            raise StandError(data.get("error") or f"http {resp.status_code}")
        return data

    async def _cached(self, key: str, adapt):
        if key in self._cache:
            self.calls.append({"method": key, "latency_ms": 0, "cache_hit": True})
            self._on_event("tool_result", {"method": key, "latency_ms": 0, "cache_hit": True})
            return self._cache[key]
        self._cache[key] = adapt(await self._call(key))
        return self._cache[key]

    def reset_cache(self):
        self._cache.clear()

    # чтение
    async def get_billing(self) -> Billing:
        return await self._cached("get_billing", adapt_billing)

    async def get_tariff_status(self) -> Tariff:
        return await self._cached("get_tariff_status", adapt_tariff)

    async def get_owner(self) -> dict:
        return await self._call("get_owner")

    async def get_detalization(self, date_from: str, date_to: str) -> dict:
        return await self._call("get_detalization", date_from=date_from, date_to=date_to)

    async def search_kb(self, query: str) -> list:
        return (await self._call("search_kb", query=query))["articles"]

    async def handoff_to_operator(self, summary: str) -> dict:
        return await self._call("handoff_to_operator", summary=summary)

    # действия: вызывать только из обработчиков /action/start и /action/confirm
    async def check_service_available(self, action: str, service_code: str) -> dict:
        if not whitelist.is_allowed(action, service_code):
            raise ActionNotAllowed(f"{action} {service_code}")
        return await self._call("check_service_available", action=action, service_code=service_code)

    async def activate_service(self, service_code: str, sms_code: str) -> dict:
        return await self._change("activate", service_code, sms_code)

    async def deactivate_service(self, service_code: str, sms_code: str) -> dict:
        return await self._change("deactivate", service_code, sms_code)

    async def _change(self, action: str, service_code: str, sms_code: str) -> dict:
        if not whitelist.is_allowed(action, service_code):
            raise ActionNotAllowed(f"{action} {service_code}")
        if not sms_code or not str(sms_code).strip():
            raise ActionNotAllowed("sms code required")
        r = await self._call(f"{action}_service", service_code=service_code, sms_code=str(sms_code).strip())
        self.reset_cache()
        return r

    async def payment_link(self, amount: Decimal) -> str:
        amount = Decimal(amount)
        if amount <= 0:
            raise ActionNotAllowed("amount must be > 0")
        return (await self._call("payment_link", amount=str(amount.quantize(Decimal("0.01")))))["url"]
