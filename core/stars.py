"""星迹和资质。升星只记一次，候选按获得时的星级保存，查看和继承时再补差。"""

from dataclasses import replace
from datetime import timedelta

from .gacha import STAT_MAX, STAT_NAMES

SHARD_COST = {"R": 5, "SR": 10, "SSR": 25, "UR": 50}
REROLL_COST = {"R": 3, "SR": 8, "SSR": 20, "UR": 40}
TRAITS = {"性格重塑": "personality", "潜能开发": "burst"}
PAGE = 6


def stars(rank):
    return "★" * rank + "☆" * (3 - rank)


def progress_line(p):
    mode = "自动" if p["auto_star"] else "手动"
    free = " · 免费重铸 ×1" if p["free_reroll"] else ""
    return f"万能星辉碎片 {p['shards']} · {mode}升星{free}"


def redeem_surplus(db, economy, gid, uid, card, unit):
    if not card.maxed:
        return 0
    count = db.starlight(gid, uid).get(card.variant, 0)
    if not count or any(not r["result"].maxed for r in db.owned_variant(gid, uid, card.variant)):
        return 0
    db.set_starlight(gid, uid, card.variant, 0)
    economy.change(gid, uid, count * unit, "满星剩余星辉转化")
    return count * unit


def weekly(db, gid, uid, today, source):
    """满星每周前两次和远征第 1、3、5 天各得一片。由调用方的写事务保护。"""
    week = (today - timedelta(days=today.weekday())).isoformat()
    p = db.get_player(gid, uid, today.isoformat())
    fields = {}
    if p["shard_week"] != week:
        fields.update(shard_week=week, shard_dupes=0, shard_voyages=0)
    key = "shard_dupes" if source == "满星" else "shard_voyages"
    n = fields.get(key, p[key]) + 1
    fields[key] = n
    gain = n <= 2 if source == "满星" else n in (1, 3, 5)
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


def inherit_draw(db, row, final, drawn, changes):
    """同星级逐项比较，不拼接五维。锁定卡也可收到候选。"""
    i = row["id"]
    stats = project(drawn.stats, final.rank)
    if not any(stats[k] > final.stats[k] for k in STAT_NAMES):
        return final
    if not row["locked"] and all(stats[k] >= final.stats[k] for k in STAT_NAMES):
        changes["inherit"] = f"#{i} 已继承更优资质，五维合计 {final.stat_total} → {sum(stats.values())}"
        return replace(final, stats=stats)
    db.add_candidate(i, "相遇", 0, drawn.stats)
    changes["choice"] = f"#{i} 有候选资质，发送「惠惠资质 #{i}」比较"
    return final


def batch_summary(items):
    counts = [
        ("专属星辉", sum(x["outcome"] == "star" for x in items)),
        ("继承更优资质", sum("inherit" in x["changes"] for x in items)),
        ("万能星辉碎片", sum("shard" in x["changes"] for x in items)),
    ]
    choices = {x["id"] for x in items if "choice" in x["changes"]}
    parts = [f"{label} ×{count}" for label, count in counts if count]
    if choices:
        parts.append(f"{len(choices)} 位待选 · 惠惠资质列表")
    return " · ".join(parts)


def reroll(db, engine, economy, gid, uid, row, kind):
    """重铸仅支付一次。未决的同类付费候选须由玩家先处理。"""
    i, card = row["id"], row["result"]
    if kind == "性格重塑" and not card.personality:
        return "升至一星后解锁性格。"
    if kind == "潜能开发" and card.burst is None:
        return "升至三星后解锁潜能。"
    for entry in db.candidates(i):
        if entry["kind"] == kind:
            return f"有未处理的{kind}，先发送「惠惠资质 #{i}」查看。未重复扣费。"
    p = db.get_player(gid, uid, economy.now().date().isoformat())
    cost = REROLL_COST[card.tier]
    free = kind == "重铸" and p["free_reroll"]
    if not free and p["crystals"] < cost:
        return f"{kind} {card.tier} 惠惠需要 {cost} 个结晶，你只有 {p['crystals']} 个。"
    if kind == "性格重塑":
        choices = [s for s in engine.t.personalities if s != card.personality]
        if not choices:
            return "没有其他可选性格。"
        value = engine.rng.choice(choices)
    elif kind == "潜能开发":
        value = engine.rng.choice([n for n in range(1, 101) if n != card.burst])
    else:
        value = engine.reroll(card).stats
    if free:
        db.update_player(gid, uid, free_reroll=0)
        fee = "使用老玩家免费重铸"
    else:
        economy.change(gid, uid, -cost, f"{kind} #{i}")
        fee = f"消耗 {cost} 结晶"
    db.add_candidate(i, kind, card.rank, value)
    entry = db.candidates(i)[-1]
    return f"{fee} · {kind}候选 {entry['id']}，原值未变", entry


def summary(name, caption, sections, foot, card=None):
    return dict(kicker="惠惠大陆 · 星迹", name=name, caption=caption, pct=card.rank * 100 // 3 if card else 100,
                top=card.tier if card else "SSR", portrait_name=card.variant if card else "",
                sections=sections, foot=foot, news=[])


def overview(db, gid, uid, p):
    amounts = db.starlight(gid, uid)
    balance = [f"{name} ×{amount}" for name, amount in amounts.items()]
    rows = ["   ".join(balance[i:i+2]) for i in range(0, len(balance), 2)]
    return summary("我的星辉", progress_line(p), [
        ("专属星辉", rows or ["暂无库存。重复相遇获得一枚，默认直接用于升星。"]),
        ("万能星辉碎片", ["R 5    SR 10    SSR 25    UR 50    每次升一星",
                     "每周讨伐首击、累计 1000 伤害各一片，远征第 1、3、5 天各一片。",
                     "满星后再遇每周前两次各一片，神秘商店每周限购一片。"]),
        ("我的伙伴", [f"{len(db.pending(gid, uid))} 位有候选 · 惠惠资质列表",
                   "惠惠自动升星 开启 / 关闭 · 惠惠升星 #编号 · 惠惠升星 #编号 万能"]),
    ], "惠惠星迹 #编号 · 惠惠资质 #编号")


def pending_list(db, gid, uid, page):
    rows = db.pending(gid, uid)
    start = (page - 1) * PAGE
    if start >= len(rows):
        return "暂无候选资质。" if not rows else "没有这一页。"
    items = [f"#{i} {v} · {n} 份候选" for i, v, n in rows[start:start+PAGE]]
    foot = f"惠惠资质列表 {page+1}" if len(rows) > start+PAGE else "惠惠星辉"
    return summary("待选资质", f"共 {len(rows)} 位 · 第 {page} 页", [("我的伙伴", items)],
                   f"惠惠资质 #{rows[start][0]} · {foot}")


def info(db, gid, uid, row, p, page):
    i, card = row["id"], row["result"]
    saved = db.candidates(i)
    start = (page - 1) * PAGE
    if page > 1 and start >= len(saved):
        return "没有这一页。"
    amount = db.starlight(gid, uid).get(card.variant, 0)
    cost = SHARD_COST[card.tier]
    sections = [("星迹", [f"专属星辉 {amount} · {progress_line(p)}",
                        "一星 · 性格与远征加分    二星 · 好感、胆量与讨伐加成",
                        "三星 · 解锁潜能和对决暴击",
                        "星迹已全亮，仍可继承资质" if card.maxed else
                        f"惠惠升星 #{i} 消耗专属 1 枚，末尾加「万能」改用 {cost} 碎片"])]
    comparisons = {}
    if saved:
        for item in saved[start:start+PAGE]:
            title = f"候选 {item['id']} · {item['kind']}"
            if item["kind"] not in TRAITS:
                proposal = adopt(card, item)
                title += f"    五维合计 {card.stat_total} → {proposal.stat_total}"
                comparisons[title] = [(k, card.stats[k], proposal.stats[k]) for k in STAT_NAMES]
            sections.append((title, [compare(card, item)]))
        suffix = f" {saved[start]['id']}" if len(saved) > 1 else ""
        foot = f"惠惠继承 #{i}{suffix} · 惠惠保留 #{i}{suffix}"
        sections.append(("选择", ["继承会应用所选候选，保留会丢弃该候选。其他候选不变。"]))
        if len(saved) > start+PAGE:
            sections[-1][1].append(f"下一页 · 惠惠资质 #{i} {page+1}")
    else:
        sections.append(("当前资质", ["   ".join(f"{k} {card.stats[k]}" for k in STAT_NAMES),
                      f"重铸、性格重塑、潜能开发每次 {REROLL_COST[card.tier]} 结晶，生成候选后再选。"]))
        foot = f"惠惠重铸 #{i} · 惠惠性格重塑 #{i} · 惠惠潜能开发 #{i}"
    data = summary(f"#{i} {card.variant}", f"{stars(card.rank)}   {card.level} · {len(saved)} 份候选",
                   sections, foot, card)
    data["comparisons"] = comparisons
    return data
