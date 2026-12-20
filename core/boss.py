"""世界首领。由服务层在同一写事务中完成出战、扣血和奖励结算。"""

from __future__ import annotations

import math
import random
from datetime import timedelta

from . import academy
from .gacha import TIER_RANK

# 键随周记录持久化，旧键须保留。每群按独立的随机顺序轮换。
BOSSES = {
    "dragon": ("赤铜古龙", "力量", "龙翼掀翻了城门外的货车。趁它俯冲，击碎翼根的铜甲。"),
    "mirror": ("镜湖的第十三个月亮", "智力", "湖里多了一轮月亮。找出那道与水波反向移动的倒影。"),
    "clock": ("逆行钟匠", "速度", "钟声响到第三下，整条街就会回到一分钟前。抢在它前面。"),
    "whale": ("背山巨鲸", "体力", "山脊正在向城镇靠近。撑过三轮落石，登上鲸背。"),
    "opera": ("无面剧团", "魅力", "台上只剩一位演员，面具却还在齐声唱歌。用掌声引出真正的团长。"),
}


def power(row, weakness):
    card = row["result"]
    return (card.stat_total + 3 * TIER_RANK[card.tier] + 2 * card.stats.get(weakness, 0)
            + row["bond"] // 10 + academy.bonus(row, weakness) + (2 if card.rank >= 2 else 0))


def select_kind(gid, monday):
    order = sorted(BOSSES)
    random.Random(f"boss:{gid}").shuffle(order)
    return order[(monday.toordinal() // 7) % len(order)]


def choose_team(rows, ids, weakness):
    idle = {r["id"]: r for r in rows}
    if not ids:
        return sorted(rows, key=lambda r: (-power(r, weakness), r["id"]))[:3]
    if len(ids) > 3 or len(set(ids)) != len(ids) or any(i not in idle for i in ids):
        return []
    return [idle[i] for i in ids]


class WorldBoss:
    def __init__(self, db, economy, templates, config):
        self.db, self.economy, self.t, self.config = db, economy, templates, config

    def cfg(self, key, default):
        return self.config("boss", key, default)

    def encounter(self, gid, monday, today):
        week = monday.isoformat()
        state = self.db.boss_get(gid, week)
        if state:
            return state
        active = self.db.active_count(gid, (today - timedelta(days=6)).isoformat(), today.isoformat())
        # 单人保底，之后按每名活跃玩家增加 65%，最多按 20 人计算。
        scale = 100 + 65 * min(19, max(0, active - 1))
        base = max(1, min(1000000, self.cfg("hp_per_day", 750)))
        hp = base * (7 - today.weekday()) * scale // 100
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
            damage = min(hp, sum(power(row, weak) * rng.randint(9, 11) for row in team))
            hp -= damage
            self.db.update_player(gid, uid, name=name)
            self.db.boss_hit(gid, week, uid, hp, total + damage, day, used)
            members = self.db.boss_members(gid, week)
            captain = team[0]["result"].variant
            line = self.t.voices.get(captain, {}).get("battle")
            if line:
                news.append(f"{captain}「{line}」")
            news.append("、".join(f"#{r['id']} {r['result'].variant}" for r in team) + f" · 造成 {damage:,} 伤害")
            reward = 3 * (min(3, (total + damage) // 1000) - min(3, total // 1000))
            shards = int(total == 0) + int(total < 1000 <= total + damage)
            if shards:
                p = self.db.get_player(gid, uid, day)
                self.db.update_player(gid, uid, shards=p["shards"] + shards)
                news.append(f"个人贡献 · 万能星辉碎片 +{shards}")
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
            ("本周奖励", ["首击、个人累计 1000 伤害各获 1 万能星辉碎片。", "每 1,000 伤害 +3 结晶，最多 9 个。通关时参战者另得 10 结晶，全群玩家额外冒险 +1。"]),
        ]
        return {
            "kicker": f"世界 BOSS · {week}", "name": title, "top": "SSR", "news": news,
            "caption": f"剩余生命    {hp:,} / {maximum:,}    {hp / maximum:.1%}",
            "pct": math.ceil(100 * hp / maximum), "sections": sections,
            "foot": "惠惠讨伐 · 自动出战    惠惠讨伐 #1 #2 #3 · 指定队伍" if hp else "惠惠流水 · 惠惠主页",
            "hp": hp, "max_hp": maximum, "remaining": max(0, limit-used), "participants": len(members),
            "weakness": weak, "damage": damage, "team": [r["id"] for r in team],
        }
