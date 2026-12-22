"""每周讨伐的结算、时区、跨群隔离和奖励重试。"""
import random
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import pilcards, render
from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage


class BossTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "world.db"
        self.now = datetime(2026, 12, 14, 12, tzinfo=timezone(timedelta(hours=8)))
        self.t = Templates.load(Path(__file__).resolve().parents[1] / "resources/templates.json")
        self.cfg = {"boss": {"hp_per_day": 10000}}
        self.open()
        self.i = self.give("u")

    def open(self):
        self.db = Storage(self.path)
        self.addCleanup(self.db.close)
        self.svc = MegumiService(self.db, self.t, self.cfg.get, lambda: self.now, rng=random.Random(16))

    def give(self, uid, gid="g", name="女仆"):
        card = self.svc.engine().build(self.t.find(name))
        card.stats = dict.fromkeys(card.stats, 6)
        return self.db.insert_megumi(gid, uid, card, self.svc.today())

    def play(self, team=None, uid="u", gid="g", **kwargs):
        return self.svc.boss(gid, uid, "玩家" + uid, team, **kwargs)

    def test_preview_render_and_auto_team(self):
        from core.boss import power
        for name in ("猫娘", "修女", "酒鬼"):
            self.give("u", name=name)
        state = self.svc.rng.getstate()
        view = self.play()
        self.assertEqual(view.data["remaining"], 3)
        self.assertIn("弱点", render.to_text(view))
        self.assertTrue(pilcards.render(view))
        weak = view.data["weakness"]
        row = self.db.get_megumi("g", self.i)
        before = power(row, weak)
        row["result"].stats[weak] += 1
        delta = power(row, weak) - before
        self.assertGreater(delta, 0)
        self.assertAlmostEqual(delta, 3 / 9)
        hit = self.play([])
        self.assertEqual(len(hit.data["team"]), 3)
        self.assertEqual(hit.data["remaining"], 2)
        self.assertEqual(hit.data["hp"] + hit.data["damage"], view.data["hp"])
        self.assertEqual(self.svc.rng.getstate(), state)
        self.assertTrue(pilcards.render(hit))

    def test_manual_team_invalid_has_no_side_effect(self):
        other = self.give("v")
        busy = self.give("u")
        for state in ("dispatch", "research", "build"):
            self.db.update_megumi(busy, status=state)
            for team in ([busy], [other], [self.i, other], [self.i, self.i], [0], [self.i]*4):
                self.assertEqual(self.play(team).kind, "msg")
        self.assertEqual(self.play().data["remaining"], 3)
        self.assertEqual(self.play([self.i]).data["team"], [self.i])
        self.assertEqual(self.db.get_megumi("g", self.i)["status"], "idle")
        self.cfg["boss"]["enable"] = False
        self.assertIn("关闭", render.to_text(self.play([])))

    def test_weekly_daily_replay_restart_and_isolation(self):
        key = ("qq:g", "bot", "u", "12")
        hit = self.play([], message_key=key)
        self.db.close()
        self.open()
        self.assertIn("已处理", render.to_text(self.play([], message_key=key)))
        self.assertEqual(self.play().data["hp"], hit.data["hp"])
        self.assertEqual(self.play(gid="b").data["remaining"], 3)
        self.play([])
        self.play([])
        self.assertIn("用完", render.to_text(self.play([])))
        self.now += timedelta(days=1)
        old = self.play().data
        self.assertEqual(old["remaining"], 3)
        self.assertLess(old["hp"], hit.data["hp"])
        self.now += timedelta(days=6)
        new = self.play().data
        self.assertEqual(new["hp"], new["max_hp"])
        self.assertNotEqual(new["name"], old["name"])
        self.assertEqual(new["participants"], 0)

    def test_dynamic_hp_frozen_and_short_first_week(self):
        self.cfg["boss"]["hp_per_day"] = 700
        self.now = self.now.replace(day=20, hour=23, minute=59)
        self.db.update_player("g", "old", last_date="2026-10-01")
        self.db.update_player("g", "a", last_date="2026-12-19")
        self.db.update_player("g", "b", last_date="2026-12-16")
        first = self.play().data["max_hp"]
        self.assertGreater(first, 700)
        self.assertLess(first, 2100)
        self.db.update_player("g", "c", last_date="2026-12-20")
        self.assertEqual(self.play().data["max_hp"], first)
        self.now += timedelta(minutes=1)
        self.assertGreater(self.play().data["max_hp"], first)

    def test_clear_pays_every_participant_and_group_once(self):
        self.cfg["boss"]["hp_per_day"] = 100
        self.give("v")
        self.db.update_player("g", "spectator", name="观众")
        self.db.update_player("b", "spectator", name="观众")
        first = self.play([], "u")
        self.assertGreater(first.data["hp"], 0)
        hit = self.play([], "v")
        if hit.data["hp"]:
            hit = self.play([], "v")
        self.assertEqual(hit.data["hp"], 0)
        self.assertIn("击败", render.to_text(hit))
        self.assertEqual(hit.data["participants"], 2)
        self.play([], "u")
        for uid in ("u", "v", "spectator"):
            p = self.db.get_player("g", uid, self.svc.today())
            self.assertEqual(p["bonus_draws"], 1)
            self.assertEqual(p["crystals"], 0 if uid == "spectator" else 10)
        self.assertEqual(self.db.get_player("b", "spectator", self.svc.today())["bonus_draws"], 0)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT sum(damage) FROM boss_member").fetchone()[0], 700)

    def test_only_one_last_hit_across_connections(self):
        self.cfg["boss"]["hp_per_day"] = 10
        hp = self.play().data["hp"]
        other = self.svc
        self.open()
        with ThreadPoolExecutor(max_workers=2) as pool:
            hits = [pool.submit(svc.boss, "g", "u", "甲", []) for svc in (self.svc, other)]
            self.assertEqual(sorted(f.result().data["damage"] for f in hits), [0, hp])
        p = self.db.get_player("g", "u", self.svc.today())
        self.assertEqual((p["crystals"], p["bonus_draws"]), (10, 1))

    def test_failed_reward_rolls_back_kill_and_message(self):
        self.cfg["boss"]["hp_per_day"] = 10
        key = ("qq:g", "bot", "u", "12")
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TRIGGER stop BEFORE INSERT ON crystal_ledger BEGIN SELECT RAISE(ABORT,'test'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                self.play([], message_key=key)
            self.assertEqual(self.play().data["remaining"], 3)
            conn.execute("DROP TRIGGER stop")
        self.assertEqual(self.play([], message_key=key).data["hp"], 0)
        self.assertEqual(self.db.get_player("g", "u", self.svc.today())["crystals"], 10)

    def test_personal_thresholds_and_cap(self):
        for _ in range(2):
            self.give("u")
        for _ in range(3):
            self.play([])
        self.now += timedelta(days=1)
        self.play([])
        self.assertEqual(self.db.get_player("g", "u", self.svc.today())["crystals"], 9)
