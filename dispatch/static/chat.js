// Agent conversations for the web UI's Agent panel and the HUD (from knob-thing's logic.js and conversation.js):
// Claude's Markdown as elements, the chat bubbles (chat.css), and the HUD's state from the service's events.
// Loads in a page (window.chat) or in node for the tests (module.exports).
(function (exports) {
  'use strict'

  // The HUD for dictating to an agent: null (hidden) or {state, where, dir, text, partial, replies, message}.
  // state: "listening" (text: what's said so far, partial: the phrase being spoken), "sending" (submitted, the
  // agent not reached yet), "sent" (replies: the agent's messages since), "failed" (message: why).
  // Each event (voice input's, with errors as "voice-error", and the service's agent-transcript) gives the next one.
  // closed: the HUD that went away a moment ago (hud.js), if any. Woken again for the same agent while it's up or
  // within that moment, the new prompt goes on the end of its conversation (earlier) instead of starting over.
  function hudUpdate (hud, ev, closed = null) {
    const state = hud && hud.state
    const strip = d => d.replace(/\/+$/, '')
    switch (ev.event) {
      case 'voice':
        if (ev.state === 'listening' && ev.agent) {
          const where = strip(ev.agent).split('/').pop() || ev.agent
          if (state === 'listening') return { ...hud, where }
          const before = hud || closed
          const earlier = !before || strip(before.dir) !== strip(ev.agent) ? []
            : before.state === 'listening' ? before.earlier // stopped without sending: only what was sent
              : [...before.earlier, ...(before.text ? [{ role: 'user', text: before.text }] : []), ...before.replies]
          return { state: 'listening', where, dir: ev.agent, text: '', partial: '', replies: [], earlier }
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
      case 'agent-transcript': { // the prompt itself is already on the HUD
        if ((state !== 'sending' && state !== 'sent') || strip(ev.directory) !== strip(hud.dir)) return hud
        const replies = ev.messages.filter(m => m.role === 'assistant' || m.role === 'tool')
        return replies.length ? { ...hud, replies: [...hud.replies, ...replies] } : hud
      }
      case 'voice-error':
        return state === 'sending' ? { ...hud, state: 'failed', message: ev.message } : hud
      default:
        return hud
    }
  }

  // The agent is still at it: not reached yet, no reply yet, or it last ran a tool.
  function hudThinking (hud) {
    const last = hud.replies[hud.replies.length - 1]
    return hud.state === 'sending' || (hud.state === 'sent' && (!last || last.role === 'tool'))
  }

  // How long the HUD stays up as it is, in ms (null: until something changes): long enough to read the reply.
  function hudLinger (hud) {
    if (hud.state === 'listening') return null
    if (hud.state === 'failed') return 5000
    if (hudThinking(hud)) return 10 * 60 * 1000 // in case the agent never answers
    return Math.min(30000, 4000 + 40 * hud.replies[hud.replies.length - 1].text.length)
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

  Object.assign(exports, { markdown, hudUpdate, hudThinking, hudLinger, item, thinking })
})(typeof module !== 'undefined' ? module.exports : (window.chat = {}))
