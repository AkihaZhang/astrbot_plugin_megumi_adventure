"""酒馆不能在招募时悄悄调整旧栏位的顺序或重新出售。"""

import json
import random
import unittest
from datetime import datetime
from pathlib import Path

from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage


class TavernTest(unittest.TestCase):
    def setUp(self):
        self.db = Storage(":memory:")
        self.addCleanup(self.db.close)
        templates = Templates.load(Path(__file__).resolve().parents[1] / "resources" / "templates.json")
        self.svc = MegumiService(self.db, templates, {}.get, lambda: datetime(2026, 11, 30), rng=random.Random(4))
        self.db.domain_mark_done("g", "tavern1", 1)
        self.db.update_player("g", "u", crystals=500, tavern_date=self.svc.today())

    def test_invalid_batch_never_spends_or_regenerates_on_recruit(self):
        for raw in ("null", "{}", "broken", "[]", '[{"v":"行商惠惠"}]',
                    '[{"v":"建筑惠惠","sold":false}]', '[{"v":"行商惠惠","sold":0}]'):
            with self.subTest(raw=raw):
                self.db.update_player("g", "u", tavern_slots=raw)
                self.assertEqual(self.svc.tavern_recruit("g", "u", "甲", 1).kind, "msg")
                self.assertEqual(self.db.get_player("g", "u", self.svc.today())["crystals"], 500)
                self.assertFalse(self.db.list_user("g", "u"))
        self.assertEqual(self.svc.tavern_refresh("g", "u", "甲").kind, "tavern")
        self.assertEqual(self.svc.tavern_recruit("g", "u", "甲", 1).kind, "draw")

    def test_missing_variant_keeps_other_slots_and_paid_refresh_count(self):
        rows = [{"v": "不存在", "sold": False}, {"v": "酒鬼惠惠", "sold": True},
                {"v": "行商惠惠", "sold": False}]
        self.db.update_player("g", "u", tavern_slots=json.dumps(rows), tavern_free=2, tavern_paid=2)
        for pos in (1, 2):
            self.assertEqual(self.svc.tavern_recruit("g", "u", "甲", pos).kind, "msg")
        data = self.svc.tavern("g", "u", "甲").data
        self.assertEqual(data["refresh_cost"], 8)
        self.assertIn((2, "sold"), [(i["no"], i["state"]) for i in data["items"]])
        result = self.svc.tavern_recruit("g", "u", "甲", 3)
        self.assertEqual(result.data["result"].variant, "行商惠惠")
        self.assertEqual(self.svc.tavern_recruit("g", "u", "甲", 1).kind, "msg")

    def test_yesterdays_number_cannot_buy_an_unseen_new_offer(self):
        self.db.update_player("g", "u", tavern_date="2026-11-29",
                              tavern_slots='[{"v":"行商惠惠","sold":false}]')
        self.assertEqual(self.svc.tavern_recruit("g", "u", "甲", 1).kind, "msg")
        self.assertEqual(self.db.get_player("g", "u", self.svc.today())["crystals"], 500)
        shown = self.svc.tavern("g", "u", "甲").data["items"][0]
        self.assertEqual(self.svc.tavern_recruit("g", "u", "甲", 1).data["result"].variant, shown["variant"])

    def test_free_refresh_does_not_generate_spending(self):
        for _ in range(3):
            self.svc.tavern_refresh("g", "u", "甲")
        self.svc.tavern_recruit("g", "u", "甲", 1)
        page = self.db.ledger_page("g", "u", self.svc.today(), 1)
        self.assertEqual([e["reason"].split()[0] for e in page["entries"] if e["delta"] < 0],
                         ["招募", "酒馆刷新"])
        self.assertEqual(page["balance"], 500 + page["income"] - page["spent"])
