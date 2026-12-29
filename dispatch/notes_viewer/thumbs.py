"""An HTML file as a thumbnail: a small, still picture of its page in a reply (agent-files.js draws it as a scaled-down frame).

It loads by itself, when nobody chose to open the file, so it may do less than the opened page: no script runs, and nothing is
asked of any other site. The CSP says so (`csp`). What a CSP doesn't cover is taken out of the bytes (`still`): a <link> can
open a connection to a site before anything is loaded from it, and http-equiv can send the page elsewhere.

`facts` says what the card needs to know beforehand: the page's title, and whether there is anything to see without scripts.
"""
import codecs
import html
import os
import re
import threading

MAX = 4 * 1024 * 1024  # bytes of a file that gets a thumbnail: a phone loads the whole of it
READ = 256 * 1024  # of its start, looked at for the title and for what there is to see
TITLE_MAX = 120

# no allow-scripts and no allow-same-origin
_CSP = ("sandbox; default-src 'none'; style-src {own}'unsafe-inline'; img-src {own}data:; font-src {own}data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
# own: a note's pictures and styles from its folder, which its pass covers (server.py). A file from outside the notes has none
HEADERS = {own: {"Content-Security-Policy": _CSP.format(own="'self' " if own else ""), "X-DNS-Prefetch-Control": "off"} for own in (True, False)}

_LINK = re.compile(rb"<link(?:(?=[\s/])([^<>]{1,1000})>)?", re.I)
_ATTR = re.compile(rb"""(?<![\w-])(rel|href|media)\s*=\s*(?:"([^"]*)"|'([^'"]*)'|([^\s"'=`]+))""", re.I)


def _text(data: bytes) -> str:
    """As the browser reads it: UTF-8 (the header says so), unless it starts with UTF-16's mark, which goes over the header."""
    for mark, name in ((codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")):
        if data.startswith(mark):
            return data[2:].decode(name, "replace")
    return data.decode("utf-8", "replace")


def still(data: bytes, own=False) -> bytes:
    """data without what a thumbnail must not do and a CSP doesn't stop. A tag's and an attribute's name can't be written another
    way in HTML, so plain replacing finds them all, wherever they are; own keeps links to style sheets, written anew."""
    if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        data = _text(data).encode("utf-8")

    def link(m):
        a = {}
        for k, *v in _ATTR.findall(m.group(1) or b""):
            a.setdefault(k.lower(), b"".join(v))
        if own and a.get(b"rel", b"").strip().lower() == b"stylesheet" and a.get(b"href"):
            media = b' media="' + a[b"media"] + b'"' if a.get(b"media") else b""
            return b'<link rel="stylesheet" href="' + a[b"href"] + b'"' + media + b">"
        return b"<x-link" + (m.group(1) + b">" if m.group(1) else b"")

    data = _LINK.sub(link, data)
    data = re.sub(rb"http-equiv", b"x-equiv", data, flags=re.I)
    return re.sub(rb"<noscript(?=[\s/>])", b"<noscript hidden", data, flags=re.I)  # "please turn on JavaScript"


# what of a page's start doesn't show, or only by a script
OUT = {"script", "style", "template", "noscript", "title", "textarea", "select", "iframe", "object", "audio", "video", "canvas"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SEEN = {"img", "image", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "use", "button", "input"}
_TAG = re.compile(r"(/?)([a-z][a-z0-9-]{0,40})([^<>]{0,2000})", re.I)  # at a "<"
_UNSEEN = re.compile(r"(?<![\w-])hidden(?![\w-])|display\s{0,9}:\s{0,9}none", re.I)


def _look(text):
    """(the title, how many letters show without scripts, whether there is a picture of some kind, whether there are scripts). By hand,
    in one pass: the library's parser takes minutes over a hostile page."""
    title, letters, picture, scripts, svg = None, 0, False, False, 0
    out, depth = None, 0  # the tag that isn't shown, and how many of the same name are open in it
    text = "<>" + text
    at, gt = 0, -1  # gt: the next ">"
    while 0 <= at < len(text):  # each round is a "<" and what is up to the next one
        if text.startswith("<!--", at):
            end = text.find("-->", at + 4)
            if end < 0:
                break
            tag, close, rest, start = "", "", "", end + 3
        else:
            m = _TAG.match(text, at + 1)
            close, tag, rest = (m.group(1), m.group(2).lower(), m.group(3)) if m else ("", "", "")
            if gt < at:
                gt = text.find(">", at)
                gt = len(text) if gt < 0 else gt
            start = gt + 1
        if tag and close:
            svg -= tag == "svg" and svg > 0
            if tag == out:
                depth -= 1
                out = out if depth else None
        elif tag:
            scripts = scripts or tag == "script"
            svg += tag == "svg"
            if out:
                depth += tag == out and out not in ("script", "style", "title", "textarea")  # in these, a tag is only text
            elif tag not in VOID and not rest.endswith("/") and (tag in OUT or _UNSEEN.search(rest)):
                out, depth = tag, 1
            elif tag in SEEN and not (tag == "input" and _UNSEEN.search(rest)):
                picture = True
            if out == tag == "title" and title is None and not svg:
                title = text[start:start + 1000].split("<", 1)[0]
        at = text.find("<", start)
        if not out:
            letters += len("".join(text[start:at if at >= 0 else len(text)].split()))
    return title, letters, picture, scripts


def facts(data: bytes, whole=True) -> dict:
    """{title: the page's or None, thumb: whether there is something to see in it with no script run}. whole: data is all of it.
    What a style hides, or a script would have shown, isn't known here."""
    title, letters, picture, scripts = _look(_text(data[:READ]))
    title = " ".join(html.unescape(title or "").split())
    enough = 40 if scripts else 1  # "Loading…" alone is a page that its script would have made
    return {"title": title[:TITLE_MAX].strip() or None, "thumb": whole and (picture or letters >= enough or len(data) > READ)}


_known = {}  # path -> (its stat's mark, its facts)
_lock = threading.Lock()


def of(path: str, read) -> dict:
    """The facts of the file at path, kept while it is the same. read(): its bytes, with the checks for opening it."""
    st = os.stat(path)
    mark = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _lock:
        hit = _known.get(path)
    if hit and hit[0] == mark:
        return hit[1]
    data = read()
    found = facts(data, len(data) <= MAX)
    with _lock:
        if len(_known) > 1000:
            _known.clear()
        _known[path] = (mark, found)
    return found
