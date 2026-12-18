"""v2.6 以前的名称。仅用于识别旧指令和升级存档。"""

OLD_GODDESS = "爆裂女神惠惠"
GODDESS = "极光女神惠惠"
OLD_TITLES = {"爆裂觉醒": "千锤百炼", "爆裂之极": "天赋异禀"}


def variant_name(name):
    if name in (OLD_GODDESS, OLD_GODDESS.removesuffix("惠惠")):
        return GODDESS
    return name
