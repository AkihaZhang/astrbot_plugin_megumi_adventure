"""酒馆报价与每日栏位。保留旧存档的 v/sold 格式和栏位编号。"""

from __future__ import annotations

import json
import random
from collections.abc import Callable

from .gacha import Templates
from .storage import Storage

Lineup = list[dict | None]

# 惠惠酒馆：每个栏位的稀有度权重、招募价格（结晶），都可以在 WebUI「惠惠酒馆」分组里改
TAVERN_RATES = (("R", 65.0), ("SR", 28.0), ("SSR", 7.0))
TAVERN_PRICES = {"R": 10, "SR": 40, "SSR": 150}


class Tavern:
    def __init__(self, db: Storage, templates: Templates, cfg: Callable):
        self.db = db
        self.t = templates
        self.cfg = cfg
        self.names = {v.name for v in templates.variants + templates.tavern}

    def price(self, tier: str) -> int:
        return max(0, self.cfg(f"price_{tier.lower()}", TAVERN_PRICES.get(tier, TAVERN_PRICES["SSR"])))

    def rates(self) -> dict[str, float]:
        return {t: max(0.0, self.cfg(f"rate_{t.lower()}", d)) for t, d in TAVERN_RATES}

    def refresh_cost(self, p: dict) -> int:
        """花结晶刷新的价格：第一次 refresh_cost，之后每次翻倍，第二天恢复。"""
        return max(0, self.cfg("refresh_cost", 2)) * 2 ** min(int(p["tavern_paid"]), 20)

    def pick(self, rng: random.Random, taken: set[str]) -> str:
        """随机一位来酒馆的惠惠：先按酒馆的权重定稀有度，再在这个稀有度里挑；酒馆专属占一定比例。"""
        rates = self.rates()
        pools = {t: ([v for v in self.t.variants if v.tier == t], [v for v in self.t.tavern if v.tier == t])
                 for t in rates}
        tiers = [t for t in rates if pools[t][0] or pools[t][1]]
        weights = [rates[t] for t in tiers]
        if not any(weights):
            weights = None
        excl = min(1.0, max(0.0, self.cfg("exclusive_pct", 20.0) / 100))
        pick = None
        for _ in range(12):  # 同一批里尽量不重复
            regular, special = pools[rng.choices(tiers, weights=weights)[0]]
            pick = rng.choice(special if special and (not regular or rng.random() < excl) else regular)
            if pick.name not in taken:
                break
        return pick.name

    def generate(self, rng: random.Random, slots: int, keep: Lineup | None = None) -> Lineup:
        lineup = list(keep or [])[:slots]
        taken = {o["v"] for o in lineup if o}
        while len(lineup) < slots:
            name = self.pick(rng, taken)
            taken.add(name)
            lineup.append({"v": name, "sold": False})
        return lineup

    def read(self, raw: str) -> Lineup:
        """缺失、损坏或已下架的栏位置空，避免按旧编号买到另一只。"""
        if not raw:
            return []
        try:
            saved = json.loads(raw)
        except ValueError:
            return [None]
        if not isinstance(saved, list) or not saved:
            return [None]
        return [o if isinstance(o, dict) and isinstance(o.get("v"), str)
                and o["v"] in self.names and isinstance(o.get("sold"), bool)
                else None for o in saved]

    def save(self, gid: str, uid: str, today: str, lineup: Lineup, free: int, paid: int) -> None:
        self.db.update_player(gid, uid, tavern_date=today, tavern_free=free, tavern_paid=paid,
                              tavern_slots=json.dumps(lineup, ensure_ascii=False))

    def show(self, gid: str, uid: str, today: str, p: dict, slots: int, rng: random.Random) -> Lineup:
        """只在查看时创建新批次或补足升级后的栏位，招募不生成新报价。"""
        saved = self.read(p["tavern_slots"])
        if None in saved:
            return saved[:slots]
        if len(saved) >= slots:
            return saved[:slots]
        lineup = self.generate(rng, slots, saved)
        self.save(gid, uid, today, lineup, p["tavern_free"], p["tavern_paid"])
        return lineup
