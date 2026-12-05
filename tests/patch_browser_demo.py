#!/usr/bin/env python3
"""贴片功能的真实浏览器端到端演示（Playwright + Chromium）。

在描线页走完整贴片剧情并截图取证：

1. 首页用内置「溪山图」底稿进入描线页，载入 14 笔演示笔迹；
2. 亲手画一条目标墨线 T（稍后作为贴片透明处露出的“原有墨线”）；
3. 预览清稿并确认导出第一份「已导出的清稿」SRC（贴片来源）；
4. 打开「贴片」对话框 → 选 SRC → 在清稿上真实拖框选中小舟/桅杆纹样，
   再用数字框把矩形精确校到 460,420,200×120；
5. 「在画布上点选位置」→ 在画布 (220,530) 处点击（贴片中心），
   200×120 贴片以 1:1 落到左上角 (120,470)，笔迹表出现「贴片」行；
6. 预览显示贴片（元信息含“贴片 1”）并截图；
7. 第二窗口在同一底稿补一条朱砂线 → 窗口一旧 rev 确认被 409 退回、
   自动重新预览（证明“预览后贴入/变动须提示重看”对贴片同样生效）；
8. 再次确认导出并下载 patch_browser_export.png，像素核验贴片纹样、
   透明处露出 T、空白角透明、原舟纹仍在、四角透明；
9. 在笔迹表对贴片行点「撤片」（原生 confirm 自动接受），贴片行消失；
   再用 HTTP 取最新预览核验贴片点变透明、其下 T 保留。

截图：tests/artifacts/screenshots/patch_01..05_*.png
结果：tests/artifacts/screenshots/patch_browser_demo_result.json
下载：tests/artifacts/patch_browser_export.png

运行：
    PYTHONPATH=/tmp/applibs HOME=/tmp/pw-home \
    LD_LIBRARY_PATH=/tmp/chromium-root/usr/lib/x86_64-linux-gnu:... \
    python3 tests/patch_browser_demo.py --base-url http://127.0.0.1:8000 \
      --executable-path /tmp/pw-browsers/chromium-1255/chrome-linux64/chrome
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SHOT_DIR = REPO_ROOT / "tests" / "artifacts" / "screenshots"
SHOT_DIR.mkdir(parents=True, exist_ok=True)
EXPORT_DIR = REPO_ROOT / "tests" / "artifacts"

DEMO_W, DEMO_H = 960, 640
# 与脚本中数字框一致的源矩形 / 点击中心 / 期望左上角
RECT = {"x": 460, "y": 420, "w": 200, "h": 120}
CLICK_CENTER = (220, 530)
EXPECT_DST = {"x": CLICK_CENTER[0] - RECT["w"] // 2,
              "y": CLICK_CENTER[1] - RECT["h"] // 2}  # (120,470)


def log(msg: str) -> None:
    print(f"[patch-browser] {msg}", flush=True)


def http_json(base: str, path: str):
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=30) as r:
        return json.loads(r.read().decode("utf-8")), dict(r.headers)


def http_png(base: str, path: str) -> Image.Image:
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=60) as r:
        return Image.open(__import__("io").BytesIO(r.read())).convert("RGBA")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--headless", action="store_true", default=True)
    parser.add_argument("--headed", dest="headless", action="store_false")
    parser.add_argument("--executable-path", default=None)
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log("未安装 playwright（PYTHONPATH 中需要含 playwright 的 target 目录）")
        return 2

    results: dict = {"screenshots": [], "checks": []}

    def check(name: str, cond: bool, detail: str = "") -> None:
        results["checks"].append({"name": name, "ok": bool(cond), "detail": detail})
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""),
              flush=True)

    with sync_playwright() as p:
        launch_kwargs = dict(
            headless=args.headless,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--force-color-profile=srgb",
                  "--disable-gpu"],
        )
        if args.executable_path:
            launch_kwargs["executable_path"] = args.executable_path
        browser = p.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            viewport={"width": 1440, "height": 980},
            accept_downloads=True,
            device_scale_factor=1,
        )
        page1 = context.new_page()
        page1.on("dialog", lambda d: d.accept())
        page1.on("console", lambda m: log(f"[page1-console:{m.type}] {m.text[:180]}")
                 if m.type == "error" else None)

        # 1. 首页创建内置演示底稿 ------------------------------------------- #
        page1.goto(base + "/", wait_until="networkidle")
        page1.click("#demo-btn")
        page1.wait_for_url(re.compile(r"/canvas/\d+"), timeout=15000)
        cid = int(page1.url.rstrip("/").split("/")[-1])
        results["canvas_id"] = cid
        log(f"进入演示描线页 canvas_id={cid}")
        page1.wait_for_function(
            "() => { const b=document.getElementById('base-img'); "
            "const c=document.getElementById('ink-canvas'); "
            "return b && b.complete && b.naturalWidth>0 && c.width>0; }",
            timeout=15000,
        )
        page1.wait_for_timeout(600)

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
                "(el,w)=>{el.value=w; el.dispatchEvent(new Event('input',{bubbles:true}));}", w)

        def select_tool(page, tool):
            page.click(f'[data-tool="{tool}"]')
            page.wait_for_timeout(100)

        def draw_polyline(page, points, width=4, color="#1c1a17", tool="ink"):
            if width is not None:
                set_width(page, width)
            select_tool(page, tool)
            if tool == "ink":
                page.click(f'.color-swatch[data-color="{color}"]')
                page.wait_for_timeout(60)
            before = page.locator("#stroke-tbody tr").count()
            box = canvas_box(page)
            x0, y0 = to_client(box, *points[0])
            page.mouse.move(x0, y0)
            page.mouse.down()
            for i in range(len(points) - 1):
                ax, ay = points[i]
                bx, by = points[i + 1]
                for k in range(1, 15):
                    t = k / 14
                    cx, cy = to_client(box, ax + (bx - ax) * t, ay + (by - ay) * t)
                    page.mouse.move(cx, cy)
                    page.wait_for_timeout(6)
            page.mouse.up()
            page.wait_for_function(
                f"(n) => document.querySelectorAll('#stroke-tbody tr').length === n",
                arg=before + 1, timeout=10000,
            )
            page.wait_for_timeout(200)

        # 2. 载入 14 笔演示笔迹 ------------------------------------------------ #
        page1.click("#seed-btn")
        page1.wait_for_function(
            "() => document.querySelectorAll('#stroke-tbody tr').length === 14", timeout=20000)
        page1.wait_for_timeout(500)
        check("载入内置演示笔迹后笔迹表 14 行",
              page1.locator("#stroke-tbody tr").count() == 14)

        # 目标墨线 T：稍后贴片透明处应露出它（y=560 横贯贴片落点中部）
        draw_polyline(page1, [[100, 560], [340, 560]], width=6, color="#1c1a17")
        check("亲手画目标墨线 T 后表中 15 行",
              page1.locator("#stroke-tbody tr").count() == 15)

        # 3. 预览 + 确认导出 SRC（贴片来源“已导出的清稿”） -------------------- #
        page1.click("#preview-btn")
        page1.wait_for_function(
            "() => !document.getElementById('confirm-export').disabled "
            "&& document.getElementById('preview-img').complete", timeout=15000)
        page1.wait_for_timeout(500)
        meta0 = page1.locator("#preview-meta").inner_text()
        check("首次预览元信息含 rev 与条目数", "rev" in meta0 and "15" in meta0, meta0.replace("\n", " "))
        page1.click("#confirm-export")
        page1.wait_for_selector("#export-download:not([hidden])", timeout=20000)
        page1.wait_for_selector("#preview-banner.success", timeout=10000)
        check("第一份清稿确认导出成功（贴片来源就绪）",
              "已受理" in page1.locator("#preview-banner").inner_text())
        page1.click("#modal-close")
        page1.wait_for_selector("#preview-modal", state="hidden")
        page1.wait_for_timeout(300)

        jobs, _ = http_json(base, f"/api/canvases/{cid}/exports")
        src_jobs = [j for j in jobs if j["status"] == "done" and j.get("download_url")]
        check("导出记录接口至少有 1 份 done 清稿可供框取", len(src_jobs) >= 1, f"jobs={len(jobs)}")
        src_job_id = src_jobs[0]["id"]

        # 4. 打开贴片对话框，选来源，真实拖框 + 精确校正矩形 -------------------- #
        page1.click("#tool-patch")
        page1.wait_for_selector("#patch-modal:not([hidden])", timeout=8000)
        page1.wait_for_function(
            "() => document.querySelectorAll('#patch-source-list .patch-source-card').length >= 1",
            timeout=10000)
        page1.locator(".patch-source-card").first.click()
        page1.wait_for_function(
            "() => document.getElementById('crop-canvas').width > 100", timeout=10000)
        page1.wait_for_timeout(400)

        cbox = page1.locator("#crop-canvas").bounding_box()

        def crop_client(nx, ny):
            return (cbox["x"] + nx / DEMO_W * cbox["width"],
                    cbox["y"] + ny / DEMO_H * cbox["height"])

        # 真实鼠标拖框：从 (460,420) 拖到 (660,540)（舟+桅杆区域）
        sx, sy = crop_client(RECT["x"], RECT["y"])
        ex, ey = crop_client(RECT["x"] + RECT["w"], RECT["y"] + RECT["h"])
        page1.mouse.move(sx, sy)
        page1.mouse.down()
        for k in range(1, 16):
            t = k / 15
            page1.mouse.move(sx + (ex - sx) * t, sy + (ey - sy) * t)
            page1.wait_for_timeout(10)
        page1.mouse.up()
        page1.wait_for_timeout(300)
        # 数字框精确校正到设计矩形（拖框用于演示框取，数字输入保证像素级可核验）
        page1.fill("#crop-x", str(RECT["x"]))
        page1.fill("#crop-y", str(RECT["y"]))
        page1.fill("#crop-w", str(RECT["w"]))
        page1.fill("#crop-h", str(RECT["h"]))
        page1.wait_for_timeout(200)
        crop_vals = {k: page1.input_value(f"#crop-{k}") for k in ("x", "y", "w", "h")}
        check("拖框+数字校正后源矩形为 460,420,200×120",
              crop_vals == {"x": "460", "y": "420", "w": "200", "h": "120"}, str(crop_vals))
        readout = page1.locator("#crop-readout").inner_text()
        check("矩形读数提示 1:1 不缩放", "200×120" in readout and "1:1" in readout, readout)
        page1.locator(".modal-patch").screenshot(
            path=str(SHOT_DIR / "patch_01_crop_dialog.png"))
        results["screenshots"].append("patch_01_crop_dialog.png")
        log("贴片对话框框取矩形截图已保存")

        # 5. 点选位置：进入落点模式，在画布中心 (220,530) 点击（贴片中心） ------ #
        page1.click("#pick-position-btn")
        page1.wait_for_selector("#patch-modal", state="hidden", timeout=8000)
        page1.wait_for_timeout(300)
        box = canvas_box(page1)
        cx, cy = to_client(box, *CLICK_CENTER)
        page1.mouse.click(cx, cy)
        page1.wait_for_function(
            "() => document.querySelectorAll('#stroke-tbody .kind-badge.patch').length === 1",
            timeout=15000)
        page1.wait_for_function(
            "() => document.querySelectorAll('#stroke-tbody tr').length === 16", timeout=8000)
        page1.wait_for_timeout(800)  # 等裁片图片加载与重绘
        patch_rows = page1.locator("#stroke-tbody tr:has(.kind-badge.patch)")
        patch_text = patch_rows.first.inner_text()
        check("笔迹表单独列出 1 行「贴片」（共 16 条）",
              patch_rows.count() == 1 and "贴片" in patch_text and "200×120" in patch_text,
              patch_text.replace("\n", " "))
        page1.screenshot(path=str(SHOT_DIR / "patch_02_placed_workbench.png"), full_page=True)
        results["screenshots"].append("patch_02_placed_workbench.png")

        # 从服务端取贴片描述，供像素核验
        detail, _ = http_json(base, f"/api/canvases/{cid}")
        patch_desc = next(s["patch"] for s in detail["strokes"] if s["kind"] == "patch")
        results["patch_desc"] = patch_desc
        check("服务端贴片描述落点为期望 (120,470)、尺寸 200×120",
              patch_desc["dx"] == EXPECT_DST["x"] and patch_desc["dy"] == EXPECT_DST["y"]
              and patch_desc["w"] == 200 and patch_desc["h"] == 120, str(patch_desc))

        # 6. 预览必须显示贴片 --------------------------------------------------- #
        page1.click("#preview-btn")
        page1.wait_for_function(
            "() => !document.getElementById('confirm-export').disabled "
            "&& document.getElementById('preview-img').complete", timeout=15000)
        page1.wait_for_function(
            "() => document.getElementById('preview-meta').textContent.includes('贴片 1')",
            timeout=10000)
        meta_p = page1.locator("#preview-meta").inner_text()
        check("预览元信息显示含贴片 1 块", "贴片 <b>1</b>" in page1.locator("#preview-meta").inner_html()
              or "贴片 1" in meta_p, meta_p.replace("\n", " "))
        page1.wait_for_timeout(500)
        page1.screenshot(path=str(SHOT_DIR / "patch_03_preview_with_patch.png"))
        results["screenshots"].append("patch_03_preview_with_patch.png")
        rev_with_patch = int(page1.evaluate(
            "() => document.getElementById('preview-meta').textContent.match(/rev\\s*(\\d+)/)[1]"))
        results["rev_with_patch"] = rev_with_patch
        log(f"含贴片预览 rev={rev_with_patch}")

        # 7. 第二窗口补一条朱砂线 → 窗口一确认被 409 退回并自动重看 ------------- #
        page2 = context.new_page()
        page2.on("dialog", lambda d: d.accept())
        page2.goto(f"{base}/canvas/{cid}", wait_until="networkidle")
        page2.wait_for_function(
            "() => { const b=document.getElementById('base-img'); "
            "return b && b.complete && b.naturalWidth>0; }", timeout=15000)
        page2.wait_for_function(
            "() => document.querySelectorAll('#stroke-tbody tr').length === 16", timeout=10000)
        draw_polyline(page2, [[60, 600], [200, 600]], width=6, color="#9e2b25")
        check("第二窗口载入同一底稿（16 条）并补朱砂线 → 17 条",
              page2.locator("#stroke-tbody tr").count() == 17)
        page2.screenshot(path=str(SHOT_DIR / "patch_04_window2_adds_line.png"), full_page=True)
        results["screenshots"].append("patch_04_window2_adds_line.png")

        page1.bring_to_front()
        page1.wait_for_timeout(300)
        page1.click("#confirm-export")
        page1.wait_for_selector("#preview-banner.warn", timeout=15000)
        banner_text = page1.locator("#preview-banner").inner_text()
        check("预览后画面变动（另一窗口增线）：确认被退回并提示重新预览",
              "退回" in banner_text and "重新预览" in banner_text, banner_text[:180])
        page1.wait_for_function(
            "() => !document.getElementById('confirm-export').disabled", timeout=10000)
        rev_new = int(page1.evaluate(
            "() => document.getElementById('preview-meta').textContent.match(/rev\\s*(\\d+)/)[1]"))
        check("自动重新预览到新版本（rev +1）", rev_new == rev_with_patch + 1,
              f"old={rev_with_patch} new={rev_new}")
        page1.screenshot(path=str(SHOT_DIR / "patch_05_stale_rejected.png"))
        results["screenshots"].append("patch_05_stale_rejected.png")

        # 8. 再次确认 → 成功 → 下载并像素核验 --------------------------------- #
        page1.click("#confirm-export")
        page1.wait_for_selector("#export-download:not([hidden])", timeout=20000)
        page1.wait_for_selector("#preview-banner.success", timeout=10000)
        ok_text = page1.locator("#preview-banner").inner_text()
        check("重新预览后确认导出成功（贴片按确认画面出图）", "已受理" in ok_text, ok_text[:180])
        page1.wait_for_timeout(400)
        page1.screenshot(path=str(SHOT_DIR / "patch_06_export_success.png"))
        results["screenshots"].append("patch_06_export_success.png")

        download_path = EXPORT_DIR / "patch_browser_export.png"
        with page1.expect_download(timeout=20000) as dl_info:
            page1.click("#export-download")
        download = dl_info.value
        download.save_as(str(download_path))
        log(f"下载导出：{download.suggested_filename} -> {download_path}")

        img = Image.open(download_path).convert("RGBA")
        check("浏览器下载 PNG 尺寸 960×640", img.size == (DEMO_W, DEMO_H), str(img.size))
        corners = [img.getpixel((2, 2)), img.getpixel((957, 2)),
                   img.getpixel((2, 637)), img.getpixel((957, 637))]
        check("导出四角全透明（底稿不入图）", all(c[3] == 0 for c in corners), str(corners))

        dx, dy = patch_desc["dx"], patch_desc["dy"]
        # 源矩形 (460,420,200×120) 内：桅杆中段相对 (100,40) = 源 (560,460)
        p_mast = img.getpixel((dx + 100, dy + 40))
        # 舟底横段相对 (100,106) = 源 (560,526)
        p_hull = img.getpixel((dx + 100, dy + 106))
        # 贴片内透明点相对 (130,90) = 源 (590,510)，落点 (250,560) 正好压在 T 线上
        p_reveal = img.getpixel((250, 560))
        # 贴片空白角相对 (10,10) = 源 (470,430)，落点 (130,480) 下无旧墨
        p_blank = img.getpixel((dx + 10, dy + 10))
        # 原舟/桅杆在底稿原位置仍在
        p_orig = img.getpixel((560, 460))

        def dark(p):
            return p[3] >= 170 and max(p[0], p[1], p[2]) <= 120

        def clear(p):
            return p[3] <= 50

        check("导出含贴片桅杆副本 (220,510) 为墨", dark(p_mast), str(p_mast))
        check("导出含贴片舟底副本 (220,576) 为墨", dark(p_hull), str(p_hull))
        check("贴片透明处露出原有墨线 T (250,560) 为墨", dark(p_reveal), str(p_reveal))
        check("贴片空白角 (130,480) 透明（无杂色）", clear(p_blank), str(p_blank))
        check("原始小舟桅杆 (560,460) 仍在", dark(p_orig), str(p_orig))
        results["pixel"] = {
            "mast_copy": list(p_mast), "hull_copy": list(p_hull),
            "reveal_T": list(p_reveal), "blank_corner": list(p_blank),
            "original_boat": list(p_orig),
        }

        # 9. UI 撤片 ----------------------------------------------------------- #
        page1.click("#modal-close")
        page1.wait_for_selector("#preview-modal", state="hidden")
        page1.wait_for_timeout(300)
        patch_row = page1.locator("#stroke-tbody tr:has(.kind-badge.patch)")
        check("撤片前表中贴片行可定位", patch_row.count() == 1)
        patch_row.locator(".delete").click()  # confirm 已由 dialog handler 自动接受
        page1.wait_for_function(
            "() => document.querySelectorAll('#stroke-tbody .kind-badge.patch').length === 0",
            timeout=8000)
        page1.wait_for_function(
            "() => document.querySelectorAll('#stroke-tbody tr').length === 15", timeout=8000)
        page1.wait_for_timeout(600)
        page1.screenshot(path=str(SHOT_DIR / "patch_07_after_remove_patch.png"), full_page=True)
        results["screenshots"].append("patch_07_after_remove_patch.png")
        check("笔迹表撤掉贴片后贴片行消失（剩 15 条本地条目）",
              page1.locator("#stroke-tbody .kind-badge.patch").count() == 0)

        # 服务端最新预览复核：贴片点消失、其下 T 保留
        img_after = http_png(base, f"/api/canvases/{cid}/preview.png?t={time.time()}")
        q_mast = img_after.getpixel((dx + 100, dy + 40))
        q_T = img_after.getpixel((250, 560))
        q_orig = img_after.getpixel((560, 460))
        check("撤片后服务端预览：贴片桅杆点 (220,510) 透明", clear(q_mast), str(q_mast))
        check("撤片后服务端预览：原墨线 T (250,560) 保留为墨", dark(q_T), str(q_T))
        check("撤片后服务端预览：原舟纹 (560,460) 保留", dark(q_orig), str(q_orig))

        browser.close()

    out = SHOT_DIR / "patch_browser_demo_result.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(1 for c in results["checks"] if c["ok"])
    total = len(results["checks"])
    print(f"\n[patch-browser] 贴片浏览器演示检查：{passed}/{total} 通过；截图 {SHOT_DIR}/patch_*.png",
          flush=True)
    print(f"[patch-browser] 结果 JSON：{out}", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
