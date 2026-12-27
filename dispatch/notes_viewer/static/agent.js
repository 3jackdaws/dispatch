/* The Agent view: an agent's conversation, its tool calls folded into runs (a Bash call opens to its command and output),
 * a worker's report as a card, and the Sub-agents panel's cards (the session's sub-agents and the dispatch work workers).
 * One view for the phone and the Mac (app.js draws it, from /api/agent and /api/voice/workers), and the facts the HUD's
 * cards say (hud.js). Loads in a page (window.agentView) or in node for the tests (module.exports): the facts and the
 * grouping need no DOM.
 */
(function (exports) {
  'use strict';

  // ---- elements --------------------------------------------------------------------------------------------

  // h('div', {class, onclick, html, any attribute}, ...children): null, false and undefined are left out
  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k === 'html') el.innerHTML = v;
      else el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const c of kids.flat()) {
      if (c == null || c === false) continue;
      el.append(typeof c === 'object' ? c : document.createTextNode(String(c)));
    }
    return el;
  }

  // ---- the facts: what a card says ---------------------------------------------------------------------------

  // "~/notes" and "/Users/me/notes" are the same agent
  const sameDir = (a, b) => {
    const norm = (d) => String(d || '').replace(/^(~|\/Users\/[^/]+)(?=\/|$)/, '').replace(/\/+$/, '');
    return a != null && b != null && norm(a) === norm(b);
  };

  function elapsed(ms) {
    const s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return `${s}s`;
    if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
    return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  }

  const clip = (s, n) => {
    s = String(s || '').replace(/\s+/g, ' ').trim();
    return s.length > n ? s.slice(0, n - 1) + '…' : s;
  };

  // What a sub-agent's card says (now: epoch ms; started and ended are ISO times)
  function subagentFacts(s, now = Date.now()) {
    const running = s.status === 'running';
    const start = Date.parse(s.started);
    const took = isNaN(start) ? '' : elapsed((s.ended ? Date.parse(s.ended) : now) - start);
    const when = isNaN(start) ? '' : ' · ' + new Date(start).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    return {
      kind: 'subagent', running, dot: running ? 'warn' : s.status === 'completed' ? 'ok' : 'bad',
      title: s.description || '(no description)', tip: s.description || '',
      meta: `${s.type}${when} · ${running ? 'running ' + took : s.status + ' after ' + took}`,
      doing: running ? (s.doing || 'starting…') : s.doing || '',
      dismissable: false, // Claude Code's own: they go when its session moves on
    };
  }

  // What a worker's card says: its title (dispatch work --title, or one made from the task), its label, status and age,
  // and its latest activity; a failed one its error. started and ended (the last turn's end) are epoch seconds.
  // Statuses: running (in a turn), idle (done, its session up for follow-ups), failed, cancelled, closed (and done, from
  // before workers had sessions).
  const WORKER_OK = ['idle', 'closed', 'done'];
  // a worker that is no longer working can be dismissed (the X on its card on the HUD's page; not from a phone)
  const WORKER_DISMISSABLE = ['idle', 'done', 'failed', 'cancelled', 'closed'];
  function workerFacts(w, now = Date.now()) {
    const running = w.status === 'running';
    const started = (w.started || 0) * 1000;
    const took = elapsed((w.ended ? w.ended * 1000 : now) - started);
    const state = running ? `running ${took}` : w.status === 'idle' ? `idle, done after ${took}` : `${w.status} after ${took}`;
    const meta = [w.label, state, running ? null : `started ${elapsed(now - started)} ago`,
      w.tells ? `${w.tells} follow-up${w.tells > 1 ? 's' : ''}` : null].filter(Boolean).join(' · ');
    const doing = running ? (w.doing || 'starting…')
      : !WORKER_OK.includes(w.status) && w.error ? clip(w.error, 200)
        : w.delivered === false ? 'report not delivered' : w.doing || '';
    return {
      kind: 'worker', running, dot: running ? 'warn' : WORKER_OK.includes(w.status) ? 'ok' : 'bad',
      title: w.title || w.label || clip(w.prompt, 60) || w.id, tip: w.prompt || '', meta, doing,
      dismissable: WORKER_DISMISSABLE.includes(w.status),
    };
  }

  // The panel's entries: the sub-agents (in the session's order) then the workers, as {kind, entry}
  const entries = (runs = [], workers = []) =>
    [...runs.map((entry) => ({ kind: 'subagent', entry })), ...workers.map((entry) => ({ kind: 'worker', entry }))];

  // How many of them run, for the panel's head
  const runningCount = (runs = [], workers = []) =>
    runs.filter((r) => r.status === 'running').length + workers.filter((w) => w.status === 'running').length;

  // A worker's transcript ({role, text, time} and a Bash call's command, output, error) in the order it is drawn: a
  // tool call in a row with others is one {run: [...]} item, any other message itself
  function grouped(msgs) {
    const out = [];
    for (const m of msgs) {
      const last = out[out.length - 1];
      if (m.role === 'tool' && last && last.run) last.run.push(m);
      else out.push(m.role === 'tool' ? { run: [m] } : m);
    }
    return out;
  }

  // A worker's report as the supervisor pastes it into the agent's session (work.report_text):
  // [from X] [worker <id> "<title>" done|failed[ (follow-up)]] <result> (Task: … Full result: dispatch work show <id>)
  // -> {id, title, status, failed, from, result, text}, or null for any other prompt (agent_view.worker_report)
  const REPORT = /^(?:\[from ([^\]]*)\]\s*)?\[worker (\S+?)(?: "(.*)")? (done|failed)( \(follow-up\))?\]\s*([\s\S]*)$/;
  function workerReport(text) {
    const m = REPORT.exec(String(text || ''));
    if (!m) return null;
    const [, from, id, title, status, followUp, rest] = m;
    const tail = rest.lastIndexOf(' (Task: ');
    return {
      id, title: title || '', from: from || '', status: status === 'failed' ? 'failed' : followUp ? 'follow-up' : 'done',
      failed: status === 'failed', result: (tail >= 0 ? rest.slice(0, tail) : rest).trim(), text: String(text),
    };
  }

  // ---- drawn -------------------------------------------------------------------------------------------------
  // opened: the keys of the tool runs and Bash calls that are open, so a redraw (the transcript is polled) keeps them

  function toggles(key, opened) {
    return (e) => { if (e.target.open) opened.add(key); else opened.delete(key); };
  }

  // A Bash call (it has an output, null until its result is in): its line opens to the command and what it printed
  function toolCall(t, opened) {
    if (!('output' in t)) return h('li', null, t.text);
    const key = t.id || `${t.time}|${t.text}`;
    return h('li', null, h('details', { class: 'tool-call', open: opened.has(key), ontoggle: toggles(key, opened) },
      h('summary', null, t.text), h('div', { class: 'tool-box' },
        t.command ? h('pre', { class: 'tool-command' }, `$ ${t.command}`) : null,
        t.output == null ? h('div', { class: 'tool-pending' }, 'No output yet.')
          : h('pre', { class: `tool-output${t.error ? ' bad' : ''}` }, t.output || '(no output)'))));
  }

  // Tool calls in a row, folded into one line ("3 tool calls · the last one") that opens to the list of them
  function toolRun(run, opened) {
    const key = `run|${run[0].time}|${run[0].text}`;
    return h('details', { class: 'tool-run', open: opened.has(key), ontoggle: toggles(key, opened) },
      h('summary', null, `${run.length} tool call${run.length === 1 ? '' : 's'}`, h('span', { class: 'clip' }, ` · ${run[run.length - 1].text}`)),
      h('ul', null, run.map((t) => toolCall(t, opened))));
  }

  // A worker's report to the agent: one line until tapped, then all of it; its title opens the worker's transcript
  // (workerLink(id) gives the link, or nothing where it can't open)
  function reportNode(t, when, workerLink) {
    const r = t.report;
    const name = r.title || r.id;
    const href = workerLink && workerLink(r.id);
    const title = href
      ? h('a', { class: 'name', href, onclick: (e) => e.stopPropagation() }, name)
      : h('span', { class: 'name' }, name);
    return h('div', { class: 'turn report' },
      h('details', { class: `report-card${r.status === 'failed' ? ' failed' : ''}` },
        h('summary', null,
          h('span', { class: 'pill' }, 'worker'),
          title,
          h('span', { class: `report-status ${r.status === 'failed' ? 'bad' : 'ok'}` }, r.status),
          h('span', { class: 'clip' }, r.result)),
        h('div', { class: 'report-full' }, t.text)),
      when);
  }

  // One turn of a conversation: {role, text, time, tools, calls?, report?}. opts: markdown(text) -> Node, clock(time)
  // -> its stamp, workerLink(id) -> a worker's transcript, opened
  function turnNode(t, opts) {
    const opened = opts.opened || new Set();
    const when = t.time ? h('div', { class: 'stamp' }, opts.clock(t.time)) : null;
    if (t.role === 'user' && t.report) return reportNode(t, when, opts.workerLink);
    if (t.role === 'user') return h('div', { class: 'turn user' }, h('div', { class: 'bubble' }, t.text), when);
    const parts = [];
    if (t.text) parts.push(h('div', { class: 'bubble' }, opts.markdown(t.text)));
    if (t.calls && t.calls.length) parts.push(toolRun(t.calls, opened));
    else if (t.tools) parts.push(h('div', { class: 'tools' }, `ran ${t.tools} tool${t.tools === 1 ? '' : 's'}`));
    if (when) parts.push(when);
    return h('div', { class: 'turn assistant' }, ...parts);
  }

  // A worker's transcript: prompts and replies as a conversation's, its tool calls folded into one line per run
  function workerTurns(msgs, opts) {
    return grouped(msgs).map((m) => m.run ? toolRun(m.run, opts.opened || new Set())
      : turnNode({ role: m.role, text: m.text, time: m.time, tools: 0 }, { ...opts, workerLink: null }));
  }

  // A card from its facts: a dot for its state, its title, a meta line and what it is doing, a dashed border for a
  // worker. open (optional) makes it a button; extra is drawn under it (a sub-agent's report)
  function entryCard(f, open, extra) {
    return h('li', {
      class: `subagent${f.kind === 'worker' ? ' worker' : ''}${f.running ? '' : ' finished'}${open ? ' clickable' : ''}`,
      title: f.tip || null, role: open ? 'button' : null, tabindex: open ? '0' : null, onclick: open || null,
      onkeydown: open ? (e) => { if (e.key === 'Enter') open(e); } : null,
    },
    h('div', { class: 'top' }, h('span', { class: `dot ${f.dot}` }), h('span', { class: 'title' }, f.title),
      f.kind === 'worker' ? h('span', { class: 'tag' }, 'worker') : null),
    h('div', { class: 'meta' }, f.meta),
    f.doing ? h('div', { class: 'doing' }, f.doing) : null,
    extra || null);
  }

  Object.assign(exports, {
    h, sameDir, elapsed, clip, subagentFacts, workerFacts, entries, runningCount, grouped, workerReport,
    toolCall, toolRun, reportNode, turnNode, workerTurns, entryCard, WORKER_OK, WORKER_DISMISSABLE,
  });
})(typeof module !== 'undefined' ? module.exports : (window.agentView = {}));
