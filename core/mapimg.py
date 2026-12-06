"""惠惠地图：在本地用 Pillow 把区域标记画到地图上。

不走远端文转图服务（那张大图要渲染二十多秒），本地画图几十毫秒就好。
优先用插件自带的思源黑体子集；万一字体文件丢了再找系统字体，都没有时画编号圆点，配合文字图例。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

RES = Path(__file__).resolve().parent.parent / "resources"
MAP_PATH = RES / "map.png"
SCALE = 1.4  # 放大一点，QQ 里看得清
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

GOLD = (244, 198, 86)
GOLD_TEXT = (42, 26, 16)
LOCK = (30, 24, 36)
LOCK_TEXT = (230, 224, 236)
EVENT = (120, 210, 120)
EVENT_TEXT = (20, 50, 20)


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


def render(data: dict, out_path: str | Path, data_dir: Path | None = None) -> tuple[Path, bool]:
    """画地图。返回 (图片路径, 是否用了中文字体)。data 是 service.world_map 的数据。"""
    base = Image.open(MAP_PATH).convert("RGB")
    w, h = base.size
    img = base.resize((int(w * SCALE), int(h * SCALE)), Image.NEAREST)
    draw = ImageDraw.Draw(img, "RGBA")
    font = find_cjk_font(int(15 * SCALE), data_dir)
    regions = ordered(data["regions"])

    for i, r in enumerate(regions, start=1):
        x, y = r["x"] * SCALE, r["y"] * SCALE
        bg, fg = (GOLD, GOLD_TEXT) if r["open"] else (LOCK, LOCK_TEXT)
        if r.get("event"):
            bg, fg = EVENT, EVENT_TEXT
        if font:
            label = r["name"] if r["open"] else f"{r['name']} · {r['unlock']}"
            if r.get("event"):
                label += " · 丰收日"
            box = draw.textbbox((0, 0), label, font=font)
            tw, th = box[2] - box[0], box[3] - box[1]
            pad_x, pad_y = 9, 6
            x0 = min(max(x - tw / 2 - pad_x, 4), img.width - tw - pad_x * 2 - 4)
            y0 = min(max(y - th / 2 - pad_y, 4), img.height - th - pad_y * 2 - 4)
            rect = [x0, y0, x0 + tw + pad_x * 2, y0 + th + pad_y * 2]
            draw.rounded_rectangle([rect[0] + 2, rect[1] + 3, rect[2] + 2, rect[3] + 3], radius=12, fill=(0, 0, 0, 90))
            draw.rounded_rectangle(rect, radius=12, fill=bg + (235,), outline=(255, 255, 255, 230), width=2)
            draw.text((x0 + pad_x - box[0], y0 + pad_y - box[1]), label, font=font, fill=fg)
        else:
            rad = 13 * SCALE / 1.4
            draw.ellipse([x - rad + 2, y - rad + 3, x + rad + 2, y + rad + 3], fill=(0, 0, 0, 90))
            draw.ellipse([x - rad, y - rad, x + rad, y + rad], fill=bg + (240,), outline=(255, 255, 255), width=2)
            dfont = _digit_font(int(14 * SCALE / 1.4))
            text = str(i)
            box = draw.textbbox((0, 0), text, font=dfont)
            draw.text((x - (box[2] - box[0]) / 2 - box[0], y - (box[3] - box[1]) / 2 - box[1]), text, font=dfont, fill=fg)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)  # 像素画存 PNG 比 JPEG 小也清楚；optimize 要多花 100 多毫秒，不开
    return out_path, font is not None


def legend(data: dict, with_names_on_map: bool) -> str:
    """地图下面配的文字。图上有名字时只写进度；没有时列出编号对应的区域。"""
    lines = [f"惠惠大陆 · {data['owner']} 已探索 {data['open_count']}/{data['total']}"
             f"（累计派遣成功 {data['success']} 次）"]
    if not with_names_on_map:
        for i, r in enumerate(ordered(data["regions"]), start=1):
            state = "✅" if r["open"] else f"🔒{r['unlock']}"
            ev = " 🌾丰收日" if r.get("event") else ""
            lines.append(f"{i}. {state} {r['name']}{ev}（看重{r['focus']}，奖励×{r['mult']:g}）")
    if data.get("event"):
        lines.append(f"🌾 今日丰收日：【{data['event']}】，派遣去那里结晶翻倍")
    if data.get("next"):
        lines.append(f"再成功派遣 {data['next']['need']} 次解锁【{data['next']['name']}】")
    lines.append("派遣：惠惠派遣 #编号 区域名")
    return "\n".join(lines)
