// The HUD's agent conversation (hud.html, hud.js):
// Claude's Markdown as elements, the chat bubbles (chat.css), and the HUD's state from the service's events.
// Loads in a page (window.chat) or in node for the tests (module.exports).
(function (exports) {
  'use strict'

  // "~/notes" and "/Users/me/notes" are the same agent
  const sameDir = (a, b) => {
    const norm = d => String(d || '').replace(/^(~|\/Users\/[^/]+)(?=\/|$)/, '').replace(/\/+$/, '')
    return a != null && b != null && norm(a) === norm(b)
  }

  // Where a prompt came from. Dispatch tells Claude in the UserPromptSubmit hook's context (prompt_meta.py), which the
  // transcript has after the prompt and agent.messages passes on as a "context" message:
  // "Dispatch: from Office · heard 4c26f5 · 94% agree" ("· unchecked": spoken, but Parakeet didn't check it in time).
  // Older prompts had it typed in: "[from Office] what time is it [heard 4c26f5: 94% agree]".
  const CONTEXT = /^Dispatch: from (.+?)(?: · (?:heard [0-9a-f]+ · (\d+)% agree|(unchecked)))?$/
  const FROM = /^\s*\[from ([^\]]+)\]\s*/
  const HEARD = /\s*\[heard (?:[0-9a-f]+: (\d+)% agree|unchecked)\]\s*$/

  // A context line -> {endpoint, agree (percent or null), spoken}, or null
  function promptFrom (line) {
    const m = CONTEXT.exec(String(line || '').trim())
    return m && { endpoint: m[1], agree: m[2] ? Number(m[2]) : null, spoken: !!(m[2] || m[3]) }
  }

  // A prompt's text -> {text: its words, from: promptFrom's or null}, the old inline tags taken off
  function promptTags (text) {
    text = String(text || '')
    const f = FROM.exec(text)
    if (!f) return { text, from: null }
    const rest = text.slice(f[0].length), h = HEARD.exec(rest)
    return {
      text: h ? rest.slice(0, h.index) : rest,
      from: { endpoint: f[1].trim(), agree: h && h[1] ? Number(h[1]) : null, spoken: !!h }
    }
  }

  // Messages with each context message folded into the user message before it (as from), and the old tags taken off
  // user messages; a context message with no user message before it is dropped
  function withFrom (messages) {
    const out = []
    for (const m of messages) {
      if (m.role === 'context') {
        const last = out[out.length - 1], from = promptFrom(m.text)
        if (from && last && last.role === 'user') out[out.length - 1] = { ...last, from }
      } else if (m.role === 'user' && !m.from) {
        const { text, from } = promptTags(m.text)
        out.push(from ? { ...m, text, from } : m)
      } else {
        out.push(m)
      }
    }
    return out
  }

  // The caption under a prompt's bubble: "Office · 96% agree", "Office · unchecked", "Office" (typed on an
  // endpoint's page); "" when Dispatch didn't send it (typed at the keyboard)
  function fromCaption (from) {
    if (!from || !from.endpoint) return ''
    return [from.endpoint, from.agree != null ? `${from.agree}% agree` : from.spoken ? 'unchecked' : null]
      .filter(Boolean).join(' · ')
  }

  // The HUD for dictating to an agent: null (hidden) or {state, where, dir, endpoint, text, partial, sendAt, from,
  // replies, earlier, cards, picked, busy, session, message}. session: the agent's Claude Code session its replies are
  // from; endpoint: the id of the endpoint (room) it's said in, whose voice level the HUD shows; from: where the
  // agent's transcript says the prompt came from (promptFrom).
  // state: "listening" (text: what's said so far, partial: the phrase being spoken, sendAt: when auto-submit sends it,
  // epoch ms, or null), "sending" (submitted, the
  // agent not reached yet), "sent" (replies: the agent's messages since), "failed" (message: why), "notice" (only
  // schedule cards, e.g. a timer that rang). picked: the agent's transcript has had a prompt since it was sent; busy:
  // whether Claude was still in its turn at the last transcript event. cards: schedule events (scheduleCard).
  // Each event (voice input's, with errors as "voice-error", the service's agent-transcript, and the schedule
  // channel's) gives the next one.
  // closed: the HUD that went away a moment ago (hud.js), if any. Woken again for the same agent while it's up or
  // within that moment, the new prompt goes on the end of its conversation (earlier) instead of starting over.
  function hudUpdate (hud, ev, closed = null, now = Date.now()) {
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
          return { state: 'listening', where, dir: ev.agent, endpoint: ev.endpoint || null, text: '', partial: '', replies: [],
            earlier, cards, session: same ? before.session : null, at: new Date(now).toISOString() }
        }
        return state === 'listening' ? null : hud // stopped without sending, or now typing into an app
      case 'transcript':
        return state === 'listening' ? { ...hud, text: ev.text, partial: ev.partial } : hud
      case 'auto-submit': // in: seconds until it's sent by itself, or null: talking stopped that
        return state === 'listening' ? { ...hud, sendIn: ev.in, sendAt: ev.in == null ? null : now + ev.in * 1000 } : hud
      case 'submitted':
        return state === 'listening' ? { ...hud, state: 'sending', text: ev.text, partial: '' } : hud
      case 'agent':
        return state === 'sending' && ev.did === 'send' ? { ...hud, state: 'sent' } : hud
      case 'command':
        return hudCommand(hud, ev, closed)
      case 'agent-transcript': { // what the Agent tab shows from here on, less the prompt the HUD already has
        if ((state !== 'sending' && state !== 'sent') || !sameDir(ev.directory, hud.dir)) return hud
        // The session the Agent tab shows: a reset brings another one (the agent was restarted, or a newer session
        // is followed) with its messages from the start. The HUD takes only those since its prompt, and drops what
        // it had from a session it no longer follows.
        if (ev.reset && hud.session && ev.session !== hud.session) hud = { ...hud, replies: [], earlier: [], picked: false }
        const since = Date.parse(hud.at) - 2000
        const messages = ev.reset ? ev.messages.filter(m => !m.time || !(Date.parse(m.time) < since)) : ev.messages
        let own = !hud.picked && hud.text.trim() // the HUD's prompt, as the transcript has it (older ones with tags)
        let from = hud.from || null, mine = false // mine: the last message was the HUD's prompt
        const replies = messages.filter(m => {
          if (m.role === 'context') { // the prompt's hook context: what the Agent tab captions it with
            if (mine) from = promptFrom(m.text) || from
            mine = false
            return false
          }
          mine = false
          if (m.role !== 'user' || !own || !promptTags(m.text.trim()).text.trim().endsWith(own)) return true
          own = null
          mine = true
          return false
        })
        const picked = !!(hud.picked || own === null || messages.some(m => m.role === 'user'))
        return { ...hud, replies: [...hud.replies, ...replies], picked, busy: ev.busy == null ? hud.busy : ev.busy,
          session: ev.session || hud.session, from }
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
        session: keep ? hud.session : null,
        earlier: keep ? [...hud.earlier, ...(hud.text ? [{ role: 'user', text: hud.text, time: hud.at }] : []), ...hud.replies] : [],
        cards: [...(keep ? hud.cards || [] : []), card], at: new Date(card.at * 1000).toISOString()
      }
    }
    if (hud) return { ...hud, cards: [...(hud.cards || []), card] }
    return { state: 'notice', where: 'Schedule', dir: null, text: '', partial: '', replies: [], earlier: [], cards: [card] }
  }

  // A session command's event (voice/session_commands.py: "clear context", "switch to sonnet"; running, waiting, done or
  // failed): the prompt being said on its endpoint turns out to be one, so the HUD becomes the command's (state
  // "command", command: the event), and follows it by its id. Over a conversation that's still going, or a prompt being
  // said elsewhere, it is a card in it instead.
  function hudCommand (hud, ev, closed = null) {
    const mine = c => c.event === 'command' && c.id === ev.id
    if (hud && hud.state === 'command' && hud.command.id === ev.id) return { ...hud, command: ev, earlier: commandEarlier(hud.earlier, ev) }
    if (hud && (hud.cards || []).some(mine)) return { ...hud, cards: hud.cards.map(c => mine(c) ? ev : c) }
    // (step 0 is the command being said just now; a later step while listening is of one said before)
    const going = hud && (hudThinking(hud) || (hud.state === 'listening' && (ev.step > 0 || hud.endpoint !== (ev.endpoint || null))))
    if (going) return { ...hud, cards: [...(hud.cards || []), ev] }
    const before = hud || closed, same = before && sameDir(before.dir, ev.directory)
    const earlier = !same ? [] : [...before.earlier, ...(before.state === 'sent' && before.text
      ? [{ role: 'user', text: before.text, time: before.at }, ...before.replies] : [])]
    return {
      state: 'command', command: ev, where: ev.directory.replace(/\/+$/, '').split('/').pop() || ev.directory, dir: ev.directory,
      endpoint: ev.endpoint || null, text: '', partial: '', replies: [], earlier: commandEarlier(earlier, ev), cards: [],
      session: same ? before.session : null, at: new Date(ev.at * 1000).toISOString()
    }
  }
  // A cleared or new session has nothing earlier
  const commandEarlier = (earlier, ev) => ev.state === 'done' && (ev.command === 'clear' || ev.command === 'new') ? [] : earlier

  // The agent is still at it: not reached yet, or no reply yet or it last ran a tool, unless its transcript says the
  // turn that took up the prompt has ended (busy false once picked: a turn can end on a tool call).
  function hudThinking (hud) {
    if (hud.state === 'sending') return true
    if (hud.state !== 'sent') return false
    if (hud.picked && hud.busy === false) return false
    const last = hud.replies[hud.replies.length - 1]
    return !last || last.role === 'tool' || last.role === 'user'
  }

  const COMMAND_LINGER = { done: 8000, failed: 15000 }
  const CARD_LINGER = { set: 6000, cancelled: 5000, rang: 20000, ran: 15000, missed: 15000, refused: 10000 }

  // How long the HUD stays up as it is, in ms (null: until something changes): long enough to read the reply.
  function hudLinger (hud) {
    if (hud.state === 'listening') return null
    if (hud.state === 'command') return COMMAND_LINGER[hud.command.state] || 10 * 60 * 1000 // (a safety net: no outcome came)
    const cards = hud.cards || []
    const card = cards.length ? CARD_LINGER[cards[cards.length - 1].event] || 6000 : 0
    if (hud.state === 'notice') return card
    if (hud.state === 'failed') return Math.max(5000, card)
    if (hudThinking(hud)) return 10 * 60 * 1000 // a safety net: the agent never answers, or its transcript can't be read
    const last = [...hud.replies].reverse().find(m => m.role === 'assistant')
    return Math.max(card, Math.min(30000, 4000 + 40 * (last ? last.text.length : 0)))
  }

  // -- how the HUD draws it (hud.js): a well with the prompt in it, a status row under it, the steps as icon tiles

  // The well's icon and tone and the status row under it: {icon, tone ("ok", "bad" or ""), live ("wave": the voice
  // level, "spin": working, "ok": a check, "" none), lead (in bold), parts (after it)}. lead null: no status row (a
  // notice, whose cards say it). opts: now (epoch ms), place (the endpoint's name), workers (how many it shows).
  function hudBar (hud, opts = {}) {
    const now = opts.now == null ? Date.now() : opts.now, at = Date.parse(hud.at)
    const bar = (icon, lead, parts = [], more = {}) => ({ icon, tone: '', live: '', lead, parts: parts.filter(Boolean), ...more })
    if (hud.state === 'listening') {
      if (hud.sendAt == null) return bar('mic', 'Listening', [`to ${hud.where}`, opts.place && `${opts.place} mic`], { live: 'wave' })
      return bar('mic', `Sending in ${(Math.max(0, hud.sendAt - now) / 1000).toFixed(1)}s`, [`to ${hud.where}`, 'keep talking to add more'])
    }
    if (hud.state === 'command') {
      const c = hud.command, busy = c.state === 'running' || c.state === 'waiting', failed = c.state === 'failed'
      return bar('command', failed ? 'Command failed' : busy ? 'Session command' : 'Command done',
        failed ? [c.detail] : [c.detail || (c.said && `“${c.said}”`), hud.where, opts.place],
        { tone: failed ? 'bad' : busy ? '' : 'ok', live: failed ? '' : busy ? 'spin' : 'ok' })
    }
    if (hud.state === 'sending') return bar('go', 'Sending', [`to ${hud.where}`, opts.place], { live: 'spin' })
    if (hud.state === 'failed') return bar('x', 'Not sent', [hud.message], { tone: 'bad' })
    if (hud.state === 'notice') {
      const cards = hud.cards || [], card = cards[cards.length - 1] || {}
      return bar(cardIcon(card), null, [], { tone: cardTone(card) })
    }
    const caption = fromCaption(hud.from) || opts.place
    if (hudThinking(hud)) {
      return bar('go', `${hud.where} is working`, [caption, isNaN(at) ? null : left(Math.max(0, now - at) / 1000)], { live: 'spin' })
    }
    const n = hud.replies.filter(m => m.role === 'tool').length, w = opts.workers || 0
    const counts = [n ? `${n} step${n === 1 ? '' : 's'}` : null, w ? `${w} worker${w === 1 ? '' : 's'}` : null].filter(Boolean).join(' · ')
    const last = hud.replies[hud.replies.length - 1], end = last && last.time ? Date.parse(last.time) : NaN
    return bar('go', 'Done', [caption, counts, isNaN(end) || isNaN(at) || end < at ? null : elapsed(end - at)], { tone: 'ok', live: 'ok' })
  }

  // A schedule card's icon (hud.html's symbols) and tone ("ok": it rang or ran, "bad": missed or not run, "off":
  // cancelled, "": set)
  const cardIcon = ev => ({ action: 'repeat', alarm: 'alarm' }[(ev.entry || {}).kind] || 'timer')
  const cardTone = ev => ({ rang: 'ok', ran: 'ok', missed: 'bad', refused: 'bad', cancelled: 'off' }[ev.event] || '')

  // A tool call's icon by the tool's name (its message's first word)
  const TOOL_ICONS = [[/^(Read|NotebookRead)$/, 'doc'], [/^(Grep|Glob|LS|ToolSearch)$/, 'find'],
    [/^(Edit|MultiEdit|Write|NotebookEdit)$/, 'pen'], [/^(Bash|BashOutput|KillShell|Monitor)$/, 'term'],
    [/^(WebSearch|WebFetch)$/, 'globe'], [/^(Task|Agent|SendMessage)$/, 'agent'], [/^(TodoWrite|TaskCreate|TaskUpdate)$/, 'list']]
  const toolIcon = text => {
    const name = String(text || '').split(/\s/)[0]
    return (TOOL_ICONS.find(([re]) => re.test(name)) || [null, 'tool'])[1]
  }

  // The HUD's messages (merged with cards) with the tool calls as steps: a run of them that the agent has moved on
  // from (a reply or a prompt after it) folds into one {fold: [the calls]}; the run it's still in stays, one per call.
  function hudSteps (xs) {
    const out = []
    for (let i = 0; i < xs.length; i++) {
      if (xs[i].role !== 'tool') { out.push(xs[i]); continue }
      const run = [xs[i]]
      while (i + 1 < xs.length && xs[i + 1].role === 'tool') run.push(xs[++i])
      const after = xs.slice(i + 1).find(x => !x.card)
      if (after && run.length > 1) out.push({ fold: run })
      else out.push(...run)
    }
    return out
  }

  // The earlier prompts and replies as the one-liners above the well, the last n: [{who, text}] (a worker's report as
  // "worker"; tool calls left out)
  function hudEarlier (earlier, where, n = 4) {
    const plain = s => String(s || '').replace(/[`*_#>]+/g, '').replace(/\s+/g, ' ').trim()
    return earlier.map(m => {
      if (m.role === 'assistant') return { who: where, text: plain(m.text) }
      if (m.role !== 'user') return null
      const r = workerReport(m.text)
      return r ? { who: 'worker', text: `${r.title || r.id} ${r.status}` } : { who: 'You', text: plain(promptTags(m.text).text) }
    }).filter(x => x && x.text).slice(-n)
  }

  // A microphone's level (rms, 0 to 1) as the HUD shows it, 0 to 1: -52 dB (a quiet room) to -16 dB (speaking up)
  const meterLevel = rms => rms > 0 ? Math.min(1, Math.max(0, (20 * Math.log10(rms) + 52) / 36)) : 0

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
  // a table cell's text may break after : / _ . @ (a name like browser:phone or a path), not mid-word, so a wide table
  // still fits a narrow column
  const SOFT = /(?<=[:/_.@])(?=[\w~])/
  const softBreaks = nodes => nodes.flatMap(n => typeof n === 'string'
    ? n.split(SOFT).flatMap((part, k) => k ? [['wbr', {}], part] : [part])
    : [[n[0], n[1], ...softBreaks(n.slice(2))]])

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
          ['thead', {}, ['tr', {}, ...head.map(c => ['th', {}, ...softBreaks(mdInline(c))])]],
          ['tbody', {}, ...rows.map(r => ['tr', {}, ...head.map((_, n) => ['td', {}, ...softBreaks(mdInline(r[n] || ''))])])]])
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

  // A Bash call (agent.messages gives it an output: null until its result is in) as a line that opens to its command
  // and what it printed; any other tool call as item() has it. opened: the keys of the open ones, kept across redraws.
  function toolCall (m, opened) {
    if (!('output' in m)) return item(m)
    const key = m.id || `${m.time}|${m.text}`
    const out = m.output == null ? el('div', { className: 'tool-pending' }, 'No output yet.')
      : el('pre', { className: 'tool-output' + (m.error ? ' bad' : '') }, m.output || '(no output)')
    const details = el('details', { className: 'tool-call', open: opened.has(key) }, el('summary', {}, `⚙ ${m.text}`),
      el('div', { className: 'tool-box' }, ...(m.command ? [el('pre', { className: 'tool-command' }, `$ ${m.command}`)] : []), out))
    details.ontoggle = () => { if (details.open) opened.add(key); else opened.delete(key) }
    return el('li', { className: 'tool', title: m.time ? new Date(m.time).toLocaleString() : '' }, details)
  }

  // Tool calls in a row, folded into one line ("3 tool calls · the last one") that opens to the list of them
  function toolRun (run, opened) {
    const key = `run|${run[0].time}|${run[0].text}`, n = run.length
    const details = el('details', { className: 'tool-run', open: opened.has(key) },
      el('summary', {}, `⚙ ${n} tool call${n === 1 ? '' : 's'}`, el('span', { className: 'clip' }, ` · ${run[n - 1].text}`)),
      el('ol', { className: 'tool-list' }, ...run.map(m => toolCall(m, opened))))
    details.ontoggle = () => { if (details.open) opened.add(key); else opened.delete(key) }
    return el('li', { className: 'tool-run' }, details)
  }

  // A transcript event's outputs ({id, output, error}: Bash calls sent before, whose result has come since) filled
  // into its messages; the messages unchanged when there are none
  function withOutputs (messages, outputs) {
    if (!outputs || !outputs.length) return messages
    const got = new Map(outputs.map(o => [o.id, o]))
    return messages.map(m => m.id && got.has(m.id) ? { ...m, output: got.get(m.id).output, error: got.get(m.id).error } : m)
  }

  // What of a conversation is drawn: its length and how many Bash calls have their output (they fill in later)
  const drawnKey = messages => `${messages.length}:${messages.filter(m => m.output != null).length}`

  // A worker's report as the supervisor pastes it into the agent's session (work.report_text):
  // [from X] [worker <id> "<title>" done|failed[ (follow-up)]] <result> (Task: … Full result: dispatch work show <id>)
  // -> {id, title, status: 'done' | 'failed' | 'follow-up', failed, from, result, text}, or null for any other prompt
  const REPORT = /^(?:\[from ([^\]]*)\]\s*)?\[worker (\S+?)(?: "(.*)")? (done|failed)( \(follow-up\))?\]\s*([\s\S]*)$/
  function workerReport (text) {
    const m = REPORT.exec(String(text || ''))
    if (!m) return null
    const [, from, id, title, status, followUp, rest] = m
    const tail = rest.lastIndexOf(' (Task: ')
    return {
      id, title: title || '', from: from || '', status: status === 'failed' ? 'failed' : followUp ? 'follow-up' : 'done',
      failed: status === 'failed', result: (tail >= 0 ? rest.slice(0, tail) : rest).trim(), text: String(text)
    }
  }

  // A report as a compact card, collapsed to one line (the worker tag, title, status and the result's start); a click
  // shows all of it. openWorker(report), when given (the Agent tab, not the HUD), makes the title open the worker's
  // transcript.
  function reportCard (m, r, openWorker) {
    const title = el(openWorker ? 'button' : 'span', { className: 'title' }, r.title || r.id)
    if (openWorker) {
      title.type = 'button'
      title.title = 'Open the worker’s transcript'
      title.onclick = e => { e.preventDefault(); e.stopPropagation(); openWorker(r) }
    }
    const details = el('details', {},
      el('summary', {}, el('span', { className: 'tag' }, 'worker'), title,
        el('span', { className: 'status ' + (r.failed ? 'bad' : 'ok') }, r.status),
        el('span', { className: 'clip' }, clip(r.result, 160))),
      el('div', { className: 'full' }, r.text))
    return el('li', { className: 'report' + (r.failed ? ' failed' : ''), title: m.time ? new Date(m.time).toLocaleString() : '' },
      details)
  }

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

  // One message as its list item: a worker's report (a user prompt) as its card, the rest as item() does.
  // opts.openWorker(report) makes a report's title open that worker.
  const message = (m, opts = {}) => {
    const r = m.role === 'user' && workerReport(m.text)
    return r ? reportCard(m, r, opts.openWorker) : item(m)
  }

  // The conversation as list items, the same in the Agent tab and on the HUD: a prompt Dispatch sent has a caption
  // under its bubble saying where it came from (fromCaption). opts go to scheduleCard and message; with opts.opened (a
  // Set: the Agent tab, not the HUD), tool calls in a row fold into one toolRun, and that Set keeps what's open.
  function conversation (messages, cards = [], opts = {}) {
    const xs = merge(withFrom(messages), cards), out = []
    for (let i = 0; i < xs.length; i++) {
      const x = xs[i]
      if (x.card) { out.push(scheduleCard(x.card, opts)); continue }
      if (x.role === 'tool' && opts.opened) {
        const run = [x]
        while (i + 1 < xs.length && !xs[i + 1].card && xs[i + 1].role === 'tool') run.push(xs[++i])
        out.push(toolRun(run, opts.opened))
        continue
      }
      const caption = x.role === 'user' && !workerReport(x.text) && fromCaption(x.from) // a report's card has none
      out.push(message(x, opts))
      if (caption) out.push(el('li', { className: 'from' }, caption))
    }
    return out
  }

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

  // -- the sub-agents of the session (the service's subagents event) and the workers reporting to it (dispatch work,
  // the workers event): the Agent tab's list and, while they matter to it, the HUD. Both draw the same card: a dot for
  // the status, the title, a meta line, and what it's doing (the last tool call or text).

  function elapsed (ms) {
    const s = Math.max(0, Math.round(ms / 1000))
    if (s < 60) return `${s}s`
    if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
    return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
  }
  const clip = (s, n) => {
    s = String(s || '').replace(/\s+/g, ' ').trim()
    return s.length > n ? s.slice(0, n - 1) + '…' : s
  }

  // What a sub-agent's card says (now: epoch ms)
  function subagentFacts (s, now = Date.now()) {
    const running = s.status === 'running'
    const start = Date.parse(s.started), took = isNaN(start) ? '' : elapsed((s.ended ? Date.parse(s.ended) : now) - start)
    const when = isNaN(start) ? '' : ' · ' + new Date(start).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    return {
      kind: 'subagent', running, dot: running ? 'warn' : s.status === 'completed' ? 'ok' : 'bad',
      title: s.description || '(no description)', tip: s.description || '',
      meta: `${s.type}${when} · ${running ? 'running ' + took : s.status + ' after ' + took}`,
      doing: running ? (s.doing || 'starting…') : s.doing || '',
      dismissable: false // Claude Code's own: they go when its session moves on
    }
  }

  // What a worker's card says: its title (dispatch work --title, or one made from the task), its label, status and
  // age, and its latest activity; a failed one its error. started and ended (the last turn's end) are epoch seconds.
  // Statuses: running (in a turn), idle (done, its session up for follow-ups), failed, cancelled, closed (and done,
  // from before workers had sessions).
  const WORKER_OK = ['idle', 'closed', 'done']
  // A worker that is no longer working can be dismissed (the X on its card, POST /v1/workers/{id}/dismiss)
  const WORKER_DISMISSABLE = ['idle', 'done', 'failed', 'cancelled', 'closed']
  function workerFacts (w, now = Date.now()) {
    const running = w.status === 'running'
    const started = (w.started || 0) * 1000, took = elapsed((w.ended ? w.ended * 1000 : now) - started)
    const state = running ? `running ${took}` : w.status === 'idle' ? `idle, done after ${took}` : `${w.status} after ${took}`
    const meta = [w.label, state, running ? null : `started ${elapsed(now - started)} ago`,
      w.tells ? `${w.tells} follow-up${w.tells > 1 ? 's' : ''}` : null].filter(Boolean).join(' · ')
    const doing = running ? (w.doing || 'starting…')
      : !WORKER_OK.includes(w.status) && w.error ? clip(w.error, 200)
        : w.delivered === false ? 'report not delivered' : w.doing || ''
    return {
      kind: 'worker', running, dot: running ? 'warn' : WORKER_OK.includes(w.status) ? 'ok' : 'bad',
      title: w.title || w.label || clip(w.prompt, 60), tip: w.prompt || '', meta, doing,
      dismissable: WORKER_DISMISSABLE.includes(w.status)
    }
  }

  // A card from its facts (the HUD's: it takes no clicks)
  function entryCard (f) {
    return el('li', { className: `subagent${f.kind === 'worker' ? ' worker' : ''}${f.running ? '' : ' finished'}`, title: f.tip },
      el('div', { className: 'top' }, el('span', { className: 'dot ' + f.dot }), el('span', { className: 'title' }, f.title),
        ...(f.kind === 'worker' ? [el('span', { className: 'tag' }, 'worker')] : [])),
      el('div', { className: 'meta' }, f.meta),
      el('div', { className: 'doing' }, f.doing))
  }

  // The sub-agents (in the session's order) then the workers, as {kind, entry}
  const agentEntries = (runs = [], workers = []) =>
    [...runs.map(entry => ({ kind: 'subagent', entry })), ...workers.map(entry => ({ kind: 'worker', entry }))]

  // What of them the HUD shows under its conversation: while the agent works, its running sub-agents; and while the
  // conversation is up (a prompt sent), the workers that are running or finished since it started.
  function hudEntries (hud, runs = [], workers = []) {
    if (!hud || (hud.state !== 'sending' && hud.state !== 'sent')) return []
    const since = Date.parse(hud.at) / 1000
    return agentEntries(hudThinking(hud) ? runs.filter(r => r.status === 'running') : [],
      workers.filter(w => w.status === 'running' || w.ended >= since))
  }

  // The list items for entries
  const entryItems = entries => entries.map(({ kind, entry }) =>
    entryCard(kind === 'worker' ? workerFacts(entry) : subagentFacts(entry)))

  Object.assign(exports, {
    markdown, hudUpdate, hudThinking, hudLinger, item, toolCall, toolRun, withOutputs, drawnKey, workerReport, reportCard, message, thinking, merge, conversation,
    promptFrom, promptTags, withFrom, fromCaption,
    scheduleCard, tick, subagentFacts, workerFacts, agentEntries, hudEntries, entryItems,
    elapsed, sameDir, left, hudBar, cardIcon, cardTone, toolIcon, hudSteps, hudEarlier, meterLevel
  })
})(typeof module !== 'undefined' ? module.exports : (window.chat = {}))
