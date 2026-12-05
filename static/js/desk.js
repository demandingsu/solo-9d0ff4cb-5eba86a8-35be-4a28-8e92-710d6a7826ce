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
    patchImgs: new Map(),   // strokeId -> HTMLImageElement/Canvas（贴片裁片）
    placing: null,          // 非 null 时正在画布上点选贴片落点：{rect, cropCanvas}
  };

  const canvas = $('#ink-canvas');
  const ctx = canvas.getContext('2d');
  const ghostCanvas = $('#patch-ghost');
  const ghostCtx = ghostCanvas ? ghostCanvas.getContext('2d') : null;
  const baseImg = $('#base-img');
  const tbody = $('#stroke-tbody');
  const modal = $('#preview-modal');
  const patchModal = $('#patch-modal');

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
  function patchImageFor(s) {
    return state.patchImgs.get(s.id) || null;
  }

  function paintPatch(c, s, alpha) {
    const p = s.patch;
    if (!p) return false;
    const img = patchImageFor(s);
    if (!img || !(img.naturalWidth || img.width)) return false;
    c.save();
    c.globalCompositeOperation = 'source-over';
    if (alpha != null) c.globalAlpha = alpha;
    // 裁片本身就是源矩形原像素尺寸；按描述的左上角 1:1 绘制，越界由 Canvas 自动裁切
    c.drawImage(img, Number(p.dx) || 0, Number(p.dy) || 0, Number(p.w) || img.width, Number(p.h) || img.height);
    c.restore();
    return true;
  }

  function paintPatchOutline(c, s, color, dash) {
    const p = s.patch;
    if (!p) return;
    c.save();
    c.globalCompositeOperation = 'source-over';
    c.strokeStyle = color || '#e03131';
    c.lineWidth = 2;
    c.setLineDash(dash || [7, 5]);
    c.strokeRect(Number(p.dx) + 1, Number(p.dy) + 1, Number(p.w) - 2, Number(p.h) - 2);
    c.restore();
  }

  function paintStroke(c, s) {
    if (s.kind === 'patch') {
      paintPatch(c, s);
      return;
    }
    const pts = s.points || [];
    c.lineCap = 'round';
    c.lineJoin = 'round';
    c.lineWidth = s.width;

    if (s.kind === 'eraser') {
      // destination-out：只擦除画布上已有的（即排在它之前的）墨线与贴片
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

  function loadPatchImages(strokes) {
    return Promise.all(
      (strokes || [])
        .filter((s) => s.kind === 'patch' && s.patch && s.patch.crop_url)
        .map((s) => {
          if (state.patchImgs.has(s.id)) return null;
          return new Promise((resolve) => {
            const img = new Image();
            img.onload = () => {
              state.patchImgs.set(s.id, img);
              renderAll();
              resolve();
            };
            img.onerror = () => {
              state.patchImgs.set(s.id, img); // 标记已尝试，避免反复请求
              resolve();
            };
            img.src = s.patch.crop_url + (s.patch.crop_url.includes('?') ? '&' : '?') + 'v=' + Date.now();
          });
        })
    );
  }

  function renderAll() {
    ctx.clearRect(0, 0, state.width, state.height);
    for (const s of state.strokes) paintStroke(ctx, s);

    if (state.highlightId != null) {
      const h = state.strokes.find((s) => s.id === state.highlightId);
      if (h) {
        if (h.kind === 'patch') {
          paintPatchOutline(ctx, h, '#e03131', [8, 5]);
        } else {
          ctx.save();
          ctx.globalAlpha = 0.4;
          paintStroke(ctx, Object.assign({}, h, {
            kind: 'ink', color: '#e03131', width: h.width + 12,
          }));
          ctx.restore();
        }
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

    // 贴片落点点选模式：本次点击作为贴片中心，直接提交贴入
    if (state.placing) {
      const p = eventPoint(e);
      placePatchAtPoint(p);
      return;
    }

    try { canvas.setPointerCapture(e.pointerId); } catch (_) { /* noop */ }
    const p = eventPoint(e);
    state.drawing = { pointerId: e.pointerId, points: [p], last: p };
    drawLiveSegment(p, p);
    const hint = $('#stage-hint');
    if (hint) hint.style.display = 'none';
  });

  /* ---------------- 贴片落点幽灵预览 ---------------- */
  function drawGhostAt(p) {
    if (!ghostCtx || !state.placing) return;
    const { rect, cropCanvas } = state.placing;
    ghostCtx.clearRect(0, 0, state.width, state.height);
    const dx = Math.round(p[0] - rect.w / 2);
    const dy = Math.round(p[1] - rect.h / 2);
    ghostCtx.save();
    ghostCtx.globalAlpha = 0.72;
    ghostCtx.drawImage(cropCanvas, dx, dy, rect.w, rect.h);
    ghostCtx.restore();
    ghostCtx.save();
    ghostCtx.strokeStyle = '#a83a2c';
    ghostCtx.lineWidth = 2;
    ghostCtx.setLineDash([8, 5]);
    ghostCtx.strokeRect(dx + 1, dy + 1, rect.w - 2, rect.h - 2);
    ghostCtx.restore();
  }

  canvas.addEventListener('pointermove', (e) => {
    if (state.placing) {
      drawGhostAt(eventPoint(e));
      return;
    }
    const d = state.drawing;
    if (!d || e.pointerId !== d.pointerId) return;
    const p = eventPoint(e);
    const last = d.last;
    if (Math.hypot(p[0] - last[0], p[1] - last[1]) < 0.35) return;
    drawLiveSegment(last, p);
    d.points.push(p);
    d.last = p;
  });

  canvas.addEventListener('pointerleave', () => {
    if (ghostCtx) ghostCtx.clearRect(0, 0, state.width, state.height);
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
  document.querySelectorAll('.tool-btn[data-tool]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.tool = btn.dataset.tool;
      document.querySelectorAll('.tool-btn[data-tool]').forEach((b) => {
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
    if (e.key === 'Escape' && state.placing) {
      cancelPlacement();
      return;
    }
    if (e.key === 'Escape' && !patchModal.hidden) {
      closePatchModal();
      return;
    }
    if (tag === 'input' || tag === 'textarea' || e.target.isContentEditable) return;
    if (e.key === 'b' || e.key === 'B') $('#tool-ink').click();
    if (e.key === 'e' || e.key === 'E') $('#tool-eraser').click();
    if (e.key === 'Escape' && !modal.hidden) closeModal();
  });

  /* ---------------- 笔迹表（墨线 / 橡皮 / 贴片同表按序） ---------------- */
  function renderTable() {
    const n = state.strokes.length;
    $('#table-count').textContent = n;
    $('#stroke-empty').style.display = n ? 'none' : '';
    tbody.innerHTML = state.strokes
      .map((s, i) => {
        let badge;
        let sizeCell;
        let pointsCell;
        let deleteLabel = '撤笔';
        if (s.kind === 'patch' && s.patch) {
          const p = s.patch;
          badge = '<span class="kind-badge patch">贴片</span>';
          sizeCell = `<span class="patch-size" title="贴片原像素尺寸">${p.w}×${p.h}</span>`;
          pointsCell = '<span class="muted">框选矩形</span>';
          deleteLabel = '撤片';
        } else {
          const kindLabel = s.kind === 'ink' ? '墨线' : '橡皮';
          badge = `<span class="kind-badge ${s.kind}">${kindLabel}</span>`;
          sizeCell = fmtWidth(s.width);
          pointsCell = String((s.points || []).length);
        }
        return `
        <tr data-id="${s.id}" class="${state.highlightId === s.id ? 'row-hl' : ''}" title="点击在图上定位此条">
          <td class="num">${i + 1}</td>
          <td>${badge}</td>
          <td class="num">${sizeCell}</td>
          <td class="num muted">${pointsCell}</td>
          <td class="col-ops">
            <div class="row-actions">
              <button class="link-btn locate" data-id="${s.id}" type="button">定位</button>
              <button class="link-btn danger delete" data-id="${s.id}" type="button">${deleteLabel}</button>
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
    const isPatch = s.kind === 'patch';
    const kindLabel = isPatch ? '贴片' : (s.kind === 'ink' ? '墨线' : '橡皮笔');
    const actionLabel = isPatch ? '撤片' : '撤笔';
    const ok = window.confirm(
      `确定${actionLabel}第 ${idx + 1} 条（${kindLabel}）吗？\n\n` +
      (isPatch
        ? '只会删除这一块贴片；其余墨线、橡皮与贴片将按原来的顺序重新成图，刷新后也不会恢复。'
        : '只会删除这一笔；其余笔迹将按原来的落笔顺序重新成图，排在它之后的补线/贴片不受影响。')
    );
    if (!ok) return;
    try {
      const res = await api(`/api/canvases/${canvasId}/strokes/${id}`, { method: 'DELETE' });
      state.strokes = state.strokes.filter((x) => x.id !== id);
      state.rev = res.rev;
      if (state.highlightId === id) state.highlightId = null;
      state.patchImgs.delete(id);
      updateMeta();
      renderAll();
      renderTable();
      markPreviewStale();
      loadJobs();
      setSaveStatus(`已${actionLabel}第 ${idx + 1} 条（${kindLabel}）· 余 ${state.strokes.length} 条按原顺序成图`);
      toast(`已${actionLabel}第 ${idx + 1} 条（${kindLabel}），其余 ${state.strokes.length} 条按原顺序保留`, 'success', 4200);
    } catch (err) {
      toast(actionLabel + '失败：' + err.message, 'error', 5000);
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
      setSaveStatus(`已清空全部 ${res.removed} 条 · 就绪`);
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
        showBanner('预览之后墨线、橡皮或贴片已有贴入/撤掉等变动（可能来自另一窗口）。此时确认会被退回，请重新预览清稿。', 'warn');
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
      const patchHeader = res.headers.get('X-Patch-Count');
      const blob = await res.blob();

      if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
      state.previewUrl = URL.createObjectURL(blob);
      previewImg.src = state.previewUrl;
      await previewImg.decode().catch(() => {});

      previewImg.style.visibility = 'visible';
      loading.style.display = 'none';
      state.previewRev = revHeader ? Number(revHeader) : state.rev;
      $('#preview-stale-dot').hidden = true;
      const totalN = countHeader != null ? countHeader : state.strokes.length;
      const patchN = patchHeader != null ? Number(patchHeader) : state.strokes.filter((s) => s.kind === 'patch').length;
      $('#preview-meta').innerHTML =
        `预览版本 <b>rev ${state.previewRev}</b> · 服务端合成条目 ` +
        `<b>${totalN}</b> 条（含贴片 <b>${patchN}</b> 块） · ` +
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
          '确认已退回：预览之后墨线、橡皮或贴片有增笔/撤删变动。现已重新预览到最新版本（rev ' +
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

  /* ---------------- 贴片对话框：选已导出清稿 → 框矩形 → 定落点 → 贴入 ---------------- */
  const patchEls = {
    list: $('#patch-source-list'),
    empty: $('#patch-source-empty'),
    refresh: $('#patch-source-refresh'),
    close: $('#patch-modal-close'),
    banner: $('#patch-banner'),
    cropCanvas: $('#crop-canvas'),
    cropPlaceholder: $('#crop-placeholder'),
    x: $('#crop-x'), y: $('#crop-y'), w: $('#crop-w'), h: $('#crop-h'),
    readout: $('#crop-readout'),
    dstX: $('#dst-x'), dstY: $('#dst-y'),
    pickBtn: $('#pick-position-btn'),
    createBtn: $('#create-patch-btn'),
    gotoPreview: $('#goto-preview-btn'),
  };
  const cropCtx = patchEls.cropCanvas.getContext('2d');
  const patchDlg = {
    jobs: [],
    job: null,        // 选中的导出清稿作业
    img: null,        // 清稿完整 HTMLImageElement（原像素）
    scale: 1,         // 裁剪画布 backing 相对原图像素的比例
    rect: null,      // 源矩形（清稿原像素整数坐标）
    drag: null,
    cropCanvas: null, // 按矩形裁出的原生尺寸 canvas（幽灵预览/即时反馈用）
    submitting: false,
  };

  function showPatchBanner(message, kind) {
    patchEls.banner.hidden = false;
    patchEls.banner.className = 'modal-banner ' + (kind || 'warn');
    patchEls.banner.textContent = message;
  }
  function hidePatchBanner() {
    patchEls.banner.hidden = true;
    patchEls.banner.textContent = '';
    patchEls.banner.className = 'modal-banner';
  }

  function openPatchModal() {
    hidePatchBanner();
    patchModal.hidden = false;
    document.body.classList.add('modal-open');
    loadPatchSources();
  }

  function closePatchModal() {
    patchModal.hidden = true;
    document.body.classList.remove('modal-open');
    if (state.placing) {
      state.placing = null;
      canvas.classList.remove('placing-patch');
      if (ghostCtx) ghostCtx.clearRect(0, 0, state.width, state.height);
    }
  }

  $('#tool-patch').addEventListener('click', openPatchModal);
  patchEls.close.addEventListener('click', closePatchModal);
  patchModal.addEventListener('click', (e) => { if (e.target === patchModal) closePatchModal(); });
  patchEls.refresh.addEventListener('click', loadPatchSources);
  patchEls.gotoPreview.addEventListener('click', () => {
    closePatchModal();
    $('#preview-btn').click();
  });

  async function loadPatchSources() {
    patchEls.list.innerHTML = '<div class="muted small">正在载入导出记录…</div>';
    try {
      const jobs = await api(`/api/canvases/${canvasId}/exports`);
      patchDlg.jobs = (jobs || []).filter((j) => j.status === 'done' && j.download_url);
      if (!patchDlg.jobs.length) {
        patchEls.list.innerHTML = '';
        patchEls.empty.hidden = false;
        return;
      }
      patchEls.empty.hidden = true;
      patchEls.list.innerHTML = patchDlg.jobs
        .map((j) => `
          <button type="button" class="patch-source-card" data-job="${j.id}">
            <span class="patch-thumb checker"><img src="${j.download_url}" alt="清稿作业 ${j.id.slice(0, 8)}"></span>
            <span class="patch-source-meta">
              <strong>清稿 ${j.id.slice(0, 8)}</strong>
              <span class="muted small">确认快照 rev ${j.snapshot_rev} · ${fmtTime(j.created_at)}</span>
            </span>
          </button>`)
        .join('');
      if (patchDlg.job) {
        const card = patchEls.list.querySelector(`[data-job="${patchDlg.job.id}"]`);
        if (card) card.classList.add('selected');
      }
    } catch (err) {
      patchEls.list.innerHTML = `<div class="form-error">导出记录加载失败：${err.message}</div>`;
    }
  }

  patchEls.list.addEventListener('click', (e) => {
    const card = e.target.closest('.patch-source-card');
    if (!card) return;
    const job = patchDlg.jobs.find((j) => j.id === card.dataset.job);
    if (job) selectSource(job);
  });

  function selectSource(job) {
    patchDlg.job = job;
    patchDlg.rect = null;
    patchDlg.cropCanvas = null;
    hidePatchBanner();
    document.querySelectorAll('.patch-source-card').forEach((c) =>
      c.classList.toggle('selected', c.dataset.job === job.id));
    patchEls.cropPlaceholder.style.display = 'none';
    patchEls.createBtn.disabled = true;
    patchEls.pickBtn.disabled = true;
    const img = new Image();
    img.onload = () => {
      patchDlg.img = img;
      const W = img.naturalWidth;
      const H = img.naturalHeight;
      const scale = Math.min(1, 720 / W);
      patchDlg.scale = scale;
      patchEls.cropCanvas.width = Math.max(1, Math.round(W * scale));
      patchEls.cropCanvas.height = Math.max(1, Math.round(H * scale));
      patchEls.cropCanvas.style.display = 'block';
      // 默认给一个居中的小矩形，用户可直接拖框或改数字
      const rw = Math.max(24, Math.min(160, Math.round(W * 0.26)));
      const rh = Math.max(24, Math.min(120, Math.round(H * 0.26)));
      patchDlg.rect = { x: Math.round((W - rw) / 2), y: Math.round((H - rh) / 2), w: rw, h: rh };
      finalizeCropRect();
      drawCrop();
    };
    img.onerror = () => showPatchBanner('清稿图片加载失败，请点「刷新导出记录」重试', 'error');
    img.src = job.download_url + (job.download_url.includes('?') ? '&' : '?') + 't=' + Date.now();
  }

  function clampInt(v, lo, hi) {
    return Math.max(lo, Math.min(hi, Math.round(v)));
  }

  function cropEventNative(e) {
    const r = patchEls.cropCanvas.getBoundingClientRect();
    const img = patchDlg.img;
    return [
      ((e.clientX - r.left) / Math.max(1, r.width)) * img.naturalWidth,
      ((e.clientY - r.top) / Math.max(1, r.height)) * img.naturalHeight,
    ];
  }

  function drawCrop() {
    const img = patchDlg.img;
    if (!img) return;
    const cw = patchEls.cropCanvas.width;
    const ch = patchEls.cropCanvas.height;
    cropCtx.clearRect(0, 0, cw, ch);
    cropCtx.drawImage(img, 0, 0, cw, ch);
    const r = patchDlg.rect;
    if (!r) return;
    const sc = patchDlg.scale;
    const rx = r.x * sc, ry = r.y * sc, rw = Math.max(1, r.w * sc), rh = Math.max(1, r.h * sc);
    cropCtx.save();
    cropCtx.fillStyle = 'rgba(32,26,16,0.38)';
    cropCtx.fillRect(0, 0, cw, ry);
    cropCtx.fillRect(0, ry + rh, cw, Math.max(0, ch - ry - rh));
    cropCtx.fillRect(0, ry, rx, rh);
    cropCtx.fillRect(rx + rw, ry, Math.max(0, cw - rx - rw), rh);
    cropCtx.restore();
    cropCtx.save();
    cropCtx.strokeStyle = '#d4483a';
    cropCtx.lineWidth = 1.6;
    cropCtx.strokeRect(rx + 0.8, ry + 0.8, Math.max(1, rw - 1.6), Math.max(1, rh - 1.6));
    cropCtx.fillStyle = '#d4483a';
    for (const [hx, hy] of [[rx, ry], [rx + rw, ry], [rx, ry + rh], [rx + rw, ry + rh]]) {
      cropCtx.fillRect(hx - 3, hy - 3, 6, 6);
    }
    cropCtx.restore();
  }

  function syncCropInputs() {
    const r = patchDlg.rect;
    if (!r) return;
    patchEls.x.value = r.x;
    patchEls.y.value = r.y;
    patchEls.w.value = r.w;
    patchEls.h.value = r.h;
  }

  function finalizeCropRect() {
    const img = patchDlg.img;
    if (!img || !patchDlg.rect) return;
    const W = img.naturalWidth;
    const H = img.naturalHeight;
    const r = patchDlg.rect;
    r.x = clampInt(r.x, 0, W - 1);
    r.y = clampInt(r.y, 0, H - 1);
    r.w = clampInt(r.w, 1, W - r.x);
    r.h = clampInt(r.h, 1, H - r.y);
    patchDlg.rect = r;
    syncCropInputs();
    ['x', 'y', 'w', 'h'].forEach((k) => { patchEls[k].disabled = false; });
    patchEls.readout.textContent =
      `源矩形 (${r.x}, ${r.y}) · ${r.w}×${r.h} px · 贴入时 1:1 不缩放`;

    // 生成原生尺寸裁片，供幽灵预览与贴入后的即时绘制
    const off = document.createElement('canvas');
    off.width = r.w;
    off.height = r.h;
    off.getContext('2d').drawImage(patchDlg.img, r.x, r.y, r.w, r.h, 0, 0, r.w, r.h);
    patchDlg.cropCanvas = off;

    // 默认落点：画布居中（输入框记左上角）
    patchEls.dstX.disabled = false;
    patchEls.dstY.disabled = false;
    patchEls.dstX.value = Math.round(state.width / 2 - r.w / 2);
    patchEls.dstY.value = Math.round(state.height / 2 - r.h / 2);
    patchEls.createBtn.disabled = false;
    patchEls.pickBtn.disabled = false;
    drawCrop();
  }

  patchEls.cropCanvas.addEventListener('pointerdown', (e) => {
    if (!patchDlg.img) return;
    e.preventDefault();
    try { patchEls.cropCanvas.setPointerCapture(e.pointerId); } catch (_) { /* noop */ }
    const [nx, ny] = cropEventNative(e);
    patchDlg.drag = { x0: Math.max(0, Math.min(nx, patchDlg.img.naturalWidth)),
                      y0: Math.max(0, Math.min(ny, patchDlg.img.naturalHeight)) };
    patchDlg.rect = { x: Math.round(nx), y: Math.round(ny), w: 1, h: 1 };
    drawCrop();
  });

  patchEls.cropCanvas.addEventListener('pointermove', (e) => {
    if (!patchDlg.drag || !patchDlg.img) return;
    const [nx, ny] = cropEventNative(e);
    const W = patchDlg.img.naturalWidth;
    const H = patchDlg.img.naturalHeight;
    const x1 = Math.max(0, Math.min(nx, W));
    const y1 = Math.max(0, Math.min(ny, H));
    const x0 = patchDlg.drag.x0;
    const y0 = patchDlg.drag.y0;
    patchDlg.rect = {
      x: Math.round(Math.min(x0, x1)),
      y: Math.round(Math.min(y0, y1)),
      w: Math.max(1, Math.round(Math.abs(x1 - x0))),
      h: Math.max(1, Math.round(Math.abs(y1 - y0))),
    };
    syncCropInputs();
    drawCrop();
  });

  function endCropDrag() {
    if (!patchDlg.drag) return;
    patchDlg.drag = null;
    finalizeCropRect();
  }
  patchEls.cropCanvas.addEventListener('pointerup', endCropDrag);
  patchEls.cropCanvas.addEventListener('pointercancel', endCropDrag);

  function bindRectInput(key, maxKey) {
    patchEls[key].addEventListener('input', () => {
      if (!patchDlg.img || !patchDlg.rect) return;
      const v = parseInt(patchEls[key].value, 10);
      if (!Number.isFinite(v)) return;
      patchDlg.rect[key] = v;
      finalizeCropRect();
    });
  }
  bindRectInput('x');
  bindRectInput('y');
  bindRectInput('w');
  bindRectInput('h');

  const DEFAULT_HINT_TEXT =
    '在底稿上按住拖动即可描线 · 橡皮只擦它之前的墨线与贴片 · 「贴片」可从已导出清稿框取重复纹样';

  function resetStageHint() {
    const hint = $('#stage-hint');
    if (hint) hint.textContent = DEFAULT_HINT_TEXT;
  }

  function enterPlacementMode() {
    if (!patchDlg.rect || !patchDlg.cropCanvas) {
      toast('请先在清稿上框选矩形', 'warn');
      return;
    }
    state.placing = { rect: Object.assign({}, patchDlg.rect), cropCanvas: patchDlg.cropCanvas };
    patchModal.hidden = true;
    document.body.classList.remove('modal-open');
    canvas.classList.add('placing-patch');
    if (ghostCtx) ghostCtx.clearRect(0, 0, state.width, state.height);
    canvas.scrollIntoView({ block: 'center' });
    const hint = $('#stage-hint');
    if (hint) {
      hint.style.display = '';
      hint.textContent =
        `点击画布放置 ${patchDlg.rect.w}×${patchDlg.rect.h} 贴片（点击点为贴片中心）· Esc 取消`;
    }
  }

  function cancelPlacement() {
    if (!state.placing) return;
    state.placing = null;
    canvas.classList.remove('placing-patch');
    if (ghostCtx) ghostCtx.clearRect(0, 0, state.width, state.height);
    resetStageHint();
    patchModal.hidden = false;
    document.body.classList.add('modal-open');
  }

  patchEls.pickBtn.addEventListener('click', enterPlacementMode);

  async function submitPatch(dx, dy) {
    if (!patchDlg.job || !patchDlg.rect || patchDlg.submitting) return null;
    const r = patchDlg.rect;
    patchDlg.submitting = true;
    patchEls.createBtn.disabled = true;
    patchEls.pickBtn.disabled = true;
    try {
      const saved = await api(`/api/canvases/${canvasId}/patches`, {
        method: 'POST',
        body: JSON.stringify({
          source_job: patchDlg.job.id,
          rect: { x: r.x, y: r.y, w: r.w, h: r.h },
          dst: { x: Math.round(dx), y: Math.round(dy) },
        }),
      });
      state.placing = null;
      canvas.classList.remove('placing-patch');
      if (ghostCtx) ghostCtx.clearRect(0, 0, state.width, state.height);
      closePatchModal();
      resetStageHint();
      await loadCanvas();
      // 立即用本地裁片画出新贴片，不等 crop.png 加载
      if (patchDlg.cropCanvas && saved && saved.id != null) {
        state.patchImgs.set(saved.id, patchDlg.cropCanvas);
        renderAll();
      }
      markPreviewStale();
      toast(`贴片已贴入：${r.w}×${r.h}px，左上角 (${Math.round(dx)}, ${Math.round(dy)})，笔迹表已单列一笔`, 'success', 5200);
      return saved;
    } catch (err) {
      toast('贴片贴入失败：' + err.message, 'error', 5200);
      resetStageHint();
      if (state.placing || patchModal.hidden) {
        state.placing = null;
        canvas.classList.remove('placing-patch');
        if (ghostCtx) ghostCtx.clearRect(0, 0, state.width, state.height);
        patchModal.hidden = false;
        document.body.classList.add('modal-open');
        showPatchBanner('贴入被退回：' + err.message + '。可调整矩形或落点后重试。', 'error');
      } else {
        showPatchBanner('贴入失败：' + err.message, 'error');
      }
      return null;
    } finally {
      patchDlg.submitting = false;
      patchEls.createBtn.disabled = false;
      patchEls.pickBtn.disabled = !!(patchDlg.rect && patchDlg.cropCanvas);
    }
  }

  function placePatchAtPoint(p) {
    if (!state.placing || patchDlg.submitting) return;
    const { rect } = state.placing;
    // 点击点作为贴片中心，换算左上角
    const dx = p[0] - rect.w / 2;
    const dy = p[1] - rect.h / 2;
    submitPatch(dx, dy);
  }

  patchEls.createBtn.addEventListener('click', () => {
    if (!patchDlg.rect) {
      showPatchBanner('请先在清稿上拖出矩形（或填写矩形坐标）。', 'warn');
      return;
    }
    const dx = parseInt(patchEls.dstX.value, 10);
    const dy = parseInt(patchEls.dstY.value, 10);
    if (!Number.isFinite(dx) || !Number.isFinite(dy)) {
      showPatchBanner('请填写合法的落点 X / Y（左上角像素坐标），或点「在画布上点选位置」。', 'warn');
      return;
    }
    submitPatch(dx, dy);
  });

  /* ---------------- 初始化 ---------------- */
  function updateMeta() {
    $('#meta-rev').textContent = '版本 rev ' + state.rev;
    const nInk = state.strokes.filter((s) => s.kind === 'ink').length;
    const nEraser = state.strokes.filter((s) => s.kind === 'eraser').length;
    const nPatch = state.strokes.filter((s) => s.kind === 'patch').length;
    $('#meta-count').textContent = `${state.strokes.length} 条`;
    $('#meta-count').title = `墨线 ${nInk} · 橡皮 ${nEraser} · 贴片 ${nPatch}`;
    $('#table-count').textContent = state.strokes.length;
  }

  async function loadCanvas() {
    const c = await api(`/api/canvases/${canvasId}`);
    state.width = c.width;
    state.height = c.height;
    state.rev = c.rev;
    state.strokes = c.strokes || [];
    state.patchImgs.clear();
    canvas.width = c.width;
    canvas.height = c.height;
    if (ghostCanvas) {
      ghostCanvas.width = c.width;
      ghostCanvas.height = c.height;
    }
    baseImg.src = c.base_url + '?v=' + Date.now();
    $('#canvas-name').textContent = c.name;
    $('#meta-size').textContent = c.width + '×' + c.height;
    updateMeta();
    renderAll();
    renderTable();
    loadPatchImages(state.strokes);
    loadJobs();
    const nPatch = state.strokes.filter((s) => s.kind === 'patch').length;
    setSaveStatus(`已载入 ${state.strokes.length} 条历史笔迹（含贴片 ${nPatch} 块）· 就绪`);
  }

  loadCanvas().catch((err) => {
    setSaveStatus('底稿载入失败：' + err.message, 'error');
    toast('底稿载入失败：' + err.message, 'error', 6000);
  });
})();
