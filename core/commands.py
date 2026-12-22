"""指令参数。只接受完整的输入，解析失败时调用方不得选择默认目标或数量。"""

import re

# OneBot 在纯文本里插入的 @昵称(QQ号) 不是指令参数，接收者只读 At 消息段。
MENTION = re.compile(r"@[^@\n]*?\(\d+\)")
_CARD = r"#?\s*(\d{1,19})"
MAX_ID = 2**63 - 1
MAX_GRANT = 2**31 - 1
MAX_MULTI = 10
MAX_EXCHANGE = 20


def _number(match: re.Match | None, maximum: int = MAX_ID) -> int | None:
    if match:
        n = int(match[1])
        if 0 < n <= maximum:
            return n
    return None


def card_id(text: str) -> int | None:
    return _number(re.fullmatch(_CARD, text.strip()))


def count(text: str, *, default: int | None = None, maximum: int = MAX_ID) -> int | None:
    text = text.strip()
    if not text:
        return default
    return _number(re.fullmatch(r"(\d{1,19})\s*次?", text), maximum)


def decompose(text: str) -> tuple[int | None, bool]:
    match = re.fullmatch(_CARD + r"\s*(确认)?", text.strip())
    return _number(match), bool(match and match[2])


TOWN_PATTERN = r"^惠惠(扩建|自动建造|农场|学院|研习|神秘商店|购买|远征基地|远征|纪念馆|周常|维护)(\s+.*|#?\d+)?$"


def town(text: str) -> tuple[str, str] | None:
    match = re.fullmatch(TOWN_PATTERN, text.strip())
    if not match:
        return None
    action = "远征" if match[1] == "远征基地" else match[1]
    return action, (match[2] or "").strip()


def boss_team(text: str) -> list[int] | None:
    """空列表表示自动组队。解析错误不能退回自动出战。"""
    if not text.strip():
        return []
    parts = re.split(r"(?:\s*[,，]\s*|\s+)", text.strip())
    if len(parts) > 3:
        return None
    ids = [card_id(part) for part in parts]
    if None in ids or len(ids) != len(set(ids)):
        return None
    return ids


def dispatch(text: str) -> tuple[int | None, str]:
    match = re.fullmatch(_CARD + r"\s*([^\d\s#].*)?", text.strip())
    return _number(match), (match[2] or "") if match else ""

STAR_PATTERN = r"^惠惠(星辉|星迹|自动升星|升星|资质列表|资质|继承|保留|性格重塑|潜能开发)(.*)$"


def star(text: str):
    match = re.fullmatch(STAR_PATTERN, text.strip())
    if not match:
        return None
    action, args = match[1], match[2].strip()
    if action == "星辉":
        return None if args else (action, None, None)
    if action == "自动升星":
        return (action, None, args) if args in ("开启", "关闭") else None
    if action == "资质列表":
        page = _number(re.fullmatch(r"(\d{1,9})", args)) if args else 1
        return (action, None, page) if page else None
    parts = args.split()
    if not parts or len(parts) > 2 or not (i := card_id(parts[0])):
        return None
    if len(parts) == 1:
        return action, i, None
    if action == "升星" and parts[1] == "万能":
        return action, i, "万能"
    if action in ("继承", "保留", "资质", "星迹"):
        n = _number(re.fullmatch(r"(\d{1,19})", parts[1]))
        if n:
            return action, i, n
    return None


PARTNER_PATTERN = r"^惠惠(邀请函|邀请|转化|换取|碎片兑换|养成|喂养|特训|换装|性格(?!重塑))(.*)$"


def partner(text: str):
    """返回动作、伙伴编号或名称、选项、是否确认。禁止错误数量回退成一份。"""
    match = re.fullmatch(PARTNER_PATTERN, text.strip())
    if not match:
        return None
    action, args = match[1], match[2].split()
    if action == "邀请函":
        if not args or (len(args) == 1 and count(args[0], maximum=10**6)):
            return action, args[0] if args else "", "", False
        return None
    if not args:
        return None
    target = args[0]
    option = args[1] if len(args) > 1 else ""
    if action in ("邀请", "碎片兑换"):
        return (action, target, "", False) if len(args) == 1 else None
    if action in ("转化", "换取"):
        if len(args) > 2:
            return None
        if action == "转化" and option == "全部":
            return action, target, option, False
        limit = 999 if action == "换取" else 10**6
        return (action, target, option, False) if count(option, default=1, maximum=limit) else None
    i = card_id(target)
    if not i:
        return None
    if action == "性格":
        if len(args) <= 2 or (len(args) == 3 and args[-1] == "确认"):
            return action, i, option, len(args) == 3
        return None
    if action == "喂养" and len(args) <= 2 and count(option, default=1, maximum=999):
        return action, i, option, False
    if action == "养成" and len(args) == 1 or action in ("特训", "换装") and len(args) == 2:
        return action, i, option, False
    return None
