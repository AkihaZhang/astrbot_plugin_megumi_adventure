"""用实际立绘、地图和临时存档验证两套出图引擎。"""
import hashlib
import io
import json
import random
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from core import cards, diagnostics, mapimg, pilcards, portraits, radar, render
from core.config import Settings
from core.gacha import MAP_H, MAP_W, STAT_NAMES, Templates
from core.service import MegumiService
from core.storage import Storage

ROOT = Path(__file__).resolve().parents[1]
T = Templates.load(ROOT / "resources" / "templates.json")


class ArtTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = Storage(self.folder / "test.db")
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 12, 24, 14)
        self.svc = MegumiService(self.db, T, {}.get, lambda: self.now, rng=random.Random(8))
        self.name = "魔女惠惠"
        self.card = self.svc.engine().build(T.find(self.name), level="SSS")
        self.ident = self.db.insert_megumi("g", "u", self.card, self.svc.today())

    def test_bundled_artwork_covers_every_variant(self):
        seen = set()
        for v in T.all_variants():
            with self.subTest(v=v.name):
                art = portraits.load(v.name)
                self.assertIsNotNone(art)
                self.assertLess(abs(art.width - art.height), 12)
                uri = portraits.bundled_uri(v.name)
                self.assertTrue(uri.startswith("data:image/jpeg;base64,"))
                self.assertNotIn(uri, seen)
                seen.add(uri)
                # 不接受裁到相邻贴图，或把整张拼图当成一个角色。
                gray = art.convert("L")
                for edge in ((0, 0, art.width, 1), (0, 0, 1, art.height),
                             (art.width-1, 0, art.width, art.height), (0, art.height-1, art.width, art.height)):
                    self.assertGreater(gray.crop(edge).getextrema()[0], 160)
        self.assertEqual(len(seen), 40)
        with Image.open(ROOT / "logo.png") as logo:
            self.assertEqual(logo.width, logo.height)

    def test_every_evolved_sprite_is_complete_and_selectable(self):
        seen = set()
        for v in T.all_variants():
            for suffix in ("", "-1", "-2"):
                with self.subTest(variant=v.name, suffix=suffix):
                    name = v.name + suffix
                    art = portraits.load(name)
                    self.assertIsNotNone(art)
                    self.assertLess(abs(art.width - art.height), 12)
                    self.assertGreaterEqual(art.width, 330)
                    raw = portraits.bundled_uri(name)
                    self.assertTrue(raw.startswith("data:image/jpeg;base64,"))
                    code = hashlib.sha256(raw.encode()).digest()
                    self.assertNotIn(code, seen)
                    seen.add(code)
                    gray = art.convert("L")
                    for edge in ((0, 0, art.width, 1), (0, 0, 1, art.height),
                                 (art.width-1, 0, art.width, art.height), (0, art.height-1, art.width, art.height)):
                        self.assertGreater(gray.crop(edge).getextrema()[0], 160)
        self.assertEqual(len(seen), 120)

    def test_evolved_detail_pil_web_text_and_custom_switch(self):
        self.db.update_megumi(self.ident, partner_xp=4000)
        reply = self.svc.detail("g", self.ident)
        template, data = cards.build(reply)
        self.assertEqual(data["portrait_name"], self.name + "-2")
        self.assertEqual(data["portrait"], portraits.bundled_uri(self.name + "-2"))
        self.assertTrue(pilcards.render(reply))
        self.assertIn("种族值", template)
        self.assertIn("战斗值", template)
        self.assertIn("种族值", render.to_text(reply))
        self.assertIn("战斗值", render.to_text(reply))
        self.assertNotIn("SSS", render.to_text(reply))
        self.svc.partner("g", "u", "换装", self.ident, "初始")
        _, changed = cards.build(self.svc.detail("g", self.ident))
        self.assertEqual(changed["portrait_name"], self.name)
        self.assertEqual(changed["abilities"], data["abilities"])

    def test_override_is_local_only_and_bad_files_fall_back(self):
        path = self.folder / (self.name + ".png")
        reply = self.svc.detail("g", self.ident)
        uri = cards.build(reply)[1]["portrait"]
        Image.new("RGBA", (72, 140), (8, 15, 90, 255)).save(path)
        self.assertEqual(portraits.load(self.name, self.folder).size, (72, 140))
        self.assertEqual(cards.build(reply)[1]["portrait"], uri)
        self.assertTrue(pilcards.render(reply, portrait_dir=self.folder))
        self.assertTrue(portraits.standalone(self.name, self.folder).startswith(b"\x89PNG"))
        path.write_bytes(b"broken")
        self.assertEqual(portraits.load(self.name, self.folder).size, portraits.load(self.name).size)
        self.assertIsNone(portraits.load("../test", self.folder))
        with patch.object(portraits, "BUNDLED", self.folder):
            self.assertFalse(cards.build(reply)[1]["portrait"])
            self.assertEqual(pilcards.render(reply), pilcards.render(reply, show_portraits=False))

    def test_no_art_outside_folder_or_over_pixel_limit(self):
        root = self.folder / "portraits"
        root.mkdir()
        private = self.folder / "external.png"
        Image.new("RGB", (51, 31)).save(private)
        (root / "测试.png").symlink_to(private)
        self.assertIsNone(portraits.load("测试", root))
        Image.new("RGB", (4000, 2001)).save(root / "超大.png")
        self.assertIsNone(portraits.load("超大", root))

    def test_radar_and_profile_data_are_serializable(self):
        stars = {name: 10 for name in STAT_NAMES}
        self.assertEqual(radar.geometry(stars)["vertices"], radar.geometry(stars)["rings"][-1])
        self.assertEqual(radar.geometry({})["vertices"], [[0, 0]] * 5)
        self.db.update_megumi(self.ident, bond=100, partner_xp=11880, outfit=0)
        reply = self.svc.detail("g", self.ident)
        template, data = cards.build(reply)
        self.assertTrue(data["maxed"] and data["bonded"])
        self.assertEqual([s["k"] for s in data["stats"]], STAT_NAMES)
        self.assertIn("<svg", template)
        self.assertEqual(cards.build(reply, include_art=False)[1]["portrait"], "")
        self.assertEqual(cards.build(self.svc.profile("g", "u"))[1]["portrait_name"], self.name)
        self.assertNotIn("data:image", json.dumps(reply.data, default=str))
        self.assertNotIn("portrait", reply.data)
        json.dumps(data)
        with Image.open(io.BytesIO(pilcards.render(reply))) as im:
            self.assertEqual(im.width, 1080)
        self.assertNotEqual(pilcards.render(reply), pilcards.render(reply, show_portraits=False))

    def test_map_tracks_only_own_routes_without_settling(self):
        end = int(self.now.timestamp())
        for gid, uid, offset, area in (("g", "u", 0, "core"), ("g", "u", 3750, "core"),
                                       ("g", "v", -1, "sea"), ("b", "u", -1, "sea")):
            i = self.db.insert_megumi(gid, uid, self.card, self.svc.today())
            self.db.update_megumi(i, status="dispatch", dispatch_region=area, dispatch_end=end + offset)
        before = self.db._conn.total_changes
        reply = self.svc.world_map("g", "u", "小夏")
        regions = {r["key"]: r for r in reply.data["regions"]}
        self.assertEqual((regions["core"]["visitors"], regions["core"]["ready"]), (2, 1))
        self.assertEqual(regions["sea"]["visitors"], 0)
        self.assertEqual(len(reply.data["dispatches"]), 2)
        for line in reply.data["dispatches"]:
            self.assertIn(line, mapimg.legend(reply.data, True))
            self.assertIn(line, render.to_text(reply))
            self.assertIn(line, render.to_text(self.svc.dispatch_status("g", "u")))
        self.assertIn("待收获", reply.data["dispatches"][0])
        self.assertIn("1 小时", reply.data["dispatches"][1])
        self.assertEqual(before, self.db._conn.total_changes)
        jpeg, named = mapimg.render_bytes(reply.data)
        self.assertTrue(named)
        with Image.open(io.BytesIO(jpeg)) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertGreaterEqual(im.width, 1200)
        with patch.object(mapimg, "find_cjk_font", return_value=None):
            self.assertFalse(mapimg.render_bytes(reply.data)[1])
        self.assertTrue(all(0 < r.x < MAP_W and 0 < r.y < MAP_H for r in T.regions))

    def test_simulation_festival_and_live_settings(self):
        opts = dict(hidden_rate=0, festival_pity=1, festival_rate=0, pity_threshold=0)
        settings = Settings(opts.get)
        first = diagnostics.simulate(settings, T, self.now.date(), 10, seed=3)
        self.assertIn("限定 10 次", first)
        opts["hidden_rate"] = 100
        self.assertIn("UR 10 次", diagnostics.simulate(settings, T, self.now.date(), 10, seed=3))
        opts.update(rate_ssr="nan", pity_threshold=float("inf"))
        eng = settings.engine(T, random.Random(3))
        self.assertEqual((eng.weights["SSR"], eng.pity_threshold), (1.5, 80))

    def test_timings_are_bounded(self):
        stats = diagnostics.Timings()
        for _ in range(205):
            with stats.measure("业务"):
                pass
        self.assertEqual(len(stats.samples["业务"]), 200)
        self.assertIn("暂无样本", stats.report(self.folder / "absent.db"))
