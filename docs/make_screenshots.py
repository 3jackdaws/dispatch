"""Mock screenshots of the companion site, on the Mac (a wide window, as Dispatch.app shows it) and on a phone.

A mock voice service (fixtures from the real API's shapes, made-up content) on :8896 answers the companion site's calls.
The real companion site runs on :8897 against a mock notes folder and the mock agent's session: the Mac's shots come
from 127.0.0.1 (so they have the Mac's tabs), the phone's through a made-up tunnel (X-Forwarded-For, so they don't).
The fixtures in screenshots/fixtures/ are the shapes of /status, /v1/endpoints and /v1/status, scrubbed; everything
else (notes, sessions, transcripts, agent messages, log) is made up below. Nothing touches the running services.

Needs Playwright with Chromium in some Python (not the project's .venv, which runs the companion site):
  python3 -m venv /tmp/pw && /tmp/pw/bin/pip install playwright && /tmp/pw/bin/python -m playwright install chromium
  /tmp/pw/bin/python docs/make_screenshots.py      # writes docs/screenshots/*.png (or the folder given)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from dispatch.voice import slash_commands  # noqa: E402 -- stdlib only

OUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else REPO / "docs/screenshots"
FX = REPO / "docs/screenshots/fixtures"
WORK = Path(tempfile.mkdtemp(prefix="dispatch-shots-"))
VOICE_PORT, NOTES_PORT = 8896, 8897
NOW = time.time()
HOME = "/Users/alex"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def scrub(obj):
    s = json.dumps(obj).replace(os.path.expanduser("~"), HOME)
    return json.loads(s)


# ---- the voice service's responses ---------------------------------------------------------------------------------

def load(name):
    return scrub(json.load(open(FX / name)))


STATUS = load("status.json")
STATUS["service"].update(started=NOW - 6 * 3600, uptime=6 * 3600)
STATUS["voice"]["on_wake"] = STATUS["config"]["voice"]["on_wake"] = f"{HOME}/.local/bin/speak --stop"
ENDPOINTS = load("v1_endpoints.json")
for ep in ENDPOINTS["endpoints"] + STATUS["endpoints"]:
    if ep["id"] == "phone":
        ep["level"] = {"rms": 0.0, "peak": 0.0, "age": 1.0}
V1STATUS = load("v1_status.json")
V1STATUS["generated"] = NOW
for g in V1STATUS["groups"]:
    for it in g["items"]:
        if it["name"] == "Endpoint Phone":
            it.update(status="ok", detail="page open on the phone · listening off")
        if it["name"] == "Last request":
            it["detail"] = "answered 12 min ago"
V1STATUS.update(status="ok", counts={"ok": 18, "warn": 0, "down": 0})


def msg(role, text, ago):
    return {"role": role, "text": text, "time": iso(NOW - ago)}


AGENTS = {"agents": [{
    "event": "agent-transcript", "directory": f"{HOME}/notes", "name": "dispatch-notes-4f2a91",
    "session": "6b1c2d3e-4f50-4a61-9b72-8c93d4e5f601", "reset": True, "messages": [
        msg("user", "add oat milk and coffee filters to the grocery list", 1500),
        msg("tool", "Read groceries.md", 1497),
        msg("tool", "Edit groceries.md", 1495),
        msg("assistant", "Added **oat milk** and **coffee filters** to `groceries.md`, under Pantry.", 1493),
        msg("user", "what's on my list for this weekend", 620),
        msg("tool", "Read todo.md", 618),
        msg("assistant", "Three things for the weekend:\n\n1. Pick up the bike from the shop (Saturday, before 4 pm)\n"
                         "2. Book the Lisbon flights\n3. Clean the gutters if it stays dry", 615),
        msg("user", "remind me what temperature the thermostat drops to at night", 95),
        msg("tool", "Read house/thermostat-schedule.md", 93),
        msg("assistant", "It drops to **64 °F at 10:30 pm** on weeknights and 11:30 pm on weekends, "
                         "and comes back up to 69 °F at 6:30 am.", 90),
    ]}]}
SUBAGENTS = {"subagents": [{"event": "subagents", "directory": f"{HOME}/notes", "name": "dispatch-notes-4f2a91",
                            "subagents": [{"id": "a1", "description": "Compare flight prices to Lisbon",
                                           "type": "general-purpose", "background": False, "status": "completed",
                                           "started": iso(NOW - 2400), "ended": iso(NOW - 2280), "doing": "",
                                           "calls": 9, "report": "Cheapest nonstop in late March is about $640 "
                                                                 "round trip; Thursday out, Monday back."}]}]}


def words(canary, parakeet=None, agreement=1.0):
    parakeet = parakeet or canary
    a, b = canary.split(), parakeet.split()
    align = [[x, b[i] if i < len(b) else "", 1.0 if i < len(b) and x.lower().strip(",.?") == b[i].lower().strip(",.?")
              else 0.4, "same" if i < len(b) and x.lower().strip(",.?") == b[i].lower().strip(",.?") else "diff"]
             for i, x in enumerate(a)]
    return {"text": parakeet, "agreement": agreement, "heard_nothing": False, "mean_confidence": 0.97,
            "min_confidence": 0.88, "ms": 71, "model": "mlx-community/parakeet-tdt-0.6b-v2", "alignment": align,
            "sentences": [{"canary": canary, "parakeet": parakeet, "agreement": agreement, "from": 0, "to": len(a)}]}


def record(ep, name, ago, parts):
    ps, t = [], NOW - ago
    for p in parts:
        base = {"endpoint": ep, "endpoint_name": name, "ts": t, "text": "", "wake": "", "action": "agent:~/notes",
                "seconds": None, "reason": "", "prompt": ""}
        base.update(p)
        ps.append(base)
        t += (p.get("seconds") or 0.5) + 0.3
    outcomes = {}
    for p in ps:
        outcomes[p["outcome"]] = outcomes.get(p["outcome"], 0) + 1
    checks = [p["check"]["agreement"] for p in ps if p.get("check")]
    return {"endpoint": ep, "endpoint_name": name, "start": ps[0]["ts"], "end": t, "parts": ps,
            "text": " ".join(p["text"] for p in ps if p["text"]), "targets": sorted({p["action"] for p in ps}),
            "outcomes": outcomes, "agreement": min(checks) if checks else None,
            "weak": sum(1 for c in checks if c < 0.8), "silent": 0}


def said(text, wake="Computer", action="agent:~/notes", parakeet=None, agreement=1.0):
    return {"outcome": "dictated", "text": text, "wake": wake, "action": action, "seconds": len(text) / 14,
            "check": words(text, parakeet, agreement)}


def sent(prompt, action="agent:~/notes"):
    return {"outcome": "sent", "reason": "auto-submit", "prompt": prompt, "action": action}


TRANSCRIPTS = {"next": None, "transcripts": [
    record("kitchen", "Kitchen", 95, [said("Computer remind me what temperature the thermostat drops to at night"),
                                      sent("remind me what temperature the thermostat drops to at night")]),
    record("office", "Office", 300, [{"outcome": "ignored", "reason": "no wake phrase", "action": "type",
                                     "text": "yeah I think that works for Thursday", "seconds": 2.4,
                                     "check": words("yeah I think that works for Thursday")}]),
    record("kitchen", "Kitchen", 410, [said("hey claude turn off the kitchen lights", wake="hey claude",
                                            action="home"), sent("turn off the kitchen lights", action="home")]),
    record("office", "Office", 620, [said("Computer what's on my list for this weekend"),
                                     sent("what's on my list for this weekend")]),
    record("phone", "Phone", 1500, [said("add oat milk and coffee filters to the grocery list", wake="",
                                         parakeet="Add oat milk and coffee filters to the grocery list."),
                                    sent("add oat milk and coffee filters to the grocery list")]),
    record("office", "Office", 2100, [said("Computer start a note called Lisbon trip ideas"),
                                      said("restaurants near the Alfama and a day trip to Sintra",
                                           parakeet="Restaurants near the Alfama and a day trip to Sintra.",
                                           agreement=0.92),
                                      sent("start a note called Lisbon trip ideas, restaurants near the Alfama and "
                                           "a day trip to Sintra")]),
    record("kitchen", "Kitchen", 2900, [said("hey claude set the living room to sixty eight", wake="hey claude",
                                             action="home", parakeet="Hey Claude, set the living room to 68.",
                                             agreement=0.71),
                                        sent("set the living room to 68", action="home")]),
    record("office", "Office", 3600, [said("Computer never mind", action="agent:~/notes"),
                                      {"outcome": "cancelled", "text": "", "seconds": None}]),
]}


def stamp(ago):
    return datetime.fromtimestamp(NOW - ago).strftime("%Y-%m-%d %H:%M:%S")


LOG = {"lines": [
    f"{stamp(98)} INFO    dispatch.pipeline: wake 'Computer' as 'agent:~/notes' on kitchen, 4.9 s of speech",
    f"{stamp(95)} INFO    dispatch.pipeline: auto-submit to agent:~/notes (kitchen)",
    f"{stamp(91)} INFO    dispatch.tts: job 41 queued on kitchen: 112 chars",
    f"{stamp(90)} INFO    dispatch.audio: output stream open on 'EMEET OfficeCore M0 Plus'",
    f"{stamp(84)} INFO    dispatch.tts: job 41 finished: 6.12 s audio, 1.04 s to first sound",
    f"{stamp(78)} INFO    dispatch.audio: output closed on 'EMEET OfficeCore M0 Plus' (idle)",
    f"{stamp(40)} INFO    dispatch.browser: phone: session opened",
    f"{stamp(12)} INFO    dispatch.status: 18 ok, 0 warn, 0 down",
]}


# what the mock agent's Claude Code lists (slash_commands.menu)
SKILLS = [{"name": n, "description": d, "argumentHint": hint, "source": source} for n, d, hint, source in (
    ("weekly-review", "Go through the week's notes and list what is still open", "[week]", "project"),
    ("tidy-notes", "Fix headings, tags and broken links in a folder", "<folder>", "project"),
    ("trip-plan", "Plan a trip from dates and a place", "<place> <dates>", "user"),
    ("pdf", "Read, merge, split and fill in PDF files", "", "synced"))]
SKILLS += [{"name": "code-review", "menuDescription": "Review the current diff or a PR for bugs", "argumentHint": "[low|medium|high]", "builtin": True}]
# a stand-in for the claude command, which only says the size of the context window (claude_info.py)
CLAUDE = """#!/usr/bin/python3
import json, sys
for line in sys.stdin:
    r = {"rawMaxTokens": 200000, "autoCompactThreshold": 167000, "isAutoCompactEnabled": True, "autocompactSource": "model-default",
         "model": sys.argv[-1]}
    print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": json.loads(line)["request_id"],
                                                               "response": r}}), flush=True)
"""


def sse(handler, first=None):
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Cache-Control", "no-cache")
    handler.end_headers()
    try:
        if first:
            handler.wfile.write(f"data: {json.dumps(first)}\n\n".encode())
            handler.wfile.flush()
        for _ in range(120):
            time.sleep(1)
            handler.wfile.write(b": keepalive\n\n")
            handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        pass


class Voice(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/status":
            self.send_json(STATUS)
        elif path == "/health":
            self.send_json({"ready": True, "mute": False, "queued": 0, "voice": "idle", "muted": False})
        elif path == "/v1/endpoints":
            self.send_json(ENDPOINTS)
        elif path == "/v1/agents":
            if self.headers.get("User-Agent", "").startswith("Python-urllib"):  # the companion site: its agent is the mock folder
                self.send_json({"agents": [{**a, "directory": str(WORK / "notes")} for a in AGENTS["agents"]]})
            else:
                self.send_json(AGENTS)
        elif path == "/v1/subagents":
            self.send_json(SUBAGENTS)
        elif path == "/v1/voice/settings":
            self.send_json({"voice": STATUS["config"]["voice"]})
        elif path == "/v1/transcripts":
            self.send_json(TRANSCRIPTS)
        elif path == "/v1/status":
            self.send_json(V1STATUS)
        elif path == "/v1/log":
            self.send_json(LOG)
        elif path == "/v1/watchdog":
            self.send_json({"now": NOW, "state": {"checked": NOW - 20, "jobs": {"com.dispatch.voice": {
                "summary": "running", "detail": ""}}}, "events": [], "restarts": {}})
        elif path == "/v1/voices":
            self.send_json({"ready": True, "loaded": True, "latency": {"median_ms": 18, "p95_ms": 31},
                            "voices": [], "enrolling": None})
        elif path == "/v1/workers":
            self.send_json({"workers": []})
        elif path == "/v1/agents/slash" or path == "/v1/web/phone/slash":
            self.send_json(slash_commands.menu("/", path == "/v1/agents/slash", lambda d: SKILLS))
        elif path == "/v1/web/phone/prompt":
            self.send_json({"allowed": True, "reason": None, "session": None})
        elif path == "/v1/transcripts/heard":
            self.send_json({"heard": []})
        elif path == "/v1/phone-setup":
            self.send_json({"link": "https://notes.example.com/?token=mock"})
        elif path == "/v1/audio/level":
            self.send_json({"rms": 0.004, "peak": 0.02, "age": 0.05})
        elif path == "/v1/events" or path == "/v1/voice/events":
            sse(self)
        elif path.startswith("/v1/web/"):
            sse(self, {"event": "session", "id": uuid.uuid4().hex})
        else:
            self.send_error(404)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_json({"ok": True})


# ---- the notes folder and its sessions -----------------------------------------------------------------------------

NOTES = {
    "groceries.md": "# Groceries\n\n## Produce\n- [x] Lemons\n- [ ] Spinach\n- [ ] Avocados (2)\n\n## Pantry\n"
                    "- [ ] Oat milk\n- [ ] Coffee filters\n- [x] Rice\n- [ ] Olive oil\n\n## Freezer\n- [ ] Peas\n",
    "todo.md": "# This weekend\n\n1. Pick up the bike from the shop (**Saturday, before 4 pm**)\n2. Book the Lisbon "
               "flights\n3. Clean the gutters if it stays dry\n\n# Later\n\n- Replace the hallway smoke alarm battery\n"
               "- Return the library books\n",
    "trips/lisbon-trip-ideas.md": "# Lisbon trip ideas\n\nFour nights in late March.\n\n| Day | Plan |\n| --- | --- |\n"
                                  "| Thu | Arrive, walk the Alfama, dinner at a tasca |\n| Fri | Belém: the tower, "
                                  "the monastery, pastéis |\n| Sat | Day trip to Sintra (train from Rossio, 40 min) |\n"
                                  "| Sun | LX Factory, sunset at Miradouro da Senhora do Monte |\n\n## To book\n\n"
                                  "- [ ] Flights\n- [ ] Pena Palace tickets (timed entry)\n- [x] Apartment in Graça\n",
    "house/thermostat-schedule.md": "# Thermostat schedule\n\n| When | Weekdays | Weekends |\n| --- | --- | --- |\n"
                                    "| Wake | 69 °F at 6:30 am | 69 °F at 7:30 am |\n| Away | 62 °F at 8:30 am | — |"
                                    "\n| Home | 69 °F at 5:00 pm | — |\n| Night | 64 °F at 10:30 pm | 64 °F at 11:30 pm |"
                                    "\n\nThe automation lives in Home Assistant as `climate_schedule`.\n\n"
                                    "```yaml\ntrigger:\n  - platform: time\n    at: \"22:30:00\"\naction:\n"
                                    "  - service: climate.set_temperature\n    data:\n      temperature: 64\n```\n",
    "house/paint-colors.md": "# Paint colors\n\n- Living room: *Pale Oak* (eggshell)\n- Hallway: *Classic Gray*\n",
    "recipes/weeknight-chili.md": "# Weeknight chili\n\nServes 4, about 45 minutes.\n\n1. Brown 1 lb ground turkey "
                                  "with an onion.\n2. Add 2 cans of beans, a can of tomatoes, 2 tbsp chili powder.\n"
                                  "3. Simmer 30 minutes.\n",
    "ideas.md": "# Ideas\n\n- A wake phrase for the garage\n- Read the weather on the kitchen speaker at 7 am\n",
}
MTIMES = {"groceries.md": 1493, "todo.md": 7200, "trips/lisbon-trip-ideas.md": 2100,
          "house/thermostat-schedule.md": 86400 * 3, "house/paint-colors.md": 86400 * 9,
          "recipes/weeknight-chili.md": 86400 * 14, "ideas.md": 86400 * 2}


def write_session(folder, sid, title, turns, tools_per_reply=1):
    lines = [{"type": "ai-title", "aiTitle": title}]
    for role, text, ago in turns:
        if role == "user":
            lines.append({"type": "user", "timestamp": iso(NOW - ago), "message": {"role": "user", "content": text}})
        else:
            blocks = [{"type": "tool_use", "id": f"t{i}", "name": "Read", "input": {}} for i in range(tools_per_reply)]
            blocks.append({"type": "text", "text": text})
            lines.append({"type": "assistant", "timestamp": iso(NOW - ago),
                          "message": {"role": "assistant", "content": blocks, "model": "claude-opus-5-5",
                                      "usage": {"input_tokens": 4, "cache_read_input_tokens": 84_300}}})
    p = folder / f"{sid}.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    os.utime(p, (NOW - turns[-1][2], NOW - turns[-1][2]))


def build_notes():
    root, projects = WORK / "notes", WORK / "projects"
    for d in (root, projects):
        d.mkdir(parents=True)
    for rel, text in NOTES.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        os.utime(f, (NOW - MTIMES[rel], NOW - MTIMES[rel]))
    for d, ago in (("house", 86400 * 3), ("trips", 2100), ("recipes", 86400 * 14)):
        os.utime(root / d, (NOW - ago, NOW - ago))
    a = AGENTS["agents"][0]["messages"]
    write_session(projects, "6b1c2d3e-4f50-4a61-9b72-8c93d4e5f601", "Groceries, weekend plans and thermostat",
                  [(m["role"], m["text"], NOW - datetime.fromisoformat(m["time"][:-1] + "+00:00").timestamp())
                   for m in a if m["role"] in ("user", "assistant")])
    write_session(projects, "1a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d", "Lisbon trip ideas", [
        ("user", "start a note called Lisbon trip ideas, restaurants near the Alfama and a day trip to Sintra", 2100),
        ("assistant", "Created `trips/lisbon-trip-ideas.md` with a four-day plan, the Sintra day trip on Saturday "
                      "and a short list of things to book.", 2080)])
    write_session(projects, "9f8e7d6c-5b4a-4392-8a1b-0c9d8e7f6a5b", "Weeknight chili recipe", [
        ("user", "save a quick chili recipe for weeknights", 86400 * 14),
        ("assistant", "Saved `recipes/weeknight-chili.md`: turkey, two cans of beans, about 45 minutes.",
         86400 * 14 - 30)])
    (WORK / "token").write_text("mock-token-for-screenshots")
    os.chmod(WORK / "token", 0o600)
    return root, projects


# ---- capture -------------------------------------------------------------------------------------------------------

def wait_port(port):
    import socket
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.1)
    raise SystemExit(f"nothing on :{port}")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    root, projects = build_notes()
    server = ThreadingHTTPServer(("127.0.0.1", VOICE_PORT), Voice)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (WORK / "bin").mkdir()
    (WORK / "bin/claude").write_text(CLAUDE)
    (WORK / "bin/claude").chmod(0o755)
    env = dict(os.environ, PATH=f"{WORK / 'bin'}:{os.environ['PATH']}", NOTES_VIEWER_ROOT=str(root), NOTES_VIEWER_PROJECTS=str(projects),
               NOTES_VIEWER_TOKEN_FILE=str(WORK / "token"),
               NOTES_VIEWER_VOICE_URL=f"http://127.0.0.1:{VOICE_PORT}")
    notes = subprocess.Popen([str(REPO / ".venv/bin/python"), "-m", "dispatch.notes_viewer",
                              "--host", "127.0.0.1", "--port", str(NOTES_PORT)], cwd=REPO, env=env)
    try:
        wait_port(VOICE_PORT)
        wait_port(NOTES_PORT)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            desktop(browser)
            phone(browser)
            browser.close()
    finally:
        notes.terminate()
        server.shutdown()
        shutil.rmtree(WORK, ignore_errors=True)


def desktop(browser):
    """The companion site in a wide window on the Mac itself (as Dispatch.app shows it): its menu has the Mac's tabs."""
    for scheme in ("light", "dark"):
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2, color_scheme=scheme)
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{NOTES_PORT}/?token=mock-token-for-screenshots")
        page.wait_for_timeout(800)
        views = [("agent", "#/agent"), ("commands", "#/agent"), ("note", "#/view/trips/lisbon-trip-ideas.md"), ("settings", "#/settings/listening"),
                 ("settings-endpoints", "#/settings/endpoints"), ("transcripts", "#/transcripts"), ("activity", "#/activity"),
                 ("status", "#/status")]
        if scheme == "dark":
            views = [("agent", "#/agent"), ("commands", "#/agent"), ("status", "#/status")]
        for name, hash_ in views:
            page.goto(f"http://127.0.0.1:{NOTES_PORT}/{hash_}")
            page.wait_for_timeout(5000 if name == "agent" else 1500)  # the context window's size comes with the second answer
            commands(page, name)
            fn = f"mac-{name}" + ("-dark" if scheme == "dark" else "")
            page.screenshot(path=OUT / f"{fn}.png")
            print("wrote", fn)
        ctx.close()


def phone(browser):
    for scheme in ("light", "dark"):
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True,
                                  has_touch=True, color_scheme=scheme,
                                  user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
                                             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 "
                                             "Safari/604.1",
                                  extra_http_headers={"X-Forwarded-For": "203.0.113.7"})  # through the tunnel
        page = ctx.new_page()
        base = f"http://127.0.0.1:{NOTES_PORT}/?token=mock-token-for-screenshots"
        page.goto(base)
        page.wait_for_timeout(800)
        views = [("files", "#/files/"), ("note", "#/view/groceries.md"), ("agent", "#/agent"), ("commands", "#/agent"), ("voice", "#/voice"), ("menu", "#/files/")]
        if scheme == "dark":
            views = [("agent", "#/agent"), ("commands", "#/agent")]
        for name, hash_ in views:
            page.goto(f"http://127.0.0.1:{NOTES_PORT}/{hash_}")
            page.wait_for_timeout(5000 if name == "agent" else 1500)
            commands(page, name)
            if name == "menu":
                page.click("#menu-btn")
                page.wait_for_timeout(400)
            fn = f"phone-{name}" + ("-dark" if scheme == "dark" else "")
            page.screenshot(path=OUT / f"{fn}.png")
            print("wrote", fn)
        ctx.close()


def commands(page, name):
    """The menu of commands that "/" opens in the text box, for the "commands" shot; else the box emptied."""
    if page.locator("#prompt-text").is_visible():
        page.fill("#prompt-text", "/" if name == "commands" else "")
        page.wait_for_timeout(500)


if __name__ == "__main__":
    main()
