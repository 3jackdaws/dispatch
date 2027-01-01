// Mock service for screenshots: ?s=<scenario> replays events into the HUD, and the level endpoint answers a voice.
Object.defineProperty(window.screen, "availHeight", { value: 1100 });
(() => {
  const now = Date.now(), iso = ms => new Date(now + ms).toISOString()
  const DIR = '/Users/ian/ai/dispatch'
  const settings = { event: 'settings', channel: 'voice', config: { hud: { enabled: true, height: 80 },
    endpoints: [{ id: 'ep1', name: 'Office' }] } }
  const v = (ev) => ({ channel: 'voice', ...ev })
  const wake = v({ event: 'voice', state: 'listening', agent: '~/ai/dispatch', endpoint: 'ep1' })
  const said = 'Make the HUD look more like the overlay, but keep the tool call lines and the schedule cards'
  const tx = (messages, busy, extra = {}) => v({ event: 'agent-transcript', directory: DIR, session: 's1', messages, busy, ...extra })
  const prompt = { role: 'user', text: said, time: iso(500) }
  const ctx = { role: 'context', text: 'Dispatch: from Office · heard 4c26f5 · 96% agree', time: iso(500) }
  const tools = ['Read dispatch/static/hud.css', 'Grep "sched-" dispatch/static/chat.css', 'Edit dispatch/static/hud.css',
    'Bash pytest tests/test_chat_js.py -q'].map((text, i) => ({ role: 'tool', text, time: iso(1000 + i * 100) }))
  const subs = v({ event: 'subagents', directory: DIR, subagents: [{ id: 'a', description: 'Survey HUD states', type: 'Explore',
    status: 'running', started: iso(-42000), doing: 'Read dispatch/static/chat.js' }] })
  const wks = v({ event: 'workers', directory: DIR, workers: [{ id: 'w1', title: 'Research the overlay', label: 'overlay',
    status: 'running', started: (now - 72000) / 1000, doing: 'WebSearch perplexity overlay' }] })
  const wksDone = v({ event: 'workers', directory: DIR, workers: [{ id: 'w1', title: 'Research the overlay', label: 'overlay',
    status: 'idle', started: (now - 72000) / 1000, ended: (now + 2000) / 1000, doing: 'Found three references' }] })
  const answer = { role: 'assistant', time: iso(48000), text: 'The HUD now uses a slab-and-well layout. I kept the tool lines and the schedule cards.\n\n- **3 files changed:** `hud.css`, `hud.js`, `chat.css`\n- All tests pass\n\n```\n$ pytest tests/test_chat_js.py -q\n41 passed in 2.3s\n```' }
  const card = (event, entry, extra = {}) => ({ channel: 'schedule', event, at: now / 1000, entry, ...extra })
  const tea = { id: 't1', kind: 'timer', label: 'Tea', endpoint_name: 'Kitchen', next_due: now / 1000 }
  const pasta = { id: 't2', kind: 'timer', label: 'Pasta', endpoint_name: 'Kitchen', next_due: now / 1000 + 462 }
  const brief = { id: 'r1', kind: 'action', label: 'Morning brief', prompt: "Summarise today's calendar and mail", target: 'notes',
    endpoint_name: 'Office', rule: { text: 'weekdays 7:30' }, next_due: now / 1000 + 3 * 86400 }
  const S = {
    listening: [wake, v({ event: 'transcript', text: 'Make the HUD look more like the', partial: 'overlay but keep' })],
    countdown: [wake, v({ event: 'transcript', text: said, partial: '' }), v({ event: 'auto-submit', in: 20 })],
    sending: [wake, v({ event: 'submitted', text: said })],
    working: [subs, wks, wake, v({ event: 'submitted', text: said }), v({ event: 'agent', did: 'send' }), tx([prompt, ctx, ...tools], true)],
    thinking: [wake, v({ event: 'submitted', text: said }), v({ event: 'agent', did: 'send' }),
      tx([prompt], true)],
    answer: [wksDone, wake, v({ event: 'submitted', text: said }), v({ event: 'agent', did: 'send' }),
      tx([prompt, ctx, ...tools, { role: 'tool', text: 'Bash git diff --stat', time: iso(2000) }, { role: 'tool', text: 'Read hud.js', time: iso(2100) }, answer], false)],
    report: [wake, v({ event: 'submitted', text: 'what did the worker find' }), v({ event: 'agent', did: 'send' }),
      tx([{ role: 'user', text: 'what did the worker find', time: iso(500) },
        { role: 'user', text: '[worker w1 "Research the overlay" done] Three overlays use a dot meter. (Task: x Full result: dispatch work show w1)', time: iso(800) },
        { role: 'assistant', text: 'It found **three** overlays with a dot meter.', time: iso(900) }], false)],
    failed: [wake, v({ event: 'submitted', text: said }), v({ event: 'error', message: "dispatch's tmux session isn't running." })],
    rang: [card('rang', tea)],
    set: [card('set', pasta)],
    ran: [card('ran', brief)],
    cards: [card('rang', tea), card('set', pasta), card('missed', { ...tea, id: 't3', label: 'Laundry' }, { late: 900 })],
    oncon: [wake, v({ event: 'submitted', text: 'set a pasta timer for 8 minutes' }), v({ event: 'agent', did: 'send' }),
      tx([{ role: 'user', text: 'set a pasta timer for 8 minutes', time: iso(500) }, { role: 'tool', text: 'mcp__schedule__timer_set 8m Pasta', time: iso(700) }], true),
      card('set', pasta, { at: (now + 800) / 1000 }), tx([{ role: 'assistant', text: 'Pasta timer set for 8 minutes.', time: iso(900) }], false)],
    earlier: [wake, v({ event: 'submitted', text: 'what time is it' }), v({ event: 'agent', did: 'send' }),
      tx([{ role: 'user', text: 'what time is it', time: iso(500) }, { role: 'assistant', text: "It's 9:41.", time: iso(700) }], false),
      { channel: 'voice', event: 'voice', state: 'idle' }, wake, v({ event: 'transcript', text: 'and the', partial: 'date' })]
  }
  const name = new URLSearchParams(location.search).get('s') || 'listening'
  window.EventSource = class {
    constructor () {
      const evs = [settings, ...S[name]]
      let i = 0
      const next = () => { if (i < evs.length) { this.onmessage && this.onmessage({ data: JSON.stringify(evs[i++]) }); setTimeout(next, 5) } }
      setTimeout(next, 0)
    }
  }
  let t = 0
  window.fetch = async () => ({ ok: true, json: async () => ({ rms: 0.02 + 0.06 * Math.abs(Math.sin(t++ / 2.3) * Math.sin(t / 5.1)) }) })
  window.__dismiss = () => dismiss()
  // the panel: the native Done button where the page says (menubar.py), a stand-in here
  const done = document.createElement('div')
  done.className = 'mock-done'
  done.textContent = 'Done'
  window.webkit = { messageHandlers: { hud: { postMessage: m => {
    if (!m.show) return done.remove()
    done.style.top = `${(m.done == null ? 36 : m.done) - 10}px`
    document.documentElement.append(done)
  } } } }
})()
// a voice's last few seconds on the meter, as if read all along
window.addEventListener('load', () => setTimeout(() => {
  if (typeof hud === 'undefined' || !hud || hud.state !== 'listening') return
  level(0.7)
}, 300))
