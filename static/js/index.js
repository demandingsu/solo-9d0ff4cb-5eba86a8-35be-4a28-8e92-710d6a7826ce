/* 首页：PNG 上传（含拖放）与内置演示底稿创建 */
(function () {
  'use strict';

  const form = document.getElementById('upload-form');
  const fileInput = document.getElementById('png-file');
  const dropzone = document.getElementById('dropzone');
  const filenameLabel = document.getElementById('dz-filename');
  const errorBox = document.getElementById('upload-error');
  const uploadBtn = document.getElementById('upload-btn');
  const demoBtn = document.getElementById('demo-btn');

  function showError(msg) {
    errorBox.textContent = msg;
    errorBox.hidden = false;
  }
  function clearError() {
    errorBox.textContent = '';
    errorBox.hidden = true;
  }

  function setFile(file) {
    if (!file) return;
    const isPng = file.type === 'image/png' || /\.png$/i.test(file.name);
    if (!isPng) {
      showError('只接受 PNG 格式的底稿文件。');
      fileInput.value = '';
      filenameLabel.hidden = true;
      return;
    }
    clearError();
    // 通过 DataTransfer 让 input.files 包含拖入的文件
    try {
      const dt = new DataTransfer();
      dt.items.add(file);
      fileInput.files = dt.files;
    } catch (e) {
      /* 旧浏览器兜底：直接使用 input 选择即可 */
    }
    filenameLabel.textContent = '已选择：' + file.name + '（' + (file.size / 1024).toFixed(1) + ' KB）';
    filenameLabel.hidden = false;
  }

  fileInput.addEventListener('change', () => {
    if (fileInput.files && fileInput.files[0]) setFile(fileInput.files[0]);
  });

  ['dragenter', 'dragover'].forEach((evt) =>
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.add('drag');
    })
  );
  ['dragleave', 'drop'].forEach((evt) =>
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.remove('drag');
    })
  );
  dropzone.addEventListener('drop', (e) => {
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) setFile(file);
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    clearError();
    const file = fileInput.files && fileInput.files[0];
    if (!file) {
      showError('请先选择一张 PNG 底稿（也可以拖入虚线框）。');
      return;
    }
    const fd = new FormData();
    fd.append('image', file);
    fd.append('name', form.elements.name.value || '');

    uploadBtn.disabled = true;
    uploadBtn.textContent = '上传中…';
    try {
      const res = await fetch('/api/canvases', { method: 'POST', body: fd });
      const data = await res.json().catch(() => null);
      if (!res.ok) {
        throw new Error((data && data.message) || ('上传失败（HTTP ' + res.status + '）'));
      }
      window.location.href = '/canvas/' + data.id;
    } catch (err) {
      showError(err.message);
      uploadBtn.disabled = false;
      uploadBtn.textContent = '上传并开始描线';
    }
  });

  demoBtn.addEventListener('click', async () => {
    demoBtn.disabled = true;
    const oldText = demoBtn.textContent;
    demoBtn.textContent = '正在准备演示底稿…';
    try {
      const res = await fetch('/api/demo-canvas', { method: 'POST' });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error((data && data.message) || '创建失败');
      window.location.href = '/canvas/' + data.id;
    } catch (err) {
      alert('演示底稿创建失败：' + err.message);
      demoBtn.disabled = false;
      demoBtn.textContent = oldText;
    }
  });
})();
