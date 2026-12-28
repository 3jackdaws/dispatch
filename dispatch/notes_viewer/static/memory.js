/* What the page keeps in memory so a page seen before, or preloaded (/api/tree), is drawn at once and brought up to date
 * after: folder listings, notes' texts, and each agent's conversation and workers. app.js asks the server and draws; this
 * only keeps. Every answer is put in with the number ask() gave when it was asked for, so one that comes late never
 * replaces a newer one. An unchanged answer leaves the same object in place: app.js redraws when the object is another.
 * Nothing is stored: it goes with the page. Loads in a page (window.pageMemory) or in node for the tests.
 */
(function (exports) {
  'use strict';

  const TEXTS_MAX = 8_000_000; // characters of notes kept, the ones put in first go first
  const parentOf = (p) => p.split('/').slice(0, -1).join('/');

  function create(textsMax = TEXTS_MAX) {
    let asked = 0;
    let texted = 0; // characters in texts
    const lists = new Map(); // folder -> {data, key, at}
    const texts = new Map(); // note -> {text, mtime, size, at}
    const convs = new Map(); // agent directory ('' the notes agent's) -> its conversation, below
    const jobs = new Map(); // agent directory -> {rows, key, at}
    const blank = () => ({ etag: null, text: null, data: null, at: 0, opened: new Set(), expanded: new Set(), showing: 0 });

    // {value, key, at} in map, unless a newer answer is there; the same content keeps its object
    function put(map, id, data, at) {
      const old = map.get(id);
      if (old && old.at > at) return;
      const key = JSON.stringify(data);
      if (old && old.key === key) old.at = at;
      else map.set(id, { data, key, at });
    }

    function dropText(path) {
      const t = texts.get(path);
      if (t) texted -= t.text.length;
      texts.delete(path);
    }

    const self = {
      treeTag: null, // the ETag of the last /api/tree put in
      agents: null, // the agents the Mac's picker lists
      ask: () => ++asked,

      // ---- folders and notes
      list: (path) => (lists.has(path) ? lists.get(path).data : null),
      putList(path, data, at) {
        put(lists, path, data, at);
        if (lists.get(path).at !== at) return; // an older answer
        const names = new Set(data.entries.map((e) => e.path));
        for (const p of [...texts.keys()]) if (parentOf(p) === path && !names.has(p)) dropText(p); // deleted, or moved
      },
      dropList(path) { lists.delete(path); },
      text: (path) => (texts.has(path) ? texts.get(path).text : null),
      // whether the text kept is the file as its listing's entry has it
      fresh(entry) {
        const t = texts.get(entry.path);
        return !!t && t.mtime === entry.mtime && t.size === entry.size;
      },
      // entry: the listing's when the text was asked for (so a file changed in between is asked for again), or null
      putText(path, text, entry, at) {
        const old = texts.get(path);
        if (old && old.at > at) return;
        dropText(path);
        texts.set(path, { text, mtime: entry && entry.mtime, size: entry && entry.size, at });
        texted += text.length;
        for (const p of texts.keys()) {
          if (texted <= textsMax || p === path) break;
          dropText(p);
        }
      },
      // The whole folder (/api/tree). old: the service worker's copy, from before the network went: it only fills gaps
      putTree(tree, at, etag, old = false) {
        const entries = new Map();
        for (const [path, data] of Object.entries(tree.folders)) {
          for (const e of data.entries) entries.set(e.path, e);
          if (!old || !lists.has(path)) self.putList(path, data, at);
        }
        for (const [path, text] of Object.entries(tree.texts)) {
          if (!old || !texts.has(path)) self.putText(path, text, entries.get(path), at);
        }
        if (old) return;
        self.treeTag = etag;
        if (!tree.complete) return;
        for (const [path, l] of [...lists]) if (!tree.folders[path] && l.at < at) lists.delete(path); // a deleted folder
      },

      // ---- an agent's conversation: {etag, text (the answer as it came), data, at}, with what is open in it (opened: tool
      // runs, Bash calls and reports; expanded: sub-agents' reports) and how many turns are shown
      conv(dir) {
        if (!convs.has(dir)) convs.set(dir, blank());
        return convs.get(dir);
      },
      // etag: null for an answer without one (a new session has no transcript yet), so the next one is asked for in full
      putConv(dir, text, etag, at) {
        const c = self.conv(dir);
        if (c.at > at) return;
        c.at = at;
        c.etag = etag || null;
        if (text === c.text) return;
        c.text = text;
        c.data = JSON.parse(text);
      },

      putAgents(list) { if (JSON.stringify(list) !== JSON.stringify(self.agents)) self.agents = list; },

      // ---- the workers reporting to an agent
      jobs: (dir) => (jobs.has(dir) ? jobs.get(dir).data : []),
      putJobs(dir, rows, at) { put(jobs, dir, rows, at); },
      // one was dismissed: off the list now, and an answer asked for before this is too old to bring it back
      dropJob(dir, id) { put(jobs, dir, self.jobs(dir).filter((w) => w.id !== id), self.ask()); },

      // this device isn't let in any more: nothing stays
      clear() {
        lists.clear(); texts.clear(); jobs.clear();
        texted = 0;
        for (const c of convs.values()) Object.assign(c, blank());
        self.treeTag = self.agents = null;
      },
    };
    return self;
  }

  exports.create = create;
})(typeof module !== 'undefined' ? module.exports : (window.pageMemory = {}));
