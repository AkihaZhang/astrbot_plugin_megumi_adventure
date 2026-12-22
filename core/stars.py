"""旧版候选结算与主动洗练。历史投影只读取旧星级，升级和进化都不会改动。"""

from dataclasses import replace
from datetime import timedelta

from .gacha import STAT_MAX, STAT_NAMES

SHARD_COST = {"R": 5, "SR": 10, "SSR": 25, "UR": 50}
REROLL_COST = {"R": 3, "SR": 8, "SSR": 20, "UR": 40}
TRAITS = {"性格重塑": "personality", "潜能开发": "burst"}
PAGE = 6


def progress_line(p):
    free = " · 免费洗练 ×1" if p["free_reroll"] else ""
    return (f"经验果 {p['fruit']} · 天赋果 {p['talent_fruit']} · 性格手册 {p['manuals']}"
            f" · 研习笔记 {p['notes']} · 培养券 {p['shards']}{free}")


def weekly_voyage(db, gid, uid, today):
    """每周远征第 1、3、5 天各得一张培养券。由调用方的写事务保护。"""
    week = (today - timedelta(days=today.weekday())).isoformat()
    p = db.get_player(gid, uid, today.isoformat())
    fields = {}
    if p["shard_week"] != week:
        fields.update(shard_week=week, shard_dupes=0, shard_voyages=0)
    n = fields.get("shard_voyages", p["shard_voyages"]) + 1
    fields["shard_voyages"] = n
    gain = n in (1, 3, 5)
    if gain:
        fields["shards"] = p["shards"] + 1
    db.update_player(gid, uid, **fields)
    return gain


def project(stats, levels):
    return {key: min(STAT_MAX, value + levels) for key, value in stats.items()}


def adopt(card, candidate):
    trait = TRAITS.get(candidate["kind"])
    if trait:
        return replace(card, **{trait: candidate["value"]})
    return replace(card, stats=project(candidate["value"], card.rank - candidate["rank"]))


def compare(card, candidate):
    proposed = adopt(card, candidate)
    trait = TRAITS.get(candidate["kind"])
    if trait:
        return f"{getattr(card, trait)} → {getattr(proposed, trait)}"
    return "   ".join(f"{k[0]} {card.stats[k]}→{proposed.stats[k]}" for k in STAT_NAMES)


def batch_summary(items):
    n = sum(x["outcome"] == "letter" for x in items)
    return f"邀请函 ×{n} · 发送「惠惠邀请函」查看" if n else ""


def reroll(db, engine, economy, gid, uid, row, kind):
    """重铸仅支付一次。未决的同类付费候选须由玩家先处理。"""
    i, card = row["id"], row["result"]
    paid = kind == "潜能开发"
    if paid and card.burst is None:
        return "伙伴达到 Lv.50 后解锁潜能。"
    for entry in db.candidates(i):
        if entry["kind"] == kind or (not paid and entry["kind"] not in TRAITS):
            return f"有未处理的候选，先发送「惠惠资质 #{i}」查看。未重复扣费。"
    p = db.get_player(gid, uid, economy.now().date().isoformat())
    if paid:
        cost = REROLL_COST[card.tier]
        if p["crystals"] < cost:
            return f"潜能开发需要 {cost} 个结晶，你只有 {p['crystals']} 个。"
        value = engine.rng.choice([n for n in range(1, 101) if n != card.burst])
        economy.change(gid, uid, -cost, f"潜能开发 #{i}")
        fee = f"消耗 {cost} 结晶"
    else:
        if p["free_reroll"]:
            db.update_player(gid, uid, free_reroll=0)
            fee = "使用老玩家免费洗练"
        elif p["talent_fruit"]:
            db.update_player(gid, uid, talent_fruit=p["talent_fruit"] - 1)
            fee = "消耗天赋果 ×1"
        else:
            return "洗练需要 1 个天赋果。可用「惠惠换取 天赋果」或在农场收获。"
        value = engine.reroll(card).stats
    db.add_candidate(i, kind, card.rank, value)
    entry = db.candidates(i)[-1]
    return f"{fee} · 原值未变", entry


def summary(name, caption, sections, foot, card=None):
    return dict(kicker="惠惠大陆 · 伙伴养成", name=name, caption=caption, pct=card.lv if card else 100,
                top=card.tier if card else "SSR", portrait_name=card.portrait if card else "",
                sections=sections, foot=foot, news=[])


def pending_list(db, gid, uid, page):
    rows = db.pending(gid, uid)
    start = (page - 1) * PAGE
    if start >= len(rows):
        return "暂无候选资质。" if not rows else "没有这一页。"
    items = [f"#{i} {v} · {n} 份候选" for i, v, n in rows[start:start+PAGE]]
    foot = f"惠惠资质列表 {page+1}" if len(rows) > start+PAGE else "惠惠邀请函"
    return summary("待选资质", f"共 {len(rows)} 位 · 第 {page} 页", [("我的伙伴", items)],
                   f"惠惠资质 #{rows[start][0]} · {foot}")


def info(db, row, p, page=1, *, proposal=None):
    """洗练后只展示这一次的变化，显式带上候选号，防止误选旧候选。"""
    i, card = row["id"], row["result"]
    saved = [proposal] if proposal else db.candidates(i)
    start = (page - 1) * PAGE
    if page > 1 and start >= len(saved):
        return "没有这一页。"
    sections = [] if proposal else [("我的道具", [progress_line(p)])]
    comparisons = {}
    if saved:
        for item in saved[start:start+PAGE]:
            label = "洗练" if item["kind"] == "重铸" else item["kind"]
            title = f"候选 {item['id']} · {label}"
            if item["kind"] not in TRAITS:
                proposal = adopt(card, item)
                title += f"    五维合计 {card.stat_total} → {proposal.stat_total}"
                comparisons[title] = [(k, card.stats[k], proposal.stats[k]) for k in STAT_NAMES]
            sections.append((title, [compare(card, item)]))
        suffix = f" {saved[start]['id']}" if proposal or len(saved) > 1 else ""
        foot = f"惠惠继承 #{i}{suffix} · 惠惠保留 #{i}{suffix}"
        if proposal:
            sections.append(("选择", [f"惠惠继承 #{i}{suffix} · 采用新值",
                                  f"惠惠保留 #{i}{suffix} · 丢弃这份候选"]))
            foot = f"惠惠资质 #{i} · 查看全部候选"
        else:
            sections.append(("选择", ["继承会应用所选候选，保留会丢弃该候选。其他候选不变。"]))
        if len(saved) > start+PAGE:
            sections[-1][1].append(f"下一页 · 惠惠资质 #{i} {page+1}")
    else:
        sections.append(("当前资质", ["   ".join(f"{k} {card.stats[k]}" for k in STAT_NAMES),
                      f"洗练消耗 1 个天赋果。潜能开发每次 {REROLL_COST[card.tier]} 结晶。"]))
        foot = f"惠惠洗练 #{i} · 惠惠性格 #{i} · 惠惠潜能开发 #{i}"
    intro = "确认前保留原值" if proposal else f"{len(saved)} 份候选"
    data = summary(f"#{i} {card.variant}", f"{card.label} · {card.form} · {intro}", sections, foot, card)
    data["comparisons"] = comparisons
    return data
