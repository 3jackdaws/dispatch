/* Hold to talk from the keyboard, in an endpoint's editor among the Mac's settings (desk.js builds and draws it): the
 * endpoint's switch, the recorder for its keys, and what they do. Each change is saved at once. The service has the rules for
 * what keys may be, and that no two endpoints share them (hold_key.py); the page only says which were pressed together, by
 * KeyboardEvent.code. Keys count only while Change is on, and only in this page.
 */
(() => {
  "use strict";

  const MARKUP = `
    <div class="drow set"><div class="lab"><label for="hkOn">Hold to talk</label><small>Listen here while the keys are held, in any app, with no wake phrase</small></div>
      <div class="ctl"><label class="switch"><input type="checkbox" role="switch" id="hkOn"><span class="track"></span></label></div></div>
    <div class="drow set"><div class="lab"><label for="hkRecord">Keys</label><small id="hkMsg" class="msg"></small></div>
      <div class="ctl"><b id="hkKeys">-</b><button id="hkRecord" class="small">Change</button><button id="hkFn" class="small" title="A browser page can't see the Fn (Globe) key, so it has a button" hidden>Use Fn</button></div></div>
    <div class="drow set"><div class="lab"><label for="hkAction">What it does</label><small>Of what the endpoint's saved permissions allow</small></div><div class="ctl"><select id="hkAction"></select></div></div>
    <div id="hkTrouble" class="warnbox" hidden></div>
    <div id="hkNote" class="msg"></div>`;

  const WORDS = { type: "types into the app in front", home: "controls the house", ask: "answers a quick question" };
  // An action in words, with the wake phrases that do the same: "“Computer”: the agent in ~/notes"
  function actionWords(a) {
    const [, kind, place] = /^(agent|claude):(.*)$/i.exec(a.action) || [];
    const dir = (place || "").replace(/ \[(?:agent=)?(.+)\]$/, " ($1)"); // another agent in a folder: "~/notes (sonnet)"
    const does = !kind ? WORDS[a.action] || a.action : kind.toLowerCase() === "agent" ? `the agent in ${dir}` : `a new Claude Code window in ${dir}`;
    return a.phrases.length ? `${a.phrases.join(", ")}: ${does}` : does;
  }

  // What the app in front gets of the keys, and how they are used
  function note(info) {
    const drop = info.alone ? " Pressing another key meanwhile drops it, so shortcuts and special characters work as before. " +
      "The app in front still gets the key, which does nothing there by itself." : " The app in front doesn't get this combination.";
    const fn = info.keys.includes("Fn") ? " For Fn, set “Press 🌐 key to” to Do Nothing in System Settings, Keyboard. Many keyboards not made by Apple never send it." : "";
    return `Hold, talk, let go: it is sent. A tap does nothing. Only this endpoint's microphone listens, and other rooms leave out what you say.${drop}${fn} Saved as you change it.`;
  }

  // The keys pressed together: press(code) and release(code), which gives them all once none is down (null before that)
  function recorder() {
    let down = new Set(), all = [];
    return {
      press(code) { down.add(code); if (!all.includes(code)) all.push(code); },
      release(code) {
        down.delete(code);
        // macOS sends a page no keyup for a key let go while Command is held
        if (/^Meta/.test(code)) down = new Set([...down].filter(c => /^(Meta|Control|Alt|Shift)/.test(c)));
        return down.size ? null : all;
      },
    };
  }

  // The words on an endpoint's row: its keys, while they are on, or ""
  const rowWords = info => !info || !info.enabled ? "" : info.problem ? "hold to talk: see Edit" : `hold ${info.label} to talk`;

  // host: the element to build in; api, el, flash: desk.js's; refresh(): draw the status again. render(all, eid): the status's
  // hold_key, and the endpoint whose part to show (one that has none, as a phone or a new one: nothing)
  function build(host, { api, el, flash, refresh }) {
    host.innerHTML = MARKUP;
    const $ = id => host.querySelector("#" + id);
    let info = null, rec = null, beat = null, onSince = 0;

    async function save(changes) {
      const id = info.id;
      try { await api("/v1/hold-key", { endpoint: id, ...changes }); if (info && info.id === id) flash($("hkMsg"), ""); }
      catch (e) { if (info && info.id === id) flash($("hkMsg"), e.message, true); }
      delete $("hkAction").dataset.key; // show what was kept, also when a change was refused
      await refresh();
    }
    const recording = on => api("/v1/hold-key/record", { on }).catch(() => {});

    function stop() {
      if (!rec) return;
      rec = null;
      clearInterval(beat);
      removeEventListener("keydown", onDown, true);
      removeEventListener("keyup", onUp, true);
      removeEventListener("blur", stop);
      recording(false);
      $("hkRecord").textContent = "Change";
      $("hkFn").hidden = true;
      flash($("hkMsg"), "");
      if (info) $("hkKeys").textContent = info.label || "none";
    }
    async function take(keys) { stop(); await save({ keys }); }
    function onDown(e) {
      e.preventDefault(); e.stopPropagation();
      if (e.code === "Escape") return stop();
      if (!e.repeat && e.code) rec.press(e.code);
    }
    function onUp(e) {
      e.preventDefault(); e.stopPropagation();
      const keys = rec.release(e.code);
      if (keys && keys.length) take(keys);
    }
    $("hkRecord").onclick = () => {
      if (rec) return stop();
      rec = recorder();
      $("hkRecord").blur(); // Space would click it
      recording(true);
      beat = setInterval(() => recording(true), 5000);
      addEventListener("keydown", onDown, true);
      addEventListener("keyup", onUp, true);
      addEventListener("blur", stop);
      $("hkRecord").textContent = "Cancel";
      $("hkFn").hidden = false;
      $("hkKeys").textContent = "…";
      flash($("hkMsg"), "Press the keys together, then let go. Esc cancels.");
    };
    $("hkFn").onclick = () => take(["Fn"]);
    $("hkOn").onchange = e => save({ enabled: e.target.checked });
    $("hkAction").onchange = e => save({ action: e.target.value });

    function render(all, eid) {
      const next = (all && all.endpoints.find(e => e.id === eid)) || null;
      if ((info && info.id) !== (next && next.id)) { stop(); flash($("hkMsg"), ""); onSince = 0; }
      info = next;
      host.hidden = !info;
      if (!info) return;
      $("hkOn").checked = info.enabled;
      if (!rec) $("hkKeys").textContent = info.label || "none";
      const key = JSON.stringify([info.id, info.actions, info.default, info.action]);
      if ($("hkAction").dataset.key !== key) {
        $("hkAction").dataset.key = key;
        const option = (value, text) => el("option", { value }, text);
        const usual = info.actions.find(a => a.action === info.default), known = !info.action || info.actions.some(a => a.action === info.action);
        $("hkAction").replaceChildren(...(usual ? [option("", `As ${actionWords(usual)}`)] : []), ...info.actions.map(a => option(a.action, actionWords(a))),
          ...(known ? [] : [option(info.action, `${info.action} (not allowed)`)]));
        $("hkAction").value = info.action;
      }
      const app = info.app || { state: "off", message: "" }, on = info.enabled;
      onSince = on ? onSince || Date.now() : 0; // just switched on, the menu bar app takes a second or two to answer
      const trouble = !on ? "" : info.problem || (all.recording ? "" : app.message ||
        (app.state === "ready" || Date.now() - onSince < 5000 ? "" : "The menu bar app isn't watching the keys. Is Dispatch running?"));
      const box = $("hkTrouble"), permission = on && !info.problem && app.state === "permission";
      if (box.dataset.key !== trouble + permission) {
        box.dataset.key = trouble + permission;
        box.hidden = !trouble;
        box.replaceChildren(trouble + (permission ? " Allow Dispatch there. It only looks for these keys, and never reads or keeps what you type. " +
          "If this stays, quit Dispatch and open it again." : ""),
          ...(permission ? [el("button", { className: "small", onclick: () => api("/v1/open-settings", { what: "input" }) }, "Open Settings")] : []));
      }
      $("hkNote").textContent = note(info);
    }
    return { render, stop };
  }

  window.holdKey = { build, rowWords, actionWords, note, recorder };
})();
