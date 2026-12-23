// The HUD (/hud, shown by the menu bar app in a click-through panel at the top right of the screen): your prompt to
// an agent as it's said, then the agent's replies, after the earlier ones when the agent was woken again soon after.
// It follows the service's events itself (chat.hudUpdate) and tells the panel whether to show and how tall it is.
// Opened in a browser, it just renders.
'use strict'
const $ = sel => document.querySelector(sel)
const STATUS = { listening: 'listening', sending: 'sending…', failed: 'not sent' }
const CONTINUE_MS = 5 * 60 * 1000 // woken again within this long, the HUD carries on its conversation

let hud = null, closed = null // closed: {hud, at}, the HUD that went away last
let settings = { enabled: true, height: 50 } // the service's "hud" settings

const panel = msg => { try { window.webkit.messageHandlers.hud.postMessage(msg) } catch (e) {} }

function setHud (next) {
  if (hud && !next) closed = { hud, at: Date.now() }
  hud = next
}

function update (ev) {
  const prev = closed && Date.now() - closed.at < CONTINUE_MS ? closed.hud : null
  const next = window.chat.hudUpdate(hud, ev, prev)
  if (next === hud) return
  setHud(next)
  render()
}

// Done (the menu bar app calls this) and the linger timeout (the menu bar app's timer, see menubar.py): the HUD goes
// away, and the next wake may still continue it. The timer is native: WebKit doesn't run a page's timers for the panel.
function dismiss () {
  setHud(null)
  render()
}

// The newest messages always show: when it's all too tall, the oldest go off the top.
const toBottom = () => { $('#log').scrollTop = $('#log').scrollHeight }
window.addEventListener('resize', toBottom) // (the panel is sized after each render)

function render () {
  if (!hud || !settings.enabled) return panel({ show: false })
  document.body.className = hud.state
  document.body.style.maxHeight = `${Math.round(window.screen.availHeight * settings.height / 100)}px`
  $('#icon').textContent = hud.state === 'failed' ? '✕' : '' // listening: a red recording light (hud.css)
  $('#title').textContent = hud.where
  const counting = hud.state === 'listening' && hud.sendIn != null
  $('#status').textContent = counting ? 'sending…' : STATUS[hud.state] || (window.chat.hudThinking(hud) ? 'working…' : 'done')
  const bar = $('#countdown') // drains until auto-submit sends; restarts only for a new countdown
  if (counting && !bar.classList.contains('on')) bar.style.setProperty('--secs', `${hud.sendIn}s`)
  bar.classList.toggle('on', counting)
  const items = hud.earlier.map(window.chat.item) // earlier prompts and replies, when woken again soon after
  if (hud.text || hud.partial) {
    const partial = Object.assign(document.createElement('span'), { className: 'partial', textContent: hud.partial })
    const prompt = Object.assign(document.createElement('li'), { className: 'user' })
    prompt.append(hud.text + (hud.text && hud.partial ? ' ' : ''), partial)
    items.push(prompt)
  }
  items.push(...hud.replies.map(window.chat.item))
  if (window.chat.hudThinking(hud)) items.push(window.chat.thinking())
  if (hud.state === 'failed') items.push(Object.assign(document.createElement('li'), { className: 'error', textContent: hud.message }))
  $('#log').replaceChildren(...items)
  toBottom()
  panel({ show: true, height: Math.ceil(document.body.getBoundingClientRect().height), linger: window.chat.hudLinger(hud) })
}

const es = new EventSource('/v1/events')
es.onmessage = m => {
  let ev
  try { ev = JSON.parse(m.data) } catch (e) { return }
  if (ev.event === 'settings') { settings = ev.config.hud; return render() }
  if (ev.channel !== 'voice') return
  if (ev.event === 'error') ev = { ...ev, event: 'voice-error' }
  update(ev)
}
es.onerror = dismiss // the service went away; EventSource reconnects
