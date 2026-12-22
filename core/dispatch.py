"""派遣结晶计算与推荐。预览枚举六种基础奖励，不能消耗随机数。"""

from collections.abc import Callable
from dataclasses import dataclass

from .gacha import DrawResult, Region

DISPATCH_BONUS = {"R": 0, "SR": 2, "SSR": 5, "UR": 10}


def reward(card: DrawResult, base: int, multiplier: float) -> int:
    return round((base + DISPATCH_BONUS.get(card.tier, 0) + sum(card.lv >= n for n in (10, 20, 50))) * multiplier)


@dataclass(frozen=True)
class Route:
    draw_id: int
    variant: str
    region: Region
    chance: float
    expected: float

    def priority(self):
        return self.expected, self.chance, -self.draw_id


def recommend(idle: list[dict], regions: list[Region], slots: int,
              rate: Callable[..., float], workshop: float,
              event: Region | None, event_multiplier: float, *, skills=None) -> list[Route]:
    """同一区域允许多只前往，因此每只只需保留一条最佳路线。"""
    routes = []
    for row in idle:
        card = row["result"]
        skill = skills(row) if skills else None
        choices = []
        for region in regions:
            chance = skill.chance(rate(card, region, skill.bonus)) if skill else rate(card, region)
            multiplier = region.mult * workshop * (skill.crystals if skill else 1)
            if region == event:
                multiplier *= event_multiplier
            average = sum(reward(card, base, multiplier) for base in range(3, 9)) / 6
            expected = chance * average + (1 - chance)  # 失败也能带回 1 个
            choices.append(Route(row["id"], card.variant, region, chance, expected))
        if choices:
            routes.append(max(choices, key=Route.priority))
    return sorted(routes, key=Route.priority, reverse=True)[:max(0, slots)]
