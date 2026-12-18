"""台词随情境和羁绊切换。按日期轮换，不消耗抽卡或派遣随机数。"""

from dataclasses import replace

UNLOCKS = ((0, "idle"), (0, "chat"), (20, "friend"), (60, "close"), (100, "bond"))


class Dialogue:
    def __init__(self, templates):
        self.t = templates

    def encounters(self, card):
        v = self.t.find(card.variant)
        return v.lines if v and v.lines else [card.line]

    def encounter(self, card, first):
        lines = self.encounters(card)
        return lines[0 if first else min(1, len(lines) - 1)]

    def lines(self, card, bond):
        voice = self.t.voices.get(card.variant, {})
        return [voice[key] for n, key in UNLOCKS if bond >= n and voice.get(key)] or self.encounters(card)

    def display(self, row, today):
        card = row["result"]
        lines = self.lines(card, row["bond"])
        return replace(card, line=lines[(today.toordinal() + row["id"]) % len(lines)])

    def interact(self, row, value, present, today):
        card = row["result"]
        voice = self.t.voices.get(card.variant, {})
        index = today.toordinal() + row["id"] + 1
        if present:
            tag = "gift" if index % 2 else "gift_alt"
            if voice.get(tag):
                return voice[tag]
        lines = self.lines(card, value)
        if any(row["bond"] < n <= value for n, _ in UNLOCKS):
            return lines[-1]
        return lines[index % len(lines)]

    def archive(self, row):
        card = row["result"]
        voice = self.t.voices.get(card.variant, {})
        bond = row["bond"]
        sections = [(title, [line]) for title, line in zip(("初见", "重逢"), self.encounters(card))]
        for title, (threshold, key) in zip(("闲聊一", "闲聊二", "熟悉", "亲密", "羁绊"), UNLOCKS):
            if voice.get(key):
                line = voice[key] if bond >= threshold else f"羁绊达到 {threshold} 后解锁"
                sections.append((title, [line]))
        gifts = [voice[k] for k in ("gift", "gift_alt") if voice.get(k)]
        if gifts:
            sections.append(("收礼", gifts if row["present_day"] or bond >= 100 else ["送礼一次或羁绊满后解锁"]))
        if voice.get("battle"):
            sections.append(("出战", [voice["battle"]]))
        return {
            "kicker": f"伙伴台词 · #{row['id']}", "name": card.variant, "top": card.tier,
            "caption": f"羁绊    {bond} / 100", "pct": bond, "news": [], "sections": sections,
            "foot": f"惠惠互动 #{row['id']}    惠惠详情 #{row['id']}",
        }
