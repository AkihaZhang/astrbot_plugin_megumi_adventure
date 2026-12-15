"""SQLite 存储。所有数据按 (group_id, user_id) 分开，群与群之间互不影响。

方法都是同步的，插件里通过 asyncio.to_thread 调用，避免阻塞事件循环。
旧版本（1.0）的数据库会在启动时自动补齐新字段。

2.0 起：megumi 表的 rarity / rarity_rank 两列存的是强化等级（A~SSS），
tier / tier_rank 是变体固定的稀有度（R~UR），每次启动按 templates.json 同步。
每一抽（包括重复抽到用来强化的）都记在 draw_log 里，日报和统计按它算。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .gacha import LEVEL_RANK, TIER_RANK, DrawResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS megumi (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id    TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    variant     TEXT NOT NULL,
    rarity      TEXT NOT NULL,
    rarity_rank INTEGER NOT NULL,
    data_json   TEXT NOT NULL,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_megumi_owner ON megumi (group_id, user_id);

CREATE TABLE IF NOT EXISTS player (
    group_id    TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    name        TEXT NOT NULL DEFAULT '',
    pity        INTEGER NOT NULL DEFAULT 0,
    today_count INTEGER NOT NULL DEFAULT 0,
    last_date   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (group_id, user_id)
);

CREATE TABLE IF NOT EXISTS dex (
    group_id TEXT NOT NULL,
    user_id  TEXT NOT NULL,
    variant  TEXT NOT NULL,
    PRIMARY KEY (group_id, user_id, variant)
);

CREATE TABLE IF NOT EXISTS achievement (
    group_id    TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    key         TEXT NOT NULL,
    unlocked_at INTEGER NOT NULL,
    PRIMARY KEY (group_id, user_id, key)
);

CREATE TABLE IF NOT EXISTS duel_log (
    group_id TEXT NOT NULL,
    attacker TEXT NOT NULL,
    defender TEXT NOT NULL,
    day      TEXT NOT NULL,
    PRIMARY KEY (group_id, attacker, defender, day)
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS draw_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id   TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    day        TEXT NOT NULL,
    variant    TEXT NOT NULL,
    tier       TEXT NOT NULL,
    outcome    TEXT NOT NULL,  -- new / enhance / max
    level      TEXT NOT NULL DEFAULT 'A'  -- 这一抽之后她的强化等级
);
CREATE INDEX IF NOT EXISTS idx_draw_log_day ON draw_log (group_id, day);

CREATE TABLE IF NOT EXISTS group_info (
    group_id         TEXT PRIMARY KEY,
    umo              TEXT NOT NULL DEFAULT '',
    last_report_date TEXT NOT NULL DEFAULT ''
);

-- 2.1：惠惠领域（惠惠共建）。progress 是正在建的那座建筑已有的建造值
CREATE TABLE IF NOT EXISTS domain (
    group_id    TEXT PRIMARY KEY,
    progress    REAL NOT NULL DEFAULT 0,
    last_settle INTEGER NOT NULL DEFAULT 0,
    started_at  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS domain_done (
    group_id TEXT NOT NULL,
    key      TEXT NOT NULL,
    done_at  INTEGER NOT NULL,
    PRIMARY KEY (group_id, key)
);
-- 每人每天贡献的建造值（共建 + 建筑工产出）
CREATE TABLE IF NOT EXISTS domain_log (
    group_id TEXT NOT NULL,
    day      TEXT NOT NULL,
    user_id  TEXT NOT NULL,
    points   REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, day, user_id)
);
"""

# 1.1 新增的字段：(表, 列, 定义)
NEW_COLUMNS = [
    ("megumi", "drawer_id", "TEXT NOT NULL DEFAULT ''"),  # 原始抽到的人（赠送后 user_id 会变）
    ("megumi", "draw_date", "TEXT NOT NULL DEFAULT ''"),
    ("megumi", "status", "TEXT NOT NULL DEFAULT 'idle'"),  # idle / dispatch
    ("megumi", "dispatch_end", "INTEGER NOT NULL DEFAULT 0"),
    ("megumi", "gifted_at", "INTEGER NOT NULL DEFAULT 0"),  # 1.2：收到赠送的时间，用于分解冷却
    ("megumi", "dispatch_region", "TEXT NOT NULL DEFAULT ''"),  # 1.3：派遣目的地
    ("player", "crystals", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "bonus_draws", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "wish", "TEXT NOT NULL DEFAULT ''"),
    ("player", "title", "TEXT NOT NULL DEFAULT ''"),
    ("player", "no_ss_streak", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "total_draws", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "duel_wins", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "duel_count", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "duel_date", "TEXT NOT NULL DEFAULT ''"),
    ("player", "exchange_count", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "exchange_date", "TEXT NOT NULL DEFAULT ''"),
    ("player", "dispatch_done", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "gift_count", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "gift_date", "TEXT NOT NULL DEFAULT ''"),
    ("player", "dispatch_success", "INTEGER NOT NULL DEFAULT 0"),  # 1.3：派遣成功次数，用于解锁区域
    ("dex", "best_rank", "INTEGER NOT NULL DEFAULT 0"),  # 1.4：强化到过的最高等级（2.0 以前是见过的最高评级），用于解锁惠惠档案
    ("player", "fest_pity", "INTEGER NOT NULL DEFAULT 0"),  # 1.5：本次活动连续没出限定的抽数
    ("player", "fest_key", "TEXT NOT NULL DEFAULT ''"),      # 1.5：fest_pity 属于哪一场活动
    ("player", "task_date", "TEXT NOT NULL DEFAULT ''"),     # 1.6：每日任务
    ("player", "task_draw", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "task_dispatch", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "task_duel", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "task_done", "TEXT NOT NULL DEFAULT ''"),     # 已领取奖励的任务，逗号分隔
    ("megumi", "dispatch_event", "INTEGER NOT NULL DEFAULT 0"),  # 1.6：在丰收日出发的派遣
    ("megumi", "tier", "TEXT NOT NULL DEFAULT ''"),  # 2.0：稀有度 R/SR/SSR/UR
    ("megumi", "tier_rank", "INTEGER NOT NULL DEFAULT 0"),
    ("megumi", "build_since", "INTEGER NOT NULL DEFAULT 0"),  # 2.1：开始当建筑工的时间（status='build'）
    ("megumi", "build_points", "REAL NOT NULL DEFAULT 0"),    # 2.1：这次上工累计的建造值
    ("player", "cobuild_date", "TEXT NOT NULL DEFAULT ''"),   # 2.1：最近一次惠惠共建的日期
    ("player", "tavern_date", "TEXT NOT NULL DEFAULT ''"),    # 2.2：惠惠酒馆，下面三项属于哪一天
    ("player", "tavern_slots", "TEXT NOT NULL DEFAULT ''"),   # 2.2：今天的招募栏位（JSON）
    ("player", "tavern_free", "INTEGER NOT NULL DEFAULT 0"),  # 2.2：今天用掉的免费刷新次数
    ("player", "tavern_paid", "INTEGER NOT NULL DEFAULT 0"),  # 2.2：今天花结晶刷新的次数
    ("group_info", "notice_version", "TEXT NOT NULL DEFAULT ''"),  # 2.3：这个群收到过更新公告的最新版本
]

PLAYER_DEFAULTS = {
    "name": "", "pity": 0, "today_count": 0, "last_date": "", "crystals": 0,
    "bonus_draws": 0, "wish": "", "title": "", "no_ss_streak": 0, "total_draws": 0,
    "duel_wins": 0, "duel_count": 0, "duel_date": "", "exchange_count": 0,
    "exchange_date": "", "dispatch_done": 0, "gift_count": 0, "gift_date": "",
    "dispatch_success": 0, "fest_pity": 0, "fest_key": "",
    "task_date": "", "task_draw": 0, "task_dispatch": 0, "task_duel": 0, "task_done": "",
    "cobuild_date": "", "tavern_date": "", "tavern_slots": "", "tavern_free": 0, "tavern_paid": 0,
}
PLAYER_FIELDS = set(PLAYER_DEFAULTS)
MEGUMI_FIELDS = {"user_id", "data_json", "status", "dispatch_end", "variant", "rarity", "rarity_rank",
                 "gifted_at", "dispatch_region", "dispatch_event", "tier", "tier_rank",
                 "build_since", "build_points"}


class Storage:
    def __init__(self, db_path: str | Path, tz=None) -> None:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._rename_legacy()
            self._conn.executescript(SCHEMA)
            self._migrate(tz or timezone(timedelta(hours=8)))
            self._conn.commit()

    def _rename_legacy(self) -> None:
        """1.0 版的表叫 huihui，改名为 megumi。"""
        tables = {r[0] for r in self._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "huihui" in tables and "megumi" not in tables:
            self._conn.execute("DROP INDEX IF EXISTS idx_huihui_owner")
            self._conn.execute("ALTER TABLE huihui RENAME TO megumi")

    def _migrate(self, tz) -> None:
        for table, col, decl in NEW_COLUMNS:
            cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        # 补齐旧数据
        self._conn.execute("UPDATE megumi SET drawer_id=user_id WHERE drawer_id=''")
        for row in self._conn.execute("SELECT id, created_at FROM megumi WHERE draw_date=''").fetchall():
            d = datetime.fromtimestamp(row["created_at"], tz).date().isoformat()
            self._conn.execute("UPDATE megumi SET draw_date=? WHERE id=?", (d, row["id"]))
        self._conn.execute(
            "INSERT OR IGNORE INTO dex (group_id, user_id, variant)"
            " SELECT group_id, user_id, variant FROM megumi"
        )
        self._conn.execute(
            "UPDATE dex SET best_rank=MAX(best_rank, COALESCE((SELECT MAX(m.rarity_rank) FROM megumi m"
            " WHERE m.group_id=dex.group_id AND m.variant=dex.variant"
            " AND (m.user_id=dex.user_id OR m.drawer_id=dex.user_id)), 0))"
        )
        self._conn.execute(
            "UPDATE player SET total_draws=(SELECT COUNT(*) FROM megumi h"
            " WHERE h.group_id=player.group_id AND h.drawer_id=player.user_id)"
            " WHERE total_draws=0"
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_megumi_day ON megumi (group_id, draw_date)")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- 玩家 ----------

    def get_player(self, gid: str, uid: str, today: str) -> dict:
        """返回玩家状态；按天计数的字段在跨天后视为 0。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM player WHERE group_id=? AND user_id=?", (gid, uid)
            ).fetchone()
        p = dict(PLAYER_DEFAULTS)
        if row is not None:
            p.update({k: row[k] for k in PLAYER_DEFAULTS})
        if p["last_date"] != today:
            p["today_count"] = 0
        if p["duel_date"] != today:
            p["duel_count"] = 0
        if p["exchange_date"] != today:
            p["exchange_count"] = 0
        if p["gift_date"] != today:
            p["gift_count"] = 0
        if p["task_date"] != today:
            p.update(task_draw=0, task_dispatch=0, task_duel=0, task_done="")
        if p["tavern_date"] != today:  # 惠惠酒馆每天 0 点换一批，刷新次数也重置
            p.update(tavern_slots="", tavern_free=0, tavern_paid=0)
        return p

    def update_player(self, gid: str, uid: str, **fields) -> None:
        bad = set(fields) - PLAYER_FIELDS
        if bad:
            raise ValueError(f"unknown player fields: {bad}")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO player (group_id, user_id) VALUES (?, ?)", (gid, uid)
            )
            if fields:
                sets = ", ".join(f"{k}=?" for k in fields)
                self._conn.execute(
                    f"UPDATE player SET {sets} WHERE group_id=? AND user_id=?",
                    (*fields.values(), gid, uid),
                )

    def add_crystals(self, gid: str, uid: str, n: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO player (group_id, user_id) VALUES (?, ?)", (gid, uid)
            )
            self._conn.execute(
                "UPDATE player SET crystals=crystals+? WHERE group_id=? AND user_id=?", (n, gid, uid)
            )

    def add_bonus_draws(self, gid: str, uid: str, n: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO player (group_id, user_id) VALUES (?, ?)", (gid, uid)
            )
            self._conn.execute(
                "UPDATE player SET bonus_draws=bonus_draws+? WHERE group_id=? AND user_id=?",
                (n, gid, uid),
            )

    def reset_today(self, gid: str, uid: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE player SET today_count=0 WHERE group_id=? AND user_id=?", (gid, uid)
            )
            return cur.rowcount > 0

    # ---------- 惠惠 ----------

    def insert_megumi(self, gid: str, uid: str, result: DrawResult, today: str) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO megumi (group_id, user_id, drawer_id, variant, rarity, rarity_rank, tier, tier_rank,"
                " data_json, created_at, draw_date) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (gid, uid, uid, result.variant, result.level, LEVEL_RANK[result.level],
                 result.tier, TIER_RANK.get(result.tier, 0),
                 json.dumps(result.to_dict(), ensure_ascii=False), int(time.time()), today),
            )
            return int(cur.lastrowid)

    @staticmethod
    def _row(r) -> dict:
        result = DrawResult.from_dict(json.loads(r["data_json"]))
        if r["tier"]:  # 稀有度以列为准（启动时按 templates.json 同步过）
            result.tier = r["tier"]
        return {
            "id": r["id"], "user_id": r["user_id"], "status": r["status"],
            "dispatch_end": r["dispatch_end"], "gifted_at": r["gifted_at"],
            "dispatch_region": r["dispatch_region"], "dispatch_event": r["dispatch_event"],
            "build_since": r["build_since"], "build_points": r["build_points"],
            "result": result,
        }

    def get_megumi(self, gid: str, draw_id: int) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM megumi WHERE id=? AND group_id=?", (draw_id, gid)
            ).fetchone()
        return self._row(r) if r else None

    def update_megumi(self, draw_id: int, result: DrawResult | None = None, **fields) -> None:
        if result is not None:
            fields["data_json"] = json.dumps(result.to_dict(), ensure_ascii=False)
            fields["rarity"], fields["rarity_rank"] = result.level, LEVEL_RANK[result.level]
        bad = set(fields) - MEGUMI_FIELDS
        if bad:
            raise ValueError(f"unknown megumi fields: {bad}")
        with self._lock, self._conn:
            sets = ", ".join(f"{k}=?" for k in fields)
            self._conn.execute(f"UPDATE megumi SET {sets} WHERE id=?", (*fields.values(), draw_id))

    def delete_megumi(self, draw_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM megumi WHERE id=?", (draw_id,))

    def list_user(self, gid: str, uid: str, limit: int = 10, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM megumi WHERE group_id=? AND user_id=?"
        args: list = [gid, uid]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY tier_rank DESC, rarity_rank DESC, id DESC"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]

    def owned_variant(self, gid: str, uid: str, variant: str) -> list[dict]:
        """自己持有的同一变体（可能有多只，2.0 以前允许重复持有）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM megumi WHERE group_id=? AND user_id=? AND variant=? ORDER BY rarity_rank DESC, id",
                (gid, uid, variant),
            ).fetchall()
        return [self._row(r) for r in rows]

    def count_by_tier(self, gid: str, uid: str) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT tier, COUNT(*) AS n FROM megumi WHERE group_id=? AND user_id=? GROUP BY tier",
                (gid, uid),
            ).fetchall()
        return {r["tier"]: r["n"] for r in rows}

    def ssr_drawn_on(self, gid: str, uid: str, day: str) -> int:
        """这一天抽到 SSR 及以上的次数（包括重复抽到用来强化的）。"""
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM draw_log WHERE group_id=? AND user_id=? AND day=? AND tier IN ('SSR', 'UR')",
                (gid, uid, day),
            ).fetchone()[0]

    def log_draw(self, gid: str, uid: str, day: str, result: DrawResult, outcome: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO draw_log (group_id, user_id, day, variant, tier, outcome, level) VALUES (?,?,?,?,?,?,?)",
                (gid, uid, day, result.variant, result.tier, outcome, result.level),
            )

    def sync_tiers(self, tiers: dict[str, str]) -> int:
        """按 templates.json 更新每只惠惠的稀有度；第一次升级到 2.0 时用旧数据补出抽卡记录。返回改了几只。"""
        changed = 0
        with self._lock, self._conn:
            for variant, tier in tiers.items():
                cur = self._conn.execute(
                    "UPDATE megumi SET tier=?, tier_rank=? WHERE variant=? AND (tier<>? OR tier_rank<>?)",
                    (tier, TIER_RANK[tier], variant, tier, TIER_RANK[tier]),
                )
                changed += cur.rowcount
            self._conn.execute("UPDATE megumi SET tier='R', tier_rank=0 WHERE tier=''")
            if self._conn.execute("SELECT value FROM meta WHERE key='draw_log_backfill'").fetchone() is None:
                self._conn.execute(
                    "INSERT INTO draw_log (group_id, user_id, day, variant, tier, outcome, level)"
                    " SELECT group_id, drawer_id, draw_date, variant, tier, 'new', rarity FROM megumi ORDER BY id"
                )
                self._conn.execute("INSERT INTO meta (key, value) VALUES ('draw_log_backfill', '1')")
        return changed

    def prune_draw_log(self, before_day: str) -> int:
        """删掉 before_day 之前的抽卡记录（日报和统计只用最近几天）。"""
        with self._lock, self._conn:
            return self._conn.execute("DELETE FROM draw_log WHERE day < ?", (before_day,)).rowcount

    # ---------- 图鉴 ----------

    def add_dex(self, gid: str, uid: str, variant: str, rank: int = 0) -> bool:
        """记入图鉴并更新强化到过的最高等级，返回是否是第一次获得。"""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO dex (group_id, user_id, variant, best_rank) VALUES (?,?,?,?)",
                (gid, uid, variant, rank),
            )
            first = cur.rowcount > 0
            if not first:
                self._conn.execute(
                    "UPDATE dex SET best_rank=MAX(best_rank, ?) WHERE group_id=? AND user_id=? AND variant=?",
                    (rank, gid, uid, variant),
                )
            return first

    def dex_best(self, gid: str, uid: str, variant: str) -> int | None:
        """强化到过的最高等级；没遇到过返回 None。"""
        with self._lock:
            r = self._conn.execute(
                "SELECT best_rank FROM dex WHERE group_id=? AND user_id=? AND variant=?", (gid, uid, variant)
            ).fetchone()
        return None if r is None else int(r["best_rank"])

    def dex(self, gid: str, uid: str) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT variant FROM dex WHERE group_id=? AND user_id=?", (gid, uid)
            ).fetchall()
        return {r["variant"] for r in rows}

    # ---------- 成就 ----------

    def achievements(self, gid: str, uid: str) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, unlocked_at FROM achievement WHERE group_id=? AND user_id=?", (gid, uid)
            ).fetchall()
        return {r["key"]: r["unlocked_at"] for r in rows}

    def add_achievement(self, gid: str, uid: str, key: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO achievement (group_id, user_id, key, unlocked_at) VALUES (?,?,?,?)",
                (gid, uid, key, int(time.time())),
            )
            return cur.rowcount > 0

    # ---------- 对决记录 ----------

    def dueled_today(self, gid: str, attacker: str, defender: str, day: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM duel_log WHERE group_id=? AND attacker=? AND defender=? AND day=?",
                (gid, attacker, defender, day),
            ).fetchone() is not None

    def log_duel(self, gid: str, attacker: str, defender: str, day: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO duel_log (group_id, attacker, defender, day) VALUES (?,?,?,?)",
                (gid, attacker, defender, day),
            )
            # 只保留最近的记录，避免无限增长
            self._conn.execute("DELETE FROM duel_log WHERE group_id=? AND day<>?", (gid, day))

    # ---------- 排行与日报 ----------

    def ranking(self, gid: str, limit: int = 10, exclude: list[str] | tuple = ()) -> list[dict]:
        """本群排行：持有的 SSR 以上种类数优先，其次图鉴种类数，再次强化满级的数量。
        exclude 里的变体（惠惠领域人人都送的建筑惠惠）不计入。"""
        ex = list(exclude) or [""]
        marks = ",".join("?" * len(ex))
        with self._lock:
            rows = self._conn.execute(
                "SELECT h.user_id, COALESCE(p.name, '') AS name, COALESCE(p.title, '') AS title,"
                " COUNT(DISTINCT CASE WHEN h.tier_rank>=2 THEN h.variant END) AS ssr,"
                " (SELECT COUNT(*) FROM dex d WHERE d.group_id=h.group_id AND d.user_id=h.user_id"
                f"  AND d.variant NOT IN ({marks})) AS kinds,"
                " SUM(h.rarity='SSS') AS maxed, COUNT(*) AS total"
                " FROM megumi h LEFT JOIN player p ON p.group_id=h.group_id AND p.user_id=h.user_id"
                f" WHERE h.group_id=? AND h.variant NOT IN ({marks}) GROUP BY h.user_id"
                " ORDER BY ssr DESC, kinds DESC, maxed DESC, total DESC LIMIT ?",
                (*ex, gid, *ex, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def day_draws(self, gid: str, day: str) -> list[dict]:
        """这一天的每一抽：user_id, name, variant, tier, outcome, level。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT l.user_id, COALESCE(p.name, '') AS name, l.variant, l.tier, l.outcome, l.level"
                " FROM draw_log l LEFT JOIN player p ON p.group_id=l.group_id AND p.user_id=l.user_id"
                " WHERE l.group_id=? AND l.day=? ORDER BY l.id",
                (gid, day),
            ).fetchall()
        return [dict(r) for r in rows]

    def player_name(self, gid: str, uid: str) -> str:
        with self._lock:
            r = self._conn.execute(
                "SELECT name FROM player WHERE group_id=? AND user_id=?", (gid, uid)
            ).fetchone()
        return (r["name"] if r else "") or uid

    # ---------- 元数据 / 备份 / 统计 ----------

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            r = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return None if r is None else r["value"]

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def backup_to(self, path: str | Path) -> None:
        """用 SQLite 的在线备份，写入过程中也能得到一致的快照。"""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            dst = sqlite3.connect(str(path))
            try:
                self._conn.backup(dst)
            finally:
                dst.close()

    def group_overview(self, gid: str) -> dict:
        with self._lock:
            players = self._conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(crystals), 0) AS c FROM player WHERE group_id=?", (gid,)
            ).fetchone()
            draws = self._conn.execute(
                "SELECT tier, COUNT(*) AS n FROM megumi WHERE group_id=? GROUP BY tier", (gid,)
            ).fetchall()
            maxed = self._conn.execute(
                "SELECT COUNT(*) FROM megumi WHERE group_id=? AND rarity='SSS'", (gid,)
            ).fetchone()[0]
            out = self._conn.execute(
                "SELECT COUNT(*) FROM megumi WHERE group_id=? AND status='dispatch'", (gid,)
            ).fetchone()[0]
            building = self._conn.execute(
                "SELECT COUNT(*) FROM megumi WHERE group_id=? AND status='build'", (gid,)
            ).fetchone()[0]
        by_tier = {r["tier"]: r["n"] for r in draws}
        return {"players": players["n"], "crystals": players["c"], "held": sum(by_tier.values()),
                "by_tier": by_tier, "maxed": maxed, "dispatching": out, "building": building}

    # ---------- 惠惠领域 ----------

    def domain_get(self, gid: str) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM domain WHERE group_id=?", (gid,)).fetchone()
        return dict(r) if r else None

    def domain_start(self, gid: str, now_ts: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO domain (group_id, progress, last_settle, started_at) VALUES (?, 0, ?, ?)",
                (gid, now_ts, now_ts),
            )

    def domain_set(self, gid: str, progress: float, last_settle: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE domain SET progress=?, last_settle=? WHERE group_id=?",
                               (progress, last_settle, gid))

    def domain_done(self, gid: str) -> dict[str, int]:
        """已建成的建筑：{key: 建成时间}。"""
        with self._lock:
            rows = self._conn.execute("SELECT key, done_at FROM domain_done WHERE group_id=?", (gid,)).fetchall()
        return {r["key"]: r["done_at"] for r in rows}

    def domain_mark_done(self, gid: str, key: str, now_ts: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT OR IGNORE INTO domain_done (group_id, key, done_at) VALUES (?, ?, ?)",
                               (gid, key, now_ts))

    def domain_add(self, gid: str, day: str, uid: str, points: float) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO domain_log (group_id, day, user_id, points) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(group_id, day, user_id) DO UPDATE SET points=points+excluded.points",
                (gid, day, uid, points),
            )

    def domain_contrib(self, gid: str, limit: int = 0) -> list[dict]:
        """累计贡献（共建 + 建筑工产出），从高到低：user_id, name, points。"""
        sql = ("SELECT l.user_id, COALESCE(p.name, '') AS name, SUM(l.points) AS points"
               " FROM domain_log l LEFT JOIN player p ON p.group_id=l.group_id AND p.user_id=l.user_id"
               " WHERE l.group_id=? GROUP BY l.user_id HAVING SUM(l.points) > 0 ORDER BY points DESC, l.user_id")
        args: list = [gid]
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def domain_day(self, gid: str, day: str) -> dict:
        with self._lock:
            r = self._conn.execute(
                "SELECT COUNT(*) AS players, COALESCE(SUM(points), 0) AS points FROM domain_log"
                " WHERE group_id=? AND day=? AND points > 0", (gid, day),
            ).fetchone()
        return {"players": r["players"], "points": r["points"]}

    def builders(self, gid: str) -> list[dict]:
        """本群正在领域里当建筑工的惠惠。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM megumi WHERE group_id=? AND status='build' ORDER BY id", (gid,)
            ).fetchall()
        return [self._row(r) for r in rows]

    def release_builders(self, gid: str) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE megumi SET status='idle', build_since=0, build_points=0 WHERE group_id=? AND status='build'",
                (gid,),
            )
            return cur.rowcount

    # ---------- 群信息 ----------

    def touch_group(self, gid: str, umo: str, version: str = "") -> None:
        """记下群的会话；新群直接记成已看过当前版本的公告（刚开始玩的群不用收「更新啦」）。"""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO group_info (group_id, umo, notice_version) VALUES (?, ?, ?)"
                " ON CONFLICT(group_id) DO UPDATE SET umo=excluded.umo",
                (gid, umo, version),
            )

    def set_notice_version(self, gid: str, version: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE group_info SET notice_version=? WHERE group_id=?", (version, gid))

    def groups(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM group_info").fetchall()]

    def set_report_date(self, gid: str, day: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE group_info SET last_report_date=? WHERE group_id=?", (day, gid))
