"""Read-only access to the notes folder: path confinement, listings, file kinds and markdown notes' titles.

Every path from a request goes through `resolve()`. It must stay inside NOTES_ROOT after symlinks are followed,
and no component may start with a dot (that hides .claude, .git and the like).
"""
import mimetypes
import os
import re
import threading
from pathlib import Path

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
