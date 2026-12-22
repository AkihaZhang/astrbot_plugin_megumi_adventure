"""SQLite 表定义和旧库升级。新增列和对应的数据回填必须一起提交。"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from .legacy import GODDESS, OLD_GODDESS, OLD_TITLES
from .partners import MAX_XP, threshold


def _rename_legacy_content(conn):
    """保留卡号和隐藏款的最高图鉴等级，佩戴中的称号跟随改名。"""
    if conn.execute("SELECT 1 FROM meta WHERE key='names_v260'").fetchone():
        return
    rows = conn.execute("SELECT id, data_json FROM megumi WHERE variant=?", (OLD_GODDESS,)).fetchall()
    for draw_id, raw in rows:
        data = json.loads(raw)
        data["variant"] = GODDESS
        conn.execute("UPDATE megumi SET variant=?, data_json=? WHERE id=?",
                     (GODDESS, json.dumps(data, ensure_ascii=False), draw_id))
    conn.execute(
        "INSERT INTO dex(group_id, user_id, variant, best_rank)"
        " SELECT group_id, user_id, ?, best_rank FROM dex WHERE variant=?"
        " ON CONFLICT(group_id, user_id, variant) DO UPDATE SET best_rank=max(best_rank, excluded.best_rank)",
        (GODDESS, OLD_GODDESS),
    )
    conn.execute("DELETE FROM dex WHERE variant=?", (OLD_GODDESS,))
    conn.execute("UPDATE draw_log SET variant=? WHERE variant=?", (GODDESS, OLD_GODDESS))
    for old, new in OLD_TITLES.items():
        conn.execute("UPDATE player SET title=? WHERE title=?", (new, old))
    conn.execute("INSERT INTO meta(key, value) VALUES ('names_v260', '1')")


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

-- 原专属星辉按原数量沿用为同款邀请函，跟随玩家。候选跟随卡号，删除卡片时一并清理。
CREATE TABLE IF NOT EXISTS starlight (
    group_id TEXT NOT NULL, user_id TEXT NOT NULL, variant TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK(amount >= 0),
    PRIMARY KEY (group_id, user_id, variant)
);
CREATE TABLE IF NOT EXISTS aptitude (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draw_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    rank INTEGER NOT NULL CHECK(rank BETWEEN 0 AND 3),
    payload TEXT NOT NULL,
    UNIQUE (draw_id, kind, rank, payload)
);
CREATE TRIGGER IF NOT EXISTS clear_aptitude AFTER DELETE ON megumi
BEGIN
    DELETE FROM aptitude WHERE draw_id=OLD.id;
END;

CREATE TABLE IF NOT EXISTS player (
    group_id    TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    name        TEXT NOT NULL DEFAULT '',
    pity        INTEGER NOT NULL DEFAULT 0,
    today_count INTEGER NOT NULL DEFAULT 0,
    last_date   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (group_id, user_id)
);

-- v2.4：每次结算共享一个操作号，旧存档从升级后的第一笔变动开始记录。
CREATE TABLE IF NOT EXISTS crystal_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    day TEXT NOT NULL,
    delta INTEGER NOT NULL,
    before_balance INTEGER NOT NULL,
    after_balance INTEGER NOT NULL,
    reason TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT '',
    CHECK (after_balance = before_balance + delta AND after_balance >= 0)
);
CREATE INDEX IF NOT EXISTS idx_ledger_owner ON crystal_ledger (group_id, user_id, id);
CREATE INDEX IF NOT EXISTS idx_ledger_day ON crystal_ledger (group_id, user_id, day);

CREATE TABLE IF NOT EXISTS handled_message (
    origin TEXT NOT NULL,
    bot TEXT NOT NULL,
    sender TEXT NOT NULL,
    message_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (origin, bot, sender, message_id)
);
CREATE INDEX IF NOT EXISTS idx_handled_time ON handled_message (created_at);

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
    outcome    TEXT NOT NULL,  -- new / enhance / star / max
    level      TEXT NOT NULL DEFAULT 'A'  -- 这一抽记录的伙伴等级，兼容旧版强化标签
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
-- 每群每周首次查看时锁定首领和难度，击败时在同一事务中发奖。
CREATE TABLE IF NOT EXISTS world_boss (
    group_id TEXT NOT NULL,
    week TEXT NOT NULL,
    kind TEXT NOT NULL,
    max_hp INTEGER NOT NULL CHECK(max_hp > 0),
    hp INTEGER NOT NULL CHECK(hp BETWEEN 0 AND max_hp),
    PRIMARY KEY (group_id, week)
);
CREATE TABLE IF NOT EXISTS boss_member (
    group_id TEXT NOT NULL,
    week TEXT NOT NULL,
    user_id TEXT NOT NULL,
    damage INTEGER NOT NULL CHECK(damage > 0),
    day TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    PRIMARY KEY (group_id, week, user_id)
);
CREATE TABLE IF NOT EXISTS voyage (
    group_id TEXT NOT NULL,
    day TEXT NOT NULL,
    user_id TEXT NOT NULL,
    draw_id INTEGER NOT NULL,
    variant TEXT NOT NULL,
    score INTEGER NOT NULL CHECK(score > 0),
    PRIMARY KEY (group_id, day, user_id),
    UNIQUE (group_id, day, draw_id)
);
CREATE TABLE IF NOT EXISTS technology (
    group_id TEXT NOT NULL,
    key TEXT NOT NULL,
    done_at INTEGER NOT NULL,
    PRIMARY KEY (group_id, key)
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

# 旧存档需要追加的字段：(表, 列, 定义)
NEW_COLUMNS = [
    ("megumi", "partner_xp", f"INTEGER NOT NULL DEFAULT 0 CHECK(partner_xp BETWEEN 0 AND {MAX_XP})"),
    ("megumi", "outfit", "INTEGER NOT NULL DEFAULT -1 CHECK(outfit BETWEEN -1 AND 2)"),
    ("megumi", "nature_free", "INTEGER NOT NULL DEFAULT 0"),
    ("megumi", "work_seconds", "INTEGER NOT NULL DEFAULT 0"),
    ("megumi", "work_since", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "fruit", "INTEGER NOT NULL DEFAULT 0 CHECK(fruit >= 0)"),
    ("player", "talent_fruit", "INTEGER NOT NULL DEFAULT 0 CHECK(talent_fruit >= 0)"),
    ("player", "manuals", "INTEGER NOT NULL DEFAULT 0 CHECK(manuals >= 0)"),
    ("player", "auto_star", "INTEGER NOT NULL DEFAULT 1"),
    ("player", "free_reroll", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "shards", "INTEGER NOT NULL DEFAULT 0 CHECK(shards >= 0)"),
    ("player", "shard_week", "TEXT NOT NULL DEFAULT ''"),
    ("player", "shard_dupes", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "shard_voyages", "INTEGER NOT NULL DEFAULT 0"),
    ("player", "defense_day", "TEXT NOT NULL DEFAULT ''"),
    ("player", "defense_paid", "INTEGER NOT NULL DEFAULT 0"),
    ("domain", "focus_key", "TEXT NOT NULL DEFAULT ''"),
    ("domain", "focus_progress", "REAL NOT NULL DEFAULT 0"),
    ("megumi", "training", "INTEGER NOT NULL DEFAULT 0 CHECK(training BETWEEN 0 AND 3)"),
    ("player", "flowers", "INTEGER NOT NULL DEFAULT 0 CHECK(flowers >= 0)"),
    ("player", "notes", "INTEGER NOT NULL DEFAULT 0 CHECK(notes >= 0)"),
    ("player", "farm_day", "TEXT NOT NULL DEFAULT ''"),
    ("player", "market_week", "TEXT NOT NULL DEFAULT ''"),
    ("player", "market_bought", "TEXT NOT NULL DEFAULT ''"),
    ("player", "weekly_claim", "TEXT NOT NULL DEFAULT ''"),
    ("player", "tech_vote", "TEXT NOT NULL DEFAULT ''"),
    ("player", "experience", "INTEGER NOT NULL DEFAULT 0"),
    ("megumi", "bond", "INTEGER NOT NULL DEFAULT 0"),
    ("megumi", "interact_day", "TEXT NOT NULL DEFAULT ''"),
    ("megumi", "present_day", "TEXT NOT NULL DEFAULT ''"),
    ("domain", "lab_target", "INTEGER NOT NULL DEFAULT 0"),
    ("domain", "lab_progress", "REAL NOT NULL DEFAULT 0"),
    ("domain", "tech_key", "TEXT NOT NULL DEFAULT ''"),
    ("domain", "tech_progress", "REAL NOT NULL DEFAULT 0"),
    ("player", "research_date", "TEXT NOT NULL DEFAULT ''"),
    ("megumi", "research_points", "REAL NOT NULL DEFAULT 0"),
    ("megumi", "locked", "INTEGER NOT NULL DEFAULT 0"),
    ("megumi", "favorite", "INTEGER NOT NULL DEFAULT 0"),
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


def _migrate_partners(conn, tz):
    """和 partner_xp 列同一事务。留存原卡 JSON、星级和所有旧候选，不按星级倒推天赋。"""
    now = datetime.now(tz or timezone(timedelta(hours=8)))
    conn.execute("INSERT OR IGNORE INTO player(group_id,user_id) SELECT group_id,user_id FROM megumi")
    # 等级补偿不超过 Lv.8。旧在岗工时照旧产出，伙伴经验只从本次升级开始算。
    conn.execute(
        "UPDATE megumi SET partner_xp=CASE rarity_rank WHEN 1 THEN ? WHEN 2 THEN ? WHEN 3 THEN ? ELSE ? END,"
        " work_since=CASE WHEN status IN ('research','build') THEN ? ELSE 0 END",
        (threshold(4), threshold(6), threshold(8), threshold(2), int(now.timestamp())),
    )
    missing = [(i,) for i, raw in conn.execute("SELECT id,data_json FROM megumi")
               if not json.loads(raw).get("personality")]
    conn.executemany("UPDATE megumi SET nature_free=1 WHERE id=?", missing)
    conn.execute(
        "INSERT INTO crystal_ledger(group_id,user_id,created_at,day,delta,before_balance,after_balance,reason,operation_id)"
        " SELECT group_id,user_id,?,?,20,crystals,crystals+20,'v3.0 旧玩家礼包','growth-v300' FROM player",
        (now.isoformat(timespec="seconds"), now.date().isoformat()),
    )
    conn.execute("UPDATE player SET crystals=crystals+20, talent_fruit=talent_fruit+2,"
                 " manuals=manuals+1, notes=notes+2")


def initialize_schema(conn: sqlite3.Connection, tz=None) -> None:
    """仅在旧库增加列时推算历史记录，正常重启不能用现有持有情况改写历史。"""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    rename = ""
    if "huihui" in tables and "megumi" not in tables:
        rename = "DROP INDEX IF EXISTS idx_huihui_owner; ALTER TABLE huihui RENAME TO megumi;"
    with conn:
        # executescript 会先提交已有事务，因此把 BEGIN 放进脚本。
        conn.executescript("BEGIN IMMEDIATE;\n" + rename + SCHEMA)
        existing = {
            table: {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            for table in {table for table, _, _ in NEW_COLUMNS}
        }
        for table, col, decl in NEW_COLUMNS:
            if col not in existing[table]:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

        if "free_reroll" not in existing["player"]:
            # 旧版未记录被消耗的资质，每个旧玩家在本群补一次免费重铸。
            conn.execute("UPDATE player SET free_reroll=1")
        if "drawer_id" not in existing["megumi"]:
            conn.execute("UPDATE megumi SET drawer_id=user_id")
        if "draw_date" not in existing["megumi"]:
            tz = tz or timezone(timedelta(hours=8))
            for row in conn.execute("SELECT id, created_at FROM megumi").fetchall():
                day = datetime.fromtimestamp(row[1], tz).date().isoformat()
                conn.execute("UPDATE megumi SET draw_date=? WHERE id=?", (day, row[0]))
        if "best_rank" not in existing["dex"]:
            conn.execute(
                "INSERT OR IGNORE INTO dex (group_id, user_id, variant)"
                " SELECT group_id, user_id, variant FROM megumi"
            )
            conn.execute(
                "UPDATE dex SET best_rank=COALESCE((SELECT MAX(m.rarity_rank) FROM megumi m"
                " WHERE m.group_id=dex.group_id AND m.variant=dex.variant"
                " AND (m.user_id=dex.user_id OR m.drawer_id=dex.user_id)), 0)"
            )
        if "total_draws" not in existing["player"]:
            conn.execute(
                "UPDATE player SET total_draws=(SELECT COUNT(*) FROM megumi h"
                " WHERE h.group_id=player.group_id AND h.drawer_id=player.user_id)"
            )
        if "experience" not in existing["player"]:
            conn.execute("UPDATE player SET experience=total_draws+3*dispatch_done")
        _rename_legacy_content(conn)
        if "partner_xp" not in existing["megumi"]:
            _migrate_partners(conn, tz)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_megumi_day ON megumi (group_id, draw_date)")
