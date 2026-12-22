"""持有列表的组合查询。先按条件筛选并排序，最后分页。"""

import re
from collections.abc import Callable

from .commands import count
from .gacha import STAT_NAMES, TIERS, DrawResult
from .legacy import variant_name

PAGE_SIZE = 15
FLAGS = {"锁定": ("locked", True), "解锁": ("locked", False),
         "收藏": ("favorite", True), "取消收藏": ("favorite", False)}


def _matches(row: dict, word: str, now: int) -> bool:
    result = row["result"]
    if word.upper() in TIERS:
        return result.tier == word.upper()
    if word in ("初始", "二阶", "三阶"):
        return result.phase == ("初始", "二阶", "三阶").index(word)
    if word == "满级":
        return result.maxed
    if match := re.fullmatch(r"(?i:lv)\.?([1-9][0-9]{0,2})", word):
        return result.lv == int(match[1])
    if word in (result.personality, result.form):
        return True
    if word in ("锁定", "收藏"):
        return row[FLAGS[word][0]]
    if word == "空闲":
        return row["status"] == "idle"
    if word in ("研发", "研发中", "研究中"):
        return row["status"] == "research"
    if word in ("建造", "建造中"):
        return row["status"] == "build"
    if word in ("派遣", "派遣中", "冒险中", "已归来", "待收获"):
        if row["status"] != "dispatch":
            return False
        ready = row["dispatch_end"] <= now
        return word == "派遣" or ready == (word in ("已归来", "待收获"))
    return word in result.variant


def marks(row: dict, score: str = "") -> str:
    return " · ".join(filter(None, (score, "收藏" if row["favorite"] else "", "锁定" if row["locked"] else "")))


def select(rows: list[dict], query: str, now: int, power: Callable[[DrawResult], int],
           status: Callable[[dict, int], str]) -> dict:
    """默认收藏优先。同分时保留原有稀有度、伙伴等级、编号顺序。"""
    page, sort, filters, terms = None, "", [], []
    if len(query) > 80:
        raise ValueError("筛选条件太长，试试「我的惠惠 SSR 空闲 战力」。")
    for word in query.split():
        if word.lstrip("+-").isdecimal():
            if page is not None or not word.isdecimal() or not (page := count(word)):
                raise ValueError("请只填一个正整数页码，例如「我的惠惠 2」。")
            continue
        word = "等级" if word == "强化" else variant_name(word)
        terms.append(word)
        if word in (*STAT_NAMES, "战力", "稀有度", "等级", "编号", "羁绊"):
            if sort:
                raise ValueError("每次请选择一种排序方式。")
            sort = word
        else:
            filters.append(word)

    def score(row):
        result = row["result"]
        if sort == "战力":
            return power(result)
        if sort == "等级":
            return result.xp
        if sort == "稀有度":
            return result.tier_rank
        if sort == "羁绊":
            return row["bond"]
        if sort == "编号":
            return row["id"]
        return result.stats.get(sort, 0) if sort else 0

    matches = [r for r in rows if all(_matches(r, w, now) for w in filters)]
    if rows and not matches:
        raise ValueError("没有符合条件的惠惠。发送「我的惠惠」查看全部。")
    matches.sort(key=lambda r: (score(r), r["favorite"]), reverse=True)
    page = page or 1
    pages = max(1, (len(matches) + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > pages:
        raise ValueError(f"只有 {pages} 页，请输入 1~{pages} 的页码。")
    start = (page - 1) * PAGE_SIZE
    items = []
    for row in matches[start:start + PAGE_SIZE]:
        result = row["result"]
        label = f"{sort} {score(row)}" if sort in ("战力", "羁绊") else ""
        items.append({"id": row["id"], "variant": result.variant, "tier": result.tier,
                      "level": result.label, "marks": marks(row, label), "status": status(row, now),
                      "stats": {k: result.stats.get(k, 0) for k in STAT_NAMES}})
    hint = "惠惠详情 #编号"
    if page < pages:
        hint = " ".join(["下一页", "我的惠惠", *terms, str(page + 1)])
    summary = "筛选结果" if filters else "共"
    return {"stat_names": STAT_NAMES, "sort_stat": sort if sort in STAT_NAMES else "",
            "items": items, "page_info": f"{summary} {len(matches)} 只 · {page}/{pages} 页",
            "hint": hint, "heading": "我的惠惠" + (" · " + " ".join(terms) if terms else "")}
