"""Passes for HTML notes: a signed path under /n/ that stands in for the cookie.

An HTML note is shown in a sandboxed frame (opaque origin), which sends no cookie. Its relative links (images, CSS,
fonts, other notes in the same folder) are therefore requested as /n/<pass>/<path from the notes folder>. The pass
names one directory, and the server serves only files inside it (server.py, _pass_file).

A pass is `<b64url(payload)>.<b64url(mac)>`, where payload is `<expiry unix time>:<directory relative to the notes
folder>` and mac is HMAC-SHA256 under a key derived from the token, so a pass is only made by a server with the token.
"""
import base64
import hashlib
import hmac
import time

LIFETIME_S = 12 * 3600  # a phone tab left open for a day has to reload the note; the viewer renews it before this runs out


class Invalid(Exception):
    pass


class Expired(Exception):
    pass


def _now() -> float:
    return time.time()


def _key(token: str) -> bytes:
    return hmac.new(token.encode("utf-8"), b"notes-viewer html pass v1", hashlib.sha256).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        raise Invalid("malformed")


def make(token: str, dir_rel: str, lifetime: int = LIFETIME_S) -> tuple:
    """A pass for one directory (relative to the notes folder, "" for the folder itself): (segment, expiry)."""
    expires = int(_now()) + lifetime
    payload = f"{expires}:{dir_rel}".encode("utf-8")
    mac = hmac.new(_key(token), payload, hashlib.sha256).digest()
    return f"{_b64(payload)}.{_b64(mac)}", expires


def check(segment: str, token: str) -> str:
    """The directory a pass covers. Raises Invalid for a bad or altered pass, and Expired once its time is up."""
    head, dot, tag = segment.partition(".")
    if not dot or not head or not tag:
        raise Invalid("malformed")
    payload = _unb64(head)
    want = hmac.new(_key(token), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(_unb64(tag), want):
        raise Invalid("bad signature")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise Invalid("malformed")
    expires_text, colon, dir_rel = text.partition(":")
    if not colon or not expires_text.isdigit():
        raise Invalid("malformed")
    if _now() >= int(expires_text):
        raise Expired("expired")
    return dir_rel
