/* The assistant screen's conversation. ListenActivity calls ui.* (evaluateJavascript) as things happen: each exchange
 * is the user's bubble (the live transcript), a line of status, and the agent's reply, rendered from Markdown with the
 * companion site's marked and DOMPurify (vendored from dispatch/notes_viewer/static/vendor at build time). The page has no
 * network access and no bridge back to the app: a link is opened by the app, which sees the navigation. */
(() => {
  'use strict';
  const log = document.getElementById('log');
  const theme = new URLSearchParams(location.search).get('theme');
  if (theme) document.documentElement.dataset.theme = theme;

  let turn = null; // the current exchange's nodes: {user, status, reply}

  function el(cls) {
    const li = document.createElement('li');
    li.className = cls;
    return li;
  }

  const atBottom = () => window.innerHeight + window.scrollY >= document.body.scrollHeight - 40;
  const toBottom = () => window.scrollTo(0, document.body.scrollHeight);

  window.ui = {
    /** 'light' or 'dark', as the phone is. */
    theme(t) {
      document.documentElement.dataset.theme = t;
    },

    /** A new exchange (the side button, or Talk again), under the earlier ones. */
    turn() {
      turn = { user: null, status: el('status'), reply: null };
      log.appendChild(turn.status);
      toBottom();
    },

    /** What has been heard so far: text, then the phrase still being heard. */
    user(text, partial) {
      if (!turn) ui.turn();
      if (!text && !partial) return;
      if (!turn.user) {
        turn.user = el('user');
        log.insertBefore(turn.user, turn.status);
      }
      const follow = atBottom();
      turn.user.textContent = text;
      if (partial) {
        const p = document.createElement('span');
        p.className = 'partial';
        p.textContent = (text ? ' ' : '') + partial;
        turn.user.appendChild(p);
      }
      if (follow) toBottom();
    },

    status(text) {
      if (!turn) ui.turn();
      turn.status.textContent = text || '';
    },

    /** Three dots while the agent works and no reply text has come yet. */
    thinking(on) {
      if (!turn) ui.turn();
      if (on && !turn.reply) {
        turn.reply = el('assistant thinking');
        turn.reply.innerHTML = '<span></span><span></span><span></span>';
        log.appendChild(turn.reply);
        if (atBottom()) toBottom();
      } else if (!on && turn.reply && turn.reply.classList.contains('thinking')) {
        turn.reply.remove();
        turn.reply = null;
      }
    },

    /** The agent's reply, as Markdown. The first time it shows, it is scrolled to its top, so a long one reads from
     *  its start; later updates leave the scroll alone. */
    reply(markdown) {
      if (!turn) ui.turn();
      const first = !turn.reply || turn.reply.classList.contains('thinking');
      if (!turn.reply) {
        turn.reply = el('assistant');
        log.appendChild(turn.reply);
      }
      turn.reply.className = 'assistant';
      turn.reply.innerHTML = DOMPurify.sanitize(marked.parse(markdown, { gfm: true, breaks: false }));
      for (const img of turn.reply.querySelectorAll('img')) img.remove(); // the page loads nothing from the network
      for (const a of turn.reply.querySelectorAll('a')) a.removeAttribute('target');
      if (first) (turn.user || turn.reply).scrollIntoView({ block: 'start' });
    },
  };
})();
