"""The notes site's two settings ("notes" in config.json), read here by everything that needs them. Stdlib only.

site: the public address of the notes viewer (notes_viewer/), which the phone opens, empty until it's set. The site's token
goes to that address, so only a plain https one counts.
token_file: where the token is kept, for the notes viewer (which makes it), the service, the app, the Shortcut builder and
the Makefile (python -m dispatch.notes_site prints the path). Each reads the setting when it starts.
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from . import config

EXAMPLE = "https://notes.example.com"
UNSET = f"the notes site's address isn't set: set it on the Status tab, under Phone setup, such as {EXAMPLE}"
CODE = Path(__file__).resolve().parents[1]  # the checkout, or its copy in Dispatch.app
HOST = re.compile(r"(?!-)[a-z0-9-]+(\.[a-z0-9-]+)*")


def clean_site(text):
    """An address as typed -> "https://host" or "https://host:port", or "" for none. ValueError says what is wrong with it
    without repeating it: a pasted link can hold the token."""
    text = str(text or "").strip()
    if not text:
        return ""
    try:
        url = urlsplit(text)
        host, port = url.hostname or "", url.port
    except ValueError:
        raise ValueError(f"the notes site's address isn't a web address (it should be like {EXAMPLE})") from None
    if url.scheme != "https":
        raise ValueError(f"the notes site's address has to start with https:// (like {EXAMPLE})")
    if "@" in url.netloc:
        raise ValueError("the notes site's address can't have a user name or password in it")
    if url.path not in ("", "/") or "?" in text or "#" in text:
        raise ValueError(f"the notes site's address is only the site (like {EXAMPLE}), with nothing after it")
    if not HOST.fullmatch(host) or port == 0 or re.search(r"\s", text):
        raise ValueError(f"the notes site's address isn't a web address (it should be like {EXAMPLE})")
    return f"https://{host}" + (f":{port}" if port not in (None, 443) else "")


def site(settings=None):
    """The address in settings (the whole config; None reads the file), "" when it isn't set. ValueError when it is set to
    something that can't be used (an edit by hand)."""
    return clean_site(_notes(settings).get("site"))


def checkout():
    """The folder the repo is in. The code in Dispatch.app is a copy: app/build.sh writes where it came from beside it."""
    try:
        return Path((CODE / "checkout.txt").read_text(encoding="utf-8").rstrip("\n"))
    except OSError:
        return CODE


def token_file(settings=None):
    """The token's file: NOTES_VIEWER_TOKEN_FILE, else the token_file setting, else notes-viewer.token in the checkout. ~ is
    the home folder, and a relative path starts at the checkout, whichever process asks."""
    path = os.environ.get("NOTES_VIEWER_TOKEN_FILE") or _notes(settings).get("token_file")
    path = path.strip() if isinstance(path, str) else ""
    return checkout() / os.path.expanduser(path or "notes-viewer.token")


def _notes(settings=None):
    if settings is None:
        try:
            with open(config.PATH, encoding="utf-8") as f:
                settings = json.load(f)
        except (OSError, ValueError):
            settings = {}
    notes = settings.get("notes") if isinstance(settings, dict) else None
    return notes if isinstance(notes, dict) else {}


if __name__ == "__main__":
    print(token_file())
