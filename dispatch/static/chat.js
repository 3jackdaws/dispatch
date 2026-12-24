// Agent conversations for the web UI's Agent panel and the HUD:
// Claude's Markdown as elements, the chat bubbles (chat.css), and the HUD's state from the service's events.
// Loads in a page (window.chat) or in node for the tests (module.exports).
(function (exports) {
  'use strict'

  // "~/notes" and "/Users/me/notes" are the same agent
  const sameDir = (a, b) => {
    const norm = d => String(d || '').replace(/^(~|\/Users\/[^/]+)(?=\/|$)/, '').replace(/\/+$/, '')
    return a != null && b != null && norm(a) === norm(b)
  }

  // The HUD for dictating to an agent: null (hidden) or {state, where, dir, text, partial, replies, earlier, cards,
  // picked, busy, message}.
  // state: "listening" (text: what's said so far, partial: the phrase being spoken), "sending" (submitted, the
  // agent not reached yet), "sent" (replies: the agent's messages since), "failed" (message: why), "notice" (only
  // schedule cards, e.g. a timer that rang). picked: the agent's transcript has had a prompt since it was sent; busy:
  // whether Claude was still in its turn at the last transcript event. cards: schedule events (scheduleCard).
  // Each event (voice input's, with errors as "voice-error", the service's agent-transcript, and the schedule
  // channel's) gives the next one.
  // closed: the HUD that went away a moment ago (hud.js), if any. Woken again for the same agent while it's up or
  // within that moment, the new prompt goes on the end of its conversation (earlier) instead of starting over.
  function hudUpdate (hud, ev, closed = null) {
    const state = hud && hud.state
    if (ev.channel === 'schedule') return hudSchedule(hud, ev)
    switch (ev.event) {
      case 'voice':
        if (ev.state === 'listening' && ev.agent) {
          const where = ev.agent.replace(/\/+$/, '').split('/').pop() || ev.agent
          if (state === 'listening') return { ...hud, where }
          const before = hud || closed
          const same = before && sameDir(before.dir, ev.agent)
          const earlier = !same ? []
            : before.state === 'listening' ? before.earlier // stopped without sending: only what was sent
              : [...before.earlier, ...(before.text ? [{ role: 'user', text: before.text, time: before.at }] : []),
                  ...before.replies]
          const cards = same && before.state !== 'listening' ? before.cards || [] : []
          return { state: 'listening', where, dir: ev.agent, text: '', partial: '', replies: [], earlier, cards,
            at: new Date().toISOString() }
        }
        return state === 'listening' ? null : hud // stopped without sending, or now typing into an app
      case 'transcript':
        return state === 'listening' ? { ...hud, text: ev.text, partial: ev.partial } : hud
      case 'auto-submit': // in: seconds until it's sent by itself, or null: talking stopped that
        return state === 'listening' ? { ...hud, sendIn: ev.in } : hud
      case 'submitted':
        return state === 'listening' ? { ...hud, state: 'sending', text: ev.text, partial: '' } : hud
      case 'agent':
        return state === 'sending' && ev.did === 'send' ? { ...hud, state: 'sent' } : hud
      case 'agent-transcript': { // what the Agent tab shows from here on, less the prompt the HUD already has
        if ((state !== 'sending' && state !== 'sent') || !sameDir(ev.directory, hud.dir)) return hud
        let own = !hud.picked && hud.text.trim() // the HUD's prompt, as the transcript has it (with its [from X] tag)
        const replies = ev.messages.filter(m => {
          if (m.role !== 'user' || !own || !m.text.trim().endsWith(own)) return true
          own = null
          return false
        })
        const picked = !!(hud.picked || own === null || ev.messages.some(m => m.role === 'user'))
        return { ...hud, replies: [...hud.replies, ...replies], picked, busy: ev.busy == null ? hud.busy : ev.busy }
      }
      case 'voice-error':
        return state === 'sending' ? { ...hud, state: 'failed', message: ev.message } : hud
      default:
        return hud
    }
  }

  // A schedule event (the service's "schedule" channel: set, cancelled, rang, ran, missed, refused) on the HUD: a card
  // on the conversation that's up, or a HUD of its own. An action sent to an agent (directory) opens that agent's
  // conversation with its prompt, so the reply shows as a spoken prompt's would.
  function hudSchedule (hud, ev) {
    const card = { ...ev, at: ev.at || Date.now() / 1000 }
    const e = ev.entry || {}
    const idle = !hud || hud.state === 'notice' || hud.state === 'failed' || (hud.state === 'sent' && !hudThinking(hud))
    if (ev.event === 'ran' && ev.directory && idle) {
      const where = ev.directory.replace(/\/+$/, '').split('/').pop()
      const keep = hud && hud.state === 'sent' && sameDir(hud.dir, ev.directory)
      return {
        state: 'sent', where, dir: ev.directory, text: e.prompt || '', partial: '', replies: [], picked: false,
        earlier: keep ? [...hud.earlier, ...(hud.text ? [{ role: 'user', text: hud.text, time: hud.at }] : []), ...hud.replies] : [],
        cards: [...(keep ? hud.cards || [] : []), card], at: new Date(card.at * 1000).toISOString()
      }
    }
    if (hud) return { ...hud, cards: [...(hud.cards || []), card] }
    return { state: 'notice', where: 'Schedule', dir: null, text: '', partial: '', replies: [], earlier: [], cards: [card] }
  }

  // The agent is still at it: not reached yet, or no reply yet or it last ran a tool, unless its transcript says the
  // turn that took up the prompt has ended (busy false once picked: a turn can end on a tool call).
  function hudThinking (hud) {
    if (hud.state === 'sending') return true
    if (hud.state !== 'sent') return false
    if (hud.picked && hud.busy === false) return false
    const last = hud.replies[hud.replies.length - 1]
    return !last || last.role === 'tool' || last.role === 'user'
  }

  const CARD_LINGER = { set: 6000, cancelled: 5000, rang: 20000, ran: 15000, missed: 15000, refused: 10000 }

  // How long the HUD stays up as it is, in ms (null: until something changes): long enough to read the reply.
  function hudLinger (hud) {
    if (hud.state === 'listening') return null
    const cards = hud.cards || []
    const card = cards.length ? CARD_LINGER[cards[cards.length - 1].event] || 6000 : 0
    if (hud.state === 'notice') return card
    if (hud.state === 'failed') return Math.max(5000, card)
    if (hudThinking(hud)) return 10 * 60 * 1000 // a safety net: the agent never answers, or its transcript can't be read
    const last = [...hud.replies].reverse().find(m => m.role === 'assistant')
    return Math.max(card, Math.min(30000, 4000 + 40 * (last ? last.text.length : 0)))
  }

  // Markdown (what Claude writes) -> a tree of [tag, props, ...children] and strings, for the Agent panel and the HUD.
  // Never HTML: the text stays text. Covers what Claude uses: headings, paragraphs, lists (nested), code
  // blocks, quotes, tables, rules; inline code, bold, italic, strikethrough and http(s)/mailto links.
  const LIST = /^( {0,3})([-*+]|\d{1,9}[.)])( +|$)/
  const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/
  const HEADING = /^ {0,3}(#{1,6})(?:\s+(.*?))?(?:\s+#+)?\s*$/
  const RULE = /^ {0,3}([-*_])( *\1){2,} *$/
  const QUOTE = /^ {0,3}>/
  const TABLE_RULE = /^ *\|? *:?-+:? *(\| *:?-+:? *)*\|? *$/
  const indent = line => line.match(/^ */)[0].length
  const isTable = (line, next) => line.includes('|') && next !== undefined && next.includes('-') && TABLE_RULE.test(next)
  const startsBlock = (line, next) => FENCE.test(line) || HEADING.test(line) || RULE.test(line) || QUOTE.test(line) ||
    LIST.test(line) || isTable(line, next)
  const cells = line => line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '').split(/(?<!\\)\|/).map(c => c.trim())

  function markdown (src) {
    return mdBlocks(String(src).replace(/\r\n?/g, '\n').replace(/\t/g, '    ').split('\n'))
  }

  function mdBlocks (lines) {
    const out = []
    let i = 0
    while (i < lines.length) {
      const line = lines[i]
      let m
      if (!line.trim()) {
        i++
      } else if ((m = FENCE.exec(line))) {
        const code = []
        for (i++; i < lines.length && !lines[i].trim().startsWith(m[1]); i++) code.push(lines[i])
        i++
        out.push(['pre', {}, ['code', m[2] ? { title: m[2] } : {}, code.join('\n')]])
      } else if ((m = HEADING.exec(line))) {
        out.push([`h${m[1].length}`, {}, ...mdInline(m[2] || '')])
        i++
      } else if (RULE.test(line)) {
        out.push(['hr', {}])
        i++
      } else if (QUOTE.test(line)) {
        const quoted = []
        while (i < lines.length && QUOTE.test(lines[i])) quoted.push(lines[i++].replace(/^ {0,3}> ?/, ''))
        out.push(['blockquote', {}, ...mdBlocks(quoted)])
      } else if ((m = LIST.exec(line))) {
        const ordered = /\d/.test(m[2])
        const start = parseInt(m[2], 10)
        const items = []
        while (i < lines.length && (m = LIST.exec(lines[i])) && /\d/.test(m[2]) === ordered) {
          const width = m[3] ? m[0].length : m[0].length + 1
          const body = [lines[i].slice(m[0].length)]
          for (i++; i < lines.length; i++) {
            const l = lines[i]
            if (!l.trim()) { // a blank line ends the item unless what follows is indented under it
              let j = i
              while (j < lines.length && !lines[j].trim()) j++
              if (j === lines.length || indent(lines[j]) < 2) break
              body.push(...lines.slice(i, j))
              i = j - 1
            } else if (indent(l) >= 2 || !startsBlock(l, lines[i + 1])) {
              body.push(l.replace(new RegExp(`^ {0,${width}}`), ''))
            } else {
              break
            }
          }
          const kids = mdBlocks(body)
          // a list item's first paragraph is just its text
          items.push(['li', {}, ...(kids[0] && kids[0][0] === 'p' ? [...kids[0].slice(2), ...kids.slice(1)] : kids)])
          while (i < lines.length && !lines[i].trim()) { // blank lines between items
            if (i + 1 < lines.length && LIST.test(lines[i + 1])) i++
            else break
          }
        }
        out.push(ordered ? ['ol', start !== 1 ? { start } : {}, ...items] : ['ul', {}, ...items])
      } else if (isTable(line, lines[i + 1])) {
        const head = cells(line)
        const rows = []
        for (i += 2; i < lines.length && lines[i].includes('|'); i++) rows.push(cells(lines[i]))
        out.push(['table', {},
          ['thead', {}, ['tr', {}, ...head.map(c => ['th', {}, ...mdInline(c)])]],
          ['tbody', {}, ...rows.map(r => ['tr', {}, ...head.map((_, n) => ['td', {}, ...mdInline(r[n] || '')])])]])
      } else {
        const para = [line.trim()]
        for (i++; i < lines.length && lines[i].trim() && !startsBlock(lines[i], lines[i + 1]); i++) para.push(lines[i].trim())
        out.push(['p', {}, ...mdInline(para.join('\n'))])
      }
    }
    return out
  }

  const INLINE = [
    [/^(`+)([^]*?[^`])\1(?!`)/, m => ['code', {}, m[2].replace(/^ ([^]*) $/, '$1')]],
    [/^\[([^\]]+)\]\(<?([^)\s>]+)>?(?: "[^"]*")?\)/, m => /^(https?:|mailto:)/i.test(m[2])
      ? ['a', { href: m[2], title: m[2] }, ...mdInline(m[1])] : ['span', {}, ...mdInline(m[1])]],
    [/^(\*\*|__)(?=\S)([^]*?\S)\1(?!\w)/, m => ['strong', {}, ...mdInline(m[2])]],
    [/^~~(?=\S)([^]*?\S)~~/, m => ['del', {}, ...mdInline(m[1])]],
    [/^\*(?=[^\s*])([^]*?[^\s*])\*/, m => ['em', {}, ...mdInline(m[1])]],
    [/^\*([^\s*])\*/, m => ['em', {}, m[1]]],
    [/^_(?=\S)([^]*?\S)_(?!\w)/, m => ['em', {}, ...mdInline(m[1])]]
  ]

  function mdInline (s) {
    const out = []
    let text = ''
    for (let i = 0; i < s.length;) {
      const rest = s.slice(i)
      if (rest[0] === '\\' && /[\\`*_[\]()#+\-.!~|>]/.test(rest[1] || '')) {
        text += rest[1]
        i += 2
        continue
      }
      // _ and __ only at the start of a word: snake_case_names stay as they are
      const rule = !(rest[0] === '_' && i > 0 && /\w/.test(s[i - 1])) && INLINE.find(([re]) => re.test(rest))
      if (rule) {
        const m = rule[0].exec(rest)
        if (text) out.push(text)
        text = ''
        out.push(rule[1](m))
        i += m[0].length
      } else {
        text += rest[0]
        i++
      }
    }
    if (text) out.push(text)
    return out
  }

  // A [tag, props, ...children] tree from markdown() -> elements (text only ever becomes text nodes)
  const el = (tag, props = {}, ...kids) => {
    const e = Object.assign(document.createElement(tag), props)
    e.append(...kids)
    return e
  }
  const mdNode = n => typeof n === 'string' ? n : el(n[0], n[1], ...n.slice(2).map(mdNode))

  // One message of an agent-transcript event: {role: "user" | "assistant" | "tool" | "command", text, time}
  const item = m => el('li', { className: m.role, title: m.time ? new Date(m.time).toLocaleString() : '' },
    ...(m.role === 'tool' ? [`⚙ ${m.text}`] : m.role === 'assistant' ? markdown(m.text).map(mdNode) : [m.text]))

  const thinking = () => el('li', { className: 'assistant thinking', title: 'Working…' },
    el('span'), el('span'), el('span'))

  // Messages and schedule cards in time order: a card (at, epoch seconds) goes before the first message after it;
  // messages keep their order, and one without a time stays where it is.
  function merge (messages, cards = []) {
    const out = []
    const rest = [...cards].sort((a, b) => a.at - b.at)
    for (const m of messages) {
      const t = m.time ? Date.parse(m.time) / 1000 : NaN
      while (rest.length && !isNaN(t) && rest[0].at <= t) out.push({ card: rest.shift() })
      out.push(m)
    }
    return [...out, ...rest.map(card => ({ card }))]
  }

  // The conversation as list items, the same in the Agent tab and on the HUD. opts go to scheduleCard.
  const conversation = (messages, cards = [], opts = {}) =>
    merge(messages, cards).map(x => x.card ? scheduleCard(x.card, opts) : item(x))

  // -- the schedule as cards: an entry (schedule.py's fields) and what happened to it

  const KIND = { timer: ['⏱', 'Timer'], alarm: ['⏰', 'Alarm'], action: ['↻', 'Scheduled request'] }
  const STATE = { active: 'set', set: 'set', cancelled: 'cancelled', rang: 'rang', ran: 'ran', missed: 'missed', refused: 'not run' }

  function left (sec) {
    sec = Math.max(0, Math.round(sec))
    const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60
    if (d) return `${d}d ${h}h`
    if (h) return `${h}h ${String(m).padStart(2, '0')}m`
    return `${m}:${String(s).padStart(2, '0')}`
  }
  const clock = epoch => new Date(epoch * 1000).toLocaleTimeString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' })
  const ago = sec => sec < 5400 ? `${Math.max(1, Math.round(sec / 60))} min` : `${Math.round(sec / 3600)} h`

  // A schedule card: {event: a state above ("active": the schedule's own list), entry, at, late, result, text}.
  // opts.active: a Set of the ids still on the schedule (a card for one that's gone has no countdown or Cancel);
  // opts.onCancel(id, title) adds the Cancel button. The countdown (.sched-left, data-due in epoch s) is kept current
  // by tick().
  function scheduleCard (ev, opts = {}) {
    const e = ev.entry || {}
    const [icon, kind] = KIND[e.kind] || ['•', e.kind || 'Schedule']
    const state = ev.event || 'active'
    const pending = state === 'active' || state === 'set' || (e.rule && state !== 'cancelled')
    const live = pending && (!opts.active || opts.active.has(e.id))
    const title = e.label || (e.kind === 'action' ? e.prompt : null) || kind
    const facts = [kind, e.endpoint_name || e.endpoint, e.rule ? `repeats ${e.rule.text || ''}`.trim() : null,
      live ? `next ${clock(e.next_due)}` : null, ev.late >= 60 ? `missed by ${ago(ev.late)}` : null].filter(Boolean)
    const body = [
      el('div', { className: 'sched-head' },
        el('span', { className: 'sched-icon', title: kind }, icon),
        el('span', { className: 'sched-title' }, title),
        el('span', { className: `sched-state ${state}` }, STATE[state] || state)),
      el('div', { className: 'sched-meta' }, facts.join(' · '))
    ]
    if (e.kind === 'action') body.push(el('div', { className: 'sched-prompt' }, `→ ${e.target || '?'}${e.label ? ': ' + (e.prompt || '') : ''}`))
    if (ev.result) body.push(el('div', { className: 'sched-meta' }, ev.result))
    if (live) {
      const count = el('span', { className: 'sched-left', title: clock(e.next_due) }, left(e.next_due - Date.now() / 1000))
      count.dataset.due = String(e.next_due)
      const row = el('div', { className: 'sched-row' }, count)
      if (opts.onCancel) row.append(el('button', { className: 'small danger', type: 'button', onclick: () => opts.onCancel(e.id, title) }, 'Cancel'))
      body.push(row)
    }
    return el('li', { className: `schedule ${state}${live ? ' live' : ''}`, title: ev.text || '' }, ...body)
  }

  // Bring every countdown under root up to now
  function tick (root) {
    for (const n of root.querySelectorAll('.sched-left[data-due]')) n.textContent = left(Number(n.dataset.due) - Date.now() / 1000)
  }

  // A sub-agent of the session (the service's subagents event): the Agent tab's list and the HUD
  function elapsed (ms) {
    const s = Math.max(0, Math.round(ms / 1000))
    if (s < 60) return `${s}s`
    if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
    return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
  }
  function subagent (s) {
    const running = s.status === 'running'
    const start = Date.parse(s.started), took = isNaN(start) ? '' : elapsed((s.ended ? Date.parse(s.ended) : Date.now()) - start)
    const when = isNaN(start) ? '' : ' · ' + new Date(start).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    return el('li', { className: 'subagent' + (running ? '' : ' finished'), title: s.description || '' },
      el('div', { className: 'top' }, el('span', { className: 'dot ' + (running ? 'warn' : s.status === 'completed' ? 'ok' : 'bad') }),
        el('span', {}, s.description || '(no description)')),
      el('div', { className: 'meta' }, `${s.type}${when} · ${running ? 'running ' + took : s.status + ' after ' + took}`),
      el('div', { className: 'doing' }, running ? (s.doing || 'starting…') : s.doing || ''))
  }

  Object.assign(exports, {
    markdown, hudUpdate, hudThinking, hudLinger, item, thinking, merge, conversation, scheduleCard, tick, subagent,
    elapsed, sameDir, left
  })
})(typeof module !== 'undefined' ? module.exports : (window.chat = {}))
