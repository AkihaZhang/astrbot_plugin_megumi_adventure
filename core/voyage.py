"""接力远征。记下出战时的分数，达到节点时同一事务内给全队补齐奖励。"""
from . import academy, stars
from .commands import card_id

ROUTES = (
    ("山口抢修", "力量", "暴雨冲垮了木桥。把上游漂下来的木料运回桥头。"),
    ("倒写的路标", "智力", "古道上有人故意把路标刻反了。找出商队失踪前的最后一站。"),
    ("灯塔换班", "速度", "雾要来了。赶在第一艘渔船进港前把灯油送到岬角。"),
    ("风雪夜归", "体力", "循着雪地里的小蹄印，把走散的羊群带回山脚。"),
    ("午夜剧场", "魅力", "巡演的马车陷在了泥里。上台替演员们撑过开场吧。"),
)


def stage(count, total):
    if count >= 3 and total >= 70:
        return 2
    return int(count >= 2 and total >= 30)


class Voyage:
    def __init__(self, db, economy):
        self.db, self.economy = db, economy

    def run(self, gid, uid, name, arg, today):
        day = today.isoformat()
        title, stat, intro = ROUTES[today.toordinal() % len(ROUTES)]
        team = self.db.voyage_team(gid, day)
        total = sum(m["score"] for m in team.values())
        reached = stage(len(team), total)
        news = []
        if arg:
            i = card_id(arg)
            if uid in team or any(m["draw_id"] == i for m in team.values()):
                return "今天你或这只伙伴已出战。发送「惠惠远征」查看进度。"
            row = self.db.get_megumi(gid, i) if i else None
            if not row or row["user_id"] != uid or row["status"] != "idle":
                return "请指定自己在本群的空闲伙伴。用法：惠惠远征 #编号"
            card = row["result"]
            extra = academy.bonus(row, stat)
            star_bonus = int(card.rank >= 1)
            score = 10 + card.stats.get(stat, 0) + extra + star_bonus
            self.db.update_player(gid, uid, name=name)
            self.db.voyage_add(gid, day, uid, row, score)
            team = self.db.voyage_team(gid, day)
            total += score
            current = stage(len(team), total)
            news.append(f"#{i} {card.variant} 推进 {score} 点（专长 +{extra}，星迹 +{star_bonus}），已归队。")
            if stars.weekly(self.db, gid, uid, today, "远征"):
                news.append("远征出勤 · 万能星辉碎片 +1")
            # 老队员只补本次跨过的档位，新队员从零开始计算。
            recipients = team if current > reached else (uid,)
            for user in recipients:
                before = 0 if user == uid else reached
                if before < 1 <= current:
                    p = self.db.get_player(gid, user, day)
                    self.db.update_player(gid, user, flowers=p["flowers"] + 1)
                if before < 2 <= current:
                    self.economy.change(gid, user, 3, "接力远征通关")
            if current > reached:
                news.append("全队奖励已发放，后来加入的伙伴也能领到。")
            reached = current
        rows = [f"{(m['name'] or user)[:12]} · {m['variant']}  +{m['score']}"
                for user, m in list(team.items())[:5]]
        mine = f"你已贡献 {team[uid]['score']} 点" if uid in team else "你今天还没出战"
        return {
            "kicker": f"全群接力远征 · {day}", "name": title, "top": "SSR", "news": news,
            "caption": f"队伍 {len(team)} 人    合计 {total} 点    已达成 {reached}/2", "pct": min(100, total * 100 // 70),
            "sections": [("今日路线", [intro, f"推荐 {stat} · 得分为 10 + {stat} + 学院专长加成，一星起再 +1", "每周第 1、3、5 天出战各得一片万能星辉碎片。"]),
                         ("队伍奖励", [("已达成" if reached else "进行中") + " · 2 人且 30 点，每人 1 束花",
                                   ("已达成" if reached == 2 else "未达成") + " · 3 人且 70 点，每人再得 3 结晶"]),
                         ("贡献前五", rows or ["今天的小队还缺一位领路人。"]),
                         ("我的进度", [mine + " · 每人每天限一只，零点刷新"])],
            "foot": "惠惠远征 #编号 · 我的惠惠 空闲 · 惠惠学院",
        }
