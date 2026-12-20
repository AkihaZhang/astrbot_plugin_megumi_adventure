"""业务层：组合抽卡、任务、领域和酒馆规则，不依赖 AstrBot。

指令返回 Reply（kind + data），由 render.py 转成文字、cards.py 转成图片。
方法都是同步的，插件里在锁内用 asyncio.to_thread 调用。
"""

from __future__ import annotations

import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import wraps
from typing import Any

from . import academy, collection as inventory, duel as battles, stars
from .config import Settings
from .boss import WorldBoss
from .legacy import OLD_TITLES
from .commands import MAX_EXCHANGE, MAX_GRANT, MAX_MULTI
from .dialogue import Dialogue
from .dispatch import recommend, reward
from .domain import EFFECT_TEXT, DomainRules, bonuses, build_points, work_periods
from .economy import Economy
from .gacha import (LEVEL_RANK, LEVELS, ROLL_TIERS, TIER_RANK, TIERS, DrawResult,
                    GachaEngine, Region, Templates, Variant, short_name)
from .growth import BOND_TITLE, TITLES, Growth, friendship, progress, relation
from .progress import ACHIEVEMENTS as ACHIEVEMENTS, DAILY_TASKS, PlayerProgress
from .research import AUTO_RATES, QUOTE_RATES, RESEARCHER, Research, dispatch_weights, level
from .storage import Storage
from .tavern import Lineup, Tavern
from .town import Town, prosperity

LEVELS_BY_RANK = dict(enumerate(LEVELS))

# 已经强化到 SSS 后再抽到同一变体转化的结晶；分解时按 ×(强化等级+1) 返还
CRYSTAL_VALUE = {"R": 3, "SR": 8, "SSR": 25, "UR": 50}
WISH_COST = {"R": ("wish_cost_r", 10), "SR": ("wish_cost_sr", 20), "SSR": ("wish_cost_ssr", 200)}

@dataclass(frozen=True)
class DrawBatch:
    """一次指令共用一个结算日期、次数上限和抽卡引擎。"""
    day: date
    daily: int
    engine: GachaEngine

    def available(self, p: dict) -> int | None:
        if self.daily <= 0:
            return None
        return max(0, self.daily - p["today_count"]) + p["bonus_draws"]


@dataclass
class Reply:
    kind: str
    data: dict = field(default_factory=dict)
    at: bool = True  # 是否 @ 发送者
    mention: list[str] = field(default_factory=list)  # 额外要 @ 的人（例如被挑战者）
    allow_quote: bool = True


def msg(text: str, at: bool = True) -> Reply:
    return Reply("msg", {"text": text}, at)


def guarantee_left(limit: int, count: int) -> int | None:
    """许愿等情况会让保底顺延到下一抽。"""
    return max(1, limit - count) if limit > 0 else None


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


def atomic(method):
    """一个写操作共用同一事务，结算中出错时一并回滚。"""
    @wraps(method)
    def run(self, *args, message_key=None, **kwargs):
        with self.economy.transaction(message_key) as accepted:
            if not accepted:
                return Reply("msg", {"text": "这条消息已处理，未重复结算。"}, allow_quote=False)
            return method(self, *args, **kwargs)
    return run


def draw_action(method):
    """先去重、检查冷却，只在成功提交后更新冷却。"""
    @atomic
    def draw(self, gid, uid, *args, **kwargs):
        return self._gate(gid, uid) or method(self, gid, uid, *args, **kwargs)

    @wraps(method)
    def run(self, gid, uid, *args, **kwargs):
        reply = draw(self, gid, uid, *args, **kwargs)
        if reply.kind in ("draw", "multi"):
            self._pass_gate(gid, uid)
        return reply
    return run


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
        self.settings = Settings(cfg)
        self.economy = Economy(storage, now_fn)
        self.now = self.economy.now
        self.mono = mono_fn
        self.rng = rng or random.Random()
        self.quote_rng = random.Random()
        self._quote_last: dict[str, float] = {}
        self.rules = DomainRules(templates, self.dcfg)
        self.dialogue = Dialogue(templates)
        self.growth = Growth(storage, self.economy, self.gcfg, self.dialogue)
        self.lab = Research(storage, self.rcfg, self._give_researcher, self.growth.xp)
        self.business = Town(storage, self.economy, self.rules, self.growth)
        self.world = WorldBoss(storage, self.economy, templates, self.settings.group)
        self.catalog = Tavern(storage, templates, self.tcfg)
        self._last_draw: dict[tuple[str, str], float] = {}
        self._group_hits: dict[str, deque] = {}
        self.progress = PlayerProgress(storage, templates, self.economy)
        self.all_achs = self.progress.all_achs

    # ---------- 工具 ----------

    def today(self) -> str:
        return self.now().date().isoformat()

    def engine(self) -> GachaEngine:
        return self.settings.engine(self.t, self.rng)

    def sync_tiers(self) -> int:
        """启动时调用：按 templates.json 同步每只惠惠的稀有度（改了分档也不用迁移数据）。"""
        tiers = {v.name: v.tier for v in self.t.all_variants()}
        return self.db.sync_tiers(tiers)

    def _own_idle(self, gid: str, uid: str, draw_id: int, action: str,
                  *, require_unlocked: bool = False) -> tuple[dict | None, Reply | None]:
        row = self.db.get_megumi(gid, draw_id)
        if row is None or row["user_id"] != uid:
            return None, msg(f"你在本群没有编号 #{draw_id} 的惠惠。")
        if require_unlocked and row["locked"]:
            return None, msg(f"#{draw_id} 已锁定，先发送「惠惠解锁 #{draw_id}」才能{action}。")
        if row["status"] == "dispatch":
            return None, msg(f"#{draw_id} {row['result'].variant} 正在冒险中，回来后才能{action}。")
        if row["status"] == "research":
            return None, msg(f"#{draw_id} 正在研发，发送「惠惠撤研 #{draw_id}」后才能{action}。")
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
        rate = self.settings.integer("group_rate_per_minute", 20)
        hits = self._group_hits.setdefault(gid, deque())
        while hits and now_m - hits[0] > 60:
            hits.popleft()
        if rate > 0 and len(hits) >= rate:
            return msg("惠惠们忙不过来了，大家稍等一分钟再出发吧。")
        cooldown = self.settings.integer("cooldown_seconds", 10)
        last = self._last_draw.get((gid, uid))
        if cooldown > 0 and last is not None and now_m - last < cooldown:
            return msg(f"惠惠们还在休息，{int(cooldown - (now_m - last)) + 1} 秒后再来吧。")
        return None

    def _pass_gate(self, gid: str, uid: str) -> None:
        now_m = self.mono()
        self._group_hits.setdefault(gid, deque()).append(now_m)
        self._last_draw[(gid, uid)] = now_m

    def _out_of_draws(self, daily: int, p: dict) -> Reply:
        cost = self.settings.integer("exchange_cost", 5)
        hint = f"\n你有 {p['crystals']} 个惠惠结晶，可以发送「惠惠兑换」换次数。" if p["crystals"] >= cost else ""
        return msg(f"今天的 {daily} 次冒险已经用完了，明天再来吧！{hint}")

    def _acquire(self, gid: str, uid: str, drawn: DrawResult, today: str, eng: GachaEngine,
                 log: bool = True) -> dict:
        """所有来源共用结算。先定目标星级，再比较同星级五维，永不拼接属性。"""
        owned = self.db.owned_variant(gid, uid, drawn.variant)
        unlocked, from_level, gain = [], None, 0
        news, changes = [], {}
        if not owned:
            outcome, draw_id, final = "new", self.db.insert_megumi(gid, uid, drawn, today), drawn
        else:
            target = next((x for x in owned if not x["result"].maxed), owned[0])
            draw_id, old = target["id"], target["result"]
            final = old
            if old.maxed:
                outcome = "max"
                gain = CRYSTAL_VALUE.get(old.tier, 3)
                self.economy.change(gid, uid, gain, "满级转化")
                if stars.weekly(self.db, gid, uid, self.now().date(), "满星"):
                    changes["shard"] = "满星再遇 · 万能星辉碎片 +1"
            elif self.db.get_player(gid, uid, today)["auto_star"]:
                outcome, from_level = "enhance", old.level
                final, unlocked = eng.enhance(old)
            else:
                outcome = "star"
                amount = self.db.starlight(gid, uid).get(old.variant, 0)
                self.db.set_starlight(gid, uid, old.variant, amount + 1)
            final = stars.inherit_draw(self.db, target, final, drawn, changes)
            if final is not old:
                if target["status"] in ("research", "build"):
                    news = self.domain_news(gid, self.settle_domain(gid))
                self.db.update_megumi(draw_id, result=final)
                surplus = stars.redeem_surplus(self.db, self.economy, gid, uid, final, CRYSTAL_VALUE[final.tier])
                if surplus:
                    news.append(f"剩余专属星辉转化为 {surplus} 结晶")
        if log:
            self.db.log_draw(gid, uid, today, final, outcome)
        # 下面这些只用于这次显示，不存
        final.pity_triggered, final.wished = drawn.pity_triggered, drawn.wished
        old_best = self.db.dex_best(gid, uid, drawn.variant)
        final.line = self.dialogue.encounter(final, old_best is None and outcome == "new")
        first = self.db.add_dex(gid, uid, drawn.variant, final.rank)
        return {"id": draw_id, "result": final, "outcome": outcome, "from_level": from_level,
                "unlocked": unlocked, "first": first, "gain": gain, "news": news, "changes": changes,
                "new_lore": self.t.new_lore(drawn.variant, old_best, final.rank)}

    def _draw_one(self, gid: str, uid: str, name: str, batch: DrawBatch, min_tier: str | None = None,
                  free: bool = False) -> dict:
        """抽一次并结算（扣次数、保底、限定保底、强化、图鉴、档案、结晶、成就）。调用前要确认还有次数。
        free=True 是惠惠收集器在十连里多送的一抽：不扣次数，其他照常。"""
        today_d, daily, eng = batch.day, batch.daily, batch.engine
        today = today_d.isoformat()
        p = self.db.get_player(gid, uid, today)
        use_bonus = not free and daily > 0 and p["today_count"] >= daily
        wish = self.t.find(p["wish"]) if p["wish"] else None
        # 限定保底：本次活动第 N 抽触发
        fest = self.t.active_festival(today_d) if eng.enable_festival else None
        fest_key = fest.period_key(today_d) if fest else ""
        fest_pity = p["fest_pity"] if p["fest_key"] == fest_key else 0
        fest_limit = self.settings.integer("festival_pity", 15)
        force_fest = bool(fest) and fest_limit > 0 and fest_pity + 1 >= fest_limit and wish is None
        drawn = eng.draw(p["pity"], today_d, wish=wish, force_festival=force_fest, min_tier=min_tier)
        got = self._acquire(gid, uid, drawn, today, eng)
        new_count = p["today_count"] + (0 if use_bonus or free else 1)
        bonus_left = p["bonus_draws"] - (1 if use_bonus else 0)
        new_pity = eng.next_pity(p["pity"], drawn)
        if fest:
            fest_pity = 0 if drawn.festival == fest.name else fest_pity + 1
        self.db.update_player(
            gid, uid, name=name, pity=new_pity, last_date=today, today_count=new_count,
            bonus_draws=bonus_left, wish="",
            no_ss_streak=0 if drawn.tier_rank >= TIER_RANK["SSR"] else p["no_ss_streak"] + 1,
            total_draws=p["total_draws"] + 1,
            fest_pity=fest_pity if fest else p["fest_pity"], fest_key=fest_key or p["fest_key"],
        )
        self.growth.xp(gid, uid, 1)
        tip = ""
        if not p["total_draws"]:
            tip = "新人提示：发送「惠惠帮助」查看养成、结晶、派遣等玩法"
            if self.domain_on() and "gift" in self.db.technologies(gid):
                if gift := self._give_researcher(gid, uid):
                    tip = f"本群科技赠送 SSR 研究员惠惠 #{gift['id']}，发送「惠惠研究院」查看。"
        achs = self.check_achievements(gid, uid, got["result"], today=today)
        return dict(got, **{
            "achievements": achs, "used_bonus": use_bonus, "bonus_left": bonus_left, "title": p["title"],
            "remaining": max(0, daily - new_count) if daily > 0 else None, "tip": tip,
            "pity_left": guarantee_left(eng.pity_threshold, new_pity),
            "fest_left": guarantee_left(fest_limit, fest_pity) if fest else None,
            "fest_forced": force_fest and drawn.festival is not None,
        })

    @draw_action
    def draw(self, gid: str, uid: str, name: str) -> Reply:
        batch = DrawBatch(self.now().date(), self.daily_limit(gid), self.engine())
        p = self.db.get_player(gid, uid, batch.day.isoformat())
        avail = batch.available(p)
        if avail is not None and avail <= 0:
            return self._out_of_draws(batch.daily, p)
        one = self._draw_one(gid, uid, name, batch)
        task_lines = self.task_progress(gid, uid, "draw", 1, today=batch.day.isoformat())
        result = one["result"]
        tip = one["tip"]
        compact = (bool(self._cfg("compact_a", True)) and result.tier == "R" and not one["first"]
                   and not one["achievements"] and not tip and not task_lines)
        return Reply("draw", {
            "id": one["id"], "result": result, "owner": name, "title": one["title"],
            "remaining": one["remaining"], "bonus_left": one["bonus_left"], "used_bonus": one["used_bonus"],
            "pity_left": one["pity_left"], "first": one["first"], "gain": one["gain"],
            "outcome": one["outcome"], "from_level": one["from_level"], "unlocked": one["unlocked"],
            "achievements": one["achievements"], "compact": compact, "tip": tip,
            "region": self._region_name(result), "new_lore": one["new_lore"], "fest_forced": one["fest_forced"],
            "tasks": task_lines, "news": one["news"] + list(one["changes"].values()),
        })

    @draw_action
    def multi(self, gid: str, uid: str, name: str, n: int, strict: bool) -> Reply:
        """连抽。strict=True 是十连：次数不够 n 就不抽；否则有几次抽几次（最多 n）。"""
        if not 1 <= n <= MAX_MULTI:
            return msg(f"连抽次数应为 1~{MAX_MULTI}。")
        batch = DrawBatch(self.now().date(), self.daily_limit(gid), self.engine())
        p = self.db.get_player(gid, uid, batch.day.isoformat())
        avail = batch.available(p)
        if avail is not None and avail <= 0:
            return self._out_of_draws(batch.daily, p)
        if avail is not None and avail < n:
            if strict:
                cost = self.settings.integer("exchange_cost", 5)
                return msg(f"十连需要 {n} 次冒险，你现在只有 {avail} 次。\n"
                           f"可以先「惠惠兑换 {n - avail}」（{cost} 结晶/次）补足，或者发送「惠惠连抽」把这 {avail} 次抽完。")
            n = avail
        ten_guard = strict and n == 10 and bool(self._cfg("ten_pull_guarantee", True))
        items, achs, lore = [], [], []
        last = None
        for i in range(n):
            need_sr = ten_guard and i == n - 1 and all(x["result"].tier == "R" for x in items)
            one = self._draw_one(gid, uid, name, batch, min_tier="SR" if need_sr else None)
            one["ten_guard"] = need_sr
            items.append(one)
        # 惠惠收集器 LV.4：完整的十连多送几抽，不扣次数
        extra = int(self.domain_bonus(gid, "ten_extra")) if strict and n == 10 else 0
        for _ in range(max(0, extra)):
            one = self._draw_one(gid, uid, name, batch, free=True)
            one.update(ten_guard=False, gift=True)
            items.append(one)
        for one in items:
            achs += one["achievements"]
            if one["new_lore"]:
                same = next((x for x in lore if x["variant"] == one["result"].variant), None)
                if same:
                    same["fields"] += one["new_lore"]
                else:
                    lore.append({"variant": one["result"].variant, "fields": list(one["new_lore"])})
            last = one
        task_lines = self.task_progress(gid, uid, "draw", n, today=batch.day.isoformat())
        counts = {t: sum(1 for x in items if x["result"].tier == t) for t in TIERS}
        best = max(items, key=lambda x: (x["result"].tier_rank, x["outcome"] == "new", x["result"].rank,
                                         x["result"].festival is not None))
        news = [line for item in items for line in item["news"]]
        notes = stars.batch_summary(items)
        if notes:
            news.append(notes)
        return Reply("multi", {
            "owner": name, "title": last["title"], "n": n, "ten": strict, "extra": extra,
            "items": [{
                "id": x["id"], "variant": x["result"].variant, "tier": x["result"].tier, "level": x["result"].level,
                "outcome": x["outcome"], "from_level": x["from_level"],
                "first": x["first"], "gain": x["gain"], "festival": x["result"].festival or "",
                "hidden": x["result"].hidden, "wished": x["result"].wished,
                "pity": x["result"].pity_triggered, "fest_forced": x["fest_forced"], "ten_guard": x["ten_guard"],
                "gift": x.get("gift", False),
            } for x in items],
            "best": {"id": best["id"], "result": best["result"], "region": self._region_name(best["result"])},
            "counts": counts, "gain": sum(x["gain"] for x in items),
            "new_dex": sum(1 for x in items if x["first"]), "lore": lore, "achievements": achs,
            "enhanced": sum(1 for x in items if x["outcome"] == "enhance"),
            "remaining": last["remaining"], "bonus_left": last["bonus_left"],
            "pity_left": last["pity_left"], "fest_left": last["fest_left"],
            "tip": items[0]["tip"], "news": news,
            "tasks": task_lines,
        })

    # ---------- 成就 ----------

    @atomic
    def check_achievements(self, gid: str, uid: str, result: DrawResult | None = None,
                           *, today: str | None = None) -> list[dict]:
        return self.progress.unlock(gid, uid, today or self.today(), result)

    def achievements(self, gid: str, uid: str, name: str) -> Reply:
        have = self.db.achievements(gid, uid)
        p = self.db.get_player(gid, uid, self.today())
        items = [{"name": a.name, "desc": a.desc, "reward": a.reward, "done": a.key in have}
                 for a in self.all_achs]
        return Reply("achievements", {"owner": name, "title": p["title"], "items": items})

    @atomic
    def set_title(self, gid: str, uid: str, title: str) -> Reply:
        title = title.strip()
        title = OLD_TITLES.get(title, title)
        if title in ("", "无", "取消"):
            self.db.update_player(gid, uid, title="")
            return msg("已取下称号。")
        if title in TITLES.values() or title == BOND_TITLE:
            xp = self.db.get_player(gid, uid, self.today())["experience"]
            if title not in self.growth.titles(gid, uid, xp):
                return msg("还未解锁该称号，发送「惠惠主页」查看已获称号。")
            self.db.update_player(gid, uid, title=title)
            return msg(f"已佩戴称号【{title}】。")
        a = self.progress.ach_by_name.get(title)
        if a is None:
            return msg("没有这个称号。发送「惠惠成就」查看已解锁的称号。")
        if a.key not in self.db.achievements(gid, uid):
            return msg(f"你还没有解锁「{title}」：{a.desc}。")
        self.db.update_player(gid, uid, title=title)
        return msg(f"已佩戴称号【{title}】。")

    # ---------- 每日任务 ----------

    @atomic
    def task_progress(self, gid: str, uid: str, kind: str, n: int = 1, *, today: str | None = None) -> list[str]:
        """记录任务进度；刚完成的任务自动发奖励，返回要显示的提示。"""
        if not bool(self._cfg("daily_tasks", True)) or n <= 0:
            return []
        lines = self.progress.advance(gid, uid, today or self.today(), kind, n,
                                      self.settings.integer("task_reward", 3), self.settings.integer("task_bonus", 5))
        if lines:
            self.growth.xp(gid, uid, 5)
        return lines

    def tasks(self, gid: str, uid: str, name: str) -> Reply:
        if not bool(self._cfg("daily_tasks", True)):
            return msg("每日任务没有开启。")
        p = self.db.get_player(gid, uid, self.today())
        done = set(filter(None, p["task_done"].split(",")))
        reward = self.settings.integer("task_reward", 3)
        bonus = self.settings.integer("task_bonus", 5)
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

    def player_report(self, gid: str, uid: str) -> Reply:
        if not self.db.has_player(gid, uid):
            return msg("本群没有这位玩家的记录。")
        profile = self.profile(gid, uid)
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        balance = self.db.ledger_page(gid, uid, today, 1)
        rows = self.db.list_user(gid, uid, limit=0)
        now_ts = int(self.now().timestamp())
        work = [f"#{r['id']} {r['result'].variant} · {self._activity_label(r, now_ts)}"
                for r in rows if r["status"] != "idle"]
        profile.data["kicker"] = "本群玩家记录"
        profile.data["sections"].extend([
            ("今日记录", [
                f"结晶收入 +{balance['income']} · 支出 {balance['spent']} · 许愿 {p['wish'] or '无'}",
                f"冒险 {p['today_count']} 次 · 兑换 {p['exchange_count']} 次 · 主动对决 {p['duel_count']} 次",
                f"共建 {'已完成' if p['cobuild_date'] == today else '未完成'} · 共研 "
                f"{'已完成' if p['research_date'] == today else '未完成'} · 成就 {len(self.db.achievements(gid, uid))} 项",
            ]),
            (f"在外伙伴 {len(work)} 只", work[:10] + (["仅显示前 10 只"] if len(work) > 10 else []) or ["全部空闲"]),
        ])
        profile.data["foot"] = "惠惠管理 流水 @某人 · 查看本群结晶变动"
        return profile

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

    @atomic
    def set_flag(self, gid: str, uid: str, draw_id: int, action: str) -> Reply:
        row = self.db.get_megumi(gid, draw_id)
        if not row or row["user_id"] != uid:
            return msg(f"你在本群没有编号 #{draw_id} 的惠惠。")
        field, value = inventory.FLAGS[action]
        self.db.update_megumi(draw_id, **{field: value})
        return msg(f"已{action} #{draw_id} {row['result'].variant}。")

    def _status_label(self, row: dict, now_ts: int) -> str:
        return " · ".join(filter(None, (inventory.marks(row), self._activity_label(row, now_ts))))

    def _activity_label(self, row: dict, now_ts: int) -> str:
        if row["status"] == "research":
            return "惠惠研究院 · 研发中"
        if row["status"] == "build":
            return "惠惠领域 · 建造中"
        if row["status"] != "dispatch":
            return ""
        left = row["dispatch_end"] - now_ts
        region = self.t.region(row.get("dispatch_region") or "")
        where = f"{region.name} · " if region else ""
        return f"{where}已归来" if left <= 0 else f"{where}冒险中 · 剩 {fmt_left(left)}"

    def collection(self, gid: str, uid: str, name: str, query: str = "") -> Reply:
        rows = self.db.list_user(gid, uid, limit=0)
        now = self.now()
        try:
            page = inventory.select(rows, query, int(now.timestamp()), self.base_power, self._activity_label)
        except ValueError as exc:
            return msg(str(exc))
        p = self.db.get_player(gid, uid, now.date().isoformat())
        return Reply("collection", {"owner": name, "title": p["title"], "total": len(rows),
                                    "counts": self.db.count_by_tier(gid, uid), **page})

    def dex(self, gid: str, uid: str, name: str) -> Reply:
        owned = self.db.dex(gid, uid)
        regular = [{"name": v.name, "short": short_name(v.name), "owned": v.name in owned, "tier": v.tier}
                   for v in self.t.variants]
        festivals = [{"name": f.name, "items": [{"name": v.name, "owned": v.name in owned, "tier": v.tier}
                                                 for v in f.variants]} for f in self.t.festivals]
        hidden = [{"name": v.name if v.name in owned else "？？？", "owned": v.name in owned}
                  for v in self.t.hidden]
        if self.t.tavern or self.t.rewards:  # 酒馆专属和领域赠送的放在节日限定后面
            festivals.append({"name": "惠惠领域", "items": [{"name": v.name, "owned": v.name in owned, "tier": v.tier}
                                                         for v in self.t.tavern + self.t.rewards]})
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

    def profile(self, gid: str, uid: str, name: str = "") -> Reply:
        p = self.db.get_player(gid, uid, self.today())
        owned = self.db.list_user(gid, uid, limit=0)
        best = max(owned, key=lambda x: self.base_power(x["result"]), default=None)
        partner = (f"#{best['id']} {best['result'].variant} {best['result'].level} · "
                   f"战力 {self.base_power(best['result'])}") if best else "暂无"
        dex = self.db.dex(gid, uid)
        regular = sum(v.name in dex for v in self.t.variants)
        counts = self.db.count_by_tier(gid, uid)
        daily = self.daily_limit(gid)
        left = f"{max(0, daily - p['today_count'])}/{daily}" if daily > 0 else "不限"
        pity = guarantee_left(self.settings.integer("pity_threshold", 80), p["pity"])
        points = next((r["points"] for r in self.db.domain_contrib(gid) if r["user_id"] == uid), 0)
        titles = self.growth.titles(gid, uid, p["experience"])
        title = f"【{p['title']}】" if p["title"] else ""
        owner = name or self.db.player_name(gid, uid)
        caption, pct = progress(p["experience"])
        return Reply("profile", {
            "portrait_name": best["result"].variant if best else "",
            "kicker": "惠惠大陆 · 冒险者主页", "name": f"{title}{owner}", "top": "UR",
            "caption": caption, "pct": pct, "news": [],
            "sections": [
                ("伙伴", [f"累计冒险 {p['total_draws']} 次 · 持有 {len(owned)} 只 · 常驻图鉴 {regular}/{len(self.t.variants)}",
                        "   /   ".join(f"{t} {counts.get(t, 0)}" for t in reversed(TIERS)),
                        f"最强伙伴 {partner}"]),
                ("冒险记录", [f"派遣成功 {p['dispatch_success']}/{p['dispatch_done']} · 对决获胜 {p['duel_wins']} 次",
                          f"领域贡献 {int(points)} · 结晶 {p['crystals']}",
                          f"花束 {p['flowers']} · 研习笔记 {p['notes']}",
                          f"今日剩余 {left} · 额外 {p['bonus_draws']} 次 · 保底 " + (f"还差 {pity} 抽" if pity else "关闭")]),
                ("成长称号", ["、".join(titles) or "达到 LV.5 解锁首个等级称号"]),
            ],
            "foot": "惠惠称号 名称 · 我的惠惠 羁绊 · 惠惠帮助 养成",
        })

    @atomic
    def interact(self, gid, uid, draw_id, present=False) -> Reply:
        row = self.db.get_megumi(gid, draw_id)
        if not row or row["user_id"] != uid:
            return msg("请指定自己在本群的惠惠。")
        return msg(self.growth.interact(gid, uid, row, present))

    def _growth_lines(self, row):
        skill = self.growth.skill(row["result"], self.dcfg("builder_bonus", 50), self.rcfg("researcher_bonus", 50))
        rate = self.growth.expedition(row).bonus
        bonus = f" · 派遣成功率 +{rate * 100:g}%" if rate else ""
        lines = [relation(row["bond"]) + bonus] + ([skill] if skill else [])
        lines.append(f"星迹 {stars.stars(row['result'].rank)} · 惠惠资质 #{row['id']}")
        if row["training"]:
            lines.append(f"学院专长 · {academy.specialty(row)}")
        return lines

    def voice_book(self, gid, uid, draw_id):
        row = self.db.get_megumi(gid, draw_id)
        if not row or row["user_id"] != uid:
            return msg("请指定自己在本群的伙伴。用法：惠惠台词 #编号")
        return Reply("voices", self.dialogue.archive(row), allow_quote=False)

    def detail(self, gid: str, draw_id: int) -> Reply:
        row = self.db.get_megumi(gid, draw_id)
        if row is None:
            return msg(f"本群没有编号 #{draw_id} 的惠惠。")
        now_ts = int(self.now().timestamp())
        return Reply("detail", {
            "id": draw_id, "result": self.dialogue.display(row, self.now().date()),
            "owner": self.db.player_name(gid, row["user_id"]),
            "status": self._status_label(row, now_ts), "region": self._region_name(row["result"]),
            "growth": self._growth_lines(row), "bonded": row["bond"] == 100,
            "lore": self.t.lore_view(row["result"].variant, row["result"].rank) + friendship(row),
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
        owned = self.db.owned_variant(gid, uid, v.name)
        if owned:
            items.extend(friendship(max(owned, key=lambda row: row["bond"])))
        if not items:
            return msg(f"{v.name}的档案还在整理中。")
        region = self.t.region(v.region)
        return Reply("archive", {"variant": v.name, "tier": v.tier, "best": LEVELS_BY_RANK[best], "items": items,
                                 "region": region.name if region else ""})

    def bag(self, gid: str, uid: str, name: str) -> Reply:
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        daily = self.daily_limit(gid)
        ex_max = self.exchange_limit(gid)
        pity = self.settings.integer("pity_threshold", 80)
        dispatching = self.db.list_user(gid, uid, limit=0, status="dispatch")
        return Reply("bag", {
            "starlight": stars.progress_line(p),
            "owner": name, "title": p["title"], "crystals": p["crystals"],
            "remaining": max(0, daily - p["today_count"]) if daily > 0 else None,
            "bonus": p["bonus_draws"], "wish": p["wish"],
            "exchange": f"{p['exchange_count']}/{ex_max}" if ex_max > 0 else f"{p['exchange_count']}/不限",
            "exchange_cost": self.settings.integer("exchange_cost", 5),
            "duel": f"{p['duel_count']}/{self.settings.integer('duel_daily', 3)}",
            "dispatch": f"{len(dispatching)}/{self.settings.integer('dispatch_max', 2)}",
            "pity_left": guarantee_left(pity, p["pity"]),
            "explore": f"{len(self.t.unlocked_regions(p['dispatch_success']))}/{len(self.t.regions)}",
            "cobuild": self._cobuild_hint(gid, uid, p["cobuild_date"] == today),
            "building": len(self.db.list_user(gid, uid, limit=0, status="build")),
            "tavern": (f"今天还能免费刷新 {max(0, self.tavern_free(gid) - p['tavern_free'])} 次（发送「惠惠酒馆」）"
                       if self.tavern_slots(gid) > 0 else ""),
        })

    # ---------- 结晶玩法 ----------

    def ledger(self, gid: str, uid: str, name: str, page: int = 1) -> Reply:
        if not 1 <= page <= 10**9:
            return msg("请输入有效的流水页码。")
        data = self.db.ledger_page(gid, uid, self.today(), page)
        owner = name or self.db.player_name(gid, uid)
        lines = [f"{owner} 的结晶流水 · 第 {page} 页",
                 f"今日收入 {data['income']} · 支出 {data['spent']} · 余额 {data['balance']}"]
        for item in data["entries"]:
            stamp = item["created_at"][5:16].replace("T", " ")
            lines.append(f"{stamp} {item['reason']} {item['delta']:+d} "
                         f"({item['before_balance']} → {item['after_balance']})")
        if not data["entries"]:
            lines.append("本页暂无记录，流水从 v2.4.0 起记录。")
        if data["more"]:
            lines.append(f"下一页：惠惠流水 {page + 1}" if name else f"下一页：惠惠管理 流水 {page + 1} @某人")
        return msg("\n".join(lines))

    @atomic
    def decompose(self, gid: str, uid: str, draw_id: int, confirmed: bool) -> Reply:
        row, err = self._own_idle(gid, uid, draw_id, "分解", require_unlocked=True)
        if err:
            return err
        r: DrawResult = row["result"]
        if self._is_reward(r.variant):
            return msg(f"{r.variant}是惠惠领域送给大家的伙伴，不能分解。")
        lock = self.settings.number("gift_lock_days", 7) * 86400
        left = int(row.get("gifted_at", 0) + lock - self.now().timestamp())
        if row.get("gifted_at") and left > 0:
            return msg(f"#{draw_id} 是别人送你的惠惠，收到后要过 {self.settings.number('gift_lock_days', 7):g} 天才能分解"
                       f"（还剩 {fmt_left(left)}）。")
        value = CRYSTAL_VALUE.get(r.tier, 3) * (r.rank + 1)
        if not confirmed and (r.tier_rank >= TIER_RANK["SSR"] or r.rank >= LEVEL_RANK["SS"]
                              or self.db.candidates(draw_id)):
            return msg(f"#{draw_id} 是 {r.tier} {r.variant}（强化 {r.level}），分解后卡片及候选无法恢复，只能得到 {value} 个结晶。\n"
                       f"确定要分解请发送「惠惠分解 #{draw_id} 确认」。")
        self.db.delete_megumi(draw_id)
        self.economy.change(gid, uid, value, f"分解 #{draw_id}")
        p = self.db.get_player(gid, uid, self.today())
        return msg(f"#{draw_id} {r.variant}（{r.tier} · 强化 {r.level}）化作了 {value} 个惠惠结晶。当前结晶：{p['crystals']}")

    @atomic
    def exchange(self, gid: str, uid: str, n: int) -> Reply:
        if not 1 <= n <= MAX_EXCHANGE:
            return msg(f"兑换次数应为 1~{MAX_EXCHANGE}。")
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        cost = self.settings.integer("exchange_cost", 5)
        ex_max = self.exchange_limit(gid)
        if ex_max > 0 and p["exchange_count"] + n > ex_max:
            left = max(0, ex_max - p["exchange_count"])
            extra = int(self.domain_bonus(gid, "exchange_daily"))
            note = f"（含惠惠收集器 +{extra}）" if extra else ""
            return msg(f"每天最多兑换 {ex_max} 次{note}，今天还能兑换 {left} 次。")
        if p["crystals"] < cost * n:
            return msg(f"兑换 {n} 次需要 {cost * n} 个结晶，你只有 {p['crystals']} 个。")
        self.economy.change(gid, uid, -cost * n, f"兑换 {n} 次")
        self.db.update_player(
            gid, uid, bonus_draws=p["bonus_draws"] + n,
            exchange_count=p["exchange_count"] + n, exchange_date=today,
        )
        return msg(f"消耗 {cost * n} 个结晶，获得 {n} 次额外冒险（今日次数用完后自动使用）。\n"
                   f"剩余结晶：{p['crystals'] - cost * n} · 额外次数：{p['bonus_draws'] + n}")

    @atomic
    def reroll(self, gid, uid, draw_id, kind="重铸"):
        if kind not in ("重铸", *stars.TRAITS):
            return msg("请选择重铸、性格重塑或潜能开发。")
        row, err = self._own_idle(gid, uid, draw_id, kind, require_unlocked=True)
        if err:
            return err
        result = stars.reroll(self.db, self.engine(), self.economy, gid, uid, row, kind)
        if isinstance(result, str):
            return msg(result)
        headline, entry = result
        reply = self.detail(gid, draw_id)
        reply.data.update(headline=headline, growth=[stars.compare(row["result"], entry),
            f"惠惠继承 #{draw_id} {entry['id']} · 惠惠保留 #{draw_id} {entry['id']}（放弃候选）"])
        return reply

    @atomic
    def star_action(self, gid, uid, action, draw_id=None, option=None):
        p = self.db.get_player(gid, uid, self.today())
        if action == "星辉":
            return Reply("profile", stars.overview(self.db, gid, uid, p))
        if action == "自动升星" and option in ("开启", "关闭"):
            self.db.update_player(gid, uid, auto_star=int(option == "开启"))
            return msg(f"自动升星已{option}。从下次重复相遇生效，库存星辉由你手动使用。")
        if action == "资质列表":
            result = stars.pending_list(self.db, gid, uid, option or 1)
            return msg(result) if isinstance(result, str) else Reply("profile", result)
        if action in ("星迹", "资质"):
            row = self.db.get_megumi(gid, draw_id)
            if not row or row["user_id"] != uid:
                return msg("请指定自己在本群的伙伴。")
            data = stars.info(self.db, gid, uid, row, p, option or 1)
            return msg(data) if isinstance(data, str) else Reply("profile", data)
        row, err = self._own_idle(gid, uid, draw_id, action, require_unlocked=action in ("继承", "保留"))
        if err:
            return err
        old = row["result"]
        if action == "升星" and option in (None, "万能"):
            if old.maxed:
                return msg("这位伙伴已经满星。")
            cost = stars.SHARD_COST[old.tier]
            amount = self.db.starlight(gid, uid).get(old.variant, 0)
            if option == "万能":
                if amount:
                    return msg(f"还有 {amount} 枚专属星辉，请先发送「惠惠升星 #{draw_id}」，未消耗碎片。")
                if p["shards"] < cost:
                    return msg(f"需要 {cost} 万能星辉碎片，现有 {p['shards']}。")
                self.db.update_player(gid, uid, shards=p["shards"] - cost)
                spent = f"万能星辉碎片 ×{cost}"
            elif amount:
                self.db.set_starlight(gid, uid, old.variant, amount - 1)
                spent = "专属星辉 ×1"
            else:
                return msg(f"没有专属星辉。「惠惠升星 #{draw_id} 万能」需 {cost} 碎片，现有 {p['shards']}。")
            new, unlocked = self.engine().enhance(old)
            self.db.add_dex(gid, uid, old.variant, new.rank)
            headline = f"{old.level} → {new.level} · 消耗{spent} · " + "、".join(unlocked)
        elif action in ("继承", "保留"):
            saved = self.db.candidates(draw_id)
            if not saved:
                return msg("暂无候选。")
            if option is None and len(saved) > 1:
                return msg(f"有多份候选，请发送「惠惠资质 #{draw_id}」查候选号，再在指令末尾加上候选号。")
            item = next((x for x in saved if x["id"] == option), None) if option else saved[0]
            if not item:
                return msg("未找到这份候选，请重新查看资质。")
            self.db.remove_candidate(draw_id, item["id"])
            if action == "保留":
                return msg(f"已保留 #{draw_id} 原值，放弃候选 {item['id']}。")
            new = stars.adopt(old, item)
            headline = f"已继承候选 {item['id']} · {stars.compare(old, item)}"
        else:
            return msg("发送「惠惠帮助 星迹」查看用法。")
        self.db.update_megumi(draw_id, result=new)
        if action == "升星":
            surplus = stars.redeem_surplus(self.db, self.economy, gid, uid, new, CRYSTAL_VALUE[new.tier])
            if surplus:
                headline += f" · 剩余星辉转化为 {surplus} 结晶"
        reply = self.detail(gid, draw_id)
        reply.data.update(headline=headline, achievements=self.check_achievements(gid, uid, new))
        return reply

    @atomic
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
            if v.name == RESEARCHER:
                return msg(f"{v.name}不在卡池里，研发「惠惠派发」后可在「惠惠研究院」领取。")
            return msg(f"{v.name}不在卡池里，惠惠领域的庄园建成后，参与共建就能领到。")
        if v.tavern:
            return msg(f"{v.name}只在惠惠酒馆出没，不能许愿。发送「惠惠酒馆」看看今天她在不在吧。")
        owned = self.db.owned_variant(gid, uid, v.name)
        if owned and all(x["result"].maxed for x in owned):
            return msg(f"{v.name}已满星，未扣结晶。可以用「惠惠重铸 #{owned[0]['id']}」挑选新资质。")
        off_season = v.festival is not None and v not in self.t.active_festival_variants(self.now().date())
        key, default = WISH_COST.get(v.tier, WISH_COST["SSR"])
        cost = self.settings.integer(key, default)
        if off_season:
            cost = max(cost, self.settings.integer("wish_cost_offseason", 200))
        discount = min(100.0, self.domain_bonus(gid, "wish_discount_pct"))
        if discount:
            cost = max(0, round(cost * (1 - discount / 100)))
        if p["crystals"] < cost:
            extra = "（限定变体在活动期以外许愿更贵）" if off_season else ""
            return msg(f"许愿 {v.tier}【{v.name}】需要 {cost} 个惠惠结晶{extra}，你只有 {p['crystals']} 个。")
        self.economy.change(gid, uid, -cost, f"许愿 {v.name}")
        self.db.update_player(gid, uid, wish=v.name)
        note = "（活动期以外的限定许愿）" if off_season else ""
        if discount:
            note += f"（惠惠许愿池 -{discount:g}%）"
        return msg(f"消耗 {cost} 个惠惠结晶，向惠惠大陆许愿 {v.tier}【{v.name}】{note}。"
                   f"下一次冒险必定遇到她（重复相遇按你的升星设置处理）。")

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

    def _dispatch_locations(self, gid: str, uid: str) -> list[dict]:
        now = int(self.now().timestamp())
        busy = self.db.list_user(gid, uid, limit=0, status="dispatch")
        locations = []
        for row in sorted(busy, key=lambda r: r["dispatch_end"]):
            region = self.t.region(row["dispatch_region"] or "north_gate")
            left = row["dispatch_end"] - now
            state = f"剩 {fmt_left(left)}" if left > 0 else "待收获"
            text = f"#{row['id']} {row['result'].variant} · {region.name if region else '未知区域'} · {state}"
            locations.append({"key": region.key if region else "", "ready": left <= 0, "text": text})
        return locations

    def dispatch_status(self, gid: str, uid: str) -> Reply:
        locations = self._dispatch_locations(gid, uid)
        if not locations:
            return msg("没有正在冒险的惠惠。发送「惠惠派遣推荐」看看去哪儿。")
        lines = [f"派遣状态 · {len(locations)}/{self.settings.integer('dispatch_max', 2)}"]
        lines.extend(item["text"] for item in locations)
        return msg("\n".join(lines + ["惠惠收获 / 惠惠一键收获 再派遣"]))

    @atomic
    def plan_dispatch(self, gid: str, uid: str, send: bool = False) -> Reply:
        slots = self.settings.integer("dispatch_max", 2) - len(self.db.list_user(gid, uid, limit=0, status="dispatch"))
        if slots <= 0:
            return msg("派遣名额已满。发送「惠惠派遣状态」查看归来时间。")
        p = self.db.get_player(gid, uid, self.today())
        bonus = self.domain_bonus(gid, "dispatch_rate_pct") / 100
        routes = recommend(
            self.db.list_user(gid, uid, limit=0, status="idle"),
            self.t.unlocked_regions(p["dispatch_success"]), slots,
            lambda card, area, extra=0: self.dispatch_rate(card, area, bonus + extra),
            1 + self.domain_bonus(gid, "dispatch_crystal_pct") / 100,
            self.event_region(gid), self.settings.number("harvest_day_mult", 2),
            skills=self.growth.expedition,
        )
        if not routes:
            return msg("没有可派遣的空闲惠惠或已开放区域。")
        if send:
            lines = [self.dispatch(gid, uid, r.draw_id, r.region.key, brief=True).data["text"] for r in routes]
            return msg("\n".join(["自动派遣", *lines, "发送「惠惠派遣状态」查看进度。"]))
        lines = [f"#{r.draw_id} {r.variant} → {r.region.name} · 成功率 {int(r.chance * 100)}%"
                 f" · 预计 {r.expected:.1f} 结晶" for r in routes]
        return msg("\n".join(["派遣推荐 · 按预计结晶排序", *lines, "发送「惠惠自动派遣」出发。"]))

    @atomic
    def dispatch(self, gid: str, uid: str, draw_id: int, region_text: str = "", *, brief: bool = False) -> Reply:
        row, err = self._own_idle(gid, uid, draw_id, "再次派遣")
        if err:
            return err
        p = self.db.get_player(gid, uid, self.today())
        unlocked = self.t.unlocked_regions(p["dispatch_success"])
        if not unlocked:
            return msg("当前没有可派遣区域，请联系管理员检查区域配置。")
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
        limit = self.settings.integer("dispatch_max", 2)
        busy = self.db.list_user(gid, uid, limit=0, status="dispatch")
        if len(busy) >= limit:
            return msg(f"最多同时派遣 {limit} 只惠惠，先发送「惠惠收获」领取已归来的吧。")
        skill = self.growth.expedition(row)
        hours = max(0.1, self.settings.number("dispatch_hours", 4)) * skill.duration
        now = self.now()
        end = int(now.timestamp() + hours * 3600)
        ev = self.event_region(gid)
        is_event = ev is not None and ev.key == region.key
        self.db.update_megumi(draw_id, status="dispatch", dispatch_end=end, dispatch_region=region.key,
                              dispatch_event=int(is_event))
        back = datetime.fromtimestamp(end, now.tzinfo).strftime("%H:%M")
        train = self.domain_bonus(gid, "dispatch_rate_pct")
        rate = skill.chance(self.dispatch_rate(r, region, train / 100 + skill.bonus))
        if brief:
            text = (f"#{draw_id} {r.variant} → {region.name} · 成功率 {int(rate * 100)}%"
                    f" · {back} 归来" + (" · 丰收日" if is_event else ""))
        else:
            home = self.t.region_of(r.variant) == region
            text = (f"#{draw_id} {r.variant} 出发前往【{region.name}】！预计 {back} 归来"
                    f"（{fmt_left(end - int(now.timestamp()))}）。\n"
                    f"这里看重{region.focus}，成功率约 {int(rate * 100)}%"
                    + ("（回到故乡 +10%）" if home else "")
                    + (f"（惠惠训练场 +{train:g}%）" if train else "")
                    + f"，奖励 ×{region.mult:g}。归来后发送「惠惠收获」领取。")
            if is_event:
                text += f"\n🌾 今天是【{region.name}】的丰收日，这次冒险成功的结晶 ×{self.settings.number('harvest_day_mult', 2):g}！"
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

    @atomic
    def harvest(self, gid: str, uid: str, redispatch: bool = False) -> Reply:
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
        events, finds, news = [], [], []
        pole_rate = self.settings.number("pole_hidden_rate", 1) / 100
        find_rate = self.settings.number("dispatch_find_rate", 10) / 100
        rate_bonus = self.domain_bonus(gid, "dispatch_rate_pct") / 100
        crystal_bonus = 1 + self.domain_bonus(gid, "dispatch_crystal_pct") / 100
        for row in ready:
            r: DrawResult = row["result"]
            region = self.t.region(row.get("dispatch_region") or "north_gate")
            skill = self.growth.expedition(row)
            chance = self.dispatch_rate(r, region, rate_bonus + skill.bonus)
            success = self.rng.random() < chance
            rescued = not success and skill.retry > 0 and self.rng.random() < skill.retry
            if rescued:
                success = self.rng.random() < chance
            mult = (region.mult if region else 1.0) * crystal_bonus * skill.crystals
            harvest = success and bool(row.get("dispatch_event"))
            if harvest:
                mult *= self.settings.number("harvest_day_mult", 2)
            gain = reward(r, self.rng.randint(3, 8), mult) if success else 1
            extra = 1 if success and self.rng.random() < 0.15 else 0
            crystals += gain
            draws += extra
            successes += int(success)
            bond = self.growth.bond(gid, row, 1)
            events.append({"id": row["id"], "variant": r.variant, "success": success,
                           "bond": bond, "rescue": rescued, "bond_up": bond > row["bond"],
                           "region": region.name if region else "",
                           "line": self._event_line(r, success, region), "gain": gain, "extra": extra,
                           "harvest": harvest})
            self.db.update_megumi(row["id"], status="idle", dispatch_end=0, dispatch_region="", dispatch_event=0)
            # 冒险成功时有机会带回一只惠惠；极点还有很小概率带回隐藏款
            found, kind = None, ""
            if success and region and region.key == "pole" and self.t.hidden and self.rng.random() < pole_rate:
                found, kind = self.rng.choice(self.t.hidden), "hidden"
            elif success and self.rng.random() < find_rate:
                found, kind = self._find_variant(region, gid), "find"
            if found is not None:
                eng = self.engine()
                got = self._acquire(gid, uid, eng.build(found), today, eng, log=False)
                news.extend(got["news"] + list(got["changes"].values()))
                finds.append({"id": got["id"], "variant": got["result"].variant, "tier": got["result"].tier,
                              "outcome": got["outcome"], "level": got["result"].level, "gain": got["gain"],
                              "first": got["first"], "kind": kind, "by": r.variant, "by_id": row["id"],
                              "region": region.name if region else ""})
        # _acquire 已经把满级转化的结晶入账。这里只追加派遣奖励，避免用旧余额覆盖转化所得。
        self.economy.change(gid, uid, crystals, "派遣收获")
        self.growth.xp(gid, uid, len(ready) * 3)
        self.db.update_player(
            gid, uid, bonus_draws=p["bonus_draws"] + draws,
            dispatch_done=p["dispatch_done"] + len(ready),
            dispatch_success=p["dispatch_success"] + successes,
        )
        after = self.t.unlocked_regions(p["dispatch_success"] + successes)
        unlocked = [x.name for x in after if x.key not in before]
        achs = self.check_achievements(gid, uid)
        workshop = self.domain_bonus(gid, "dispatch_crystal_pct")
        total = crystals + sum(f["gain"] for f in finds)
        sent = []
        if redispatch:
            for row in ready:
                area = row["dispatch_region"] or "north_gate"
                sent.append(self.dispatch(gid, uid, row["id"], area, brief=True).data["text"])
        return Reply("harvest", {"events": events, "news": news, "crystals": total, "draws": draws, "redispatch": sent,
                                 "still_out": len(busy) - len(ready), "achievements": achs,
                                 "unlocked": unlocked, "finds": finds,
                                 "domain_note": f"惠惠工坊加成：成功的冒险结晶 +{workshop:g}%" if workshop else ""})

    def _find_variant(self, region: Region | None, gid: str = "") -> Variant | None:
        """派遣带回的惠惠：稀有度按抽卡的权重，这个稀有度里有以这里为故乡的惠惠就从她们里面挑。"""
        weights = {"R": self.settings.number("rate_r", 83.5), "SR": self.settings.number("rate_sr", 15),
                   "SSR": self.settings.number("rate_ssr", 1.5)}
        if gid and self.domain_on():
            weights = dispatch_weights(weights, self.db.technologies(gid))
        tiers = [t for t, w in weights.items() if w > 0 and any(v.tier == t for v in self.t.variants)]
        if not tiers:
            return None
        tier = self.rng.choices(tiers, weights=[weights[t] for t in tiers])[0]
        pool = [v for v in self.t.variants if v.tier == tier]
        home = [v for v in pool if region is not None and v.region == region.name]
        return self.rng.choice(home or pool)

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
        locations = self._dispatch_locations(gid, uid)
        ev = self.event_region(gid)
        for r in regions:
            here = [item for item in locations if item["key"] == r["key"]]
            r["visitors"] = len(here)
            r["ready"] = sum(item["ready"] for item in here)
            r["event"] = bool(ev and r["key"] == ev.key)
        locked = [r for r in regions if not r["open"]]
        nxt = min(locked, key=lambda r: r["unlock"]) if locked else None
        return Reply("map", {
            "dispatches": [item["text"] for item in locations],
            "owner": name, "success": succ, "regions": regions,
            "open_count": len(regions) - len(locked), "total": len(regions),
            "next": {"name": nxt["name"], "need": nxt["unlock"] - succ} if nxt else None,
            "event": ev.name if ev else "",
        })

    @atomic
    def boss(self, gid, uid, name, team=None) -> Reply:
        result = self.world.run(gid, uid, name, team)
        return msg(result) if isinstance(result, str) else Reply("boss", result, allow_quote=False)

    # ---------- 对决 ----------

    base_power = staticmethod(battles.base_power)

    def _strongest(self, gid: str, uid: str) -> dict | None:
        rows = self.db.list_user(gid, uid, limit=0, status="idle")
        return max(rows, key=lambda x: (self.base_power(x["result"]), -x["id"]), default=None)

    @atomic
    def duel(self, gid: str, uid: str, name: str, target: str, my_id: int | None = None) -> Reply:
        if target == uid:
            return msg("不能和自己对决。")
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        limit = self.settings.integer("duel_daily", 3)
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
        sides, winner, bully = battles.resolve(a, b, self.rng, self.settings.number("duel_weak_ratio", 0.7))
        win = 0 if bully else max(0, self.settings.integer("duel_reward", 3))
        defender = self.db.get_player(gid, target, today)
        paid = defender["defense_paid"] if defender["defense_day"] == today else 0
        cap = self.settings.integer("duel_defense_daily", 3)
        capped = winner != "attacker" and cap > 0 and paid >= cap and not bully
        if not winner:
            self.economy.change(gid, uid, 1, "对决平手")
            if not capped:
                self.economy.change(gid, target, 1, "对决平手")
        elif not bully:
            victor, record = (uid, p) if winner == "attacker" else (target, defender)
            if capped:
                win = 0
            if win:
                self.economy.change(gid, victor, win, "对决获胜")
            self.db.update_player(gid, victor, duel_wins=record["duel_wins"] + 1)
        if not capped and (not winner or (winner == "defender" and win)):
            self.db.update_player(gid, target, defense_day=today, defense_paid=paid + 1)
        self.db.update_player(gid, uid, name=name, duel_count=p["duel_count"] + 1, duel_date=today)
        self.db.log_duel(gid, uid, target, today)
        achs = []
        if winner == "attacker":
            achs = self.check_achievements(gid, uid)
        elif winner == "defender":
            self.check_achievements(gid, target)
        # 碾压弱小的对决不计入每日任务（和不给结晶、不计胜场一致）
        task_lines = [] if bully else self.task_progress(gid, uid, "duel", 1)
        return Reply("duel", {
            "tasks": task_lines,
            "attacker": dict(self._brief(mine), owner=name, **sides[0]),
            "defender": dict(self._brief(theirs), owner=target_name, **sides[1]),
            "winner": winner, "reward": win,
            "bully": bully, "defense_capped": capped, "achievements": achs,
        }, mention=[target])

    # ---------- 赠送 ----------

    @atomic
    def gift(self, gid: str, uid: str, draw_id: int, target: str) -> Reply:
        if target == uid:
            return msg("不能送给自己。")
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        limit = self.settings.integer("gift_daily", 3)
        if limit > 0 and p["gift_count"] >= limit:
            return msg(f"每天最多赠送 {limit} 次，明天再送吧。")
        row, err = self._own_idle(gid, uid, draw_id, "赠送", require_unlocked=True)
        if err:
            return err
        r: DrawResult = row["result"]
        if self._is_reward(r.variant):
            return msg(f"{r.variant}是惠惠领域送给每个人的伙伴，不能转送。")
        self.db.update_megumi(draw_id, user_id=target, favorite=False, gifted_at=int(self.now().timestamp()),
                              bond=0, interact_day="", present_day="")
        self.db.update_player(gid, uid, gift_count=p["gift_count"] + 1, gift_date=today)
        self.db.add_dex(gid, target, r.variant, r.rank)
        self.db.update_player(gid, target)  # 确保对方有记录
        self.check_achievements(gid, target)
        reply = msg(f"你把 #{draw_id} {r.variant}（{r.tier} · 强化 {r.level}）送给了 {self.db.player_name(gid, target)}。"
                    f"收到的惠惠 {self.settings.number('gift_lock_days', 7):g} 天内不能分解。")
        if self.db.candidates(draw_id):
            reply.data["text"] += " 候选资质已随卡移交，专属星辉仍在原主人的背包。"
        reply.mention = [target]
        return reply

    # ---------- 惠惠领域（惠惠共建） ----------

    def dcfg(self, key: str, default):
        """读 WebUI「惠惠共建」分组里的配置，类型跟默认值一致。"""
        return self.settings.group("domain", key, default)

    def gcfg(self, key: str, default):
        return self.settings.group("growth", key, default)

    def rcfg(self, key: str, default):
        return self.settings.group("research", key, default)

    def tcfg(self, key: str, default):
        """读 WebUI「惠惠酒馆」分组里的配置，类型跟默认值一致。"""
        return self.settings.group("tavern", key, default)

    def domain_on(self) -> bool:
        return bool(self.dcfg("enable", True))

    def domain_bonus(self, gid: str, effect: str) -> float:
        if not self.domain_on() or not self.t.builds:
            return 0
        done = self.db.domain_done(gid)
        if not done:
            return 0
        return bonuses(self.rules.builds(), done).get(effect, 0)

    def exchange_limit(self, gid: str) -> int:
        """每日兑换上限（含惠惠收集器的加成）；0 表示不限。"""
        ex_max = self.settings.integer("exchange_daily_max", 5)
        return ex_max + int(self.domain_bonus(gid, "exchange_daily")) if ex_max > 0 else ex_max

    def daily_limit(self, gid: str) -> int:
        """每日次数（含惠惠神社的加成）；0 表示不限。"""
        daily = self.settings.integer("daily_limit", 10)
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
        if self.db.dex_best(gid, uid, variant.name) is not None:
            return None
        eng = self.engine()
        return self._acquire(gid, uid, eng.build(variant), self.today(), eng, log=False)

    def quote(self, gid: str) -> Reply | None:
        """语录只附在本插件的玩家回复里，不影响抽卡和派遣的随机序列。"""
        if not self.domain_on() or not self.rcfg("quotes", True):
            return None
        now = self.mono()
        if gid in self._quote_last and now - self._quote_last[gid] < self.rcfg("quote_cooldown", 120):
            return None
        rate = QUOTE_RATES[level(self.db.technologies(gid), "quote")]
        if not rate or self.quote_rng.random() >= rate / 100:
            return None
        pool = [v for v in self.t.variants if v.lines]
        if not pool:
            return None
        v = self.quote_rng.choice(pool)
        self._quote_last[gid] = now
        voice = self.t.voices.get(v.name, {})
        pool = [voice[k] for k in ("idle", "chat") if voice.get(k)] or v.lines
        return Reply("quote", {"variant": v.name, "line": self.quote_rng.choice(pool), "top": v.tier}, at=False)

    def _give_researcher(self, gid, uid):
        variant = self.t.find(RESEARCHER)
        if not variant or not variant.reward:
            raise ValueError("缺少研究员惠惠的奖励模板")
        return self._give_reward(gid, uid, variant)

    @atomic
    def research(self, gid: str, uid: str, name: str, action: str, arg: str = "") -> Reply:
        if action != "撤研" and not self.domain_on():
            return msg("惠惠共建没有开启。")
        if not self.db.domain_get(gid):
            return msg("请先发送「惠惠共建」建成主基地 LV.1，再发送「惠惠研究院 建造」。")
        finished = self.settle_domain(gid)
        news = self.domain_news(gid, finished)
        state = self.db.domain_get(gid)
        if action == "共研" and not arg and any("research" in item for item in finished):
            return msg("\n".join(news + ["本次未消耗共研次数。发送「惠惠研究院」查看科技。"]))
        if action == "撤研":
            text = self.lab.worker(gid, uid, action, arg, state)
        elif action in ("建造", "升级"):
            text = self.lab.start_build(gid, state, action)
        elif action == "研究院":
            if "gift" in self.db.technologies(gid) and self._give_researcher(gid, uid):
                self.db.update_player(gid, uid, name=name)
                news.append("你领到了一只 SSR 研究员惠惠！")
            return Reply("research", self.lab.overview(gid, uid, state, self.today(), news))
        elif "lab1" not in self.db.domain_done(gid):
            text = "需要先建成研究院，发送「惠惠研究院」查看条件。"
        elif action == "投票":
            text = self.lab.vote(gid, uid, name, arg, state)
        elif action == "研发":
            text = self.lab.worker(gid, uid, action, arg, state)
        elif action in ("研究", "共研"):
            text = self.lab.contribute(gid, uid, name, action, arg, state, self.now())
        else:
            text = "发送「惠惠研究院」查看科技和指令。"
        return msg("\n".join(news + [text]))

    @atomic
    def town(self, gid, uid, name, action, arg="") -> Reply:
        if not self.domain_on():
            return msg("惠惠共建没有开启。")
        news = self.domain_news(gid, self.settle_domain(gid))
        if action == "自动建造" and not arg:
            result = self._auto_workers(gid, uid)
        else:
            result = self.business.run(gid, uid, name, action, arg)
        if isinstance(result, str):
            return msg("\n".join(news + [result]))
        result["news"] = news + result["news"]
        return Reply("town", result, allow_quote=False)

    def _auto_workers(self, gid, uid):
        slots = int(self.domain_bonus(gid, "builder_slots"))
        if slots <= 0:
            return self._builder_slots_hint()
        if not self._current_build(gid):
            return "常规建筑全部建成，可发送「惠惠维护」。"
        used = len(self.db.list_user(gid, uid, limit=0, status="build"))
        if used >= slots:
            return "建筑工名额已满。"
        idle = self.db.list_user(gid, uid, limit=0, status="idle")
        idle.sort(key=lambda r: (-self.builder_rate(r["result"]), r["id"]))
        chosen = idle[:slots-used]
        if not chosen:
            return "没有空闲伙伴可安排。"
        lines = [self._start_worker(row) for row in chosen]
        return "已安排建筑工，发送「惠惠收工 #编号」可召回。\n" + "\n".join(lines)

    def _start_worker(self, row):
        self.db.update_megumi(row["id"], status="build", build_since=int(self.now().timestamp()), build_points=0)
        r = row["result"]
        return f"#{row['id']} {r.variant} · 每小时 +{self.builder_rate(r):g}"

    def _current_build(self, gid, state=None):
        state = state or self.db.domain_get(gid)
        if state and state["lab_target"]:
            return self.lab.project(state["lab_target"])
        builds = self.rules.builds()
        if state and state["focus_key"]:
            focus = next((b for b in builds if b.key == state["focus_key"]), None)
            if focus:
                return focus
        return self.rules.current(builds, self.db.domain_done(gid))

    def _auto_build(self, gid):
        return AUTO_RATES[level(self.db.technologies(gid), "build")] if self.domain_on() else 0

    def _advance(self, gid: str, delta: float, now_ts: int) -> list[dict]:
        """优先结算已开工的研究院，完工后的余量再交给原有队列。"""
        builds = self.rules.builds()
        done = self.db.domain_done(gid)
        d = self.db.domain_get(gid)
        finished = []
        if d["lab_target"]:
            project = self.lab.project(d["lab_target"])
            points = d["lab_progress"] + delta
            if points < project.cost - 1e-7:
                self.db.set_lab_build(gid, d["lab_target"], points)
                self.db.domain_set(gid, d["progress"], now_ts)
                return []
            delta = max(0, points - project.cost)
            self.db.domain_mark_done(gid, project.key, now_ts)
            self.db.set_lab_build(gid, 0, 0)
            finished.append({"key": project.key, "title": project.title,
                             "effect": project.desc + "，发送「惠惠研究院」查看", "gifts": 0})
        # 提前扩建和原队列分别保存进度。工地完工后只把本次余量传给下一项。
        if d["focus_key"]:
            project = next((b for b in builds if b.key == d["focus_key"]), None)
            points = d["focus_progress"] + delta
            if project and points < project.cost - 1e-7:
                self.db.set_focus(gid, project.key, points)
                self.db.domain_set(gid, d["progress"], now_ts)
                return finished
            self.db.set_focus(gid, "", 0)
            delta = points
            if project:
                delta = max(0, points - project.cost)
                self.db.domain_mark_done(gid, project.key, now_ts)
                done[project.key] = now_ts
                finished.append({"key": project.key, "title": project.title,
                                 "effect": self.rules.effect_text(project), "gifts": 0})
        progress = d["progress"] + (delta if self.rules.current(builds, done) else 0)
        while (cur := self.rules.current(builds, done)) is not None and progress >= cur.cost:
            progress -= cur.cost
            self.db.domain_mark_done(gid, cur.key, now_ts)
            done[cur.key] = now_ts
            item = {"key": cur.key, "title": cur.title, "effect": self.rules.effect_text(cur), "gifts": 0, "gift": ""}
            if "gift" in cur.effects and (v := self.t.find(str(cur.effects["gift"]))):
                item["gift"] = f"{v.tier} {v.name}"
                item["gifts"] = sum(1 for c in self.db.domain_contrib(gid)
                                    if self._give_reward(gid, c["user_id"], v))
            finished.append(item)
        if builds and self.rules.current(builds, done) is None:
            released = self.db.release_builders(gid)
            if finished:
                finished[-1]["released"] = released
        self.db.domain_set(gid, progress, now_ts)
        return finished

    @atomic
    def settle_domain(self, gid: str) -> list[dict]:
        """把上次结算以来建筑工的产出记上。返回这次建成的建筑。"""
        d = self.db.domain_get(gid)
        if d is None:
            return []
        now = self.now()
        now_ts = max(d["last_settle"], int(now.timestamp()))
        if not self.domain_on():
            self.db.domain_set(gid, d["progress"], now_ts)
            return []
        dt = now_ts - d["last_settle"]
        rates: dict[str, float] = {}
        if dt:
            for m in self.db.builders(gid):
                rate = self.builder_rate(m["result"])
                rates[m["user_id"]] = rates.get(m["user_id"], 0) + rate
                self.db.update_megumi(m["id"], build_points=m["build_points"] + rate * dt / 3600)
        if rates:
            for day, seconds in work_periods(d["last_settle"], now):
                for uid, rate in rates.items():
                    self.db.domain_add(gid, day, uid, rate * seconds / 3600)
        auto, research = self.lab.settle(gid, d, now_ts)
        return research + self._advance(gid, auto + sum(rates.values()) * dt / 3600, now_ts)

    def domain_news(self, gid: str, finished: list[dict]) -> list[str]:
        """建成公告。"""
        if not finished:
            return []
        lines = [f["research"] for f in finished if "research" in f]
        finished = [f for f in finished if "research" not in f]
        if not finished:
            return lines
        by_key = {b.key: b for b in self.rules.builds()}
        for f in finished:
            lines.append(f"🎉 惠惠领域【{f['title']}】建成了！全群加成：{f['effect']}")
            b = by_key.get(f["key"])
            if b is not None and b.level == 1 and "tavern_slots" in b.effects:
                lines.append("🍺 惠惠酒馆开门了！每人每天有一批惠惠来投奔，发送「惠惠酒馆」看看今天谁来了。")
            if f["gifts"]:
                lines.append(f"🎁 {f['gifts']} 位参与过共建的群友各获得一只 {f['gift']}，发送「我的惠惠」查看。"
                             f"之后第一次共建的群友也能领到。")
        cur = self._current_build(gid)
        if cur is None:
            lines.append("🏰 常规建筑全部建成！建筑工们都收工回家了。发送「惠惠维护」继续参与周常。")
            if "lab3" not in self.db.domain_done(gid):
                lines.append("可发送「惠惠研究院」查看建造和升级条件。")
        else:
            lines.append(f"下一座开工：{cur.title}（需要 {cur.cost} 建造值，建成后{self.rules.effect_text(cur)}）")
        return lines

    def domain_tick(self, gid: str) -> str:
        """后台定时结算；有建筑建成时返回要发到群里的公告。"""
        return "\n".join(self.domain_news(gid, self.settle_domain(gid)))

    def _progress_line(self, gid: str) -> str:
        d = self.db.domain_get(gid)
        cur = self._current_build(gid)
        if d is None or cur is None:
            return ""
        points = build_points(d)
        pct = min(100, int(points * 100 / cur.cost))
        rate = sum(self.builder_rate(m["result"]) for m in self.db.builders(gid)) + self._auto_build(gid)
        return (f"【{cur.title}】{int(points)}/{cur.cost}（{pct}%）"
                + (f" · 每小时 +{rate:g}" if rate else ""))

    def _domain_gifts(self, done: dict) -> list[Variant]:
        gifts = []
        for b in self.t.builds:
            if b.key in done and "gift" in b.effects:
                if variant := self.t.find(str(b.effects["gift"])):
                    gifts.append(variant)
        return gifts

    def _cobuild_hint(self, gid: str, uid: str, contributed: bool) -> str:
        if not self.domain_on() or not self.db.domain_get(gid):
            return ""
        done = self.db.domain_done(gid)
        if self._current_build(gid):
            return "今天已完成" if contributed else "今天还没做（发送「惠惠共建」）"
        if any(self.db.dex_best(gid, uid, v.name) is None for v in self._domain_gifts(done)):
            return "常规建筑全部建成，发送「惠惠共建」领取奖励"
        return "今日已完成" if contributed else "常规建筑全部建成，发送「惠惠维护」参与周常"

    def _claim_gifts(self, gid: str, uid: str) -> list[str]:
        done = self.db.domain_done(gid)
        lines = []
        for v in self._domain_gifts(done):
            if got := self._give_reward(gid, uid, v):
                line = f"🎁 你领到了一只 {v.tier} {v.name} #{got['id']}"
                if self._current_build(gid):
                    line += f"，发送「惠惠建造 #{got['id']}」派她去工地（建造 +{self.dcfg('builder_bonus', 50)}%）"
                lines.append(line + "。")
        return lines

    @atomic
    def cobuild(self, gid: str, uid: str, name: str) -> Reply:
        """惠惠共建：每人每天一次，给正在建的建筑加建造值。群里第一次共建时领域开工。"""
        if not self.domain_on():
            return msg("惠惠共建没有开启。")
        if not self.t.builds:
            return msg("惠惠领域的建筑表是空的（resources/domain.json）。")
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        if p["cobuild_date"] == today:
            if not self._current_build(gid):
                gifts = self._claim_gifts(gid, uid)
                if gifts:
                    return msg("\n".join(gifts))
            line = self._progress_line(gid)
            return msg("你今天已经共建过了，明天再来吧！" + (f"\n正在建造{line}" if line else ""))
        lines = []
        now_ts = int(self.now().timestamp())
        if self.db.domain_get(gid) is None:
            self.db.domain_start(gid, now_ts)
            first = self.rules.builds()[0]
            lines.append(f"🏗 本群的惠惠领域开工了！第一座：{first.title}（需要 {first.cost} 建造值）")
        finished = self.settle_domain(gid)
        cur = self._current_build(gid)
        if cur is None:
            lines = self.domain_news(gid, finished) or ["常规建筑已经全部建成啦！发送「惠惠维护」贡献周常，或去「惠惠研究院」查看科技。"]
            gifts = self._claim_gifts(gid, uid)
            if gifts:
                self.db.update_player(gid, uid, name=name)
            return msg("\n".join(lines + gifts))
        pts = self.dcfg("cobuild_points", 100)
        self.db.update_player(gid, uid, name=name, cobuild_date=today)
        self.growth.xp(gid, uid, 10)
        self.db.domain_add(gid, today, uid, pts)
        finished += self._advance(gid, pts, now_ts)
        lines.append(f"🧱 你为【{cur.title}】添了 {pts} 建造值！")
        news = self.domain_news(gid, finished)
        line = self._progress_line(gid)
        if news:
            lines += news
        elif line:
            lines.append(f"正在建造{line}")
        lines += self._claim_gifts(gid, uid)
        if (self.domain_bonus(gid, "builder_slots") > 0 and self._current_build(gid)
                and not self.db.list_user(gid, uid, limit=1, status="build")):
            lines.append("💡 发送「惠惠建造 #编号」派惠惠去当建筑工，每小时按她的力量增加建造值。")
        return msg("\n".join(lines))

    def _builder_slots_hint(self) -> str:
        first = next((b for b in self.rules.builds() if "builder_slots" in b.effects), None)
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

    @atomic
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
        if self._current_build(gid) is None:
            return msg("\n".join(news + ["惠惠领域已经全部建成，不需要建筑工了。"]))
        slots = int(self.domain_bonus(gid, "builder_slots"))
        if slots <= 0:
            return msg("\n".join(news + [self._builder_slots_hint()]))
        mine = self.db.list_user(gid, uid, limit=0, status="build")
        if len(mine) >= slots:
            return msg("\n".join(news + [f"你的建筑工名额已满（{len(mine)}/{slots}），"
                                         f"先发送「惠惠收工 #编号」换人。"]))
        r: DrawResult = row["result"]
        self._start_worker(row)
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

    @atomic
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

    @atomic
    def domain(self, gid: str, uid: str, name: str) -> Reply:
        """惠惠领域：建筑进度、全群加成、自己的建筑工和贡献榜。"""
        if not self.domain_on():
            return msg("惠惠共建没有开启。")
        if self.db.domain_get(gid) is None:
            return msg("本群的惠惠领域还没开工。发送「惠惠共建」，和大家一起打下第一块地基吧！")
        finished = self.settle_domain(gid)
        d = self.db.domain_get(gid)
        builds, done = self.rules.builds(), self.db.domain_done(gid)
        cur = self._current_build(gid, d)
        workers = self.db.builders(gid)
        rate = round(sum(self.builder_rate(m["result"]) for m in workers) + self._auto_build(gid), 1) if cur else 0
        mains = [b for b in builds if b.main and b.key in done]
        base = max(mains, key=lambda b: b.main, default=None)
        pending = [b for b in builds if b.key not in done and (cur is None or b.key != cur.key)]
        pending.sort(key=lambda b: b.key != d["focus_key"])
        upcoming = [b.title for b in pending[:3]]
        current = None
        if cur is not None:
            points = build_points(d)
            left = max(0.0, cur.cost - points)
            current = {"title": cur.title, "progress": int(points), "cost": cur.cost,
                       "pct": min(100, int(points * 100 / cur.cost)), "effect": self.rules.effect_text(cur),
                       "eta": fmt_eta(left / rate * 3600) if rate > 0 else ""}
        effects = bonuses(builds, done)
        bonus_lines = [text.format(f"{effects[key]:g}") for key, text in EFFECT_TEXT.items() if effects.get(key)]
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        rows = self.rules.family_rows(builds, done, cur)
        lab_level = level(done, "lab")
        if base:
            rows.append({"title": f"惠惠研究院 LV.{d['lab_target'] or lab_level or 1}",
                         "state": "current" if d["lab_target"] else "done" if lab_level else "todo",
                         "effect": f"已研发 {len(self.db.technologies(gid))} 项 · 发送「惠惠研究院」"})
            if self._auto_build(gid):
                bonus_lines.append(f"自动建造每小时 +{self._auto_build(gid)}")
        contrib = self.db.domain_contrib(gid)
        mine = [m for m in workers if m["user_id"] == uid]
        return Reply("domain", {
            "prosperity": prosperity(sum(c["points"] for c in contrib), done, self.db.technologies(gid))[0],
            "owner": name, "base": base.title if base else "", "base_name": base.name if base else "",
            "done": sum(1 for b in builds if b.key in done) + lab_level, "total": len(builds) + 3,
            "rate": rate, "workers": len(workers), "current": current,
            "buildings": rows, "upcoming": upcoming,
            "bonuses": bonus_lines,
            "slots": int(effects.get("builder_slots", 0)),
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
        projects = self.rules.builds() + [self.lab.project(i) for i in range(1, 4)]
        built = [b.title for b in projects
                 if b.key in done and datetime.fromtimestamp(done[b.key], tz).date().isoformat() == day]
        parts = []
        if s["players"]:
            parts.append(f"{s['players']} 人出力，建造值 +{int(s['points'])}")
        if built:
            parts.append("建成" + "、".join(f"【{t}】" for t in built))
        line = self._progress_line(gid)
        parts.append(f"正在建造{line}" if line else "常规建筑已全部建成")
        return "惠惠领域：" + "；".join(parts)

    def domain_status(self, gid: str) -> str:
        """管理员「惠惠管理 状态」里的一行。"""
        if not self.domain_on():
            return "惠惠共建：关闭"
        if self.db.domain_get(gid) is None:
            return "惠惠共建：开启 · 本群还没开工"
        builds = self.rules.builds()
        done = self.db.domain_done(gid)
        lab = level(done, "lab")
        completed = sum(1 for b in builds if b.key in done) + lab
        return (f"惠惠共建：开启 · 已建成 {completed}/{len(builds) + 3} · 研究院 LV.{lab}"
                f" · 已研发 {len(self.db.technologies(gid))} 项")

    # ---------- 惠惠酒馆 ----------

    def tavern_slots(self, gid: str) -> int:
        return int(self.domain_bonus(gid, "tavern_slots"))

    def tavern_free(self, gid: str) -> int:
        return int(self.domain_bonus(gid, "tavern_free"))

    def tavern_level(self, gid: str) -> int:
        builds = self.rules.builds()
        fams = {b.fam for b in builds if "tavern_slots" in b.effects or "tavern_free" in b.effects}
        done = self.db.domain_done(gid)
        return max((b.level for b in builds if b.fam in fams and b.key in done), default=0)

    def _tavern_pick(self, taken: set[str]) -> str:
        return self.catalog.pick(self.rng, taken)

    def _tavern_closed(self, gid: str) -> Reply | None:
        if not self.domain_on():
            return msg("惠惠共建没有开启，惠惠酒馆也关门了。")
        if self.tavern_slots(gid) > 0:
            return None
        first = next((b for b in self.rules.builds() if "tavern_slots" in b.effects), None)
        if first is None:
            return msg("惠惠领域里没有酒馆（resources/domain.json）。")
        if self.db.domain_get(gid) is None:
            return msg(f"惠惠酒馆还没建：本群的惠惠领域还没开工，先发送「惠惠共建」吧。建成【{first.title}】后开放。")
        line = self._progress_line(gid)
        return msg(f"惠惠酒馆还没建好：惠惠领域建成【{first.title}】后开放。" + (f"\n正在建造{line}" if line else ""))

    def _tavern_view(self, gid: str, uid: str, name: str, lineup: Lineup, headline: str = "") -> dict:
        p = self.db.get_player(gid, uid, self.today())
        dex = self.db.dex(gid, uid)
        items = []
        for i, o in enumerate(lineup, 1):
            if o is None:
                headline = "部分栏位已失效，请刷新或等明天换一批。"
                continue
            v = self.t.find(o["v"])
            owned = self.db.owned_variant(gid, uid, v.name)
            target = next((x for x in owned if not x["result"].maxed), None)
            if o.get("sold"):
                state, note = "sold", "已招募"
            elif not owned:
                state, note = "new", "新图鉴" if v.name not in dex else "新获得"
            elif target is not None and not p["auto_star"]:
                state, note = "enhance", "专属星辉 +1"
            elif target is not None:
                lv = target["result"].level
                state, note = "enhance", f"强化 {lv}→{LEVELS_BY_RANK.get(LEVEL_RANK[lv] + 1, lv)}"
            else:
                state, note = "max", "已满级"
            items.append({"no": i, "variant": v.name, "tier": v.tier, "price": self.catalog.price(v.tier),
                          "state": state, "note": note, "exclusive": v.tavern})
        free_total = self.tavern_free(gid)
        free_left = max(0, free_total - p["tavern_free"])
        rates = self.catalog.rates()
        total = sum(rates.values()) or 1
        return {"owner": name, "crystals": p["crystals"], "items": items, "headline": headline,
                "level": self.tavern_level(gid), "free_left": free_left, "free_total": free_total,
                "refresh_cost": 0 if free_left else self.growth.refresh_cost(gid, uid, p, self.catalog.refresh_cost(p)),
                "rates": " / ".join(f"{t} {v * 100 / total:g}%" for t, v in rates.items()),
                "exclusive": "、".join(f"{v.tier} {v.name}" for v in self.t.tavern)}

    @atomic
    def tavern(self, gid: str, uid: str, name: str) -> Reply:
        """惠惠酒馆：今天来投奔的惠惠，花结晶招募。"""
        closed = self._tavern_closed(gid)
        if closed:
            return closed
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        lineup = self.catalog.show(gid, uid, today, p, self.tavern_slots(gid), self.rng)
        return Reply("tavern", self._tavern_view(gid, uid, name, lineup))

    @atomic
    def tavern_refresh(self, gid: str, uid: str, name: str) -> Reply:
        """换一批：先用每天的免费次数，用完后花结晶，价格每次翻倍。"""
        closed = self._tavern_closed(gid)
        if closed:
            return closed
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        free_total = self.tavern_free(gid)
        lineup = self.catalog.generate(self.rng, self.tavern_slots(gid))
        if p["tavern_free"] < free_total:
            self.catalog.save(gid, uid, today, lineup, p["tavern_free"] + 1, p["tavern_paid"])
            head = f"免费刷新了一批（今天还能免费刷新 {free_total - p['tavern_free'] - 1} 次）"
        else:
            cost = self.growth.refresh_cost(gid, uid, p, self.catalog.refresh_cost(p))
            if p["crystals"] < cost:
                return msg(f"今天的免费刷新用完了，再刷新需要 {cost} 个惠惠结晶，你只有 {p['crystals']} 个。明天 0 点会自动换一批。")
            self.economy.change(gid, uid, -cost, "酒馆刷新")
            self.catalog.save(gid, uid, today, lineup, p["tavern_free"], p["tavern_paid"] + 1)
            head = f"花 {cost} 个结晶刷新了一批（下次刷新要 {self.catalog.refresh_cost(p) * 2} 个）"
        return Reply("tavern", self._tavern_view(gid, uid, name, lineup, head))

    @atomic
    def tavern_recruit(self, gid: str, uid: str, name: str, no: int | None) -> Reply:
        """惠惠招募 栏位号：花结晶把她带回去（重复相遇按个人升星设置处理）。"""
        closed = self._tavern_closed(gid)
        if closed:
            return closed
        today = self.today()
        p = self.db.get_player(gid, uid, today)
        slots = self.tavern_slots(gid)
        lineup = self.catalog.read(p["tavern_slots"])
        if no is None or not 1 <= no <= min(len(lineup), slots):
            return msg(f"用法：惠惠招募 栏位号（1~{slots}），先发送「惠惠酒馆」看看今天有谁。")
        offer = lineup[no - 1]
        if offer is None:
            return msg("这个栏位已失效，请刷新或等明天换一批。")
        v = self.t.find(offer["v"])
        if offer.get("sold"):
            return msg(f"{no} 号栏位的{v.name}已经被你招募了。发送「惠惠酒馆刷新」换一批。")
        owned = self.db.owned_variant(gid, uid, v.name)
        if owned and all(x["result"].maxed for x in owned):
            return msg(f"你的{v.name}已经强化到满级，招募她也没法再强化了，换一位吧。")
        price = self.catalog.price(v.tier)
        if p["crystals"] < price:
            return msg(f"招募 {v.tier}【{v.name}】需要 {price} 个惠惠结晶，你只有 {p['crystals']} 个。")
        self.economy.change(gid, uid, -price, f"招募 {v.name}")
        self.db.update_player(gid, uid, name=name)
        eng = self.engine()
        got = self._acquire(gid, uid, eng.build(v), today, eng, log=False)
        offer["sold"] = True
        self.catalog.save(gid, uid, today, lineup, p["tavern_free"], p["tavern_paid"])
        achs = self.check_achievements(gid, uid, got["result"], today=today)
        p = self.db.get_player(gid, uid, today)
        return Reply("draw", {
            "id": got["id"], "result": got["result"], "owner": name, "title": p["title"],
            "remaining": None, "bonus_left": 0, "used_bonus": False, "pity_left": None,
            "first": got["first"], "gain": got["gain"], "outcome": got["outcome"],
            "from_level": got["from_level"], "unlocked": got["unlocked"], "achievements": achs,
            "compact": False, "tip": "", "region": "", "new_lore": got["new_lore"], "fest_forced": False,
            "tasks": [], "news": got["news"] + list(got["changes"].values()), "source": "惠惠酒馆", "spent": price, "crystals": p["crystals"],
        })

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

    @atomic
    def grant(self, gid: str, uids: list[str], what: str, n: int, actor: str = "") -> Reply:
        if what not in ("次数", "结晶") or not 1 <= n <= MAX_GRANT:
            return msg("发放内容或数量有误。", at=False)
        for u in uids:
            if what == "次数":
                self.db.add_bonus_draws(gid, u, n)
            else:
                self.economy.change(gid, u, n, "管理员发放", actor)
        return msg(f"已给 {len(uids)} 人发放 {n} {'次额外冒险' if what == '次数' else '个结晶'}。", at=False)

    @atomic
    def admin_delete(self, gid: str, draw_id: int) -> Reply:
        row = self.db.get_megumi(gid, draw_id)
        if row is None:
            return msg(f"本群没有编号 #{draw_id} 的惠惠。", at=False)
        if row["status"] in ("build", "research"):
            self.settle_domain(gid)
        self.db.delete_megumi(draw_id)
        return msg(f"已删除 #{draw_id} {row['result'].variant}。", at=False)

    @atomic
    def reset_today(self, gid: str, uids: list[str]) -> Reply:
        for u in uids:
            self.db.reset_today(gid, u)
            self._last_draw.pop((gid, u), None)
        return msg(f"已重置 {len(uids)} 人的今日次数。", at=False)
