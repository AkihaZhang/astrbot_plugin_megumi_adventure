"""从指令入口校验参数错误时的实际存档和余额。"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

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

    async def send(self, handler, text, *targets):
        event = SimpleNamespace(
            get_group_id=lambda: "g", get_sender_id=lambda: "1", get_sender_name=lambda: "甲",
            get_message_str=lambda: text, get_messages=lambda: [main.Comp.At(qq=t) for t in targets],
            get_self_id=lambda: "999", is_admin=lambda: True, unified_msg_origin="qq:GroupMessage:g",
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
