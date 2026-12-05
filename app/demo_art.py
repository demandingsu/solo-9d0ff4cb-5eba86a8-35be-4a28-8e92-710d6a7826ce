"""内置演示底稿「溪山图」及其配套演示笔迹。

``build_sample_image`` 用 Pillow 程序化绘制一张淡墨古籍插图风格的 PNG 底稿，
``DEMO_STROKES`` 是一套与底稿构图对齐的、已按落笔顺序排好的演示笔迹，
其中刻意包含：
* 第 7 笔——描错的斜穿杂线（校对员应从笔迹表撤掉它）；
* 第 8 笔——橡皮（擦除树干中段的抖笔）；
* 第 9 笔——橡皮之后补的树干墨线（必须保留，证明“橡皮只擦之前的墨线”）。
"""

from __future__ import annotations

import random
from pathlib import Path

from PIL import Image, ImageDraw

SAMPLE_WIDTH = 960
SAMPLE_HEIGHT = 640
PAPER = (243, 233, 209)
DRAFT_INK = (122, 110, 88)
DRAFT_LIGHT = (150, 138, 112)
DRAFT_DARK = (96, 84, 64)

ASSET_DIR = Path(__file__).resolve().parent / "assets"
SAMPLE_PATH = ASSET_DIR / "sample_base.png"

# 顺序即落笔顺序；坐标为底稿像素坐标（960×640）
DEMO_STROKES: list[dict] = [
    # 1-3：远山轮廓（分三段落笔，交叠衔接）
    {"kind": "ink", "width": 4, "color": "#1c1a17",
     "points": [[44, 248], [120, 152], [190, 212], [270, 124]]},
    {"kind": "ink", "width": 4, "color": "#1c1a17",
     "points": [[270, 124], [360, 222], [450, 152], [540, 228]]},
    {"kind": "ink", "width": 4, "color": "#1c1a17",
     "points": [[540, 228], [630, 142], [720, 218], [810, 152], [916, 208]]},
    # 4：松树主干
    {"kind": "ink", "width": 5, "color": "#1c1a17",
     "points": [[176, 468], [170, 402], [166, 332], [160, 272]]},
    # 5-6：松枝
    {"kind": "ink", "width": 3, "color": "#1c1a17",
     "points": [[168, 360], [122, 322], [94, 330]]},
    {"kind": "ink", "width": 3, "color": "#1c1a17",
     "points": [[166, 330], [214, 294], [248, 300]]},
    # 7：描错的一笔——斜穿亭台区域的杂线（待撤）
    {"kind": "ink", "width": 6, "color": "#1c1a17",
     "points": [[596, 318], [772, 262]]},
    # 8：橡皮——擦掉树干中段的抖笔（只作用于它之前的第 4-6 笔）
    {"kind": "eraser", "width": 14,
     "points": [[170, 392], [167, 336]]},
    # 9：后来补的树干墨线，完整重描被擦中段并与上下段交叠，排在橡皮之后，必须保留
    {"kind": "ink", "width": 5, "color": "#1c1a17",
     "points": [[171, 402], [166, 332]]},
    # 10-12：右侧亭台（错笔之后补描的正确线条）
    {"kind": "ink", "width": 4, "color": "#1c1a17",
     "points": [[642, 390], [700, 332], [758, 390]]},
    {"kind": "ink", "width": 3, "color": "#1c1a17",
     "points": [[664, 398], [664, 468]]},
    {"kind": "ink", "width": 3, "color": "#1c1a17",
     "points": [[736, 398], [736, 468]]},
    # 13-14：江面小舟与桅杆
    {"kind": "ink", "width": 3, "color": "#1c1a17",
     "points": [[472, 500], [520, 526], [600, 526], [648, 500]]},
    {"kind": "ink", "width": 3, "color": "#1c1a17",
     "points": [[560, 500], [560, 432]]},
]


def build_sample_image() -> Image.Image:
    """绘制演示用底稿（淡墨线稿 + 纸色，本身不含用户墨线）。"""
    w, h = SAMPLE_WIDTH, SAMPLE_HEIGHT
    img = Image.new("RGB", (w, h), PAPER)

    # 纸张肌理：少量确定性噪点
    rnd = random.Random(20261205)
    pixels = img.load()
    for _ in range(2600):
        x = rnd.randrange(w)
        y = rnd.randrange(h)
        delta = rnd.randint(-12, 9)
        r, g, b = pixels[x, y]
        pixels[x, y] = (
            max(0, min(255, r + delta)),
            max(0, min(255, g + delta)),
            max(0, min(255, b + delta)),
        )

    d = ImageDraw.Draw(img)

    # 版画边框（双线）
    d.rectangle([20, 20, w - 21, h - 21], outline=DRAFT_INK, width=2)
    d.rectangle([29, 29, w - 30, h - 30], outline=DRAFT_LIGHT, width=1)

    # 日轮
    d.ellipse([736, 52, 806, 122], outline=DRAFT_INK, width=2)

    # 远山两道脊线
    ridge1 = [
        (40, 250), (120, 150), (190, 215), (270, 120), (360, 225),
        (450, 150), (540, 230), (630, 140), (720, 220), (810, 150), (920, 210),
    ]
    d.line(ridge1, fill=DRAFT_INK, width=2, joint="curve")
    ridge2 = [
        (40, 300), (110, 250), (180, 290), (260, 235), (340, 295),
        (430, 250), (520, 300), (610, 245), (700, 295), (790, 250), (920, 290),
    ]
    d.line(ridge2, fill=DRAFT_LIGHT, width=2, joint="curve")

    # 水纹
    for i, y in enumerate(range(430, 565, 18)):
        d.line(
            [(60, y), (180, y - 4), (320, y + 3), (470, y - 3),
             (620, y + 4), (760, y - 2), (900, y + 2)],
            fill=(140, 128, 102), width=1,
        )

    # 左侧松树：主干、枝、松针团
    d.line([(176, 470), (170, 400), (166, 330), (160, 270)], fill=DRAFT_DARK, width=5)
    d.line([(168, 360), (120, 320), (92, 330)], fill=DRAFT_DARK, width=3)
    d.line([(166, 330), (214, 292), (250, 300)], fill=DRAFT_DARK, width=3)
    for cx, cy, r in [
        (120, 300, 34), (96, 322, 26), (214, 282, 36), (248, 296, 26),
        (160, 250, 40), (132, 262, 28), (190, 258, 30),
    ]:
        d.arc([cx - r, cy - r, cx + r, cy + r], start=200, end=340,
              fill=DRAFT_DARK, width=3)
        d.arc([cx - r + 6, cy - r + 8, cx + r - 6, cy + r - 6],
              start=20, end=160, fill=DRAFT_LIGHT, width=2)

    # 右侧亭台底稿
    d.line([(640, 392), (700, 330), (760, 392)], fill=DRAFT_INK, width=3, joint="curve")
    d.line([(628, 398), (700, 344), (772, 398)], fill=DRAFT_INK, width=2)
    d.line([(664, 398), (664, 470)], fill=DRAFT_INK, width=3)
    d.line([(736, 398), (736, 470)], fill=DRAFT_INK, width=3)
    d.line([(648, 470), (752, 470)], fill=DRAFT_INK, width=3)

    # 江面小舟、桅杆、帆、舟中人
    d.line([(470, 500), (520, 528), (600, 528), (650, 500)],
          fill=DRAFT_DARK, width=3, joint="curve")
    d.line([(560, 500), (560, 430)], fill=DRAFT_DARK, width=3)
    d.polygon([(562, 436), (562, 496), (612, 496)], outline=DRAFT_INK)
    d.ellipse([536, 480, 552, 496], outline=DRAFT_DARK, width=2)
    d.line([(544, 496), (544, 516)], fill=DRAFT_DARK, width=2)

    # 右下岩石
    d.polygon([(780, 560), (830, 520), (880, 560)], outline=DRAFT_INK)

    # 角落小印章（底稿元素，导出时绝不出现）
    d.rectangle([880, 560, 924, 604], outline=(158, 59, 47), width=3)
    d.line([(890, 572), (914, 572)], fill=(158, 59, 47), width=2)
    d.line([(890, 584), (914, 584)], fill=(158, 59, 47), width=2)
    d.line([(890, 596), (906, 596)], fill=(158, 59, 47), width=2)

    return img


def load_sample_bytes() -> bytes:
    """优先读已提交的资源 PNG；缺失时现场生成（并尝试落盘）。"""
    if SAMPLE_PATH.exists():
        return SAMPLE_PATH.read_bytes()
    img = build_sample_image()
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    img.save(SAMPLE_PATH, format="PNG")
    return SAMPLE_PATH.read_bytes()
