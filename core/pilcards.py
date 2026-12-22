"""用 Pillow 在本地画卡片，不依赖远端文转图服务。

数据沿用 cards.build() 准备好的模板数据，外观照着 cards.py 里的 HTML 卡片：
同样的配色、圆角、稀有度颜色。每张卡先「空跑」一遍量出高度，再真正画出来。
字体用插件自带的思源黑体常用字子集（resources/fonts，SIL OFL 1.1）。
"""

from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import cards, portraits
from .service import Reply

FONT_DIR = Path(__file__).resolve().parent.parent / "resources" / "fonts"
W = 1080                       # 输出宽度
R = W / 34                     # 1rem，对应 HTML 卡片里 html { font-size: 100vw/34 }
M = round(0.8 * R)             # 卡片外边距
BG = (20, 15, 25)
CARD_TOP, CARD_BOTTOM = (36, 26, 44), (22, 15, 27)
CARD_MID = (28, 20, 35)        # 半透明颜色混合时用的近似底色
TEXT = (243, 236, 244)
GOLD = (244, 198, 86)
DARK_TEXT = (26, 18, 32)
# 稀有度配色：R 蓝、SR 紫、SSR 金、UR 粉紫
ACCENT = {
    "R": ((90, 160, 240), (52, 102, 200)),
    "SR": ((184, 124, 242), (123, 63, 207)),
    "SSR": ((244, 198, 86), (228, 106, 58)),
    "UR": ((255, 120, 170), (130, 90, 255)),
}
GRADIENT_TIERS = ("SSR", "UR")


def rem(x: float) -> int:
    return round(x * R)


def mix(c, a: float, base=CARD_MID):
    """把半透明颜色 c（不透明度 a）叠在底色上，得到实色。"""
    return tuple(round(c[i] * a + base[i] * (1 - a)) for i in range(3))


@lru_cache(maxsize=64)
def font(size: int, bold: bool = False):
    name = "NotoSansSC-Subset-Bold.ttf" if bold else "NotoSansSC-Subset-Regular.ttf"
    try:
        return ImageFont.truetype(str(FONT_DIR / name), size)
    except OSError:
        from .mapimg import find_cjk_font  # 自带字体丢了就找系统字体
        return find_cjk_font(size) or ImageFont.load_default(size=size)


def font_name() -> str:
    """当前用的字体名，测速时报告。"""
    try:
        return " ".join(font(20, True).getname())
    except Exception:
        return "Pillow 默认字体"


@lru_cache(maxsize=8)
def _ramp(direction: str) -> Image.Image:
    """0→255 的灰度渐变：h 从左到右，v 从上到下，d 从左上到右下。"""
    n = 256
    if direction == "h":
        g = Image.new("L", (n, 1))
        g.putdata(list(range(n)))
    elif direction == "v":
        g = Image.new("L", (1, n))
        g.putdata(list(range(n)))
    else:
        g = Image.new("L", (64, 64))
        g.putdata([round((x + y) * 255 / 126) for y in range(64) for x in range(64)])
    return g


def gradient(size: tuple[int, int], c1, c2, direction: str = "h"):
    """线性渐变：c1 在起点（左 / 上 / 左上），c2 在终点。"""
    w, h = max(1, round(size[0])), max(1, round(size[1]))
    g = _ramp(direction).resize((w, h), Image.BILINEAR)
    return Image.composite(Image.new("RGB", (w, h), c2), Image.new("RGB", (w, h), c1), g)


class Painter:
    """dry=True 时只量尺寸不画，用来先算卡片高度。"""

    def __init__(self, height: int | None):
        self.dry = height is None
        if not self.dry:
            self.im = Image.new("RGB", (W, height), BG)
            self.d = ImageDraw.Draw(self.im)

    def rect(self, box, r=0, fill=None, outline=None, width=1, corners=None):
        if self.dry:
            return
        box = [round(v) for v in box]
        try:
            kw = {"corners": corners} if corners else {}
            self.d.rounded_rectangle(box, round(r), fill=fill, outline=outline, width=width, **kw)
        except TypeError:  # Pillow 10.1 以前没有 corners 参数，退回四角都圆
            self.d.rounded_rectangle(box, round(r), fill=fill, outline=outline, width=width)

    def grad_rect(self, box, r, c1, c2, direction="h"):
        if self.dry:
            return
        x0, y0, x1, y1 = (round(v) for v in box)
        g = gradient((x1 - x0, y1 - y0), c1, c2, direction)
        mask = Image.new("L", g.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, g.size[0] - 1, g.size[1] - 1], round(r), fill=255)
        self.im.paste(g, (x0, y0), mask)

    def line(self, y, x0=M, x1=W - M, color=None):
        if not self.dry:
            self.d.line([(x0, round(y)), (x1, round(y))], fill=color or mix((255, 255, 255), 0.06), width=2)

    def text(self, x, y, s, size, color=TEXT, bold=False, anchor="la"):
        f = font(size, bold)
        if not self.dry and s:
            self.d.text((round(x), round(y)), s, font=f, fill=color, anchor=anchor)
        return f.getlength(s)

    @staticmethod
    def width(s, size, bold=False):
        return font(size, bold).getlength(s)

    @staticmethod
    def wrap(s: str, size: int, max_w: float, bold=False) -> list[str]:
        f = font(size, bold)
        lines, cur = [], ""
        for ch in s:
            if ch == "\n":
                lines.append(cur)
                cur = ""
                continue
            if f.getlength(cur + ch) > max_w and cur:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        if cur or not lines:
            lines.append(cur)
        return lines

    def fit(self, s: str, size: int, max_w: float, bold=False) -> str:
        """太长就截断加省略号。"""
        if self.width(s, size, bold) <= max_w:
            return s
        while s and self.width(s + "…", size, bold) > max_w:
            s = s[:-1]
        return s + "…"


# ---------- 通用部件 ----------

def card_frame(p: Painter, height: int, ac):
    """卡片底：纵向渐变 + 稀有度颜色描边。"""
    p.grad_rect((M, M, W - M, M + height), rem(0.9), CARD_TOP, CARD_BOTTOM, "v")
    p.rect((M, M, W - M, M + height), rem(0.9), outline=mix(ac[0], 0.55), width=3)


def header_band(p: Painter, y0, y1, ac):
    """卡片顶部的稀有度色横带：左边深、往右淡出到卡片底色；上方两角跟随卡片圆角。"""
    if p.dry:
        return
    w, h = W - 2 * M - 4, round(y1 - y0)
    band = gradient((w, h), mix(ac[1], 0.45, CARD_TOP), CARD_TOP, "h")
    r = rem(0.9) - 2
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1 + r], r, fill=255)
    # 右侧斜纹和稀有度色带，所有类型的卡片使用同一个页眉。
    lines = ImageDraw.Draw(band)
    for x in range(w * 2 // 3, w + h, 32):
        lines.line(((x, 0), (x - h // 2, h)), fill=mix(ac[0], .09, CARD_TOP), width=3)
    p.im.paste(band, (M + 2, round(y0)), mask)


def badge(p: Painter, x, y, rarity, size=None):
    s = size or rem(3.6)
    ac = ACCENT.get(rarity, ACCENT["R"])
    p.grad_rect((x, y, x + s, y + s), rem(0.8), ac[0], ac[1], "d")
    fs = rem(1.6) if len(rarity) <= 2 else rem(1.35)
    p.text(x + s / 2, y + s / 2, rarity, fs, DARK_TEXT, bold=True, anchor="mm")
    return s


def tag(p: Painter, x, y, label, ac) -> float:
    fs = rem(0.62)
    w = p.width(label, fs) + rem(1.0)
    h = rem(1.05)
    p.rect((x, y, x + w, y + h), h / 2, fill=mix(ac[0], 0.22), outline=mix(ac[0], 0.5), width=2)
    p.text(x + w / 2, y + h / 2, label, fs, ac[0], anchor="mm")
    return w


def pill(p: Painter, x, y, rarity, w=None, h=None):
    w = w or rem(2.4)
    h = h or rem(1.0)
    ac = ACCENT.get(rarity, ACCENT["R"])
    if rarity in GRADIENT_TIERS:
        p.grad_rect((x, y, x + w, y + h), rem(0.3), ac[0], ac[1], "h")
    else:
        p.rect((x, y, x + w, y + h), rem(0.3), fill=ac[0])
    p.text(x + w / 2, y + h / 2, rarity, rem(0.6), DARK_TEXT, bold=True, anchor="mm")


def extras_block(p: Painter, y, extras) -> int:
    pad_x, fs = rem(1.1), rem(0.72)
    for e in extras:
        lines = p.wrap(e, fs, W - 2 * M - 2 * pad_x)
        h = rem(0.5) * 2 + len(lines) * round(fs * 1.5)
        p.rect((M + 3, y, W - M - 3, y + h), 0, fill=mix(GOLD, 0.08))
        p.line(y, M + 3, W - M - 3, mix(GOLD, 0.2))
        ty = y + rem(0.5)
        for ln in lines:
            p.text(M + pad_x, ty, ln, fs, (255, 217, 138))
            ty += round(fs * 1.5)
        y += h
    return y


def footer(p: Painter, y, left: str, right: str) -> int:
    h = rem(1.9)
    p.rect((M + 3, y, W - M - 3, y + h), rem(0.9) - 3, fill=mix((0, 0, 0), 0.18, CARD_BOTTOM),
           corners=(False, False, True, True))
    fs = rem(0.66)
    color = mix(TEXT, 0.5)
    right = p.fit(right, fs, rem(12))
    right_w = p.width(right, fs)
    p.text(M + rem(1.1), y + h / 2, p.fit(left, fs, W - 2 * M - rem(2.8) - right_w), fs, color, anchor="lm")
    p.text(W - M - rem(1.1), y + h / 2, right, fs, color, anchor="rm")
    return y + h


def header(p: Painter, y, ac, kicker, name, tags=(), rarity=None, extra=None, image=None, maxed=False) -> int:
    """卡片头：稀有度徽章 + 小字 + 大标题 + 标签。返回下一块的起始 y。"""
    pad_top, pad_x = rem(1.0), rem(1.1)
    x = M + pad_x
    has_badge = rarity is not None
    text_x = x + (rem(3.6) + rem(0.9) if has_badge else 0)
    kicker_fs, name_fs = rem(0.72), rem(1.55)
    lines_h = round(kicker_fs * 1.45) + round(name_fs * 1.3) + (rem(1.35) if tags else 0) + (extra or 0)
    body_h = max(rem(3.6) if has_badge else 0, lines_h)
    y1 = y + pad_top + body_h + rem(0.9)
    header_band(p, y + 3, y1, ac)
    if image:
        portrait_box(p, image, W - M - pad_x - rem(3.6), round(y + pad_top + (body_h-rem(3.6))/2),
                     rem(3.6), ac)
    elif maxed:
        # 三枚金色菱形只出现在满级卡上，不遮挡羁绊边框。
        cy = y + pad_top + body_h / 2
        for i, radius in enumerate((13, 22, 13)):
            cx = W - M - pad_x - 98 + i*42
            if not p.dry:
                p.d.polygon([(cx, cy-radius*1.5), (cx+radius, cy), (cx, cy+radius*1.5), (cx-radius, cy)],
                            fill=GOLD, outline=(255, 230, 172), width=3)
    if has_badge:
        badge(p, x, y + pad_top + (body_h - rem(3.6)) / 2, rarity)
    ty = y + pad_top + (body_h - lines_h) / 2
    room = W - M - pad_x - text_x - (rem(4.5) if image or maxed else 0)
    p.text(text_x, ty, p.fit(kicker, kicker_fs, room), kicker_fs, mix(TEXT, 0.62))
    ty += round(kicker_fs * 1.45)
    p.text(text_x, ty, p.fit(name, name_fs, room, True), name_fs, (255, 255, 255), bold=True)
    ty += round(name_fs * 1.3)
    if tags:
        tx = text_x
        for t in tags:
            tx += tag(p, tx, ty + rem(0.25), t, ac) + rem(0.35)
    p.line(y1)
    return y1


# ---------- 惠惠卡（抽卡 / 详情） ----------

def portrait_box(p, image, x, y, size, ac):
    if p.dry:
        return
    # 保持原比例，长图和透明背景的自定义立绘也能完整显示。
    margin = round(size * .035)
    tile = image.copy()
    tile.thumbnail((size - 2 * margin, size - 2 * margin), Image.LANCZOS)
    p.rect((x-3, y-3, x+size+3, y+size+3), size/12, fill=ac[0])
    p.rect((x, y, x+size, y+size), size/12, fill="white")
    p.im.paste(tile, (x + (size-tile.width)//2, y + (size-tile.height)//2))


def radar_block(p, y, data, ac):
    side = 382
    cy = y + 220
    cx = W - M - rem(1.1) - 258
    portrait_box(p, data["image"], M + rem(1.1), cy-side//2, side, ac)
    chart = data["radar"]
    if not p.dry:
        def points(vertices):
            return [(cx+x, cy+dy) for x, dy in vertices]

        grid = mix(TEXT, 0.23)
        for ring in chart["rings"]:
            p.d.polygon(points(ring), outline=grid, width=2)
        for vertex in points(chart["rings"][-1]):
            p.d.line([(cx, cy), vertex], fill=grid, width=2)
        poly = points(chart["vertices"])
        ImageDraw.Draw(p.im, "RGBA").polygon(poly, fill=ac[0]+(85,), outline=ac[0]+(255,), width=4)
        for x, py in poly:
            p.d.ellipse((x-6, py-6, x+6, py+6), fill=TEXT)
    for (x, dy), stat in zip(chart["labels"], data["stats"]):
        p.text(cx+x, cy+dy, f"{stat['k']} {stat['v']}", 29, GOLD if stat["v"] == 10 else TEXT,
               bold=True, anchor="mm")
    p.line(y+440)
    return y + 440


def stats_block(p: Painter, y, data, ac) -> int:
    pad_x = rem(1.1)
    y += rem(0.8)
    label_w, val_w, gap = rem(2.4), rem(1.4), rem(0.6)
    bar_x0 = M + pad_x + label_w + gap
    bar_x1 = W - M - pad_x - val_w - gap
    row_h = rem(1.04)
    for s in data["stats"]:
        cy = y + row_h / 2
        p.text(M + pad_x, cy, s["k"], rem(0.78), mix(TEXT, 0.7), anchor="lm")
        p.rect((bar_x0, cy - rem(0.25), bar_x1, cy + rem(0.25)), rem(0.3), fill=mix((255, 255, 255), 0.08))
        fill_w = (bar_x1 - bar_x0) * max(0, min(10, s["v"])) / 10
        if fill_w > rem(0.5):
            p.grad_rect((bar_x0, cy - rem(0.25), bar_x0 + fill_w, cy + rem(0.25)), rem(0.3), ac[1], ac[0], "h")
        p.text(W - M - pad_x, cy, str(s["v"]), rem(0.9), (255, 255, 255), bold=True, anchor="rm")
        y += row_h
    y += rem(0.8)
    p.line(y)
    return y


def trait_box(p: Painter, x0, y0, x1, label, value, locked=False, burst=None) -> int:
    h = rem(2.65) if burst is None else rem(3.65)
    p.rect((x0, y0, x1, y0 + h), rem(0.55), fill=mix((255, 255, 255), 0.04 if not locked else 0.02),
           outline=mix((255, 255, 255), 0.06), width=2)
    a = 0.38 if locked else 1.0
    p.text(x0 + rem(0.65), y0 + rem(0.45), label, rem(0.62), mix(TEXT, 0.55 * a))
    if burst is not None:
        tier, val = burst
        w = p.text(x0 + rem(0.65), y0 + rem(0.95), str(val), rem(1.3), (255, 179, 92), bold=True)
        p.text(x0 + rem(0.65) + w + rem(0.5), y0 + rem(1.3), tier, rem(0.78), TEXT)
        my = y0 + h - rem(0.8)
        p.rect((x0 + rem(0.65), my, x1 - rem(0.65), my + rem(0.45)), rem(0.3), fill=mix((255, 255, 255), 0.08))
        fw = (x1 - x0 - rem(1.3)) * max(0, min(100, val)) / 100
        if fw > rem(0.5):
            p.grad_rect((x0 + rem(0.65), my, x0 + rem(0.65) + fw, my + rem(0.45)), rem(0.3),
                        (122, 43, 58), (255, 179, 92), "h")
    elif locked:
        p.text(x0 + rem(0.65), y0 + rem(1.2), value, rem(0.72), mix(TEXT, 0.38))
    else:
        p.text(x0 + rem(0.65), y0 + rem(1.15), value, rem(0.95), (255, 255, 255), bold=True)
    return h


def abilities_block(p, y, data, ac):
    left, right = M + rem(1.1), W - M - rem(1.1)
    start = left + rem(4)
    step = (right - start) / 5
    y += rem(.94)
    for n, label in enumerate(("", "天赋", "种族值", "战斗值")):
        color = ac[0] if n == 3 else TEXT if n else mix(TEXT, .65)
        if n == 3:
            p.rect((left-rem(.34), y-rem(.62), right+rem(.34), y+rem(.62)), rem(.24), fill=mix(ac[0], .11))
        p.text(left, y, label, rem(.72), color, bold=n == 3, anchor="lm")
        for j, values in enumerate(data["abilities"]):
            p.text(start+(j+.5)*step, y, str(values[n]), rem(.82 if n else .68), color, bold=bool(n), anchor="mm")
        y += rem(1.36)
    y -= rem(.3)
    p.line(y)
    return y


def traits_block(p: Painter, y, data) -> int:
    r = data["r"]
    pad_x, gap = rem(1.1), rem(0.5)
    x0, x1 = M + pad_x, W - M - pad_x
    mid = (x0 + x1) / 2
    y += rem(0.8)
    if r.get("personality"):
        h = trait_box(p, x0, y, mid - gap / 2, "性格 · " + data["nature"], r["personality"])
    else:
        h = trait_box(p, x0, y, mid - gap / 2, "性格", "中性", locked=True)
    if r.get("affection") is not None:
        trait_box(p, mid + gap / 2, y, x1, "好感度 / 胆量", f"{r['affection']}% / {r['courage']}%")
    else:
        trait_box(p, mid + gap / 2, y, x1, "好感度 / 胆量", "Lv.20 解锁", locked=True)
    y += h + gap
    if r.get("burst") is not None:
        y += trait_box(p, x0, y, x1, "潜能值", "", burst=(data.get("burst_tier", ""), r["burst"]))
    else:
        y += trait_box(p, x0, y, x1, "潜能值", "Lv.50 解锁", locked=True)
    y += rem(0.8)
    p.line(y)
    return y


def quote_block(p: Painter, y, line) -> int:
    if not line:
        return y
    fs = rem(0.82)
    lines = p.wrap(f"「{line}」", fs, W - 2 * M - rem(2.2))
    y += rem(0.8)
    for ln in lines:
        p.text(M + rem(1.1), y, ln, fs, mix(TEXT, 0.85))
        y += round(fs * 1.5)
    return y + rem(0.6)


def lore_block(p: Painter, y, lore) -> int:
    if not lore:
        return y
    p.line(y)
    pad_x, fs = rem(1.1), rem(0.7)
    y += rem(0.8)
    p.text(M + pad_x, y, "档案", fs, mix(TEXT, 0.6))
    y += round(fs * 1.9)
    label_w = rem(5.0)
    for it in lore:
        text = it["text"] if it["unlocked"] else f"达到 {it['need']} 解锁"
        color = mix(TEXT, 0.88) if it["unlocked"] else mix(TEXT, 0.4)
        p.text(M + pad_x, y, it["field"], fs, GOLD if it["unlocked"] else mix(GOLD, 0.45), bold=True)
        lines = p.wrap(text, fs, W - 2 * M - 2 * pad_x - label_w)
        for ln in lines:
            p.text(M + pad_x + label_w, y, ln, fs, color)
            y += round(fs * 1.55)
        y += rem(0.35)
    return y + rem(0.45)


def summary_card(p: Painter, d: dict) -> int:
    ac = ACCENT[d["top"]]
    y = header(p, M, ac, d["kicker"], d["name"], image=d.get("image"))
    y = extras_block(p, y, [s.removeprefix("🎉 ").removeprefix("🎁 ") for s in d["news"]])
    x = M + rem(1.1)
    width = W - 2 * x
    y += rem(0.7)
    p.text(x, y, d["caption"], rem(0.87), TEXT, bold=True)
    y += rem(1.42)
    p.rect((x, y, x + width, y + rem(0.42)), rem(0.21), fill=mix(TEXT, 0.1))
    if d["pct"] > 0:
        fill = max(rem(0.42), width * min(100, d["pct"]) / 100)
        p.grad_rect((x, y, x + fill, y + rem(0.42)), rem(0.21), ac[1], ac[0])
    y += rem(1.2)
    for title, rows in d["sections"]:
        p.line(y)
        y += rem(0.58)
        p.text(x, y, title, rem(0.8), ac[0], bold=True)
        y += rem(1.28)
        if cells := d.get("comparisons", {}).get(title):
            step = (width + rem(0.32)) / len(cells)
            for j, (stat, old, new) in enumerate(cells):
                left = x + step * j
                right = left + step - rem(0.32)
                mid = (left + right) / 2
                color = "#8ce5c2" if new > old else "#ff9e93" if new < old else TEXT
                p.rect((left, y, right, y + rem(3.3)), rem(0.4), fill=mix(TEXT, 0.06))
                p.text(mid, y + rem(0.36), stat, rem(0.76), anchor="ma")
                p.text(mid, y + rem(1.56), f"{old} → {new}", rem(1.0), color, bold=True, anchor="ma")
            y += rem(3.55)
            continue
        for row in rows:
            for line in p.wrap(row, rem(0.76), width):
                p.text(x, y, line, rem(0.76))
                y += rem(1.2)
        y += rem(0.48)
    return footer(p, y, d["foot"], "") - M


def quote_card(p: Painter, d: dict) -> int:
    ac = ACCENT.get(d["top"], ACCENT["SR"])
    y = header(p, M, ac, "惠惠语录", d["variant"])
    return quote_block(p, y, d["line"]) + rem(0.35) - M


def megumi_card(p: Painter, d: dict) -> int:
    r = d["r"]
    ac = ACCENT.get(r["tier"], ACCENT["R"])
    y = header(p, M, ac, d.get("kicker", ""), r["variant"], d.get("tags") or [], rarity=r["tier"],
               maxed=d["maxed"])
    y = radar_block(p, y, d, ac) if d.get("image") else stats_block(p, y, d, ac)
    if d.get("detail"):
        y = abilities_block(p, y, d, ac)
    y = traits_block(p, y, d)
    y = quote_block(p, y, r.get("line"))
    y = lore_block(p, y, d.get("lore"))
    y = extras_block(p, y, d.get("extras") or [])
    y = footer(p, y, d.get("foot", ""), d.get("owner", ""))
    return y - M


# ---------- 十连 ----------

def counts_block(p: Painter, y, counts) -> int:
    pad_x, gap = rem(1.1), rem(0.5)
    x0, x1 = M + pad_x, W - M - pad_x
    n = len(counts)
    w = (x1 - x0 - gap * (n - 1)) / n
    h = rem(2.5)
    for i, c in enumerate(counts):
        bx = x0 + i * (w + gap)
        p.rect((bx, y, bx + w, y + h), rem(0.5), fill=mix((255, 255, 255), 0.05))
        p.text(bx + w / 2, y + rem(0.95), str(c["n"]), rem(1.05), (255, 255, 255), bold=True, anchor="mm")
        p.text(bx + w / 2, y + rem(1.9), c["r"], rem(0.6), mix(TEXT, 0.55), anchor="mm")
    return y + h


def multi_card(p: Painter, d: dict) -> int:
    r = d["r"]
    ac = ACCENT.get(r["tier"], ACCENT["R"])
    y = header(p, M, ac, d.get("kicker", ""), r["variant"], d.get("tags") or [], rarity=r["tier"],
               image=d.get("image"))
    pad_x, gap = rem(1.1), rem(0.4)
    x0, x1 = M + pad_x, W - M - pad_x
    cw = (x1 - x0 - gap) / 2
    y += rem(0.8)
    items = d["items"]
    for i in range(0, len(items), 2):
        row = items[i:i + 2]
        ch = rem(2.25) if any(it["note"] for it in row) else rem(1.6)
        for j, it in enumerate(row):
            cx = x0 + j * (cw + gap)
            hi = bool(it.get("hi"))
            p.rect((cx, y, cx + cw, y + ch), rem(0.5), fill=mix(GOLD, 0.08) if hi else mix((255, 255, 255), 0.04),
                   outline=mix(GOLD, 0.6) if hi else mix((255, 255, 255), 0.06), width=2)
            pill(p, cx + rem(0.5), y + rem(0.3), it["tier"])
            nx = cx + rem(0.5) + rem(2.4) + rem(0.45)
            p.text(nx, y + rem(0.8), p.fit(it["variant"], rem(0.74), cx + cw - nx - rem(0.4)),
                   rem(0.74), TEXT, anchor="lm")
            if it["note"]:
                p.text(nx, y + rem(1.55), p.fit(it["note"], rem(0.56), cx + cw - nx - rem(0.4)), rem(0.56), GOLD)
        y += ch + gap
    y += rem(0.4)
    p.line(y)
    y = counts_block(p, y + rem(0.8), d["counts"]) + rem(0.8)
    y = extras_block(p, y, d.get("extras") or [])
    y = footer(p, y, d.get("foot", ""), d.get("owner", ""))
    return y - M


# ---------- 收藏 ----------

def collection_card(p: Painter, d: dict) -> int:
    ac = ACCENT.get(d.get("top", "R"), ACCENT["R"])
    name = (f"【{d['title']}】" if d.get("title") else "") + d["owner"]
    y = header(p, M, ac, p.fit(d["heading"], rem(0.72), W - 2 * M - rem(2.2)), name, extra=rem(3.25))
    counts_block(p, y - rem(0.9) - rem(2.95), d["counts"])
    left, right = M + rem(1.1), W - M - rem(1.1)
    pill_x, pill_w = left + rem(3.1), rem(2.25)
    name_x = pill_x + pill_w + rem(0.46)
    col = rem(2.56)
    stat_x = right - len(d["stat_names"]) * col
    selected = d["sort_stat"]
    dim, accent = mix(TEXT, 0.68), (255, 217, 138)

    def numbers(cy, stats=None):
        for j, key in enumerate(d["stat_names"]):
            cx = stat_x + (j + 0.5) * col
            if key == selected:
                p.rect((cx-rem(1.04), cy-rem(.55), cx+rem(1.04), cy+rem(.55)), rem(.24),
                       fill=mix(GOLD, .10))
            value = stats[key] if stats is not None else key
            color = accent if key == selected or value == 10 else (dim if stats is None else TEXT)
            p.text(cx, cy, str(value), rem(.68 if stats is None else .82), color, bold=True, anchor="mm")

    cy = y + rem(.93)
    p.text(left, cy, "编号", rem(.68), dim, anchor="lm")
    p.text(pill_x + pill_w / 2, cy, "稀有度", rem(.68), dim, anchor="mm")
    p.text(name_x, cy, "伙伴 / 等级", rem(.68), dim, anchor="lm")
    numbers(cy)
    y += rem(1.65)
    p.line(y, left, right)
    for it in d["items"]:
        cy = y + rem(.81)
        ident = f"#{it['id']}"
        fs = rem(.68)
        while fs > rem(.45) and p.width(ident, fs) > pill_x - left - rem(.18):
            fs -= 1
        ids = p.wrap(ident, fs, pill_x - left - rem(.18))
        for j, part in enumerate(ids):
            p.text(left, cy + (j - (len(ids)-1)/2) * rem(.57), part, fs, dim, anchor="lm")
        pill(p, pill_x, cy - rem(.5), it["tier"], w=pill_w)
        lv = it["level"]
        limit = stat_x - name_x - p.width(lv, rem(.65), True) - rem(.46)
        nw = p.text(name_x, cy, p.fit(it["variant"], rem(.8), limit), rem(.8), TEXT, anchor="lm")
        p.text(name_x + nw + rem(.32), cy, lv, rem(.65), ACCENT.get(it["tier"], ac)[0], bold=True, anchor="lm")
        numbers(cy, it["stats"])
        y += rem(1.62)
        note = " · ".join(filter(None, (it["marks"], it["status"])))
        if note:
            for line in p.wrap(note, rem(.67), right - name_x):
                p.text(name_x, y + rem(.23), line, rem(.67), dim, anchor="lm")
                y += rem(.96)
        p.line(y, left, right, mix((255, 255, 255), 0.06))
    y += rem(.4)
    y = footer(p, y, d["page_info"], p.fit(d["hint"], rem(0.66), W * 0.53))
    return y - M


# ---------- 图鉴 ----------

def grid_cells(p: Painter, y, items, label_key, ac, cols=4) -> int:
    pad_x, gap = rem(1.1), rem(0.4)
    x0, x1 = M + pad_x, W - M - pad_x
    cw = (x1 - x0 - gap * (cols - 1)) / cols
    ch = rem(1.55)
    for i, it in enumerate(items):
        cx = x0 + (i % cols) * (cw + gap)
        cy = y + (i // cols) * (ch + gap)
        on = it["owned"]
        tc = ACCENT.get(it.get("tier", ""), ac)  # 已拥有的格子按稀有度上色
        p.rect((cx, cy, cx + cw, cy + ch), rem(0.45),
               fill=mix(tc[0], 0.18) if on else mix((255, 255, 255), 0.03),
               outline=mix(tc[0], 0.55) if on else mix((255, 255, 255), 0.1), width=2)
        tier = it.get("tier", "")
        tw = p.width(tier, rem(0.5), True) if tier else 0
        label = p.fit(it[label_key], rem(0.7), cw - tw - rem(0.8))
        lw = p.width(label, rem(0.7))
        lx = cx + (cw - lw - (tw + rem(0.25) if tier else 0)) / 2
        p.text(lx, cy + ch / 2, label, rem(0.7), TEXT if on else mix(TEXT, 0.3), anchor="lm")
        if tier:
            p.text(lx + lw + rem(0.25), cy + ch / 2, tier, rem(0.5), mix(tc[0], 1.0 if on else 0.35), bold=True,
                   anchor="lm")
    rows = (len(items) + cols - 1) // cols
    return y + rows * ch + max(0, rows - 1) * gap


def dex_card(p: Painter, d: dict) -> int:
    ac = ACCENT["SR"]
    y = header(p, M, ac, "惠惠图鉴", d["owner"], extra=rem(1.9))
    # 进度条画在标题下面
    pad_x = rem(1.1)
    py = y - rem(0.9) - rem(0.55)
    p.text(M + pad_x, py - rem(0.75), f"常驻 {d['got']} / {d['all']} · {d['completion']}%", rem(0.68), mix(TEXT, 0.5), anchor="lm")
    p.rect((M + pad_x, py, W - M - pad_x, py + rem(0.4)), rem(0.3), fill=mix((255, 255, 255), 0.08))
    fw = (W - 2 * M - 2 * pad_x) * d["got"] / max(1, d["all"])
    if fw > rem(0.4):
        p.grad_rect((M + pad_x, py, M + pad_x + fw, py + rem(0.4)), rem(0.3), ac[1], ac[0], "h")
    sections = [(g["region"] + (" · 已集齐" if g.get("done") else ""), g["items"], "short")
                for g in d.get("groups") or []]
    sections += [(f["name"], f["items"], "name") for f in d.get("festivals") or []]
    if d.get("hidden"):
        sections.append(("隐藏款", d["hidden"], "name"))
    for title, items, key in sections:
        y += rem(0.8)
        p.text(M + pad_x, y, title, rem(0.7), GOLD if "已集齐" in title else mix(TEXT, 0.6))
        y += rem(1.25)
        y = grid_cells(p, y, items, key, ac) + rem(0.8)
        p.line(y)
    return y + rem(0.3) - M


# ---------- 排行 ----------

def rank_card(p: Painter, d: dict) -> int:
    ac = ACCENT["SSR"]
    y = header(p, M, ac, "本群排行", "惠惠大陆冒险榜")
    pad_x = rem(1.1)
    cols = [W - M - pad_x - rem(2.6) * k - rem(1.3) for k in (2, 1, 0)]  # 三列数字的中心
    y += rem(0.6)
    for x, label in zip(cols, ("SSR", "图鉴", "满级")):
        p.text(x, y + rem(0.5), label, rem(0.6), mix(TEXT, 0.45), anchor="mm")
    y += rem(1.1)
    for i, r in enumerate(d["rows"], start=1):
        h = rem(1.55)
        cy = y + h / 2
        p.text(M + pad_x, cy, str(i), rem(0.95), GOLD if i <= 3 else mix(TEXT, 0.45), bold=True, anchor="lm")
        x = M + pad_x + rem(1.6)
        if r.get("title"):
            x += p.text(x, cy, f"【{r['title']}】", rem(0.66), GOLD, anchor="lm") + rem(0.15)
        name = p.fit(r.get("name") or r.get("user_id", ""), rem(0.8), cols[0] - rem(1.6) - x)
        p.text(x, cy, name, rem(0.8), TEXT, anchor="lm")
        for cx, key in zip(cols, ("ssr", "kinds", "maxed")):
            p.text(cx, cy, str(r[key]), rem(0.8), TEXT, bold=True, anchor="mm")
        y += h
        p.line(y, M + pad_x, W - M - pad_x, mix((255, 255, 255), 0.05))
    return y + rem(0.8) - M


# ---------- 惠惠领域 ----------

STATE_COLOR = {"done": GOLD, "current": GOLD, "todo": mix(TEXT, 0.45)}


def domain_card(p: Painter, d: dict) -> int:
    ac = ACCENT["SSR"]
    y = header(p, M, ac, d["kicker"], d["name"], d["tags"])
    y = extras_block(p, y, d["news"])
    pad_x = rem(1.1)
    x0, x1 = M + pad_x, W - M - pad_x
    c = d["current"]
    if c:
        y += rem(0.8)
        p.text(x0, y, "正在建造", rem(0.7), mix(TEXT, 0.6))
        y += rem(1.05)
        p.text(x0, y, p.fit(c["title"], rem(1.05), x1 - x0, True), rem(1.05), (255, 255, 255), bold=True)
        y += rem(1.6)
        p.rect((x0, y, x1, y + rem(0.45)), rem(0.3), fill=mix((255, 255, 255), 0.08))
        fill_w = (x1 - x0) * max(0, min(100, c["pct"])) / 100
        if fill_w > rem(0.5):
            p.grad_rect((x0, y, x0 + fill_w, y + rem(0.45)), rem(0.3), ac[1], ac[0], "h")
        y += rem(0.75)
        fs = rem(0.68)
        p.text(x0, y, f"{c['progress']} / {c['cost']}（{c['pct']}%）", fs, TEXT)
        p.text(x1, y, d["eta"], fs, mix(TEXT, 0.5), anchor="ra")
        y += round(fs * 1.6)
        for ln in p.wrap(f"建成后：{c['effect']}", fs, x1 - x0):
            p.text(x0, y, ln, fs, mix(TEXT, 0.5))
            y += round(fs * 1.5)
        y += rem(0.6)
        p.line(y)
    y += rem(0.5)
    pw, ph = rem(2.9), rem(1.0)
    for b in d["buildings"]:
        h = rem(1.45)
        cy = y + h / 2
        state = b["state"]
        bx, by = x0, cy - ph / 2
        if state == "done":
            p.rect((bx, by, bx + pw, by + ph), rem(0.3), fill=GOLD)
            label_color = DARK_TEXT
        elif state == "current":
            p.rect((bx, by, bx + pw, by + ph), rem(0.3), fill=mix(GOLD, 0.22), outline=mix(GOLD, 0.6), width=2)
            label_color = GOLD
        else:
            p.rect((bx, by, bx + pw, by + ph), rem(0.3), fill=mix((255, 255, 255), 0.06))
            label_color = mix(TEXT, 0.45)
        p.text(bx + pw / 2, cy, d["state_label"][state], rem(0.58), label_color, bold=True, anchor="mm")
        name_x = bx + pw + rem(0.5)
        ew = p.width(b["effect"], rem(0.62))
        alpha = 1.0 if state != "todo" else 0.55
        nw = p.text(name_x, cy, p.fit(b["title"], rem(0.78), x1 - name_x - ew - rem(0.6)), rem(0.78),
                    mix(TEXT, alpha), anchor="lm")
        effect = p.fit(b["effect"], rem(0.62), x1 - name_x - nw - rem(0.6))
        p.text(x1, cy, effect, rem(0.62), mix(TEXT, 0.5 * alpha), anchor="rm")
        y += h
        p.line(y, x0, x1, mix((255, 255, 255), 0.05))
    y += rem(0.4)
    p.line(y)
    y += rem(0.7)
    fs = rem(0.7)
    for ln in d["mine"]:
        for part in p.wrap(ln, fs, x1 - x0):
            p.text(x0, y, part, fs, mix(TEXT, 0.85))
            y += round(fs * 1.55)
        y += rem(0.15)
    y += rem(0.45)
    if d["rows"]:
        p.line(y)
        y += rem(0.7)
        p.text(x0, y, "贡献榜", rem(0.7), mix(TEXT, 0.6))
        y += rem(1.1)
        for i, r in enumerate(d["rows"], start=1):
            h = rem(1.35)
            cy = y + h / 2
            p.text(x0, cy, str(i), rem(0.9), GOLD if i <= 3 else mix(TEXT, 0.45), bold=True, anchor="lm")
            pts = str(r["points"])
            pw2 = p.width(pts, rem(0.8), True)
            p.text(x0 + rem(1.6), cy, p.fit(r["name"], rem(0.78), x1 - x0 - rem(2.2) - pw2), rem(0.78), TEXT,
                   anchor="lm")
            p.text(x1, cy, pts, rem(0.8), TEXT, bold=True, anchor="rm")
            y += h
        y += rem(0.4)
    y = footer(p, y, d["foot"], d["owner"])
    return y - M


# ---------- 入口 ----------

# ---------- 惠惠酒馆 ----------

def tavern_card(p: Painter, d: dict) -> int:
    ac = ACCENT.get(d.get("top", "SR"), ACCENT["SR"])
    y = header(p, M, ac, d["kicker"], "惠惠酒馆", d["tags"])
    if d.get("headline"):
        y = extras_block(p, y, [d["headline"]])
    pad_x = rem(1.1)
    x0, x1 = M + pad_x, W - M - pad_x
    y += rem(0.5)
    for it in d["items"]:
        h = rem(1.85)
        cy = y + h / 2
        sold = it["state"] == "sold"
        alpha = 0.4 if sold else 1.0
        p.text(x0, cy, str(it["no"]), rem(0.9), mix(TEXT, 0.45 * alpha), bold=True, anchor="lm")
        pill(p, x0 + rem(1.3), cy - rem(0.5), it["tier"])
        price = "已招募" if sold else f"{it['price']} 结晶"
        note = "" if sold else it["note"]
        right_w = max(p.width(price, rem(0.78), True), p.width(note, rem(0.58)))
        name_x = x0 + rem(1.3) + rem(2.4) + rem(0.5)
        room = x1 - right_w - rem(0.8) - name_x
        ex = "酒馆专属" if it["exclusive"] else ""
        ex_w = p.width(ex, rem(0.56)) + rem(0.35) if ex else 0
        nw = p.text(name_x, cy, p.fit(it["variant"], rem(0.82), room - ex_w), rem(0.82), mix(TEXT, alpha), anchor="lm")
        if ex:
            p.text(name_x + nw + rem(0.35), cy, ex, rem(0.56), mix(GOLD, alpha), anchor="lm")
        if note:
            p.text(x1, cy - rem(0.38), price, rem(0.78), TEXT, bold=True, anchor="rm")
            p.text(x1, cy + rem(0.45), note, rem(0.58), GOLD if it["state"] == "new" else mix(TEXT, 0.55), anchor="rm")
        else:
            p.text(x1, cy, price, rem(0.78), mix(TEXT, alpha), bold=not sold, anchor="rm")
        y += h
        p.line(y, x0, x1, mix((255, 255, 255), 0.05))
    y += rem(0.7)
    fs = rem(0.66)
    for ln in d["lines"]:
        for part in p.wrap(ln, fs, x1 - x0):
            p.text(x0, y, part, fs, mix(TEXT, 0.6))
            y += round(fs * 1.55)
    y += rem(0.5)
    y = footer(p, y, "惠惠招募 栏位号 · 惠惠酒馆刷新", d["owner"])
    return y - M


PAINTERS = {
    id(cards.SUMMARY_TMPL): summary_card,
    id(cards.QUOTE_TMPL): quote_card,
    id(cards.MEGUMI_TMPL): megumi_card,
    id(cards.MULTI_TMPL): multi_card,
    id(cards.COLLECTION_TMPL): collection_card,
    id(cards.DEX_TMPL): dex_card,
    id(cards.RANK_TMPL): rank_card,
    id(cards.DOMAIN_TMPL): domain_card,
    id(cards.TAVERN_TMPL): tavern_card,
}


def render(reply: Reply, quality: int = 88, *, portrait_dir: Path | None = None, show_portraits=True) -> bytes | None:
    """把 Reply 画成 JPEG；不适合出图的返回 None。"""
    built = cards.build(reply, include_art=False)
    if not built:
        return None
    tmpl, data = built
    paint = PAINTERS.get(id(tmpl))
    if paint is None:
        return None
    if show_portraits and data.get("portrait_name"):
        data = dict(data, image=portraits.load(data["portrait_name"], portrait_dir))
    height = paint(Painter(None), data)                      # 空跑量高度
    p = Painter(height + 2 * M)
    card_frame(p, height, ACCENT.get(data.get("r", {}).get("tier") or data.get("top") or
                                     ("SR" if tmpl is cards.DEX_TMPL else "SSR"), ACCENT["R"]))
    paint(p, data)
    if data.get("maxed"):
        p.rect((M, M, W-M, M+height), rem(.9), outline=GOLD, width=5)
    if data.get("bonded"):
        for inset in (1, 8):
            p.rect((M + inset, M + inset, W - M - inset, M + height - inset),
                   rem(0.9) - inset, outline=GOLD, width=3)
    buf = io.BytesIO()
    p.im.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()
