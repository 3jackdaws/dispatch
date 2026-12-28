"""Home Assistant for home wake phrases: what's said goes to Home Assistant's Assist (its conversation API), and its reply
is what the endpoint says back. Stdlib only.

The address is a setting (places.home_url). The long-lived token is read from ~/.config/ha/token.txt each time, so it is never kept in the settings or the log.
"""
import json
import os
import urllib.request

TOKEN_FILE = os.path.expanduser("~/.config/ha/token.txt")
TIMEOUT_SEC = 20


def ask(text, url, token_file=None):
    """What Home Assistant, at url, says in reply to text (it acts on it too, as Assist does). Raises OSError on failure."""
    with open(token_file or TOKEN_FILE) as f:
        token = f.read().strip()
    body = json.dumps({"text": text, "language": "en"}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/api/conversation/process", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as r:
        reply = json.load(r)
    speech = (reply.get("response") or {}).get("speech", {}).get("plain", {}).get("speech")
    return speech or "Done."
