"""对白只负责展示。换文案不应重写旧存档或消耗玩法随机数。"""
import random
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from core import render, pilcards
from core.gacha import Templates
from core.service import MegumiService
from core.storage import Storage

ROOT = Path(__file__).resolve().parents[1]


class DialogueTest(unittest.TestCase):
    def setUp(self):
        self.t = Templates.load(ROOT / "resources/templates.json")
        self.now = datetime(2026, 12, 17, 12)
        self.db = Storage(":memory:")
        self.addCleanup(self.db.close)
        self.svc = MegumiService(self.db, self.t, {"cooldown_seconds": 0}.get,
                                 lambda: self.now, rng=random.Random(26))
        self.v = self.t.find("魔女")

    def give(self):
        r = self.svc.engine().build(self.v)
        r.line = "存档里原来的句子"
        return self.db.insert_megumi("g", "u", r, self.svc.today())

    def test_every_variant_has_complete_voice_set(self):
        self.assertEqual(set(self.t.voices), {v.name for v in self.t.all_variants()})
        for v in self.t.all_variants():
            voices = self.t.voices[v.name]
            self.assertEqual(set(voices), {"idle", "chat", "friend", "close", "bond", "gift", "gift_alt", "battle"})
            lines = v.lines + list(voices.values())
            self.assertEqual(len(set(lines)), 10, v.name)
            self.assertTrue(all(text.strip() and len(text) <= 85 for text in lines), v.name)
            self.assertLessEqual(len(voices["battle"]), 18, v.name)

    def test_current_names_and_stories(self):
        for v in self.t.all_variants():
            for text in (v.name, *v.lines, *self.t.lore[v.name].values(), *self.t.voices[v.name].values()):
                self.assertNotIn("爆裂", text)
        for region in self.t.regions:
            for text in (region.name, *region.success, *region.fail):
                self.assertNotIn("爆裂", text)

    def test_old_cards_fresh_text_no_rewrite(self):
        i = self.give()
        state = self.svc.rng.getstate()
        view = self.svc.detail("g", i)
        self.assertNotIn("存档里", render.to_text(view))
        self.assertTrue(pilcards.render(view))
        self.now += timedelta(days=1)
        self.assertNotEqual(view.data["result"].line, self.svc.detail("g", i).data["result"].line)
        self.assertEqual(self.db.get_megumi("g", i)["result"].line, "存档里原来的句子")
        self.assertEqual(self.svc.rng.getstate(), state)

    def test_first_draw_repeat_and_interactions(self):
        for expected in self.v.lines:
            self.db.update_player("g", "u", wish=self.v.name)
            card = self.svc.draw("g", "u", "甲").data
            self.assertEqual(card["result"].line, expected)
        i = card["id"]
        voices = self.t.voices[self.v.name]
        for start, tag in [(17, "friend"), (57, "close"), (97, "bond")]:
            self.db.update_megumi(i, bond=start)
            self.assertIn(voices[tag], render.to_text(self.svc.interact("g", "u", i)))
            self.now += timedelta(days=1)
        self.assertIn("「", render.to_text(self.svc.interact("g", "u", i)))
        self.assertIn("已满", render.to_text(self.svc.interact("g", "u", i, True)))

    def test_gifts_and_battle_have_separate_lines(self):
        i = self.give()
        self.db.update_player("g", "u", crystals=10)
        voices = self.t.voices[self.v.name]
        for _ in range(2):
            self.now += timedelta(days=1)
            text = render.to_text(self.svc.interact("g", "u", i, True))
            self.assertTrue(any(voices[tag] in text for tag in ("gift", "gift_alt")))
        self.assertIn(voices["battle"], render.to_text(self.svc.boss("g", "u", "甲", [i])))

    def test_voice_book_unlocks_and_ownership(self):
        i = self.give()
        voice = self.t.voices[self.v.name]
        self.assertEqual(self.svc.voice_book("g", "v", i).kind, "msg")
        self.assertEqual(self.svc.voice_book("other", "u", i).kind, "msg")
        locked = render.to_text(self.svc.voice_book("g", "u", i))
        for key in ("friend", "close", "bond", "gift", "gift_alt"):
            self.assertNotIn(voice[key], locked)
        self.db.update_player("g", "u", crystals=10)
        self.svc.interact("g", "u", i, True)
        self.assertIn(voice["gift_alt"], render.to_text(self.svc.voice_book("g", "u", i)))
        self.db.update_megumi(i, bond=100, present_day="")
        book = self.svc.voice_book("g", "u", i)
        for line in self.v.lines + list(voice.values()):
            self.assertIn(line, render.to_text(book))
        self.assertTrue(pilcards.render(book))

    def test_custom_variants_without_voice_pack(self):
        self.t.voices.clear()
        i = self.give()
        self.assertIn(self.svc.detail("g", i).data["result"].line, self.v.lines)
        self.assertIn("羁绊", render.to_text(self.svc.interact("g", "u", i)))

    def test_legacy_names_keep_progress_and_accept_old_commands(self):
        import sqlite3
        import tempfile
        from contextlib import closing

        old, new = "爆裂女神惠惠", "极光女神惠惠"
        self.assertEqual(self.t.find("爆裂女神").name, new)
        self.assertEqual(self.t.region("惠惠爆裂荒原").name, "惠惠赤沙荒原")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            with closing(Storage(path)) as db:
                db.sync_tiers({old: "UR"})
                result = self.svc.engine().build(self.t.find(new))
                result.variant, result.line = old, "爆裂旧台词"
                i = db.insert_megumi("g", "u", result, self.svc.today())
                db.update_megumi(i, locked=1, favorite=1, bond=65)
                db.add_dex("g", "u", old, 3)
                db.add_dex("g", "u", new, 1)
                db.log_draw("g", "u", self.svc.today(), result, "new")
                db.add_achievement("g", "u", "burst_star")
                db.update_player("g", "u", title="爆裂之极")
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("DELETE FROM meta WHERE key='names_v260'")
            for _ in range(2):
                with closing(Storage(path)) as db:
                    svc = MegumiService(db, self.t, {}.get, lambda: self.now)
                    svc.sync_tiers()
                    self.assertEqual(db.dex("g", "u"), {new})
                    self.assertEqual(db.dex_best("g", "u", new), 3)
                    self.assertEqual(db.get_player("g", "u", svc.today())["title"], "天赋异禀")
                    self.assertIn("天赋异禀", render.to_text(svc.set_title("g", "u", "爆裂之极")))
                    row = db.owned_variant("g", "u", new)[0]
                    self.assertEqual((row["id"], row["result"].variant, row["bond"]), (i, new, 65))
                    self.assertTrue(row["locked"] and row["favorite"])
                    for view in (svc.detail("g", i), svc.voice_book("g", "u", i), svc.archive("g", "u", old)):
                        self.assertNotIn("爆裂", render.to_text(view))
            with closing(sqlite3.connect(path)) as conn:
                self.assertEqual(conn.execute("SELECT variant FROM draw_log").fetchall(), [(new,)])
            with closing(Storage(path)) as db:
                svc = MegumiService(db, self.t, {}.get, lambda: self.now)
                eng = svc.engine()
                got = svc._acquire("g", "u", eng.build(self.t.find(new)), svc.today(), eng)
                self.assertEqual((got["id"], got["outcome"]), (i, "enhance"))
