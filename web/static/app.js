// 一键多平台发布 - Web 面板前端

const PLATFORM_ICONS = {
  douyin: '🎵', kuaishou: '⚡', xiaohongshu: '📕', shipinhao: '🎬',
  bilibili: '📺', zhihu: '💡', baijiahao: '📰', toutiao: '📱',
  youtube: '▶️', facebook: '👥',
};

const STATE_LABELS = {
  valid: '有效', stale: '待验证', expired: '已过期', missing: '未导入',
};

// ---------- WebSocket ----------
function initWS() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  const statusEl = document.getElementById('ws-status');
  ws.onopen = () => statusEl.className = 'ws-status online',
                 statusEl.querySelector('.text').textContent = '已连接';
  ws.onclose = () => {
    statusEl.className = 'ws-status offline';
    statusEl.querySelector('.text').textContent = '已断开（5s 后重连）';
    setTimeout(initWS, 5000);
  };
  ws.onerror = () => ws.close();
  ws.onmessage = (e) => {
    try {
      const ev = JSON.parse(e.data);
      if (ev.kind === 'heartbeat' || ev.kind === 'hello') return;
      appendLog(ev);
      // 登录完成 → 自动刷新平台卡片
      if ((ev.kind === 'done' || ev.kind === 'failed') && ev.platform !== 'system') {
        refreshAll();
      }
    } catch {}
  };
}

// ---------- 加载平台列表 ----------
async function refreshAll() {
  const grid = document.getElementById('platforms');
  grid.innerHTML = '<div class="loading">加载中…</div>';
  try {
    const rows = await fetch('/api/platforms').then(r => r.json());
    renderPlatforms(rows);
    renderPlatformPicker(rows);
    updateStats(rows);
  } catch (e) {
    grid.innerHTML = `<div class="loading">加载失败：${e}</div>`;
  }
}

function renderPlatforms(rows) {
  const grid = document.getElementById('platforms');
  grid.innerHTML = '';
  for (const p of rows) {
    const card = document.createElement('div');
    card.className = 'platform-card';
    card.innerHTML = `
      <div class="header">
        <div class="icon">${PLATFORM_ICONS[p.code] || '📡'}</div>
        <div class="meta">
          <div class="name">${escapeHTML(p.name)}</div>
          <div class="code">${p.code}</div>
        </div>
        <div class="badge ${p.state}">${STATE_LABELS[p.state] || p.state}</div>
      </div>
      <div class="info">
        ${renderAccount(p)}
        ${p.has_cookie ? `
          <div>Cookie: ${p.cookie_count} 条（${p.persistent_count || 0} 持久 · ${p.session_count || 0} 会话）</div>
          ${p.earliest_expiry ? `<div>最早过期：${p.earliest_expiry}</div>` : ''}
          ${p.last_verified_at ? `<div>上次验证：${formatTime(p.last_verified_at)}</div>` : ''}
        ` : '<div>未导入 cookie</div>'}
      </div>
      <div class="actions">
        <button onclick="loginPlatform('${p.code}')">📷 扫码登录</button>
        ${p.has_cookie ? `
          <button onclick="verifyPlatform('${p.code}')">🔍 验证</button>
          <button onclick="toggleCookies('${p.code}', this)">📋</button>
          <button class="danger" onclick="deleteCookies('${p.code}')">🗑</button>
        ` : ''}
      </div>
      <div class="cookie-list" id="cookies-${p.code}"></div>
    `;
    grid.appendChild(card);
  }
}

function renderAccount(p) {
  if (!p.has_cookie || !p.account || !p.account.name) return '';
  const acc = p.account;
  let html = '<div class="account">';
  if (acc.avatar) html += `<img src="${escapeHTML(acc.avatar)}" onerror="this.style.display='none'">`;
  html += `<span class="aname">${escapeHTML(acc.name)}</span>`;
  html += '</div>';
  return html;
}

function renderPlatformPicker(rows) {
  const picker = document.getElementById('platforms-pick');
  picker.innerHTML = '';
  for (const p of rows) {
    const label = document.createElement('label');
    label.className = p.has_cookie && p.state === 'valid' ? 'ready' : '';
    const checked = p.has_cookie && p.state !== 'missing';
    label.innerHTML = `
      <input type="checkbox" name="platform" value="${p.code}" ${checked ? 'checked' : ''}>
      <span>${PLATFORM_ICONS[p.code] || '📡'} ${escapeHTML(p.name)}</span>
    `;
    picker.appendChild(label);
  }
}

function updateStats(rows) {
  const s = { valid: 0, stale: 0, expired: 0, missing: 0 };
  for (const p of rows) s[p.state] = (s[p.state] || 0) + 1;
  for (const k of Object.keys(s)) {
    document.getElementById(`stat-${k}`).textContent = s[k];
  }
}

// ---------- 平台操作 ----------
async function loginPlatform(code) {
  const btn = event.target;
  btn.disabled = true; btn.textContent = '扫码中…';
  try {
    const r = await fetch(`/api/cookies/login/${code}`, { method: 'POST' });
    const d = await r.json();
    if (!d.ok) alert(d.message || '触发失败');
  } catch (e) { alert(e); }
  setTimeout(() => { btn.disabled = false; btn.textContent = '📷 扫码登录'; }, 1000);
}

async function verifyPlatform(code) {
  const btn = event.target;
  btn.disabled = true;
  try {
    const r = await fetch(`/api/verify/${code}`, { method: 'POST' });
    const d = await r.json();
    alert(d.ok ? `${code} 验证通过` : `${code} 验证失败（可能 cookie 已过期）`);
    refreshAll();
  } catch (e) { alert(e); }
  btn.disabled = false;
}

async function deleteCookies(code) {
  if (!confirm(`确定删除 ${code} 的 cookie？`)) return;
  await fetch(`/api/cookies/${code}`, { method: 'DELETE' });
  refreshAll();
}

async function toggleCookies(code, btn) {
  const card = btn.closest('.platform-card');
  card.classList.toggle('expanded');
  const container = document.getElementById(`cookies-${code}`);
  if (card.classList.contains('expanded') && !container.innerHTML) {
    container.innerHTML = '<div style="padding:6px;">加载中…</div>';
    try {
      const detail = await fetch(`/api/platforms/${code}`).then(r => r.json());
      if (detail.cookies && detail.cookies.length) {
        container.innerHTML = '<table>' + detail.cookies.map(c => `
          <tr>
            <td>${escapeHTML(c.name)}</td>
            <td>${escapeHTML(c.domain)}</td>
            <td>${c.expires_at}</td>
          </tr>
        `).join('') + '</table>';
      } else {
        container.innerHTML = '<div style="padding:6px;">无 cookie</div>';
      }
    } catch (e) {
      container.innerHTML = `<div style="padding:6px;color:var(--danger)">${e}</div>`;
    }
  }
}

// ---------- 发布 ----------
document.getElementById('post-form').onsubmit = async (e) => {
  e.preventDefault();
  const submit = document.getElementById('post-submit');
  submit.disabled = true; submit.textContent = '发布中…';
  clearLog();

  const form = e.target;
  const data = new FormData();
  data.append('file', form.file.files[0]);
  if (form.cover.files[0]) data.append('cover', form.cover.files[0]);
  data.append('title', form.title.value);
  data.append('description', form.description.value);
  data.append('tags', form.tags.value);
  if (form.publish_at.value) {
    const dt = new Date(form.publish_at.value);
    data.append('publish_at', dt.toISOString().slice(0, 16));
  }
  data.append('platforms', Array.from(form.querySelectorAll('input[name="platform"]:checked'))
    .map(cb => cb.value).join(','));
  data.append('no_poll', document.getElementById('post-no-poll').checked);

  try {
    const r = await fetch('/api/post', { method: 'POST', body: data });
    const d = await r.json();
    if (!d.ok) alert(d.message || '提交失败');
    else appendLog({ platform: 'system', kind: 'submit_done', message: `任务已提交：${d.task_id}` });
  } catch (e) { alert(e); }
  submit.disabled = false; submit.textContent = '🚀 开始发布';
};

// ---------- 日志 ----------
function appendLog(ev) {
  const log = document.getElementById('log');
  const line = document.createElement('div');
  line.className = 'line';
  line.dataset.state = ev.state || '';
  const marks = {
    upload_start: '📤', upload_progress: '⏫', upload_done: '✅',
    submit_start: '📝', submit_progress: '⏳', submit_done: '✅',
    review_state: '🔎', done: '🎉', failed: '❌', log: '💬',
    hello: '👋',
  };
  line.innerHTML = `
    <span class="mark">${marks[ev.kind] || '•'}</span>
    <span class="ts">${formatTime(ev.ts)}</span>
    <span class="platform">${escapeHTML(ev.platform)}</span>
    <span class="msg">${escapeHTML(ev.message)}${ev.progress != null ? ` (${Math.round(ev.progress*100)}%)` : ''}</span>
  `;
  log.appendChild(line);
  log.scrollTop = log.scrollHeight;
  // 限制日志行数
  while (log.children.length > 200) log.removeChild(log.firstChild);
}

function clearLog() { document.getElementById('log').innerHTML = ''; }

// ---------- 历史回执 ----------
async function loadReceipts() {
  const el = document.getElementById('receipts');
  el.innerHTML = '<div class="loading">加载中…</div>';
  try {
    const items = await fetch('/api/receipts').then(r => r.json());
    if (!items.length) { el.innerHTML = '<div class="loading">暂无</div>'; return; }
    el.innerHTML = items.map(r => {
      const ps = (r.results || []).map(p =>
        `<span class="${p.ok ? 'ok' : 'fail'}">${escapeHTML(p.platform)}${p.ok ? ' ✓' : ' ✗'}</span>`
      ).join('');
      return `
        <div class="receipt">
          <div class="header">
            <div class="ts">${formatTime(r.content?.files?.[0] ? r.results?.[0]?.started_at : '')}</div>
            <div style="font-size:12px;color:var(--text-dim)">${escapeHTML(r.content?.title || '')}</div>
          </div>
          <div class="platforms">${ps}</div>
        </div>
      `;
    }).join('');
  } catch (e) { el.innerHTML = `<div class="loading">${e}</div>`; }
}

// ---------- 工具 ----------
function escapeHTML(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function formatTime(iso) {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString('zh-CN', { hour12: false });
  } catch { return ''; }
}

// ---------- 启动 ----------
refreshAll();
loadReceipts();
initWS();
setInterval(refreshAll, 60000);  // 每分钟刷新一次