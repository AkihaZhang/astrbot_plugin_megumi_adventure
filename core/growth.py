"""冒险等级、伙伴羁绊和技能。羁绊属于持有人，不改写卡片原有的随机好感度。"""

from dataclasses import dataclass
from math import isqrt

from .research import RESEARCHER

RELATIONS = ("陌生", "熟悉", "朋友", "亲密", "挚友", "羁绊")
TITLES = {5: "见习冒险家", 10: "远行者", 20: "大陆探索家", 50: "传奇冒险家"}
BOND_TITLE = "羁绊之证"


def rank(xp):
    return 1 + isqrt(max(0, xp) // 10)


def progress(xp):
    n = rank(xp)
    start, end = 10 * (n - 1) ** 2, 10 * n ** 2
    return f"LV.{n} · 经验 {xp}/{end}", int((xp - start) * 100 / (end - start))


def relation(bond):
    return f"羁绊 {bond}/100 · {RELATIONS[bond // 20]}"


def friendship(row):
    if row["bond"] < 40:
        return []
    card = row["result"]
    best = max(card.stats, key=card.stats.get)
    notes = {"力量": "她替你扛起了行囊，自己只留下装有两份午餐的小包。",
             "智力": "你们约好把走错的岔路也画在地图上，留给下次探险。",
             "速度": "每次跑到下一个路口，她都会回头确认你跟上了。",
             "体力": "最后一段山路上，是她陪你数着脚步走到了山顶。",
             "魅力": "营火旁，她把今天最有趣的故事留到你回来才讲。"}
    return [{"field": "羁绊档案", "unlocked": True, "need": "",
             "text": f"#{row['id']} {card.variant} · " + notes[best]}]


@dataclass(frozen=True)
class Expedition:
    duration: float = 1.0
    crystals: float = 1.0
    retry: float = 0.0
    bonus: float = 0.0

    def chance(self, base):
        return base + (1 - base) * self.retry * base


class Growth:
    def __init__(self, db, economy, cfg, dialogue):
        self.dialogue = dialogue
        self.db, self.economy, self.cfg = db, economy, cfg

    def pct(self, key, default):
        return min(100, max(0, self.cfg(key, default))) / 100

    def xp(self, gid, uid, gain):
        before = self.db.get_player(gid, uid, self.economy.now().date().isoformat())["experience"]
        after = before + gain
        self.db.update_player(gid, uid, experience=after)
        if rank(after) // 10 > rank(before) // 10:
            self.economy.change(gid, uid, 5, f"冒险等级 LV.{rank(after)}")

    def titles(self, gid, uid, xp):
        names = [name for n, name in TITLES.items() if rank(xp) >= n]
        if "bond_100" in self.db.achievements(gid, uid):
            names.append(BOND_TITLE)
        return names

    def bond(self, gid, row, gain):
        after = min(100, row["bond"] + gain)
        if after != row["bond"]:
            self.db.update_megumi(row["id"], bond=after)
            if after == 100:
                self.db.add_achievement(gid, row["user_id"], "bond_100")
        return after

    def interact(self, gid, uid, row, present):
        day = self.economy.now().date().isoformat()
        field = "present_day" if present else "interact_day"
        action = "送礼" if present else "互动"
        if present and row["bond"] >= 100:
            return "羁绊已满，已解锁专属称号「羁绊之证」。"
        if row[field] == day:
            return f"今天已经和这只惠惠{action}过了，明天再来吧。"
        cost = max(0, self.cfg("gift_cost", 2)) if present else 0
        player = self.db.get_player(gid, uid, day)
        flower = cost > 0 and player["flowers"] > 0
        if flower:
            self.db.update_player(gid, uid, flowers=player["flowers"] - 1)
            cost = 0
        if cost > player["crystals"]:
            return f"送礼需要 {cost} 结晶，当前余额不足。"
        if cost:
            self.economy.change(gid, uid, -cost, f"送礼 #{row['id']}")
        self.db.update_megumi(row["id"], **{field: day})
        value = self.bond(gid, row, 5 if present else 3)
        name = row["result"].variant
        lines = [f"#{row['id']} {name} · {relation(value)}" + (f" · 消耗 {cost} 结晶" if cost else "")]
        if flower:
            lines.append(f"使用花束 ×1，剩余 {player['flowers'] - 1} 束。")
        line = self.dialogue.interact(row, value, present, self.economy.now().date())
        if line:
            lines.append(f"「{line}」")
        if row["bond"] < 100 and value == 100:
            lines.append("解锁金色边框和专属称号，发送「惠惠称号 羁绊之证」佩戴。")
        elif row["bond"] < 95 <= value:
            lines.append("挚友事件 · 回程时，你在背包里发现一张手绘星图，旁边还标着下次见面的日期。")
        elif row["bond"] < 90 <= value:
            lines.append("挚友事件 · 她给最亮的星星取了你们小队的名字。")
        elif row["bond"] < 80 <= value:
            lines.append("挚友事件 · 她在营地悄悄为你留了一个看流星的位置。")
        elif row["bond"] < 60 <= value:
            lines.append("已解锁亲密台词，派遣加成可在详情中查看。")
        elif row["bond"] < 40 <= value:
            lines.append(f"发送「惠惠详情 #{row['id']}」查看羁绊档案。")
        elif row["bond"] < 20 <= value:
            lines.append(f"发送「惠惠台词 #{row['id']}」查看解锁的台词。")
        return "\n".join(lines)

    def expedition(self, row):
        name = row["result"].variant
        return Expedition(
            duration=1 - min(0.9, self.pct("cat_speed", 10)) if name == "猫娘惠惠" else 1,
            crystals=1 + self.pct("maid_crystal", 10) if name == "女仆惠惠" else 1,
            retry=self.pct("nurse_retry", 20) if name == "护士惠惠" else 0,
            bonus=self.pct("bond_rate", 3) if row["bond"] >= 60 else 0,
        )

    def skill(self, card, builder_bonus, researcher_bonus):
        skills = {
            "猫娘惠惠": f"灵巧探索 · 派遣耗时 -{min(90, self.pct('cat_speed', 10) * 100):g}%",
            "女仆惠惠": f"精心照料 · 派遣成功结晶 +{self.pct('maid_crystal', 10) * 100:g}%",
            "护士惠惠": f"紧急救援 · 失败时有 {self.pct('nurse_retry', 20) * 100:g}% 概率重试一次",
            "酒鬼惠惠": f"酒馆常客 · 每日首次付费刷新减 {max(0, self.cfg('tavern_discount', 1))} 结晶",
            "建筑惠惠": f"建筑大师 · 建造 +{builder_bonus}%",
            RESEARCHER: f"潜心钻研 · 研发 +{researcher_bonus}%",
        }
        return skills.get(card.variant, "")

    def refresh_cost(self, gid, uid, player, amount):
        if player["tavern_paid"] == 0 and self.db.owned_variant(gid, uid, "酒鬼惠惠"):
            return max(0, amount - max(0, self.cfg("tavern_discount", 1)))
        return amount
