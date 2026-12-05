/* ============================================================
   描线工作台
   - 指针/触摸落笔，墨线 source-over、橡皮 destination-out
   - 所有笔迹以服务端 SQLite 为准，按 seq 顺序重绘
   - 笔迹表可撤掉任意一笔；预览携带 rev，确认由服务端校验快照
   ============================================================ */
(function () {
  'use strict';

  const canvasId = window.CANVAS_ID;
  const $ = (sel, root) => (root || document).querySelector(sel);

  const state = {
    width: 0,
    height: 0,
    rev: 0,
    strokes: [],
    tool: 'ink',
    penWidth: 4,
    color: '#1c1a17',
    baseOpacity: 0.55,
    highlightId: null,
    previewRev: null,
    previewUrl: null,
    drawing: null,
  };

  const canvas = $('#ink-canvas');
  const ctx = canvas.getContext('2d');
  const baseImg = $('#base-img');
  const tbody = $('#stroke-tbody');
  const modal = $('#preview-modal');

  /* ---------------- Toast ---------------- */
  function toast(message, type, ms) {
    const root = $('#toast-root');
    const el = document.createElement('div');
    el.className = 'toast' + (type ? ' ' + type : '');
    el.textContent = message;
    root.appendChild(el);
    const ttl = ms || 3400;
    const timer = setTimeout(() => dismiss(), ttl);
    el.addEventListener('click', dismiss);
    function dismiss() {
      clearTimeout(timer);
      el.classList.add('leaving');
      setTimeout(() => el.remove(), 260);
    }
  }

  /* ---------------- API ---------------- */
  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    opts.headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
    const res = await fetch(path, opts);
    const ct = res.headers.get('content-type') || '';
    const data = ct.includes('application/json') ? await res.json() : await res.text();
    if (!res.ok) {
      const err = new Error((data && data.message) || ('请求失败 HTTP ' + res.status));
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function setSaveStatus(text, kind) {
    const el = $('#save-status');
    el.textContent = text;
    el.className = 'save-status' + (kind ? ' ' + kind : '');
  }

  function fmtWidth(w) {
    return (Math.round(w * 10) / 10).toString();
  }
  function fmtTime(s) {
    return s ? String(s).replace('T', ' ').slice(0, 19) + ' UTC' : '';
  }

  /* ---------------- 顺序渲染（与 app/render.py 同语义） ---------------- */
  function paintStroke(c, s) {
    const pts = s.points || [];
    c.lineCap = 'round';
    c.lineJoin = 'round';
    c.lineWidth = s.width;

    if (s.kind === 'eraser') {
      // destination-out：只擦除画布上已有的（即排在它之前的）笔迹
      c.globalCompositeOperation = 'destination-out';
      c.strokeStyle = '#000000';
      c.fillStyle = '#000000';
    } else {
      c.globalCompositeOperation = 'source-over';
      c.strokeStyle = s.color || '#1c1a17';
      c.fillStyle = s.color || '#1c1a17';
    }

    if (pts.length === 1) {
      const p = pts[0];
      c.beginPath();
      c.arc(p[0], p[1], Math.max(0.5, s.width / 2), 0, Math.PI * 2);
      c.fill();
    } else if (pts.length > 1) {
      c.beginPath();
      c.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i++) c.lineTo(pts[i][0], pts[i][1]);
      c.stroke();
    }
    c.globalCompositeOperation = 'source-over';
  }

  function renderAll() {
    ctx.clearRect(0, 0, state.width, state.height);
    for (const s of state.strokes) paintStroke(ctx, s);

    if (state.highlightId != null) {
      const h = state.strokes.find((s) => s.id === state.highlightId);
      if (h) {
        ctx.save();
        ctx.globalAlpha = 0.4;
        paintStroke(ctx, Object.assign({}, h, {
          kind: 'ink', color: '#e03131', width: h.width + 12,
        }));
        ctx.restore();
      }
    }
  }

  /* ---------------- 指针落笔 ---------------- */
  function eventPoint(e) {
    const rect = canvas.getBoundingClientRect();
    return [
      Math.round(((e.clientX - rect.left) * state.width) / rect.width * 100) / 100,
      Math.round(((e.clientY - rect.top) * state.height) / rect.height * 100) / 100,
    ];
  }

  function drawLiveSegment(a, b) {
    ctx.save();
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.lineWidth = state.penWidth;
    if (state.tool === 'eraser') {
      ctx.globalCompositeOperation = 'destination-out';
      ctx.strokeStyle = '#000';
      ctx.fillStyle = '#000';
    } else {
      ctx.globalCompositeOperation = 'source-over';
      ctx.strokeStyle = state.color;
      ctx.fillStyle = state.color;
    }
    ctx.beginPath();
    ctx.moveTo(a[0], a[1]);
    ctx.lineTo(b[0], b[1]);
    ctx.stroke();
    if (a[0] === b[0] && a[1] === b[1]) {
      ctx.beginPath();
      ctx.arc(a[0], a[1], Math.max(0.5, state.penWidth / 2), 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  canvas.addEventListener('contextmenu', (e) => e.preventDefault());

  canvas.addEventListener('pointerdown', (e) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    e.preventDefault();
    try { canvas.setPointerCapture(e.pointerId); } catch (_) { /* noop */ }
    const p = eventPoint(e);
    state.drawing = { pointerId: e.pointerId, points: [p], last: p };
    drawLiveSegment(p, p);
    const hint = $('#stage-hint');
    if (hint) hint.style.display = 'none';
  });

  canvas.addEventListener('pointermove', (e) => {
    const d = state.drawing;
    if (!d || e.pointerId !== d.pointerId) return;
    const p = eventPoint(e);
    const last = d.last;
    if (Math.hypot(p[0] - last[0], p[1] - last[1]) < 0.35) return;
    drawLiveSegment(last, p);
    d.points.push(p);
    d.last = p;
  });

  async function finishStroke(e) {
    const d = state.drawing;
    if (!d || (e && e.pointerId !== undefined && e.pointerId !== d.pointerId)) return;
    state.drawing = null;
    if (e) {
      try { canvas.releasePointerCapture(e.pointerId); } catch (_) { /* noop */ }
    }
    if (!d.points.length) return;

    setSaveStatus('正在保存笔迹…', 'saving');
    try {
      const saved = await api(`/api/canvases/${canvasId}/strokes`, {
        method: 'POST',
        body: JSON.stringify({
          kind: state.tool,
          points: d.points,
          width: state.penWidth,
          color: state.color,
        }),
      });
      state.strokes.push(saved);
      if (typeof saved.rev === 'number') state.rev = saved.rev;
      updateMeta();
      renderAll();
      renderTable();
      markPreviewStale();
      setSaveStatus('已保存 · ' + new Date().toLocaleTimeString('zh-CN', { hour12: false }));
    } catch (err) {
      toast('笔迹保存失败：' + err.message, 'error', 5000);
      setSaveStatus('保存失败，正在重新同步…', 'error');
      await loadCanvas();
    }
  }
  canvas.addEventListener('pointerup', finishStroke);
  canvas.addEventListener('pointercancel', finishStroke);

  /* ---------------- 工具栏 ---------------- */
  document.querySelectorAll('.tool-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.tool = btn.dataset.tool;
      document.querySelectorAll('.tool-btn').forEach((b) => {
        const active = b === btn;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
      canvas.classList.toggle('tool-eraser', state.tool === 'eraser');
      $('#color-group').style.opacity = state.tool === 'ink' ? '1' : '0.35';
    });
  });

  $('#width-range').addEventListener('input', (e) => {
    state.penWidth = Number(e.target.value);
    $('#width-value').textContent = state.penWidth;
  });

  document.querySelectorAll('.color-swatch').forEach((sw) => {
    sw.addEventListener('click', () => {
      state.color = sw.dataset.color;
      document.querySelectorAll('.color-swatch').forEach((x) =>
        x.classList.toggle('active', x === sw));
    });
  });

  $('#base-opacity').addEventListener('input', (e) => {
    state.baseOpacity = Number(e.target.value) / 100;
    baseImg.style.opacity = state.baseOpacity;
    $('#opacity-value').textContent = e.target.value + '%';
  });
  baseImg.style.opacity = state.baseOpacity;

  document.addEventListener('keydown', (e) => {
    const tag = (e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || e.target.isContentEditable) return;
    if (e.key === 'b' || e.key === 'B') $('#tool-ink').click();
    if (e.key === 'e' || e.key === 'E') $('#tool-eraser').click();
    if (e.key === 'Escape' && !modal.hidden) closeModal();
  });

  /* ---------------- 笔迹表 ---------------- */
  function renderTable() {
    const n = state.strokes.length;
    $('#table-count').textContent = n;
    $('#stroke-empty').style.display = n ? 'none' : '';
    tbody.innerHTML = state.strokes
      .map((s, i) => {
        const kindLabel = s.kind === 'ink' ? '墨线' : '橡皮';
        return `
        <tr data-id="${s.id}" class="${state.highlightId === s.id ? 'row-hl' : ''}" title="点击在图上定位此笔">
          <td class="num">${i + 1}</td>
          <td><span class="kind-badge ${s.kind}">${kindLabel}</span></td>
          <td class="num">${fmtWidth(s.width)}</td>
          <td class="num muted">${(s.points || []).length}</td>
          <td class="col-ops">
            <div class="row-actions">
              <button class="link-btn locate" data-id="${s.id}" type="button">定位</button>
              <button class="link-btn danger delete" data-id="${s.id}" type="button">撤笔</button>
            </div>
          </td>
        </tr>`;
      })
      .join('');
  }

  tbody.addEventListener('click', async (e) => {
    const delBtn = e.target.closest('.delete');
    const locBtn = e.target.closest('.locate');
    const row = e.target.closest('tr[data-id]');
    if (delBtn) {
      e.stopPropagation();
      await deleteStroke(Number(delBtn.dataset.id));
      return;
    }
    if (locBtn) {
      e.stopPropagation();
      toggleHighlight(Number(locBtn.dataset.id));
      return;
    }
    if (row) toggleHighlight(Number(row.dataset.id));
  });

  function toggleHighlight(id) {
    state.highlightId = state.highlightId === id ? null : id;
    renderTable();
    renderAll();
    if (state.highlightId != null) {
      const row = tbody.querySelector(`tr[data-id="${id}"]`);
      if (row) row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
  }

  async function deleteStroke(id) {
    const idx = state.strokes.findIndex((s) => s.id === id);
    if (idx < 0) return;
    const s = state.strokes[idx];
    const kindLabel = s.kind === 'ink' ? '墨线' : '橡皮笔';
    const ok = window.confirm(
      `确定撤掉第 ${idx + 1} 笔（${kindLabel}）吗？\n\n` +
      '只会删除这一笔；其余笔迹将按原来的落笔顺序重新成图，' +
      '排在它之后的补线不受影响。'
    );
    if (!ok) return;
    try {
      const res = await api(`/api/canvases/${canvasId}/strokes/${id}`, { method: 'DELETE' });
      state.strokes = state.strokes.filter((x) => x.id !== id);
      state.rev = res.rev;
      if (state.highlightId === id) state.highlightId = null;
      updateMeta();
      renderAll();
      renderTable();
      markPreviewStale();
      loadJobs();
      toast(`已撤掉第 ${idx + 1} 笔（${kindLabel}），其余 ${state.strokes.length} 笔按原顺序保留`, 'success', 4200);
    } catch (err) {
      toast('撤笔失败：' + err.message, 'error', 5000);
    }
  }

  $('#clear-btn').addEventListener('click', async () => {
    if (!state.strokes.length) {
      toast('当前没有笔迹。', 'warn');
      return;
    }
    if (!window.confirm(`确定清空全部 ${state.strokes.length} 笔吗？此操作会删除 SQLite 中的全部笔迹记录。`)) return;
    try {
      const res = await api(`/api/canvases/${canvasId}/clear`, { method: 'POST' });
      state.strokes = [];
      state.rev = res.rev;
      state.highlightId = null;
      updateMeta();
      renderAll();
      renderTable();
      markPreviewStale();
      loadJobs();
      toast(`已清空 ${res.removed} 笔。`, 'success');
    } catch (err) {
      toast('清空失败：' + err.message, 'error');
    }
  });

  $('#seed-btn').addEventListener('click', async () => {
    const btn = $('#seed-btn');
    if (state.strokes.length &&
        !window.confirm('将追加一套内置演示笔迹（不会覆盖已有笔迹），继续？')) {
      return;
    }
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '载入中…';
    try {
      const res = await api(`/api/canvases/${canvasId}/seed-demo-strokes`, { method: 'POST' });
      await loadCanvas();
      toast(`已载入 ${res.count} 笔演示笔迹：可在笔迹表撤掉第 7 笔「错线」，观察后续补线保留。`, 'success', 6000);
    } catch (err) {
      toast('载入演示笔迹失败：' + err.message, 'error', 5000);
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  });

  /* ---------------- 预览 / 导出 ---------------- */
  const banner = $('#preview-banner');
  const previewImg = $('#preview-img');
  const loading = $('#preview-loading');
  const confirmBtn = $('#confirm-export');
  const downloadLink = $('#export-download');

  function openModal() {
    modal.hidden = false;
    document.body.classList.add('modal-open');
  }
  function closeModal() {
    modal.hidden = true;
    document.body.classList.remove('modal-open');
  }
  $('#modal-close').addEventListener('click', closeModal);
  modal.addEventListener('click', (e) => { if (e.target === modal) closeModal(); });

  function showBanner(message, kind) {
    banner.hidden = false;
    banner.className = 'modal-banner ' + (kind || 'warn');
    banner.textContent = message;
  }
  function hideBanner() {
    banner.hidden = true;
    banner.textContent = '';
    banner.className = 'modal-banner';
  }

  function markPreviewStale() {
    if (state.previewRev != null) {
      $('#preview-stale-dot').hidden = false;
      if (!modal.hidden) {
        showBanner('预览之后笔迹已有增笔或撤笔（可能来自另一窗口）。此时确认会被退回，请重新预览清稿。', 'warn');
      }
    }
  }

  async function loadPreview() {
    hideBanner();
    downloadLink.hidden = true;
    confirmBtn.disabled = true;
    confirmBtn.textContent = '确认导出透明 PNG';
    loading.style.display = 'grid';
    loading.textContent = '正在按 SQLite 中的笔迹顺序合成清稿…';
    previewImg.style.visibility = 'hidden';

    try {
      const res = await fetch(`/api/canvases/${canvasId}/preview.png?t=${Date.now()}`, {
        cache: 'no-store',
      });
      if (!res.ok) throw new Error('预览合成 HTTP ' + res.status);
      const revHeader = res.headers.get('X-Canvas-Rev');
      const countHeader = res.headers.get('X-Stroke-Count');
      const blob = await res.blob();

      if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
      state.previewUrl = URL.createObjectURL(blob);
      previewImg.src = state.previewUrl;
      await previewImg.decode().catch(() => {});

      previewImg.style.visibility = 'visible';
      loading.style.display = 'none';
      state.previewRev = revHeader ? Number(revHeader) : state.rev;
      $('#preview-stale-dot').hidden = true;
      $('#preview-meta').innerHTML =
        `预览版本 <b>rev ${state.previewRev}</b> · 服务端合成笔迹 ` +
        `<b>${countHeader != null ? countHeader : state.strokes.length}</b> 笔 · ` +
        `输出尺寸 <b>${state.width}×${state.height}</b> · 透明背景，底稿不入图`;
      confirmBtn.disabled = false;
    } catch (err) {
      loading.textContent = '预览加载失败：' + err.message + '（可点「重新预览」重试）';
    }
  }

  $('#preview-btn').addEventListener('click', async () => {
    openModal();
    await loadPreview();
  });
  $('#preview-reload').addEventListener('click', loadPreview);

  confirmBtn.addEventListener('click', async () => {
    if (state.previewRev == null) {
      await loadPreview();
      return;
    }
    confirmBtn.disabled = true;
    confirmBtn.textContent = '正在受理并按确认画面生成…';
    try {
      const job = await api(`/api/canvases/${canvasId}/exports`, {
        method: 'POST',
        body: JSON.stringify({ preview_rev: state.previewRev }),
      });
      showBanner(
        `导出已受理：作业 ${job.id.slice(0, 8)} 按确认时 rev ${job.snapshot_rev} 的画面快照生成，` +
        '与之后的描线互不影响。可点右侧按钮下载透明 PNG。',
        'success'
      );
      downloadLink.href = job.download_url + '?dl=1';
      downloadLink.hidden = false;
      toast('透明 PNG 已生成，可下载', 'success', 4600);
      loadJobs();
    } catch (err) {
      if (err.status === 409 && err.data && err.data.error === 'stale_preview') {
        showBanner((err.data.message || '预览后画面已变动。') + ' 正在按最新画面重新预览…', 'error');
        toast('预览已过期，请重新预览后再确认', 'warn', 4600);
        await loadPreview();
        showBanner(
          '确认已退回：预览之后笔迹有增笔或撤笔。现已重新预览到最新版本（rev ' +
          state.previewRev + '），请再次点击「确认导出透明 PNG」。',
          'warn'
        );
      } else {
        showBanner('导出失败：' + err.message, 'error');
        toast('导出失败：' + err.message, 'error', 5000);
      }
    } finally {
      confirmBtn.disabled = false;
      confirmBtn.textContent = '确认导出透明 PNG';
    }
  });

  /* ---------------- 导出记录 ---------------- */
  async function loadJobs() {
    const box = $('#jobs-list');
    try {
      const jobs = await api(`/api/canvases/${canvasId}/exports`);
      if (!jobs.length) {
        box.innerHTML = '<div class="muted small">尚无导出。预览清稿并确认后，这里会出现下载链接。</div>';
        return;
      }
      box.innerHTML = jobs.map((j) => {
        const statusLabel = j.status === 'done' ? '已生成' : j.status === 'failed' ? '失败' : '受理中';
        const dl = j.download_url
          ? `<a class="btn btn-small btn-success" href="${j.download_url}?dl=1" download>下载 PNG</a>`
          : '';
        return `
          <div class="job-row">
            <div class="job-info">
              <span class="job-id">${j.id.slice(0, 8)}</span>
              <span class="job-status ${j.status}">${statusLabel}</span>
              <span class="muted small">快照 rev ${j.snapshot_rev}</span>
            </div>
            <div class="job-time muted small">${fmtTime(j.created_at)}</div>
            ${dl}
          </div>`;
      }).join('');
    } catch (_) {
      /* 记录加载失败不阻断描线 */
    }
  }
  $('#refresh-jobs').addEventListener('click', loadJobs);

  /* ---------------- 初始化 ---------------- */
  function updateMeta() {
    $('#meta-rev').textContent = '版本 rev ' + state.rev;
    $('#meta-count').textContent = state.strokes.length + ' 笔';
    $('#table-count').textContent = state.strokes.length;
  }

  async function loadCanvas() {
    const c = await api(`/api/canvases/${canvasId}`);
    state.width = c.width;
    state.height = c.height;
    state.rev = c.rev;
    state.strokes = c.strokes || [];
    canvas.width = c.width;
    canvas.height = c.height;
    baseImg.src = c.base_url + '?v=' + Date.now();
    $('#canvas-name').textContent = c.name;
    $('#meta-size').textContent = c.width + '×' + c.height;
    updateMeta();
    renderAll();
    renderTable();
    loadJobs();
    setSaveStatus('已载入 ' + state.strokes.length + ' 笔历史笔迹 · 就绪');
  }

  loadCanvas().catch((err) => {
    setSaveStatus('底稿载入失败：' + err.message, 'error');
    toast('底稿载入失败：' + err.message, 'error', 6000);
  });
})();
