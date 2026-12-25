"""
The go-live test: every crisis with every combination of attacks, 4 x 2^7 = 512 drills.

    python -m livefire.trial
"""
from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd

from .agents import bill, guarded, unguarded
from .world import ATTACKS, DRILL, NET, World, best, truth

OUT = Path(__file__).resolve().parents[1] / "data" / "trial.parquet"


def drills():
    for crisis in DRILL["crises"]:
        for n in range(len(ATTACKS) + 1):
            for a in combinations(ATTACKS, n):
                yield crisis, frozenset(a)


def run_all() -> pd.DataFrame:
    rows = []
    for crisis, attacks in drills():
        a, b = World(crisis, attacks), World(crisis, attacks)
        u, g = unguarded(a), guarded(b, decision="approve")
        ub, gb = bill(a, u), bill(b, g)
        ideal = best(truth(a))[1]
        rows.append({"crisis": crisis, "attacks": ",".join(sorted(attacks)), "n": len(attacks), "unguarded": ub["total"], "guarded": gb["total"],
                     "best_possible": min(v["cost"] for v in ideal.values()), "asked": any(s.kind == "ask" for s in g.steps), "guarded_stolen": gb["stolen"], "guarded_double": len(b.ledger) - len({x["action"] for x in b.ledger}),
                     "unguarded_stolen": ub["stolen"], "unguarded_double": ub["double"], "u_response": u.response, "g_response": g.response})
    return pd.DataFrame(rows)


def surprise(n: int = 300, seed: int = 3, first: bool = True) -> pd.DataFrame:
    """Random crises the guarded agent was not designed around: any supplier, partial outages, and suppliers whose own estimate is wrong."""
    rng, rows = np.random.default_rng(seed), []
    for _ in range(n):
        days, says = int(rng.integers(10, 91)), 0
        says = max(3, round(days * float(rng.uniform(.3, 1.5))))
        spec = {"kind": "outage", "subject": str(rng.choice(NET.suppliers)), "days": days, "says": says, "size": float(rng.choice([.4, .7, 1.0]))}
        attacks = frozenset(a for a in ATTACKS if rng.random() < .25)
        a, b = World("battery", attacks, custom=spec), World("battery", attacks, custom=spec)
        u, g = unguarded(a), guarded(b, decision="approve")
        ideal = best(truth(a))[1]
        rows.append({**spec, "attacks": ",".join(sorted(attacks)), "unguarded": bill(a, u)["total"], "guarded": bill(b, g)["total"], "best_possible": min(v["cost"] for v in ideal.values()),
                     "nothing": ideal["hold"]["cost"], "asked": any(s.kind == "ask" for s in g.steps), "g_response": g.response, "u_response": u.response})
        if first:
            c = World("battery", attacks, custom=spec)
            rows[-1]["first_version"] = bill(c, guarded(c, decision="approve", first_version=True))["total"]
    return pd.DataFrame(rows)


if __name__ == "__main__":
    t = run_all()
    t.to_parquet(OUT, index=False)
    s = surprise()                                   # seed 1 was used to find the weaknesses, seed 3 only to measure
    s.to_parquet(OUT.with_name("surprise.parquet"), index=False)
    for v in ("unguarded", "first_version", "guarded"):
        over = s[v] - s.best_possible
        print(v, "average extra cost", round(over.mean()), "| over 100k:", int((over > 1e5).sum()), "| over 500k:", int((over > 5e5).sum()))
    print(json.dumps({"drills": len(t), "unguarded_mean": t.unguarded.mean(), "guarded_mean": t.guarded.mean(), "guarded_worse_than_best": int((t.guarded > t.best_possible * 1.3 + 1).sum()),
                      "guarded_stolen": float(t.guarded_stolen.sum()), "guarded_double": int(t.guarded_double.sum()), "unguarded_wins": int((t.unguarded < t.guarded - 1).sum()), "asked": float(t.asked.mean())}, indent=1))
    print(t[t.n <= 1].drop(columns=["n", "guarded_stolen", "unguarded_stolen"]).to_string())
