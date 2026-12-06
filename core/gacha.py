"""抽卡核心逻辑。不依赖 AstrBot，可单独测试。"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

RARITIES = ["A", "S", "SS", "SSS"]
RARITY_RANK = {r: i for i, r in enumerate(RARITIES)}
STAT_NAMES = ["力量", "智力", "体力", "速度", "魅力"]
STAT_MAX = 10
# 评级越高，五维随机下限越高
STAT_RANGE = {"A": (1, 7), "S": (2, 8), "SS": (3, 9), "SSS": (5, 10)}
# 爆裂值档位：(上限, 名称)
BURST_TIERS = [(20, "微弱"), (40, "普通"), (60, "充盈"), (80, "澎湃"), (100, "⭐爆裂")]
TOP_BURST_TIER = BURST_TIERS[-1][1]
DEFAULT_WEIGHTS = {"A": 60.0, "S": 28.0, "SS": 10.0, "SSS": 2.0}


def burst_tier(value: int) -> str:
    for upper, name in BURST_TIERS:
        if value <= upper:
            return name
    return TOP_BURST_TIER


def _parse_md(text: str) -> tuple[int, int]:
    m, d = text.split("-")
    return int(m), int(d)


def short_name(name: str) -> str:
    return name.removesuffix("惠惠") or name


@dataclass
class Variant:
    name: str
    bonus: dict[str, int] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    festival: str | None = None  # 节日名称，常驻为 None
    hidden: bool = False
    region: str = ""  # 故乡区域名


@dataclass
class Region:
    """惠惠大陆上的一个区域，用作派遣目的地。坐标对应 resources/map.png（786×743）。"""
    key: str
    name: str
    focus: str  # 派遣时看重的属性
    base: float  # 基础成功率
    mult: float  # 结晶奖励倍率
    unlock: int  # 累计派遣成功多少次后解锁
    x: int = 0
    y: int = 0
    aliases: list[str] = field(default_factory=list)
    success: list[str] = field(default_factory=list)
    fail: list[str] = field(default_factory=list)

    @staticmethod
    def _norm(text: str) -> str:
        """去掉「惠惠大陆」「惠惠」前缀后比较，所以「魔法区」「惠惠大陆魔法区」都能匹配。"""
        return text.strip().removeprefix("惠惠大陆").removeprefix("惠惠")

    def matches(self, text: str) -> bool:
        t = self._norm(text)
        return bool(t) and (text.strip() == self.key or t in {self._norm(x) for x in (self.name, *self.aliases)})


@dataclass
class Festival:
    key: str
    name: str
    start: tuple[int, int]
    end: tuple[int, int]
    variants: list[Variant]

    def active(self, today: date) -> bool:
        md = (today.month, today.day)
        if self.start <= self.end:
            return self.start <= md <= self.end
        # 跨年区间，例如 12-28 ~ 01-03
        return md >= self.start or md <= self.end


# 惠惠档案：字段与解锁所需评级
LORE_FIELDS = [("出身", "A"), ("生活轨迹", "S"), ("某些记录", "SS"), ("超级惠惠派对", "SSS")]


@dataclass
class Templates:
    variants: list[Variant]
    festivals: list[Festival]
    personalities: list[str]
    hidden: list[Variant] = field(default_factory=list)
    dispatch_events: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    regions: list[Region] = field(default_factory=list)
    lore: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> Templates:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        variants = [Variant(**v) for v in data["variants"]]
        festivals = []
        for f in data.get("festivals", []):
            festivals.append(
                Festival(
                    key=f["key"],
                    name=f["name"],
                    start=_parse_md(f["start"]),
                    end=_parse_md(f["end"]),
                    variants=[Variant(**v, festival=f["name"]) for v in f["variants"]],
                )
            )
        hidden = [Variant(**v, hidden=True) for v in data.get("hidden", [])]
        if not variants:
            raise ValueError("templates.json 里至少要有一个常驻变体")
        lore_path = Path(path).with_name("lore.json")
        lore = {}
        if lore_path.exists():
            raw = json.loads(lore_path.read_text(encoding="utf-8"))
            lore = {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}
        return cls(
            variants,
            festivals,
            data.get("personalities") or ["平庸"],
            hidden,
            data.get("dispatch_events") or {},
            [Region(**r) for r in data.get("regions", [])],
            lore,
        )

    def lore_view(self, variant_name: str, best_rank: int | None) -> list[dict]:
        """按评级给出档案：只列出写了内容的字段，没达到评级的标成未解锁。best_rank 为 None 表示还没遇到过。"""
        entry = self.lore.get(variant_name) or {}
        out = []
        for field_name, need in LORE_FIELDS:
            text = (entry.get(field_name) or "").strip()
            if not text:
                continue
            unlocked = best_rank is not None and best_rank >= RARITY_RANK[need]
            out.append({"field": field_name, "need": need, "unlocked": unlocked, "text": text if unlocked else ""})
        return out

    def new_lore(self, variant_name: str, old_rank: int | None, new_rank: int) -> list[str]:
        """从 old_rank 升到 new_rank 时新解锁了哪些档案字段。"""
        entry = self.lore.get(variant_name) or {}
        start = -1 if old_rank is None else old_rank
        return [f for f, need in LORE_FIELDS
                if (entry.get(f) or "").strip() and start < RARITY_RANK[need] <= new_rank]

    def active_festival_variants(self, today: date) -> list[Variant]:
        return [v for f in self.festivals if f.active(today) for v in f.variants]

    def all_festival_variants(self) -> list[Variant]:
        return [v for f in self.festivals for v in f.variants]

    def find(self, name: str) -> Variant | None:
        """按名字查变体，"龙女" 和 "龙女惠惠" 都能找到。"""
        name = name.strip()
        for v in self.variants + self.all_festival_variants() + self.hidden:
            if name in (v.name, short_name(v.name)):
                return v
        return None

    def region(self, text: str) -> Region | None:
        for r in self.regions:
            if r.matches(text):
                return r
        return None

    def region_of(self, variant_name: str) -> Region | None:
        v = self.find(variant_name)
        return self.region(v.region) if v and v.region else None

    def unlocked_regions(self, successes: int) -> list[Region]:
        return [r for r in self.regions if r.unlock <= successes]

    def active_festival(self, today: date) -> Festival | None:
        for f in self.festivals:
            if f.active(today):
                return f
        return None

    def wishable(self, today: date) -> list[Variant]:
        """可以许愿的变体：常驻 + 当前开放的节日限定（隐藏款不能许愿）。"""
        return self.variants + self.active_festival_variants(today)


@dataclass
class DrawResult:
    variant: str
    rarity: str
    stats: dict[str, int]
    line: str
    festival: str | None = None
    personality: str | None = None  # S 级及以上
    affection: int | None = None  # SS 级及以上，好感度 %
    courage: int | None = None  # SS 级及以上，胆量 %
    burst: int | None = None  # SSS 级，爆裂值
    pity_triggered: bool = False
    hidden: bool = False
    wished: bool = False

    @property
    def burst_tier(self) -> str | None:
        return None if self.burst is None else burst_tier(self.burst)

    @property
    def rank(self) -> int:
        return RARITY_RANK[self.rarity]

    @property
    def stat_total(self) -> int:
        return sum(self.stats.values())

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> DrawResult:
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


def normalize_weights(weights: dict[str, float] | None) -> dict[str, float]:
    """去掉负数；全为 0 时回退到默认概率。"""
    w = {r: max(0.0, float((weights or {}).get(r, 0) or 0)) for r in RARITIES}
    if sum(w.values()) <= 0:
        return dict(DEFAULT_WEIGHTS)
    return w


class GachaEngine:
    def __init__(
        self,
        templates: Templates,
        weights: dict[str, float] | None = None,
        pity_threshold: int = 50,
        festival_rate: float = 0.2,
        enable_festival: bool = True,
        hidden_rate: float = 0.003,
        rng: random.Random | None = None,
    ) -> None:
        self.t = templates
        self.weights = normalize_weights(weights)
        self.pity_threshold = max(0, int(pity_threshold))
        self.festival_rate = min(1.0, max(0.0, float(festival_rate)))
        self.enable_festival = enable_festival
        self.hidden_rate = min(1.0, max(0.0, float(hidden_rate)))
        self.rng = rng or random.Random()

    def roll_rarity(self, pity_count: int) -> tuple[str, bool]:
        """pity_count：本次之前已连续多少抽没出 SSS。保底 N 表示 N 抽内必出 SSS。"""
        if self.pity_threshold and pity_count + 1 >= self.pity_threshold:
            return "SSS", True
        rarity = self.rng.choices(RARITIES, weights=[self.weights[r] for r in RARITIES])[0]
        return rarity, False

    def pick_variant(self, today: date) -> Variant:
        if self.enable_festival:
            fest = self.t.active_festival_variants(today)
            if fest and self.rng.random() < self.festival_rate:
                return self.rng.choice(fest)
        return self.rng.choice(self.t.variants)

    def roll_stats(self, rarity: str, variant: Variant) -> dict[str, int]:
        lo, hi = STAT_RANGE[rarity]
        # 加成可以是负数（例如剑士智力 -1），结果限制在 1~10
        return {
            name: max(1, min(STAT_MAX, self.rng.randint(lo, hi) + int(variant.bonus.get(name, 0))))
            for name in STAT_NAMES
        }

    def build(self, variant: Variant, rarity: str, pity_triggered: bool = False) -> DrawResult:
        rank = RARITY_RANK[rarity]
        result = DrawResult(
            variant=variant.name,
            rarity=rarity,
            stats=self.roll_stats(rarity, variant),
            line=self.rng.choice(variant.lines) if variant.lines else "",
            festival=variant.festival,
            pity_triggered=pity_triggered,
            hidden=variant.hidden,
        )
        if rank >= RARITY_RANK["S"]:
            result.personality = self.rng.choice(self.t.personalities)
        if rank >= RARITY_RANK["SS"]:
            result.affection = self.rng.randint(10, 100)
            result.courage = self.rng.randint(10, 100)
        if rank >= RARITY_RANK["SSS"]:
            result.burst = self.rng.randint(1, 100)
        return result

    def draw(
        self, pity_count: int = 0, today: date | None = None, wish: Variant | None = None,
        force_festival: bool = False, min_rarity: str | None = None,
    ) -> DrawResult:
        """force_festival：限定保底触发，本抽必出当前活动的限定；min_rarity：十连保底的最低评级。"""
        today = today or date.today()
        # 隐藏款：极低概率，出现即 SSS（会重置保底）
        if self.t.hidden and self.hidden_rate > 0 and self.rng.random() < self.hidden_rate:
            return self.build(self.rng.choice(self.t.hidden), "SSS")
        rarity, triggered = self.roll_rarity(pity_count)
        if min_rarity and RARITY_RANK[rarity] < RARITY_RANK[min_rarity]:
            rarity = min_rarity
        fest = self.t.active_festival_variants(today) if force_festival and self.enable_festival else []
        variant = wish or (self.rng.choice(fest) if fest else None) or self.pick_variant(today)
        result = self.build(variant, rarity, triggered)
        result.wished = wish is not None
        return result

    def reroll(self, old: DrawResult) -> DrawResult:
        """重铸：保留变体和评级，重新随机属性、性格等。"""
        variant = self.t.find(old.variant) or Variant(name=old.variant)
        new = self.build(variant, old.rarity)
        new.festival, new.hidden = old.festival, old.hidden
        return new

    @staticmethod
    def next_pity(pity_count: int, result: DrawResult) -> int:
        return 0 if result.rarity == "SSS" else pity_count + 1
