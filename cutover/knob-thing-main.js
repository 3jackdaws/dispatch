// Electron shell for scripts/dial_daemon.py: the daemon owns the dial and sends the keys,
// this process relays its JSON events to the window and commands back to it.
const { app, BrowserWindow, dialog, ipcMain, Menu, Tray, nativeImage, shell } = require('electron')
const { spawn } = require('child_process')
const fs = require('fs')
const os = require('os')
const path = require('path')
const readline = require('readline')

// `make dist` builds a standalone app: the Python scripts are copied into its Resources, and build.json
// says which Python to use and where the repo is.
const BUILD = app.isPackaged ? JSON.parse(fs.readFileSync(path.join(process.resourcesPath, 'build.json'), 'utf8')) : {}
const ROOT = app.isPackaged ? process.resourcesPath : path.join(__dirname, '..')
const PYTHON = process.env.PYTHON || BUILD.python || '/opt/homebrew/bin/python3'
// The daemon never types into this app, so recording a binding can't be hijacked by the dial.
// (com.github.Electron is the bundle ID when run via `npm start`.)
const SELF_BUNDLE_ID = BUILD.bundleId || 'com.github.Electron'
// don't write __pycache__ into the signed app bundle
const PY_ENV = { ...process.env, ...(app.isPackaged ? { PYTHONDONTWRITEBYTECODE: '1' } : {}) }
// Overridable so the smoke test can run a fake daemon against a throwaway config.
const DAEMON = process.env.DIAL_DAEMON || path.join(ROOT, 'scripts', 'dial_daemon.py')
const DAEMON_ARGS = ['--ignore-app', SELF_BUNDLE_ID, ...(process.env.DIAL_CONFIG ? ['--config', process.env.DIAL_CONFIG] : [])]
// Voice input is the voice-agent service (~/ai/voice-agent, LaunchAgent local.voice-agent), set up in its web UI.
// The dial's voice bindings and buttons only send it commands.
const VOICE_URL = process.env.VOICE_AGENT_URL || 'http://127.0.0.1:8881'

let win, tray, daemon, quitting = false, recording = false
const last = {} // latest event of each kind, replayed to the window when it (re)loads

function startDaemon () {
  const started = Date.now()
  daemon = spawn(PYTHON, [DAEMON, ...DAEMON_ARGS], { cwd: ROOT, env: PY_ENV })
  readline.createInterface({ input: daemon.stdout }).on('line', line => {
    try { onEvent(JSON.parse(line)) } catch { onEvent({ event: 'log', message: line }) }
  })
  readline.createInterface({ input: daemon.stderr }).on('line', line => onEvent({ event: 'log', message: line }))
  daemon.on('error', e => onEvent({ event: 'error', message: `can't start ${PYTHON}: ${e.message}` }))
  daemon.on('exit', code => {
    daemon = null
    if (quitting) return
    const crashedEarly = Date.now() - started < 5000 // e.g. no SDK: don't spin, wait for Restart
    onEvent({ event: 'exit', code, restarting: !crashedEarly })
    if (!crashedEarly) setTimeout(startDaemon, 2000)
  })
}

function send (cmd) {
  if (daemon) daemon.stdin.write(JSON.stringify(cmd) + '\n')
}

// Fire and forget: while the service is down, the dial's voice commands do nothing.
function sendVoice (cmd) {
  postVoice('/v1/voice/command', cmd)
}

function postVoice (route, body) {
  fetch(VOICE_URL + route, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    .catch(() => {})
}

function onEvent (ev) {
  if (['config', 'layer', 'haptics', 'accessibility', 'exit', 'front'].includes(ev.event)) last[ev.event] = ev
  if (ev.event === 'connected' || ev.event === 'disconnected') last.connection = ev
  if (ev.event === 'connected' || ev.event === 'config') delete last.exit
  if (ev.event === 'layer' || ev.event === 'config') updateTray()
  if (ev.event === 'voice-settings' && last.config) last.config.config.voice = ev.voice
  if (ev.event === 'voice-cmd') return sendVoice({ cmd: ev.cmd })
  if (win && !win.isDestroyed()) win.webContents.send('daemon', ev)
}

function updateTray () {
  if (!tray) return
  const layers = last.config ? last.config.config.layers : []
  const current = last.layer ? last.layer.index : 0
  tray.setTitle(`◉ ${layers[current] ? layers[current].name : 'Dial'}`)
  tray.setContextMenu(Menu.buildFromTemplate([
    ...layers.map((l, i) => ({ label: l.name, type: 'radio', checked: i === current, click: () => send({ cmd: 'layer', index: i }) })),
    { type: 'separator' },
    { label: 'Settings…', click: showWindow },
    ...(app.isPackaged ? [{ // from source, this would register the bare Electron binary
      label: 'Open at Login',
      type: 'checkbox',
      checked: app.getLoginItemSettings().openAtLogin,
      click: item => app.setLoginItemSettings({ openAtLogin: item.checked })
    }] : []),
    { label: 'Quit', role: 'quit' }
  ]))
}

function showWindow () {
  if (win && !win.isDestroyed()) return win.show()
  win = new BrowserWindow({
    width: 1020,
    height: 760,
    minWidth: 760,
    minHeight: 560,
    title: 'Ulanzi Dial',
    show: !process.env.DIAL_HIDDEN,
    titleBarStyle: 'hiddenInset',
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, nodeIntegration: false }
  })
  win.loadFile(path.join(__dirname, 'index.html'))
  // Links open in the browser, never in this window.
  const external = url => { if (/^(https?|mailto):/i.test(url)) shell.openExternal(url) }
  win.webContents.on('will-navigate', (event, url) => { event.preventDefault(); external(url) })
  win.webContents.setWindowOpenHandler(({ url }) => { external(url); return { action: 'deny' } })
  // While recording, the daemon's event tap takes keys before macOS does (⌘Tab, ⌃←, …) and reports
  // them as "recorded" events. Without Accessibility it can't, so as a fallback take every key combo
  // that reaches the window before the page or the menu (⌘C, ⌘Q, …) sees it.
  win.webContents.on('before-input-event', (event, input) => {
    if (!recording || input.type !== 'keyDown') return
    event.preventDefault()
    if (input.isAutoRepeat || /^(Shift|Control|Alt|Meta)/.test(input.code)) return
    win.webContents.send('recorded', { code: input.code, shift: input.shift, ctrl: input.control, alt: input.alt, cmd: input.meta })
  })
  // The tap swallows keys system-wide: never leave it on once the user is elsewhere.
  win.on('blur', () => { if (recording) win.webContents.send('stop-recording') })
  win.on('close', e => { if (!quitting) { e.preventDefault(); win.hide() } }) // keep running in the menu bar
}

ipcMain.handle('state', () => Object.values(last))
ipcMain.on('command', (_, cmd) => send(cmd))
ipcMain.on('record', (_, on) => { recording = on; send({ cmd: 'record', on }) })
ipcMain.on('restart', () => { if (!daemon) startDaemon() })
ipcMain.handle('choose-folder', async () => { // for a claude: binding; ~ keeps it short
  const { canceled, filePaths } = await dialog.showOpenDialog(win, { properties: ['openDirectory', 'createDirectory'] })
  if (canceled || !filePaths.length) return null
  const home = os.homedir()
  return filePaths[0] === home || filePaths[0].startsWith(home + '/') ? '~' + filePaths[0].slice(home.length) : filePaths[0]
})
ipcMain.on('open-accessibility', () =>
  shell.openExternal('x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility'))
ipcMain.on('open-voice-settings', () => shell.openExternal(VOICE_URL))

app.whenReady().then(() => {
  tray = new Tray(nativeImage.createEmpty())
  startDaemon()
  showWindow()
  updateTray()
  app.on('activate', showWindow)
})
app.on('before-quit', () => { quitting = true; if (daemon) daemon.stdin.end() })
app.on('window-all-closed', () => {}) // stay in the menu bar
