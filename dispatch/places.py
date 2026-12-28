"""The folders and addresses a user sets ("notes" and "home" in config.json), read here by everything that needs them. Each
is empty until it's set, and then has the default given here. Stdlib only.

folder: the notes folder (~/notes), for the notes viewer, the reports of workers and a new user's wake phrase.
site: the public address of the notes viewer (notes_viewer/), which the phone opens, empty until it's set. The site's token
goes to that address, so only a plain https one counts.
token_file: where the token is kept, for the notes viewer (which makes it), the service, the app, the Shortcut builder and
the Makefile (python -m dispatch.places prints the path).
home url: Home Assistant's address, for Assist, the house agent and the status check.

The notes viewer reads its folder and the token's file when it starts, the service and the app the token's file.
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from . import config

EXAMPLE = "https://notes.example.com"
UNSET = f"the notes site's address isn't set: set it on the Status tab, such as {EXAMPLE}"
HOME_URL = "http://homeassistant.local:8123"  # where a Home Assistant is unless told otherwise
CODE = Path(__file__).resolve().parents[1]  # the checkout, or its copy in Dispatch.app
HOST = re.compile(r"(?!-)[a-z0-9-]+(\.[a-z0-9-]+)*")


def clean_site(text):
    """The notes site's address as typed -> "https://host" or "https://host:port", or "" for none (see _origin)."""
    return _origin(text, "the notes site's address", EXAMPLE, {"https": 443})


def clean_home(text):
    """Home Assistant's address as typed -> "http(s)://host:port", or "" for the default (see _origin)."""
    return _origin(text, "Home Assistant's address", HOME_URL, {"http": 80, "https": 443})


def _origin(text, what, example, ports):
    """An address that is only a site, normalised. ValueError says what is wrong with it without repeating it: a pasted link
    can hold a token."""
    text = str(text or "").strip()
    if not text:
        return ""
    try:
        url = urlsplit(text)
        host, port = url.hostname or "", url.port
    except ValueError:
        raise ValueError(f"{what} isn't a web address (it should be like {example})") from None
    if url.scheme not in ports:
        raise ValueError(f"{what} has to start with {' or '.join(f'{p}://' for p in ports)} (like {example})")
    if "@" in url.netloc:
        raise ValueError(f"{what} can't have a user name or password in it")
    if url.path not in ("", "/") or "?" in text or "#" in text:
        raise ValueError(f"{what} is only the site (like {example}), with nothing after it")
    if not HOST.fullmatch(host) or port == 0 or re.search(r"\s", text):
        raise ValueError(f"{what} isn't a web address (it should be like {example})")
    return f"{url.scheme}://{host}" + (f":{port}" if port not in (None, ports[url.scheme]) else "")


def clean_folder(text):
    """The notes folder as typed, or "" for the default. ValueError when there is no such folder."""
    text = str(text or "").strip()
    if text and not os.path.isdir(_in_home(text)):
        raise ValueError(f"there is no folder {text}: create it first")
    return text


def site(settings=None):
    """The address in settings (the whole config; None reads the file), "" when it isn't set. ValueError when it is set to
    something that can't be used (an edit by hand)."""
    return clean_site(_group("notes", settings).get("site"))


def home_url(settings=None):
    """Home Assistant's address: DISPATCH_HOME_URL, else the setting, else HOME_URL. ValueError as for site."""
    return own_home_url(settings) or HOME_URL


def own_home_url(settings=None):
    """Home Assistant's address when the user has given one, else ""."""
    return clean_home(os.environ.get("DISPATCH_HOME_URL") or _group("home", settings).get("url"))


def folder(settings=None):
    """The notes folder's full path: NOTES_VIEWER_ROOT, else the setting, else ~/notes. ~ and a relative path are the home
    folder's, as in a wake phrase."""
    path = os.environ.get("NOTES_VIEWER_ROOT") or _group("notes", settings).get("folder")
    return _in_home(path.strip() if isinstance(path, str) and path.strip() else config.NOTES_FOLDER)


def _in_home(path):
    return os.path.join(os.path.expanduser("~"), os.path.expanduser(path))


def checkout():
    """The folder the repo is in. The code in Dispatch.app is a copy: app/build.sh writes where it came from beside it."""
    try:
        return Path((CODE / "checkout.txt").read_text(encoding="utf-8").rstrip("\n"))
    except OSError:
        return CODE


def token_file(settings=None):
    """The token's file: NOTES_VIEWER_TOKEN_FILE, else the token_file setting, else notes-viewer.token in the checkout. ~ is
    the home folder, and a relative path starts at the checkout, whichever process asks."""
    path = os.environ.get("NOTES_VIEWER_TOKEN_FILE") or _group("notes", settings).get("token_file")
    path = path.strip() if isinstance(path, str) else ""
    return checkout() / os.path.expanduser(path or "notes-viewer.token")


def _group(name, settings=None):
    """The settings called name (a dict) in settings, the whole config; None reads the file."""
    if settings is None:
        try:
            with open(config.PATH, encoding="utf-8") as f:
                settings = json.load(f)
        except (OSError, ValueError):
            settings = {}
    group = settings.get(name) if isinstance(settings, dict) else None
    return group if isinstance(group, dict) else {}


if __name__ == "__main__":
    print(token_file())
