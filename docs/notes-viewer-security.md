# Notes viewer security

- **Token**: `notes-viewer.token` (gitignored, created with mode 600 on first run; `NOTES_VIEWER_TOKEN_FILE` moves it).
  It is compared in constant time and accepted as `?token=` or as the cookie `nv_auth`. Anyone with it can read the
  notes folder.
- **Read-only**: GET and HEAD only. The one exception is POST on `/api/voice/...`, the voice controls, which also
  require the header `X-Notes-Viewer: 1`. A cross-site form cannot send that header, and a cross-site fetch would need
  a CORS preflight this server never answers.
- **Voice controls are an allowlist**: `service/start|stop|restart`, and `endpoints/<id>` with only `enabled`, `input`
  and `output` (the id must be a slug). The voice service's own paths are never passed through. The GETs are
  `/api/voice/status` and `/api/voice/events` (transcript events only).
- **The schedule**: `GET /api/voice/schedule` lists the active entries with only what the page shows (no finished
  entries or their results). `POST /api/voice/schedule/cancel` with `{"id": ...}` cancels one entry; it is a control
  like the others (token and `X-Notes-Viewer: 1`), takes only an id (hex, so no label, `all` or path), and is logged.
  Nothing can be added from the phone.
- **The phone endpoint** uses three more routes, all token-checked and relayed by `notes_viewer/voice_control.py`,
  which checks the endpoint id and the session id before any call: `GET /api/voice/web/<id>/events` (the session's
  stream), `POST /api/voice/web/<id>/audio?session=` (raw PCM, at most 16 KB, with the same header rule as the other
  POSTs) and `POST /api/voice/web/<id>/control` (`down`, `up` with `tap`, `off`). The audio POSTs are not logged. The
  phone never reaches the service directly, and the service has no login, so it stays on 127.0.0.1. The stream is
  plain server-sent events (the backend sends `X-Accel-Buffering: no`), so a proxy that doesn't pass WebSocket
  upgrades is fine. The mic needs a secure context: it works over https or on localhost, not on plain http on the LAN.
- **Paths** are resolved after symlinks and must stay inside the notes folder. A component that starts with a dot is
  refused.
- **HTML notes** are served with `Content-Security-Policy: sandbox allow-scripts allow-forms allow-modals allow-popups
  allow-downloads` and without `allow-same-origin`. A note's script therefore runs in an opaque origin: it has no
  `nv_auth` cookie, no localStorage, and its requests to `/api/...` are cross-origin and carry no cookie, so it cannot
  read other notes or use the voice controls. The app's frame has the same sandbox attribute. Top navigation, storage
  and pointer lock are not granted. Popups inherit the sandbox (no `allow-popups-to-escape-sandbox`).
- **Passes**: a note's relative links (images, CSS, classic scripts, other notes) load through a pass:
  `/api/pass?path=<note>` (token-gated) returns `/n/<pass>/<path>`. The pass is HMAC-SHA256 (keyed from the token)
  over the note's folder and an expiry of 12 hours (`passes.py`). It serves only GET and HEAD, only files inside that
  folder and its subfolders (same path checks as above, and symlinks may not leave it), and nothing else: the `/api`
  routes and the listings need the token. An expired pass returns 410 and a refused one 403, each with a short notice;
  the app renews a note's pass before it runs out. Fonts are the one exception to the sandbox's CORS limit
  (`Access-Control-Allow-Origin: *` for `.woff`/`.woff2`/`.ttf`/`.otf` under a pass).
- **Known limits**: a note's script cannot read its cookie or storage, so anything it needs must come from its own
  folder; module scripts and `fetch()` of files in the folder fail under the sandbox's CORS rules; a link to a note in
  another folder is refused in the frame.
- **Logging**: the access log writes the request line without its query string (so no `?token=`), and with
  `/n/<pass>` in place of the pass.
- Non-HTML files keep `default-src 'none'` and `frame-ancestors 'self'`. Keep untrusted content out of the folder
  anyway: the sandbox limits a script's reach, it does not make the content safe to show.
- Do not forward port 8890 on the router.
