"""后台维护。发送和业务调用由插件入口提供，网络等待期间不占用数据库锁。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from .service import MegumiService, Reply, msg
from .storage import Storage

MAX_TRIES = 10


def daily_backup(db: Storage, folder: Path, today: date, keep: int) -> Path | None:
    """临时文件与成品在同一文件系统。备份完成前不能清理历史记录。"""
    target = folder / f"megumi-{today.isoformat()}.db"
    if keep <= 0 or target.exists():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as tmp:
        pending = Path(tmp) / target.name
        db.backup_to(pending)
        pending.replace(target)
    db.prune_draw_log((today - timedelta(days=60)).isoformat())
    for old in sorted(folder.glob("megumi-????-??-??.db"))[:-keep]:
        old.unlink(missing_ok=True)
    return target


class GroupJobs:
    def __init__(self, service: MegumiService, call: Callable,
                 send: Callable[[str, Reply], Awaitable[bool]], logger):
        self.service = service
        self.call = call
        self.send = send
        self.logger = logger
        self.day = ""
        self.failures: dict[str, int] = {}

    async def reports(self, groups: list[dict], now: datetime) -> None:
        today = now.date().isoformat()
        yesterday = (now.date() - timedelta(days=1)).isoformat()
        if self.day != today:
            self.day = today
            self.failures.clear()
        for group in groups:
            gid = group["group_id"]
            if (not group["umo"] or group["last_report_date"] == today
                    or self.failures.get(gid, 0) >= MAX_TRIES):
                continue
            try:
                reply = await self.call(self.service.report, gid, yesterday)
                if reply is not None and not await self.send(group["umo"], reply):
                    raise RuntimeError("平台返回发送失败")
                # 没有昨日记录时，当天也无需再查。
                await self.call(self.service.db.set_report_date, gid, today)
                if reply is not None:
                    self.logger.info(f"[惠惠] 已向群 {gid} 发送 {yesterday} 日报")
            except Exception as exc:
                tries = self.failures[gid] = self.failures.get(gid, 0) + 1
                self.logger.warning(f"[惠惠] 群 {gid} 日报失败（{tries}/{MAX_TRIES}）：{exc}")

    async def settle(self, groups: list[dict]) -> None:
        for group in groups:
            gid = group["group_id"]
            try:
                text = await self.call(self.service.domain_tick, gid)
                if text and group["umo"]:
                    if not await self.send(group["umo"], msg(text, at=False)):
                        raise RuntimeError("平台返回发送失败")
                    self.logger.info(f"[惠惠] 群 {gid} 的惠惠领域有建筑建成")
            except Exception as exc:
                self.logger.warning(f"[惠惠] 群 {gid} 领域结算或公告失败：{exc}")
