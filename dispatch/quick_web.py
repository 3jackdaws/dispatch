#!/usr/bin/python3 -I
"""The quick-question agent's web tools (quick.py): an MCP server on stdio with web_search and read_page, both done in
the dedicated "Claude" Chrome that the chrome-pilot skill drives (pilot.py --browser pilot, port 9223), never the
user's own Chrome.

Each tool opens a new tab there, reads its text and closes the tab. Nothing else is possible: no clicking, typing,
forms or logins, only http(s) pages, at most MAX_CALLS calls per server (one server per question), and page text is
returned as data for the model to read. Stdlib only and no relative imports, so it runs as a script with the system
Python (quick.py: `quick_web.py`, the MCP server).
"""
import json
import os
import subprocess
import sys
import urllib.parse

PILOT = os.path.expanduser(os.environ.get("DISPATCH_PILOT") or "~/.claude/skills/chrome-pilot/scripts/pilot.py")
BROWSER = "pilot"  # the dedicated Claude Chrome: the user's main Chrome is never used
SEARCH_URL = "https://www.google.com/search?hl=en&q="
SEARCH_SELECTOR = "#rcnt"  # Google's results column, without the page's menus
MAX_CALLS = 4
SEARCH_CHARS, PAGE_CHARS = 4000, 6000
STEP_TIMEOUT_SEC = 15


def pilot(*args, run=subprocess.run):
    """pilot.py's output for one command in the Claude browser; raises RuntimeError with what went wrong."""
    try:
        res = run([PILOT, "--browser", BROWSER, *args], capture_output=True, text=True, timeout=STEP_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"the browser took more than {STEP_TIMEOUT_SEC} s")
    except OSError as e:
        raise RuntimeError(f"can't run pilot.py: {e}")
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "pilot.py failed").strip()[:300])
    return res.stdout


def read(url, chars, selector=None, run=subprocess.run):
    """The visible text of url, opened in a new tab of the Claude browser that is closed again afterwards."""
    opened = pilot("open", url, run=run).strip()
    tab = opened.rpartition("  |  ")[2] or url  # the address it ended up at, which finds the tab again
    try:
        try:
            return pilot("text", tab, "--max", str(chars), *(["--selector", selector] if selector else []), run=run)
        except RuntimeError:
            if not selector:
                raise
            return pilot("text", tab, "--max", str(chars), run=run)  # no results column: the whole page
    finally:
        try:
            pilot("close", tab, run=run)
        except RuntimeError:
            pass


def web_url(url):
    """url if it is a web page the tools may open, else None: http(s) with a host, not a local or file address."""
    try:
        u = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or not host or host == "localhost" or host.endswith(".local"):
        return None
    if host.replace(".", "").isdigit() or ":" in host:
        return None  # an IP address: the home network, not the web
    return u.geturl()


MCP_TOOLS = [
    {"name": "web_search",
     "description": "Search the web (Google) and get the results page as text: answer boxes (weather, scores, times, "
                    "conversions), snippets and links. Use only for current or factual information you don't know.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "description": "the search"}},
                     "required": ["query"], "additionalProperties": False}},
    {"name": "read_page",
     "description": "Read the text of one web page (http or https), e.g. a result from web_search when its snippet "
                    "isn't enough.",
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}},
                     "required": ["url"], "additionalProperties": False}},
]


def mcp_call(name, args, run=subprocess.run):
    """One tool call -> (text, is_error)."""
    try:
        if name == "web_search":
            query = str(args.get("query") or "").strip()
            if not query:
                return "give a query", True
            return read(SEARCH_URL + urllib.parse.quote_plus(query[:300]), SEARCH_CHARS, SEARCH_SELECTOR, run), False
        if name == "read_page":
            url = web_url(args.get("url"))
            if not url:
                return "only http or https web pages can be read", True
            return read(url, PAGE_CHARS, run=run), False
    except RuntimeError as e:
        return f"the browser failed: {e}", True
    return f"no tool {name}", True


def mcp_server(stdin=sys.stdin, stdout=sys.stdout, run=subprocess.run):
    """A minimal MCP server on stdio (JSON-RPC, one message per line), as schedule.py's, with the two web tools."""
    calls = 0
    for line in stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or "id" not in msg:
            continue  # a notification
        method, params = msg.get("method"), msg.get("params") or {}
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        if method == "initialize":
            reply["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                               "capabilities": {"tools": {}}, "serverInfo": {"name": "dispatch-web", "version": "1"}}
        elif method == "tools/list":
            reply["result"] = {"tools": MCP_TOOLS}
        elif method == "tools/call":
            calls += 1
            if calls > MAX_CALLS:
                text, bad = f"no more web lookups for this question (at most {MAX_CALLS}): answer with what you have", True
            else:
                text, bad = mcp_call(params.get("name"), params.get("arguments") or {}, run)
            reply["result"] = {"content": [{"type": "text", "text": text}], "isError": bad}
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": f"no method {method}"}
        stdout.write(json.dumps(reply) + "\n")
        stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(mcp_server())
