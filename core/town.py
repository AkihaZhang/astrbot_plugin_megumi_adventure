"""领域常驻玩法。服务层先结算工时，再在同一事务中处理本次指令。"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isqrt

from . import academy
from .commands import card_id
from .domain import EXTENSIONS
from .voyage import Voyage

BUILDING = {"农场": "farm", "学院": "academy", "研习": "academy", "神秘商店": "market",
            "购买": "market", "远征": "outpost", "纪念馆": "museum"}


@dataclass(frozen=True)
class Goods:
    name: str
    price: int
    flowers: int = 0
    notes: int = 0
    draws: int = 0
    shards: int = 0
    manuals: int = 0

    @property
    def contents(self):
        return "、".join(f"{k} ×{n}" for k, n in
                        (("花束", self.flowers), ("笔记", self.notes), ("额外冒险", self.draws), ("培养券", self.shards),
                         ("性格手册", self.manuals)) if n)


SHARD = Goods("培养券", 10, shards=1)
MANUAL = Goods("性格手册", 10, manuals=1)
GOODS = (
    Goods("风铃草", 3, flowers=2),
    Goods("课堂手稿", 5, notes=4),
    Goods("旧车票", 4, draws=1),
    Goods("春游篮", 5, flowers=1, notes=3),
    Goods("旅行包", 7, draws=1, notes=2),
)


def weekly_goods(monday):
    start = monday.toordinal() // 7 % len(GOODS)
    return (GOODS + GOODS)[start:start + 3]


def prosperity(points, done, technologies):
    value = int(points // 100) + 10 * len(done) + 5 * len(technologies)
    level = 1 + isqrt(value // 50)
    target = 50 * level ** 2
    return f"领域 LV.{level} · 繁荣度 {value}/{target}", value * 100 // target


def panel(title, caption, pct, sections, foot, top="SR"):
    return {"kicker": "惠惠领域 · 经营", "name": title, "caption": caption, "pct": min(100, pct),
            "news": [], "sections": sections, "foot": foot, "top": top}


def stock(p):
    return f"花束 {p['flowers']}    研习笔记 {p['notes']}    结晶 {p['crystals']}"


class Town:
    def __init__(self, db, economy, rules, growth):
        self.db, self.economy, self.rules, self.growth = db, economy, rules, growth
        self.voyage = Voyage(db, economy)

    def run(self, gid, uid, name, action, arg):
        today = self.economy.now().date()
        monday = today - timedelta(days=today.weekday())
        state = self.db.domain_get(gid)
        done = self.db.domain_done(gid)
        if action == "扩建":
            return self.expand(gid, arg, state, done)
        if not state:
            return "本群还没开工。发送「惠惠共建」建造营地，再用「惠惠扩建」选择建筑。"
        key = BUILDING.get(action)
        if key and key not in done:
            b = next((b for b in self.rules.builds() if b.key == key), None)
            if not b:
                return "建筑未配置，请检查领域建筑表。"
            return f"需要先建成{b.name}。主基地 LV.{b.requires} 后发送「惠惠扩建 {b.name[2:]}」。"
        if action == "远征":
            return self.voyage.run(gid, uid, name, arg, today)
        p = self.db.get_player(gid, uid, today.isoformat())
        if action == "农场":
            return self.farm(gid, uid, name, p, arg, today)
        if action in ("学院", "研习"):
            return self.school(gid, uid, p, action, arg)
        if action in ("神秘商店", "购买"):
            return self.market(gid, uid, p, action, arg, monday)
        if action == "周常":
            return self.weekly(gid, uid, p, arg, monday, today)
        if action == "维护" and not arg:
            return self.maintain(gid, uid, name, p, state, done, today.isoformat())
        if action == "纪念馆" and not arg:
            return self.museum(gid, done)
        return "发送「惠惠帮助 经营」查看用法。"

    def expand(self, gid, arg, state, done):
        builds = self.rules.builds()
        options = [b for b in builds if b.key in EXTENSIONS]
        active = next((b for b in options if state and state["focus_key"] == b.key), None)
        cur = self.rules.current(builds, done)
        if not arg:
            finished = sum(b.key in done for b in options)
            sections = []
            for b in options:
                status = ("已建成" if b.key in done else "优先施工" if b == active else
                          "当前队列" if b == cur else f"主基地 LV.{b.requires} · {b.cost} 建造值")
                sections.append((b.name, [f"{status} · {b.desc}"]))
            return panel("领域扩建", f"新建筑 {finished}/{len(options)}", finished * 100 // max(1, len(options)),
                         sections + [("施工顺序", ["研究院优先，其次是扩建，最后回到原队列。原进度保留。"])],
                         "惠惠扩建 农场 · 惠惠共建 · 惠惠自动建造")
        project = next((b for b in options if arg in (b.name, b.name.removeprefix("惠惠"))), None)
        if not project:
            return "请用「惠惠扩建」查看可选建筑，例如「惠惠扩建 农场」。"
        if project.key in done:
            return f"{project.name}已建成。"
        if f"base{project.requires}" not in done:
            return f"需要主基地 LV.{project.requires}。请先「惠惠共建」。"
        if state["lab_target"]:
            return "研究院正在施工，请在完工后再扩建。"
        if active or project == cur:
            return f"{(active or cur).name}正在施工，发送「惠惠共建」增加进度。"
        self.db.set_focus(gid, project.key, 0)
        return f"{project.name}开工！需要 {project.cost} 建造值，原工地进度已保留。发送「惠惠共建」参与。"

    def farm(self, gid, uid, name, p, arg, today):
        cap = max(1, min(7, self.rules.dcfg("farm_days", 3)))
        days = (today - date.fromisoformat(p["farm_day"])).days if p["farm_day"] else 1
        count = max(0, min(cap, days))
        if arg == "收获":
            if not count:
                return "今天已收获，明天再来吧。"
            self.db.update_player(gid, uid, name=name, farm_day=today.isoformat(), flowers=p["flowers"] + count,
                                  notes=p["notes"] + 2 * count, fruit=p["fruit"] + count,
                                  talent_fruit=p["talent_fruit"] + count)
            return (f"收获 {count} 份，花束 +{count}、研习笔记 +{count * 2}、经验果和天赋果各 +{count}。\n"
                    f"现有 {p['flowers'] + count} 花束、{p['notes'] + count * 2} 笔记。惠惠送礼 #编号 · 惠惠学院")
        if arg:
            return "用法：惠惠农场 收获"
        return panel("惠惠农场", f"可收获 {count}/{cap} 份", 100 * count // cap,
                     [("今日收成", [f"花束 ×{count}    研习笔记 ×{count * 2}    经验果和天赋果各 ×{count}",
                                f"首次可领一份，此后每天一份，最多积攒 {cap} 天。每人独立领取。"]),
                      ("我的仓库", [stock(p), "送礼时优先使用一束花，免结晶。研习笔记可在学院使用。"])],
                     "惠惠农场 收获 · 惠惠送礼 #编号 · 惠惠学院")

    def school(self, gid, uid, p, action, arg):
        if not arg and action == "学院":
            rows = self.db.list_user(gid, uid, limit=0)
            trained = [r for r in rows if r["training"]]
            shown = sorted(rows, key=lambda r: -r["training"])[:6]
            return panel("惠惠学院", f"已研习 {len(trained)}/{len(rows)}    笔记 {p['notes']}",
                         100 * len(trained) // max(len(rows), 1),
                         [("专长课程", ["依次消耗 2、4、6 本笔记。每级讨伐战力和远征得分 +1，匹配时 +3。每次研习获得经验果 ×1。"]),
                          ("伙伴选课 · 最多六只", [f"#{r['id']} {r['result'].variant} · {academy.specialty(r)}"
                                             for r in shown] or ["还没有伙伴。"])],
                         "惠惠学院 #编号 · 惠惠研习 #编号 · 惠惠农场")
        i = card_id(arg)
        row = self.db.get_megumi(gid, i) if i else None
        if not row or row["user_id"] != uid:
            return "请指定自己在本群的伙伴。惠惠学院 #编号 查看，惠惠研习 #编号 升级。"
        n = row["training"]
        title = f"#{i} {row['result'].variant} · {academy.specialty(row)}"
        if n >= len(academy.COSTS):
            return f"{title} 已满级。"
        cost = academy.COSTS[n]
        if action == "学院":
            return f"{title}\n升级需要 {cost} 本笔记（持有 {p['notes']}）。发送「惠惠研习 #{i}」学习。"
        if p["notes"] < cost:
            return f"研习笔记不足，需要 {cost} 本。可从农场、周常和商店获取。"
        self.db.update_player(gid, uid, notes=p["notes"] - cost, fruit=p["fruit"] + 1)
        self.db.update_megumi(i, training=n+1)
        return (f"#{i} {row['result'].variant} 学会了【{academy.course(row)[0]} LV.{n+1}】。"
                f"消耗 {cost} 本笔记，剩余 {p['notes']-cost} 本，获得经验果 ×1。")

    def market(self, gid, uid, p, action, arg, monday):
        week = monday.isoformat()
        offers = weekly_goods(monday)
        bought = set(p["market_bought"].split()) if p["market_week"] == week else set()
        if "万能星辉碎片" in bought:
            bought.discard("万能星辉碎片")
            bought.add(SHARD.name)
        if action == "购买":
            if arg == "万能星辉碎片":
                arg = SHARD.name
            item = next((x for x in (*offers, SHARD, MANUAL) if x.name == arg), None)
            if not item:
                return "请填写本周商品全名，发送「惠惠神秘商店」查看。"
            if item.name in bought:
                return f"本周已购买{item.name}，下周一再来吧。"
            if p["crystals"] < item.price:
                return f"结晶不足，需要 {item.price} 结晶。"
            bought.add(item.name)
            self.economy.change(gid, uid, -item.price, "神秘商店 · " + item.name)
            self.db.update_player(gid, uid, market_week=week, market_bought=" ".join(sorted(bought)),
                                  flowers=p["flowers"] + item.flowers, notes=p["notes"] + item.notes,
                                  bonus_draws=p["bonus_draws"] + item.draws, shards=p["shards"] + item.shards,
                                  manuals=p["manuals"] + item.manuals)
            return f"已购买{item.name}，花费 {item.price} 结晶，获得{item.contents}。结余 {p['crystals']-item.price} 结晶。"
        if arg:
            return "用法：惠惠购买 商品名"
        sections = [(item.name + (" · 已购买" if item.name in bought else f" · {item.price} 结晶"), [item.contents])
                    for item in offers]
        for fixed in (SHARD, MANUAL):
            sections.append((fixed.name + (" · 已购买" if fixed.name in bought else f" · {fixed.price} 结晶"),
                             [f"固定商品，每周限购一次 · 惠惠购买 {fixed.name}"]))
        rotated = len(bought - {SHARD.name, MANUAL.name})
        example = next((x.name for x in offers if x.name not in bought), offers[0].name)
        result = panel("惠惠神秘商店", f"{week} 当周    轮换已购 {rotated}/3", 100 * rotated // 3,
                       sections + [("我的仓库", [stock(p), "每人每款限购一次，周一零点换货。"])],
                       f"惠惠购买 {example} · 惠惠流水", "SSR")
        result["offers"] = [x.name for x in offers]
        return result

    def maintain(self, gid, uid, name, p, state, done, day):
        if state["lab_target"] or self.rules.current(self.rules.builds(), done):
            return "仍有工地在施工，请发送「惠惠共建」。"
        if p["cobuild_date"] == day:
            return "今天已共建或维护，明天再来吧。"
        points = max(1, self.rules.dcfg("cobuild_points", 100))
        self.db.update_player(gid, uid, name=name, cobuild_date=day)
        self.db.domain_add(gid, day, uid, points)
        self.growth.xp(gid, uid, 10)
        return f"维护完成，贡献 +{points}，经验 +10。发送「惠惠周常」查看目标。"

    def weekly(self, gid, uid, p, arg, monday, today):
        week = monday.isoformat()
        goal = max(1, self.rules.dcfg("weekly_goal", 500))
        total, mine = self.db.weekly_work(gid, uid, week, today.isoformat())
        claimed = p["weekly_claim"] == week
        if arg == "领取":
            if claimed:
                return "本周奖励已领取。"
            if total < goal or mine <= 0:
                return f"需要本周全群贡献达到 {goal}，且你有贡献。"
            self.db.update_player(gid, uid, weekly_claim=week, notes=p["notes"] + 4, flowers=p["flowers"] + 2,
                                  manuals=p["manuals"] + 1)
            return "本周建设奖励已领取，研习笔记 +4，花束 +2，性格手册 +1。"
        if arg:
            return "用法：惠惠周常 领取"
        return panel("本周建设任务", f"全群贡献 {int(total)}/{goal}", int(total * 100 / goal),
                     [(f"{week} 当周", [f"我的贡献 {mine:.1f} · " + ("已领取" if claimed else "未领取"),
                                     "共建、建筑工和维护均计入。达到目标后有贡献的玩家各领 4 本笔记、2 束花和 1 本性格手册。"]),
                      ("我的仓库", [stock(p), "周一零点刷新，过期不补领。"])],
                     "惠惠周常 领取 · 惠惠共建 · 满建后用惠惠维护")

    def museum(self, gid, done):
        totals = self.db.milestones(gid)
        tech = self.db.technologies(gid)
        team = self.db.domain_contrib(gid)
        points = sum(c["points"] for c in team)
        buildings = {b.key: b.title for b in self.rules.builds()}
        tz = self.economy.now().tzinfo
        records = []
        for key, ts in sorted(done.items(), key=lambda pair: (-pair[1], pair[0]))[:5]:
            title = buildings.get(key, f"惠惠研究院 LV.{key[-1]}" if key.startswith("lab") else key)
            records.append(f"{datetime.fromtimestamp(ts, tz):%Y-%m-%d}    {title} 落成")
        best = totals["best"]
        record = f"{best['day']} · {best['people']} 人合计 {best['score']} 点" if best else "暂无出战记录"
        sections = [("全群足迹", [f"{totals['players']} 位玩家 · 冒险 {totals['draws']} 次 · 派遣成功 {totals['success']} 次",
                              f"成就 {totals['medals']} 项次 · 完成科技 {len(tech)} 项 · 击败首领 {totals['clears']} 次"]),
                    ("远征最高纪录", [record]), ("最近落成", records),
                    ("累计贡献前三", [f"{(c['name'] or c['user_id'])[:16]}    {int(c['points'])}" for c in team[:3]]
                     or ["暂无贡献记录"])]
        caption, pct = prosperity(points, done, tech)
        return panel("惠惠纪念馆", caption, pct, sections, "惠惠领域 · 惠惠周常 · 惠惠远征", "UR")
