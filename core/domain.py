"""领域的建筑队列、加成与贡献计算。配置变化后按需重新计算，不跨指令缓存。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, time, timedelta

from .gacha import Build, Templates

# 惠惠领域建筑的加成说明（domain.json 的 effects）
EFFECT_TEXT = {
    "builder_slots": "每人 {} 个建筑工名额",
    "dispatch_crystal_pct": "派遣冒险结晶 +{}%",
    "dispatch_rate_pct": "派遣冒险成功率 +{}%",
    "wish_discount_pct": "许愿结晶 -{}%",
    "daily_draws": "每人每日抽卡 +{} 次",
    "exchange_daily": "每人每日兑换 +{} 次",
    "ten_extra": "惠惠十连多送 {} 抽",
    "tavern_slots": "酒馆招募栏位 {} 个",
    "tavern_free": "酒馆免费刷新 {} 次/天",
}
# 加成数值在 WebUI 里的配置名前缀：<前缀>_<建筑 key>；没写的用 value
EFFECT_CFG = {"tavern_slots": "slots", "tavern_free": "free"}


def work_periods(start: int, end: datetime, duration: float) -> Iterator[tuple[str, float]]:
    """按插件时区的午夜切分区间，以实际经过的秒数计算贡献。"""
    stop = min(int(end.timestamp()), start + duration)
    while start < stop:
        day = datetime.fromtimestamp(start, end.tzinfo).date()
        tomorrow = datetime.combine(day + timedelta(days=1), time.min, end.tzinfo)
        boundary = min(stop, int(tomorrow.timestamp()))
        yield day.isoformat(), boundary - start
        start = boundary


def staffed_seconds(periods, manual_rate, remaining):
    """按阶段计算工地真正有任务的秒数。自动建造提速和最后一项完工都可能在离线期间。"""
    elapsed = 0
    for duration, bonus in periods:
        rate = (manual_rate + bonus) / 3600
        if remaining <= 0:
            break
        if rate > 0 and remaining <= rate * duration:
            elapsed += remaining / rate
            break
        elapsed += duration
        remaining -= duration * rate
    return elapsed


def bonuses(builds: list[Build], done: dict) -> dict[str, float]:
    """同一建筑同种加成只取最大值，不同建筑累加。"""
    best: dict[tuple[str, str], float] = {}
    for b in builds:
        if b.key not in done:
            continue
        for effect, value in b.effects.items():
            if not isinstance(value, str):
                key = b.fam, effect
                best[key] = max(best.get(key, 0.0), float(value))
    totals: dict[str, float] = {}
    for (_, effect), value in best.items():
        totals[effect] = totals.get(effect, 0.0) + value
    return totals


EXTENSIONS = ("farm", "academy", "market", "outpost", "museum")


def build_points(state):
    if state["lab_target"]:
        return state["lab_progress"]
    return state["focus_progress"] if state["focus_key"] else state["progress"]


class DomainRules:
    def __init__(self, templates: Templates, cfg: Callable):
        self.t = templates
        self.dcfg = cfg

    def builds(self) -> list[Build]:
        """建造队列。需要的建造值和加成数值以 WebUI 配置为准，没配就用 domain.json。"""
        out = []
        for b in self.t.builds:
            cost = max(1, self.dcfg(f"cost_{b.key}", int(b.cost)))
            effects = {e: v if isinstance(v, str) else self.dcfg(f"{EFFECT_CFG.get(e, 'value')}_{b.key}", float(v))
                       for e, v in b.effects.items()}
            out.append(replace(b, cost=cost, effects=effects))
        return out

    @staticmethod
    def current(builds: list[Build], done: dict) -> Build | None:
        return next((b for b in builds if b.key not in done), None)

    def effect_text(self, b: Build) -> str:
        parts = []
        for e, val in b.effects.items():
            if e == "gift":
                v = self.t.find(str(val))
                parts.append(f"每人一只 {v.tier} {v.name}" if v else f"每人一只{val}")
            elif e in EFFECT_TEXT:
                parts.append(EFFECT_TEXT[e].format(f"{float(val):g}"))
            else:
                parts.append(e)
        text = "，".join(parts)
        return f"{b.desc}，{text}" if b.desc and text else (b.desc or text)

    def family_rows(self, builds: list[Build], done: dict, cur: Build | None) -> list[dict]:
        """领域卡上每座建筑一行：正在建的那一级标「建造中」，其他显示已建成的最高一级和合起来的加成。"""
        fams: dict[str, list[Build]] = {}
        for b in builds:
            fams.setdefault(b.fam, []).append(b)
        rows = []
        for levels in fams.values():
            built = [b for b in levels if b.key in done]
            top = max(built, key=lambda b: b.main or b.level, default=None)
            if cur is not None and cur in levels:
                rows.append({"title": cur.title, "effect": self.effect_text(cur), "state": "current"})
            elif top is not None:
                n, now = max(b.main or b.level for b in levels), top.main or top.level
                note = "" if len(levels) == 1 else ("（满级）" if now >= n else f"（{now}/{n} 级）")
                rows.append({"title": top.title + note, "effect": self._family_effect(built), "state": "done"})
            else:
                rows.append({"title": levels[0].title, "effect": self.effect_text(levels[0]), "state": "todo"})
        return rows

    def _family_effect(self, built: list[Build]) -> str:
        """一座建筑已建成各级的加成合在一起：数值取最高一级，赠送的惠惠都列出来。"""
        nums: dict[str, float] = {}
        gifts = []
        for b in built:
            for e, v in b.effects.items():
                if isinstance(v, str):
                    gifts.append(v)
                else:
                    nums[e] = max(nums.get(e, 0.0), float(v))
        parts = [EFFECT_TEXT[e].format(f"{v:g}") if e in EFFECT_TEXT else e for e, v in nums.items()]
        parts += [self.effect_text(Build(key="", name="", cost=0, effects={"gift": g})) for g in gifts]
        return "，".join(parts) or built[-1].desc
