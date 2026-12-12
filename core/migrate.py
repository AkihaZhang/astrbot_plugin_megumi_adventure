"""配置默认值迁移。

服务器上保存过的插件配置会保留旧值，所以改默认值时新版不会自动生效。
这里记录每次默认值的变更：升级时只把「仍等于旧默认值」的项换成新默认值，
管理员自己改过的不动；每条迁移只执行一次（记在数据库的 meta 表里）。
"""

from __future__ import annotations

from collections.abc import MutableMapping

from .storage import Storage

# (迁移 id, {配置项: (旧默认值, 新默认值)})，只增不改
CONFIG_MIGRATIONS = [
    ("1.5.0-defaults", {"daily_limit": (5, 10), "festival_rate": (20, 35),
                        "hidden_rate": (0.3, 0.5), "pole_hidden_rate": (3, 5)}),
    # 2.0：festival_rate 从「多少抽进入限定池」改成「抽到的这一档里出限定的概率」
    ("2.0.0-defaults", {"festival_rate": (35, 50)}),
    # 2.0.1：出货率下调
    ("2.0.1-rates", {"rate_r": (60, 77), "rate_sr": (32, 20), "rate_ssr": (8, 3), "hidden_rate": (0.5, 0.2)}),
    # 2.0.2：出货率再下调，许愿 SSR 涨价
    ("2.0.2-rates", {"rate_r": (77, 83.5), "rate_sr": (20, 15), "rate_ssr": (3, 1.5), "pity_threshold": (50, 80),
                     "wish_cost_ssr": (60, 200), "wish_cost_offseason": (60, 200), "pole_hidden_rate": (5, 1)}),
]


def _same(cur, old) -> bool:
    try:
        return cur is not None and abs(float(cur) - float(old)) < 1e-9
    except (TypeError, ValueError):
        return False


def migrate_config(config: MutableMapping, storage: Storage, migrations=None) -> list[str]:
    """执行还没执行过的迁移，返回改动说明（空列表表示没改）。调用方负责保存配置。"""
    changed = []
    for mig_id, items in migrations or CONFIG_MIGRATIONS:
        key = f"config_migration:{mig_id}"
        if storage.get_meta(key):
            continue
        for name, (old, new) in items.items():
            if _same(config.get(name), old):
                config[name] = new
                changed.append(f"{name}: {old} → {new}")
        storage.set_meta(key, "done")
    return changed
