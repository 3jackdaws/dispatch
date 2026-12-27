// The HUD (/hud, shown by the menu bar app in a click-through panel at the top right of the screen): your prompt to
// an agent as it's said, then the agent's conversation from there as the Agent tab shows it (chat.conversation's
// pieces: the same messages and Markdown), its tool calls as steps on a timeline, its running sub-agents and its
// workers branching off it (chat.hudEntries), and schedule cards (a timer set, an alarm that rang, a scheduled request
// that ran). After the earlier prompts and replies when the agent was woken again soon after. Its head is a 5 x 5 dot
// glyph whose pattern says what's happening (chat.hudHead); while listening it and a strip of dots under the words
// show the microphone's level. It follows the service's events itself (chat.hudUpdate) and tells the panel whether to
// show and how tall it is. Opened in a browser, it just renders.
'use strict'
const $ = sel => document.querySelector(sel)
const CONTINUE_MS = 5 * 60 * 1000 // woken again within this long, the HUD carries on its conversation
const LEVEL_MS = 80 // how often the microphone's level is read while listening
const METER_COLS = 48 // the voice strip's columns (3 rows of dots each)

let hud = null, closed = null // closed: {hud, at}, the HUD that went away last
let settings = { enabled: true, height: 50 } // the service's "hud" settings
let endpoints = [] // the service's endpoints (settings), for the name of the one the prompt is said in
const subagents = {} // agent directory -> its sub-agents (the service's subagents events)
const workers = {} // agent directory -> the dispatch work workers reporting to it (the service's workers events)
// (the event stream starts with both lists for every agent, so a HUD opened later has them before they change)

const panel = msg => { try { window.webkit.messageHandlers.hud.postMessage(msg) } catch (e) {} }
const el = (tag, className, ...kids) => {
  const e = Object.assign(document.createElement(tag), { className })
  e.append(...kids)
  return e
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
// away, and the next wake may still continue it. The timer is native: WebKit doesn't run a page's timers for the panel.
function dismiss () {
  setHud(null)
  render()
}

// The newest messages always show: when it's all too tall, the oldest go off the top.
const toBottom = () => { $('#log').scrollTop = $('#log').scrollHeight }
window.addEventListener('resize', toBottom) // (the panel is sized after each render)

// -- the glyph and the voice meter

const rnd = (a, b) => (a + Math.random() * (b - a)).toFixed(2)
const animate = (d, t, delay) => { d.classList.add('lv'); d.style.setProperty('--t', t); d.style.setProperty('--d', delay) }

// A glyph (chat.GLYPHS) into node, as 25 dots; drawn again only for another pattern, so its animation runs on
function glyph (node, name, tone = '') {
  const same = node.dataset.p === name, mini = node.classList.contains('mini'), live = same && node.classList.contains('live')
  node.className = ['dm', tone, mini && 'mini', live && 'live'].filter(Boolean).join(' ')
  if (same) return node
  node.dataset.p = name
  const rows = window.chat.GLYPHS[name].join('')
  node.replaceChildren(...[...rows].map((c, i) => {
    const d = document.createElement('i')
    if (c === '#') d.className = 'on'
    if (c === '~') animate(d, `${rnd(0.45, 1)}s`, `-${rnd(0, 1)}s`)
    if (c === '*') animate(d, '1.2s', `${(window.chat.ORBIT.indexOf(i) * 0.1 - 1.2).toFixed(2)}s`)
    return d
  }))
  return node
}

// The voice strip: until a level comes in its dots flicker as if speaking, busiest in the middle row and the middle
const levels = new Array(METER_COLS).fill(0) // the latest levels, 0 to 1, oldest first
function meterDots () {
  $('#meter').replaceChildren(...Array.from({ length: 3 * METER_COLS }, (_, i) => {
    const row = Math.floor(i / METER_COLS), col = i % METER_COLS, d = document.createElement('i')
    const loud = Math.sin(col / (METER_COLS - 1) * Math.PI)
    if (Math.random() < (row === 1 ? 0.9 : 0.55) * (0.4 + loud)) animate(d, `${rnd(0.4, 1.1)}s`, `-${rnd(0, 1)}s`)
    return d
  }))
}

// A level read: onto the end of the strip (the middle row lights for any voice, the outer ones when it's loud), and
// the glyph's five columns up to it
function meter (level) {
  levels.push(level)
  levels.splice(0, levels.length - METER_COLS)
  const strip = $('#meter'), dots = strip.children
  strip.classList.add('live')
  levels.forEach((v, col) => {
    dots[METER_COLS + col].className = v > 0.3 ? 'on' : v > 0.15 ? 'half' : ''
    for (const row of [0, 2]) dots[row * METER_COLS + col].className = v > 0.7 ? 'on' : v > 0.5 ? 'half' : ''
  })
  const g = $('#glyph')
  if (g.dataset.p !== 'listen') return
  g.classList.add('live')
  const tall = [2, 3, 4, 3, 2] // the pattern's columns
  ;[...g.children].forEach((d, i) => {
    const row = Math.floor(i / 5), col = i % 5
    const lit = Math.round(level * tall[col] * (0.75 + Math.random() * 0.5))
    if (d.classList.contains('lv')) d.classList.toggle('on', 5 - row <= lit)
  })
}

// While listening: the level of the endpoint it's said in, read again and again (and the countdown in the head)
let reading = false
async function readLevels () {
  if (reading) return
  reading = true
  while (hud && hud.state === 'listening') {
    if (hud.endpoint) {
      try {
        const r = await fetch(`/v1/audio/level?endpoint=${encodeURIComponent(hud.endpoint)}`)
        if (r.ok && hud && hud.state === 'listening') meter(window.chat.meterLevel((await r.json()).rms))
      } catch (e) {}
    }
    if (hud && hud.sendAt != null) head()
    await new Promise(resolve => setTimeout(resolve, LEVEL_MS))
  }
  reading = false
}

// -- the head and the conversation

const endpointName = id => (endpoints.find(e => e.id === id) || {}).name || ''

function head () {
  const h = window.chat.hudHead(hud)
  glyph($('#glyph'), h.glyph, h.tone)
  $('#state').textContent = h.state
  $('#state').className = h.tone
  $('#title').textContent = h.name
  $('#where').textContent = h.small || endpointName(hud.endpoint)
}

// What's being said (or was), as the user's line: large while listening, then a quote
function prompt () {
  const li = el('li', 'user own', hud.text + (hud.text && hud.partial ? ' ' : ''), el('span', 'partial', hud.partial))
  return li
}

// A tool call as a step, and a run of them the agent has moved on from as one ("6 tool calls · the last one")
const step = (className, text, title = '') => Object.assign(el('li', `step ${className}`, el('span', 'clip', text)), { title })
const toolStep = m => step('tool', m.text, m.time ? new Date(m.time).toLocaleString() : '')
const foldStep = run => step('fold', `${run.length} tool calls · ${run[run.length - 1].text}`)

// A schedule card with its kind's glyph for the icon; solo: the HUD is that card's notice, its head the card's
function card (ev, solo) {
  const li = window.chat.scheduleCard(ev)
  const { glyph: name, tone } = window.chat.cardGlyph(ev)
  const icon = li.querySelector('.sched-icon')
  if (icon) icon.replaceChildren(glyph(el('span', 'dm mini'), name, tone))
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
  document.body.className = `${hud.state}${thinking ? ' thinking' : ''}${counting ? ' counting' : ''}`
  document.body.style.maxHeight = `${Math.round(window.screen.availHeight * settings.height / 100)}px`
  head()
  if (hud.state === 'listening') readLevels()
  else if ($('#meter').classList.contains('live')) { levels.fill(0); $('#meter').classList.remove('live'); meterDots() }
  const bar = $('#countdown') // its dots go out until auto-submit sends; restarts only for a new countdown
  if (counting && !bar.classList.contains('on')) bar.style.setProperty('--secs', `${Math.max(0, hud.sendAt - Date.now()) / 1000}s`)
  bar.classList.toggle('on', counting)
  // earlier prompts and replies, this prompt, the replies since, and the schedule cards among them by time; the tool
  // calls as steps
  const own = { role: 'prompt', time: hud.at }
  const solo = hud.state === 'notice' && (hud.cards || []).length === 1
  const xs = chat.hudSteps(chat.merge(chat.withFrom([...hud.earlier, own, ...hud.replies]), hud.cards || []))
  const items = []
  for (const x of xs) {
    if (x === own) {
      if (!hud.text && !hud.partial) continue
      items.push(prompt())
      const from = hud.state !== 'listening' && endpointName(hud.endpoint)
      if (from) items.push(el('li', 'from', from))
    } else if (x.card) {
      items.push(card(x.card, solo))
    } else if (x.fold) {
      items.push(foldStep(x.fold))
    } else if (x.role === 'tool') {
      items.push(toolStep(x))
    } else {
      items.push(chat.message(x))
      const caption = x.role === 'user' && !chat.workerReport(x.text) && chat.fromCaption(x.from)
      if (caption) items.push(el('li', 'from', caption))
    }
  }
  for (const li of items) if (li.classList.contains('report')) li.classList.add('step')
  const of = lists => (Object.entries(lists).find(([d]) => chat.sameDir(d, hud.dir)) || [])[1] || []
  const entries = chat.entryItems(chat.hudEntries(hud, of(subagents), of(workers))) // no clicks on the HUD
  entries.forEach(li => li.classList.add('step'))
  // the agent at it: the tool call it's in is the step now, else the three dots are
  const last = xs[xs.length - 1], current = items[items.length - 1]
  if (thinking && last && last.role === 'tool' && current) current.classList.add('now')
  items.push(...entries)
  if (thinking && !(last && last.role === 'tool')) items.push(Object.assign(chat.thinking(), { className: 'thinking step now' }))
  if (hud.state === 'failed') items.push(el('li', 'error', hud.message))
  items.forEach((li, i) => li.classList.toggle('joined', li.classList.contains('step') && !!items[i + 1] &&
    items[i + 1].classList.contains('step')))
  $('#log').replaceChildren(...items)
  toBottom()
  if (!listsOnly || !lingered) lingered = { ms: chat.hudLinger(hud), at: Date.now() }
  const linger = lingered.ms == null ? null : Math.max(1, lingered.ms - (Date.now() - lingered.at))
  panel({ show: true, height: Math.ceil(document.body.getBoundingClientRect().height), linger })
}

meterDots()
$('#countdown .dots').replaceChildren(...Array.from({ length: 10 }, (_, k) => {
  const d = document.createElement('i')
  d.style.setProperty('--k', k + 1)
  return d
}))

setInterval(() => { // the cards' countdowns and the time the agent's been working, where the page's timers run
  window.chat.tick($('#log'))
  if (hud) head()
}, 1000)

const es = new EventSource('/v1/events')
es.onmessage = m => {
  let ev
  try { ev = JSON.parse(m.data) } catch (e) { return }
  if (ev.event === 'settings') { settings = ev.config.hud; endpoints = ev.config.endpoints || []; return render() }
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
