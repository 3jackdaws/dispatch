// The HUD (/hud, shown by the menu bar app in a click-through panel at the top right of the screen): a glass slab with
// your prompt to an agent in its well as it's said, a status row under it, then the agent's conversation from there:
// its tool calls as steps with icon tiles (a run of them it's moved on from folded into one), its replies (chat.js
// Markdown), schedule cards (a timer set, an alarm that rang, a scheduled request that ran), and its running sub-agents
// and its workers as tiles side by side (chat.hudEntries). Above the well, the earlier prompts and replies when the
// agent was woken again soon after, a line each. It follows the service's events itself (chat.hudUpdate) and tells
// the panel whether to show, how tall it is and where its Done button goes. Opened in a browser, it just renders.
'use strict'
const $ = sel => document.querySelector(sel)
const CONTINUE_MS = 5 * 60 * 1000 // woken again within this long, the HUD carries on its conversation
const LEVEL_MS = 80 // how often the microphone's level is read while listening
const DONE_Y = 28 // the Done button's centre below the well's top: on the well's first line (hud.css)

let hud = null, closed = null // closed: {hud, at}, the HUD that went away last
let settings = { enabled: true, height: 50 } // the service's "hud" settings
let endpoints = [] // the service's endpoints (settings), for the name of the one the prompt is said in
const subagents = {} // agent directory -> its sub-agents (the service's subagents events)
const workers = {} // agent directory -> the dispatch work workers reporting to it (the service's workers events)
const asks = {} // agent directory -> what it and its workers ask (the service's asks events)
const hushed = new Set() // questions the HUD was dismissed over: they don't bring it up again
// (the event stream starts with these lists for every agent, so a HUD opened later has them before they change)

const panel = msg => { try { window.webkit.messageHandlers.hud.postMessage(msg) } catch (e) {} }
const el = (tag, className, ...kids) => {
  const e = Object.assign(document.createElement(tag), { className })
  e.append(...kids)
  return e
}
const SVG = 'http://www.w3.org/2000/svg'
// One of hud.html's symbols
function icon (name) {
  const svg = document.createElementNS(SVG, 'svg'), use = document.createElementNS(SVG, 'use')
  svg.setAttribute('class', 'i')
  use.setAttribute('href', `#${name}`)
  svg.append(use)
  return svg
}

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
// away, and the next wake may still continue it.
function dismiss () {
  for (const a of openAsks()) hushed.add(a.id)
  setHud(null)
  render()
}

// -- what the sessions ask (asks.js): the cards under the conversation, the one part of the HUD that takes clicks besides Done

const openAsks = () => Object.values(asks).flat().filter(a => !hushed.has(a.id))

function asked (ev) {
  asks[ev.directory] = ev.asks
  setHud(window.chat.hudAsks(hud, openAsks(), ev.directory))
  render()
}

const askOpts = {
  icon, type: false, // the panel never has the keyboard, so an answer in the user's own words is for the Agent page
  send: async (id, given) => {
    const r = await fetch(`/v1/asks/${id}/answer`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(given) })
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`)
  }
}

// Where the panel takes clicks: the cards, as far as they are in view ([left, top, width, height] in the page)
function cardAreas () {
  const view = $('#body').getBoundingClientRect()
  return [...$('#asks').children].map(c => c.getBoundingClientRect()).map(r => {
    const top = Math.max(r.top, view.top), bottom = Math.min(r.bottom, view.bottom)
    return [r.left, top, r.width, bottom - top].map(Math.round)
  }).filter(r => r[3] > 0)
}
new ResizeObserver(() => { if (hud) render(true) }).observe($('#asks')) // a card was opened, or says something

// The newest always shows: when it's all too tall, the oldest go off the top.
const toBottom = () => { $('#body').scrollTop = $('#body').scrollHeight }
window.addEventListener('resize', toBottom) // (the panel is sized after each render)

// -- the voice level: five bars in the status row, moving by themselves until a level comes in

const wave = el('span', 'wave', ...Array.from({ length: 5 }, () => el('i', '')))
const SHAPE = [0.6, 0.85, 1, 0.8, 0.65] // the bars' heights at full level

function level (v) {
  wave.classList.add('live')
  ;[...wave.children].forEach((bar, i) =>
    bar.style.setProperty('--h', `${Math.round(3 + 14 * v * SHAPE[i] * (0.75 + Math.random() * 0.5))}px`))
}

// While listening: the level of the endpoint it's said in, read again and again (and the countdown in the status row)
let reading = false
async function readLevels () {
  if (reading) return
  reading = true
  while (hud && hud.state === 'listening') {
    if (hud.endpoint) {
      try {
        const r = await fetch(`/v1/audio/level?endpoint=${encodeURIComponent(hud.endpoint)}`)
        if (r.ok && hud && hud.state === 'listening') level(window.chat.meterLevel((await r.json()).rms))
      } catch (e) {}
    }
    if (hud && hud.sendAt != null) { status(); drain() }
    await new Promise(resolve => setTimeout(resolve, LEVEL_MS))
  }
  reading = false
  wave.classList.remove('live')
}

// -- the well and the status row

const endpointName = id => (endpoints.find(e => e.id === id) || {}).name || ''
const of = lists => (Object.entries(lists).find(([d]) => window.chat.sameDir(d, hud.dir)) || [])[1] || []
const withNeeds = list => {
  const ids = new Set(openAsks().map(a => a.worker && a.worker.id))
  return list.map(w => ({ ...w, needs: ids.has(w.id) }))
}
const STATE = { refused: 'not run' } // a card's state as its pill says it, if not its event

// The well's icon and the status row, from chat.hudBar (again each second: the time it's been working)
function status () {
  const workerCount = window.chat.hudEntries(hud, [], of(workers)).length
  const b = window.chat.hudBar(hud, { place: endpointName(hud.endpoint), workers: workerCount })
  const glyph = $('#glyph')
  if (glyph.dataset.icon !== b.icon) { glyph.dataset.icon = b.icon; glyph.replaceChildren(icon(b.icon)) }
  glyph.className = b.tone
  const bar = $('#bar')
  if (b.lead == null) return bar.replaceChildren()
  const live = { wave, spin: el('span', 'spin'), ok: el('span', 'check', '✓') }[b.live]
  const parts = b.parts.flatMap(p => [el('span', 'sep'), el('span', 'part', p)])
  bar.replaceChildren(...(live ? [live] : []), el('b', '', b.lead), ...parts)
}

// What's said in the well: big with a caret while it's being said; a notice's title
function words () {
  const w = $('#words'), cards = hud.cards || []
  if (hud.state === 'listening') {
    w.replaceChildren(hud.text + (hud.text && hud.partial ? ' ' : ''), el('span', 'partial', hud.partial), el('span', 'caret'))
  } else if (hud.state === 'notice') {
    const e = cards.length === 1 ? cards[0].entry || {} : null
    w.textContent = e ? e.label || (e.kind === 'action' ? window.chat.cardPrompt(e.prompt) : null) || { timer: 'Timer', alarm: 'Alarm' }[e.kind] || 'Schedule'
      : `${hud.where} · ${cards.length} notices`
  } else if (hud.state === 'asks') {
    w.textContent = `${hud.where} needs you`
  } else {
    w.textContent = hud.state === 'command' ? hud.command.title : window.chat.wellText(hud.text)
  }
}

// At the well's end: auto-submit's countdown ring (drained as the level is read), or a notice's state
function trail (counting) {
  const t = $('#trail'), cards = hud.cards || []
  if (counting) {
    if (!t.querySelector('.ring')) t.replaceChildren(el('span', 'ring'))
    return drain()
  }
  if (hud.state === 'command') {
    const s = hud.command.state
    return t.replaceChildren(el('span', `pill ${{ done: 'ok', failed: 'bad' }[s] || ''}`, s))
  }
  if (hud.state === 'notice' && cards.length === 1) {
    const ev = cards[0], tone = window.chat.cardTone(ev)
    return t.replaceChildren(el('span', `pill ${tone}`, STATE[ev.event] || ev.event))
  }
  t.replaceChildren()
}

// The ring's share of the countdown still to go
function drain () {
  const ring = $('#trail .ring')
  if (!ring || !hud || hud.sendAt == null || !hud.sendIn) return
  ring.style.setProperty('--p', Math.min(1, Math.max(0, (hud.sendAt - Date.now()) / (hud.sendIn * 1000))).toFixed(3))
}

// The earlier prompts and replies, a line each
function earlier () {
  $('#earlier').replaceChildren(...window.chat.hudEarlier(hud.earlier, hud.where)
    .map(x => el('li', '', el('b', '', x.who), ` · ${x.text}`)))
}

// -- the conversation under it

// A step: an icon tile, what it says, and how it went ("✓", "✕", or a spinner for the one the agent is on)
function step (name, label, mark = '✓', className = '') {
  const s = el('span', 's' + (mark === '✓' ? ' ok' : mark === '✕' ? ' bad' : ''), mark)
  return el('li', `step ${className}`.trim(), el('span', 't', icon(name)), el('span', 'l', ...label), s)
}

// A tool call: its name, then what it was called on in mono ("Read dispatch/static/hud.css")
function toolStep (m) {
  const text = String(m.text || ''), cut = text.indexOf(' ')
  const name = (cut < 0 ? text : text.slice(0, cut)).split('__').pop() // an MCP tool's own name
  const li = step(window.chat.toolIcon(text), [name, ...(cut < 0 ? [] : [' ', el('code', '', text.slice(cut + 1))])],
    m.error ? '✕' : '✓', 'tool')
  li.title = m.time ? new Date(m.time).toLocaleString() : ''
  return li
}

const foldStep = run => step('steps', [`${run.length} steps`, ' · ', el('code', '', run[run.length - 1].text)], '✓', 'fold')

// A worker's report to the agent: the worker's tile, its title and how it went
const reportStep = r => step('worker', [el('b', '', `Worker report: ${r.title || r.id}`), ` · ${r.status}`],
  r.failed ? '✕' : '✓', r.failed ? 'report failed' : 'report')

// A scheduled request to the agent: what is asked, in a line
const scheduledStep = s => step('repeat', [el('b', '', 'Scheduled request'), ` · ${s.request.replace(/\s+/g, ' ')}`], '', 'report')

// A session command among the steps: its tile, and how it went
const commandStep = ev => step('command', [el('b', '', ev.title), ev.detail ? ` · ${ev.detail}` : ''],
  ev.state === 'failed' ? '✕' : ev.state === 'done' ? '✓' : '…', 'command-step')

// A schedule card with its kind's icon; solo: the HUD is that card's notice, its title and state in the well
function card (ev, solo) {
  const li = window.chat.scheduleCard(ev)
  const i = li.querySelector('.sched-icon')
  if (i) i.replaceChildren(icon(window.chat.cardIcon(ev)))
  if (solo) li.classList.add('solo')
  return li
}

// The panel's linger as last set: a render for a change in the lists only (a worker's progress) keeps its deadline,
// so a long worker doesn't hold the HUD up.
let lingered = null // {ms, at}

function render (listsOnly = false) {
  if (!hud || !settings.enabled) return panel({ show: false })
  const chat = window.chat
  const thinking = chat.hudThinking(hud)
  const counting = hud.state === 'listening' && hud.sendAt != null
  document.body.className = [hud.state, thinking && 'thinking', counting && 'counting',
    hud.state === 'command' && hud.command.state === 'failed' && 'command-failed'].filter(Boolean).join(' ')
  document.body.style.maxHeight = `${Math.round(window.screen.availHeight * settings.height / 100)}px`
  earlier()
  words()
  trail(counting)
  status()
  if (hud.state === 'listening') readLevels()
  // the replies since the prompt and the schedule cards among them by time, the tool calls as steps
  const cards = hud.cards || []
  const solo = hud.state === 'notice' && cards.length === 1
  const xs = chat.hudSteps(chat.merge(chat.withFrom(hud.replies), cards))
  const items = []
  for (const x of xs) {
    if (x.card) { items.push(x.card.event === 'command' ? commandStep(x.card) : card(x.card, solo)); continue }
    if (x.fold) { items.push(foldStep(x.fold)); continue }
    if (x.role === 'tool') { items.push(toolStep(x)); continue }
    const r = x.role === 'user' && chat.workerReport(x.text)
    if (r) { items.push(reportStep(r)); continue }
    const s = x.role === 'user' && chat.scheduledRequest(x.text)
    if (s) { items.push(scheduledStep(s)); continue }
    items.push(chat.message(x))
    const caption = x.role === 'user' && chat.fromCaption(x.from)
    if (caption) items.push(el('li', 'from', caption))
  }
  // the agent at it: the tool call it's in is the step now, else a step saying it's thinking
  const last = xs[xs.length - 1], current = items[items.length - 1]
  if (thinking && last && last.role === 'tool' && current) {
    current.classList.add('now')
    current.querySelector('.s').replaceChildren(el('span', 'spin'))
    current.querySelector('.s').className = 's'
  } else if (thinking && hud.state === 'sent') {
    items.push(step('dots', ['Thinking…'], '', 'now waiting'))
    items[items.length - 1].querySelector('.s').append(el('span', 'spin'))
  }
  $('#log').replaceChildren(...items)
  $('#tiles').replaceChildren(...chat.entryItems(chat.hudEntries(hud, of(subagents), withNeeds(of(workers))))) // no clicks on these
  window.asks.show($('#asks'), openAsks(), askOpts)
  toBottom()
  if (!listsOnly || !lingered) lingered = { ms: chat.hudLinger(hud), at: Date.now() }
  const linger = lingered.ms == null || openAsks().length ? null : Math.max(1, lingered.ms - (Date.now() - lingered.at))
  const done = Math.round($('#well').getBoundingClientRect().top + DONE_Y)
  panel({ show: true, height: Math.ceil(document.body.getBoundingClientRect().height), linger, done, cards: cardAreas() })
}

setInterval(() => { // the cards' countdowns and the time the agent's been working, where the page's timers run
  window.chat.tick($('#log'))
  if (hud) status()
}, 1000)

const es = new EventSource('/v1/events')
es.onmessage = m => {
  let ev
  try { ev = JSON.parse(m.data) } catch (e) { return }
  if (ev.event === 'settings') { settings = ev.config.hud; endpoints = ev.config.endpoints || []; return render() }
  if (ev.channel === 'schedule') return update(ev)
  if (ev.channel !== 'voice') return
  if (ev.event === 'asks') return asked(ev)
  if (ev.event === 'subagents' || ev.event === 'workers') {
    (ev.event === 'subagents' ? subagents : workers)[ev.directory] = ev[ev.event]
    if (hud && window.chat.sameDir(ev.directory, hud.dir)) render(true)
    return
  }
  if (ev.event === 'error') ev = { ...ev, event: 'voice-error' }
  update(ev)
}
es.onerror = dismiss // the service went away; EventSource reconnects
