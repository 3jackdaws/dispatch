"""The files the agents work on, outside the notes folder too: which there are ("From agents" on the Artifacts tab, and the links
in a conversation), and the one way they are served.

How a file gets on the list, worked out from the session transcripts on this Mac (no model, nothing is written):
- the agent or a worker reporting to it (or a sub-agent of theirs) created or edited it with Claude Code's own tools, and the
  call succeeded, or
- the agent or the worker named it in a reply, outside a quoted block, and it is an ordinary file.
A path in a prompt, a page, a tool's output or a shell command counts for nothing. The sessions of the last DAYS days count.

Then it must pass `refused`, `check` and `scan`, and it must again each time it is served: a file under the home folder that isn't
hidden, private, a secret, Dispatch's own or a dependency, of a kind the page can show. The list is the only way in: a request
names a file by its path from the home folder, and one that isn't a key of the list is refused before the disk is touched. A file
in the notes folder is on the list as a note (`note`), and opens and is served as any note (files.py).

The Artifacts tab shows less than the list: of the files outside the notes folder only what was made for the user to look at
(for_viewing.py). That is for showing alone: a path in a conversation, an old link and the checks go by the whole list.
"""
import fcntl
import glob
import json
import os
import re
import stat
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .. import claude_options, config, places
from ..voice import agent as sessions
from . import agent_view, files, for_viewing, thumbs

DAYS = 30  # a session last written before this isn't read
LIST_MAX = 500  # files on the list, newest first
FRESH_S = 2.0  # the transcripts, and what became of a file, are looked at again after this long
TEXT_MAX = 20 * 1024 * 1024  # bytes of a file whose text is read for secrets before it is served
MEDIA_MAX = 300 * 1024 * 1024  # of a picture, a PDF or audio
NAMES_MAX = 400  # paths looked for in one reply

GONE = "That file has been moved or deleted."
UNLISTED = "That file isn't one your agents have worked on, so it can't be opened here."
MAC_ONLY = "Files from outside the notes folder open only on the Mac itself. That can be changed there, in Settings, Companion and phone."
WHY = {
    "outside": "That file is outside the home folder, so it can't be opened here.",
    "hidden": "That file is hidden, or in a hidden folder, so it can't be opened here.",
    "private": "That file may hold something private, so it can't be opened here.",
    "noise": "That file is a temporary file or a dependency, so it can't be opened here.",
    "special": "That isn't an ordinary file, so it can't be opened here.",
    "kind": "This kind of file can't be shown here.",
    "large": "That file is too large to open here.",
}


class Refused(files.Forbidden):
    """why: a key of WHY."""

    def __init__(self, why):
        super().__init__(WHY[why])
        self.why = why


# ---- what is never served, by its path -----------------------------------------------------------------------------------

# folders with what others made, or what is thrown away
NOISE_DIRS = {"node_modules", "bower_components", "__pycache__", "venv", "site-packages", "vendor", "pods", "deriveddata",
              "cache", "caches", "tmp", "temp", "trash"}
NOISE_NAMES = re.compile(r"~$|^~\$|\.(tmp|temp|swp|swo|pyc|pyo|part|crdownload|lock)$|^package-lock\.json$", re.I)
SECRET_EXT = {".pem", ".key", ".p8", ".p12", ".pfx", ".jks", ".keystore", ".ppk", ".gpg", ".asc", ".kdbx", ".kdb", ".token", ".secret",
              ".env", ".ovpn", ".tfstate", ".tfvars", ".keychain", ".keychain-db", ".mobileprovision", ".agilekeychain", ".opvault",
              ".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm", ".db", ".db-wal", ".db-shm", ".mbox", ".eml", ".emlx"}
# a whole word of a file's or a folder's name ("api-token.txt", "clientSecret.json", not "tokenizer.py")
SECRET_WORDS = {"secret", "secrets", "credential", "credentials", "cred", "creds", "token", "tokens", "password", "passwords", "passwd",
                "passphrase", "passphrases", "passcode", "apikey", "apikeys", "keychain", "keychains", "cookies", "netrc", "pgpass",
                "htpasswd", "kubeconfig", "env", "ssh", "gnupg"}
SECRET_PAIRS = {("api", "key"), ("api", "keys"), ("private", "key"), ("private", "keys"), ("access", "key"), ("access", "keys"),
                ("service", "account"), ("recovery", "codes"), ("backup", "codes"), ("login", "data"), ("authorized", "keys"), ("known", "hosts")}
SECRET_NAMES = re.compile(r"^(id_(rsa|dsa|ecdsa|ed25519)\b.*|wg\d+\.conf|voices\.json.*|notes-viewer\.token.*)$", re.I)
WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
# a folder with one of these is a browser's profile, or a password store
PRIVATE_MARKS = ("Login Data", "Local State", "cookies.sqlite", "key4.db", ".gpg-id")
# macOS makes these private itself; any other folder with no access for others was made so on purpose
OPEN_DIRS = {"desktop", "documents", "downloads", "movies", "music", "pictures", "public"}
# macOS asks the user before an app reads in these, so nothing in them is read until the user opens the file
ASKS = {"desktop", "documents", "downloads"}


def home() -> str:
    return os.path.realpath(os.path.expanduser("~"))


def _own():
    """Where Dispatch keeps its own things, for the ones a setting or a variable has put in a folder that isn't hidden."""
    env = os.environ.get
    found = [config.PATH, places.token_file(), agent_view.PROJECTS_ROOT, sessions.WORKERS, env("NOTES_VIEWER_PROJECTS"),
             *(env(f"DISPATCH_{k}") for k in ("TRANSCRIPTS", "VOICES", "LOG", "UI_LOG", "WATCHDOG_LOG", "WATCHDOG_EVENTS",
                                              "WATCHDOG_STATE", "SCHEDULE", "PROMPT_META", "HOUSE_DIR", "QUICK_DIR", "INPUT_FILE")),
             *(env(f"NOTES_VIEWER_{k}") for k in ("PUSH", "SHORTCUT", "APK", "SCREEN_LOG"))]
    return [os.path.realpath(os.path.expanduser(str(p))).casefold() for p in found if p]


def _words(name):
    return [w.lower() for w in WORDS.findall(name)]


def _secret_name(name):
    words = _words(name)
    return bool(SECRET_NAMES.match(name) or SECRET_WORDS.intersection(words) or SECRET_PAIRS.intersection(zip(words, words[1:])))


def refused(path: str):
    """Why a file at path (absolute) is never served, by the path alone (a key of WHY), or None."""
    root = home()
    if "\0" in path or not path.startswith(root + os.sep):
        return "outside"
    parts = path[len(root) + 1:].split(os.sep)
    if any(p in ("", ".", "..") for p in parts):
        return "outside"
    if any(p.startswith(".") for p in parts):
        return "hidden"
    if parts[0].casefold() == "library":  # keychains, messages, mail, browsers, logs
        return "private"
    low = path.casefold()
    if any(low == own or low.startswith(own + os.sep) for own in _own()):
        return "private"
    if any(_secret_name(p) or os.path.splitext(p)[1].lower() in SECRET_EXT for p in parts):
        return "private"
    if any(p.casefold() in NOISE_DIRS for p in parts[:-1]) or NOISE_NAMES.search(parts[-1]):
        return "noise"
    return None


def _private_folder(path: str) -> bool:
    """Whether a folder from the home folder down to the file is hidden, shut to others, or a browser's or passwords'."""
    root, folder = home(), os.path.dirname(path)
    while len(folder) > len(root):
        st = os.lstat(folder)
        top = os.path.dirname(folder) == root and os.path.basename(folder).casefold() in OPEN_DIRS
        if getattr(st, "st_flags", 0) & stat.UF_HIDDEN or (not st.st_mode & 0o077 and not top):
            return True
        if any(os.path.lexists(os.path.join(folder, mark)) for mark in PRIVATE_MARKS):
            return True
        folder = os.path.dirname(folder)
    return False


def asks_first(path: str) -> bool:
    return path[len(home()) + 1:].split(os.sep)[0].casefold() in ASKS


def check(path: str, st) -> str:
    """The kind of the file at path (absolute, its real path) with stat st, or Refused."""
    why = refused(path)
    if why:
        raise Refused(why)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:  # a second name can be that of a hidden file
        raise Refused("special")
    if getattr(st, "st_flags", 0) & stat.UF_HIDDEN:
        raise Refused("hidden")
    if not st.st_mode & 0o077 or _private_folder(path):
        raise Refused("private")
    p = Path(path)
    kind = files.kind_by_name(p) or ("binary" if asks_first(path) else files.kind_of(p))
    if kind == "binary":
        raise Refused("kind")
    if st.st_size > (MEDIA_MAX if kind in files.MEDIA else TEXT_MAX):
        raise Refused("large")
    return kind


# ---- what is never served, by what it says -------------------------------------------------------------------------------

SECRET_TEXT = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----\s*(?:\\n|\\r)*\s*[A-Za-z0-9+/=:\- ,]{16}"
    rb"|\bsk-(?:ant|proj|svcacct)-[\w-]{24}"
    rb"|\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_\w{40}|glpat-[\w-]{20}|xox[abeprs]-[\w-]{20}|hf_[A-Za-z0-9]{30})"
    rb"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bAIza[\w-]{35}|\b[sr]k_live_[A-Za-z0-9]{20}"
    rb"|\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{20}")  # a JSON web token, such as Home Assistant's


def scan(data: bytes) -> bool:
    """Whether data has a private key or an access token in it, or this site's own token."""
    try:
        own = places.token_file().read_bytes().strip()
    except OSError:
        own = b""
    return bool(SECRET_TEXT.search(data) or (own and own in data))


# ---- opening one ---------------------------------------------------------------------------------------------------------

def _same(a, b):
    return unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b)


def true_path(fd: int, fallback: str) -> str:
    """The path of the open file, as the disk has it: no symlink in it, and its letters' case as they are."""
    if hasattr(fcntl, "F_GETPATH"):
        return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024).split(b"\0", 1)[0])
    return os.path.realpath(fallback)


def open_file(path: str):
    """(the open file, its stat, its kind, its bytes or None) of a path as `look` gave it. Everything is asked of the file that is
    open, so one put in its place meanwhile isn't served. The bytes: a text's, read for secrets. Refused, or NotFound."""
    why = refused(path)
    if why:
        raise Refused(why)
    try:
        if os.path.islink(path):
            raise Refused("special")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)  # nonblock: a pipe can't hold it up
    except OSError:
        raise files.NotFound(GONE)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refused("special")
    f = os.fdopen(fd, "rb")
    try:
        st = os.fstat(fd)
        real = true_path(fd, path)
        if not _same(real, path):  # a folder above it is a link now
            raise Refused(refused(real) or "special")
        kind = check(real, st)
        data = None
        if kind not in files.MEDIA:
            data = f.read(TEXT_MAX + 1)
            if len(data) > TEXT_MAX:
                raise Refused("large")
            if scan(data):
                raise Refused("private")
        return f, st, kind, data
    except BaseException as e:
        f.close()
        if isinstance(e, OSError):
            raise files.NotFound(GONE)
        raise


_looks = {}  # path as given -> (when, its entry or why not)
_scans = {}  # real path -> (its stat's mark, whether it holds a secret, its true path)
_looks_lock = threading.Lock()


def look(given: str, keep=None) -> dict:
    """What the list says of the file at given (absolute): {real, path or note, name, folder, kind, size, mtime, width?, height?}.
    Refused, or NotFound. keep: how old an answer (s) may be."""
    with _looks_lock:
        hit = _looks.get(given)
    if not hit or time.monotonic() - hit[0] > (FRESH_S if keep is None else keep):
        try:
            hit = (time.monotonic(), _look(given))
        except (files.Forbidden, files.NotFound) as e:
            hit = (time.monotonic(), e)
        except (OSError, ValueError):
            hit = (time.monotonic(), files.NotFound(GONE))
        with _looks_lock:
            if len(_looks) > 50_000:
                _looks.clear()
            _looks[given] = hit
    if isinstance(hit[1], Exception):
        raise hit[1].with_traceback(None)
    return hit[1]


def _look(given):
    real = os.path.realpath(given)
    notes = str(files.NOTES_ROOT)
    if real.startswith(notes + os.sep):
        target = files.resolve(os.path.relpath(real, notes))
        rel = files.rel_of(target)
        if any(p.casefold() in NOISE_DIRS for p in rel.split("/")[:-1]) or NOISE_NAMES.search(target.name):
            raise Refused("noise")
        if not target.is_file():
            raise files.NotFound(GONE)
        st, kind = target.stat(), files.kind_of(target)
        return _facts(real, st, kind, {"note": rel}, True)
    named, plain = os.path.normpath(given), os.path.expanduser("~")
    if named.startswith(plain + os.sep):
        named = home() + named[len(plain):]
    why = refused(named) or refused(real)  # also as it was named: a link in a hidden folder
    if why:
        raise Refused(why)
    st = os.stat(real)
    lazy = asks_first(real)
    if not lazy:
        mark = (st.st_mtime_ns, st.st_size, st.st_ino, st.st_mode, st.st_nlink)
        hit = _scans.get(real)
        if not hit or hit[0] != mark:
            check(real, st)
            with open(real, "rb") as f:
                true = true_path(f.fileno(), real)
                bad = files.kind_of(Path(real)) not in files.MEDIA and scan(f.read(TEXT_MAX))
            hit = _scans[real] = (mark, bad, true)
        if hit[1]:
            raise Refused("private")
        real = hit[2]
    kind = check(real, st)
    return _facts(real, st, kind, {"path": os.path.relpath(real, home())}, not lazy)


def _facts(real, st, kind, where, read):
    folder, root = os.path.dirname(real), home()
    size = files.picture_size(Path(real), st) if kind == "image" and read else None
    return {**where, "real": real, "name": os.path.basename(real), "kind": kind, "size": st.st_size, "mtime": st.st_mtime,
            "folder": "~" + folder[len(root):] if folder == root or folder.startswith(root + os.sep) else folder,
            **({"width": size[0], "height": size[1]} if size else {})}


# ---- the paths named in a reply ------------------------------------------------------------------------------------------

_LINK = re.compile(r"!?\[[^\]\n]{0,300}\]\(\s*(<[^<>\n]{1,600}>|[^\s()<>]{1,600})(?:\s+[\"'][^\"'\n]{0,300}[\"'])?\s*\)")
_CODE = re.compile(r"(?<!`)`([^`\n]{1,400})`(?!`)")
_URL = re.compile(r"(?<![\w+.-])[a-z][a-z0-9+.-]{0,20}://[^\s<>`]+", re.I)
_PLAIN = re.compile(r"(?<![\w/.~@:%#=?&+$\\-])(?:~/|/|\.{1,2}/)?[\w.@+-]{1,120}(?:/[\w.@+-]{1,120}){0,30}(?::\d{1,7}(?:[:-]\d{1,7})?)?")
_LINE = re.compile(r"(?::(\d{1,7})(?:[:-]\d{1,7})?|#L(\d{1,7})(?:-L?\d{1,7})?)$")
_FILE_NAME = re.compile(r"[^/]\.[A-Za-z][A-Za-z0-9]{0,9}$")
_BARE = {"Makefile", "Dockerfile", "LICENSE", "README"}


_ON_SITE = re.compile(r"#/agent-files/([^\s<>()\[\]`\"'?]+)")  # a file's page on the companion site, in a link an agent wrote
# where a shell command puts something: the file a redirect, tee, cp, mv or an output option names
_WRITTEN = re.compile(r"(?:(?<![>&\d])>(?![>&])|\btee\s|\s(?:-o|--out(?:put)?)[ =])\s*[\"']?([^\s\"';|&<>]+)|\b(?:cp|mv)\s[^\n;|&]*?([^\s\"';|&<>]+)[\"']?\s*(?=$|[\n;|&])")


def _spoken(text):
    """A reply without its fenced and quoted blocks: what is in those is somebody else's, or a tool's output."""
    out, fence = [], None
    for line in text.split("\n"):
        bare = line.lstrip()
        if fence:
            if bare.startswith(fence) and not bare.strip(fence[0] + " \t\r"):
                fence = None
            continue
        opens = re.match(r"(`{3,}|~{3,})", bare)
        if opens:
            fence = opens.group(1)
        elif not bare.startswith(">"):
            out.append(line)
    return "\n".join(out)


def mentions(text: str):
    """[(as written, the path in it, its line or None)] for what may be a file in a reply."""
    text, found = _spoken(text), {}

    def add(written, raw=None):
        raw = written if raw is None else raw
        if raw.lower().startswith("file:"):
            raw = urlsplit(raw).path + ("#" + urlsplit(raw).fragment if urlsplit(raw).fragment else "")
        m = _LINE.search(raw)
        path = raw[:m.start()] if m else raw
        name = path.rsplit("/", 1)[-1]
        if len(found) < NAMES_MAX and "\0" not in path and (_FILE_NAME.search(path) or name in _BARE):
            found.setdefault(written, (path, int(m.group(1) or m.group(2)) if m else None))

    def link(m):
        dest = m.group(1).strip("<>")
        if not re.match(r"(?!file:)[a-z][a-z0-9+.-]*:|//|#", dest, re.I):
            add(unquote(dest))
        return " "

    text = _LINK.sub(link, text)
    text = _CODE.sub(lambda m: (add(m.group(1).strip()), " ")[1], text)
    for m in _PLAIN.finditer(_URL.sub(" ", text)):
        add(m.group(0).rstrip("."))
    return [(written, path, line) for written, (path, line) in found.items()]


# ---- the transcripts -----------------------------------------------------------------------------------------------------

EDITS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}


class Session:
    """One transcript, read on from where it was left: the files its agent made, changed or named.

    made and pointed are for showing only (for_viewing.py). Made: Claude Code's Write says that it created the file, or a shell
    command had put it there when it was first changed. pointed: named in a reply, or its page on the companion site was."""

    def __init__(self, path, base, replies=True):
        self.path, self.base, self.replies = path, base, replies
        self.lock = threading.Lock()
        self.reset(None)

    def reset(self, inode):
        self.inode, self.offset, self.cwd, self.waiting = inode, 0, None, {}
        self.touched = {}  # path -> [when, whether it was made or changed]
        self.links = {}  # as written in a reply -> ([where it may be], line)
        self.since = 0  # when its first message was
        self.made, self.pointed, self.written = set(), {}, set()  # paths; path -> when; names of files shell commands wrote

    def read(self):
        with self.lock:
            try:
                st = os.stat(self.path)
                if st.st_ino != self.inode or st.st_size < self.offset:
                    self.reset(st.st_ino)
                if st.st_size == self.offset:
                    return self
                with open(self.path, "rb") as f:
                    f.seek(self.offset)
                    for raw in f:
                        if not raw.endswith(b"\n"):
                            break  # still being written
                        self.offset += len(raw)
                        if b'"assistant"' in raw or b'"tool_result"' in raw:
                            self.line(raw)
            except OSError:
                pass
            return self

    def line(self, raw):
        if b'"type":"api-request' in raw[:300]:  # a copy of what was sent, megabytes long
            return
        try:
            entry = json.loads(raw)
            content = (entry.get("message") or {}).get("content")
        except (ValueError, AttributeError):
            return
        kind = entry.get("type")
        if kind not in ("user", "assistant") or not isinstance(content, list):
            return
        when = agent_view._iso_to_epoch(entry.get("timestamp")) or 0
        if isinstance(entry.get("cwd"), str):
            self.cwd = entry["cwd"]
        self.since = self.since or when
        result = entry.get("toolUseResult")
        for b in content:
            if not isinstance(b, dict):
                continue
            if kind == "user":
                path = self.waiting.pop(b.get("tool_use_id"), None) if b.get("type") == "tool_result" else None
                if path and not b.get("is_error"):
                    if (isinstance(result, dict) and result.get("type") == "create") or (not self.touched.get(path, [0, False])[1] and os.path.basename(path) in self.written):
                        self.made.add(path)
                    self.touch(path, when, True)
            elif b.get("type") == "tool_use" and b.get("name") in EDITS:
                path = (b.get("input") or {}).get(EDITS[b["name"]])
                if isinstance(path, str) and os.path.isabs(path) and b.get("id"):
                    self.waiting[b["id"]] = path
            elif b.get("type") == "tool_use" and b.get("name") == "Bash":
                command = (b.get("input") or {}).get("command")
                if isinstance(command, str):
                    self.written.update(os.path.basename(m.group(1) or m.group(2)) for m in _WRITTEN.finditer(command))
            elif b.get("type") == "text" and self.replies and not entry.get("isSidechain") and isinstance(b.get("text"), str):
                for written, path, line in mentions(b["text"]):
                    where = self.where(path)
                    self.links[written] = (where, line)
                    for p in where:
                        self.touch(p, when, False)
                        self.pointed[p] = when
                for m in _ON_SITE.finditer(_spoken(b["text"])):
                    self.pointed[os.path.join(os.path.expanduser("~"), unquote(m.group(1)).rstrip(".,:;!"))] = when

    def where(self, path):
        """Where a path in a reply may be: as it is, or from the agent's folder, or from the one the session was in."""
        if path.startswith("~/"):
            return [os.path.join(os.path.expanduser("~"), path[2:])]
        if path.startswith("/"):
            return [path]
        return list(dict.fromkeys(os.path.normpath(os.path.join(d, path)) for d in (self.base, self.cwd) if d))

    def touch(self, path, when, changed):
        old = self.touched.get(path, [0, False])
        self.touched[path] = [max(old[0], when), old[1] or changed]


class Index:
    """The sessions of an agent and of the workers reporting to it, and the list worked out from them."""

    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}  # transcript -> Session
        self.lists = {}  # an agent's directory, or None -> (when, its list, its sources)
        self.metas = {}  # a worker's meta.json -> (its mtime, what it says)

    def workers(self, directory):
        """The meta.json of each worker whose report goes to the agent in directory (a real path)."""
        for path in glob.glob(os.path.join(glob.escape(sessions.WORKERS), "*", "meta.json")):
            try:
                at = os.stat(path).st_mtime_ns
                if self.metas.get(path, (None,))[0] != at:
                    with open(path, encoding="utf-8") as f:
                        self.metas[path] = (at, json.load(f))
                meta = self.metas[path][1]
                if claude_options.real(meta["report_to"]) == directory and meta.get("session"):
                    yield meta
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue

    def sources(self, directory=None):
        """[(Session, {kind, id, name})] of the agent in directory (the notes agent's: None), the workers' too."""
        root = str(files.NOTES_ROOT) if directory is None else claude_options.real(directory)
        base, own = claude_options.split(root)  # one with options has sessions of its own among the folder's
        only = set(claude_options.sessions(sessions.session_name(root))) if own else None
        found, since = [], time.time() - DAYS * 86400

        def add(path, base, by):
            for p, replies in ((path, True), *((p, False) for p in glob.glob(glob.escape(path[:-len(".jsonl")]) + "/subagents/agent-*.jsonl"))):
                try:
                    if os.path.getmtime(p) >= since:
                        found.append((self.sessions.setdefault(p, Session(p, base, replies)), by))
                except OSError:
                    continue

        mine, name = sessions.worker_sessions(), os.path.basename(root)
        for path in glob.glob(glob.escape(str(agent_view.projects_dir(directory))) + "/*.jsonl"):
            sid = os.path.basename(path)[:-len(".jsonl")]
            if sid not in mine and (only is None or sid in only):
                add(path, base, {"kind": "agent", "id": sid, "name": name})
        for meta in self.workers(root):
            base = os.path.realpath(os.path.expanduser(meta.get("dir") or claude_options.folder(root)))
            path = meta.get("transcript") or str(agent_view.PROJECTS_ROOT / re.sub(r"[^A-Za-z0-9]", "-", base) / f"{meta['session']}.jsonl")
            add(path, base, {"kind": "worker", "id": meta.get("id"), "name": meta.get("title") or meta.get("label") or meta.get("id")})
        return found

    def get(self, directory=None):
        """(the list, newest first; the sources it was made from). Each entry is look's, with at (when an agent last had to do with
        it), changed (made or edited, not only named) and from (who)."""
        with self.lock:
            hit = self.lists.get(directory)
            if hit and time.monotonic() - hit[0] < FRESH_S:
                return hit[1:]
            sources, seen = self.sources(directory), {}
            for session, by in sources:
                for path, (at, changed) in session.read().touched.items():
                    old = seen.get(path)
                    if not old:
                        seen[path] = [at, changed, by]
                    else:
                        old[1] = old[1] or changed
                        if at > old[0]:
                            old[0], old[2] = at, by
            found = {}
            now = time.time()
            for path, (at, changed, by) in sorted(seen.items(), key=lambda x: -x[1][0]):
                try:  # what was last named long ago is looked at less often: most of those never were a file
                    entry = look(path, FRESH_S if now - at < 3600 else 60)
                except (files.Forbidden, files.NotFound):
                    continue
                first = found.setdefault(entry["real"], {**entry, "at": at, "changed": changed, "from": by})
                first["changed"] = first["changed"] or changed
                if len(found) >= LIST_MAX:
                    break
            self.lists[directory] = (time.monotonic(), list(found.values()), sources)
            return self.lists[directory][1:]


shared = Index()


def public(entry, outside=True):
    """An entry for the page, or None when it may not have it (outside: files from outside the notes folder too)."""
    if "note" not in entry and not outside:
        return None
    by = entry["from"]
    return {**{k: v for k, v in entry.items() if k != "real"}, "from": by if by["kind"] == "worker" else {**by, "id": None}}


def _in_project(path: str) -> bool:
    root, folder = home(), os.path.dirname(path)
    while len(folder) > len(root):
        if os.path.lexists(os.path.join(folder, ".git")):
            return True
        folder = os.path.dirname(folder)
    return False


def to_look_at(entries, sources) -> list:
    """Of the list, what the Artifacts tab shows: the notes, and from outside the notes folder what was made to be looked at."""
    about = {}  # as written in a transcript -> [whether one made it, whether one only changed it, when it was pointed to, the sessions']
    for s, _ in sources:
        for path, (_, changed) in list(s.touched.items()):
            a = about.setdefault(path, [False, False, 0, []])
            a[0], a[1] = a[0] or path in s.made, a[1] or changed
            a[3].append(s)
        for path, when in list(s.pointed.items()):
            a = about.setdefault(path, [False, False, 0, []])
            a[2] = max(a[2], when)
    facts = {}
    for path, a in about.items():
        try:
            facts.setdefault(look(path, 60)["real"], []).append(a)  # one file may be written in two ways
        except (files.Forbidden, files.NotFound):
            continue
    notes, rest = [e for e in entries if "note" in e], []
    for e in entries:
        if "note" in e or for_viewing.is_part(e["path"], e["kind"], lambda e=e: _in_project(e["real"])):
            continue
        known = facts.get(e["real"], [])
        try:
            st = os.stat(e["real"])
        except OSError:
            continue
        born = getattr(st, "st_birthtime", st.st_mtime)
        made = any(a[0] for a in known)
        if not made:  # a command or a script may have made it
            by, when = [s for a in known for s in a[3]], born
            if asks_first(e["real"]):  # the user puts files in Downloads and such too: only a command that says so counts
                made = any(e["name"] in s.written for s in by)
            else:
                if any(a[1] for a in known):  # Claude Code's Edit puts a new file in the old one's place: the folder's age tells
                    when = getattr(os.stat(os.path.dirname(e["real"])), "st_birthtime", 0)
                made = any(0 < s.since <= when for s in by)
        if made:
            rest.append({**e, "born": born, "pointed": any(a[2] for a in known)})
    rest = [_titled({k: v for k, v in e.items() if k not in ("born", "pointed")}) for e in for_viewing.sets(rest)]
    return sorted([*notes, *rest], key=lambda e: -e["at"])


def _titled(entry):
    """entry with its page's or document's own title, when it has one: many are called index.html."""
    title = card(entry).get("title") if entry["kind"] == "html" else None
    if entry["kind"] == "markdown" and not asks_first(entry["real"]):
        title = files.note_title(Path(entry["real"]))
    return {**entry, "title": title} if title else entry


def listing(directory=None, outside=True, index=None) -> dict:
    """What the Artifacts tab shows of the list. outside: False leaves out what isn't in the notes folder (and says so)."""
    entries, sources = (index or shared).get(directory)
    shown = [e for e in (public(e, outside) for e in to_look_at(entries, sources)) if e]
    return {"files": shown, "outside": outside}


def links(sid=None, worker=None, directory=None, outside=True, index=None) -> dict:
    """{as written in a reply of that session: its entry, with line}: only what is on the list."""
    entries, sources = (index or shared).get(directory)
    listed, out = {e["real"]: e for e in entries}, {}
    for session, by in sources:
        if not session.replies or by["id"] != (worker or sid) or by["kind"] != ("worker" if worker else "agent"):
            continue
        for written, (where, line) in list(session.links.items()):
            for path in where:
                try:
                    entry = public(listed[look(path)["real"]], outside)
                except (files.Forbidden, files.NotFound, KeyError):
                    continue
                if entry:
                    out[written] = {k: entry[k] for k in ("path", "note", "name", "kind", "size", "mtime", "width", "height") if k in entry}
                    if entry["kind"] == "html":
                        out[written].update(card(listed[look(path)["real"]]))
                    if line:
                        out[written]["line"] = line
                    break
    return {"links": out}


def card(entry) -> dict:
    """What a web page's card in a reply says of it: {folder, title?, thumb: whether there is a thumbnail to show}."""
    try:
        if "note" not in entry and asks_first(entry["real"]):  # not read before it is opened, so nothing is known of it
            raise Refused("private")
        found = thumbs.of(entry["real"], lambda: Path(entry["real"]).read_bytes() if "note" in entry else page_bytes(entry["real"]))
    except (OSError, files.Forbidden, files.NotFound):
        found = {"title": None, "thumb": False}
    return {"folder": entry["folder"], **{k: v for k, v in found.items() if v is not None}}


def page_bytes(path: str) -> bytes:
    f, _, _, data = open_file(path)
    f.close()
    return data


def thumb(path: str, directory=None, outside=True, index=None) -> bytes:
    """A web page's bytes for its thumbnail, with the checks for opening it, or Refused, Forbidden or NotFound."""
    entry = find(path, directory, outside, index)
    if asks_first(entry["real"]):  # a thumbnail loads by itself, and macOS would ask about it
        raise Refused("private")
    f, _, kind, data = open_file(entry["real"])
    f.close()
    if kind != "html":
        raise Refused("kind")
    if len(data) > thumbs.MAX:
        raise Refused("large")
    return thumbs.still(data)


def find(path: str, directory=None, outside=True, index=None) -> dict:
    """The list's entry for a request's path (from the home folder, as the list has it). Refused, Forbidden or NotFound."""
    if not outside:
        raise files.Forbidden(MAC_ONLY)
    index = index or shared
    entry = next((e for e in index.get(directory)[0] if e.get("path") == path), None)
    if entry:
        return entry
    # it was on the list and isn't now: said why, only for what an agent did have to do with
    known = os.path.join(home(), path)
    if ".." not in path.split("/") and any(known in s.touched for s, _ in index.get(directory)[1]):
        look(known)
    raise files.Forbidden(UNLISTED)


def opened(path: str, directory=None, outside=True, index=None):
    """(entry, open file, stat, kind, bytes or None) for a request's path, looked at again now. The caller closes the file."""
    entry = find(path, directory, outside, index)
    return (entry, *open_file(entry["real"]))


def warm():
    """Reads the transcripts there are, so the first page that asks doesn't wait for them."""
    threading.Thread(target=lambda: shared.get(), name="agent-files", daemon=True).start()
