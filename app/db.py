"""SQLite 持久层：底稿（canvas）、笔迹（stroke）、导出作业（export_job）。

设计要点
--------
* 每请求一个连接（Flask g），连接使用 ``isolation_level=None``（自动提交模式），
  所有需要原子性的地方显式 ``BEGIN IMMEDIATE`` / ``COMMIT``，避免 sqlite3
  隐式事务带来的竞态。
* ``canvases.rev`` 是单调递增的画面版本号：任何增笔/撤笔/清空都 +1。
  预览时把 rev 交给前端，确认导出时回传；服务端比对，不一致即退回（409）。
* ``strokes.seq`` 是该底稿内的落笔序号（单调追加，删除中间笔后保留空洞），
  成图严格 ``ORDER BY seq, id``——撤掉任意一笔后，其余笔仍按原落笔顺序成图。
* ``export_jobs.snapshot_json`` 固化确认瞬间的全部笔迹，导出只按快照渲染，
  与确认之后另一窗口的增笔彻底隔离。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from flask import Flask, current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS canvases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    base_path   TEXT NOT NULL DEFAULT '',          -- 相对 DATA_DIR 的 PNG 路径
    width       INTEGER NOT NULL,
    height      INTEGER NOT NULL,
    rev         INTEGER NOT NULL DEFAULT 0,       -- 画面版本，每次笔迹变动 +1
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS strokes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    canvas_id   INTEGER NOT NULL REFERENCES canvases(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,                  -- 落笔顺序（画布内单调）
    kind        TEXT NOT NULL CHECK (kind IN ('ink', 'eraser')),
    points      TEXT NOT NULL,                     -- JSON: [[x, y], ...]，底稿像素坐标
    width       REAL NOT NULL,
    color       TEXT NOT NULL DEFAULT '#1c1a17',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_strokes_canvas_seq
    ON strokes(canvas_id, seq, id);

CREATE TABLE IF NOT EXISTS export_jobs (
    id            TEXT PRIMARY KEY,               -- uuid hex
    canvas_id     INTEGER NOT NULL REFERENCES canvases(id) ON DELETE CASCADE,
    preview_rev   INTEGER NOT NULL,               -- 前端预览所持版本
    snapshot_rev  INTEGER NOT NULL,               -- 确认时服务端实际版本
    snapshot_json TEXT NOT NULL,                  -- 确认瞬间的笔迹快照
    status        TEXT NOT NULL DEFAULT 'accepted'
                  CHECK (status IN ('accepted', 'done', 'failed')),
    png_path      TEXT,
    width         INTEGER,
    height        INTEGER,
    error         TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at   TEXT
);

CREATE INDEX IF NOT EXISTS idx_export_jobs_canvas
    ON export_jobs(canvas_id, created_at);
"""


def get_db() -> sqlite3.Connection:
    """返回当前请求复用的 SQLite 连接。"""
    if "db" not in g:
        db_path = current_app.config["DB_PATH"]
        conn = sqlite3.connect(
            db_path, timeout=20.0, isolation_level=None, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 20000")
        # WAL 让“另一窗口持续描线”与导出读取可以更好地并发
        conn.execute("PRAGMA journal_mode = WAL")
        g.db = conn
    return g.db


def close_db(_exc: BaseException | None = None) -> None:
    db = g.pop("db", None)
    if db is not None:
        try:
            db.close()
        except sqlite3.Error:
            pass


def init_db(app: Flask) -> None:
    data_dir = Path(app.config["DATA_DIR"])
    (data_dir / "uploads").mkdir(parents=True, exist_ok=True)
    (data_dir / "exports").mkdir(parents=True, exist_ok=True)
    db_path = Path(app.config["DB_PATH"])
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # 初始化用独立连接；executescript 会先提交当前事务
    con = sqlite3.connect(db_path, timeout=20.0)
    try:
        con.executescript(SCHEMA)
        con.execute("PRAGMA journal_mode = WAL")
        con.commit()
    finally:
        con.close()


def register_db(app: Flask) -> None:
    app.teardown_appcontext(close_db)
