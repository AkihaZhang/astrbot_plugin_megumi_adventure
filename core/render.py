"""把 Reply 转成纯文字。图片模式渲染失败时也用这里兜底。"""

from __future__ import annotations

from .gacha import STAT_NAMES, TIERS, DrawResult
from .service import Reply
from .stars import stars

LINE = "━━━━━━━━━━"
TIER_MARK = {"R": "", "SR": " ✦", "SSR": " ✨", "UR": " 🌈"}


def _name(owner: str, title: str = "") -> str:
    return f"【{title}】{owner}" if title else owner


def _body(r: DrawResult) -> list[str]:
    lines = [
        f"稀有度：{r.tier}{TIER_MARK.get(r.tier, '')} · 强化：{r.level} {stars(r.rank)}",
        "  ".join(f"{k} {r.stats.get(k, 0)}" for k in STAT_NAMES),
    ]
    if r.personality:
        lines.append(f"性格：{r.personality}")
    if r.affection is not None:
        lines.append(f"好感度 {r.affection}%  胆量 {r.courage}%")
    if r.burst is not None:
        lines.append(f"潜能值 {r.burst}（{r.burst_tier}）")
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
    if d.get("spent") is not None:
        parts.append(f"花费 {d['spent']} 结晶，还剩 {d['crystals']}")
    if r.pity_triggered:
        parts.append("保底触发！")
    elif d.get("pity_left") is not None:
        parts.append(f"距保底 {d['pity_left']} 抽")
    if d.get("used_bonus"):
        parts.append(f"额外次数剩 {d['bonus_left']}")
    elif d.get("remaining") is not None:
        parts.append(f"今日剩余 {d['remaining']} 次")
    return " · ".join(parts)


def outcome_line(d: dict) -> str:
    """这一抽的结果：新获得 / 强化 / 满级转化结晶。"""
    r: DrawResult = d["result"]
    match d.get("outcome"):
        case "star":
            return f"专属星辉 +1，发送「惠惠升星 #{d['id']}」使用"
        case "enhance":
            unlocked = f"，解锁{'、'.join(d['unlocked'])}" if d.get("unlocked") else ""
            return f"⬆ 已经有她了，强化 {d['from_level']} → {r.level}：专属星辉已使用，五维各 +1（上限 10）{unlocked}"
        case "max":
            return f"她已经强化到满级 {r.level}，这次转化为 {d['gain']} 个惠惠结晶"
    return "📖 新图鉴！" if d.get("first") else ""


def draw_extras(d: dict) -> list[str]:
    out = []
    if d.get("fest_forced"):
        out.append("🎁 限定保底触发！")
    if line := outcome_line(d):
        out.append(line)
    if d.get("new_lore"):
        out.append(f"📜 解锁档案：{'、'.join(d['new_lore'])}（惠惠档案 {d['result'].variant.removesuffix('惠惠')}）")
    out += _ach_lines(d.get("achievements"))
    out += d.get("tasks") or []
    out += d.get("news") or []
    if d.get("tip"):
        out.append("💡 " + d["tip"])
    return out


def _draw(d: dict) -> str:
    r: DrawResult = d["result"]
    again = d.get("outcome") in ("enhance", "max", "star")
    if d.get("compact"):
        where = f"在【{d['region']}】" if d.get("region") else ""
        if d.get("outcome") == "enhance":
            state = f"强化 {d['from_level']}→{r.level}"
        elif d.get("outcome") == "max":
            state = f"已满级，+{d['gain']} 结晶"
        else:
            state = "专属星辉 +1" if d.get("outcome") == "star" else f"强化 {r.level}"
        line = f"{where}{'又遇到了' if again else '抓到了'} {r.tier}【{r.variant}】{_tags(r)}· {state} · {draw_footer(d)}"
        extra = [e for e in draw_extras(d) if not e.startswith(("⬆", "她已经强化到满级", "专属星辉 +1"))]
        return line + (" · " + "；".join(extra) if extra else "")
    if d.get("source"):
        where, verb = f"你在{d['source']}", "招募了"
    else:
        where = f"你在【{d['region']}】" if d.get("region") else "你从惠惠大陆"
        verb = "又遇到了" if again else "抓到了"
    out = [f"{where}{verb} {r.tier}【{r.variant}】！{_tags(r)}", LINE, *_body(r), LINE]
    if r.line:
        out.append(f"「{r.line}」")
    out.append(draw_footer(d))
    out += draw_extras(d)
    return "\n".join(out)


MARK = {"R": "", "SR": "✦", "SSR": "✨", "UR": "🌈"}


def multi_note(it: dict) -> str:
    match it.get("outcome"):
        case "star":
            return "专属星辉 +1"
        case "enhance":
            return f"强化→{it['level']}"
        case "max":
            return f"满级 +{it['gain']}结晶"
    return "新！" if it["first"] else "新获得"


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
    if it.get("gift"):
        tags.append("收集器赠送")
    return f"（{'·'.join(tags)}）" if tags else ""


def multi_summary(d: dict) -> list[str]:
    c = d["counts"]
    out = [" ".join(f"{t}×{c.get(t, 0)}" for t in reversed(TIERS) if t != "UR" or c.get(t))
           + f" · 新图鉴 {d['new_dex']} · 强化 {d.get('enhanced', 0)} 次" + (f" · 结晶 +{d['gain']}" if d["gain"] else "")]
    if d.get("lore"):
        names = [lo["variant"].removesuffix("惠惠") + (f"×{len(lo['fields'])}" if len(lo["fields"]) > 1 else "")
                 for lo in d["lore"]]
        total = sum(len(lo["fields"]) for lo in d["lore"])
        out.append(f"📜 解锁 {total} 段档案：{'、'.join(names)}（发送「惠惠档案 变体名」查看）")
    out += _ach_lines(d.get("achievements"))
    out += d.get("tasks") or []
    out += d.get("news") or []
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
    if d.get("extra"):
        head = f"惠惠大陆十连 +{d['extra']}！（惠惠收集器多送 {d['extra']} 抽）"
    out = [f"🎉 {head}", LINE]
    for it in d["items"]:
        mark = MARK.get(it["tier"], "")
        out.append(f"[{it['tier']}{mark}] {it['variant']}{_multi_tags(it)} {multi_note(it)} #{it['id']}")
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
    out.extend(d.get("growth", []))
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
        out.append(f"【{it['field']}】" + (it["text"] if it["unlocked"] else f"🔒 强化到 {it['need']} 解锁"))
    return out


def _archive(d: dict) -> str:
    out = [f"📜 惠惠档案 · {d.get('tier', '')}【{d['variant']}】", f"你的她强化到过的最高等级：{d['best']}"]
    out += _lore_lines(d["items"])
    locked = [it for it in d["items"] if not it["unlocked"]]
    if locked:
        out.append(f"把她强化到 {locked[0]['need']}（查看「惠惠星辉」了解升星方法），就能解锁下一段档案。")
    return "\n".join(out)


def _collection(d: dict) -> str:
    if not d["total"]:
        return "你还没有惠惠，发送「惠惠大陆大冒险」出发吧！"
    summary = " / ".join(f"{t} ×{d['counts'].get(t, 0)}" for t in reversed(TIERS))
    out = [f"{_name(d['owner'], d['title'])} 的惠惠（共 {d['total']} 只）", summary, LINE]
    for it in d["items"]:
        labels = " · ".join(filter(None, (it["marks"], it["status"])))
        status = f"  [{labels}]" if labels else ""
        out.append(f"#{it['id']} [{it['tier']}·{it['level']}] {it['variant']}{status}")
        out.append("  ".join(f"{k} {it['stats'][k]}" for k in d["stat_names"]))
    out.append(f"{d['page_info']} · {d['hint']}")
    return "\n".join(out)


def _dex(d: dict) -> str:
    out = [f"{d['owner']} 的惠惠图鉴", f"常驻：{d['got']}/{d['all']}", LINE]
    for g in d.get("groups") or [{"region": "", "items": d["regular"]}]:
        marks = "  ".join(("✅" if v["owned"] else "⬜") + v["short"] + ("" if v.get("tier", "R") == "R" else f"[{v['tier']}]")
                          for v in g["items"])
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
        out.append(f"{i}. {_name(r['name'] or r['user_id'], r['title'])}  SSR {r['ssr']} 种"
                   f"  图鉴 {r['kinds']}  满强化 {r['maxed']}")
    return "\n".join(out)


def _bag(d: dict) -> str:
    out = [f"{_name(d['owner'], d['title'])} 的背包", LINE,
           f"惠惠结晶：{d['crystals']}",
           "今日剩余：" + ("不限" if d["remaining"] is None else f"{d['remaining']} 次") + f" · 额外次数：{d['bonus']}",
           f"今日兑换：{d['exchange']}（{d['exchange_cost']} 结晶/次）",
           f"今日对决：{d['duel']} · 派遣中：{d['dispatch']}",
           f"大陆探索：{d.get('explore', '-')} 个区域"]
    if d.get("starlight"):
        out.append(d["starlight"] + " · 惠惠星辉")
    if d["pity_left"] is not None:
        out.append(f"距保底：{d['pity_left']} 抽（必出 SSR 或 UR）")
    if d["wish"]:
        out.append(f"心愿：{d['wish']}（下一抽实现）")
    if d.get("cobuild"):
        out.append(f"惠惠共建：{d['cobuild']}" + (f" · 建筑工 {d['building']} 只" if d.get("building") else ""))
    if d.get("tavern"):
        out.append(f"惠惠酒馆：{d['tavern']}")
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
    out = [*d.get("news", []), "冒险归来！", LINE]
    for e in d["events"]:
        mark = "✅" if e["success"] else "❌"
        extra = "，额外次数 +1" if e["extra"] else ""
        where = f"【{e['region']}】" if e.get("region") else ""
        harvest = "，丰收日翻倍" if e.get("harvest") else ""
        detail = " · 紧急救援" if e.get("rescue") else ""
        if e.get("bond_up"):
            detail += " · 羁绊 +1" if e["bond"] < 100 else " · 羁绊已满，解锁羁绊之证"
        out.append(f"{mark} {where}#{e['id']} {e['line']}（+{e['gain']} 结晶{harvest}{extra}{detail}）")
    out.append(LINE)
    out.append(f"共获得 {d['crystals']} 个结晶" + (f"、{d['draws']} 次额外冒险" if d["draws"] else ""))
    if d.get("domain_note"):
        out.append(f"🏗 {d['domain_note']}")
    if d["still_out"]:
        out.append(f"还有 {d['still_out']} 只在冒险中")
    for f in d.get("finds") or []:
        if f.get("kind") == "find" or f.get("outcome") == "star":
            out.append(find_line(f))
            continue
        if f.get("outcome") == "enhance":
            out.append(f"🌌 在极点又见到了传说中的 UR【{f['variant']}】，#{f['id']} 强化到了 {f['level']}！")
        elif f.get("outcome") == "max":
            out.append(f"🌌 在极点又见到了传说中的 UR【{f['variant']}】，她已满级，带回 {f['gain']} 个结晶")
        else:
            out.append(f"🌌 在极点发现了传说中的 UR【{f['variant']}】！她跟着回来了（#{f['id']}）")
    for name in d.get("unlocked") or []:
        out.append(f"🗺 新区域解锁：【{name}】")
    out += _ach_lines(d.get("achievements"))
    if d.get("redispatch"):
        out.extend(["原路线再派遣", *d["redispatch"]])
    return "\n".join(out)


def find_line(f: dict) -> str:
    """派遣冒险带回来的惠惠。"""
    who = f"#{f['by_id']} {f['by']}" + (f"在【{f['region']}】" if f.get("region") else "")
    match f.get("outcome"):
        case "star":
            return f"{who}又遇到了{f['variant']}，专属星辉 +1"
        case "enhance":
            return f"🎒 {who}又遇到了 {f['tier']}【{f['variant']}】，#{f['id']} 强化到了 {f['level']}！"
        case "max":
            return f"🎒 {who}又遇到了 {f['tier']}【{f['variant']}】，她已满级，换成 {f['gain']} 个结晶"
    return (f"🎒 {who}遇到了 {f['tier']}【{f['variant']}】，带她一起回来了！（#{f['id']}"
            + ("，新图鉴" if f.get("first") else "") + "）")


def _duel(d: dict) -> str:
    a, b = d["attacker"], d["defender"]

    def side(s: dict) -> str:
        notes = f"（{'，'.join(s['notes'])}）" if s["notes"] else ""
        return f"{s['owner']} 的 #{s['id']} {s['variant']}[{s['tier']}·{s['level']}]  战力 {s['power']}{notes}"

    out = ["⚔ 惠惠对决", LINE, side(a), "VS", side(b), LINE]
    if d["winner"] is None:
        out.append("平局，挑战者 +1 结晶，防守方今日奖励已领完。" if d.get("defense_capped") else "势均力敌，平局！双方各得 1 个结晶。")
    else:
        w = a if d["winner"] == "attacker" else b
        if d.get("bully"):
            out.append(f"{w['owner']} 的{w['variant']}获胜！不过对手实力差距太大，这次没有结晶奖励。")
        elif d.get("defense_capped"):
            out.append(f"{w['owner']} 防守成功，今日防守奖励已领完，本次计入胜场。")
        else:
            out.append(f"{w['owner']} 的{w['variant']}获胜！获得 {d['reward']} 个结晶。")
    out += _ach_lines(d.get("achievements"))
    out += d.get("tasks") or []
    return "\n".join(out)


def _report(d: dict) -> str:
    out = [f"📜 惠惠大陆日报 {d['day']}", LINE,
           f"昨日共 {d['players']} 人冒险 {d['total']} 次"]
    if d["ssr"]:
        out.append("SSR 出货：" + "、".join(
            f"{s['name']}（{'UR ' if s['tier'] == 'UR' else ''}{s['variant']}"
            + (f"×{s['n']}" if s.get("n", 1) > 1 else "") + "）" for s in d["ssr"]))
    else:
        out.append("昨日无人出 SSR")
    if d.get("maxed"):
        out.append("⬆ 强化到 SSS：" + "、".join(f"{s['name']}（{s['variant']}）" for s in d["maxed"]))
    if d["lucky"]:
        u = d["lucky"]
        out.append(f"🌟 欧皇：{u['name']}（SSR×{u['SSR']} SR×{u['SR']}）")
    if d["unlucky"]:
        u = d["unlucky"]
        out.append(f"🌧 非酋：{u['name']}（{u['n']} 抽没出 SSR）")
    if d.get("today_event"):
        out.append(f"🌾 今日丰收日：【{d['today_event']}】，派遣去那里结晶翻倍")
    if d.get("domain"):
        out.append("🏗 " + d["domain"].replace("惠惠领域：", "惠惠领域昨日：", 1))
    return "\n".join(out)


DOMAIN_MARK = {"done": "✅", "current": "🔨", "todo": "🔒"}


def _domain(d: dict) -> str:
    head = f"🏰 本群惠惠领域" + (f" · {d['base']}" if d["base"] else "")
    out = list(d.get("news") or [])
    if out:
        out.append(LINE)
    out += [head, d["prosperity"], f"已建成 {d['done']}/{d['total']} · 建筑工 {d['workers']} 只 · 每小时 +{d['rate']:g} 建造值", LINE]
    c = d["current"]
    if c:
        out.append(f"正在建造：{c['title']} {c['progress']}/{c['cost']}（{c['pct']}%）")
        out.append(f"建成后：{c['effect']}")
        out.append(f"按当前速度约 {c['eta']}后建成" if c["eta"] else "还没有建筑工，全靠大家每天共建")
        out.append(LINE)
    out.append("惠惠扩建 · 惠惠自动建造 · 惠惠周常" if c else "惠惠维护 · 惠惠周常 · 惠惠纪念馆")
    for b in d["buildings"]:
        out.append(f"{DOMAIN_MARK[b['state']]} {b['title']} — {b['effect']}")
    if d.get("upcoming"):
        out.append("接下来：" + " → ".join(d["upcoming"]))
    if d["bonuses"]:
        out.append(LINE)
        out.append("全群加成：" + " · ".join(d["bonuses"]))
    out.append(LINE)
    if d["slots"]:
        mine = "  ".join(f"#{m['id']} {m['variant']}（每小时 +{m['rate']:g}）" for m in d["mine"]) or "无"
        out.append(f"你的建筑工 {len(d['mine'])}/{d['slots']}：{mine}")
    activity = "共建" if c else "维护"
    hint = "已完成" if d["cobuilt"] else f"还没做（发送「惠惠{activity}」）"
    out.append(f"今日{activity}：{hint} · 你累计贡献 {d['my_points']}")
    if d["rows"]:
        out.append("贡献榜：" + "  ".join(f"{i}. {r['name']} {r['points']}" for i, r in enumerate(d["rows"], 1)))
    return "\n".join(out)


TAVERN_STATE = {"new": "🆕", "enhance": "⬆", "max": "⛔", "sold": "✔"}


def tavern_foot(d: dict) -> str:
    if d["free_left"]:
        refresh = f"今天还能免费刷新 {d['free_left']}/{d['free_total']} 次"
    else:
        refresh = f"免费刷新用完了，再刷新 {d['refresh_cost']} 结晶（原价每次翻倍）"
    return f"{refresh} · 你有 {d['crystals']} 个结晶"


def _tavern(d: dict) -> str:
    out = [f"🍺 惠惠酒馆 LV.{d['level']} · {d['owner']}"]
    if d.get("headline"):
        out.append(d["headline"])
    out.append(LINE)
    for it in d["items"]:
        excl = "·酒馆专属" if it["exclusive"] else ""
        price = "" if it["state"] == "sold" else f" {it['price']} 结晶"
        out.append(f"{it['no']}. [{it['tier']}{excl}] {it['variant']}{price} {TAVERN_STATE[it['state']]}{it['note']}")
    out.append(LINE)
    out.append(tavern_foot(d))
    out.append(f"每个栏位：{d['rates']}")
    if d.get("exclusive"):
        out.append(f"酒馆专属：{d['exclusive']}")
    out.append("招募：惠惠招募 栏位号 · 换一批：惠惠酒馆刷新")
    return "\n".join(out)


def _map(d: dict) -> str:
    out = [f"惠惠大陆地图 · {d['owner']} 已探索 {d['open_count']}/{d['total']}",
           f"累计派遣成功 {d['success']} 次", LINE]
    for r in sorted(d["regions"], key=lambda r: r["unlock"]):
        state = "✅" if r["open"] else f"🔒{r['unlock']}"
        homes = f" · 故乡：{'、'.join(r['homes'])}" if r["homes"] else ""
        ev = " 🌾丰收日" if r.get("event") else ""
        out.append(f"{state} {r['name']}{ev}（看重{r['focus']}，奖励×{r['mult']:g}）{homes}")
    if d.get("dispatches"):
        out.extend([LINE, *d["dispatches"]])
    if d["next"]:
        out.append(LINE)
        out.append(f"再成功派遣 {d['next']['need']} 次解锁【{d['next']['name']}】")
    out.append("派遣：惠惠派遣 #编号 区域名")
    return "\n".join(out)


HELP_LINE = "━━━━━━━━━━"
HELP_SECTIONS = {
    "抽卡": """抽卡与收集
惠惠大陆大冒险 — 抓一只惠惠
惠惠十连 / 惠惠连抽 [次数] — 连抽可指定 1~10 次
我的惠惠 [条件] [页码] / 惠惠图鉴 / 惠惠排行
我的惠惠 智力 — 直接看五维，按智力从高到低排序
我的惠惠 SSR 空闲 战力 2 — 筛选后按战力排序
惠惠锁定 #编号 / 惠惠解锁 #编号 — 保护她免被分解、赠送和重铸
惠惠收藏 #编号 / 惠惠取消收藏 #编号 — 默认优先展示
惠惠详情 #编号 — 五维、立绘、专长与档案
惠惠立绘 #编号 — 单独发图，方便保存
惠惠档案 变体名 — 她的设定（按强化等级解锁）
惠惠背包 — 结晶、次数、心愿
━━━━━━━━━━
稀有度 R / SR / SSR / UR：每种惠惠固定
强化 A → S → SS → SSS：重复相遇默认自动升星，
五维各 +1，依次解锁性格、好感度、潜能值和档案""",
    "结晶": """惠惠结晶玩法
惠惠流水 [页码] — 今日收入、支出与历史明细
惠惠兑换 [次数] — 结晶换额外冒险，每次可兑换 1~20 次
惠惠许愿 变体名 — 下一抽必出她
惠惠重铸 #编号 — 生成候选五维，原值保留
惠惠分解 #编号 — SSR 或强化 SS 及以上需在末尾加「确认」""",
    "冒险": """冒险与社交
惠惠地图 — 区域进度、丰收日和在外伙伴的位置
惠惠派遣 #编号 [区域] / 惠惠收获（成功有机会带回惠惠）
惠惠派遣推荐 / 惠惠自动派遣 — 预览路线 / 派空闲惠惠出发
惠惠派遣状态 — 查看剩余时间
惠惠一键收获 [再派遣] — 加「再派遣」才按原路线出发
惠惠对决 @某人 [#编号]
惠惠赠送 #编号 @某人
惠惠任务 — 每日任务进度
惠惠成就 / 惠惠称号 名称
惠惠日报 — 昨日出货""",
    "讨伐": """世界 BOSS · 每周一零点换新
惠惠BOSS / 惠惠讨伐榜 — 查看弱点、剩余生命和本群排名
惠惠讨伐 — 自动选择最多 3 只空闲伙伴，直接出战
惠惠讨伐 #1 #2 #3 — 指定 1 至 3 只，战斗结束立即归队
弱点对应的属性越高，伤害越高。羁绊和稀有度也有加成。
每天默认 3 次。个人贡献分档发结晶，通关时参战者另得结晶，全群玩家获得额外抽数。""",
    "星迹": """伙伴星迹 · A / S / SS / SSS 对应零至三星
惠惠星辉 — 查看专属星辉、万能碎片、免费重铸
惠惠自动升星 开启 / 关闭 — 设置下次重复相遇的处理方式
惠惠升星 #编号 — 消耗 1 枚专属星辉，末尾加「万能」改用碎片
惠惠星迹 #编号 / 惠惠资质 #编号 [页码] — 查看星迹和候选
惠惠资质列表 [页码] — 查看所有待选伙伴
惠惠继承 #编号 [候选号] — 用所选候选替换当前值
惠惠保留 #编号 [候选号] — 保留原值，丢弃这份候选
惠惠重铸 #编号 / 惠惠性格重塑 #编号 / 惠惠潜能开发 #编号
生成候选时收费，R / SR / SSR / UR 分别为 3 / 8 / 20 / 40 结晶。""",
    "养成": """研究院与伙伴养成
惠惠主页 [@某人] — 等级、收集进度与称号
惠惠互动 #编号 / 惠惠送礼 #编号 — 每只每天各一次，送礼优先用花束，默认 2 结晶
惠惠详情 #编号 — 查看羁绊、技能与档案
惠惠台词 #编号 — 回看初见、闲聊与已解锁的羁绊台词
惠惠研究院 [建造/升级] — 查看本群科技或开工
惠惠研究 科技名 — 选定全群项目，如「惠惠研究 自动研发」
惠惠投票 [科技名/取消] — 查看票数、投票或撤票
惠惠共研 — 每人每天一次，增加研发值
惠惠研发 [#编号] — 查看推荐或派驻一只空闲伙伴
惠惠撤研 — 撤回自己的队员，保留科技进度""",
    "领域": """惠惠领域（全群一起建，建成后全群加成）
惠惠共建 — 每天一次，给正在建的建筑添砖加瓦
惠惠领域 — 建筑进度、加成和贡献榜
惠惠扩建 [建筑名] — 提前开工，详见「惠惠帮助 经营」
惠惠建造 #编号 — 派惠惠当建筑工（按力量每小时出力）
惠惠收工 #编号 — 叫建筑工回来
惠惠研究院 建造 — 主基地 LV.1 开放，详见「惠惠帮助 养成」
惠惠酒馆 — 酒馆建成后，花结晶招募来投奔的惠惠
惠惠招募 栏位号 / 惠惠酒馆刷新 — 招募 / 换一批""",
    "经营": """领域经营 · 一群一座城
惠惠扩建 [建筑名] — 列出建筑或提前建一座，如「惠惠扩建 农场」
惠惠自动建造 — 按每小时产量，一次补齐空缺建筑工
惠惠农场 [收获] — 查看收成或领取花束和研习笔记
惠惠学院 [#编号] — 查看伙伴专长和学习费用
惠惠研习 #编号 — 用笔记学一级，讨伐和远征获得加成
惠惠神秘商店 / 惠惠购买 商品名 — 每周换货，每款每人限购一次
惠惠远征 [#编号] — 查看全群进度或派一只空闲伙伴接力
惠惠纪念馆 — 领域里程碑与贡献记录
惠惠维护 — 常规建筑满建后代替每日共建
惠惠周常 [领取] — 查看本周建设任务或领取奖励""",
    "管理": """管理员指令
惠惠管理 开启|关闭|状态
惠惠管理 发放次数|发放结晶 数量 @某人
惠惠管理 重置次数 @某人 / 删除 #编号
惠惠管理 统计 — 本群数据 / 测速 — 出图耗时
惠惠管理 玩家 @某人 — 查看本群伙伴和今日记录
惠惠管理 流水 [页码] @某人 — 查看本群结晶变动
惠惠管理 概率模拟 [次数] — 独立模拟连续单抽
惠惠管理 性能 — 仅 AstrBot 管理员，查看耗时和数据库大小
惠惠管理 自检 / 惠惠管理 备份 — 仅 AstrBot 管理员
惠惠管理 更新公告 [版本号] — 在本群发更新公告""",
}
HELP_ALIASES = {"立绘": "抽卡", "收藏": "抽卡", "锁定": "抽卡", "流水": "结晶", "收集": "抽卡", "十连": "抽卡", "强化": "抽卡", "稀有度": "抽卡",
                "兑换": "结晶", "许愿": "结晶", "派遣": "冒险", "对决": "冒险", "任务": "冒险", "成就": "冒险",
                "共建": "领域", "建造": "领域", "酒馆": "领域", "管理员": "管理"}
HELP_ALIASES.update(dict.fromkeys(("扩建", "自动建造", "农场", "学院", "研习", "神秘商店", "购买", "远征",
                                   "远征基地", "纪念馆", "维护", "周常"), "经营"))
HELP_ALIASES.update(dict.fromkeys(("投票", "台词", "研究院", "研究", "科技", "共研", "研发", "互动", "送礼", "主页", "羁绊", "等级"), "养成"))
HELP_ALIASES.update(dict.fromkeys(("BOSS", "boss", "首领", "世界BOSS", "讨伐榜"), "讨伐"))
HELP_ALIASES.update(dict.fromkeys(("星辉", "资质", "升星", "重铸", "继承", "潜能", "性格"), "星迹"))
HELP_INDEX = """惠惠大陆大冒险 指令
惠惠大陆大冒险 — 抓一只惠惠 · 惠惠十连 — 抽十只
我的惠惠 / 惠惠背包 — 看看收获
惠惠共建 — 每天一次，全群一起建惠惠领域
━━━━━━━━━━
惠惠帮助 讨伐 — 每周世界 BOSS、队伍与奖励
惠惠帮助 抽卡 — 抽卡、收藏、锁定、图鉴和强化
惠惠帮助 结晶 — 流水、兑换、许愿、重铸、分解
惠惠帮助 冒险 — 派遣、对决、赠送、任务、成就
惠惠帮助 领域 — 共建、建筑工、酒馆
惠惠帮助 经营 — 农场、学院、商店、远征、周常
惠惠帮助 星迹 — 资质继承、升星、重铸保护
惠惠帮助 养成 — 研究院、羁绊、冒险等级
惠惠帮助 管理 — 管理员指令
惠惠帮助 全部 — 一次看完"""
HELP = "惠惠大陆大冒险 指令\n" + "\n".join(f"{HELP_LINE}\n{t}" for t in HELP_SECTIONS.values())


def help_text(topic: str = "") -> str:
    """「惠惠帮助」只给目录；「惠惠帮助 领域」这样给某一类的详细指令。"""
    topic = topic.strip()
    if topic in ("全部", "所有", "完整"):
        return HELP
    topic = HELP_ALIASES.get(topic, topic)
    return HELP_SECTIONS.get(topic, HELP_INDEX)


def to_text(reply: Reply) -> str:
    d = reply.data
    match reply.kind:
        case "profile" | "research" | "boss" | "voices" | "town":
            lines = [*d["news"], d["kicker"], d["name"], d["caption"]]
            for title, rows in d["sections"]:
                lines.extend([f"【{title}】", *rows])
            return "\n".join([*lines, LINE, d["foot"]])
        case "quote":
            return f"\n惠惠语录 · {d['variant']}「{d['line']}」"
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
        case "tavern":
            return _tavern(d)
        case "domain":
            return _domain(d)
        case "archive":
            return _archive(d)
        case "multi":
            return _multi(d)
        case "help":
            return help_text(str(d.get("topic", "")) if isinstance(d, dict) else "")
    return str(d)
