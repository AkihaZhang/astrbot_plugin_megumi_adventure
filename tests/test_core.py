"""核心逻辑测试，不需要 AstrBot。在插件目录下运行：

    python3 -m unittest discover -s tests
"""

import json
import random
import re
import sqlite3
import sys
import tempfile
import unittest
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import cards, notice, render  # noqa: E402
from core.gacha import GachaEngine, Templates, burst_tier  # noqa: E402
from core.service import MegumiService, Reply  # noqa: E402
from core.storage import Storage  # noqa: E402

T = Templates.load(ROOT / "resources" / "templates.json")
TZ = timezone(timedelta(hours=8))
NORMAL_DAY = date(2026, 11, 30)
XMAS = date(2026, 12, 24)
ONLY = {t: {k: (1 if k == t else 0) for k in ("R", "SR", "SSR")} for t in ("R", "SR", "SSR")}


class GachaTest(unittest.TestCase):
    def test_templates(self):
        self.assertEqual(len(T.variants), 29)
        allv = T.all_variants()
        names = [v.name for v in allv]
        self.assertEqual(len(names), len(set(names)), "变体名重复")
        for v in allv:
            self.assertTrue(v.lines, f"{v.name} 缺台词")
        self.assertEqual(len(T.hidden), 2)
        self.assertEqual(Counter(v.tier for v in T.variants), {"R": 13, "SR": 10, "SSR": 6})
        self.assertTrue(all(v.tier == "UR" for v in T.hidden))
        self.assertTrue(all(v.tier in ("R", "SR", "SSR") for v in T.all_festival_variants()))
        for p in T.personalities:
            self.assertIn(p, T.dispatch_events, f"性格 {p} 缺派遣事件")

    def test_tier_distribution(self):
        eng = GachaEngine(T, pity_threshold=0, rng=random.Random(1))
        n = 100_000
        c = Counter(eng.roll_tier(0)[0] for _ in range(n))
        for t, expect in {"R": 0.835, "SR": 0.15, "SSR": 0.015}.items():
            self.assertAlmostEqual(c[t] / n, expect, delta=0.01, msg=t)

    def test_weights_fallback(self):
        eng = GachaEngine(T, weights={"R": 0, "SR": 0, "SSR": 0})
        self.assertEqual(eng.weights["R"], 83.5)

    def test_pity(self):
        eng = GachaEngine(T, weights=ONLY["R"], pity_threshold=50, hidden_rate=0, rng=random.Random(2))
        pity = 0
        for i in range(1, 50):
            r = eng.draw(pity, NORMAL_DAY)
            self.assertEqual(r.tier, "R", i)
            pity = eng.next_pity(pity, r)
        r = eng.draw(pity, NORMAL_DAY)
        self.assertEqual((r.tier, r.pity_triggered), ("SSR", True))

    def test_pity_resets_on_any_ssr(self):
        """不管是保底出的、自己抽出的 SSR，还是隐藏款 UR，计数都清零；R/SR 继续累加。"""
        eng = GachaEngine(T, pity_threshold=50, hidden_rate=0, rng=random.Random(4))
        for tier, expected in (("R", 31), ("SR", 31), ("SSR", 0), ("UR", 0)):
            v = next(x for x in T.variants if x.tier == tier) if tier != "UR" else T.hidden[0]
            self.assertEqual(eng.next_pity(30, eng.build(v)), expected, tier)
        lucky = GachaEngine(T, weights=ONLY["SSR"], pity_threshold=50, hidden_rate=0, rng=random.Random(5))
        r = lucky.draw(30, NORMAL_DAY)
        self.assertEqual((r.tier, r.pity_triggered, lucky.next_pity(30, r)), ("SSR", False, 0))

    def test_new_draw_ranges(self):
        """新伙伴 Lv.1，天赋独立随机，直接获得性格。"""
        rng = random.Random(3)
        for tier in ("R", "SR", "SSR"):
            eng = GachaEngine(T, weights=ONLY[tier], pity_threshold=0, hidden_rate=0, rng=rng)
            for _ in range(300):
                r = eng.draw(0, NORMAL_DAY)
                self.assertEqual((r.tier, r.level), (tier, "A"))
                self.assertEqual(T.find(r.variant).tier, tier)
                self.assertEqual(r.lv, 1)
                for v in r.stats.values():
                    self.assertTrue(1 <= v <= 10)
                self.assertIn(r.personality, T.personalities)
                self.assertIsNone(r.affection)
                self.assertIsNone(r.burst)

    def test_evolution_traits_are_permanent(self):
        eng = GachaEngine(T, rng=random.Random(8))
        r = eng.build(T.find("魔女"))
        old = r.stats.copy()
        for xp in (760, 3430):
            r.xp = xp
            self.assertTrue(eng.unlock_traits(r))
            self.assertEqual(r.stats, old)
            self.assertFalse(eng.unlock_traits(r))
        self.assertIsNotNone(r.affection)
        self.assertIsNotNone(r.burst)
        self.assertFalse(r.maxed)
        r.xp = 11880
        self.assertTrue(r.maxed)

    def test_hidden_and_wish_and_reroll(self):
        eng = GachaEngine(T, weights=ONLY["R"], hidden_rate=1.0, rng=random.Random(4))
        r = eng.draw(0, NORMAL_DAY)
        self.assertTrue(r.hidden)
        self.assertEqual((r.tier, r.level), ("UR", "A"))
        eng = GachaEngine(T, hidden_rate=0, rng=random.Random(4))
        wish = T.find("龙女")
        r = eng.draw(0, NORMAL_DAY, wish=wish)
        self.assertEqual((r.variant, r.wished, r.tier), ("龙女惠惠", True, "SSR"))
        r.xp = 1200
        new = eng.reroll(r)
        self.assertEqual((new.variant, new.tier, new.xp), (r.variant, "SSR", 1200))
        self.assertIsNotNone(new.personality)
        self.assertIsNone(T.find("不存在"))
        self.assertNotIn(T.find("圣诞"), T.wishable(NORMAL_DAY))
        self.assertIn(T.find("圣诞"), T.wishable(XMAS))
        self.assertNotIn(T.hidden[0], T.wishable(XMAS))

    def test_festival_pool(self):
        eng = GachaEngine(T, festival_rate=1.0, rng=random.Random(5))
        self.assertEqual(eng.pick_variant("SR", XMAS).name, "圣诞树惠惠")  # 限定按自己的稀有度 UP
        self.assertEqual(eng.pick_variant("SSR", XMAS).name, "圣诞惠惠")
        self.assertIsNone(eng.pick_variant("R", XMAS).festival)  # 这一档没有限定
        self.assertIsNone(eng.pick_variant("SSR", NORMAL_DAY).festival)
        self.assertIn(eng.pick_festival(XMAS).name, {"圣诞树惠惠", "圣诞惠惠"})
        self.assertIsNone(eng.pick_festival(NORMAL_DAY))
        self.assertTrue(T.festivals[2].active(date(2026, 11, 7)))   # 万圣节 10/15–11/07
        self.assertFalse(T.festivals[2].active(date(2026, 11, 8)))
        self.assertTrue(T.festivals[0].active(date(2026, 12, 1)))   # 圣诞 12/01–12/31

    def test_old_template_compatibility_and_current_species_guide(self):
        """兼容 2.x 模板的 bonus 字段，手册与实际生效的种族值一致。"""
        from core import partners
        for v in T.all_variants():
            self.assertEqual(sum(v.bonus.values()), 4 if v.hidden else 2, v.name)
            for k, n in v.bonus.items():
                self.assertIn(k, ("力量", "智力", "体力", "速度", "魅力"), v.name)
                self.assertTrue(-2 <= n <= 3, f"{v.name} {k} {n}")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("docs/guide.md#变体稀有度与属性倾向", readme)
        guide = (ROOT / "docs" / "guide.md").read_text(encoding="utf-8")
        for v in T.all_variants():
            stats = " | ".join(map(str, partners.species(v.name, 0).values()))
            self.assertIn(f"| {v.name} | {v.tier} | {stats} |", guide, "游戏手册种族值有误")

    def test_species_uses_specialty_instead_of_weighting_talent(self):
        sword = T.find("剑士")
        self.assertEqual(sword.bonus, {"力量": 2, "速度": 1, "智力": -1})
        eng = GachaEngine(T, pity_threshold=0, hidden_rate=0, rng=random.Random(9))
        smart, strong = [], []
        for _ in range(2000):
            r = eng.draw(0, NORMAL_DAY, wish=sword)
            self.assertGreaterEqual(min(r.stats.values()), 1)
            smart.append(r.stats["智力"])
            strong.append(r.stats["力量"])
        self.assertEqual(set(smart), set(range(1, 11)))
        self.assertEqual(set(strong), set(range(1, 11)))
        self.assertAlmostEqual(sum(strong)/len(strong), sum(smart)/len(smart), delta=0.3)
        self.assertGreater(r.species["力量"], r.species["智力"])

    def test_burst_tier(self):
        self.assertEqual(burst_tier(1), "微弱")
        self.assertEqual(burst_tier(50), "充盈")
        self.assertEqual(burst_tier(100), "⭐极致")


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 30, 12, 0, tzinfo=TZ)
        self.m = 1000.0

    def now(self):
        return self.t

    def mono(self):
        return self.m

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)
        self.m += seconds


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Storage(Path(self.tmp.name) / "t.db")
        self.cfg = {"cooldown_seconds": 0, "hidden_rate": 0, "festival_rate": 0, "group_rate_per_minute": 0}
        self.clock = Clock()
        self.svc = MegumiService(self.db, T, lambda k, d: self.cfg.get(k, d),
                                 self.clock.now, self.clock.mono, random.Random(7))

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def draw(self, uid="u1", gid="g1"):
        return self.svc.draw(gid, uid, "玩家" + uid)

    def player(self, uid="u1", gid="g1"):
        return self.db.get_player(gid, uid, self.svc.today())

    def test_draw_limit_bonus_and_groups(self):
        self.cfg["daily_limit"] = 5
        for _ in range(5):
            self.assertEqual(self.draw().kind, "draw")
        r = self.draw()
        self.assertEqual(r.kind, "msg")
        self.assertIn("用完", r.data["text"])
        self.db.add_bonus_draws("g1", "u1", 1)
        r = self.draw()
        self.assertTrue(r.data["used_bonus"])
        self.assertEqual(self.player()["bonus_draws"], 0)
        self.assertEqual(self.draw("u1", "g2").kind, "draw")  # 其他群不受影响
        self.clock.advance(86400)
        self.assertEqual(self.draw().kind, "draw")  # 跨天重置

    def test_duplicates_stack_per_variant_without_automatic_crystals(self):
        self.cfg.update(daily_limit=0, rate_r=1, rate_sr=0, rate_ssr=0, pity_threshold=0, daily_tasks=False)
        owners, duplicates = {}, Counter()
        for _ in range(200):
            d = self.draw().data
            r = d["result"]
            if r.variant in owners:
                self.assertEqual(d["outcome"], "letter")
                self.assertEqual(owners[r.variant], (d["id"], r.stats, r.personality))
                duplicates[r.variant] += 1
            else:
                self.assertEqual(d["outcome"], "new")
                owners[r.variant] = (d["id"], r.stats, r.personality)
        held = self.db.list_user("g1", "u1", limit=0)
        self.assertEqual(len(held), len(owners))
        self.assertEqual(self.db.starlight("g1", "u1"), duplicates)
        self.assertGreater(sum(duplicates.values()), 150)
        ach_reward = sum(a.reward for a in self.svc.all_achs if a.key in self.db.achievements("g1", "u1"))
        self.assertEqual(self.player()["crystals"], ach_reward)
        # 每一抽都记在抽卡记录里
        self.assertEqual(len(self.db.day_draws("g1", self.svc.today())), 200)

    def test_cooldown_and_group_rate(self):
        self.cfg.update(cooldown_seconds=10, group_rate_per_minute=3, daily_limit=0)
        self.assertEqual(self.draw().kind, "draw")
        self.assertIn("秒后", self.draw().data["text"])
        self.draw("u2"), self.draw("u3")
        self.assertIn("忙不过来", self.draw("u4").data["text"])
        self.clock.advance(61)
        self.assertEqual(self.draw("u4").kind, "draw")

    def test_exchange_wish_reroll_decompose(self):
        self.db.add_crystals("g1", "u1", 300)
        r = self.svc.exchange("g1", "u1", 2)
        self.assertIn("获得 2 次", r.data["text"])
        self.assertEqual(self.player()["bonus_draws"], 2)
        self.assertIn("最多兑换", self.svc.exchange("g1", "u1", 4).data["text"])
        self.assertIn("龙女惠惠", self.svc.wish("g1", "u1", "龙女").data["text"])
        self.assertIn("已经许愿", self.svc.wish("g1", "u1", "猫娘").data["text"])
        self.assertIn("不能许愿", self.svc.wish("g2", "u1", "爆裂女神").data["text"])
        d = self.draw().data
        self.assertEqual(d["result"].variant, "龙女惠惠")
        self.assertTrue(d["result"].wished)
        self.assertEqual(self.player()["wish"], "")
        before = self.player()["crystals"]
        self.svc.partner("g1", "u1", "换取", "天赋果")
        rr = self.svc.reroll("g1", "u1", d["id"])
        self.assertEqual(rr.kind, "profile")
        self.assertLess(self.player()["crystals"], before)
        self.assertIn("没有编号", self.svc.reroll("g1", "u2", d["id"]).data["text"])
        r = self.svc.decompose("g1", "u1", d["id"], confirmed=False)
        self.assertIn("确认", r.data["text"])  # 龙女是 SSR，分解要确认
        r = self.svc.decompose("g1", "u1", d["id"], confirmed=True)
        self.assertIn("化作了", r.data["text"])
        self.assertIsNone(self.db.get_megumi("g1", d["id"]))
        self.assertIn("龙女惠惠", self.db.dex("g1", "u1"))  # 分解不影响图鉴

    def test_dispatch_and_harvest(self):
        self.cfg.update(dispatch_hours=4, dispatch_max=1)
        a, b = self.draw().data["id"], self.draw().data["id"]
        self.assertIn("出发前往", self.svc.dispatch("g1", "u1", a).data["text"])
        self.assertIn("最多同时派遣", self.svc.dispatch("g1", "u1", b).data["text"])
        self.assertIn("冒险中", self.svc.reroll("g1", "u1", a).data["text"])
        self.assertIn("还没有惠惠归来", self.svc.harvest("g1", "u1").data["text"])
        self.assertIn("冒险中", render.to_text(self.svc.collection("g1", "u1", "x")))
        self.clock.advance(4 * 3600 + 1)
        before = self.player()["crystals"]
        h = self.svc.harvest("g1", "u1")
        self.assertEqual(h.kind, "harvest")
        self.assertEqual(len(h.data["events"]), 1)
        self.assertEqual(self.player()["crystals"], before + h.data["crystals"])
        self.assertEqual(self.player()["dispatch_done"], 1)
        self.assertEqual(self.db.get_megumi("g1", a)["status"], "idle")
        self.assertIn("没有正在冒险", self.svc.harvest("g1", "u1").data["text"])

    def test_duel_and_gift(self):
        self.cfg.update(duel_daily=2, duel_weak_ratio=0)
        self.assertIn("没有能出战", self.svc.duel("g1", "u1", "a", "u2").data["text"])
        self.draw("u1"), self.draw("u2"), self.draw("u3")
        self.assertIn("不能和自己", self.svc.duel("g1", "u1", "a", "u1").data["text"])
        r = self.svc.duel("g1", "u1", "a", "u2")
        self.assertEqual(r.kind, "duel")
        self.assertEqual(r.mention, ["u2"])  # 结果会 @ 被挑战的人
        self.assertIn(r.data["winner"], ("attacker", "defender", None))
        self.assertIn("挑战过", self.svc.duel("g1", "u1", "a", "u2").data["text"])  # 同一对手每天一次
        self.assertEqual(self.svc.duel("g1", "u1", "a", "u3").kind, "duel")
        self.assertIn("用完", self.svc.duel("g1", "u1", "a", "u4").data["text"])
        self.clock.advance(86400)
        self.assertEqual(self.svc.duel("g1", "u1", "a", "u2").kind, "duel")  # 第二天可以再挑战

    def test_duel_bully_no_reward(self):
        self.cfg.update(daily_limit=0, rate_r=0, rate_sr=0, rate_ssr=1)
        big = self.draw("u1").data
        r = big["result"]
        r.stats = {k: 10 for k in r.stats}  # 大号满属性 SSR
        self.db.update_megumi(big["id"], result=r, partner_xp=11880)
        self.cfg.update(rate_r=1, rate_ssr=0, pity_threshold=0)
        self.draw("u2")  # 小号 R
        self.cfg.update(duel_daily=0)
        # 同一对手每天只能一次，用不同日期反复挑战同一个小号
        wins = 0
        for _ in range(20):
            before = self.player("u1")["crystals"]
            r = self.svc.duel("g1", "u1", "a", "u2")
            if r.data.get("winner") == "attacker":
                wins += 1
                self.assertTrue(r.data["bully"])
                self.assertEqual(self.player("u1")["crystals"], before)
                self.assertIn("没有结晶奖励", render.to_text(r))
            self.clock.advance(86400)
        self.assertGreater(wins, 0)
        self.assertEqual(self.player("u1")["duel_wins"], 0)  # 碾压局不计胜场

    def test_gift_limit_and_decompose_lock(self):
        self.cfg.update(daily_limit=0, gift_daily=3, gift_lock_days=7)
        ids = [self.draw("u1").data["id"] for _ in range(4)]
        for i in ids[:3]:
            r = self.svc.gift("g1", "u1", i, "u2")
            self.assertIn("送给了", r.data["text"])
            self.assertEqual(r.mention, ["u2"])
        self.assertIn("最多赠送", self.svc.gift("g1", "u1", ids[3], "u2").data["text"])
        self.assertIn("才能分解", self.svc.decompose("g1", "u2", ids[0], True).data["text"])
        self.clock.advance(7 * 86400 + 1)
        self.assertIn("化作了", self.svc.decompose("g1", "u2", ids[0], True).data["text"])
        self.assertIn("送给了", self.svc.gift("g1", "u1", ids[3], "u2").data["text"])  # 跨天重置
        own = self.draw("u2").data["id"]
        self.assertIn("化作了", self.svc.decompose("g1", "u2", own, True).data["text"])  # 自己抽的不受限

    def test_newbie_tip(self):
        d = self.draw().data
        self.assertTrue(d["tip"])
        self.assertIn("惠惠帮助", render.to_text(Reply("draw", d)))
        self.assertEqual(self.draw().data["tip"], "")

    def test_regions_data(self):
        self.assertEqual(len(T.regions), 14)
        self.assertEqual(len({r.key for r in T.regions}), 14)
        self.assertTrue(T.unlocked_regions(0))
        for r in T.regions:
            self.assertTrue(0 < r.x < 786 and 0 < r.y < 743, r.name)
            self.assertIn(r.focus, ("力量", "智力", "体力", "速度", "魅力"))
            self.assertTrue(r.success and r.fail, r.name)
        for v in T.all_variants():
            self.assertIsNotNone(T.region(v.region), f"{v.name} 的故乡 {v.region} 不存在")
        self.assertEqual(T.region("惠惠大陆魔法区").key, "magic")
        self.assertEqual(T.region("龙巢").key, "dragon")
        self.assertTrue(all(v.region == "惠惠极点" for v in T.hidden))
        self.assertEqual(T.region("惠惠魔法区").key, "magic")
        self.assertIsNone(T.region("惠惠"))
        short = ["门户区", "核心区", "魔法区", "现代区", "海湾", "灯塔岬", "聚辱山脉", "落星坡", "心之泉",
                 "霜冻领域", "月牙谷", "爆裂荒原", "龙巢", "极点"]
        for r in T.regions:
            self.assertIn("惠惠", r.name, "地名必须带有惠惠")
            for line in r.success + r.fail:  # 台词里出现的地名也要是带惠惠的全名
                for sname in short:
                    for m in re.finditer(sname, line):
                        self.assertIn("惠惠", line[max(0, m.start() - 6):m.start()], f"{r.name}: {line}")

    def _force_dispatch_success(self):
        self.svc.dispatch_rate = lambda r, region=None, bonus=0: 1.0

    def test_region_dispatch_and_unlock(self):
        self.cfg.update(daily_limit=0, dispatch_max=5, dispatch_hours=1)
        a = self.draw().data["id"]
        self.assertIn("没有「火星」", self.svc.dispatch("g1", "u1", a, "火星").data["text"])
        self.assertIn("还没解锁", self.svc.dispatch("g1", "u1", a, "魔法区").data["text"])
        self.assertIn("【惠惠大陆核心区】", self.svc.dispatch("g1", "u1", a, "核心区").data["text"])
        self.assertIn("惠惠大陆核心区 · 冒险中", render.to_text(self.svc.collection("g1", "u1", "x")))
        self.db.update_player("g1", "u1", dispatch_success=2)
        self._force_dispatch_success()
        self.clock.advance(3601)
        h = self.svc.harvest("g1", "u1")
        self.assertEqual(h.data["events"][0]["region"], "惠惠大陆核心区")
        self.assertEqual(self.player()["dispatch_success"], 3)
        self.assertEqual(set(h.data["unlocked"]), {"惠惠大陆魔法区", "惠惠大陆现代区"})
        self.assertIn("新区域解锁", render.to_text(h))
        self.assertIn("【惠惠大陆魔法区】", self.svc.dispatch("g1", "u1", a, "魔法区").data["text"])

    def test_default_region_is_home_when_unlocked(self):
        self.cfg.update(daily_limit=0, dispatch_max=5)
        self.db.add_crystals("g1", "u1", 200)
        self.svc.wish("g1", "u1", "魔女")
        a = self.draw().data["id"]  # 魔女，故乡魔法区（未解锁）
        self.assertIn("【惠惠大陆北部门户区】", self.svc.dispatch("g1", "u1", a).data["text"])
        self.draw()
        self.db.update_megumi(a, status="idle", dispatch_end=0)
        self.db.update_player("g1", "u1", dispatch_success=3)
        r = self.svc.dispatch("g1", "u1", a).data["text"]
        self.assertIn("【惠惠大陆魔法区】", r)
        self.assertIn("回到故乡", r)

    def test_pole_finds_hidden(self):
        self.cfg.update(daily_limit=0, pole_hidden_rate=100, dispatch_hours=1)
        a = self.draw().data["id"]
        self.db.update_player("g1", "u1", dispatch_success=30)
        self._force_dispatch_success()
        self.assertIn("【惠惠极点】", self.svc.dispatch("g1", "u1", a, "极点").data["text"])
        self.clock.advance(3601)
        h = self.svc.harvest("g1", "u1")
        self.assertEqual(len(h.data["finds"]), 1)
        found = self.db.get_megumi("g1", h.data["finds"][0]["id"])["result"]
        self.assertTrue(found.hidden)
        self.assertEqual((found.tier, found.level), ("UR", "A"))
        names = [x["name"] for x in h.data["achievements"]]
        self.assertIn("传说遭遇", names)
        self.assertIn("踏遍大陆", names)

    def test_legacy_dispatch_without_region(self):
        a = self.draw().data["id"]
        self.db.update_megumi(a, status="dispatch", dispatch_end=1, dispatch_region="")
        h = self.svc.harvest("g1", "u1")
        self.assertEqual(h.data["events"][0]["region"], "惠惠大陆北部门户区")

    def test_map_and_dex_groups(self):
        self.draw()
        m = self.svc.world_map("g1", "u1", "x")
        self.assertEqual((m.data["open_count"], m.data["total"]), (2, 14))
        self.assertEqual(m.data["next"]["need"], 3)
        self.assertIn("惠惠大陆地图", render.to_text(m))
        tmpl, data = cards.build(m)
        self.assertTrue(data["map_uri"].startswith("data:image/png;base64,"))
        json.dumps(data)
        dex = self.svc.dex("g1", "u1", "x")
        grouped = sum(len(g["items"]) for g in dex.data["groups"])
        self.assertEqual(grouped, len(T.variants))
        d = self.draw().data
        self.assertTrue(d["region"])
        self.assertIn(f"在【{d['region']}】", render.to_text(Reply("draw", d)))

    def test_dispatch_usage(self):
        r = self.svc.dispatch_usage("g1", "u1")
        self.assertIn("用法", r.data["text"])
        self.assertIn("没有空闲", r.data["text"])
        d = self.draw().data
        r = self.svc.dispatch_usage("g1", "u1")
        self.assertIn(f"#{d['id']}", r.data["text"])
        self.assertIn("核心区", r.data["text"])

    def test_map_image_local(self):
        try:
            from core import mapimg
        except ImportError:
            self.skipTest("没有 Pillow")
        self.draw()
        data = self.svc.world_map("g1", "u1", "x").data
        out = Path(self.tmp.name) / "map.png"
        path, named = mapimg.render(data, out)
        self.assertTrue(path.exists() and path.stat().st_size > 10_000)
        self.assertIn("已探索 2/14", mapimg.legend(data, named))
        # 没有中文字体时：编号圆点 + 文字图例
        orig = mapimg.find_cjk_font
        mapimg.find_cjk_font = lambda *a, **k: None
        try:
            path, named = mapimg.render(data, out)
            self.assertFalse(named)
            legend = mapimg.legend(data, named)
            self.assertIn("1. ✅", legend)
            self.assertIn("14. 🔒30 惠惠极点", legend)
        finally:
            mapimg.find_cjk_font = orig

    def test_lore_data_complete(self):
        names = [v.name for v in T.all_variants()]
        self.assertEqual(set(T.lore), set(names))
        for n in names:
            for f in ("出身", "生活轨迹", "某些记录", "超级惠惠派对"):
                self.assertTrue(T.lore[n].get(f, "").strip(), f"{n} 缺 {f}")
        v = T.lore_view("猫娘惠惠", 0)  # A 级只解锁出身
        self.assertEqual([x["unlocked"] for x in v], [True, False, False, False])
        self.assertEqual(v[1]["text"], "")  # 没解锁的不泄露内容
        self.assertEqual(T.new_lore("猫娘惠惠", 1, 3), ["某些记录", "超级惠惠派对"])
        self.assertEqual(T.new_lore("猫娘惠惠", 3, 0), [])
        # 适用职位是可选字段：护士写了，达到 Lv.10 和生活轨迹一起解锁；猫娘没写就不出现
        nurse = T.lore_view("护士惠惠", 1)
        self.assertEqual([(x["field"], x["unlocked"]) for x in nurse],
                         [("出身", True), ("生活轨迹", True), ("适用职位", True), ("某些记录", False), ("超级惠惠派对", False)])
        self.assertEqual(nurse[2]["text"], "医护类")
        self.assertEqual(T.new_lore("护士惠惠", 0, 1), ["生活轨迹", "适用职位"])
        self.assertNotIn("适用职位", [x["field"] for x in v])

    def test_lore_unlock_by_level(self):
        self.cfg.update(daily_limit=0, pity_threshold=0)
        self.db.add_crystals("g1", "u1", 200)
        self.assertIn("还没有遇到过", self.svc.archive("g1", "u1", "猫娘").data["text"])

        def wish_draw():
            self.svc.wish("g1", "u1", "猫娘")
            return self.draw().data

        d = wish_draw()
        self.assertEqual((d["outcome"], d["new_lore"]), ("new", ["出身"]))
        self.assertIn("解锁档案：出身", render.to_text(Reply("draw", d)))
        a = self.svc.archive("g1", "u1", "猫娘惠惠")
        self.assertEqual(a.kind, "archive")
        self.assertIn("Lv.1", a.data["best"])
        txt = render.to_text(a)
        self.assertIn("惠惠大陆大森林带", txt)
        self.assertIn("🔒 达到 Lv.10 解锁", txt)
        self.assertNotIn("惠薄荷", txt)
        d = wish_draw()
        self.assertEqual((d["outcome"], d["new_lore"]), ("letter", []))
        self.db.update_player("g1", "u1", fruit=16)
        self.svc.partner("g1", "u1", "喂养", d["id"], "6")
        self.assertEqual(self.db.dex_best("g1", "u1", "猫娘惠惠"), 1)
        self.svc.partner("g1", "u1", "喂养", d["id"], "10")
        self.assertIn("惠薄荷", render.to_text(self.svc.archive("g1", "u1", "猫娘")))
        self.assertEqual(self.db.dex_best("g1", "u1", "猫娘惠惠"), 2)
        # 详情按这一只自己的成长进度显示
        det = self.svc.detail("g1", d["id"])
        self.assertEqual([x["unlocked"] for x in det.data["lore"]], [True, True, True, False])
        json.dumps(cards.build(det)[1], ensure_ascii=False)
        # 分解后再抽到是新的一只（Lv.1），但档案不会锁回去
        self.svc.decompose("g1", "u1", d["id"], confirmed=True)
        d = wish_draw()
        self.assertEqual((d["outcome"], d["result"].lv, d["new_lore"]), ("new", 1, []))
        self.assertEqual(self.db.dex_best("g1", "u1", "猫娘惠惠"), 2)
        self.assertIn("惠惠档案", render.HELP)
        self.assertIn("没有这位惠惠", self.svc.archive("g1", "u1", "火星惠惠").data["text"])
        self.assertIn("亲眼见过", self.svc.archive("g1", "u1", "爆裂女神").data["text"])

    def test_gift_raises_recipient_best(self):
        d = self.draw("u1").data
        r = d["result"]
        r.level = "SSS"
        self.db.update_megumi(d["id"], result=r)
        self.svc.gift("g1", "u1", d["id"], "u2")
        self.assertEqual(self.db.dex_best("g1", "u2", d["result"].variant), 3)

    ONLY_R = {"rate_r": 1, "rate_sr": 0, "rate_ssr": 0}

    def test_ten_pull_basic(self):
        r = self.svc.multi("g1", "u1", "x", 10, True)
        self.assertEqual(r.kind, "multi")
        self.assertEqual(len(r.data["items"]), 10)
        self.assertEqual(len({it["id"] for it in r.data["items"]}),
                         sum(1 for it in r.data["items"] if it["outcome"] == "new"))
        self.assertEqual(r.data["remaining"], 0)
        self.assertEqual(self.player()["total_draws"], 10)
        self.assertEqual(sum(r.data["counts"].values()), 10)
        txt = render.to_text(r)
        self.assertIn("惠惠大陆十连", txt)
        built = cards.build(r)
        self.assertIsNotNone(built)
        json.dumps(built[1], ensure_ascii=False)
        self.assertIn("今天的 10 次冒险已经用完了", self.svc.multi("g1", "u1", "x", 10, True).data["text"])

    def test_ten_pull_guarantee(self):
        self.cfg.update(pity_threshold=0, **self.ONLY_R)
        items = self.svc.multi("g1", "u1", "x", 10, True).data["items"]
        self.assertEqual([it["tier"] for it in items[:9]], ["R"] * 9)
        self.assertEqual(items[9]["tier"], "SR")
        self.assertTrue(items[9]["ten_guard"])
        self.assertIn("十连保底", render.to_text(Reply("multi", self.svc.multi("g2", "u1", "x", 10, True).data)))
        self.cfg["ten_pull_guarantee"] = False
        items = self.svc.multi("g3", "u1", "x", 10, True).data["items"]
        self.assertEqual([it["tier"] for it in items], ["R"] * 10)
        # 连抽（非十连）没有十连保底
        self.cfg["ten_pull_guarantee"] = True
        items = self.svc.multi("g4", "u1", "x", 10, False).data["items"]
        self.assertEqual([it["tier"] for it in items], ["R"] * 10)

    def test_multi_not_enough_and_partial(self):
        self.cfg["daily_limit"] = 5
        r = self.svc.multi("g1", "u1", "x", 10, True)
        self.assertEqual(r.kind, "msg")
        self.assertIn("十连需要 10 次", r.data["text"])
        self.assertIn("惠惠兑换 5", r.data["text"])
        self.assertEqual(self.player()["total_draws"], 0)  # 不够时一抽都不扣
        self.db.add_bonus_draws("g1", "u1", 2)
        r = self.svc.multi("g1", "u1", "x", 10, False)  # 连抽：有几次抽几次
        self.assertEqual(len(r.data["items"]), 7)
        self.assertEqual(self.player()["bonus_draws"], 0)
        r = self.svc.multi("g2", "u1", "x", 3, False)
        self.assertEqual(len(r.data["items"]), 3)

    def test_multi_one_cooldown_and_pity_per_draw(self):
        self.cfg.update(cooldown_seconds=10, group_rate_per_minute=2, pity_threshold=5, **self.ONLY_R)
        self.cfg["ten_pull_guarantee"] = False
        r = self.svc.multi("g1", "u1", "x", 10, True)
        self.assertEqual([it["tier"] for it in r.data["items"]].count("SSR"), 2)  # 第 5、10 抽保底
        self.assertTrue(r.data["items"][4]["pity"])
        self.assertIn("秒后", self.svc.draw("g1", "u1", "x").data["text"])  # 一次十连只算一次冷却
        self.assertEqual(self.draw("u2").kind, "draw")  # 全群限速只占 1 次
        self.assertIn("忙不过来", self.draw("u3").data["text"])

    def test_festival_pity_and_window(self):
        self.clock.t = datetime(2026, 12, 5, 12, 0, tzinfo=TZ)  # 圣诞活动期
        self.cfg.update(daily_limit=0, festival_rate=0, festival_pity=3)
        got = [self.draw().data for _ in range(6)]
        fest = [d["result"].festival is not None for d in got]
        self.assertEqual(fest, [False, False, True, False, False, True])
        self.assertTrue(got[2]["fest_forced"])
        self.assertIn("限定保底触发", render.to_text(Reply("draw", got[2])))
        r = self.svc.multi("g1", "u1", "x", 3, False)
        self.assertEqual(r.data["fest_left"], 3)
        # 活动期以外不计数、不触发
        self.clock.t = datetime(2026, 11, 20, 12, 0, tzinfo=TZ)
        self.assertTrue(all(self.draw("u9").data["result"].festival is None for _ in range(5)))

    def test_offseason_wish_cost(self):
        self.clock.t = datetime(2026, 11, 20, 12, 0, tzinfo=TZ)
        self.db.add_crystals("g1", "u1", 199)
        r = self.svc.wish("g1", "u1", "圣诞")
        self.assertIn("需要 200 个惠惠结晶", r.data["text"])
        self.db.add_crystals("g1", "u1", 1)
        self.assertIn("活动期以外", self.svc.wish("g1", "u1", "圣诞").data["text"])
        self.assertEqual(self.player()["crystals"], 0)
        self.assertEqual(self.draw().data["result"].variant, "圣诞惠惠")
        # 活动期内许愿限定按普通价格
        self.clock.t = datetime(2026, 12, 5, 12, 0, tzinfo=TZ)
        self.db.add_crystals("g1", "u2", 20)
        self.assertIn("消耗 20 个", self.svc.wish("g1", "u2", "圣诞树").data["text"])
        self.assertIn("隐藏款不能许愿", self.svc.wish("g1", "u3", "爆裂女神").data["text"])

    def test_crystal_renamed(self):
        self.cfg["daily_limit"] = 1
        self.db.add_crystals("g1", "u1", 10)
        self.draw()
        self.assertIn("惠惠结晶", self.draw().data["text"])
        for r in (self.svc.bag("g1", "u1", "x"), Reply("help")):
            self.assertNotIn("爆裂结晶", render.to_text(r))
        self.assertIn("惠惠十连", render.HELP)

    def test_daily_tasks(self):
        self.cfg.update(daily_limit=0, task_reward=3, task_bonus=5)
        self.assertEqual(self.draw().data["tasks"], [])
        self.draw()
        d = self.draw().data
        self.assertEqual(d["tasks"], ["✅ 每日任务【抽卡 3 次】完成，+3 结晶"])
        self.assertFalse(d["compact"])
        self.assertIn("每日任务【抽卡 3 次】完成", render.to_text(Reply("draw", d)))
        self.assertEqual(self.draw().data["tasks"], [])  # 只奖励一次
        a = self.draw().data["id"]
        t = self.svc.dispatch("g1", "u1", a, "核心区").data["text"]
        self.assertIn("派遣 1 次", t)
        self.draw("u2")
        r = self.svc.duel("g1", "u1", "x", "u2")
        if not r.data.get("bully"):
            self.assertIn("🎉 今日任务全部完成，额外 +5 结晶", r.data["tasks"])
        self.assertIn("✅ 抽卡 3 次（3/3）", self.svc.tasks("g1", "u1", "x").data["text"])
        self.clock.advance(86400)  # 第二天重置
        self.assertIn("⬜ 抽卡 3 次（0/3）", self.svc.tasks("g1", "u1", "x").data["text"])
        # 十连一次就完成抽卡任务
        self.assertTrue(self.svc.multi("g2", "u5", "x", 10, True).data["tasks"])
        self.cfg["daily_tasks"] = False
        self.assertEqual(self.svc.multi("g3", "u5", "x", 10, True).data["tasks"], [])

    def test_region_collector(self):
        self.cfg.update(daily_limit=0)
        names = [a.name for a in self.svc.all_achs]
        self.assertIn("惠惠聚辱山脉收藏家", names)
        self.assertIn("惠惠大陆现代区收藏家", names)
        self.assertNotIn("惠惠龙巢收藏家", names)  # 只有 1 种变体的区域不算
        self.db.add_crystals("g1", "u1", 100)
        self.svc.wish("g1", "u1", "猫娘"); self.draw()
        self.svc.wish("g1", "u1", "牧场")
        d = self.draw().data
        got = [a["name"] for a in d["achievements"]]
        self.assertIn("惠惠聚辱山脉收藏家", got)
        self.assertIn("已佩戴", self.svc.set_title("g1", "u1", "惠惠聚辱山脉收藏家").data["text"])
        groups = {g["region"]: g for g in self.svc.dex("g1", "u1", "x").data["groups"]}
        self.assertTrue(groups["惠惠聚辱山脉"]["done"])
        self.assertFalse(groups["惠惠大陆魔法区"]["done"])
        self.assertIn("🏆惠惠聚辱山脉", render.to_text(self.svc.dex("g1", "u1", "x")))

    def test_harvest_day(self):
        self.cfg.update(daily_limit=0)
        ev = self.svc.event_region("g1")
        self.assertEqual(ev, self.svc.event_region("g1"))  # 同一天同一个群固定
        self.assertLessEqual(ev.unlock, 8)
        days = {self.svc.event_region("g1", f"2026-12-{d:02d}").key for d in range(1, 29)}
        self.assertGreater(len(days), 3)  # 每天会变
        # 找一个丰收日落在初始开放区域的群
        gid = next(g for g in (f"g{i}" for i in range(200))
                   if self.svc.event_region(g).key in ("core", "north_gate"))
        ev = self.svc.event_region(gid)
        a = self.svc.draw(gid, "u1", "x").data["id"]
        text = self.svc.dispatch(gid, "u1", a, ev.name).data["text"]
        self.assertIn("丰收日", text)
        self.assertEqual(self.db.get_megumi(gid, a)["dispatch_event"], 1)
        self._force_dispatch_success()
        self.clock.advance(4 * 3600 + 1)
        e = self.svc.harvest(gid, "u1").data["events"][0]
        self.assertTrue(e["harvest"])
        self.assertGreaterEqual(e["gain"], 6)  # (3~8 + A 级加成 0) × 区域倍率 1 × 丰收日 2
        self.assertIn("丰收日翻倍", render.to_text(Reply("harvest", {"events": [e], "crystals": e["gain"],
                                                                    "draws": 0, "still_out": 0})))
        m = self.svc.world_map(gid, "u1", "x").data
        self.assertEqual(m["event"], ev.name)
        self.assertTrue(any(r["event"] for r in m["regions"]))
        self.assertIn("今日丰收日", self.svc.dispatch_usage(gid, "u1").data["text"])
        self.cfg["harvest_day"] = False
        self.assertIsNone(self.svc.event_region(gid))

    def test_stats(self):
        self.cfg.update(daily_limit=0)
        for _ in range(4):
            self.draw("u1")
        self.draw("u2")
        t = self.svc.stats("g1").data["text"]
        self.assertIn("今日：2 人冒险 5 次", t)
        self.assertIn("SSR 0%（设定 1.5%）", t)
        self.assertIn("设定 83.5%", t)
        self.assertIn("玩家 2 人", t)
        self.assertIn("今日丰收日", t)

    def test_backup_and_config_migration(self):
        from core.migrate import migrate_config
        self.draw()
        dst = Path(self.tmp.name) / "backups" / "b.db"
        self.db.backup_to(dst)
        conn = sqlite3.connect(dst)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM megumi").fetchone()[0], 1)
        conn.close()
        cfg = {"daily_limit": 5, "festival_rate": 25, "hidden_rate": "0.3",  # 25 是管理员自己改的
               "rate_r": 60, "rate_sr": 32.0, "rate_ssr": 8}
        changed = migrate_config(cfg, self.db)
        self.assertEqual(cfg["daily_limit"], 10)
        self.assertEqual(cfg["festival_rate"], 25)
        self.assertEqual(cfg["hidden_rate"], 0.2)  # 0.3 → 0.5 → 0.2
        self.assertEqual((cfg["rate_r"], cfg["rate_sr"], cfg["rate_ssr"]), (83.5, 15, 1.5))
        self.assertEqual(len(changed), 9)
        cfg["daily_limit"] = 5  # 迁移只执行一次，之后管理员改回 5 也不会被覆盖
        self.assertEqual(migrate_config(cfg, self.db), [])
        self.assertEqual(cfg["daily_limit"], 5)

    # ---------- 惠惠领域 ----------

    def _idle(self, uid="u1", n=3):
        self.cfg.update(daily_limit=0)
        for _ in range(n):
            self.draw(uid)
        self.cfg.pop("daily_limit")
        return [m["id"] for m in self.db.list_user("g1", uid, limit=0, status="idle")]

    def test_cobuild_once_a_day_and_overflow(self):
        self.cfg["domain"] = {"cobuild_points": 700}
        self.assertIn("还没开工", self.svc.domain("g1", "u1", "甲").data["text"])
        r = self.svc.cobuild("g1", "u1", "甲").data["text"]
        self.assertIn("开工了", r)
        self.assertIn("添了 700", r)
        self.assertIn("今天已经共建过了", self.svc.cobuild("g1", "u1", "甲").data["text"])
        r = self.svc.cobuild("g1", "u2", "乙").data["text"]  # 1400：营地（1000）建成，多出的 400 顺延
        self.assertIn("惠惠营地】建成了", r)
        self.assertIn("下一座开工：惠惠收集器 LV.1", r)
        self.assertEqual(self.db.domain_get("g1")["progress"], 400)
        self.assertEqual(set(self.db.domain_done("g1")), {"base1"})
        self.clock.advance(86400)  # 第二天又能共建
        self.assertIn("添了 700", self.svc.cobuild("g1", "u1", "甲").data["text"])
        self.assertEqual(self.db.domain_get("g1")["progress"], 1100)
        self.assertEqual({c["user_id"]: c["points"] for c in self.db.domain_contrib("g1")}, {"u1": 1400, "u2": 700})

    def test_builders(self):
        self.cfg["domain"] = {"cobuild_points": 1000}
        a, b = self._idle("u1", 4)[:2]
        self.assertIn("还没开工", self.svc.assign_builder("g1", "u1", a).data["text"])
        self.svc.cobuild("g1", "u2", "乙")  # 营地建成：每人 1 个建筑工名额
        self.assertIn("当建筑工了", self.svc.assign_builder("g1", "u1", a).data["text"])
        self.assertIn("已经在工地上", self.svc.assign_builder("g1", "u1", a).data["text"])
        self.assertIn("名额已满（1/1）", self.svc.assign_builder("g1", "u1", b).data["text"])
        self.assertIn("你在本群没有", self.svc.assign_builder("g1", "u2", a).data["text"])
        # 当建筑工时不能派遣、分解、赠送、重铸、出战
        for reply in (self.svc.dispatch("g1", "u1", a), self.svc.decompose("g1", "u1", a, True),
                      self.svc.gift("g1", "u1", a, "u2"), self.svc.reroll("g1", "u1", a),
                      self.svc.duel("g1", "u1", "甲", "u2", a)):
            self.assertIn("当建筑工", reply.data["text"])
        status = {x["id"]: x["status"] for x in self.svc.collection("g1", "u1", "甲").data["items"]}
        self.assertEqual(status[a], "惠惠领域 · 建造中")
        strength = self.db.get_megumi("g1", a)["result"].stats["力量"]
        before = self.db.domain_get("g1")["progress"]
        self.clock.advance(2 * 3600)
        self.assertEqual(self.svc.domain_tick("g1"), "")  # 没有建成，不公告
        self.assertAlmostEqual(self.db.domain_get("g1")["progress"] - before, strength * 2, places=3)
        r = self.svc.recall_builder("g1", "u1", a).data["text"]
        self.assertIn(f"这次干了 2 小时，贡献了 {strength * 2} 建造值", r)
        self.assertEqual(self.db.get_megumi("g1", a)["status"], "idle")
        self.assertIn("没有在工地上", self.svc.recall_builder("g1", "u1", a).data["text"])
        # 收工后不再产出；贡献记在主人名下
        p = self.db.domain_get("g1")["progress"]
        self.clock.advance(3600)
        self.svc.settle_domain("g1")
        self.assertEqual(self.db.domain_get("g1")["progress"], p)
        self.assertAlmostEqual({c["user_id"]: c["points"] for c in self.db.domain_contrib("g1")}["u1"], strength * 2)
        self.assertIn("建筑工名额：0/1", self.svc.builder_usage("g1", "u1").data["text"])

    def test_builder_megumi(self):
        """庄园建成送建筑惠惠：力量固定 10、建造 +50%，后来的群友共建一次也能领，只领一次。"""
        self.cfg["domain"] = {"cobuild_points": 7000}  # 营地 1000 + 收集器 2000 + 庄园 4000，一次建成三座
        self.cfg.update(**self.ONLY_R)
        self.assertIn("1 位参与过共建的群友各获得一只 SSR 建筑惠惠", self.svc.cobuild("g1", "u1", "甲").data["text"])
        got = self.db.owned_variant("g1", "u1", "建筑惠惠")
        self.assertEqual(len(got), 1)
        r = got[0]["result"]
        self.assertEqual((r.tier, r.stats["力量"], r.level), ("SSR", 10, "A"))
        self.assertEqual(self.svc.builder_rate(r), 15)
        self.assertIn("你领到了一只 SSR 建筑惠惠", self.svc.cobuild("g1", "u2", "乙").data["text"])
        self.clock.advance(86400)
        self.assertNotIn("领到", self.svc.cobuild("g1", "u2", "乙").data["text"])
        self.assertEqual(len(self.db.owned_variant("g1", "u2", "建筑惠惠")), 1)
        # 不能赠送、分解、许愿；重铸后力量还是 10
        i = got[0]["id"]
        self.assertIn("不能转送", self.svc.gift("g1", "u1", i, "u2").data["text"])
        self.assertIn("不能分解", self.svc.decompose("g1", "u1", i, True).data["text"])
        self.db.add_crystals("g1", "u1", 1000)
        self.assertIn("不在卡池", self.svc.wish("g1", "u1", "建筑惠惠").data["text"])
        self.svc.reroll("g1", "u1", i)
        self.assertEqual(self.db.get_megumi("g1", i)["result"].stats["力量"], 10)
        # 档案全部解锁；不算「第一只 SSR」，也不计入排行
        items = self.svc.archive("g1", "u1", "建筑惠惠").data["items"]
        self.assertTrue(items and all(x["unlocked"] for x in items))
        self.draw("u1")
        self.assertNotIn("first_ssr", self.db.achievements("g1", "u1"))
        row = {x["user_id"]: x for x in self.svc.ranking("g1").data["rows"]}["u1"]
        self.assertEqual((row["ssr"], row["kinds"]), (0, 1))
        self.assertNotIn("建筑惠惠", [v.name for v in self.svc.engine().t.variants])

    def test_domain_bonuses(self):
        self.cfg["domain"] = {"cobuild_points": 200000}  # 一次建完全部
        self.assertEqual(self.svc.daily_limit("g1"), 10)
        self.assertNotIn("惠惠建造", self.svc.cobuild("g1", "u1", "甲").data["text"])  # 全部建成后不再提示派建筑工
        self.assertEqual(len(self.db.domain_done("g1")), len(T.builds))
        self.assertEqual(self.svc.daily_limit("g1"), 11)  # 神社 +1
        self.assertEqual(self.svc.bag("g1", "u2", "乙").data["remaining"], 11)
        self.assertEqual(self.svc.domain_bonus("g1", "builder_slots"), 3)  # 主基地取最高一级，不是 1+2+3
        self.assertEqual(self.svc.exchange_limit("g1"), 10)  # 收集器 LV.3：5 + 5
        self.assertEqual((self.svc.tavern_slots("g1"), self.svc.tavern_free("g1"), self.svc.tavern_level("g1")),
                         (5, 6, 4))
        ssr = next(v for v in T.variants if v.tier == "SSR")
        self.db.add_crystals("g1", "u2", 160)
        self.assertIn("消耗 160 个惠惠结晶", self.svc.wish("g1", "u2", ssr.name).data["text"])  # 许愿池 -20%
        r = self.svc.engine().build(T.variants[0])
        self.assertAlmostEqual(self.svc.dispatch_rate(r, T.region("core"), 0.05) - self.svc.dispatch_rate(r, T.region("core")),
                               0.05)
        d = self.svc.domain("g1", "u1", "甲").data
        self.assertIsNone(d["current"])
        self.assertIn("每人每日抽卡 +1 次", d["bonuses"])
        self.clock.advance(86400)
        self.assertIn("全部建成", self.svc.cobuild("g1", "u1", "甲").data["text"])
        self.cfg["domain"]["enable"] = False  # 关闭后加成失效
        self.assertEqual(self.svc.daily_limit("g1"), 10)
        self.assertIn("没有开启", self.svc.cobuild("g1", "u2", "乙").data["text"])

    def test_workshop_crystals(self):
        """惠惠工坊：派遣冒险结晶 +20%。"""
        self.cfg.update(daily_limit=0, dispatch_hours=1)
        self.draw()
        i = self.db.list_user("g1", "u1", limit=1)[0]["id"]
        self._force_dispatch_success()
        gains = []
        for workshop in (False, True):
            if workshop:
                self.db.domain_mark_done("g1", "workshop", 0)
            self.svc.dispatch("g1", "u1", i)
            self.clock.advance(3601)
            self.svc.rng = random.Random(5)
            gains.append(self.svc.harvest("g1", "u1").data["crystals"])
        self.assertLessEqual(abs(gains[1] - gains[0] * 1.2), 1)

    def test_domain_completes_and_releases_builders(self):
        self.cfg["domain"] = {"cobuild_points": 1, **{f"cost_{b.key}": 1 if b.key == "base1" else 10 for b in T.builds}}
        a, b = self._idle("u1", 2)[:2]
        self.svc.cobuild("g1", "u1", "甲")  # 营地建成
        self.svc.assign_builder("g1", "u1", a)
        self.clock.advance(len(T.builds) * 10 * 3600)  # 即使力量只有 1 也能完工
        news = self.svc.domain_tick("g1")  # 后台结算：庄园……神社都在这次建成
        self.assertIn("惠惠神社】建成了", news)
        self.assertIn("全部建成", news)
        self.assertEqual(len(self.db.domain_done("g1")), len(T.builds))
        self.assertEqual(self.db.get_megumi("g1", a)["status"], "idle")  # 自动收工
        self.assertTrue(self.db.owned_variant("g1", "u1", "建筑惠惠"))
        self.assertIn("不需要建筑工", self.svc.assign_builder("g1", "u1", b).data["text"])

    def test_domain_disabled_pauses(self):
        self.cfg["domain"] = {"cobuild_points": 1000}
        a = self._idle("u1", 1)[0]
        self.svc.cobuild("g1", "u1", "甲")
        self.svc.assign_builder("g1", "u1", a)
        self.cfg["domain"]["enable"] = False
        p = self.db.domain_get("g1")["progress"]
        self.clock.advance(5 * 3600)
        self.assertEqual(self.svc.domain_tick("g1"), "")
        self.assertIn("没有开启", self.svc.domain("g1", "u1", "甲").data["text"])
        self.assertIn("收工啦", self.svc.recall_builder("g1", "u1", a).data["text"])  # 关了也能叫回来
        self.assertEqual(self.db.domain_get("g1")["progress"], p)  # 关闭期间不记产出
        self.cfg["domain"]["enable"] = True
        self.svc.assign_builder("g1", "u1", a)
        self.clock.advance(3600)
        self.svc.settle_domain("g1")
        self.assertAlmostEqual(self.db.domain_get("g1")["progress"] - p,
                               self.db.get_megumi("g1", a)["result"].stats["力量"])

    def test_domain_card_and_report(self):
        self.cfg["domain"] = {"cobuild_points": 1500}
        a = self._idle("u1", 2)[0]
        self.svc.cobuild("g1", "u1", "甲")
        self.svc.assign_builder("g1", "u1", a)
        self.clock.advance(3600)
        r = self.svc.domain("g1", "u1", "甲")
        self.assertEqual(r.kind, "domain")
        text = render.to_text(r)
        self.assertIn("✅ 主基地 LV.1 惠惠营地", text)
        self.assertIn("🔨 惠惠收集器 LV.1 — 每人每日兑换 +1 次", text)
        self.assertIn("接下来：主基地 LV.2 惠惠庄园 → 惠惠酒馆 LV.1", text)
        self.assertIn("你的建筑工 1/1", text)
        tmpl, data = cards.build(r)
        self.assertIs(tmpl, cards.DOMAIN_TMPL)
        self.assertEqual(data["kicker"], "本群惠惠领域 · 主基地 LV.1")
        json.dumps(data, ensure_ascii=False)
        rep = self.svc.report("g1", self.svc.today())
        self.assertIn("惠惠领域：1 人出力", rep.data["domain"])
        self.assertIn("建成【主基地 LV.1 惠惠营地】", rep.data["domain"])
        self.assertIn("🏗 惠惠领域昨日：", render.to_text(rep))
        self.assertIn("惠惠领域今日", self.svc.stats("g1").data["text"])
        self.assertIn("惠惠领域", render.HELP)

    # ---------- 收集器、酒馆、派遣带回 ----------

    def _build_until(self, key):
        """把领域直接建到 key 这一项（含）。"""
        for b in T.builds:
            self.db.domain_start("g1", 0)
            self.db.domain_mark_done("g1", b.key, 0)
            if b.key == key:
                break

    def test_leveled_buildings(self):
        """同一座建筑取已建成的最高一级；领域卡每座建筑一行。"""
        self.assertTrue(all(b.requires == 0 or any(m.main == b.requires for m in T.builds[:i])
                            for i, b in enumerate(T.builds)), "需要的主基地要排在前面")
        self.assertEqual(len({b.key for b in T.builds}), len(T.builds))
        self._build_until("collector2")
        self.assertEqual(self.svc.exchange_limit("g1"), 8)  # 5 + 3，不是 5 + 1 + 3
        self.assertEqual(self.svc.domain_bonus("g1", "builder_slots"), 1)
        rows = {r["title"]: r for r in self.svc.domain("g1", "u1", "甲").data["buildings"]}
        self.assertEqual(rows["惠惠收集器 LV.2（2/4 级）"]["effect"], "每人每日兑换 +3 次")
        self.assertEqual(rows["惠惠酒馆 LV.1（1/4 级）"]["effect"], "酒馆招募栏位 3 个，酒馆免费刷新 2 次/天")
        self.assertEqual(rows["主基地 LV.2 惠惠庄园（2/4 级）"]["effect"], "每人 1 个建筑工名额，每人一只 SSR 建筑惠惠")
        self.assertEqual(rows["惠惠训练场"]["state"], "current")
        self.assertEqual(rows["惠惠神社"]["state"], "todo")
        # WebUI 里改了数值就按配置
        self.cfg["domain"] = {"value_collector2": 4, "free_tavern1": 3}
        self.assertEqual(self.svc.exchange_limit("g1"), 9)
        self.assertEqual(self.svc.tavern_free("g1"), 3)

    def test_exchange_with_collector(self):
        self._build_until("collector1")
        self.db.add_crystals("g1", "u1", 1000)
        self.assertIn("获得 6 次额外冒险", self.svc.exchange("g1", "u1", 6).data["text"])
        self.assertIn("每天最多兑换 6 次（含惠惠收集器 +1）", self.svc.exchange("g1", "u1", 1).data["text"])
        self.assertIn("今日兑换：6/6", render.to_text(self.svc.bag("g1", "u1", "甲")))

    def test_ten_pull_extra(self):
        """收集器 LV.4：完整的十连多送一抽，不扣次数；不够十连或连抽不送。"""
        self._build_until("collector4")
        r = self.svc.multi("g1", "u1", "甲", 10, True)
        self.assertEqual(len(r.data["items"]), 11)
        self.assertEqual(r.data["extra"], 1)
        self.assertTrue(r.data["items"][-1]["gift"])
        self.assertEqual(r.data["remaining"], 0)
        p = self.db.get_player("g1", "u1", self.svc.today())
        self.assertEqual((p["today_count"], p["total_draws"]), (10, 11))
        text = render.to_text(r)
        self.assertIn("惠惠大陆十连 +1！", text)
        self.assertIn("收集器赠送", text)
        self.assertIn("+1 赠送", cards.build(r)[1]["kicker"])
        self.clock.advance(86400)
        self.assertEqual(len(self.svc.multi("g1", "u1", "甲", 5, False).data["items"]), 5)

    def test_tavern(self):
        self.cfg["domain"] = {"cobuild_points": 100}
        self.assertIn("还没开工", self.svc.tavern("g1", "u1", "甲").data["text"])
        self.svc.cobuild("g1", "u1", "甲")
        self.assertIn("建成【惠惠酒馆 LV.1】后开放", self.svc.tavern("g1", "u1", "甲").data["text"])
        self.cfg["domain"] = {"cobuild_points": 10500 - 100}
        self.clock.advance(86400)
        news = self.svc.cobuild("g1", "u1", "甲").data["text"]
        self.assertIn("【惠惠酒馆 LV.1】建成了！全群加成：开放惠惠酒馆，酒馆招募栏位 3 个", news)
        self.assertIn("惠惠酒馆开门了", news)
        r = self.svc.tavern("g1", "u1", "甲")
        self.assertEqual(r.kind, "tavern")
        items = r.data["items"]
        self.assertEqual(len(items), 3)
        self.assertEqual(len({x["variant"] for x in items}), 3)  # 同一批不重复
        self.assertEqual([x["variant"] for x in self.svc.tavern("g1", "u1", "甲").data["items"]],
                         [x["variant"] for x in items])  # 当天再来还是这一批
        self.assertEqual(r.data["free_left"], 2)
        # 结晶不够
        self.assertIn("需要", self.svc.tavern_recruit("g1", "u1", "甲", 1).data["text"])
        self.assertIn("用法", self.svc.tavern_recruit("g1", "u1", "甲", 9).data["text"])
        self.db.add_crystals("g1", "u1", 500)
        first = items[0]
        got = self.svc.tavern_recruit("g1", "u1", "甲", 1)
        self.assertEqual(got.kind, "draw")
        self.assertEqual(got.data["result"].variant, first["variant"])
        self.assertIn(f"你在惠惠酒馆招募了 {first['tier']}【{first['variant']}】", render.to_text(got))
        self.assertIn(f"花费 {first['price']} 结晶", render.to_text(got))
        self.assertEqual(cards.build(got)[1]["kicker"], "你在惠惠酒馆招募了")
        self.assertEqual(self.db.get_player("g1", "u1", self.svc.today())["crystals"], 500 - first["price"])
        self.assertIn("已经被你招募", self.svc.tavern_recruit("g1", "u1", "甲", 1).data["text"])
        self.assertEqual(self.svc.tavern("g1", "u1", "甲").data["items"][0]["state"], "sold")
        # 招募不算抽卡：不扣次数、不动保底
        p = self.db.get_player("g1", "u1", self.svc.today())
        self.assertEqual((p["today_count"], p["pity"], p["total_draws"]), (0, 0, 0))
        # 酒鬼惠惠会为首次付费刷新打折。
        discount = int(first["variant"] == "酒鬼惠惠")
        crystals = p["crystals"]
        for head in ("还能免费刷新 1 次", "还能免费刷新 0 次", f"花 {2-discount} 个结晶", "花 4 个结晶"):
            self.assertIn(head, self.svc.tavern_refresh("g1", "u1", "甲").data["headline"])
        self.assertEqual(self.db.get_player("g1", "u1", self.svc.today())["crystals"], crystals - 6 + discount)
        self.assertEqual(self.svc.tavern("g1", "u1", "甲").data["refresh_cost"], 8)
        self.assertIn("再刷新 8 结晶", render.to_text(self.svc.tavern("g1", "u1", "甲")))
        # 第二天：换一批，免费次数恢复，价格恢复
        old = [x["variant"] for x in self.svc.tavern("g1", "u1", "甲").data["items"]]
        self.clock.advance(86400)
        d = self.svc.tavern("g1", "u1", "甲").data
        self.assertEqual((d["free_left"], d["refresh_cost"]), (2, 0))
        self.assertTrue(all(x["state"] != "sold" for x in d["items"]))
        self.svc.tavern_refresh("g1", "u1", "甲")
        self.svc.tavern_refresh("g1", "u1", "甲")
        self.assertIn(f"花 {2-discount} 个结晶", self.svc.tavern_refresh("g1", "u1", "甲").data["headline"])
        self.assertIsInstance(old, list)
        # 酒馆升级多了栏位，当天就补上
        self._build_until("tavern3")
        self.assertEqual(len(self.svc.tavern("g1", "u1", "甲").data["items"]), 4)
        self.assertIn("惠惠酒馆", render.HELP)
        self.assertIn("惠惠酒馆", self.svc.bag("g1", "u1", "甲").data["tavern"])

    def test_tavern_odds_and_exclusives(self):
        """酒馆的稀有度按酒馆权重；专属惠惠只在酒馆，不能许愿，可以分解。"""
        self._build_until("tavern1")
        self.svc.rng = random.Random(3)
        seen = [self.svc._tavern_pick(set()) for _ in range(6000)]
        tiers = [T.find(n).tier for n in seen]
        self.assertAlmostEqual(tiers.count("SSR") / len(tiers), 0.07, delta=0.015)
        self.assertAlmostEqual(tiers.count("SR") / len(tiers), 0.28, delta=0.025)
        boss = seen.count("酒馆老板娘惠惠") / tiers.count("SSR")
        self.assertAlmostEqual(boss, 0.2, delta=0.07)
        self.assertNotIn("酒馆老板娘惠惠", [v.name for v in T.variants])
        self.cfg["tavern"] = {"rate_r": 0, "rate_sr": 0, "rate_ssr": 1, "exclusive_pct": 100}
        self.assertEqual(self.svc._tavern_pick(set()), "酒馆老板娘惠惠")
        self.db.add_crystals("g1", "u1", 1000)
        self.assertIn("只在惠惠酒馆出没", self.svc.wish("g1", "u1", "酒馆老板娘惠惠").data["text"])
        self.svc.tavern("g1", "u1", "甲")
        self.db.update_player("g1", "u1", tavern_slots=json.dumps([{"v": "酒馆老板娘惠惠", "sold": False}] * 3,
                                                                  ensure_ascii=False))
        got = self.svc.tavern_recruit("g1", "u1", "甲", 1)
        self.assertEqual(got.data["result"].tier, "SSR")
        self.assertIn("first_ssr", self.db.achievements("g1", "u1"))
        # 即使满级也可从酒馆获得同款邀请函。
        row = self.db.owned_variant("g1", "u1", "酒馆老板娘惠惠")[0]
        self.db.update_megumi(row["id"], partner_xp=11880)
        self.assertEqual(self.svc.tavern("g1", "u1", "甲").data["items"][1]["state"], "letter")
        self.assertEqual(self.svc.tavern_recruit("g1", "u1", "甲", 2).data["outcome"], "letter")
        self.assertEqual(self.db.starlight("g1", "u1")["酒馆老板娘惠惠"], 1)
        dex = self.svc.dex("g1", "u1", "甲").data
        self.assertIn("惠惠领域", [f["name"] for f in dex["festivals"]])
        self.assertIn("酒馆老板娘惠惠", render.to_text(Reply("dex", dex)))
        self.assertIn("分解", self.svc.decompose("g1", "u1", row["id"], False).data["text"])

    def test_dispatch_brings_back_megumi(self):
        """冒险成功时有机会带回一只惠惠：优先是这个区域的故乡惠惠，不算抽卡。"""
        self.cfg.update(daily_limit=0, dispatch_hours=1, dispatch_find_rate=100, **self.ONLY_R)
        self.draw()
        i = self.db.list_user("g1", "u1", limit=1)[0]["id"]
        self._force_dispatch_success()
        self.svc.dispatch("g1", "u1", i, "核心区")
        self.clock.advance(3601)
        before = self.db.get_player("g1", "u1", self.svc.today())["total_draws"]
        r = self.svc.harvest("g1", "u1")
        finds = r.data["finds"]
        self.assertEqual(len(finds), 1)
        f = finds[0]
        self.assertEqual(f["kind"], "find")
        self.assertIn(f["variant"], [v.name for v in T.variants if v.region == "惠惠大陆核心区" and v.tier == "R"])
        self.assertIn("🎒", render.to_text(r))
        self.assertEqual(self.db.get_player("g1", "u1", self.svc.today())["total_draws"], before)
        # 这个区域没有同稀有度的故乡惠惠时，从全部常驻里挑
        self.cfg["dispatch_find_rate"] = 0
        self.svc.dispatch("g1", "u1", i, "核心区")
        self.clock.advance(3601)
        self.assertEqual(self.svc.harvest("g1", "u1").data["finds"], [])
        reg = T.region("cape")
        self.svc.rng = random.Random(1)
        self.assertIn(self.svc._find_variant(reg).name, [v.name for v in T.variants if v.tier == "R"])
        self.assertEqual(f["by_id"], i)

    def test_unlucky_needs_70_in_a_row(self):
        """默认保底下也能拿到：第 69 抽没有，第 70 抽解锁。"""
        self.cfg.update(daily_limit=0, **self.ONLY_R)
        self.draw()
        self.db.update_player("g1", "u1", pity=68, no_ss_streak=68)
        self.assertNotIn("非酋认证", [a["name"] for a in self.draw().data["achievements"]])
        self.assertIn("非酋认证", [a["name"] for a in self.draw().data["achievements"]])

    def test_achievements_and_title(self):
        d = self.draw().data
        self.assertIn("初入大陆", [a["name"] for a in d["achievements"]])
        self.assertFalse(d["compact"])  # 有成就时不压缩
        self.assertIn("没有解锁", self.svc.set_title("g1", "u1", "图鉴大师").data["text"])
        self.assertIn("已佩戴", self.svc.set_title("g1", "u1", "初入大陆").data["text"])
        self.assertEqual(self.player()["title"], "初入大陆")
        self.assertIn("没有这个称号", self.svc.set_title("g1", "u1", "乱写").data["text"])
        r = self.svc.achievements("g1", "u1", "x")
        self.assertEqual(sum(a["done"] for a in r.data["items"]), 1)

    def test_compact_r(self):
        self.cfg.update(daily_limit=0, pity_threshold=0, **self.ONLY_R)
        d = self.draw().data
        self.assertFalse(d["compact"])  # 第一次抽到出卡片
        for _ in range(50):
            d = self.draw().data
            if not d["first"]:
                break
        self.assertTrue(d["compact"])  # R 重复抽到只回一行
        self.assertEqual(render.to_text(Reply("draw", d)).count("\n"), 0)
        self.assertIsNone(cards.build(Reply("draw", d)))

    def test_report(self):
        self.cfg.update(daily_limit=0)
        for _ in range(4):
            self.draw("u1")
        self.draw("u2")
        today = self.svc.today()
        r = self.svc.report("g1", today)
        self.assertEqual((r.data["total"], r.data["players"]), (5, 2))
        self.assertIsNone(self.svc.report("g1", "2000-01-01"))
        self.assertIn("日报", render.to_text(r))

    def test_admin(self):
        self.svc.grant("g1", ["u1", "u2"], "结晶", 7)
        self.assertEqual(self.player("u2")["crystals"], 7)
        self.svc.grant("g1", ["u1"], "次数", 2)
        self.assertEqual(self.player()["bonus_draws"], 2)
        i = self.draw().data["id"]
        self.assertIn("已删除", self.svc.admin_delete("g1", i).data["text"])

    def test_every_reply_renders(self):
        self.cfg.update(daily_limit=0)
        for _ in range(3):
            self.draw()
        i = self.db.list_user("g1", "u1")[0]["id"]
        self.db.add_crystals("g1", "u1", 100)
        self.draw("u2")
        replies = [
            self.svc.collection("g1", "u1", "x"), self.svc.dex("g1", "u1", "x"),
            self.svc.ranking("g1"), self.svc.detail("g1", i), self.svc.bag("g1", "u1", "x"),
            self.svc.achievements("g1", "u1", "x"), self.svc.reroll("g1", "u1", i),
            self.svc.duel("g1", "u1", "x", "u2"), Reply("help"), self.svc.world_map("g1", "u1", "x"),
        ]
        self.cfg.update(rate_a=0, rate_s=0, rate_ss=0, rate_sss=1)
        replies.append(self.draw())
        for r in replies:
            self.assertTrue(render.to_text(r), r.kind)
            built = cards.build(r)
            if built:
                json.dumps(built[1], ensure_ascii=False)  # 模板数据必须能序列化发给渲染服务

    def test_pil_cards(self):
        """本地出图：每种卡片都能画出来，尺寸合理；卡片上的字自带字体都有。"""
        try:
            from PIL import Image

            from core import bench, pilcards
        except ImportError:
            self.skipTest("没有 Pillow")
        drawn = []
        orig = pilcards.Painter.text

        def spy(painter, x, y, s, *a, **k):
            drawn.append(s)
            return orig(painter, x, y, s, *a, **k)

        pilcards.Painter.text = spy
        try:
            self.cfg.update(daily_limit=0)
            replies = [self.svc.multi("g1", "u1", "x", 10, True)]
            for _ in range(5):
                replies.append(self.draw())
            i = self.db.list_user("g1", "u1")[0]["id"]
            replies += [self.svc.collection("g1", "u1", "x"), self.svc.dex("g1", "u1", "x"),
                        self.svc.ranking("g1"), self.svc.detail("g1", i)]
            self.cfg.update(rate_a=0, rate_s=0, rate_ss=0, rate_sss=1)
            sss = self.draw()
            replies += [sss, self.svc.detail("g1", sss.data["id"])]
            # 惠惠领域：建到酒馆、送了建筑惠惠、有建筑工
            self.cfg["domain"] = {"cobuild_points": 10500}
            self.svc.cobuild("g1", "u1", "x")
            self.svc.assign_builder("g1", "u1", i)
            self.clock.advance(3600)
            replies += [self.svc.domain("g1", "u1", "x"),
                        self.svc.detail("g1", self.db.owned_variant("g1", "u1", "建筑惠惠")[0]["id"])]
            self.db.add_crystals("g1", "u1", 1000)
            replies.append(self.svc.tavern("g1", "u1", "x"))
            replies.append(self.svc.tavern_recruit("g1", "u1", "x", 1))
            replies.append(self.svc.tavern("g1", "u1", "x"))  # 有一格已招募
            replies.append(self.svc.tavern_refresh("g1", "u1", "x"))
            kinds = set()
            for r in replies:
                if not cards.build(r):
                    continue
                data = pilcards.render(r)
                self.assertIsNotNone(data, r.kind)
                im = Image.open(__import__("io").BytesIO(data))
                self.assertEqual(im.format, "JPEG")
                self.assertEqual(im.width, pilcards.W)
                self.assertTrue(300 < im.height < 8000, (r.kind, im.height))
                kinds.add(r.kind)
            self.assertLessEqual({"draw", "multi", "collection", "dex", "ranking", "detail", "domain", "tavern"}, kinds)
            # 不出图的回复返回 None
            self.assertIsNone(pilcards.render(Reply("help")))
            # 测速能跑完
            report = bench.run(T, rounds=1)
            self.assertIn("十连", report)
            self.assertIn("地图", report)
        finally:
            pilcards.Painter.text = orig

        try:
            from fontTools.ttLib import TTFont
        except ImportError:
            self.skipTest("没有 fontTools，跳过字体覆盖检查")
        def is_emoji(c):
            o = ord(c)
            return o >= 0x1F000 or 0x2300 <= o < 0x2400 or 0x2600 <= o < 0x2800 or 0x2B00 <= o < 0x2C00 \
                or c in "\ufe0f\u200d"

        static = [(ROOT / "resources" / n).read_text(encoding="utf-8") for n in ("templates.json", "lore.json", "domain.json", "voices.json")]
        static.extend((ROOT / "core" / name).read_text(encoding="utf-8")
                      for name in ("service.py", "domain.py", "progress.py", "tavern.py", "collection.py", "dispatch.py",
                                   "growth.py", "research.py", "boss.py", "dialogue.py", "town.py", "voyage.py", "academy.py",
                                   "partners.py", "nursery.py", "stars.py", "render.py", "cards.py", "pilcards.py"))
        need = {c for t in static for c in t if ord(c) > 0x7F and not is_emoji(c)}
        need |= {c for t in drawn for c in t if not c.isspace()}  # 卡片上实际画出来的字，一个都不能缺
        for fn in ("NotoSansSC-Subset-Regular.ttf", "NotoSansSC-Subset-Bold.ttf"):
            cmap = TTFont(ROOT / "resources" / "fonts" / fn).getBestCmap()
            missing = sorted(c for c in need if ord(c) not in cmap)
            self.assertFalse(missing, f"{fn} 缺字：{''.join(missing)}")

class MigrationTest(unittest.TestCase):
    def test_v1_database_upgrades(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            conn = sqlite3.connect(path)
            conn.executescript("""
                CREATE TABLE huihui (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
                  user_id TEXT NOT NULL, variant TEXT NOT NULL, rarity TEXT NOT NULL,
                  rarity_rank INTEGER NOT NULL, data_json TEXT NOT NULL, created_at INTEGER NOT NULL);
                CREATE TABLE player (group_id TEXT NOT NULL, user_id TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
                  pity INTEGER NOT NULL DEFAULT 0, today_count INTEGER NOT NULL DEFAULT 0,
                  last_date TEXT NOT NULL DEFAULT '', PRIMARY KEY (group_id, user_id));
            """)
            r = GachaEngine(T, rng=random.Random(1)).draw(0, NORMAL_DAY)
            old = r.to_dict()  # 1.x 的格式：rarity 是评级，没有 tier
            old["rarity"] = old.pop("level")
            old.pop("tier")
            conn.execute("INSERT INTO huihui (group_id,user_id,variant,rarity,rarity_rank,data_json,created_at)"
                         " VALUES ('g','u',?,?,0,?,1796000000)",
                         (r.variant, "A", json.dumps(old, ensure_ascii=False)))
            conn.execute("INSERT INTO player (group_id,user_id,name,pity,today_count,last_date)"
                         " VALUES ('g','u','老玩家',3,1,'2026-11-30')")
            conn.commit()
            conn.close()
            db = Storage(path)
            p = db.get_player("g", "u", "2026-11-30")
            self.assertEqual((p["name"], p["pity"], p["today_count"], p["total_draws"]), ("老玩家", 3, 1, 1))
            self.assertEqual(p["experience"], 1)
            self.assertEqual(db.dex("g", "u"), {r.variant})
            self.assertEqual(db.dex_best("g", "u", r.variant), 0)
            svc = MegumiService(db, T, lambda k, d: d, lambda: datetime(2026, 11, 30, 12, tzinfo=TZ))
            svc.sync_tiers()  # 2.0：按 templates.json 补上稀有度，并用旧数据补出抽卡记录
            svc.sync_tiers()  # 再跑一次不会重复补
            row = db.get_megumi("g", 1)
            self.assertEqual(row["status"], "idle")
            self.assertEqual((row["result"].level, row["result"].tier), ("A", T.tier_of(r.variant)))
            self.assertEqual(len(db.day_draws("g", "2026-11-30")), 1)
            db.close()
            Storage(path).close()  # 重复打开不报错


class HelpTest(unittest.TestCase):
    def test_help_index_and_topics(self):
        index = render.help_text()
        self.assertLessEqual(len(index.splitlines()), 15, "目录要短")
        self.assertNotIn("发放结晶", index)  # 管理指令不放在目录里
        for topic in render.HELP_SECTIONS:
            self.assertIn(f"惠惠帮助 {topic}", index)
            self.assertEqual(render.help_text(f" {topic}"), render.HELP_SECTIONS[topic])
        self.assertIn("惠惠招募", render.help_text("酒馆"))  # 别名
        self.assertEqual(render.help_text("全部"), render.HELP)
        self.assertEqual(render.help_text("乱写"), index)
        # 全部指令都还在完整版里
        for cmd in ("惠惠档案", "惠惠许愿", "惠惠对决", "惠惠酒馆刷新", "惠惠管理 更新公告"):
            self.assertIn(cmd, render.HELP)


class NoticeTest(unittest.TestCase):
    LOG = notice.load_changelog(ROOT / "CHANGELOG.md")

    def test_changelog_has_current_version(self):
        ver = notice.read_version(ROOT / "metadata.yaml")
        self.assertRegex(ver, r"^\d+\.\d+\.\d+$")
        self.assertTrue(self.LOG.get(ver), "CHANGELOG.md 里缺当前版本给玩家看的条目")

    def test_only_player_lines(self):
        items = self.LOG["2.2.0"]
        self.assertEqual(len(items), 4)  # 一级条目 5 条，去掉 WebUI 那条
        self.assertFalse(any(i.startswith(("WebUI", "配置")) for i in items))
        self.assertFalse(any("酒鬼惠惠" in i for i in items), "子条目不应该进公告")
        self.assertEqual(self.LOG["2.1.1"], [])  # 只改了配置说明
        self.assertEqual(len(self.LOG["2.3.0"]), 1)  # 管理员和 WebUI 两条不发

    def test_notes_since(self):
        log = self.LOG
        self.assertEqual(notice.notes_since(log, "", "2.2.0"), log["2.2.0"])
        self.assertEqual(notice.notes_since(log, "2.0.5", "2.2.0"), log["2.2.0"] + log["2.1.1"] + log["2.1.0"])
        self.assertEqual(notice.notes_since(log, "2.2.0", "2.2.0"), [])
        self.assertEqual(notice.version_key("v2.10.0") > notice.version_key("2.9.9"), True)

    def test_compose(self):
        text = notice.compose("", "2.2.0", self.LOG["2.2.0"])
        self.assertTrue(text.startswith("📢 惠惠大陆大冒险更新到 v2.2.0 啦！\n· 惠惠领域可以升级建筑了"))
        self.assertTrue(text.endswith("发送「惠惠帮助」查看全部指令。"))
        self.assertIn(notice.NO_CHANGES, notice.compose("  ", "2.1.1", []))
        # 自定义文字里别的花括号原样保留，不会报错
        self.assertEqual(notice.compose("{群名} 更新 v{version}：{changes}", "9.9", ["a"]), "{群名} 更新 v9.9：· a")
        self.assertEqual(notice.compose("今晚维护", "9.9", ["a"]), "今晚维护")
        many = notice.compose("{changes}", "1", [str(i) for i in range(12)])
        self.assertEqual(many.count("· "), notice.MAX_LINES)
        self.assertTrue(many.endswith("……还有 4 项"))

    def test_storage_notice_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Storage(Path(tmp) / "t.db")
            db.touch_group("g1", "umo1", "2.3.0")  # 新群记成已看过当前版本
            db.touch_group("g1", "umo2", "9.9.9")  # 老群再说话只更新会话，不动公告版本
            g = db.groups()[0]
            self.assertEqual((g["umo"], g["notice_version"]), ("umo2", "2.3.0"))
            db.set_notice_version("g1", "2.4.0")
            self.assertEqual(db.groups()[0]["notice_version"], "2.4.0")
            db.close()


if __name__ == "__main__":
    unittest.main()
