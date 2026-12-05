"""服务端清稿合成器：与浏览器 Canvas 完全相同的落笔顺序语义。

语义
----
1. 输出为与底稿同尺寸的 **透明 RGBA PNG**，绝不绘制底稿。
2. 条目按 ``seq`` 升序逐笔合成：
   - ``ink``    ：source-over 叠印墨色，圆头/圆接；
   - ``eraser`` ：destination-out —— 用橡皮轨迹的覆盖率对当前 alpha 相乘，
                  因此**只擦除排在它之前的笔迹与贴片**；它之后的墨线/贴片不受影响；
   - ``patch``  ：把从「已导出清稿」裁出的矩形贴片按原像素大小 source-over 贴到
                  ``(dx, dy)``；贴片自身透明处自然露出此前已合成的墨线/橡皮结果，
                  贴片之后的橡皮仍可擦掉它。
3. 每一笔先在 2 倍超采样的 L 型覆盖率遮罩上绘制（圆头用端点圆盘保证），
   再 LANCZOS 缩回目标尺寸得到抗锯齿覆盖率；墨线用常量色 + 覆盖率作 alpha
   层叠合（非预乘，颜色正确），橡皮用 ``alpha * (1 - coverage)`` 擦除。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from PIL import Image, ImageChops, ImageDraw

DEFAULT_INK = (28, 26, 23, 255)
_COLOR_RE_CACHE: dict[str, tuple[int, int, int, int]] = {}


def parse_color(value: Any) -> tuple[int, int, int, int]:
    """把 ``#rgb`` / ``#rrggbb`` 解析为 RGBA；非法值回退墨黑。"""
    if not isinstance(value, str):
        return DEFAULT_INK
    key = value.strip().lower()
    if key in _COLOR_RE_CACHE:
        return _COLOR_RE_CACHE[key]
    hex_part = key[1:] if key.startswith("#") else ""
    if len(hex_part) == 3:
        hex_part = "".join(ch * 2 for ch in hex_part)
    if len(hex_part) == 6:
        try:
            rgb = (
                int(hex_part[0:2], 16),
                int(hex_part[2:4], 16),
                int(hex_part[4:6], 16),
            )
            result = (*rgb, 255)
            _COLOR_RE_CACHE[key] = result
            return result
        except ValueError:
            pass
    return DEFAULT_INK


def extract_points(stroke: dict[str, Any]) -> list[tuple[float, float]]:
    """从笔迹记录中取出点列（兼容 JSON 字符串与已解析列表）。"""
    raw = stroke.get("points", [])
    if isinstance(raw, str):
        raw = json.loads(raw)
    pts: list[tuple[float, float]] = []
    for p in raw or []:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            pts.append((float(p[0]), float(p[1])))
    return pts


def _draw_coverage_path(
    draw: ImageDraw.ImageDraw,
    pts: Sequence[tuple[float, float]],
    width: float,
    fill: int = 255,
) -> None:
    """在覆盖率遮罩上画一条圆头、圆接的笔迹。"""
    radius = max(0.5, width / 2.0)
    if len(pts) == 1:
        x, y = pts[0]
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=fill)
        return

    line_width = max(1, int(round(width)))
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        draw.line([(x1, y1), (x2, y2)], fill=fill, width=line_width)
    # 每个落点补圆盘：保证端点圆头、折线接缝圆润（与 Canvas lineCap/Join=round 对齐）
    for x, y in pts:
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=fill)


def _coverage_mask(
    pts: Sequence[tuple[float, float]],
    width: float,
    size: tuple[int, int],
    supersample: int,
) -> Image.Image:
    """生成目标尺寸的抗锯齿覆盖率遮罩（L 模式，0=无覆盖，255=完全覆盖）。"""
    w, h = size
    ss = max(1, int(supersample))
    big_size = (w * ss, h * ss)
    mask = Image.new("L", big_size, 0)
    if pts:
        big_pts = [(x * ss, y * ss) for x, y in pts]
        big_width = max(1.0, float(width) * ss)
        _draw_coverage_path(ImageDraw.Draw(mask), big_pts, big_width, fill=255)
    if ss != 1:
        mask = mask.resize((w, h), Image.Resampling.LANCZOS)
    return mask


def _coerce_patch(stroke: dict[str, Any]) -> dict[str, Any] | None:
    """取出贴片描述（兼容 JSON 字符串与已解析字典）。"""
    patch = stroke.get("patch")
    if isinstance(patch, str):
        try:
            patch = json.loads(patch)
        except (ValueError, TypeError):
            return None
    return patch if isinstance(patch, dict) else None


def load_patch_image(
    patch: dict[str, Any],
    data_dir: str | os.PathLike[str] | None = None,
) -> Image.Image | None:
    """按贴片描述载入服务端裁好的贴片 PNG（RGBA）。

    优先使用调用方预先挂好的 ``_patch_image``（测试/内存场景）；
    否则按 ``crop`` 相对路径在 ``data_dir`` 下定位（路径限定在 data_dir 内）。
    """
    inline = patch.get("_patch_image")
    if isinstance(inline, Image.Image):
        return inline.convert("RGBA")
    rel = patch.get("crop")
    if not isinstance(rel, str) or not rel:
        return None
    base = Path(data_dir) if data_dir else Path.cwd()
    path = (base / rel).resolve()
    try:
        path.relative_to(base.resolve())
    except ValueError:
        return None
    if not path.is_file():
        return None
    with Image.open(path) as im:
        im.load()
        return im.convert("RGBA")


def composite_patch(
    canvas: Image.Image,
    crop: Image.Image,
    dx: float,
    dy: float,
) -> Image.Image:
    """把贴片以原像素大小 source-over 贴到 ``(dx, dy)``，越界部分裁掉。"""
    w, h = canvas.size
    ix = int(round(dx))
    iy = int(round(dy))
    x0, y0 = max(0, ix), max(0, iy)
    x1, y1 = min(w, ix + crop.width), min(h, iy + crop.height)
    if x0 >= x1 or y0 >= y1:
        return canvas
    src_box = (x0 - ix, y0 - iy, x0 - ix + (x1 - x0), y0 - iy + (y1 - y0))
    piece = crop.crop(src_box)
    canvas.alpha_composite(piece, (x0, y0))
    return canvas


def render_strokes(
    strokes: Iterable[dict[str, Any]],
    width: int,
    height: int,
    supersample: int = 2,
    data_dir: str | os.PathLike[str] | None = None,
    patch_loader: Callable[[dict[str, Any]], Image.Image | None] | None = None,
) -> Image.Image:
    """按顺序把条目（墨线/橡皮/贴片）合成为透明 RGBA 图。

    参数
    ----
    strokes: 已按落笔顺序排好的条目字典；ink/eraser 需含 ``kind/points/width/color``，
             patch 需含 ``kind='patch'`` 与 ``patch`` 描述（或 ``_patch_image``）。
    width, height: 底稿像素尺寸（输出尺寸）。
    supersample: 覆盖率超采样倍数（抗锯齿）。
    data_dir: 贴片裁片相对路径的根目录（通常是 Flask ``DATA_DIR``）。
    patch_loader: 可选的自定义贴片加载器（优先级高于 data_dir 文件加载）。
    """
    width = int(width)
    height = int(height)
    if width <= 0 or height <= 0:
        raise ValueError("画布尺寸非法")

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    for stroke in strokes:
        kind = stroke.get("kind", "ink")

        if kind == "patch":
            patch = _coerce_patch(stroke)
            if patch is None:
                continue
            crop = None
            if patch_loader is not None:
                crop = patch_loader(patch)
            if crop is None:
                crop = load_patch_image(patch, data_dir)
            if crop is None:
                continue
            composite_patch(canvas, crop, float(patch.get("dx", 0)), float(patch.get("dy", 0)))
            continue

        pts = extract_points(stroke)
        if not pts:
            continue
        try:
            pen_width = float(stroke.get("width", 4) or 4)
        except (TypeError, ValueError):
            pen_width = 4.0
        pen_width = min(max(pen_width, 0.5), 200.0)

        coverage = _coverage_mask(pts, pen_width, (width, height), supersample)

        if kind == "eraser":
            # destination-out: alpha := alpha * (1 - coverage)
            alpha = canvas.getchannel("A")
            remain = ImageChops.invert(coverage)
            canvas.putalpha(ImageChops.multiply(alpha, remain))
        else:
            color = parse_color(stroke.get("color"))
            layer = Image.new("RGBA", (width, height), color)
            layer.putalpha(coverage)  # 常量墨色 + 覆盖率 alpha，正确的非预乘合成
            canvas = Image.alpha_composite(canvas, layer)

    return canvas


def render_png_bytes(
    strokes: Iterable[dict[str, Any]],
    width: int,
    height: int,
    supersample: int = 2,
    data_dir: str | os.PathLike[str] | None = None,
) -> bytes:
    """渲染并编码为 PNG 字节。"""
    import io

    image = render_strokes(
        strokes, width, height, supersample=supersample, data_dir=data_dir
    )
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=False)
    return buf.getvalue()
