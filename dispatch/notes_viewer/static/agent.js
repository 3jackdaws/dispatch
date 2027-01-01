/* The Agent view: an agent's conversation, its tool calls as steps with a tile each (a long run folded, a Bash call opens
 * to its command and output), a worker's report as a card, and the Sub-agents panel's cards (the session's sub-agents
 * and the dispatch work workers).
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
  // a worker that is no longer working can be dismissed (the X on its card on the HUD's page; on a phone a swipe too)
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
      ...(w.needs ? { needs: true } : {}), // it asks something (asks.js)
    };
  }

  // How many of the sub-agents and the workers run, for the panel's head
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
  // -> {id, title, status, failed, from, result, text}, or null for any other prompt (pasted.split)
  const REPORT = /^(?:\[from ([^\]]*)\]\s*)?\[worker (\S+?)(?: "(.*?)")? (done|failed)( \(follow-up\))?\]\s*([\s\S]*)$/;
  function workerReport(text) {
    const m = REPORT.exec(String(text || ''));
    if (!m || !/Full result: [^\n)]*\)\s*$/.test(m[6])) return null;
    const [, from, id, title, status, followUp, rest] = m;
    const tail = rest.lastIndexOf(' (Task: ');
    return {
      id, title: title || '', from: from || '', status: status === 'failed' ? 'failed' : followUp ? 'follow-up' : 'done',
      failed: status === 'failed', result: (tail >= 0 ? rest.slice(0, tail) : rest).trim(), text: String(text),
    };
  }

  // A scheduled request's text in short: {title, about, more}. The title is its label or the start of its text (the first
  // sentence, when that is short), about what comes next, a line or two; more: that isn't all of it, so the full text goes
  // behind a dropdown. "Scheduled by Ian:", as the agent starts one, is left out.
  const TITLE_MAX = 70;
  const ABOUT_MAX = 75;
  const wordEnd = (s, n) => { // where to cut s to at most n characters, the … after it among them
    const space = s.lastIndexOf(' ', n - 1);
    return space > n / 2 ? space : n - 1;
  };
  function requestFacts(text, label = '') {
    const all = String(text || '').replace(/^\s*(?:\[from [^\]]*\]\s*)?Scheduled by [^:\n]{1,60}:\s*(?=\S)/, '').replace(/\s+/g, ' ').trim();
    let title = String(label || '').trim();
    let rest = all;
    if (!title) {
      const first = /^(.{8,70}?)(?:[.!?](?= ["'(]?[A-Z0-9])|[:;](?= ))/.exec(all);
      if (all.length <= TITLE_MAX) [title, rest] = [all, ''];
      else if (first) [title, rest] = [first[0].replace(/[.:;]$/, ''), all.slice(first[0].length).trim()];
      else {
        const at = wordEnd(all, TITLE_MAX);
        [title, rest] = [`${all.slice(0, at)}…`, `…${all.slice(at).trim()}`];
      }
    }
    const capital = (s) => s.charAt(0).toUpperCase() + s.slice(1);
    const more = rest.length > ABOUT_MAX;
    return { title: capital(title), about: capital(more ? `${rest.slice(0, wordEnd(rest, ABOUT_MAX))}…` : rest), more };
  }

  // ---- drawn -------------------------------------------------------------------------------------------------
  // opened: the keys of the tool runs and Bash calls that are open, so a redraw (the transcript is polled) keeps them

  // The line icons (24-unit paths, drawn with the stroke): a tool's, a card's, a turn's source
  const ICONS = {
    bash: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
    read: '<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="2.5"/>',
    search: '<circle cx="11" cy="11" r="6"/><path d="m20 20-4.5-4.5"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/>',
    agent: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="8" r="2"/><path d="M6 7v10M18 10c0 4-6 3-11.5 7"/>',
    web: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
    worker: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
    mic: '<path d="M12 3a3 3 0 0 1 3 3v6a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3z"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
    tool: '<circle cx="12" cy="12" r="3"/>',
    check: '<path d="m5 12 5 5 9-10"/>',
    ask: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .8-1 1.7M12 16.8v.2"/>',
    alert: '<path d="M12 4 3 20h18z"/><path d="M12 10v4M12 17v.5"/>',
    down: '<path d="m6 9 6 6 6-6"/>',
    right: '<path d="m9 6 6 6-6 6"/>',
    folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    note: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M9 12h6M9 16h6"/>',
    code: '<path d="m9 8-4 4 4 4M15 8l4 4-4 4"/>',
    image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 17-5-5-9 8"/>',
    cube: '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/>',
    file: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/>',
    mac: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
    home: '<path d="m3 11 9-7 9 7"/><path d="M5 10v10h14V10"/>',
    phone: '<rect x="7" y="2" width="10" height="20" rx="2.5"/><path d="M11 18h2"/>',
    wave: '<path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4"/>',
    person: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    speaker: '<path d="M4 9h4l5-4v14l-5-4H4z"/><path d="M17 9a4 4 0 0 1 0 6"/>',
    stop: '<path d="M9 6v12M15 6v12"/>',
    restart: '<path d="M4 12a8 8 0 1 0 2.3-5.7"/><path d="M4 4v4h4"/>',
    play: '<path d="M7 5v14l12-7z"/>',
    bell: '<path d="M6 16v-5a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 21h4"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    alarm: '<circle cx="12" cy="13" r="7"/><path d="M12 10v3l2 1M5 4 3 6M19 4l2 2"/>',
    command: '<path d="M9 9h6v6H9zM9 9H6.5A2.5 2.5 0 1 1 9 6.5zM15 9V6.5A2.5 2.5 0 1 1 17.5 9zM15 15h2.5a2.5 2.5 0 1 1-2.5 2.5zM9 15v2.5A2.5 2.5 0 1 1 6.5 15z"/>',
    bolt: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
    more: '<circle cx="6" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="18" cy="12" r="1"/>',
  };
  const TOOL_ICON = { Bash: 'bash', Read: 'read', Grep: 'search', Glob: 'search', ToolSearch: 'search', Edit: 'edit',
    Write: 'edit', MultiEdit: 'edit', NotebookEdit: 'edit', Agent: 'agent', Task: 'agent', WebFetch: 'web', WebSearch: 'web' };
  const icon = (name) => h('span', { class: 'ico', 'aria-hidden': 'true',
    html: `<svg class="i" viewBox="0 0 24 24">${ICONS[name] || ICONS.tool}</svg>` });
  const tile = (name, busy) => h('span', { class: 'tile' }, busy ? h('span', { class: 'spin' }) : icon(name));

  // "Bash ls -la" -> {tool: "Bash", arg: "ls -la"}
  const toolParts = (text) => {
    const m = /^(\S+)\s*([\s\S]*)$/.exec(String(text || ''));
    return m ? { tool: m[1], arg: m[2] } : { tool: 'tool', arg: '' };
  };
  const what = (t) => {
    const { tool, arg } = toolParts(t.text);
    return h('span', { class: 'what' }, h('b', null, tool), arg ? h(tool === 'Bash' ? 'code' : 'span', null, arg) : null);
  };

  function toggles(key, opened) {
    return (e) => { if (e.target.open) opened.add(key); else opened.delete(key); };
  }

  // One step of a run: its tile and what it did. A Bash call (it has an output, null until its result is in) opens to
  // its command and what it printed, and spins while it has no output
  function toolCall(t, opened) {
    const name = TOOL_ICON[toolParts(t.text).tool] || 'tool';
    if (!('output' in t)) return h('div', { class: 'step' }, tile(name), what(t));
    const key = t.id || `${t.time}|${t.text}`;
    const busy = t.output == null;
    return h('details', { class: `step tool-call${busy ? ' on' : ''}`, open: opened.has(key), ontoggle: toggles(key, opened) },
      h('summary', null, tile(name, busy), what(t)), h('div', { class: 'io' },
        t.command ? h('pre', { class: 'tool-command' }, `$ ${t.command}`) : null,
        busy ? h('div', { class: 'tool-pending' }, 'No output yet.')
          : h('pre', { class: `tool-output${t.error ? ' bad' : ''}` }, t.output || '(no output)')));
  }

  // Tool calls in a row, as one list of steps: a long run shows its last FOLD_SHOW, the ones before folded into a line
  // ("3 more steps · Read a, Grep b…") that opens to all of them
  const FOLD_SHOW = 2;
  function toolRun(run, opened) {
    const key = `run|${run[0].time}|${run[0].text}`;
    const folded = run.length > FOLD_SHOW + 1 && !opened.has(key);
    const shown = folded ? run.slice(-FOLD_SHOW) : run;
    const box = h('div', { class: 'steps tool-run' });
    if (folded) {
      const hidden = run.slice(0, -FOLD_SHOW);
      box.append(h('button', {
        type: 'button', class: 'step fold', 'aria-label': `Show ${hidden.length} earlier steps`,
        onclick: () => { opened.add(key); box.replaceWith(toolRun(run, opened)); },
      },
      h('span', { class: 'tiles' }, hidden.slice(0, 3).map((t) => tile(TOOL_ICON[toolParts(t.text).tool]))),
      h('span', { class: 'what' }, `${hidden.length} more step${hidden.length === 1 ? '' : 's'}`,
        h('span', { class: 'clip' }, ` · ${hidden.map((t) => clip(t.text, 40)).join(', ')}`)),
      icon('down')));
    }
    for (const t of shown) box.append(toolCall(t, opened));
    return box;
  }

  // The steps of a reply still being written, for the message box's status row: the step it is on, the ones before it
  // folded into stacked tiles and a count ("4 earlier", on a phone a small "+4"), as the HUD folds a run
  // (dispatch/static/chat.js hudSteps)
  function stepLine(calls) {
    if (!calls || !calls.length) return null;
    const now = calls[calls.length - 1];
    const before = calls.slice(0, -1);
    const busy = 'output' in now && now.output == null;
    return h('span', { class: 'step-line' },
      before.length ? h('span', { class: 'fold-mini', title: before.map((t) => clip(t.text, 40)).join('\n') },
        h('span', { class: 'tiles' }, before.slice(-3).map((t) => tile(TOOL_ICON[toolParts(t.text).tool]))),
        h('span', { class: 'long' }, `${before.length} earlier`), h('span', { class: 'short' }, `+${before.length}`)) : null,
      tile(TOOL_ICON[toolParts(now.text).tool] || 'tool', busy), what(now));
  }

  // A prompt that isn't the user's own words, as a small card: what it is, its title and how it went; all of its text
  // opens under it, and stays open as the conversation is redrawn
  // (text is empty when the card says it all already: nothing opens)
  function promptCard({ key, glyph, label, title, pill, about, failed, text }, when, opened) {
    const head = [h('span', { class: 'tile wk' }, icon(glyph)),
      h('span', { class: 'rmain' }, h('span', { class: 'rlabel' }, label), h('span', { class: 'rtop' }, title, pill),
        about ? h('span', { class: 'rabout' }, about) : null)];
    const cls = `report-card${failed ? ' failed' : ''}`;
    return h('div', { class: `turn report${about ? ' long' : ''}` },
      text ? h('details', { class: cls, open: opened.has(key), ontoggle: toggles(key, opened) },
        h('summary', null, ...head, icon('down')), h('div', { class: 'report-full' }, text))
        : h('div', { class: `${cls} whole` }, h('div', { class: 'rhead' }, ...head)),
      when);
  }

  // A worker's report to the agent; its title opens the worker's transcript (workerLink(id) gives the link, or nothing
  // where it can't open)
  function reportNode(t, when, workerLink, opened) {
    const r = t.report;
    const name = r.title || r.id;
    const href = workerLink && workerLink(r.id);
    const failed = r.status === 'failed';
    return promptCard({
      key: `report|${r.id}|${r.status}|${t.time}`, glyph: failed ? 'alert' : 'worker', label: 'Worker report', failed, text: t.text,
      title: href ? h('a', { class: 'name', href, onclick: (e) => e.stopPropagation() }, name) : h('span', { class: 'name' }, name),
      pill: h('span', { class: `pill ${failed ? 'bad' : 'ok'}` }, r.status),
    }, when, opened);
  }

  // A scheduled request (dispatch schedule) the agent was given when it was due
  function scheduledNode(t, when, opened) {
    const f = requestFacts(t.scheduled.request);
    return promptCard({
      key: `scheduled|${t.time}|${clip(t.text, 80)}`, glyph: 'clock', label: 'Scheduled request', about: f.about,
      title: h('span', { class: 'name' }, f.title), text: f.more ? t.text : '',
    }, when, opened);
  }

  // One turn of a conversation: {role, text, time, endpoint?, tools, calls?, report?, scheduled?}. A prompt says where it came from
  // under it; a reply is its steps, then what it said, then when and how many steps. opts: markdown(text) -> Node,
  // clock(time) -> its stamp, workerLink(id) -> a worker's transcript, opened
  function turnNode(t, opts) {
    const opened = opts.opened || new Set();
    const clock = t.time ? opts.clock(t.time) : '';
    if (t.role === 'user' && t.report) return reportNode(t, clock ? h('div', { class: 'stamp' }, clock) : null, opts.workerLink, opened);
    if (t.role === 'user' && t.scheduled) return scheduledNode(t, clock ? h('div', { class: 'stamp' }, clock) : null, opened);
    if (t.role === 'user') {
      const src = [t.endpoint, clock].filter(Boolean).join(' · ');
      return h('div', { class: 'turn user' }, h('div', { class: 'bubble' }, t.text),
        src ? h('div', { class: 'stamp src' }, t.endpoint ? icon('mic') : null, src) : null);
    }
    const parts = [];
    const steps = t.calls && t.calls.length ? t.calls.length : t.tools || 0;
    if (t.calls && t.calls.length) parts.push(toolRun(t.calls, opened));
    if (t.text) parts.push(h('div', { class: 'bubble answer' }, opts.markdown(t.text)));
    const stamp = [clock, steps ? `${steps} step${steps === 1 ? '' : 's'}` : null].filter(Boolean).join(' · ');
    if (stamp) parts.push(h('div', { class: 'stamp' }, stamp));
    return h('div', { class: 'turn assistant' }, ...parts);
  }

  // A session command (what was said to the session itself, e.g. "clear context"; dispatch/voice/session_commands.py) as
  // a plate across the conversation, not a prompt's bubble: what became of it, then the words, where and when. c: {title,
  // state (running, waiting, done or failed), command, said, detail, at (epoch s)}; place: the endpoint's name
  function commandNode(c, opts, place) {
    const failed = c.state === 'failed';
    const busy = c.state === 'running' || c.state === 'waiting';
    const src = [c.said ? `“${c.said}”` : null, place, c.at ? opts.clock(c.at * 1000) : null].filter(Boolean).join(' · ');
    return h('div', { class: `turn command${failed ? ' failed' : busy ? ' busy' : ''}`, role: 'status' },
      h('div', { class: 'command-card' },
        h('span', { class: 'tile wk' }, busy ? h('span', { class: 'spin' }) : icon('command')),
        h('span', { class: 'cmain' }, h('b', null, c.title), c.detail ? h('span', { class: 'cdetail' }, c.detail) : null,
          h('span', { class: 'csrc' }, src)),
        busy ? null : failed ? h('span', { class: 'pill bad' }, 'failed') : h('span', { class: 'okmark', title: 'done' }, icon('check'))));
  }

  // Prompts that wait until the question is answered: those Dispatch holds ({text, at}), then the ones just sent from here that it
  // doesn't list yet (each of its texts stands for one of them)
  function heldNodes(held, sent) {
    const left = held.map((p) => plain(p.text));
    const mine = sent.filter((p) => {
      const at = left.findIndex((t) => t.includes(plain(p.text)));
      if (at >= 0) left.splice(at, 1);
      return at < 0;
    });
    const words = (text) => String(text).replace(/^\s*\[from [^\]]+\]\s*/, '').replace(/\s*\[heard [^\]]+\]\s*$/, '');
    return [...held.map((p) => words(p.text)), ...mine.map((p) => p.text)].map((text) => h('div', { class: 'turn user pending held' },
      h('div', { class: 'bubble' }, clip(text, 400)), h('div', { class: 'stamp' }, icon('stop'), 'held until you answer')));
  }

  // The turns with the commands among them by time, as {turn} and {command}; one still under way is last
  function withCommands(turns, commands = []) {
    const busy = (c) => c.state === 'running' || c.state === 'waiting';
    const rest = commands.filter((c) => !busy(c)).sort((a, b) => a.at - b.at);
    const out = [];
    for (const turn of turns) {
      const t = turn.time ? Date.parse(turn.time) / 1000 : NaN;
      while (rest.length && rest[0].at < t) out.push({ command: rest.shift() });
      out.push({ turn });
    }
    return [...out, ...rest.map((command) => ({ command })), ...commands.filter(busy).map((command) => ({ command }))];
  }

  // A worker's transcript: prompts and replies as a conversation's, its tool calls in a row as one list of steps
  function workerTurns(msgs, opts) {
    return grouped(msgs).map((m) => m.run ? toolRun(m.run, opts.opened || new Set())
      : turnNode({ role: m.role, text: m.text, time: m.time, tools: 0 }, { ...opts, workerLink: null }));
  }

  // A card from its facts: a tile (a sub-agent's or a worker's), its title and kind, a spinner while it runs (a check
  // when done, a pill when it failed), its meta line and what it is doing. open (optional) makes it a button; extra is
  // drawn under it (a sub-agent's report)
  function entryCard(f, open, extra) {
    const state = f.needs ? h('span', { class: 'pill need' }, 'needs you')
      : f.running ? h('span', { class: 'spin', title: 'running' })
      : f.dot === 'ok' ? h('span', { class: 'okmark', title: 'done' }, icon('check'))
        : h('span', { class: 'pill bad' }, 'failed');
    return h('li', {
      class: `subagent${f.kind === 'worker' ? ' worker' : ''}${f.running ? ' run' : ' finished'}${f.needs ? ' needs' : ''}${open ? ' clickable' : ''}`,
      title: f.tip || null, role: open ? 'button' : null, tabindex: open ? '0' : null, onclick: open || null,
      onkeydown: open ? (e) => { if (e.key === 'Enter') open(e); } : null,
    },
    h('div', { class: 'top' }, tile(f.kind === 'worker' ? 'worker' : 'agent'),
      h('span', { class: 'title' }, f.title), state),
    h('div', { class: 'meta' }, f.meta),
    f.doing ? h('div', { class: 'doing' }, f.doing) : null,
    extra || null);
  }

  // ---- messages sent that the transcript doesn't have yet: each shows greyed under the conversation until its turn is there.
  // Which turn that is goes by when it was written, not by how many there were: Dispatch starts a new session (/clear)
  // before a message when the agent was left alone for long, and that one's turns are counted from nothing.
  const LOST_MS = 120_000; // the agent idle this long and still no turn: it never came
  const plain = (s) => ` ${String(s || '').split(/\s+/).filter(Boolean).join(' ')} `;
  const when = (t) => (typeof t.time === 'number' ? t.time * 1000 : t.time ? Date.parse(t.time) : NaN);
  const usersOf = (data) => ((data && data.turns) || []).filter((t) => t.role === 'user');

  // One sent now, data being the conversation as last seen ({session, turns}, or null)
  function sentNow(text, data, now) {
    const users = usersOf(data), times = users.map(when).filter((t) => t > 0);
    return { text, at: now, idle: 0, session: (data && data.session) || null, after: users.length, since: times.length ? Math.max(...times) : 0 };
  }

  // Those of waiting (oldest first) that data still doesn't have. A turn stands for as many of them as its text has: used
  // (a Map the caller keeps with waiting) has what is left of the turns that were matched, so the same text sent twice waits for two
  function stillWaiting(waiting, used, data, now) {
    const users = usersOf(data), here = new Set();
    for (const whole of [true, false]) { // the very same text first; then one among others (sent together, or with a tag)
      for (const p of waiting) {
        if (here.has(p)) continue;
        const text = plain(p.text);
        users.some((t, i) => {
          const at = when(t);
          if (at > 0 ? at <= p.since : p.session === data.session && i < p.after) return false; // it was there before
          const key = `${data.session}|${at > 0 ? at : i}|${t.text}`;
          const left = used.has(key) ? used.get(key) : plain(t.text);
          if (whole ? left !== text : !left.includes(text)) return false;
          used.set(key, left.replace(text, () => ' '));
          here.add(p);
          return true;
        });
      }
    }
    const rest = waiting.filter((p) => {
      if (here.has(p)) return false;
      if (data.busy) p.idle = 0; else p.idle = p.idle || now; // a busy agent takes it up when it can, however long that is
      return data.busy || now - p.idle < LOST_MS;
    });
    if (!rest.length) used.clear();
    return rest;
  }

  Object.assign(exports, {
    sentNow, stillWaiting,
    h, sameDir, elapsed, clip, subagentFacts, workerFacts, runningCount, grouped, workerReport, requestFacts,
    toolCall, toolRun, stepLine, reportNode, scheduledNode, turnNode, commandNode, withCommands, heldNodes, workerTurns, entryCard, icon, WORKER_OK, WORKER_DISMISSABLE,
  });
})(typeof module !== 'undefined' ? module.exports : (window.agentView = {}));
