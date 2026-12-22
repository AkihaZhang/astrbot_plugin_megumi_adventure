"""持有列表、标记、所有权与转移。"""
import random
import unittest
from datetime import datetime
from pathlib import Path

from core import cards, render
from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage


class CollectionTest(unittest.TestCase):
    def setUp(self):
        self.db = Storage(":memory:")
        self.addCleanup(self.db.close)
        self.t = Templates.load(Path(__file__).resolve().parents[1] / "resources/templates.json")
        self.svc = MegumiService(self.db, self.t, {}.get, lambda: datetime(2026, 12, 16), rng=random.Random(1))

    def give(self, tier="R", level="A", power=1):
        variant = next(x for x in self.t.variants if x.tier == tier)
        card = self.svc.engine().build(variant, level=level)
        card.xp = 3430 if level == "SSS" else 0
        card.stats["力量"] = power
        return self.db.insert_megumi("g", "u", card, self.svc.today())

    def view(self, query=""):
        return self.svc.collection("g", "u", "甲", query)

    def test_page_and_combined_filter(self):
        ids = [self.give("SSR", "SSS", n) for n in range(1, 18)]
        self.give("SSR")
        self.db.update_megumi(ids[-1], status="build")
        reply = self.view("ssr 三阶 空闲 力量")
        self.assertEqual(len(reply.data["items"]), 15)
        self.assertEqual(reply.data["items"][0]["id"], ids[-2])
        self.assertIn("力量 16", render.to_text(reply))
        self.assertIn("我的惠惠 ssr 三阶 空闲 力量 2", cards.build(reply)[1]["hint"])
        last = self.view("SSR Lv.50 空闲 力量 2")
        self.assertEqual([i["id"] for i in last.data["items"]], ids[:1])
        self.assertIn("2/2", render.to_text(last))
        self.assertIn("战力", render.to_text(self.view("战力")))
        self.assertIn("没有符合", render.to_text(self.view("UR")))
        for invalid in ("0", "2 3", "3", "-1", "9" * 5000):
            self.assertEqual(self.view(invalid).kind, "msg")

    def test_lock_is_separate_from_favorite(self):
        i = self.give()
        self.give("SSR")
        self.db.update_player("g", "u", crystals=30)
        self.svc.set_flag("g", "u", i, "收藏")
        self.assertEqual(self.view().data["items"][0]["id"], i)
        self.assertFalse(self.db.get_megumi("g", i)["locked"])
        self.svc.set_flag("g", "u", i, "锁定")
        self.svc.set_flag("g", "other", i, "解锁")
        self.svc.set_flag("other", "u", i, "解锁")
        for reply in (self.svc.reroll("g", "u", i), self.svc.decompose("g", "u", i, True),
                      self.svc.gift("g", "u", i, "v"), self.svc.detail("g", i)):
            self.assertIn("锁定", render.to_text(reply))
        self.assertEqual(self.db.get_player("g", "u", self.svc.today())["crystals"], 30)
        name = self.db.get_megumi("g", i)["result"].variant
        self.assertEqual(self.view("锁定 收藏 " + name[:-2]).data["items"][0]["id"], i)
        self.svc.set_flag("g", "u", i, "解锁")
        self.svc.gift("g", "u", i, "v")
        row = self.db.get_megumi("g", i)
        self.assertEqual((row["user_id"], row["favorite"], row["locked"]), ("v", False, False))

    def test_each_card_displays_real_stats_in_all_modes(self):
        from core import pilcards
        self.give("R", power=1)
        i = self.give("SSR", "SSS")
        card = self.db.get_megumi("g", i)["result"]
        card.stats = {"魅力": 4, "智力": 10, "体力": 6, "速度": 5, "力量": 8}
        self.db.update_megumi(i, result=card, status="research", favorite=True, locked=True)
        for query in ("", "SSR", "智力", "研发中 力量"):
            reply = self.view(query)
            template, data = cards.build(reply)
            self.assertEqual(data["stat_names"], ["力量", "智力", "体力", "速度", "魅力"])
            self.assertEqual(data["items"][0]["stats"], card.stats)
            self.assertEqual(data["sort_stat"], query.split()[-1] if query and query != "SSR" else "")
            self.assertIn("it.stats", template)
            text = render.to_text(reply)
            self.assertIn("力量 8  智力 10  体力 6  速度 5  魅力 4", text)
            self.assertIn("收藏 · 锁定", text)
            self.assertIn("研发中", text)
            self.assertTrue(pilcards.render(reply))
        self.assertEqual(self.view().data["items"][1]["stats"]["力量"], 1)

    def test_collection_matches_detail_across_pages(self):
        for n in range(16):
            self.give("R", power=n % 10 + 1)
        for page in ("力量 1", "力量 2"):
            reply = self.view(page)
            for row in reply.data["items"]:
                detail = self.svc.detail("g", row["id"])
                self.assertEqual(row["stats"], detail.data["result"].stats)
