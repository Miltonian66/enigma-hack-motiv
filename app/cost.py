"""Стоимость диалога: токены из usage каждого вызова LLM × цены app/pricing.py + вызовы стенда (0 ₽) + вычисления (расчёт).

Счётчик живёт в канале шины (app/bus.py) и подслушивает события, которые и так публикуются:
  normalize     -> начало хода (запоминаем CPU-время процесса);
  llm_response  -> токены вход/выход, модель, шаг (из usage ответа);
  tool_result   -> вызов стенда (если не из кэша): тариф 0.
Итог хода приходит событием `cost` (audience user+debug) из router._publish; разбивка по шагам — событие `cost_steps` (debug).
Цена модели не известна (None в pricing) -> вызов в сумму не входит, price_known=false.
"""
import time

from app import pricing


def fmt_rub(v: float | None) -> str:
    """0,12 ₽; от 0,1 ₽ — 2 знака, до 0,1 — 3, до 0,001 — 4, меньше 0,0001 — «<0,0001»; None — «—»."""
    if v is None:
        return "—"
    if 0 < v < 0.0001:
        return "<0,0001 ₽"
    s = f"{v:.2f}" if v >= 0.1 or v == 0 else f"{v:.3f}" if v >= 0.001 else f"{v:.4f}"
    return s.replace(".", ",") + " ₽"


class DialogCost:
    def __init__(self):
        self.turn = 0
        self.steps: list[dict] = []        # все шаги диалога
        self._cpu0: float | None = None
        self.models: list[str] = []

    # --- подслушивание шины
    def observe(self, type_: str, payload: dict, latency_ms: int | None = None) -> None:
        if type_ == "normalize":
            self.turn += 1
            self._cpu0 = time.process_time()
        elif type_ == "llm_response":
            self._llm(payload or {}, latency_ms)
        elif type_ == "tool_result":
            p = payload or {}
            if p.get("cache_hit"):
                return
            self.steps.append({"turn": self.turn, "kind": "stand", "step": "Вызов стенда: " + str(p.get("method") or "?"),
                               "model": None, "tokens_in": 0, "tokens_out": 0, "rub": 0.0, "label": pricing.STAND.label,
                               "latency_ms": p.get("latency_ms")})

    def _llm(self, p: dict, latency_ms) -> None:
        tin, tout, tot = p.get("tokens_in"), p.get("tokens_out"), p.get("tokens")
        model = p.get("model")
        if p.get("failed") and tot is None:
            rub, label = 0.0, "сбой вызова: usage нет, не считаем"
        else:
            rub, label = pricing.llm_cost(model, tin, tout, tot)
        if tin is None and tot is not None:
            tin = tot            # нет разбивки: все токены кладём во вход (в сумме токенов не теряются)
            tout = 0
        self.steps.append({"turn": self.turn, "kind": "llm", "step": p.get("step") or "LLM", "model": model,
                           "tokens_in": tin or 0, "tokens_out": tout or 0, "rub": rub, "label": label,
                           "latency_ms": latency_ms})
        if model:
            self.models.append(model)

    # --- итог хода
    def _compute_step(self) -> dict:
        cpu_s = max(0.0, time.process_time() - self._cpu0) if self._cpu0 is not None else 0.0
        return {"turn": self.turn, "kind": "compute", "step": "CPU/хостинг (классификатор C1, сценарии, сверка)",
                "model": None, "tokens_in": 0, "tokens_out": 0, "rub": cpu_s * pricing.rub_per_cpu_second(),
                "label": "расчёт", "cpu_s": round(cpu_s, 4)}

    def close_turn(self) -> dict:
        """Добавляет вычисления хода и возвращает payload события `cost`."""
        if not any(s["turn"] == self.turn and s["kind"] == "compute" for s in self.steps):
            self.steps.append(self._compute_step())
        return self.payload()

    def payload(self) -> dict:
        priced = [s for s in self.steps if s["rub"] is not None]
        known = all(s["rub"] is not None for s in self.steps)
        total = sum(s["rub"] for s in priced)
        last = sum(s["rub"] for s in priced if s["turn"] == self.turn)
        llm = [s for s in self.steps if s["kind"] == "llm"]
        return {"dialog_total_rub": round(total, 6), "last_turn_rub": round(last, 6),
                "tokens_in": sum(s["tokens_in"] for s in llm), "tokens_out": sum(s["tokens_out"] for s in llm),
                "llm_calls": len(llm), "model": self.models[-1] if self.models else None,
                "price_known": known, "turn": self.turn,
                "stand_calls": sum(1 for s in self.steps if s["kind"] == "stand"),
                "text": "стоимость диалога: " + ("" if known else "не меньше ") + fmt_rub(total)}

    def steps_payload(self) -> dict:
        return {"turn": self.turn, "steps": [dict(s) for s in self.steps],
                "pricing": {"host_rub_month": pricing.HOST_RUB_MONTH, "host_vcpu": pricing.HOST_VCPU, "note": pricing.HOST_NOTE}}
