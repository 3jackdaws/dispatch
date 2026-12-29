/* Speech recognition, among the Mac's settings, under Speech (desk.js builds and draws it): the main model, which is the only one that
 * listens, the backup an agent can ask for a second opinion, how long a prompt's audio is kept for that, and how each model is
 * doing. The service has the list and the rules (speech_models.py); a change downloads and loads there, and the page follows
 * it with its status poll.
 */
(() => {
  "use strict";

  const MARKUP = `
    <div class="drow set"><div class="lab"><label for="smMain" title="It keeps listening while another one loads">Main model</label><small>Hears everything: wake phrases, and what you say</small></div>
      <div class="ctl"><select id="smMain"></select></div></div>
    <div class="drow set"><div class="lab"><label for="smBackup" title="It loads for that, and leaves the memory after five minutes">Backup model</label><small>Runs only when an agent asks for a second opinion</small></div>
      <div class="ctl"><select id="smBackup"></select></div></div>
    <div class="drow set"><div class="lab"><label for="smKeep" title="The last 8 prompts of each endpoint. Muting the microphone clears it, and so does a restart.">Keep prompt audio</label>
      <small>For a second opinion. In memory only, never on disk. <span id="smKept"></span></small></div>
      <div class="ctl"><select id="smKeep"></select></div></div>
    <div id="smNote" class="warnbox" hidden></div>
    <details class="more"><summary>Models on this Mac<span id="smNow" class="msg"></span></summary><div id="smModels"></div></details>
    <div id="smCautions"></div>
    <div id="smMsg" class="msg"></div>`;

  const TONE = { ready: "ok", failed: "bad", downloading: "warn", loading: "warn" };
  const size = gb => gb < 1 ? `${Math.round(gb * 1000)} MB` : `${Math.round(gb * 10) / 10} GB`;

  // The state of a model, in a few words
  function stateWords(m) {
    if (m.state === "downloading") return `downloading ${Math.round((m.progress || 0) * 100)}%`;
    if (m.state === "downloaded") return m.role === "backup" ? "loads when asked for" : "downloaded, not loaded";
    return m.state;
  }

  // What is under a model's name: its memory or download, and what it can do
  function detail(m) {
    const memory = m.state === "ready" ? `${m.measured ? "" : "about "}${size(m.memory_gb)} of memory`
      : m.state === "not downloaded" ? `${size(m.download_gb)} to download, about ${size(m.memory_gb)} of memory` : `about ${size(m.memory_gb)} of memory`;
    const can = [m.can.main ? "live text and finished phrases" : "finished phrases only", m.can.timestamps && "word times",
                 m.can.confidence && "confidence", !m.can.hints && "no vocabulary hints"].filter(Boolean).join(", ");
    return `${memory} · ${can} · ${m.license}`;
  }

  // Beside the closed list: the models that are being fetched or that failed, else how many are loaded
  const nowWords = models => models.filter(m => TONE[m.state] && m.state !== "ready").map(m => `${m.name}: ${stateWords(m)}`).join(", ")
    || `${models.filter(m => m.state === "ready").length} loaded`;

  // An option's words: what choosing it costs when it isn't there yet
  const optionWords = m => m.name + (m.state === "not downloaded" ? ` (downloads ${size(m.download_gb)})` : "");
  const keepWords = n => n ? `${n} minutes` : "Off";

  // host: the element to build in; api, el, flash: desk.js's; refresh(): draw the status again
  function build(host, { api, el, flash, refresh }) {
    host.innerHTML = MARKUP;
    const $ = id => host.querySelector("#" + id);

    async function save(changes) {
      try { await api("/v1/speech-models", changes); flash($("smMsg"), ""); }
      catch (e) { flash($("smMsg"), e.message, true); }
      for (const id of ["smMain", "smBackup", "smKeep"]) delete $(id).dataset.key; // show what was kept, also when it was refused
      await refresh();
    }
    $("smMain").onchange = e => save({ main: e.target.value });
    $("smBackup").onchange = e => save({ backup: e.target.value });
    $("smKeep").onchange = e => save({ keep_minutes: Number(e.target.value) });

    function fill(sel, options, chosen) {
      const key = JSON.stringify([options, chosen]);
      if (sel.dataset.key === key || document.activeElement === sel && sel.dataset.key) return;
      sel.dataset.key = key;
      sel.replaceChildren(...options.map(([value, text]) => el("option", { value, selected: value === chosen }, text)));
      sel.value = chosen;
    }

    function render(info) {
      if (!info) return;
      const listening = info.models.find(m => m.id === info.main);
      const busy = info.changing || !["ready", "failed"].includes(listening.state);
      fill($("smMain"), info.models.filter(m => m.can.main).map(m => [m.id, optionWords(m)]), info.main);
      fill($("smBackup"), [["", "None"], ...info.models.filter(m => m.id !== info.main).map(m => [m.id, optionWords(m)])], info.backup);
      fill($("smKeep"), info.keep_choices.map(n => [String(n), keepWords(n)]), String(info.keep_minutes));
      $("smMain").disabled = $("smBackup").disabled = busy;
      $("smKept").textContent = info.kept.prompts ? `Now ${info.kept.prompts}, ${Math.max(0.1, info.kept.bytes / 1e6).toFixed(1)} MB.` : "";
      $("smNote").hidden = !info.note;
      $("smNote").textContent = info.note;
      $("smModels").replaceChildren(...info.models.map(m => el("div", { className: "drow set" },
        el("span", {}, el("b", {}, m.name), m.role ? ` · ${m.role === "main" ? "listens" : "backup"}` : "",
          el("div", { className: "msg", title: m.about }, m.why ? m.why : detail(m))),
        el("span", { className: "pill " + (TONE[m.state] || ""), title: m.why }, stateWords(m)))));
      $("smNow").textContent = nowWords(info.models);
      $("smCautions").replaceChildren(...info.cautions.map(text => el("div", { className: "msg" }, text)));
    }
    return { render };
  }

  window.speechModels = { build, stateWords, detail, nowWords, optionWords };
})();
