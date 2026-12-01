/* ldc1.0 前端逻辑：视图路由、数据渲染、接管电脑会话、设置 */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const state = {
  view: 'dashboard',
  health: null,
  settings: null,
  reportId: null,
  session: null,
  answeredSession: null,
  chatRevision: 0,
  pollTimer: null,
  runTimer: null,
  viewLoaded: {},
};

const VIEW_META = {
  dashboard: ['概览', '每日自动收录 GitHub 高星项目，由本地大模型生成中文日报'],
  reports: ['每日报告', '每天一份可直接分享的项目情报，落在本地 data/reports 目录'],
  repos: ['项目库', '去重归档的全部收录项目，可按语言、星标与热度检索'],
  agent: ['接管电脑', '完全自主执行模式：模型可直接操作鼠标键盘、命令与文件'],
  images: ['识图与改图', '图片分析、全图和局部编辑'],
  memory: ['记忆与错误', '每次失败都会落库并蒸馏成经验，自动注入后续任务的提示词'],
  settings: ['设置', 'Token、模型、采集规模与每日定时都在这里'],
};

/* ---------------- 基础工具 ---------------- */
function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function fmtNum(n) {
  return (Number(n) || 0).toLocaleString('zh-CN');
}

function fmtStars(n) {
  n = Number(n) || 0;
  if (n >= 1000) {
    const s = (n / 1000).toFixed(1);
    return (s.endsWith('.0') ? s.slice(0, -2) : s) + 'k';
  }
  return String(n);
}

function shortTime(s) {
  return (s || '').replace(/:\d{2}$/, '').replace(' ', ' · ');
}

function toast(msg, type = '') {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show ' + type;
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = 'toast'; }, 3600);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  let data = {};
  try { data = await res.json(); } catch (e) { /* ignore */ }
  if (!res.ok) throw new Error(data.error || data.message || ('HTTP ' + res.status));
  return data;
}

function post(path, body) {
  return api(path, { method: 'POST', body: JSON.stringify(body || {}) });
}

/* ---------------- Markdown 渲染 ---------------- */
function inlineMd(text) {
  let s = esc(text);
  s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, t, u) =>
    /^https?:\/\//i.test(u) ? `<a href="${u}" target="_blank" rel="noreferrer">${t}</a>` : t);
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g,
    (m, p, u) => `${p}<a href="${u}" target="_blank" rel="noreferrer">${u}</a>`);
  return s;
}

function mdRender(src) {
  const lines = String(src || '').replace(/\r/g, '').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];

    if (/^\s*```/.test(line)) {
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) { buf.push(lines[i]); i++; }
      i++;
      out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`);
      continue;
    }

    if (/^\s*\|.*\|\s*$/.test(line)) {
      const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) { rows.push(lines[i]); i++; }
      const parse = (r) => r.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
      const cells = rows.map(parse).filter(r => !r.every(c => /^:?-{2,}:?$/.test(c)));
      if (cells.length) {
        const head = cells[0];
        let html = '<table><thead><tr>' + head.map(c => `<th>${inlineMd(c)}</th>`).join('') + '</tr></thead><tbody>';
        cells.slice(1).forEach(r => {
          html += '<tr>' + head.map((_, idx) => `<td>${inlineMd(r[idx] || '')}</td>`).join('') + '</tr>';
        });
        out.push(html + '</tbody></table>');
      }
      continue;
    }

    const h = line.match(/^\s*(#{1,4})\s+(.*)$/);
    if (h) {
      const lv = h[1].length;
      out.push(`<h${lv}>${inlineMd(h[2])}</h${lv}>`);
      i++;
      continue;
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*+]\s+/, ''));
        i++;
      }
      out.push('<ul>' + items.map(t => `<li>${inlineMd(t)}</li>`).join('') + '</ul>');
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ''));
        i++;
      }
      out.push('<ol>' + items.map(t => `<li>${inlineMd(t)}</li>`).join('') + '</ol>');
      continue;
    }

    if (/^\s*>\s?/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        buf.push(lines[i].replace(/^\s*>\s?/, ''));
        i++;
      }
      out.push(`<blockquote>${buf.map(inlineMd).join('<br>')}</blockquote>`);
      continue;
    }

    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      out.push('<hr>');
      i++;
      continue;
    }

    if (!line.trim()) { i++; continue; }

    const buf = [line];
    i++;
    while (i < lines.length && lines[i].trim() &&
           !/^\s*(#{1,4})\s|^\s*[-*+]\s|^\s*\d+\.\s|^\s*>\s?|^\s*\|.*\|\s*$|^\s*```/.test(lines[i])) {
      buf.push(lines[i]);
      i++;
    }
    out.push(`<p>${buf.map(inlineMd).join('<br>')}</p>`);
  }
  return out.join('\n');
}

/* ---------------- 路由 ---------------- */
function showView(name) {
  state.view = name;
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  $$('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + name));
  const meta = VIEW_META[name] || ['', ''];
  $('#view-title').textContent = meta[0];
  $('#view-sub').textContent = meta[1];
  $('.main').scrollTop = 0;
  if (name === 'images') {
    const nav = $('#nav');
    if (nav.scrollWidth > nav.clientWidth) {
      $('.nav-item.active', nav).scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
  }
  loadView(name);
}

function loadView(name) {
  if (name === 'dashboard') loadDashboard();
  else if (name === 'reports') loadReports();
  else if (name === 'repos') loadRepos();
  else if (name === 'memory') loadMemory();
  else if (name === 'settings') loadSettings();
}

/* ---------------- 健康状态 ---------------- */
async function refreshHealth(silent = true) {
  const badge = $('#llm-badge');
  try {
    const h = await api('/api/health');
    if (!h.ok) throw new Error('本地服务返回无效状态');
    state.health = h;
    const llm = h.llm || {};
    $('#side-status').className = 'status-dot ok';
    $('#side-status').textContent = '本地服务在线';
    if (llm.ok && llm.model_installed) {
      badge.textContent = llm.fallback ? `备用模型 ${llm.model}` : llm.model;
      badge.className = llm.fallback ? 'badge warn' : 'badge good';
    } else {
      badge.textContent = llm.checking ? '模型检测中…' : (llm.ok ? '模型不可用' : '模型服务离线');
      badge.className = llm.checking ? 'badge ghost' : 'badge warn';
    }
    const tok = $('#token-badge');
    tok.textContent = h.token_set ? 'Token 已配置' : 'Token 未配置';
    tok.className = 'badge ' + (h.token_set ? 'ghost' : 'warn');
    const sch = $('#schedule-badge');
    sch.textContent = h.schedule && h.schedule.auto ? `每日 ${h.schedule.time} 自动收录` : '定时未开启';
    sch.className = 'badge ' + (h.schedule && h.schedule.auto ? 'ghost' : 'ghost');
    setRunButtons(h.running);
    if (h.running) startRunPolling();
    return h;
  } catch (e) {
    state.health = null;
    $('#side-status').className = 'status-dot bad';
    $('#side-status').textContent = '无法连接本地服务';
    badge.textContent = '模型状态未知';
    badge.className = 'badge warn';
    if (!silent) toast('连接失败：' + e.message, 'bad');
    return null;
  }
}

function setRunButtons(running) {
  const btns = ['#btn-run', '#btn-run2'];
  btns.forEach(id => {
    const b = $(id);
    if (b) {
      b.disabled = running;
      if (id === '#btn-run') b.textContent = running ? '采集进行中…' : '立即收录';
    }
  });
}

function startRunPolling() {
  if (state.runTimer) return;
  setRunButtons(true);
  state.runTimer = setInterval(async () => {
    const h = await refreshHealth();
    if (h && !h.running) {
      clearInterval(state.runTimer);
      state.runTimer = null;
      setRunButtons(false);
      const last = h.last_run;
      if (last) {
        toast(last.status === 'done' ? `收录完成：${last.message}` : `采集失败：${last.message}`,
          last.status === 'done' ? 'ok' : 'bad');
      }
      loadView(state.view);
      if (state.view === 'reports') loadReports();
    }
  }, 2500);
}

/* ---------------- 概览 ---------------- */
async function loadDashboard() {
  try {
    const d = await api('/api/overview');
    $('#s-total').textContent = fmtNum(d.stats.total);
    $('#s-new').textContent = fmtNum(d.stats.new_today);
    $('#s-stars').textContent = fmtNum(d.stats.stars);
    const mem = d.memory || { memories: {}, errors: 0 };
    const memCount = Object.values(mem.memories || {}).reduce((a, b) => a + b, 0);
    $('#s-mem').innerHTML = `${memCount}<small id="s-err">/ ${mem.errors || 0}</small>`;

    const rep = d.latest_report;
    if (rep) {
      $('#dash-report-date').textContent = `${rep.date} · ${rep.repo_count} 个项目 · ${rep.model}`;
      $('#dash-report-summary').textContent = rep.summary || '（无摘要）';
      $('#btn-open-report').onclick = () => {
        state.reportId = rep.id;
        showView('reports');
      };
    } else {
      $('#dash-report-summary').textContent = '暂无日报，点击左下角「立即收录」生成第一份。';
    }

    const langs = d.languages || [];
    const max = Math.max(1, ...langs.map(l => l.count));
    $('#dash-langs').innerHTML = langs.length ? langs.map(l => `
      <div class="bar-row">
        <span class="ellipsis">${esc(l.language)}</span>
        <span class="bar"><i style="width:${Math.round(l.count / max * 100)}%"></i></span>
        <span class="num">${l.count}</span>
      </div>`).join('') : '<div class="empty">暂无数据</div>';

    const hot = d.top_growth || [];
    $('#dash-hot').innerHTML = hot.length ? hot.map((r, i) => `
      <div class="list-row">
        <span class="pill">${i + 1}</span>
        <div class="grow">
          <div class="ellipsis"><a href="${esc(r.url)}" target="_blank" rel="noreferrer">${esc(r.full_name)}</a></div>
          <div class="tiny muted ellipsis">${esc(r.description || '暂无描述')}</div>
        </div>
        <span class="pill blue num">+${fmtNum(r.growth)}</span>
      </div>`).join('') : '<div class="empty">还没有热门项目，先跑一次收录</div>';

    const runs = d.runs || [];
    $('#dash-runs').innerHTML = runs.length ? runs.map(r => `
      <div class="list-row">
        <span class="pill ${r.status === 'done' ? 'green' : r.status === 'failed' ? 'danger' : 'warn'}">${r.status}</span>
        <div class="grow">
          <div class="small">${r.kind === 'daily_report' ? '日报采集' : esc(r.kind)} · ${esc(r.trigger_by || '')}</div>
          <div class="tiny muted ellipsis">${esc(r.message || '')}</div>
        </div>
        <span class="tiny muted">${shortTime(r.started_at)}</span>
      </div>`).join('') : '<div class="empty">暂无运行记录</div>';
  } catch (e) {
    toast('概览加载失败：' + e.message, 'bad');
  }
}

/* ---------------- 报告 ---------------- */
async function loadReports() {
  try {
    const d = await api('/api/reports');
    const items = d.items || [];
    if (!items.length) {
      $('#report-list').innerHTML = '<div class="empty">还没有日报</div>';
      $('#report-body').innerHTML = '<div class="empty">点击「立即收录」生成第一份日报</div>';
      return;
    }
    const activeId = state.reportId || items[0].id;
    $('#report-list').innerHTML = items.map(r => `
      <div class="report-item ${r.id === activeId ? 'active' : ''}" data-id="${r.id}">
        <div class="date">${r.date}</div>
        <div class="title">${esc(r.title)}</div>
        <div class="meta">${r.repo_count} 个项目 · ${esc(r.model)}</div>
      </div>`).join('');
    $$('.report-item').forEach(el => el.onclick = () => {
      state.reportId = Number(el.dataset.id);
      $$('.report-item').forEach(x => x.classList.toggle('active', x === el));
      loadReportBody(state.reportId);
    });
    loadReportBody(activeId);
  } catch (e) {
    toast('报告加载失败：' + e.message, 'bad');
  }
}

async function loadReportBody(id) {
  try {
    const d = await api('/api/report?id=' + id);
    if (!d.item) { $('#report-body').innerHTML = '<div class="empty">报告不存在</div>'; return; }
    $('#report-body').innerHTML = mdRender(d.item.markdown);
    $('#report-body').scrollTop = 0;
  } catch (e) {
    toast('报告读取失败：' + e.message, 'bad');
  }
}

/* ---------------- 项目库 ---------------- */
async function loadRepos() {
  const params = new URLSearchParams({
    q: $('#repo-search').value.trim(),
    language: $('#repo-lang').value,
    sort: $('#repo-sort').value,
    limit: '300',
  });
  try {
    const d = await api('/api/repos?' + params.toString());
    const langs = d.languages || [];
    const sel = $('#repo-lang');
    const cur = sel.value;
    sel.innerHTML = '<option value="">全部语言</option>' +
      langs.map(l => `<option value="${esc(l)}" ${l === cur ? 'selected' : ''}>${esc(l)}</option>`).join('');
    const items = d.items || [];
    $('#repo-body').innerHTML = items.length ? items.map(r => `
      <tr>
        <td>
          <div class="repo-name"><a href="${esc(r.url)}" target="_blank" rel="noreferrer">${esc(r.full_name)}</a></div>
          <div class="desc">${esc(r.description || '暂无描述')}</div>
        </td>
        <td>${r.language ? `<span class="pill blue">${esc(r.language)}</span>` : '—'}</td>
        <td class="num">${fmtNum(r.stars)}</td>
        <td class="num" style="color:#8ef0d3">+${fmtNum(r.growth)}</td>
        <td class="tiny muted">${(r.first_seen || '').slice(0, 10)}</td>
      </tr>`).join('') : '<tr><td colspan="5"><div class="empty">没有匹配的项目</div></td></tr>';
  } catch (e) {
    toast('项目库加载失败：' + e.message, 'bad');
  }
}

/* ---------------- 接管电脑 ---------------- */
function appendBubble(role, text) {
  const log = $('#chat-log');
  const div = document.createElement('div');
  div.className = 'msg ' + role;
  const who = role === 'user' ? '你' : 'ldc1.0 Agent';
  div.innerHTML = `<div class="who">${who}</div><div class="bubble">${esc(text)}</div>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  return div;
}

async function sendChat() {
  const input = $('#chat-input');
  const text = input.value.trim();
  if (!text || $('#btn-send').disabled) return;
  const preset = $('#chat-image-preset');
  const request = { message: text };
  if (preset.value) request.image_preset = preset.value;
  const revision = ++state.chatRevision;
  state.session = null;
  clearTimeout(state.pollTimer);
  input.value = '';
  appendBubble('user', text);
  const sendBtn = $('#btn-send');
  sendBtn.disabled = true;
  $('#btn-stop').disabled = true;
  $('#trace-status').textContent = '执行中';
  $('#trace-status').className = 'badge warn';
  $('#trace-body').innerHTML = '';
  try {
    const d = await post('/api/agent/chat', request);
    const sid = d.session_id;
    if (!sid) throw new Error(d.error || '未收到会话编号');
    if (revision !== state.chatRevision) {
      cancelSession(sid);
      return;
    }
    if (preset.value === request.image_preset) preset.value = '';
    state.session = sid;
    $('#btn-stop').disabled = false;
    pollSession(sid);
  } catch (e) {
    if (revision !== state.chatRevision) return;
    toast('会话启动失败：' + e.message, 'bad');
    sendBtn.disabled = false;
    $('#btn-stop').disabled = true;
    $('#trace-status').textContent = '空闲';
    $('#trace-status').className = 'badge ghost';
  }
}

function cancelSession(sid) {
  post('/api/agent/stop', { session_id: sid }).catch(() => {});
}

function newChat() {
  const sid = state.session;
  state.chatRevision++;
  state.session = null;
  clearTimeout(state.pollTimer);
  if (sid) cancelSession(sid);
  $('#chat-log').innerHTML = '';
  $('#trace-body').innerHTML = '';
  $('#trace-status').textContent = '空闲';
  $('#trace-status').className = 'badge ghost';
  $('#chat-image-preset').value = '';
  $('#btn-stop').disabled = true;
  $('#btn-send').disabled = false;
  appendBubble('agent', '已开启新对话，历史上下文已清空。');
}

async function pollSession(sid) {
  if (state.session !== sid) return;
  try {
    const d = await api('/api/agent/session?id=' + encodeURIComponent(sid));
    if (state.session !== sid) return;
    renderTrace(d.steps || [], d.session);
    if (d.running) {
      state.pollTimer = setTimeout(() => pollSession(sid), 1200);
    } else {
      $('#btn-send').disabled = false;
      $('#btn-stop').disabled = true;
      const st = (d.session && d.session.status) || 'done';
      $('#trace-status').textContent = st === 'done' ? '已完成' : st === 'stopped' ? '已停止' : '失败';
      $('#trace-status').className = 'badge ' + (st === 'done' ? 'good' : st === 'stopped' ? 'ghost' : 'warn');
      if (d.session && d.session.answer && state.answeredSession !== sid) {
        state.answeredSession = sid;
        appendBubble('agent', d.session.answer);
      }
      refreshHealth();
    }
  } catch (e) {
    if (state.session === sid) state.pollTimer = setTimeout(() => pollSession(sid), 2000);
  }
}

function renderTrace(steps, session) {
  const body = $('#trace-body');
  const rows = steps.filter(s => s.role === 'tool' || s.role === 'assistant' || s.role === 'final');
  if (!rows.length) {
    body.innerHTML = '<div class="empty">模型正在思考…</div>';
    return;
  }
  const html = rows.map(s => {
    if (s.role === 'assistant') {
      return `<div class="step"><div class="head"><span class="ts">思考</span></div>
              <div class="out">${esc((s.result || '').slice(0, 400))}</div></div>`;
    }
    if (s.role === 'final') {
      return `<div class="step final ${s.ok ? '' : 'bad'}"><div class="head"><span class="tool-name">结论</span>
              <span class="ts">${esc((s.ts || '').slice(11))}</span></div>
              <div class="out">${esc((s.result || '').slice(0, 600))}</div></div>`;
    }
    const args = s.args && Object.keys(s.args).length ? JSON.stringify(s.args) : '';
    const thumb = s.image_url
      ? `<img class="thumb" src="${esc(s.image_url)}" data-full="${esc(s.image_url)}" alt="截图">` : '';
    return `<div class="step tool ${s.ok ? '' : 'bad'}">
      <div class="head"><span class="tool-name">${esc(s.tool || 'tool')}</span>
      <span class="ts">${esc((s.ts || '').slice(11))}</span>${s.ok ? '' : '<span class="pill danger">失败</span>'}</div>
      ${args ? `<div class="out">${esc(args)}</div>` : ''}
      <div class="out">${esc((s.result || '').slice(0, 800))}</div>
      ${thumb}
    </div>`;
  }).join('');
  body.innerHTML = html;
  $$('.thumb', body).forEach(img => img.onclick = () => {
    $('#lightbox img').src = img.dataset.full;
    $('#lightbox').classList.add('show');
  });
  body.scrollTop = body.scrollHeight;
}

async function stopSession() {
  const sid = state.session;
  if (!sid) return;
  try {
    await post('/api/agent/stop', { session_id: sid });
    if (state.session === sid) toast('已发送停止指令');
  } catch (e) {
    if (state.session === sid) toast('停止失败：' + e.message, 'bad');
  }
}

/* ---------------- 识图与改图 ---------------- */
const imageWorkspace = {
  mode: 'analyze', source: null, busy: false, hasMask: false, stroke: null,
};
const IMAGE_DATA_LIMIT = 10 * 1024 * 1024;
const IMAGE_INPUT_LIMIT = 24 * 1024 * 1024;
const IMAGE_MAX_EDGE = 1536;

function setImageStatus(message, kind = '') {
  const status = $('#image-status');
  status.textContent = message;
  status.className = 'image-status' + (kind ? ' ' + kind : '');
  status.hidden = !message;
}

function updateImageControls() {
  const { mode, source, busy, hasMask } = imageWorkspace;
  const showBrush = Boolean(source && mode === 'edit');
  $('#image-analyze-tools').hidden = mode !== 'analyze';
  $('#image-edit-tools').hidden = mode !== 'edit';
  $('#image-mask-tools').hidden = !showBrush;
  $('#image-mask').hidden = !showBrush;
  $('#image-mask').classList.toggle('locked', busy);
  $('#image-mask-clear').disabled = busy || !hasMask;
  $('#image-mask-note').textContent = hasMask ? '仅编辑涂抹区域。' : '未涂抹时编辑整张图。涂抹可指定局部区域。';
  $('#image-brush-size').disabled = busy;
  $('#image-choose').disabled = busy;
  $('#image-instruction').disabled = busy;
  $('#image-analysis').readOnly = busy;
  $('#image-edit-prompt').disabled = busy;
  $('#image-edit-preset').disabled = busy;
  $('#image-analyze').disabled = !source || busy;
  $('#image-edit').disabled = !source || busy || !$('#image-edit-prompt').value.trim();
  $('#image-use-analysis').disabled = !source || busy || !$('#image-analysis').value.trim();
  $$('[data-image-mode]').forEach(button => {
    button.disabled = busy;
    button.setAttribute('aria-pressed', String(button.dataset.imageMode === mode));
  });
}

function setImageMode(mode) {
  if (imageWorkspace.busy || imageWorkspace.mode === mode) return;
  imageWorkspace.mode = mode;
  setImageStatus('');
  updateImageControls();
}

async function prepareImage(file) {
  const formatSupported = file.type
    ? /^image\/(png|jpeg|webp)$/i.test(file.type)
    : /\.(png|jpe?g|webp)$/i.test(file.name);
  if (!formatSupported) throw new Error('请选择 PNG、JPEG 或 WebP 图片。');
  if (file.size > IMAGE_INPUT_LIMIT) throw new Error('原图不能超过 24 MB。');

  const url = URL.createObjectURL(file);
  try {
    const picture = new Image();
    picture.src = url;
    try {
      await picture.decode();
    } catch {
      throw new Error('无法读取这张图片。');
    }

    const width = picture.naturalWidth;
    const height = picture.naturalHeight;
    const canvas = document.createElement('canvas');
    let scale = Math.min(1, IMAGE_MAX_EDGE / Math.max(width, height));
    while (true) {
      canvas.width = Math.max(1, Math.round(width * scale));
      canvas.height = Math.max(1, Math.round(height * scale));
      canvas.getContext('2d').drawImage(picture, 0, 0, canvas.width, canvas.height);
      const data = canvas.toDataURL('image/png');
      if (data === 'data:,') throw new Error('无法处理这张图片。');
      if (data.length <= IMAGE_DATA_LIMIT) {
        return { data, width: canvas.width, height: canvas.height, name: file.name };
      }
      scale *= 0.8;
    }
  } finally {
    URL.revokeObjectURL(url);
  }
}

function clearImageResult() {
  $('#image-result').hidden = true;
  $('#image-result-preview').removeAttribute('src');
  $('#image-download').removeAttribute('href');
}

async function chooseImage(file) {
  if (!file || imageWorkspace.busy) return;
  imageWorkspace.busy = true;
  setImageStatus('正在读取图片…');
  updateImageControls();
  try {
    const source = await prepareImage(file);
    const stage = $('#image-source-stage');
    const canvas = $('#image-mask');
    stage.style.setProperty('--image-width', source.width + 'px');
    stage.style.setProperty('--image-ratio', source.width / source.height);
    $('#image-original').src = source.data;
    canvas.width = source.width;
    canvas.height = source.height;
    stage.hidden = false;
    $('#image-source-empty').hidden = true;
    $('#image-source-meta').textContent = `${source.name} · ${source.width} × ${source.height}`;
    $('#image-analysis').value = '';
    clearImageResult();
    imageWorkspace.source = source;
    imageWorkspace.hasMask = false;
    imageWorkspace.stroke = null;
    setImageStatus('');
  } catch (error) {
    setImageStatus(error.message, 'bad');
  } finally {
    imageWorkspace.busy = false;
    updateImageControls();
  }
}

function drawImageStroke(event) {
  const canvas = event.currentTarget;
  const bounds = canvas.getBoundingClientRect();
  if (!bounds.width || !bounds.height) return;
  const scale = canvas.width / bounds.width;
  const x = (event.clientX - bounds.left) * scale;
  const y = (event.clientY - bounds.top) * canvas.height / bounds.height;
  const brush = Number($('#image-brush-size').value) * scale;
  const previous = imageWorkspace.stroke;
  const context = canvas.getContext('2d');
  context.fillStyle = context.strokeStyle = '#22d3a7';
  context.lineWidth = brush;
  context.lineCap = 'round';
  context.beginPath();
  if (previous) {
    context.moveTo(previous.x, previous.y);
    context.lineTo(x, y);
    context.stroke();
  } else {
    context.arc(x, y, brush / 2, 0, Math.PI * 2);
    context.fill();
  }
  imageWorkspace.stroke = { pointerId: event.pointerId, x, y };
  if (!imageWorkspace.hasMask) {
    imageWorkspace.hasMask = true;
    updateImageControls();
  }
}

function clearImageMask() {
  const canvas = $('#image-mask');
  canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height);
  imageWorkspace.hasMask = false;
  imageWorkspace.stroke = null;
  updateImageControls();
}

function exportImageMask() {
  const overlay = $('#image-mask');
  const mask = document.createElement('canvas');
  mask.width = overlay.width;
  mask.height = overlay.height;
  const pixels = overlay.getContext('2d').getImageData(0, 0, mask.width, mask.height);
  // Only the painted region becomes opaque white in the submitted mask.
  for (let i = 0; i < pixels.data.length; i += 4) {
    const value = pixels.data[i + 3] >= 128 ? 255 : 0;
    pixels.data[i] = value;
    pixels.data[i + 1] = value;
    pixels.data[i + 2] = value;
    pixels.data[i + 3] = 255;
  }
  mask.getContext('2d').putImageData(pixels, 0, 0);
  return mask.toDataURL('image/png');
}

async function showImageResult(data, source) {
  const format = /^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$/i.exec(data.image || '');
  if (!format) throw new Error('本地服务未返回有效的图片。');
  const picture = new Image();
  picture.src = data.image;
  try {
    await picture.decode();
  } catch {
    throw new Error('无法预览本地服务返回的图片。');
  }
  const extension = format[1].toLowerCase().replace('jpeg', 'jpg');
  const baseName = source.name.replace(/\.[^.]+$/, '').replace(/[<>:"/\\|?*]/g, '_') || 'star-radar';
  const download = $('#image-download');
  download.href = data.image;
  download.download = `${baseName}-edit.${extension}`;
  $('#image-result-preview').src = data.image;
  const meta = $('#image-result-meta');
  meta.textContent = `${picture.naturalWidth} × ${picture.naturalHeight}${data.model ? ' · ' + data.model : ''}`;
  meta.hidden = false;
  $('#image-result').hidden = false;
}

async function runImageOperation(mode) {
  const { source, busy, hasMask } = imageWorkspace;
  if (!source || busy) return;
  const analyze = mode === 'analyze';
  const request = { image: source.data };
  if (analyze) {
    const instruction = $('#image-instruction').value.trim();
    if (instruction) request.instruction = instruction;
  } else {
    const prompt = $('#image-edit-prompt').value.trim();
    if (!prompt) return;
    request.prompt = prompt;
    request.preset = $('#image-edit-preset').value;
  }

  imageWorkspace.busy = true;
  setImageStatus(analyze ? '正在识图…' : '正在改图，可能需要几分钟…');
  updateImageControls();
  try {
    if (!analyze && hasMask) request.mask = exportImageMask();
    const data = await post('/api/image/' + mode, request);
    if (!data.ok) throw new Error(data.error || '本地服务未能完成请求。');
    if (analyze) {
      if (typeof data.analysis !== 'string' || !data.analysis.trim()) throw new Error('本地服务没有返回识图结果。');
      $('#image-analysis').value = data.analysis;
    } else {
      await showImageResult(data, source);
    }
    setImageStatus(analyze ? '识图完成。' : '改图完成。', 'good');
  } catch (error) {
    setImageStatus((analyze ? '识图失败：' : '改图失败：') + error.message, 'bad');
  } finally {
    imageWorkspace.busy = false;
    updateImageControls();
  }
}

function bindImageWorkspace() {
  const filePicker = $('#image-file');
  const canvas = $('#image-mask');
  $('#image-choose').onclick = () => filePicker.click();
  filePicker.onchange = () => {
    const file = filePicker.files[0];
    filePicker.value = '';
    chooseImage(file);
  };
  $$('[data-image-mode]').forEach(button => {
    button.onclick = () => setImageMode(button.dataset.imageMode);
  });
  $('#image-brush-size').oninput = event => { $('#image-brush-value').value = event.target.value + ' px'; };
  $('#image-mask-clear').onclick = clearImageMask;
  $('#image-analysis').oninput = updateImageControls;
  $('#image-edit-prompt').oninput = updateImageControls;
  $('#image-analyze').onclick = () => runImageOperation('analyze');
  $('#image-edit').onclick = () => runImageOperation('edit');
  $('#image-use-analysis').onclick = () => {
    const prompt = $('#image-edit-prompt');
    prompt.value = $('#image-analysis').value.trim().slice(0, prompt.maxLength);
    setImageMode('edit');
    prompt.focus();
  };
  canvas.onpointerdown = event => {
    if (event.button !== 0 || imageWorkspace.busy || imageWorkspace.stroke) return;
    canvas.setPointerCapture(event.pointerId);
    drawImageStroke(event);
  };
  canvas.onpointermove = event => {
    if (!imageWorkspace.busy && imageWorkspace.stroke?.pointerId === event.pointerId) drawImageStroke(event);
  };
  const endStroke = event => {
    if (imageWorkspace.stroke?.pointerId === event.pointerId) imageWorkspace.stroke = null;
  };
  canvas.onpointerup = endStroke;
  canvas.onpointercancel = endStroke;
  canvas.onlostpointercapture = endStroke;
}

/* ---------------- 记忆与错误 ---------------- */
async function loadMemory() {
  try {
    const [m, e] = await Promise.all([api('/api/memories'), api('/api/errors')]);
    const errs = e.items || [];
    $('#error-list').innerHTML = errs.length ? errs.map(x => `
      <div class="list-row" style="align-items:flex-start">
        <span class="pill danger">${esc(x.phase)}</span>
        <div class="grow">
          <div class="small">${esc(x.message)}</div>
          ${x.detail ? `<details class="tiny muted" style="margin-top:4px"><summary>展开现场</summary>
            <div class="mono" style="white-space:pre-wrap;margin-top:4px">${esc(x.detail)}</div></details>` : ''}
        </div>
        <span class="tiny muted">${shortTime(x.ts)}</span>
      </div>`).join('') : '<div class="empty">还没有错误记录，保持下去</div>';

    const mems = m.items || [];
    $('#mem-list').innerHTML = mems.length ? mems.map(x => `
      <div class="list-row" style="align-items:flex-start">
        <span class="pill ${x.kind === 'rule' ? 'blue' : 'green'}">${x.kind === 'rule' ? '规则' : '经验'}</span>
        <div class="grow">
          <div class="small">${esc(x.content)}</div>
          <div class="tiny muted">${esc(x.source)} · ${shortTime(x.ts)} · 命中 ${x.uses} 次</div>
        </div>
        <button class="btn small danger" data-del="${x.id}">删</button>
      </div>`).join('') : '<div class="empty">记忆库为空</div>';
    $$('#mem-list [data-del]').forEach(b => b.onclick = async () => {
      await post('/api/memories/delete', { id: Number(b.dataset.del) });
      toast('已删除');
      loadMemory();
    });
  } catch (e) {
    toast('记忆加载失败：' + e.message, 'bad');
  }
}

async function addMemory() {
  const text = $('#mem-input').value.trim();
  if (!text) return toast('先写点内容', 'bad');
  try {
    await post('/api/memories', { content: text, kind: 'rule' });
    $('#mem-input').value = '';
    toast('已写入记忆库', 'ok');
    loadMemory();
  } catch (e) {
    toast('写入失败：' + e.message, 'bad');
  }
}

/* ---------------- 设置 ---------------- */
function renderMcp(servers) {
  const box = $('#mcp-list');
  const badge = $('#mcp-badge');
  if (!box) return;
  if (!servers || !servers.length) {
    box.innerHTML = '<div class="empty">尚未配置 MCP 服务器</div>';
    if (badge) badge.textContent = '未配置';
    return;
  }
  box.innerHTML = servers.map(s => `
    <div style="padding:8px 0;border-top:1px solid rgba(255,255,255,.07)">
      <div class="field-row" style="justify-content:space-between;align-items:center">
        <div><b>${esc(s.name)}</b>
          <span class="tiny muted">${esc(s.command)} ${esc((s.args || []).join(' '))}</span></div>
        <span class="badge ${s.connected ? '' : 'ghost'}">${
          s.connected ? '已连接 · ' + (s.tools || []).length + ' 个工具'
                      : (s.enabled ? '未连接' : '已禁用')}</span>
      </div>
      ${s.error ? `<div class="tiny" style="color:#f87171">${esc(s.error)}</div>` : ''}
      ${(s.tools || []).length ? `<div class="tiny muted">${s.tools.map(t => esc(t.name)).join(' · ')}</div>` : ''}
    </div>`).join('');
  const connected = servers.filter(s => s.connected).length;
  const tools = servers.reduce((a, s) => a + ((s.tools || []).length), 0);
  if (badge) badge.textContent = `${connected}/${servers.length} 在线 · ${tools} 工具`;
}

async function refreshMcp() {
  try {
    const d = await api('/api/mcp');
    renderMcp(d.servers);
    if ($('#set-mcp') && !$('#set-mcp').dataset.touched) {
      $('#set-mcp').value = JSON.stringify(d.config || [], null, 2);
      $('#set-mcp-enabled').checked = !!d.enabled;
    }
  } catch (e) { /* 忽略轮询错误 */ }
}

async function saveMcp() {
  let servers;
  try {
    servers = JSON.parse($('#set-mcp').value || '[]');
  } catch (e) {
    return toast('JSON 格式错误：' + e.message, 'bad');
  }
  try {
    const d = await post('/api/mcp/save', { servers, enabled: $('#set-mcp-enabled').checked });
    toast(d.message || '已保存', 'ok');
    $('#set-mcp').dataset.touched = '';
    setTimeout(refreshMcp, 3000);
  } catch (e) {
    toast('保存失败：' + e.message, 'bad');
  }
}

async function testMcp() {
  let servers = [];
  try {
    servers = JSON.parse($('#set-mcp').value || '[]');
  } catch (e) {
    return toast('JSON 格式错误：' + e.message, 'bad');
  }
  if (!servers.length) return toast('配置里没有服务器', 'bad');
  const name = servers[0].name;
  toast('正在测试 ' + name + '（使用已保存的配置）…');
  try {
    const d = await post('/api/mcp/test', { name });
    toast(d.ok ? `连接成功，发现 ${(d.tools || []).length} 个工具` : ('失败：' + (d.error || '未知错误')),
          d.ok ? 'ok' : 'bad');
    refreshMcp();
  } catch (e) {
    toast('测试失败：' + e.message, 'bad');
  }
}

async function loadSettings() {
  try {
    const [d, h, mc] = await Promise.all([api('/api/settings'), api('/api/health'), api('/api/mcp')]);
    const s = d.settings || {};
    state.settings = s;
    $('#set-token').value = '';
    $('#set-token').placeholder = s.github_token_set ? `已配置（${s.github_token}）输入新值可替换` : '粘贴 Personal Access Token';
    $('#set-max').value = s.max_repos;
    $('#set-min').value = s.min_stars;
    $('#set-proxy').value = s.http_proxy || '';
    $('#set-model').value = s.model;
    $('#set-host').value = s.ollama_host || '';
    $('#set-time').value = s.daily_time || '09:00';
    $('#set-steps').value = (s.agent_max_steps ?? '0');
    $('#set-auto').checked = String(s.auto_daily) === '1';
    $('#set-vision').checked = String(s.vision) === '1';
    $('#set-autostart').checked = String(s.auto_start) === '1';
    $('#set-mcp').value = JSON.stringify((mc && mc.config) || [], null, 2);
    $('#set-mcp-enabled').checked = !!(mc && mc.enabled);
    renderMcp((mc && mc.servers) || []);
    const llm = h.llm || {};
    const models = llm.models || [];
    $('#model-list').innerHTML = models.map(m => `<option value="${esc(m)}"></option>`).join('');
    if (llm.fallback) {
      $('#model-tip').textContent = `当前使用备用模型 ${llm.model}，服务地址 ${llm.host}`;
    } else if (llm.ok) {
      $('#model-tip').textContent = `已检测到 ${models.length} 个本地模型，服务地址 ${llm.host}`;
    } else {
      $('#model-tip').textContent = llm.checking ? '正在检测模型服务…' : '未检测到模型服务，请检查服务地址和运行状态';
    }

    $('#set-status').innerHTML = `
      <div class="k">本地服务</div><div class="v">${esc(location.origin)}</div>
      <div class="k">模型服务</div><div class="v">${llm.ok ? esc(llm.host) : (llm.checking ? '正在检测' : '未连接')}</div>
      <div class="k">模型</div><div class="v">${esc(llm.model || '—')} ${llm.model_installed ? '✓' : '（未安装）'}</div>
      <div class="k">数据目录</div><div class="v">data/agent.db · data/reports · data/shots</div>
      <div class="k">收录规模</div><div class="v">单次 ${esc(s.max_repos)} 个 · 星标 ≥ ${esc(s.min_stars)}</div>
      <div class="k">定时任务</div><div class="v">${String(s.auto_daily) === '1' ? '每日 ' + esc(s.daily_time) + ' 自动执行' : '已关闭'}</div>
      <div class="k">记忆</div><div class="v">${h.memory && h.memory.errors ? h.memory.errors : 0} 条错误 · ${
        Object.values((h.memory && h.memory.memories) || {}).reduce((a, b) => a + b, 0)} 条经验</div>
      <div class="k">MCP</div><div class="v">${h.mcp ? `${h.mcp.connected}/${h.mcp.servers} 个服务器在线 · ${h.mcp.tools} 个外部工具` : '未启用'}</div>
      <div class="k">最近运行</div><div class="v">${h.last_run ? esc(h.last_run.started_at + ' · ' + h.last_run.status) : '暂无'}</div>`;
  } catch (e) {
    toast('设置加载失败：' + e.message, 'bad');
  }
}

async function saveSettings() {
  const tokenVal = $('#set-token').value.trim();
  const settings = {
    max_repos: $('#set-max').value,
    min_stars: $('#set-min').value,
    http_proxy: $('#set-proxy').value.trim(),
    model: $('#set-model').value.trim(),
    ollama_host: $('#set-host').value.trim(),
    daily_time: $('#set-time').value,
    agent_max_steps: $('#set-steps').value,
    auto_daily: $('#set-auto').checked ? '1' : '0',
    vision: $('#set-vision').checked ? '1' : '0',
    auto_start: $('#set-autostart').checked ? '1' : '0',
  };
  if (tokenVal) settings.github_token = tokenVal;
  try {
    await post('/api/settings', { settings, restart_schedule: true });
    if (window.desktop && window.desktop.setAutoStart) {
      window.desktop.setAutoStart($('#set-autostart').checked);
    }
    toast('设置已保存', 'ok');
    $('#set-token').value = '';
    refreshHealth();
    loadSettings();
  } catch (e) {
    toast('保存失败：' + e.message, 'bad');
  }
}

async function testToken() {
  const token = $('#set-token').value.trim();
  const tip = $('#token-tip');
  tip.textContent = '测试中…';
  try {
    const d = await post('/api/github/test', { token });
    const r = d.data || {};
    tip.textContent = r.authenticated
      ? `Token 有效：搜索额度 ${r.search_remaining}/${r.search_limit}，核心额度 ${r.core_remaining}/${r.core_limit}`
      : `匿名可用：核心额度 ${r.core_remaining}/${r.core_limit}（建议配置 Token）`;
    toast('GitHub 连接正常', 'ok');
  } catch (e) {
    tip.textContent = '测试失败：' + e.message;
    toast('Token 测试失败', 'bad');
  }
}

async function runReport() {
  try {
    const d = await post('/api/reports/run');
    if (!d.ok) return toast(d.message || '任务已有运行中', 'bad');
    toast('已开始采集与生成…', 'ok');
    startRunPolling();
  } catch (e) {
    toast('启动失败：' + e.message, 'bad');
  }
}

/* ---------------- 事件绑定 ---------------- */
function bind() {
  $$('.nav-item').forEach(b => b.onclick = () => showView(b.dataset.view));
  bindImageWorkspace();
  $('#btn-run').onclick = runReport;
  $('#btn-run2').onclick = runReport;
  $('#btn-save-settings').onclick = saveSettings;
  $('#btn-test-token').onclick = testToken;
  $('#btn-mcp-save').onclick = saveMcp;
  $('#btn-mcp-reload').onclick = async () => {
    try {
      const d = await post('/api/mcp/reload');
      toast(d.message || '正在重连', 'ok');
      setTimeout(refreshMcp, 4000);
    } catch (e) { toast('重连失败：' + e.message, 'bad'); }
  };
  $('#btn-mcp-test').onclick = testMcp;
  $('#set-mcp').addEventListener('input', e => { e.target.dataset.touched = '1'; });
  $('#repo-refresh').onclick = loadRepos;
  $('#repo-search').oninput = () => { clearTimeout(window._rs); window._rs = setTimeout(loadRepos, 300); };
  $('#repo-lang').onchange = loadRepos;
  $('#repo-sort').onchange = loadRepos;
  $('#btn-send').onclick = sendChat;
  $('#btn-stop').onclick = stopSession;
  $('#btn-newchat').onclick = newChat;
  $('#chat-input').addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendChat(); }
  });
  $('#btn-add-mem').onclick = addMemory;
  $('#btn-clear-errors').onclick = async () => {
    if (!confirm('确定清空全部错误记录？记忆库不受影响。')) return;
    await post('/api/errors/clear');
    toast('已清空');
    loadMemory();
  };
  $('#lightbox').onclick = () => $('#lightbox').classList.remove('show');
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') $('#lightbox').classList.remove('show');
  });
}

/* ---------------- 启动 ---------------- */
bind();
refreshHealth();
loadDashboard();
setInterval(() => {
  if (!state.runTimer) refreshHealth();
}, 8000);
