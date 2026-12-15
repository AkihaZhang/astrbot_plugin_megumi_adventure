"""更新公告：插件版本变了，就在各群发一条公告，内容取自 CHANGELOG.md。

只取每个版本的一级条目（「- 」开头），子条目太细不发；
「WebUI」「配置」「管理员」等开头的条目是给管理员看的，也不发。
"""

from __future__ import annotations

import re
from pathlib import Path

DEFAULT_TEMPLATE = "📢 惠惠大陆大冒险更新到 v{version} 啦！\n{changes}\n发送「惠惠帮助」查看全部指令。"
NO_CHANGES = "这次是后台的小调整，玩法没有变化。"
ADMIN_PREFIXES = ("WebUI", "配置", "README", "管理员", "惠惠管理")
MAX_LINES = 8  # 一次跨了好几个版本时，最多列几条


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version or ""))


def read_version(metadata: Path) -> str:
    """从 metadata.yaml 里读版本号。"""
    try:
        for line in metadata.read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip("\"'").removeprefix("v")
    except OSError:
        pass
    return ""


def parse_changelog(text: str) -> dict[str, list[str]]:
    """{版本号: [给玩家看的条目]}，版本号不带 v。"""
    notes: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        head = re.match(r"^##\s+v?(\d+(?:\.\d+)*)\s*$", line)
        if head:
            current = head.group(1)
            notes[current] = []
        elif current and line.startswith("- "):
            item = line[2:].strip().replace("`", "")
            if item and not item.startswith(ADMIN_PREFIXES):
                notes[current].append(item)
    return notes


def load_changelog(path: Path) -> dict[str, list[str]]:
    try:
        return parse_changelog(path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def notes_since(changelog: dict[str, list[str]], last: str, current: str) -> list[str]:
    """这个群上次收到公告以后的所有条目，新版本在前。

    last 为空（不知道这个群上次看到的是哪个版本）时只取当前版本。
    """
    if not last:
        return list(changelog.get(current, []))
    lo, hi = version_key(last), version_key(current)
    items = []
    for ver in sorted(changelog, key=version_key, reverse=True):
        if lo < version_key(ver) <= hi:
            items += changelog[ver]
    return items


def compose(template: str, version: str, items: list[str]) -> str:
    """把模板里的 {version} 和 {changes} 换掉；其他花括号原样保留。"""
    template = (template or "").strip() or DEFAULT_TEMPLATE
    if not items:
        changes = NO_CHANGES
    else:
        shown = items[:MAX_LINES]
        changes = "\n".join(f"· {item}" for item in shown)
        if len(items) > MAX_LINES:
            changes += f"\n……还有 {len(items) - MAX_LINES} 项"
    return template.replace("{version}", version).replace("{changes}", changes).strip()
