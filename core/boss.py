"""世界首领。由服务层在同一写事务中完成出战、扣血和奖励结算。"""

from __future__ import annotations

import math
import random
from datetime import timedelta
from itertools import permutations

from . import academy
from .partners import NAVIGATOR

# 键随周记录持久化，旧键须保留。每群按独立的随机顺序轮换。
BOSSES = {
    "dragon": ("赤铜古龙", "力量", "龙翼掀翻了城门外的货车。趁它俯冲，击碎翼根的铜甲。"),
    "mirror": ("镜湖的第十三个月亮", "智力", "湖里多了一轮月亮。找出那道与水波反向移动的倒影。"),
    "clock": ("逆行钟匠", "速度", "钟声响到第三下，整条街就会回到一分钟前。抢在它前面。"),
    "whale": ("背山巨鲸", "体力", "山脊正在向城镇靠近。撑过三轮落石，登上鲸背。"),
    "opera": ("无面剧团", "魅力", "台上只剩一位演员，面具却还在齐声唱歌。用掌声引出真正的团长。"),
}


def power(row, weakness):
    stats = row["result"].combat
    return ((sum(stats.values()) + 2 * stats.get(weakness, 0)) / 9
            + row["bond"] // 10 + academy.bonus(row, weakness))


# 每种伙伴沿用自己的专长名。技能的条件由专长类型决定，便于组队时记忆。
TRIGGERS = {"力量": "命中弱点", "智力": "首领弱点不是智力", "速度": "排在第二位",
            "体力": "担任队长", "魅力": "全队有三种不同专长"}


def skill_text(row):
    card = row["result"]
    title, focus = academy.course(row)
    if card.variant == NAVIGATOR:
        return "星图测绘 · 带队时，专长命中弱点的第 2 位伤害 +10%，Lv.50 起也覆盖第 3 位。"
    return f"{title} · {TRIGGERS[focus]}时自身伤害 +6%，Lv.50 起 +12%。"


def skill_bonuses(team, weakness):
    """百分数按受益者累加。星海队长的标记对每个对应位置最多判定一次。"""
    roles = [academy.course(row)[1] for row in team]
    bonus = [0] * len(team)
    for n, row in enumerate(team):
        card, focus = row["result"], roles[n]
        if not card.phase:
            continue
        if card.variant == NAVIGATOR:
            if n == 0:
                for pos in range(1, min(len(team), card.phase + 1)):
                    if roles[pos] == weakness:
                        bonus[pos] += 10
            continue
        trigger = {"力量": focus == weakness, "智力": focus != weakness, "速度": n == 1,
                   "体力": n == 0, "魅力": len(set(roles)) == 3}
        if trigger[focus]:
            bonus[n] += 6 * card.phase
    return bonus


def strike(team, weakness, rolls):
    boosts = skill_bonuses(team, weakness)
    return [int(power(row, weakness) * roll * (100 + bonus) / 100 + 0.5)
            for row, roll, bonus in zip(team, rolls, boosts)]


def select_kind(gid, monday):
    order = sorted(BOSSES)
    random.Random(f"boss:{gid}").shuffle(order)
    return order[(monday.toordinal() // 7) % len(order)]


def choose_team(rows, ids, weakness):
    idle = {r["id"]: r for r in rows}
    if not ids:
        best = sorted(rows, key=lambda r: (-power(r, weakness), r["id"]))[:3]
        return list(max(permutations(best), key=lambda a: sum(strike(a, weakness, [10] * len(a)))))
    if len(ids) > 3 or len(set(ids)) != len(ids) or any(i not in idle for i in ids):
        return []
    return [idle[i] for i in ids]


class WorldBoss:
    def __init__(self, db, economy, templates, config, award):
        self.award = award
        self.db, self.economy, self.t, self.config = db, economy, templates, config

    def cfg(self, key, default):
        return self.config("boss", key, default)

    def encounter(self, gid, monday, today):
        week = monday.isoformat()
        state = self.db.boss_get(gid, week)
        if state:
            return state
        levels = self.db.active_levels(gid, (today - timedelta(days=6)).isoformat(), today.isoformat())
        # 单人保底，之后按每名活跃玩家增加 65%，最多按 20 人计算。
        scale = 100 + 65 * min(19, max(0, len(levels) - 1))
        # 首次生成时定档：活跃玩家各取最高伙伴等级，平均 10 级以下不加血，100 级最多翻倍。
        avg = sum(levels) // max(1, len(levels))
        growth = 100 + max(0, avg - 10) * 100 // 90
        base = max(1, min(1000000, self.cfg("hp_per_day", 750)))
        hp = base * (7 - today.weekday()) * scale * growth // 10000
        self.db.boss_start(gid, week, select_kind(gid, monday), hp)
        return self.db.boss_get(gid, week)

    def clear(self, gid, members):
        for uid in members:
            self.economy.change(gid, uid, 10, "世界首领通关")
        day = self.economy.now().date().isoformat()
        for uid in self.db.group_players(gid):
            p = self.db.get_player(gid, uid, day)
            self.db.update_player(gid, uid, bonus_draws=p["bonus_draws"] + 1)

    def run(self, gid, uid, name, ids):
        if not self.cfg("enable", True):
            return "世界首领已关闭。"
        now = self.economy.now()
        monday = now.date() - timedelta(days=now.weekday())
        end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=7 - now.weekday())
        day, week = now.date().isoformat(), monday.isoformat()
        state = self.encounter(gid, monday, now.date())
        title, weak, intro = BOSSES[state["kind"]]
        hp, maximum = state["hp"], state["max_hp"]
        members = self.db.boss_members(gid, week)
        mine = members.get(uid, {})
        used = mine["attempts"] if mine.get("day") == day else 0
        total = mine.get("damage", 0)
        limit = max(1, min(99, self.cfg("daily_limit", 3)))
        news, team, damage = [], [], 0
        if ids is not None and hp:
            if used >= limit:
                return "今日讨伐次数已用完，发送「惠惠BOSS」查看战况。"
            rows = self.db.list_user(gid, uid, limit=0, status="idle")
            team = choose_team(rows, ids, weak)
            if not team:
                return "请选择自己在本群的 1 至 3 只空闲惠惠，编号不能重复。发送「我的惠惠 空闲」查看。"
            used += 1
            rng = random.Random(f"fight:{gid}:{day}:{uid}:{used}")
            hits = strike(team, weak, [rng.randint(9, 11) for _ in team])
            damage = min(hp, sum(hits))
            hp -= damage
            self.db.update_player(gid, uid, name=name)
            self.db.boss_hit(gid, week, uid, hp, total + damage, day, used)
            members = self.db.boss_members(gid, week)
            captain = team[0]["result"].variant
            line = self.t.voices.get(captain, {}).get("battle")
            if line:
                news.append(f"{captain}「{line}」")
            boosts = skill_bonuses(team, weak)
            for row, bonus, hit in zip(team, boosts, hits):
                card = row["result"]
                extra = f" · 技能 +{bonus}%" if bonus else ""
                focus = academy.course(row)[1]
                news.append(f"#{row['id']} {card.variant} {card.label} · {focus} · {hit} 伤害{extra}")
            news.append(f"实际扣血 {damage:,} · 出战伙伴各获 30 经验，满级为止")
            for row in team:
                earned = self.award(gid, row, 30)
                if "→" in earned:
                    news.append(earned)
            reward = 3 * (min(3, (total + damage) // 1000) - min(3, total // 1000))
            shards = int(total == 0) + int(total < 1000 <= total + damage)
            if shards:
                p = self.db.get_player(gid, uid, day)
                self.db.update_player(gid, uid, shards=p["shards"] + shards)
                news.append(f"个人贡献 · 培养券 +{shards}")
            total += damage
            if reward:
                self.economy.change(gid, uid, reward, "世界首领个人贡献")
                news.append(f"贡献奖励 +{reward} 结晶")
            if hp == 0:
                self.clear(gid, members)
                news.append(f"已击败{title}！{len(members)} 位参战者各得 10 结晶，全群已有玩家各得 1 次额外冒险。")
        left = math.ceil((end.timestamp() - now.timestamp()) / 60)
        days, minutes = divmod(left, 1440)
        remain = f"{days} 天 {minutes // 60} 小时" if days else f"{minutes // 60} 小时 {minutes % 60} 分"
        ranking = [f"{i:02}   {(m['name'] or user)[:16]}   ·   {m['damage']:,}"
                   for i, (user, m) in enumerate(members.items(), 1) if i <= 5]
        sections = [
            ("本周事件" if hp else "讨伐成功", [intro if hp else "首领已击败，奖励已发放。下周一再见。",
              f"弱点 · {weak}    参与 {len(members)} 人    距刷新 {remain}"]),
            ("我的战绩", [f"累计伤害 {total:,}    今日剩余 {max(0, limit-used)}/{limit} 次"]),
            ("伤害排行 · 前五名", ranking or ["暂无战绩，第一击交给你了。"]),
            ("本周奖励", ["首击、个人累计 1000 伤害各获 1 培养券。", "每 1,000 伤害 +3 结晶，最多 9 个。通关时参战者另得 10 结晶，全群玩家额外冒险 +1。"]),
        ]
        return {
            "kicker": f"世界 BOSS · {week}", "name": title, "top": "SSR", "news": news,
            "caption": f"剩余生命    {hp:,} / {maximum:,}    {hp / maximum:.1%}",
            "pct": math.ceil(100 * hp / maximum), "sections": sections,
            "foot": "惠惠讨伐 · 自动出战    惠惠讨伐 #1 #2 #3 · 指定队伍" if hp else "惠惠流水 · 惠惠主页",
            "hp": hp, "max_hp": maximum, "remaining": max(0, limit-used), "participants": len(members),
            "weakness": weak, "damage": damage, "team": [r["id"] for r in team],
        }
