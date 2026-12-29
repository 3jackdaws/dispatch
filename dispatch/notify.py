"""A notification on the phone, from a shell: on every device that has them turned on in the companion site (its Voice page).

  dispatch notify "The backup is done"
  dispatch notify "The report is ready" -t Backup -o reports/today.md

-o: what a tap opens: a note (its path in the notes folder, or a full path to one in it), or a page of the app (agent,
voice, schedule, files). Default: agent. The words are clipped to a line or two: the rest belongs in a note.

It asks the companion site on this Mac (notes_viewer/push.py), with its token. Exits with 1 when no device got it. Stdlib only;
bin/dispatch runs it with the system Python.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from dispatch import places  # noqa: E402

NOTES_LOCAL = os.environ.get("NOTES_VIEWER_LOCAL", "http://127.0.0.1:8890")
PAGES = ("agent", "voice", "schedule", "files")


def page(name, folder=None):
    """What -o names -> the app's page. ValueError for a path that isn't in the notes folder."""
    if name in PAGES:
        return "#/files/" if name == "files" else f"#/{name}"
    folder = os.path.realpath(folder or places.folder())
    path = os.path.realpath(os.path.join(folder, os.path.expanduser(name)))
    if not path.startswith(folder + os.sep) or not os.path.exists(path):
        raise ValueError(f"no note {name} in {folder}")
    kind = "files" if os.path.isdir(path) else "view"
    return f"#/{kind}/{urllib.parse.quote(os.path.relpath(path, folder), safe='')}"


def call(body, url=NOTES_LOCAL):
    """POST to the companion site -> (HTTP status, its answer). OSError when it doesn't answer, or its token can't be read."""
    with open(places.token_file(), encoding="utf-8") as f:
        token = f.read().strip()
    req = urllib.request.Request(url.rstrip("/") + "/api/voice/push/send", json.dumps(body).encode(), {
        "Content-Type": "application/json", "X-Notes-Viewer": "1", "Cookie": f"nv_auth={token}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {}


def cli(argv=None):
    p = argparse.ArgumentParser(prog="dispatch notify", description="Send a notification to the phone (every device that has "
                                "them on in the companion site, on its Voice page).")
    p.add_argument("text", help="what it says: a line or two")
    p.add_argument("-t", "--title", help="its title (default: Dispatch)")
    p.add_argument("-o", "--open", default="agent", metavar="NOTE|PAGE",
                   help=f"what a tap opens: a note's path, or {', '.join(PAGES)} (default: agent)")
    a = p.parse_args(argv)
    try:
        body = {"text": a.text, "open": page(a.open), **({"title": a.title} if a.title else {})}
        status, answer = call(body)
    except ValueError as e:
        sys.exit(f"dispatch notify: {e}")
    except OSError as e:
        sys.exit(f"dispatch notify: the companion site isn't answering ({e})")
    if status == 404:
        sys.exit("dispatch notify: the running companion site has no notifications yet: make notes-restart in Dispatch's folder")
    if status != 200:
        sys.exit(f"dispatch notify: {answer.get('error') or f'HTTP {status}'}")
    sent, failed = answer["sent"], answer["failed"]
    if not sent:
        sys.exit("dispatch notify: " + (f"it failed on {failed} device{'s' if failed != 1 else ''} (make notes-logs says why)" if failed
                                        else "no device has these on: turn them on in the app, on the Voice page"))
    print(f"sent to {sent} device{'s' if sent != 1 else ''}" + (f", failed on {failed}" if failed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(cli())
