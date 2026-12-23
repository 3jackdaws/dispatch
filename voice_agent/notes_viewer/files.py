"""Read-only access to the notes folder: path confinement, listings and file kinds.

Every path from a request goes through `resolve()`. It must stay inside NOTES_ROOT after symlinks are followed,
and no component may start with a dot (that hides .claude, .git and the like).
"""
import mimetypes
import os
from pathlib import Path

NOTES_ROOT = Path(os.environ.get("NOTES_VIEWER_ROOT", "/Users/ian/notes")).resolve()

# text files larger than this are offered as a download instead of being rendered
TEXT_VIEW_LIMIT = 2_000_000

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


def list_dir(rel: str) -> dict:
    """Entries of one folder, newest first, hidden and unreadable entries left out."""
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
            entries.append({
                "name": entry.name,
                "path": child_rel,
                "type": "dir" if is_dir else "file",
                "kind": "folder" if is_dir else kind_of(real),
                "size": None if is_dir else st.st_size,
                "mtime": st.st_mtime,
            })
    entries.sort(key=lambda e: e["mtime"], reverse=True)
    parent = None if current_rel == "" else rel_of(target.parent)
    return {"path": current_rel, "parent": parent, "entries": entries}
