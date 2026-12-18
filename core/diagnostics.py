"""只读的管理查询。模拟不使用玩家的抽卡引擎，计时只保存有限个耗时数值。"""

from collections import Counter, deque
from contextlib import contextmanager
from math import ceil
from pathlib import Path
from random import Random
from time import perf_counter

from .gacha import TIERS

MAX_TRIALS = 100_000


def simulate(settings, templates, day, count: int, *, seed=None) -> str:
    if not 1 <= count <= MAX_TRIALS:
        raise ValueError("模拟次数超出范围")
    engine = settings.engine(templates, Random(seed))
    limit = settings.integer("festival_pity", 15)
    festival = templates.active_festival(day) if engine.enable_festival else None
    counts = Counter()
    pity = fest_pity = guarantees = featured = 0
    for _ in range(count):
        result = engine.draw(pity, day, force_festival=bool(festival and 0 < limit <= fest_pity + 1))
        counts[result.tier] += 1
        pity = engine.next_pity(pity, result)
        guarantees += int(result.pity_triggered)
        if festival:
            hit = result.festival == festival.name
            featured += int(hit)
            fest_pity = 0 if hit else fest_pity + 1
    lines = [f"模拟连续单抽 {count} 次 · {day:%Y-%m-%d}",
             "从零保底开始，不含许愿、十连和赠抽。"]
    lines.extend(f"{tier} {counts[tier]} 次（{counts[tier] / count:.3%}）" for tier in reversed(TIERS))
    lines.append(f"SSR 保底触发 {guarantees} 次")
    if festival:
        lines.append(f"{festival.name}限定 {featured} 次")
    lines.append("仅为本轮样本，不消耗次数，不计入存档。")
    return "\n".join(lines)


class Timings:
    """在主事件循环里计时，样本不包含消息、群号和用户信息。"""

    def __init__(self):
        self.samples = {key: deque(maxlen=200) for key in ("业务", "出图")}

    @contextmanager
    def measure(self, stage):
        start = perf_counter()
        try:
            yield
        finally:
            self.samples[stage].append((perf_counter() - start) * 1000)

    def report(self, db_path: Path) -> str:
        size = 0
        for path in (db_path, Path(str(db_path) + "-wal")):
            try:
                size += path.stat().st_size
            except FileNotFoundError:  # WAL 文件可能在查询期间被 SQLite 清理
                pass
        lines = [f"插件性能 · 数据库 {size / 1024:.1f} KiB（含 WAL）"]
        for name, values in self.samples.items():
            if not values:
                lines.append(f"{name} 暂无样本")
                continue
            seq = sorted(values)
            n = len(seq)
            lines.append(f"{name} {n} 次 · 平均 {sum(seq)/n:.1f} ms · P95 {seq[ceil(n*0.95)-1]:.1f} ms")
        lines.append("自加载起每项最近 200 次。业务含排队，出图含回退，均不含消息发送。")
        return "\n".join(lines)
