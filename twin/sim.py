"""
The digital twin: a daily simulation of parts, production, finished goods and orders.

Vectorised over Monte Carlo runs, so 200 possible futures take well under a second. All scenarios use
the same random numbers, so a difference between two scenarios comes from the scenario and not from luck.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .network import Network


@dataclass(frozen=True)
class Disruption:
    kind: str                 # outage (supplier, plant or DC) | corridor_delay | demand_surge
    target: str
    start: int = 30
    days: int = 30
    size: float = 1.0         # outage: share of capacity lost; delay: extra days; surge: extra share of demand

    def active(self, t: int) -> bool:
        return self.start <= t < self.start + self.days


@dataclass(frozen=True)
class Response:
    air_freight: bool = False            # fly parts when cover gets low
    air_trigger_days: float = 6.0
    backup_supplier: bool = False        # qualified second source for a supplier in outage
    backup_ready_days: int = 10
    backup_share: float = 0.7
    extra_stock_days: float = 0.0        # standing buffer of parts
    label: str = "No response"


@dataclass
class Result:
    daily: pd.DataFrame                  # mean and 5-95% band per day
    runs: pd.DataFrame                   # one row per simulated future
    by_dc: pd.DataFrame
    cover: np.ndarray = field(repr=False, default=None)     # day x plant x part, median days of cover
    first_miss: int | None = None


def simulate(net: Network, disruptions: list[Disruption] = (), response: Response = Response(), days: int = 180, runs: int = 200,
             seed: int = 0, noise: bool = True, warmup: int = 60) -> Result:
    r, nP, nJ, nD = net.raw, len(net.plants), len(net.parts), len(net.dcs)
    T, margin = days + warmup, r["margin_per_unit"]
    rng = np.random.default_rng(seed)
    base = net.demand[None, None, :]
    if noise:
        week = rng.gamma(40, 1 / 40, (runs, T // 7 + 1, nD)).repeat(7, 1)[:, :T]
        dem = rng.poisson(base * week).astype(float)
        jitter = rng.gamma(2.0, 0.5, (runs, T, nP, nJ))                    # mean 1, skewed: ships are late more than early
    else:
        runs, dem, jitter = 1, np.broadcast_to(base, (1, T, nD)).astype(float).copy(), np.ones((1, T, nP, nJ))
    transit = np.array([[net.lanes[i][j]["transit"] for j in range(nJ)] for i in range(nP)])
    spread = np.array([[net.lanes[i][j]["spread"] for j in range(nJ)] for i in range(nP)])
    corridor = [[net.lanes[i][j]["corridor"] for j in range(nJ)] for i in range(nP)]
    cap = np.array([r["plants"][p]["capacity"] for p in net.plants], float)
    sup_cap = np.array([r["suppliers"][s]["capacity"] for s in net.supplier_of], float)
    part_cost = np.array([r["parts"][p]["cost"] for p in net.parts], float)
    premium = np.array([r["suppliers"][s]["backup_premium"] for s in net.supplier_of])
    D = net.plant_demand
    part_target = (transit + r["stock_days"]["parts"] + response.extra_stock_days) * D[:, None]
    fg_target = (net.out_days + r["stock_days"]["finished"] + 1) * net.demand

    maxlag = int(transit.max() + 80)
    pipe = np.zeros((runs, T + maxlag, nP, nJ))
    for i in range(nP):
        for j in range(nJ):
            pipe[:, :transit[i, j], i, j] = D[i]
    out = np.zeros((runs, T + int(net.out_days.max()) + 1, nD))
    for d in range(nD):
        out[:, :net.out_days[d], d] = net.demand[d]
    parts = np.repeat(((r["stock_days"]["parts"] + response.extra_stock_days) * D)[None, :, None], nJ, 2).repeat(runs, 0)
    in_transit = (transit * D[:, None])[None].repeat(runs, 0).astype(float)
    fg = np.repeat((r["stock_days"]["finished"] * net.demand)[None], runs, 0)
    fg_transit = np.repeat((net.out_days * net.demand)[None], runs, 0).astype(float)
    fill, lost = np.zeros((runs, days)), np.zeros((runs, days, nD))
    cost = {k: np.zeros(runs) for k in ("holding", "freight", "backup")}
    co2, air_units, cover = np.zeros(runs), np.zeros(runs), np.zeros((days, nP, nJ))
    ri = np.arange(runs)

    for t in range(T):
        day = t - warmup                                                    # disruptions are timed from the end of the warm-up
        live = [x for x in disruptions if x.active(day)]
        out_of = {x.target: x.size for x in live if x.kind == "outage"}
        slow = {x.target: x.size for x in live if x.kind == "corridor_delay"}
        surge = np.array([sum(x.size for x in live if x.kind == "demand_surge" and x.target in (d, "All")) for d in net.dcs])

        arrived = pipe[:, t]
        parts += arrived
        in_transit -= arrived
        fg += out[:, t]
        fg_transit -= out[:, t]

        # orders
        want = np.round(dem[:, t] * (1 + surge))
        dc_ok = np.array([1 - out_of.get(d, 0) for d in net.dcs])
        sold = np.minimum(want, np.floor(fg * dc_ok))
        fg -= sold

        # production: limited by capacity, the scarcest part and what the DCs need
        gap = np.maximum(fg_target * (1 + surge) - fg - fg_transit, 0)
        for i in range(nP):
            mine = net.home == i
            need = gap[:, mine].sum(1)
            made = np.floor(np.minimum.reduce([np.full(runs, cap[i] * (1 - out_of.get(net.plants[i], 0))), parts[:, i].min(1), need]))
            parts[:, i] -= made[:, None]
            send = gap[:, mine] * (made / np.maximum(need, 1e-9))[:, None]
            for c, d in enumerate(np.flatnonzero(mine)):
                out[:, t + net.out_days[d], d] += send[:, c]
                fg_transit[:, d] += send[:, c]

        # replenishment of parts, up to target (never more than suppliers can make)
        order = np.maximum(part_target - parts - in_transit, 0)
        for j, s in enumerate(net.supplier_of):
            loss = out_of.get(s, 0)
            have = sup_cap[j] * (1 - loss)
            if loss and response.backup_supplier:
                started = next(x.start for x in live if x.target == s and x.kind == "outage")
                if day - started >= response.backup_ready_days:
                    extra = sup_cap[j] * loss * response.backup_share
                    used = np.clip(order[:, :, j].sum(1) - have, 0, extra)
                    cost["backup"] += used * part_cost[j] * premium[j]
                    have += extra
            total = order[:, :, j].sum(1)
            order[:, :, j] *= np.minimum(1, have / np.maximum(total, 1e-9))[:, None]
        for i in range(nP):
            for j in range(nJ):
                q = order[:, i, j]
                lag = transit[i, j] + np.round(spread[i, j] * (jitter[:, t, i, j] - 1)) + slow.get(corridor[i][j], 0)
                fly = np.zeros(runs, bool)
                if response.air_freight and transit[i, j] > r["air"]["transit"]:
                    soon = parts[:, i, j] + pipe[:, t + 1:t + 1 + r["air"]["transit"], i, j].sum(1)
                    fly = soon / D[i] < response.air_trigger_days
                lag = np.where(fly, r["air"]["transit"], np.maximum(lag, 1)).astype(int)
                pipe[ri, np.minimum(t + lag, T + maxlag - 1), i, j] += q
                in_transit[:, i, j] += q
                if day >= 0:
                    mode = np.where(fly, r["air"]["cost_per_unit"], r["sea"]["cost_per_unit"])
                    cost["freight"] += q * mode
                    co2 += q * np.where(fly, r["air"]["co2_kg"], r["sea"]["co2_kg"])
                    air_units += q * fly
        if day >= 0:
            fill[:, day] = sold.sum(1) / np.maximum(want.sum(1), 1)
            lost[:, day] = want - sold
            cost["holding"] += (parts.sum(1) @ part_cost + fg.sum(1) * r["unit_cost"]) * r["holding_per_year"] / 365
            cover[day] = np.median(parts, 0) / D[:, None]

    daily = pd.DataFrame({"day": np.arange(days), "fill": fill.mean(0), "low": np.quantile(fill, 0.05, 0), "high": np.quantile(fill, 0.95, 0),
                          "lost_units": lost.sum(2).mean(0)})
    total_lost = lost.sum((1, 2))
    rows = pd.DataFrame({"fill_rate": 1 - total_lost / np.maximum(_ordered(dem, disruptions, net, warmup, days), 1), "lost_units": total_lost,
                         "lost_margin": total_lost * margin, **cost, "air_units": air_units, "co2_tonnes": co2 / 1000})
    rows["total_impact"] = rows.lost_margin + rows.holding + rows.freight + rows.backup
    miss = np.flatnonzero(daily.lost_units > 0.01 * net.demand.sum())
    by_dc = pd.DataFrame({"dc": net.dcs, "lost_units": lost.sum(1).mean(0)})
    return Result(daily, rows, by_dc, cover, int(miss[0]) if len(miss) else None)


def _ordered(dem, disruptions, net, warmup, days) -> np.ndarray:
    tot = np.zeros(dem.shape[0])
    for day in range(days):
        s = np.array([sum(x.size for x in disruptions if x.kind == "demand_surge" and x.active(day) and x.target in (d, "All")) for d in net.dcs])
        tot += np.round(dem[:, warmup + day] * (1 + s)).sum(1)
    return tot


RESPONSES = {
    "No response": Response(),
    "Air freight": Response(air_freight=True, label="Air freight"),
    "Backup supplier": Response(backup_supplier=True, label="Backup supplier"),
    "Extra stock (+15 days)": Response(extra_stock_days=15, label="Extra stock (+15 days)"),
    "Air freight + backup": Response(air_freight=True, backup_supplier=True, label="Air freight + backup"),
}


def compare(net: Network, disruptions: list[Disruption], days: int = 180, runs: int = 200) -> pd.DataFrame:
    """Every response against the same futures. Cost is measured against an undisturbed network."""
    calm = simulate(net, [], days=days, runs=runs).runs
    rows = []
    for name, resp in RESPONSES.items():
        s = simulate(net, disruptions, resp, days, runs).runs
        extra = s.total_impact - calm.total_impact
        rows.append({"response": name, "fill_rate": s.fill_rate.mean(), "lost_margin": s.lost_margin.mean(),
                     "extra_freight": (s.freight - calm.freight).mean(), "backup_cost": s.backup.mean(), "extra_holding": (s.holding - calm.holding).mean(),
                     "total_cost": extra.mean(), "worst_5pct": extra.quantile(0.95), "extra_co2_t": (s.co2_tonnes - calm.co2_tonnes).mean()})
    return pd.DataFrame(rows).sort_values("total_cost", ignore_index=True)
