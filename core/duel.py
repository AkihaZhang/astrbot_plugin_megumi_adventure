"""对决的战力和胜负规则。存档、奖励和每日任务交给调用方在同一事务结算。"""

from .gacha import DrawResult

DUEL_TIER_POWER = {"R": 0, "SR": 3, "SSR": 6, "UR": 10}
# 性格克制环：每个性格克制下一个，最后一个克制第一个
COUNTER_RING = ["中二", "高冷", "毒舌", "害羞", "话痨", "慵懒", "热血", "认真",
                "腹黑", "天然呆", "迷糊", "路痴", "吃货", "元气", "傲娇", "平庸"]


def base_power(card: DrawResult) -> int:
    return card.stat_total + DUEL_TIER_POWER.get(card.tier, 0)


def resolve(a: DrawResult, b: DrawResult, rng, weak_ratio: float):
    sides = []
    for me, other in ((a, b), (b, a)):
        notes, power = [], base_power(me)
        roll = rng.randint(0, 8)
        power += roll
        if me.personality and other.personality and me.personality in COUNTER_RING:
            i = COUNTER_RING.index(me.personality)
            if COUNTER_RING[(i + 1) % len(COUNTER_RING)] == other.personality:
                power += 4
                notes.append(f"性格克制（{me.personality} 克 {other.personality}）+4")
        if me.burst and rng.random() < me.burst / 200:
            power += 8
            notes.append("潜能暴击 +8")
        sides.append({"power": power, "notes": notes})
    diff = sides[0]["power"] - sides[1]["power"]
    winner = "attacker" if diff > 0 else ("defender" if diff < 0 else None)
    stronger, weaker = (a, b) if diff > 0 else (b, a)
    bully = bool(diff) and base_power(weaker) < base_power(stronger) * weak_ratio
    return sides, winner, bully
