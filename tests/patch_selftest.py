#!/usr/bin/env python3
"""贴片（patch）功能端到端自测：HTTP API + 服务端像素断言 + SQLite 审计。

需求覆盖
--------
* 贴片来源必须是**本底稿已导出的清稿**（export_jobs done PNG），服务端按源矩形
  裁出原像素 PNG；非法来源/越界矩形/完全出界落点一律 400。
* 贴片与墨线交叠：贴片不透明处显示裁片纹样；贴片透明处露出按顺序排在它之前的
  原有墨线（像素级断言）。
* 橡皮先后：
  - 橡皮排在贴片**之后** → 擦掉贴片（及它之前的墨线），橡皮之后补的墨线保留；
    撤掉该橡皮后贴片恢复。
  - 橡皮排在贴片**之前** → 对后来贴入的贴片无影响；贴片透明处露出的是橡皮作用后的
    底层状态（被擦出的缺口仍在）。
* 撤片：删除贴片行后，贴片纹样消失，其下原有墨线保留；其余墨线/橡皮/贴片按 seq 重绘。
* 刷新持久化：GET 底稿详情返回贴片描述与 crop_url，裁片端点返回与矩形同尺寸 PNG；
  自带服务模式下直接审计 SQLite ``strokes.kind='patch'`` 与 ``data/patches/`` 文件。
* 版本闸门：预览后贴入贴片 / 撤掉贴片，旧 preview_rev 确认导出均 409 stale_preview；
  重新预览后确认成功，导出快照含贴片且按确认画面出图（J_A1 像素核验）。

运行
----
默认自动拉起临时 DATA_DIR 的服务（与 tests/self_test.py 相同方式）：

    PYTHONPATH=/tmp/applibs python3 tests/patch_selftest.py

打已运行的服务（如 docker compose / gunicorn）：

    python3 tests/patch_selftest.py --base-url http://127.0.0.1:8000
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
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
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
    boundary = "----patchselftest" + uuid.uuid4().hex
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
    status, _h, raw = http_request(
        base, "POST", "/api/canvases", b"".join(chunks),
        {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    data = json.loads(raw.decode())
    assert status == 201, f"upload failed {status}: {raw[:300]!r}"
    return data


def download_png(base: str, path: str) -> Image.Image:
    _s, _h, raw = http_request(base, "GET", path)
    return Image.open(io.BytesIO(raw)).convert("RGBA")


def preview_png(base: str, cid: int):
    status, headers, raw = http_request(base, "GET", f"/api/canvases/{cid}/preview.png?t={time.time()}")
    assert status == 200, f"preview failed {status}"
    return Image.open(io.BytesIO(raw)).convert("RGBA"), int(headers.get("X-Canvas-Rev", "-1")), headers


def add_stroke(base: str, cid: int, kind: str, points, width, color="#1c1a17") -> dict:
    st, _h, data, _raw = json_call(
        base, "POST", f"/api/canvases/{cid}/strokes",
        {"kind": kind, "points": points, "width": width, "color": color},
    )
    assert st == 201, f"add stroke failed {st}: {data}"
    return data


def create_export(base: str, cid: int, preview_rev: int) -> dict:
    st, _h, job, raw = json_call(
        base, "POST", f"/api/canvases/{cid}/exports", {"preview_rev": preview_rev}
    )
    assert st == 201, f"export failed {st}: {raw[:300]!r}"
    return job


def add_patch(base: str, cid: int, source_job: str, rect: dict, dst: dict) -> dict:
    st, _h, data, raw = json_call(
        base, "POST", f"/api/canvases/{cid}/patches",
        {"source_job": source_job, "rect": rect, "dst": dst},
    )
    assert st == 201, f"add patch failed {st}: {raw[:400]!r}"
    return data


def delete_entry(base: str, cid: int, sid: int):
    return json_call(base, "DELETE", f"/api/canvases/{cid}/strokes/{sid}")


def save(img: Image.Image, name: str) -> Path:
    path = ARTIFACT_DIR / name
    img.save(path, format="PNG")
    return path


def px(img: Image.Image, x: int, y: int):
    return img.getpixel((x, y))


def is_dark(p) -> bool:
    return p[3] >= 170 and max(p[0], p[1], p[2]) <= 120


def is_clear(p) -> bool:
    return p[3] <= 50


def make_base(path: Path, w: int, h: int, paper=(238, 226, 196)) -> Path:
    im = Image.new("RGB", (w, h), paper)
    d = ImageDraw.Draw(im)
    d.rectangle([10, 10, w - 11, h - 11], outline=(120, 100, 70), width=2)
    d.ellipse([w - 90, 24, w - 30, 84], outline=(150, 60, 50), width=3)
    d.line([(30, h - 40), (w - 30, h - 40)], fill=(90, 80, 60), width=2)
    im.save(path, format="PNG")
    return path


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
# 主流程
# --------------------------------------------------------------------------- #
def run(base: str, spawned: dict | None):
    print(f"\n=== 贴片自测目标：{base} ===")

    status, _h, raw = http_request(base, "GET", "/healthz")
    check("健康检查正常", status == 200 and json.loads(raw).get("ok") is True, f"status={status}")

    # ====================================================================== #
    # 画布 A：交叠/透明露出 + 版本闸门 + 撤片 + 快照含贴片
    # ====================================================================== #
    print("\n  -- 场景 A：贴片与墨线交叠、透明处露出原墨线、增删贴片触发重看、撤片 --")
    base_a = make_base(ARTIFACT_DIR / "patch_base_A_480x320.png", 480, 320)
    cA = upload_png(base, base_a, "贴片场景A·交叠与撤片")
    cidA = cA["id"]
    check("A 底稿上传 480×320", cA.get("width") == 480 and cA.get("height") == 320, str(cA))

    # 源清稿里的“相同纹样”：十字（M1 横 / M2 竖）
    add_stroke(base, cidA, "ink", [[40, 60], [140, 60]], 6)
    add_stroke(base, cidA, "ink", [[90, 30], [90, 90]], 6)
    img_src, rev_src, hdr_src = preview_png(base, cidA)
    check("源纹样预览 rev=2 且无贴片头", rev_src == 2 and hdr_src.get("X-Patch-Count") == "0",
          f"rev={rev_src} patches={hdr_src.get('X-Patch-Count')}")
    jobSA = create_export(base, cidA, rev_src)
    src_png = download_png(base, jobSA["download_url"])
    save(src_png, "patch_01_source_qinggao_A.png")
    check("来源清稿导出成功且尺寸 480×320",
          jobSA.get("status") == "done" and src_png.size == (480, 320), str(jobSA))
    check("来源清稿含十字纹样像素 (90,40)/(60,60)",
          is_dark(px(src_png, 90, 40)) and is_dark(px(src_png, 60, 60)),
          f"{px(src_png, 90, 40)} / {px(src_png, 60, 60)}")
    check("来源清稿空白处透明 (200,200)", is_clear(px(src_png, 200, 200)), str(px(src_png, 200, 200)))

    # 目标位置先有一条“原有墨线” U（贴片透明处应露出它）
    U = add_stroke(base, cidA, "ink", [[220, 200], [440, 200]], 8)
    check("目标原墨线 U 写入后 rev=3", U.get("rev") == 3, f"rev={U.get('rev')}")

    # 从清稿框 (30,20,120×90)（包住十字）→ 贴到 (240,150)，1:1
    rectA = {"x": 30, "y": 20, "w": 120, "h": 90}
    dstA = {"x": 240, "y": 150}
    P1 = add_patch(base, cidA, jobSA["id"], rectA, dstA)
    p1 = P1["patch"]
    check("贴片 P1 作为第 4 条写入（kind=patch, seq=4, rev=4）",
          P1.get("kind") == "patch" and P1.get("seq") == 4 and P1.get("rev") == 4, str(P1)[:300])
    check("贴片描述保留源作业/源矩形/落点/裁片路径",
          p1.get("source_job") == jobSA["id"] and p1["sx"] == 30 and p1["w"] == 120
          and p1["h"] == 90 and p1["dx"] == 240 and p1["dy"] == 150 and bool(p1.get("crop")),
          str(p1))

    st, _h, raw = http_request(base, "GET", p1["crop_url"])
    crop1 = Image.open(io.BytesIO(raw)).convert("RGBA")
    check("裁片端点返回 200 且尺寸恰为框选 120×90（原像素）",
          st == 200 and crop1.size == (120, 90), f"st={st} size={crop1.size}")
    check("裁片内十字竖线像素正确（相对 (60,20)=源 (90,40)）",
          is_dark(px(crop1, 60, 20)), str(px(crop1, 60, 20)))

    st, _h, detailA, _ = json_call(base, "GET", f"/api/canvases/{cidA}")
    orderA = [(s["seq"], s["kind"]) for s in detailA["strokes"]]
    check("刷新式拉取详情：顺序为 M1/M2/U/P1 且贴片在表中",
          orderA == [(1, "ink"), (2, "ink"), (3, "ink"), (4, "patch")], str(orderA))
    check("详情中贴片带 crop_url（刷新后可重建）",
          bool(detailA["strokes"][-1].get("patch", {}).get("crop_url")))

    imgA1, revA1, hdrA1 = preview_png(base, cidA)
    save(imgA1, "patch_02_overlap_preview_A_rev4.png")
    check("含贴片预览 rev=4 且 X-Patch-Count=1",
          revA1 == 4 and hdrA1.get("X-Patch-Count") == "1", f"rev={revA1} hdr={dict(hdrA1)}")

    # 映射：目的 (X,Y) -> 源 (30+X-240, 20+Y-150)
    check("交叠①：贴片十字竖线副本在 (300,170) 为墨（源 (90,40)）",
          is_dark(px(imgA1, 300, 170)), str(px(imgA1, 300, 170)))
    check("交叠②：贴片十字横线副本在 (270,190) 为墨（源 (60,60)）",
          is_dark(px(imgA1, 270, 190)), str(px(imgA1, 270, 190)))
    check("透明露出：贴片内透明点 (260,200) 露出原墨线 U",
          is_dark(px(imgA1, 260, 200)), str(px(imgA1, 260, 200)))
    check("交叠③：贴片墨与 U 十字交叠点 (300,200) 为墨",
          is_dark(px(imgA1, 300, 200)), str(px(imgA1, 300, 200)))
    check("贴片透明空白角 (250,160) 仍透明（不产生杂色）",
          is_clear(px(imgA1, 250, 160)), str(px(imgA1, 250, 160)))
    check("原位置十字墨线不受贴片影响 (90,60) 为墨",
          is_dark(px(imgA1, 90, 60)), str(px(imgA1, 90, 60)))

    # 按 rev4 确认导出 J_A1：贴片必须按确认画面出图
    jobA1 = create_export(base, cidA, revA1)
    imgJA1 = download_png(base, jobA1["download_url"])
    save(imgJA1, "patch_03_export_A1_rev4_with_patch.png")
    check("J_A1 受理成功 snapshot_rev=4 且有下载地址",
          jobA1.get("status") == "done" and jobA1.get("snapshot_rev") == 4
          and bool(jobA1.get("download_url")), str(jobA1))
    check("J_A1 导出含贴片纹样 (300,170) 且透明处露出 U (260,200)",
          is_dark(px(imgJA1, 300, 170)) and is_dark(px(imgJA1, 260, 200))
          and is_clear(px(imgJA1, 250, 160)),
          f"{px(imgJA1,300,170)} {px(imgJA1,260,200)} {px(imgJA1,250,160)}")

    # 预览后贴入 P2 → 旧 rev4 确认必须 409
    P2 = add_patch(base, cidA, jobSA["id"], rectA, {"x": 30, "y": 220})
    check("贴入 P2 后 rev=5", P2.get("rev") == 5, f"rev={P2.get('rev')}")
    st, _h, stale_add, _ = json_call(base, "POST", f"/api/canvases/{cidA}/exports",
                                     {"preview_rev": 4})
    check("预览后贴入贴片：旧 rev 确认被退回 409 stale_preview（current=5）",
          st == 409 and stale_add.get("error") == "stale_preview"
          and stale_add.get("current_rev") == 5, f"st={st} data={stale_add}")
    imgA5, revA5, _ = preview_png(base, cidA)
    check("重新预览 rev=5 含 P2 纹样副本 (90,240)",
          revA5 == 5 and is_dark(px(imgA5, 90, 240)), f"rev={revA5} px={px(imgA5, 90, 240)}")

    # 撤掉 P2 → 持 rev5 确认仍须 409
    st, _h, del2, _ = delete_entry(base, cidA, P2["id"])
    check("撤掉 P2 返回 200 rev=6", st == 200 and del2.get("rev") == 6, f"st={st} {del2}")
    st, _h, stale_del, _ = json_call(base, "POST", f"/api/canvases/{cidA}/exports",
                                     {"preview_rev": 5})
    check("预览后撤掉贴片：旧 rev 确认被退回 409（current=6）",
          st == 409 and stale_del.get("error") == "stale_preview"
          and stale_del.get("current_rev") == 6, f"st={st} data={stale_del}")

    imgA6, revA6, _ = preview_png(base, cidA)
    jobA2 = create_export(base, cidA, revA6)
    imgJA2 = download_png(base, jobA2["download_url"])
    save(imgJA2, "patch_04_export_A2_rev6_P2_removed.png")
    check("重新预览 rev=6 后确认导出 J_A2 成功", revA6 == 6 and jobA2.get("snapshot_rev") == 6,
          f"rev={revA6} job={jobA2.get('snapshot_rev')}")
    check("J_A2 不含已撤 P2（(90,240) 透明），P1 与 U 仍在",
          is_clear(px(imgJA2, 90, 240)) and is_dark(px(imgJA2, 300, 170))
          and is_dark(px(imgJA2, 260, 200)),
          f"P2={px(imgJA2,90,240)} P1={px(imgJA2,300,170)} U={px(imgJA2,260,200)}")

    # 撤掉 P1（撤片）
    st, _h, del1, _ = delete_entry(base, cidA, P1["id"])
    check("撤掉 P1 返回 200 rev=7", st == 200 and del1.get("rev") == 7, f"st={st} {del1}")
    imgA7, revA7, _ = preview_png(base, cidA)
    save(imgA7, "patch_05_after_remove_P1_A_rev7.png")
    check("撤片后：贴片纹样点 (300,170)/(270,190) 变透明",
          revA7 == 7 and is_clear(px(imgA7, 300, 170)) and is_clear(px(imgA7, 270, 190)),
          f"rev={revA7} {(300,170)=}{px(imgA7,300,170)} {(270,190)=}{px(imgA7,270,190)}")
    check("撤片后：其下原墨线 U 保留 (260,200)/(300,200) 为墨",
          is_dark(px(imgA7, 260, 200)) and is_dark(px(imgA7, 300, 200)),
          f"{px(imgA7,260,200)} / {px(imgA7,300,200)}")
    st, _h, detailA2, _ = json_call(base, "GET", f"/api/canvases/{cidA}")
    check("撤全部贴片后 A 笔迹表只剩 M1/M2/U 三条 ink 且顺序不变",
          [(s["seq"], s["kind"]) for s in detailA2["strokes"]] == [(1, "ink"), (2, "ink"), (3, "ink")],
          str([(s["seq"], s["kind"]) for s in detailA2["strokes"]]))

    # ====================================================================== #
    # 画布 B：橡皮排在贴片之后 → 擦贴片；撤橡皮 → 贴片恢复
    # ====================================================================== #
    print("\n  -- 场景 B：橡皮在贴片之后，擦除贴片；撤橡皮后贴片恢复 --")
    base_b = make_base(ARTIFACT_DIR / "patch_base_B_400x300.png", 400, 300)
    cB = upload_png(base, base_b, "贴片场景B·橡皮在后")
    cidB = cB["id"]
    add_stroke(base, cidB, "ink", [[40, 50], [160, 50]], 8)   # MhB
    add_stroke(base, cidB, "ink", [[100, 20], [100, 90]], 8)  # MvB
    _img, revB0, _h = preview_png(base, cidB)
    jobSB = create_export(base, cidB, revB0)
    srcB = download_png(base, jobSB["download_url"])
    save(srcB, "patch_06_source_qinggao_B.png")
    check("B 来源清稿含横/竖纹样", is_dark(px(srcB, 100, 40)) and is_dark(px(srcB, 60, 50)),
          f"{px(srcB,100,40)} / {px(srcB,60,50)}")

    add_stroke(base, cidB, "ink", [[20, 200], [380, 200]], 10)  # LB 底层长线
    rectB = {"x": 20, "y": 10, "w": 160, "h": 100}
    PB = add_patch(base, cidB, jobSB["id"], rectB, {"x": 120, "y": 120})
    check("B 贴片 PB 写入 seq=4 rev=4", PB["seq"] == 4 and PB["rev"] == 4, str(PB.get("seq")))

    EB = add_stroke(base, cidB, "eraser", [[200, 120], [200, 220]], 26)  # 排在贴片之后的橡皮走廊
    IL = add_stroke(base, cidB, "ink", [[170, 200], [230, 200]], 8)       # 橡皮之后补的线
    check("橡皮 EB seq=5、补线 IL seq=6，rev=6", EB["seq"] == 5 and IL["seq"] == 6 and IL["rev"] == 6,
          f"EB={EB.get('seq')} IL={IL.get('seq')} rev={IL.get('rev')}")

    imgB1, revB1, _ = preview_png(base, cidB)
    save(imgB1, "patch_07_eraser_after_patch_rev6.png")
    # 映射：目的 (X,Y) -> 源 (20+X-120, 10+Y-120)
    check("B：橡皮走廊外贴片横线副本完整 (150,160) 为墨",
          is_dark(px(imgB1, 150, 160)), str(px(imgB1, 150, 160)))
    check("B：后置橡皮擦掉贴片竖线副本 (200,140) 透明",
          is_clear(px(imgB1, 200, 140)), str(px(imgB1, 200, 140)))
    check("B：后置橡皮擦掉贴片横线交口 (200,160) 透明",
          is_clear(px(imgB1, 200, 160)), str(px(imgB1, 200, 160)))
    check("B：橡皮之后补的墨线 IL 在走廊内保留 (200,200) 为墨",
          is_dark(px(imgB1, 200, 200)), str(px(imgB1, 200, 200)))
    check("B：走廊外透明贴片露出底层 LB (140,200) 为墨",
          is_dark(px(imgB1, 140, 200)), str(px(imgB1, 140, 200)))
    check("B：贴片空白角 (130,130) 透明",
          is_clear(px(imgB1, 130, 130)), str(px(imgB1, 130, 130)))

    # 撤掉橡皮笔 → 被它擦掉的贴片应恢复
    st, _h, dele, _ = delete_entry(base, cidB, EB["id"])
    check("B：撤掉后置橡皮 200 rev=7", st == 200 and dele.get("rev") == 7, f"st={st} {dele}")
    imgB2, revB2, _ = preview_png(base, cidB)
    save(imgB2, "patch_08_eraser_removed_patch_restored_rev7.png")
    check("B：撤橡皮后贴片竖线恢复 (200,140) 为墨",
          revB2 == 7 and is_dark(px(imgB2, 200, 140)), f"rev={revB2} px={px(imgB2,200,140)}")
    check("B：撤橡皮后贴片横线交口恢复 (200,160) 为墨",
          is_dark(px(imgB2, 200, 160)), str(px(imgB2, 200, 160)))
    check("B：橡皮之后补的 IL 始终在 (200,200) 为墨",
          is_dark(px(imgB2, 200, 200)), str(px(imgB2, 200, 200)))
    st, _h, detailB, _ = json_call(base, "GET", f"/api/canvases/{cidB}")
    orderB = [(s["seq"], s["kind"]) for s in detailB["strokes"]]
    check("B：撤橡皮后顺序保留 seq 空洞（1,2,3,patch4,ink6）",
          orderB == [(1, "ink"), (2, "ink"), (3, "ink"), (4, "patch"), (6, "ink")], str(orderB))

    # 撤掉 B 的贴片 → 贴片纹样消失
    st, _h, delp, _ = delete_entry(base, cidB, PB["id"])
    check("B：撤片 PB 200 rev=8", st == 200 and delp.get("rev") == 8, f"st={st} {delp}")
    imgB3, _revB3, _ = preview_png(base, cidB)
    check("B：撤片后贴片纹样点 (200,140)/(150,160) 透明",
          is_clear(px(imgB3, 200, 140)) and is_clear(px(imgB3, 150, 160)),
          f"{px(imgB3,200,140)} / {px(imgB3,150,160)}")

    # ====================================================================== #
    # 画布 C：橡皮排在贴片之前 → 不擦贴片；透明处露出橡皮后的底层缺口
    # ====================================================================== #
    print("\n  -- 场景 C：橡皮在贴片之前，贴片不受影响，透明处露出橡皮缺口 --")
    base_c = make_base(ARTIFACT_DIR / "patch_base_C_360x260.png", 360, 260)
    cC = upload_png(base, base_c, "贴片场景C·橡皮在前")
    cidC = cC["id"]
    add_stroke(base, cidC, "ink", [[40, 60], [200, 60]], 8)   # MC 横纹样
    _img, revC0, _h = preview_png(base, cidC)
    jobSC = create_export(base, cidC, revC0)
    srcC = download_png(base, jobSC["download_url"])
    save(srcC, "patch_09_source_qinggao_C.png")
    check("C 来源清稿含横纹样 (120,60)", is_dark(px(srcC, 120, 60)), str(px(srcC, 120, 60)))

    add_stroke(base, cidC, "ink", [[20, 180], [340, 180]], 10)  # L2
    add_stroke(base, cidC, "eraser", [[120, 180], [240, 180]], 26)  # EBefore（在贴片之前）
    rectC = {"x": 30, "y": 44, "w": 190, "h": 32}
    PC = add_patch(base, cidC, jobSC["id"], rectC, {"x": 80, "y": 150})
    check("C：贴片 PC 在橡皮之后写入 seq=4 rev=4", PC["seq"] == 4 and PC["rev"] == 4, str(PC.get("seq")))

    imgC1, revC1, _ = preview_png(base, cidC)
    save(imgC1, "patch_10_eraser_before_patch_rev4.png")
    # 映射：目的 (X,Y) -> 源 (30+X-80, 44+Y-150)；横条副本在目的 y=166
    check("C：前置橡皮不擦后来贴片——走廊内贴片横条 (180,166) 为墨",
          is_dark(px(imgC1, 180, 166)), str(px(imgC1, 180, 166)))
    check("C：贴片横条左侧 (120,166) 为墨",
          is_dark(px(imgC1, 120, 166)), str(px(imgC1, 120, 166)))
    check("C：贴片透明处 (180,180) 露出前置橡皮擦出的缺口 → 透明",
          is_clear(px(imgC1, 180, 180)), str(px(imgC1, 180, 180)))
    check("C：橡皮走廊外、贴片透明处露出完好 L2 (100,180) 为墨",
          is_dark(px(imgC1, 100, 180)), str(px(imgC1, 100, 180)))
    check("C：贴片范围外 L2 完好 (40,180) 为墨",
          is_dark(px(imgC1, 40, 180)), str(px(imgC1, 40, 180)))
    check("C：原始纹样 MC 原位保留 (120,60) 为墨",
          is_dark(px(imgC1, 120, 60)), str(px(imgC1, 120, 60)))

    # 撤片：贴片消失，但前置橡皮造成的缺口仍在
    st, _h, delc, _ = delete_entry(base, cidC, PC["id"])
    check("C：撤片 PC 200 rev=5", st == 200 and delc.get("rev") == 5, f"st={st} {delc}")
    imgC2, revC2, _ = preview_png(base, cidC)
    save(imgC2, "patch_11_after_remove_C_rev5.png")
    check("C：撤片后贴片横条位置 (180,166) 透明",
          revC2 == 5 and is_clear(px(imgC2, 180, 166)), f"rev={revC2} px={px(imgC2,180,166)}")
    check("C：撤片不改变前置橡皮结果——缺口 (180,180) 仍透明、外侧 (100,180) 仍墨",
          is_clear(px(imgC2, 180, 180)) and is_dark(px(imgC2, 100, 180)),
          f"{px(imgC2,180,180)} / {px(imgC2,100,180)}")
    st, _h, detailC, _ = json_call(base, "GET", f"/api/canvases/{cidC}")
    check("C：撤片后表中为 MC/L2/橡皮 三条原顺序",
          [(s["seq"], s["kind"]) for s in detailC["strokes"]] == [(1, "ink"), (2, "ink"), (3, "eraser")],
          str([(s["seq"], s["kind"]) for s in detailC["strokes"]]))

    # ====================================================================== #
    # 画布 D：持久化/刷新 + 输入校验 + 跨底稿来源拒绝（保留一块贴片供审计）
    # ====================================================================== #
    print("\n  -- 场景 D：刷新持久化、校验与跨底稿来源 --")
    base_d = make_base(ARTIFACT_DIR / "patch_base_D_240x160.png", 240, 160)
    cD = upload_png(base, base_d, "贴片场景D·持久化")
    cidD = cD["id"]
    add_stroke(base, cidD, "ink", [[20, 40], [120, 40]], 6)
    _img, revD0, _h = preview_png(base, cidD)
    jobSD = create_export(base, cidD, revD0)
    PD = add_patch(base, cidD, jobSD["id"], {"x": 10, "y": 25, "w": 120, "h": 30},
                  {"x": 120, "y": 100})
    check("D：贴片 PD 创建成功并保留", PD.get("kind") == "patch" and PD["patch"]["dx"] == 120, str(PD)[:200])

    # 模拟刷新：重新拉详情 + 重新取裁片
    st, _h, detailD, _ = json_call(base, "GET", f"/api/canvases/{cidD}")
    refreshed = [s for s in detailD["strokes"] if s["kind"] == "patch"]
    check("刷新后详情仍含当前贴片（1 块）且描述完整",
          st == 200 and len(refreshed) == 1
          and refreshed[0]["patch"]["crop_url"].endswith(f"/patches/{PD['id']}/crop.png"),
          str([(s["id"], s["kind"]) for s in detailD["strokes"]]))
    st, _h, raw_crop = http_request(base, "GET", refreshed[0]["patch"]["crop_url"])
    cropD = Image.open(io.BytesIO(raw_crop)).convert("RGBA")
    check("刷新后裁片端点可重新取到 120×30 PNG", st == 200 and cropD.size == (120, 30),
          f"st={st} size={cropD.size}")
    imgD, revD, hdrD = preview_png(base, cidD)
    check("刷新后预览仍显示贴片（X-Patch-Count=1，rev=2）",
          revD == 2 and hdrD.get("X-Patch-Count") == "1" and is_dark(px(imgD, 180, 115)),
          f"rev={revD} hdr={hdrD.get('X-Patch-Count')} px={px(imgD,180,115)}")
    save(imgD, "patch_12_persisted_D_rev2.png")

    # 校验类
    st, _h, bad1, _ = json_call(base, "POST", f"/api/canvases/{cidD}/patches",
                                {"source_job": "does-not-exist",
                                 "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
                                 "dst": {"x": 0, "y": 0}})
    check("不存在的来源作业 → 400 bad_patch", st == 400 and bad1.get("error") == "bad_patch", f"st={st} {bad1}")

    st, _h, bad2, _ = json_call(base, "POST", f"/api/canvases/{cidD}/patches",
                                {"source_job": jobSA["id"],  # A 的清稿，属于别的底稿
                                 "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
                                 "dst": {"x": 0, "y": 0}})
    check("使用其他底稿的导出清稿 → 400（来源必须同底稿）", st == 400 and bad2.get("error") == "bad_patch",
          f"st={st} {bad2}")

    st, _h, bad3, _ = json_call(base, "POST", f"/api/canvases/{cidD}/patches",
                                {"source_job": jobSD["id"],
                                 "rect": {"x": 230, "y": 0, "w": 20, "h": 10},
                                 "dst": {"x": 0, "y": 0}})
    check("矩形超出清稿边界 → 400", st == 400 and bad3.get("error") == "bad_patch", f"st={st} {bad3}")

    st, _h, bad4, _ = json_call(base, "POST", f"/api/canvases/{cidD}/patches",
                                {"source_job": jobSD["id"],
                                 "rect": {"x": 10, "y": 25, "w": 120, "h": 30},
                                 "dst": {"x": 240, "y": 0}})
    check("落点完全在画布外 → 400", st == 400 and bad4.get("error") == "bad_patch", f"st={st} {bad4}")

    st, _h, bad5, _ = json_call(base, "POST", f"/api/canvases/{cidD}/patches",
                                {"source_job": jobSD["id"], "rect": {"x": 0, "y": 0, "w": 0, "h": 10},
                                 "dst": {"x": 0, "y": 0}})
    check("零宽矩形 → 400", st == 400, f"st={st}")

    ink_sid = detailD["strokes"][0]["id"]
    st, _h, _r = http_request(base, "GET", f"/api/canvases/{cidD}/patches/{ink_sid}/crop.png")
    check("对普通墨线 id 请求裁片 → 404", st == 404, f"st={st}")
    st, _h, _r = http_request(base, "GET", f"/api/canvases/{cidD}/patches/999999/crop.png")
    check("不存在的贴片裁片 → 404", st == 404, f"st={st}")

    # 已受理作业的 PNG 不随后续贴片变动（D 没有后续导出；这里复核 J_A1 文件仍可下载且不变）
    jA1_again = download_png(base, f"/api/exports/{jobA1['id']}/png")
    check("旧导出 J_A1 重复下载仍为确认画面（贴片在、P2 从未入快照）",
          is_dark(px(jA1_again, 300, 170)) and is_clear(px(jA1_again, 90, 240)),
          f"{px(jA1_again,300,170)} / {px(jA1_again,90,240)}")

    # ====================================================================== #
    # SQLite 直接审计（仅自带服务、知道 DATA_DIR 时）
    # ====================================================================== #
    if spawned and spawned.get("data_dir"):
        db_path = Path(spawned["data_dir"]) / "app.db"
        con = sqlite3.connect(db_path)
        try:
            rows = con.execute(
                "SELECT id, canvas_id, seq, kind, patch FROM strokes "
                "WHERE canvas_id=? AND kind='patch' ORDER BY id", (cidD,),
            ).fetchall()
            check("SQLite：D 底稿存在 1 行 kind='patch' 且 patch JSON 可解析",
                  len(rows) == 1 and json.loads(rows[0][4])["dx"] == 120,
                  str(rows))
            desc = json.loads(rows[0][4])
            crop_file = Path(spawned["data_dir"]) / desc["crop"]
            check("SQLite：贴片裁片文件落盘 data/patches/", crop_file.is_file()
                  and crop_file.stat().st_size > 0, str(crop_file))

            snap_row = con.execute(
                "SELECT snapshot_json, snapshot_rev FROM export_jobs WHERE id=?",
                (jobA1["id"],),
            ).fetchone()
            snap = json.loads(snap_row[0])
            patch_entries = [s for s in snap if s["kind"] == "patch"]
            check("SQLite：J_A1 快照 rev=4 且固化了 P1 贴片描述（dx=240, crop 路径）",
                  snap_row[1] == 4 and len(patch_entries) == 1
                  and patch_entries[0]["patch"]["dx"] == 240
                  and patch_entries[0]["patch"]["source_job"] == jobSA["id"],
                  f"rev={snap_row[1]} patches={[p.get('patch',{}).get('dx') for p in patch_entries]}")
            # 旧快照引用的裁片文件在撤片后仍保留（快照可重复渲染/审计）
            p1_crop = Path(spawned["data_dir"]) / P1["patch"]["crop"]
            check("SQLite/文件：已撤 P1 的裁片仍保留（保护历史快照）", p1_crop.is_file(), str(p1_crop))

            schema_kinds = con.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='strokes'"
            ).fetchone()[0]
            check("SQLite：strokes 表 CHECK 已包含 patch", "'patch'" in schema_kinds, schema_kinds[:120])
        finally:
            con.close()

    return all(ok for _n, ok, _d in CHECKS)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.environ.get("BASE_URL"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PATCH_SELFTEST_PORT", "18091")))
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
        data_dir = tempfile.mkdtemp(prefix="gusu-patch-selftest-data-")
        log_path = ARTIFACT_DIR / "patch_selftest_server.log"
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
    print(f"\n=== 贴片自测结果：{passed} 通过 / {failed} 失败 / 共 {len(CHECKS)} 项 ===")
    print(f"证据产物目录：{ARTIFACT_DIR}（patch_01..12_*.png）")
    return 0 if run_ok and failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
