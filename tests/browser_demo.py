#!/usr/bin/env python3
"""浏览器端到端演示：用 Playwright 驱动真实网页，走完整校对流程并截图取证。

流程
----
1. 首页上传内置演示底稿 sample_base.png → 进入描线页
2. 窗口一：画 5 笔（含一笔描错的斜杂线、一笔橡皮、一笔橡皮后补线）
3. 在笔迹表撤掉第 3 笔（错线），截图
4. 预览清稿，截图（模态 + 棋盘格透明图）
5. 窗口二（新页面）打开同一底稿，在水纹区补一条长墨线
6. 窗口一点确认导出 → 预期 409 退回提示 → 自动重新预览，截图
7. 再次确认 → 成功，下载透明 PNG，像素核验（错线不在、窗口二新线在）
8. 全程截图存入 tests/artifacts/screenshots/

运行：
    python3 tests/browser_demo.py --base-url http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SHOT_DIR = REPO_ROOT / "tests" / "artifacts" / "screenshots"
SHOT_DIR.mkdir(parents=True, exist_ok=True)
EXPORT_DIR = REPO_ROOT / "tests" / "artifacts"


def log(msg: str) -> None:
    print(f"[browser-demo] {msg}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--headless", action="store_true", default=True)
    parser.add_argument("--headed", dest="headless", action="store_false")
    parser.add_argument("--executable-path", default=None,
                        help="使用系统/解压版 Chromium 可执行文件（不依赖 Playwright 自带浏览器）")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log("未安装 playwright，请先 pip install playwright && python -m playwright install chromium")
        return 2

    results: dict = {"screenshots": [], "checks": []}

    def check(name: str, cond: bool, detail: str = "") -> None:
        results["checks"].append({"name": name, "ok": bool(cond), "detail": detail})
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""),
              flush=True)

    with sync_playwright() as p:
        launch_kwargs = dict(
            headless=args.headless,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--force-color-profile=srgb"],
        )
        if args.executable_path:
            launch_kwargs["executable_path"] = args.executable_path
        browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            viewport={"width": 1440, "height": 980},
            accept_downloads=True,
            device_scale_factor=1,
        )
        # 撤笔/清空的原生 confirm 一律自动接受（上下文级，对所有新页面生效）
        context.on("page", lambda pg: pg.on("dialog", lambda d: d.accept()))

        page1 = context.new_page()

        # 1. 首页上传 ------------------------------------------------------- #
        page1.goto(base + "/", wait_until="networkidle")
        page1.screenshot(path=str(SHOT_DIR / "01_index.png"), full_page=True)
        results["screenshots"].append("01_index.png")
        log("首页已打开并截图")

        sample = REPO_ROOT / "app" / "assets" / "sample_base.png"
        page1.set_input_files("#png-file", str(sample))
        page1.fill("input[name='name']", "网页演示 · 溪山图校对")
        page1.click("#upload-btn")
        page1.wait_for_url(re.compile(r"/canvas/\d+"), timeout=15000)
        cid = int(page1.url.rstrip("/").split("/")[-1])
        results["canvas_id"] = cid
        log(f"已创建并进入描线页 canvas_id={cid}")

        page1.wait_for_function(
            "() => { const b=document.getElementById('base-img'); "
            "const c=document.getElementById('ink-canvas'); "
            "return b && b.complete && b.naturalWidth>0 && c.width>0; }",
            timeout=15000,
        )
        page1.wait_for_timeout(800)
        page1.screenshot(path=str(SHOT_DIR / "02_canvas_loaded.png"))
        results["screenshots"].append("02_canvas_loaded.png")

        def canvas_box(page):
            return page.evaluate(
                """() => {
                  const c = document.getElementById('ink-canvas');
                  const r = c.getBoundingClientRect();
                  return {left:r.left, top:r.top, width:r.width, height:r.height,
                          W:c.width, H:c.height};
                }"""
            )

        def to_client(box, x, y):
            return (box["left"] + x * box["width"] / box["W"],
                    box["top"] + y * box["height"] / box["H"])

        def set_width(page, w):
            page.eval_on_selector(
                "#width-range",
                "(el,w)=>{el.value=w; el.dispatchEvent(new Event('input',{bubbles:true}));}",
                w,
            )

        def select_tool(page, tool):
            page.click(f'[data-tool="{tool}"]')
            page.wait_for_timeout(120)

        def select_color(page, color):
            page.click(f'.color-swatch[data-color="{color}"]')
            page.wait_for_timeout(80)

        def draw_polyline(page, points, width=None, tool="ink", color="#1c1a17"):
            if width is not None:
                set_width(page, width)
            select_tool(page, tool)
            if tool == "ink":
                select_color(page, color)
            before = page.locator("#stroke-tbody tr").count()
            box = canvas_box(page)
            x0, y0 = to_client(box, *points[0])
            page.mouse.move(x0, y0)
            page.mouse.down()
            for seg_i in range(len(points) - 1):
                ax, ay = points[seg_i]
                bx, by = points[seg_i + 1]
                steps = 18
                for k in range(1, steps + 1):
                    t = k / steps
                    x = ax + (bx - ax) * t
                    y = ay + (by - ay) * t
                    cx, cy = to_client(box, x, y)
                    page.mouse.move(cx, cy)
                    page.wait_for_timeout(8)
            page.mouse.up()
            # 等待该行出现在笔迹表（POST 落库 + 重绘完成）
            page.wait_for_function(
                f"(n) => document.querySelectorAll('#stroke-tbody tr').length === n",
                arg=before + 1, timeout=10000,
            )
            page.wait_for_timeout(250)

        # 2. 窗口一绘制 5 笔 ------------------------------------------------ #
        log("窗口一绘制：山脊 2 笔交叠 + 错线 + 橡皮 + 补线")
        draw_polyline(page1, [[60, 252], [150, 152], [232, 205]], width=5)
        draw_polyline(page1, [[232, 205], [322, 128], [420, 212]], width=5)
        # 第 3 笔：描错的斜穿杂线（亭台区域）——稍后从笔迹表撤掉
        draw_polyline(page1, [[608, 332], [792, 268]], width=7)
        # 第 4 笔：橡皮，擦第 2 笔山脊中段
        draw_polyline(page1, [[300, 150], [362, 202]], width=18, tool="eraser")
        # 第 5 笔：橡皮之后的补线（重描该段）
        draw_polyline(page1, [[306, 158], [356, 196]], width=5)

        n_rows = page1.locator("#stroke-tbody tr").count()
        check("窗口一画出 5 笔并全部进入笔迹表", n_rows == 5, f"rows={n_rows}")
        page1.screenshot(path=str(SHOT_DIR / "03_window1_five_strokes.png"), full_page=True)
        results["screenshots"].append("03_window1_five_strokes.png")

        # 3. 笔迹表撤掉第 3 笔（错线）-------------------------------------- #
        wrong_row = page1.locator("#stroke-tbody tr").nth(2)
        wrong_badge = wrong_row.locator(".kind-badge").inner_text()
        wrong_row.locator(".delete").click()
        page1.wait_for_function(
            "() => document.querySelectorAll('#stroke-tbody tr').length === 4", timeout=8000
        )
        page1.wait_for_timeout(500)
        n_rows_after = page1.locator("#stroke-tbody tr").count()
        check("在笔迹表撤掉第 3 笔后剩 4 笔", n_rows_after == 4, f"rows={n_rows_after} badge={wrong_badge}")
        page1.screenshot(path=str(SHOT_DIR / "04_after_delete_stroke3.png"), full_page=True)
        results["screenshots"].append("04_after_delete_stroke3.png")

        # 4. 预览清稿 ------------------------------------------------------- #
        page1.click("#preview-btn")
        page1.wait_for_function(
            "() => !document.getElementById('confirm-export').disabled "
            "&& document.getElementById('preview-img').complete",
            timeout=15000,
        )
        page1.wait_for_timeout(600)
        meta1 = page1.locator("#preview-meta").inner_text()
        log("预览元信息：" + meta1.replace("\n", " "))
        rev_preview = int(
            page1.evaluate(
                "() => document.getElementById('preview-meta').textContent.match(/rev\\s*(\\d+)/)[1]"
            )
        )
        check("预览弹窗显示服务端合成版本 rev", rev_preview >= 1, meta1)
        page1.screenshot(path=str(SHOT_DIR / "05_preview_clean.png"))
        results["screenshots"].append("05_preview_clean.png")

        # 5. 窗口二打开同一底稿并补一笔 ------------------------------------- #
        page2 = context.new_page()
        page2.goto(f"{base}/canvas/{cid}", wait_until="networkidle")
        page2.wait_for_function(
            "() => { const b=document.getElementById('base-img'); "
            "return b && b.complete && b.naturalWidth>0; }", timeout=15000)
        page2.wait_for_timeout(600)
        rows2_before = page2.locator("#stroke-tbody tr").count()
        draw_polyline(page2, [[70, 560], [890, 560]], width=6, color="#9e2b25")
        rows2_after = page2.locator("#stroke-tbody tr").count()
        check("窗口二载入同一底稿（含撤笔后的 4 笔）并新增 1 笔",
              rows2_before == 4 and rows2_after == 5,
              f"before={rows2_before} after={rows2_after}")
        page2.screenshot(path=str(SHOT_DIR / "06_window2_adds_stroke.png"), full_page=True)
        results["screenshots"].append("06_window2_adds_stroke.png")

        # 6. 窗口一确认 → 应被 409 退回并提示重看 --------------------------- #
        page1.bring_to_front()
        page1.wait_for_timeout(300)
        page1.click("#confirm-export")
        # 等待最终的“已退回…重新预览”警示横幅（脚本在 409 后自动刷新预览）
        page1.wait_for_selector("#preview-banner.warn", timeout=15000)
        banner_text = page1.locator("#preview-banner").inner_text()
        check("预览后另一窗口增笔：确认被退回并提示重新预览",
              "退回" in banner_text and "重新预览" in banner_text, banner_text[:160])
        page1.wait_for_function(
            "() => !document.getElementById('confirm-export').disabled", timeout=10000)
        meta2 = page1.locator("#preview-meta").inner_text()
        rev_new = int(
            page1.evaluate(
                "() => document.getElementById('preview-meta').textContent.match(/rev\\s*(\\d+)/)[1]"
            )
        )
        check("自动重新预览到新版本（rev 较预览时 +1）", rev_new == rev_preview + 1,
              f"old={rev_preview} new={rev_new}")
        page1.screenshot(path=str(SHOT_DIR / "07_stale_confirm_rejected.png"))
        results["screenshots"].append("07_stale_confirm_rejected.png")

        # 7. 再次确认 → 成功并下载 ------------------------------------------ #
        page1.click("#confirm-export")
        page1.wait_for_selector("#export-download:not([hidden])", timeout=20000)
        page1.wait_for_selector("#preview-banner.success", timeout=10000)
        success_text = page1.locator("#preview-banner").inner_text()
        check("重新预览后确认导出成功（快照受理提示）", "已受理" in success_text, success_text[:160])
        page1.wait_for_timeout(400)
        page1.screenshot(path=str(SHOT_DIR / "08_export_success.png"))
        results["screenshots"].append("08_export_success.png")

        download_path = EXPORT_DIR / "browser_export.png"
        with page1.expect_download(timeout=20000) as dl_info:
            page1.click("#export-download")
        download = dl_info.value
        download.save_as(str(download_path))
        log(f"下载导出文件：{download.suggested_filename} -> {download_path}")

        img = Image.open(download_path).convert("RGBA")
        check("浏览器下载的 PNG 尺寸为 960×640（与底稿一致）", img.size == (960, 640), str(img.size))
        # 窗口二的朱砂长线在 y=560，取中点 (480,560)
        p_new = img.getpixel((480, 560))
        check("导出包含窗口二新补的线（480,560 非透明）", p_new[3] > 120, str(p_new))
        # 被撤的错线中点约 (700,300)，应透明（底稿本身不入图）
        p_wrong = img.getpixel((700, 300))
        check("导出不含已撤掉的错线（700,300 透明）", p_wrong[3] < 60, str(p_wrong))
        # 预览/导出为透明背景：四角应为全透明
        corners = [img.getpixel((2, 2)), img.getpixel((957, 2)),
                   img.getpixel((2, 637)), img.getpixel((957, 637))]
        check("导出四角透明（底稿纸色未入图）", all(c[3] == 0 for c in corners), str(corners))

        # 导出记录面板至少 1 条
        page1.wait_for_function(
            "() => document.querySelectorAll('#jobs-list .job-row').length >= 1", timeout=8000)
        jobs_n = page1.locator("#jobs-list .job-row").count()
        check("右侧导出记录出现作业行", jobs_n >= 1, f"jobs={jobs_n}")
        page1.screenshot(path=str(SHOT_DIR / "09_final_workbench_with_jobs.png"), full_page=True)
        results["screenshots"].append("09_final_workbench_with_jobs.png")

        browser.close()

    out = SHOT_DIR / "browser_demo_result.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(1 for c in results["checks"] if c["ok"])
    total = len(results["checks"])
    print(f"\n[browser-demo] 浏览器演示检查：{passed}/{total} 通过；截图 {SHOT_DIR}", flush=True)
    print(f"[browser-demo] 结果 JSON：{out}", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
