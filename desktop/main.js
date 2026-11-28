// VPI1 Tactical Map — desktop app.
// Opens the live game (always the latest version, same multiplayer as the browser) in its own window, with
// background throttling switched off so the game keeps running at full speed when minimised or covered.
'use strict';
const { app, BrowserWindow, Menu, shell, session } = require('electron');
const path = require('path');

const GAME_URL = 'https://vpi1.github.io/';
const GAME_ORIGIN = new URL(GAME_URL).origin;
const SMOKE = process.argv.includes('--smoke');            // CI check: load the game, read its version, quit

// full-speed timers, animation and networking even when the window is minimised or hidden behind others
app.commandLine.appendSwitch('disable-renderer-backgrounding');
app.commandLine.appendSwitch('disable-background-timer-throttling');
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');
app.commandLine.appendSwitch('ignore-gpu-blocklist');       // use the graphics card even on drivers Chromium is wary of

// one game window per PC: two would each upload the same side's units
if (!SMOKE && !app.requestSingleInstanceLock()) { app.quit(); }

let win = null;

function buildMenu() {
  // hidden menu bar; its shortcuts still work
  const toggleFull = () => win && win.setFullScreen(!win.isFullScreen());
  return Menu.buildFromTemplate([{
    label: 'Game', submenu: [
      { label: 'Reload', accelerator: 'F5', click: () => win && win.webContents.reload() },
      { label: 'Reload', accelerator: 'CmdOrCtrl+R', visible: false, click: () => win && win.webContents.reload() },
      { label: 'Full screen', accelerator: 'F11', click: toggleFull },
      { label: 'Zoom in', accelerator: 'CmdOrCtrl+=', role: 'zoomIn' },
      { label: 'Zoom out', accelerator: 'CmdOrCtrl+-', role: 'zoomOut' },
      { label: 'Actual size', accelerator: 'CmdOrCtrl+0', role: 'resetZoom' },
      { label: 'Developer tools', accelerator: 'CmdOrCtrl+Shift+I', role: 'toggleDevTools' },
      { type: 'separator' },
      { label: 'Quit', accelerator: 'Alt+F4', role: 'quit' },
    ],
  }]);
}

function createWindow() {
  win = new BrowserWindow({
    width: 1600, height: 900, minWidth: 1024, minHeight: 640, show: false,
    backgroundColor: '#11151a', title: 'VPI1 Tactical Map', icon: path.join(__dirname, 'icon.png'),
    autoHideMenuBar: false,
    webPreferences: { backgroundThrottling: false, contextIsolation: true, nodeIntegration: false, sandbox: true, spellcheck: false },
  });
  win.setMenuBarVisibility(false);
  win.once('ready-to-show', () => { if (!SMOKE) { win.maximize(); win.show(); } });
  win.on('page-title-updated', e => e.preventDefault());

  // other sites open in the normal browser; this window only shows the game
  win.webContents.setWindowOpenHandler(({ url }) => { if (/^https?:/i.test(url)) shell.openExternal(url); return { action: 'deny' }; });
  win.webContents.on('will-navigate', (e, url) => {
    if (url.startsWith('file:')) return;
    let origin = null; try { origin = new URL(url).origin; } catch (err) {}
    if (origin === GAME_ORIGIN) return;
    e.preventDefault();
    if (/^https?:/i.test(url)) shell.openExternal(url);
  });
  // no connection: a local page with a retry button instead of a blank window
  win.webContents.on('did-fail-load', (e, code, desc, url, isMain) => {
    if (!isMain || code === -3) return;                    // -3: load aborted (e.g. by a reload)
    if (SMOKE) { console.error('SMOKE FAIL load', code, desc); app.exit(1); return; }
    win.loadFile(path.join(__dirname, 'offline.html'), { query: { err: String(desc || code) } });
  });

  if (SMOKE) {
    const fail = setTimeout(() => { console.error('SMOKE FAIL timeout'); app.exit(1); }, 90000);
    win.webContents.on('did-finish-load', async () => {
      if (!win.webContents.getURL().startsWith(GAME_ORIGIN)) return;
      try {
        const v = await win.webContents.executeJavaScript('new Promise(r => setTimeout(() => r(typeof VERSION === "string" ? VERSION : null), 2000))');
        console.log('SMOKE ' + (v ? 'OK' : 'FAIL') + ' game version=' + v);
        clearTimeout(fail); app.exit(v ? 0 : 1);
      } catch (err) { console.error('SMOKE FAIL', err); app.exit(1); }
    });
  }
  win.loadURL(GAME_URL);
}

app.on('second-instance', () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
app.whenReady().then(() => {
  // the game needs no camera, microphone, location or notifications
  session.defaultSession.setPermissionRequestHandler((wc, perm, cb) => cb(['fullscreen', 'clipboard-sanitized-write', 'pointerLock'].includes(perm)));
  Menu.setApplicationMenu(buildMenu());
  createWindow();
});
app.on('window-all-closed', () => app.quit());
