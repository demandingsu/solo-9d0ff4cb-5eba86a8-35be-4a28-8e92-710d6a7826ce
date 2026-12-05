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
* ``strokes.kind`` 除 ``ink/eraser`` 外还有 ``patch``（贴片）：贴片与墨线、橡皮
  同表同序，``patch`` 列存 JSON 描述（来源导出作业、源矩形、目标左上角、服务端
  裁好的贴片 PNG 相对路径）。贴片是笔迹表里独立的一行，撤片走同一删除接口。
* ``export_jobs.snapshot_json`` 固化确认瞬间的全部笔迹（含贴片描述），导出只按快照渲染，
  与确认之后另一窗口的增笔/撤片彻底隔离。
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
    kind        TEXT NOT NULL CHECK (kind IN ('ink', 'eraser', 'patch')),
    points      TEXT NOT NULL DEFAULT '[]',        -- JSON: [[x, y], ...]，底稿像素坐标；贴片为 []
    width       REAL NOT NULL DEFAULT 4,
    color       TEXT NOT NULL DEFAULT '#1c1a17',
    patch       TEXT NOT NULL DEFAULT '',          -- kind='patch' 时的 JSON 贴片描述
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


def _migrate_legacy_strokes(con: sqlite3.Connection) -> None:
    """把旧版 ``strokes``（无 patch 列、kind 仅 ink/eraser）重建为新结构。

    SQLite 不能直接改 CHECK 约束，故按标准 rebuild-table 流程拷贝数据；
    新库由 SCHEMA 直接建出，``patch`` 列存在时本函数立即返回。
    """
    cols = {r[1] for r in con.execute("PRAGMA table_info(strokes)").fetchall()}
    if "patch" in cols:
        return
    con.executescript(
        """
        CREATE TABLE strokes_new (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            canvas_id   INTEGER NOT NULL REFERENCES canvases(id) ON DELETE CASCADE,
            seq         INTEGER NOT NULL,
            kind        TEXT NOT NULL CHECK (kind IN ('ink', 'eraser', 'patch')),
            points      TEXT NOT NULL DEFAULT '[]',
            width       REAL NOT NULL DEFAULT 4,
            color       TEXT NOT NULL DEFAULT '#1c1a17',
            patch       TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL DEFAULT (datetime('now'))
        );
        INSERT INTO strokes_new
            (id, canvas_id, seq, kind, points, width, color, patch, created_at)
        SELECT id, canvas_id, seq, kind, points, width, color, '', created_at
          FROM strokes;
        DROP TABLE strokes;
        ALTER TABLE strokes_new RENAME TO strokes;
        CREATE INDEX IF NOT EXISTS idx_strokes_canvas_seq
            ON strokes(canvas_id, seq, id);
        """
    )
    con.commit()


def init_db(app: Flask) -> None:
    data_dir = Path(app.config["DATA_DIR"])
    (data_dir / "uploads").mkdir(parents=True, exist_ok=True)
    (data_dir / "exports").mkdir(parents=True, exist_ok=True)
    (data_dir / "patches").mkdir(parents=True, exist_ok=True)
    db_path = Path(app.config["DB_PATH"])
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # 初始化用独立连接；executescript 会先提交当前事务
    con = sqlite3.connect(db_path, timeout=20.0)
    try:
        con.executescript(SCHEMA)
        _migrate_legacy_strokes(con)
        con.execute("PRAGMA journal_mode = WAL")
        con.commit()
    finally:
        con.close()


def register_db(app: Flask) -> None:
    app.teardown_appcontext(close_db)
