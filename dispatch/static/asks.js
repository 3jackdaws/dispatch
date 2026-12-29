// The cards for what a Claude Code session asks (dispatch/asks.py): a permission, a question with choices, or one that only the
// Mac's screen can take. Shared by the companion site's Agent page and the HUD, which serve this file each (asks.css too).
//
// A card is made once and stays the same element while its question is open, so a poll doesn't take away a half-made choice, the
// keyboard's focus or a button that is held down. It starts small: one line of the command, no descriptions; "more" shows the rest.
// Allowing is deliberate: the whole command has to be on the card, then the button is held for HOLD_MS. A screen reader or a keyboard
// can't hold it, so they have a button of their own (hidden until it has the focus), pressed twice.
(function (exports) {
  'use strict'
  const HOLD_MS = 1000
  const SETTLE_MS = 600 // a card ignores presses this long after it appeared: the tap was meant for what was there before
  const AGAIN_MS = [700, 10000] // the second press counts from, and until, this long after the first
  const OTHER_MAX = 2000

  const label = ask => {
    const who = ask.worker ? `${ask.worker.title.replace(/ worker$/i, '')} worker ` : ''
    const what = { permission: 'needs your permission', question: 'has a question', mac: 'needs an answer' }[ask.kind]
    return who ? who[0].toUpperCase() + who.slice(1) + what : what[0].toUpperCase() + what.slice(1)
  }
  const title = ask => ask.kind === 'permission' ? ask.title : ask.kind === 'mac' ? 'Answer on the Mac'
    : ask.questions.length === 1 ? ask.questions[0].question : `${ask.questions.length} questions`
  const firstLine = text => String(text).split('\n').find(l => l.trim()) || ''

  // The answers given so far -> what the server takes, or null while a question has none. picks: per question a set of labels, others:
  // per question the user's own words (they go before the picks)
  function answers (ask, picks, others) {
    const out = {}
    for (const [i, q] of ask.questions.entries()) {
      const own = (others[i] || '').trim(), got = q.options.map(o => o.label).filter(l => picks[i].has(l))
      if (own) out[q.question] = { other: own }
      else if (!got.length) return null
      else out[q.question] = q.multi ? got : got[0]
    }
    return { answers: out }
  }

  function el (tag, props, ...kids) {
    const e = document.createElement(tag)
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue
      if (k.startsWith('on')) e.addEventListener(k.slice(2), v)
      else e.setAttribute(k, v === true ? '' : v)
    }
    e.append(...kids.flat().filter(k => k != null && k !== false))
    return e
  }

  // One question's card. opts: icon(name) -> a node ("ask", "worker" or "alert"), send(id, answer) -> a promise (rejected: an Error
  // whose message is shown), gone(): it was answered
  function card (ask, opts) {
    const born = Date.now()
    const ready = () => Date.now() - born > SETTLE_MS && !busy
    let busy = false
    const say = el('p', { class: 'ask-say', role: 'status' })
    const root = el('div', { class: `turn report ask ${ask.kind}`, 'data-ask': ask.id, role: 'group', 'aria-label': `${label(ask)}: ${title(ask)}` })
    const box = el('div', { class: 'report-card' })
    root.append(box)
    const main = el('span', { class: 'rmain' }, el('span', { class: 'rlabel' }, label(ask)), el('span', { class: 'name' }, title(ask)))
    const acts = el('div', { class: 'ask-acts' })
    box.append(el('div', { class: 'rhead' }, el('span', { class: 'tile wk need' }, opts.icon(ask.worker ? 'worker' : ask.kind === 'question' ? 'ask' : 'alert')),
      main, acts))
    async function send (given) {
      if (busy) return
      busy = true
      root.classList.add('busy')
      say.textContent = ''
      try {
        await opts.send(ask.id, given)
        root.remove()
        if (opts.gone) opts.gone(ask.id)
      } catch (e) {
        say.textContent = e.message
        root.classList.remove('busy')
        busy = false
      }
    }
    if (ask.kind === 'permission') permission()
    else if (ask.kind === 'question') question()
    else if (ask.why) main.append(el('span', { class: 'rabout' }, ask.why))
    box.append(say)
    return root

    function permission () {
      const lines = ask.detail.trim().split('\n').length, moreText = lines > 1 ? `all ${lines} lines` : 'more'
      const line = el('code', {}, firstLine(ask.detail)), more = el('span', { class: 'ask-more' }, moreText)
      const cut = el('button', { type: 'button', class: 'ask-cut', 'aria-expanded': 'false', onclick: () => open(!root.classList.contains('open')) }, line, more)
      const full = el('pre', { class: 'ask-full', tabindex: '0' }, ask.detail)
      main.append(cut)
      box.append(full)
      // whether all of it is to be seen: it is on one line that fits, or it was opened
      const seen = () => root.classList.contains('open') || (!ask.detail.trim().includes('\n') && line.scrollWidth <= line.clientWidth + 1 && line.clientWidth > 0)
      const hold = el('button', { type: 'button', class: 'ask-btn hold', tabindex: '-1', 'aria-hidden': 'true' }, '')
      const press = el('button', { type: 'button', class: 'ask-btn press' }, 'Allow with two presses')
      const show = () => {
        const all = seen()
        root.classList.toggle('fits', all && !root.classList.contains('open'))
        hold.textContent = all ? 'Hold to allow' : 'Show all'
      }
      function open (on) {
        root.classList.toggle('open', on)
        cut.setAttribute('aria-expanded', String(on))
        more.textContent = on ? 'less' : moreText
        disarm()
        show()
        if (on && opts.grew) opts.grew(root)
      }
      let timer = null, armed = 0
      const up = () => { clearTimeout(timer); timer = null; hold.classList.remove('down') }
      hold.addEventListener('pointerdown', e => {
        if (e.button || !e.isPrimary || !ready()) return
        if (!seen()) return
        hold.classList.add('down')
        timer = setTimeout(() => { up(); if (seen()) send({ allow: true }) }, HOLD_MS)
      })
      for (const x of ['pointerup', 'pointerleave', 'pointercancel']) hold.addEventListener(x, up)
      hold.addEventListener('contextmenu', e => e.preventDefault()) // a long press on a phone
      hold.addEventListener('click', () => { if (!seen()) open(true); else if (!busy) say.textContent = 'Keep it held down to allow.' })
      function disarm () { armed = 0; press.classList.remove('armed'); press.textContent = 'Allow with two presses' }
      press.addEventListener('keydown', e => { if (e.repeat && (e.key === 'Enter' || e.key === ' ')) e.preventDefault() }) // one press each
      press.addEventListener('blur', disarm)
      press.addEventListener('click', () => {
        if (!ready()) return
        const since = Date.now() - armed
        if (!seen()) { open(true); say.textContent = `All of it is shown: ${ask.detail.slice(0, 400)}`; return }
        if (armed && since < AGAIN_MS[0]) return
        if (armed && since <= AGAIN_MS[1]) return send({ allow: true })
        armed = Date.now()
        press.classList.add('armed')
        press.textContent = 'Press again to allow'
        say.textContent = 'Press again to allow.'
      })
      acts.append(el('button', { type: 'button', class: 'ask-btn', onclick: () => ready() && send({ allow: false }) }, 'Deny'))
      if (ask.whole) acts.append(hold, press)
      else main.append(el('span', { class: 'rabout' }, 'It is too long to show whole: allow it on the Mac.'))
      if (typeof ResizeObserver !== 'undefined') new ResizeObserver(show).observe(line)
      show()
    }

    function question () {
      const qs = ask.questions, picks = qs.map(() => new Set()), others = qs.map(() => '')
      const direct = qs.length === 1 && !qs[0].multi // a tap on a choice is the answer
      const go = el('button', { type: 'button', class: 'ask-btn go', disabled: true, onclick: () => { const a = answers(ask, picks, others); if (a && ready()) send(a) } }, 'Send')
      const update = () => { go.disabled = !answers(ask, picks, others) }
      const body = el('div', { class: 'ask-body' }, qs.map((q, i) => {
        const btns = q.options.map(o => el('button', { type: 'button', class: 'ask-btn choice', 'aria-pressed': direct ? null : 'false', onclick: () => {
          if (!ready()) return
          if (direct) return send({ answers: { [q.question]: o.label } })
          const on = !picks[i].has(o.label)
          if (!q.multi) picks[i].clear()
          picks[i][on ? 'add' : 'delete'](o.label)
          if (on) { others[i] = ''; own.value = ''; own.hidden = true }
          btns.forEach((b, n) => b.setAttribute('aria-pressed', String(picks[i].has(q.options[n].label))))
          update()
        } }, el('span', {}, o.label), o.description ? el('small', {}, o.description) : null))
        const own = el('input', { type: 'text', class: 'ask-own', hidden: true, maxlength: OTHER_MAX, 'aria-label': `Your own answer: ${q.question}`, placeholder: 'Your answer',
          oninput: () => {
            others[i] = own.value
            if (own.value.trim()) { picks[i].clear(); if (!direct) btns.forEach(b => b.setAttribute('aria-pressed', 'false')) }
            update()
          },
          onkeydown: e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); go.click() } } })
        const other = opts.type === false ? null : el('button', { type: 'button', class: 'ask-btn quiet', onclick: () => {
          own.hidden = false
          if (direct) go.hidden = false
          own.focus()
        } }, 'Other…')
        return el('div', { class: 'ask-q', role: 'group', 'aria-label': q.question },
          qs.length > 1 ? el('p', {}, q.question) : null, q.multi ? el('p', { class: 'ask-hint' }, 'Choose one or more') : null,
          el('div', { class: 'ask-choices' }, btns, other), own)
      }))
      go.hidden = direct
      body.append(go)
      if (qs.some(q => q.options.some(o => o.description))) {
        const more = el('button', { type: 'button', class: 'ask-cut', 'aria-expanded': 'false', onclick: () => {
          const on = root.classList.toggle('open')
          more.setAttribute('aria-expanded', String(on))
          more.firstChild.textContent = on ? 'less' : 'more'
          if (on && opts.grew) opts.grew(root)
        } }, el('span', { class: 'ask-more' }, 'more'))
        main.append(more)
      }
      acts.remove()
      box.append(body)
    }
  }

  // Have the element show these questions: a card each, the ones there were as they are
  function show (box, asks, opts) {
    const there = new Map([...box.children].map(c => [c.dataset.ask, c]))
    const want = new Set(asks.map(a => a.id))
    for (const [id, c] of there) if (!want.has(id)) c.remove()
    for (const a of asks) if (!there.has(a.id)) box.append(card(a, opts))
  }

  Object.assign(exports, { HOLD_MS, label, title, answers, card, show })
})(typeof module !== 'undefined' ? module.exports : (window.asks = {}))
