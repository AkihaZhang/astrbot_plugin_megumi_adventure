"""惠惠地图：在本地用 Pillow 把区域标记画到地图上。

不走远端文转图服务（那张大图要渲染二十多秒），直接生成可发送的地图。
优先用插件自带的思源黑体子集；万一字体文件丢了再找系统字体，都没有时画编号圆点，配合文字图例。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .gacha import MAP_H, MAP_W

RES = Path(__file__).resolve().parent.parent / "resources"
MAP_PATH = RES / "map.png"
FONT_CANDIDATES = [
    str(RES / "fonts" / "NotoSansSC-Subset-Bold.ttf"),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/wenquanyi/wqy-zenhei/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
]

INK = (31, 40, 53)
PAPER = (255, 253, 238)
GOLD = (255, 217, 125)
LIGHT = (221, 229, 236)


def _extra_fonts(data_dir: Path | None) -> list[str]:
    if not data_dir:
        return []
    return [str(data_dir / n) for n in ("font-bold.ttf", "font.ttf")]


def find_cjk_font(size: int, data_dir: Path | None = None) -> ImageFont.FreeTypeFont | None:
    """找一个能显示中文的字体；找不到返回 None。"""
    for path in _extra_fonts(data_dir) + FONT_CANDIDATES:
        try:
            font = ImageFont.truetype(path, size)
        except (OSError, TypeError, ValueError):
            continue
        try:
            # 能画出「惠」且宽度正常，才算支持中文
            if font.getbbox("惠")[2] > size * 0.6:
                return font
        except Exception:
            continue
    return None


def _digit_font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # 很旧的 Pillow
        return ImageFont.load_default()


def ordered(regions: list[dict]) -> list[dict]:
    """图例编号顺序：按解锁所需次数，再按原顺序。"""
    return sorted(regions, key=lambda r: r["unlock"])


def render_bytes(data: dict, data_dir: Path | None = None, *, encoding="JPEG") -> tuple[bytes, bool]:
    """直接生成消息图片，避免并发查询同一张地图时读到写了一半的缓存。"""
    with Image.open(MAP_PATH) as base:
        img = base.convert("RGB")
    w, h = img.size
    draw = ImageDraw.Draw(img, "RGBA")
    font = find_cjk_font(33, data_dir)
    small = find_cjk_font(22, data_dir) or font or _digit_font(17)
    for i, region in enumerate(ordered(data["regions"]), start=1):
        x = round(region["x"] * w / MAP_W)
        y = round(region["y"] * h / MAP_H)
        opened = region["open"]
        if font:
            title = region["name"].removeprefix("惠惠大陆").removeprefix("惠惠")
            color = GOLD if region.get("event") else PAPER if opened else LIGHT
            draw.text((x, y+2), title, font=font, anchor="mm", fill=INK, stroke_width=5, stroke_fill=INK+(140,))
            draw.text((x, y), title, font=font, anchor="mm", fill=color, stroke_width=3, stroke_fill=INK)
        else:
            draw.ellipse((x-17, y-17, x+17, y+17), fill=INK, outline=PAPER, width=2)
            draw.text((x, y), str(i), anchor="mm", font=small, fill=GOLD if opened else PAPER)

        # 解锁、活动、派遣分别占一行，丰收日也可能在还未解锁的区域。
        badges = []
        if not opened:
            badges.append((f"{region['unlock']} 次解锁" if font else str(region["unlock"]), INK, LIGHT))
        if region.get("event"):
            badges.append(("丰收日" if font else "+", GOLD, INK))
        if region.get("visitors"):
            ready, total = region["ready"], region["visitors"]
            count = f"{ready}/{total}" if 0 < ready < total else str(total)
            label = (("待收获" if ready else "派遣中") + " " if font else "") + count
            badges.append((label, (199, 73, 33) if ready else (34, 99, 169), PAPER))
        for index, (label, bg, fg) in enumerate(badges):
            cy = y + 46 + 38 * index
            half = round(draw.textlength(label, font=small) / 2) + 15
            draw.rounded_rectangle((x-half, cy-17, x+half, cy+17), radius=15,
                                   fill=bg+(242,), outline=PAPER+(205,), width=2)
            draw.text((x, cy-1), label, font=small, anchor="mm", fill=fg)

    buf = BytesIO()
    img.save(buf, encoding, quality=93)
    return buf.getvalue(), font is not None


def render(data: dict, out_path: str | Path, data_dir: Path | None = None) -> tuple[Path, bool]:
    png, named = render_bytes(data, data_dir, encoding="PNG")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png)
    return out_path, named


def legend(data: dict, with_names_on_map: bool) -> str:
    """地图下面配的文字。图上有名字时只写进度；没有时列出编号对应的区域。"""
    lines = [f"惠惠大陆 · {data['owner']} 已探索 {data['open_count']}/{data['total']}"
             f"（累计派遣成功 {data['success']} 次）"]
    if not with_names_on_map:
        for i, r in enumerate(ordered(data["regions"]), start=1):
            state = "✅" if r["open"] else f"🔒{r['unlock']}"
            ev = " 🌾丰收日" if r.get("event") else ""
            lines.append(f"{i}. {state} {r['name']}{ev}（看重{r['focus']}，奖励×{r['mult']:g}）")
    if data.get("dispatches"):
        lines.append("蓝色为派遣中，橙色表示有伙伴待收获。")
        lines.extend(data["dispatches"])
    if data.get("event"):
        lines.append(f"🌾 今日丰收日：【{data['event']}】，派遣去那里结晶翻倍")
    if data.get("next"):
        lines.append(f"再成功派遣 {data['next']['need']} 次解锁【{data['next']['name']}】")
    lines.append("派遣：惠惠派遣 #编号 区域名")
    return "\n".join(lines)
