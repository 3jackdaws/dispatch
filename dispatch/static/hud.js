// The HUD (/hud, shown by the menu bar app in a click-through panel at the top right of the screen): your prompt to
// an agent as it's said, then the agent's conversation from there as the Agent tab shows it (chat.conversation's
// pieces: the same messages, tool calls and Markdown), its running sub-agents and its workers (drawn as the Agent tab
// draws them, chat.hudEntries), and schedule cards (a timer set, an alarm that rang, a scheduled request that ran). After the earlier prompts and replies when the agent was woken
// again soon after. It follows the service's events itself (chat.hudUpdate) and tells the panel whether to show and
// how tall it is. Opened in a browser, it just renders.
'use strict'
const $ = sel => document.querySelector(sel)
const STATUS = { listening: 'listening', sending: 'sending…', failed: 'not sent', notice: '' }
const CONTINUE_MS = 5 * 60 * 1000 // woken again within this long, the HUD carries on its conversation

let hud = null, closed = null // closed: {hud, at}, the HUD that went away last
let settings = { enabled: true, height: 50 } // the service's "hud" settings
const subagents = {} // agent directory -> its sub-agents (the service's subagents events)
const workers = {} // agent directory -> the dispatch work workers reporting to it (the service's workers events)
// (the event stream starts with both lists for every agent, so a HUD opened later has them before they change)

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

// What's being said, as the user's bubble
function prompt () {
  const partial = Object.assign(document.createElement('span'), { className: 'partial', textContent: hud.partial })
  const li = Object.assign(document.createElement('li'), { className: 'user' })
  li.append(hud.text + (hud.text && hud.partial ? ' ' : ''), partial)
  return li
}

// The panel's linger as last set: a render for a change in the lists only (a worker's progress) keeps its deadline,
// so a long worker doesn't hold the HUD up.
let lingered = null // {ms, at}

function render (listsOnly = false) {
  if (!hud || !settings.enabled) return panel({ show: false })
  const chat = window.chat
  const thinking = chat.hudThinking(hud)
  document.body.className = hud.state
  document.body.style.maxHeight = `${Math.round(window.screen.availHeight * settings.height / 100)}px`
  $('#icon').textContent = hud.state === 'failed' ? '✕' : '' // listening: a red recording light (hud.css)
  $('#title').textContent = hud.where
  const counting = hud.state === 'listening' && hud.sendIn != null
  $('#status').textContent = counting ? 'sending…' : hud.state in STATUS ? STATUS[hud.state] : thinking ? 'working…' : 'done'
  const bar = $('#countdown') // drains until auto-submit sends; restarts only for a new countdown
  if (counting && !bar.classList.contains('on')) bar.style.setProperty('--secs', `${hud.sendIn}s`)
  bar.classList.toggle('on', counting)
  // earlier prompts and replies, this prompt, the replies since, and the schedule cards among them by time
  const own = { role: 'prompt', time: hud.at }
  const items = chat.merge([...hud.earlier, own, ...hud.replies], hud.cards || [])
    .map(x => x === own ? (hud.text || hud.partial ? prompt() : null) : x.card ? chat.scheduleCard(x.card) : chat.message(x))
    .filter(Boolean)
  const of = lists => (Object.entries(lists).find(([d]) => chat.sameDir(d, hud.dir)) || [])[1] || []
  items.push(...chat.entryItems(chat.hudEntries(hud, of(subagents), of(workers)), hud.dir)) // no clicks on the HUD
  if (thinking) items.push(chat.thinking())
  if (hud.state === 'failed') items.push(Object.assign(document.createElement('li'), { className: 'error', textContent: hud.message }))
  $('#log').replaceChildren(...items)
  toBottom()
  if (!listsOnly || !lingered) lingered = { ms: chat.hudLinger(hud), at: Date.now() }
  const linger = lingered.ms == null ? null : Math.max(1, lingered.ms - (Date.now() - lingered.at))
  panel({ show: true, height: Math.ceil(document.body.getBoundingClientRect().height), linger })
}

setInterval(() => window.chat.tick($('#log')), 1000) // the cards' countdowns, where the page's timers run

const es = new EventSource('/v1/events')
es.onmessage = m => {
  let ev
  try { ev = JSON.parse(m.data) } catch (e) { return }
  if (ev.event === 'settings') { settings = ev.config.hud; return render() }
  if (ev.channel === 'schedule') return update(ev)
  if (ev.channel !== 'voice') return
  if (ev.event === 'subagents' || ev.event === 'workers') {
    (ev.event === 'subagents' ? subagents : workers)[ev.directory] = ev[ev.event]
    if (hud && window.chat.sameDir(ev.directory, hud.dir)) render(true)
    return
  }
  if (ev.event === 'error') ev = { ...ev, event: 'voice-error' }
  update(ev)
}
es.onerror = dismiss // the service went away; EventSource reconnects
