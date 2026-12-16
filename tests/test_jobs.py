"""以群为单位验证后台发送、备份及插件卸载。"""

import asyncio
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from astrbot_stub import load_main

main = load_main()


class JobsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        main.StarTools.get_data_dir = lambda _: self.path
        self.plugin = main.MegumiAdventure(self, {
            "group_whitelist": ["a", "b", "c"], "render_mode": "text", "daily_report_time": "00:00",
        })
        self.addAsyncCleanup(self.plugin.terminate)
        self.plugin._now = lambda: datetime(2026, 11, 30, 12)
        self.db = self.plugin.storage
        for gid in ("a", "b", "c", "disabled"):
            self.db.touch_group(gid, gid)
            self.db.log_draw(gid, "u", "2026-11-29",
                             self.plugin.svc.engine().build(self.plugin.templates.variants[0]), "new")
        self.sent = []
        self.connected = False

    async def send_message(self, umo, chain):
        if not self.connected:
            if umo == "a":
                return False
            if umo == "b":
                raise ConnectionError("offline")
        self.sent.append(umo)
        return True

    async def test_reports_retry_failed_groups_only(self):
        with self.assertLogs("astrbot.test", level="WARNING"):
            await self.plugin._send_reports()
        self.assertEqual(self.sent, ["c"])
        days = {g["group_id"]: g["last_report_date"] for g in self.db.groups()}
        self.assertEqual(days, {"a": "", "b": "", "c": "2026-11-30", "disabled": ""})
        self.connected = True
        await self.plugin._send_reports()
        await self.plugin._send_reports()
        self.assertCountEqual(self.sent, ["a", "b", "c"])

    async def test_notifications_ignore_disabled_and_retry_offline_groups(self):
        with self.assertLogs("astrbot.test", level="WARNING"):
            await self.plugin._send_update_notices()
        self.assertEqual(self.sent, ["c"])
        self.connected = True
        await self.plugin._send_update_notices()
        await self.plugin._send_update_notices()
        self.assertCountEqual(self.sent, ["a", "b", "c"])

    async def test_failed_backup_can_retry_without_losing_old_records(self):
        self.db.log_draw("a", "u", "2025-01-01",
                         self.plugin.svc.engine().build(self.plugin.templates.variants[0]), "new")

        def interrupted(target):
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            Path(target).write_bytes(b"partial")
            raise OSError("no space")

        with patch.object(self.db, "backup_to", interrupted), self.assertRaises(OSError):
            self.plugin._backup_once_a_day()
        target = self.path / "backups" / "megumi-2026-11-30.db"
        self.assertFalse(target.exists())
        self.assertEqual(len(self.db.day_draws("a", "2025-01-01")), 1)
        self.plugin._backup_once_a_day()
        self.assertFalse(self.db.day_draws("a", "2025-01-01"))
        backup = main.Storage(target)
        self.addCleanup(backup.close)
        self.assertEqual(len(backup.day_draws("a", "2025-01-01")), 1)

    async def test_shutdown_waits_for_background_task(self):
        await self.plugin.initialize()
        await asyncio.sleep(0)
        task = self.plugin._report_task
        await self.plugin.terminate()
        self.assertTrue(task.done())

    async def test_report_retries_are_bounded_and_reset_the_next_day(self):
        with self.assertLogs("astrbot.test", level="WARNING") as logs:
            for _ in range(12):
                await self.plugin._send_reports()
        self.assertEqual(len(logs.records), 20)  # 两个离线群各 10 次
        self.connected = True
        self.plugin._now = lambda: datetime(2026, 12, 1, 12)
        self.db.log_draw("b", "u", "2026-11-30", self.plugin.svc.engine().build(self.plugin.templates.variants[0]), "new")
        await self.plugin._send_reports()
        self.assertEqual(self.sent, ["c", "b"])

    async def test_corrupt_snapshot_never_replaces_backup(self):
        def corrupt(path):
            path.write_bytes(b"incomplete backup" * 4)

        with patch.object(self.db, "backup_to", corrupt):
            with self.assertRaises(sqlite3.DatabaseError):
                self.plugin._backup_once_a_day()
        self.assertFalse(list((self.path / "backups").rglob("*.db")))
