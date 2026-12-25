from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import yaml

PATH = Path(__file__).resolve().parents[1] / "data" / "network.yaml"


@dataclass
class Network:
    raw: dict

    @classmethod
    def load(cls, path: Path = PATH) -> "Network":
        net = cls(yaml.safe_load(Path(path).read_text()))
        net.validate()
        return net

    def __post_init__(self):
        r = self.raw
        self.parts, self.suppliers, self.plants, self.dcs = (list(r[k]) for k in ("parts", "suppliers", "plants", "dcs"))
        self.supplier_of = [r["parts"][p]["supplier"] for p in self.parts]
        lane = {(x["from"], x["to"]): x for x in r["inbound"]}
        self.lanes = [[lane.get((s, pl)) for s in self.supplier_of] for pl in self.plants]      # plant x part
        self.home = np.array([self.plants.index(r["dcs"][d]["plant"]) for d in self.dcs])
        self.demand = np.array([r["dcs"][d]["demand"] for d in self.dcs], float)
        self.out_days = np.array([r["dcs"][d]["transit"] for d in self.dcs])
        self.plant_demand = np.bincount(self.home, self.demand, len(self.plants))

    def validate(self) -> None:
        for i, pl in enumerate(self.plants):
            for j, p in enumerate(self.parts):
                if self.lanes[i][j] is None:
                    raise ValueError(f"No inbound lane for {p} to {pl}")
            if self.raw["plants"][pl]["capacity"] < self.plant_demand[i]:
                raise ValueError(f"{pl} cannot meet its average demand")

    @property
    def corridors(self) -> list[str]:
        return sorted({x["corridor"] for x in self.raw["inbound"]})

    def recover_days(self, node: str) -> int:
        for k in ("suppliers", "plants", "dcs"):
            if node in self.raw[k]:
                return self.raw[k][node]["recover_days"]
        raise KeyError(node)
