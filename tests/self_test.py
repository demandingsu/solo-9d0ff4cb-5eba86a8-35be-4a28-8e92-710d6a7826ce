#!/usr/bin/env python3
"""端到端自测：直接对运行中的 Flask 服务打 HTTP 请求，并用 Pillow 做像素断言。

两种运行方式
------------
1. 自带临时 SQLite 启动服务（默认）：
       HOME=/tmp/gusu-home python3 tests/self_test.py
2.  against 已启动的服务（例如 docker compose 或本地 8000）：
       python3 tests/self_test.py --base-url http://127.0.0.1:8000

覆盖点
------
* PNG 上传校验、页面可访问、健康检查
* 交叠笔迹（墨线×墨线）、橡皮只擦之前的墨线、橡皮之后补的墨线保留
* 从笔迹表撤掉任意一笔（含错墨线 / 橡皮笔），其余笔按顺序成图
* 预览 rev → 预览后增笔/撤笔 → 确认 409 退回 → 重新预览 → 确认成功
* 导出快照隔离：受理后另一窗口增笔，旧作业 PNG 不含新笔；新预览含新笔
* 8 轮两线程并发「确认导出 vs 增笔」竞态，验证不变量
* 直接审计 SQLite：export_jobs.snapshot_json 与 strokes 表
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_DIR = REPO_ROOT / "tests" / "artifacts"
ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    CHECKS.append((name, bool(cond), detail))
    flag = "PASS" if cond else "FAIL"
    print(f"  [{flag}] {name}" + (f" — {detail}" if detail and not cond else ""))
    return bool(cond)


# --------------------------------------------------------------------------- #
# HTTP 辅助
# --------------------------------------------------------------------------- #
def http_request(base: str, method: str, path: str, body: bytes | None = None,
                headers: dict | None = None, timeout: int = 60):
    url = base.rstrip("/") + path
    hdr = dict(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdr, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read()


def json_call(base: str, method: str, path: str, payload: dict | None = None):
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, hdrs, raw = http_request(base, method, path, body, headers)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        data = None
    return status, hdrs, data, raw


def upload_png(base: str, png_path: Path, name: str) -> dict:
    boundary = "----gususelftest" + uuid.uuid4().hex
    file_bytes = png_path.read_bytes()
    chunks = [
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="name"\r\n\r\n{name}\r\n'.encode("utf-8"),
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="image"; filename="base.png"\r\n'.encode(),
        b"Content-Type: image/png\r\n\r\n",
        file_bytes,
        b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    status, _hdrs, raw = http_request(
        base, "POST", "/api/canvases", b"".join(chunks),
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    data = json.loads(raw.decode())
    assert status == 201, f"upload failed {status}: {raw[:300]!r}"
    return data


def download_png(base: str, path: str) -> Image.Image:
    _status, _hdrs, raw = http_request(base, "GET", path)
    return Image.open(io.BytesIO(raw)).convert("RGBA")


def preview_png(base: str, cid: int):
    status, headers, raw = http_request(base, "GET", f"/api/canvases/{cid}/preview.png?t={time.time()}")
    assert status == 200, f"preview failed {status}"
    img = Image.open(io.BytesIO(raw)).convert("RGBA")
    return img, int(headers.get("X-Canvas-Rev", "-1"))


def add_stroke(base: str, cid: int, kind: str, points, width, color="#1c1a17") -> dict:
    status, _h, data, _raw = json_call(
        base, "POST", f"/api/canvases/{cid}/strokes",
        {"kind": kind, "points": points, "width": width, "color": color},
    )
    assert status == 201, f"add stroke failed {status}: {data}"
    return data


# --------------------------------------------------------------------------- #
# 像素断言辅助
# --------------------------------------------------------------------------- #
def px(img: Image.Image, x: int, y: int):
    return img.getpixel((x, y))


def is_dark(p) -> bool:
    return p[3] >= 170 and max(p[0], p[1], p[2]) <= 120


def is_clear(p) -> bool:
    return p[3] <= 50


def save(img: Image.Image, name: str) -> Path:
    path = ARTIFACT_DIR / name
    img.save(path, format="PNG")
    return path


def make_base(path: Path, w: int, h: int, paper=(238, 226, 196)) -> Path:
    im = Image.new("RGB", (w, h), paper)
    d = ImageDraw.Draw(im)
    d.rectangle([10, 10, w - 11, h - 11], outline=(120, 100, 70), width=2)
    d.ellipse([w - 90, 24, w - 30, 84], outline=(150, 60, 50), width=3)  # 红色印章
    d.line([(30, h - 40), (w - 30, h - 40)], fill=(90, 80, 60), width=2)
    im.save(path, format="PNG")
    return path


def no_base_colors(img: Image.Image) -> bool:
    """导出图中不应出现底稿的纸色/暖色：任何不透明像素都应是深色笔迹。"""
    for r, g, b, a in img.getdata():
        if a > 20 and (r > 150 or g > 140):
            return False
    return True


# --------------------------------------------------------------------------- #
# 服务进程管理
# --------------------------------------------------------------------------- #
def wait_health(base: str, timeout: float = 45.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, _h, raw = http_request(base, "GET", "/healthz", timeout=5)
            if status == 200 and json.loads(raw).get("ok"):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def find_free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# --------------------------------------------------------------------------- #
# 主测试流程
# --------------------------------------------------------------------------- #
def run(base: str, spawned: dict | None):
    print(f"\n=== 自测目标：{base} ===")

    # 0. 健康检查与页面
    status, _h, raw = http_request(base, "GET", "/healthz")
    check("健康检查 /healthz 返回 200 且 ok=true",
          status == 200 and json.loads(raw).get("ok") is True, f"status={status} raw={raw[:120]!r}")

    status, _h, raw = http_request(base, "GET", "/")
    html = raw.decode("utf-8", "replace")
    check("首页可访问且含上传入口", status == 200 and "古籍插图描线校对台" in html and 'id="upload-form"' in html)

    base_png = make_base(ARTIFACT_DIR / "selftest_base_480x320.png", 480, 320)
    c1 = upload_png(base, base_png, "交叠与橡皮语义自测底稿")
    cid = c1["id"]
    check("上传 PNG 创建底稿成功（201，尺寸 480×320）",
          c1.get("width") == 480 and c1.get("height") == 320 and c1.get("rev") == 0,
          str(c1))

    status, _h, raw = http_request(base, "GET", f"/canvas/{cid}")
    page = raw.decode("utf-8", "replace")
    check("描线页含笔迹表/预览按钮/画布与 CANVAS_ID",
          status == 200 and "笔迹表" in page and "预览清稿" in page
          and f"window.CANVAS_ID = {cid}" in page and 'id="ink-canvas"' in page)

    # 非 PNG 上传应被拒
    fake = ARTIFACT_DIR / "notpng.txt"
    fake.write_text("this is not a png", encoding="utf-8")
    boundary = "----b" + uuid.uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"x.png\"\r\n"
        f"Content-Type: image/png\r\n\r\n".encode() + fake.read_bytes() +
        f"\r\n--{boundary}--\r\n".encode()
    )
    st, _h, raw = http_request(base, "POST", "/api/canvases", body,
                               {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    check("伪装 PNG 的文本文件被拒绝（400 bad_png）", st == 400 and b"bad_png" in raw, f"status={st}")

    # 非法笔迹
    st, _h, data, _ = json_call(base, "POST", f"/api/canvases/{cid}/strokes",
                                {"kind": "pencil", "points": [[0, 0]]})
    check("非法 kind 被拒绝（400）", st == 400 and data.get("error") == "bad_kind", str(data))
    st, _h, data, _ = json_call(base, "POST", f"/api/canvases/{cid}/strokes",
                                {"kind": "ink", "points": []})
    check("空点列笔迹被拒绝（400）", st == 400 and data.get("error") == "bad_stroke", str(data))

    # 1. 构造关键顺序：A 错墨横線 / B 交叠竖线 / E 橡皮 / C 橡皮之后的补线
    A = add_stroke(base, cid, "ink", [[30, 90], [450, 90]], 8)
    B = add_stroke(base, cid, "ink", [[240, 30], [240, 290]], 8)
    E = add_stroke(base, cid, "eraser", [[180, 90], [300, 90]], 22)
    C = add_stroke(base, cid, "ink", [[175, 96], [305, 96]], 6)
    check("四笔写入后 rev=4", C.get("rev") == 4, f"rev={C.get('rev')}")

    img_all, rev_all = preview_png(base, cid)
    save(img_all, "01_preview_A_B_E_C.png")
    check("预览头返回 X-Canvas-Rev=4", rev_all == 4, f"rev={rev_all}")

    check("交叠：A 左段（橡皮之外）仍为墨", is_dark(px(img_all, 90, 90)), str(px(img_all, 90, 90)))
    check("交叠：A 右段（橡皮之外）仍为墨", is_dark(px(img_all, 400, 90)), str(px(img_all, 400, 90)))
    check("交叠：B 竖线在橡皮上方仍为墨", is_dark(px(img_all, 240, 50)), str(px(img_all, 240, 50)))
    check("交叠：B 竖线在橡皮下方仍为墨", is_dark(px(img_all, 240, 200)), str(px(img_all, 240, 200)))
    check("橡皮语义：E 走廊内 A/B 被擦净 (240,90) 透明", is_clear(px(img_all, 240, 90)), str(px(img_all, 240, 90)))
    check("橡皮之后的补线 C 保留 (240,96) 为墨", is_dark(px(img_all, 240, 96)), str(px(img_all, 240, 96)))
    check("底稿颜色不入图（无纸色/暖色像素）", no_base_colors(img_all))
    check("预览图为 RGBA 且尺寸=底稿 480×320", img_all.mode == "RGBA" and img_all.size == (480, 320))

    # 2. 从笔迹表撤掉任意一笔——撤掉“描错的 A”
    st, _h, data, _ = json_call(base, "DELETE", f"/api/canvases/{cid}/strokes/{A['id']}")
    check("删除任意笔迹 A 返回 200 且 rev=5", st == 200 and data.get("rev") == 5, f"st={st} data={data}")

    st, _h, detail, _ = json_call(base, "GET", f"/api/canvases/{cid}")
    kinds = [(s["seq"], s["kind"]) for s in detail["strokes"]]
    check("删除后剩余笔迹按原 seq 顺序为 B(ink,2)/E(eraser,3)/C(ink,4)",
          kinds == [(2, "ink"), (3, "eraser"), (4, "ink")], str(kinds))

    img_del, rev_del = preview_png(base, cid)
    save(img_del, "02_after_delete_wrong_A.png")
    check("撤掉 A 后：原 A 左段 (90,90) 变透明", is_clear(px(img_del, 90, 90)), str(px(img_del, 90, 90)))
    check("撤掉 A 后：原 A 右段 (400,90) 变透明", is_clear(px(img_del, 400, 90)), str(px(img_del, 400, 90)))
    check("撤掉 A 后：交叠竖线 B 上段保留", is_dark(px(img_del, 240, 50)), str(px(img_del, 240, 50)))
    check("撤掉 A 后：交叠竖线 B 下段保留", is_dark(px(img_del, 240, 200)), str(px(img_del, 240, 200)))
    check("撤掉 A 后：后来补的 C 仍保留", is_dark(px(img_del, 240, 96)), str(px(img_del, 240, 96)))

    # 3. 预览 rev=5 后立即确认导出 → 成功（快照 B/E/C）
    st, _h, job1, _ = json_call(base, "POST", f"/api/canvases/{cid}/exports",
                                {"preview_rev": rev_del})
    check("rev 匹配时确认导出 201", st == 201 and job1.get("status") == "done", f"st={st} job={job1}")
    check("作业记录 snapshot_rev=5 且提供下载地址",
          job1.get("snapshot_rev") == 5 and bool(job1.get("download_url")), str(job1))
    job1_png = download_png(base, job1["download_url"])
    save(job1_png, "03_export_J1_rev5_BEC.png")
    check("J1 导出像素与撤笔后预览一致（C 在、A 不在）",
          is_dark(px(job1_png, 240, 96)) and is_clear(px(job1_png, 90, 90))
          and is_dark(px(job1_png, 240, 200)))

    # 4. 另一窗口继续描 D（rev6）；旧作业 J1 必须仍是确认时画面
    D = add_stroke(base, cid, "ink", [[20, 280], [460, 280]], 5)
    check("窗口二增笔 D 后 rev=6", D.get("rev") == 6, f"rev={D.get('rev')}")

    j1_again = download_png(base, f"/api/exports/{job1['id']}/png")
    save(j1_again, "04_J1_snapshot_isolated_after_D.png")
    # D 横线 y=280 与快照内 B 竖线（x=240，止于 y=290）相交，故取不与任何旧笔相交的 (120,280)
    check("两窗口：受理后的 J1 不含窗口二新笔 D（120,280 透明）",
          is_clear(px(j1_again, 120, 280)), str(px(j1_again, 120, 280)))

    img_rev6, rev6 = preview_png(base, cid)
    save(img_rev6, "05_current_preview_rev6_includes_D.png")
    check("两窗口：当前预览 rev6 含新笔 D（120,280 为墨）",
          rev6 == 6 and is_dark(px(img_rev6, 120, 280)), f"rev={rev6} px={px(img_rev6, 120, 280)}")

    # 5. 预览后再增笔 G → 用旧 rev6 确认必须被退回 409
    G = add_stroke(base, cid, "ink", [[40, 40], [120, 40]], 4)
    check("再增笔 G 后 rev=7", G.get("rev") == 7, f"rev={G.get('rev')}")
    st, _h, stale, _ = json_call(base, "POST", f"/api/canvases/{cid}/exports",
                                 {"preview_rev": 6})
    check("预览后增笔：旧 rev 确认被退回 409 stale_preview",
          st == 409 and stale.get("error") == "stale_preview" and stale.get("current_rev") == 7,
          f"st={st} data={stale}")

    st, _h, no_rev, _ = json_call(base, "POST", f"/api/canvases/{cid}/exports", {})
    check("缺少 preview_rev 返回 400", st == 400, f"st={st}")

    img_rev7, rev7 = preview_png(base, cid)
    check("重新预览得到 rev7", rev7 == 7, f"rev={rev7}")
    st, _h, job2, _ = json_call(base, "POST", f"/api/canvases/{cid}/exports",
                                {"preview_rev": rev7})
    check("重新预览后确认导出 201", st == 201 and job2.get("status") == "done", f"st={st} job={job2}")
    job2_png = download_png(base, job2["download_url"])
    save(job2_png, "06_export_J2_rev7_all.png")
    check("J2 含 G（80,40）与 D（120,280）与 C（240,96）",
          is_dark(px(job2_png, 80, 40)) and is_dark(px(job2_png, 120, 280))
          and is_dark(px(job2_png, 240, 96)),
          f"G={px(job2_png,80,40)} D={px(job2_png,120,280)} C={px(job2_png,240,96)}")

    st, _h, jobs, _ = json_call(base, "GET", f"/api/canvases/{cid}/exports")
    check("导出记录列表包含 J1/J2（至少 2 条，新的在前）",
          st == 200 and len(jobs) >= 2 and jobs[0]["id"] == job2["id"], f"count={len(jobs) if isinstance(jobs, list) else jobs}")

    st, _h, _d, _ = json_call(base, "GET", "/api/exports/does-not-exist/png")
    check("不存在的作业下载返回 404", st == 404, f"st={st}")
    st, _h, _d, _ = json_call(base, "DELETE", f"/api/canvases/{cid}/strokes/999999")
    check("删除不存在的笔迹返回 404", st == 404, f"st={st}")

    # 6. 撤掉橡皮笔本身 → 被擦的墨线恢复（证明任意一笔都可撤，重绘按序）
    base2 = make_base(ARTIFACT_DIR / "selftest_base_300x200.png", 300, 200,
                       paper=(245, 240, 228))
    c2 = upload_png(base, base2, "撤橡皮恢复测试")
    cid2 = c2["id"]
    L = add_stroke(base, cid2, "ink", [[20, 100], [280, 100]], 10)
    Z = add_stroke(base, cid2, "eraser", [[100, 100], [200, 100]], 24)
    img_ez, rev_ez = preview_png(base, cid2)
    save(img_ez, "07_eraser_present_gap.png")
    check("橡皮生效：中段 (150,100) 透明", is_clear(px(img_ez, 150, 100)), str(px(img_ez, 150, 100)))
    check("橡皮之外：左段 (60,100) 墨、右段 (240,100) 墨",
          is_dark(px(img_ez, 60, 100)) and is_dark(px(img_ez, 240, 100)))
    st, _h, data, _ = json_call(base, "DELETE", f"/api/canvases/{cid2}/strokes/{Z['id']}")
    check("撤掉橡皮笔 200", st == 200 and data.get("rev") == 3, f"st={st} data={data}")
    img_ez2, rev_ez2 = preview_png(base, cid2)
    save(img_ez2, "08_eraser_deleted_line_restored.png")
    check("撤橡皮后：整条墨线恢复，中段 (150,100) 重新为墨",
          rev_ez2 == 3 and is_dark(px(img_ez2, 150, 100)), str(px(img_ez2, 150, 100)))
    st, _h, detail2, _ = json_call(base, "GET", f"/api/canvases/{cid2}")
    check("撤橡皮后笔迹表只剩 L", [s["id"] for s in detail2["strokes"]] == [L["id"]],
          str([(s["id"], s["kind"]) for s in detail2["strokes"]]))

    # 7. 并发竞态：8 轮「确认导出(持旧 rev)」vs「另一窗口增笔」
    print("\n  -- 两线程并发竞态（8 轮）--")
    c3 = upload_png(base, base_png, "并发两窗口测试")
    cid3 = c3["id"]
    add_stroke(base, cid3, "ink", [[20, 50], [460, 50]], 4)
    add_stroke(base, cid3, "ink", [[20, 80], [460, 80]], 4)
    race_success = 0
    race_rejected = 0
    for i in range(8):
        _img, r = preview_png(base, cid3)
        x_marker = 60 + i * 50
        y_marker = 280
        barrier = threading.Barrier(2)
        outcome: dict = {}

        def exporter():
            barrier.wait()
            st_e, _h_e, job_e, raw_e = json_call(
                base, "POST", f"/api/canvases/{cid3}/exports", {"preview_rev": r})
            outcome["export_status"] = st_e
            outcome["export_job"] = job_e
            outcome["export_raw"] = raw_e

        def tracer():
            barrier.wait()
            t = add_stroke(base, cid3, "ink", [[x_marker, y_marker]], 8)
            outcome["tracer_rev"] = t.get("rev")

        t1 = threading.Thread(target=exporter)
        t2 = threading.Thread(target=tracer)
        t1.start(); t2.start(); t1.join(); t2.join()

        est = outcome.get("export_status")
        if est == 409:
            race_rejected += 1
            check(f"轮 {i+1}: 增笔先提交 → 导出 409 退回（正确）",
                  outcome.get("export_job", {}).get("error") == "stale_preview",
                  str(outcome.get("export_job")))
        elif est == 201:
            race_success += 1
            job_e = outcome["export_job"]
            png_e = download_png(base, job_e["download_url"])
            marker = px(png_e, x_marker, y_marker)
            check(f"轮 {i+1}: 导出先受理 → 快照不含本轮新点 ({x_marker},{y_marker})",
                  is_clear(marker), f"marker={marker} rev={job_e.get('snapshot_rev')}")
        else:
            check(f"轮 {i+1}: 导出返回意外状态 {est}", False, str(outcome.get("export_raw")[:200]))

    # 最终重新预览并导出，所有竞态新点都应在最终画面中
    img_final, rev_final = preview_png(base, cid3)
    save(img_final, "09_race_final_preview_all_dots.png")
    dots_ok = all(is_dark(px(img_final, 60 + i * 50, 280)) for i in range(8))
    check("竞态结束后最终预览含全部 8 个窗口二新点", dots_ok,
          " / ".join(str(px(img_final, 60 + i * 50, 280)) for i in range(8)))
    st, _h, jobf, _ = json_call(base, "POST", f"/api/canvases/{cid3}/exports",
                                {"preview_rev": rev_final})
    check("竞态后按最新 rev 导出 201", st == 201, f"st={st} job={jobf}")
    final_png = download_png(base, jobf["download_url"])
    save(final_png, "10_race_final_export.png")
    check("最终导出含全部 8 个新点",
          all(is_dark(px(final_png, 60 + i * 50, 280)) for i in range(8)))
    print(f"  竞态统计：导出先受理 {race_success} 轮，增笔先到被退回 {race_rejected} 轮（两者均为合法不变量）")

    # 8. SQLite 直接审计（仅自带服务时知道数据目录）
    if spawned and spawned.get("data_dir"):
        db_path = Path(spawned["data_dir"]) / "app.db"
        con = sqlite3.connect(db_path)
        try:
            n_strokes = con.execute("SELECT COUNT(*) FROM strokes WHERE canvas_id=?", (cid,)).fetchone()[0]
            check("SQLite strokes 表：主底稿最终 5 笔（B,E,C,D,G；A 已撤）", n_strokes == 5, f"count={n_strokes}")
            row = con.execute("SELECT snapshot_json, snapshot_rev FROM export_jobs WHERE id=?",
                              (job1["id"],)).fetchone()
            snap = json.loads(row[0])
            flat = [p for s in snap for p in s["points"]]
            check("SQLite 审计：J1 快照 rev=5 且不含 D 的 y=280、含 C 的 y=96",
                  row[1] == 5 and all(abs(y - 280) > 1 for _x, y in flat)
                  and any(abs(y - 96) < 1 for _x, y in flat),
                  f"rev={row[1]} points={flat}")
            n_jobs = con.execute("SELECT COUNT(*) FROM export_jobs").fetchone()[0]
            check("SQLite export_jobs 表有作业记录（J1/J2/竞态/最终）", n_jobs >= 4, f"jobs={n_jobs}")
            kinds_db = [r[0] for r in con.execute(
                "SELECT kind FROM strokes WHERE canvas_id=? ORDER BY seq", (cid,))]
            check("SQLite 中橡皮笔与墨线同表存储（kind 取值正确）",
                  kinds_db.count("eraser") == 1 and kinds_db.count("ink") == 4, str(kinds_db))
        finally:
            con.close()
        check("导出 PNG 文件确实落盘 exports/", (Path(spawned["data_dir"]) / "exports").glob("*.png") and
              len(list((Path(spawned["data_dir"]) / "exports").glob("*.png"))) >= 3)

    return all(ok for _n, ok, _d in CHECKS)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.environ.get("BASE_URL"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SELFTEST_PORT", "18080")))
    args = parser.parse_args()

    spawned = None
    if args.base_url:
        base = args.base_url.rstrip("/")
        if not wait_health(base):
            print(f"服务不可达：{base}")
            return 2
        run_ok = run(base, None)
    else:
        port = find_free_port()
        data_dir = tempfile.mkdtemp(prefix="gusu-selftest-data-")
        log_path = ARTIFACT_DIR / "server.log"
        logf = open(log_path, "wb")
        env = os.environ.copy()
        env["DATA_DIR"] = data_dir
        env["PORT"] = str(port)
        env["HOST"] = "127.0.0.1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "app.server"],
            cwd=str(REPO_ROOT), env=env, stdout=logf, stderr=subprocess.STDOUT,
        )
        spawned = {"proc": proc, "data_dir": data_dir, "log": log_path}
        base = f"http://127.0.0.1:{port}"
        try:
            if not wait_health(base, timeout=60):
                print("自带服务启动失败，日志尾部：")
                logf.flush()
                print(log_path.read_text(errors="replace")[-3000:])
                proc.kill()
                return 2
            run_ok = run(base, spawned)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            logf.close()
            shutil.rmtree(data_dir, ignore_errors=True)

    passed = sum(1 for _n, ok, _d in CHECKS if ok)
    failed = len(CHECKS) - passed
    print(f"\n=== 自测结果：{passed} 通过 / {failed} 失败 / 共 {len(CHECKS)} 项 ===")
    print(f"证据产物目录：{ARTIFACT_DIR}")
    return 0 if run_ok and failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
