"""成就、区域收藏与每日任务。奖励和达成记录在调用方的同一事务内写入。"""

from __future__ import annotations

from dataclasses import dataclass

from .economy import Economy
from .gacha import TIER_RANK, TOP_BURST_TIER, DrawResult, Templates
from .storage import Storage

UNLUCKY_STREAK = 70  # 要小于保底抽数（默认 80），否则不可能达成


@dataclass(frozen=True)
class Achievement:
    key: str
    name: str
    desc: str
    reward: int


ACHIEVEMENTS = [
    Achievement("first_draw", "初入大陆", "第一次抓到惠惠", 5),
    Achievement("first_ssr", "金光闪闪", "第一次抓到 SSR", 10),
    Achievement("first_sss", "千锤百炼", "把一只惠惠培养至 Lv.50", 20),
    Achievement("dex_10", "小有收藏", "图鉴集齐 10 种常驻", 15),
    Achievement("dex_all", "图鉴大师", "集齐全部常驻变体", 100),
    Achievement("festival", "节日限定", "抓到任意节日限定", 10),
    Achievement("hidden", "传说遭遇", "抓到隐藏款", 50),
    Achievement("unlucky_30", "非酋认证", f"连续 {UNLUCKY_STREAK} 抽没出 SSR", 20),
    Achievement("lucky_double", "欧皇降临", "一天内抽到 2 次 SSR", 30),
    Achievement("burst_star", "天赋异禀", "拥有潜能值 ⭐极致 档的惠惠", 30),
    Achievement("draws_100", "百抽老手", "累计抽卡 100 次", 20),
    Achievement("duel_10", "决斗者", "对决胜利 10 次", 20),
    Achievement("dispatch_20", "冒险家", "完成 20 次派遣", 20),
    Achievement("explore_all", "踏遍大陆", "解锁惠惠大陆的全部区域", 50),
]

# 每日任务：(键, 名称, 目标次数, 玩家表里的计数字段)
DAILY_TASKS = [
    ("draw", "抽卡 3 次", 3, "task_draw"),
    ("dispatch", "派遣 1 次", 1, "task_dispatch"),
    ("duel", "对决 1 次", 1, "task_duel"),
]


class PlayerProgress:
    def __init__(self, storage: Storage, templates: Templates, economy: Economy):
        self.economy = economy
        self.db = storage
        self.t = templates
        # 区域收藏家：集齐某个区域全部常驻变体（至少 2 种的区域才算）
        self.region_members: dict[str, set[str]] = {}
        region_achs = []
        for r in templates.regions:
            members = {v.name for v in templates.variants if v.region == r.name}
            if len(members) >= 2:
                self.region_members[f"region_{r.key}"] = members
                region_achs.append(Achievement(f"region_{r.key}", f"{r.name}收藏家",
                                               f"集齐{r.name}的全部 {len(members)} 种常驻惠惠", 10 * len(members)))
        self.all_achs = ACHIEVEMENTS + region_achs
        self.ach_by_name = {a.name: a for a in self.all_achs}

    def unlock(self, gid: str, uid: str, today: str, result: DrawResult | None, *, only=None) -> list[dict]:
        have = self.db.achievements(gid, uid)
        todo = [a for a in self.all_achs if a.key not in have and (only is None or a.key in only)]
        if not todo:
            return []
        p = self.db.get_player(gid, uid, today)
        dex = self.db.dex(gid, uid)
        regular = {v.name for v in self.t.variants}
        fest = {v.name for v in self.t.all_festival_variants()}
        hidden = {v.name for v in self.t.hidden}
        ssr = {v.name for v in self.t.variants + self.t.all_festival_variants() + self.t.hidden + self.t.tavern
               if TIER_RANK[v.tier] >= TIER_RANK["SSR"]}  # 建筑惠惠人人都送，不算
        holds = None

        def held() -> list[DrawResult]:
            nonlocal holds
            if holds is None:
                holds = [r["result"] for r in self.db.list_user(gid, uid, limit=0)]
            return holds

        def cond(key: str) -> bool:
            match key:
                case "first_draw":
                    return p["total_draws"] >= 1
                case "first_ssr":
                    return bool(dex & ssr)
                case "first_sss":
                    return (result is not None and result.phase == 2) or any(r.phase == 2 for r in held())
                case "dex_10":
                    return len(dex & regular) >= 10
                case "dex_all":
                    return regular <= dex
                case "festival":
                    return bool(dex & fest)
                case "hidden":
                    return bool(dex & hidden)
                case "unlucky_30":
                    return p["no_ss_streak"] >= UNLUCKY_STREAK
                case "lucky_double":
                    return self.db.ssr_drawn_on(gid, uid, today) >= 2
                case "burst_star":
                    return (result is not None and result.burst_tier == TOP_BURST_TIER) or any(
                        r.burst_tier == TOP_BURST_TIER for r in held())
                case "draws_100":
                    return p["total_draws"] >= 100
                case "duel_10":
                    return p["duel_wins"] >= 10
                case "dispatch_20":
                    return p["dispatch_done"] >= 20
                case "explore_all":
                    return bool(self.t.regions) and len(self.t.unlocked_regions(p["dispatch_success"])) == len(self.t.regions)
            if key in self.region_members:
                return self.region_members[key] <= dex
            return False

        unlocked = []
        for a in todo:
            if cond(a.key) and self.db.add_achievement(gid, uid, a.key):
                self.economy.change(gid, uid, a.reward, f"成就 {a.name}")
                unlocked.append({"name": a.name, "desc": a.desc, "reward": a.reward})
        return unlocked

    def advance(self, gid: str, uid: str, today: str, kind: str, n: int, reward: int, bonus: int) -> list[str]:
        p = self.db.get_player(gid, uid, today)
        task = next((t for t in DAILY_TASKS if t[0] == kind), None)
        if task is None:
            return []
        field_name = task[3]
        done = set(filter(None, p["task_done"].split(",")))
        value = p[field_name] + n
        lines, gain = [], 0
        if kind not in done and value >= task[2]:
            done.add(kind)
            gain += reward
            lines.append(f"✅ 每日任务【{task[1]}】完成，+{reward} 结晶")
            if len(done) == len(DAILY_TASKS):
                gain += bonus
                lines.append(f"🎉 今日任务全部完成，额外 +{bonus} 结晶")
        # 日期和所有任务共用一组进度，跨天时也要写回其余任务的 0。
        progress = {field: p[field] for _, _, _, field in DAILY_TASKS}
        progress[field_name] = value
        self.db.update_player(gid, uid, task_date=today, **progress, task_done=",".join(sorted(done)))
        self.economy.change(gid, uid, gain, f"每日任务 {task[1]}")
        return lines
