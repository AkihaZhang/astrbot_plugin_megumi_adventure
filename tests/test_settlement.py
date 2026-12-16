"""派遣结算和多种保底同时触发时的回归测试。"""

import random
import unittest
from datetime import datetime
from pathlib import Path

from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage


class SettlementTest(unittest.TestCase):
    def setUp(self):
        self.db = Storage(":memory:")
        self.addCleanup(self.db.close)
        self.t = Templates.load(Path(__file__).resolve().parents[1] / "resources" / "templates.json")
        self.now = datetime(2026, 12, 16, 12)
        self.cfg = {"cooldown_seconds": 0, "daily_limit": 0, "hidden_rate": 0, "festival_rate": 0}
        self.svc = MegumiService(self.db, self.t, self.cfg.get, lambda: self.now, rng=random.Random(1))

    def test_harvest_credits_all_maxed_duplicates_once(self):
        self.cfg.update(dispatch_find_rate=100, pole_hidden_rate=100, rate_r=1, rate_sr=0, rate_ssr=0)
        self.svc.dispatch_rate = lambda *args: 1.0
        # 北部门户区的常驻 R、极点能带回的两种 UR 都已经满级。
        for variant, dest in [(self.t.find("行商"), "north_gate"), (self.t.hidden[0], "pole"),
                              (self.t.hidden[1], "")]:
            card = self.svc.engine().build(variant, level="SSS")
            i = self.db.insert_megumi("g", "u", card, self.svc.today())
            if dest:
                self.db.update_megumi(i, status="dispatch", dispatch_region=dest, dispatch_end=1)
        self.db.update_player("g", "u", crystals=11)
        data = self.svc.harvest("g", "u").data
        self.assertCountEqual([f["gain"] for f in data["finds"]], [3, 50])
        base = sum(e["gain"] for e in data["events"])
        rewards = sum(a["reward"] for a in data["achievements"])
        expected = 11 + base + 3 + 50 + rewards
        self.assertEqual(self.svc.bag("g", "u", "玩家").data["crystals"], expected)
        self.assertEqual(data["crystals"], base + 3 + 50)
        self.assertEqual(self.svc.harvest("g", "u").kind, "msg")
        self.assertEqual(self.svc.bag("g", "u", "玩家").data["crystals"], expected)

    def test_ssr_and_festival_guarantees_coincide(self):
        self.db.update_player("g", "u", pity=79, fest_key="christmas-2026", fest_pity=14)
        data = self.svc.draw("g", "u", "玩家").data
        self.assertEqual(data["result"].tier, "SSR")
        self.assertTrue(data["result"].pity_triggered)
        self.assertTrue(data["fest_forced"])
        p = self.db.get_player("g", "u", self.svc.today())
        self.assertEqual((p["pity"], p["fest_pity"]), (0, 0))

    def test_missing_festival_ssr_keeps_festival_guarantee(self):
        fest = self.t.active_festival(self.now.date())
        fest.variants = [v for v in fest.variants if v.tier == "SR"]
        self.db.update_player("g", "u", pity=79, fest_key="christmas-2026", fest_pity=14)
        data = self.svc.multi("g", "u", "玩家", 1, False).data
        self.assertEqual(data["items"][0]["tier"], "SSR")
        self.assertEqual(data["fest_left"], 1)
        self.assertTrue(self.svc.draw("g", "u", "玩家").data["fest_forced"])

    def test_ten_pull_minimum_defers_incompatible_festival(self):
        for variant in self.t.active_festival_variants(self.now.date()):
            variant.tier = "R"
        self.cfg.update(rate_r=1, rate_sr=0, rate_ssr=0, festival_pity=10)
        data = self.svc.multi("g", "u", "玩家", 10, True).data
        self.assertEqual(data["items"][-1]["tier"], "SR")
        self.assertEqual(data["fest_left"], 1)
        self.assertTrue(self.svc.draw("g", "u", "玩家").data["fest_forced"])

    def test_wish_and_hidden_keep_unmet_guarantees(self):
        self.cfg["hidden_rate"] = 100
        self.db.update_player("g", "u", pity=79, fest_key="christmas-2026", fest_pity=14, wish="行商惠惠")
        wish = self.svc.multi("g", "u", "玩家", 1, False).data
        self.assertEqual(wish["items"][0]["variant"], "行商惠惠")
        self.assertEqual((wish["pity_left"], wish["fest_left"]), (1, 1))
        self.assertEqual(self.svc.bag("g", "u", "玩家").data["pity_left"], 1)
        hidden = self.svc.multi("g", "u", "玩家", 1, False).data
        self.assertEqual(hidden["items"][0]["tier"], "UR")
        self.assertEqual((hidden["pity_left"], hidden["fest_left"]), (80, 1))
        self.cfg["hidden_rate"] = 0
        self.assertTrue(self.svc.draw("g", "u", "玩家").data["fest_forced"])

    def test_wished_festival_only_counts_for_current_event(self):
        for wish, left in [("情人惠惠", 1), ("圣诞树惠惠", 15)]:
            with self.subTest(wish=wish):
                self.db.update_player("g", "u", fest_key="christmas-2026", fest_pity=14, wish=wish)
                data = self.svc.multi("g", "u", "玩家", 1, False).data
                self.assertEqual(data["items"][0]["variant"], wish)
                self.assertEqual(data["fest_left"], left)

    def test_new_year_in_same_event_preserves_festival_pity(self):
        self.t.active_festival(self.now.date()).end = (1, 3)
        self.db.update_player("g", "u", fest_key="christmas-2026", fest_pity=14)
        self.now = datetime(2027, 1, 1, 12)
        self.assertTrue(self.svc.draw("g", "u", "玩家").data["fest_forced"])
