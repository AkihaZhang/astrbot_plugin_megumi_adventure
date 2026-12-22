"""研究院的科技树、人员和结算。施工与研发共用领域时钟，所有写入在调用方事务中完成。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .commands import card_id
from .gacha import Build

RESEARCHER = "研究员惠惠"
LAB_COSTS = (1000, 5000, 10000)
AUTO_RATES = (0, 15, 35, 55)
QUOTE_RATES = (0, 5, 10, 15)
SUMMON = ((0, 0), (2, 0), (2, 0.5), (3, 1))


@dataclass(frozen=True)
class Tech:
    family: str
    name: str
    level: int
    cost: int
    effect: str

    @property
    def key(self):
        return self.family if self.family in ("gift", "parallel") else f"{self.family}{self.level}"

    @property
    def title(self):
        return f"{self.name} LV.{self.level}"


def _tree():
    yield Tech("parallel", "建造共研", 1, 1000, "研究院升级时可以同时研发")
    yield Tech("gift", "惠惠派发", 1, 3000, "每人一只 SSR 研究员惠惠")
    for n in range(1, 4):
        sr, ssr = SUMMON[n]
        yield Tech("quote", "语录附带", n, 3000 * n, f"回复有 {QUOTE_RATES[n]}% 概率附语录")
        yield Tech("build", "自动建造", n, 2000 * n, f"每小时 +{AUTO_RATES[n]} 建造值")
        yield Tech("study", "自动研发", n, 3000 * n, f"每小时 +{AUTO_RATES[n]} 研发值")
        yield Tech("summon", "派遣唤惠", n, 2000 * n, f"带回时 SR +{sr:g}" + (f"、SSR +{ssr:g}" if ssr else "") + " 个百分点")


TREE = {t.key: t for t in _tree()}


def level(done, family):
    return max((i for i in range(1, 4) if f"{family}{i}" in done), default=0)


def dispatch_weights(weights: dict, done: set[str]) -> dict:
    """只从 R 份额中划拨，不开启权重为零的稀有度。"""
    sr, ssr = SUMMON[level(done, "summon")]
    total = sum(max(0, n) for n in weights.values())
    extra = {k: v * total / 100 if weights[k] > 0 else 0 for k, v in (("SR", sr), ("SSR", ssr))}
    if not sum(extra.values()) or weights["R"] <= 0:
        return weights
    ratio = min(1, weights["R"] / sum(extra.values()))
    result = weights.copy()
    for key, value in extra.items():
        result[key] += value * ratio
    result["R"] = max(0, result["R"] - sum(extra.values()) * ratio)
    return result


class Research:
    def __init__(self, db, cfg, give, xp, work):
        self.xp, self.work = xp, work
        self.db, self.cfg, self.give = db, cfg, give

    def project(self, n: int) -> Build:
        cost = max(1, self.cfg(f"cost_lab{n}", LAB_COSTS[n - 1]))
        return Build(f"lab{n}", "惠惠研究院", cost, level=n, requires=n, desc=f"解锁 {n} 级科技")

    def rate(self, card):
        base = card.stats.get("智力", 0) * max(0, self.cfg("per_intelligence", 1.0))
        if card.variant == RESEARCHER:
            base *= 1 + max(0, self.cfg("researcher_bonus", 50)) / 100
        return round(base, 2)

    def start_build(self, gid, state, action):
        built = self.db.domain_done(gid)
        n = level(built, "lab") + 1
        if state["lab_target"]:
            return "研究院正在施工，发送「惠惠共建」增加建造值。"
        if n > 3:
            return "惠惠研究院已满级。"
        if action == "建造" and n > 1:
            return "已经建成，发送「惠惠研究院 升级」开始升级。"
        if action == "升级" and n == 1:
            return "请先发送「惠惠研究院 建造」。"
        if f"base{n}" not in built:
            return f"需要主基地 LV.{n}。"
        if state["tech_key"] and "parallel" not in self.db.technologies(gid):
            return "科技研发中。请等当前项目完成，或先完成「建造共研」。"
        self.db.set_lab_build(gid, n, 0)
        project = self.project(n)
        return (f"{project.title} 开工！需要 {project.cost} 建造值。发送「惠惠共建」参与。"
                "建筑工暂时转到研究院，完工后原建筑接着建。")

    def complete(self, gid, tech, at, carry=0.0):
        released = self.db.finish_research(gid, tech.key, at, carry)
        line = f"研发完成！【{tech.title}】{tech.effect}。"
        if tech.key == "gift":
            n = sum(bool(self.give(gid, uid)) for uid in self.db.group_players(gid))
            line += f"已派发 {n} 只。新成员可发送「惠惠研究院」领取。"
        if released:
            line += f"{released} 只研发队员已返回。"
        return line

    def settle(self, gid, state, now_ts):
        """返回各时段的自动建造速率和科技公告。跨越完成点时按新旧两段速率分别计时。"""
        dt = now_ts - state["last_settle"]
        done = self.db.technologies(gid)
        build_rate = AUTO_RATES[level(done, "build")]
        periods = [(dt, build_rate)]
        tech = TREE.get(state["tech_key"])
        if not tech or dt <= 0:
            return periods, []
        staff = self.db.researchers(gid)
        rate = sum(self.rate(r["result"]) for r in staff) + AUTO_RATES[level(done, "study")]
        if rate <= 0:
            return periods, []
        left = max(0, tech.cost - state["tech_progress"])
        seconds = min(dt, left * 3600 / rate)
        for row in staff:
            earned = self.rate(row["result"]) * seconds / 3600
            self.db.update_megumi(row["id"], research_points=row["research_points"] + earned)
            if earned > 0:
                self.work(gid, row, state["last_settle"], state["last_settle"] + seconds)
        progress = state["tech_progress"] + rate * seconds / 3600
        if progress < tech.cost - 1e-7:
            self.db.set_research(gid, tech.key, progress)
            return periods, []
        line = self.complete(gid, tech, state["last_settle"] + math.ceil(seconds))
        if tech.family == "build":
            periods = [(seconds, build_rate), (dt - seconds, AUTO_RATES[tech.level])]
        return periods, [{"research": line}]

    def worker(self, gid, uid, action, arg, state):
        mine = self.db.list_user(gid, uid, limit=1, status="research")
        if action == "撤研":
            if not mine or (arg and card_id(arg) != mine[0]["id"]):
                return "你在本群没有这位研发队员。"
            row = mine[0]
            self.db.update_megumi(row["id"], status="idle", research_points=0)
            return f"#{row['id']} 已撤回，贡献了 {row['research_points']:.1f} 研发值。"
        if not state["tech_key"]:
            return "请先发送「惠惠研究 科技名」选定科技。"
        if mine:
            return f"你的研发名额已满，发送「惠惠撤研 #{mine[0]['id']}」撤回。"
        if not arg:
            idle = self.db.list_user(gid, uid, limit=0, status="idle")
            best = sorted(idle, key=lambda r: -self.rate(r["result"]))[:3]
            return "惠惠研发 #编号\n" + ("\n".join(
                f"#{r['id']} {r['result'].variant} · 每小时 +{self.rate(r['result']):g}" for r in best
            ) or "没有空闲惠惠。")
        i = card_id(arg)
        row = self.db.get_megumi(gid, i) if i else None
        if not row or row["user_id"] != uid or row["status"] != "idle":
            return "请选择自己在本群的空闲惠惠。用法：惠惠研发 #编号"
        self.db.update_megumi(i, status="research", research_points=0, work_since=state["last_settle"])
        return f"#{i} {row['result'].variant} 已进驻研究院，每小时 +{self.rate(row['result']):g} 研发值。"

    @staticmethod
    def _resolve(arg, done):
        match = re.fullmatch(r"(.+?)(?:\s*(?:[Ll][Vv]\.?)?\s*([123]))?", arg)
        if not match:
            return None
        return next((t for t in TREE.values() if t.name == match[1] and t.key not in done
                     and (not match[2] or t.level == int(match[2]))), None)

    @staticmethod
    def _blocked(tech, done, lab_level):
        if tech.level > lab_level:
            return f"需要研究院 LV.{tech.level}。"
        if tech.level > 1 and f"{tech.family}{tech.level - 1}" not in done:
            return f"请先完成【{tech.name} LV.{tech.level - 1}】。"
        return ""

    def ballot(self, gid, state):
        done = self.db.technologies(gid)
        lab_level = level(self.db.domain_done(gid), "lab")
        counts = self.db.tech_votes(gid)
        # 同票时按科技树顺序，与群友发消息的先后无关。
        options = [(t, counts[t.key]) for t in TREE.values()
                   if t.key in counts and t.key not in done and t.key != state["tech_key"]
                   and not self._blocked(t, done, lab_level)]
        return sorted(options, key=lambda entry: -entry[1])

    def vote(self, gid, uid, name, arg, state):
        done = self.db.technologies(gid)
        lines = []
        if arg == "取消":
            self.db.update_player(gid, uid, tech_vote="")
            lines.append("已撤回你的投票。")
        elif arg:
            choice = self._resolve(arg, done)
            if not choice:
                return "请从「惠惠研究院」的候选科技中选择。"
            if choice.key == state["tech_key"]:
                return "该项目已在研，请为下一项科技投票。"
            if reason := self._blocked(choice, done, level(self.db.domain_done(gid), "lab")):
                return reason
            self.db.update_player(gid, uid, name=name, tech_vote=choice.key)
            lines.append(f"已投给【{choice.title}】。")
        votes = self.ballot(gid, state)
        lines.append("下项研究投票 · 每人一票，可改投")
        lines += [f"{t.title} · {n} 票" for t, n in votes] or ["暂无投票。"]
        lines.append("惠惠投票 科技名 · 惠惠投票 取消")
        lines.append("研究院空闲时发送「惠惠共研」启动票数最高的项目，同票按科技树顺序。")
        return "\n".join(lines)

    def contribute(self, gid, uid, name, action, arg, state, now):
        day = now.date().isoformat()
        done = self.db.technologies(gid)
        if state["lab_target"] and "parallel" not in done:
            return "研究院正在升级，完成「建造共研」后才可同时研发。"
        tech = TREE.get(state["tech_key"])
        if action == "共研" and self.db.get_player(gid, uid, day)["research_date"] == day:
            return "你今天已经共研过了，明天再来吧。"
        votes = self.ballot(gid, state) if not tech else []
        if arg:
            selected = self._resolve(arg, done)
            if not selected:
                return "该科技已完成或名称无效，发送「惠惠研究院」查看可研发科技。"
            if tech and selected != tech:
                return f"【{tech.title}】研发中，完成后才能选择下一项。"
            if votes and votes[0][0] != selected:
                return f"投票领先的是【{votes[0][0].title}】，发送「惠惠投票」查看，或用「惠惠共研」启动。"
            tech = selected
        elif votes:
            tech = votes[0][0]
        elif not tech and not done and action == "共研":
            tech = TREE["parallel"]
        if not tech:
            return "请先发送「惠惠研究 科技名」，例如「惠惠研究 自动建造」。"
        if reason := self._blocked(tech, done, level(self.db.domain_done(gid), "lab")):
            return reason
        if not state["tech_key"]:
            self.db.clear_votes(gid)
        points = state["tech_progress"]
        if action == "研究":
            self.db.set_research(gid, tech.key, points)
            return f"在研【{tech.title}】{points:g}/{tech.cost}。发送「惠惠共研」或「惠惠研发 #编号」。"
        gain = max(1, self.cfg("daily_points", 100))
        self.db.update_player(gid, uid, name=name, research_date=day)
        self.xp(gid, uid, 5)
        points += gain
        line = f"你为【{tech.title}】贡献了 {gain} 研发值。"
        if points >= tech.cost - 1e-7:
            carry = min(999, max(0, points - tech.cost))
            return line + self.complete(gid, tech, int(now.timestamp()), carry)
        self.db.set_research(gid, tech.key, points)
        return line + f"当前进度 {points:.1f}/{tech.cost}。"

    def overview(self, gid, uid, state, today, news):
        n = level(self.db.domain_done(gid), "lab")
        done = self.db.technologies(gid)
        tech = TREE.get(state["tech_key"])
        sections = []
        data = {
            "kicker": "惠惠领域 · 群科技", "name": f"惠惠研究院 LV.{n}", "top": "SR",
            "caption": f"科技 {len(done)}/{len(TREE)}", "pct": int(100 * len(done) / len(TREE)),
            "sections": sections, "news": news, "foot": "惠惠帮助 养成",
        }
        if state["lab_target"]:
            project = self.project(state["lab_target"])
            caption = f"{project.title} {int(state['lab_progress'])}/{project.cost}"
            if tech:
                sections.append(("施工中", [f"{caption} · 惠惠共建"]))
            else:
                data.update(caption=f"施工中 · {caption}", pct=int(state["lab_progress"] * 100 / project.cost))
                sections.append(("施工", ["发送「惠惠共建」增加建造值。"]))
        elif n < 3:
            action = "升级" if n else "建造"
            sections.append((f"惠惠研究院 {action}", [
                f"需主基地 LV.{n + 1} 和 {self.project(n + 1).cost} 建造值。",
                "当前科技完成后可升级，研发「建造共研」可同时施工。" if tech and "parallel" not in done
                else "完工后恢复原建筑进度。"]))
        if not n:
            sections.append(("研发", ["建成后每人可派驻 1 只，按智力产出研发值。"]))
            return data
        if tech:
            staff = self.db.researchers(gid)
            rate = sum(self.rate(r["result"]) for r in staff) + AUTO_RATES[level(done, "study")]
            data.update(caption=f"研发中 · {tech.title} · {state['tech_progress']:.1f}/{tech.cost}",
                        pct=int(state["tech_progress"] * 100 / tech.cost))
            team = [f"当前产出 · {len(staff)} 只参与 · 每小时 +{rate:g} 研发值", f"完成后 · {tech.effect}"]
            mine = next((r for r in staff if r["user_id"] == uid), None)
            if mine:
                team.append(f"你的队员 #{mine['id']} {mine['result'].variant} · 惠惠撤研")
            sections.insert(0, ("当前项目", team))
        elif state["tech_progress"] and len(done) < len(TREE):
            sections.append(("结余", [f"下一个项目可继承 {state['tech_progress']:.1f} 研发值"]))
        if done:
            effects = [f"{t.title} · {t.effect}" for t in TREE.values() if t.key in done
                       and (t.family in ("gift", "parallel") or t.level == level(done, t.family))]
            sections.append((f"已生效 · 科技 {len(done)}/{len(TREE)}", effects))
        available = [f"{t.title} · {t.cost} · {t.effect}" for t in TREE.values()
                     if t.key not in done and t.level <= n and t != tech
                     and (t.level == 1 or f"{t.family}{t.level-1}" in done)]
        if available:
            waiting = tech or (state["lab_target"] and "parallel" not in done)
            sections.append(("候选科技" if waiting else "可研发科技 · 所需研发值", available))
        if state["lab_target"] and "parallel" not in done:
            data["foot"] = "施工期间暂停新项目 · 发送「惠惠共建」参与施工"
        elif tech or available:
            today_done = self.db.get_player(gid, uid, today)["research_date"] == today
            daily = "今日已完成" if today_done else f"每日 +{max(1, self.cfg('daily_points', 100))}"
            data["foot"] = f"惠惠研究 科技名 · 惠惠共研（{daily}） · 惠惠研发 #编号"
            votes = self.ballot(gid, state)
            if votes:
                sections.append(("下项研究 · 惠惠投票", [f"{t.title} · {count} 票" for t, count in votes]))
            elif not done and not tech:
                sections.append(("首次共研", ["直接发送「惠惠共研」将开启「建造共研」。"]))
        return data
