"""内置图可以用于远端出图，数据目录里的自定义立绘只在本机读取。"""

import base64
import io
import re
from pathlib import Path

BUNDLED = Path(__file__).resolve().parent.parent / "resources" / "portraits"
MAX_BYTES = 6 * 1024 * 1024
MAX_PIXELS = 8_000_000


def _paths(root: Path, name: str, suffixes):
    if not re.fullmatch(r"[\w-]{1,64}", name) or root.is_symlink():
        return
    for suffix in suffixes:
        path = root / (name + suffix)
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_BYTES:
            yield path


def _sources(name, folder=None):
    """本地覆盖优先。没有对应阶段或资源安装不全时，退回初始立绘。"""
    base = re.sub(r"-[12]$", "", name)
    if folder:
        suffixes = (".png", ".jpg", ".jpeg", ".webp")
        yield folder, name, suffixes
        if name != base:
            yield folder, base, suffixes
    if name != base:
        yield BUNDLED.parent / "evolutions", name, (".jpg",)
    yield BUNDLED, base, (".jpg",)


def bundled_uri(name: str) -> str:
    """仅用于网页卡片。不依赖 Pillow，允许本地引擎缺失时使用。"""
    for root, key, suffixes in _sources(name):
        try:
            for path in _paths(root, key, suffixes):
                raw = path.read_bytes()
                if raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9"):
                    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
        except OSError:
            continue
    return ""


def load(name: str, folder: Path | None = None):
    from PIL import Image, ImageOps

    for root, key, suffixes in _sources(name, folder):
        try:
            for path in _paths(root, key, suffixes):
                try:
                    with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as im:
                        if im.width * im.height > MAX_PIXELS:
                            continue
                        im.thumbnail((1024, 1024))
                        # 转为全新像素数据，去掉原文件元数据。
                        rgba = ImageOps.exif_transpose(im).convert("RGBA")
                        canvas = Image.new("RGB", rgba.size, "white")
                        canvas.paste(rgba, mask=rgba.getchannel("A"))
                        return canvas
                except (ValueError, OSError, SyntaxError, KeyError, Image.DecompressionBombError):
                    continue
        except OSError:
            continue
    return None


def standalone(name: str, folder: Path) -> bytes | None:
    image = load(name, folder)
    if image is None:
        return None
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()
