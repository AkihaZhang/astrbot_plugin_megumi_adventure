"""领域扩建、常驻经营和协作奖励使用与原有玩法相同的存档与事务。"""
import random
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import cards, pilcards, render
from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage


class TownTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game.db"
        self.now = datetime(2026, 12, 20, 23, 30, tzinfo=timezone(timedelta(hours=8)))
        self.cfg = {"domain": {"cobuild_points": 1300}}
        self.t = Templates.load(Path(__file__).resolve().parents[1] / "resources/templates.json")
        self.open()
        self.svc.cobuild("g", "u", "小夏")
        self.i = self.give("u")

    def open(self):
        self.db = Storage(self.path)
        self.addCleanup(self.db.close)
        self.svc = MegumiService(self.db, self.t, self.cfg.get, lambda: self.now, rng=random.Random(27))

    def give(self, uid, name="魔女"):
        r = self.svc.engine().build(self.t.find(name))
        r.stats = dict.fromkeys(r.stats, 8)
        return self.db.insert_megumi("g", uid, r, self.svc.today())

    def build(self, *keys):
        for key in keys:
            self.db.domain_mark_done("g", key, int(self.now.timestamp()))

    def town(self, action, arg="", uid="u", **kwargs):
        return self.svc.town("g", uid, "玩家" + uid, action, arg, **kwargs)

    def say(self, *args, **kwargs):
        return render.to_text(self.town(*args, **kwargs))

    def player(self, uid="u"):
        return self.db.get_player("g", uid, self.svc.today())

    def test_priority_preserves_work_and_carries_through_research(self):
        self.assertIn("LV.2", self.say("扩建", "远征基地"))
        self.assertIn("开工", self.say("扩建", "农场"))
        self.assertIn("正在", self.say("扩建", "学院"))
        self.cfg["domain"]["cobuild_points"] = 500
        self.svc.cobuild("g", "a", "甲")
        self.assertEqual(self.db.domain_get("g")["progress"], 300)
        self.svc.research("g", "a", "甲", "建造")
        self.db.close()
        self.open()
        self.assertIn("研究院", self.svc.domain("g", "u", "").data["current"]["title"])
        self.cfg["domain"]["cobuild_points"] = 1350
        self.svc.cobuild("g", "b", "乙")
        current = self.svc.domain("g", "u", "").data["current"]
        self.assertEqual((current["title"], current["progress"]), ("惠惠农场", 850))
        self.svc.cobuild("g", "c", "丙")
        self.assertIn("farm", self.db.domain_done("g"))
        self.assertEqual(self.db.domain_get("g")["progress"], 1300)
        self.assertIn("已建成", self.say("扩建", "惠惠农场"))

    def test_harvest_stacking_gift_cost_and_restart(self):
        self.assertIn("扩建", self.say("农场", "收获"))
        self.build("farm")
        self.say("农场")
        self.assertEqual(self.player()["flowers"], 0)
        key = ("g", "bot", "u", "101")
        self.say("农场", "收获", message_key=key)
        self.assertIn("已处理", self.say("农场", "收获", message_key=key))
        self.say("农场", "收获")
        self.assertEqual((self.player()["flowers"], self.player()["notes"]), (1, 2))
        self.assertIn("花束", render.to_text(self.svc.interact("g", "u", self.i, True)))
        self.assertEqual((self.player()["flowers"], self.player()["crystals"]), (0, 0))
        self.db.close()
        self.open()
        self.now += timedelta(days=6)
        self.say("农场", "收获")
        self.assertEqual((self.player()["flowers"], self.player()["notes"]), (3, 8))
        self.db.update_megumi(self.i, bond=100)
        self.svc.interact("g", "u", self.i, True)
        self.assertEqual(self.player()["flowers"], 3)
        self.cfg["growth"] = {"gift_cost": 0}
        self.svc.interact("g", "u", self.give("u"), True)
        self.assertEqual(self.player()["flowers"], 3)

    def test_academy_all_variants_and_training(self):
        from core.academy import COURSES
        from core.boss import power
        self.assertEqual(set(COURSES), {v.name for v in self.t.all_variants()})
        self.build("academy")
        self.db.update_player("g", "u", notes=20)
        for i in ("#0", "#1 #2", str(self.give("other")), "确认"):
            self.say("研习", i)
        self.assertEqual(self.player()["notes"], 20)
        row = self.db.get_megumi("g", self.i)
        weak = COURSES[row["result"].variant][1]
        before = power(row, weak)
        for n in range(1, 4):
            self.assertIn(f"LV.{n}", self.say("研习", f"#{self.i}"))
        self.assertIn("满级", self.say("研习", str(self.i)))
        self.assertEqual(self.player()["notes"], 8)
        self.assertEqual(power(self.db.get_megumi("g", self.i), weak), before + 9)
        self.assertIn("LV.3", render.to_text(self.svc.detail("g", self.i)))
        self.svc.gift("g", "u", self.i, "z")
        self.assertEqual(self.db.get_megumi("g", self.i)["training"], 3)

    def test_market_rotation_and_duplicate_purchase(self):
        self.build("market")
        offers = self.town("神秘商店").data["offers"]
        self.assertEqual(len(offers), 3)
        item = offers[0]
        self.assertIn("不足", self.say("购买", item))
        self.db.update_player("g", "u", crystals=100)
        self.say("购买", "1")
        self.assertEqual(self.player()["crystals"], 100)
        self.say("购买", item)
        after = self.player()["crystals"]
        self.assertLess(after, 100)
        self.db.close()
        self.open()
        self.assertIn("已购买", self.say("购买", item))
        self.assertEqual(self.player()["crystals"], after)
        self.assertIn("神秘商店", render.to_text(self.svc.ledger("g", "u", "小夏")))
        self.now += timedelta(minutes=30)
        self.assertNotEqual(set(offers), set(self.town("神秘商店").data["offers"]))
        common = next(iter(set(offers) & set(self.town("神秘商店").data["offers"])))
        self.say("购买", common)
        self.assertLess(self.player()["crystals"], after)

    def test_relay_contributions_locked_once_and_rewards_include_latecomers(self):
        self.build("outpost", "museum")
        self.say("远征", str(self.i))
        self.svc.gift("g", "u", self.i, "z")
        self.assertIn("已出战", self.say("远征", str(self.i), "z"))
        self.assertIn("已出战", self.say("远征", str(self.give("u"))))
        self.assertEqual(self.player()["flowers"], 0)
        for uid in "abcde":
            self.say("远征", str(self.give(uid)), uid)
        for uid in "uabcde":
            self.assertEqual((self.player(uid)["flowers"], self.player(uid)["crystals"]), (1, 3))
        self.assertIn("6 人", self.say("远征"))
        self.assertIn("远征", self.say("纪念馆"))
        self.db.close()
        self.open()
        self.assertIn("6 人", self.say("远征"))
        self.now += timedelta(minutes=30)
        self.assertIn("0 人", self.say("远征"))
        self.assertIn("扩建", render.to_text(self.svc.town("b", "u", "甲", "远征", str(self.i))))

    def test_relay_settlement_rollback(self):
        self.build("outpost")
        for uid in "abc":
            self.say("远征", str(self.give(uid)), uid)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TRIGGER stop BEFORE INSERT ON crystal_ledger BEGIN SELECT RAISE(ABORT,'test'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                self.say("远征", str(self.i))
            self.assertIn("3 人", self.say("远征"))
            self.assertEqual(self.player()["flowers"], 0)
            conn.execute("DROP TRIGGER stop")
        self.say("远征", str(self.i))
        self.assertEqual(self.player()["crystals"], 3)

    def test_maintenance_weekly_claim_race(self):
        self.assertIn("共建", self.say("维护"))
        self.build(*(b.key for b in self.t.builds))
        self.assertIn("贡献", self.say("周常", "领取", "v"))
        other = self.svc
        self.open()
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = [pool.submit(s.town, "g", "u", "甲", "周常", "领取") for s in (self.svc, other)]
            for f in claims:
                f.result()
        self.assertEqual(self.player()["notes"], 4)
        self.now += timedelta(hours=1)
        self.assertIn("维护", self.say("维护"))
        self.assertIn("今天已", self.say("维护"))
        self.say("周常", "领取")
        self.assertEqual(self.player()["notes"], 8)

    def test_newcomer_can_still_claim_builder_after_maintenance(self):
        self.build(*(b.key for b in self.t.builds))
        self.say("维护", uid="new")
        self.svc.cobuild("g", "new", "新人")
        self.svc.cobuild("g", "new", "新人")
        self.assertEqual(len(self.db.owned_variant("g", "new", "建筑惠惠")), 1)
        self.assertEqual(self.player("new")["experience"], 10)

    def test_auto_builder_and_disabled(self):
        i = self.give("u", "建筑")
        self.assertIn(f"#{i}", self.say("自动建造"))
        self.assertEqual([r["id"] for r in self.db.builders("g")], [i])
        self.assertIn("已满", self.say("自动建造"))
        self.cfg["domain"]["enable"] = False
        self.build("farm")
        self.assertIn("没有开启", self.say("农场", "收获"))
        self.assertEqual(self.player()["flowers"], 0)
        self.svc.recall_builder("g", "u", i)
        self.assertFalse(self.db.builders("g"))

    def test_tech_vote_changes_and_expires_on_start(self):
        self.build("lab1")
        def research(action, arg="", uid="u"):
            return render.to_text(self.svc.research("g", uid, "甲", action, arg))
        research("投票", "自动建造")
        research("投票", "惠惠派发")
        research("投票", "自动研发", "b")
        research("投票", "自动研发", "c")
        self.assertIn("自动研发 LV.1", research("投票"))
        self.assertIn("自动研发", research("共研"))
        self.assertEqual(self.db.domain_get("g")["tech_key"], "study1")
        self.assertFalse(self.db.tech_votes("g"))
        self.assertIn("在研", research("投票", "自动研发"))
        self.assertIn("票", research("投票", "自动建造"))

    def test_cards_and_no_game_rng(self):
        self.build("farm", "market", "academy", "museum", "outpost")
        state = self.svc.rng.getstate()
        for cmd in ("扩建", "农场", "学院", "神秘商店", "远征", "纪念馆", "周常"):
            view = self.town(cmd)
            self.assertIsNotNone(cards.build(view), cmd)
            self.assertTrue(pilcards.render(view), cmd)
        self.assertEqual(self.svc.rng.getstate(), state)

    def test_poll_does_not_interrupt_or_clear_early(self):
        self.build("lab1")
        def lab(action, arg="", uid="u"):
            return render.to_text(self.svc.research("g", uid, "甲", action, arg))
        self.assertIn("LV.2", lab("投票", "自动建造 2"))
        lab("研究", "建造共研")
        lab("投票", "自动研发")
        lab("投票", "取消")
        self.assertFalse(self.db.tech_votes("g"))
        lab("投票", "自动研发")
        lab("投票", "惠惠派发", "v")
        self.cfg["research"] = {"daily_points": 1000}
        self.assertIn("研发完成", lab("共研"))
        self.assertEqual(len(self.db.tech_votes("g")), 2)
        self.assertIn("已", lab("共研"))
        self.assertIn("领先", lab("研究", "自动研发"))
        self.assertIn("惠惠派发", lab("共研", uid="w"))
        self.assertFalse(self.db.tech_votes("g"))

    def test_two_market_connections_only_charge_once(self):
        self.build("market")
        item = self.town("神秘商店").data["offers"][0]
        self.db.update_player("g", "u", crystals=100)
        other = self.svc
        self.open()
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(s.town, "g", "u", "甲", "购买", item) for s in (self.svc, other)]
            messages = [render.to_text(task.result()) for task in tasks]
        self.assertEqual(sum("花费" in text for text in messages), 1)
        ledger = self.db.ledger_page("g", "u", self.svc.today(), 1)
        self.assertEqual(len([r for r in ledger["entries"] if "神秘商店" in r["reason"]]), 1)

    def test_sold_out_and_material_balances_are_per_group(self):
        self.build("market", "farm")
        self.db.update_player("g", "u", crystals=100)
        self.say("农场", "收获")
        for item in self.town("神秘商店").data["offers"]:
            self.assertIn("花费", self.say("购买", item))
        self.db.domain_start("b", int(self.now.timestamp()))
        self.db.domain_mark_done("b", "market", 1)
        other = self.svc.town("b", "u", "甲", "神秘商店")
        self.assertIn("0/3", render.to_text(other))
        self.assertNotIn("已购买", render.to_text(other))
        self.assertEqual(self.db.get_player("b", "u", self.svc.today())["notes"], 0)
        self.assertEqual(self.player("v")["flowers"], 0)

    def test_worker_earnings_cross_midnight_and_resume_previous_project(self):
        self.cfg["domain"].update(cost_farm=12, weekly_goal=10)
        self.say("扩建", "农场")
        self.say("自动建造")
        self.now += timedelta(hours=2)
        self.assertIn("农场", self.svc.domain_tick("g"))
        self.assertAlmostEqual(self.db.domain_get("g")["progress"], 304)
        self.assertIn("已领取", self.say("周常", "领取"))
        self.assertEqual(self.db.domain_day("g", "2026-12-21")["points"], 12)
        self.assertEqual(self.db.domain_day("g", "2026-12-20")["points"], 1304)
        self.assertTrue(self.db.quick_check())
