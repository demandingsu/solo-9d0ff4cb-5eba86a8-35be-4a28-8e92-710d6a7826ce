#!/usr/bin/env python3
"""一键播种「贴片」演示底稿（纯标准库，对运行中的服务打 HTTP）。

在已启动的校对台（例如 `docker compose up --build` 后的 http://localhost:8000）上：

1. 创建内置「溪山图」演示底稿；
2. 载入 14 笔配套演示笔迹（含错线/橡皮/补线剧情）；
3. 预览并确认导出一份清稿（贴片的来源 = 本底稿已导出的清稿）；
4. 从清稿框取「小舟+桅杆」矩形 (460,420,200×120)，按原像素 1:1
   贴到画布左下 (120,470)——与原舟（画面中部）构成“同一纹样两处”。

结束后打开 http://localhost:8000/canvas/<id> 即可看到：
笔迹表最后一行是「贴片 200×120」，刷新页面贴片仍在；预览/导出均含贴片。

用法：
    python3 scripts/seed_patch_demo.py [--base-url http://127.0.0.1:8000]
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def call(base: str, method: str, path: str, payload: dict | None = None,
         expect_json: bool = True):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base.rstrip("/") + path, data=data,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
            headers_out = dict(resp.headers)
            if not expect_json:
                return resp.status, headers_out, raw
            return resp.status, headers_out, json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            detail = json.loads(raw.decode("utf-8"))
        except Exception:
            detail = raw.decode("utf-8", "replace")[:500]
        print(f"[seed-patch] 请求失败 {method} {path} -> HTTP {exc.code}: {detail}",
              file=sys.stderr)
        raise SystemExit(1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--rect", default="460,420,200,120",
                    help="源清稿框选矩形 x,y,w,h（原像素）")
    ap.add_argument("--dst", default="120,470",
                    help="贴片左上角落点 x,y（原像素 1:1）")
    args = ap.parse_args()

    rx, ry, rw, rh = (int(v) for v in args.rect.split(","))
    dx, dy = (int(v) for v in args.dst.split(","))

    _st, _h, canvas = call(args.base_url, "POST", "/api/demo-canvas", {})
    cid = canvas["id"]
    print(f"[seed-patch] 已创建演示底稿 #{cid}「{canvas['name']}」"
          f" {canvas['width']}×{canvas['height']}")

    _st, _h, seeded = call(
        args.base_url, "POST", f"/api/canvases/{cid}/seed-demo-strokes", {})
    print(f"[seed-patch] 已载入 {seeded['count']} 笔演示笔迹（rev {seeded['rev']}）")

    _st, headers, _png = call(
        args.base_url, "GET", f"/api/canvases/{cid}/preview.png?t=seed",
        expect_json=False)
    rev = int(headers.get("X-Canvas-Rev", "0"))
    print(f"[seed-patch] 预览清稿 rev={rev}")

    _st, _h, job = call(
        args.base_url, "POST", f"/api/canvases/{cid}/exports",
        {"preview_rev": rev})
    print(f"[seed-patch] 来源清稿已导出：作业 {job['id'][:8]} "
          f"快照 rev {job['snapshot_rev']} -> {job.get('download_url')}")

    _st, _h, patch = call(
        args.base_url, "POST", f"/api/canvases/{cid}/patches",
        {"source_job": job["id"],
         "rect": {"x": rx, "y": ry, "w": rw, "h": rh},
         "dst": {"x": dx, "y": dy}})
    p = patch["patch"]
    print(f"[seed-patch] 贴片已贴入：第 {patch['seq']} 条「贴片」"
          f" 源矩形 ({p['sx']},{p['sy']},{p['w']}×{p['h']}) "
          f"-> 落点 ({p['dx']},{p['dy']})，rev {patch['rev']}")
    print(f"[seed-patch] 打开描线页演示：{args.base_url.rstrip('/')}/canvas/{cid}")
    print("[seed-patch] 可在笔迹表看到「贴片」行；刷新页面贴片仍在；"
          "预览/导出均含贴片；撤片后其余条目按原顺序成图。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
