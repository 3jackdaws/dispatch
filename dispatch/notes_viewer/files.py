"""Read-only access to the notes folder: path confinement, listings, file kinds and markdown notes' titles.

Every path from a request goes through `resolve()`. It must stay inside NOTES_ROOT after symlinks are followed,
and no component may start with a dot (that hides .claude, .git and the like).
"""
import mimetypes
import os
import re
import threading
from pathlib import Path
from urllib.parse import unquote

NOTES_ROOT = Path(os.environ.get("NOTES_VIEWER_ROOT", "/Users/ian/notes")).resolve()

MARKDOWN_EXT = {".md", ".markdown", ".mdx"}
HTML_EXT = {".html", ".htm"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".heic", ".avif", ".bmp"}
PDF_EXT = {".pdf"}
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
    """markdown, html, image, pdf, text or binary. Unknown extensions are text when they decode as UTF-8."""
    ext = path.suffix.lower()
    if ext in MARKDOWN_EXT:
        return "markdown"
    if ext in HTML_EXT:
        return "html"
    if ext in IMAGE_EXT:
        return "image"
    if ext in PDF_EXT:
        return "pdf"
    if ext in TEXT_EXT or path.name in ("Makefile", "Dockerfile", "LICENSE", "README"):
        return "text"
    return "text" if looks_like_text(path) else "binary"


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


def list_dir(rel: str) -> dict:
    """Entries of one folder, newest first, hidden and unreadable entries left out. A markdown note has its title."""
    target = resolve(rel)
    if not target.is_dir():
        raise NotFound("not a folder")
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
    entries.sort(key=lambda e: e["mtime"], reverse=True)
    parent = None if current_rel == "" else rel_of(target.parent)
    return {"path": current_rel, "parent": parent, "entries": entries}


# ---- across the folder: search, and the notes that link to one ----------------------------------------------------

SCAN_LIMIT = 5000  # files looked at in one scan, so a huge folder can't hold a request for long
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
