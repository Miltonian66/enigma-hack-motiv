"""Шина событий: на диалог история + asyncio.Queue на каждого SSE-слушателя."""
import asyncio
import time
from dataclasses import dataclass, field

from app.cost import DialogCost

AUD_USER = {"user", "user+debug", "both"}


@dataclass
class Channel:
    seq: int = 0
    history: list = field(default_factory=list)
    queues: list = field(default_factory=list)
    t0: float = field(default_factory=time.time)
    cost: DialogCost = field(default_factory=DialogCost)   # стоимость диалога: считается по событиям шины


class Bus:
    def __init__(self):
        self.ch: dict = {}

    def open(self, dialog_id: str):
        self.ch.setdefault(dialog_id, Channel())

    def publish(self, dialog_id: str, type_: str, payload: dict, audience: str = "debug",
                stage: str | None = None, latency_ms: int | None = None) -> dict:
        c = self.ch.setdefault(dialog_id, Channel())
        c.seq += 1
        ev = {"ts": int(time.time() * 1000), "dialog_id": dialog_id, "seq": c.seq, "type": type_,
              "audience": audience, "stage": stage, "payload": payload, "latency_ms": latency_ms}
        c.history.append(ev)
        c.cost.observe(type_, payload, latency_ms)
        for q in c.queues:
            q.put_nowait(ev)
        return ev

    def cost(self, dialog_id: str) -> DialogCost:
        return self.ch.setdefault(dialog_id, Channel()).cost

    def subscribe(self, dialog_id: str) -> asyncio.Queue:
        c = self.ch[dialog_id]
        q: asyncio.Queue = asyncio.Queue()
        for ev in c.history:
            q.put_nowait(ev)
        c.queues.append(q)
        return q

    def unsubscribe(self, dialog_id: str, q):
        c = self.ch.get(dialog_id)
        if c and q in c.queues:
            c.queues.remove(q)

    def history(self, dialog_id: str) -> list:
        return list(self.ch[dialog_id].history) if dialog_id in self.ch else []

    def drop(self, dialog_id: str):
        self.ch.pop(dialog_id, None)


def visible(ev: dict, debug: bool) -> bool:
    return debug or ev["audience"] in AUD_USER


bus = Bus()
