#!/usr/bin/env python3
"""生成 app/assets/sample_base.png（内置演示底稿）。

用法：python scripts/generate_sample.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.demo_art import SAMPLE_PATH, build_sample_image  # noqa: E402


def main() -> int:
    img = build_sample_image()
    SAMPLE_PATH.parent.mkdir(parents=True, exist_ok=True)
    img.save(SAMPLE_PATH, format="PNG")
    print(f"wrote {SAMPLE_PATH} size={img.size} bytes={SAMPLE_PATH.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
