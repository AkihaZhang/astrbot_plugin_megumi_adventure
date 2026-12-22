"""伙伴等级、迁移、招募与主动培养。这里的等级始终指伙伴本人。"""

import json
import random
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from core import boss, partners, render
from core.gacha import STAT_NAMES, GachaEngine, Templates
from core.service import MegumiService
from core.storage import Storage

T = Templates.load(Path(__file__).resolve().parents[1] / "resources/templates.json")
NAME = "星海魔导惠惠"


class GrowthRules(unittest.TestCase):
    def test_thresholds_do_not_skip_levels(self):
        self.assertEqual([0, 22, 72, 130, 196, 760, 3430, 11880],
                         [partners.threshold(x) for x in (1, 2, 4, 6, 8, 20, 50, 100)])
        for lv in range(1, 101):
            self.assertEqual(partners.level(partners.threshold(lv)), lv)
            self.assertEqual(partners.level(partners.threshold(lv) - 1), max(1, lv - 1))
        self.assertEqual(partners.level(999999), 100)

    def test_all_variants_and_personalities(self):
        self.assertEqual(set(partners.PROFILES), {v.name for v in T.all_variants()})
        self.assertEqual(set(partners.NATURES), set(T.personalities))
        engine = GachaEngine(T, rng=random.Random(789))
        for v in T.all_variants():
            with self.subTest(v=v.name):
                card = engine.build(v)
                self.assertEqual(card.lv, 1)
                self.assertIn(card.personality, T.personalities)
                self.assertTrue(all(1 <= n <= 10 for n in card.stats.values()))
                self.assertIsNone(card.burst)
                self.assertEqual(card.portrait, v.name)
                races, titles = [], set()
                for i, lv in enumerate((1, 20, 50)):
                    card.xp = partners.threshold(lv)
                    self.assertEqual(card.phase, i)
                    self.assertEqual(list(card.species), STAT_NAMES)
                    races.append(list(card.species.values()))
                    titles.add(card.form)
                self.assertEqual(len(titles), 3)
                self.assertTrue(all(0 < a < b < c for a, b, c in zip(*races)))

    def test_mage_examples_and_nature(self):
        card = GachaEngine(T).build(T.find(NAME))
        card.personality = "认真"
        card.stats = dict(zip(STAT_NAMES, (7, 10, 6, 8, 8)))
        for lv, title, values in ((1, "观测员", [38, 82, 50, 70, 60]),
                                  (20, "星图师", [42, 100, 54, 84, 65]),
                                  (60, "领航员", [46, 120, 60, 100, 74])):
            card.xp = partners.threshold(lv)
            self.assertEqual((card.form, list(card.species.values())), (title, values))
        self.assertEqual(list(card.combat.values()), [48, 112, 58, 93, 72])
        card.personality = "高冷"
        self.assertEqual(list(card.combat.values()), [48, 123, 58, 93, 65])
        self.assertEqual(card.stats["智力"], 10)
        card.personality = "认真"
        card.stats = dict(zip(STAT_NAMES, (8, 9, 7, 10, 9)))
        self.assertEqual([card.combat[k] for k in ("智力", "速度")], [110, 96])


class Migration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "megumi.db"
        with closing(sqlite3.connect(self.path)) as old, old:
            old.executescript("""
                CREATE TABLE megumi(id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT, user_id TEXT,
                    variant TEXT, rarity TEXT, rarity_rank INTEGER, data_json TEXT, created_at INTEGER,
                    locked INTEGER DEFAULT 1, favorite INTEGER DEFAULT 1, bond INTEGER DEFAULT 42,
                    training INTEGER DEFAULT 2, status TEXT DEFAULT 'build');
                CREATE TABLE player(group_id TEXT, user_id TEXT, name TEXT DEFAULT '', last_date TEXT DEFAULT '',
                    pity INTEGER DEFAULT 19, today_count INTEGER DEFAULT 0, crystals INTEGER DEFAULT 0,
                    experience INTEGER DEFAULT 456, notes INTEGER DEFAULT 4, PRIMARY KEY(group_id,user_id));
                INSERT INTO player(group_id,user_id,crystals) VALUES ('g','u',9),('g2','u',9);
            """)
            for n, legacy in enumerate(("A", "S", "SS", "SSS")):
                card = GachaEngine(T).build(T.find(NAME), legacy)
                card.stats = dict.fromkeys(STAT_NAMES, n + 5)
                card.personality = "元气" if n else None
                old.execute("INSERT INTO megumi (group_id,user_id,variant,rarity,rarity_rank,data_json,created_at)"
                            " VALUES ('g','u',?,?,?,?,1700000000)", (NAME, legacy, n, json.dumps(card.to_dict())))

    def test_old_zero_to_three_stars_keep_cards_receive_one_small_gift(self):
        for _ in range(2):
            with closing(Storage(self.path)) as db:
                for i, lv in enumerate((2, 4, 6, 8), start=1):
                    row = db.get_megumi("g", i)
                    card = row["result"]
                    self.assertEqual((card.lv, card.phase, card.archive_rank), (lv, 0, i - 1))
                    self.assertEqual((row["locked"], row["favorite"], row["bond"], row["training"], row["status"]),
                                     (True, True, 42, 2, "build"))
                    self.assertEqual(card.personality, "元气" if i > 1 else "认真")
                    self.assertEqual(row["nature_free"], i == 1)
                    self.assertEqual(card.stats, dict.fromkeys(STAT_NAMES, i + 4))
                    self.assertEqual(card.burst is not None, i == 4)
                for gid in ("g", "g2"):
                    p = db.get_player(gid, "u", "")
                    self.assertEqual([p[x] for x in ("crystals", "talent_fruit", "manuals", "notes", "fruit",
                                                     "experience", "pity")], [29, 2, 1, 6, 0, 456, 19])
                db.update_player("g", "new", name="new")
                self.assertEqual(db.get_player("g", "new", "")["crystals"], 0)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT before_balance,delta,after_balance FROM crystal_ledger"
                                        " WHERE group_id='g'").fetchall(), [(9, 20, 29)])
        (backup,) = list(self.path.parent.glob("backups/*v3*.db"))
        with closing(sqlite3.connect(backup)) as old:
            self.assertEqual(old.execute("SELECT COUNT(*) FROM megumi").fetchone()[0], 4)
            self.assertNotIn("partner_xp", [x[1] for x in old.execute("PRAGMA table_info(megumi)")])
            self.assertEqual(old.execute("PRAGMA quick_check").fetchone()[0], "ok")

    def test_backup_failure_and_migration_failure_both_leave_old_save(self):
        with patch("core.storage.backup_before_growth", side_effect=OSError("full")), self.assertRaises(OSError):
            Storage(self.path)
        with closing(sqlite3.connect(self.path)) as old, old:
            old.execute("CREATE TRIGGER stop BEFORE UPDATE OF crystals ON player BEGIN SELECT RAISE(ABORT,'stop'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            Storage(self.path)
        with closing(sqlite3.connect(self.path)) as old, old:
            self.assertNotIn("partner_xp", {x[1] for x in old.execute("PRAGMA table_info(megumi)")})
            self.assertEqual(old.execute("SELECT crystals FROM player LIMIT 1").fetchone()[0], 9)
            old.execute("DROP TRIGGER stop")
        with closing(Storage(self.path)) as db:
            self.assertEqual(db.get_player("g", "u", "")["crystals"], 29)


class Game(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "g.db"
        self.now = datetime(2026, 12, 14, 11)
        self.cfg = {"cooldown_seconds": 0, "daily_limit": 0, "group_rate_per_minute": 0, "daily_tasks": False}
        self.db = Storage(self.path)
        self.addCleanup(self.db.close)
        self.s = MegumiService(self.db, T, self.cfg.get, lambda: self.now, rng=random.Random(81))
        self.db.update_player("g", "u", crystals=500, fruit=500, notes=5, talent_fruit=3, manuals=2)

    def put(self, variant=NAME, lv=1):
        engine = self.s.engine()
        card = engine.build(T.find(variant))
        card.xp = partners.threshold(lv)
        card.personality = "认真"
        engine.unlock_traits(card)
        i = self.db.insert_megumi("g", "u", card, self.s.today())
        self.db.add_dex("g", "u", card.variant, card.archive_rank)
        return i

    def row(self, i):
        return self.db.get_megumi("g", i)

    def card(self, i):
        return self.row(i)["result"]

    def p(self):
        return self.db.get_player("g", "u", self.s.today())

    def act(self, action, arg="", option="", confirm=False, **kw):
        return self.s.partner("g", "u", action, arg, option, confirm, **kw)


class Invitation(Game):
    def test_ten_draws_no_pre_roll_no_change_and_invite(self):
        i = self.put(lv=60)
        self.db.update_megumi(i, locked=1, favorite=1, status="research", bond=66, training=2)
        before = self.row(i)
        self.cfg["hidden_rate"] = 100
        with patch.object(GachaEngine, "encounter", return_value=(T.find(NAME), False, False)), \
             patch.object(GachaEngine, "roll_stats", side_effect=AssertionError("提前生成天赋")):
            batch = self.s.multi("g", "u", "友", 10, True)
        self.assertEqual(batch.kind, "multi")
        self.assertTrue(all(d["outcome"] == "letter" for d in batch.data["items"]))
        self.assertIn("邀请函 ×10", " ".join(batch.data["news"]))
        self.assertEqual(self.row(i), before)
        self.assertEqual(self.db.candidates(i), [])
        self.assertEqual(self.db.starlight("g", "u"), {NAME: 10})
        self.assertEqual(self.p()["total_draws"], 10)
        p = self.p()
        reply = self.act("邀请", "星海魔导")
        self.assertEqual(reply.kind, "detail")
        j = reply.data["id"]
        self.assertNotEqual(i, j)
        self.assertEqual((self.card(j).lv, self.card(j).variant), (1, NAME))
        self.assertEqual(self.row(i), before)
        self.assertEqual(self.db.starlight("g", "u"), {NAME: 9})
        self.assertEqual(self.p(), p)

    def test_concurrent_last_letter_and_duplicates(self):
        self.db.set_starlight("g", "u", NAME, 1)
        with ThreadPoolExecutor(max_workers=6) as pool:
            replies = list(pool.map(lambda _: self.act("邀请", NAME), range(10)))
        self.assertEqual(sum(r.kind == "detail" for r in replies), 1)
        self.assertEqual(len(self.db.list_user("g", "u")), 1)
        self.assertEqual(self.db.starlight("g", "u"), {})
        self.db.set_starlight("g", "u", NAME, 5)
        initial = self.p()["crystals"]
        key = ("g", "bot", "u", "123")
        for _ in range(2):
            self.act("转化", NAME, "2", message_key=key)
        self.assertEqual(self.p()["crystals"], initial + 100)
        self.assertEqual(self.db.starlight("g", "u"), {NAME: 3})
        self.act("转化", NAME, "4")
        self.assertEqual(self.p()["crystals"], initial + 100)
        self.act("转化", NAME, "全部")
        self.assertEqual(self.p()["crystals"], initial + 250)
        self.assertFalse(self.db.starlight("g", "u"))

    def test_invitation_rollback_and_isolation(self):
        self.db.set_starlight("g", "u", NAME, 2)
        with patch.object(self.db, "insert_megumi", side_effect=RuntimeError("stop")), self.assertRaises(RuntimeError):
            self.act("邀请", NAME)
        for group, user in (("g", "x"), ("h", "u")):
            self.assertEqual(self.s.partner(group, user, "邀请", NAME).kind, "msg")
            self.assertFalse(self.db.list_user(group, user))
        self.assertEqual(self.db.starlight("g", "u"), {NAME: 2})
        self.assertFalse(self.db.list_user("g", "u"))

    def test_no_auto_conversion_when_max_level(self):
        i = self.put("龙女", 100)
        self.s.wish("g", "u", "龙女")
        self.db.update_player("g", "u", total_draws=1)
        self.s.check_achievements("g", "u")
        before = self.p()["crystals"]
        draw = self.s.draw("g", "u", "友")
        self.assertEqual((draw.data["id"], draw.data["outcome"]), (i, "letter"))
        self.assertEqual(self.db.starlight("g", "u"), {"龙女惠惠": 1})
        self.assertEqual(self.p()["crystals"], before)

    def test_store_materials_and_shards(self):
        self.db.update_player("g", "u", shards=6, fruit=0, talent_fruit=0, manuals=0, notes=0)
        self.act("换取", "天赋果", "2")
        self.assertEqual((self.p()["talent_fruit"], self.p()["crystals"]), (2, 480))
        self.act("换取", "性格手册")
        self.act("换取", "研习笔记")
        self.assertEqual((self.p()["manuals"], self.p()["notes"]), (1, 1))
        self.act("碎片兑换", "研究员")
        self.assertEqual(self.p()["shards"], 6)
        self.put("女仆")
        self.act("碎片兑换", "女仆")
        self.assertEqual(self.p()["shards"], 1)
        self.assertEqual(self.db.starlight("g", "u"), {"女仆惠惠": 1})


class Raising(Game):
    def test_feed_two_evolutions_without_dupes_and_limit_waste(self):
        i = self.put()
        self.db.update_megumi(i, training=2, bond=43)
        original = self.card(i)
        self.act("换装", i, "三阶")
        self.assertEqual(self.card(i).outfit, -1)
        first = self.act("喂养", i, "16")
        self.assertEqual(first.kind, "detail")
        self.assertIn("星图师", first.data["headline"])
        evolved = self.card(i)
        self.assertEqual((evolved.xp, evolved.lv, evolved.portrait), (800, 20, NAME + "-1"))
        self.assertIsNotNone(evolved.affection)
        self.assertIsNone(evolved.burst)
        self.assertEqual(self.db.dex_best("g", "u", NAME), 2)
        self.act("换装", i, "初始")
        self.act("喂养", i, "400")
        final = self.card(i)
        self.assertEqual((final.lv, final.form, final.portrait), (100, "领航员", NAME))
        self.assertEqual(final.affection, evolved.affection)
        self.assertEqual(final.stats, original.stats)
        self.assertIsNotNone(final.burst)
        self.assertEqual((self.row(i)["training"], self.row(i)["bond"]), (2, 43))
        self.assertEqual(self.db.dex_best("g", "u", NAME), 3)
        self.assertEqual((self.p()["fruit"], self.p()["experience"]), (262, 0))
        self.act("喂养", i, "1")
        self.assertEqual(self.p()["fruit"], 262)
        self.act("换装", i, "自动")
        self.assertEqual(self.card(i).portrait, NAME + "-2")
        self.assertIn("first_sss", self.db.achievements("g", "u"))

    def test_preview_confirm_and_one_free_nature(self):
        i = self.put(lv=60)
        preview = self.act("性格", i, "高冷").data["text"]
        self.assertIn("确认", preview)
        self.assertIn("魅力", preview)
        self.assertEqual((self.card(i).personality, self.p()["manuals"]), ("认真", 2))
        self.db.update_megumi(i, nature_free=1)
        self.act("性格", i, "高冷", True)
        self.assertEqual((self.card(i).personality, self.p()["manuals"]), ("高冷", 2))
        self.assertFalse(self.row(i)["nature_free"])
        self.act("性格", i, "元气", True)
        self.act("性格", i, "元气", True)
        self.act("性格", i, "未知", True)
        self.assertEqual((self.card(i).personality, self.p()["manuals"]), ("元气", 1))
        self.assertEqual(self.card(i).lv, 60)

    def test_fruit_roll_explicit_choice_only_and_training(self):
        i = self.put(lv=51)
        previous = self.card(i)
        previous.stats["速度"] = 8
        self.db.update_megumi(i, result=previous, training=3, bond=55)
        reply = self.s.reroll("g", "u", i)
        self.assertEqual(reply.kind, "profile")
        self.assertIn("天赋果", reply.data["news"][0])
        self.assertIn("原值未变", render.to_text(reply))
        self.assertIn("洗练", render.to_text(reply))
        cells = next(iter(reply.data["comparisons"].values()))
        self.assertEqual([k for k, _, _ in cells], STAT_NAMES)
        self.assertEqual([old for _, old, _ in cells], [previous.stats[k] for k in STAT_NAMES])
        choice = self.db.candidates(i)[0]["id"]
        for command in ("保留", "继承"):
            self.assertIn(f"惠惠{command} #{i} {choice}", render.to_text(reply))
        self.assertEqual(self.card(i), previous)
        self.assertEqual(len(self.db.candidates(i)), 1)
        self.s.reroll("g", "u", i)
        self.assertEqual((len(self.db.candidates(i)), self.p()["talent_fruit"]), (1, 2))
        self.act("特训", i, "速度")
        self.assertEqual(self.p()["notes"], 5)
        self.s.star_action("g", "u", "保留", i)
        self.assertEqual(self.card(i), previous)
        for _ in range(3):
            self.act("特训", i, "速度")
        self.assertEqual((self.card(i).stats["速度"], self.p()["notes"]), (10, 3))
        self.s.reroll("g", "u", i)
        proposal = self.db.candidates(i)[0]
        self.s.star_action("g", "u", "继承", i, proposal["id"])
        self.assertEqual((self.card(i).stats, self.p()["talent_fruit"]), (proposal["value"], 1))
        self.assertEqual(self.card(i).lv, 51)
        self.assertEqual((self.row(i)["training"], self.row(i)["bond"]), (3, 55))

    def test_fixed_stats_lock_status_and_foreign_users(self):
        for variant, key in (("建筑", "力量"), ("研究员", "智力")):
            i = self.put(variant)
            self.act("特训", i, key)
            self.assertEqual((self.p()["notes"], self.card(i).stats[key]), (5, 10))
            self.s.reroll("g", "u", i)
            self.assertEqual(self.db.candidates(i)[0]["value"][key], 10)
        i = self.put()
        before = self.p()
        for flags in ({"locked": 1}, {"locked": 0, "status": "dispatch"}, {"status": "research"},
                      {"status": "build"}, {"status": "idle", "user_id": "else"}):
            self.db.update_megumi(i, **flags)
            self.act("特训", i, "智力")
            self.act("性格", i, "高冷", True)
            self.s.reroll("g", "u", i)
        self.assertEqual(self.p(), before)
        self.assertFalse(self.db.candidates(i))

    def test_legacy_paid_results_and_no_retroactive_rank_bonus(self):
        i = self.put()
        card = self.card(i)
        card.level = "SS"
        self.db.update_megumi(i, result=card)
        self.db.add_candidate(i, "相遇", 0, dict.fromkeys(STAT_NAMES, 4))
        self.db.add_candidate(i, "重铸", 2, dict.fromkeys(STAT_NAMES, 5))
        self.db.add_candidate(i, "性格重塑", 2, "高冷")
        self.act("喂养", i, "80")
        self.act("性格", i, "热血", True)
        self.s.reroll("g", "u", i)
        self.assertEqual((self.p()["manuals"], self.p()["talent_fruit"]), (2, 3))
        first, second, third = self.db.candidates(i)
        self.s.star_action("g", "u", "继承", i, first["id"])
        self.assertEqual(set(self.card(i).stats.values()), {6})
        self.s.star_action("g", "u", "继承", i, second["id"])
        self.assertEqual(set(self.card(i).stats.values()), {5})
        self.s.star_action("g", "u", "继承", i, third["id"])
        self.assertEqual(self.card(i).personality, "高冷")
        self.assertEqual(len(self.db.candidates(i)), 0)

    def test_fed_common_card_needs_explicit_decomposition(self):
        i = self.put("护士")
        self.assertEqual(self.card(i).tier, "R")
        self.act("喂养", i)
        self.assertIn("确认", render.to_text(self.s.decompose("g", "u", i, False)))
        self.assertEqual(self.card(i).xp, 50)
        self.s.decompose("g", "u", i, True)
        self.assertIsNone(self.row(i))

    def test_help_routes_growth_and_retired_commands(self):
        for topic in ("养成", "星迹", "升星", "性格", "洗练", "进化", "换装"):
            self.assertIn("惠惠特训", render.help_text(topic))
        self.assertIn("惠惠邀请", render.help_text("星辉"))
        self.assertIn("惠惠研发", render.help_text("研究院"))
        for old in ("自动升星", "SSS", "强化等级"):
            self.assertNotIn(old, render.HELP)

    def test_empty_invalid_locked_and_duplicate_key(self):
        i = self.put()
        self.db.update_player("g", "u", fruit=1, manuals=0, talent_fruit=0)
        self.act("喂养", i, "0")
        self.act("喂养", i, "-1")
        self.act("喂养", i, "2")
        self.act("性格", i, "高冷", True)
        self.s.reroll("g", "u", i)
        self.assertEqual((self.card(i).xp, self.card(i).personality, self.p()["fruit"]), (0, "认真", 1))
        self.assertFalse(self.db.candidates(i))
        self.db.update_player("g", "u", fruit=10)
        for _ in range(2):
            self.act("喂养", i, "2", message_key=("g", "b", "u", "id"))
        self.assertEqual((self.card(i).xp, self.p()["fruit"]), (100, 8))


class Sources(Game):
    def test_dispatch_only_on_real_return(self):
        i, j = self.put(), self.put("魔女")
        self.s.dispatch("g", "u", i, "北部门户区")
        self.s.harvest("g", "u")
        self.assertEqual(self.card(i).xp, 0)
        self.now += timedelta(hours=6)
        reply = self.s.harvest("g", "u")
        self.assertEqual(reply.kind, "harvest")
        self.assertIn("经验", " ".join(reply.data["news"]))
        self.s.harvest("g", "u")
        self.assertEqual((self.card(i).xp, self.card(j).xp), (40, 0))
        self.assertEqual(self.p()["experience"], 3)

    def test_workers_accrue_fractionally_end_exactly_and_do_not_backpay(self):
        i, j = self.put("研究员"), self.put("建筑")
        self.assertEqual([self.s.lab.rate(self.card(i)), self.s.builder_rate(self.card(j))], [15, 15])
        now_ts = int(self.now.timestamp())
        self.db.domain_start("g", now_ts - 86400)
        self.db.set_research("g", "parallel", 600)
        self.db.update_megumi(i, status="research", work_since=now_ts)
        self.db.update_megumi(j, status="build", work_since=now_ts)
        self.s.settle_domain("g")
        self.assertEqual([self.card(k).xp for k in (i, j)], [0, 0])
        self.assertAlmostEqual(self.db.domain_get("g")["tech_progress"], 960)
        for _ in range(12):
            self.now += timedelta(minutes=5)
            self.s.settle_domain("g")
        self.assertEqual([self.card(k).xp for k in (i, j)], [8, 8])
        self.now += timedelta(hours=3)
        self.s.settle_domain("g")
        self.s.settle_domain("g")
        self.assertEqual(self.row(i)["status"], "idle")
        self.assertEqual(self.card(i).xp, 21)  # 40 / 15 小时，只算项目完成前
        self.assertEqual(self.card(j).xp, 32)
        self.assertAlmostEqual(self.row(j)["build_points"], 420)

    def test_work_after_last_site_finishes_is_not_experience(self):
        i = self.put("建筑")
        self.db.domain_start("g", int(self.now.timestamp()))
        *others, last = self.s.rules.builds()
        for project in others:
            self.db.domain_mark_done("g", project.key, 1)
        self.db.domain_set("g", last.cost - 15, int(self.now.timestamp()))
        self.db.update_megumi(i, status="build")
        self.now += timedelta(hours=24)
        self.s.settle_domain("g")
        self.assertEqual((self.card(i).xp, self.row(i)["status"]), (8, "idle"))
        self.assertAlmostEqual(self.db.domain_contrib("g")[0]["points"], 15)
        self.assertAlmostEqual(self.db.domain_get("g")["progress"], 0)
        self.s.settle_domain("g")
        self.assertAlmostEqual(self.db.domain_contrib("g")[0]["points"], 15)

    def test_midnight_final_site_credit_includes_fractional_second(self):
        i = self.put("建筑")
        self.now = self.now.replace(hour=23, minute=30)
        self.db.domain_start("g", int(self.now.timestamp()))
        *others, last = self.s.rules.builds()
        for project in others:
            self.db.domain_mark_done("g", project.key, 1)
        self.db.domain_set("g", last.cost - 15.001, int(self.now.timestamp()))
        self.db.update_megumi(i, status="build")
        self.now += timedelta(days=3)
        self.s.settle_domain("g")
        with closing(sqlite3.connect(self.path)) as conn:
            rows = conn.execute("SELECT day,points FROM domain_log ORDER BY day").fetchall()
        self.assertEqual([d for d, _ in rows], ["2026-12-14", "2026-12-15"])
        self.assertAlmostEqual(rows[0][1], 7.5)
        self.assertAlmostEqual(rows[1][1], 7.501)
        self.assertEqual(self.card(i).xp, 8)

    def test_navigator_positions_and_only_hit_team_receives_xp(self):
        mage, dragon, knight = self.put(lv=20), self.put("龙女"), self.put("剑士")
        team = [self.row(i) for i in (mage, dragon, knight)]
        self.assertEqual(boss.skill_bonuses(team, "力量"), [0, 10, 0])
        self.assertEqual(boss.skill_bonuses(team, "速度"), [0, 0, 0])
        self.assertEqual(boss.skill_bonuses(team[::-1], "力量"), [0, 0, 0])
        team[0]["result"].xp = partners.threshold(50)
        self.assertEqual(boss.skill_bonuses(team, "力量"), [0, 10, 10])
        self.s.boss("g", "u", "友")
        self.s.boss("g", "u", "友", [dragon, dragon])
        self.assertEqual(self.card(dragon).xp, 0)
        for _ in range(2):
            hit = self.s.boss("g", "u", "友", [mage, dragon], message_key=("g", "b", "u", "x"))
            if hit.kind == "boss":
                self.assertIn("经验", " ".join(hit.data["news"]))
        self.assertEqual((self.card(mage).xp, self.card(dragon).xp, self.card(knight).xp), (790, 30, 0))

    def test_new_boss_scales_only_on_week_boundary(self):
        self.put(lv=100)
        self.db.update_player("g", "u", last_date=self.s.today())
        first = self.s.boss("g", "u", "友").data
        self.assertEqual(first["max_hp"], 750 * 7 * 2)
        self.put("龙女")
        self.assertEqual(self.s.boss("g", "u", "友").data["max_hp"], first["max_hp"])
        self.now += timedelta(days=7)
        self.assertEqual(self.s.boss("g", "u", "友").data["max_hp"], 750 * 7)

    def test_talent_vs_level_combat_and_jobs(self):
        i = self.put()
        row = self.row(i)
        card = row["result"]
        region = T.region("北部门户区")
        work = (self.s.lab.rate(card), self.s.builder_rate(card), self.s.dispatch_rate(card, region))
        powers = [boss.power(row, "智力"), self.s.base_power(card)]
        card.xp = partners.threshold(60)
        card.personality = "高冷"
        self.assertEqual(work, (self.s.lab.rate(card), self.s.builder_rate(card), self.s.dispatch_rate(card, region)))
        self.assertGreater(boss.power(row, "智力"), powers[0])
        self.assertGreater(self.s.base_power(card), powers[1])


class Income(Game):
    def test_farm_school_market_weekly(self):
        self.db.domain_start("g", int(self.now.timestamp()))
        for project in ("farm", "academy", "market"):
            self.db.domain_mark_done("g", project, 1)
        i = self.put()
        self.db.domain_add("g", self.s.today(), "u", 600)
        self.db.update_player("g", "u", fruit=0, talent_fruit=0, manuals=0)
        for _ in range(2):
            self.s.town("g", "u", "友", "农场", "收获")
            self.s.town("g", "u", "友", "周常", "领取")
            self.s.town("g", "u", "友", "购买", "性格手册")
        self.assertEqual((self.p()["fruit"], self.p()["talent_fruit"], self.p()["manuals"]), (1, 1, 2))
        self.s.town("g", "u", "友", "研习", str(i))
        self.assertEqual(self.p()["fruit"], 2)
        self.db.update_player("g", "u", market_bought="万能星辉碎片")
        self.s.town("g", "u", "友", "购买", "培养券")
        self.assertEqual(self.p()["shards"], 0)

    def test_evolution_on_duty_grants_once_before_any_duel(self):
        i = self.put("建筑", lv=49)
        self.db.update_megumi(i, status="build", partner_xp=3422)
        self.db.domain_start("g", int(self.now.timestamp()))
        self.now += timedelta(hours=1)
        self.s.settle_domain("g")
        self.assertIn("first_sss", self.db.achievements("g", "u"))
        self.assertEqual(self.card(i).lv, 50)
        self.assertIsNotNone(self.card(i).burst)
        balance = self.p()["crystals"]
        self.now += timedelta(hours=12)
        self.s.settle_domain("g")
        self.assertEqual(self.p()["crystals"], balance)
