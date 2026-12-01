/* Electron 主进程：拉起 Python 后端 → 打开窗口 → 托盘常驻 */
const { app, BrowserWindow, Tray, Menu, nativeImage, dialog, ipcMain, shell, screen } = require('electron');
const { spawn } = require('child_process');
const path = require('path');
const http = require('http');
const fs = require('fs');

const ROOT = app.isPackaged ? process.resourcesPath : path.join(__dirname, '..');
// 打包版：数据放在 exe 同目录的 StarRadarData；源码运行：项目根目录
const DATA_HOME = !app.isPackaged
  ? ROOT
  : (process.env.PORTABLE_EXECUTABLE_DIR
      ? path.join(process.env.PORTABLE_EXECUTABLE_DIR, 'StarRadarData')
      : app.getPath('userData'));
const PORT = 8765;
const STARTUP_TIMEOUT_MS = 20_000;

let mainWindow = null;
let tray = null;
let backend = null;
let quitting = false;
let baseUrl = '';

function ensureDataHome() {
  try { fs.mkdirSync(DATA_HOME, { recursive: true }); } catch (e) { /* ignore */ }
  // 首次运行把随包附带的示例数据（项目库、日报、记忆）复制出来
  const bundled = path.join(ROOT, 'default-data');
  const db = path.join(DATA_HOME, 'data', 'agent.db');
  if (app.isPackaged && fs.existsSync(bundled) && !fs.existsSync(db)) {
    try { fs.cpSync(bundled, DATA_HOME, { recursive: true }); } catch (e) { /* ignore */ }
  }
}

function createWindow() {
  let area = { width: 1440, height: 920 };
  try {
    const { workAreaSize } = screen.getPrimaryDisplay();
    area = {
      width: Math.max(1080, Math.min(1440, workAreaSize.width - 24)),
      height: Math.max(680, Math.min(920, workAreaSize.height - 24)),
    };
  } catch (e) { /* ignore */ }
  mainWindow = new BrowserWindow({
    width: area.width,
    height: area.height,
    minWidth: 1080,
    minHeight: 680,
    show: false,
    backgroundColor: '#080c12',
    title: 'ldc1.0 · GitHub 高星项目 Agent',
    icon: path.join(__dirname, 'icon.png'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      spellcheck: false,
    },
  });
  mainWindow.setMenuBarVisibility(false);
  mainWindow.on('close', (e) => {
    if (!quitting) {
      e.preventDefault();
      mainWindow.hide();
    }
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });
}

function probe(url) {
  return new Promise((resolve) => {
    const req = http.get(url + '/api/ready', { signal: AbortSignal.timeout(1500) }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('error', () => resolve(false));
      res.on('data', (chunk) => {
        body += chunk;
        if (body.length > 1024) req.destroy(new Error('Invalid readiness response'));
      });
      res.on('end', () => {
        try {
          const ready = JSON.parse(body);
          resolve(res.statusCode === 200 && ready.service === 'star-radar' && ready.ok === true);
        } catch {
          resolve(false);
        }
      });
    });
    req.on('error', () => resolve(false));
  });
}

function postJson(urlPath, body, cb) {
  if (!baseUrl) return;
  const data = Buffer.from(JSON.stringify(body || {}), 'utf8');
  const req = http.request(baseUrl + urlPath, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Content-Length': data.length },
  }, (res) => { res.resume(); cb && cb(res.statusCode); });
  req.on('error', () => cb && cb(0));
  req.write(data);
  req.end();
}

async function showStatus(message, failed = false) {
  const title = failed ? 'ldc1.0 无法连接本地服务' : 'ldc1.0';
  const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>${title}</title>
  <body style="background:#0b1119;color:#e7eef8;font-family:'Microsoft YaHei',sans-serif;display:grid;place-items:center;min-height:100vh;margin:0">
    <main style="max-width:560px;padding:24px;line-height:1.8">
      <h1 style="font-size:24px;margin:0 0 12px">${title}</h1>
      <p role="status" style="color:#a9bed4;margin:0">${message}</p>
    </main>
  </body></html>`;
  try {
    await mainWindow.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html));
  } catch (error) {
    if (!quitting) dialog.showErrorBox(title, message);
  }
}

function startBackend() {
  ensureDataHome();
  const python = app.isPackaged
    ? path.join(ROOT, 'python', 'python.exe')
    : (process.env.TRAE_AGENT_PYTHON || 'python');
  const script = path.join(ROOT, 'backend', 'app.py');
  const child = spawn(python, [script, '--port', String(PORT)], {
    cwd: DATA_HOME,
    windowsHide: true,
    env: {
      ...process.env,
      STAR_RADAR_HOME: DATA_HOME,
      PYTHONIOENCODING: 'utf-8',
      PYTHONUTF8: '1',
    },
  });
  backend = child;
  let port = 0;
  let pending = '';
  let failed = false;
  function fail(message) {
    if (quitting || failed) return;
    failed = true;
    baseUrl = '';
    clearTimeout(timeout);
    void showStatus(message, true);
  }
  const timeout = setTimeout(() => {
    fail('等待本地服务启动超时。请从系统托盘退出后重新打开应用。');
    child.kill();
  }, STARTUP_TIMEOUT_MS);

  async function waitBackend(url) {
    const ready = await probe(url);
    if (quitting || failed || backend !== child) return;
    if (!ready) {
      setTimeout(() => {
        if (!quitting && !failed && backend === child) void waitBackend(url);
      }, 300);
      return;
    }
    clearTimeout(timeout);
    baseUrl = url;
    try {
      await mainWindow.loadURL(url);
      if (!failed && !quitting) syncAutoStart();
    } catch (error) {
      console.error('Unable to load the ldc1.0 window', error);
      fail('本地服务已启动，但主界面加载失败。请从系统托盘退出后重新打开应用。');
    }
  }

  child.stdout.on('data', (chunk) => {
    const text = chunk.toString();
    process.stdout.write(text);
    if (port || failed || quitting) return;
    pending += text;
    const lines = pending.split(/\r?\n/);
    pending = lines.pop().slice(-1024);
    for (const line of lines) {
      const match = /^TRAE_AGENT_PORT=(\d{1,5})$/.exec(line);
      if (!match || Number(match[1]) < 1 || Number(match[1]) > 65535) continue;
      port = Number(match[1]);
      void waitBackend('http://127.0.0.1:' + port);
      break;
    }
  });
  child.stderr.on('data', (chunk) => process.stderr.write(chunk.toString()));
  child.on('error', (error) => {
    console.error('Unable to start the ldc1.0 service', error);
    fail('无法启动 Python。请检查应用的 Python 运行环境。');
  });
  child.on('exit', (code, signal) => {
    backend = null;
    clearTimeout(timeout);
    if (!quitting) console.error('ldc1.0 service exited', code, signal);
    fail('本地服务已退出。请从系统托盘退出后重新打开应用。');
  });
}

function syncAutoStart() {
  if (!baseUrl || process.env.STAR_RADAR_SMOKE === '1') return;
  http.get(baseUrl + '/api/settings', (res) => {
    let raw = '';
    res.on('data', (d) => (raw += d));
    res.on('end', () => {
      try {
        const s = JSON.parse(raw).settings || {};
        const openAtLogin = String(s.auto_start) === '1';
        if (app.getLoginItemSettings().openAtLogin !== openAtLogin) {
          app.setLoginItemSettings({ openAtLogin });
        }
      } catch (e) { /* ignore */ }
    });
  }).on('error', () => {});
}

function createTray() {
  const iconPath = path.join(__dirname, 'icon.png');
  let image = nativeImage.createFromPath(iconPath);
  if (image.isEmpty()) image = nativeImage.createEmpty();
  tray = new Tray(image);
  tray.setToolTip('ldc1.0 · GitHub 高星项目 Agent');
  const menu = Menu.buildFromTemplate([
    { label: '打开主界面', click: () => { if (mainWindow) { mainWindow.show(); mainWindow.focus(); } } },
    {
      label: '立即收录一次',
      click: () => postJson('/api/reports/run', {}, () => {
        if (mainWindow) { mainWindow.show(); mainWindow.focus(); }
      }),
    },
    { type: 'separator' },
    {
      label: '打开数据目录',
      click: () => shell.openPath(DATA_HOME),
    },
    {
      label: '退出',
      click: () => { quitting = true; app.quit(); },
    },
  ]);
  tray.setContextMenu(menu);
  tray.on('click', () => {
    if (!mainWindow) return;
    if (mainWindow.isVisible()) mainWindow.hide();
    else { mainWindow.show(); mainWindow.focus(); }
  });
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) { mainWindow.show(); mainWindow.focus(); }
  });

  app.whenReady().then(async () => {
    Menu.setApplicationMenu(null);
    createWindow();
    createTray();
    await showStatus('正在启动本地服务…');
    if (quitting) return;
    mainWindow.show();
    startBackend();
  });

  app.on('window-all-closed', () => { /* 托盘常驻，不退出 */ });
  app.on('before-quit', () => {
    quitting = true;
    if (backend) {
      try { backend.kill(); } catch (e) { /* ignore */ }
    }
  });
}

ipcMain.handle('set-auto-start', (_e, enabled) => {
  app.setLoginItemSettings({ openAtLogin: !!enabled });
  return app.getLoginItemSettings().openAtLogin;
});

ipcMain.handle('open-data-dir', () => shell.openPath(DATA_HOME));
