"""对决的战力和胜负规则。存档、奖励和每日任务交给调用方在同一事务结算。"""

from .gacha import DrawResult


def base_power(card: DrawResult) -> int:
    """稀有度、性格已经体现在战斗面板里，统一折算回原对决量程。"""
    return (sum(card.combat.values()) + 3) // 6


def resolve(a: DrawResult, b: DrawResult, rng, weak_ratio: float):
    sides = []
    for me in (a, b):
        notes, power = [], base_power(me)
        roll = rng.randint(0, 8)
        notes.append(f"基础 {power} · 发挥 +{roll}")
        power += roll
        if me.burst and rng.random() < me.burst / 200:
            power += 8
            notes.append("潜能暴击 +8")
        sides.append({"power": power, "notes": notes})
    diff = sides[0]["power"] - sides[1]["power"]
    winner = "attacker" if diff > 0 else ("defender" if diff < 0 else None)
    stronger, weaker = (a, b) if diff > 0 else (b, a)
    bully = bool(diff) and base_power(weaker) < base_power(stronger) * weak_ratio
    return sides, winner, bully
