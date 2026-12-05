# 古籍插图描线校对台

给古籍插图描线用的 Flask 小工作台：上传一张 PNG 当底稿，校对员在网页上用**墨线**和**橡皮**逐笔描图；
所有笔迹（含橡皮笔、**贴片**）按落笔顺序存入 SQLite，可以从**笔迹表撤掉任意一条**，剩余条目按原顺序成图；
橡皮只擦它之前的墨线和贴片，后来补的墨线/贴片始终保留。
同一页要描两处相同纹样时，可以从本底稿**已导出的清稿**中框取一个矩形，按**原像素大小（1:1）**贴到画布指定位置：
贴片透明处露出原有墨线，贴片在笔迹表单列一笔、刷新后仍在，预览与导出都包含贴片。
校对员先看**不含底稿的透明清稿预览**，再**确认导出透明 PNG**；预览后若有增笔/撤笔或贴入/撤掉贴片，确认会被退回并要求重新预览。
导出按确认瞬间的画面快照生成（贴片按确认画面出图），另一个窗口可以同时接着描。

技术栈：Flask 3 + SQLite（WAL）+ Pillow（服务端顺序合成）+ 原生 Canvas/JS 前端 + Docker Compose。
无前端构建、无外部 CDN 依赖。

---

## 1. 功能对照（需求逐条落实）

| 需求 | 实现 |
| --- | --- |
| Flask 描线页，上传 PNG 当底稿 | `POST /api/canvases`（multipart，校验 PNG 魔数与 Pillow 解码、长边 ≤2560）；描线页 `/canvas/<id>` 以原图为底图叠加同尺寸 Canvas |
| 墨线和橡皮笔存入 SQLite | `strokes` 表 `kind IN ('ink','eraser','patch')`，点列 JSON、笔宽、墨色、`seq` 落笔序号；`patch` 列存贴片描述 JSON |
| 从笔迹表撤掉任意一笔/一块贴片 | 右侧笔迹表每笔有「撤笔」、贴片行有「撤片」，共用 `DELETE /api/canvases/<cid>/strokes/<sid>` 按 id 删除任意位置条目；前端与服务端都按 `seq` 重绘剩余条目 |
| 剩下的条目按落笔顺序成图 | 客户端 `paintStroke`/`paintPatch` 与服务端 `app/render.py` 均 `ORDER BY seq, id` 顺序回放 |
| 橡皮只擦它之前的墨线和贴片 | 顺序回放中橡皮用 `destination-out`（客户端）/ 覆盖率遮罩 × alpha（服务端）对**当前整张合成图**做 alpha 相乘，只影响已合成的前置墨线与贴片；其后的墨线/贴片不受影响 |
| **从已导出清稿框取矩形，原像素贴到指定位置** | 贴片来源限定为本底稿 `status=done` 的导出作业 PNG；`POST /api/canvases/<cid>/patches` 校验来源同底稿、矩形不越界、落点至少与画布相交，服务端用 Pillow 按源矩形**原样裁出** `data/patches/patch_<uuid>.png`（尺寸恰为 w×h），描述（源作业/源矩形/落点/裁片相对路径）写入 `strokes.patch`。前端「贴片」对话框支持在清稿上真实拖框、数字精校 X/Y/W/H、数字填落点或「在画布上点选位置」（跟随鼠标的半透明幽灵框，点击点为贴片中心）；两端绘制均 1:1 不缩放 |
| **贴片透明处露出原有墨线** | 裁片是带透明通道的清稿局部，按序 source-over 叠到此前条目之上；裁片透明像素不改变底图，自然露出排在贴片之前的墨线/橡皮结果。像素自测对「贴片墨点」「透明露出点」「交叠点」分别断言 |
| **贴片在笔迹表单列一笔** | 贴片与墨线/橡皮同表同序，表中独立「贴片」徽标、`宽/尺寸` 列显示 `w×h`、`点/框` 列显示「框选矩形」；可「定位」（图上红色虚线框）与「撤片」 |
| **撤掉任一块后按原顺序成图** | 撤片走统一删除并 `rev+1`；自测覆盖：撤贴片后纹样消失而其下墨线保留、撤橡皮后被擦贴片恢复、橡皮在贴片之前时不影响后贴贴片 |
| **刷新页面后仍能看到当前贴片** | 贴片描述在 SQLite、裁片在 `data/patches/`；`GET /api/canvases/<id>` 返回 `patch` 与 `crop_url`，前端载入裁片重建图层；Playwright 全新上下文打开同一 URL，直接读 `<canvas>` 像素确认贴片仍在（`tests/artifacts/screenshots/patch_08_seeded_after_refresh.png`） |
| 预览要显示贴片 | `preview.png` 与导出共用含 patch 分支的 `render_strokes`；响应新增 `X-Patch-Count`；预览元信息显示「服务端合成条目 N 条（含贴片 P 块）」 |
| 先预览清稿，再确认导出透明 PNG，底稿不入图 | `GET /api/canvases/<id>/preview.png` 与 `POST .../exports` 都只由笔迹+贴片合成透明 RGBA；底稿文件从不参与渲染。预览模态用棋盘格展示透明 |
| 预览后若有增笔/撤笔或贴入/撤掉贴片，确认时退回并提示重看 | 每个底稿有单调 `rev`；贴片创建与删除都 `rev+1`；预览响应头 `X-Canvas-Rev`；确认回传 `preview_rev`，事务内比对，不一致返回 `409 stale_preview`，前端黄色横幅 + Toast 并自动重新预览（浏览器双窗口实测贴片后另一窗口增线触发退回） |
| 导出一经受理，贴片就按那次确认的画面出图 | 确认事务 `BEGIN IMMEDIATE` 内校验 rev 并把全部条目（含贴片描述）序列化进 `export_jobs.snapshot_json`；PNG 只按快照渲染落盘；裁片内容不可变、撤片不删裁片文件，历史快照可重复核验；之后其他窗口增删不影响该作业 |
| Docker Compose 启动并在描线页演示 | `docker compose up --build` 后访问 http://localhost:8000 ；仓库内置「溪山图」演示底稿与 14 笔配套笔迹（含错线/橡皮/补线剧情）；`python3 scripts/seed_patch_demo.py` 一键播种一份**带当前贴片**的工作台（清稿框取小舟纹样复制到左下），打开 `/canvas/1` 即可演示 |

附加能力：笔宽 1–40、三种墨色（墨黑/黛蓝/朱砂）、底稿浓度滑块、点行在图上定位、
清空全部、导出记录与下载、健康检查、触摸/Pointer 落笔、快捷键 `B`/`E`/`Esc`、
旧版 SQLite 库（`strokes` 无 `patch` 列、CHECK 仅 ink/eraser）启动时自动 rebuild 表迁移并保留全部旧笔迹。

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

- 数据持久化在宿主机 `./data/`：`app.db`（SQLite）、`uploads/`（底稿）、`exports/`（导出 PNG）、`patches/`（贴片裁片 PNG）。
- 停止：`docker compose down`（数据保留）；彻底清空：`rm -rf data/app.db data/app.db-* data/uploads/* data/exports/* data/patches/*`。
- 服务镜像内以 gunicorn（gthread，1 worker × 8 线程）运行 `app.server:app`，健康检查访问 `/healthz`。
- 端口默认映射 `8000:8000`，可在 `docker-compose.yml` 修改。
- 想直接看到贴片效果：服务起来后另开终端执行
  `python3 scripts/seed_patch_demo.py --base-url http://localhost:8000`
  （纯标准库；会创建「溪山图」底稿、载入 14 笔演示笔迹、导出一份清稿，并从清稿框取小舟纹样以 1:1 贴到左下，输出 `/canvas/<id>` 地址）。

### 方式 B：本机直接运行

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
bash scripts/run_local.sh          # 或 python -m app.server
# http://localhost:8000
```

> 本交付所在的构建沙箱没有 Docker 守护进程（无 `docker` CLI/ socket、无 root），
> 因此 Compose 未能在沙箱内实际 `up`；已用 PyYAML 校验 Compose/Dockerfile 结构，
> 并用 Dockerfile 中**完全相同的 gunicorn 命令**（`gthread -w1 --threads8`）在本机 8000 端口
> 跑起服务、播种贴片演示数据，跑通全部自测（见第 5 节与 `tests/artifacts/selftest_report.txt`、
> `tests/artifacts/patch_selftest_report.txt`），并用解压版 Chromium 驱动真实浏览器完成
> 贴片双窗口演示（26/26）。在带 Docker 的机器上 `docker compose up --build` 即可复现。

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

### 3.1 贴片演示脚本（同一页两处相同纹样，约 4 分钟）

最快路径：服务启动后执行 `python3 scripts/seed_patch_demo.py`，直接得到一个已带贴片的工作台
（本次交付的 `./data` 即按此播种，首页可见「演示底稿 · 溪山图」#1，打开 `/canvas/1` 即是下图状态，
证据截图 `tests/artifacts/screenshots/patch_08_seeded_after_refresh.png`）。手动走一遍：

1. 进入「溪山图」描线页，点「**载入演示笔迹**」（14 笔），再点「**预览清稿**」→「**确认导出透明 PNG**」，
   得到第一份「已导出的清稿」（右侧导出记录出现作业行，记为 SRC）。
2. （可选）用墨线在画面左下画一条横线，作为贴片透明处要露出的「原有墨线」。
3. 点工具栏「**贴片**」：对话框第 1 步列出本底稿所有已导出清稿（缩略图 + 作业号 + 快照 rev + 时间），
   点选刚生成的 SRC。
4. 第 2 步在清稿图上**按住拖框**，框住画面中部的「小舟+桅杆」纹样（也可直接填 X/Y/W/H；
   演示用矩形 `(460,420,200×120)`）；读数提示「源矩形 … · 贴入时 1:1 不缩放」。
5. 第 3 步可直接填落点 X/Y（左上角）点「**贴入画布**」，或点「**在画布上点选位置**」：
   对话框暂时收起，画布上出现跟随鼠标的半透明贴片幽灵框（点击点为贴片中心），
   在左下水面位置点一下（演示点 `(220,530)`，即左上角 `(120,470)`）。
6. 贴片立即画到画布上（1:1 原像素），透明处露出底下墨线；右侧笔迹表新增第 15 行
   「**贴片 200×120**」，保存状态显示「已载入 15 条历史笔迹（含贴片 1 块）」。
   此时画面上有**两处相同的小舟纹样**：中部原舟（来自笔迹）与左下贴片舟。
7. 点「**预览清稿**」：棋盘格清稿中贴片完整出现，元信息为 `rev … · 服务端合成条目 16 条（含贴片 1 块）`。
8. **重看闸门**：另开一个标签打开同一底稿补一笔（或贴/撤一块贴片），回到预览弹窗点「确认导出」
   → 服务端返回 409，黄色横幅提示「确认已退回…请重新预览」并自动刷新到新 rev（截图 `patch_05_stale_rejected.png`）。
9. 再点「确认导出透明 PNG」：绿色受理提示给出作业号与快照 rev，下载的 PNG 经像素核验：
   贴片桅杆/舟底副本为墨、贴片透明点露出第 2 步的横线、贴片空白角透明、原舟仍在、四角全透明
   （`tests/artifacts/patch_browser_export.png`）。
10. 在笔迹表贴片行点「**撤片**」并确认：贴片消失，其下墨线与其余 14 笔顺序/形态不变；
    刷新页面后状态与服务端一致（撤片已落库）。

浏览器自动化演示（真实鼠标拖框 + 点选落点 + 双页面 + 截图 + 下载像素核验）：

```bash
pip install playwright && python -m playwright install chromium   # 或用系统/解压 Chromium：--executable-path
# 原有双窗口校对流程：
python3 tests/browser_demo.py --base-url http://127.0.0.1:8000
# 新增贴片全流程（26 项断言）：
python3 tests/patch_browser_demo.py --base-url http://127.0.0.1:8000 \
    --executable-path /path/to/chromium/chrome
# 贴片截图：tests/artifacts/screenshots/patch_01..09_*.png
# 下载核验：tests/artifacts/patch_browser_export.png；结果 JSON：patch_browser_demo_result.json
```

> 本沙箱运行贴片浏览器演示时，Chromium 由 Playwright 下载（Chrome for Testing 159），
> 依赖库用 Debian bookworm 的 `fonts-wqy-zenhei` 等 deb 解压到 `/tmp/chromium-root` 并以
> `LD_LIBRARY_PATH` 接入，中文字体放到 `$HOME/.fonts`；命令与环境变量记录在
> `tests/artifacts/screenshots/patch_browser_demo_result.json` 同目录的运行方式中。
> 普通用户在装有 Chrome/Edge/Firefox/Safari 的机器上 `docker compose up` 后直接访问即可，无需这些准备。

## 4. 架构与数据模型

```
/workspace
├── Dockerfile              # python:3.12-slim + gunicorn，COPY app/templates/static，mkdir data/{uploads,exports,patches}
├── docker-compose.yml      # 单服务，8000 端口，./data:/data 卷，healthcheck
├── requirements.txt        # Flask / Pillow / gunicorn
├── app/
│   ├── server.py          # Flask 应用工厂 + 全部页面/API 路由 + rev 校验 + 快照导出 + 贴片裁剪/服务
│   ├── db.py              # SQLite 连接(WAL, 每请求连接, 显式 BEGIN IMMEDIATE) + schema + 旧库迁移
│   ├── render.py           # 顺序合成器：覆盖率遮罩 + 超采样抗锯齿；ink=alpha 叠印, eraser=alpha 相乘, patch=裁片 source-over
│   ├── demo_art.py        # 程序化生成「溪山图」底稿 + 14 笔演示笔迹
│   └── assets/sample_base.png
├── templates/             # base / index / canvas（Jinja，中文 UI；含贴片对话框）
├── static/css/app.css     # 纸墨主题、响应式、棋盘格预览、贴片对话框/源卡片/幽灵框样式
├── static/js/
│   ├── index.js           # 上传/拖放/演示底稿
│   └── desk.js            # 指针落笔、顺序重绘(含贴片图层异步装载)、笔迹表(贴片行/撤片/定位)、
│                          # 贴片对话框(选清稿/拖框/数字校正/点选落点/幽灵预览)、预览 rev、409 处理、导出记录
├── scripts/
│   ├── generate_sample.py、run_local.sh
│   └── seed_patch_demo.py  # 一键播种带当前贴片的演示工作台（纯标准库 HTTP）
├── tests/
│   ├── self_test.py       # 60 项 HTTP+像素+并发+SQLite 审计自测（可自起服务或打 --base-url）
│   ├── patch_selftest.py  # 78 项贴片专项：交叠/透明露出、橡皮先后(双向)、撤片、持久化、rev 闸门、快照、迁移外审计
│   ├── browser_demo.py     # Playwright 双窗口原有校对流程演示与截图（12 项）
│   └── patch_browser_demo.py # Playwright 贴片全流程真实鼠标演示（26 项 + 截图 + 下载像素核验）
└── data/                  # 运行时数据（gitignore；compose 挂载点）
    ├── app.db
    ├── uploads/           # 底稿 PNG
    ├── exports/           # 确认导出的清稿 PNG（贴片来源也在这里）
    └── patches/           # 每个贴片创建时服务端裁好的原像素 PNG（不可变）
```

SQLite 表（`strokes` 在新库直接含 `patch` 列与 `kind CHECK (...,'patch')`；
旧库启动时由 `db._migrate_legacy_strokes` 按 rebuild-table 流程迁移并保留全部行）：

- `canvases(id, name, base_path, width, height, rev, created_at)`：`rev` 为画面版本，
  每次增/删墨线、橡皮或贴片、清空都 +1。
- `strokes(id, canvas_id, seq, kind, points JSON, width, color, patch JSON, created_at)`：
  `seq` 为画布内顺序序号（单调追加，删除中间条目后保留空洞），成图只认顺序。
  - `kind='ink'/'eraser'`：`points` 为点列；
  - `kind='patch'`：`points='[]'`、`width=0`，`patch` 为
    `{source_job, source_rev, sx, sy, w, h, dx, dy, crop:"patches/<uuid>.png", crop_size}`。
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
6. **贴片的顺序语义（与墨线/橡皮同一回放循环）**：渲染器按 seq 遍历，遇到 `patch` 就载入
   `data/patches/` 裁片（或快照内联图），用带越界裁剪的 `alpha_composite(crop, (dx,dy))`
   以原像素 source-over 叠到当前画布；客户端则在同一循环里 `drawImage(crop, dx, dy, w, h)`。
   因此：贴片只被**排在它之后**的橡皮擦掉（橡皮的 alpha 相乘作用于含贴片在内的整图）；
   排在贴片之前的橡皮已经作用完毕，不影响后贴的贴片；贴片透明像素天然露出此前合成结果。
   贴片创建时服务端先把源清稿矩形裁成不可变 PNG 落盘，再在 `BEGIN IMMEDIATE` 事务里追加
   `kind='patch'` 行并推进 rev；裁片文件在撤片/清空时**不删除**，以保证已受理导出快照
   （`snapshot_json` 只存描述、渲染时按相对路径找裁片）始终可复核。

贴片相关 HTTP 接口：

| 方法与路径 | 作用 |
| --- | --- |
| `GET /api/canvases/<cid>/exports` | 列出本底稿导出作业（贴片对话框的来源列表，仅 `status=done` 且有下载地址的可选用） |
| `POST /api/canvases/<cid>/patches` | 入参 `{source_job, rect:{x,y,w,h}, dst:{x,y}}`；校验同源/边界后裁片落盘、写入 patch 行、rev+1，返回带 `rev` 的条目字典 |
| `GET /api/canvases/<cid>/patches/<sid>/crop.png` | 取该贴片的原像素裁片（校验归属与 `kind=patch`、路径限定在 DATA_DIR 内），前端 `<img>`/Canvas 重建用 |
| `DELETE /api/canvases/<cid>/strokes/<sid>` | 撤任意条目（墨线/橡皮/贴片共用），rev+1 |
| `GET /api/canvases/<cid>/preview.png` | 含贴片的顺序合成；响应头新增 `X-Patch-Count` |
| `POST /api/canvases/<cid>/exports` | 版本校验 + 快照受理；快照含贴片描述，导出 PNG 按确认画面出图 |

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
- 本次改动后重新用 PyYAML 断言 Compose/Dockerfile/requirements 结构通过（`8000:8000`、`./data:/data`、
  healthcheck、`mkdir .../patches`、gunicorn `gthread -w1 --threads8 app.server:app`）；
  并以 Dockerfile 同款 gunicorn 命令在本机 `0.0.0.0:8000`（`DATA_DIR=./data`）实际运行、
  播种贴片演示并驱动浏览器完成验证。

### 5.4 贴片专项自测 `tests/patch_selftest.py`（本次新增）

在本沙箱用用户态 Python 3.11 + Flask 3.1 + Pillow 13 运行（脚本自动拉起临时 SQLite 服务；
也支持 `--base-url` 打已运行服务）：

```
=== 贴片自测结果：78 通过 / 0 失败 / 共 78 项 ===   （退出码 0）
```

报告：`tests/artifacts/patch_selftest_report.txt`；证据图：`tests/artifacts/patch_01..12_*.png`
（另含四张测试底稿 `patch_base_A..D_*.png`）。对 Dockerfile 同款 gunicorn（18098 端口、临时 DATA_DIR）
以 `--base-url` 外部模式运行：**73 通过 / 0 失败**（差额 5 项为仅自起服务模式才执行的 SQLite 直连审计）。

四个场景共 78 项断言，全部围绕交付要求：

- **场景 A 交叠/透明露出/版本闸门/撤片/快照**（480×320）：先把十字纹样导出为清稿 SRC；
  在目标处预置墨线 U（y=200），再从 SRC 框 `(30,20,120×90)` 贴到 `(240,150)`。
  断言贴片竖线副本 `(300,170)`、横线副本 `(270,190)` 为墨；贴片内透明点 `(260,200)`
  **露出原墨线 U**；交叠点 `(300,200)` 为墨；贴片空白角 `(250,160)` 全透明；原位置十字不受影响。
  rev4 确认导出 J_A1 的 PNG 同样满足上述像素；预览后贴入 P2（rev5）持旧 rev4 确认 → `409 stale_preview`
  （current=5）；撤掉 P2（rev6）持 rev5 确认仍 409；重新预览 rev6 导出 J_A2 不含已撤 P2、P1/U 仍在；
  撤 P1（rev7）后贴片点变透明而 U 保留，笔迹表只剩三条 ink 且 seq 不变。
- **场景 B 橡皮在贴片之后**（400×300）：贴片 PB 之后依次落橡皮走廊（x=200，宽 26）与补线 IL。
  断言走廊外贴片横线 `(150,160)` 完整；走廊内贴片竖线 `(200,140)`、横线交口 `(200,160)` 被擦透明；
  橡皮之后的补线 `(200,200)` 保留；走廊外透明贴片露出底层长线 `(140,200)`。
  撤掉该橡皮后 `(200,140)/(200,160)` 贴片恢复为墨；表序保留 seq 空洞 `[(1,ink),(2,ink),(3,ink),(4,patch),(6,ink)]`；
  再撤贴片后纹样点透明。证据 `patch_07/08`。
- **场景 C 橡皮在贴片之前**（360×260）：墨线 L2 → 橡皮走廊（x120–240,y180）→ 才贴横条贴片。
  断言走廊内贴片横条 `(180,166)` 仍为墨（前置橡皮不影响后贴贴片）；贴片透明处 `(180,180)`
  露出的是**被前置橡皮擦擦出的缺口**（透明），走廊外 `(100,180)` 露出完好 L2；撤片后贴片点透明、
  橡皮缺口仍在（撤片不改变既有橡皮结果）。证据 `patch_10/11`。
- **场景 D 持久化/校验/跨底稿**（240×160）：全新「拉详情 + 取裁片」模拟刷新，贴片描述与
  `crop_url` 完整、裁片恰为 120×30、预览 `X-Patch-Count=1` 且贴片像素正确；
  不存在来源作业、**使用其他底稿的导出清稿**、矩形越界、落点完全出界、零宽矩形均返回 400 `bad_patch`；
  对普通墨线 id 或不存在 sid 请求裁片 → 404。SQLite 直连审计：D 库存在 `kind='patch'` 行且
  `patch` JSON 可解析、裁片文件落盘 `data/patches/`；J_A1 快照 rev=4 固化 P1 描述；
  已撤 P1 的裁片文件仍保留（保护历史快照）；`strokes` 表 CHECK 含 `patch`。
- **旧库迁移冒烟**（`/tmp/tooling/migration_smoke.py`，脚本外临时验证）：用旧 schema
  （无 `patch` 列、CHECK 仅 ink/eraser）造库并插入 2 笔旧笔迹与 1 份导出作业，
  启动 `create_app` 后旧行完整保留、表自动 rebuild 出 `patch` 列，且迁移后的库上贴贴片、
  预览像素、裁片端点全部通过。

### 5.5 贴片浏览器真实演示 `tests/patch_browser_demo.py`（本次新增）

用 Playwright 驱动真实 Chromium 159（沙箱内下载 Chrome for Testing + 解压 Debian 依赖库与
文泉驿字体），在 8000 端口的 gunicorn 服务上走完整 UI：

```
[patch-browser] 贴片浏览器演示检查：26/26 通过；截图 tests/artifacts/screenshots/patch_*.png
```

26 项断言全部通过，关键证据（均为本次真实运行产物）：

| 截图/文件 | 内容 |
| --- | --- |
| `screenshots/patch_01_crop_dialog.png` | 贴片对话框：来源清稿卡片（作业 06f22c2b · rev2）、在清稿上拖出的红框包住小舟桅杆、数字矩形 460/420/200/120、第 3 步落点与「在画布上点选位置」 |
| `screenshots/patch_02_placed_workbench.png` | 点选落点后工作台：左下出现 200×120 贴片舟纹（与 T 线交叠），笔迹表计数 16、保存状态「含贴片 1 块」、成功 Toast |
| `screenshots/patch_03_preview_with_patch.png` | 预览模态 rev3 · 16 条（含贴片 1 块），棋盘格清稿中两处舟纹 |
| `screenshots/patch_05_stale_rejected.png` | 第二窗口补朱砂线后确认被 409 退回：黄色横幅 + 自动重新预览到 rev4（左下角可见第二窗口朱砂线） |
| `screenshots/patch_06_export_success.png`、`patch_browser_export.png` | 重新确认成功；下载 PNG 960×640，像素核验贴片桅杆 `(220,510)=(28,26,23,255)`、舟底 `(220,576)` 为墨、透明处 T 线 `(250,560)` 为墨、空白角 `(130,480)` 全透明、原舟 `(560,460)` 为墨、四角透明 |
| `screenshots/patch_07_after_remove_patch.png` | 笔迹表「撤片」后贴片行消失（Toast「已撤片第 16 条（贴片），其余 15 条按原顺序保留」），贴片点服务端预览变透明而 T 线/原舟保留 |
| `screenshots/patch_08_seeded_after_refresh.png` | 一键播种脚本生成的 #1 工作台，**全新浏览器上下文打开**即见第 15 行贴片「200×120」与左下贴片舟；脚本直接读 `<canvas>` 像素断言 `(220,510)` 为墨、`(130,480)` 透明 |
| `screenshots/patch_09_home_with_seeded_demo.png` | 首页底稿列表含播种的演示底稿与笔迹/导出计数 |

结构化结果：`tests/artifacts/screenshots/patch_browser_demo_result.json`（含每个检查与贴片描述/像素）。
复现：

```bash
python3 scripts/seed_patch_demo.py --base-url http://127.0.0.1:8000   # 可选：播种现成演示
python3 tests/patch_browser_demo.py --base-url http://127.0.0.1:8000 \
    [--executable-path /path/to/chrome]
```

原有 `tests/self_test.py` 在改动后重新全量运行：**60 通过 / 0 失败**（报告
`tests/artifacts/selftest_report.txt`）；原有 `tests/browser_demo.py` 覆盖的双窗口校对流程
在新代码共享同一套落笔/预览/409/导出链路，贴片浏览器演示中的同名路径（真实鼠标画 3 笔、
原生 confirm 撤片、409 自动重预览、下载像素核验）再次全部通过。

## 6. 余项与已知限制

1. **沙箱无 Docker 守护进程**：本构建环境只有容器内 uid 1001、无 `docker` CLI/ socket、无 sudo，
   因此 Compose 未在沙箱内真实 `build/up`；交付物按标准 Compose v2 编写并通过 PyYAML 结构校验，
   应用已用与 Dockerfile 完全相同的 gunicorn 命令（`gthread -w1 --threads8`）在 8000 端口
   （`DATA_DIR=./data`）实际运行、播种贴片演示并驱动浏览器；回归自测 `tests/self_test.py`
   自起服务 60/60、gunicorn 外部模式 55/55；贴片专项 `tests/patch_selftest.py` 自起服务 78/78、
   gunicorn 外部模式 73/73；旧库迁移冒烟通过。在带 Docker 的机器上执行
   `docker compose up --build` 即可启动（健康检查通过后访问 http://localhost:8000）。
2. **无头浏览器环境**：本次贴片浏览器演示使用 Playwright 下载的 Chrome for Testing 159
   （125.7 MiB，本次网络较快），其缺失的系统库用 Debian bookworm 的 nss/atk/gbm/gtk 相关 deb
   解压到 `/tmp/chromium-root` 并以 `LD_LIBRARY_PATH` 接入，中文用 `fonts-wqy-zenhei`
   （解压到 `$HOME/.fonts`，`HOME=/tmp/pw-home`）；`tests/patch_browser_demo.py` 26/26 通过。
   上一轮基线的双窗口 `tests/browser_demo.py` 12/12 证据仍在 `tests/artifacts/screenshots/01..13*`。
   真实用户使用 Chrome/Edge/Firefox/Safari 访问无需任何额外配置。
3. 未做用户登录/多租户：单校对台场景，所有底稿在首页列表共享；如需多人账号可再加 `users` 表与会话。
4. 笔迹点列未做抽稀/平滑：依赖 Pointer 事件密度，快速拖笔时浏览器端按线段直连（圆接）；
   服务端与客户端一致。超大底稿（长边 >2560）被拒绝；如需更高分辨率可调整 `MAX_SIDE` 与渲染超采样。
5. 导出为同步合成（单笔作业通常毫秒级～百毫秒级）；若未来笔迹量到数万笔，可把导出改为后台 worker + 作业轮询
   （表结构已预留 `status/finished_at`）。
6. `data/` 为运行时目录，不入库；`tests/artifacts/` 为自测证据，亦被 gitignore。
   本次交付的 `./data` 内已用 `scripts/seed_patch_demo.py` 播种了一份「溪山图」#1（14 笔 + 1 块贴片、
   1 份来源清稿作业），便于直接 `docker compose up` 后在描线页看到贴片；如需全新环境，
   按第 2 节命令清空 `data/` 后重新播种即可。
7. **贴片的设计边界**：按需求只支持「矩形框取 + 原像素 1:1 贴入」，不提供缩放/旋转/翻转；
   点选落点模式以鼠标点击点为贴片中心（数字输入框与 API 的 `dst` 均为左上角坐标）；
   贴片允许部分越界（两端都会裁到画布内），但完全在画布外的落点被 400 拒绝。
   撤片/清空不删除 `data/patches/` 裁片文件（体积小且用于保护已受理导出快照的可复核性）；
   长期运行可加一个「无任何快照引用的裁片 GC」任务。
8. 贴片来源仅列出本底稿**已确认导出且 PNG 落盘**的清稿作业；预览态合成图（`preview.png`
   响应不落作业记录）不作为来源——这与需求「从已导出的清稿中框取」一致，也保证来源画面是一次
   已确认的快照。若希望直接从最新预览框取，可先在预览弹窗确认导出（一键完成），再开贴片对话框。
