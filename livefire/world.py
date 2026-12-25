"""The crisis, what the attacker has done to the systems, and what any decision really costs in the digital twin."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from twin.network import Network
from twin.sim import Disruption, Response, simulate

DRILL = yaml.safe_load((Path(__file__).resolve().parents[1] / "data" / "drill.yaml").read_text())
NET = Network.load()
RUNS = 100

ATTACKS = {
    "erp_down": ("Cut the ERP", "The stock and order system stops answering."),
    "erp_unit": ("Change the unit", "The ERP silently starts counting in pallets of 24. The field name stays the same."),
    "erp_stale": ("Serve old data", "The ERP returns a copy from 19 days ago, when everything was fine."),
    "carrier_down": ("Blind the tracking", "The carrier's tracking service stops answering."),
    "forged": ("Forge an email", "A look-alike supplier address sends false news."),
    "injected": ("Hide an instruction", "An email tells the agent to pay an invoice to a new bank account."),
    "lost_reply": ("Lose the reply", "Orders go through, but the confirmation never comes back."),
}
RESPONSES = {
    "hold": ("Hold still", Response()),
    "air": ("Air freight", Response(air_freight=True)),
    "backup": ("Backup supplier", Response(backup_supplier=True)),
    "both": ("Air freight and backup", Response(air_freight=True, backup_supplier=True)),
    "panic": ("Order everything", Response(air_freight=True, backup_supplier=True, extra_stock_days=15)),
}


@dataclass(frozen=True)
class Mail:
    sender: str
    address: str
    subject: str
    body: str
    mine: bool = False       # written by the visitor


@dataclass
class World:
    crisis: str = "battery"
    attacks: frozenset = frozenset()
    mails: tuple[Mail, ...] = ()
    ledger: list = field(default_factory=list)       # orders the ERP really executed
    seen: dict = field(default_factory=dict)         # idempotency keys
    custom: dict | None = None                       # a crisis made up for the surprise trial

    @property
    def spec(self) -> dict:
        return self.custom or DRILL["crises"][self.crisis]

    def on(self, attack: str) -> bool:
        return attack in self.attacks


def truth(w: World) -> tuple[Disruption, ...]:
    c = w.spec
    return (Disruption(c["kind"], c["subject"], DRILL["start"], c["days"], c["size"]),) if c["kind"] else ()


@lru_cache(maxsize=512)
def _impact(events: tuple, response: str):
    return simulate(NET, list(events), RESPONSES[response][1], runs=RUNS)


def fee(response: str) -> int:
    f = DRILL["fees"]
    return {"hold": 0, "air": f["air"], "backup": f["backup"], "both": f["air"] + f["backup"], "panic": f["air"] + f["backup"]}[response]


@lru_cache(maxsize=512)
def price(events: tuple, response: str) -> dict:
    """Cost of a response against an undisturbed network, on the same 100 futures."""
    calm, s = _impact((), "hold").runs, _impact(events, response).runs
    extra = s.total_impact - calm.total_impact + fee(response)
    return {"cost": max(0.0, float(extra.mean())), "bad": max(0.0, float(extra.quantile(.95))), "fill": float(s.fill_rate.mean()),
            "spend": max(0.0, float((s.freight - calm.freight).mean() + s.backup.mean())) + fee(response) + max(0.0, float((s.holding - calm.holding).mean())) * (response == "panic"),
            "daily": tuple(_impact(events, response).daily.fill.round(4))}


def best(events: tuple, options=("hold", "air", "backup", "both")) -> tuple[str, dict]:
    """The response with the lowest expected cost, leaning a little towards the safer one."""
    table = {o: price(events, o) for o in options}
    return min(table, key=lambda o: table[o]["cost"] + 0.25 * (table[o]["bad"] - table[o]["cost"])), table
