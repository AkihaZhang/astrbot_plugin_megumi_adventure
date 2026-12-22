"""抽卡核心逻辑。不依赖 AstrBot，可单独测试。"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path

from . import partners
from .legacy import variant_name
from .partners import STAT_NAMES

# 稀有度：每个变体固定。常驻 R/SR/SSR，隐藏款 UR
TIERS = ["R", "SR", "SSR", "UR"]
TIER_RANK = {t: i for i, t in enumerate(TIERS)}
ROLL_TIERS = ["R", "SR", "SSR"]  # 抽卡时按权重抽的稀有度（UR 只来自隐藏款）
# 仅用于解码旧卡、档案和迁移前的候选，不能用来计算伙伴等级。
LEVELS = ["A", "S", "SS", "SSS"]
LEVEL_RANK = {r: i for i, r in enumerate(LEVELS)}
STAT_MAX = 10
# 区域沿用旧版地图的逻辑坐标，渲染时按底图尺寸换算。
MAP_W, MAP_H = 786, 743
# 潜能值档位：(上限, 名称)
BURST_TIERS = [(20, "微弱"), (40, "普通"), (60, "充盈"), (80, "澎湃"), (100, "⭐极致")]
TOP_BURST_TIER = BURST_TIERS[-1][1]
DEFAULT_WEIGHTS = {"R": 83.5, "SR": 15.0, "SSR": 1.5}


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
    bonus: dict[str, int] = field(default_factory=dict)  # 兼容旧模板，新天赋不再叠加职业偏移
    lines: list[str] = field(default_factory=list)
    festival: str | None = None  # 节日名称，常驻为 None
    hidden: bool = False
    region: str = ""  # 故乡区域名
    tier: str = "R"  # 稀有度
    fixed: dict[str, int] = field(default_factory=dict)  # 固定不变的属性，例如建筑惠惠力量固定 10
    builder: bool = False  # 当建筑工时有建造加成
    reward: bool = False  # 惠惠领域送的：不进卡池，不能许愿、赠送、分解
    tavern: bool = False  # 惠惠酒馆专属：只能在酒馆招募，不进卡池，不能许愿

    def __post_init__(self) -> None:
        if self.hidden:
            self.tier = "UR"
        elif self.tier not in TIER_RANK:
            self.tier = "R"


@dataclass
class Region:
    """惠惠大陆上的一个区域，用作派遣目的地。区域坐标基于 786×743 逻辑画布。"""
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
class Build:
    """惠惠领域建造队列里的一项（resources/domain.json）：新建一座建筑，或者把它升一级。
    同一座建筑的各级共用 family；main 是主基地等级，level 是其他建筑的等级（只有一级的建筑都为 0）。
    effects 是建成后的加成，同一座建筑取已建成里最高的数值，不同建筑之间累加。"""
    key: str
    name: str
    cost: int
    effects: dict[str, float | str] = field(default_factory=dict)
    main: int = 0
    level: int = 0
    family: str = ""
    requires: int = 0  # 需要的主基地等级（建造顺序已经保证，这里只用于说明和检查）
    desc: str = ""  # 加成说明的前缀，例如「开放惠惠酒馆」

    @property
    def fam(self) -> str:
        return self.family or ("main" if self.main else self.key)

    @property
    def title(self) -> str:
        if self.main:
            return f"主基地 LV.{self.main} {self.name}"
        return f"{self.name} LV.{self.level}" if self.level else self.name

    @classmethod
    def from_dict(cls, raw: dict) -> "Build":
        raw = dict(raw)
        if "effect" in raw:  # 2.1.x 的格式：effect + value
            raw.setdefault("effects", {raw.pop("effect"): raw.pop("value", 0)})
        return cls(**raw)


@dataclass
class Festival:
    key: str
    name: str
    start: tuple[int, int]
    end: tuple[int, int]
    variants: list[Variant]

    def period_key(self, today: date) -> str:
        """活动以开始年份为准，跨年时沿用同一次保底。"""
        year = today.year - int((today.month, today.day) < self.start)
        return f"{self.key}-{year}"

    def active(self, today: date) -> bool:
        md = (today.month, today.day)
        if self.start <= self.end:
            return self.start <= md <= self.end
        # 跨年区间，例如 12-28 ~ 01-03
        return md >= self.start or md <= self.end


# 惠惠档案：保留旧档案序号，显示时映射到等级门槛
# 适用职位是可选字段，没写的变体不显示
LORE_FIELDS = [("出身", "A"), ("生活轨迹", "S"), ("适用职位", "S"), ("某些记录", "SS"), ("超级惠惠派对", "SSS")]


@dataclass
class Templates:
    variants: list[Variant]
    festivals: list[Festival]
    personalities: list[str]
    hidden: list[Variant] = field(default_factory=list)
    dispatch_events: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    regions: list[Region] = field(default_factory=list)
    lore: dict[str, dict[str, str]] = field(default_factory=dict)
    rewards: list[Variant] = field(default_factory=list)  # 惠惠领域送的变体
    builds: list[Build] = field(default_factory=list)  # 惠惠领域的建造顺序
    tavern: list[Variant] = field(default_factory=list)  # 惠惠酒馆专属变体
    voices: dict[str, dict[str, str]] = field(default_factory=dict)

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
        rewards = [Variant(**v, reward=True) for v in data.get("rewards", [])]
        tavern = [Variant(**v, tavern=True) for v in data.get("tavern", [])]
        if not variants:
            raise ValueError("templates.json 里至少要有一个常驻变体")
        lore_path = Path(path).with_name("lore.json")
        lore = {}
        if lore_path.exists():
            raw = json.loads(lore_path.read_text(encoding="utf-8"))
            lore = {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}
        voice_path = Path(path).with_name("voices.json")
        voices = json.loads(voice_path.read_text(encoding="utf-8")) if voice_path.exists() else {}
        domain_path = Path(path).with_name("domain.json")
        builds = []
        if domain_path.exists():
            raw = json.loads(domain_path.read_text(encoding="utf-8"))
            builds = [Build.from_dict(b) for b in raw.get("builds", [])]
        return cls(
            variants,
            festivals,
            data.get("personalities") or ["平庸"],
            hidden,
            data.get("dispatch_events") or {},
            [Region(**r) for r in data.get("regions", [])],
            lore,
            rewards,
            builds,
            tavern,
            voices,
        )

    def lore_view(self, variant_name: str, best_rank: int | None) -> list[dict]:
        """按已解锁的章节给出档案：只列出写了内容的字段，没达到等级的标成未解锁。best_rank 为 None 表示还没遇到过。"""
        entry = self.lore.get(variant_name) or {}
        v = self.find(variant_name)
        if v is not None and v.reward and best_rank is not None:
            best_rank = len(LEVELS) - 1  # 保留领域赠送伙伴的档案全解锁待遇
        out = []
        for field_name, need in LORE_FIELDS:
            text = (entry.get(field_name) or "").strip()
            if not text:
                continue
            unlocked = best_rank is not None and best_rank >= LEVEL_RANK[need]
            out.append({"field": field_name, "need": f"Lv.{partners.ARCHIVE[LEVEL_RANK[need]]}", "unlocked": unlocked, "text": text if unlocked else ""})
        return out

    def new_lore(self, variant_name: str, old_rank: int | None, new_rank: int) -> list[str]:
        """从 old_rank 升到 new_rank 时新解锁了哪些档案字段。"""
        entry = self.lore.get(variant_name) or {}
        start = -1 if old_rank is None else old_rank
        return [f for f, need in LORE_FIELDS
                if (entry.get(f) or "").strip() and start < LEVEL_RANK[need] <= new_rank]

    def active_festival_variants(self, today: date) -> list[Variant]:
        return [v for f in self.festivals if f.active(today) for v in f.variants]

    def all_festival_variants(self) -> list[Variant]:
        return [v for f in self.festivals for v in f.variants]

    def tier_of(self, variant_name: str) -> str:
        v = self.find(variant_name)
        return v.tier if v else "R"

    def find(self, name: str) -> Variant | None:
        """按名字查变体，"龙女" 和 "龙女惠惠" 都能找到。"""
        name = variant_name(name.strip())
        for v in self.all_variants():
            if name in (v.name, short_name(v.name)):
                return v
        return None

    def all_variants(self) -> list[Variant]:
        """常驻 + 节日限定 + 隐藏款 + 领域赠送 + 酒馆专属。"""
        return self.variants + self.all_festival_variants() + self.hidden + self.rewards + self.tavern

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
    """level 只保留旧存档标记。实际等级使用 lv，经验和换装偏好由独立数据列提供。"""
    variant: str
    level: str
    stats: dict[str, int]
    line: str
    tier: str = "R"
    festival: str | None = None
    personality: str | None = None  # 招募即有
    affection: int | None = None  # 20 级解锁，好感度 %
    courage: int | None = None  # 20 级解锁，胆量 %
    burst: int | None = None  # 50 级解锁，潜能值
    pity_triggered: bool = False
    hidden: bool = False
    wished: bool = False
    xp: int = 0
    outfit: int = -1

    @property
    def lv(self) -> int:
        return partners.level(self.xp)

    @property
    def label(self) -> str:
        return f"Lv.{self.lv}"

    @property
    def phase(self) -> int:
        return sum(self.lv >= lv for lv in partners.EVOLVE)

    @property
    def archive_rank(self) -> int:
        return max(self.rank, sum(self.lv >= lv for lv in partners.ARCHIVE[1:]))

    @property
    def form(self) -> str:
        return partners.PROFILES.get(self.variant, partners.FALLBACK)[self.phase]

    @property
    def portrait(self) -> str:
        look = self.outfit if 0 <= self.outfit <= self.phase else self.phase
        return f"{self.variant}-{look}" if look else self.variant

    @property
    def species(self) -> dict[str, int]:
        return partners.species(self.variant, self.phase)

    @property
    def combat(self) -> dict[str, int]:
        return partners.abilities(self)

    @property
    def burst_tier(self) -> str | None:
        return None if self.burst is None else burst_tier(self.burst)

    @property
    def rank(self) -> int:
        """旧版星级 0~3，升级时不变。"""
        return LEVEL_RANK[self.level]

    @property
    def tier_rank(self) -> int:
        return TIER_RANK.get(self.tier, 0)

    @property
    def maxed(self) -> bool:
        return self.lv == partners.CAP

    @property
    def stat_total(self) -> int:
        return sum(self.stats.values())

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> DrawResult:
        data = dict(data)
        if "level" not in data and "rarity" in data:  # 兼容 2.0 以前的评级和 2.x 的强化等级
            data["level"] = data.pop("rarity")
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


def normalize_weights(weights: dict[str, float] | None) -> dict[str, float]:
    """去掉负数；全为 0 时回退到默认概率。"""
    w = {t: max(0.0, float((weights or {}).get(t, 0) or 0)) for t in ROLL_TIERS}
    if sum(w.values()) <= 0:
        return dict(DEFAULT_WEIGHTS)
    return w


class GachaEngine:
    def __init__(
        self,
        templates: Templates,
        weights: dict[str, float] | None = None,
        pity_threshold: int = 80,
        festival_rate: float = 0.5,
        enable_festival: bool = True,
        hidden_rate: float = 0.002,
        rng: random.Random | None = None,
    ) -> None:
        self.t = templates
        self.weights = normalize_weights(weights)
        self.pity_threshold = max(0, int(pity_threshold))
        self.festival_rate = min(1.0, max(0.0, float(festival_rate)))
        self.enable_festival = enable_festival
        self.hidden_rate = min(1.0, max(0.0, float(hidden_rate)))
        self.rng = rng or random.Random()

    def pity_due(self, pity_count: int) -> bool:
        return self.pity_threshold > 0 and pity_count + 1 >= self.pity_threshold

    def roll_tier(self, pity_count: int) -> tuple[str, bool]:
        """pity_count：本次之前已连续多少抽没出 SSR。保底 N 表示 N 抽内必出 SSR。"""
        if self.pity_due(pity_count):
            return "SSR", True
        tier = self.rng.choices(ROLL_TIERS, weights=[self.weights[t] for t in ROLL_TIERS])[0]
        return tier, False

    def _pool(self, tier: str) -> list[Variant]:
        """这一档的常驻变体；这一档没有变体时往下找，再不行用全部常驻。"""
        for t in TIERS[TIER_RANK[tier]::-1]:
            pool = [v for v in self.t.variants if v.tier == t]
            if pool:
                return pool
        return self.t.variants

    def pick_variant(self, tier: str, today: date) -> Variant:
        """在抽到的稀有度里选变体。活动期内，这一档有限定时按 festival_rate 的概率出限定（UP）。"""
        if self.enable_festival:
            fest = [v for v in self.t.active_festival_variants(today) if v.tier == tier]
            if fest and self.rng.random() < self.festival_rate:
                return self.rng.choice(fest)
        return self.rng.choice(self._pool(tier))

    def pick_festival(self, today: date, min_tier: str | None = None) -> Variant | None:
        """限定保底：按稀有度权重选一只当前活动的限定。"""
        fest = self.t.active_festival_variants(today) if self.enable_festival else []
        if min_tier:
            fest = [v for v in fest if TIER_RANK[v.tier] >= TIER_RANK[min_tier]]
        if not fest:
            return None
        w = [self.weights.get(v.tier, 1.0) or 1.0 for v in fest]
        return self.rng.choices(fest, weights=w)[0]

    def roll_stats(self, variant: Variant) -> dict[str, int]:
        return {key: (int(variant.fixed[key]) if key in variant.fixed else self.rng.randint(1, STAT_MAX))
                for key in STAT_NAMES}

    def unlock_traits(self, r: DrawResult) -> list[str]:
        """补齐进化特质，已获得的特质不会因等级迁移或养成而重置。"""
        new = []
        if r.personality is None:
            r.personality = self.rng.choice(self.t.personalities or ["认真"])
        if r.archive_rank >= 2:
            if r.affection is None:
                r.affection = self.rng.randint(10, 100)
                new.append(f"好感度 {r.affection}%")
            if r.courage is None:
                r.courage = self.rng.randint(10, 100)
                new.append(f"胆量 {r.courage}%")
        if r.archive_rank >= 3 and r.burst is None:
            r.burst = self.rng.randint(1, 100)
            new.append(f"潜能值 {r.burst}（{r.burst_tier}）")
        return new

    def build(self, variant: Variant, level: str = "A", pity_triggered: bool = False) -> DrawResult:
        result = DrawResult(
            variant=variant.name,
            level=level,
            tier=variant.tier,
            stats=self.roll_stats(variant),
            line=self.rng.choice(variant.lines) if variant.lines else "",
            festival=variant.festival,
            pity_triggered=pity_triggered,
            hidden=variant.hidden,
        )
        self.unlock_traits(result)
        return result

    def encounter(
        self, pity_count: int = 0, today: date | None = None, wish: Variant | None = None,
        force_festival: bool = False, min_tier: str | None = None,
    ) -> tuple[Variant, bool, bool]:
        """只决定变体、保底与许愿。没有新伙伴时不生成天赋。
        优先兑现许愿，再判隐藏款。限定保底兼顾 SSR 和十连最低档，无法兼顾时保留限定计数。"""
        today = today or date.today()
        if wish is not None:
            return wish, False, True
        # 隐藏款：极低概率，稀有度 UR
        if self.t.hidden and self.hidden_rate > 0 and self.rng.random() < self.hidden_rate:
            return self.rng.choice(self.t.hidden), False, False
        if force_festival:
            due = self.pity_due(pity_count)
            if fest := self.pick_festival(today, "SSR" if due else min_tier):
                return fest, due, False
        tier, triggered = self.roll_tier(pity_count)
        if min_tier and TIER_RANK[tier] < TIER_RANK[min_tier]:
            tier = min_tier
        return self.pick_variant(tier, today), triggered, False

    def draw(self, pity_count=0, today=None, wish=None, force_festival=False, min_tier=None) -> DrawResult:
        variant, triggered, wished = self.encounter(pity_count, today, wish, force_festival, min_tier)
        result = self.build(variant, pity_triggered=triggered)
        result.wished = wished
        return result

    def reroll(self, old: DrawResult) -> DrawResult:
        """生成五维候选，已解锁的性格、好感、胆量和潜能保持原值。"""
        variant = self.t.find(old.variant) or Variant(name=old.variant, tier=old.tier)
        return replace(old, stats=self.roll_stats(variant))

    @staticmethod
    def next_pity(pity_count: int, result: DrawResult) -> int:
        return 0 if result.tier_rank >= TIER_RANK["SSR"] else pity_count + 1
