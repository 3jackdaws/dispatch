"""The notes site: the public address of the notes viewer (notes_viewer/), which the phone opens. It is a setting ("notes" in
config.json), empty until it's set, and read here by the service, the status checks and the Shortcut builder. The site's
token goes to that address, so only a plain https one counts. Stdlib only."""
import json
import re
from urllib.parse import urlsplit

from . import config

EXAMPLE = "https://notes.example.com"
UNSET = f"the notes site's address isn't set: set it on the Status tab, under Phone setup, such as {EXAMPLE}"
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


def _notes(settings=None):
    if settings is None:
        try:
            with open(config.PATH, encoding="utf-8") as f:
                settings = json.load(f)
        except (OSError, ValueError):
            settings = {}
    notes = settings.get("notes") if isinstance(settings, dict) else None
    return notes if isinstance(notes, dict) else {}
