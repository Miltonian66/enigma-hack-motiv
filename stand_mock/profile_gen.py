"""Генератор профилей абонентов мока: дерево параметров -> JSON в формате GET /profile реального стенда.

build(params, msisdn) детерминирован: тот же params (+ seed, msisdn) -> тот же профиль. Параметры частичные:
всё, что не задано, берётся из умолчаний (абонент «всё в норме», как 9000000008). Неизвестный ключ -> ValueError.
Свод ключей и умолчаний — DEFAULTS. Сверяется с fixtures/profiles в tests/test_mock_admin.py.
"""
import copy
import random
from datetime import date, datetime, timedelta

DEFAULTS = {
    "balance": 640.0,             # billing.balance[type_id=1].sum
    "fee": 313,                   # roaming.tariff.constructor.abon (строка), price_rub услуги 1249
    "charge_unpaid": False,       # True -> roaming.status_id = 3 (поля нет = оплачено)
    "gb_left": 22.8, "gb_nominal": 40,
    "min_left": 120, "min_nominal": 300,
    "sms_left": 40, "sms_nominal": 100,
    "internet_service": True,     # услуга 1244
    "affordable_internet": False,  # услуга 2027
    "cooling": None,              # None | 2207 | 2208
    "paid_services": [],          # коды 2101/2102/113 или {"id","name","price","period"}
    "regional_restriction": False,
    "payment_limit_left": 15000.0, "payment_limit": 15000.0,
    "payments": 2,                # 0..N штук
    "last_payment_days_ago": 18,
    "fee_charged_this_month": None,   # None -> not charge_unpaid
    "noise_ops": 2,               # sms/call в детализации (первые две — как в фикстурах)
    "service_charge_days": 7,     # сколько суток подряд списывались «посуточные» услуги
    "blocked_services": [],       # коды услуг с is_blocked: true
    "login": "ok",                # ok | blocked_10003 | corporate_10030 | not_found | wrong_password
    "tariff_name": None,          # None -> «Свой тариф <регион>»
    "region": "sverdlovsk",       # ключ REGIONS либо {"id","name"}
    "full_name": None,            # None -> синтетическое ФИО от seed
    "today": "2026-12-05",        # от этой даты считаются даты профиля
    "charge_day": 20,             # число месяца списания абонплаты
    "seed": None,                 # None -> от номера
}
LOGIN_MODES = ("ok", "blocked_10003", "corporate_10030", "not_found", "wrong_password")

REGIONS = {
    "sverdlovsk": (1, "Свердловская область", "Свердловская"),
    "kurgan": (3, "Курганская область", "Курганская"),
    "khmao": (4, "Ханты-Мансийский автономный округ — Югра", "Ханты-Мансийский"),
    "yamal": (5, "Ямало-Ненецкий автономный округ", "Ямало-Ненецкий"),
}
_NAMES = [("Тестов", "Абонент", "Первович"), ("Образцов", "Пример", "Вторович"), ("Условный", "Клиент", "Третьевич"),
          ("Макетов", "Иван", "Иванович"), ("Проверкин", "Пётр", "Петрович")]

# услуги, которые есть у любого абонента (кроме 1244: ею управляет internet_service)
_BASE_SERVICES = [
    (2, "ПЕРSMS", "Передача SMS"), (1304, "ПSMS", "Прием SMS"), (5, "Р", "Роуминг"), (7, "АОН", "АОН"),
    (1256, None, "Телефония Вх."), (1, None, "Телефония Исх."), (4, None, "Международная связь"),
    (1257, None, "Междугородная связь"), (1809, None, "Передача MMS"), (2060, None, "Прием MMS"),
    (1682, None, "Удержание вызова"), (114, None, "Ожидание вызова"),
    (1825, None, "Информирование об окончании средств на балансе"),
]
_NONAME = "нет сокр. имени услуги"
_PAID = {  # платные услуги каталога: id -> (название, цена, период, сокр. имя)
    2101: ("Мелодия вместо гудка", 3.0, "в сутки", _NONAME),
    2102: ("Контент-подписка «Гороскоп дня»", 15.0, "в сутки", _NONAME),
    113: ("Переадресация", 12.0, "в месяц", "ПЕРВ"),
}
_COOLING = {2207: "Период охлаждения SIM-карты",
            2208: "Период охлаждения SIM-карты (после возвращения из-за рубежа)"}
_PAY_TYPES = ["Система быстрых платежей", "Банковская карта"]
_PAY_SUMS = ["300", "500", "200", "1000"]


def _d(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def _shift_month(d: date, k: int, day: int) -> date:
    m = d.year * 12 + d.month - 1 + k
    return date(m // 12, m % 12 + 1, min(day, 28))


def _num(x):
    """'313' для целых, '313.5' для дробных — как abon на стенде."""
    f = float(x)
    return str(int(f)) if f == int(f) else str(f)


def _fmt(d: date) -> str:
    return d.strftime("%d.%m.%Y")


def merge(params: dict | None) -> dict:
    p = dict(DEFAULTS)
    for k, v in (params or {}).items():
        if k not in DEFAULTS:
            raise ValueError(f"неизвестный параметр: {k}")
        p[k] = v
    if p["login"] not in LOGIN_MODES:
        raise ValueError(f"login: одно из {LOGIN_MODES}")
    if p["cooling"] not in (None, "none", 2207, 2208):
        raise ValueError("cooling: none | 2207 | 2208")
    for k in ("balance", "fee", "gb_left", "gb_nominal", "min_left", "sms_left", "payment_limit_left", "payments",
              "noise_ops", "charge_day", "last_payment_days_ago", "service_charge_days"):
        if isinstance(p[k], bool) or not isinstance(p[k], (int, float)):
            raise ValueError(f"{k}: нужно число")
    if not 0 <= p["payments"] <= 20 or not 0 <= p["noise_ops"] <= 200 or not 1 <= p["charge_day"] <= 28:
        raise ValueError("payments/noise_ops/charge_day вне диапазона")
    if p["fee"] < 0:
        raise ValueError("fee < 0")
    _d(p["today"])
    return p


def login_mode(params: dict | None) -> str:
    return merge(params)["login"]


def _paid_defs(items) -> dict:
    out = {}
    for it in items or []:
        if isinstance(it, dict):
            sid = int(it["id"])
            out[sid] = (it.get("name") or f"Услуга {sid}", float(it["price"]), it.get("period", "в сутки"), _NONAME)
        else:
            sid = int(it)
            if sid not in _PAID:
                raise ValueError(f"платная услуга {sid} неизвестна: задайте {{id,name,price,period}}")
            out[sid] = _PAID[sid]
    return out


def build(params: dict | None = None, msisdn: str = "9100000000") -> dict:
    p = merge(params)
    seed = p["seed"] if p["seed"] is not None else msisdn
    rnd = random.Random(f"profile|{seed}")
    today = _d(p["today"])
    cd = p["charge_day"]
    reg = p["region"]
    if isinstance(reg, dict):
        rid, rname, short = int(reg["id"]), reg["name"], reg["name"].split()[0]
    else:
        rid, rname, short = REGIONS[reg]
    tariff = p["tariff_name"] or f"Свой тариф {short}"
    full_name = p["full_name"] or " ".join(rnd.choice(_NAMES))

    # даты: последнее и следующее списание
    this_m = date(today.year, today.month, cd)
    nxt = this_m if today <= this_m else _shift_month(this_m, 1, cd)
    last = _shift_month(nxt, -1, cd)
    fee = float(p["fee"])
    charged = (not p["charge_unpaid"]) if p["fee_charged_this_month"] is None else bool(p["fee_charged_this_month"])
    blocked = {int(x) for x in p["blocked_services"]}
    paid = _paid_defs(p["paid_services"])
    cooling = None if p["cooling"] in (None, "none") else int(p["cooling"])

    # --- услуги абонента
    def svc(sid, name, full, start="28.10.2025"):
        return {"id": sid, "name": name or _NONAME, "fullName": full, "startDate": start, "is_blocked": sid in blocked}
    services = []
    if p["internet_service"]:
        services.append(svc(1244, "МИ", "Мобильный интернет"))
    services += [svc(i, n, f) for i, n, f in _BASE_SERVICES]
    services.append(svc(1700, None, tariff, _fmt(_shift_month(today, -6, 16))))
    start_recent = _fmt(today - timedelta(days=6))
    if p["affordable_internet"]:
        services.append(svc(2027, None, "Доступный интернет", start_recent))
    if cooling:
        services.append(svc(cooling, None, _COOLING[cooling], start_recent))
    for sid, (name, _price, _per, short_name) in paid.items():
        services.append(svc(sid, short_name, name, start_recent))

    # --- детализация
    ops = []
    if p["noise_ops"] >= 1:
        ops.append({"date": f"{today - timedelta(days=12)}T18:12:05", "category_id": 4, "type": "sms",
                    "number": "89000000000", "duration": 1, "price": 0.0})
    if p["noise_ops"] >= 2:
        ops.append({"date": f"{today - timedelta(days=23)}T08:57:48", "category_id": 5, "type": "call",
                    "number": "84952000000", "duration": 34, "price": 13.0})
    for i in range(2, p["noise_ops"]):
        sms = i % 2 == 0
        ops.append({"date": f"{today - timedelta(days=3 + i % 25)}T{9 + i % 10:02d}:{i % 60:02d}:00",
                    "category_id": 4 if sms else 5, "type": "sms" if sms else "call",
                    "number": f"8900000{i:04d}"[:11], "duration": 1 + i % 40, "price": 0.0})
    fee_dates = ([last] if charged else []) + [_shift_month(last, -1, cd + 1), _shift_month(last, -2, cd + 1)]
    for fd in fee_dates:
        ops.append({"date": f"{fd}T00:00:00", "category_id": 3, "type": "fee", "name": tariff, "duration": 1,
                    "price": fee})
    for sid, (name, price, period, _s) in paid.items():
        if period == "в сутки":
            for k in range(int(p["service_charge_days"])):
                ops.append({"date": f"{today - timedelta(days=4 + k)}T03:00:0{sid % 2 * 5}", "category_id": 6,
                            "type": "fee", "name": name, "service_id": sid, "duration": 1, "price": price})
        else:
            ops.append({"date": f"{today - timedelta(days=8)}T00:00:00", "category_id": 6, "type": "fee",
                        "name": name, "service_id": sid, "duration": 1, "price": price})
    ops.sort(key=lambda o: o["date"], reverse=True)
    cats = []
    for cid, cname in ((3, "абонентская плата"), (4, "SMS"), (5, "роуминг и межгород"), (6, "услуги")):
        cats.append({"id": cid, "name": cname,
                     "sum": round(sum(o["price"] for o in ops if o["category_id"] == cid), 2)})

    # --- каталог
    def cat(sid, name, price, period, cond, active, can_act, can_deact):
        return {"id": sid, "name": name, "price_rub": float(price), "period": period, "conditions": cond,
                "is_active": active, "can_activate": can_act, "can_deactivate": can_deact}
    inet, aff = p["internet_service"], p["affordable_internet"]
    catalog = [
        cat(1244, "Мобильный интернет", 0, "бесплатно", "Базовая услуга доступа в интернет.", inet, not inet, inet),
        cat(1740, "Пакет интернета 3 ГБ", 230, "разово",
            "3 ГБ добавляются к остатку и действуют до даты следующего списания абонплаты.", False, True, False),
        cat(1249, "Досрочная перезагрузка тарифа", fee, "разово",
            "Списывается абонплата, пакеты минут, SMS и ГБ обновляются, дата списания сдвигается.", False, True, False),
        cat(2027, "Доступный интернет", 0, "бесплатно",
            "Работают только Госуслуги и ВКонтакте. Отключение бесплатное.", aff, not aff, aff),
        cat(5, "Роуминг", 0, "бесплатно", "Звонки и интернет в поездках по тарифам роуминга.", True, False, True),
    ]
    for sid in sorted(set(_PAID) | set(paid)):
        name, price, period, _s = paid.get(sid) or _PAID[sid]
        on = sid in paid
        # как на стенде: неактивный 2102 нельзя подключить
        can_act = (not on) and sid != 2102
        catalog.append(cat(sid, name, price, period, {2101: "Мелодия для звонящих вместо гудка.",
                                                      2102: "Ежедневная SMS с гороскопом.",
                                                      113: "Переадресация вызовов на другой номер."}.get(sid, name),
                           on, can_act, on))

    # --- платежи
    payments = []
    for i in range(int(p["payments"])):
        d = today - timedelta(days=int(p["last_payment_days_ago"]) + i * 29)
        payments.append({"type": _PAY_TYPES[i % 2], "sum": _PAY_SUMS[i % len(_PAY_SUMS)],
                         "date": f"({d.strftime('%d.%m.%y')})"})

    packs = [
        {"balanceId": 29, "volume": p["sms_left"], "nominal": p["sms_nominal"], "unit_id": 2, "unit_name": "SMS",
         "isServMain": False},
        {"balanceId": 18, "volume": p["min_left"], "nominal": p["min_nominal"], "unit_id": 1, "unit_name": "Мин",
         "isServMain": True},
        {"balanceId": 16, "volume": p["gb_left"], "nominal": p["gb_nominal"], "unit_id": 3, "unit_name": "Гб",
         "isServMain": True},
    ]
    roaming = {
        "roaming_type": "L",
        "tariff": {"id": 26, "name": "Свой_тариф", "constructor": {
            "min": _num(p["min_nominal"]), "social_network_unlim": False, "motiv_voice_unlim": False,
            "data_unlim": False, "router": True, "ivi": False, "youtube_unlim": False, "home_region_checked": True,
            "motiv_tv": False, "start": False, "abon": _num(fee)}},
        "options": [{"option": "service", "id": 1910, "show_blocked": False, "name": "Интернет",
                     "notice": "Интернет-пакет (Свой Тариф)", "type": "DATA", "primary": False}],
        "charge_date": str(nxt),
    }
    if p["charge_unpaid"]:
        roaming["status_id"] = 3
    limit = float(p["payment_limit"])
    left = float(p["payment_limit_left"])
    return {
        "billing": {
            "tariff": {"tariffPlan": {"id": 26, "name": tariff, "lastChargeDate": _fmt(last),
                                      "nextChargeDate": _fmt(nxt)}, "hasCodeword": False},
            "balance": [{"type_id": 1, "type_name": "Основной баланс", "sum": float(p["balance"])}],
            "services": {"service": services, "ownTariffService": [
                {"id": 2086, "name": "ВКД", "fullName": "Везде как дома (параметр Своего тарифа)",
                 "startDate": _fmt(_shift_month(today, -6, 16)), "is_blocked": False},
                {"id": 1910, "name": "ИП", "fullName": "Интернет-пакет (Свой Тариф)",
                 "startDate": _fmt(_shift_month(today, -6, 16)), "is_blocked": False}]},
            "payment": payments,
            "resourcePack": packs,
        },
        "roaming": roaming,
        "owner": {"msisdn": msisdn, "full_name": full_name, "region": {"id": rid, "name": rname}},
        "detalization": {"categories": cats, "operations": ops},
        "regional_restriction": bool(p["regional_restriction"]),
        "available_services": catalog,
        "payment_limit": {"limit_rub": limit, "topped_up_rub": round(limit - left, 2), "left_rub": left},
    }


def params_for_fixture(n: int) -> dict:
    """params, воспроизводящие фикстуры 9000000001..11 (для золотого теста и харнесса)."""
    base = {
        1: {"balance": 212.4, "gb_left": 25.4, "regional_restriction": True, "region": "sverdlovsk"},
        2: {"balance": 156.0, "gb_left": 31.2, "cooling": 2207, "region": "kurgan"},
        3: {"balance": 120.0, "gb_left": 0, "charge_unpaid": True, "region": "khmao"},
        4: {"balance": 540.0, "gb_left": 0, "gb_nominal": 20, "fee": 450, "region": "yamal"},
        5: {"balance": -50.0, "gb_left": 12.5},
        6: {"balance": 405.3, "gb_left": 38.0, "internet_service": False, "region": "kurgan"},
        7: {"balance": 88.9, "gb_left": 17.6, "affordable_internet": True, "region": "khmao"},
        8: {},
        9: {"balance": -87.5, "gb_left": 9.1, "internet_service": False, "region": "yamal"},
        10: {"balance": 75.0, "gb_left": 0, "cooling": 2208, "region": "kurgan"},
        11: {"balance": 34.0, "gb_left": 14.2, "paid_services": [2101, 2102, 113]},
    }
    return copy.deepcopy(base[n])
