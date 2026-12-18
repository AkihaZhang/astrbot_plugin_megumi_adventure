"""两种出图引擎共用的五维坐标。各轴从 0 开始，满值 10。"""

import math

from .gacha import STAT_MAX, STAT_NAMES

AXES = tuple((math.sin(i * math.tau / 5), -math.cos(i * math.tau / 5)) for i in range(5))


def geometry(stats: dict) -> dict:
    def point(axis, radius):
        return [round(axis[0] * radius), round(axis[1] * radius)]

    values = [min(STAT_MAX, max(0, stats.get(name, 0))) for name in STAT_NAMES]
    return {
        "rings": [[point(axis, r) for axis in AXES] for r in (33, 66, 99, 132)],
        "vertices": [point(axis, 132 * val / STAT_MAX) for axis, val in zip(AXES, values)],
        "labels": [point(axis, 184 if i else 169) for i, axis in enumerate(AXES)],
    }
