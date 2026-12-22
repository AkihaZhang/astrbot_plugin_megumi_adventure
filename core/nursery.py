"""邀请函、道具和伙伴经验。在服务层的同一写事务中调用。"""

from dataclasses import replace

from . import boss, partners, stars
from .commands import count
from .gacha import short_name

CRYSTAL_VALUE = {"R": 3, "SR": 8, "SSR": 25, "UR": 50}
SUPPLIES = {"经验果": ("fruit", 5), "天赋果": ("talent_fruit", 10),
            "性格手册": ("manuals", 20), "研习笔记": ("notes", 5)}
PAGE_SIZE = 12


def inventory(db, gid, uid, player, page=1):
    amounts = list(db.starlight(gid, uid).items())
    start = (page - 1) * PAGE_SIZE
    if page < 1 or (page > 1 and start >= len(amounts)):
        return "没有这一页。"
    stock = [f"{short_name(name)} ×{amount}" for name, amount in amounts[start:start + PAGE_SIZE]]
    lines = ["      ".join(stock[i:i+2]) for i in range(0, len(stock), 2)]
    if start + PAGE_SIZE < len(amounts):
        lines.append(f"下一页 · 惠惠邀请函 {page+1}")
    sample = short_name(amounts[start][0]) if stock else "龙女"
    return stars.summary("我的邀请函", f"{sum(n for _, n in amounts)} 张 · 第 {page} 页 · 结晶 {player['crystals']}", [
        ("同款邀请函", lines or ["再次遇到已有伙伴时获得，旧的专属星辉已按同款转入。"]),
        ("招募或转化", [f"惠惠邀请 {sample} · 消耗 1 张，新伙伴从 Lv.1 开始。",
                    f"惠惠转化 {sample} 1 · 换结晶，R 3 / SR 8 / SSR 25 / UR 50。"]),
        ("培养道具", [stars.progress_line(player),
                    "惠惠换取 天赋果 1 · 经验果 5 / 天赋果 10 / 性格手册 20 / 研习笔记 5 结晶。",
                    "惠惠碎片兑换 天赋果 · 1 张培养券换 1 个果子。",
                    "也可用培养券换已持有的同款邀请函，R 5 / SR 10 / SSR 25 / UR 50。"]),
    ], "惠惠养成 #编号 · 惠惠资质列表")


class Nursery:
    def __init__(self, db, templates, economy, engine, progress):
        self.progress = progress
        self.db, self.t, self.economy, self.engine = db, templates, economy, engine

    def stock(self, gid, uid, action, arg, option, p):
        if action == "邀请函":
            n = count(arg, default=1, maximum=10**6)
            return inventory(self.db, gid, uid, p, n) if n else "用法：惠惠邀请函 [页码]"
        if action == "换取":
            n = count(option, default=1, maximum=999)
            if not n or arg not in SUPPLIES:
                return "用法：惠惠换取 天赋果 1。可换经验果、天赋果、性格手册、研习笔记。"
            field, price = SUPPLIES[arg]
            cost = price * n
            if p["crystals"] < cost:
                return f"换取{arg} ×{n} 需要 {cost} 结晶，当前 {p['crystals']}。"
            self.economy.change(gid, uid, -cost, f"换取{arg} ×{n}")
            self.db.update_player(gid, uid, **{field: p[field] + n})
            return f"获得{arg} ×{n}，共 {p[field]+n}。花费 {cost} 结晶，余额 {p['crystals']-cost}。"
        if action == "碎片兑换" and arg == "天赋果":
            if not p["shards"]:
                return "需要 1 张培养券。"
            self.db.update_player(gid, uid, shards=p["shards"] - 1, talent_fruit=p["talent_fruit"] + 1)
            return f"已用 1 张培养券换取天赋果 ×1，还剩 {p['shards']-1} 张。"
        v = self.t.find(arg)
        if not v or v.reward:
            return "请指定可招募的伙伴名称。领域赠送的伙伴不使用邀请函。"
        balance = self.db.starlight(gid, uid).get(v.name, 0)
        if action == "碎片兑换":
            cost = stars.SHARD_COST[v.tier]
            if not self.db.owned_variant(gid, uid, v.name):
                return "培养券只能换取当前持有的伙伴的邀请函。"
            if p["shards"] < cost:
                return f"需要 {cost} 张培养券，现有 {p['shards']} 张。"
            self.db.update_player(gid, uid, shards=p["shards"] - cost)
            self.db.set_starlight(gid, uid, v.name, balance + 1)
            return f"消耗 {cost} 张培养券，获得{v.name}邀请函 ×1。"
        if not balance:
            return f"没有{v.name}的邀请函。发送「惠惠邀请函」查看库存。"
        if action == "转化":
            n = balance if option == "全部" else count(option, default=1, maximum=10**6)
            if not n or n > balance:
                return f"请指定有效的转化张数，当前有 {balance} 张。"
            value = n * CRYSTAL_VALUE[v.tier]
            self.db.set_starlight(gid, uid, v.name, balance - n)
            self.economy.change(gid, uid, value, f"{v.name}邀请函转化 ×{n}")
            return f"已转化{v.name}邀请函 ×{n}，获得 {value} 结晶，剩余 {balance-n} 张。"
        if action != "邀请":
            return "请发送「惠惠邀请函」查看用法。"
        self.db.set_starlight(gid, uid, v.name, balance - 1)
        card = self.engine().build(v)
        day = self.economy.now().date().isoformat()
        i = self.db.insert_megumi(gid, uid, card, day)
        self.db.add_dex(gid, uid, v.name, card.archive_rank)
        return i, f"邀请成功 · 新伙伴 #{i} · 同款邀请函剩余 {balance-1} 张"

    def award(self, gid, row, gain):
        """用累计经验确定形态。一次跨越多个门槛时，逐项补齐档案与特质。"""
        card, i = row["result"], row["id"]
        amount = min(gain, partners.MAX_XP - card.xp)
        if amount <= 0:
            return ""
        old_lv, old_phase, old_rank = card.lv, card.phase, card.archive_rank
        card.xp += amount
        text = f"#{i} 经验 +{amount}"
        if card.lv != old_lv:
            text += f" · Lv.{old_lv} → {card.lv}"
        if card.phase > old_phase:
            text += f" · 进化为{card.form}"
        if card.archive_rank > old_rank:
            self.db.add_dex(gid, row["user_id"], card.variant, card.archive_rank)
        new_traits = self.engine().unlock_traits(card) if card.phase > old_phase else []
        self.db.update_megumi(i, result=card if new_traits else None, partner_xp=card.xp)
        if old_phase < 2 and card.phase == 2:
            rewards = self.progress.unlock(gid, row["user_id"], self.economy.now().date().isoformat(), card,
                                           only={"first_sss", "burst_star"})
            for reward in rewards:
                text += f" · {reward['name']} +{reward['reward']} 结晶"
        return text

    def work(self, gid, row, start, stop):
        """只算参与生产的时间，旧卡升级前的在岗时间不补经验。保留不足一个周期的秒数。"""
        seconds = int(stop) - max(start, row["work_since"])
        if seconds <= 0 or row["result"].maxed:
            return
        gain, rest = divmod(row["work_seconds"] + seconds, partners.WORK_INTERVAL)
        self.db.update_megumi(row["id"], work_seconds=rest, work_since=int(stop))
        if gain:
            self.award(gid, row, gain)

    def train(self, gid, uid, row, action, option, confirmed, p):
        i, card = row["id"], row["result"]
        if action == "喂养":
            if card.maxed:
                return "伙伴已满级，未消耗经验果。"
            n = count(option, default=1, maximum=999)
            if not n:
                return f"用法：惠惠喂养 #{i} [数量]"
            needed = (partners.MAX_XP - card.xp + partners.FRUIT_XP - 1) // partners.FRUIT_XP
            n = min(n, needed)
            if p["fruit"] < n:
                return f"经验果不足，现有 {p['fruit']} 个。可用「惠惠换取 经验果 1」。"
            self.db.update_player(gid, uid, fruit=p["fruit"] - n)
            return i, f"消耗经验果 ×{n} · " + self.award(gid, row, n * partners.FRUIT_XP)
        if action == "特训":
            if option not in partners.STAT_NAMES:
                return f"用法：惠惠特训 #{i} 速度。可选力量、智力、体力、速度、魅力。"
            v = self.t.find(card.variant)
            if (v and option in v.fixed) or card.stats[option] >= 10:
                return f"{option}已固定或达到上限，未消耗笔记。"
            if any(c["kind"] not in stars.TRAITS for c in self.db.candidates(i)):
                return f"请先处理现有天赋候选，发送「惠惠资质 #{i}」比较。未消耗笔记。"
            if not p["notes"]:
                return "需要 1 本研习笔记。可用「惠惠换取 研习笔记」。"
            self.db.update_player(gid, uid, notes=p["notes"] - 1)
            card.stats[option] += 1
            self.db.update_megumi(i, result=card)
            return i, f"消耗 1 本研习笔记 · {option}天赋 {card.stats[option]-1} → {card.stats[option]}"
        if action == "性格":
            return self.change_nature(gid, uid, row, option, confirmed, p)
        if action == "换装":
            if option not in (*partners.OUTFITS, "自动"):
                return f"用法：惠惠换装 #{i} 初始 / 二阶 / 三阶 / 自动"
            look = -1 if option == "自动" else partners.OUTFITS.index(option)
            if look > card.phase:
                return f"到 Lv.{partners.EVOLVE[look-1]} 解锁{option}立绘。"
            self.db.update_megumi(i, outfit=look)
            return i, f"已切换为{option}立绘，能力不变。"
        return "请发送「惠惠帮助 养成」查看用法。"

    def change_nature(self, gid, uid, row, option, confirmed, p):
        i, card = row["id"], row["result"]
        if option not in self.t.personalities:
            choices = [f"{k} · {partners.nature_text(k)}" for k in self.t.personalities]
            return f"用法：惠惠性格 #{i} 高冷，预览后再确认。\n" + "\n".join(choices)
        if option == card.personality:
            return f"当前已经是{option}，没有消耗。"
        if any(c["kind"] == "性格重塑" for c in self.db.candidates(i)):
            return f"有未处理的旧性格候选，先发送「惠惠资质 #{i}」查看。"
        before, after = card.combat, replace(card, personality=option).combat
        fee = "免费选择一次" if row["nature_free"] else "消耗性格手册 ×1"
        header = f"#{i} {card.personality} → {option} · {partners.nature_text(option)}"
        if not confirmed:
            delta = "   ".join(f"{k} {before[k]}→{after[k]}" for k in before if before[k] != after[k])
            return (f"{header}\n战斗变化 · {delta or '五维不变'}\n{fee}，天赋和工作不变。"
                    f"\n确认请发「惠惠性格 #{i} {option} 确认」")
        if not row["nature_free"]:
            if not p["manuals"]:
                return "需要 1 本性格手册。可用「惠惠换取 性格手册」。"
            self.db.update_player(gid, uid, manuals=p["manuals"] - 1)
        self.db.update_megumi(i, result=replace(card, personality=option), nature_free=0)
        return i, f"{header} · {fee}"


def stats_line(stats):
    return "   ".join(f"{k[0]} {stats[k]}" for k in partners.STAT_NAMES)


def experience_line(card):
    if card.maxed:
        return f"Lv.{partners.CAP} · 已满级"
    start, end = partners.threshold(card.lv), partners.threshold(card.lv + 1)
    return f"{card.label} · 经验 {card.xp-start}/{end-start} · 距升级 {end-card.xp}"


def raise_view(row, p):
    i, card = row["id"], row["result"]
    titles = partners.PROFILES.get(card.variant, partners.FALLBACK)[:3]
    course = " → ".join(f"Lv.{lv} {name}" for name, lv in zip((1, *partners.EVOLVE), titles))
    appearance = "自动" if card.outfit < 0 else partners.OUTFITS[card.outfit]
    free = " · 可免费改一次" if row["nature_free"] else ""
    data = stars.summary(f"#{i} {card.variant} · {card.form}", experience_line(card), [
        ("成长路线", [course, f"当前立绘 · {appearance}    惠惠换装 #{i} 初始 / 二阶 / 三阶 / 自动"]),
        ("能力", [f"天赋  {stats_line(card.stats)}", f"种族值 {stats_line(card.species)}",
                f"战斗  {stats_line(card.combat)}", f"{card.personality} · {partners.nature_text(card.personality)}{free}"]),
        ("讨伐技能 · " + ("已解锁" if card.phase else "Lv.20 解锁"), [boss.skill_text(row)]),
        ("培养道具", [stars.progress_line(p), f"惠惠喂养 #{i} 1 · 每个经验果 +{partners.FRUIT_XP} 经验",
                    f"惠惠特训 #{i} 速度 · 笔记 ×1，天赋 +1",
                    f"惠惠性格 #{i} 高冷 · 先预览    惠惠洗练 #{i} · 先出候选"]),
        ("伙伴经验", ["派遣归来、讨伐出战和工地或研究院值班均可升级。"]),
    ], f"惠惠邀请函 · 惠惠详情 #{i} · 惠惠资质 #{i}", card)
    data["pct"] = 100 if card.maxed else (100 * (card.xp - partners.threshold(card.lv)) //
                                        (partners.threshold(card.lv + 1) - partners.threshold(card.lv)))
    return data
