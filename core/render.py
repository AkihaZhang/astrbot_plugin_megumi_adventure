"""把 Reply 转成纯文字。图片模式渲染失败时也用这里兜底。"""

from __future__ import annotations

from .gacha import RARITIES, STAT_NAMES, DrawResult
from .service import Reply

LINE = "━━━━━━━━━━"
RARITY_MARK = {"A": "", "S": " ✦", "SS": " ✦✦", "SSS": " ✨"}


def _name(owner: str, title: str = "") -> str:
    return f"【{title}】{owner}" if title else owner


def _body(r: DrawResult) -> list[str]:
    lines = [
        f"评级：{r.rarity}{RARITY_MARK.get(r.rarity, '')}",
        "  ".join(f"{k} {r.stats.get(k, 0)}" for k in STAT_NAMES),
    ]
    if r.personality:
        lines.append(f"性格：{r.personality}")
    if r.affection is not None:
        lines.append(f"好感度 {r.affection}%  胆量 {r.courage}%")
    if r.burst is not None:
        lines.append(f"爆裂值 {r.burst}（{r.burst_tier}）")
    return lines


def _tags(r: DrawResult) -> str:
    tags = []
    if r.hidden:
        tags.append("隐藏款")
    if r.festival:
        tags.append(r.festival)
    if r.wished:
        tags.append("心愿达成")
    return f"（{' · '.join(tags)}）" if tags else ""


def _ach_lines(achs: list[dict]) -> list[str]:
    return [f"🏅 解锁成就【{a['name']}】{a['desc']}，奖励 {a['reward']} 结晶" for a in achs or []]


def draw_footer(d: dict) -> str:
    r: DrawResult = d["result"]
    parts = [f"#{d['id']}"]
    if r.pity_triggered:
        parts.append("保底触发！")
    elif d.get("pity_left") is not None:
        parts.append(f"距保底 {d['pity_left']} 抽")
    if d.get("used_bonus"):
        parts.append(f"额外次数剩 {d['bonus_left']}")
    elif d.get("remaining") is not None:
        parts.append(f"今日剩余 {d['remaining']} 次")
    return " · ".join(parts)


def draw_extras(d: dict) -> list[str]:
    out = []
    if d.get("fest_forced"):
        out.append("🎁 限定保底触发！")
    if d.get("first"):
        out.append("📖 新图鉴！")
    elif d.get("gain"):
        out.append(f"已经有她了，转化为 {d['gain']} 个惠惠结晶")
    if d.get("new_lore"):
        out.append(f"📜 解锁档案：{'、'.join(d['new_lore'])}（惠惠档案 {d['result'].variant.removesuffix('惠惠')}）")
    out += _ach_lines(d.get("achievements"))
    out += d.get("tasks") or []
    if d.get("tip"):
        out.append("💡 " + d["tip"])
    return out


def _draw(d: dict) -> str:
    r: DrawResult = d["result"]
    if d.get("compact"):
        stats = " ".join(f"{k[0]}{r.stats.get(k, 0)}" for k in STAT_NAMES)
        where = f"在【{d['region']}】" if d.get("region") else ""
        line = f"{where}抓到了【{r.variant}】{_tags(r)}A · {stats} · {draw_footer(d)}"
        extra = draw_extras(d)
        return line + (" · " + "；".join(extra) if extra else "")
    where = f"你在【{d['region']}】" if d.get("region") else "你从惠惠大陆"
    out = [f"{where}抓到了【{r.variant}】！{_tags(r)}", LINE, *_body(r), LINE]
    if r.line:
        out.append(f"「{r.line}」")
    out.append(draw_footer(d))
    out += draw_extras(d)
    return "\n".join(out)


MARK = {"A": "", "S": "✦", "SS": "✦✦", "SSS": "✨"}


def _multi_tags(it: dict) -> str:
    tags = []
    if it["hidden"]:
        tags.append("隐藏款")
    if it["festival"]:
        tags.append(it["festival"])
    if it["wished"]:
        tags.append("心愿")
    if it["pity"]:
        tags.append("保底")
    if it["fest_forced"]:
        tags.append("限定保底")
    if it["ten_guard"]:
        tags.append("十连保底")
    return f"（{'·'.join(tags)}）" if tags else ""


def multi_summary(d: dict) -> list[str]:
    c = d["counts"]
    out = [" ".join(f"{r}×{c.get(r, 0)}" for r in reversed(RARITIES))
           + f" · 新图鉴 {d['new_dex']} · 结晶 +{d['gain']}"]
    if d.get("lore"):
        names = [lo["variant"].removesuffix("惠惠") + (f"×{len(lo['fields'])}" if len(lo["fields"]) > 1 else "")
                 for lo in d["lore"]]
        total = sum(len(lo["fields"]) for lo in d["lore"])
        out.append(f"📜 解锁 {total} 段档案：{'、'.join(names)}（发送「惠惠档案 变体名」查看）")
    out += _ach_lines(d.get("achievements"))
    out += d.get("tasks") or []
    foot = []
    if d.get("pity_left") is not None:
        foot.append(f"距保底 {d['pity_left']} 抽")
    if d.get("fest_left") is not None:
        foot.append(f"距限定保底 {d['fest_left']} 抽")
    if d.get("remaining") is not None:
        foot.append(f"今日剩余 {max(d['remaining'], 0)} 次")
    if d.get("bonus_left"):
        foot.append(f"额外次数 {d['bonus_left']}")
    if foot:
        out.append(" · ".join(foot))
    if d.get("tip"):
        out.append("💡 " + d["tip"])
    return out


def _multi(d: dict) -> str:
    head = "惠惠大陆十连！" if d["ten"] else f"惠惠大陆 {d['n']} 连！"
    out = [f"🎉 {head}", LINE]
    for it in d["items"]:
        mark = MARK.get(it["rarity"], "")
        note = " 新！" if it["first"] else (f" +{it['gain']}结晶" if it["gain"] else "")
        out.append(f"[{it['rarity']}{mark}] {it['variant']}{_multi_tags(it)}{note} #{it['id']}")
    out.append(LINE)
    out += multi_summary(d)
    return "\n".join(out)


def _detail(d: dict) -> str:
    r: DrawResult = d["result"]
    out = []
    if d.get("headline"):
        out.append(d["headline"])
    out.append(f"#{d['id']}【{r.variant}】{_tags(r)}")
    out.append(f"主人：{d['owner']}" + (f" · 故乡：{d['region']}" if d.get("region") else "")
               + (f" · {d['status']}" if d.get("status") else ""))
    out += [LINE, *_body(r)]
    if r.line:
        out += [LINE, f"「{r.line}」"]
    out += _lore_lines(d.get("lore"))
    out += _ach_lines(d.get("achievements"))
    return "\n".join(out)


def _lore_lines(items: list[dict] | None) -> list[str]:
    if not items:
        return []
    out = [LINE + " 档案"]
    for it in items:
        out.append(f"【{it['field']}】" + (it["text"] if it["unlocked"] else f"🔒 {it['need']} 级解锁"))
    return out


def _archive(d: dict) -> str:
    out = [f"📜 惠惠档案 ·【{d['variant']}】", f"你见过的最高评级：{d['best']}"]
    out += _lore_lines(d["items"])
    locked = [it for it in d["items"] if not it["unlocked"]]
    if locked:
        out.append(f"抓到 {locked[0]['need']} 级的她，就能解锁下一段档案。")
    return "\n".join(out)


def _collection(d: dict) -> str:
    if not d["total"]:
        return "你还没有惠惠，发送「惠惠大陆大冒险」出发吧！"
    summary = " / ".join(f"{r} ×{d['counts'].get(r, 0)}" for r in reversed(RARITIES))
    out = [f"{_name(d['owner'], d['title'])} 的惠惠（共 {d['total']} 只）", summary, LINE]
    for it in d["items"]:
        status = f"  [{it['status']}]" if it["status"] else ""
        out.append(f"#{it['id']} [{it['rarity']}] {it['variant']}{status}")
    if d["total"] > len(d["items"]):
        out.append(f"……仅显示评级最高的 {len(d['items'])} 只")
    out.append("「惠惠详情 #编号」看属性 ·「惠惠背包」看结晶")
    return "\n".join(out)


def _dex(d: dict) -> str:
    out = [f"{d['owner']} 的惠惠图鉴", f"常驻：{d['got']}/{d['all']}", LINE]
    for g in d.get("groups") or [{"region": "", "items": d["regular"]}]:
        marks = "  ".join(("✅" if v["owned"] else "⬜") + v["short"] for v in g["items"])
        done = "🏆" if g.get("done") else ""
        out.append(f"{done}{g['region']}：{marks}" if g["region"] else marks)
    if d["festivals"]:
        out.append(LINE)
        for f in d["festivals"]:
            out.append(f"{f['name']}：" + "  ".join(
                ("✅" if v["owned"] else "⬜") + v["name"] for v in f["items"]))
    if d["hidden"]:
        out.append("隐藏款：" + "  ".join(("✅" if v["owned"] else "⬜") + v["name"] for v in d["hidden"]))
    return "\n".join(out)


def _ranking(d: dict) -> str:
    if not d["rows"]:
        return "本群还没有人抓到惠惠。"
    out = ["惠惠大陆冒险排行", LINE]
    for i, r in enumerate(d["rows"], 1):
        out.append(f"{i}. {_name(r['name'] or r['user_id'], r['title'])}  SSS×{r['sss']}"
                   f"  图鉴 {r['kinds']}  持有 {r['total']}")
    return "\n".join(out)


def _bag(d: dict) -> str:
    out = [f"{_name(d['owner'], d['title'])} 的背包", LINE,
           f"惠惠结晶：{d['crystals']}",
           "今日剩余：" + ("不限" if d["remaining"] is None else f"{d['remaining']} 次") + f" · 额外次数：{d['bonus']}",
           f"今日兑换：{d['exchange']}（{d['exchange_cost']} 结晶/次）",
           f"今日对决：{d['duel']} · 派遣中：{d['dispatch']}",
           f"大陆探索：{d.get('explore', '-')} 个区域"]
    if d["pity_left"] is not None:
        out.append(f"距保底：{d['pity_left']} 抽")
    if d["wish"]:
        out.append(f"心愿：{d['wish']}（下一抽实现）")
    return "\n".join(out)


def _achievements(d: dict) -> str:
    done = sum(1 for a in d["items"] if a["done"])
    out = [f"{d['owner']} 的成就 {done}/{len(d['items'])}"
           + (f" · 佩戴中【{d['title']}】" if d["title"] else ""), LINE]
    for a in d["items"]:
        out.append(f"{'🏅' if a['done'] else '🔒'} {a['name']} — {a['desc']}（{a['reward']} 结晶）")
    out.append("发送「惠惠称号 名称」佩戴已解锁的称号")
    return "\n".join(out)


def _harvest(d: dict) -> str:
    out = ["冒险归来！", LINE]
    for e in d["events"]:
        mark = "✅" if e["success"] else "❌"
        extra = "，额外次数 +1" if e["extra"] else ""
        where = f"【{e['region']}】" if e.get("region") else ""
        harvest = "，丰收日翻倍" if e.get("harvest") else ""
        out.append(f"{mark} {where}#{e['id']} {e['line']}（+{e['gain']} 结晶{harvest}{extra}）")
    out.append(LINE)
    out.append(f"共获得 {d['crystals']} 个结晶" + (f"、{d['draws']} 次额外冒险" if d["draws"] else ""))
    if d["still_out"]:
        out.append(f"还有 {d['still_out']} 只在冒险中")
    for f in d.get("finds") or []:
        out.append(f"🌌 在极点发现了传说中的【{f['variant']}】！她跟着回来了（#{f['id']}）")
    for name in d.get("unlocked") or []:
        out.append(f"🗺 新区域解锁：【{name}】")
    out += _ach_lines(d.get("achievements"))
    return "\n".join(out)


def _duel(d: dict) -> str:
    a, b = d["attacker"], d["defender"]

    def side(s: dict) -> str:
        notes = f"（{'，'.join(s['notes'])}）" if s["notes"] else ""
        return f"{s['owner']} 的 #{s['id']} {s['variant']}[{s['rarity']}]  战力 {s['power']}{notes}"

    out = ["⚔ 惠惠对决", LINE, side(a), "VS", side(b), LINE]
    if d["winner"] is None:
        out.append("势均力敌，平局！双方各得 1 个结晶。")
    else:
        w = a if d["winner"] == "attacker" else b
        if d.get("bully"):
            out.append(f"{w['owner']} 的{w['variant']}获胜！不过对手实力差距太大，这次没有结晶奖励。")
        else:
            out.append(f"{w['owner']} 的{w['variant']}获胜！获得 {d['reward']} 个结晶。")
    out += _ach_lines(d.get("achievements"))
    out += d.get("tasks") or []
    return "\n".join(out)


def _report(d: dict) -> str:
    out = [f"📜 惠惠大陆日报 {d['day']}", LINE,
           f"昨日共 {d['players']} 人冒险 {d['total']} 次"]
    if d["sss"]:
        out.append("SSS 出货：" + "、".join(f"{s['name']}（{s['variant']}）" for s in d["sss"]))
    else:
        out.append("昨日无人出 SSS")
    if d["lucky"]:
        u = d["lucky"]
        out.append(f"🌟 欧皇：{u['name']}（SSS×{u['SSS']} SS×{u['SS']}）")
    if d["unlucky"]:
        u = d["unlucky"]
        out.append(f"🌧 非酋：{u['name']}（{u['n']} 抽没出 SS 以上）")
    if d.get("today_event"):
        out.append(f"🌾 今日丰收日：【{d['today_event']}】，派遣去那里结晶翻倍")
    return "\n".join(out)


def _map(d: dict) -> str:
    out = [f"惠惠大陆地图 · {d['owner']} 已探索 {d['open_count']}/{d['total']}",
           f"累计派遣成功 {d['success']} 次", LINE]
    for r in sorted(d["regions"], key=lambda r: r["unlock"]):
        state = "✅" if r["open"] else f"🔒{r['unlock']}"
        homes = f" · 故乡：{'、'.join(r['homes'])}" if r["homes"] else ""
        ev = " 🌾丰收日" if r.get("event") else ""
        out.append(f"{state} {r['name']}{ev}（看重{r['focus']}，奖励×{r['mult']:g}）{homes}")
    if d["next"]:
        out.append(LINE)
        out.append(f"再成功派遣 {d['next']['need']} 次解锁【{d['next']['name']}】")
    out.append("派遣：惠惠派遣 #编号 区域名")
    return "\n".join(out)


HELP = """惠惠大陆大冒险 指令
━━━━━━━━━━
惠惠大陆大冒险 — 抓一只惠惠
惠惠十连 / 惠惠连抽 [次数] — 一次抽多只
我的惠惠 / 惠惠图鉴 / 惠惠排行
惠惠详情 #编号 — 查看任意一只
惠惠档案 变体名 — 她的设定（按评级解锁）
惠惠背包 — 结晶、次数、心愿
━━━━━━━━━━
惠惠结晶玩法
惠惠兑换 [次数] — 结晶换额外冒险
惠惠许愿 变体名 — 下一抽必出她
惠惠重铸 #编号 — 重新随机属性
惠惠分解 #编号 — 换成结晶
━━━━━━━━━━
惠惠地图 — 区域与探索进度
惠惠派遣 #编号 [区域] / 惠惠收获
惠惠对决 @某人 [#编号]
惠惠赠送 #编号 @某人
惠惠任务 — 每日任务进度
惠惠成就 / 惠惠称号 名称
惠惠日报 — 昨日出货
━━━━━━━━━━
管理员：惠惠管理 开启|关闭|状态
惠惠管理 发放次数|发放结晶 数量 @某人
惠惠管理 重置次数 @某人 / 删除 #编号
惠惠管理 统计 — 本群数据 / 测速 — 出图耗时"""


def to_text(reply: Reply) -> str:
    d = reply.data
    match reply.kind:
        case "msg":
            return d["text"]
        case "draw":
            return _draw(d)
        case "detail":
            return _detail(d)
        case "collection":
            return _collection(d)
        case "dex":
            return _dex(d)
        case "ranking":
            return _ranking(d)
        case "bag":
            return _bag(d)
        case "achievements":
            return _achievements(d)
        case "harvest":
            return _harvest(d)
        case "duel":
            return _duel(d)
        case "report":
            return _report(d)
        case "map":
            return _map(d)
        case "archive":
            return _archive(d)
        case "multi":
            return _multi(d)
        case "help":
            return HELP
    return str(d)
