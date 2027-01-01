/* The desktop's tabs, from the Mac itself only (body.on-mac; server.py checks it again on every call): Transcripts, Activity
 * (recent events, the watchdog, the log), Status (what is being heard, every service's checks, the controls) and Settings,
 * which has every setting of Dispatch, in groups (GROUPS). They were Dispatch's own page (ui.html); here they call the
 * service through /api/desk/<its path> (desk.py), a write with X-Notes-Viewer: 1.
 *   #/transcripts  #/activity  #/status  #/settings  #/settings/<group>
 * A wide window has the groups beside the one that is open; a narrow one has the list first, and a group as a page of its own.
 * app.js mounts one (deskView.mount) and stops them (deskView.stop) when another section is shown. The page is built
 * once and kept, so a field being typed in or a fold that is open stays as it was between visits.
 */
(() => {
  "use strict";

  const SECTIONS = { transcripts: "Transcripts", activity: "Activity", status: "Status", settings: "Settings" };
  // The settings' groups, in the order they are listed: {title, icon, about: the line under it in the list, lede: over its settings}
  const GROUPS = {
    listening: { title: "Listening", icon: "mic", about: "Voice input, wake phrases, sending" },
    endpoints: { title: "Endpoints", icon: "speaker", about: "Mics, speakers, permissions, hold to talk",
      lede: "Each endpoint is a microphone and a speaker. It listens for its wake phrases, answers on its own speaker, and refuses what its permissions don't allow." },
    speech: { title: "Speech", icon: "wave", about: "Recognition models, the voice that answers" },
    voices: { title: "Voices", icon: "person", about: "Whose speech counts",
      lede: "Speech in a voice that isn't enrolled (a TV, a game, someone else) is left out of a prompt. Nothing changes until a voice is enrolled." },
    agents: { title: "Agents and home", icon: "agent", about: "The agents, the HUD, Home Assistant" },
    notes: { title: "Companion and phone", icon: "phone", about: "The companion site, its folder, phone setup" },
  };
  // The tabs there were before Settings, and the group each is now: old links, and the section a browser remembers
  const MOVED = { "voice-input": "listening", endpoints: "endpoints", audio: "endpoints" };
  const movedTo = section => Object.hasOwn(MOVED, section) ? `#/settings/${MOVED[section]}` : null;

  // A setting's row: its name and a short help under it, then its control. tip: more about it, when the name is pointed at;
  // cls "stack": the control is under the name, as wide as the row
  const row = (id, name, help, control, { tip = "", cls = "" } = {}) => `<div class="drow set ${cls}">
          <div class="lab"><label${id ? ` for="${id}"` : ""}${tip ? ` title="${tip}"` : ""}>${name}</label>${help ? `<small>${help}</small>` : ""}</div>
          <div class="ctl">${control}</div></div>`;
  const toggle = id => `<label class="switch"><input type="checkbox" role="switch" id="${id}"><span class="track"></span></label>`;
  const group = (id, html) => `
      <section class="desk-page" data-group="${id}">
        <div class="set-head"><h2>${GROUPS[id].title}</h2>${GROUPS[id].lede ? `<p class="lede">${GROUPS[id].lede}</p>` : ""}</div>
        ${html}
      </section>`;

  const LISTENING = `
        <div class="dwell">
          ${row("vEnabled", "Voice input", `Listens on this Mac's endpoints. What is heard, <b>Listen</b> and <b>Mute mic</b> are on the <a href="#/status">Status</a> page.`, toggle("vEnabled"))}
        </div>

        <h2 class="section">Wake phrases</h2>
        <div class="dwell dim">
          ${row("vWakeOn", "Listen for wake phrases", "All the time, on every endpoint that answers to them", toggle("vWakeOn"))}
          <div id="wake"></div>
          <div id="wakeHelp" class="drow" hidden><small>One phrase can hear several wordings: <code>(hey|okay) claude</code> hears either word, <code>[hey] claude</code> also without it, and <code>hey * claude</code> any one word in the middle.</small></div>
          <div class="drow"><button id="addWake" class="small" title="Another phrase that starts dictation somewhere">+ Wake phrase</button></div>
        </div>

        <h2 class="section">Sending</h2>
        <div class="dwell dim">
          ${row("vSubmit", "Submit word", "Say it last, to send the prompt", `<input id="vSubmit" type="text" spellcheck="false" style="width:160px">`)}
          ${row("vAuto", "Auto-submit", "Send without the submit word once you go quiet", `<select id="vAuto">
              <option value="off">Off</option><option value="smart">Smart</option><option value="2">After 2 s</option>
              <option value="3">After 3 s</option><option value="5">After 5 s</option><option value="10">After 10 s</option>
            </select>`, { tip: "Smart waits about 2 s after a finished sentence and 8 s after one that trails off (“and”, “um”). The HUD counts down a second before: keep talking to stop it, or say “hold on”." })}
          ${row("vSound", "Submit sound", "Played when a prompt is sent", `<select id="vSound"></select><button id="vSoundPlay" class="small" title="Play it" aria-label="Play it">▶</button>`)}
        </div>

        <h2 class="section">When listening starts</h2>
        <div class="dwell dim">
          ${row("vStopWake", "Stop speaking", "When a wake phrase is heard", toggle("vStopWake"),
            { tip: "What Dispatch is saying stops on every speaker, and what was waiting to be said is dropped. Talk buttons, hold to talk and Listen do it too." })}
        </div>`;

  // the endpoints, a row each; the editor takes their place while one is edited
  const ENDPOINTS = `
        <div id="endpoints" class="dwell eps"></div>
        <div class="hrow btns" id="epAdd"><button id="addEndpoint" class="primary">Add endpoint</button></div>
        <div id="epEditor" class="card" hidden>
          <div class="card-head"><span id="epTitle">Endpoint</span></div>
          ${row("epEnabled", "Enabled", "Listens and answers", toggle("epEnabled"))}
          ${row("epName", "Name", "", `<input id="epName" type="text" spellcheck="false" style="width:220px">`)}
          ${row("epIn", "Microphone", `<span id="epInState">-</span>`, `<select id="epIn"></select>`)}
          ${row("epTest", "Level", `<span id="epLevelText"></span>`, `<span class="meter" aria-label="input level"><span id="epLevel"></span></span><button id="epTest" class="small">Test mic</button>`)}
          ${row("epOut", "Speaker", `<span id="epOutState">-</span>`, `<select id="epOut"></select>`)}
          <div id="epEchoRow">${row("epEcho", "Echo cancellation", `<span id="epEchoText"></span>`, toggle("epEcho"),
            { tip: "Speech and chimes from this endpoint's speaker are taken out of its microphone before wake phrases, dictation and the speaker check. Leave it off for a speakerphone that does this itself." })}</div>
          ${row("", "Permissions", "What it may do. Anything else is refused, and said aloud.", `<span id="epPerms" class="perms"></span>
            <span class="hrow"><span class="msg">Presets:</span><button id="epPrivate" class="small">Private</button><button id="epPublic" class="small">Public</button></span>`, { cls: "stack" })}
          ${row("epAgent", "Agent", `<span id="epAgentText"></span>`, `<select id="epAgent"></select>`)}
          ${row("", "Wake phrases", "What it answers to, and where each goes from here", `<div id="epPhrases"></div>`, { cls: "stack" })}
          <div id="holdKey"></div>
          <div class="hrow btns"><button id="epSave" class="primary">Save endpoint</button><button id="epCancel">Cancel</button><span class="spacer"></span><button id="epDelete" class="danger">Delete</button></div>
        </div>
        <div id="epsMsg" class="msg"></div>`;

  const SPEECH = `
        <h2 class="section">Recognition</h2>
        <div id="speechModels" class="dwell dim"></div>

        <h2 class="section">Spoken replies</h2>
        <div class="dwell">
          ${row("", "Kokoro", "Speaks the replies, on this Mac", `<span id="tReady" class="pill">-</span>`)}
          ${row("ttsVoice", "Voice", "Blend several with +", `<input id="ttsVoice" type="text" size="32">`)}
          ${row("ttsSpeed", "Speed", "0.25 to 4", `<input id="ttsSpeed" type="number" step="0.05" min="0.25" max="4" style="width:90px">`)}
          <div class="drow acts"><button id="saveTts" class="small">Save voice and speed</button><span id="ttsMsg" class="msg"></span></div>
        </div>`;

  const VOICES = `
        <h2 class="section">Enrolled</h2>
        <div class="dwell dim"><div id="voices"></div></div>

        <h2 class="section">Add a recording</h2>
        <div class="dwell dim">
          ${row("vEnrollName", "Who, and where", "Each person, on the microphone they use most", `<input id="vEnrollName" type="text" placeholder="Name" spellcheck="false" style="width:120px">
            <select id="vEnrollEp" title="The microphone to record on" aria-label="The microphone to record on"></select>`)}
          ${row("vEnroll", "Speech", "12 s, about anything, from the chime to the second one", `<button id="vEnroll" class="small">Record</button>
            <button id="vTry" class="small" title="Say something for 4 s: whose enrolled voice it matches and how closely. Enrolls nothing.">Try my voice</button>`,
            { tip: "Records 12 s of speech on the endpoint's microphone (pauses don't count): talk normally after the chime" })}
          ${row("vEnrollWake", "Wake word", "Said 5 times, with a second's pause after each", `<button id="vEnrollWake" class="small" title="Record the name above saying the wake word 5 times on the chosen microphone, as you would to wake Dispatch">Record wake word</button>
            <button id="vTryWake" class="small" title="Say the wake word once: how closely it matches the recorded wake words. Enrolls nothing.">Try wake word</button>`,
            { tip: "A wake phrase is a word or two: judged against speech recordings it scores low. Recorded as the wake word, it's judged against those instead" })}
          <div id="vEnrollMsg" class="msg"></div>
        </div>

        <h2 class="section">Voice check</h2>
        <div class="dwell dim">
          ${row("vSpkOn", "Only enrolled voices keep a prompt open", "Off, a prompt ends on silence alone, whoever is talking", toggle("vSpkOn"))}
          ${row("vSpkWake", "Wake phrase in an enrolled voice too", "One in another voice wakes nothing", toggle("vSpkWake"), { tip: "A wake phrase in a voice that isn't enrolled (a TV saying it, say) wakes nothing" })}
          <details class="more"><summary>Fine-tuning</summary>
            ${row("vSpkThr", "Match threshold", "0 to 0.9. Lower it if your own speech is cut off, raise it if other voices get in.", `<input id="vSpkThr" type="number" min="0" max="0.9" step="0.05" style="width:80px">`,
              { tip: "The lowest similarity that counts as an enrolled voice. The Transcripts page shows each phrase's score." })}
            ${row("vSpkWakeThr", "Wake-word threshold", "0 to 0.95. Used once a wake word is recorded.", `<input id="vSpkWakeThr" type="number" min="0" max="0.95" step="0.05" style="width:80px">`,
              { tip: "The lowest similarity of a wake phrase with the closest of the wake-word recordings that counts as that voice. The same word in any voice scores higher than speech does, so this is higher than the match threshold. The Transcripts page shows each wake's score (hover its voice)." })}
          </details>
          <div id="vSpkInfo" class="msg"></div>
        </div>`;

  // the agents, a row each; the editor takes their place while one is edited, as the endpoints' does
  const AGENTS = `
        <h2 class="section">Agents</h2>
        <div id="agentList" class="dwell eps"></div>
        <div class="hrow btns" id="agAdd"><button id="addAgent" class="primary">Add agent</button></div>
        <div id="agEditor" class="card" hidden>
          <div class="card-head"><span id="agTitle">Agent</span></div>
          ${row("agName", "Name", "What it is called here and on the Endpoints page", `<input id="agName" type="text" maxlength="40" spellcheck="false" style="width:220px">`)}
          ${row("agFolder", "Folder", `<span id="agFolderText">Where it works</span>`, `<input id="agFolder" type="text" spellcheck="false" placeholder="~/code/project" style="width:220px"><button id="agChoose" class="small">Choose…</button>`)}
          ${row("agModel", "Model", "", `<select id="agModel"></select>`)}
          ${row("agEffort", "Reasoning effort", `<span id="agEffortText"></span>`, `<select id="agEffort"></select>`)}
          ${row("agCache", "Prompt cache", "How long the context stays ready. 1 hour costs more to write, but saves re-reading the context after a pause.", `<select id="agCache"></select>`,
            { tip: "By itself, Claude Code keeps it 1 hour on a Claude subscription (within its included usage), and 5 minutes with an API key or usage credits. This is for the main conversation, not its sub-agents." })}
          ${row("agDefault", "Default agent", "Used where no other one is chosen", toggle("agDefault"))}
          <div id="agNote" class="msg"></div>
          <div class="hrow btns"><button id="agSave" class="primary">Save agent</button><button id="agCancel">Cancel</button><span class="spacer"></span><button id="agDelete" class="danger">Remove</button></div>
        </div>
        <div id="agMsg" class="msg"></div>

        <h2 class="section">Sessions</h2>
        <div class="dwell">
          ${row("vWindow", "Keeps context for", "After this long without a prompt, the next one starts afresh", `<input id="vWindow" type="number" min="1" max="1440" style="width:80px"> min`,
            { tip: "An agent keeps its context while prompts come within this long of each other; after that, the next prompt clears it" })}
          ${row("vTerminal", "Terminal", "Where a wake phrase opens a new session", `<select id="vTerminal"></select>`)}
        </div>

        <h2 class="section">HUD</h2>
        <div class="dwell">
          ${row("hudOn", "Show the conversation on screen", "At the top right: what you say to an agent, then its replies", toggle("hudOn"))}
          ${row("hudHeight", "Height", "The tallest it grows, before the oldest messages go off the top", `up to <input id="hudHeight" type="number" min="20" max="100" step="5" style="width:70px"> %`)}
        </div>

        <h2 class="section">Home Assistant</h2>
        <div class="dwell">
          ${row("vHome", "Home control", "What answers a home wake phrase", `<select id="vHome"><option value="agent">Claude agent (house)</option><option value="assist">Home Assistant Assist</option></select>`,
            { tip: "A Claude Code agent that can only control Home Assistant (it falls back to Assist if it fails), or Home Assistant Assist alone" })}
          ${row("homeUrl", "Address", "Its token is in ~/.config/ha/token.txt", `<input id="homeUrl" type="text" inputmode="url" size="28" placeholder="http://homeassistant.local:8123" autocomplete="off" spellcheck="false">`)}
          <div class="drow acts"><button id="homeSave" class="small">Save address</button><span id="homeMsg" class="msg"></span></div>
        </div>`;

  const NOTES = `
        <h2 class="section">Companion site</h2>
        <div class="dwell">
          ${row("notesOn", "On for the phone and the home network", "Off, only this Mac can open it, and it can only be switched on again here. The Android app, the iPhone Shortcut and opening a notification on the phone stop too.", toggle("notesOn"),
            { tip: "The companion site was called the notes site, or notes viewer, before" })}
          ${row("", "State", "", `<span id="notesState" class="msg">-</span>`)}
          ${row("notesSite", "Address", "The https address the phone opens", `<input id="notesSite" type="text" inputmode="url" size="28" placeholder="not set, such as https://notes.example.com" autocomplete="off" spellcheck="false">`,
            { tip: "The phone gets the app's token for it" })}
          ${row("notesFolder", "Notes folder", "Wake phrases have their own, under <a href=\"#/settings/listening\">Listening</a>", `<input id="notesFolder" type="text" size="28" placeholder="~/notes" autocomplete="off" spellcheck="false">`,
            { tip: "The folder the companion site shows. Workers report to its agent." })}
          ${row("agentFilesOn", "Files from agents on other devices", "The phone can open files your agents work on outside the notes folder too. Off, only this Mac can.", toggle("agentFilesOn"))}
          <div class="drow acts"><button id="notesSave" class="small">Save</button><button id="notesRestart" class="small">Restart the companion site</button><span id="notesMsg" class="msg"></span></div>
        </div>

        <h2 class="section">Phone setup</h2>
        <div class="dwell">
          ${row("phoneQrShow", "Android app", "Scans this code to set itself up. It holds the companion site's link with its token: show it only to your own phone.", `<button id="phoneQrShow" class="small">Show the QR code</button>`)}
          <div id="phoneQr"></div>
        </div>`;

  const MARKUP = `
<div class="desk-grid">
    <!-- Transcripts: the pickers, then each day under its heading, its phrases in a well (trRender) -->
    <section class="desk-page" data-tab="transcripts">
      <p class="lede">What each endpoint heard and what became of it, newest first. Kept for 30 days.</p>
      <div class="hrow tbar">
        <select id="trEndpoint" title="Which endpoint's transcripts"><option value="all">All endpoints</option></select>
        <select id="trRange" title="Time range (kept for 30 days)">
          <option value="hour">Last hour</option><option value="today" selected>Today</option>
          <option value="week">Last 7 days</option><option value="all">All kept (30 days)</option>
        </select>
        <span id="trCount" class="msg"></span>
        <span class="spacer"></span>
        <button id="trRefresh" class="small">Refresh</button>
      </div>
      <div id="trMsg" class="msg err"></div>
      <ol id="trList"></ol>
      <div class="hrow"><button id="trMore" class="small" hidden>Load older</button></div>
    </section>

    <!-- Activity: recent events, the watchdog and the log, a well each that folds away -->
    <section class="desk-page" data-tab="activity">
      <details class="fold sgroup" data-fold="events"><summary><h3>Recent events</h3></summary>
      <pre id="events"></pre></details>
      <details class="fold sgroup" data-fold="watchdog"><summary><h3>Watchdog</h3></summary>
      <pre id="watchdogStatus"></pre><pre id="watchdogEvents"></pre></details>
      <details class="fold sgroup" data-fold="log"><summary><h3>Log, the last lines</h3></summary>
      <pre id="log"></pre></details>
    </section>

    <!-- Status: a summary, what is being heard, then the checks by service, a well each (loadStatus), and the restarts -->
    <section class="desk-page" data-tab="status">
      <div class="shead">
        <span class="tile big" id="statusTile"></span>
        <div class="sum"><b id="statusHead">Checking&hellip;</b><span id="statusSummary"></span></div>
        <button id="statusRefresh">Refresh</button>
      </div>
      <div class="permbox"></div>
      <div class="msg err vmsg"></div>
      <div id="live" class="live">
        <div class="cwell"><span class="glyph" data-icon="mic"></span><div id="vText" class="words"></div></div>
        <div class="cbar">
          <span id="vPill" class="pill">off</span>
          <div id="vProgress" class="bar" hidden><div></div></div>
          <span class="sep"></span>
          <span class="hrow"><span id="dot" class="dot"></span><span id="summary">connecting...</span></span>
          <span class="sep"></span>
          <span>Speaking <b id="tSpeaking">-</b></span><span>Queued <b id="tQueued">-</b></span>
          <span class="sep"></span>
          <button id="listen" class="small" disabled>Listen</button>
          <button id="mute" class="small">Mute mic</button>
          <button id="stop" class="small">Stop speaking</button>
        </div>
      </div>
      <div id="statusList" class="sgrid"></div>
      <div class="hrow btns">
        <button id="restartAudio">Restart audio</button>
        <button id="restart" class="danger">Restart service</button>
      </div>
      <p class="lede moved">Settings are on a page of their own: <a href="#/settings/notes">the companion site and phone setup</a>, <a href="#/settings/agents">Home Assistant</a>, and <a href="#/settings">the rest</a>.</p>
    </section>

    <!-- Settings: the groups, and the one that is open -->
    <div class="settings" data-tab="settings">
      <nav class="set-nav" aria-label="Settings">${Object.entries(GROUPS).map(([id, g]) => `
        <a href="#/settings/${id}" data-group="${id}"><span data-icon="${g.icon}"></span><span class="t"><b>${g.title}</b><small>${g.about}</small></span><span class="go" data-icon="right"></span></a>`).join("")}
      </nav>
      <div class="set-body">
      <div class="permbox"></div>
      <div class="msg err vmsg"></div>${group("listening", LISTENING)}${group("endpoints", ENDPOINTS)}${group("speech", SPEECH)}${group("voices", VOICES)}${group("agents", AGENTS)}${group("notes", NOTES)}
      </div>
    </div>
</div>`;

  // -- agents (agent_list.py) and the actions that name them

  const EFFORT_WORDS = { low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" };
  const CACHE_WORDS = { "5m": "5 minutes", "1h": "1 hour" };

  // "agent:~/notes" -> ["agent", "~/notes"], "claude:@sonnet" -> ["claude", "@sonnet"]; "type" -> ["type", ""]
  function readAction(action) {
    const said = (action || "").trim();
    if (/^(home|ask)$/i.test(said)) return [said.toLowerCase(), ""];
    const m = /^(claude|agent):(.*)$/i.exec(said);
    return m ? [m[1].toLowerCase(), m[2].trim()] : ["type", ""];
  }
  const writeAction = (kind, what) => kind === "claude" || kind === "agent" ? `${kind}:${(what || "").trim() || "~"}` : kind;

  // The agent an action names (info: the status' agents), or null: a folder's new window has none
  function agentOf(info, action) {
    const [kind, what] = readAction(action), id = info.targets[action];
    if (kind !== "agent" && !(kind === "claude" && what.startsWith("@"))) return null;
    if (what === "@") return info.agents.find(a => a.default) || null;
    return info.agents.find(a => a.id === id) || info.agents.find(a => a.target === `agent:${what}`) || null;
  }
  // The choices of "which agent" for a target of this kind: [value (what the action names), words]
  function agentChoices(info, kind) {
    const usual = info.agents.find(a => a.default);
    return [...(usual ? [["@", `the default agent (${usual.name})`]] : []),
      ...info.agents.filter(a => kind === "agent" || !a.found).map(a => [readAction(a.target)[1], a.name])];
  }
  // {model: "sonnet", effort: "high"} -> "Sonnet, high effort"
  function claudeWords(models, own) {
    const model = own.model && ((models && models.models.find(m => m.value === own.model)) || { name: own.model }).name;
    return [model, own.effort && `${(EFFORT_WORDS[own.effort] || own.effort).toLowerCase()} effort`,
      own.cache && `${CACHE_WORDS[own.cache] || own.cache} cache`].filter(Boolean).join(", ") || "Claude Code's own settings";
  }
  // The effort levels a model has ("": the default one); null when it isn't known
  function claudeEfforts(models, model) {
    const row = models && (model ? models.models.find(m => m.value === model) : models.default);
    return row ? row.efforts : null;
  }
  // The choices of one of an agent's settings: [value, words, can't be chosen]
  function claudeChoices(models, key, own) {
    const itself = key === "model" && models ? `Claude Code's default (${models.default.name})` : "Claude Code's default";
    const has = claudeEfforts(models, own.model);
    const rows = key === "model" ? (models ? models.models.map(m => [m.value, m.name]) : [])
      : key === "effort" ? (has || Object.keys(EFFORT_WORDS)).map(e => [e, EFFORT_WORDS[e] || e]) : Object.entries(CACHE_WORDS);
    if (key === "effort" && has && !has.length) rows.push(["none", "This model has no effort levels", true]);
    if (own[key] && !rows.some(([v]) => v === own[key])) rows.push([own[key], key === "effort" ? `${EFFORT_WORDS[own[key]] || own[key]} (not for this model)` : own[key]]);
    return [["", itself], ...rows];
  }

  let root = null; // the tabs' page, built on the first mount (build)
  let shown = null; // the section on screen, or null
  let open = null; // the settings' group on screen, or null (another section, or their list alone)
  let last = Object.keys(GROUPS)[0]; // the group seen last: a wide window opens Settings on it
  let timers = [];
  let events = null; // the EventSource, while a tab is shown

  function build() {
    root = document.createElement("div");
    root.className = "desk";
    root.innerHTML = MARKUP;
    root.querySelectorAll("[data-icon]").forEach(t => t.append(window.agentView.icon(t.dataset.icon)));
    const $ = id => root.querySelector("#" + id);
    let status = null;
    const PLACES = [["notesFolder", "notes", "folder"], ["notesSite", "notes", "site"], ["homeUrl", "home", "url"]];
    const shownPlaces = {}; // field -> its saved value, as last put in it
    let voiceEv = null, transcript = null; // the last voice event, and what's being dictated

    function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }
    function el(tag, props = {}, ...kids) { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; }
    // A call to the service, through the companion site (desk.py): a body makes it a POST, or method says (DELETE)
    async function api(path, body, method) {
      const opt = { credentials: "same-origin", cache: "no-store" };
      if (body !== undefined || method) {
        opt.method = method || "POST";
        opt.headers = { "X-Notes-Viewer": "1" };
        if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
      }
      const r = await fetch("/api/desk" + path, opt);
      let j = null; try { j = await r.json(); } catch (e) {}
      if (!r.ok) throw new Error((j && (j.error || (j.errors || []).join("; "))) || ("HTTP " + r.status));
      return j;
    }
    function flash(el, text, bad) { el.textContent = text; el.className = "msg" + (bad ? " err" : ""); }
    // What went wrong with a setting or with listening: over the settings, and on the Status page
    const say = text => root.querySelectorAll(".vmsg").forEach(m => { m.textContent = text; });

    function fillDevices(sel, names, chosen, sysDefault) {
      const want = ["System default", ...names];
      if (chosen && !want.includes(chosen)) want.push(chosen);
      const key = JSON.stringify(want) + chosen;
      if (sel.dataset.key === key) return;
      sel.dataset.key = key;
      sel.innerHTML = want.map(n => {
        const label = n === "System default" ? `System default${sysDefault ? " (" + sysDefault + ")" : ""}` : n + (names.includes(n) ? "" : "  (not connected)");
        return `<option value="${esc(n)}"${n === chosen ? " selected" : ""}>${esc(label)}</option>`;
      }).join("");
    }

    const holdKey = window.holdKey.build($("holdKey"), { api, el, flash, refresh: () => refresh() }); // hold-key.js
    const speechModels = window.speechModels.build($("speechModels"), { api, el, flash, refresh: () => refresh() }); // speech-models.js

    // -- voice input settings: each change is saved and applied at once

    const voiceCfg = () => status ? status.config.voice : null;
    let refused = null; // {n, phrase}: what was typed for wake phrase n, until it is saved: a refused one stays, to be put right
    async function setVoice(changes) {
      try { await api("/v1/voice/settings", { voice: changes }); say(""); refused = null; }
      catch (e) { say(e.message); }
      delete $("wake").dataset.key; // show what was kept, also when a change was refused
      await refresh();
    }
    async function setHud(changes) {
      try { await api("/v1/config", { hud: changes }); } catch (e) { say(e.message); }
      await refresh();
    }

    // The models Claude Code offers, with their effort levels (GET /v1/claude/models)
    let claudeModels = null, claudeWhy = "", claudeAsked = 0;
    async function loadClaudeModels() {
      if (Date.now() - claudeAsked < (claudeModels ? 600000 : 30000)) return;
      claudeAsked = Date.now();
      try { claudeModels = await api("/v1/claude/models"); claudeWhy = ""; } catch (e) { claudeWhy = e.message; }
      if (!status) return;
      renderAgents();
      renderAgentFields();
    }

    const agentInfo = () => (status && status.agents) || { agents: [], targets: {} };
    // What follows a target's kind: which agent, or the folder of a new window. change gets the new action
    function targetFields(action, change) {
      const [kind, what] = readAction(action), info = agentInfo();
      if (kind !== "agent" && kind !== "claude") return [];
      const rows = agentChoices(info, kind), named = agentOf(info, action), folder = kind === "claude" && !what.startsWith("@");
      const value = folder ? "folder" : what === "@" ? "@" : named ? readAction(named.target)[1] : what;
      if (kind === "claude") rows.push(["folder", "a folder…"]);
      if (!rows.some(([v]) => v === value)) rows.push([value, `${value} (gone)`]);
      const pick = el("select", { title: kind === "agent" ? "Which agent" : "Like which agent, or in which folder", ariaLabel: "Agent",
        onchange: () => change(`${kind}:${pick.value === "folder" ? "~" : pick.value}`) }, ...rows.map(([v, words]) => el("option", { value: v }, words)));
      pick.value = value;
      if (!folder) return [pick];
      const dir = el("input", { type: "text", className: "dir", value: what, spellcheck: false, placeholder: "~/code/project",
        title: "Directory to run Claude Code in", onchange: () => change(writeAction(kind, dir.value)) });
      const choose = el("button", { className: "small", title: "Pick the directory", onclick: async () => {
        const r = await api("/v1/choose-folder", {}).catch(() => null);
        if (r && r.path) change(writeAction(kind, r.path));
      } }, "Choose…");
      return [pick, dir, choose];
    }
    // The target when another kind is picked: an agent's is the default agent, until another is chosen
    const newTarget = kind => kind === "agent" ? (agentInfo().agents.length ? "agent:@" : "agent:~") : writeAction(kind, "~");

    // -- the agents: a row each, and the editor in their place

    let agEdit = null, agDraft = null, agentsKey = ""; // the id of the one edited ("new"), and its fields
    function renderAgents() {
      const { agents } = agentInfo(), key = JSON.stringify([agents, claudeModels]);
      if (key === agentsKey) return;
      agentsKey = key;
      $("agentList").replaceChildren(...(agents.length ? agents.map(a => {
        const tile = el("span", { className: "tile big" });
        tile.append(window.agentView.icon("agent"));
        return el("div", { className: "ep" },
          el("div", { className: "ep-top" }, tile,
            el("div", { className: "ep-name" }, el("b", {}, a.name), el("span", {}, `${a.folder} · ${claudeWords(claudeModels, a)}`)),
            a.default ? el("span", { className: "pill ok", title: "Used where no other agent is chosen" }, "default") : ""),
          el("div", { className: "ep-row" },
            el("span", { className: "msg", title: a.used.length ? `Used by ${a.used.join(", ")}` : "" },
              a.used.length ? `Used by ${a.used[0]}${a.used.length > 1 ? ` and ${a.used.length - 1} more` : ""}` : "Not used yet"),
            a.default ? "" : el("button", { className: "small", onclick: () => saveAgent(a.id, { default: true }) }, "Make default"),
            el("button", { className: "small", onclick: () => openAgent(a.id) }, "Edit")));
      }) : [el("div", { className: "drow msg" }, "No agents yet. Add one, then choose it for a wake phrase or an endpoint.")]));
    }
    async function saveAgent(id, body) {
      try { await api("/v1/agent-list" + (id === "new" ? "" : `/${id}`), body); flash($("agMsg"), "saved"); return true; }
      catch (e) { flash($("agMsg"), e.message, true); return false; }
      finally { refresh(); }
    }
    function showAgentEditor(on) {
      $("agEditor").hidden = !on;
      $("agentList").hidden = $("agAdd").hidden = on;
    }
    function openAgent(id) {
      const a = id === "new" ? { name: "", folder: "", model: "", effort: "", cache: "", default: false, used: [] } : agentInfo().agents.find(x => x.id === id);
      if (!a) return;
      agEdit = id;
      agDraft = { model: a.model, effort: a.effort, cache: a.cache };
      $("agTitle").textContent = id === "new" ? "New agent" : `Agent: ${a.name}`;
      $("agName").value = a.name;
      $("agFolder").value = a.folder;
      $("agDefault").checked = a.default || !agentInfo().agents.length;
      $("agDefault").disabled = a.default || !agentInfo().agents.length; // another one is made the default instead
      $("agNote").textContent = id === "new" ? "Agents in the same folder each have a session of their own."
        : "A running session takes a new model, effort or cache with “new session”, or with the first prompt after a pause (Keeps context for). “Switch to sonnet” changes only the session you say it to."
          + (a.found ? " This one comes from the folder in a wake phrase. Saving it here keeps its session and the wake phrase." : "");
      $("agDelete").hidden = id === "new" || a.found;
      renderAgentFields();
      showAgentEditor(true);
      flash($("agMsg"), "");
      $("agName").focus({ preventScroll: true });
    }
    function closeAgent() { agEdit = agDraft = null; showAgentEditor(false); }
    function renderAgentFields() {
      if (!agDraft) return;
      for (const [id, key] of [["agModel", "model"], ["agEffort", "effort"], ["agCache", "cache"]]) {
        $(id).replaceChildren(...claudeChoices(claudeModels, key, agDraft).map(([value, label, off]) => el("option", { value, disabled: !!off }, label)));
        $(id).value = agDraft[key];
      }
      $("agEffortText").textContent = claudeWhy ? `Claude Code's models can't be listed now: ${claudeWhy}` : "How long it thinks before it answers";
    }
    $("agModel").onchange = e => {
      agDraft.model = e.target.value;
      const has = claudeEfforts(claudeModels, agDraft.model);
      if (has && agDraft.effort && !has.includes(agDraft.effort)) agDraft.effort = ""; // the new model doesn't have it
      renderAgentFields();
    };
    $("agEffort").onchange = e => { agDraft.effort = e.target.value; };
    $("agCache").onchange = e => { agDraft.cache = e.target.value; };
    $("addAgent").onclick = () => openAgent("new");
    $("agCancel").onclick = () => { closeAgent(); flash($("agMsg"), ""); };
    $("agChoose").onclick = async () => {
      const r = await api("/v1/choose-folder", {}).catch(() => null);
      if (r && r.path && agDraft) $("agFolder").value = r.path;
    };
    $("agSave").onclick = async () => {
      const body = { name: $("agName").value, folder: $("agFolder").value, ...agDraft };
      if ($("agDefault").checked) body.default = true;
      if (await saveAgent(agEdit, body)) closeAgent();
    };
    $("agDelete").onclick = async () => {
      if (!agEdit || !confirm(`Remove the agent “${$("agName").value}”? If it has a session of its own, that is closed.`)) return;
      try { await api(`/v1/agent-list/${agEdit}`, undefined, "DELETE"); closeAgent(); flash($("agMsg"), "removed"); }
      catch (e) { flash($("agMsg"), e.message, true); }
      refresh();
    };

    function voiceStatus(ev, phrases) {
      const state = ev ? ev.state : "off", reason = (ev && ev.reason) || "";
      switch (state) {
        case "loading": return ["loading model…", "", "The speech model takes about half a minute to load"];
        case "idle": {
          const say = (phrases || []).map(p => `“${p}”`);
          if (!say.length) return ["ready", "ok", reason || "Wake phrase off"];
          return [say.length > 2 ? "say a wake phrase" : `say ${say.join(" or ")}`, "ok", reason || say.join(", ")];
        }
        case "listening": return ["listening", "bad", reason];
        case "off": return ["off", "", reason];
        default: return [state, "bad", reason];
      }
    }

    // While voice input loads: each stage's event says where the bar starts and ends and how long the stage should take.
    function renderProgress(ev) {
      const bar = $("vProgress");
      bar.hidden = !(ev && ev.state === "loading");
      if (bar.hidden || bar.ev === ev) return;
      bar.ev = ev;
      const fill = bar.firstChild;
      bar.classList.toggle("unknown", ev.progress == null);
      fill.style.transition = "none";
      fill.style.width = ev.progress == null ? "" : `${ev.progress * 100}%`;
      if (ev.progress == null || ev.next == null) return;
      void fill.offsetWidth;
      fill.style.transition = `width ${ev.eta}s linear`;
      fill.style.width = `${ev.next * 100}%`;
    }

    const editing = id => document.activeElement === $(id);

    function renderVoice() {
      const v = voiceCfg(), hud = status.config.hud, sv = status.voice;
      $("vEnabled").checked = v.enabled;
      root.classList.toggle("voice-off", !v.enabled);
      $("vWakeOn").checked = v.wake;
      if (!editing("vSubmit")) $("vSubmit").value = v.submit_word;
      const auto = $("vAuto");
      if (![...auto.options].some(o => o.value === String(v.auto_submit))) auto.append(el("option", { value: String(v.auto_submit) }, `After ${v.auto_submit} s`));
      auto.value = String(v.auto_submit);
      const sounds = ["none", ...(sv.sounds || [])];
      if ($("vSound").dataset.key !== sounds.join()) {
        $("vSound").dataset.key = sounds.join();
        $("vSound").replaceChildren(...sounds.map(s => el("option", { value: s }, s === "none" ? "None" : s)));
      }
      $("vSound").value = v.submit_sound;
      if (!editing("vWindow")) $("vWindow").value = v.agent_window;
      const terms = [["", "System default"], ...Object.entries(sv.terminals || {})];
      if ($("vTerminal").dataset.key !== JSON.stringify(terms)) {
        $("vTerminal").dataset.key = JSON.stringify(terms);
        $("vTerminal").replaceChildren(...terms.map(([id, name]) => el("option", { value: id }, name)));
      }
      $("vTerminal").value = v.terminal || "";
      renderAgents();
      $("vHome").value = v.home_mode || "agent";
      $("hudOn").checked = hud.enabled;
      $("hudHeight").disabled = !hud.enabled;
      if (!editing("hudHeight")) $("hudHeight").value = hud.height;
      $("vStopWake").checked = v.stop_on_wake !== false;
      renderWakePhrases(v);
      renderVoices(v);

      const ev = voiceEv || { state: sv.state, reason: sv.reason };
      const phrases = v.wake && v.wake_phrases.map((w, i) => ((status.voice.wake_hears || [])[i] || {}).say || w.phrase);
      const [text, cls, tip] = voiceStatus(ev, phrases);
      $("vPill").textContent = text; $("vPill").className = "pill " + cls; $("vPill").title = tip;
      renderProgress(ev);
      const listen = $("listen");
      listen.disabled = !v.enabled || !["idle", "listening"].includes(ev.state);
      listen.textContent = ev.state === "listening" ? "Stop" : "Listen";
      listen.classList.toggle("on", ev.state === "listening");
      $("mute").textContent = sv.muted ? "Unmute mic" : "Mute mic";

      const out = $("vText"), t = transcript;
      $("live").classList.toggle("listening", ev.state === "listening");
      out.classList.toggle("ph", !(t && (t.text || t.partial)));
      if (t && (t.text || t.partial)) {
        out.replaceChildren(t.text + (t.text && t.partial ? " " : ""), el("span", { className: "partial" }, t.partial));
      } else if (ev.state === "loading" && ev.reason) {
        out.textContent = ev.reason[0].toUpperCase() + ev.reason.slice(1) + "…" + (ev.left ? ` About ${ev.left} s to go.` : "");
      } else if (sv.muted) {
        out.textContent = "The microphone is muted. Voice input is paused.";
      } else {
        const intro = phrases && phrases.length ? "Say a wake phrase" : "Click Listen";
        out.textContent = v.enabled
          ? `${intro}, talk, then say “${v.submit_word}”${v.auto_submit !== "off" ? " or go quiet (“hold on” to think)" : ""}. ` +
            "Text goes where the wake phrase says. “Scratch that” undoes a phrase, “cancel” all of it."
          : "Dictate into apps and to Claude Code, transcribed on this Mac with " + ((status.speech || {}).main_name || "a speech model") + ".";
      }
      const p = status.permissions || {};
      const missing = [["microphone", "Microphone", "voice input hears silence"], ["accessibility", "Accessibility", "it can't type into apps"]]
        .filter(([k]) => p[k] === false);
      root.querySelectorAll(".permbox").forEach(box => box.replaceChildren(...missing.map(([k, name, why]) => el("div", { className: "warnbox" },
        `macOS hasn't given this service ${name} access, so ${why}.`,
        el("button", { className: "small", onclick: () => api("/v1/open-settings", { what: k }) }, "Open Settings")))));
    }

    // -- audio endpoints: a microphone and a speaker each, and what each may do (the service checks it before anything runs)

    const CAPS = [["agent", "Claude Code agents (agent:)"], ["terminal", "New Claude Code windows (claude:)"],
                  ["type", "Typing into the app in front (type)"], ["home", "Home control (Home Assistant)"],
                  ["ask", "Quick questions (answered aloud, with web search)"]];
    const PRESET = { private: { agent: true, terminal: true, type: true, home: true, ask: true },
                     public: { agent: false, terminal: false, type: false, home: true, ask: true } };
    let epEdit = null, draft = null, epLevelTimer = null, epsKey = "";

    const stateText = st => `<span class="${st.state === "error" || st.state === "reconnecting" ? "err" : ""}">${esc(st.state)}</span>: ${esc(st.message || "")}`;

    function renderEndpoints(list) {
      const holds = new Map(((status && status.hold_key) || { endpoints: [] }).endpoints.map(h => [h.id, window.holdKey.rowWords(h)]));
      const key = JSON.stringify(list.map(e => [e.id, e.name, e.enabled, e.input, e.output, e.state, e.permissions, holds.get(e.id)]));
      if (key === epsKey) return;
      epsKey = key;
      const rows = list.map(ep => {
        const bad = ep.enabled && (["reconnecting", "error"].includes(ep.state.input.state) || ep.state.output.state === "error");
        const word = !ep.enabled ? "off" : bad ? (ep.state.input.message || ep.state.output.message || "problem") : "ready";
        const can = CAPS.filter(([k]) => ep.permissions[k]).map(([, n]) => n.split(" (")[0]);
        const words = [can.length ? can.join(", ") : "nothing", holds.get(ep.id)].filter(Boolean).join(" · ");
        const tile = el("span", { className: "tile big" });
        tile.append(window.agentView.icon(ep.kind === "local" ? "mac" : "mic"));
        return el("div", { className: "ep" + (ep.enabled ? "" : " offline") },
          el("div", { className: "ep-top" }, tile,
            el("div", { className: "ep-name" }, el("b", {}, ep.name), el("span", {}, `${ep.input} → ${ep.output}`)),
            el("span", { className: "pill " + (bad ? "bad" : ep.enabled ? "ok" : ""), title: word }, bad ? "problem" : word)),
          el("div", { className: "ep-row" },
            el("span", { className: "msg", title: "What it may do" }, words),
            el("label", { className: "switch", title: "Listen on this endpoint" },
              el("input", { type: "checkbox", checked: ep.enabled, onchange: e => saveEndpoint(ep.id, { enabled: e.target.checked }) }),
              el("span", { className: "track" })),
            el("button", { className: "small", onclick: () => openEditor(ep.id) }, "Edit")));
      });
      $("endpoints").replaceChildren(...(rows.length ? rows : [el("div", { className: "drow msg" }, "No endpoints.")]));
    }

    async function saveEndpoint(id, changes) {
      try { await api(`/v1/endpoints/${id}`, changes); flash($("epsMsg"), ""); }
      catch (e) { flash($("epsMsg"), e.message, true); }
      refresh();
    }

    function renderPerms() {
      $("epPerms").replaceChildren(...CAPS.map(([k, label]) => el("label", { className: "check" },
        el("input", { type: "checkbox", checked: !!draft.permissions[k], onchange: e => { draft.permissions[k] = e.target.checked; renderPhrases(); } }), " " + label)));
    }

    // A target is what a wake phrase does on one endpoint: the permission it needs, and its words in the picker.
    const TARGET_CAP = { type: "type", home: "home", ask: "ask", agent: "agent", claude: "terminal" };
    const TARGET_TEXT = { type: "types into the app in front", home: "controls the house (Home Assistant)",
                          ask: "answers a quick question aloud",
                          agent: "sends to the agent", claude: "opens a new Claude Code window" };
    const targetText = action => {
      const [kind, what] = readAction(action), named = agentOf(agentInfo(), action);
      if (kind !== "agent" && kind !== "claude") return TARGET_TEXT[kind];
      return `${TARGET_TEXT[kind]} ${kind === "claude" ? (named ? "like " : "in ") : ""}${named ? named.name : what || "~"}`;
    };
    // A shared phrase's target here: the endpoint's agent takes the place of the phrase's (agent_list.phrases_for)
    const targetHere = action => draft.agent && readAction(action)[0] === "agent" ? draft.agent : action;
    const allowedHere = action => draft.permissions[TARGET_CAP[readAction(action)[0]]] === true;
    const setTarget = (name, action) => {
      draft.wake_phrases = draft.wake_phrases.map(w => w.phrase.toLowerCase() === name ? { ...w, action } : w);
      renderPhrases();
    };

    // The wake phrases the endpoint answers to: all of them (null), or the ones ticked. Each ticked phrase goes to its
    // default target or to one of its own. The pickers offer only what the permissions allow. A target they don't allow is
    // flagged here, and the server refuses to save it (and would refuse it when heard).
    function renderPhrases() {
      const all = status.config.voice.wake_phrases;
      const every = draft.wake_phrases === null;
      const rows = [el("label", { className: "check" }, el("input", { type: "checkbox", checked: every, onchange: e => {
        draft.wake_phrases = e.target.checked ? null : all.map(w => ({ phrase: w.phrase, action: null })); renderPhrases(); } }), " All wake phrases")];
      for (const g of all) {
        if (every) rows.push(allRow(g));
        else rows.push(phraseRow(g, draft.wake_phrases.find(w => w.phrase.toLowerCase() === g.phrase.toLowerCase())));
      }
      $("epPhrases").replaceChildren(...rows);
    }

    // All phrases: each one's default target, flagged when this endpoint can't use it.
    function allRow(g) {
      const cells = [el("span", {}, `${g.phrase} → ${targetText(targetHere(g.action))}`)];
      if (!allowedHere(g.action)) cells.push(el("span", { className: "err" }, "not allowed here: it is refused when heard"));
      return el("div", { className: "phrase-row" }, ...cells);
    }

    // One phrase, ticked or not. Ticked, it has a target picker (its default, or one of its own), and a directory for agent:
    // and claude: targets. Its own target is kept in draft.wake_phrases as {phrase, action}; null means the default.
    function phraseRow(g, own) {
      const name = g.phrase.toLowerCase();
      const tick = el("input", { type: "checkbox", checked: !!own, onchange: e => {
        const rest = draft.wake_phrases.filter(w => w.phrase.toLowerCase() !== name);
        draft.wake_phrases = e.target.checked ? [...rest, { phrase: g.phrase, action: null }] : rest;
        renderPhrases(); } });
      const cells = [el("label", { className: "check" }, tick, " " + g.phrase)];
      if (own) {
        const pick = own.action ? readAction(own.action)[0] : "";
        const choose = el("select", { title: "Where this phrase goes on this endpoint",
          onchange: e => setTarget(name, e.target.value ? newTarget(e.target.value) : null) },
          el("option", { value: "" }, `default: ${targetText(targetHere(g.action))}`),
          ...Object.keys(TARGET_TEXT).filter(k => k === pick || draft.permissions[TARGET_CAP[k]]).map(k => el("option", { value: k },
            TARGET_TEXT[k] + (draft.permissions[TARGET_CAP[k]] ? "" : " (not allowed)"))));
        choose.value = pick;
        cells.push(choose);
        if (own.action) cells.push(...targetFields(own.action, action => setTarget(name, action)));
        if (!allowedHere(own.action || g.action)) cells.push(el("span", { className: "err" }, "not allowed here: pick another target or untick it"));
      }
      return el("div", { className: "phrase-row" }, ...cells);
    }

    // Which agent the endpoint uses. "": each wake phrase's own
    function renderEpAgent() {
      const info = agentInfo(), now = draft.agent && agentOf(info, draft.agent);
      const rows = [["", "As each wake phrase says"], ...agentChoices(info, "agent").map(([what, words]) => [`agent:${what}`, words])];
      const value = !draft.agent ? "" : readAction(draft.agent)[1] === "@" ? "agent:@" : now ? now.target : draft.agent;
      if (!rows.some(([v]) => v === value)) rows.push([value, `${value.slice(6)} (gone)`]);
      $("epAgent").replaceChildren(...rows.map(([v, words]) => el("option", { value: v }, words)));
      $("epAgent").value = value;
      $("epAgentText").textContent = "Its wake phrases that go to an agent use this one, unless they pick their own below."
        + (draft.web ? " With another agent than the notes folder's, typing on the phone's page is off." : "");
    }

    // the endpoints, or the editor in their place
    function showEditor(on) {
      $("epEditor").hidden = !on;
      $("endpoints").hidden = $("epAdd").hidden = on;
    }

    function openEditor(id) {
      const ep = id === "new" ? { name: "", enabled: true, input: "System default", output: "System default", echo_cancel: false, permissions: PRESET.public, wake_phrases: null }
        : status && status.endpoints.find(e => e.id === id);
      if (!ep) return;
      epEdit = id;
      draft = { name: ep.name, enabled: ep.enabled, input: ep.input, output: ep.output, echo_cancel: !!ep.echo_cancel, permissions: { ...ep.permissions }, agent: ep.agent || "", web: ep.kind === "web",
        wake_phrases: ep.wake_phrases ? ep.wake_phrases.map(w => ({ ...w })) : null };
      $("epTitle").textContent = id === "new" ? "New endpoint" : `Endpoint: ${ep.name}`;
      $("epName").value = draft.name;
      $("epEnabled").checked = draft.enabled;
      $("epEcho").checked = draft.echo_cancel;
      $("epEchoRow").hidden = ep.kind === "web"; // the phone's browser has its own
      $("epDelete").hidden = id === "new";
      $("epTest").disabled = id === "new";
      renderPerms();
      renderPhrases();
      renderEpAgent();
      showEditor(true);
      flash($("epsMsg"), "");
      $("epEditor").scrollIntoView({ block: "nearest" });
      $("epName").focus({ preventScroll: true });
      if (status) renderEditor(status);
    }

    function closeEditor() {
      stopEpLevel();
      epEdit = draft = null;
      holdKey.render(null);
      showEditor(false);
    }

    // The editor's device pickers and the states of its devices, on each status. The fields it's typing in aren't touched.
    function renderEditor(s) {
      if (!epEdit || !draft) return;
      fillDevices($("epIn"), [...s.audio.devices.inputs], draft.input, s.audio.default.input);
      fillDevices($("epOut"), [...s.audio.devices.outputs], draft.output, s.audio.default.output);
      holdKey.render(s.hold_key, epEdit);
      const ep = s.endpoints.find(e => e.id === epEdit);
      $("epInState").innerHTML = ep ? stateText(ep.state.input) : "-";
      $("epOutState").innerHTML = ep ? stateText(ep.state.output) : "-";
      const echo = ep && ep.state.echo;
      $("epEchoText").textContent = echo && echo.state === "error" ? echo.message : "The microphone leaves out what Dispatch plays on this speaker";
      $("epEchoText").className = echo && echo.state === "error" ? "err" : "";
    }

    function stopEpLevel() {
      if (epLevelTimer) { clearInterval(epLevelTimer); epLevelTimer = null; }
      $("epTest").textContent = "Test mic";
      $("epLevel").style.width = "0";
      $("epLevelText").textContent = "";
    }

    $("addEndpoint").onclick = () => openEditor("new");
    $("epCancel").onclick = closeEditor;
    $("epPrivate").onclick = () => { draft.permissions = { ...PRESET.private }; renderPerms(); renderPhrases(); };
    $("epPublic").onclick = () => { draft.permissions = { ...PRESET.public }; renderPerms(); renderPhrases(); };
    $("epIn").onchange = e => { draft.input = e.target.value; };
    $("epOut").onchange = e => { draft.output = e.target.value; };
    $("epAgent").onchange = e => { draft.agent = e.target.value; renderPhrases(); };
    $("epEcho").onchange = e => { draft.echo_cancel = e.target.checked; };
    $("epSave").onclick = async () => {
      const body = { name: $("epName").value, enabled: $("epEnabled").checked, input: draft.input, output: draft.output,
        permissions: draft.permissions, agent: draft.agent, wake_phrases: draft.wake_phrases };
      if (!$("epEchoRow").hidden) body.echo_cancel = draft.echo_cancel;
      try {
        if (epEdit === "new") await api("/v1/endpoints", body); else await api(`/v1/endpoints/${epEdit}`, body);
        closeEditor();
        flash($("epsMsg"), "saved");
      } catch (e) { flash($("epsMsg"), e.message, true); }
      refresh();
    };
    $("epDelete").onclick = async () => {
      if (!epEdit || epEdit === "new" || !confirm(`Delete the endpoint “${draft.name}”? Its microphone and speaker stop listening and speaking.`)) return;
      try { await api(`/v1/endpoints/${epEdit}`, undefined, "DELETE"); closeEditor(); flash($("epsMsg"), "deleted"); }
      catch (e) { flash($("epsMsg"), e.message || "could not delete it", true); }
      refresh();
    };
    $("epTest").onclick = () => {
      if (epLevelTimer) return stopEpLevel();
      $("epTest").textContent = "Stop test";
      const id = epEdit;
      epLevelTimer = setInterval(async () => {
        try {
          const l = await api(`/v1/audio/level?endpoint=${encodeURIComponent(id)}`);
          $("epLevel").style.width = Math.min(100, Math.round(Math.sqrt(l.rms) * 250)) + "%";
          $("epLevelText").textContent = `level ${l.rms.toFixed(3)} (peak ${l.peak.toFixed(2)})`;
        } catch (e) { $("epLevelText").textContent = e.message; }
      }, 200);
    };

    // The wake phrases, each with what it does. Rebuilt only when the saved phrases change, so a field keeps its focus.
    function renderWakePhrases(v) {
      const table = $("wake");
      table.classList.toggle("off", !v.wake);
      const hears = (status.voice || {}).wake_hears; // what each pattern hears; an older service has none, and reads no patterns
      $("wakeHelp").hidden = !hears;
      const key = JSON.stringify([v.wake_phrases, hears, agentInfo().agents.map(a => [a.id, a.name, a.target, a.default])]);
      if (table.dataset.key === key) return;
      table.dataset.key = key;
      const phrases = v.wake_phrases;
      const change = (n, w) => setVoice({ wake_phrases: phrases.map((p, i) => i === n ? { ...p, ...w } : p) });
      const remove = n => setVoice({ wake_phrases: phrases.filter((_, i) => i !== n) });
      const rows = phrases.map((w, n) => {
        const [kind] = readAction(w.action);
        const wrong = refused && refused.n === n, said = wrong ? [] : ((hears || [])[n] || {}).hears || [];
        const phrase = el("input", { type: "text", className: "phrase" + (wrong ? " err pattern" : said.length ? " pattern" : ""), value: wrong ? refused.phrase : w.phrase,
          spellcheck: false, placeholder: "hey claude", onchange: () => {
            if (!phrase.value.trim()) return remove(n);
            refused = { n, phrase: phrase.value };
            change(n, { phrase: phrase.value });
          } });
        const does = el("select", { title: "What this wake phrase does", onchange: () => change(n, { action: newTarget(does.value) }) },
          el("option", { value: "type" }, "types into the app in front"),
          el("option", { value: "claude" }, "opens a new Claude Code window"),
          el("option", { value: "agent", title: "Claude Code kept running in screen, in auto mode; “clear context”, “new session” or “switch to sonnet” manage it" },
            "sends to the agent"),
          el("option", { value: "home", title: "Home Assistant's Assist: what's said is sent to it and its reply is spoken" },
            "controls the house (Home Assistant)"),
          el("option", { value: "ask", title: "One sentence, sent when it ends and answered aloud by Claude Sonnet, which can search the web in the Claude Chrome" },
            "answers a quick question aloud"));
        does.value = kind;
        const cells = [phrase, does, ...targetFields(w.action, action => change(n, { action }))];
        cells.push(el("span", { className: "spacer" }),
          el("button", { className: "small", title: "Remove this wake phrase", onclick: () => remove(n) }, "✕"));
        if (said.length) cells.push(el("small", { className: "hears" }, hearsText(said)));
        return el("div", { className: "drow wrow" }, ...cells);
      });
      table.replaceChildren(...rows);
    }

    $("vEnabled").onchange = e => setVoice({ enabled: e.target.checked });
    $("vWakeOn").onchange = e => setVoice({ wake: e.target.checked });
    $("vSubmit").onchange = e => setVoice({ submit_word: e.target.value });
    $("vAuto").onchange = e => setVoice({ auto_submit: e.target.value });
    $("vSound").onchange = e => { if (e.target.value !== "none") api("/v1/audio/chime", { sound: e.target.value }).catch(() => {}); setVoice({ submit_sound: e.target.value }); };
    $("vSoundPlay").onclick = () => $("vSound").value !== "none" && api("/v1/audio/chime", { sound: $("vSound").value }).catch(e => say(e.message));
    $("vWindow").onchange = e => setVoice({ agent_window: Number(e.target.value) || 30 });
    $("vTerminal").onchange = e => setVoice({ terminal: e.target.value || null });
    $("vHome").onchange = e => setVoice({ home_mode: e.target.value });
    $("vStopWake").onchange = e => setVoice({ stop_on_wake: e.target.checked });
    $("hudOn").onchange = e => setHud({ enabled: e.target.checked });
    $("hudHeight").onchange = e => setHud({ height: Number(e.target.value) || 50 });
    $("addWake").onclick = () => {
      const phrases = voiceCfg().wake_phrases, used = new Set(phrases.map(w => w.phrase.toLowerCase()));
      let phrase = "hey computer";
      for (let n = 2; used.has(phrase); n++) phrase = `hey computer ${n}`;
      setVoice({ wake_phrases: [...phrases, { phrase, action: "type" }] });
    };
    // -- enrolled voices (GET /v1/voices): fetched now and then, and every second while one is being recorded
    let voices = null, voicesAt = 0, voicesTimer = null;
    async function loadVoices(force) {
      if (!force && Date.now() - voicesAt < 5000) return;
      voicesAt = Date.now();
      try { voices = await api("/v1/voices"); } catch (e) { return; }
      if (status) renderVoices(voiceCfg());
    }
    // The enrolled voices, a row each, with its recordings in a fold: where and when, how well it matches the voice's other
    // recordings, and what was said in it
    const openVoices = new Set(); // the names whose recordings are shown
    function voiceRows(when, plural) {
      const rows = [];
      for (const x of voices.voices) {
        rows.push(el("div", { className: "drow vrow" },
          el("b", {}, x.name),
          el("span", { className: "msg" }, `${x.seconds || "?"} s recorded, ${plural(x.samples, "sample")}`),
          el("span", { className: "spacer" }),
          el("button", { className: "small", title: "Record more of this voice (adds a recording to it)", onclick: () => { $("vEnrollName").value = x.name; enroll(); } }, "+ More"),
          el("button", { className: "small", title: "Forget this voice", onclick: () => forgetVoice(x.name) }, "✕")));
        const kept = el("details", { className: "more", open: openVoices.has(x.name), ontoggle: e => { if (e.target.open) openVoices.add(x.name); else openVoices.delete(x.name); } },
          el("summary", {}, plural(x.enrollments.length, "recording")));
        for (const e of x.enrollments) {
          const where = e.endpoint ? `${e.endpoint}${e.mic && e.mic !== e.endpoint ? ` (${e.mic})` : ""}` : "mic not kept";
          const fit = e.fit == null ? "" : el("span", { className: e.fit < 0.5 ? "low" : "", title: "Similarity with the closest of this voice's other recordings: a low one sounds unlike the rest (another mic, far away, or someone else)" }, ` · matches the others ${e.fit}`);
          kept.append(el("div", { className: "vrec" },
            el("span", { className: "when" }, `${e.id}. ${when(e.added)}`),
            el("div", { className: "what" }, el("div", {}, `${e.kind === "wake" ? "wake word · " : ""}${where} · ${e.seconds || "?"} s · ${plural(e.samples, e.kind === "wake" ? "saying" : "sample")}`, fit),
              el("div", { className: "said" }, e.text ? `“${e.text}”` : e.text === "" ? "(no words heard)" : "")),
            el("button", { className: "small", title: "Forget this recording", onclick: () => forgetVoice(x.name, e.id) }, "✕")));
        }
        rows.push(kept);
      }
      if (!rows.length) rows.push(el("div", { className: "drow msg" }, "No voice enrolled: the voice check is off."));
      return rows;
    }
    function renderVoices(v) {
      loadVoices(false);
      $("vSpkOn").checked = v.speaker_check;
      $("vSpkWake").checked = v.speaker_wake;
      if (!editing("vSpkThr")) $("vSpkThr").value = v.speaker_threshold;
      if (!editing("vSpkWakeThr")) $("vSpkWakeThr").value = v.speaker_wake_threshold ?? 0.6;
      const eps = status.endpoints.filter(e => e.enabled && e.running).map(e => e.name);
      if ($("vEnrollEp").dataset.key !== eps.join()) {
        $("vEnrollEp").dataset.key = eps.join();
        $("vEnrollEp").replaceChildren(...eps.map(n => el("option", { value: n }, n)));
      }
      if (!voices) return;
      const lat = voices.latency;
      $("vSpkInfo").textContent = !voices.ready ? "" : !voices.loaded ? "the speaker model didn't load: prompts end on silence alone"
        : lat ? `${lat.median_ms} ms a check (95%: ${lat.p95_ms} ms)` : "";
      const when = t => t ? new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "earlier";
      const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
      const list = JSON.stringify(voices.voices);
      if ($("voices").dataset.key !== list) {
        $("voices").dataset.key = list;
        $("voices").replaceChildren(...voiceRows(when, plural));
      }
      const e = voices.enrollment, msg = $("vEnrollMsg");
      const recording = e && e.state === "recording";
      const wake = e && e.kind === "wake";
      $("vEnroll").textContent = recording && !e.test && !wake ? "Cancel" : "Record";
      $("vTry").textContent = recording && e.test && !wake ? "Cancel" : "Try my voice";
      $("vEnrollWake").textContent = recording && !e.test && wake ? "Cancel" : "Record wake word";
      $("vTryWake").textContent = recording && e.test && wake ? "Cancel" : "Try wake word";
      $("vTry").hidden = !voices.voices.length;
      $("vTryWake").hidden = !voices.voices.some(x => x.enrollments.some(r => r.kind === "wake"));
      const said = e && e.text ? ` Heard: “${e.text}”` : "";
      if (!e) msg.textContent = "";
      else if (recording && e.test && wake) flash(msg, `Listening on ${e.endpoint}: say the wake word once, then pause…`, false);
      else if (recording && wake) flash(msg, `Recording ${e.name}’s wake word on ${e.endpoint}: say it as you would to wake Dispatch (each wording in turn, if it has several), with a second’s pause after each, ${e.count} times (heard ${e.clips || 0} of ${e.count})…`, false);
      else if (recording && e.test) flash(msg, `Listening on ${e.endpoint}: say something until the second chime (${e.seconds} s of speech)…`, false);
      else if (recording) flash(msg, `Recording ${e.name} on ${e.endpoint}: talk normally until the second chime (${e.seconds} s of speech)…`, false);
      else if (e.state === "done" && e.test) flash(msg, `Closest${wake ? " wake word" : ""}: ${e.voice}, similarity ${e.score} (threshold ${e.threshold ?? voices.threshold}): ${e.enrolled ? "an enrolled voice" : wake ? "not an enrolled voice, it wouldn't wake with the wake check on" : "not an enrolled voice, it would be left out of a prompt"}.${said}`, !e.enrolled);
      else if (e.state === "done") flash(msg, `Enrolled ${e.name}${wake ? "’s wake word" : ""}: ${e.heard} s, ${plural(e.samples, wake ? "saying" : "sample")}.${said}`, false);
      else flash(msg, `${e.test ? "Trying the voice" : `Enrolling ${e.name}`} failed: ${e.error}`, true);
      clearTimeout(voicesTimer);
      if (recording) voicesTimer = setTimeout(() => loadVoices(true), 1000);
    }
    async function enroll(wake) {
      const name = $("vEnrollName").value.trim();
      if (!name) return flash($("vEnrollMsg"), "Give the voice a name first.", true);
      const kind = wake ? { kind: "wake", count: 5 } : {};
      try { await api("/v1/voices/enroll", { name, endpoint: $("vEnrollEp").value || null, seconds: 12, ...kind }); }
      catch (e) { return flash($("vEnrollMsg"), e.message, true); }
      loadVoices(true);
    }
    async function tryVoice(wake) {
      try { await api("/v1/voices/test", { endpoint: $("vEnrollEp").value || null, seconds: 4, ...(wake ? { kind: "wake" } : {}) }); }
      catch (e) { return flash($("vEnrollMsg"), e.message, true); }
      loadVoices(true);
    }
    async function forgetVoice(name, id) {
      if (!confirm(id ? `Forget recording ${id} of ${name}?` : `Forget the voice ${name}?`)) return;
      const path = `/v1/voices/${encodeURIComponent(name)}` + (id ? `/enrollments/${encodeURIComponent(id)}` : "");
      try { await api(path, undefined, "DELETE"); } catch (e) {}
      loadVoices(true);
    }
    $("vSpkOn").onchange = e => setVoice({ speaker_check: e.target.checked });
    $("vSpkWake").onchange = e => setVoice({ speaker_wake: e.target.checked });
    $("vSpkThr").onchange = e => setVoice({ speaker_threshold: Number(e.target.value) });
    $("vSpkWakeThr").onchange = e => setVoice({ speaker_wake_threshold: Number(e.target.value) });
    const recordingNow = () => voices && voices.enrollment && voices.enrollment.state === "recording";
    const cancelRecording = () => api("/v1/voices/enroll/cancel", {}).then(() => loadVoices(true));
    $("vEnroll").onclick = () => recordingNow() ? cancelRecording() : enroll();
    $("vTry").onclick = () => recordingNow() ? cancelRecording() : tryVoice();
    $("vEnrollWake").onclick = () => recordingNow() ? cancelRecording() : enroll(true);
    $("vTryWake").onclick = () => recordingNow() ? cancelRecording() : tryVoice(true);

    $("listen").onclick = () => api("/v1/voice/command", { cmd: "toggle" }).catch(e => say(e.message));

    // -- status

    function render(s) {
      status = s;
      const inp = s.audio.input, out = s.audio.output, v = s.voice;
      const bad = inp.state === "reconnecting" || inp.state === "error" || out.state === "error";
      let dot = "ok", summary = "";
      if (v.state === "listening") summary = "listening";
      else if (v.state === "loading") { summary = "loading voice input"; dot = "warn"; }
      else if (v.state === "off") summary = v.reason || "voice input off";
      else summary = "idle";
      if (bad) { dot = "bad"; summary = (inp.message || out.message || "audio problem"); }
      if (s.tts.speaking && !bad) summary = "speaking; " + summary;
      $("dot").className = "dot " + dot;
      $("summary").textContent = summary;
      renderVoice();
      speechModels.render(s.speech);
      $("tReady").textContent = s.tts.ready ? "ready" : (s.tts.load_error ? "failed: " + s.tts.load_error : "loading");
      $("tReady").className = "pill " + (s.tts.ready ? "ok" : s.tts.load_error ? "bad" : "");
      $("tSpeaking").textContent = s.tts.speaking ? "yes" : "no";
      $("tQueued").textContent = s.tts.queued;
      const tv = s.tts.voice || {};
      showPlaces(s.config);
      if (!editing("ttsVoice")) $("ttsVoice").value = tv.voice || "";
      if (!editing("ttsSpeed")) $("ttsSpeed").value = tv.speed || "";
      renderEndpoints(s.endpoints);
      renderEditor(s);
    }

    async function refresh() {
      try { render(await api("/status")); }
      catch (e) { $("dot").className = "dot bad"; $("summary").textContent = "service not responding (" + e.message + ")"; }
    }

    function addEvent(line) {
      const pre = $("events");
      pre.textContent += line + "\n";
      const lines = pre.textContent.split("\n");
      if (lines.length > 200) pre.textContent = lines.slice(-200).join("\n");
      pre.scrollTop = pre.scrollHeight;
    }
    // The service's events (/api/desk/events, all of them): the voice state and what's being dictated, a kept phrase
    // (the Transcripts tab), and every event as a line in Recent events. The Agent page has its own (app.js).
    function startEvents() {
      if (events) return;
      events = new EventSource("/api/desk/events");
      events.onmessage = m => {
        let e; try { e = JSON.parse(m.data); } catch (x) { return; }
        const t = new Date().toLocaleTimeString();
        if (e.event === "settings") { if (status) { status.config = e.config; renderVoice(); } return; }
        if (e.event === "agent-transcript" || e.event === "subagents" || e.event === "workers") return;
        if (e.event === "history") { trChanged(); return; }
        if (e.channel === "schedule") { addEvent(`${t} schedule ${e.event}: ${e.text || ""}`); return; }
        if (e.event === "transcript") {
          transcript = e; if (status) renderVoice();
          if (e.text || e.partial) addEvent(`${t} transcript: ${e.text || ""} ${e.partial ? "... " + e.partial : ""}`);
          return;
        }
        if (e.event === "voice") {
          voiceEv = e; if (e.state !== "listening") transcript = null;
          if (e.state !== "loading") addEvent(`${t} voice: ${e.state}${e.reason ? " (" + e.reason + ")" : ""}`);
          if (status) renderVoice();
          return;
        }
        if (e.event === "audio" || e.channel === "audio") { addEvent(`${t} audio: ${e.event === "input" || e.event === "output" ? e.event + " " + e.state + " " + (e.message || "") : e.event}`); refresh(); return; }
        addEvent(`${t} ${e.event}: ${e.text || e.message || e.name || e.app || ""}`);
        if (e.event === "error") say(e.message || "");
        if (e.event === "error" || e.event === "submitted" || e.event === "agent") refresh();
      };
      events.onerror = () => {}; // EventSource reconnects by itself
    }

    // Activity tab: "Recent events", the watchdog and the log fold away (open by default, as the page is theirs alone;
    // remembered per browser). They keep filling while closed; opening one scrolls it to the latest lines.
    root.querySelectorAll("details.fold").forEach(d => {
      const key = "nv.desk.fold." + d.dataset.fold;
      d.open = true;
      try { d.open = localStorage.getItem(key) !== "closed"; } catch (e) {}
      d.addEventListener("toggle", () => {
        try { localStorage.setItem(key, d.open ? "open" : "closed"); } catch (e) {}
        if (d.open) { const pre = d.querySelector("pre"); pre.scrollTop = pre.scrollHeight; }
      });
    });

    async function refreshLog() {
      try {
        const r = await api("/v1/log?lines=120");
        const pre = $("log"); const atBottom = !pre.clientHeight || pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
        pre.textContent = r.lines.join("\n");
        if (atBottom) pre.scrollTop = pre.scrollHeight;
      } catch (e) {}
    }

    // The watchdog (GET /v1/watchdog): its last check with each job's state and restarts in the last day, then its events,
    // in the same form as the recent events. The watchdog writes them itself, so they show after the service has hung.
    function watchdogAgo(sec) { return sec < 90 ? Math.round(sec) + " s" : sec < 5400 ? Math.round(sec / 60) + " min" : Math.round(sec / 3600) + " h"; }
    async function refreshWatchdog() {
      try {
        const r = await api("/v1/watchdog?limit=200");
        const st = r.state;
        const lines = !st ? ["not reporting yet (make watchdog-restart)"] : [
          `checked ${watchdogAgo(r.now - st.checked)} ago${st.dry_run ? " (dry run)" : ""}`,
          ...Object.entries(st.jobs || {}).map(([label, j]) => {
            const n = (r.restarts || {})[label] || {};
            return `${label} ${j.summary}${j.detail ? " (" + j.detail + ")" : ""}; restarts in the last day: ${n.restart || 0}, `
              + `audio restarts: ${n["audio restart"] || 0}`;
          }),
        ];
        $("watchdogStatus").textContent = lines.join("\n");
        const pre = $("watchdogEvents"); const atBottom = !pre.clientHeight || pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
        pre.textContent = r.events.map(e => `${new Date(e.t * 1000).toLocaleTimeString()} ${e.kind}: ${e.text}`).join("\n");
        if (atBottom) pre.scrollTop = pre.scrollHeight;
      } catch (e) {}
    }

    $("stop").onclick = () => api("/v1/audio/stop", {}).then(refresh).catch(e => alert(e.message));
    $("restartAudio").onclick = async () => { try { await api("/v1/audio/restart", {}); } catch (e) { alert(e.message); } setTimeout(refresh, 500); };
    $("restart").onclick = async () => {
      if (!confirm("Restart the Dispatch service? It comes back in a few seconds.")) return;
      try { await api("/v1/service/restart", {}); } catch (e) {}
      $("summary").textContent = "restarting..."; setTimeout(refresh, 4000);
    };
    $("mute").onclick = () => api("/v1/config", { muted: !(status && status.voice.muted) }).then(refresh).catch(e => alert(e.message));
    $("saveTts").onclick = async () => {
      try {
        await api("/v1/config", { tts: { voice: $("ttsVoice").value.trim(), speed: parseFloat($("ttsSpeed").value) } });
        flash($("ttsMsg"), "saved");
      } catch (e) { flash($("ttsMsg"), e.message, true); }
      refresh();
    };
    // -- Transcripts: what each endpoint heard, newest first, by day (GET /v1/transcripts; kept 30 days)

    const TR_OUTCOMES = {
      sent: ["sent", "ok"], dictated: ["dictated", "ok"], woke: ["woke", ""], empty: ["nothing said", ""],
      dropped: ["not sent", "bad"], refused: ["refused", "bad"], ignored: ["not for us", ""],
      cancelled: ["cancelled", ""], scratched: ["scratched", ""], held: ["held", ""],
      command: ["session command", ""], clear: ["cleared", ""], new: ["new session", ""], "other-voice": ["other voice", ""],
      rejected: ["Dispatch dropped it", "bad"], "own-voice": ["Dispatch dropped it", "bad"], // a false wake, or its own voice (rules.py)
      answered: ["answered", "ok"],
    };
    // The wake phrase's own judgement (against the wake-word recordings, or as speech without them), for a pill's title
    const trWake = w => w ? `; wake: ${w.enrolled ? "" : "not "}${esc(w.voice)} ${w.score} (${w.by === "wake" ? "by the wake-word recordings" : "as speech"})` : "";
    // The phrase's voice (speaker.py): the enrolled voice it matched and the similarity, or the closest when none did
    function trVoice(sp) {
      if (!sp) return "";
      const cut = (sp.cut ? `, ${sp.cut} s in another voice left out` : "") + trWake(sp.wake);
      return sp.enrolled ? `<span class="pill" title="similarity ${sp.score}${cut}">${esc(sp.voice)} ${sp.score}${sp.cut ? " ✂" : ""}</span>`
        : `<span class="pill" title="closest: ${esc(sp.voice)}, similarity ${sp.score}">other voice ${sp.score}</span>`;
    }
    const tr = { rows: [], next: null, since: null, shown: false, timer: null };

    // "agent:~/notes" -> "Claude Code: ~/notes"; the app in front, the house and the rest in words
    function trTarget(action) {
      const a = action || "type";
      if (a === "type") return "app in front";
      if (a === "home") return "house";
      if (a === "ask") return "quick question";
      const [kind, what] = readAction(a);
      if (kind === "claude" || kind === "agent") return (kind === "claude" ? "new Claude Code: " : "Claude Code: ") + (what || "~").replace(/ \[(?:agent=)?(.+)\]$/, " ($1)");
      return a;
    }
    function trDay(d) {
      const day = new Date(d.getFullYear(), d.getMonth(), d.getDate()), today = new Date();
      const days = Math.round((new Date(today.getFullYear(), today.getMonth(), today.getDate()) - day) / 86400000);
      return days === 0 ? "Today" : days === 1 ? "Yesterday" : d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short" });
    }
    function trSince(range) {
      const now = Date.now() / 1000;
      if (range === "hour") return now - 3600;
      if (range === "week") return now - 7 * 86400;
      if (range === "today") return new Date(new Date().setHours(0, 0, 0, 0)).getTime() / 1000;
      return null;
    }
    const TR_PROMPT = { sent: "sent", dropped: "not sent", cancelled: "cancelled", scratched: "dropped", answered: "answer", rejected: "not sent" };
    // A second model's view of what was heard, when an agent asked for it (or, before that, of every phrase), from the
    // records' checks. Without one there is no badge: only one model heard it. by: who heard it (speech_models.names).
    function trBadge(agreement, silent, by, n = 1) {
      if (silent) return `<span class="pill bad">${n > 1 ? n + " × " : ""}${esc(by.second)} heard nothing</span>`;
      if (agreement == null) return "";
      const tone = agreement < 0.5 ? "bad" : agreement < 0.8 ? "warn" : "ok";
      return `<span class="pill ${tone}">agree ${Math.round(agreement * 100)}%</span>`;
    }
    function trCheckBadge(c, text, by) {
      if (!c || c.text === undefined) return "";
      if (c.heard_nothing) return text && text.trim() ? trBadge(null, true, by) : "";
      return trBadge(c.agreement, false, by);
    }
    // What was heard: with a check, both models' texts on labelled lines (the main model's is the one that's used), the
    // words they don't share highlighted, and the second one's confidence; without one, just the text
    // The two texts word by word, from the alignment (check.align): [main line, second line]. A word the models share
    // is plain; a near-miss is lightly marked, its tooltip the other model's word; a word only one of them wrote, or a pair
    // that differs, is marked strongly. Each word is dimmed the less sure or the quieter it was (trSignal). marks: false
    // leaves the differences unmarked (a group's texts), only dimmed.
    function trLines(cols, by, marks = true) {
      const side = who => cols.filter(c => c[who] != null).map(c => {
        const w = c[who], st = marks ? c[3] : "same", q = trSignal(c[4], who);
        const tip = [st === "near" ? `${who ? by.main : by.second}: ` + (c[1 - who] || "") : "", q ? q.title : ""].filter(Boolean).join(" · ");
        const at = (tip ? ` title="${esc(tip)}"` : "") + (q ? q.style : "");
        if (st === "same") return q ? `<span class="wq"${at}>${esc(w)}</span>` : esc(w);
        if (st === "near") return `<span class="near${q ? " wq" : ""}"${at}>${esc(w)}</span>`;
        return `<mark${q ? ` class="wq"` : ""}${at}>${esc(w)}</mark>`;
      }).join(" ");
      return [side(0), side(1)];
    }
    const trBy = r => r.by || { main: "Canary", second: "Parakeet" };
    function trSaid(text, c, by) {
      if (!c || c.text === undefined) return `<div class="said">${esc(text) || "<i>no words</i>"}</div>`;
      const cols = c.alignment || [];
      const conf = c.mean_confidence == null ? "" : `confidence ${c.mean_confidence.toFixed(2)}, lowest ${c.min_confidence.toFixed(2)}`;
      const meta = [conf, c.ms == null ? "" : `${Math.round(c.ms)} ms`].filter(Boolean).join(" · ");
      const sents = c.sentences || [];
      if (sents.length > 1) { // each sentence with its own score (a weak one coloured); the model's timing once below
        return sents.map(s => {
          const [a, b] = trLines(cols.slice(s.from, s.to), by);
          return `<div class="said two"><span class="who">${esc(by.main)}</span><span>${a || "<i>nothing</i>"}<span class="pct${s.agreement < 0.5 ? " weak" : ""}">${Math.round(s.agreement * 100)}%</span></span>
            <span class="who">${esc(by.second)}</span><span class="pk">${b || "<i>nothing</i>"}</span></div>`;
        }).join("") + (meta ? `<div class="said"><span class="meta">${esc(meta)}</span></div>` : "");
      }
      const [a, b] = trLines(cols, by);
      return `<div class="said two"><span class="who">${esc(by.main)}</span><span>${a || esc(text) || "<i>no words</i>"}</span>
        <span class="who">${esc(by.second)}</span><span class="pk">${b || "<i>nothing</i>"}${meta ? `<span class="meta">${esc(meta)}</span>` : ""}</span></div>`;
    }
    // A group's texts: the main model's joined, and the second's joined from its parts' checks (when any part has one), each
    // part's words dimmed by their confidence and volume where its check has them (trLines)
    function trGroupSaid(g) {
      const checked = g.parts.filter(p => p.check && p.check.text !== undefined);
      const by = trBy(g);
      if (!checked.length) return trSaid(g.text);
      const part = (p, who) => {
        const cols = (p.check && p.check.alignment) || [];
        return cols.some(c => c[4]) ? trLines(cols, by, false)[who] : esc(who ? p.check.text : p.text);
      };
      const said = g.parts.filter(p => p.text).map(p => part(p, 0)).join(" ");
      const pk = checked.filter(p => p.check.text).map(p => part(p, 1)).join(" ");
      return `<div class="said two"><span class="who">${esc(by.main)}</span><span>${said || "<i>no words</i>"}</span>
        <span class="who">${esc(by.second)}</span><span class="pk">${pk || "<i>nothing</i>"}</span></div>`;
    }
    function trRow(r) {
      const [label, tone] = TR_OUTCOMES[r.outcome] || [r.outcome, ""];
      const d = new Date(r.ts * 1000);
      const quiet = r.outcome === "ignored" || r.outcome === "other-voice" ? " quiet" : "";
      const secs = r.seconds ? `${r.seconds} s` : "";
      const heard = r.typed ? `<span class="pill">typed</span>` : r.wake ? `<span class="pill">heard “${esc(r.wake)}”</span>` : "";
      return `<li class="tr-row${quiet}">
        <div class="top"><time>${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>
          <span class="pill">${esc(r.endpoint_name)}</span><span class="pill">${esc(trTarget(r.action))}</span>${heard}
          <span class="pill ${tone}">${esc(label)}</span>${trVoice(r.speaker)}${trIgnored(r)}${trCheckBadge(r.check, r.text, trBy(r))}${secs ? `<span>${secs}</span>` : ""}</div>
        ${trSaid(r.text, r.check, trBy(r))}
        ${r.prompt && TR_PROMPT[r.outcome] ? `<div class="sent">${TR_PROMPT[r.outcome]}: ${esc(r.prompt)}</div>` : ""}
        ${r.reason ? `<div class="why">${esc(r.reason)}</div>` : ""}${trHaiku(r)}
      </li>`;
    }
    // A prompt its agent dropped as not really said (`dispatch heard ignore`, transcripts.History.ignore)
    function trIgnored(r) {
      if (!r.ignored) return "";
      return `<span class="pill bad" title="${esc(r.ignored.reason || "")}">agent ignored it</span>`;
    }
    // Claude Haiku's check of a prompt the false-wake rules flagged (judge.py), as a line
    function trHaiku(r) {
      const j = haikuWords(r);
      return j ? `<div class="why">${esc(j.said)}${j.would ? ` <span class="pill warn">would have dropped it</span>` : ""}</div>` : "";
    }
    // The voices a group's phrases matched, once each with their lowest similarity, and how many phrases in another voice were left out
    function trGroupVoices(g) {
      const own = g.parts.filter(p => p.speaker && p.speaker.enrolled), other = g.parts.filter(p => p.outcome === "other-voice");
      const names = [...new Set(own.map(p => p.speaker.voice))];
      const cut = g.parts.reduce((n, p) => n + ((p.speaker && p.speaker.cut) || 0), 0);
      return names.map(n => {
        const scores = own.filter(p => p.speaker.voice === n).map(p => p.speaker.score);
        const wake = own.find(p => p.speaker.voice === n && p.speaker.wake);
        const title = `similarity ${scores.join(", ")}${cut ? `; ${Math.round(cut * 10) / 10} s in another voice left out` : ""}${trWake(wake && wake.speaker.wake)}`;
        return `<span class="pill" title="${title}">${esc(n)} ${Math.min(...scores)}${cut ? " ✂" : ""}</span>`;
      }).join("")
        + (other.length ? `<span class="pill" title="phrases in a voice that isn't enrolled, not part of the prompt">${other.length} × other voice</span>` : "");
    }
    // A group (one voice session, from its wake phrase to what ended it, see transcripts.py) is one row like a phrase's:
    // the wake heard, how it ended, all that was heard, and what was sent or cancelled.
    function trGroup(g) {
      const time = t => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
      const span = g.end - g.start >= 1 ? ` – ${time(g.end)}` : "";
      const last = g.parts[g.parts.length - 1], woke = g.parts.find(p => p.wake);
      const [label, tone] = TR_OUTCOMES[last.outcome] || [last.outcome, ""];
      const heard = woke ? `<span class="pill">heard “${esc(woke.wake)}”</span>` : "";
      const ended = g.parts.filter(p => p.prompt && TR_PROMPT[p.outcome]).pop();
      const why = g.parts.map(p => p.reason).filter(Boolean).pop();
      const quiet = Object.keys(g.outcomes).every(o => o === "ignored") ? " quiet" : "";
      // the agreement over the whole group, how many parts disagree badly on their own, and how many the second model heard nothing in
      const checks = (g.agreement != null ? trBadge(g.agreement, false, trBy(g)) : "")
        + (g.weak ? `<span class="pill warn">${g.weak} × differs</span>` : "") + (g.silent ? trBadge(null, true, trBy(g), g.silent) : "");
      return `<li class="tr-row${quiet}">
        <div class="top"><time>${time(g.start)}${span}</time>
          <span class="pill">${esc(g.endpoint_name)}</span><span class="pill">${g.targets.map(a => esc(trTarget(a))).join(", ")}</span>${heard}<span class="pill ${tone}">${esc(label)}</span>${trGroupVoices(g)}${g.parts.map(trIgnored).join("")}${checks}</div>
        ${trGroupSaid(g)}
        ${ended ? `<div class="sent">${TR_PROMPT[ended.outcome]}: ${esc(ended.prompt)}</div>` : ""}
        ${why ? `<div class="why">${esc(why)}</div>` : ""}${g.parts.map(trHaiku).join("")}
      </li>`;
    }
    function trRender() {
      const list = $("trList");
      let html = "", day = null;
      for (const r of tr.rows) {
        const at = r.parts ? r.start : r.ts; // a group's first phrase, or a phrase's own time
        const label = trDay(new Date(at * 1000));
        if (label !== day) { html += `${day === null ? "" : "</ol></li>"}<li class="day"><h2 class="section">${esc(label)}</h2><ol class="dwell">`; day = label; }
        html += !r.parts ? trRow(r) : r.parts.length === 1 ? trRow(r.parts[0]) : trGroup(r);
      }
      if (day !== null) html += "</ol></li>";
      if (!tr.rows.length) html = `<li class="tr-note">${tr.loaded ? "Nothing heard in this time range." : "Loading…"}</li>`;
      list.innerHTML = html;
      $("trCount").textContent = tr.rows.length ? `${tr.rows.length} shown${tr.next ? ", more" : ""}` : "";
      $("trMore").hidden = !tr.next;
    }
    function trFillEndpoints() {
      const sel = $("trEndpoint");
      const eps = status ? status.endpoints : [];
      const key = JSON.stringify(eps.map(e => [e.id, e.name]));
      if (sel.dataset.key === key) return;
      const chosen = sel.value;
      sel.dataset.key = key;
      sel.innerHTML = `<option value="all">All endpoints</option>` + eps.map(e => `<option value="${esc(e.id)}">${esc(e.name)}</option>`).join("");
      sel.value = [...sel.options].some(o => o.value === chosen) ? chosen : "all";
    }
    // A fresh page (more = false) keeps the range it was asked with; "Load older" follows the same range.
    async function loadTranscripts(more) {
      trFillEndpoints();
      if (!more) tr.since = trSince($("trRange").value);
      const params = new URLSearchParams({ endpoint: $("trEndpoint").value, limit: "50", group: "1" });
      if (tr.since != null) params.set("since", tr.since.toFixed(3));
      if (more && tr.next) params.set("before", tr.next);
      try {
        const r = await api("/v1/transcripts?" + params);
        tr.rows = more ? tr.rows.concat(r.transcripts) : r.transcripts;
        tr.next = r.next;
        tr.loaded = true;
        flash($("trMsg"), "");
      } catch (e) { flash($("trMsg"), e.message, true); }
      trRender();
    }
    // A phrase was kept while the tab is open: show it, once the burst of them has settled
    function trChanged() {
      if (shown !== "transcripts") return;
      clearTimeout(tr.timer);
      tr.timer = setTimeout(() => loadTranscripts(false), 400);
    }
    $("trEndpoint").onchange = () => loadTranscripts(false);
    $("trRange").onchange = () => loadTranscripts(false);
    $("trRefresh").onclick = () => loadTranscripts(false);
    $("trMore").onclick = () => loadTranscripts(true);

    // Status tab: the checks of every service (GET /v1/status), refreshed every few seconds while the tab is shown, by
    // service (serviceOf, below). The companion site's state among the settings comes from them too
    async function loadStatus() {
      if (shown !== "status" && open !== "notes") return;
      const AV = window.agentView;
      try {
        const st = await api("/v1/status");
        const c = st.counts;
        const worst = c.down ? "bad" : c.warn ? "warn" : "ok";
        const tile = $("statusTile");
        tile.className = `tile big ${worst}`;
        tile.replaceChildren(AV.icon(worst === "ok" ? "check" : "alert"));
        const look = c.warn + c.down;
        $("statusHead").textContent = statusHeadline(c);
        $("notesState").textContent = notesState(st.groups);
        $("statusSummary").textContent = [look ? `${look} ${look === 1 ? "thing needs" : "things need"} a look` : `${c.ok} checks ok`,
          `checked ${new Date(st.generated * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`].join(" · ");
        const by = new Map([...SERVICES, OTHER].map(s => [s, []]));
        for (const g of st.groups) {
          for (const it of g.items) {
            const [svc, name] = serviceOf(g.name, it);
            by.get(svc).push({ ...it, name });
          }
        }
        $("statusList").replaceChildren(...[...by].filter(([, items]) => items.length).map(([svc, items]) =>
          el("section", { className: "sgroup" },
            el("h3", {}, svc, ...(SERVICE_GROUP[svc] ? [el("a", { href: `#/settings/${SERVICE_GROUP[svc]}`, title: `Settings, ${GROUPS[SERVICE_GROUP[svc]].title}` }, "Settings")] : [])),
            ...items.flatMap(it => [
              el("div", { className: "srow" },
                el("span", { className: `dot ${STATUS_DOT[it.status] || "bad"}`, title: it.status }),
                el("span", { className: "sname" }, it.name),
                el("span", { className: "sdet" }, it.detail)),
              ...(it.recent || []).map(line => el("div", { className: "sline" }, line)),
            ]))));
      } catch (e) {
        $("statusTile").className = "tile big bad";
        $("statusHead").textContent = "The service is not answering.";
        $("statusSummary").textContent = "";
      }
    }
    $("statusRefresh").onclick = loadStatus;

    // Phone setup: the companion site's link as a QR code (GET /v1/phone-setup, this Mac only), drawn here (vendor/qrcode.js)
    const hideQr = () => { $("phoneQr").replaceChildren(); $("phoneQrShow").textContent = "Show the QR code"; };
    // Companion site and Home Assistant: a field is filled in when its saved value changes, so not over what is being typed
    function showPlaces(config) {
      for (const [id, group, key] of PLACES) {
        const value = (config[group] || {})[key] || "";
        if (value !== shownPlaces[id]) shownPlaces[id] = $(id).value = value;
      }
      if (!notesBusy) $("notesOn").checked = (config.notes || {}).site_on !== false;
      if (!notesBusy) $("agentFilesOn").checked = (config.notes || {}).agent_files_everywhere !== false;
    }
    let notesBusy = false; // a change of the switch is on its way
    async function savePlaces(ids, msg, extra) {
      const changes = {};
      for (const [id, group, key] of PLACES) if (ids.includes(id)) (changes[group] ||= {})[key] = $(id).value;
      if (extra) changes.notes = { ...changes.notes, ...extra };
      try {
        const saved = await api("/v1/config", changes);
        for (const id of ids) delete shownPlaces[id]; // as they were saved, tidied
        showPlaces(saved.config);
        flash(msg, saved.notes_restarts ? "saved: the companion site restarts, which takes a few seconds" : "saved, and in use now");
      } catch (e) { flash(msg, e.message, true); }
      setTimeout(loadStatus, 3000);
    }
    $("notesSave").onclick = () => { hideQr(); return savePlaces(["notesFolder", "notesSite"], $("notesMsg")); }; // the code was for the old address
    $("homeSave").onclick = () => savePlaces(["homeUrl"], $("homeMsg"));
    $("notesOn").onchange = async () => {
      notesBusy = true;
      await savePlaces([], $("notesMsg"), { site_on: $("notesOn").checked });
      notesBusy = false;
      refresh(); // what is saved, if it failed
    };
    $("agentFilesOn").onchange = async () => {
      notesBusy = true;
      await savePlaces([], $("notesMsg"), { agent_files_everywhere: $("agentFilesOn").checked });
      notesBusy = false;
      refresh();
    };
    $("notesRestart").onclick = async () => {
      try { await api("/v1/notes/restart", {}); flash($("notesMsg"), "restarting: a few seconds"); }
      catch (e) { flash($("notesMsg"), e.message, true); }
      setTimeout(loadStatus, 3000);
    };
    $("phoneQrShow").onclick = async () => {
      const box = $("phoneQr");
      if (box.childElementCount) { hideQr(); return; }
      let body;
      try { body = await api("/v1/phone-setup"); }
      catch (e) { box.replaceChildren(el("div", { className: "msg" }, e.message)); return; }
      const qr = qrcode(0, "M");
      qr.addData(body.link);
      qr.make();
      box.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 4, scalable: true });
      $("phoneQrShow").textContent = "Hide the QR code";
    };
    return {
      show(section, group, list) {
        root.querySelectorAll("[data-tab]").forEach(sec => { sec.hidden = sec.dataset.tab !== section; });
        root.querySelectorAll(".desk-page[data-group]").forEach(sec => { sec.hidden = sec.dataset.group !== group; });
        root.querySelector(".settings").classList.toggle("index", list);
        root.querySelectorAll(".set-nav a").forEach(a => {
          a.classList.toggle("on", a.dataset.group === group);
          if (a.dataset.group === group) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
        });
        startEvents();
        refresh(); refreshLog(); refreshWatchdog();
        timers = [setInterval(refresh, 2000), setInterval(refreshLog, 2000), setInterval(refreshWatchdog, 5000),
                  setInterval(loadStatus, 5000)];
        if (section === "transcripts") loadTranscripts(false);
        if (section === "status" || group === "notes") loadStatus();
        if (section === "settings") loadClaudeModels();
      },
      hide() { holdKey.stop(); stopEpLevel(); clearTimeout(voicesTimer); },
    };
  }

  let page = null; // what build() gives: show(section, the settings' group, whether only their list is shown) and hide()

  // The service groups its checks by where they are checked; the Status tab shows them by service: Dispatch itself, its
  // speech in and out, its endpoints, the companion site and home control. A group this doesn't know goes under Other,
  // its checks named with the group's name ("GPU · Metal memory"), so nothing is left under a heading of its own.
  const SERVICES = ["Dispatch", "Speech in and out", "Audio endpoints", "Companion site", "Home control"];
  const OTHER = "Other";
  const SERVICE_GROUP = { "Speech in and out": "speech", "Audio endpoints": "endpoints", "Companion site": "notes", "Home control": "agents" }; // where its settings are
  const STATUS_DOT = { ok: "ok", warn: "warn", down: "bad" };
  // [service, the check's name there] for item in the service's group. "Notes viewer" is what the service still calls the
  // companion site's group (its name before): a key, never shown
  function serviceOf(group, item) {
    if (/^Endpoint /.test(item.name)) return ["Audio endpoints", item.name.replace(/^Endpoint /, "")];
    if (group === "Service" && /speech|voice|VAD|Kokoro/i.test(item.name)) return ["Speech in and out", item.name];
    if (group === "App" && item.name === "local.dispatch-notes") return ["Companion site", item.name];
    if (["App", "Watchdog", "Service", "Logs"].includes(group)) return ["Dispatch", item.name];
    if (group === "Notes viewer") return ["Companion site", item.name];
    if (["House agent", "Home Assistant"].includes(group)) return ["Home control", item.name];
    return [OTHER, group && group !== item.name ? `${group} · ${item.name}` : item.name];
  }
  // The companion site's state in a line, from its checks: the public address's when it has one, else this Mac's own
  function notesState(groups) {
    const items = groups.filter(g => g.name === "Notes viewer").flatMap(g => g.items);
    const it = items.find(i => /^Public/.test(i.name)) || items.find(i => /^On this Mac/.test(i.name));
    return it ? `${it.detail}${/^Public/.test(it.name) ? "" : ", with no public address"} · port 8890` : "not known";
  }
  // The headline over the checks, from their counts {ok, warn, down}: what is down, else what warns, else all is well
  function statusHeadline(c) {
    if (c.down) return `${c.down} ${c.down === 1 ? "check is" : "checks are"} down`;
    if (c.warn) return `Running, with ${c.warn} ${c.warn === 1 ? "warning" : "warnings"}`;
    return "All systems running";
  }
  // A transcript word's confidence and volume (check.signals: an alignment column's fifth item, [canary confidence,
  // parakeet confidence, volume], who picks the confidence): its opacity from the worse of the two, floored so it stays
  // readable, and both as percentages for its tooltip. null for a word without them (a record from before they were kept).
  const TR_FLOOR = 0.35;
  function trSignal(sig, who) {
    if (!sig) return null;
    const conf = sig[who], vol = sig[2], known = [conf, vol].filter(x => x != null);
    if (!known.length) return null;
    const worst = Math.min(...known);
    const title = [conf == null ? "" : `confidence ${Math.round(conf * 100)}%`, vol == null ? "" : `volume ${Math.round(vol * 100)}%`]
      .filter(Boolean).join(" · ");
    return { title, style: worst < 1 ? ` style="--q:${(TR_FLOOR + (1 - TR_FLOOR) * worst).toFixed(2)}"` : "" };
  }

  // A record's Haiku check (judge.py): both verdicts with their seconds, and whether they would have dropped a prompt that
  // was sent. null for a record without one.
  function haikuWords(r) {
    const j = r.haiku;
    if (!j) return null;
    const one = a => `${a.verdict || a.error || "no answer"} (${a.s} s${a.late ? ", too late" : ""})`;
    // until second opinions were on request, it had the second model's text too
    const old = j.heard_by === "main" ? "" : " (with a second model's text)";
    return { said: `Haiku: first sentence ${one(j.sentence)}, whole prompt ${one(j.full)}${old}`, would: !!j.would_drop && r.outcome !== "rejected" };
  }

  // What a wake phrase that is a pattern hears, under its field: the first few wordings
  function hearsText(said) {
    const more = said.length - 6;
    return `Hears ${said.slice(0, 6).map(s => `“${s}”`).join(", ")}${more > 0 ? ` and ${more} more` : ""}`;
  }

  window.deskView = {
    hearsText,
    readAction,
    agentOf,
    agentChoices,
    claudeWords,
    claudeChoices,
    SECTIONS,
    GROUPS,
    MARKUP,
    movedTo,
    serviceOf,
    statusHeadline,
    notesState,
    trSignal,
    haikuWords,
    // Shows section (one of SECTIONS) in app. group: the settings' group; without one, a wide window (wide) shows the one
    // seen last, and a narrow one the list of them
    mount(section, app, group, wide) {
      if (!root) page = build();
      stop();
      shown = section;
      open = section !== "settings" ? null : Object.hasOwn(GROUPS, group || "") ? group : wide ? last : null;
      if (open) last = open;
      app.replaceChildren(root);
      page.show(section, open, section === "settings" && !open);
      if (section === "settings") app.scrollTop = 0;
    },
    stop,
  };

  // Stops the polling and the events: another section is shown
  function stop() {
    if (page && shown) page.hide();
    shown = open = null;
    timers.forEach(clearInterval);
    timers = [];
    if (events) events.close();
    events = null;
  }
})();
