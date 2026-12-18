"""在服务器本地校验存档、资源和配置。群消息不包含服务器路径、账号或异常详情。"""

import math
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .gacha import STAT_NAMES, Templates
from .storage import Storage


def verified_backup(db: Storage, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        pending = Path(tmp) / target.name
        db.backup_to(pending)
        with closing(sqlite3.connect(pending.resolve().as_uri() + "?mode=ro", uri=True)) as snapshot:
            if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("备份完整性检查失败")
            snapshot.execute("SELECT crystals FROM player LIMIT 0")
            snapshot.execute("SELECT id,locked,favorite FROM megumi LIMIT 0")
        pending.replace(target)


def manual_backup(db: Storage, folder: Path, now: datetime) -> Path:
    name = f"megumi-{now:%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.db"
    target = folder / "manual" / name
    verified_backup(db, target)
    return target


def config_issues(cfg) -> list[str]:
    bad = []
    weights = {"rate_r": 83.5, "rate_sr": 15, "rate_ssr": 1.5}
    percentages = ("hidden_rate", "festival_rate", "pole_hidden_rate", "dispatch_find_rate")
    settings = {**weights, "dispatch_max": 2, "dispatch_hours": 4, "harvest_day_mult": 2,
                "exchange_cost": 5, "pity_threshold": 80, "daily_limit": 10, "backup_keep_days": 7,
                **dict.fromkeys(percentages, 0)}
    total = 0
    for key, default in settings.items():
        try:
            value = float(cfg(key, default))
            if not math.isfinite(value) or value < 0 or (key in percentages and value > 100):
                raise ValueError
            if key in ("dispatch_hours", "dispatch_max") and value <= 0:
                raise ValueError
            if key in weights:
                total += value
        except (TypeError, ValueError, OverflowError):
            bad.append(key)
    limits = {
        "domain": {"weekly_goal": (1, None), "farm_days": (1, 7),
                   **{f"cost_{k}": (1, None) for k in ("farm", "academy", "market", "outpost", "museum")}},
        "boss": {"daily_limit": (1, 99), "hp_per_day": (1, 1000000)},
        "growth": {"gift_cost": (0, None), "bond_rate": (0, 100), "cat_speed": (0, 90),
                   "maid_crystal": (0, 100), "nurse_retry": (0, 100), "tavern_discount": (0, None)},
        "research": {"daily_points": (1, None), "per_intelligence": (0, None), "researcher_bonus": (0, None),
                     "quote_cooldown": (0, None), **{f"cost_lab{i}": (1, None) for i in range(1, 4)}},
    }
    for group, fields in limits.items():
        section = cfg(group, {})
        if not isinstance(section, dict):
            bad.append(group)
            continue
        for key, (low, high) in fields.items():
            if key not in section:
                continue
            try:
                value = float(section[key])
                if not math.isfinite(value) or value < low or (high is not None and value > high):
                    raise ValueError
                if key != "per_intelligence" and not value.is_integer():
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                bad.append(f"{group}.{key}")
    if total == 0:
        bad.append("抽卡权重总和")
    try:
        ZoneInfo(str(cfg("timezone", "Asia/Shanghai")))
    except (ZoneInfoNotFoundError, ValueError):
        bad.append("timezone")
    try:
        datetime.strptime(str(cfg("daily_report_time", "09:00")), "%H:%M")
    except ValueError:
        bad.append("daily_report_time")
    return bad


def check_resources(path: Path) -> bool:
    t = Templates.load(path)
    files = ("map.png", "fonts/NotoSansSC-Subset-Regular.ttf", "fonts/NotoSansSC-Subset-Bold.ttf")
    return (bool(t.lore and t.builds and t.unlocked_regions(0))
            and all(r.focus in STAT_NAMES for r in t.regions)
            and all((path.parent / name).stat().st_size > 0 for name in files))


def self_check(db: Storage, path: Path, cfg, logger) -> str:
    lines = []
    for name, check in (("数据库", db.quick_check), ("资源", lambda: check_resources(path))):
        try:
            ok = check()
        except Exception as exc:
            logger.warning(f"[惠惠] {name}自检失败：{exc}")
            ok = False
        lines.append(name + ("正常" if ok else "异常，请检查服务器日志和插件文件"))
    issues = config_issues(cfg)
    lines.append("配置异常：" + "、".join(issues) if issues else "配置正常")
    return "\n".join(lines)
