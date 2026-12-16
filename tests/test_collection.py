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
        card.stats["力量"] = power
        return self.db.insert_megumi("g", "u", card, self.svc.today())

    def view(self, query=""):
        return self.svc.collection("g", "u", "甲", query)

    def test_page_and_combined_filter(self):
        ids = [self.give("SSR", "SSS", n) for n in range(1, 18)]
        self.give("SSR")
        self.db.update_megumi(ids[-1], status="build")
        reply = self.view("ssr SSS 空闲 力量")
        self.assertEqual(len(reply.data["items"]), 15)
        self.assertEqual(reply.data["items"][0]["id"], ids[-2])
        self.assertIn("力量 16", render.to_text(reply))
        self.assertIn("我的惠惠 ssr SSS 空闲 力量 2", cards.build(reply)[1]["hint"])
        last = self.view("SSR SSS 空闲 力量 2")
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
