"""统一 WebUI 配置转换和检查。每次从当前配置读取，避免热更新后继续使用旧值。"""

import math
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .gacha import GachaEngine


class Settings:
    def __init__(self, get):
        self.get = get

    def integer(self, key: str, default: int) -> int:
        try:
            return int(self.get(key, default))
        except (TypeError, ValueError, OverflowError):
            return default

    def number(self, key: str, default: float) -> float:
        try:
            n = float(self.get(key, default))
            return n if math.isfinite(n) else default
        except (TypeError, ValueError, OverflowError):
            return default

    def group(self, group: str, key: str, default):
        d = self.get(group, None)
        v = d.get(key) if isinstance(d, dict) else None
        if v is None or v == "":
            return default
        try:
            value = type(default)(v)
            return default if isinstance(value, float) and not math.isfinite(value) else value
        except (TypeError, ValueError, OverflowError):
            return default

    def engine(self, templates, rng) -> GachaEngine:
        return GachaEngine(
            templates,
            weights={"R": self.number("rate_r", 83.5), "SR": self.number("rate_sr", 15),
                     "SSR": self.number("rate_ssr", 1.5)},
            pity_threshold=self.integer("pity_threshold", 80),
            festival_rate=self.number("festival_rate", 50) / 100,
            enable_festival=bool(self.get("enable_festival", True)),
            hidden_rate=self.number("hidden_rate", 0.2) / 100,
            rng=rng,
        )


def config_issues(cfg) -> list[str]:
    bad = []
    weights = {"rate_r": 83.5, "rate_sr": 15, "rate_ssr": 1.5}
    percentages = ("hidden_rate", "festival_rate", "pole_hidden_rate", "dispatch_find_rate")
    settings = {**weights, "duel_defense_daily": 3, "dispatch_max": 2, "dispatch_hours": 4, "harvest_day_mult": 2,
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
