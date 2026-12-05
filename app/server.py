"""Flask 应用：页面路由 + JSON API。

运行
----
本地：``python -m app.server``（或 ``gunicorn app.server:app``）
容器：``docker compose up --build``，访问 http://localhost:8000

核心并发约定
------------
* 预览接口返回 ``X-Canvas-Rev``；前端把 rev 作为 ``preview_rev`` 回传确认。
* 确认导出在 ``BEGIN IMMEDIATE`` 事务内比对 rev 并固化笔迹快照，
  rev 不一致直接 409 ``stale_preview``（前端提示重新预览）。
* 导出 PNG 只由 ``snapshot_json`` 渲染；受理后另一窗口继续描线不影响本作业。
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import uuid
from pathlib import Path
from typing import Any

from flask import (
    Flask,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
)
from PIL import Image

from . import demo_art
from .db import get_db, init_db, register_db
from .render import render_strokes

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = REPO_ROOT / "data"

MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_SIDE = 2560
MAX_POINTS = 20000
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def create_app(data_dir: str | os.PathLike[str] | None = None) -> Flask:
    data_path = Path(data_dir or os.environ.get("DATA_DIR") or DEFAULT_DATA_DIR)
    (data_path / "uploads").mkdir(parents=True, exist_ok=True)
    (data_path / "exports").mkdir(parents=True, exist_ok=True)
    (data_path / "patches").mkdir(parents=True, exist_ok=True)

    app = Flask(
        __name__,
        template_folder=str(REPO_ROOT / "templates"),
        static_folder=str(REPO_ROOT / "static"),
    )
    app.config.update(
        DATA_DIR=str(data_path),
        DB_PATH=str(data_path / "app.db"),
        UPLOAD_DIR=str(data_path / "uploads"),
        EXPORT_DIR=str(data_path / "exports"),
        MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
        JSON_AS_ASCII=False,
    )
    register_db(app)
    init_db(app)
    _register_routes(app)
    return app


# --------------------------------------------------------------------------- #
# 序列化与校验
# --------------------------------------------------------------------------- #
def canvas_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "width": row["width"],
        "height": row["height"],
        "rev": row["rev"],
        "created_at": row["created_at"],
        "base_url": f"/api/canvases/{row['id']}/base",
    }


def stroke_to_dict(row: Any) -> dict[str, Any]:
    try:
        points = json.loads(row["points"])
    except (ValueError, TypeError):
        points = []
    patch = None
    try:
        raw_patch = row["patch"] if "patch" in row.keys() else ""
    except (IndexError, KeyError):
        raw_patch = ""
    if raw_patch:
        try:
            patch = json.loads(raw_patch)
        except (ValueError, TypeError):
            patch = None
    result = {
        "id": row["id"],
        "canvas_id": row["canvas_id"],
        "seq": row["seq"],
        "kind": row["kind"],
        "points": points,
        "width": row["width"],
        "color": row["color"],
        "patch": patch,
        "created_at": row["created_at"],
    }
    if isinstance(patch, dict) and patch.get("crop"):
        result["patch"]["crop_url"] = (
            f"/api/canvases/{row['canvas_id']}/patches/{row['id']}/crop.png"
        )
    return result


def job_to_dict(row: Any) -> dict[str, Any]:
    done = row["status"] == "done" and bool(row["png_path"]) and Path(row["png_path"]).exists()
    return {
        "id": row["id"],
        "canvas_id": row["canvas_id"],
        "status": row["status"],
        "preview_rev": row["preview_rev"],
        "snapshot_rev": row["snapshot_rev"],
        "width": row["width"],
        "height": row["height"],
        "error": row["error"],
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "download_url": f"/api/exports/{row['id']}/png" if done else None,
    }


def get_canvas_row(cid: int) -> Any:
    row = get_db().execute("SELECT * FROM canvases WHERE id = ?", (cid,)).fetchone()
    if row is None:
        abort(404)
    return row


def list_stroke_rows(cid: int) -> list[Any]:
    return get_db().execute(
        "SELECT * FROM strokes WHERE canvas_id = ? ORDER BY seq ASC, id ASC",
        (cid,),
    ).fetchall()


def validate_points(raw: Any, width: int, height: int) -> list[list[float]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("笔迹至少需要一个坐标点")
    if len(raw) > MAX_POINTS:
        raise ValueError(f"单笔点数不能超过 {MAX_POINTS}")
    points: list[list[float]] = []
    for p in raw:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            raise ValueError("坐标必须是 [x, y] 形式")
        x, y = p[0], p[1]
        if isinstance(x, bool) or isinstance(y, bool):
            raise ValueError("坐标必须是数字")
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError):
            raise ValueError("坐标必须是数字")
        if not (math.isfinite(fx) and math.isfinite(fy)):
            raise ValueError("坐标包含非法数值")
        # 允许少量越界（圆头/快速拖笔），但限制在画布外 200px 内
        points.append([round(min(max(fx, -200), width + 200), 2),
                        round(min(max(fy, -200), height + 200), 2)])
    return points


def validate_width(raw: Any) -> float:
    try:
        w = float(raw if raw is not None else 4)
    except (TypeError, ValueError):
        raise ValueError("笔宽必须是数字")
    if not math.isfinite(w):
        raise ValueError("笔宽非法")
    return round(min(max(w, 0.5), 80.0), 2)


def validate_color(raw: Any, kind: str) -> str:
    if kind == "eraser":
        return "#000000"
    if isinstance(raw, str) and COLOR_RE.match(raw.strip()):
        return raw.strip().lower()
    return "#1c1a17"


def _finite_int(value: Any, field: str, *, default: int | None = None) -> int:
    if value is None and default is not None:
        return default
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是整数像素坐标")
    try:
        fv = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} 必须是数字")
    if not math.isfinite(fv):
        raise ValueError(f"{field} 包含非法数值")
    return int(round(fv))


def validate_patch_request(body: dict[str, Any], canvas_row: Any) -> dict[str, Any]:
    """校验贴片请求：来源必须是本底稿已完成的导出清稿，矩形/落点为原像素整数。

    返回 ``(source_row, rect, dst)`` 所需的归一化描述字典。
    """
    job_id = body.get("source_job")
    if not isinstance(job_id, str) or not job_id.strip():
        raise ValueError("请先选择本底稿一份已导出的清稿作为贴片来源")
    job = get_db().execute(
        "SELECT * FROM export_jobs WHERE id = ?", (job_id.strip(),)
    ).fetchone()
    if job is None or job["canvas_id"] != canvas_row["id"]:
        raise ValueError("贴片来源必须是本底稿已导出的清稿（作业不存在或属于其他底稿）")
    if job["status"] != "done" or not job["png_path"] or not Path(job["png_path"]).is_file():
        raise ValueError("所选清稿尚未生成完成，不能框取贴片")

    rect = body.get("rect")
    if not isinstance(rect, dict):
        raise ValueError("缺少框选矩形 rect {x,y,w,h}")
    sx = _finite_int(rect.get("x"), "矩形 x")
    sy = _finite_int(rect.get("y"), "矩形 y")
    pw = _finite_int(rect.get("w"), "矩形宽")
    ph = _finite_int(rect.get("h"), "矩形高")
    if pw < 1 or ph < 1:
        raise ValueError("框选矩形的宽和高至少为 1 像素")
    if pw > MAX_SIDE or ph > MAX_SIDE:
        raise ValueError(f"贴片矩形边长不能超过 {MAX_SIDE}px")
    cw, ch = int(canvas_row["width"]), int(canvas_row["height"])
    if sx < 0 or sy < 0 or sx + pw > cw or sy + ph > ch:
        raise ValueError(
            f"框选矩形超出清稿范围（清稿 {cw}×{ch}，矩形 "
            f"({sx},{sy},{pw}×{ph})）"
        )

    dst = body.get("dst")
    if not isinstance(dst, dict):
        raise ValueError("缺少贴入位置 dst {x,y}")
    dx = _finite_int(dst.get("x"), "落点 x")
    dy = _finite_int(dst.get("y"), "落点 y")
    # 允许部分越界（浏览器 drawImage / 服务端合成都会裁到画布内），
    # 但至少要有 1px 与画布相交，避免贴到完全不可见的位置。
    if dx >= cw or dy >= ch or dx + pw <= 0 or dy + ph <= 0:
        raise ValueError("贴入位置完全在画布之外，请把贴片放到画布内")
    if abs(dx) > MAX_SIDE or abs(dy) > MAX_SIDE:
        raise ValueError("贴入位置超出允许范围")

    return {
        "job": job,
        "sx": sx, "sy": sy, "w": pw, "h": ph,
        "dx": dx, "dy": dy,
    }


def crop_source_png(job_row: Any, sx: int, sy: int, pw: int, ph: int) -> tuple[bytes, tuple[int, int]]:
    """从导出清稿 PNG 中按原像素裁出矩形，返回 PNG 字节与裁片尺寸。"""
    path = Path(job_row["png_path"])
    try:
        with Image.open(path) as im:
            im.load()
            src = im.convert("RGBA")
            if src.size != (int(job_row["width"] or 0), int(job_row["height"] or 0)):
                # 作业尺寸列与文件不一致时以文件为准做边界保护
                pass
            crop = src.crop((sx, sy, sx + pw, sy + ph))
            buf = io.BytesIO()
            crop.save(buf, format="PNG")
            return buf.getvalue(), crop.size
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"清稿 PNG 无法裁剪：{exc}") from exc


def read_png_dimensions(data: bytes) -> tuple[int, int]:
    if not data.startswith(PNG_MAGIC):
        raise ValueError("文件不是 PNG（缺少 PNG 魔数）")
    try:
        im = Image.open(io.BytesIO(data))
        if im.format != "PNG":
            raise ValueError("文件格式不是 PNG")
        im.load()
        w, h = im.size
    except ValueError:
        raise
    except Exception as exc:  # Pillow 无法解析
        raise ValueError(f"PNG 无法解析：{exc}") from exc
    if max(w, h) > MAX_SIDE:
        raise ValueError(f"底稿长边不能超过 {MAX_SIDE} 像素（当前 {max(w, h)}）")
    return w, h


def _save_base_bytes(data: bytes, name: str, width: int, height: int) -> dict[str, Any]:
    """插入 canvas 行并把底稿字节存入 DATA_DIR/uploads，返回 canvas 字典。"""
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        cur = db.execute(
            "INSERT INTO canvases (name, base_path, width, height, rev) "
            "VALUES (?, '', ?, ?, 0)",
            (name[:80] or "未命名底稿", width, height),
        )
        cid = int(cur.lastrowid)
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise

    # 文件写入放在事务外（文件系统不参与 SQLite 事务）
    upload_dir = Path(current_app.config["UPLOAD_DIR"])
    filename = f"canvas_{cid}_{uuid.uuid4().hex[:8]}.png"
    (upload_dir / filename).write_bytes(data)
    rel_path = f"uploads/{filename}"
    db.execute("UPDATE canvases SET base_path = ? WHERE id = ?", (rel_path, cid))
    row = get_canvas_row(cid)
    return canvas_to_dict(row)


def get_app_config(key: str) -> str:
    return current_app.config[key]


# --------------------------------------------------------------------------- #
# 路由注册
# --------------------------------------------------------------------------- #
def _register_routes(app: Flask) -> None:
    # ---------------- 页面 ---------------- #
    @app.get("/healthz")
    def healthz():
        try:
            get_db().execute("SELECT 1").fetchone()
            db_ok = True
        except Exception:
            db_ok = False
        return jsonify(ok=db_ok, service="gusu-illustration-tracing", version="1.0.0")

    @app.get("/")
    def index_page():
        rows = get_db().execute(
            """
            SELECT c.*,
                   (SELECT COUNT(*) FROM strokes s WHERE s.canvas_id = c.id) AS stroke_count,
                   (SELECT COUNT(*) FROM export_jobs j
                      WHERE j.canvas_id = c.id AND j.status = 'done') AS export_count
              FROM canvases c
             ORDER BY c.id DESC
            """
        ).fetchall()
        canvases = [dict(r) for r in rows]
        return render_template("index.html", canvases=canvases)

    @app.get("/canvas/<int:cid>")
    def canvas_page(cid: int):
        canvas = canvas_to_dict(get_canvas_row(cid))
        return render_template("canvas.html", canvas=canvas)

    @app.get("/favicon.ico")
    def favicon():
        return ("", 204)

    # ---------------- 底稿 ---------------- #
    @app.post("/api/canvases")
    def create_canvas():
        name = (request.form.get("name") or "").strip()
        f = request.files.get("image")
        if f is None or not f.filename:
            return jsonify(error="missing_image", message="请选择要上传的 PNG 底稿"), 400
        data = f.read()
        if not data:
            return jsonify(error="empty_file", message="上传文件为空"), 400
        try:
            width, height = read_png_dimensions(data)
        except ValueError as exc:
            return jsonify(error="bad_png", message=str(exc)), 400
        try:
            canvas = _save_base_bytes(data, name or f"底稿 {width}×{height}", width, height)
        except Exception as exc:  # noqa: BLE001
            return jsonify(error="save_failed", message=f"底稿保存失败：{exc}"), 500
        return jsonify(canvas), 201

    @app.post("/api/demo-canvas")
    def create_demo_canvas():
        try:
            data = demo_art.load_sample_bytes()
            width, height = demo_art.SAMPLE_WIDTH, demo_art.SAMPLE_HEIGHT
            canvas = _save_base_bytes(data, "演示底稿 · 溪山图", width, height)
        except Exception as exc:  # noqa: BLE001
            return jsonify(error="demo_failed", message=f"演示底稿创建失败：{exc}"), 500
        return jsonify(canvas), 201

    @app.get("/api/canvases/<int:cid>/base")
    def canvas_base(cid: int):
        row = get_canvas_row(cid)
        base_path = Path(current_app.config["DATA_DIR"]) / row["base_path"]
        if not row["base_path"] or not base_path.is_file():
            abort(404)
        return send_file(str(base_path), mimetype="image/png", max_age=3600)

    @app.get("/api/canvases/<int:cid>")
    def canvas_detail(cid: int):
        canvas = canvas_to_dict(get_canvas_row(cid))
        canvas["strokes"] = [stroke_to_dict(r) for r in list_stroke_rows(cid)]
        return jsonify(canvas)

    # ---------------- 笔迹 ---------------- #
    @app.post("/api/canvases/<int:cid>/strokes")
    def add_stroke(cid: int):
        canvas_row = get_canvas_row(cid)  # 404 校验
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="bad_json", message="请求体必须是 JSON"), 400
        kind = body.get("kind")
        if kind not in ("ink", "eraser"):
            return jsonify(error="bad_kind", message="kind 必须是 ink 或 eraser"), 400
        try:
            width = validate_width(body.get("width"))
            color = validate_color(body.get("color"), kind)
            points = validate_points(
                body.get("points"), canvas_row["width"], canvas_row["height"]
            )
        except ValueError as exc:
            return jsonify(error="bad_stroke", message=str(exc)), 400

        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        try:
            seq = db.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM strokes WHERE canvas_id = ?",
                (cid,),
            ).fetchone()[0]
            cur = db.execute(
                "INSERT INTO strokes (canvas_id, seq, kind, points, width, color) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (cid, int(seq), kind, json.dumps(points, separators=(",", ":")), width, color),
            )
            sid = int(cur.lastrowid)
            db.execute("UPDATE canvases SET rev = rev + 1 WHERE id = ?", (cid,))
            rev = db.execute("SELECT rev FROM canvases WHERE id = ?", (cid,)).fetchone()[0]
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise

        row = db.execute("SELECT * FROM strokes WHERE id = ?", (sid,)).fetchone()
        result = stroke_to_dict(row)
        result["rev"] = int(rev)
        return jsonify(result), 201

    @app.delete("/api/canvases/<int:cid>/strokes/<int:sid>")
    def delete_stroke(cid: int, sid: int):
        get_canvas_row(cid)
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        try:
            cur = db.execute(
                "DELETE FROM strokes WHERE id = ? AND canvas_id = ?", (sid, cid)
            )
            if cur.rowcount == 0:
                db.execute("ROLLBACK")
                return jsonify(error="stroke_not_found",
                               message=f"笔迹 {sid} 不属于该底稿或已被撤掉"), 404
            db.execute("UPDATE canvases SET rev = rev + 1 WHERE id = ?", (cid,))
            rev = db.execute("SELECT rev FROM canvases WHERE id = ?", (cid,)).fetchone()[0]
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        return jsonify({"ok": True, "deleted": sid, "rev": int(rev)})

    @app.post("/api/canvases/<int:cid>/clear")
    def clear_strokes(cid: int):
        get_canvas_row(cid)
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        try:
            cur = db.execute("DELETE FROM strokes WHERE canvas_id = ?", (cid,))
            removed = cur.rowcount
            if removed:
                db.execute("UPDATE canvases SET rev = rev + 1 WHERE id = ?", (cid,))
            rev = db.execute("SELECT rev FROM canvases WHERE id = ?", (cid,)).fetchone()[0]
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        return jsonify({"ok": True, "removed": int(removed), "rev": int(rev)})

    @app.post("/api/canvases/<int:cid>/seed-demo-strokes")
    def seed_demo_strokes(cid: int):
        get_canvas_row(cid)
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        try:
            base_seq = db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM strokes WHERE canvas_id = ?", (cid,)
            ).fetchone()[0]
            for i, spec in enumerate(demo_art.DEMO_STROKES, start=1):
                points = validate_points(spec["points"],
                                         demo_art.SAMPLE_WIDTH, demo_art.SAMPLE_HEIGHT)
                db.execute(
                    "INSERT INTO strokes (canvas_id, seq, kind, points, width, color) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (cid, int(base_seq) + i, spec["kind"],
                     json.dumps(points, separators=(",", ":")),
                     float(spec["width"]),
                     validate_color(spec.get("color"), spec["kind"])),
                )
            count = len(demo_art.DEMO_STROKES)
            db.execute("UPDATE canvases SET rev = rev + 1 WHERE id = ?", (cid,))
            rev = db.execute("SELECT rev FROM canvases WHERE id = ?", (cid,)).fetchone()[0]
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        return jsonify({"ok": True, "count": count, "rev": int(rev)}), 201

    # ---------------- 贴片：从本底稿已导出的清稿框取矩形，原像素贴入 ---------------- #
    @app.post("/api/canvases/<int:cid>/patches")
    def create_patch(cid: int):
        canvas_row = get_canvas_row(cid)  # 404 校验
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="bad_json", message="请求体必须是 JSON"), 400
        try:
            spec = validate_patch_request(body, canvas_row)
            crop_bytes, crop_size = crop_source_png(
                spec["job"], spec["sx"], spec["sy"], spec["w"], spec["h"]
            )
        except ValueError as exc:
            return jsonify(error="bad_patch", message=str(exc)), 400

        # 裁片先落盘（内容不可变），再在事务内把贴片作为一笔写入同一顺序表
        crop_name = f"patch_{uuid.uuid4().hex[:16]}.png"
        crop_rel = f"patches/{crop_name}"
        crop_path = Path(current_app.config["DATA_DIR"]) / crop_rel
        crop_path.parent.mkdir(parents=True, exist_ok=True)
        crop_path.write_bytes(crop_bytes)

        db = get_db()
        patch_desc = {
            "source_job": spec["job"]["id"],
            "source_rev": int(spec["job"]["snapshot_rev"] or 0),
            "sx": spec["sx"], "sy": spec["sy"],
            "w": spec["w"], "h": spec["h"],
            "dx": spec["dx"], "dy": spec["dy"],
            "crop": crop_rel,
            "crop_size": list(crop_size),
        }
        db.execute("BEGIN IMMEDIATE")
        try:
            seq = db.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM strokes WHERE canvas_id = ?",
                (cid,),
            ).fetchone()[0]
            cur = db.execute(
                "INSERT INTO strokes (canvas_id, seq, kind, points, width, color, patch) "
                "VALUES (?, ?, 'patch', '[]', 0, '#1c1a17', ?)",
                (cid, int(seq), json.dumps(patch_desc, ensure_ascii=False, separators=(",", ":"))),
            )
            sid = int(cur.lastrowid)
            db.execute("UPDATE canvases SET rev = rev + 1 WHERE id = ?", (cid,))
            rev = db.execute("SELECT rev FROM canvases WHERE id = ?", (cid,)).fetchone()[0]
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise

        row = db.execute("SELECT * FROM strokes WHERE id = ?", (sid,)).fetchone()
        result = stroke_to_dict(row)
        result["rev"] = int(rev)
        return jsonify(result), 201

    @app.get("/api/canvases/<int:cid>/patches/<int:sid>/crop.png")
    def patch_crop_png(cid: int, sid: int):
        get_canvas_row(cid)
        row = get_db().execute(
            "SELECT * FROM strokes WHERE id = ? AND canvas_id = ?", (sid, cid)
        ).fetchone()
        if row is None or row["kind"] != "patch":
            abort(404)
        try:
            desc = json.loads(row["patch"] or "{}")
        except (ValueError, TypeError):
            abort(404)
        rel = desc.get("crop") if isinstance(desc, dict) else None
        if not isinstance(rel, str) or not rel:
            abort(404)
        data_root = Path(current_app.config["DATA_DIR"]).resolve()
        crop_path = (data_root / rel).resolve()
        try:
            crop_path.relative_to(data_root)
        except ValueError:
            abort(404)
        if not crop_path.is_file():
            abort(404)
        return send_file(str(crop_path), mimetype="image/png", max_age=3600)

    # ---------------- 清稿预览（服务端合成，与导出同一渲染器） ---------------- #
    @app.get("/api/canvases/<int:cid>/preview.png")
    def preview_png(cid: int):
        canvas = get_canvas_row(cid)
        rows = list_stroke_rows(cid)
        strokes = [stroke_to_dict(r) for r in rows]
        png_bytes = _render_png(strokes, canvas["width"], canvas["height"])
        patch_count = sum(1 for s in strokes if s["kind"] == "patch")
        resp = send_file(io.BytesIO(png_bytes), mimetype="image/png")
        resp.headers["X-Canvas-Rev"] = str(canvas["rev"])
        resp.headers["X-Stroke-Count"] = str(len(strokes))
        resp.headers["X-Patch-Count"] = str(patch_count)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ---------------- 导出：版本校验 + 快照受理 ---------------- #
    @app.post("/api/canvases/<int:cid>/exports")
    def create_export(cid: int):
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or body.get("preview_rev") is None:
            return jsonify(error="bad_request",
                           message="缺少 preview_rev（请先预览清稿）"), 400
        try:
            preview_rev = int(body["preview_rev"])
        except (TypeError, ValueError):
            return jsonify(error="bad_request", message="preview_rev 非法"), 400

        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        try:
            canvas = db.execute("SELECT * FROM canvases WHERE id = ?", (cid,)).fetchone()
            if canvas is None:
                db.execute("ROLLBACK")
                abort(404)
            current_rev = int(canvas["rev"])
            if preview_rev != current_rev:
                # 预览之后发生过增笔/撤笔：退回，要求重新预览
                db.execute("ROLLBACK")
                return jsonify(
                    error="stale_preview",
                    message="预览之后墨线、橡皮或贴片已有贴入/撤掉等变动，确认已退回，请重新预览清稿。",
                    preview_rev=preview_rev,
                    current_rev=current_rev,
                ), 409

            rows = db.execute(
                "SELECT * FROM strokes WHERE canvas_id = ? ORDER BY seq ASC, id ASC",
                (cid,),
            ).fetchall()
            snapshot = [stroke_to_dict(r) for r in rows]
            job_id = uuid.uuid4().hex
            db.execute(
                "INSERT INTO export_jobs "
                "(id, canvas_id, preview_rev, snapshot_rev, snapshot_json, status) "
                "VALUES (?, ?, ?, ?, ?, 'accepted')",
                (job_id, cid, preview_rev, current_rev,
                 json.dumps(snapshot, ensure_ascii=False)),
            )
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise

        # 受理后按确认瞬间的快照生成；此时另一窗口可以继续描线
        export_path = Path(current_app.config["EXPORT_DIR"]) / f"{job_id}.png"
        try:
            png_bytes = _render_png(snapshot, canvas["width"], canvas["height"])
            export_path.write_bytes(png_bytes)
            db.execute(
                "UPDATE export_jobs SET status = 'done', png_path = ?, width = ?, height = ?, "
                "finished_at = datetime('now') WHERE id = ?",
                (str(export_path), int(canvas["width"]), int(canvas["height"]), job_id),
            )
        except Exception as exc:  # noqa: BLE001
            db.execute(
                "UPDATE export_jobs SET status = 'failed', error = ? WHERE id = ?",
                (repr(exc)[:500], job_id),
            )
            return jsonify(error="render_failed", message=f"导出合成失败：{exc}"), 500

        job = db.execute("SELECT * FROM export_jobs WHERE id = ?", (job_id,)).fetchone()
        return jsonify(job_to_dict(job)), 201

    @app.get("/api/canvases/<int:cid>/exports")
    def list_exports(cid: int):
        get_canvas_row(cid)
        rows = get_db().execute(
            "SELECT * FROM export_jobs WHERE canvas_id = ? ORDER BY rowid DESC LIMIT 100",
            (cid,),
        ).fetchall()
        return jsonify([job_to_dict(r) for r in rows])

    @app.get("/api/exports/<job_id>")
    def get_export(job_id: str):
        row = get_db().execute(
            "SELECT * FROM export_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            abort(404)
        return jsonify(job_to_dict(row))

    @app.get("/api/exports/<job_id>/png")
    def download_export(job_id: str):
        row = get_db().execute(
            "SELECT * FROM export_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            abort(404)
        if row["status"] != "done" or not row["png_path"]:
            return jsonify(error="not_ready", message="导出尚未完成或已失败"), 409
        path = Path(row["png_path"])
        if not path.is_file():
            abort(404)
        download = request.args.get("dl") in ("1", "true", "yes")
        name = f"qinggao_canvas{row['canvas_id']}_{job_id[:8]}.png"
        return send_file(
            str(path),
            mimetype="image/png",
            as_attachment=download,
            download_name=name,
            max_age=0,
        )

    # ---------------- 错误处理 ---------------- #
    @app.errorhandler(404)
    def not_found(_exc):
        if request.path.startswith("/api/"):
            return jsonify(error="not_found", message="资源不存在"), 404
        return ("<h1>404</h1><p>页面不存在，<a href='/'>返回底稿列表</a>。</p>", 404)

    @app.errorhandler(413)
    def too_large(_exc):
        return jsonify(error="too_large",
                       message=f"上传文件超过 {MAX_UPLOAD_BYTES // 1024 // 1024}MB 限制"), 413


def _render_png(strokes: list[dict[str, Any]], width: int, height: int) -> bytes:
    image = render_strokes(
        strokes, width, height, data_dir=current_app.config["DATA_DIR"]
    )
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


# 模块级应用，供 gunicorn `app.server:app` 使用
app = create_app()


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    app.run(host=host, port=port, threaded=True, debug=False)
