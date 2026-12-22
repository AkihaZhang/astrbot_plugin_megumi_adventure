"""从指令入口校验参数错误时的实际存档和余额。"""
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from astrbot_stub import load_main

main = load_main()


class CommandTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        main.StarTools.get_data_dir = lambda _: Path(tmp.name)
        self.plugin = main.MegumiAdventure(None, {
            "group_whitelist": ["g"], "render_mode": "text", "cooldown_seconds": 0,
        })
        self.addAsyncCleanup(self.plugin.terminate)
        self.db = self.plugin.storage
        self.svc = self.plugin.svc
        self.db.add_crystals("g", "1", 100)

    async def send(self, handler, text, *targets, message_id=None, admin=True, role="member"):
        event = SimpleNamespace(
            get_group_id=lambda: "g", get_sender_id=lambda: "1", get_sender_name=lambda: "甲",
            get_message_str=lambda: text, get_messages=lambda: [main.Comp.At(qq=t) for t in targets],
            get_self_id=lambda: "999", is_admin=lambda: admin,
            message_obj=SimpleNamespace(message_id=message_id, raw_message={"sender": {"role": role}}), unified_msg_origin="qq:GroupMessage:g",
            plain_result=lambda value: value,
            chain_result=lambda chain: "".join(c.text for c in chain if isinstance(c, main.Comp.Plain)),
        )
        replies = [r async for r in handler(event)]
        self.assertEqual(len(replies), 1)
        return replies[0]

    def give(self, tier="SSR"):
        v = next(x for x in self.svc.t.variants if x.tier == tier)
        return self.db.insert_megumi("g", "1", self.svc.engine().build(v), self.svc.today())

    def player(self, uid="1"):
        return self.db.get_player("g", uid, self.svc.today())

    async def test_star_commands_parse_and_charge_once(self):
        i = self.give()
        handler = self.plugin.megumi_stars
        for text in ("星辉", "资质列表", "资质 #1", "星迹 #1", "自动升星 关闭", "继承 #1 2", "性格重塑 #1"):
            self.assertTrue(re.fullmatch(main.commands.STAR_PATTERN, "惠惠" + text))
        for bad in ("升星 #1 2", "自动升星", "星辉 3", "升星 #1 万能 确认", "继承 #1 -2", "保留 #1 0",
                    "潜能开发 #1 2", "性格重塑 #1 2", "资质列表 0", "升星 #1abc", "升星 #9223372036854775808"):
            self.assertIn("用法", await self.send(handler, "惠惠" + bad))
        self.assertEqual(self.player()["crystals"], 100)
        self.db.update_player("g", "1", shards=50)
        up = f"惠惠升星 #{i} 万能"
        self.assertIn("邀请函", await self.send(handler, "惠惠星辉"))
        self.assertIn("等级", await self.send(handler, "惠惠自动升星 关闭"))
        self.assertIn("邀请函", await self.send(handler, up, message_id=1))
        self.assertIn("已处理", await self.send(handler, up, message_id=1))
        self.assertEqual(self.player()["shards"], 50)
        self.db.update_player("g", "1", talent_fruit=1)
        roll = self.plugin.megumi_reroll
        self.assertIn("原值未变", await self.send(roll, f"惠惠洗练 #{i}", message_id=2))
        self.assertIn("已处理", await self.send(roll, f"惠惠洗练 #{i}", message_id=2))
        self.assertEqual((self.player()["talent_fruit"], self.player()["crystals"]), (0, 100))
        self.assertIn("候选", await self.send(handler, f"惠惠资质 #{i}"))
        self.assertIn("已保留", await self.send(handler, f"惠惠保留 #{i}"))
        self.assertIn("暂无", await self.send(handler, "惠惠资质列表"))

    async def test_partner_actions_and_bad_inputs(self):
        handler = self.plugin.megumi_partner
        i = self.give()
        self.assertFalse(re.fullmatch(main.commands.PARTNER_PATTERN, "惠惠性格重塑 #1"))
        for bad in ("邀请 龙女 2", "喂养 #1 0", "碎片兑换 女仆 2", "喂养 #0", "转化 龙女 -2",
                    "转化 龙女 1 确认", "性格 #1 认真 确认 多余", "特训 #1 多 2", "养成 #1 2",
                    "喂养 #9223372036854775808", "换装 #2", "换取 天赋果 -1", "换取 天赋果 1.2"):
            self.assertIn("用法", await self.send(handler, "惠惠" + bad), bad)
        self.assertEqual(self.player()["crystals"], 100)
        for _ in range(2):
            await self.send(handler, "惠惠换取 经验果 2", message_id=44)
        self.assertEqual((self.player()["crystals"], self.player()["fruit"]), (90, 2))
        self.assertIn("Lv.5", await self.send(handler, f"惠惠喂养 #{i} 2"))
        self.assertIn("种族值", await self.send(handler, f"惠惠养成 #{i}"))
        self.assertIn("高冷", await self.send(handler, f"惠惠性格 #{i}"))
        self.assertIn("初始", await self.send(handler, f"惠惠换装 #{i} 初始"))
        self.db.set_starlight("g", "1", "龙女惠惠", 2)
        self.assertIn("龙女", await self.send(handler, "惠惠邀请函"))
        self.assertIn("邀请成功", await self.send(handler, "惠惠邀请 龙女"))
        self.assertIn("25 结晶", await self.send(handler, "惠惠转化 龙女 全部"))
        self.assertEqual(self.db.starlight("g", "1"), {})

    async def test_simulation_is_isolated_and_limited(self):
        self.plugin.config.update(hidden_rate=0, rate_r=100, rate_sr=0, rate_ssr=0,
                                  enable_festival=False, pity_threshold=5)
        before = self.svc.rng.getstate(), self.db._conn.total_changes, self.player()
        report = await self.send(self.plugin.megumi_admin, "惠惠管理 概率模拟 100")
        self.assertIn("SSR 20", report)
        self.assertIn("保底触发 20", report)
        self.assertEqual(before, (self.svc.rng.getstate(), self.db._conn.total_changes, self.player()))
        for arg in ("0", "100001", "-1", "3.5", "10 多抽"):
            self.assertIn("用法", await self.send(self.plugin.megumi_admin, "惠惠管理 概率模拟 " + arg))

    async def test_manager_has_local_player_read_only_view(self):
        self.db.update_player("other", "2", name="其他群", crystals=999)
        cmd = "惠惠管理 玩家 @乙(2)"
        self.assertIn("本群没有", await self.send(self.plugin.megumi_admin, cmd, "2"))
        self.db.update_player("g", "2", name="小夏", crystals=58, flowers=3, notes=12, pity=5)
        before = self.db._conn.total_changes
        out = await self.send(self.plugin.megumi_admin, cmd, "2", admin=False, role="owner")
        for token in ("小夏", "结晶 58", "花束 3", "笔记 12", "75 抽"):
            self.assertIn(token, out)
        self.assertNotIn("999", out)
        self.assertEqual(before, self.db._conn.total_changes)
        self.assertIn("用法", await self.send(self.plugin.megumi_admin, cmd, "2", "3"))
        self.assertIn("只有管理员", await self.send(self.plugin.megumi_admin, cmd, "2", admin=False))

    async def test_performance_stats_are_aggregated_and_admin_only(self):
        self.assertIn("只有 AstrBot", await self.send(self.plugin.megumi_admin, "惠惠管理 性能",
                                                       admin=False, role="admin"))
        await self.send(self.plugin.megumi_profile, "惠惠主页")
        text = await self.send(self.plugin.megumi_admin, "惠惠管理 性能")
        for word in ("数据库", "业务", "P95", "ms"):
            self.assertIn(word, text)
        self.assertNotIn(str(self.plugin.data_dir), text)
        self.assertNotIn("甲", text)

    async def test_new_diagnostics_silent_in_disabled_groups(self):
        self.plugin.config["group_whitelist"] = []
        for cmd in ("玩家", "概率模拟", "性能"):
            event = SimpleNamespace(get_group_id=lambda: "g", is_admin=lambda: True,
                                    get_message_str=lambda: "惠惠管理 " + cmd, get_messages=lambda: [])
            self.assertEqual([], [r async for r in self.plugin.megumi_admin(event)])

    async def test_portrait_command_is_group_scoped_and_tolerates_missing_art(self):
        handler = self.plugin.megumi_portrait
        i = self.give()
        self.assertIn("用法", await self.send(handler, "惠惠立绘 删 #1"))
        self.assertIn("关闭", await self.send(handler, f"惠惠立绘 #{i}"))
        self.plugin.config["render_mode"] = "image"
        other = self.db.insert_megumi("b", "1", self.db.get_megumi("g", i)["result"], self.svc.today())
        self.assertIn("本群没有", await self.send(handler, f"惠惠立绘 #{other}"))
        image = SimpleNamespace(fromBase64=main.Comp.Plain)
        # 模拟插件加载器给延迟导入的本地出图模块提供包路径。
        root = Path(main.__file__).resolve().parent.parent
        with patch.object(main.Comp, "Image", image, create=True), patch.object(sys, "path", [str(root), *sys.path]):
            self.assertTrue((await self.send(handler, f"惠惠立绘 #{i}")).startswith("iVBOR"))
            self.assertTrue((await self.send(self.plugin.megumi_detail, f"惠惠详情 #{i}")).lstrip().startswith("/9j"))
            self.assertTrue((await self.send(self.plugin.megumi_map, "惠惠地图")).lstrip().startswith("/9j"))
        self.plugin.config["show_portraits"] = False
        self.assertIn("关闭", await self.send(handler, f"惠惠立绘 #{i}"))

    def test_new_commands_have_one_handler(self):
        handlers = {name: fn.command_pattern for name, fn in vars(type(self.plugin)).items()
                    if hasattr(fn, "command_pattern")}
        cases = {
            "my_megumi": ["我的惠惠", "我的惠惠 SSR 战力 2"],
            "megumi_flag": ["惠惠收藏 #1", "惠惠锁定 #1", "惠惠解锁 #1", "惠惠取消收藏 #1"],
            "megumi_dispatch": ["惠惠派遣", "惠惠派遣 #1 核心区"],
            "megumi_routes": ["惠惠派遣推荐", "惠惠派遣状态", "惠惠自动派遣"],
            "megumi_harvest": ["惠惠收获", "惠惠一键收获", "惠惠一键收获 再派遣"],
            "megumi_ledger": ["惠惠流水", "惠惠流水 2"],
            "megumi_research": ["惠惠研究院", "惠惠投票 自动研发", "惠惠科技", "惠惠研究院 升级", "惠惠共研", "惠惠研发 #2",
                                "惠惠研究 语录附带 2", "惠惠撤研"],
            "megumi_town": ["惠惠扩建", "惠惠扩建 农场", "惠惠自动建造", "惠惠研习#3", "惠惠学院 #3",
                            "惠惠农场 收获", "惠惠神秘商店", "惠惠购买 旧车票", "惠惠远征 #1", "惠惠远征基地",
                            "惠惠周常 领取", "惠惠维护", "惠惠纪念馆"],
            "megumi_boss": ["惠惠BOSS", "惠惠世界boss", "惠惠讨伐榜", "惠惠讨伐", "惠惠讨伐 #2 #3"],
            "megumi_voice_book": ["惠惠台词", "惠惠台词 #3"],
            "megumi_portrait": ["惠惠立绘", "惠惠立绘 #1"],
            "megumi_profile": ["惠惠主页", "惠惠主页 @乙(2)"],
            "megumi_interact": ["惠惠互动 #1", "惠惠送礼 #2"],
            "megumi_admin": ["惠惠管理 自检", "惠惠管理 流水 @乙(2)", "惠惠管理 备份"],
        }
        for expected, texts in cases.items():
            for text in texts:
                self.assertEqual([k for k, p in handlers.items() if re.search(p, text)], [expected], text)

    async def test_decompose_requires_exact_confirmation(self):
        i = self.give()
        for tail in ("不确认", "确认吗", "#2 确认", "确认 确认", ""):
            await self.send(self.plugin.megumi_decompose, f"惠惠分解 #{i} {tail}")
            self.assertIsNotNone(self.db.get_megumi("g", i), tail)
            self.assertEqual(self.player()["crystals"], 100)
        await self.send(self.plugin.megumi_decompose, f"惠惠分解 # {i} 确认")
        self.assertIsNone(self.db.get_megumi("g", i))
        self.assertEqual(self.player()["crystals"], 125)

    async def test_bad_number_never_selects_another_card(self):
        i = self.give("R")
        await self.send(self.plugin.megumi_decompose, f"惠惠分解 -{i}")
        self.assertIsNotNone(self.db.get_megumi("g", i))
        await self.send(self.plugin.megumi_reroll, f"惠惠重铸 #{i} 还是 #2")
        self.assertEqual(self.player()["crystals"], 100)
        await self.send(self.plugin.megumi_admin, f"惠惠管理 删除 先别删 #{i}")
        self.assertIsNotNone(self.db.get_megumi("g", i))
        await self.send(self.plugin.megumi_decompose, f"惠惠分解{i}")
        self.assertIsNone(self.db.get_megumi("g", i))

    async def test_invalid_count_never_spends_draws_or_crystals(self):
        for n in ("0", "11", "次", "-1", "9" * 5000):
            await self.send(self.plugin.megumi_multi, "惠惠连抽 " + n)
            self.assertEqual(self.player()["total_draws"], 0)
        for n in ("0次", "21", "次", "2.5", "9" * 5000):
            await self.send(self.plugin.megumi_exchange, "惠惠兑换 " + n)
            self.assertEqual(self.player()["crystals"], 100)

    async def test_default_counts_and_suffixes(self):
        await self.send(self.plugin.megumi_exchange, "惠惠兑换")
        await self.send(self.plugin.megumi_exchange, "惠惠兑换 ２ 次")
        self.assertEqual(self.player()["crystals"], 85)
        await self.send(self.plugin.megumi_multi, "惠惠连抽2次")
        self.assertEqual(self.player()["total_draws"], 2)
        await self.send(self.plugin.megumi_multi, "惠惠连抽")
        self.assertEqual(self.player()["total_draws"], 12)

    async def test_dispatch_rejects_out_of_range_and_handles_region(self):
        i = self.give()
        for n in ("9223372036854775808", "9" * 5000):
            await self.send(self.plugin.megumi_dispatch, "惠惠派遣 #" + n)
        self.assertEqual(self.db.get_megumi("g", i)["status"], "idle")
        await self.send(self.plugin.megumi_dispatch, f"惠惠派遣 #{i} 核心区")
        self.assertEqual(self.db.get_megumi("g", i)["status"], "dispatch")

    async def test_mention_digits_and_ambiguous_targets(self):
        i = self.give("R")  # 避免收到 SSR 时的成就奖励干扰余额
        await self.send(self.plugin.megumi_gift, f"惠惠赠送 #{i} @乙(2) @丙(3)", "2", "3")
        self.assertEqual(self.db.get_megumi("g", i)["user_id"], "1")
        await self.send(self.plugin.megumi_gift, f"惠惠赠送 @乙5(2) #{i}", "2")
        self.assertEqual(self.db.get_megumi("g", i)["user_id"], "2")
        await self.send(self.plugin.megumi_admin, "惠惠管理 发放结晶 -1 @乙(2)", "2")
        self.assertEqual(self.player("2")["crystals"], 0)
        await self.send(self.plugin.megumi_admin, "惠惠管理 发放结晶 3 @乙(2) @丙(3)", "2", "3")
        self.assertEqual([self.player(uid)["crystals"] for uid in ("2", "3")], [3, 3])

    async def test_replay_uses_message_id_not_text(self):
        self.plugin.config["exchange_daily_max"] = 20
        for mid in (-7, "-7", "8", "", None, "0"):
            await self.send(self.plugin.megumi_exchange, "惠惠兑换", message_id=mid)
        self.assertEqual(self.player()["bonus_draws"], 5)
        for _ in range(2):
            await self.send(self.plugin.adventure, "惠惠大陆大冒险", message_id="123")
            await self.send(self.plugin.megumi_admin, "惠惠管理 发放结晶 7 @乙(2)", "2", message_id=55)
        self.assertEqual(self.player()["total_draws"], 1)
        self.assertEqual(self.player("2")["crystals"], 7)
        query = await self.send(self.plugin.megumi_admin, "惠惠管理 流水 @乙(2)", "2")
        self.assertIn("管理员发放", query)
        self.assertNotIn("兑换", query)
        self.assertIn("兑换", await self.send(self.plugin.megumi_ledger, "惠惠流水"))

    async def test_card_and_route_commands(self):
        i = self.give()
        for action in ("收藏", "锁定", "解锁", "取消收藏"):
            self.assertIn(action, await self.send(self.plugin.megumi_flag, f"惠惠{action} #{i}"))
        self.assertIn("战力", await self.send(self.plugin.my_megumi, "我的惠惠 SSR 战力"))
        await self.send(self.plugin.megumi_routes, "惠惠派遣推荐")
        self.assertEqual(self.db.get_megumi("g", i)["status"], "idle")
        await self.send(self.plugin.megumi_routes, "惠惠自动派遣", message_id="a")
        self.assertIn(f"#{i}", await self.send(self.plugin.megumi_routes, "惠惠派遣状态"))
        self.db.update_megumi(i, dispatch_end=1)
        result = await self.send(self.plugin.megumi_harvest, "惠惠一键收获 再派遣", message_id="b")
        self.assertIn("原路线再派遣", result)
        self.assertEqual(self.db.get_megumi("g", i)["status"], "dispatch")

    async def test_maintenance_requires_bot_admin_and_backup_can_be_read(self):
        folder = self.plugin.data_dir / "backups" / "manual"
        for action in ("自检", "备份"):
            reply = await self.send(self.plugin.megumi_admin, f"惠惠管理 {action}", admin=False, role="owner")
            self.assertIn("AstrBot 管理员", reply)
        self.assertFalse(folder.exists())
        check = await self.send(self.plugin.megumi_admin, "惠惠管理 自检")
        self.assertIn("数据库正常", check)
        self.assertIn("资源正常", check)
        self.assertIn("配置正常", check)
        self.assertNotIn(str(self.plugin.data_dir), check)
        self.plugin.config["hidden_rate"] = 110
        self.plugin.config["dispatch_hours"] = "nan"
        check = await self.send(self.plugin.megumi_admin, "惠惠管理 自检")
        self.assertIn("hidden_rate", check)
        self.assertIn("dispatch_hours", check)
        self.assertFalse(folder.exists())
        for _ in range(2):
            result = await self.send(self.plugin.megumi_admin, "惠惠管理 备份")
            self.assertIn("备份完成", result)
            self.assertNotIn(str(self.plugin.data_dir), result)
        self.assertEqual(len(list(folder.glob("*.db"))), 2)
        self.db.add_crystals("g", "1", 5)
        backup = main.Storage(next(folder.glob("*.db")))
        self.addCleanup(backup.close)
        self.assertEqual(backup.get_player("g", "1", self.svc.today())["crystals"], 100)
        self.assertEqual(self.player()["crystals"], 105)

    async def test_ledger_permissions_and_pagination(self):
        for _ in range(11):
            self.svc.grant("g", ["2"], "结晶", 1, "1")
        result = await self.send(self.plugin.megumi_admin, "惠惠管理 流水 @乙(2)", "2", admin=False)
        self.assertNotIn("管理员发放", result)
        result = await self.send(self.plugin.megumi_ledger, "惠惠流水 @乙(2)", "2")
        self.assertNotIn("管理员发放", result)
        first = await self.send(self.plugin.megumi_admin, "惠惠管理 流水 @乙(2)", "2", admin=False, role="owner")
        self.assertEqual(first.count("管理员发放"), 10)
        self.assertIn("今日收入 11", first)
        last = await self.send(self.plugin.megumi_admin, "惠惠管理 流水 2 @乙(2)", "2")
        self.assertEqual(last.count("管理员发放"), 1)
        self.assertIn("0 → 1", last)

    async def test_lab_commands_and_gift_replay(self):
        self.plugin.config["domain"] = {"cobuild_points": 1000}
        await self.send(self.plugin.megumi_cobuild, "惠惠共建")
        lab = self.plugin.megumi_research
        self.assertIn("开工", await self.send(lab, "惠惠研究院 建造"))
        self.svc.cobuild("g", "2", "乙")
        self.assertIn("LV.1", await self.send(lab, "惠惠研究院"))
        self.assertIn("在研", await self.send(lab, "惠惠研究 自动建造"))
        self.assertIn("100", await self.send(lab, "惠惠共研"))
        i = self.give()
        self.assertIn("进驻", await self.send(lab, f"惠惠研发 #{i}"))
        self.assertIn("撤回", await self.send(lab, "惠惠撤研"))
        for _ in range(2):
            await self.send(self.plugin.megumi_interact, f"惠惠送礼 #{i}", message_id="gift")
        self.assertEqual(self.player()["crystals"], 98)
        self.assertIn("羁绊", await self.send(self.plugin.megumi_interact, f"惠惠互动 #{i}"))
        self.assertIn("乙", await self.send(self.plugin.megumi_profile, "惠惠主页 @乙(2)", "2"))

    async def test_quote_appended_to_player_only_and_text_fallback(self):
        from unittest.mock import patch
        self.db.finish_research("g", "quote1", 1, 0)
        with patch.object(self.svc.quote_rng, "random", return_value=0.0):
            admin = await self.send(self.plugin.megumi_admin, "惠惠管理 状态")
            self.assertNotIn("惠惠语录", admin)
            reply = await self.send(self.plugin.megumi_profile, "惠惠主页")
            self.assertIn("冒险者", reply)
            self.assertEqual(reply.count("惠惠语录"), 1)
            self.assertNotIn("惠惠语录", await self.send(self.plugin.megumi_profile, "惠惠主页"))

    async def test_boss_commands_are_explicit_and_strict(self):
        i = self.give()
        cmd = self.plugin.megumi_boss
        for arg in ("#0", "不对", "1.5", f"#{i} #{i}", "#1 #2 #3 #4", "@乙(2)"):
            self.assertIn("用法", await self.send(cmd, "惠惠讨伐 " + arg))
        self.assertIn("3/3", await self.send(cmd, "惠惠世界BOSS"))
        self.assertIn("2/3", await self.send(cmd, f"惠惠讨伐 #{i}"))
        self.assertIn("2/3", await self.send(cmd, "惠惠讨伐榜"))

    async def test_town_commands_parse_and_replay(self):
        self.db.domain_start("g", int(self.svc.now().timestamp()))
        for key in ("base1", "academy", "farm", "market", "outpost", "lab1"):
            self.db.domain_mark_done("g", key, 1)
        i = self.give()
        fn = self.plugin.megumi_town
        self.assertIn("研习笔记 +2", await self.send(fn, "惠惠农场 收获"))
        self.assertIn("需要 2 本", await self.send(fn, f"惠惠学院 #{i}"))
        for invalid in ("1.0", "确认", "#2 #3", "#0", "#99999999999999999999999"):
            await self.send(fn, "惠惠研习 " + invalid)
        await self.send(fn, f"惠惠研习 #{i}", "2")
        self.assertEqual(self.player()["notes"], 2)
        self.assertIn("LV.1", await self.send(fn, f"惠惠研习#{i}", message_id=1234))
        self.assertIn("已处理", await self.send(fn, f"惠惠研习#{i}", message_id=1234))
        self.assertEqual(self.player()["notes"], 0)
        self.assertIn("1 人", await self.send(fn, f"惠惠远征 #{i}"))
        self.assertIn("1 人", await self.send(fn, "惠惠远征基地"))
        self.assertIn("已投给", await self.send(self.plugin.megumi_research, "惠惠投票 自动建造"))
        self.assertIn("惠惠研习", main.render.help_text("经营"))
