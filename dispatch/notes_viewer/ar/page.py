"""The camera page and its files (static/ar/), for both sites. The guest's has nothing of the owner's in it: owner.js and what it loads
aren't on the guest site at all."""
import html
import json
import re
from pathlib import Path

from ... import places

STATIC = Path(__file__).resolve().parents[1] / "static"
GUEST_FILES = {f"ar/{n}": t for n, t in {
    "ar.css": "text/css; charset=utf-8", "ar.js": "text/javascript; charset=utf-8", "scan.js": "text/javascript; charset=utf-8",
    "vendor/zxing_reader.js": "text/javascript; charset=utf-8", "vendor/zxing_reader.wasm": "application/wasm",
}.items()} | {"icons/icon-192.png": "image/png"}
# wasm-unsafe-eval: the code reader is WebAssembly. Nothing from another site, and the camera's picture can go nowhere but to this one
CSP = ("default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _stamped(text):
    def stamp(m):
        f = STATIC / m[2]
        return f'{m[1]}/static/{m[2]}?v={int(f.stat().st_mtime)}"' if f.is_file() else m[0]
    return re.sub(r'((?:src|href|data-[a-z]+)=")/static/([^"?]+)"', stamp, text)


def _site():
    try:
        return places.site()
    except ValueError:
        return ""


def camera(role, bases, tag=""):
    """The page. tag: the id in the address, whose panel shows at once (shaped like one: the caller has checked)."""
    text = (STATIC / "ar/ar.html").read_text(encoding="utf-8")
    owner = ""
    if role == "owner":
        owner = ('<link rel="stylesheet" href="/static/ar/owner.css">\n<script defer src="/static/vendor/marked.min.js"></script>\n'
                 '<script defer src="/static/vendor/purify.min.js"></script>\n<script defer src="/static/vendor/qrcode.js"></script>\n'
                 '<script defer src="/static/ar/owner.js"></script>')
    said = {"role": role, "bases": bases, "tag": tag, "site": _site(), "api": "/api/ar" if role == "owner" else "/api"}
    return _stamped(text.replace("<!--owner-->", owner).replace("{{said}}", html.escape(json.dumps(said), quote=True))).encode()


def sheet():
    return _stamped((STATIC / "ar/sheet.html").read_text(encoding="utf-8")).encode()
