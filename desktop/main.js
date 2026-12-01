// Call System - Windows desktop app.
// Starts the call tracker server in the background, shows the dashboard in its own window,
// lives in the system tray (so the phone can keep syncing) and pops up missed-call alerts.
const { app, BrowserWindow, Tray, Menu, Notification, dialog, nativeImage, shell, session } = require('electron');
const { spawn, execFileSync } = require('child_process');
const path = require('path');
const fs = require('fs');
const http = require('http');

const DATA_DIR = path.join(app.getPath('userData'), 'data');
const SERVER_DIR = app.isPackaged ? path.join(process.resourcesPath, 'server') : path.join(__dirname, '..', 'server');
const ICON = path.join(__dirname, 'icon.png');

let win = null, tray = null, serverProc = null, quitting = false, cfg = null, lastMissedId = null;

if (!app.requestSingleInstanceLock()) { app.quit(); }
app.on('second-instance', () => showWindow());

function findPython() {
  for (const cmd of ['python', 'py', 'python3']) {
    try { execFileSync(cmd, ['--version'], { windowsHide: true, stdio: 'ignore' }); return cmd; } catch { /* next */ }
  }
  return null;
}

function readConfig() {
  return JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'config.json'), 'utf8'));
}

function authHeader() {
  const users = cfg.dashboard_users || {};
  const [user] = Object.keys(users);
  return user ? 'Basic ' + Buffer.from(`${user}:${users[user]}`).toString('base64') : null;
}

function startServer(python) {
  fs.mkdirSync(DATA_DIR, { recursive: true });
  const log = fs.createWriteStream(path.join(DATA_DIR, 'server.log'), { flags: 'a' });
  serverProc = spawn(python, [path.join(SERVER_DIR, 'server.py')], {
    cwd: SERVER_DIR, windowsHide: true,
    env: { ...process.env, CALLTRACKER_DATA: DATA_DIR, PYTHONUNBUFFERED: '1' },
  });
  serverProc.stdout.pipe(log);
  serverProc.stderr.pipe(log);
  serverProc.on('exit', code => {
    serverProc = null;
    if (!quitting) {
      dialog.showErrorBox('Call System', `The call server stopped (code ${code}).\nDetails: ${path.join(DATA_DIR, 'server.log')}`);
    }
  });
}

function get(urlPath) {
  return new Promise((resolve, reject) => {
    const req = http.get({ host: '127.0.0.1', port: cfg ? cfg.port : 8080, path: urlPath,
      headers: cfg && authHeader() ? { Authorization: authHeader() } : {} }, res => {
      let body = '';
      res.on('data', d => body += d);
      res.on('end', () => resolve({ status: res.statusCode, body }));
    });
    req.on('error', reject);
    req.setTimeout(3000, () => req.destroy(new Error('timeout')));
  });
}

async function waitForServer() {
  for (let i = 0; i < 60; i++) {
    try {
      if (fs.existsSync(path.join(DATA_DIR, 'config.json'))) {
        cfg = readConfig();
        const r = await get('/api/meta');
        if (r.status === 200) return true;
      }
    } catch { /* not up yet */ }
    await new Promise(r => setTimeout(r, 500));
  }
  return false;
}

function showWindow() {
  if (!win) return;
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}

function createWindow() {
  win = new BrowserWindow({
    width: 1280, height: 820, minWidth: 720, minHeight: 500,
    title: 'Call System', icon: ICON, autoHideMenuBar: true, show: false,
    webPreferences: { contextIsolation: true, sandbox: true },
  });
  win.loadURL(`http://127.0.0.1:${cfg.port}/`);
  win.once('ready-to-show', () => win.show());
  // closing the window keeps the app (and phone syncing) running in the tray
  win.on('close', e => {
    if (!quitting) {
      e.preventDefault();
      win.hide();
      if (!app.__trayHintShown && Notification.isSupported()) {
        new Notification({ title: 'Call System is still running', body: 'It keeps receiving calls in the background. Right-click the tray icon to quit.', icon: ICON }).show();
        app.__trayHintShown = true;
      }
    }
  });
  // links like recordings open in the normal browser
  win.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: 'deny' }; });
}

function buildTray() {
  tray = new Tray(nativeImage.createFromPath(ICON).resize({ width: 16, height: 16 }));
  tray.setToolTip('Call System');
  const menu = () => Menu.buildFromTemplate([
    { label: 'Open Call System', click: showWindow },
    { type: 'separator' },
    { label: 'Start with Windows', type: 'checkbox', checked: app.getLoginItemSettings().openAtLogin,
      click: item => app.setLoginItemSettings({ openAtLogin: item.checked, args: ['--hidden'] }) },
    { label: 'Open data folder', click: () => shell.openPath(DATA_DIR) },
    { type: 'separator' },
    { label: 'Quit', click: () => { quitting = true; app.quit(); } },
  ]);
  tray.setContextMenu(menu());
  tray.on('click', showWindow);
  tray.on('right-click', () => tray.setContextMenu(menu()));
}

async function checkMissedCalls() {
  try {
    const r = await get('/api/calls?status=missed&limit=10');
    if (r.status !== 200) return;
    const calls = JSON.parse(r.body).calls;
    if (!calls.length) return;
    const newest = Math.max(...calls.map(c => c.id));
    if (lastMissedId !== null) {
      for (const c of calls.filter(c => c.id > lastMissedId).reverse()) {
        const who = c.contact_name || c.phone_number;
        const n = new Notification({ title: 'Missed call', body: `${who} at ${c.started_at.slice(11, 16)}`, icon: ICON });
        n.on('click', showWindow);
        n.show();
      }
    }
    lastMissedId = Math.max(newest, lastMissedId ?? 0);
  } catch { /* server busy; try next time */ }
}

app.whenReady().then(async () => {
  app.setAppUserModelId('ke.callsystem.desktop');
  const python = findPython();
  if (!python) {
    const r = dialog.showMessageBoxSync({ type: 'error', title: 'Call System',
      message: 'Python is needed to run Call System.',
      detail: 'Install Python 3 from python.org (tick "Add python.exe to PATH"), then open Call System again.',
      buttons: ['Open python.org', 'Close'] });
    if (r === 0) await shell.openExternal('https://www.python.org/downloads/windows/');
    app.quit();
    return;
  }
  startServer(python);
  if (!(await waitForServer())) {
    dialog.showErrorBox('Call System', `Could not start the call server.\nDetails: ${path.join(DATA_DIR, 'server.log')}`);
    quitting = true;
    app.quit();
    return;
  }
  // sign the window in automatically (the dashboard password protects remote access)
  const auth = authHeader();
  if (auth) {
    session.defaultSession.webRequest.onBeforeSendHeaders({ urls: [`http://127.0.0.1:${cfg.port}/*`] }, (d, cb) => {
      d.requestHeaders.Authorization = auth;
      cb({ requestHeaders: d.requestHeaders });
    });
  }
  buildTray();
  createWindow();
  if (process.argv.includes('--hidden')) win.once('ready-to-show', () => win.hide());
  checkMissedCalls();
  setInterval(checkMissedCalls, 30000);
});

app.on('window-all-closed', e => e.preventDefault());
app.on('before-quit', () => { quitting = true; if (serverProc) serverProc.kill(); });
