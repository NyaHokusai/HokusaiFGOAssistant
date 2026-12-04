(function () {
  'use strict';

  let bridge = null;
  let lastState = null;
  let toastTimer = null;

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function escapeHtml(text) {
    return String(text == null ? '' : text)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function showToast(msg) {
    const el = $('#toast');
    el.textContent = msg || '';
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
  }

  function call(name, ...args) {
    return new Promise((resolve) => {
      if (!bridge || typeof bridge[name] !== 'function') {
        resolve(null);
        return;
      }
      bridge[name](...args, resolve);
    });
  }

  function switchPage(name) {
    $$('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.page === name));
    $$('.page').forEach((p) => p.classList.toggle('active', p.dataset.page === name));
  }

  function renderDevices(state) {
    const devices = state.devices || [];
    const online = devices.length > 0;
    const top = $('#topStatus');
    top.textContent = online ? `${devices.length} 台设备在线` : '设备未连接';
    top.parentElement.classList.toggle('online', online);

    $$('select[data-device]').forEach((sel) => {
      const kind = sel.dataset.device;
      const previous = sel.value || (state.selected && state.selected[kind]) || '';
      sel.innerHTML = '<option value="">未选择设备</option>' +
        devices.map((d) => `<option value="${escapeHtml(d.serial)}">${escapeHtml(d.label)}</option>`).join('');
      sel.value = devices.some((d) => d.serial === previous) ? previous : '';
    });

    ['auto', 'friend'].forEach((kind) => {
      const info = $(`#${kind}DeviceInfo`);
      if (!info) return;
      const selected = devices.find((d) => d.serial === state.selected[kind]);
      info.textContent = selected
        ? `已选 ${selected.label} · 所有点击均在设备内部完成。`
        : (online ? '请选择一台设备。' : '未检测到设备。请在设置中指定 adb.exe 路径，或点击“扫描模拟器”。');
    });

    const list = $('#deviceList');
    if (!list) return;
    list.innerHTML = devices.length
      ? devices.map((d) => `<div class="device-row"><span>${escapeHtml(d.label)}</span><span class="tag">ONLINE</span></div>`).join('')
      : '<div class="device-empty">未检测到在线设备。</div>';
  }

  function renderTemplateGrid(containerId, items, allowRecord = true) {
    const box = document.getElementById(containerId);
    if (!box || !items) return;
    box.innerHTML = items.map((it) => `
      <div class="template-item">
        <span class="template-dot ${escapeHtml(it.status)}"></span>
        <div class="template-copy"><strong>${escapeHtml(it.name)}</strong><span>${escapeHtml(it.desc || '')}</span></div>
        ${allowRecord ? `<button type="button" class="template-btn" data-template="${escapeHtml(it.key)}">框选</button>` : ''}
      </div>`).join('');
  }

  function renderConfig(state) {
    const cfg = state.config || {};
    const map = {
      threshold: 'threshold', holdSeconds: 'hold_seconds',
      hotkeyAuto: 'hotkey_auto', hotkeyFriend: 'hotkey_friend', adbPath: 'adb_path'
    };
    Object.entries(map).forEach(([id, key]) => {
      const el = document.getElementById(id);
      if (el && document.activeElement !== el && cfg[key] !== undefined) {
        el.value = cfg[key];
      }
    });
    $$('#useRow button').forEach((b) => b.classList.toggle('active', Number(b.dataset.row) === Number(cfg.use_row)));
    const rowHint = $('#rowHint');
    if (rowHint) rowHint.textContent = `当前第 ${cfg.use_row || 1} 行`;
  }

  function renderState(state) {
    lastState = state;
    $('#version').textContent = `v${state.version}`;
    renderDevices(state);
    renderConfig(state);
    renderTemplateGrid('autoTemplates', state.templates.auto);
    renderTemplateGrid('friendTemplates', state.templates.friend);
    renderTemplateGrid('supportRows', state.templates.supportRows);

    ['auto', 'friend'].forEach((kind) => {
      const running = !!(state.running && state.running[kind]);
      const pill = $(`#${kind}State`);
      pill.classList.toggle('running', running);
      pill.querySelector('span').textContent = running ? '运行中' : '待机';
      $(`#${kind}Start`).disabled = running;
      $(`#${kind}Stop`).disabled = !running;
      const title = $(`#${kind}HeroTitle`);
      const sub = $(`#${kind}HeroSub`);
      if (title) title.textContent = running ? '正在运行' : '准备就绪';
      if (sub) sub.textContent = state.stateText[kind] || '等待启动…';
    });

    const logView = $('#logView');
    const logs = state.logs || [];
    logView.innerHTML = logs.map((line) => {
      const idx = line.indexOf('] ');
      const time = idx > 0 ? line.slice(1, idx) : '--:--:--';
      const msg = idx > 0 ? line.slice(idx + 2) : line;
      return `<div class="log-line"><span class="log-time">${escapeHtml(time)}</span><span class="log-msg">${escapeHtml(msg)}</span></div>`;
    }).join('');
    logView.scrollTop = logView.scrollHeight;
  }

  async function refreshState() {
    const raw = await call('getState');
    if (!raw) return;
    try { renderState(JSON.parse(raw)); } catch (e) { console.error(e); }
  }

  function bindEvents() {
    $$('.nav-item').forEach((btn) => btn.addEventListener('click', () => switchPage(btn.dataset.page)));

    $$('[data-win]').forEach((btn) => btn.addEventListener('click', () => {
      const act = btn.dataset.win;
      if (act === 'min') call('minimize');
      else if (act === 'max') call('toggleMaximize');
      else call('closeWindow');
    }));

    const titlebar = $('#titlebar');
    let dragging = false;
    titlebar.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 || e.target.closest('button')) return;
      dragging = true;
      call('beginDrag');
    });
    window.addEventListener('pointermove', () => { if (dragging) call('dragMove'); });
    window.addEventListener('pointerup', () => { if (dragging) { dragging = false; call('endDrag'); } });

    $('#autoStart').addEventListener('click', async () => { await call('startAuto'); refreshState(); });
    $('#autoStop').addEventListener('click', async () => { await call('stopAuto'); refreshState(); });
    $('#friendStart').addEventListener('click', async () => { await call('startFriend'); refreshState(); });
    $('#friendStop').addEventListener('click', async () => { await call('stopFriend'); refreshState(); });

    $('#autoScan').addEventListener('click', async () => { await call('scanDevices'); await refreshState(); showToast('已完成模拟器端口扫描'); });
    $('#friendScan').addEventListener('click', async () => { await call('scanDevices'); await refreshState(); showToast('已完成模拟器端口扫描'); });
    $('#scanDevices').addEventListener('click', async () => { await call('scanDevices'); await refreshState(); showToast('已完成模拟器端口扫描'); });
    $('#autoRefresh').addEventListener('click', async () => { await call('refreshDevices'); refreshState(); });
    $('#friendRefresh').addEventListener('click', async () => { await call('refreshDevices'); refreshState(); });

    $$('select[data-device]').forEach((sel) => sel.addEventListener('change', async () => {
      await call('setSelected', sel.dataset.device, sel.value);
      refreshState();
    }));

    $$('#useRow button').forEach((btn) => btn.addEventListener('click', async () => {
      await call('setUseRow', Number(btn.dataset.row));
      refreshState();
    }));

    $('#threshold').addEventListener('change', (e) => call('setConfig', 'threshold', e.target.value));
    $('#holdSeconds').addEventListener('change', (e) => call('setConfig', 'hold_seconds', e.target.value));

    $('#saveHotkeys').addEventListener('click', async () => {
      const auto = $('#hotkeyAuto').value.trim();
      const friend = $('#hotkeyFriend').value.trim();
      const okA = await call('setConfig', 'hotkey_auto', auto);
      const okF = await call('setConfig', 'hotkey_friend', friend);
      if (okA === false || okF === false) showToast('热键格式无效或已被占用');
      else showToast('热键已保存');
      refreshState();
    });

    $('#saveAdb').addEventListener('click', async () => {
      await call('setConfig', 'adb_path', $('#adbPath').value.trim());
      await call('refreshDevices');
      refreshState();
      showToast('ADB 路径已保存');
    });

    $('#clearLogs').addEventListener('click', async () => { await call('clearLogs'); refreshState(); });

    document.addEventListener('click', async (e) => {
      const btn = e.target.closest('[data-template]');
      if (!btn) return;
      const result = await call('recordTemplate', btn.dataset.template);
      if (result) {
        try {
          const info = JSON.parse(result);
          showToast(info.message);
        } catch (_) { showToast(result); }
      }
      refreshState();
    });
  }

  function init() {
    bindEvents();
    if (typeof QWebChannel === 'undefined') {
      showToast('WebChannel 未加载，界面无法连接后端');
      return;
    }
    new QWebChannel(qt.webChannelTransport, (channel) => {
      bridge = channel.objects.bridge;
      bridge.stateChanged.connect(refreshState);
      bridge.logAdded.connect((line) => {
        const view = $('#logView');
        const idx = line.indexOf('] ');
        const time = idx > 0 ? line.slice(1, idx) : '--:--:--';
        const msg = idx > 0 ? line.slice(idx + 2) : line;
        view.insertAdjacentHTML('beforeend', `<div class="log-line"><span class="log-time">${escapeHtml(time)}</span><span class="log-msg">${escapeHtml(msg)}</span></div>`);
        view.scrollTop = view.scrollHeight;
      });
      bridge.toast.connect(showToast);
      refreshState();
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
