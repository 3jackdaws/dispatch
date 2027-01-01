"""Read-only access to the notes folder: path confinement, listings, file kinds and markdown notes' titles.

Every path from a request goes through `resolve()`. It must stay inside NOTES_ROOT after symlinks are followed,
and no component may start with a dot (that hides .claude, .git and the like).
"""
import mimetypes
import os
import re
import struct
import threading
from pathlib import Path
from urllib.parse import unquote

from .. import places

NOTES_ROOT = Path(places.folder()).resolve()

MISSING = f"There is no notes folder at {NOTES_ROOT}. Create it, or set another one on the Mac, in Settings, Companion and phone."
MARKDOWN_EXT = {".md", ".markdown", ".mdx"}
HTML_EXT = {".html", ".htm"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".heic", ".avif", ".bmp"}
PDF_EXT = {".pdf"}
MODEL_EXT = {".stl"}  # drawn by the page (static/model.js)
AUDIO_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav", ".flac": "audio/flac",
               ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".aif": "audio/aiff", ".aiff": "audio/aiff",
               ".caf": "audio/x-caf"}
MEDIA = ("image", "audio", "pdf", "model")  # the kinds that are shown as they are, not read as text
TEXT_EXT = {
    ".txt", ".log", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".py", ".sh", ".zsh", ".bash", ".js", ".ts", ".jsx", ".tsx", ".css", ".xml", ".sql", ".rb", ".go", ".rs",
    ".swift", ".c", ".h", ".cpp", ".java", ".kt", ".plist", ".gitignore", ".diff", ".patch",
}


class Forbidden(Exception):
    pass


class NotFound(Exception):
    pass


def resolve(rel: str, root: Path = None) -> Path:
    """Map a request path (relative to the notes folder) to a real path inside it, or raise."""
    root = root or NOTES_ROOT
    if "\0" in rel or "\\" in rel:
        raise Forbidden("bad character in path")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise Forbidden("parent references are not allowed")
    if any(p.startswith(".") for p in parts):
        raise Forbidden("hidden files are not served")
    target = root.joinpath(*parts).resolve()  # follows symlinks: a link out of the folder is refused below
    if target != root and root not in target.parents:
        raise Forbidden("outside the notes folder")
    if any(p.startswith(".") for p in target.relative_to(root).parts):
        raise Forbidden("hidden files are not served")
    return target


def rel_of(path: Path, root: Path = None) -> str:
    root = root or NOTES_ROOT
    return "" if path == root else path.relative_to(root).as_posix()


def kind_of(path: Path) -> str:
    """markdown, html, image, audio, pdf, model, text or binary. Unknown extensions are text when they decode as UTF-8."""
    return kind_by_name(path) or ("text" if looks_like_text(path) else "binary")


def kind_by_name(path: Path):
    """kind_of by the name alone, or None when only the file can tell."""
    ext = path.suffix.lower()
    if ext in MARKDOWN_EXT:
        return "markdown"
    if ext in HTML_EXT:
        return "html"
    if ext in IMAGE_EXT:
        return "image"
    if ext in PDF_EXT:
        return "pdf"
    if ext in AUDIO_TYPES:
        return "audio"
    if ext in MODEL_EXT:
        return "model"
    if ext in TEXT_EXT or path.name in ("Makefile", "Dockerfile", "LICENSE", "README"):
        return "text"
    return None


def looks_like_text(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            chunk = f.read(4096)
        if b"\0" in chunk:
            return False
        chunk.decode("utf-8")
        return True
    except (OSError, UnicodeDecodeError):
        return False


def content_type(path: Path, kind: str) -> str:
    if kind in ("markdown", "text"):
        return "text/plain; charset=utf-8"
    if kind == "html":
        return "text/html; charset=utf-8"
    if kind == "audio":
        return AUDIO_TYPES[path.suffix.lower()]
    if kind == "model":
        return "model/stl"
    guessed = mimetypes.guess_type(path.name)[0]
    return guessed or "application/octet-stream"


TITLE_READ = 64 * 1024  # a title is looked for in the start of a note only
_HEADING = re.compile(r"^#[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_FRONT_TITLE = re.compile(r"""^title:[ \t]*(?:"(.*)"|'(.*)'|(.*?))[ \t]*$""")
_titles = {}  # path -> ((mtime_ns, size), title)
_titles_lock = threading.Lock()


def title_from(text: str):
    """A markdown note's title: front matter's title: if it has one, else its first # heading (outside code blocks),
    else None."""
    lines = text.lstrip("\ufeff").splitlines()
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() in ("---", "..."):
                lines = lines[i + 1:]
                break
            m = _FRONT_TITLE.match(line)
            if m:
                title = next((g for g in m.groups() if g is not None), "").strip()
                if title:
                    return title
    fence = None
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            mark = stripped[:3]
            fence = None if fence == mark else fence or mark
            continue
        if fence:
            continue
        m = _HEADING.match(line)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def note_title(path: Path, st=None):
    """The title of the markdown note at path (title_from), cached by its mtime and size; None when it has none."""
    st = st or path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    with _titles_lock:
        hit = _titles.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            title = title_from(f.read(TITLE_READ))
    except OSError:
        return None
    with _titles_lock:
        _titles[str(path)] = (sig, title)
    return title


_sizes = {}  # path -> ((mtime_ns, size), (width, height) or None)


def picture_size(path: Path, st):
    """(width, height) of a PNG, GIF, WebP or JPEG as it is shown, from its first bytes; None for another kind or one that
    can't be read. The page leaves the picture's room with it before it has loaded. Cached by its mtime and size."""
    sig = (st.st_mtime_ns, st.st_size)
    hit = _sizes.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    try:
        with open(path, "rb") as f:
            size = _picture_size(f.read(256 * 1024))
    except (OSError, struct.error, IndexError):
        size = None
    size = size if size and all(0 < n < 100_000 for n in size) else None
    _sizes[str(path)] = (sig, size)
    return size


def _picture_size(b: bytes):
    if b.startswith(b"\x89PNG\r\n\x1a\n") and b[12:16] == b"IHDR":
        return struct.unpack(">II", b[16:24])
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", b[6:10])
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        if b[12:16] == b"VP8X":
            return int.from_bytes(b[24:27], "little") + 1, int.from_bytes(b[27:30], "little") + 1
        if b[12:16] == b"VP8L":
            n = int.from_bytes(b[21:25], "little")
            return (n & 0x3FFF) + 1, (n >> 14 & 0x3FFF) + 1
        if b[12:16] == b"VP8 ":
            w, h = struct.unpack("<HH", b[26:30])
            return w & 0x3FFF, h & 0x3FFF
    if b[:2] == b"\xff\xd8":
        at, turned = 2, False
        while b[at] == 0xFF:
            kind, length = b[at + 1], struct.unpack(">H", b[at + 2:at + 4])[0]
            part = b[at + 4:at + 2 + length]
            if kind == 0xE1 and part.startswith(b"Exif\0\0"):
                turned = _exif_orientation(part[6:]) >= 5
            elif 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", part[1:5])
                return (h, w) if turned else (w, h)
            at += 2 + length
    return None


def _exif_orientation(tiff: bytes) -> int:
    """1 to 8, as the camera was held (5 and over: on its side, so width and height change places); 1 when it isn't said."""
    try:
        end = "<" if tiff[:2] == b"II" else ">"
        at = struct.unpack(end + "I", tiff[4:8])[0]
        for i in range(struct.unpack(end + "H", tiff[at:at + 2])[0]):
            tag, _, _, value = struct.unpack(end + "HHIH", tiff[at + 2 + 12 * i:at + 12 + 12 * i])
            if tag == 0x0112:
                return value
    except struct.error:
        pass
    return 1


def list_dir(rel: str) -> dict:
    """Entries of one folder, newest first, hidden and unreadable entries left out. A markdown note has its title, a
    picture its width and height (picture_size)."""
    target = resolve(rel)
    if not target.is_dir():
        raise NotFound(MISSING if target == NOTES_ROOT else "not found")
    current_rel = rel_of(target)
    entries = []
    with os.scandir(target) as it:
        for entry in it:
            if entry.name.startswith("."):
                continue
            try:
                real = Path(entry.path).resolve()
                st = real.stat()
            except OSError:
                continue
            if real != NOTES_ROOT and NOTES_ROOT not in real.parents:
                continue  # symlink pointing outside the folder
            if any(p.startswith(".") for p in real.relative_to(NOTES_ROOT).parts):
                continue  # symlink pointing at a hidden entry such as .claude
            is_dir = real.is_dir()
            child_rel = "/".join(p for p in (current_rel, entry.name) if p)
            kind = "folder" if is_dir else kind_of(real)
            entries.append({
                "name": entry.name,
                "path": child_rel,
                "title": note_title(real, st) if kind == "markdown" else None,
                "type": "dir" if is_dir else "file",
                "kind": kind,
                "size": None if is_dir else st.st_size,
                "mtime": st.st_mtime,
            })
            size = picture_size(real, st) if kind == "image" else None
            if size:
                entries[-1].update(width=size[0], height=size[1])
    entries.sort(key=lambda e: e["mtime"], reverse=True)
    parent = None if current_rel == "" else rel_of(target.parent)
    return {"path": current_rel, "parent": parent, "entries": entries}


# ---- the whole folder at once, for the page to keep in memory (/api/tree) -------------------------------------------

TREE_FILE = 128 * 1024  # bytes: a larger note is left out, and loads when it is opened
TREE_TOTAL = 2 * 1024 * 1024  # bytes of notes in one answer, the newest first
TREE_FOLDERS = 500
SCAN_LIMIT = 5000  # files looked at in one scan, so a huge folder can't hold a request for long


def tree() -> dict:
    """{"folders": {path: its list_dir}, "complete"}: the listing of every folder, by the same rules as one listing. A
    folder is there once, under its real path, so a symlink to one above it can't go round. complete is False when a limit
    cut it short."""
    folders, queue, seen, complete = {}, [""], 0, True
    while queue:
        if len(folders) >= TREE_FOLDERS or seen >= SCAN_LIMIT:
            complete = False
            break
        rel = queue.pop(0)
        try:
            if rel_of(resolve(rel)) in folders:
                continue
            listing = list_dir(rel)
        except (Forbidden, NotFound, OSError):  # gone meanwhile, or not readable
            continue
        folders[listing["path"]] = listing
        seen += len(listing["entries"])
        queue += [e["path"] for e in listing["entries"] if e["type"] == "dir"]
    return {"folders": folders, "complete": complete}


def tree_texts(folders: dict) -> dict:
    """{path: text} of the markdown and text files in those listings, newest first within TREE_FILE and TREE_TOTAL. HTML
    notes, images and PDFs are never in it."""
    notes = [e for listing in folders.values() for e in listing["entries"] if e["kind"] in ("markdown", "text")]
    texts, total = {}, 0
    for e in sorted(notes, key=lambda e: e["mtime"], reverse=True):
        if e["size"] > TREE_FILE or total + e["size"] > TREE_TOTAL:
            continue
        try:
            with open(resolve(e["path"]), "rb") as f:
                raw = f.read(TREE_FILE + 1)
        except (Forbidden, OSError):
            continue
        if len(raw) > TREE_FILE or total + len(raw) > TREE_TOTAL:  # it grew since it was listed
            continue
        total += len(raw)
        texts[e["path"]] = raw.decode("utf-8", "replace").removeprefix("\ufeff")  # as a browser decodes /api/raw
    return texts


# ---- across the folder: search, and the notes that link to one ----------------------------------------------------

SCAN_READ = 512 * 1024  # a note's content is searched, and its links read, in its start only
_MD_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*)?\)")  # [text](target "title")
_WIKI_LINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")  # [[name#heading|text]]
_notes = {}  # path -> ((mtime_ns, size), text)
_notes_lock = threading.Lock()


def walk(root: Path = None):
    """(rel path, real path, stat) of every file in the folder, hidden ones left out, at most SCAN_LIMIT of them."""
    root = root or NOTES_ROOT
    seen = 0
    for top, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if name.startswith("."):
                continue
            path = Path(top, name)
            try:
                real = path.resolve()
                st = real.stat()
            except OSError:
                continue
            if root not in real.parents or any(p.startswith(".") for p in real.relative_to(root).parts):
                continue  # a symlink out of the folder, or to a hidden file in it
            seen += 1
            if seen > SCAN_LIMIT:
                return
            yield path.relative_to(root).as_posix(), real, st


def _note_text(real: Path, st) -> str:
    """The start of a markdown note, cached by its mtime and size."""
    sig = (st.st_mtime_ns, st.st_size)
    with _notes_lock:
        hit = _notes.get(str(real))
    if hit and hit[0] == sig:
        return hit[1]
    try:
        with open(real, encoding="utf-8", errors="replace") as f:
            text = f.read(SCAN_READ)
    except OSError:
        return ""
    with _notes_lock:
        _notes[str(real)] = (sig, text)
    return text


def _entry(rel: str, real: Path, st, kind: str) -> dict:
    return {"name": rel.rsplit("/", 1)[-1], "path": rel,
            "title": note_title(real, st) if kind == "markdown" else None, "type": "file", "kind": kind,
            "size": st.st_size, "mtime": st.st_mtime}


def _snippet(text: str, at: int, width: int = 120) -> str:
    """The line of text that position at is on, cut to about width characters around it."""
    start = text.rfind("\n", 0, at) + 1
    end = text.find("\n", at)
    line = text[start:end if end >= 0 else len(text)]
    if len(line.strip()) <= width:
        return line.strip()
    i = max(0, at - start - width // 3)
    return ("…" if i else "") + line[i:i + width].strip() + ("…" if i + width < len(line) else "")


def search(q: str, limit: int = 40) -> dict:
    """Files whose name or title has every word of q, then markdown and text notes whose content has them, newest
    first within each; a content match carries the line it was found on."""
    words = [w for w in q.lower().split() if w][:8]
    if not words:
        return {"q": q, "results": []}
    named, inside = [], []
    for rel, real, st in walk():
        kind = kind_of(real)
        entry = _entry(rel, real, st, kind)
        label = f"{rel} {entry['title'] or ''}".lower()
        if all(w in label for w in words):
            named.append(entry)
            continue
        if kind not in ("markdown", "text") or st.st_size > 4 * SCAN_READ:
            continue
        text = _note_text(real, st)
        low = text.lower()
        if all(w in low for w in words):
            entry["match"] = _snippet(text, low.find(words[0]))
            inside.append(entry)
    for group in (named, inside):
        group.sort(key=lambda e: e["mtime"], reverse=True)
    return {"q": q, "results": (named + inside)[:limit]}


def _targets(text: str, rel: str):
    """The notes folder paths a note at rel links to: its Markdown links (relative to it, or to the folder when they
    start with /) and its [[wiki links]] (by file name, with or without .md)."""
    here = rel.rsplit("/", 1)[0] if "/" in rel else ""
    for m in _MD_LINK.finditer(text):
        target = m.group(1).split("#", 1)[0].split("?", 1)[0]
        if not target or "://" in target or target.startswith("mailto:"):
            continue
        target = unquote(target)
        parts = [] if target.startswith("/") else [p for p in here.split("/") if p]
        for p in target.split("/"):
            if p in ("", "."):
                continue
            if p == "..":
                if parts:
                    parts.pop()
            else:
                parts.append(p)
        yield "/".join(parts)
    for m in _WIKI_LINK.finditer(text):
        yield "[[" + m.group(1).strip().lower()


def backlinks(rel: str) -> dict:
    """The markdown notes that link to the file at rel, newest first, each with the line its link is on."""
    target = resolve(rel)
    if not target.is_file():
        raise NotFound("not a file")
    rel = rel_of(target)
    stem = target.stem.lower()
    wiki = {"[[" + target.name.lower(), "[[" + stem}
    found = []
    for other, real, st in walk():
        if other == rel or kind_of(real) != "markdown":
            continue
        text = _note_text(real, st)
        if target.name not in text and stem not in text.lower():
            continue  # cheap: no link to it can be in this note
        if any(t == rel or t in wiki for t in _targets(text, other)):
            entry = _entry(other, real, st, "markdown")
            at = text.find(target.name)
            entry["match"] = _snippet(text, at if at >= 0 else text.lower().find(stem))
            found.append(entry)
    found.sort(key=lambda e: e["mtime"], reverse=True)
    return {"path": rel, "notes": found}
