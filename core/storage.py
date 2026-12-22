"""SQLite 存储。所有数据按 (group_id, user_id) 分开，群与群之间互不影响。

方法都是同步的，插件里通过 asyncio.to_thread 调用，避免阻塞事件循环。
旧版本（1.0）的数据库会在启动时自动补齐新字段。

3.0 起用 partner_xp 计算伙伴等级，rarity / rarity_rank 只保留旧存档的强化信息。
tier / tier_rank 是变体固定的稀有度（R~UR），每次启动按 templates.json 同步。
每一抽（包括重复抽到获得邀请函的）都记在 draw_log 里，日报和统计按它算。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .gacha import LEVEL_RANK, TIER_RANK, DrawResult
from .partners import MAX_XP, level
from .schema import initialize_schema

LEDGER_PAGE_SIZE = 10
MESSAGE_TTL = 7 * 86400

PLAYER_DEFAULTS = {
    "fruit": 0, "talent_fruit": 0, "manuals": 0,
    "auto_star": 1, "free_reroll": 0, "shards": 0, "shard_week": "", "shard_dupes": 0,
    "shard_voyages": 0, "defense_day": "", "defense_paid": 0,
    "flowers": 0, "notes": 0, "farm_day": "", "market_week": "", "market_bought": "",
    "weekly_claim": "", "tech_vote": "",
    "name": "", "pity": 0, "today_count": 0, "last_date": "", "crystals": 0,
    "bonus_draws": 0, "wish": "", "title": "", "no_ss_streak": 0, "total_draws": 0,
    "duel_wins": 0, "duel_count": 0, "duel_date": "", "exchange_count": 0,
    "exchange_date": "", "dispatch_done": 0, "gift_count": 0, "gift_date": "",
    "dispatch_success": 0, "fest_pity": 0, "fest_key": "",
    "task_date": "", "task_draw": 0, "task_dispatch": 0, "task_duel": 0, "task_done": "",
    "experience": 0, "research_date": "", "cobuild_date": "",
    "tavern_date": "", "tavern_slots": "", "tavern_free": 0, "tavern_paid": 0,
}
PLAYER_FIELDS = set(PLAYER_DEFAULTS)
MEGUMI_FIELDS = {"user_id", "data_json", "status", "dispatch_end", "variant", "rarity", "rarity_rank",
                 "partner_xp", "outfit", "nature_free", "work_seconds", "work_since",
                 "gifted_at", "dispatch_region", "dispatch_event", "tier", "tier_rank",
                 "bond", "interact_day", "present_day", "training",
                 "build_since", "build_points", "research_points", "locked", "favorite"}


def backup_before_growth(conn: sqlite3.Connection, path: Path) -> None:
    """单独保留升级前快照，旧版本可能还没有 locked 等字段。校验失败时不升级。"""
    if any(r[1] == "partner_xp" for r in conn.execute("PRAGMA table_info(megumi)")):
        return
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name IN"
                        " ('megumi','huihui','player')").fetchone():
        return
    folder = path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{path.stem}-before-v3-{uuid4().hex[:8]}.db"
    with TemporaryDirectory(dir=folder) as temp:
        draft = Path(temp) / target.name
        with closing(sqlite3.connect(draft)) as snapshot:
            conn.backup(snapshot)
            if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("v3.0 升级前备份校验失败")
        draft.replace(target)


def _card_json(card):
    # 在岗时经验会频繁结算；不重写旧 JSON，也不让更新特质时的旧副本覆盖经验。
    data = card.to_dict()
    data.pop("xp")
    data.pop("outfit")
    return json.dumps(data, ensure_ascii=False)


class Storage:
    def __init__(self, db_path: str | Path, tz=None) -> None:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tz = tz
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            backup_before_growth(self._conn, Path(db_path))
            initialize_schema(self._conn, tz)
        except BaseException:
            self._conn.close()
            raise

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """同一线程的写入共享最外层事务。业务异常必须向外抛出，由最外层回滚。"""
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                yield

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- 玩家 ----------

    def has_player(self, gid: str, uid: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM player WHERE group_id=? AND user_id=?", (gid, uid)
            ).fetchone() is not None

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
        with self.transaction():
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
        """兼容独立调用。游戏内的变动由 Economy 传入结算时间、原因和操作号。"""
        self.post_crystals(gid, uid, n, "余额调整", datetime.now(self._tz), uuid4().hex)

    def claim_message(self, key: tuple[str, str, str, str], timestamp: int) -> bool:
        """只有和业务写入放在同一个外层事务中，消息才算处理成功。"""
        with self.transaction():
            self._conn.execute("DELETE FROM handled_message WHERE created_at<=?", (timestamp - MESSAGE_TTL,))
            result = self._conn.execute(
                "INSERT OR IGNORE INTO handled_message (origin,bot,sender,message_id,created_at) VALUES (?,?,?,?,?)",
                (*key, timestamp),
            )
            return result.rowcount == 1

    def post_crystals(self, gid: str, uid: str, delta: int, reason: str, at: datetime,
                      operation_id: str, actor: str = "") -> None:
        if not delta:
            return
        day = at.date().isoformat()
        with self.transaction():
            before = self.get_player(gid, uid, day)["crystals"]
            after = before + delta
            if after < 0:
                raise ValueError("结晶不足")
            self.update_player(gid, uid, crystals=after)
            self._conn.execute(
                "INSERT INTO crystal_ledger (group_id,user_id,created_at,day,delta,before_balance,"
                "after_balance,reason,operation_id,actor) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (gid, uid, at.isoformat(timespec="seconds"), day, delta, before, after, reason, operation_id, actor),
            )

    def ledger_page(self, gid: str, uid: str, day: str, page: int) -> dict:
        with self._lock:
            income, spent = self._conn.execute(
                "SELECT COALESCE(SUM(MAX(delta,0)),0), COALESCE(SUM(MAX(-delta,0)),0)"
                " FROM crystal_ledger WHERE group_id=? AND user_id=? AND day=?", (gid, uid, day)
            ).fetchone()
            rows = self._conn.execute(
                "SELECT * FROM crystal_ledger WHERE group_id=? AND user_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
                (gid, uid, LEDGER_PAGE_SIZE + 1, (page - 1) * LEDGER_PAGE_SIZE),
            ).fetchall()
            return {"balance": self.get_player(gid, uid, day)["crystals"], "income": income, "spent": spent,
                    "entries": [dict(row) for row in rows[:LEDGER_PAGE_SIZE]], "more": len(rows) > LEDGER_PAGE_SIZE}

    def add_bonus_draws(self, gid: str, uid: str, n: int) -> None:
        with self.transaction():
            self._conn.execute(
                "INSERT OR IGNORE INTO player (group_id, user_id) VALUES (?, ?)", (gid, uid)
            )
            self._conn.execute(
                "UPDATE player SET bonus_draws=bonus_draws+? WHERE group_id=? AND user_id=?",
                (n, gid, uid),
            )

    def reset_today(self, gid: str, uid: str) -> bool:
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE player SET today_count=0 WHERE group_id=? AND user_id=?", (gid, uid)
            )
            return cur.rowcount > 0

    # ---------- 惠惠 ----------

    def insert_megumi(self, gid: str, uid: str, result: DrawResult, today: str) -> int:
        with self.transaction():
            cur = self._conn.execute(
                "INSERT INTO megumi (group_id, user_id, drawer_id, variant, rarity, rarity_rank, tier, tier_rank,"
                " data_json, created_at, draw_date, partner_xp, outfit) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (gid, uid, uid, result.variant, result.level, LEVEL_RANK[result.level],
                 result.tier, TIER_RANK.get(result.tier, 0),
                 _card_json(result), int(time.time()), today, result.xp, result.outfit),
            )
            return int(cur.lastrowid)

    @staticmethod
    def _row(r) -> dict:
        result = DrawResult.from_dict(json.loads(r["data_json"]))
        result.xp, result.outfit = r["partner_xp"], r["outfit"]
        result.personality = result.personality or "认真"
        if r["tier"]:  # 稀有度以列为准（启动时按 templates.json 同步过）
            result.tier = r["tier"]
        return {
            "id": r["id"], "user_id": r["user_id"], "status": r["status"],
            "dispatch_end": r["dispatch_end"], "gifted_at": r["gifted_at"],
            "dispatch_region": r["dispatch_region"], "dispatch_event": r["dispatch_event"],
            "nature_free": bool(r["nature_free"]), "work_since": r["work_since"], "work_seconds": r["work_seconds"],
            "training": r["training"], "bond": r["bond"], "interact_day": r["interact_day"], "present_day": r["present_day"],
            "research_points": r["research_points"],
            "build_since": r["build_since"], "build_points": r["build_points"],
            "locked": bool(r["locked"]), "favorite": bool(r["favorite"]), "result": result,
        }

    def get_megumi(self, gid: str, draw_id: int) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM megumi WHERE id=? AND group_id=?", (draw_id, gid)
            ).fetchone()
        return self._row(r) if r else None

    def update_megumi(self, draw_id: int, result: DrawResult | None = None, **fields) -> None:
        if result is not None:
            fields["data_json"] = _card_json(result)
            fields["rarity"], fields["rarity_rank"] = result.level, LEVEL_RANK[result.level]
        bad = set(fields) - MEGUMI_FIELDS
        if bad:
            raise ValueError(f"unknown megumi fields: {bad}")
        with self.transaction():
            sets = ", ".join(f"{k}=?" for k in fields)
            self._conn.execute(f"UPDATE megumi SET {sets} WHERE id=?", (*fields.values(), draw_id))

    def starlight(self, gid, uid):
        with self._lock:
            return dict(self._conn.execute(
                "SELECT variant, amount FROM starlight WHERE group_id=? AND user_id=? AND amount>0 ORDER BY variant",
                (gid, uid),
            ))

    def set_starlight(self, gid, uid, variant, amount):
        with self.transaction():
            self._conn.execute("INSERT OR REPLACE INTO starlight VALUES (?,?,?,?)", (gid, uid, variant, amount))

    def add_candidate(self, draw_id, kind, rank, value):
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
        with self.transaction():
            self._conn.execute(
                "INSERT OR IGNORE INTO aptitude(draw_id, kind, rank, payload) VALUES (?,?,?,?)",
                (draw_id, kind, rank, raw),
            )

    def candidates(self, draw_id):
        with self._lock:
            rows = self._conn.execute(
                "SELECT id,kind,rank,payload FROM aptitude WHERE draw_id=? ORDER BY id", (draw_id,)
            )
            return [dict(id=i, kind=k, rank=r, value=json.loads(v)) for i, k, r, v in rows]

    def pending(self, gid, uid):
        with self._lock:
            return self._conn.execute(
                "SELECT m.id, m.variant, count(*) FROM aptitude a JOIN megumi m ON m.id=a.draw_id"
                " WHERE m.group_id=? AND m.user_id=? GROUP BY m.id ORDER BY m.id", (gid, uid)
            ).fetchall()

    def remove_candidate(self, draw_id, candidate_id):
        with self.transaction():
            self._conn.execute("DELETE FROM aptitude WHERE draw_id=? AND id=?", (draw_id, candidate_id))

    def delete_megumi(self, draw_id: int) -> None:
        with self.transaction():
            self._conn.execute("DELETE FROM megumi WHERE id=?", (draw_id,))

    def list_user(self, gid: str, uid: str, limit: int = 10, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM megumi WHERE group_id=? AND user_id=?"
        args: list = [gid, uid]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY tier_rank DESC, partner_xp DESC, id DESC"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]

    def owned_variant(self, gid: str, uid: str, variant: str) -> list[dict]:
        """同款伙伴按经验降序排列，同经验时先展示最早获得的编号。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM megumi WHERE group_id=? AND user_id=? AND variant=? ORDER BY partner_xp DESC, id",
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
        """这一天抽到 SSR 及以上的次数（包括重复抽到获得邀请函的）。"""
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM draw_log WHERE group_id=? AND user_id=? AND day=? AND tier IN ('SSR', 'UR')",
                (gid, uid, day),
            ).fetchone()[0]

    def log_draw(self, gid: str, uid: str, day: str, result: DrawResult, outcome: str) -> None:
        with self.transaction():
            self._conn.execute(
                "INSERT INTO draw_log (group_id, user_id, day, variant, tier, outcome, level) VALUES (?,?,?,?,?,?,?)",
                (gid, uid, day, result.variant, result.tier, outcome, result.label),
            )

    def sync_tiers(self, tiers: dict[str, str]) -> int:
        """按 templates.json 更新每只惠惠的稀有度；第一次升级到 2.0 时用旧数据补出抽卡记录。返回改了几只。"""
        changed = 0
        with self.transaction():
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
        with self.transaction():
            return self._conn.execute("DELETE FROM draw_log WHERE day < ?", (before_day,)).rowcount

    # ---------- 图鉴 ----------

    def add_dex(self, gid: str, uid: str, variant: str, rank: int = 0) -> bool:
        """记入图鉴并更新解锁过的最高档案章节，返回是否是第一次获得。"""
        with self.transaction():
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
        """解锁过的最高档案章节；没遇到过返回 None。"""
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
        with self.transaction():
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
        with self.transaction():
            self._conn.execute(
                "INSERT OR IGNORE INTO duel_log (group_id, attacker, defender, day) VALUES (?,?,?,?)",
                (gid, attacker, defender, day),
            )
            # 只保留最近的记录，避免无限增长
            self._conn.execute("DELETE FROM duel_log WHERE group_id=? AND day<>?", (gid, day))

    # ---------- 排行与日报 ----------

    def ranking(self, gid: str, limit: int = 10, exclude: list[str] | tuple = ()) -> list[dict]:
        """本群排行：持有的 SSR 以上种类数优先，其次图鉴种类数，再次满级伙伴的数量。
        exclude 里的变体（惠惠领域人人都送的建筑惠惠）不计入。"""
        ex = list(exclude) or [""]
        marks = ",".join("?" * len(ex))
        with self._lock:
            rows = self._conn.execute(
                "SELECT h.user_id, COALESCE(p.name, '') AS name, COALESCE(p.title, '') AS title,"
                " COUNT(DISTINCT CASE WHEN h.tier_rank>=2 THEN h.variant END) AS ssr,"
                " (SELECT COUNT(*) FROM dex d WHERE d.group_id=h.group_id AND d.user_id=h.user_id"
                f"  AND d.variant NOT IN ({marks})) AS kinds,"
                " SUM(h.partner_xp=?) AS maxed, COUNT(*) AS total"
                " FROM megumi h LEFT JOIN player p ON p.group_id=h.group_id AND p.user_id=h.user_id"
                f" WHERE h.group_id=? AND h.variant NOT IN ({marks}) GROUP BY h.user_id"
                " ORDER BY ssr DESC, kinds DESC, maxed DESC, total DESC LIMIT ?",
                (*ex, MAX_XP, gid, *ex, limit),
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
        with self.transaction():
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def quick_check(self) -> bool:
        with self._lock:
            self._conn.execute("SELECT id,locked,favorite FROM megumi LIMIT 0")
            self._conn.execute("SELECT crystals,experience,research_date FROM player LIMIT 0")
            self._conn.execute("SELECT bond,interact_day,present_day,research_points FROM megumi LIMIT 0")
            self._conn.execute("SELECT operation_id,delta FROM crystal_ledger LIMIT 0")
            self._conn.execute("SELECT message_id FROM handled_message LIMIT 0")
            self._conn.execute("SELECT lab_target,lab_progress,tech_key,tech_progress FROM domain LIMIT 0")
            self._conn.execute("SELECT key,done_at FROM technology LIMIT 0")
            self._conn.execute("SELECT focus_key,focus_progress FROM domain LIMIT 0")
            self._conn.execute("SELECT training FROM megumi LIMIT 0")
            self._conn.execute("SELECT flowers,notes,farm_day,market_week,market_bought,weekly_claim,tech_vote FROM player LIMIT 0")
            self._conn.execute("SELECT day,draw_id,user_id,variant,score FROM voyage LIMIT 0")
            self._conn.execute("SELECT week,kind,hp,max_hp FROM world_boss LIMIT 0")
            self._conn.execute("SELECT week,day,attempts,damage FROM boss_member LIMIT 0")
            return [r[0] for r in self._conn.execute("PRAGMA quick_check")] == ["ok"]

    def backup_to(self, path: str | Path) -> None:
        """用 SQLite 的在线备份，写入过程中也能得到一致的快照。"""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if self._conn.in_transaction:
                raise RuntimeError("请在事务结束后备份")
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
                "SELECT COUNT(*) FROM megumi WHERE group_id=? AND partner_xp=?", (gid, MAX_XP)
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
        with self.transaction():
            self._conn.execute(
                "INSERT OR IGNORE INTO domain (group_id, progress, last_settle, started_at) VALUES (?, 0, ?, ?)",
                (gid, now_ts, now_ts),
            )

    def domain_set(self, gid: str, progress: float, last_settle: int) -> None:
        with self.transaction():
            self._conn.execute("UPDATE domain SET progress=?, last_settle=? WHERE group_id=?",
                               (progress, last_settle, gid))

    # ---------- 每周讨伐 ----------

    def active_levels(self, gid: str, start: str, today: str) -> list[int]:
        """按最近七天的主动操作去重。被动获得奖励不计入活跃。"""
        with self._lock:
            rows = self._conn.execute("""
                WITH active AS (
                    SELECT user_id FROM player WHERE group_id=:gid AND
                        (last_date BETWEEN :start AND :today OR task_date BETWEEN :start AND :today
                         OR cobuild_date BETWEEN :start AND :today OR research_date BETWEEN :start AND :today
                         OR duel_date BETWEEN :start AND :today OR tavern_date BETWEEN :start AND :today
                         OR farm_day BETWEEN :start AND :today)
                    UNION SELECT user_id FROM voyage WHERE group_id=:gid AND day BETWEEN :start AND :today
                    UNION SELECT user_id FROM boss_member WHERE group_id=:gid AND day BETWEEN :start AND :today
                    UNION SELECT user_id FROM megumi WHERE group_id=:gid AND
                        (present_day BETWEEN :start AND :today OR interact_day BETWEEN :start AND :today)
                )
                SELECT COALESCE(MAX(m.partner_xp), 0) FROM active a
                  LEFT JOIN megumi m ON m.group_id=:gid AND m.user_id=a.user_id
                 GROUP BY a.user_id
                """, {"gid": gid, "start": start, "today": today})
            return [level(row[0]) for row in rows]

    def boss_get(self, gid, week):
        with self._lock:
            row = self._conn.execute("SELECT * FROM world_boss WHERE group_id=? AND week=?", (gid, week)).fetchone()
            return dict(row) if row else None

    def boss_start(self, gid, week, kind, hp):
        with self.transaction():
            self._conn.execute("INSERT INTO world_boss (group_id,week,kind,max_hp,hp) VALUES (?,?,?,?,?)",
                               (gid, week, kind, hp, hp))

    def boss_members(self, gid, week):
        with self._lock:
            rows = self._conn.execute("""
                SELECT m.*, p.name FROM boss_member m LEFT JOIN player p
                  ON m.group_id=p.group_id AND m.user_id=p.user_id
                WHERE m.group_id=? AND m.week=? ORDER BY m.damage DESC, m.user_id""", (gid, week))
            return {r["user_id"]: dict(r) for r in rows}

    def boss_hit(self, gid, week, uid, hp, damage, day, attempts):
        with self.transaction():
            self._conn.execute("UPDATE world_boss SET hp=? WHERE group_id=? AND week=?", (hp, gid, week))
            self._conn.execute("""
                INSERT INTO boss_member (group_id,week,user_id,damage,day,attempts) VALUES (?,?,?,?,?,?)
                ON CONFLICT(group_id,week,user_id) DO UPDATE SET
                  damage=excluded.damage, day=excluded.day, attempts=excluded.attempts""",
                (gid, week, uid, damage, day, attempts))

    # ---------- 领域扩建与经营 ----------

    def set_focus(self, gid, key, points):
        with self.transaction():
            self._conn.execute("UPDATE domain SET focus_key=?, focus_progress=? WHERE group_id=?",
                               (key, points, gid))

    def tech_votes(self, gid):
        with self._lock:
            return dict(self._conn.execute(
                "SELECT tech_vote, COUNT(*) FROM player WHERE group_id=? AND tech_vote<>''"
                " GROUP BY tech_vote ORDER BY COUNT(*) DESC, tech_vote", (gid,)))

    def clear_votes(self, gid):
        with self.transaction():
            self._conn.execute("UPDATE player SET tech_vote='' WHERE group_id=? AND tech_vote<>''", (gid,))

    def weekly_work(self, gid, uid, start, end):
        with self._lock:
            row = self._conn.execute("""
                SELECT COALESCE(SUM(points),0), COALESCE(SUM(CASE WHEN user_id=? THEN points END),0)
                FROM domain_log WHERE group_id=? AND day BETWEEN ? AND ?""", (uid, gid, start, end)).fetchone()
            return row[0], row[1]

    def voyage_team(self, gid, day):
        with self._lock:
            rows = self._conn.execute("""
                SELECT v.*, p.name FROM voyage v LEFT JOIN player p
                ON v.group_id=p.group_id AND v.user_id=p.user_id
                WHERE v.group_id=? AND v.day=? ORDER BY v.score DESC, v.draw_id""", (gid, day))
            return {r["user_id"]: dict(r) for r in rows}

    def voyage_add(self, gid, day, uid, row, score):
        with self.transaction():
            self._conn.execute("INSERT INTO voyage(group_id,day,user_id,draw_id,variant,score) VALUES (?,?,?,?,?,?)",
                               (gid, day, uid, row["id"], row["result"].variant, score))

    def milestones(self, gid):
        with self._lock:
            counts = self._conn.execute("""
                SELECT COUNT(*), COALESCE(SUM(total_draws),0), COALESCE(SUM(dispatch_success),0)
                FROM player WHERE group_id=?""", (gid,)).fetchone()
            clears = self._conn.execute("SELECT COUNT(*) FROM world_boss WHERE group_id=? AND hp=0",
                                        (gid,)).fetchone()[0]
            best = self._conn.execute("""
                SELECT day, SUM(score) AS score, COUNT(*) AS people FROM voyage
                WHERE group_id=? GROUP BY day ORDER BY score DESC, day LIMIT 1""", (gid,)).fetchone()
            medals = self._conn.execute("SELECT COUNT(*) FROM achievement WHERE group_id=?", (gid,)).fetchone()[0]
            return dict(players=counts[0], draws=counts[1], success=counts[2], clears=clears,
                        medals=medals, best=dict(best) if best else None)

    def set_lab_build(self, gid: str, target: int, points: float) -> None:
        with self.transaction():
            self._conn.execute("UPDATE domain SET lab_target=?, lab_progress=? WHERE group_id=?",
                               (target, points, gid))

    def set_research(self, gid: str, key: str, points: float) -> None:
        with self.transaction():
            self._conn.execute("UPDATE domain SET tech_key=?, tech_progress=? WHERE group_id=?",
                               (key, points, gid))

    def technologies(self, gid: str) -> set[str]:
        with self._lock:
            return {r[0] for r in self._conn.execute("SELECT key FROM technology WHERE group_id=?", (gid,))}

    def finish_research(self, gid: str, key: str, at: int, carry: float) -> int:
        with self.transaction():
            self._conn.execute("INSERT INTO technology (group_id,key,done_at) VALUES (?,?,?)", (gid, key, at))
            self.set_research(gid, "", carry)
            return self._conn.execute(
                "UPDATE megumi SET status='idle', research_points=0 WHERE group_id=? AND status='research'",
                (gid,),
            ).rowcount

    def researchers(self, gid: str) -> list[dict]:
        with self._lock:
            return [self._row(r) for r in self._conn.execute(
                "SELECT * FROM megumi WHERE group_id=? AND status='research' ORDER BY id", (gid,)
            )]

    def group_players(self, gid: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id FROM player WHERE group_id=? UNION SELECT user_id FROM megumi WHERE group_id=?",
                (gid, gid),
            )
            return [r[0] for r in rows]

    def domain_done(self, gid: str) -> dict[str, int]:
        """已建成的建筑：{key: 建成时间}。"""
        with self._lock:
            rows = self._conn.execute("SELECT key, done_at FROM domain_done WHERE group_id=?", (gid,)).fetchall()
        return {r["key"]: r["done_at"] for r in rows}

    def domain_mark_done(self, gid: str, key: str, now_ts: int) -> None:
        with self.transaction():
            self._conn.execute("INSERT OR IGNORE INTO domain_done (group_id, key, done_at) VALUES (?, ?, ?)",
                               (gid, key, now_ts))

    def domain_add(self, gid: str, day: str, uid: str, points: float) -> None:
        with self.transaction():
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
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE megumi SET status='idle', build_since=0, build_points=0 WHERE group_id=? AND status='build'",
                (gid,),
            )
            return cur.rowcount

    # ---------- 群信息 ----------

    def touch_group(self, gid: str, umo: str, version: str = "") -> None:
        """记下群的会话；新群直接记成已看过当前版本的公告（刚开始玩的群不用收「更新啦」）。"""
        with self.transaction():
            self._conn.execute(
                "INSERT INTO group_info (group_id, umo, notice_version) VALUES (?, ?, ?)"
                " ON CONFLICT(group_id) DO UPDATE SET umo=excluded.umo",
                (gid, umo, version),
            )

    def set_notice_version(self, gid: str, version: str) -> None:
        with self.transaction():
            self._conn.execute("UPDATE group_info SET notice_version=? WHERE group_id=?", (version, gid))

    def groups(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM group_info").fetchall()]

    def set_report_date(self, gid: str, day: str) -> None:
        with self.transaction():
            self._conn.execute("UPDATE group_info SET last_report_date=? WHERE group_id=?", (day, gid))
