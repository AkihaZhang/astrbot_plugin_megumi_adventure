"""长期养成与已有卡片数据、结算、重放和配置的兼容。"""
import random
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from core import cards, render
from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage


class GrowthTest(unittest.TestCase):
    def setUp(self):
        self.db = Storage(":memory:")
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 12, 17, 12)
        self.cfg = {"cooldown_seconds": 0, "dispatch_find_rate": 0, "harvest_day": False}
        t = Templates.load(Path(__file__).resolve().parents[1] / "resources/templates.json")
        self.svc = MegumiService(self.db, t, self.cfg.get, lambda: self.now, rng=random.Random(27))

    def give(self, name="猫娘", uid="u"):
        card = self.svc.engine().build(self.svc.t.find(name), level="SS")
        self.db.add_dex("g", uid, card.variant, card.rank)
        return self.db.insert_megumi("g", uid, card, self.svc.today())

    def player(self):
        return self.db.get_player("g", "u", self.svc.today())

    def test_daily_bond_gift_preserves_affection_and_validates_owner(self):
        i = self.give()
        old = self.db.get_megumi("g", i)["result"].affection
        self.svc.interact("g", "v", i, False)
        self.svc.interact("g", "u", i, True)
        self.assertEqual(self.db.get_megumi("g", i)["bond"], 0)
        self.db.update_player("g", "u", crystals=10)
        for _ in range(2):
            self.svc.interact("g", "u", i, True)
            self.svc.interact("g", "u", i, False)
        self.assertEqual(self.player()["crystals"], 8)
        self.assertEqual(self.db.get_megumi("g", i)["bond"], 8)
        self.now += timedelta(days=1)
        self.svc.interact("g", "u", i, False)
        self.assertEqual(self.db.get_megumi("g", i)["bond"], 11)
        self.assertEqual(self.db.get_megumi("g", i)["result"].affection, old)
        self.svc.gift("g", "u", i, "v")
        self.assertEqual(self.db.get_megumi("g", i)["bond"], 0)

    def test_relationship_unlocks_and_frame(self):
        i = self.give()
        for bond, word in [(0, "陌生"), (20, "熟悉"), (40, "朋友"), (60, "亲密"), (80, "挚友")]:
            self.db.update_megumi(i, bond=bond)
            self.assertIn(word, render.to_text(self.svc.detail("g", i)))
        self.assertIn("羁绊档案", render.to_text(self.svc.archive("g", "u", "猫娘")))
        self.db.update_megumi(i, bond=99)
        self.svc.interact("g", "u", i, False)
        self.assertTrue(cards.build(self.svc.detail("g", i))[1]["bonded"])
        self.assertIn("已佩戴", render.to_text(self.svc.set_title("g", "u", "羁绊之证")))
        self.db.update_player("g", "u", crystals=10)
        self.svc.interact("g", "u", i, True)
        self.assertEqual(self.player()["crystals"], 10)

    def test_level_xp_and_milestone_only_once(self):
        self.db.update_player("g", "u", experience=809)
        key = ("g", "bot", "u", "1")
        for _ in range(2):
            self.svc.draw("g", "u", "甲", message_key=key)
        self.assertEqual(self.player()["experience"], 810)
        log = self.db.ledger_page("g", "u", self.svc.today(), 1)
        self.assertEqual([r["delta"] for r in log["entries"] if "等级" in r["reason"]], [5])
        self.svc.cobuild("g", "u", "甲")
        self.svc.cobuild("g", "u", "甲")
        self.assertEqual(self.player()["experience"], 820)
        self.svc.task_progress("g", "u", "duel")
        self.svc.task_progress("g", "u", "duel")
        self.assertEqual(self.player()["experience"], 825)
        self.assertIn("LV.10", render.to_text(self.svc.profile("g", "u", "甲")))

    def test_expedition_skills_and_config(self):
        cat = self.give()
        self.svc.dispatch("g", "u", cat)
        self.assertEqual(self.db.get_megumi("g", cat)["dispatch_end"], int(self.now.timestamp()) + 12960)
        self.cfg["growth"] = {"cat_speed": 0, "nurse_retry": 100}
        other = self.give("猫娘", "v")
        self.svc.dispatch("g", "v", other)
        self.assertEqual(self.db.get_megumi("g", other)["dispatch_end"], int(self.now.timestamp()) + 14400)
        nurse = self.give("护士")
        self.svc.dispatch("g", "u", nurse)
        self.db.update_megumi(nurse, dispatch_end=1)
        old_xp = self.player()["experience"]
        with patch.object(self.svc.rng, "random", side_effect=[0.99, 0, 0] + [0.9] * 15):
            event = self.svc.harvest("g", "u").data["events"][0]
        self.assertTrue(event["success"])
        self.assertEqual(self.db.get_megumi("g", nurse)["bond"], 1)
        self.assertEqual(self.player()["experience"], old_xp + 3)

    def test_first_paid_tavern_refresh_only(self):
        self.give("酒鬼")
        self.db.domain_mark_done("g", "tavern1", 1)
        self.db.update_player("g", "u", crystals=20, tavern_date=self.svc.today(), tavern_free=2)
        view = self.svc.tavern("g", "u", "甲").data
        self.assertEqual(view["refresh_cost"], 1)
        self.svc.tavern_refresh("g", "u", "甲")
        self.assertEqual(self.player()["crystals"], 19)
        self.svc.tavern_refresh("g", "u", "甲")
        self.assertEqual(self.player()["crystals"], 15)

    def test_profile_render_and_maid_reward_matches_recommendation(self):
        from core import pilcards
        from core.dispatch import reward
        i = self.give("女仆")
        self.db.update_megumi(i, bond=60)
        row = self.db.get_megumi("g", i)
        self.assertEqual(self.svc.growth.expedition(row).bonus, 0.03)
        region = self.svc.t.region("north_gate")
        card = row["result"]
        self.assertIn(card.variant, render.to_text(self.svc.plan_dispatch("g", "u")))
        self.svc.dispatch("g", "u", i, region.key)
        self.now += timedelta(hours=5)
        with patch.object(self.svc.rng, "random", return_value=0), patch.object(self.svc.rng, "randint", return_value=8):
            event = self.svc.harvest("g", "u").data["events"][0]
        self.assertEqual(event["gain"], reward(card, 8, region.mult * 1.1))
        self.assertTrue(pilcards.render(self.svc.profile("g", "u", "甲")))
        self.assertIn("羁绊 61", render.to_text(self.svc.collection("g", "u", "甲", "羁绊")))

    def test_skill_configuration_ranges_and_defaults(self):
        import json
        from core.maintenance import config_issues
        schema = json.loads((Path(__file__).resolve().parents[1] / "_conf_schema.json").read_text())
        cfg = {k: {item: field["default"] for item, field in schema[k]["items"].items()}
               for k in ("growth", "research")}
        self.assertFalse(config_issues(cfg.get))
        self.assertEqual(cfg["research"]["daily_points"], 100)
        cfg["research"]["per_intelligence"] = float("nan")
        cfg["growth"]["cat_speed"] = 100
        self.assertEqual(set(config_issues(cfg.get)), {"growth.cat_speed", "research.per_intelligence"})
