"""使用磁盘 SQLite 和真实触发器验证中断恢复、旧库迁移及每日状态。"""

import random
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage


class PersistenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "megumi.db"
        self.now = datetime(2026, 11, 28, 12)
        self.cfg = {"daily_limit": 10, "hidden_rate": 0, "domain": {"cobuild_points": 200000}}
        self.templates = Templates.load(Path(__file__).resolve().parents[1] / "resources" / "templates.json")
        self.open_db()

    def open_db(self):
        self.db = Storage(self.path)
        self.addCleanup(self.db.close)
        self.svc = MegumiService(self.db, self.templates, self.cfg.get, lambda: self.now, rng=random.Random(17))
        self.svc.sync_tiers()

    def sql(self, statement):
        conn = sqlite3.connect(self.path)
        try:
            conn.execute(statement)
            conn.commit()
        finally:
            conn.close()

    def player(self):
        return self.db.get_player("g", "u", self.svc.today())

    def test_interrupted_multi_leaves_no_partial_draws_or_rewards(self):
        self.sql("""CREATE TRIGGER fail_last BEFORE INSERT ON draw_log
                  WHEN (SELECT COUNT(*) FROM draw_log)=9
                  BEGIN SELECT RAISE(ABORT, 'failed draw'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "failed draw"):
            self.svc.multi("g", "u", "甲", 10, True)
        self.assertEqual(self.db.day_draws("g", self.svc.today()), [])
        self.assertFalse(self.db.dex("g", "u"))
        self.assertFalse(self.db.achievements("g", "u"))
        self.assertFalse(self.db.list_user("g", "u"))
        self.assertEqual(self.player()["total_draws"], 0)
        self.assertEqual(self.player()["crystals"], 0)
        self.sql("DROP TRIGGER fail_last")
        self.assertEqual(self.svc.multi("g", "u", "甲", 10, True).kind, "multi")
        self.db.close()
        self.open_db()
        self.assertEqual(len(self.db.day_draws("g", self.svc.today())), 10)
        self.assertEqual(self.player()["today_count"], 10)

    def test_failed_task_write_does_not_start_cooldown(self):
        self.sql("""CREATE TRIGGER fail_task BEFORE UPDATE OF task_date ON player
                  BEGIN SELECT RAISE(ABORT, 'failed task'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "failed task"):
            self.svc.draw("g", "u", "甲")
        self.sql("DROP TRIGGER fail_task")
        self.assertEqual(self.svc.draw("g", "u", "甲").kind, "draw")
        self.assertEqual(self.player()["today_count"], 1)

    def test_failed_decomposition_leaves_card_intact(self):
        draw_id = self.svc.draw("g", "u", "甲").data["id"]
        self.sql("""CREATE TRIGGER fail_credit BEFORE UPDATE OF crystals ON player
                  BEGIN SELECT RAISE(ABORT, 'failed credit'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "failed credit"):
            self.svc.decompose("g", "u", draw_id, True)
        self.assertIsNotNone(self.db.get_megumi("g", draw_id))

    def test_failed_recruit_does_not_charge_or_sell_slot(self):
        self.svc.cobuild("g", "u", "甲")
        self.db.add_crystals("g", "u", 500)
        self.svc.tavern("g", "u", "甲")
        prior = self.player()
        self.sql("""CREATE TRIGGER fail_sale BEFORE UPDATE OF tavern_slots ON player
                  BEGIN SELECT RAISE(ABORT, 'failed sale'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "failed sale"):
            self.svc.tavern_recruit("g", "u", "甲", 1)
        self.assertEqual(self.player(), prior)
        self.assertEqual(len(self.db.list_user("g", "u")), 1)

    def test_daily_progress_does_not_reappear_after_first_action(self):
        self.svc.task_progress("g", "u", "draw", 3)
        self.svc.task_progress("g", "u", "duel")
        self.now += timedelta(days=1)
        self.svc.task_progress("g", "u", "dispatch")
        self.assertEqual((self.player()["task_draw"], self.player()["task_duel"]), (0, 0))
        self.assertFalse(self.svc.task_progress("g", "u", "draw"))
        self.assertEqual(self.player()["task_done"], "dispatch")

    def test_restart_does_not_count_domain_gift_or_recruit_as_draws(self):
        self.svc.cobuild("g", "u", "甲")
        self.db.add_crystals("g", "u", 500)
        self.svc.tavern("g", "u", "甲")
        self.svc.tavern_recruit("g", "u", "甲", 1)
        self.db.close()
        self.open_db()
        self.assertEqual(self.player()["total_draws"], 0)
        self.assertEqual(self.db.day_draws("g", self.svc.today()), [])
        self.assertTrue(self.svc.draw("g", "u", "甲").data["tip"])

    def test_restart_does_not_share_recipient_progress_with_sender(self):
        item = self.svc.draw("g", "u", "甲").data
        variant = item["result"].variant
        self.svc.gift("g", "u", item["id"], "v")
        self.db.update_player("g", "v", wish=variant)
        self.svc.draw("g", "v", "乙")
        self.db.update_player("g", "v", fruit=6)
        self.svc.partner("g", "v", "喂养", item["id"], "6")
        self.db.close()
        self.open_db()
        self.assertEqual(self.db.dex_best("g", "u", variant), 0)
        self.assertEqual(self.db.dex_best("g", "v", variant), 1)
        self.assertEqual(self.db.starlight("g", "v"), {variant: 1})
        self.assertFalse(self.db.starlight("g", "u"))

    def test_newcomer_can_claim_after_completion_without_fake_contribution(self):
        self.svc.cobuild("g", "u", "甲")
        self.svc.cobuild("g", "v", "乙")
        self.now += timedelta(days=1)
        self.svc.cobuild("g", "v", "乙")
        self.assertEqual(len(self.db.owned_variant("g", "v", "建筑惠惠")), 1)
        self.assertNotIn("还没做", self.svc.bag("g", "v", "乙").data["cobuild"])
        self.assertEqual([c["user_id"] for c in self.db.domain_contrib("g")], ["u"])

    def test_ten_pulls_crossing_midnight_settle_on_one_day(self):
        first = datetime(2026, 11, 30, 23, 59, 59)
        after = first + timedelta(seconds=1)
        ticks = iter([first] * 4)
        service = MegumiService(self.db, self.templates, self.cfg.get, lambda: next(ticks, after))
        service.multi("g", "u", "甲", 10, True)
        self.assertEqual(len(self.db.day_draws("g", "2026-11-30")), 10)
        self.assertEqual(self.db.get_player("g", "u", "2026-11-30")["task_draw"], 10)
        self.assertEqual(self.db.get_player("g", "u", "2026-12-01")["today_count"], 0)

    def test_worker_points_split_at_local_midnight(self):
        self.now = datetime(2026, 11, 28, 23, 30)
        self.cfg["domain"]["cobuild_points"] = 1000
        self.svc.cobuild("g", "u", "甲")
        card = self.svc.draw("g", "v", "乙").data
        self.svc.assign_builder("g", "v", card["id"])
        hourly = card["result"].stats["力量"]
        self.now += timedelta(hours=2)
        self.svc.settle_domain("g")
        self.assertAlmostEqual(self.db.domain_day("g", "2026-11-28")["points"], 1000 + hourly / 2)
        self.assertAlmostEqual(self.db.domain_day("g", "2026-11-29")["points"], hourly * 1.5)
        self.assertAlmostEqual(self.db.domain_get("g")["progress"], hourly * 2)

    def test_bad_amounts_at_service_boundary_do_not_spend_or_grant(self):
        self.db.add_crystals("g", "u", 200)
        before = self.player()
        for n in (0, -1, 21):
            self.svc.multi("g", "u", "甲", n, False)
            self.svc.exchange("g", "u", n)
            self.assertEqual(self.player(), before)
        self.svc.grant("g", ["u"], "结晶", -1)
        self.assertEqual(self.player(), before)

    def test_ledger_and_message_claim_commit_together(self):
        self.svc.grant("g", ["u"], "结晶", 30, "admin")
        key = ("qq:group:g", "bot", "u", "1")
        self.sql("""CREATE TRIGGER fail_bill BEFORE INSERT ON crystal_ledger
                  BEGIN SELECT RAISE(ABORT, 'failed ledger'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "failed ledger"):
            self.svc.exchange("g", "u", 1, message_key=key)
        self.assertEqual(self.player()["crystals"], 30)
        self.assertEqual(self.player()["bonus_draws"], 0)
        self.sql("DROP TRIGGER fail_bill")
        self.svc.exchange("g", "u", 1, message_key=key)
        self.db.close()
        self.open_db()
        self.svc.exchange("g", "u", 1, message_key=key)
        self.assertEqual(self.player()["bonus_draws"], 1)
        log = self.db.ledger_page("g", "u", self.svc.today(), 1)
        self.assertEqual((log["income"], log["spent"]), (30, 5))
        spent, grant = log["entries"]
        self.assertEqual(grant["actor"], "admin")
        self.assertEqual((spent["before_balance"], spent["after_balance"]), (30, 25))
        self.assertNotEqual(grant["operation_id"], spent["operation_id"])
        self.assertFalse(self.db.ledger_page("g2", "u", self.svc.today(), 1)["entries"])
        self.now += timedelta(days=1)
        self.assertIn("今日收入 0", self.svc.ledger("g", "u", "甲").data["text"])
        self.svc.exchange("g", "u", 1, message_key=("qq:group:g", "bot2", "u", "1"))
        self.now += timedelta(days=7)
        self.svc.exchange("g", "u", 1, message_key=key)
        self.assertEqual(self.player()["crystals"], 15)

    def test_draw_replay_after_failure_and_cooldown(self):
        key = ("qq:group:g", "bot", "u", "2")
        self.sql("""CREATE TRIGGER fail_task BEFORE UPDATE OF task_date ON player
                  BEGIN SELECT RAISE(ABORT, 'failed task'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.svc.multi("g", "u", "甲", 10, True, message_key=key)
        self.sql("DROP TRIGGER fail_task")
        self.assertFalse(self.db.ledger_page("g", "u", self.svc.today(), 1)["entries"])
        self.assertEqual(self.svc.multi("g", "u", "甲", 10, True, message_key=key).kind, "multi")
        self.assertIn("已处理", self.svc.multi("g", "u", "甲", 10, True, message_key=key).data["text"])
        log = self.db.ledger_page("g", "u", self.svc.today(), 1)
        self.assertEqual(log["income"], self.player()["crystals"])
        self.assertEqual(len({e["operation_id"] for e in log["entries"]}), 1)
        self.assertIn("任务", " ".join(e["reason"] for e in log["entries"]))

    def test_two_connections_cannot_both_apply_same_message(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        other = Storage(self.path)
        self.addCleanup(other.close)
        service = MegumiService(other, self.templates, self.cfg.get, lambda: self.now)
        self.db.update_player("g", "u", crystals=100)
        gate = Barrier(2)

        def exchange(svc):
            gate.wait(timeout=5)
            return svc.exchange("g", "u", 2, message_key=("group:g", "bot", "u", "123")).data["text"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(exchange, [self.svc, service]))
        self.assertEqual(sum("已处理" in r for r in replies), 1)
        self.assertEqual((self.player()["crystals"], self.player()["bonus_draws"]), (90, 2))
        self.assertEqual(len(self.db.ledger_page("g", "u", self.svc.today(), 1)["entries"]), 1)

    def test_failed_second_route_rolls_back_all_departures_and_tasks(self):
        for variant in self.templates.variants[:2]:
            self.db.insert_megumi("g", "u", self.svc.engine().build(variant), self.svc.today())
        self.sql("""CREATE TRIGGER fail_route BEFORE UPDATE OF status ON megumi
                  WHEN EXISTS (SELECT 1 FROM megumi WHERE status='dispatch')
                  BEGIN SELECT RAISE(ABORT, 'failed route'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "failed route"):
            self.svc.plan_dispatch("g", "u", True)
        self.assertEqual(len(self.db.list_user("g", "u", status="idle")), 2)
        self.assertEqual((self.player()["task_dispatch"], self.player()["crystals"]), (0, 0))
        self.assertFalse(self.db.ledger_page("g", "u", self.svc.today(), 1)["entries"])

    def test_flags_survive_restart_and_upgrades(self):
        item = self.svc.draw("g", "u", "甲").data
        i = item["id"]
        self.svc.set_flag("g", "u", i, "收藏")
        self.svc.set_flag("g", "u", i, "锁定")
        self.db.update_player("g", "u", wish=item["result"].variant)
        self.db.close()
        self.open_db()
        self.assertEqual(self.svc.draw("g", "u", "甲").data["outcome"], "letter")
        row = self.db.get_megumi("g", i)
        self.assertTrue(row["locked"] and row["favorite"])
