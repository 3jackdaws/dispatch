"""Shared-secret token. Generated once into a gitignored file; accepted as ?token= and then kept in a cookie."""
import hmac
import os
import secrets
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]  # ~/ai/voice-agent
TOKEN_PATH = Path(os.environ.get("NOTES_VIEWER_TOKEN_FILE", PROJECT / "notes-viewer.token"))
COOKIE = "nv_auth"
COOKIE_MAX_AGE = 10 * 365 * 24 * 3600  # long-lived, so an installed web app keeps working


def load_or_create(path: Path = TOKEN_PATH) -> str:
    if path.is_file():
        token = path.read_text().strip()
        if token:
            return token
    token = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    return token


def matches(candidate: str, token: str) -> bool:
    return bool(candidate) and hmac.compare_digest(candidate.encode(), token.encode())
