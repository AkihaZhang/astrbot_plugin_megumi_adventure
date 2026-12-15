"""业务层：所有玩法规则都在这里。不依赖 AstrBot，可单独测试。

每个方法返回一个 Reply（kind + data），由 render.py 转成文字、cards.py 转成图片。
方法都是同步的，插件里在锁内用 asyncio.to_thread 调用。
"""

from __future__ import annotations

import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from .gacha import (LEVEL_RANK, LEVELS, ROLL_TIERS, TIER_RANK, TIERS, TOP_BURST_TIER, Build, DrawResult,
                    GachaEngine, Region, Templates, Variant, short_name)
from .storage import Storage

LEVELS_BY_RANK = dict(enumerate(LEVELS))

# 已经强化到 SSS 后再抽到同一变体转化的结晶；分解时按 ×(强化等级+1) 返还
CRYSTAL_VALUE = {"R": 3, "SR": 8, "SSR": 25, "UR": 50}
REROLL_COST = {"R": 3, "SR": 8, "SSR": 20, "UR": 40}
DISPATCH_BONUS = {"R": 0, "SR": 2, "SSR": 5, "UR": 10}
DUEL_TIER_POWER = {"R": 0, "SR": 3, "SSR": 6, "UR": 10}
WISH_COST = {"R": ("wish_cost_r", 10), "SR": ("wish_cost_sr", 20), "SSR": ("wish_cost_ssr", 200)}
UNLUCKY_STREAK = 70  # 要小于保底抽数（默认 80），否则不可能达成
# 惠惠领域建筑的加成说明（domain.json 的 effect）
EFFECT_TEXT = {
    "builder_slots": "每人 {} 个建筑工名额",
    "dispatch_crystal_pct": "派遣冒险结晶 +{}%",
    "dispatch_rate_pct": "派遣冒险成功率 +{}%",
    "wish_discount_pct": "许愿结晶 -{}%",
    "daily_draws": "每人每日抽卡 +{} 次",
}
# 性格克制环：每个性格克制下一个，最后一个克制第一个
COUNTER_RING = ["中二", "高冷", "毒舌", "害羞", "话痨", "慵懒", "热血", "认真",
                "腹黑", "天然呆", "迷糊", "路痴", "吃货", "元气", "傲娇", "平庸"]


@dataclass(frozen=True)
class Achievement:
    key: str
    name: str
    desc: str
    reward: int


ACHIEVEMENTS = [
    Achievement("first_draw", "初入大陆", "第一次抓到惠惠", 5),
    Achievement("first_ssr", "金光闪闪", "第一次抓到 SSR", 10),
    Achievement("first_sss", "爆裂觉醒", "把一只惠惠强化到 SSS", 20),
    Achievement("dex_10", "小有收藏", "图鉴集齐 10 种常驻", 15),
    Achievement("dex_all", "图鉴大师", "集齐全部常驻变体", 100),
    Achievement("festival", "节日限定", "抓到任意节日限定", 10),
    Achievement("hidden", "传说遭遇", "抓到隐藏款", 50),
    Achievement("unlucky_30", "非酋认证", f"连续 {UNLUCKY_STREAK} 抽没出 SSR", 20),
    Achievement("lucky_double", "欧皇降临", "一天内抽到 2 次 SSR", 30),
    Achievement("burst_star", "爆裂之极", "拥有爆裂值 ⭐爆裂 档的惠惠", 30),
    Achievement("draws_100", "百抽老手", "累计抽卡 100 次", 20),
    Achievement("duel_10", "决斗者", "对决胜利 10 次", 20),
    Achievement("dispatch_20", "冒险家", "完成 20 次派遣", 20),
    Achievement("explore_all", "踏遍大陆", "解锁惠惠大陆的全部区域", 50),
]
ACH_BY_NAME = {a.name: a for a in ACHIEVEMENTS}

# 每日任务：(键, 名称, 目标次数, 玩家表里的计数字段)
DAILY_TASKS = [
    ("draw", "抽卡 3 次", 3, "task_draw"),
    ("dispatch", "派遣 1 次", 1, "task_dispatch"),
    ("duel", "对决 1 次", 1, "task_duel"),
]


@dataclass
class Reply:
    kind: str  # msg / draw / detail / collection / dex / ranking / bag / achievements / harvest / duel / report / help
    data: dict = field(default_factory=dict)
    at: bool = True  # 是否 @ 发送者
    mention: list[str] = field(default_factory=list)  # 额外要 @ 的人（例如被挑战者）


def msg(text: str, at: bool = True) -> Reply:
    return Reply("msg", {"text": text}, at)


def fmt_left(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h, m = seconds // 3600, (seconds % 3600) // 60
    if h and m:
        return f"{h} 小时 {m} 分"
    if h:
        return f"{h} 小时"
    return f"{max(m, 1)} 分钟"


def fmt_eta(seconds: float) -> str:
    """预计还要多久：两天以上按天显示。"""
    if seconds >= 2 * 86400:
        return f"{seconds / 86400:.1f} 天"
    return fmt_left(int(seconds))


class MegumiService:
    def __init__(
        self,
        storage: Storage,
        templates: Templates,
        cfg: Callable[[str, Any], Any],
        now_fn: Callable[[], datetime],
        mono_fn: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        self.db = storage
        self.t = templates
        self._cfg = cfg
        self.now = now_fn
        self.mono = mono_fn
        self.rng = rng or random.Random()
        self._last_draw: dict[tuple[str, str], float] = {}
        self._group_hits: dict[str, deque] = {}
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

    # ---------- 工具 ----------

    def cfg_int(self, key: str, default: int) -> int:
        try:
            return int(self._cfg(key, default))
        except (TypeError, ValueError):
            return default

    def cfg_float(self, key: str, default: float) -> float:
        try:
            return float(self._cfg(key, default))
        except (TypeError, ValueError):
            return default

    def today(self) -> str:
        return self.now().date().isoformat()

    def engine(self) -> GachaEngine:
        return GachaEngine(
            self.t,
            weights={"R": self.cfg_float("rate_r", 83.5), "SR": self.cfg_float("rate_sr", 15),
                     "SSR": self.cfg_float("rate_ssr", 1.5)},
            pity_threshold=self.cfg_int("pity_threshold", 80),
            festival_rate=self.cfg_float("festival_rate", 50) / 100,
            enable_festival=bool(self._cfg("enable_festival", True)),
            hidden_rate=self.cfg_float("hidden_rate", 0.2) / 100,
            rng=self.rng,
        )

    def sync_tiers(self) -> int:
        """启动时调用：按 templates.json 同步每只惠惠的稀有度（改了分档也不用迁移数据）。"""
        tiers = {v.name: v.tier for v in self.t.all_variants()}
        return self.db.sync_tiers(tiers)

    def _own_idle(self, gid: str, uid: str, draw_id: int, action: str) -> tuple[dict | None, Reply | None]:
        row = self.db.get_megumi(gid, draw_id)
        if row is None or row["user_id"] != uid:
            return None, msg(f"你在本群没有编号 #{draw_id} 的惠惠。")
        if row["status"] == "dispatch":
            return None, msg(f"#{draw_id} {row['result'].variant} 正在冒险中，回来后才能{action}。")
        if row["status"] == "build":
            return None, msg(f"#{draw_id} {row['result'].variant} 正在惠惠领域当建筑工，"
                             f"发送「惠惠收工 #{draw_id}」叫她回来后才能{action}。")
        return row, None

    def _region_name(self, r: DrawResult) -> str:
        region = self.t.region_of(r.variant)
        return region.name if region else ""

    @staticmethod
    def _brief(row: dict) -> dict:
        r: DrawResult = row["result"]
        return {"id": row["id"], "variant": r.variant, "tier": r.tier, "level": r.level}

    # ---------- 抽卡 ----------

    def _gate(self, gid: str, uid: str) -> Reply | None:
        """全群限速和个人冷却。只检查，不记录。"""
        now_m = self.mono()
        rate = self.cfg_int("group_rate_per_minute", 20)
        hits = self._group_hits.setdefault(gid, deque())
        while hits and now_m - hits[0] > 60:
            hits.popleft()
        if rate > 0 and len(hits) >= rate:
            return msg("惠惠们忙不过来了，大家稍等一分钟再出发吧。")
        cooldown = self.cfg_int("cooldown_seconds", 10)
        last = self._last_draw.get((gid, uid))
        if cooldown > 0 and last is not None and now_m - last < cooldown:
            return msg(f"惠惠们还在休息，{int(cooldown - (now_m - last)) + 1} 秒后再来吧。")
        return None

    def _pass_gate(self, gid: str, uid: str) -> None:
        now_m = self.mono()
        self._group_hits.setdefault(gid, deque()).append(now_m)
        self._last_draw[(gid, uid)] = now_m

    def _available(self, gid: str, p: dict) -> int | None:
        """还能抽几次（今日剩余 + 额外次数）；不限次数时返回 None。"""
        daily = self.daily_limit(gid)
        if daily <= 0:
            return None
        return max(0, daily - p["today_count"]) + p["bonus_draws"]

    def _out_of_draws(self, gid: str, p: dict) -> Reply:
        daily = self.daily_limit(gid)
        cost = self.cfg_int("exchange_cost", 5)
        hint = f"\n你有 {p['crystals']} 个惠惠结晶，可以发送「惠惠兑换」换次数。" if p["crystals"] >= cost else ""
        return msg(f"今天的 {daily} 次冒险已经用完了，明天再来吧！{hint}")

    def _acquire(self, gid: str, uid: str, drawn: DrawResult, today: str, eng: GachaEngine,
                 log: bool = True) -> dict:
        """把抽到的惠惠收下：没有就新增（强化等级 A）；已有就给等级最高、还没满级的那只强化一级；
        全都 SSS 了就转化成结晶。"""
        owned = self.db.owned_variant(gid, uid, drawn.variant)
        target = next((x for x in owned if not x["result"].maxed), None)
        unlocked, from_level, gain = [], None, 0
        if not owned:
            outcome, draw_id, final = "new", self.db.insert_megumi(gid, uid, drawn, today), drawn
        elif target is not None:
            outcome, draw_id = "enhance", target["id"]
            from_level = target["result"].level
            final, unlocked = eng.enhance(target["result"])
            self.db.update_megumi(draw_id, result=final)
        else:
            outcome, draw_id, final = "max", owned[0]["id"], owned[0]["result"]
            gain = CRYSTAL_VALUE.get(final.tier, 3)
            self.db.add_crystals(gid, uid, gain)
        if log:
            self.db.log_draw(gid, uid, today, final, outcome)
        # 下面这些只用于这次显示，不存
        final.pity_triggered, final.wished = drawn.pity_triggered, drawn.wished
        if outcome != "new":
            final.line = drawn.line
        old_best = self.db.dex_best(gid, uid, drawn.variant)
        first = self.db.add_dex(gid, uid, drawn.variant, final.rank)
        return {"id": draw_id, "result": final, "outcome": outcome, "from_level": from_level,
                "unlocked": unlocked, "first": first, "gain": gain,
                "new_lore": self.t.new_lore(drawn.variant, old_best, final.rank)}

    def _draw_one(self, gid: str, uid: str, name: str, eng: GachaEngine, min_tier: str | None = None) -> dict:
        """抽一次并结算（扣次数、保底、限定保底、强化、图鉴、档案、结晶、成就）。调用前要确认还有次数。"""
        today = self.today()
        today_d = self.now().date()
        p = self.db.get_player(gid, uid, today)
        daily = self.daily_limit(gid)
        use_bonus = daily > 0 and p["today_count"] >= daily
        wish = self.t.find(p["wish"]) if p["wish"] else None
        # 限定保底：活动期内连续 N 抽没出限定，下一抽必出
        fest = self.t.active_festival(today_d) if bool(self._cfg("enable_festival", True)) else None
        fest_key = f"{fest.key}-{today_d.year}" if fest else ""
        fest_pity = p["fest_pity"] if p["fest_key"] == fest_key else 0
        fest_limit = self.cfg_int("festival_pity", 15)
        force_fest = bool(fest) and fest_limit > 0 and fest_pity + 1 >= fest_limit and wish is None
        drawn = eng.draw(p["pity"], today_d, wish=wish, force_festival=force_fest, min_tier=min_tier)
        got = self._acquire(gid, uid, drawn, today, eng)
        new_count = p["today_count"] + (0 if use_bonus else 1)
        bonus_left = p["bonus_draws"] - (1 if use_bonus else 0)
        new_pity = eng.next_pity(p["pity"], drawn)
        if fest:
            fest_pity = 0 if drawn.festival else fest_pity + 1
        p = self.db.get_player(gid, uid, today)  # 满级转化可能刚加过结晶
        self.db.update_player(
            gid, uid, name=name, pity=new_pity, last_date=today, today_count=new_count,
            bonus_draws=bonus_left, wish="",
            no_ss_streak=0 if drawn.tier_rank >= TIER_RANK["SSR"] else p["no_ss_streak"] + 1,
            total_draws=p["total_draws"] + 1,
            fest_pity=fest_pity if fest else p["fest_pity"], fest_key=fest_key or p["fest_key"],
        )
        achs = self.check_achievements(gid, uid, got["result"])
        pity_threshold = self.cfg_int("pity_threshold", 80)
        return dict(got, **{
            "achievements": achs, "used_bonus": use_bonus, "bonus_left": bonus_left, "title": p["title"],
            "remaining": daily - new_count if daily > 0 else None, "first_ever": p["total_draws"] == 0,
            "pity_left": pity_threshold - new_pity if pity_threshold > 0 else None,
            "fest_left": (fest_limit - fest_pity) if fest and fest_limit > 0 else None,
            "fest_forced": force_fest and drawn.festival is not None,
        })

    def draw(self, gid: str, uid: str, name: str) -> Reply:
        blocked = self._gate(gid, uid)
        if blocked:
            return blocked
        p = self.db.get_player(gid, uid, self.today())
        avail = self._available(gid, p)
        if avail is not None and avail <= 0:
            return self._out_of_draws(gid, p)
        one = self._draw_one(gid, uid, name, self.engine())
        self._pass_gate(gid, uid)
        task_lines = self.task_progress(gid, uid, "draw", 1)
        result = one["result"]
        tip = "新人提示：发送「惠惠帮助」查看结晶、派遣、对决、十连等玩法" if one["first_ever"] else ""
        compact = (bool(self._cfg("compact_a", True)) and result.tier == "R" and not one["first"]
                   and not one["achievements"] and not tip and not task_lines)
        return Reply("draw", {
            "id": one["id"], "result": result, "owner": name, "title": one["title"],
            "remaining": one["remaining"], "bonus_left": one["bonus_left"], "used_bonus": one["used_bonus"],
            "pity_left": one["pity_left"], "first": one["first"], "gain": one["gain"],
            "outcome": one["outcome"], "from_level": one["from_level"], "unlocked": one["unlocked"],
            "achievements": one["achievements"], "compact": compact, "tip": tip,
            "region": self._region_name(result), "new_lore": one["new_lore"], "fest_forced": one["fest_forced"],
            "tasks": task_lines,
        })

    def multi(self, gid: str, uid: str, name: str, n: int, strict: bool) -> Reply:
        """连抽。strict=True 是十连：次数不够 n 就不抽；否则有几次抽几次（最多 n）。"""
        blocked = self._gate(gid, uid)
        if blocked:
            return blocked
        n = max(1, min(int(n), 10))
        p = self.db.get_player(gid, uid, self.today())
        avail = self._available(gid, p)
        if avail is not None and avail <= 0:
            return self._out_of_draws(gid, p)
        if avail is not None and avail < n:
            if strict:
                cost = self.cfg_int("exchange_cost", 5)
                return msg(f"十连需要 {n} 次冒险，你现在只有 {avail} 次。\n"
                           f"可以先「惠惠兑换 {n - avail}」（{cost} 结晶/次）补足，或者发送「惠惠连抽」把这 {avail} 次抽完。")
            n = avail
        eng = self.engine()
        ten_guard = strict and n == 10 and bool(self._cfg("ten_pull_guarantee", True))
        items, achs, lore = [], [], []
        last = None
        for i in range(n):
            need_sr = ten_guard and i == n - 1 and all(x["result"].tier == "R" for x in items)
            one = self._draw_one(gid, uid, name, eng, min_tier="SR" if need_sr else None)
            one["ten_guard"] = need_sr
            items.append(one)
            achs += one["achievements"]
            if one["new_lore"]:
                same = next((x for x in lore if x["variant"] == one["result"].variant), None)
                if same:
                    same["fields"] += one["new_lore"]
                else:
                    lore.append({"variant": one["result"].variant, "fields": list(one["new_lore"])})
            last = one
        self._pass_gate(gid, uid)
        task_lines = self.task_progress(gid, uid, "draw", n)
        counts = {t: sum(1 for x in items if x["result"].tier == t) for t in TIERS}
        best = max(items, key=lambda x: (x["result"].tier_rank, x["outcome"] == "new", x["result"].rank,
                                         x["result"].festival is not None))
        return Reply("multi", {
            "owner": name, "title": last["title"], "n": n, "ten": strict,
            "items": [{
                "id": x["id"], "variant": x["result"].variant, "tier": x["result"].tier, "level": x["result"].level,
                "outcome": x["outcome"], "from_level": x["from_level"],
                "first": x["first"], "gain": x["gain"], "festival": x["result"].festival or "",
                "hidden": x["result"].hidden, "wished": x["result"].wished,
                "pity": x["result"].pity_triggered, "fest_forced": x["fest_forced"], "ten_guard": x["ten_guard"],
            } for x in items],
            "best": {"id": best["id"], "result": best["result"], "region": self._region_name(best["result"])},
            "counts": counts, "gain": sum(x["gain"] for x in items),
            "new_dex": sum(1 for x in items if x["first"]), "lore": lore, "achievements": achs,
            "enhanced": sum(1 for x in items if x["outcome"] == "enhance"),
            "remaining": last["remaining"], "bonus_left": last["bonus_left"],
            "pity_left": last["pity_left"], "fest_left": last["fest_left"],
            "tip": "新人提示：发送「惠惠帮助」查看结晶、派遣、对决等玩法" if items[0]["first_ever"] else "",
            "tasks": task_lines,
        })

    # ---------- 成就 ----------

    def check_achievements(self, gid: str, uid: str, result: DrawResult | None = None) -> list[dict]:
        have = self.db.achievements(gid, uid)
        todo = [a for a in self.all_achs if a.key not in have]
        if not todo:
            return []
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        dex = self.db.dex(gid, uid)
        regular = {v.name for v in self.t.variants}
        fest = {v.name for v in self.t.all_festival_variants()}
        hidden = {v.name for v in self.t.hidden}
        ssr = {v.name for v in self.t.variants + self.t.all_festival_variants() + self.t.hidden
               if TIER_RANK[v.tier] >= TIER_RANK["SSR"]}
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
                    return (result is not None and result.maxed) or any(r.maxed for r in held())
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
                self.db.add_crystals(gid, uid, a.reward)
                unlocked.append({"name": a.name, "desc": a.desc, "reward": a.reward})
        return unlocked

    def achievements(self, gid: str, uid: str, name: str) -> Reply:
        have = self.db.achievements(gid, uid)
        p = self.db.get_player(gid, uid, self.today())
        items = [{"name": a.name, "desc": a.desc, "reward": a.reward, "done": a.key in have}
                 for a in self.all_achs]
        return Reply("achievements", {"owner": name, "title": p["title"], "items": items})

    def set_title(self, gid: str, uid: str, title: str) -> Reply:
        title = title.strip()
        if title in ("", "无", "取消"):
            self.db.update_player(gid, uid, title="")
            return msg("已取下称号。")
        a = self.ach_by_name.get(title)
        if a is None:
            return msg("没有这个称号。发送「惠惠成就」查看已解锁的称号。")
        if a.key not in self.db.achievements(gid, uid):
            return msg(f"你还没有解锁「{title}」：{a.desc}。")
        self.db.update_player(gid, uid, title=title)
        return msg(f"已佩戴称号【{title}】。")

    # ---------- 每日任务 ----------

    def task_progress(self, gid: str, uid: str, kind: str, n: int = 1) -> list[str]:
        """记录任务进度；刚完成的任务自动发奖励，返回要显示的提示。"""
        if not bool(self._cfg("daily_tasks", True)) or n <= 0:
            return []
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        task = next((t for t in DAILY_TASKS if t[0] == kind), None)
        if task is None:
            return []
        field_name = task[3]
        done = set(filter(None, p["task_done"].split(",")))
        value = p[field_name] + n
        reward = self.cfg_int("task_reward", 3)
        bonus = self.cfg_int("task_bonus", 5)
        lines, gain = [], 0
        if kind not in done and value >= task[2]:
            done.add(kind)
            gain += reward
            lines.append(f"✅ 每日任务【{task[1]}】完成，+{reward} 结晶")
            if len(done) == len(DAILY_TASKS):
                gain += bonus
                lines.append(f"🎉 今日任务全部完成，额外 +{bonus} 结晶")
        self.db.update_player(gid, uid, task_date=today, **{field_name: value}, task_done=",".join(sorted(done)),
                              crystals=p["crystals"] + gain)
        return lines

    def tasks(self, gid: str, uid: str, name: str) -> Reply:
        if not bool(self._cfg("daily_tasks", True)):
            return msg("每日任务没有开启。")
        p = self.db.get_player(gid, uid, self.today())
        done = set(filter(None, p["task_done"].split(",")))
        reward = self.cfg_int("task_reward", 3)
        bonus = self.cfg_int("task_bonus", 5)
        lines = [f"{name} 的每日任务（每项 {reward} 结晶，全部完成再 +{bonus}）", "━━━━━━━━━━"]
        for key, label, goal, field_name in DAILY_TASKS:
            mark = "✅" if key in done else "⬜"
            lines.append(f"{mark} {label}（{min(p[field_name], goal)}/{goal}）")
        ev = self.event_region(gid)
        if ev:
            lines.append(f"🌾 今日丰收日：【{ev.name}】，派遣去那里结晶翻倍")
        return msg("\n".join(lines))

    # ---------- 丰收日 ----------

    def event_region(self, gid: str, day: str | None = None) -> Region | None:
        """每天每个群随机一个丰收日区域，派遣去那里结晶翻倍。只在派遣成功 8 次内能解锁的区域里选，多数人都用得上。"""
        if not bool(self._cfg("harvest_day", True)):
            return None
        pool = [r for r in self.t.regions if r.unlock <= 8]
        if not pool:
            return None
        return random.Random(f"{gid}-{day or self.today()}").choice(pool)

    # ---------- 管理统计 ----------

    def stats(self, gid: str) -> Reply:
        today = self.today()
        ov = self.db.group_overview(gid)
        rows = self.db.day_draws(gid, today)
        weights = self.engine().weights
        total_w = sum(weights.values()) or 1
        lines = ["📊 惠惠大陆统计（本群）", "━━━━━━━━━━"]
        if rows:
            c = {t: sum(1 for x in rows if x["tier"] == t) for t in TIERS}
            n = len(rows)
            players = len({x["user_id"] for x in rows})
            enh = sum(1 for x in rows if x["outcome"] == "enhance")
            lines.append(f"今日：{players} 人冒险 {n} 次（其中 {enh} 次重复抽到用来强化）")
            lines.append("今日出率：" + " ".join(
                f"{t} {c[t] * 100 / n:.0f}%（设定 {round(weights[t] * 100 / total_w, 1):g}%）" for t in reversed(ROLL_TIERS)))
            if c["UR"]:
                lines.append(f"今日 UR：{c['UR']} 次")
        else:
            lines.append("今日还没有人冒险")
        held = ov["by_tier"]
        lines.append(f"玩家 {ov['players']} 人 · 持有惠惠 {ov['held']} 只（"
                     + " ".join(f"{t}×{held.get(t, 0)}" for t in reversed(TIERS)) + f"），强化满级 {ov['maxed']} 只")
        avg = ov["crystals"] / ov["players"] if ov["players"] else 0
        lines.append(f"惠惠结晶：全群 {ov['crystals']} 个，人均 {avg:.1f}")
        lines.append(f"派遣中：{ov['dispatching']} 只 · 当建筑工：{ov['building']} 只")
        if (dl := self.domain_line(gid, today)):
            lines.append(dl.replace("惠惠领域：", "惠惠领域今日：", 1))
        fest = self.t.active_festival(self.now().date())
        lines.append(f"当前活动：{fest.name if fest else '无'}")
        ev = self.event_region(gid)
        lines.append(f"今日丰收日：{ev.name if ev else '未开启'}")
        return msg("\n".join(lines), at=False)

    # ---------- 查询 ----------

    def _status_label(self, row: dict, now_ts: int) -> str:
        if row["status"] == "build":
            return "惠惠领域 · 建造中"
        if row["status"] != "dispatch":
            return ""
        left = row["dispatch_end"] - now_ts
        region = self.t.region(row.get("dispatch_region") or "")
        where = f"{region.name} · " if region else ""
        return f"{where}已归来" if left <= 0 else f"{where}冒险中 · 剩 {fmt_left(left)}"

    def collection(self, gid: str, uid: str, name: str) -> Reply:
        rows = self.db.list_user(gid, uid, limit=15)
        counts = self.db.count_by_tier(gid, uid)
        p = self.db.get_player(gid, uid, self.today())
        now_ts = int(self.now().timestamp())
        items = [dict(self._brief(r), status=self._status_label(r, now_ts)) for r in rows]
        return Reply("collection", {
            "owner": name, "title": p["title"], "counts": counts,
            "total": sum(counts.values()), "items": items,
        })

    def dex(self, gid: str, uid: str, name: str) -> Reply:
        owned = self.db.dex(gid, uid)
        regular = [{"name": v.name, "short": short_name(v.name), "owned": v.name in owned, "tier": v.tier}
                   for v in self.t.variants]
        festivals = [{"name": f.name, "items": [{"name": v.name, "owned": v.name in owned, "tier": v.tier}
                                                 for v in f.variants]} for f in self.t.festivals]
        hidden = [{"name": v.name if v.name in owned else "？？？", "owned": v.name in owned}
                  for v in self.t.hidden]
        groups = []
        for region in self.t.regions:
            items = [x for x, v in zip(regular, self.t.variants) if v.region == region.name]
            if items:
                groups.append({"region": region.name, "items": items,
                               "done": len(items) >= 2 and all(x["owned"] for x in items)})
        rest = [x for x, v in zip(regular, self.t.variants) if not self.t.region(v.region)]
        if rest:
            groups.append({"region": "其他", "items": rest})
        return Reply("dex", {
            "owner": name, "regular": regular, "groups": groups, "festivals": festivals, "hidden": hidden,
            "got": sum(1 for r in regular if r["owned"]), "all": len(regular),
        })

    def ranking(self, gid: str) -> Reply:
        return Reply("ranking", {"rows": self.db.ranking(gid, 10, [v.name for v in self.t.rewards])}, at=False)

    def detail(self, gid: str, draw_id: int) -> Reply:
        row = self.db.get_megumi(gid, draw_id)
        if row is None:
            return msg(f"本群没有编号 #{draw_id} 的惠惠。")
        now_ts = int(self.now().timestamp())
        return Reply("detail", {
            "id": draw_id, "result": row["result"],
            "owner": self.db.player_name(gid, row["user_id"]),
            "status": self._status_label(row, now_ts), "region": self._region_name(row["result"]),
            "lore": self.t.lore_view(row["result"].variant, row["result"].rank),
        })

    def archive(self, gid: str, uid: str, name: str) -> Reply:
        """惠惠档案：按自己的她强化到过的最高等级解锁设定。"""
        v = self.t.find(name)
        if v is None:
            return msg("惠惠大陆上没有这位惠惠。变体名可以在「惠惠图鉴」里查看。")
        best = self.db.dex_best(gid, uid, v.name)
        if best is None:
            if v.hidden:
                return msg("关于她的传说，只有亲眼见过的人才知道。")
            return msg(f"你还没有遇到过{v.name}，抓到她之后才能翻开她的档案。")
        items = self.t.lore_view(v.name, best)
        if not items:
            return msg(f"{v.name}的档案还在整理中。")
        region = self.t.region(v.region)
        return Reply("archive", {"variant": v.name, "tier": v.tier, "best": LEVELS_BY_RANK[best], "items": items,
                                 "region": region.name if region else ""})

    def bag(self, gid: str, uid: str, name: str) -> Reply:
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        daily = self.daily_limit(gid)
        ex_max = self.cfg_int("exchange_daily_max", 5)
        pity = self.cfg_int("pity_threshold", 80)
        dispatching = self.db.list_user(gid, uid, limit=0, status="dispatch")
        return Reply("bag", {
            "owner": name, "title": p["title"], "crystals": p["crystals"],
            "remaining": max(0, daily - p["today_count"]) if daily > 0 else None,
            "bonus": p["bonus_draws"], "wish": p["wish"],
            "exchange": f"{p['exchange_count']}/{ex_max}" if ex_max > 0 else f"{p['exchange_count']}/不限",
            "exchange_cost": self.cfg_int("exchange_cost", 5),
            "duel": f"{p['duel_count']}/{self.cfg_int('duel_daily', 3)}",
            "dispatch": f"{len(dispatching)}/{self.cfg_int('dispatch_max', 2)}",
            "pity_left": pity - p["pity"] if pity > 0 else None,
            "explore": f"{len(self.t.unlocked_regions(p['dispatch_success']))}/{len(self.t.regions)}",
            "cobuild": (("今天已完成" if p["cobuild_date"] == today else "今天还没做（发送「惠惠共建」）")
                        if self.domain_on() and self.db.domain_get(gid) is not None else ""),
            "building": len(self.db.list_user(gid, uid, limit=0, status="build")),
        })

    # ---------- 结晶玩法 ----------

    def decompose(self, gid: str, uid: str, draw_id: int, confirmed: bool) -> Reply:
        row, err = self._own_idle(gid, uid, draw_id, "分解")
        if err:
            return err
        r: DrawResult = row["result"]
        if self._is_reward(r.variant):
            return msg(f"{r.variant}是惠惠领域送给大家的伙伴，不能分解。")
        lock = self.cfg_float("gift_lock_days", 7) * 86400
        left = int(row.get("gifted_at", 0) + lock - self.now().timestamp())
        if row.get("gifted_at") and left > 0:
            return msg(f"#{draw_id} 是别人送你的惠惠，收到后要过 {self.cfg_float('gift_lock_days', 7):g} 天才能分解"
                       f"（还剩 {fmt_left(left)}）。")
        value = CRYSTAL_VALUE.get(r.tier, 3) * (r.rank + 1)
        if (r.tier_rank >= TIER_RANK["SSR"] or r.rank >= LEVEL_RANK["SS"]) and not confirmed:
            return msg(f"#{draw_id} 是 {r.tier} {r.variant}（强化 {r.level}），分解后无法恢复，只能得到 {value} 个结晶。\n"
                       f"确定要分解请发送「惠惠分解 #{draw_id} 确认」。")
        self.db.delete_megumi(draw_id)
        self.db.add_crystals(gid, uid, value)
        p = self.db.get_player(gid, uid, self.today())
        return msg(f"#{draw_id} {r.variant}（{r.tier} · 强化 {r.level}）化作了 {value} 个惠惠结晶。当前结晶：{p['crystals']}")

    def exchange(self, gid: str, uid: str, n: int) -> Reply:
        n = max(1, min(int(n or 1), 20))
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        cost = self.cfg_int("exchange_cost", 5)
        ex_max = self.cfg_int("exchange_daily_max", 5)
        if ex_max > 0 and p["exchange_count"] + n > ex_max:
            left = max(0, ex_max - p["exchange_count"])
            return msg(f"每天最多兑换 {ex_max} 次，今天还能兑换 {left} 次。")
        if p["crystals"] < cost * n:
            return msg(f"兑换 {n} 次需要 {cost * n} 个结晶，你只有 {p['crystals']} 个。")
        self.db.update_player(
            gid, uid, crystals=p["crystals"] - cost * n, bonus_draws=p["bonus_draws"] + n,
            exchange_count=p["exchange_count"] + n, exchange_date=today,
        )
        return msg(f"消耗 {cost * n} 个结晶，获得 {n} 次额外冒险（今日次数用完后自动使用）。\n"
                   f"剩余结晶：{p['crystals'] - cost * n} · 额外次数：{p['bonus_draws'] + n}")

    def reroll(self, gid: str, uid: str, draw_id: int) -> Reply:
        row, err = self._own_idle(gid, uid, draw_id, "重铸")
        if err:
            return err
        old: DrawResult = row["result"]
        cost = REROLL_COST.get(old.tier, 3)
        p = self.db.get_player(gid, uid, self.today())
        if p["crystals"] < cost:
            return msg(f"重铸 {old.tier} 惠惠需要 {cost} 个结晶，你只有 {p['crystals']} 个。")
        new = self.engine().reroll(old)
        self.db.update_megumi(draw_id, result=new)
        self.db.update_player(gid, uid, crystals=p["crystals"] - cost)
        achs = self.check_achievements(gid, uid, new)
        return Reply("detail", {
            "id": draw_id, "result": new, "owner": self.db.player_name(gid, uid), "status": "",
            "headline": f"消耗 {cost} 个结晶重铸完成！属性总和 {old.stat_total} → {new.stat_total}",
            "achievements": achs,
        })

    def wish(self, gid: str, uid: str, name: str) -> Reply:
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        if p["wish"]:
            return msg(f"你已经许愿了【{p['wish']}】，下一抽就会实现，先去冒险吧。")
        v = self.t.find(name)
        if v is None:
            return msg("找不到这个变体，变体名可以在「惠惠图鉴」里查看。")
        if v.hidden:
            return msg("隐藏款不能许愿，只能靠缘分（或者去惠惠极点碰碰运气）。")
        if v.reward:
            return msg(f"{v.name}不在卡池里，惠惠领域的庄园建成后，参与共建就能领到。")
        off_season = v.festival is not None and v not in self.t.active_festival_variants(self.now().date())
        key, default = WISH_COST.get(v.tier, WISH_COST["SSR"])
        cost = self.cfg_int(key, default)
        if off_season:
            cost = max(cost, self.cfg_int("wish_cost_offseason", 200))
        discount = min(100.0, self.domain_bonus(gid, "wish_discount_pct"))
        if discount:
            cost = max(0, round(cost * (1 - discount / 100)))
        if p["crystals"] < cost:
            extra = "（限定变体在活动期以外许愿更贵）" if off_season else ""
            return msg(f"许愿 {v.tier}【{v.name}】需要 {cost} 个惠惠结晶{extra}，你只有 {p['crystals']} 个。")
        self.db.update_player(gid, uid, wish=v.name, crystals=p["crystals"] - cost)
        note = "（活动期以外的限定许愿）" if off_season else ""
        if discount:
            note += f"（惠惠许愿池 -{discount:g}%）"
        return msg(f"消耗 {cost} 个惠惠结晶，向惠惠大陆许愿 {v.tier}【{v.name}】{note}。"
                   f"下一次冒险必定遇到她（已经有她的话就给她强化一级）。")

    # ---------- 派遣 ----------

    def _default_region(self, r: DrawResult, unlocked: list[Region]) -> Region:
        home = self.t.region_of(r.variant)
        if home and home in unlocked:
            return home
        return unlocked[0]

    def dispatch_usage(self, gid: str, uid: str) -> Reply:
        """「惠惠派遣」没带编号时：提示用法，并列出可以派出去的惠惠。"""
        p = self.db.get_player(gid, uid, self.today())
        idle = self.db.list_user(gid, uid, limit=5, status="idle")
        opened = "、".join(r.name.removeprefix("惠惠大陆").removeprefix("惠惠")
                          for r in self.t.unlocked_regions(p["dispatch_success"]))
        lines = ["用法：惠惠派遣 #编号 区域，例如「惠惠派遣 #12 核心区」（不写区域就去她的故乡）"]
        if idle:
            lines.append("可以派遣的惠惠：" + "  ".join(f"#{x['id']} {x['result'].variant}" for x in idle))
        else:
            lines.append("你现在没有空闲的惠惠，先发送「惠惠大陆大冒险」抓一只吧。")
        lines.append(f"已开放的区域：{opened}")
        ev = self.event_region(gid)
        if ev:
            lines.append(f"🌾 今日丰收日：【{ev.name}】，派去那里结晶翻倍")
        return msg("\n".join(lines))

    def dispatch(self, gid: str, uid: str, draw_id: int, region_text: str = "") -> Reply:
        row, err = self._own_idle(gid, uid, draw_id, "再次派遣")
        if err:
            return err
        p = self.db.get_player(gid, uid, self.today())
        unlocked = self.t.unlocked_regions(p["dispatch_success"])
        r: DrawResult = row["result"]
        if region_text.strip():
            region = self.t.region(region_text)
            if region is None:
                return msg(f"惠惠大陆上没有「{region_text.strip()}」这个地方。发送「惠惠地图」查看所有区域。")
            if region not in unlocked:
                return msg(f"【{region.name}】还没解锁：累计派遣成功 {region.unlock} 次后开放"
                           f"（你现在 {p['dispatch_success']} 次）。")
        else:
            region = self._default_region(r, unlocked)
        limit = self.cfg_int("dispatch_max", 2)
        busy = self.db.list_user(gid, uid, limit=0, status="dispatch")
        if len(busy) >= limit:
            return msg(f"最多同时派遣 {limit} 只惠惠，先发送「惠惠收获」领取已归来的吧。")
        hours = max(0.1, self.cfg_float("dispatch_hours", 4))
        now = self.now()
        end = int(now.timestamp() + hours * 3600)
        ev = self.event_region(gid)
        is_event = ev is not None and ev.key == region.key
        self.db.update_megumi(draw_id, status="dispatch", dispatch_end=end, dispatch_region=region.key,
                              dispatch_event=int(is_event))
        back = datetime.fromtimestamp(end, now.tzinfo).strftime("%H:%M")
        train = self.domain_bonus(gid, "dispatch_rate_pct")
        rate = self.dispatch_rate(r, region, train / 100)
        home = self.t.region_of(r.variant) == region
        text = (f"#{draw_id} {r.variant} 出发前往【{region.name}】！预计 {back} 归来"
                f"（{fmt_left(end - int(now.timestamp()))}）。\n"
                f"这里看重{region.focus}，成功率约 {int(rate * 100)}%"
                + ("（回到故乡 +10%）" if home else "")
                + (f"（惠惠训练场 +{train:g}%）" if train else "")
                + f"，奖励 ×{region.mult:g}。归来后发送「惠惠收获」领取。")
        if is_event:
            text += f"\n🌾 今天是【{region.name}】的丰收日，这次冒险成功的结晶 ×{self.cfg_float('harvest_day_mult', 2):g}！"
        elif ev and ev in unlocked:
            text += f"\n🌾 提示：今天的丰收日是【{ev.name}】，派去那里结晶翻倍。"
        lines = self.task_progress(gid, uid, "dispatch", 1)
        return msg(text + ("\n" + "\n".join(lines) if lines else ""))

    def dispatch_rate(self, r: DrawResult, region: Region | None = None, bonus: float = 0) -> float:
        """派遣成功率。bonus 是惠惠训练场之类的额外加成（0.05 = +5%）。"""
        region = region or self.t.region("north_gate")
        if region is None:  # 没有区域数据时退回旧公式
            return min(0.95, 0.4 + (r.stats.get("体力", 0) + r.stats.get("速度", 0)) * 0.03 + bonus)
        rate = region.base + (r.stats.get(region.focus, 0) + r.stats.get("体力", 0)) * 0.025 + bonus
        if self.t.region_of(r.variant) == region:
            rate += 0.1
        return max(0.05, min(0.95, rate))

    def _event_line(self, r: DrawResult, success: bool, region: Region | None = None) -> str:
        key = "success" if success else "fail"
        pool = getattr(region, key, None) if region and self.rng.random() < 0.7 else None
        pool = (pool
                or self.t.dispatch_events.get(r.personality or "", {}).get(key)
                or self.t.dispatch_events.get("通用", {}).get(key)
                or ["{name}完成了冒险。" if success else "{name}空手而归。"])
        return self.rng.choice(pool).replace("{name}", r.variant)

    def harvest(self, gid: str, uid: str) -> Reply:
        busy = self.db.list_user(gid, uid, limit=0, status="dispatch")
        if not busy:
            return msg("你没有正在冒险的惠惠。发送「惠惠派遣 #编号 区域」派她们出发吧。")
        now_ts = int(self.now().timestamp())
        ready = [r for r in busy if r["dispatch_end"] <= now_ts]
        if not ready:
            soonest = min(r["dispatch_end"] for r in busy) - now_ts
            return msg(f"还没有惠惠归来，最快的一只还要 {fmt_left(soonest)}。")
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        before = {x.key for x in self.t.unlocked_regions(p["dispatch_success"])}
        crystals = draws = successes = 0
        events, finds = [], []
        pole_rate = self.cfg_float("pole_hidden_rate", 1) / 100
        rate_bonus = self.domain_bonus(gid, "dispatch_rate_pct") / 100
        crystal_bonus = 1 + self.domain_bonus(gid, "dispatch_crystal_pct") / 100
        for row in ready:
            r: DrawResult = row["result"]
            region = self.t.region(row.get("dispatch_region") or "north_gate")
            success = self.rng.random() < self.dispatch_rate(r, region, rate_bonus)
            mult = (region.mult if region else 1.0) * crystal_bonus
            harvest = success and bool(row.get("dispatch_event"))
            if harvest:
                mult *= self.cfg_float("harvest_day_mult", 2)
            gain = round((self.rng.randint(3, 8) + DISPATCH_BONUS.get(r.tier, 0) + r.rank) * mult) if success else 1
            extra = 1 if success and self.rng.random() < 0.15 else 0
            crystals += gain
            draws += extra
            successes += int(success)
            events.append({"id": row["id"], "variant": r.variant, "success": success,
                           "region": region.name if region else "",
                           "line": self._event_line(r, success, region), "gain": gain, "extra": extra,
                           "harvest": harvest})
            self.db.update_megumi(row["id"], status="idle", dispatch_end=0, dispatch_region="", dispatch_event=0)
            # 极点：成功时有很小概率带回隐藏款
            if success and region and region.key == "pole" and self.t.hidden and self.rng.random() < pole_rate:
                eng = self.engine()
                got = self._acquire(gid, uid, eng.build(self.rng.choice(self.t.hidden)), today, eng, log=False)
                finds.append({"id": got["id"], "variant": got["result"].variant, "outcome": got["outcome"],
                              "level": got["result"].level, "gain": got["gain"]})
        self.db.update_player(
            gid, uid, crystals=p["crystals"] + crystals, bonus_draws=p["bonus_draws"] + draws,
            dispatch_done=p["dispatch_done"] + len(ready),
            dispatch_success=p["dispatch_success"] + successes,
        )
        after = self.t.unlocked_regions(p["dispatch_success"] + successes)
        unlocked = [x.name for x in after if x.key not in before]
        achs = self.check_achievements(gid, uid)
        workshop = self.domain_bonus(gid, "dispatch_crystal_pct")
        return Reply("harvest", {"events": events, "crystals": crystals, "draws": draws,
                                 "still_out": len(busy) - len(ready), "achievements": achs,
                                 "unlocked": unlocked, "finds": finds,
                                 "domain_note": f"惠惠工坊加成：成功的冒险结晶 +{workshop:g}%" if workshop else ""})

    def world_map(self, gid: str, uid: str, name: str) -> Reply:
        p = self.db.get_player(gid, uid, self.today())
        succ = p["dispatch_success"]
        homes: dict[str, list[str]] = {}
        for v in self.t.variants + self.t.all_festival_variants():
            homes.setdefault(v.region, []).append(short_name(v.name))
        regions = []
        for r in self.t.regions:
            regions.append({
                "key": r.key, "name": r.name, "focus": r.focus, "mult": r.mult, "unlock": r.unlock,
                "open": r.unlock <= succ, "x": r.x, "y": r.y, "homes": homes.get(r.name, []),
            })
        ev = self.event_region(gid)
        for r in regions:
            r["event"] = bool(ev and r["key"] == ev.key)
        locked = [r for r in regions if not r["open"]]
        nxt = min(locked, key=lambda r: r["unlock"]) if locked else None
        return Reply("map", {
            "owner": name, "success": succ, "regions": regions,
            "open_count": len(regions) - len(locked), "total": len(regions),
            "next": {"name": nxt["name"], "need": nxt["unlock"] - succ} if nxt else None,
            "event": ev.name if ev else "",
        })

    # ---------- 对决 ----------

    @staticmethod
    def base_power(r: DrawResult) -> int:
        return r.stat_total + DUEL_TIER_POWER.get(r.tier, 0)

    def _strongest(self, gid: str, uid: str) -> dict | None:
        rows = self.db.list_user(gid, uid, limit=0, status="idle")
        return max(rows, key=lambda x: (self.base_power(x["result"]), -x["id"]), default=None)

    def duel(self, gid: str, uid: str, name: str, target: str, my_id: int | None = None) -> Reply:
        if target == uid:
            return msg("不能和自己对决。")
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        limit = self.cfg_int("duel_daily", 3)
        if limit > 0 and p["duel_count"] >= limit:
            return msg(f"今天的 {limit} 次对决已经用完了。")
        if self.db.dueled_today(gid, uid, target, today):
            return msg(f"今天已经挑战过 {self.db.player_name(gid, target)} 了，换个对手吧。")
        if my_id is not None:
            mine, err = self._own_idle(gid, uid, my_id, "出战")
            if err:
                return err
        else:
            mine = self._strongest(gid, uid)
            if mine is None:
                return msg("你没有能出战的惠惠（冒险中的不能出战）。")
        theirs = self._strongest(gid, target)
        target_name = self.db.player_name(gid, target)
        if theirs is None:
            return msg(f"{target_name} 还没有能出战的惠惠。")

        a, b = mine["result"], theirs["result"]
        sides = []
        for me, other in ((a, b), (b, a)):
            notes, power = [], self.base_power(me)
            roll = self.rng.randint(0, 8)
            power += roll
            if me.personality and other.personality and me.personality in COUNTER_RING:
                i = COUNTER_RING.index(me.personality)
                if COUNTER_RING[(i + 1) % len(COUNTER_RING)] == other.personality:
                    power += 4
                    notes.append(f"性格克制（{me.personality} 克 {other.personality}）+4")
            if me.burst and self.rng.random() < me.burst / 200:
                power += 8
                notes.append("爆裂暴击 +8")
            sides.append({"power": power, "notes": notes})

        win = self.cfg_int("duel_reward", 3)
        # 对手基础战力不到自己的 70% 时，赢了也没有奖励（防止拿小号刷结晶）
        bully = self.base_power(b) < self.base_power(a) * self.cfg_float("duel_weak_ratio", 0.7)
        if sides[0]["power"] > sides[1]["power"] and bully:
            win_attacker = 0
        else:
            win_attacker = win
        if sides[0]["power"] == sides[1]["power"]:
            winner = None
            self.db.add_crystals(gid, uid, 1)
            self.db.add_crystals(gid, target, 1)
        elif sides[0]["power"] > sides[1]["power"]:
            winner = "attacker"
            if win_attacker:  # 碾压弱小的胜利不给结晶，也不计入「决斗者」成就的胜场
                self.db.add_crystals(gid, uid, win_attacker)
                self.db.update_player(gid, uid, duel_wins=p["duel_wins"] + 1)
        else:
            winner = "defender"
            self.db.add_crystals(gid, target, win)
            tp = self.db.get_player(gid, target, today)
            self.db.update_player(gid, target, duel_wins=tp["duel_wins"] + 1)
        self.db.update_player(gid, uid, name=name, duel_count=p["duel_count"] + 1, duel_date=today)
        self.db.log_duel(gid, uid, target, today)
        achs = []
        if winner == "attacker":
            achs = self.check_achievements(gid, uid)
        elif winner == "defender":
            self.check_achievements(gid, target)
        # 碾压弱小的对决不计入每日任务（和不给结晶、不计胜场一致）
        task_lines = [] if (bully and winner == "attacker") else self.task_progress(gid, uid, "duel", 1)
        return Reply("duel", {
            "tasks": task_lines,
            "attacker": dict(self._brief(mine), owner=name, **sides[0]),
            "defender": dict(self._brief(theirs), owner=target_name, **sides[1]),
            "winner": winner, "reward": win_attacker if winner == "attacker" else win,
            "bully": bully and winner == "attacker", "achievements": achs,
        }, mention=[target])

    # ---------- 赠送 ----------

    def gift(self, gid: str, uid: str, draw_id: int, target: str) -> Reply:
        if target == uid:
            return msg("不能送给自己。")
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        limit = self.cfg_int("gift_daily", 3)
        if limit > 0 and p["gift_count"] >= limit:
            return msg(f"每天最多赠送 {limit} 次，明天再送吧。")
        row, err = self._own_idle(gid, uid, draw_id, "赠送")
        if err:
            return err
        r: DrawResult = row["result"]
        if self._is_reward(r.variant):
            return msg(f"{r.variant}是惠惠领域送给每个人的伙伴，不能转送。")
        self.db.update_megumi(draw_id, user_id=target, gifted_at=int(self.now().timestamp()))
        self.db.update_player(gid, uid, gift_count=p["gift_count"] + 1, gift_date=today)
        self.db.add_dex(gid, target, r.variant, r.rank)
        self.db.update_player(gid, target)  # 确保对方有记录
        self.check_achievements(gid, target)
        reply = msg(f"你把 #{draw_id} {r.variant}（{r.tier} · 强化 {r.level}）送给了 {self.db.player_name(gid, target)}。"
                    f"收到的惠惠 {self.cfg_float('gift_lock_days', 7):g} 天内不能分解。")
        reply.mention = [target]
        return reply

    # ---------- 惠惠领域（惠惠共建） ----------

    def dcfg(self, key: str, default):
        """读 WebUI「惠惠共建」分组里的配置，类型跟默认值一致。"""
        d = self._cfg("domain", None)
        v = d.get(key) if isinstance(d, dict) else None
        if v is None or v == "":
            return default
        try:
            return type(default)(v)
        except (TypeError, ValueError):
            return default

    def domain_on(self) -> bool:
        return bool(self.dcfg("enable", True))

    def builds(self) -> list[Build]:
        """建造顺序。需要的建造值和加成数值以 WebUI 配置为准，没配就用 domain.json。"""
        out = []
        for b in self.t.builds:
            cost = max(1, self.dcfg(f"cost_{b.key}", int(b.cost)))
            value = b.value if isinstance(b.value, str) else self.dcfg(f"value_{b.key}", float(b.value))
            out.append(replace(b, cost=cost, value=value))
        return out

    @staticmethod
    def _current(builds: list[Build], done: dict) -> Build | None:
        return next((b for b in builds if b.key not in done), None)

    def effect_text(self, b: Build) -> str:
        if b.effect == "gift":
            v = self.t.find(str(b.value))
            return f"每人一只 {v.tier} {v.name}" if v else f"每人一只{b.value}"
        tmpl = EFFECT_TEXT.get(b.effect)
        return tmpl.format(f"{float(b.value):g}") if tmpl else b.effect

    def domain_bonus(self, gid: str, effect: str) -> float:
        """已建成建筑的加成：建筑工名额取最大值，其他累加。共建关闭时都不生效。"""
        if not self.domain_on() or not self.t.builds:
            return 0
        done = self.db.domain_done(gid)
        vals = [float(b.value) for b in self.builds() if b.key in done and b.effect == effect]
        if not vals:
            return 0
        return max(vals) if effect == "builder_slots" else sum(vals)

    def daily_limit(self, gid: str) -> int:
        """每日次数（含惠惠神社的加成）；0 表示不限。"""
        daily = self.cfg_int("daily_limit", 10)
        return daily + int(self.domain_bonus(gid, "daily_draws")) if daily > 0 else daily

    def builder_rate(self, r: DrawResult) -> float:
        """一只建筑工每小时的建造值：力量 × 系数，建筑惠惠再加成。"""
        rate = r.stats.get("力量", 0) * self.dcfg("build_per_strength", 1.0)
        v = self.t.find(r.variant)
        if v is not None and v.builder:
            rate *= 1 + self.dcfg("builder_bonus", 50) / 100
        return round(rate, 2)

    def _is_reward(self, variant: str) -> bool:
        v = self.t.find(variant)
        return bool(v and v.reward)

    def _give_reward(self, gid: str, uid: str, variant: Variant) -> dict | None:
        """送一只领域赠送的惠惠；已经有了就不送。"""
        if self.db.owned_variant(gid, uid, variant.name):
            return None
        eng = self.engine()
        return self._acquire(gid, uid, eng.build(variant), self.today(), eng, log=False)

    def _advance(self, gid: str, progress: float, now_ts: int) -> list[dict]:
        """记上进度，够了就建成（可以连建好几座），多出的顺延。全部建成时建筑工自动收工。"""
        builds = self.builds()
        done = self.db.domain_done(gid)
        finished = []
        while (cur := self._current(builds, done)) is not None and progress >= cur.cost:
            progress -= cur.cost
            self.db.domain_mark_done(gid, cur.key, now_ts)
            done[cur.key] = now_ts
            item = {"key": cur.key, "title": cur.title, "effect": self.effect_text(cur), "gifts": 0, "gift": ""}
            if cur.effect == "gift" and (v := self.t.find(str(cur.value))):
                item["gift"] = f"{v.tier} {v.name}"
                item["gifts"] = sum(1 for c in self.db.domain_contrib(gid)
                                    if self._give_reward(gid, c["user_id"], v))
            finished.append(item)
        if builds and self._current(builds, done) is None:
            released = self.db.release_builders(gid)
            if finished:
                finished[-1]["released"] = released
        self.db.domain_set(gid, progress, now_ts)
        return finished

    def settle_domain(self, gid: str) -> list[dict]:
        """把上次结算以来建筑工的产出记上。返回这次建成的建筑。"""
        d = self.db.domain_get(gid)
        if d is None:
            return []
        now_ts = int(self.now().timestamp())
        if not self.domain_on():
            self.db.domain_set(gid, d["progress"], now_ts)
            return []
        dt = max(0, now_ts - d["last_settle"])
        gains: dict[str, float] = {}
        if dt:
            for m in self.db.builders(gid):
                g = self.builder_rate(m["result"]) * dt / 3600
                gains[m["user_id"]] = gains.get(m["user_id"], 0) + g
                self.db.update_megumi(m["id"], build_points=m["build_points"] + g)
        today = self.today()
        for u, g in gains.items():
            self.db.domain_add(gid, today, u, g)
        return self._advance(gid, d["progress"] + sum(gains.values()), now_ts)

    def domain_news(self, gid: str, finished: list[dict]) -> list[str]:
        """建成公告。"""
        if not finished:
            return []
        lines = []
        for f in finished:
            lines.append(f"🎉 惠惠领域【{f['title']}】建成了！全群加成：{f['effect']}")
            if f["gifts"]:
                lines.append(f"🎁 {f['gifts']} 位参与过共建的群友各获得一只 {f['gift']}，发送「我的惠惠」查看。"
                             f"之后第一次共建的群友也能领到。")
        builds = self.builds()
        cur = self._current(builds, self.db.domain_done(gid))
        if cur is None:
            lines.append("🏰 惠惠领域全部建成！感谢大家，建筑工们都收工回家了。")
        else:
            lines.append(f"下一座开工：{cur.title}（需要 {cur.cost} 建造值，建成后{self.effect_text(cur)}）")
        return lines

    def domain_tick(self, gid: str) -> str:
        """后台定时结算；有建筑建成时返回要发到群里的公告。"""
        return "\n".join(self.domain_news(gid, self.settle_domain(gid)))

    def _progress_line(self, gid: str) -> str:
        d = self.db.domain_get(gid)
        cur = self._current(self.builds(), self.db.domain_done(gid))
        if d is None or cur is None:
            return ""
        pct = min(100, int(d["progress"] * 100 / cur.cost))
        rate = sum(self.builder_rate(m["result"]) for m in self.db.builders(gid))
        return (f"【{cur.title}】{int(d['progress'])}/{cur.cost}（{pct}%）"
                + (f" · 建筑工每小时 +{rate:g}" if rate else ""))

    def cobuild(self, gid: str, uid: str, name: str) -> Reply:
        """惠惠共建：每人每天一次，给正在建的建筑加建造值。群里第一次共建时领域开工。"""
        if not self.domain_on():
            return msg("惠惠共建没有开启。")
        if not self.t.builds:
            return msg("惠惠领域的建筑表是空的（resources/domain.json）。")
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        if p["cobuild_date"] == today:
            line = self._progress_line(gid)
            return msg("你今天已经共建过了，明天再来吧！" + (f"\n正在建造{line}" if line else ""))
        lines = []
        now_ts = int(self.now().timestamp())
        if self.db.domain_get(gid) is None:
            self.db.domain_start(gid, now_ts)
            first = self.builds()[0]
            lines.append(f"🏗 本群的惠惠领域开工了！第一座：{first.title}（需要 {first.cost} 建造值）")
        finished = self.settle_domain(gid)
        cur = self._current(self.builds(), self.db.domain_done(gid))
        if cur is None:
            return msg("\n".join(self.domain_news(gid, finished) or ["惠惠领域已经全部建成啦！发送「惠惠领域」看看全群加成。"]))
        pts = self.dcfg("cobuild_points", 100)
        self.db.update_player(gid, uid, name=name, cobuild_date=today)
        self.db.domain_add(gid, today, uid, pts)
        d = self.db.domain_get(gid)
        finished += self._advance(gid, d["progress"] + pts, now_ts)
        lines.append(f"🧱 你为【{cur.title}】添了 {pts} 建造值！")
        news = self.domain_news(gid, finished)
        line = self._progress_line(gid)
        if news:
            lines += news
        elif line:
            lines.append(f"正在建造{line}")
        # 庄园建成之后才来的群友：共建一次也能领到建筑惠惠
        for b in self.builds():
            if b.effect == "gift" and b.key in self.db.domain_done(gid) and (v := self.t.find(str(b.value))):
                got = self._give_reward(gid, uid, v)
                if got:
                    lines.append(f"🎁 你领到了一只 {v.tier} {v.name} #{got['id']}，"
                                 f"发送「惠惠建造 #{got['id']}」派她去工地（建造 +{self.dcfg('builder_bonus', 50)}%）。")
        if (self.domain_bonus(gid, "builder_slots") > 0 and self._current(self.builds(), self.db.domain_done(gid))
                and not self.db.list_user(gid, uid, limit=1, status="build")):
            lines.append("💡 发送「惠惠建造 #编号」派惠惠去当建筑工，每小时按她的力量增加建造值。")
        return msg("\n".join(lines))

    def _builder_slots_hint(self) -> str:
        first = next((b for b in self.builds() if b.effect == "builder_slots"), None)
        return f"{first.title if first else '主基地'}建成后才能派惠惠当建筑工。"

    def builder_usage(self, gid: str, uid: str) -> Reply:
        """「惠惠建造」没带编号：用法、自己的建筑工和推荐人选。"""
        lines = ["用法：惠惠建造 #编号 — 派一只惠惠去领域当建筑工，每小时增加「力量」点建造值，"
                 "直到「惠惠收工 #编号」"]
        if self.db.domain_get(gid) is None:
            lines.append("本群的惠惠领域还没开工，先发送「惠惠共建」吧。")
            return msg("\n".join(lines))
        slots = int(self.domain_bonus(gid, "builder_slots"))
        mine = self.db.list_user(gid, uid, limit=0, status="build")
        if slots <= 0:
            lines.append(self._builder_slots_hint())
        else:
            lines.append(f"建筑工名额：{len(mine)}/{slots}")
        if mine:
            lines.append("工地上：" + "  ".join(
                f"#{m['id']} {m['result'].variant}（每小时 +{self.builder_rate(m['result']):g}）" for m in mine))
        idle = sorted(self.db.list_user(gid, uid, limit=0, status="idle"),
                      key=lambda m: (-self.builder_rate(m["result"]), m["id"]))[:3]
        if idle:
            lines.append("最能干的空闲惠惠：" + "  ".join(
                f"#{m['id']} {m['result'].variant}（力量 {m['result'].stats.get('力量', 0)}）" for m in idle))
        return msg("\n".join(lines))

    def assign_builder(self, gid: str, uid: str, draw_id: int) -> Reply:
        if not self.domain_on():
            return msg("惠惠共建没有开启。")
        if self.db.domain_get(gid) is None:
            return msg("本群的惠惠领域还没开工，先发送「惠惠共建」打下地基吧。")
        row = self.db.get_megumi(gid, draw_id)
        if row is not None and row["user_id"] == uid and row["status"] == "build":
            return msg(f"#{draw_id} {row['result'].variant} 已经在工地上了。")
        row, err = self._own_idle(gid, uid, draw_id, "去当建筑工")
        if err:
            return err
        finished = self.settle_domain(gid)
        news = self.domain_news(gid, finished)
        if self._current(self.builds(), self.db.domain_done(gid)) is None:
            return msg("\n".join(news + ["惠惠领域已经全部建成，不需要建筑工了。"]))
        slots = int(self.domain_bonus(gid, "builder_slots"))
        if slots <= 0:
            return msg("\n".join(news + [self._builder_slots_hint()]))
        mine = self.db.list_user(gid, uid, limit=0, status="build")
        if len(mine) >= slots:
            return msg("\n".join(news + [f"你的建筑工名额已满（{len(mine)}/{slots}），"
                                         f"先发送「惠惠收工 #编号」换人。"]))
        r: DrawResult = row["result"]
        self.db.update_megumi(draw_id, status="build", build_since=int(self.now().timestamp()), build_points=0)
        v = self.t.find(r.variant)
        bonus = f"（{v.name} +{self.dcfg('builder_bonus', 50)}%）" if v is not None and v.builder else ""
        text = (f"#{draw_id} {r.variant} 扛起工具去惠惠领域当建筑工了！力量 {r.stats.get('力量', 0)}，"
                f"每小时 +{self.builder_rate(r):g} 建造值{bonus}。\n"
                f"建筑工 {len(mine) + 1}/{slots} · 想叫她回来就发送「惠惠收工 #{draw_id}」")
        line = self._progress_line(gid)
        if line:
            text += f"\n正在建造{line}"
        return msg("\n".join(news + [text]))

    def recall_usage(self, gid: str, uid: str) -> Reply:
        mine = self.db.list_user(gid, uid, limit=0, status="build")
        if not mine:
            return msg("用法：惠惠收工 #编号。你现在没有在工地上的惠惠。")
        return msg("用法：惠惠收工 #编号\n工地上：" + "  ".join(f"#{m['id']} {m['result'].variant}" for m in mine))

    def recall_builder(self, gid: str, uid: str, draw_id: int) -> Reply:
        row = self.db.get_megumi(gid, draw_id)
        if row is None or row["user_id"] != uid:
            return msg(f"你在本群没有编号 #{draw_id} 的惠惠。")
        if row["status"] != "build":
            return msg(f"#{draw_id} {row['result'].variant} 没有在工地上。")
        news = self.domain_news(gid, self.settle_domain(gid))
        row = self.db.get_megumi(gid, draw_id)
        if row["status"] != "build":  # 刚好全部建成，已经自动收工
            return msg("\n".join(news))
        worked = int(self.now().timestamp()) - row["build_since"] if row["build_since"] else 0
        self.db.update_megumi(draw_id, status="idle", build_since=0, build_points=0)
        return msg("\n".join(news + [
            f"#{draw_id} {row['result'].variant} 收工啦！这次干了 {fmt_left(worked)}，"
            f"贡献了 {int(row['build_points'])} 建造值。"]))

    def domain(self, gid: str, uid: str, name: str) -> Reply:
        """惠惠领域：建筑进度、全群加成、自己的建筑工和贡献榜。"""
        if not self.domain_on():
            return msg("惠惠共建没有开启。")
        if self.db.domain_get(gid) is None:
            return msg("本群的惠惠领域还没开工。发送「惠惠共建」，和大家一起打下第一块地基吧！")
        finished = self.settle_domain(gid)
        d = self.db.domain_get(gid)
        builds, done = self.builds(), self.db.domain_done(gid)
        cur = self._current(builds, done)
        workers = self.db.builders(gid)
        rate = round(sum(self.builder_rate(m["result"]) for m in workers), 1)
        mains = [b for b in builds if b.main and b.key in done]
        base = max(mains, key=lambda b: b.main, default=None)
        current = None
        if cur is not None:
            left = max(0.0, cur.cost - d["progress"])
            current = {"title": cur.title, "progress": int(d["progress"]), "cost": cur.cost,
                       "pct": min(100, int(d["progress"] * 100 / cur.cost)), "effect": self.effect_text(cur),
                       "eta": fmt_eta(left / rate * 3600) if rate > 0 else ""}
        bonuses = []
        for effect in EFFECT_TEXT:
            val = self.domain_bonus(gid, effect)
            if val:
                bonuses.append(EFFECT_TEXT[effect].format(f"{val:g}"))
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        contrib = self.db.domain_contrib(gid)
        mine = [m for m in workers if m["user_id"] == uid]
        return Reply("domain", {
            "owner": name, "base": base.title if base else "", "base_name": base.name if base else "",
            "done": sum(1 for b in builds if b.key in done), "total": len(builds),
            "rate": rate, "workers": len(workers), "current": current,
            "buildings": [{"title": b.title, "effect": self.effect_text(b), "cost": b.cost,
                           "state": "done" if b.key in done else ("current" if cur and b.key == cur.key else "todo")}
                          for b in builds],
            "bonuses": bonuses,
            "slots": int(self.domain_bonus(gid, "builder_slots")),
            "mine": [{"id": m["id"], "variant": m["result"].variant, "tier": m["result"].tier,
                      "rate": self.builder_rate(m["result"])} for m in mine],
            "cobuilt": p["cobuild_date"] == today,
            "my_points": int(next((c["points"] for c in contrib if c["user_id"] == uid), 0)),
            "rows": [{"name": c["name"] or c["user_id"], "points": int(c["points"])} for c in contrib[:5]],
            "news": self.domain_news(gid, finished),
        })

    def domain_line(self, gid: str, day: str) -> str:
        """日报里的领域一行。"""
        if not self.domain_on() or self.db.domain_get(gid) is None:
            return ""
        s = self.db.domain_day(gid, day)
        done = self.db.domain_done(gid)
        tz = self.now().tzinfo
        built = [b.title for b in self.builds()
                 if b.key in done and datetime.fromtimestamp(done[b.key], tz).date().isoformat() == day]
        parts = []
        if s["players"]:
            parts.append(f"{s['players']} 人出力，建造值 +{int(s['points'])}")
        if built:
            parts.append("建成" + "、".join(f"【{t}】" for t in built))
        line = self._progress_line(gid)
        parts.append(f"正在建造{line}" if line else "已全部建成")
        return "惠惠领域：" + "；".join(parts)

    def domain_status(self, gid: str) -> str:
        """管理员「惠惠管理 状态」里的一行。"""
        if not self.domain_on():
            return "惠惠共建：关闭"
        if self.db.domain_get(gid) is None:
            return "惠惠共建：开启 · 本群还没开工"
        builds = self.builds()
        done = self.db.domain_done(gid)
        return f"惠惠共建：开启 · 已建成 {sum(1 for b in builds if b.key in done)}/{len(builds)}"

    # ---------- 日报 ----------

    def report(self, gid: str, day: str) -> Reply | None:
        rows = self.db.day_draws(gid, day)
        if not rows:
            return None
        per: dict[str, dict] = {}
        for r in rows:
            u = per.setdefault(r["user_id"], {"name": r["name"] or r["user_id"], "n": 0, "SSR": 0, "SR": 0})
            u["n"] += 1
            if r["tier"] in ("SSR", "UR"):
                u["SSR"] += 1
            elif r["tier"] == "SR":
                u["SR"] += 1
        ssr: dict[tuple, dict] = {}  # 同一个人同一变体合并成一条
        for r in rows:
            if r["tier"] in ("SSR", "UR"):
                key = (r["user_id"], r["variant"])
                ssr.setdefault(key, {"name": per[r["user_id"]]["name"], "variant": r["variant"],
                                     "tier": r["tier"], "n": 0})["n"] += 1
        maxed = [{"name": per[r["user_id"]]["name"], "variant": r["variant"]}
                 for r in rows if r["outcome"] == "enhance" and r["level"] == LEVELS[-1]]
        lucky = max(per.values(), key=lambda u: (u["SSR"], u["SR"], -u["n"]))
        unlucky_pool = [u for u in per.values() if u["n"] >= 10 and u["SSR"] == 0]
        unlucky = max(unlucky_pool, key=lambda u: u["n"], default=None)
        return Reply("report", {
            "day": day, "total": len(rows), "players": len(per), "ssr": list(ssr.values()), "maxed": maxed,
            "lucky": lucky if lucky["SSR"] else None, "unlucky": unlucky,
            "today_event": (ev.name if (ev := self.event_region(gid)) else ""),
            "domain": self.domain_line(gid, day),
        }, at=False)

    # ---------- 管理 ----------

    def grant(self, gid: str, uids: list[str], what: str, n: int) -> Reply:
        for u in uids:
            if what == "次数":
                self.db.add_bonus_draws(gid, u, n)
            else:
                self.db.add_crystals(gid, u, n)
        return msg(f"已给 {len(uids)} 人发放 {n} {'次额外冒险' if what == '次数' else '个结晶'}。", at=False)

    def admin_delete(self, gid: str, draw_id: int) -> Reply:
        row = self.db.get_megumi(gid, draw_id)
        if row is None:
            return msg(f"本群没有编号 #{draw_id} 的惠惠。", at=False)
        self.db.delete_megumi(draw_id)
        return msg(f"已删除 #{draw_id} {row['result'].variant}。", at=False)

    def reset_today(self, gid: str, uids: list[str]) -> Reply:
        for u in uids:
            self.db.reset_today(gid, u)
            self._last_draw.pop((gid, u), None)
        return msg(f"已重置 {len(uids)} 人的今日次数。", at=False)
