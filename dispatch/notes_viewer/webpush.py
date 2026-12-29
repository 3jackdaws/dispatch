"""Web Push as the standards have it: a message encrypted for one browser (RFC 8291, aes128gcm of RFC 8188), signed with
this server's own key (VAPID, RFC 8292) and posted to that browser's push service (RFC 8030). push.py says who gets what.

The address to post to comes from a browser, so it could be anything: check_endpoint takes only https on the known push
services (SERVICES), and post connects only to a public address of theirs, over TLS for that name, and follows no redirect.
"""
import base64
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Whose addresses a subscription may have: Apple (iPhone, Safari), Google (Chrome, Android), Mozilla, Microsoft. A name that
# starts with a dot is any host under it.
SERVICES = (".push.apple.com", "fcm.googleapis.com", ".push.services.mozilla.com", ".notify.windows.com")
ENDPOINT_MAX = 1024
RECORD = 4096  # bytes of an encrypted message at most, everything included (Apple's limit, and the least all must take)
OVERHEAD = 86 + 1 + 16  # its header, the mark of its end, and the cipher's tag
PAYLOAD_MAX = RECORD - OVERHEAD
TOKEN_SEC = 12 * 3600  # a signed token's life: Apple takes at most a day
TOKEN_RENEW_SEC = 6 * 3600  # Apple wants the same one used for an hour at least
TIMEOUT = 10.0


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text):
    """ValueError for anything that isn't base64url (padded or not)."""
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", text):
        raise ValueError("not base64url")
    text = text.rstrip("=")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def point(key):
    """A public key as browsers write it: 65 bytes, uncompressed."""
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def check_endpoint(url):
    """The push service's host in a subscription's address. ValueError for any address that isn't https on SERVICES."""
    if not isinstance(url, str) or len(url) > ENDPOINT_MAX or not re.fullmatch(r"https://[!-\[\]-~]+", url):
        raise ValueError("the push address isn't an https address")
    parts = urlsplit(url)
    host, port = parts.hostname or "", parts.port
    if "@" in parts.netloc or port not in (None, 443):
        raise ValueError("the push address isn't a push service's")
    if not any(host.endswith(s) if s.startswith(".") else host == s for s in SERVICES):
        raise ValueError("this browser's push service isn't one Dispatch knows")
    return host


def check_keys(p256dh, auth):
    """(the browser's public key, its secret) from a subscription's keys. ValueError for ones that can't be."""
    raw, secret = unb64(p256dh), unb64(auth)
    if len(raw) != 65 or len(secret) != 16:
        raise ValueError("the subscription's keys have the wrong length")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw), secret  # ValueError off the curve


def _hkdf(secret, salt, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def encrypt(payload, p256dh, auth, key=None, salt=None):
    """payload (bytes) for the browser with these keys. key and salt: only for the standard's own example (tests)."""
    if len(payload) > PAYLOAD_MAX:
        raise ValueError("the message is too long")
    theirs, secret = check_keys(p256dh, auth)
    key, salt = key or ec.generate_private_key(ec.SECP256R1()), salt or os.urandom(16)
    ours = point(key.public_key())
    shared = _hkdf(key.exchange(ec.ECDH(), theirs), secret, b"WebPush: info\0" + point(theirs) + ours, 32)
    cek = _hkdf(shared, salt, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(shared, salt, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack(">IB", RECORD, len(ours)) + ours + AESGCM(cek).encrypt(nonce, payload + b"\x02", None)


class Vapid:
    """This server's key (a P-256 private key) and the tokens signed with it, one for each push service."""

    def __init__(self, key, clock=time.time):
        self.key, self.clock = key, clock
        self.public = b64(point(key.public_key()))
        self.tokens = {}  # (push service, contact) -> (when made, the token)

    @classmethod
    def load(cls, path):
        """The key in path, made the first time, readable only by the user. One that is there but can't be read is an error, not
        replaced: every device's subscription is tied to it."""
        try:
            with open(path, "rb") as f:
                key = serialization.load_pem_private_key(f.read(), None)
            if not isinstance(key, ec.EllipticCurvePrivateKey):
                raise ValueError(f"{path} is another kind of key")
            return cls(key)
        except FileNotFoundError:
            pass
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(pem)
        return cls(key)

    def header(self, host, contact):
        """The Authorization header for a push service. contact: this site's https address (the token's "sub")."""
        now = self.clock()
        made, token = self.tokens.get((host, contact), (0, None))
        if not token or now - made > TOKEN_RENEW_SEC:
            claims = {"aud": f"https://{host}", "exp": int(now + TOKEN_SEC), "sub": contact}
            head = ".".join(b64(json.dumps(x, separators=(",", ":")).encode()) for x in ({"typ": "JWT", "alg": "ES256"}, claims))
            r, s = decode_dss_signature(self.key.sign(head.encode(), ec.ECDSA(hashes.SHA256())))
            token = f"{head}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
            self.tokens[(host, contact)] = (now, token)
        return f"vapid t={token}, k={self.public}"


def public_addresses(host):
    """The host's addresses. OSError when it has none, or any that isn't a public one."""
    found = [info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    if not found or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise OSError(f"{host} isn't at a public address")
    return list(dict.fromkeys(found))


class _Connection(http.client.HTTPSConnection):
    """https to a name at an address looked up and checked already, so it can't be another one by the time it connects."""

    def connect(self):
        error = None
        for address in public_addresses(self.host):
            try:
                sock = socket.create_connection((address, 443), self.timeout)
                break
            except OSError as e:
                error = e
        else:
            raise error
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def post(url, body, headers):
    """-> (HTTP status, the start of the answer). OSError when the push service can't be reached."""
    host, parts = check_endpoint(url), urlsplit(url)
    conn = _Connection(host, timeout=TIMEOUT, context=ssl.create_default_context())
    try:
        conn.request("POST", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), body, headers)
        res = conn.getresponse()
        return res.status, res.read(500).decode("utf-8", "replace")
    except http.client.HTTPException as e:
        raise OSError(f"{host}: {type(e).__name__}") from e
    finally:
        conn.close()


def send(vapid, contact, device, payload, ttl, urgency="high", post=post):
    """Send payload (bytes) to device ({endpoint, p256dh, auth}) -> (HTTP status, the start of the answer). A push service keeps
    it for ttl seconds while the device is off. high: delivered at once, also to a phone that is saving power."""
    host = check_endpoint(device["endpoint"])
    return post(device["endpoint"], encrypt(payload, device["p256dh"], device["auth"]), {
        "Authorization": vapid.header(host, contact), "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream", "TTL": str(int(ttl)), "Urgency": urgency})
