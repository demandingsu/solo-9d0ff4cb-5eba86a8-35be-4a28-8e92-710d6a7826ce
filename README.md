# 古籍插图描线校对台

给古籍插图描线用的 Flask 小工作台：上传一张 PNG 当底稿，校对员在网页上用**墨线**和**橡皮**逐笔描图；
所有笔迹（含橡皮笔）按落笔顺序存入 SQLite，可以从**笔迹表撤掉任意一笔**，剩余笔迹按原顺序成图；
橡皮只擦它之前的墨线，后来补的墨线始终保留。校对员先看**不含底稿的透明清稿预览**，
再**确认导出透明 PNG**；预览后若有增笔或撤笔，确认会被退回并要求重新预览。
导出按确认瞬间的画面快照生成，另一个窗口可以同时接着描。

技术栈：Flask 3 + SQLite（WAL）+ Pillow（服务端顺序合成）+ 原生 Canvas/JS 前端 + Docker Compose。
无前端构建、无外部 CDN 依赖。

---

## 1. 功能对照（需求逐条落实）

| 需求 | 实现 |
| --- | --- |
| Flask 描线页，上传 PNG 当底稿 | `POST /api/canvases`（multipart，校验 PNG 魔数与 Pillow 解码、长边 ≤2560）；描线页 `/canvas/<id>` 以原图为底图叠加同尺寸 Canvas |
| 墨线和橡皮笔存入 SQLite | `strokes` 表 `kind IN ('ink','eraser')`，点列 JSON、笔宽、墨色、`seq` 落笔序号 |
| 从笔迹表撤掉任意一笔 | 右侧笔迹表每笔有「撤笔」，`DELETE /api/canvases/<cid>/strokes/<sid>` 按 id 删除任意位置的笔；前端与服务端都按 `seq` 重绘剩余笔 |
| 剩下的笔按落笔顺序成图 | 客户端 `paintStroke` 与服务端 `app/render.py` 均 `ORDER BY seq, id` 顺序回放 |
| 橡皮只擦它之前的墨线 | 顺序回放中橡皮用 `destination-out`（客户端）/ 覆盖率遮罩 × alpha（服务端），只影响已合成的前置笔迹；其后的墨线不受影响 |
| 先预览清稿，再确认导出透明 PNG，底稿不入图 | `GET /api/canvases/<id>/preview.png` 与 `POST .../exports` 都只由笔迹合成透明 RGBA；底稿文件从不参与渲染。预览模态用棋盘格展示透明 |
| 预览后若有增笔或撤笔，确认时退回并提示重看 | 每个底稿有单调 `rev`；预览响应头 `X-Canvas-Rev`；确认回传 `preview_rev`，事务内比对，不一致返回 `409 stale_preview`，前端红色横幅 + Toast 提示并自动重新预览 |
| 导出一经受理就按确认时画面生成，另一窗口可接着描 | 确认事务 `BEGIN IMMEDIATE` 内校验 rev 并把全部笔迹写入 `export_jobs.snapshot_json`；PNG 只按快照渲染落盘；之后其他窗口增笔不影响该作业 |
| Docker Compose 启动并在网页演示 | `docker compose up --build` 后访问 http://localhost:8000 ；仓库内置「溪山图」演示底稿与 14 笔配套笔迹（含错线/橡皮/补线剧情），可一键体验 |

附加能力：笔宽 1–40、三种墨色（墨黑/黛蓝/朱砂）、底稿浓度滑块、点行在图上定位、
清空全部、导出记录与下载、健康检查、触摸/Pointer 落笔、快捷键 `B`/`E`/`Esc`。

## 2. 快速开始

### 方式 A：Docker Compose（推荐，与交付要求一致）

```bash
cd /workspace
docker compose up --build -d
# 等待健康检查通过
docker compose ps
# 打开网页
open http://localhost:8000        # Linux: xdg-open http://localhost:8000
```

- 数据持久化在宿主机 `./data/`：`app.db`（SQLite）、`uploads/`（底稿）、`exports/`（导出 PNG）。
- 停止：`docker compose down`（数据保留）；彻底清空：`rm -rf data/app.db data/uploads/* data/exports/*`。
- 服务镜像内以 gunicorn（gthread，1 worker × 8 线程）运行 `app.server:app`，健康检查访问 `/healthz`。
- 端口默认映射 `8000:8000`，可在 `docker-compose.yml` 修改。

### 方式 B：本机直接运行

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
bash scripts/run_local.sh          # 或 python -m app.server
# http://localhost:8000
```

> 本交付所在的构建沙箱没有 Docker 守护进程（无 `docker` CLI/ socket、无 root），
> 因此 Compose 未能在沙箱内实际 `up`；已用 PyYAML 校验 Compose/Dockerfile 结构，
> 并用 Dockerfile 中**完全相同的 gunicorn 命令**在本机跑通全部自测（见第 5 节与 `tests/artifacts/selftest_report.txt`）。

## 3. 网页演示脚本（约 3 分钟）

1. 打开 http://localhost:8000 ，点「**使用内置演示底稿「溪山图」**」（或上传自己的 PNG）。
2. 进入描线页后点右上角「**载入演示笔迹**」：右侧笔迹表出现 14 笔——
   远山、松树、亭台、小舟，其中**第 7 笔是斜穿亭台的描错杂线**，第 8 笔是擦树干的橡皮，
   第 9 笔是橡皮之后补的树干线。
3. 在笔迹表第 7 行点「**撤笔**」并确认：错线立即消失，其余 13 笔（含后面补的亭台/树干线）顺序与形态不变。
   （也可以亲手用墨线/橡皮画几笔，再在表里撤任意一笔。）
4. 点「**预览清稿**」：弹窗中棋盘格上是服务端合成的透明清稿，元信息显示 `rev` 与笔数；底稿纸色不在图中。
5. **两窗口演示**：另开一个浏览器窗口/标签打开同一底稿，用墨线补一笔；回到预览窗口点「**确认导出透明 PNG**」
   ——服务端返回 409，弹窗提示「确认已退回…请重新预览」，并自动刷新到新 rev。
6. 再点「确认导出透明 PNG」：出现绿色受理提示与「下载透明 PNG」按钮；导出记录面板新增作业。
   此时在另一窗口继续描线，已生成的作业 PNG 仍是确认瞬间的画面（可用 `tests/self_test.py` 的像素断言复核）。
7. 下载的 PNG 与底稿同尺寸、RGBA 透明背景、不含底稿。

浏览器自动化演示（真实鼠标/双页面 + 截图 + 下载核验）：

```bash
pip install playwright && python -m playwright install chromium   # 或用系统 Chromium：--executable-path
python3 tests/browser_demo.py --base-url http://127.0.0.1:8000
# 截图：tests/artifacts/screenshots/01..09*.png；下载核验：tests/artifacts/browser_export.png
```

## 4. 架构与数据模型

```
/workspace
├── Dockerfile              # python:3.12-slim + gunicorn，COPY app/templates/static
├── docker-compose.yml      # 单服务，8000 端口，./data:/data 卷，healthcheck
├── requirements.txt        # Flask / Pillow / gunicorn
├── app/
│   ├── server.py          # Flask 应用工厂 + 全部页面/API 路由 + rev 校验 + 快照导出
│   ├── db.py              # SQLite 连接(WAL, 每请求连接, 显式 BEGIN IMMEDIATE) + schema
│   ├── render.py           # 顺序合成器：覆盖率遮罩 + 超采样抗锯齿；ink=alpha 叠印, eraser=alpha 相乘
│   ├── demo_art.py        # 程序化生成「溪山图」底稿 + 14 笔演示笔迹
│   └── assets/sample_base.png
├── templates/             # base / index / canvas（Jinja，中文 UI）
├── static/css/app.css     # 纸墨主题、响应式、棋盘格预览
├── static/js/
│   ├── index.js           # 上传/拖放/演示底稿
│   └── desk.js            # 指针落笔、顺序重绘、笔迹表、预览 rev、409 处理、导出记录
├── scripts/generate_sample.py、run_local.sh
├── tests/
│   ├── self_test.py       # 60 项 HTTP+像素+并发+SQLite 审计自测（可自起服务或打 --base-url）
│   └── browser_demo.py     # Playwright 双窗口网页演示与截图
└── data/                  # 运行时数据（gitignore；compose 挂载点）
    ├── app.db
    ├── uploads/
    └── exports/
```

SQLite 三张表：

- `canvases(id, name, base_path, width, height, rev, created_at)`：`rev` 为画面版本，每次增/删/清笔 +1。
- `strokes(id, canvas_id, seq, kind, points JSON, width, color, created_at)`：`seq` 为画布内落笔序号，
  删除中间笔后保留序号空洞，成图只认顺序。
- `export_jobs(id uuid, canvas_id, preview_rev, snapshot_rev, snapshot_json, status, png_path, ...)`：
  受理即固化快照；`status=done/failed`；PNG 存 `data/exports/<job_id>.png`。

### 关键并发/一致性设计

1. **预览版本令牌**：预览 PNG 响应带 `X-Canvas-Rev`；确认必须原样回传。
2. **确认事务**：`BEGIN IMMEDIATE` 拿写锁 → 读 `rev` 比对 → 不匹配回滚并 409；
   匹配则按 `seq` 取全部笔迹、序列化进 `snapshot_json`、插入作业，提交。
   并发的增笔事务会在写锁上排队（`busy_timeout=20s` + WAL），因此「比对/快照」与「版本推进」不会交错。
3. **快照渲染**：PNG 在事务外按内存快照渲染写盘；之后任何窗口的增删都不改变该作业。
4. **橡皮语义的正确实现**：服务端为每笔生成超采样 L 覆盖率遮罩；
   橡皮执行 `alpha := alpha * (1 - coverage)`（等价 Canvas `destination-out`），
   所以橡皮永远只擦除回放中排在它前面的内容；客户端用同一算子实时绘制，两端语义一致。
5. **透明与抗锯齿**：墨线用「常量墨色 + 覆盖率 alpha」建层后 `alpha_composite`（非预乘，颜色不发暗）；
   2× 超采样遮罩经 LANCZOS 缩回；圆头/圆接由线段 + 每点圆盘保证，与 Canvas `lineCap/Join=round` 对齐。

## 5. 实测结果

### 5.1 端到端自测 `tests/self_test.py`

在本沙箱用用户态 Python 3.11 + Flask 3.1 + Pillow 13 运行（脚本自动拉起临时 SQLite 服务）：

```
=== 自测结果：60 通过 / 0 失败 / 共 60 项 ===   （退出码 0）
```

完整输出：`tests/artifacts/selftest_report.txt`；关键证据图：`tests/artifacts/01..10_*.png`。

覆盖与结论：

- **交叠笔迹**：一横（A）一竖（B）8px 墨线十字交叠，交点两侧像素断言为墨；
  服务端合成图中圆头/接缝正常（见 `01_preview_A_B_E_C.png`）。
- **橡皮只擦之前的墨线**：橡皮走廊同时切断 A、B，交点 `(240,90)` alpha=0；
  橡皮之后的补线 C（y=96）在走廊内完整保留，`(240,96)` 为 `(28,26,23,255)`。
- **撤任意一笔**：删除错墨线 A 后 rev 5，A 两端采样点变透明，B（上下段）与 C 全部保留，
  笔迹表顺序为 `[(2,ink),(3,eraser),(4,ink)]`（`02_after_delete_wrong_A.png`）。
  另一个用例删除**橡皮笔**后，被擦出缺口的整条墨线恢复（`07/08` 对比图）。
- **底稿不入图**：导出图中扫描不到底稿纸色/印章暖色（所有不透明像素均为深色笔迹）；四角透明。
- **预览过期退回**：rev5 预览 → 增笔 D（rev6）→ 用 rev5 确认得 `409 stale_preview`（current_rev=6）；
  重新预览 rev7 后确认成功，J2 同时含 G/D/C（`06_export_J2_rev7_all.png`）。
- **两窗口快照隔离**：J1 在 rev5 受理后，窗口二增 D；再次下载 J1，D 所在的非交叠点 `(120,280)` 仍透明，
  而当时最新预览 rev6 同点为墨（`04` vs `05`）。
- **并发竞态**：8 轮双线程同时「确认导出（持旧 rev）」与「增笔」：
  导出先拿锁的轮次，其成功作业 PNG 经像素核验不含本轮新点；增笔先提交的轮次，导出收到 409；
  本轮实测 5 轮导出受理 / 3 轮退回（不同运行比例会变化，两种结果都是设计内不变量）；
  最终 rev 导出包含全部 8 个并发新点（`09/10`）。
- **SQLite 审计**：直接打开库核对 `strokes` 主底稿最终 5 行（B/E/C/D/G，A 已删）、
  `export_jobs.snapshot_json` 中 J1 为 rev5 且不含 D 的坐标、墨线与橡皮同表 `kind` 正确。
- **输入校验**：伪装 PNG 的文本 → 400；非法 kind/空点列 → 400；缺 `preview_rev` → 400；
  不存在的笔迹/作业 → 404；首页与描线页 HTML 关键元素齐全。

用 Dockerfile 同款 gunicorn 命令（`gthread -w1 --threads8`）在 8001 端口运行同一套外部模式自测：
**55 通过 / 0 失败**（外部模式不含脚本内 SQLite 直连审计 5 项，那 5 项在自起服务模式执行）。

### 5.2 浏览器双窗口演示 `tests/browser_demo.py`

用 Playwright 驱动真实 Chromium（本沙箱因 Playwright 自带浏览器 CDN 极慢，改用 `apt` 下载 Debian Chromium 156 及其依赖、`dpkg-deb -x` 解压到 `/tmp/chromium-root`，以 `--executable-path` 接入；并装入文泉驿微米黑/AR PL UMing 中文字体），在**两个浏览器页面**中走完整流程：

```
[browser-demo] 浏览器演示检查：12/12 通过；截图 tests/artifacts/screenshots
```

12 项断言全部通过：UI 真实鼠标画出 5 笔并进入笔迹表 → 原生 confirm 后在笔迹表撤掉第 3 笔错线（剩 4 笔）
→ 预览元信息 `rev 6 · 4 笔 · 960×640` → 窗口二打开同一底稿（载入 4 笔）新增 1 笔朱砂长线（rev 7）
→ 窗口一确认被服务端 409 退回，横幅与 Toast 提示“确认已退回…请重新预览”，并自动重新预览到 rev 7
→ 再次确认成功（作业 `c114fdfb` 按 rev 7 快照受理）→ 浏览器下载 `browser_export.png` 经像素核验：
尺寸 960×640、窗口二朱砂线中点为 `(158,43,37,255)`、已撤错线中点 `(700,300)` 透明、四角全透明；导出记录面板出现作业行。

截图（中文渲染正常，均为本次真实运行产物）：

| 截图 | 内容 |
| --- | --- |
| `tests/artifacts/screenshots/01_index.png` | 首页：上传区、底稿列表（含内置演示底稿 14 笔）、五步流程 |
| `tests/artifacts/screenshots/02_canvas_loaded.png` | 上传 PNG 后进入描线页，底稿以 55% 浓度显示 |
| `tests/artifacts/screenshots/03_window1_five_strokes.png` | 窗口一画出 5 笔（交叠山脊、错线、橡皮、补线）与笔迹表 5 行 |
| `tests/artifacts/screenshots/04_after_delete_stroke3.png` | 笔迹表撤掉第 3 笔错线后剩 4 笔 |
| `tests/artifacts/screenshots/05_preview_clean.png` | 清稿预览 rev 6：棋盘格透明、仅 4 笔、下载按钮未出现 |
| `tests/artifacts/screenshots/06_window2_adds_stroke.png` | 窗口二打开同一底稿并补朱砂长线 |
| `tests/artifacts/screenshots/07_stale_confirm_rejected.png` | **确认被 409 退回**：黄色横幅提示重看，已自动刷新到 rev 7（含窗口二新线） |
| `tests/artifacts/screenshots/08_export_success.png` | 重新确认成功：绿色受理横幅（作业号 + 快照 rev）、下载按钮出现 |
| `tests/artifacts/screenshots/11_seeded_workbench.png` | 内置「溪山图」14 笔演示工作台全貌（第 7 笔错线、第 8 笔橡皮在表中可见） |
| `tests/artifacts/screenshots/12_seeded_preview.png` | 内置演示底稿的服务端清稿预览（错线待撤） |

演示下载文件：`tests/artifacts/browser_export.png`；结构化结果：`tests/artifacts/screenshots/browser_demo_result.json`；
运行日志：`tests/artifacts/browser_demo.log`。复现命令：

```bash
pip install playwright
# 方式一：playwright install chromium（网络允许时）
# 方式二：使用系统/解压 Chromium
python3 tests/browser_demo.py --base-url http://127.0.0.1:8000 \
    [--executable-path /path/to/chromium]
python3 tests/capture_shots.py --canvas-id 1 [--executable-path /path/to/chromium]
```

### 5.3 容器化校验

- `docker compose config` 等价的结构化校验（PyYAML 解析 + 关键项断言）通过：
  build context/Dockerfile 存在、`8000:8000`、`./data:/data`、healthcheck CMD、Dockerfile 内
  依赖安装与 `app.server:app` 启动命令齐全。
- 本机无 Docker 守护进程，未执行真实 `docker compose build/up`；镜像构建依赖（Flask/Pillow/gunicorn）
  在同版本 Python 3.11/3.12 生态均有 wheel，Dockerfile 无额外系统包需求（Pillow wheel 自带运行库）。

## 6. 余项与已知限制

1. **沙箱无 Docker 守护进程**：本构建环境只有容器内 uid 1001、无 `docker` CLI/ socket、无 sudo，
   因此 Compose 未在沙箱内真实 `build/up`；交付物按标准 Compose v2 编写并通过 PyYAML 结构校验，
   应用已用与 Dockerfile 完全相同的 gunicorn 命令（`gthread -w1 --threads8`）实测 55 项外部模式检查、
   并用 `python -m app.server` 自起服务跑通 60 项全量检查。在带 Docker 的机器上执行
   `docker compose up --build` 即可启动（健康检查通过后访问 http://localhost:8000）。
2. **无头浏览器环境**：Playwright 自带 Chromium CDN 在本沙箱单连接仅约 30KB/s、10 分钟未完成下载；
   改用 Debian 官方源下载 Chromium 156 + 依赖 deb 解压运行，Playwright 经 `executable_path` 驱动成功，
   双窗口演示 12/12 通过（见 5.2）。真实用户使用 Chrome/Edge/Firefox/Safari 访问无需任何额外配置。
3. 未做用户登录/多租户：单校对台场景，所有底稿在首页列表共享；如需多人账号可再加 `users` 表与会话。
4. 笔迹点列未做抽稀/平滑：依赖 Pointer 事件密度，快速拖笔时浏览器端按线段直连（圆接）；
   服务端与客户端一致。超大底稿（长边 >2560）被拒绝；如需更高分辨率可调整 `MAX_SIDE` 与渲染超采样。
5. 导出为同步合成（单笔作业通常毫秒级～百毫秒级）；若未来笔迹量到数万笔，可把导出改为后台 worker + 作业轮询
   （表结构已预留 `status/finished_at`）。
6. `data/` 为运行时目录，不入库；`tests/artifacts/` 为自测证据，亦被 gitignore。
