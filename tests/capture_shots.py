#!/usr/bin/env python3
"""抓取内置演示底稿的网页截图（工作台 + 清稿预览），用于文档与演示证据。

用法：
    python3 tests/capture_shots.py \
        --base-url http://127.0.0.1:8000 \
        --executable-path /tmp/chromium-root/usr/lib/chromium/chromium \
        --canvas-id 1
"""
from __future__ import annotations

import argparse
from pathlib import Path

ART = Path(__file__).resolve().parents[1] / "tests" / "artifacts" / "screenshots"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--executable-path", default=None)
    ap.add_argument("--canvas-id", type=int, default=1)
    args = ap.parse_args()
    ART.mkdir(parents=True, exist_ok=True)

    from playwright.sync_api import sync_playwright

    launch = dict(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
    if args.executable_path:
        launch["executable_path"] = args.executable_path

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.on("dialog", lambda d: d.accept())

        # 首页（带中文字体环境下）
        page.goto(args.base_url + "/", wait_until="networkidle")
        page.screenshot(path=str(ART / "10_home_with_demo.png"), full_page=True)

        # 内置演示底稿工作台
        page.goto(f"{args.base_url}/canvas/{args.canvas_id}", wait_until="networkidle")
        page.wait_for_function(
            "() => document.querySelectorAll('#stroke-tbody tr').length >= 14",
            timeout=15000,
        )
        page.wait_for_timeout(1200)
        page.screenshot(path=str(ART / "11_seeded_workbench.png"), full_page=True)

        # 清稿预览模态（服务端合成、透明棋盘格）
        page.click("#preview-btn")
        page.wait_for_function(
            "() => !document.getElementById('confirm-export').disabled "
            "&& document.getElementById('preview-img').complete",
            timeout=15000,
        )
        page.wait_for_timeout(800)
        page.screenshot(path=str(ART / "12_seeded_preview.png"))

        # 关闭模态后再截一张带导出记录面板的工作台（若该底稿有作业）
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        page.screenshot(path=str(ART / "13_seeded_workbench_closed.png"), full_page=True)

        browser.close()
    print("capture done ->", ART)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
