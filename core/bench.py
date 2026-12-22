"""惠惠管理 测速：在临时数据库里造一批数据，把每种卡片和地图各画几遍，报告耗时。

不碰真实数据：用的是临时目录里的数据库，跑完就删。
"""

from __future__ import annotations

import os
import platform
import random
import statistics
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .gacha import Templates
from .partners import MAX_XP
from .service import MegumiService
from .storage import Storage


def _sample_replies(svc: MegumiService, db: Storage, cfg: dict) -> dict:
    multi = svc.multi("g", "u1", "群友A", 10, True)
    for _ in range(25):
        svc.draw("g", "u1", "群友A")
    for _ in range(8):
        svc.draw("g", "u2", "群友B")
    db.add_crystals("g", "u1", 1000)
    svc.wish("g", "u1", "魔女")
    draw = svc.draw("g", "u1", "群友A")
    i = draw.data["id"]
    card = db.get_megumi("g", i)["result"]
    card.xp = MAX_XP
    svc.engine().unlock_traits(card)
    db.update_megumi(i, result=card, partner_xp=card.xp)
    db.add_dex("g", "u1", card.variant, card.archive_rank)
    return {
        "抽卡": draw,
        "详情": svc.detail("g", i),
        "养成": svc.partner("g", "u1", "养成", i),
        "十连": multi,
        "我的惠惠": svc.collection("g", "u1", "群友A"),
        "图鉴": svc.dex("g", "u1", "群友A"),
        "排行": svc.ranking("g"),
        "地图": svc.world_map("g", "u1", "群友A"),
    }


def _pil_version() -> str:
    import PIL

    return getattr(PIL, "__version__", "?")


def _cpu_name() -> str:
    try:  # Linux 上能从 /proc/cpuinfo 读到具体的 CPU 型号
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine() or "未知"


def run(templates: Templates, rounds: int = 3) -> str:
    from . import mapimg, pilcards  # 依赖 Pillow，用到时才导入

    with tempfile.TemporaryDirectory(prefix="megumi-bench-") as tmp:
        tmp = Path(tmp)
        db = Storage(tmp / "bench.db")
        cfg = {"cooldown_seconds": 0, "hidden_rate": 0, "daily_limit": 0, "group_rate_per_minute": 0,
               "daily_tasks": False}
        now = datetime(2026, 12, 6, 20, tzinfo=timezone(timedelta(hours=8)))
        svc = MegumiService(db, templates, lambda k, d: cfg.get(k, d), lambda: now, lambda: 0.0, random.Random(7))
        try:
            replies = _sample_replies(svc, db, cfg)
        finally:
            db.close()

        lines, total = [], []
        for name, reply in replies.items():
            ts, size = [], 0
            for _ in range(rounds):
                t = time.perf_counter()
                if name == "地图":
                    image, _ = mapimg.render_bytes(reply.data)
                    size = len(image)
                else:
                    size = len(pilcards.render(reply) or b"")
                ts.append((time.perf_counter() - t) * 1000)
            ms = statistics.median(ts)
            total.append(ms)
            lines.append(f"{name}：{ms:.0f} ms（{size // 1024} KB）")

    head = [
        f"本地出图测速（每项 {rounds} 次取中位数）",
        f"机器：{_cpu_name()} · {os.cpu_count()} 线程 · Python {platform.python_version()} · Pillow {_pil_version()}",
        f"字体：{pilcards.font_name()}",
    ]
    tail = [f"平均 {statistics.mean(total):.0f} ms，最慢 {max(total):.0f} ms"]
    return "\n".join(head + lines + tail)
