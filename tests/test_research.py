"""研究院与原领域队列共用时钟、施工队和结算事务。"""
from contextlib import closing
import random
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from core import render
from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage


class ResearchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "megumi.db"
        self.now = datetime(2026, 12, 16, 23, 30)
        self.config = {"domain": {"cobuild_points": 1000}, "cooldown_seconds": 0}
        self.t = Templates.load(Path(__file__).resolve().parents[1] / "resources/templates.json")
        self.open_db()

    def open_db(self):
        self.db = Storage(self.path)
        self.addCleanup(self.db.close)
        self.svc = MegumiService(self.db, self.t, self.config.get, lambda: self.now, rng=random.Random(7))

    def lab(self, action="研究院", arg="", uid="u", gid="g", **kw):
        return render.to_text(self.svc.research(gid, uid, uid, action, arg, **kw))

    def setup_lab(self, level=1):
        self.svc.cobuild("g", "u", "甲")
        for i in range(1, level + 1):
            self.db.domain_mark_done("g", f"base{i}", 1)
            self.db.domain_mark_done("g", f"lab{i}", 1)

    def state(self):
        return self.db.domain_get("g")

    def give(self, uid="u"):
        r = self.svc.engine().build(self.t.variants[0])
        r.stats["智力"] = 10
        return self.db.insert_megumi("g", uid, r, self.svc.today())

    def test_construction_restores_original_project_and_checks_base(self):
        self.assertIn("主基地", self.lab("建造"))
        self.config["domain"]["cobuild_points"] = 1450
        self.svc.cobuild("g", "u", "甲")
        self.assertIn("1000", self.lab("建造"))
        self.assertIn("研究院", self.svc.domain("g", "u", "甲").data["current"]["title"])
        self.assertEqual(self.state()["progress"], 450)
        self.assertIn("研究院", self.svc.cobuild("g", "v", "乙").data["text"])
        self.assertEqual(self.state()["progress"], 900)
        self.assertIn("lab1", self.db.domain_done("g"))
        self.assertIn("主基地", self.lab("升级"))
        self.assertIn("主基地", self.lab(gid="other"))

    def test_build_and_research_exclude_until_parallel(self):
        self.setup_lab()
        self.db.domain_mark_done("g", "base2", 1)
        self.lab("研究", "建造共研")
        self.assertIn("研发中", self.lab("升级"))
        for n in range(10):
            self.lab("共研", uid=str(n))
        self.assertIn("parallel", self.db.technologies("g"))
        self.assertIn("5000", self.lab("升级"))
        self.lab("共研", "自动研发")
        self.assertEqual(self.state()["tech_progress"], 100)
        self.assertIn("lab1", self.db.domain_done("g"))
        self.config["domain"]["cobuild_points"] = 5000
        self.svc.cobuild("g", "x", "丙")
        self.assertIn("lab2", self.db.domain_done("g"))
        self.assertEqual(self.state()["tech_progress"], 100)

    def test_upgrade_blocks_new_project_and_does_not_spend_daily_credit(self):
        self.setup_lab()
        self.db.domain_mark_done("g", "base2", 1)
        self.lab("升级")
        self.assertIn("升级", self.lab("共研", "惠惠派发"))
        self.assertEqual(self.state()["tech_key"], "")
        self.config["domain"]["cobuild_points"] = 5000
        self.svc.cobuild("g", "x", "丙")
        self.lab("共研", "惠惠派发")
        self.assertEqual(self.state()["tech_progress"], 100)

    def test_daily_credit_and_worker_survive_restart_and_exclude_other_actions(self):
        self.setup_lab()
        key = ("group:g", "bot", "u", "123")
        self.lab("共研", message_key=key)
        self.assertIn("已处理", self.lab("共研", message_key=key))
        self.lab("共研")
        self.assertEqual(self.state()["tech_progress"], 100)
        i, j = self.give(), self.give()
        self.lab("研发", f"#{i}")
        self.lab("研发", f"#{j}")
        self.assertEqual(self.db.get_megumi("g", i)["status"], "research")
        self.assertEqual(self.db.get_megumi("g", j)["status"], "idle")
        self.lab("撤研", f"#{i}", uid="v")
        for reply in (self.svc.gift("g", "u", i, "x"), self.svc.decompose("g", "u", i, True),
                      self.svc.reroll("g", "u", i), self.svc.assign_builder("g", "u", i),
                      self.svc.dispatch("g", "u", i), self.svc.collection("g", "u", "甲", "研发中")):
            self.assertIn("研发", render.to_text(reply))
        self.db.close()
        self.now += timedelta(hours=2)
        self.open_db()
        self.lab("共研")
        self.assertEqual(self.state()["tech_progress"], 220)
        self.lab("撤研", f"#{i}")
        self.now += timedelta(hours=2)
        self.svc.domain_tick("g")
        self.assertEqual(self.state()["tech_progress"], 220)
        self.assertEqual(self.db.get_megumi("g", i)["status"], "idle")

    def test_researcher_is_sent_once_to_all_players_and_newcomers(self):
        self.setup_lab()
        self.db.update_player("g", "v", name="乙")
        self.db.update_player("other", "x", name="丙")
        self.config["research"] = {"daily_points": 3000}
        self.lab("共研", "惠惠派发")
        self.lab()
        self.lab(uid="late")
        for uid in ("v", "u", "late"):
            rows = self.db.owned_variant("g", uid, "研究员惠惠")
            self.assertEqual(len(rows), 1)
            r = rows[0]["result"]
            self.assertEqual((r.tier, r.stats["智力"], self.svc.lab.rate(r)), ("SSR", 10, 15))
        self.assertFalse(self.db.list_user("other", "x"))
        self.assertEqual(self.db.get_player("g", "v", self.svc.today())["total_draws"], 0)
        self.assertEqual(self.db.day_draws("g", self.svc.today()), [])
        self.assertIn("不在卡池", self.svc.wish("g", "u", "研究员").data["text"])

    def test_offline_cutover_does_not_apply_new_build_rate_retroactively(self):
        self.setup_lab()
        self.lab("研究", "自动建造")
        i = self.give()
        self.lab("研发", str(i))
        self.now += timedelta(hours=202)
        text = self.svc.domain_tick("g")
        self.assertIn("自动建造", text)
        self.assertAlmostEqual(self.state()["progress"], 30)
        self.assertEqual(self.db.get_megumi("g", i)["status"], "idle")
        self.assertEqual(self.svc.domain_tick("g"), "")
        self.assertEqual(self.state()["tech_key"], "")
        self.assertIn("自动建造 LV.1 · 每小时 +15 建造值", self.lab())

    def test_prerequisites_and_highest_level_only(self):
        self.setup_lab(3)
        self.assertIn("先", self.lab("研究", "自动研发 2"))
        self.config["research"] = {"daily_points": 3000}
        self.lab("共研", "自动研发")
        self.lab("研究", "自动研发 2")
        self.now += timedelta(hours=400)
        self.svc.domain_tick("g")
        self.lab("研究", "自动研发 3")
        self.now += timedelta(hours=2)
        self.svc.domain_tick("g")
        self.assertEqual(self.state()["tech_progress"], 70)
        self.assertIn("研发中", self.lab("研究", "语录附带"))
        self.assertIn("自动研发", self.lab())

    def test_failed_gift_transaction_can_retry(self):
        self.setup_lab()
        self.config["research"] = {"daily_points": 3000}
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("""CREATE TRIGGER fail_gift BEFORE INSERT ON megumi
                BEGIN SELECT RAISE(ABORT, 'failed gift'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.lab("共研", "惠惠派发")
            self.assertNotIn("gift", self.db.technologies("g"))
            conn.execute("DROP TRIGGER fail_gift")
        self.lab("共研", "惠惠派发")
        self.assertIn("gift", self.db.technologies("g"))

    def test_quote_cooldown_and_dispatch_shift_isolate_gacha(self):
        from unittest.mock import patch
        from core.research import dispatch_weights
        from core import pilcards
        self.setup_lab()
        self.config["research"] = {"daily_points": 3000}
        before = self.svc.engine().weights.copy()
        self.lab("共研", "语录附带")
        with patch.object(self.svc.quote_rng, "random", return_value=0.049):
            quote = self.svc.quote("g")
            self.assertIn("语录", render.to_text(quote))
            self.assertTrue(pilcards.render(quote))
            self.assertIsNone(self.svc.quote("g"))
            self.assertIsNone(self.svc.quote("other"))
        self.assertEqual(dispatch_weights(before, {"summon1", "summon2"}), {"R": 81, "SR": 17, "SSR": 2})
        self.assertEqual(self.svc.engine().weights, before)

    def test_full_technology_tree_after_main_queue_completes(self):
        from core.research import TREE
        from core import pilcards
        self.config["domain"]["cobuild_points"] = 200000
        self.svc.cobuild("g", "u", "甲")
        self.assertEqual(len(TREE), 14)
        for n, cost in enumerate((1000, 5000, 10000), 1):
            self.assertIn(str(cost), self.lab("建造" if n == 1 else "升级"))
            self.config["domain"]["cobuild_points"] = cost
            self.svc.cobuild("g", f"b{n}", "乙")
            self.assertIn(f"lab{n}", self.db.domain_done("g"))
            for tech in TREE.values():
                if tech.level != n:
                    continue
                self.config["research"] = {"daily_points": tech.cost}
                self.assertIn("研发完成", self.lab("共研", tech.title, uid="u" + tech.key))
        self.assertEqual(self.db.technologies("g"), set(TREE))
        self.assertIn("14/14", self.lab())
        self.assertIn("每小时 +55 建造值", self.lab())
        self.assertTrue(pilcards.render(self.svc.research("g", "u", "甲", "研究院")))
        self.assertEqual(self.svc._auto_build("g"), 55)
        done = self.svc.domain("g", "u", "甲").data
        self.assertEqual(done["done"], done["total"])

    def test_disabled_domain_pauses_and_allows_recall(self):
        self.setup_lab()
        i = self.give()
        self.lab("研究", "自动建造")
        self.lab("研发", str(i))
        self.config["domain"]["enable"] = False
        self.now += timedelta(hours=12)
        self.svc.domain_tick("g")
        self.assertEqual(self.state()["tech_progress"], 0)
        self.assertIn("撤回", self.lab("撤研"))
        self.config["domain"]["enable"] = True
        self.now += timedelta(hours=2)
        self.svc.domain_tick("g")
        self.assertEqual(self.state()["tech_progress"], 0)
        self.assertIn("进驻", self.lab("研发", str(i)))

    def test_worker_finishes_before_manual_action_and_preserves_credit(self):
        self.setup_lab()
        self.lab("研究", "建造共研")
        self.lab("研发", str(self.give()))
        self.now += timedelta(hours=110)
        self.assertIn("研发完成", self.lab("共研"))
        self.assertEqual(self.state()["tech_progress"], 0)
        self.assertIn("100", self.lab("共研", "自动研发"))
        self.assertEqual(self.state()["tech_progress"], 100)

    def test_duplicate_draw_does_not_backdate_intelligence(self):
        self.setup_lab()
        self.lab("研究", "自动研发")
        v = self.t.variants[0]
        card = self.svc.engine().build(v)
        card.stats["智力"] = 4
        i = self.db.insert_megumi("g", "u", card, self.svc.today())
        self.lab("研发", str(i))
        self.now += timedelta(hours=4)
        self.db.update_player("g", "u", wish=v.name)
        self.svc.draw("g", "u", "甲")
        self.now += timedelta(hours=1)
        self.svc.domain_tick("g")
        self.assertEqual(self.state()["tech_progress"], 5 * 4)
        self.assertEqual(self.db.starlight("g", "u"), {v.name: 1})

    def test_newcomer_draw_gets_one_researcher_without_spending_a_draw(self):
        self.setup_lab()
        self.config["research"] = {"daily_points": 3000}
        self.lab("共研", "惠惠派发")
        text = render.to_text(self.svc.draw("g", "new", "乙"))
        self.assertIn("研究员惠惠 #", text)
        self.lab(uid="new")
        self.assertEqual(len(self.db.owned_variant("g", "new", "研究员惠惠")), 1)
        self.assertEqual(self.db.get_player("g", "new", self.svc.today())["total_draws"], 1)
        self.assertEqual(len(self.db.day_draws("g", self.svc.today())), 1)
