"""在服务器本地校验存档、资源和配置。群消息不包含服务器路径、账号或异常详情。"""

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .config import config_issues as config_issues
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


def check_resources(path: Path) -> bool:
    t = Templates.load(path)
    files = ("map.png", "fonts/NotoSansSC-Subset-Regular.ttf", "fonts/NotoSansSC-Subset-Bold.ttf")
    return (bool(t.lore and t.builds and t.unlocked_regions(0))
            and all(r.focus in STAT_NAMES for r in t.regions)
            and all((path.parent / "portraits" / f"{v.name}.jpg").stat().st_size > 0 for v in t.all_variants())
            and all((path.parent / "evolutions" / f"{v.name}-{n}.jpg").stat().st_size > 0
                    for v in t.all_variants() for n in (1, 2))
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
