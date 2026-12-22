"""同一套结算规则覆盖抽卡、旧库、忙碌岗位及并发消息。"""

import random
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from core import cards, pilcards, render, stars
from core.gacha import STAT_NAMES, GachaEngine, Templates
from core.service import MegumiService
from core.storage import Storage

T = Templates.load(Path(__file__).resolve().parents[1] / "resources/templates.json")


class StarsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "game.db"
        self.now = datetime(2026, 12, 14, 11)
        self.cfg = {"cooldown_seconds": 0, "daily_limit": 0, "group_rate_per_minute": 0}
        self.s = self.open()
        self.db = self.s.db
        self.v = T.find("星海魔导")
        self.db.update_player("g", "u", crystals=300)

    def open(self):
        db = Storage(self.path)
        self.addCleanup(db.close)
        return MegumiService(db, T, self.cfg.get, lambda: self.now, rng=random.Random(448))

    def build(self, values=None, level="A", name="星海魔导"):
        r = self.s.engine().build(T.find(name), level)
        if values is not None:
            r.stats = dict(zip(STAT_NAMES, values))
        return r

    def draw(self, card):
        with patch.object(GachaEngine, "encounter", return_value=(T.find(card.variant), False, False)), \
                patch.object(GachaEngine, "build", return_value=card):
            return self.s.draw("g", "u", "观测员").data

    def act(self, action, i=None, option=None, **kw):
        return self.s.star_action("g", "u", action, i, option, **kw)

    def p(self):
        return self.db.get_player("g", "u", self.s.today())

    def get(self, i):
        return self.db.get_megumi("g", i)["result"]

    def test_actual_star_mage_rolls_keep_identity(self):
        a, b = self.build(), self.build()
        self.assertNotEqual(a.stats, b.stats)
        i = self.draw(a)["id"]
        self.db.update_megumi(i, favorite=1, bond=71, training=2)
        d = self.draw(b)
        self.assertEqual((i, "letter", a.stats), (d["id"], d["outcome"], self.get(i).stats))
        row = self.db.get_megumi("g", i)
        self.assertEqual((True, 71, 2), (row["favorite"], row["bond"], row["training"]))
        self.assertFalse(self.db.candidates(i))

    def test_stronger_same_variant_does_not_replace_or_combine_talents(self):
        original = self.build([6, 7, 4, 8, 5])
        i = self.draw(original)["id"]
        for values in ([4, 6, 4, 7, 4], [6, 8, 5, 8, 5], [9, 6, 4, 6, 9]):
            self.draw(self.build(values))
            self.assertEqual([], self.db.candidates(i))
            self.assertEqual(original.stats, self.get(i).stats)
        self.assertEqual(self.db.starlight("g", "u"), {self.v.name: 3})

    def test_legacy_pending_survives_restart_order_and_level_growth(self):
        i = self.draw(self.build([6, 7, 6, 8, 6], "SS"))["id"]
        for values in ([9, 6, 4, 6, 7], [5, 8, 8, 7, 5]):
            self.db.add_candidate(i, "相遇", 0, dict(zip(STAT_NAMES, values)))
        self.db.update_megumi(i, partner_xp=3430)
        first, second = self.db.candidates(i)
        self.db.close()
        self.s = self.open()
        self.db = self.s.db
        old = self.get(i)
        self.assertIn("多份", render.to_text(self.act("继承", i)))
        self.assertIn("未找到", render.to_text(self.act("保留", i, 999)))
        self.assertEqual(old, self.get(i))
        for user, group in (("v", "g"), ("u", "b")):
            self.s.star_action(group, user, "保留", i, first["id"])
            self.assertNotIn(self.v.name, render.to_text(self.s.star_action(group, user, "资质列表")))
        self.assertEqual(len(self.db.candidates(i)), 2)
        self.act("继承", i, first["id"])
        self.assertEqual(self.get(i).stats, stars.project(first["value"], 2))
        self.assertEqual(self.get(i).personality, old.personality)
        self.assertEqual(self.get(i).lv, 50)
        self.assertEqual(self.db.candidates(i), [second])
        self.act("保留", i)
        self.assertFalse(self.db.candidates(i))

    def test_maxed_lock_no_forced_conversion(self):
        card = self.build([7, 9, 7, 9, 7], "SSS")
        i = self.db.insert_megumi("g", "u", card, self.s.today())
        self.db.update_megumi(i, locked=1)
        self.db.add_candidate(i, "相遇", 3, dict.fromkeys(STAT_NAMES, 10))
        before = self.db.candidates(i)
        for _ in range(3):
            self.assertEqual(self.draw(self.build())["outcome"], "letter")
        self.assertEqual(self.p()["shards"], 0)
        self.assertEqual(self.get(i).stats, card.stats)
        self.assertEqual(self.db.candidates(i), before)
        self.assertIn("锁定", render.to_text(self.act("继承", i)))
        self.db.update_megumi(i, locked=0)
        self.act("保留", i)
        self.now += timedelta(days=7)
        self.draw(self.build([10] * 5))
        self.assertEqual(self.db.starlight("g", "u"), {card.variant: 4})
        self.assertEqual(self.get(i).stats, card.stats)
        self.assertEqual(self.get(i).burst, card.burst)

    def test_retired_commands_and_batch_and_surplus(self):
        self.assertIn("等级进化", render.to_text(self.act("自动升星", None, "关闭")))
        with patch.object(GachaEngine, "encounter", return_value=(self.v, False, False)), \
                patch.object(GachaEngine, "build", return_value=self.build()) as build:
            reply = self.s.multi("g", "u", "甲", 10, True)
            self.assertEqual(build.call_count, 1)
        i = reply.data["items"][0]["id"]
        self.assertEqual((self.get(i).lv, self.db.starlight("g", "u")), (1, {self.v.name: 9}))
        self.assertIn("邀请函 ×9", render.to_text(reply))
        self.assertIn("邀请函 ×9", "".join(cards.build(reply)[1]["extras"]))
        self.assertIn("等级进化", render.to_text(self.act("升星", i, "万能")))
        self.assertEqual(self.db.starlight("g", "u"), {self.v.name: 9})
        key = ("g", "bot", "u", "7")
        before = self.p()["crystals"]
        for _ in range(2):
            self.s.partner("g", "u", "转化", "星海魔导", "5", message_key=key)
        self.assertEqual(self.p()["crystals"] - before, 5 * 50)
        self.assertEqual(self.db.starlight("g", "u"), {self.v.name: 4})
        self.assertEqual(self.db.dex_best("g", "u", self.v.name), 0)
        self.assertEqual(len(self.db.day_draws("g", self.s.today())), 10)

    def test_paid_proposals_do_not_overwrite_and_are_independent(self):
        old = self.build(level="SSS")
        i = self.db.insert_megumi("g", "u", old, self.s.today())
        self.db.update_player("g", "u", talent_fruit=1)
        other = "认真" if old.personality != "认真" else "高冷"
        self.db.add_candidate(i, "性格重塑", old.rank, other)
        for kind in ("重铸", "潜能开发"):
            d = self.s.reroll("g", "u", i, kind)
            self.assertIn("原值未变", render.to_text(d))
            self.assertIn("未重复扣费", render.to_text(self.s.reroll("g", "u", i, kind)))
        self.assertEqual(self.get(i), old)
        self.assertEqual((self.p()["crystals"], self.p()["talent_fruit"]), (260, 0))
        trait, stat, burst = self.db.candidates(i)
        self.act("继承", i, trait["id"])
        self.act("保留", i, burst["id"])
        self.act("继承", i, stat["id"])
        self.assertNotEqual(old.personality, self.get(i).personality)
        self.assertEqual((self.get(i).stats, self.get(i).burst), (stat["value"], old.burst))

    def test_locked_traits_wish_and_gift_cleanup(self):
        i = self.draw(self.build())["id"]
        before = self.p()["crystals"]
        self.assertIn("惠惠性格", render.to_text(self.s.reroll("g", "u", i, "性格重塑")))
        self.assertIn("解锁", render.to_text(self.s.reroll("g", "u", i, "潜能开发")))
        self.assertEqual(self.p()["crystals"], before)
        self.db.insert_megumi("g", "u", self.build(level="SSS", name="龙女"), self.s.today())
        self.assertIn("邀请函", render.to_text(self.s.wish("g", "u", "龙女")))
        self.assertEqual(self.p()["wish"], T.find("龙女").name)
        self.db.update_player("g", "u", talent_fruit=1)
        self.s.reroll("g", "u", i)
        self.s.gift("g", "u", i, "v")
        self.assertFalse(self.db.pending("g", "u"))
        self.assertTrue(self.db.pending("g", "v"))
        self.assertEqual(self.act("继承", i).kind, "msg")
        self.db.delete_megumi(i)
        self.assertFalse(self.db.candidates(i))

    def test_old_player_free_credit_is_once_and_not_for_new_players(self):
        self.db.close()
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("ALTER TABLE player DROP COLUMN free_reroll")
        self.s = self.open()
        self.db = self.s.db
        self.assertEqual(1, self.p()["free_reroll"])
        i = self.db.insert_megumi("g", "u", self.build(), self.s.today())
        self.s.reroll("g", "u", i)
        self.assertEqual(self.p()["crystals"], 300)
        self.act("保留", i)
        self.db.close()
        self.s = self.open()
        self.db = self.s.db
        self.db.update_player("g", "other")
        self.assertFalse(self.db.get_player("g", "other", self.s.today())["free_reroll"])
        self.assertFalse(self.p()["free_reroll"])
        self.assertIn("天赋果", render.to_text(self.s.reroll("g", "u", i)))
        self.db.update_player("g", "u", talent_fruit=1)
        self.s.reroll("g", "u", i)
        self.assertEqual((self.p()["crystals"], self.p()["talent_fruit"]), (300, 0))
        self.assertEqual(len(self.db.candidates(i)), 1)

    def test_rollback_and_double_spend(self):
        self.db.update_player("g", "u", fruit=1)
        i = self.db.insert_megumi("g", "u", self.build(name="研究员"), self.s.today())
        with patch.object(self.db, "update_megumi", side_effect=RuntimeError("中断")):
            with self.assertRaises(RuntimeError):
                self.s.partner("g", "u", "喂养", i)
        self.assertEqual(self.p()["fruit"], 1)
        self.assertEqual(self.get(i).xp, 0)
        other = self.open()
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda svc: svc.partner("g", "u", "喂养", i), (self.s, other)))
        self.assertEqual(sum(x.kind == "detail" for x in result), 1)
        self.assertEqual((self.p()["fruit"], self.get(i).xp, self.get(i).stats["智力"]), (0, 50, 10))

    def test_incremental_weekly_rewards(self):
        self.s.cobuild("g", "u", "小夏")
        for key in ("outpost", "market"):
            self.db.domain_mark_done("g", key, 1)
        ids = [self.draw(self.build(name=v))["id"] for v in ("龙女", "星海魔导", "研究员")]
        self.s.boss("g", "u", "小夏", ids)
        self.s.boss("g", "u", "小夏", ids)
        self.assertEqual(self.p()["shards"], 2)
        for _ in range(2):
            self.s.town("g", "u", "小夏", "购买", "万能星辉碎片")
        self.assertEqual(self.p()["shards"], 3)
        for gain in (1, 1, 2, 2, 3, 3, 3, 4):
            for _ in range(2):
                self.s.town("g", "u", "小夏", "远征", f"#{ids[0]}")
            self.assertEqual(3 + gain, self.p()["shards"])
            self.now += timedelta(days=1)

    def test_defender_protection_and_daily_limit(self):
        self.cfg.update(duel_defense_daily=1)
        i = self.db.insert_megumi("g", "u", self.build([10]*5), self.s.today())
        self.db.update_player("g", "u", fruit=238)
        self.s.partner("g", "u", "喂养", i, "238")
        self.assertIn("first_sss", self.db.achievements("g", "u"))
        for v in "abcd":
            self.db.insert_megumi("g", v, self.build([4]*5), self.s.today())
        self.assertTrue(self.s.duel("g", "a", "甲", "u").data["bully"])
        self.assertEqual(self.p()["duel_wins"], 0)
        self.cfg["duel_weak_ratio"] = 0
        before = self.p()["crystals"]
        self.s.duel("g", "b", "乙", "u")
        self.assertTrue(self.s.duel("g", "c", "丙", "u").data["defense_capped"])
        self.assertEqual(self.p()["crystals"], before + 3)
        self.now += timedelta(days=1)
        self.cfg["duel_reward"] = 0
        self.s.duel("g", "u", "甲", "d")
        self.assertEqual(self.p()["duel_wins"], 3)

    def test_pending_on_busy_card_and_legacy_duplicates(self):
        first = self.db.insert_megumi("g", "u", self.build(level="SSS"), self.s.today())
        i = self.db.insert_megumi("g", "u", self.build([5, 9, 4, 6, 9], "S"), self.s.today())
        self.db.update_megumi(i, status="research", partner_xp=150)
        self.db.add_candidate(i, "相遇", 1, dict.fromkeys(STAT_NAMES, 9))
        with patch.object(self.s, "settle_domain", return_value=[]) as settle:
            result = self.draw(self.build([9, 6, 9, 7, 5]))
            settle.assert_not_called()
        self.assertEqual(result["id"], i)
        self.assertEqual(self.get(first).level, "SSS")
        self.assertEqual(self.get(i).level, "S")
        self.assertEqual(self.get(i).xp, 150)
        self.assertIn("研发", render.to_text(self.act("继承", i)))
        self.assertEqual(len(self.db.candidates(i)), 1)

    def test_voucher_and_old_stat_candidate_are_independent(self):
        i = self.draw(self.build())["id"]
        self.db.update_player("g", "u", shards=49)
        reply = self.s.partner("g", "u", "碎片兑换", "星海魔导")
        self.assertIn("需要 50", render.to_text(reply))
        self.assertEqual(self.p()["shards"], 49)
        self.db.update_player("g", "u", shards=50, talent_fruit=1)
        self.s.reroll("g", "u", i)
        item = self.db.candidates(i)[0]
        self.s.partner("g", "u", "碎片兑换", "星海魔导")
        self.act("继承", i)
        self.assertEqual(self.get(i).stats, item["value"])
        self.assertEqual(self.p()["shards"], 0)
        self.assertEqual(self.db.starlight("g", "u"), {self.v.name: 1})
        self.assertEqual(self.p()["total_draws"], 1)

    def test_summaries(self):
        i = self.draw(self.build())["id"]
        self.db.update_player("g", "u", talent_fruit=1)
        self.s.reroll("g", "u", i)
        for action in ("资质列表", "星辉", "资质"):
            reply = self.act(action, i)
            self.assertTrue(cards.build(reply))
            self.assertTrue(pilcards.render(reply))
