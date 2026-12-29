/* The desktop's tabs, from the Mac itself only (body.on-mac; server.py checks it again on every call): Dispatch's
 * Voice input settings (and speech output), Endpoints, Transcripts, Activity (recent events, the watchdog,
 * the log) and Status (controls, the phone's setup QR code, every service's checks). They were Dispatch's own page
 * (ui.html); here they call the service through /api/desk/<its path> (desk.py), a write with X-Notes-Viewer: 1.
 *   #/voice-input  #/endpoints  #/transcripts  #/activity  #/status
 * app.js mounts one (deskView.mount) and stops them (deskView.stop) when another section is shown. The page is built
 * once and kept, so a field being typed in or a fold that is open stays as it was between visits.
 */
(() => {
  "use strict";

  const SECTIONS = { "voice-input": "Voice input", endpoints: "Endpoints", transcripts: "Transcripts", activity: "Activity", status: "Status" };
  const MARKUP = `
<div class="desk-grid">
    <!-- Voice input: what is being said, in a well, with the state and Listen and Mute under it; then the settings, a
         well each under a heading, speech output (Kokoro's voice and speed) among them -->
    <section id="settings" class="desk-page" data-tab="voice-input">
      <div class="live">
        <div class="cwell"><span class="glyph" data-icon="mic"></span><div id="vText" class="words"></div></div>
        <div class="cbar">
          <label class="switch" title="Voice input on this Mac"><input type="checkbox" id="vEnabled"><span class="track"></span><b>Voice input</b></label>
          <span class="sep"></span>
          <span id="vPill" class="pill">off</span>
          <div id="vProgress" class="bar" hidden><div></div></div>
          <span class="sep"></span>
          <span class="hrow"><span id="dot" class="dot"></span><span id="summary">connecting...</span></span>
          <span class="sep"></span>
          <button id="listen" class="small" disabled>Listen</button>
          <button id="mute" class="small">Mute mic</button>
        </div>
      </div>
      <div id="perms"></div>
      <div id="vMsg" class="msg err"></div>

      <h2 class="section">Wake phrases</h2>
      <div class="dwell dim">
        <div class="drow"><label class="switch" title="Listen all the time for the wake phrases"><span>Listen for wake phrases</span><input type="checkbox" id="vWakeOn"><span class="track"></span></label></div>
        <div id="wake"></div>
        <div class="drow"><button id="addWake" class="small" title="Another phrase that starts dictation somewhere">+ Wake phrase</button></div>
      </div>

      <h2 class="section">Hold to talk</h2>
      <div id="holdKey" class="dwell dim"></div>

      <h2 class="section">Sending</h2>
      <div class="dwell dim">
        <div class="drow"><label for="vSubmit">Submit word</label>
          <input id="vSubmit" type="text" spellcheck="false" style="width:160px"></div>
        <div class="drow"><label for="vAuto" title="Send without the submit word once you go quiet. Smart waits about 2 s after a finished sentence and 8 s after one that trails off (“and”, “um”). The HUD counts down a second before: keep talking to stop it, or say “hold on”.">Auto-submit</label>
          <select id="vAuto">
            <option value="off">Off</option><option value="smart">Smart</option><option value="2">After 2 s</option>
            <option value="3">After 3 s</option><option value="5">After 5 s</option><option value="10">After 10 s</option>
          </select></div>
        <div class="drow"><label for="vSound" title="Played when a prompt is sent">Submit sound</label>
          <span class="hrow"><select id="vSound"></select><button id="vSoundPlay" class="small" title="Play it">▶</button></span></div>
      </div>

      <h2 class="section">Speech output</h2>
      <div class="dwell dim">
        <div class="drow"><label title="Kokoro, on this Mac">Kokoro</label>
          <span class="hrow"><span id="tReady" class="pill">-</span><span class="msg">Speaking <b id="tSpeaking">-</b></span><span class="msg">Queued <b id="tQueued">-</b></span></span></div>
        <div class="drow"><label for="ttsVoice">Voice (blend with +)</label><input id="ttsVoice" type="text" size="36"></div>
        <div class="drow"><label for="ttsSpeed">Speed (0.25 to 4)</label><input id="ttsSpeed" type="number" step="0.05" min="0.25" max="4" style="width:90px"></div>
        <div class="drow"><span></span><span class="hrow"><button id="saveTts" class="small">Save voice and speed</button><span id="ttsMsg" class="msg"></span></span></div>
      </div>

      <h2 class="section">Voices</h2>
      <p class="lede">Once a prompt has started, speech in a voice that isn't enrolled (a TV, a game, someone else) counts
        as silence: the prompt ends as if you'd stopped, and that speech is left out. Nothing changes until a voice is
        enrolled. Enroll each person who uses Dispatch, on the microphone they use most.</p>
      <div class="dwell dim">
        <div id="voices"></div>
        <div class="drow"><label for="vSpkOn" title="Off: prompts end on silence alone, whoever is talking">Voice check</label>
          <label class="switch"><span>Only enrolled voices keep a prompt open</span><input type="checkbox" id="vSpkOn"><span class="track"></span></label></div>
        <div class="drow"><label for="vSpkWake" title="A wake phrase in a voice that isn't enrolled (a TV saying it, say) wakes nothing">Wake phrase</label>
          <label class="switch"><span>Must be in an enrolled voice too</span><input type="checkbox" id="vSpkWake"><span class="track"></span></label></div>
        <div class="drow"><label for="vSpkThr" title="The lowest similarity (0 to 0.9) that counts as an enrolled voice. Lower it if your own speech gets cut off, raise it if other voices get through. The Transcripts tab shows each phrase's score.">Match threshold</label>
          <span class="hrow"><input id="vSpkThr" type="number" min="0" max="0.9" step="0.05" style="width:80px"> <span id="vSpkInfo" class="msg"></span></span></div>
        <div class="drow"><label for="vSpkWakeThr" title="With the wake word recorded: the lowest similarity (0 to 0.95) of a wake phrase with the closest of its recordings that counts as that voice. The same word in any voice scores higher than speech does, so this is higher than the match threshold. The Transcripts tab shows each wake's score (hover its voice).">Wake-word threshold</label>
          <span><input id="vSpkWakeThr" type="number" min="0" max="0.95" step="0.05" style="width:80px"></span></div>
        <div class="drow"><label for="vEnrollName" title="Records 12 s of speech on the endpoint's microphone (pauses don't count): talk normally after the chime, about anything, until the second chime">Enroll a voice</label>
          <span class="hrow"><input id="vEnrollName" type="text" placeholder="Name" spellcheck="false" style="width:120px">
            <select id="vEnrollEp" title="The microphone to record on"></select>
            <button id="vEnroll" class="small">Record</button>
            <button id="vTry" class="small" title="Say something for 4 s: whose enrolled voice it matches and how closely. Enrolls nothing.">Try my voice</button></span></div>
        <div class="drow"><label for="vEnrollWake" title="A wake phrase is a word or two: judged against speech recordings it scores low. Recorded as the wake word (said 5 times, a pause after each), it's judged against those instead">Wake word</label>
          <span class="hrow"><button id="vEnrollWake" class="small" title="Record the name above saying the wake word 5 times on the chosen microphone, as you would to wake Dispatch, with a second's pause after each">Record wake word</button>
            <button id="vTryWake" class="small" title="Say the wake word once: how closely it matches the recorded wake words. Enrolls nothing.">Try wake word</button></span></div>
        <div id="vEnrollMsg" class="msg"></div>
      </div>

      <h2 class="section">Agents and Claude Code</h2>
      <div class="dwell dim">
        <div class="drow"><label for="vWindow" title="An agent keeps its context while prompts come within this long of each other; after that, the next prompt clears it">Keeps context for</label>
          <span><input id="vWindow" type="number" min="1" max="1440" style="width:80px"> min between prompts</span></div>
        <div class="drow"><label for="vHome" title="What a home wake phrase asks: a Claude Code agent that can only control Home Assistant (it falls back to Assist if it fails), or Home Assistant Assist alone">Home control</label>
          <select id="vHome"><option value="agent">Claude agent (house)</option><option value="assist">Home Assistant Assist</option></select></div>
        <div class="drow"><label for="vTerminal" title="Where wake phrases that open a new Claude Code session open it">Terminal</label>
          <select id="vTerminal"></select></div>
        <div class="drow"><label for="hudOn" title="While dictating to an agent, show what's said at the top right of the screen, then the agent's replies">HUD</label>
          <label class="switch"><span>Show the conversation at the top right of the screen</span><input type="checkbox" id="hudOn"><span class="track"></span></label></div>
        <div class="drow"><label for="hudHeight" title="The tallest the HUD grows, before the oldest messages go off the top">HUD height</label>
          <span>up to <input id="hudHeight" type="number" min="20" max="100" step="5" style="width:70px"> % of the screen</span></div>
      </div>

      <h2 class="section">On wake</h2>
      <div class="dwell dim">
        <div class="drow"><label for="vOnWake" title="A shell command run in the background as soon as listening starts (a wake phrase, Listen, or the dial), e.g. to cut off speech. Nothing is waited for.">Run command</label>
          <input id="vOnWake" type="text" spellcheck="false" placeholder="none" style="width:320px"></div>
      </div>
    </section>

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

    <!-- Endpoints: the endpoints in a well, a row each, and the editor under them -->
    <section class="desk-page" data-tab="endpoints">
      <p class="lede">Each endpoint has a microphone and a speaker. It listens for its wake phrases on its own microphone and answers on its own speaker. It may only do what its permissions allow; anything else is refused and said aloud.</p>
      <div id="endpoints" class="dwell eps"></div>
      <div class="hrow btns"><button id="addEndpoint" class="primary">Add endpoint</button><span id="epsMsg" class="msg"></span></div>
      <div id="epEditor" class="card" hidden>
        <div class="card-head"><span id="epTitle">Endpoint</span></div>
        <div class="drow"><label for="epName">Name</label><input id="epName" type="text" spellcheck="false" style="width:220px"></div>
        <div class="drow"><label for="epIn">Microphone</label><span><select id="epIn"></select> <span id="epInState" class="msg">-</span></span></div>
        <div class="drow"><label for="epOut">Speaker</label><span><select id="epOut"></select> <span id="epOutState" class="msg">-</span></span></div>
        <div class="drow"><label for="epTest">Level</label>
          <span><span class="meter" aria-label="input level"><span id="epLevel"></span></span>
            <span class="hrow"><button id="epTest" class="small">Test mic</button><span id="epLevelText" class="msg"></span></span></span></div>
        <div class="drow"><label for="epEnabled">Enabled</label>
          <label class="switch"><span>Listens and answers</span><input type="checkbox" id="epEnabled"><span class="track"></span></label></div>
        <div class="drow top"><label>Permissions</label>
          <span><span id="epPerms" class="perms"></span>
            <span class="hrow"><span class="msg">Presets:</span><button id="epPrivate" class="small">Private</button><button id="epPublic" class="small">Public</button></span></span></div>
        <div class="drow top"><label>Wake phrases</label><div id="epPhrases"></div></div>
        <div class="hrow btns"><button id="epSave" class="primary">Save endpoint</button><button id="epCancel">Cancel</button><span class="spacer"></span><button id="epDelete" class="danger">Delete</button></div>
      </div>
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

    <!-- Status: a summary, then the checks by service, a well each (loadStatus); then the controls and the phone's setup -->
    <section class="desk-page" data-tab="status">
      <div class="shead">
        <span class="tile big" id="statusTile"></span>
        <div class="sum"><b id="statusHead">Checking&hellip;</b><span id="statusSummary"></span></div>
        <button id="statusRefresh">Refresh</button>
      </div>
      <div id="statusList" class="sgrid"></div>
      <div class="sgrid">
        <section class="sgroup">
          <h3>Controls</h3>
          <div class="hrow btns">
            <button id="stop">Stop speaking</button>
            <button id="restartAudio">Restart audio</button>
            <button id="restart" class="danger">Restart service</button>
          </div>
        </section>
        <section class="sgroup">
          <h3>Folders and addresses</h3>
          <div class="drow"><label for="notesFolder" title="The folder the notes app shows. Workers report to its agent. Wake phrases have their own folders, on the Voice input page.">Notes folder</label>
            <input id="notesFolder" type="text" size="28" placeholder="~/notes" autocomplete="off" spellcheck="false"></div>
          <div class="drow"><label for="notesSite" title="The https address the phone opens the notes app at. The phone gets the app's token for it.">Notes site address</label>
            <input id="notesSite" type="text" inputmode="url" size="28" placeholder="not set, such as https://notes.example.com" autocomplete="off" spellcheck="false"></div>
          <div class="drow"><label for="homeUrl" title="Its token is in ~/.config/ha/token.txt">Home Assistant address</label>
            <input id="homeUrl" type="text" inputmode="url" size="28" placeholder="http://homeassistant.local:8123" autocomplete="off" spellcheck="false"></div>
          <div class="hrow btns"><button id="placesSave">Save</button> <span id="placesMsg" class="msg"></span></div>
        </section>
        <section class="sgroup">
          <h3>Phone setup</h3>
          <div class="msg">The Android app (Dispatch on the side button) scans this to set itself up: it holds the notes site's
            link with its token, so show it only to your own phone.</div>
          <div class="hrow btns"><button id="phoneQrShow">Show the QR code</button></div>
          <div id="phoneQr"></div>
        </section>
      </div>
    </section>
</div>`;

  let root = null; // the tabs' page, built on the first mount (build)
  let shown = null; // the section on screen, or null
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
    // A call to the service, through the notes viewer (desk.py): a body makes it a POST, or method says (DELETE)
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

    // -- voice input settings: each change is saved and applied at once

    const voiceCfg = () => status ? status.config.voice : null;
    async function setVoice(changes) {
      try { await api("/v1/voice/settings", { voice: changes }); flash($("vMsg"), "", false); }
      catch (e) { flash($("vMsg"), e.message, true); }
      delete $("wake").dataset.key; // show what was kept, also when a change was refused
      await refresh();
    }
    async function setHud(changes) {
      try { await api("/v1/config", { hud: changes }); } catch (e) { flash($("vMsg"), e.message, true); }
      await refresh();
    }

    // "agent:~/notes" -> ["agent", "~/notes"]; "type" -> ["type", ""]
    function wakeAction(action) {
      if (/^(home|ask)$/i.test((action || "").trim())) return [action.trim().toLowerCase(), ""];
      const m = /^(claude|agent):(.*)$/i.exec(action || "");
      return m ? [m[1].toLowerCase(), m[2].trim()] : ["type", ""];
    }
    const wakeSpec = (kind, dir) => kind === "claude" || kind === "agent" ? `${kind}:${(dir || "").trim() || "~"}` : kind;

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
      $("settings").classList.toggle("on", v.enabled);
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
      $("vHome").value = v.home_mode || "agent";
      $("hudOn").checked = hud.enabled;
      $("hudHeight").disabled = !hud.enabled;
      if (!editing("hudHeight")) $("hudHeight").value = hud.height;
      if (!editing("vOnWake")) $("vOnWake").value = v.on_wake;
      renderWakePhrases(v);
      renderVoices(v);

      const ev = voiceEv || { state: sv.state, reason: sv.reason };
      const phrases = v.wake && v.wake_phrases.map(w => w.phrase);
      const [text, cls, tip] = voiceStatus(ev, phrases);
      $("vPill").textContent = text; $("vPill").className = "pill " + cls; $("vPill").title = tip;
      renderProgress(ev);
      const listen = $("listen");
      listen.disabled = !v.enabled || !["idle", "listening"].includes(ev.state);
      listen.textContent = ev.state === "listening" ? "Stop" : "Listen";
      listen.classList.toggle("on", ev.state === "listening");
      $("mute").textContent = sv.muted ? "Unmute mic" : "Mute mic";

      const out = $("vText"), t = transcript;
      $("settings").querySelector(".live").classList.toggle("listening", ev.state === "listening");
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
          : "Dictate into apps and to Claude Code, transcribed on this Mac with NVIDIA Canary-Qwen 2.5B.";
      }
      const p = status.permissions || {};
      const missing = [["microphone", "Microphone", "voice input hears silence"], ["accessibility", "Accessibility", "it can't type into apps"]]
        .filter(([k]) => p[k] === false);
      $("perms").replaceChildren(...missing.map(([k, name, why]) => el("div", { className: "warnbox" },
        `macOS hasn't given this service ${name} access, so ${why}.`,
        el("button", { className: "small", onclick: () => api("/v1/open-settings", { what: k }) }, "Open Settings"))));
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
      const key = JSON.stringify(list.map(e => [e.id, e.name, e.enabled, e.input, e.output, e.state, e.permissions]));
      if (key === epsKey) return;
      epsKey = key;
      const rows = list.map(ep => {
        const bad = ep.enabled && (["reconnecting", "error"].includes(ep.state.input.state) || ep.state.output.state === "error");
        const word = !ep.enabled ? "off" : bad ? (ep.state.input.message || ep.state.output.message || "problem") : "ready";
        const can = CAPS.filter(([k]) => ep.permissions[k]).map(([, n]) => n.split(" (")[0]);
        const tile = el("span", { className: "tile big" });
        tile.append(window.agentView.icon(ep.kind === "local" ? "mac" : "mic"));
        return el("div", { className: "ep" + (ep.enabled ? "" : " offline") },
          el("div", { className: "ep-top" }, tile,
            el("div", { className: "ep-name" }, el("b", {}, ep.name), el("span", {}, `${ep.input} → ${ep.output}`)),
            el("span", { className: "pill " + (bad ? "bad" : ep.enabled ? "ok" : ""), title: word }, bad ? "problem" : word)),
          el("div", { className: "ep-row" },
            el("span", { className: "msg", title: "What it may do" }, can.length ? can.join(", ") : "nothing"),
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
                          agent: "sends to the Claude Code agent in", claude: "opens a new Claude Code session in" };
    const targetText = action => {
      const [kind, dir] = wakeAction(action);
      return kind === "agent" || kind === "claude" ? `${TARGET_TEXT[kind]} ${dir || "~"}` : TARGET_TEXT[kind];
    };
    const allowedHere = action => draft.permissions[TARGET_CAP[wakeAction(action)[0]]] === true;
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
      const cells = [el("span", {}, `${g.phrase} → ${targetText(g.action)}`)];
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
        const [pick, where] = own.action ? wakeAction(own.action) : ["", ""];
        const choose = el("select", { title: "Where this phrase goes on this endpoint",
          onchange: e => setTarget(name, e.target.value ? wakeSpec(e.target.value, "") : null) },
          el("option", { value: "" }, `default: ${targetText(g.action)}`),
          ...Object.keys(TARGET_TEXT).filter(k => k === pick || draft.permissions[TARGET_CAP[k]]).map(k => el("option", { value: k },
            TARGET_TEXT[k] + (draft.permissions[TARGET_CAP[k]] ? "" : " (not allowed)"))));
        choose.value = pick;
        cells.push(choose);
        if (pick === "agent" || pick === "claude") cells.push(el("input", { type: "text", className: "dir", value: where, spellcheck: false,
          placeholder: "~", title: "Directory to run Claude Code in", onchange: e => setTarget(name, wakeSpec(pick, e.target.value)) }));
        if (!allowedHere(own.action || g.action)) cells.push(el("span", { className: "err" }, "not allowed here: pick another target or untick it"));
      }
      return el("div", { className: "phrase-row" }, ...cells);
    }

    function openEditor(id) {
      const ep = id === "new" ? { name: "", enabled: true, input: "System default", output: "System default", permissions: PRESET.public, wake_phrases: null }
        : status && status.endpoints.find(e => e.id === id);
      if (!ep) return;
      epEdit = id;
      draft = { name: ep.name, enabled: ep.enabled, input: ep.input, output: ep.output, permissions: { ...ep.permissions },
        wake_phrases: ep.wake_phrases ? ep.wake_phrases.map(w => ({ ...w })) : null };
      $("epTitle").textContent = id === "new" ? "New endpoint" : `Endpoint: ${ep.name}`;
      $("epName").value = draft.name;
      $("epEnabled").checked = draft.enabled;
      $("epDelete").hidden = id === "new";
      $("epTest").disabled = id === "new";
      renderPerms();
      renderPhrases();
      $("epEditor").hidden = false;
      $("epEditor").scrollIntoView({ block: "nearest", behavior: "smooth" });
      $("epName").focus({ preventScroll: true });
      if (status) renderEditor(status);
    }

    function closeEditor() {
      stopEpLevel();
      epEdit = draft = null;
      $("epEditor").hidden = true;
    }

    // The editor's device pickers and the states of its devices, on each status. The fields it's typing in aren't touched.
    function renderEditor(s) {
      if (!epEdit || !draft) return;
      fillDevices($("epIn"), [...s.audio.devices.inputs], draft.input, s.audio.default.input);
      fillDevices($("epOut"), [...s.audio.devices.outputs], draft.output, s.audio.default.output);
      const ep = s.endpoints.find(e => e.id === epEdit);
      $("epInState").innerHTML = ep ? stateText(ep.state.input) : "-";
      $("epOutState").innerHTML = ep ? stateText(ep.state.output) : "-";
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
    $("epSave").onclick = async () => {
      const body = { name: $("epName").value, enabled: $("epEnabled").checked, input: draft.input, output: draft.output,
        permissions: draft.permissions, wake_phrases: draft.wake_phrases };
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
      const key = JSON.stringify(v.wake_phrases);
      if (table.dataset.key === key) return;
      table.dataset.key = key;
      const phrases = v.wake_phrases;
      const change = (n, w) => setVoice({ wake_phrases: phrases.map((p, i) => i === n ? { ...p, ...w } : p) });
      const remove = n => setVoice({ wake_phrases: phrases.filter((_, i) => i !== n) });
      const rows = phrases.map((w, n) => {
        const [kind, where] = wakeAction(w.action);
        const phrase = el("input", { type: "text", className: "phrase", value: w.phrase, spellcheck: false, placeholder: "hey claude",
          onchange: () => phrase.value.trim() ? change(n, { phrase: phrase.value }) : remove(n) });
        const does = el("select", { title: "What this wake phrase does", onchange: () => change(n, { action: wakeSpec(does.value, where) }) },
          el("option", { value: "type" }, "types into the app in front"),
          el("option", { value: "claude" }, "opens a new Claude Code session in"),
          el("option", { value: "agent", title: "Claude Code kept running in screen, in auto mode; “clear context”, “new session” or “switch to sonnet” manage it" },
            "sends to the Claude Code agent in"),
          el("option", { value: "home", title: "Home Assistant's Assist: what's said is sent to it and its reply is spoken" },
            "controls the house (Home Assistant)"),
          el("option", { value: "ask", title: "One sentence, sent when it ends and answered aloud by Claude Sonnet, which can search the web in the Claude Chrome" },
            "answers a quick question aloud"));
        does.value = kind;
        const cells = [phrase, does];
        if (kind === "claude" || kind === "agent") {
          const dir = el("input", { type: "text", className: "dir", value: where, spellcheck: false, placeholder: "~/code/project",
            title: "Directory to run Claude Code in", onchange: () => change(n, { action: wakeSpec(kind, dir.value) }) });
          const choose = el("button", { className: "small", title: "Pick the directory", onclick: async () => {
            const r = await api("/v1/choose-folder", {}).catch(() => null);
            if (r && r.path) change(n, { action: wakeSpec(kind, r.path) });
          } }, "Choose…");
          cells.push(dir, choose);
        }
        cells.push(el("span", { className: "spacer" }),
          el("button", { className: "small", title: "Remove this wake phrase", onclick: () => remove(n) }, "✕"));
        return el("div", { className: "drow wrow" }, ...cells);
      });
      table.replaceChildren(...rows);
    }

    $("vEnabled").onchange = e => setVoice({ enabled: e.target.checked });
    $("vWakeOn").onchange = e => setVoice({ wake: e.target.checked });
    $("vSubmit").onchange = e => setVoice({ submit_word: e.target.value });
    $("vAuto").onchange = e => setVoice({ auto_submit: e.target.value });
    $("vSound").onchange = e => { if (e.target.value !== "none") api("/v1/audio/chime", { sound: e.target.value }).catch(() => {}); setVoice({ submit_sound: e.target.value }); };
    $("vSoundPlay").onclick = () => $("vSound").value !== "none" && api("/v1/audio/chime", { sound: $("vSound").value }).catch(e => flash($("vMsg"), e.message, true));
    $("vWindow").onchange = e => setVoice({ agent_window: Number(e.target.value) || 30 });
    $("vTerminal").onchange = e => setVoice({ terminal: e.target.value || null });
    $("vHome").onchange = e => setVoice({ home_mode: e.target.value });
    $("vOnWake").onchange = e => setVoice({ on_wake: e.target.value.trim() });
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
      const rows = [];
      for (const x of voices.voices) {
        rows.push(el("div", { className: "drow vrow" },
          el("b", {}, x.name),
          el("span", { className: "msg" }, `${x.seconds || "?"} s recorded, ${plural(x.samples, "sample")}, ${plural(x.enrollments.length, "recording")}`),
          el("span", { className: "spacer" }),
          el("button", { className: "small", title: "Record more of this voice (adds a recording to it)", onclick: () => { $("vEnrollName").value = x.name; enroll(); } }, "+ More"),
          el("button", { className: "small", title: "Forget this voice", onclick: () => forgetVoice(x.name) }, "✕")));
        // each recording: where and when, how well it matches the voice's other recordings, and what was said in it
        for (const e of x.enrollments) {
          const where = e.endpoint ? `${e.endpoint}${e.mic && e.mic !== e.endpoint ? ` (${e.mic})` : ""}` : "mic not kept";
          const fit = e.fit == null ? "" : el("span", { className: e.fit < 0.5 ? "low" : "", title: "Similarity with the closest of this voice's other recordings: a low one sounds unlike the rest (another mic, far away, or someone else)" }, ` · matches the others ${e.fit}`);
          rows.push(el("div", { className: "vrec" },
            el("span", { className: "when" }, `${e.id}. ${when(e.added)}`),
            el("div", { className: "what" }, el("div", {}, `${e.kind === "wake" ? "wake word · " : ""}${where} · ${e.seconds || "?"} s · ${plural(e.samples, e.kind === "wake" ? "saying" : "sample")}`, fit),
              el("div", { className: "said" }, e.text ? `“${e.text}”` : e.text === "" ? "(no words heard)" : "")),
            el("button", { className: "small", title: "Forget this recording", onclick: () => forgetVoice(x.name, e.id) }, "✕")));
        }
      }
      if (!rows.length) rows.push(el("div", { className: "drow msg" }, "No voice enrolled: the voice check is off."));
      $("voices").replaceChildren(...rows);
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
      else if (recording && wake) flash(msg, `Recording ${e.name}’s wake word on ${e.endpoint}: say it as you would to wake Dispatch, with a second’s pause after each, ${e.count} times (heard ${e.clips || 0} of ${e.count})…`, false);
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

    $("listen").onclick = () => api("/v1/voice/command", { cmd: "toggle" }).catch(e => flash($("vMsg"), e.message, true));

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
      holdKey.render(s.hold_key);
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
        if (e.event === "error") flash($("vMsg"), e.message || "", true);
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
        const lines = !st ? ["not reporting yet (make watchdog-install)"] : [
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
      const m = /^(claude|agent):(.*)$/i.exec(a);
      if (m) return (m[1].toLowerCase() === "claude" ? "new Claude Code: " : "Claude Code: ") + (m[2].trim() || "~");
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
    // Parakeet's view of a phrase (parakeet.py), from the record's check. A check that was skipped or failed has none.
    function trBadge(agreement, silent, n = 1) {
      if (silent) return `<span class="pill bad">${n > 1 ? n + " × " : ""}Parakeet heard nothing</span>`;
      if (agreement == null) return "";
      const tone = agreement < 0.5 ? "bad" : agreement < 0.8 ? "warn" : "ok";
      return `<span class="pill ${tone}">agree ${Math.round(agreement * 100)}%</span>`;
    }
    function trCheckBadge(c, text) {
      if (!c || c.text === undefined) return "";
      if (c.heard_nothing) return text && text.trim() ? trBadge(null, true) : "";
      return trBadge(c.agreement, false);
    }
    // What was heard: with a check, both models' texts on labelled lines (Canary-Qwen's is the one that's used), the
    // words they don't share highlighted, and Parakeet's confidence; without one, just the text
    // The two texts word by word, from the alignment (check.align): [canary line, parakeet line]. A word the models share
    // is plain; a near-miss is lightly marked, its tooltip the other model's word; a word only one of them wrote, or a pair
    // that differs, is marked strongly. Each word is dimmed the less sure or the quieter it was (trSignal). marks: false
    // leaves the differences unmarked (a group's texts), only dimmed.
    function trLines(cols, marks = true) {
      const side = who => cols.filter(c => c[who] != null).map(c => {
        const w = c[who], st = marks ? c[3] : "same", q = trSignal(c[4], who);
        const tip = [st === "near" ? (who ? "Canary: " : "Parakeet: ") + (c[1 - who] || "") : "", q ? q.title : ""].filter(Boolean).join(" · ");
        const at = (tip ? ` title="${esc(tip)}"` : "") + (q ? q.style : "");
        if (st === "same") return q ? `<span class="wq"${at}>${esc(w)}</span>` : esc(w);
        if (st === "near") return `<span class="near${q ? " wq" : ""}"${at}>${esc(w)}</span>`;
        return `<mark${q ? ` class="wq"` : ""}${at}>${esc(w)}</mark>`;
      }).join(" ");
      return [side(0), side(1)];
    }
    function trSaid(text, c) {
      if (!c || c.text === undefined) return `<div class="said">${esc(text) || "<i>no words</i>"}</div>`;
      const cols = c.alignment || [];
      const conf = c.mean_confidence == null ? "" : `confidence ${c.mean_confidence.toFixed(2)}, lowest ${c.min_confidence.toFixed(2)}`;
      const meta = [conf, c.ms == null ? "" : `${Math.round(c.ms)} ms`].filter(Boolean).join(" · ");
      const sents = c.sentences || [];
      if (sents.length > 1) { // each sentence with its own score (a weak one coloured); the model's timing once below
        return sents.map(s => {
          const [a, b] = trLines(cols.slice(s.from, s.to));
          return `<div class="said two"><span class="who">Canary</span><span>${a || "<i>nothing</i>"}<span class="pct${s.agreement < 0.5 ? " weak" : ""}">${Math.round(s.agreement * 100)}%</span></span>
            <span class="who">Parakeet</span><span class="pk">${b || "<i>nothing</i>"}</span></div>`;
        }).join("") + (meta ? `<div class="said"><span class="meta">${esc(meta)}</span></div>` : "");
      }
      const [a, b] = trLines(cols);
      return `<div class="said two"><span class="who">Canary</span><span>${a || esc(text) || "<i>no words</i>"}</span>
        <span class="who">Parakeet</span><span class="pk">${b || "<i>nothing</i>"}${meta ? `<span class="meta">${esc(meta)}</span>` : ""}</span></div>`;
    }
    // A group's texts: Canary-Qwen's joined, and Parakeet's joined from its parts' checks (when any part has one), each
    // part's words dimmed by their confidence and volume where its check has them (trLines)
    function trGroupSaid(g) {
      const checked = g.parts.filter(p => p.check && p.check.text !== undefined);
      if (!checked.length) return trSaid(g.text);
      const part = (p, who) => {
        const cols = (p.check && p.check.alignment) || [];
        return cols.some(c => c[4]) ? trLines(cols, false)[who] : esc(who ? p.check.text : p.text);
      };
      const said = g.parts.filter(p => p.text).map(p => part(p, 0)).join(" ");
      const pk = checked.filter(p => p.check.text).map(p => part(p, 1)).join(" ");
      return `<div class="said two"><span class="who">Canary</span><span>${said || "<i>no words</i>"}</span>
        <span class="who">Parakeet</span><span class="pk">${pk || "<i>nothing</i>"}</span></div>`;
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
          <span class="pill ${tone}">${esc(label)}</span>${trVoice(r.speaker)}${trIgnored(r)}${trCheckBadge(r.check, r.text)}${secs ? `<span>${secs}</span>` : ""}</div>
        ${trSaid(r.text, r.check)}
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
      // the agreement over the whole group, how many parts disagree badly on their own, and how many Parakeet heard nothing in
      const checks = (g.agreement != null ? trBadge(g.agreement, false) : "")
        + (g.weak ? `<span class="pill warn">${g.weak} × differs</span>` : "") + (g.silent ? trBadge(null, true, g.silent) : "");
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
    // service (serviceOf, below)
    async function loadStatus() {
      if (shown !== "status") return;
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
            el("h3", {}, svc),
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

    // Phone setup: the notes site's link as a QR code (GET /v1/phone-setup, this Mac only), drawn here (vendor/qrcode.js)
    const hideQr = () => { $("phoneQr").replaceChildren(); $("phoneQrShow").textContent = "Show the QR code"; };
    // Folders and addresses: a field is filled in when its saved value changes, so not over what is being typed
    function showPlaces(config) {
      for (const [id, group, key] of PLACES) {
        const value = (config[group] || {})[key] || "";
        if (value !== shownPlaces[id]) shownPlaces[id] = $(id).value = value;
      }
    }
    $("placesSave").onclick = async () => {
      const folder = shownPlaces.notesFolder, changes = {};
      for (const [id, group, key] of PLACES) (changes[group] ||= {})[key] = $(id).value;
      try {
        const saved = await api("/v1/config", changes);
        for (const [id] of PLACES) delete shownPlaces[id]; // as they were saved, tidied
        showPlaces(saved.config);
        hideQr(); // it was for the old address
        flash($("placesMsg"), folder === shownPlaces.notesFolder ? "saved, and in use now"
          : "saved. For the new notes folder, run make notes-restart in Dispatch's folder");
      } catch (e) { flash($("placesMsg"), e.message, true); }
      loadStatus();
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
      show(section) {
        root.querySelectorAll(".desk-page").forEach(sec => { sec.hidden = sec.dataset.tab !== section; });
        startEvents();
        refresh(); refreshLog(); refreshWatchdog();
        timers = [setInterval(refresh, 2000), setInterval(refreshLog, 2000), setInterval(refreshWatchdog, 5000),
                  setInterval(loadStatus, 5000)];
        if (section === "transcripts") loadTranscripts(false);
        if (section === "status") loadStatus();
      },
      hide() { holdKey.stop(); stopEpLevel(); clearTimeout(voicesTimer); },
    };
  }

  let page = null; // what build() gives: show(section) and hide()

  // The service groups its checks by where they are checked; the Status tab shows them by service: Dispatch itself, its
  // speech in and out, its endpoints, the notes viewer and home control. A group this doesn't know goes under Other,
  // its checks named with the group's name ("GPU · Metal memory"), so nothing is left under a heading of its own.
  const SERVICES = ["Dispatch", "Speech in and out", "Audio endpoints", "Notes viewer", "Home control"];
  const OTHER = "Other";
  const STATUS_DOT = { ok: "ok", warn: "warn", down: "bad" };
  // [service, the check's name there] for item in the service's group
  function serviceOf(group, item) {
    if (/^Endpoint /.test(item.name)) return ["Audio endpoints", item.name.replace(/^Endpoint /, "")];
    if (group === "Service" && /speech|voice|VAD|Kokoro|Parakeet|Canary/i.test(item.name)) return ["Speech in and out", item.name];
    if (group === "Launch agents" && item.name === "local.dispatch-notes") return ["Notes viewer", item.name];
    if (["Launch agents", "Watchdog", "Service", "Logs"].includes(group)) return ["Dispatch", item.name];
    if (group === "Notes viewer") return ["Notes viewer", item.name];
    if (["House agent", "Home Assistant"].includes(group)) return ["Home control", item.name];
    return [OTHER, group && group !== item.name ? `${group} · ${item.name}` : item.name];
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
    return { said: `Haiku: first sentence ${one(j.sentence)}, whole prompt ${one(j.full)}`, would: !!j.would_drop && r.outcome !== "rejected" };
  }

  window.deskView = {
    SECTIONS,
    serviceOf,
    statusHeadline,
    trSignal,
    haikuWords,
    // Shows section (one of SECTIONS) in app
    mount(section, app) {
      if (!root) page = build();
      stop();
      shown = section;
      app.replaceChildren(root);
      page.show(section);
    },
    stop,
  };

  // Stops the polling and the events: another section is shown
  function stop() {
    if (page && shown) page.hide();
    shown = null;
    timers.forEach(clearInterval);
    timers = [];
    if (events) events.close();
    events = null;
  }
})();
