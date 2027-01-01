# Companion site security

- **Token**: `notes-viewer.token` (gitignored, created with mode 600 on first run; the `notes` `token_file` setting moves it, see the README's Config).
  It is compared in constant time and accepted as `?token=` or as the cookie `nv_auth` (and, on the iPhone Shortcut's
  route only, as `Authorization: Bearer`, see below). Anyone with it can read the notes folder, and the files agents work on (below, "Files from agents") unless that is switched off.
- **The switch**: with the `notes` `site_on` setting off, the server listens on 127.0.0.1 only and answers only the Mac itself (below, "From the
  Mac itself"), with 403 to anything else, whatever its token, path or method, before anything else is looked at. Both are needed: a
  tunnel's connector on this Mac connects from loopback. The setting is read for each request; one that isn't `true` counts as off, and a
  settings file that can't be read leaves it as it was (off, at the start). Anyone with the token can switch it off
  (`POST /api/voice/site`, exactly `{"on": false}`); only the Mac's own page can switch it on.
- **Read-only, except the controls**: GET and HEAD only. The exceptions are POST on `/api/voice/...`, the voice
  controls and the text box, POST on `/api/ar/...` (the camera page, below), and POST and DELETE on `/api/desk/...` (the Mac's tabs, below), which also require the
  header `X-Notes-Viewer: 1` (the Shortcut's route instead takes the token only as a Bearer header). A cross-site form
  cannot send that header, and a cross-site fetch would need a CORS preflight this server never answers. The notes folder itself is
  never written.
- **Voice controls are an allowlist**: `service/start|stop|restart`, `site` (off only), and `endpoints/<id>` with only `enabled`, `input`
  and `output` (the id must be a slug). The voice service's own paths are never passed through. The GETs are
  `/api/voice/status` and `/api/voice/events` (transcript events only).
- **The whole folder**: `GET /api/tree` (token-gated) returns every folder's listing and the text of the markdown and text
  notes in it, by the rules under Paths: each folder goes through the same `resolve` and `list_dir` as a single listing, so
  hidden files and links out of the folder are left out. Limits: 128 KB a file, 2 MB of text, 500 folders. The page keeps it
  in memory only and drops it on a 401. The service worker keeps the last answer for use offline, as it does those of
  `/api/list` and `/api/raw`; it never keeps `/api/voice/` or `/api/desk/` answers.
- **The Voice tab's status**: `GET /api/voice/summary` (`summary.py`, token-gated, read-only) has a row a subject: a fixed name,
  ok, warn or down, and a few words from a fixed list, or a count. The checks' own text (`/v1/status`: paths, addresses, log
  lines) is matched against and never passed on; the full page stays the Mac's own. The numbers are the service's memory and
  CPU and the GPU's use.
- **The screen log**: `POST /api/voice/screens` (`screen_log.py`), a control like the others (token and
  `X-Notes-Viewer: 1`), takes an installed app's screen transitions: at most 20 entries and 32 KB a request, 40 requests a
  minute. An entry has exactly an event, a state and marks from fixed lists, a random id for the launch, a count, times,
  and numbers under fixed names (`NUMBERS`); the keyboard's coming and going has the kind of text box in
  focus (`in-prompt`, `in-search`, `in-other`), never what is in it; the first finger after a change has only how far the page is from
  where the screen has it (`offX`, `offY`), not where it was; a tap on or near the bars has its position and three fixed labels for what was
  there (`KINDS`: back, tab, list ...), never a name or an address. Anything else refuses the whole request, so no note name, path, typed
  text or token can be in it. It is written to `~/Library/Logs/dispatch-screen.jsonl` (rotated, 3 MB in all) and no route
  reads it back.
- **Notifications** (`push.py`, `webpush.py`): `GET /api/voice/push` has the server's public key and the kinds of event. `POST
  /api/voice/push/on|state|events|off|test` are controls like the others (token and `X-Notes-Viewer: 1`), and each acts only on
  the device whose push address is in the body; no route lists the devices or their addresses. At most 20 devices.
  - **Where the server posts to** comes from the browser, so it is checked when it is given and again at each send: https, port 443,
    no user name, and a host of Apple's, Google's, Mozilla's or Microsoft's push service (`webpush.SERVICES`). The name is looked
    up once, every address it has must be a public one, and the connection goes to the address that was checked, with TLS for
    that name. Redirects aren't followed and proxies aren't used. So it can't be made to post to this Mac or the home network.
  - **Files**: `~/.config/dispatch/push/` (mode 700; `NOTES_VIEWER_PUSH` moves it) has the private key, `vapid.pem`, and
    `devices.json` (each 600). A key that can't be read is an error, never replaced. The log has a device's id and its push
    service, never its address, its keys or the words.
  - **What the push service sees**: the words are encrypted for that one browser (RFC 8291). Apple or Google sees when one is
    sent, its size, and the site's https address, which is the contact in the signed token (no name or email address).
  - **`POST /api/voice/push/send`** (`dispatch notify`) is answered to the Mac itself only, so the token alone can't send words to
    the phones. A tap opens a page of the app only (`#/...`): `sw.js` drops the rest of an address.
  - A device the push service says is gone (404, 410) is removed. A lost phone: delete `devices.json` and `make notes-restart`.
- **The schedule**: `GET /api/voice/schedule` lists the active entries with only what the page shows (no finished
  entries or their results). `POST /api/voice/schedule/cancel` with `{"id": ...}` cancels one entry; it is a control
  like the others (token and `X-Notes-Viewer: 1`), takes only an id (hex, so no label, `all` or path), and is logged.
  Nothing can be added from the phone.
- **The agent's conversation**: `GET /api/agent` serves one session only, the one Dispatch's notes agent is in now
  (`GET /v1/agents`, matched on the notes folder), and only when its transcript is in the notes folder's Claude Code
  project and isn't a worker's. The request names no session: there is no list of sessions and no route that serves an
  older session's or another agent's (the house agent's) transcript. It returns the prompts and replies (tool calls
  counted, not shown), the session's sub-agents, and whether the agent is working.
- **Typed prompts** (the text box under the agent's conversation): `POST /api/voice/prompt` with exactly
  `{"text": ...}`, a control like the others (token and `X-Notes-Viewer: 1`). The text is at most 2000 characters
  (checked here and again by Dispatch) and the body at most 16 KB. The request picks nothing else: the companion site
  fixes the endpoint (`phone`, or `NOTES_VIEWER_PHONE_ENDPOINT`) and passes the notes folder as `expect`, and Dispatch
  sends only to that endpoint's hold-to-talk agent action (`endpoints.talk_target`), only if the endpoint is a web
  endpoint, isn't muted and has the agent permission, and only if that agent runs in the notes folder. So typing
  reaches the same agent session that holding the phone's mic button reaches, never another session, folder, endpoint,
  the terminal or the house agent; a phone whose endpoint can't use the agent by voice can't by typing either. The
  prompt is sent from Phone (the hook context says so), the agent's reply is spoken on the phone as for a voice prompt, and Dispatch records
  it in the phone's transcripts as typed (with its text). The companion site logs each one with the client address, its
  length and the status, not the text. `GET /api/voice/prompt` returns only `{allowed, reason, session}` (whether the
  box can send, and the agent's current session id). Why only the notes agent: the app shows the notes agent's
  conversation, and an arbitrary target would let the token (anyone holding it) drive any agent Dispatch runs.
- **Send what was heard** (the text box's button while it shows another endpoint's words): `POST /api/voice/send-heard` with exactly
  `{"endpoint": ..., "listen": ...}`, a control like the others. That endpoint sends what it heard itself, now: the request has no text, and
  starts nothing. `listen` is the id of one listening, from the event stream, and one that has ended does nothing. Its agent
  must be the notes agent (`?dir=` another's, from the Mac itself only), which Dispatch checks.
- **Slash commands** are typed prompts, under the same checks, and Dispatch decides what each may do (`voice/slash_commands.py`), not the
  page. From a phone: the session commands (as the words "clear context" already did), and skills and custom commands (which went
  through as text before). `/work` and `/timer` are refused there: a phone can ask the agent for a worker or a timer, but not
  start one or add to the schedule by itself. Claude Code's other commands (`/login`, `/exit`, `/config`), sent as text before, are
  refused everywhere. `GET /api/voice/slash` gives the names and descriptions of what may be typed, and only to a device that may type;
  `?dir=` is the Mac's own.
- **Workers** (the cards in the Agent page's Sub-agents panel): only the `dispatch work` workers whose report goes to the notes
  folder, the same agent the text box reaches. `GET /api/voice/workers` lists them and `GET /api/voice/workers/<id>`
  reads one's transcript, each with only what the page shows (title, label, state, latest activity, times, error, and
  the messages' role, text and time; not the task text, folder, endpoint, screen or session ids). The id must be a full
  worker id (`MMDD-HHMM-<hex>`, never a label or prefix), and a worker reporting anywhere else is a 404, so the token
  doesn't open another agent's workers. `POST /api/voice/workers/<id>/tell` with exactly `{"text": ...}` (at most 2000
  characters, body at most 16 KB) is a control like the typed prompt (token and `X-Notes-Viewer: 1`): it is passed on
  only while that worker's session is up (`running` or `idle`) and only while the text box itself may send
  (`GET /api/voice/prompt` says allowed), so a phone that can't type to the notes agent can't reach its workers either.
  Each follow-up is logged with the client address, the worker id, its length and the status, not the text.
  `POST /api/voice/workers/<id>/dismiss` with `{}` takes a finished worker off the lists and closes its session (a swipe
  or the X on its card), under the same conditions, and is a 409 for a running one. Cancelling a worker is not offered
  here.
- **Permissions and questions** (the amber cards): `GET /api/agent` and `GET /api/voice/workers/<id>` show what the notes agent and its
  workers ask, with the whole command. `POST /api/voice/asks/<id>` with exactly `{"allow": true|false}` or `{"answers": {...}}` (body at most 16 KB) is a
  control like the typed prompt (token and `X-Notes-Viewer: 1`), passed on only while the text box may send and only for a question of the notes
  agent or a worker of its. Dispatch checks the phone's endpoint again, and takes one answer, only for that question and only while it is open.
  **This is more than typing gave**: until now a phone could only prompt the agent, and a command that Claude Code asks about waited for the Mac.
  Now whoever holds the token (or the phone, unlocked) can allow that command. To take it away, take the *agent* permission from the phone's
  endpoint, which also stops typing and talking to the agent there. A notification says only that there is a question, never the command.
- **The phone endpoint** uses three more routes, all token-checked and relayed by `notes_viewer/voice_control.py`,
  which checks the endpoint id and the session id before any call: `GET /api/voice/web/<id>/events` (the session's
  stream), `POST /api/voice/web/<id>/audio?session=` (raw PCM, at most 16 KB, with the same header rule as the other
  POSTs) and `POST /api/voice/web/<id>/control` (`down`, `up` with `tap`, `off`). The audio POSTs are not logged. The
  phone never reaches the service directly, and the service has no login, so it stays on 127.0.0.1. The stream is
  plain server-sent events (the backend sends `X-Accel-Buffering: no`), so a proxy that doesn't pass WebSocket
  upgrades is fine. The mic needs a secure context: it works over https or on localhost, not on plain http on the LAN.
- **The Android app** (`android/`, the phone's side-button assistant) is the phone endpoint's page in another form: it
  uses the same three routes as above, with the token as the `nv_auth` cookie and `X-Notes-Viewer: 1` on its POSTs, so
  it gets nothing the page doesn't. To show the reply as text it also reads `GET /api/agent` (above: the notes agent's
  current session only), as the companion site's Agent page does. Its APK is served at `GET /download/dispatch-assistant.apk`, token-gated, one fixed
  file (`~/.config/dispatch/android/dispatch-assistant.apk`, `NOTES_VIEWER_APK` moves it) that `make android` puts
  there: nothing in the request names a path. The app has no site built in. It takes the address and the token from the
  setup link (https only), shows the address and asks before it saves or sends anything, keeps both in its private
  storage, and then refuses a link to any other site until that one is forgotten in the app. It follows no redirects, so
  the token stays with that site. The setup QR code (the link with the token) is in the Mac's Settings, Companion and phone
  (`GET /v1/phone-setup` on 127.0.0.1:8881, which answers only a loopback client addressing a loopback host name, so a
  rebound DNS name can't read it; the companion site relays it to the Mac itself only). The link's address is the `notes`
  `site` setting, which has no default: until it is set to a plain https address, no link is made.
- **The iPhone Shortcut** (`iphone/`, the Action button: Record Audio, then Get Contents of URL) uses one route,
  `POST /api/voice/shortcut`, with the recording as the body. The token comes only in `Authorization: Bearer <token>`
  (Shortcuts keeps no cookie, and the URL would put it in logs): the cookie and `?token=` are refused there, so a page
  elsewhere can't make a browser send it, and since a cross-site request can't set `Authorization` without a CORS
  preflight (never answered), it needs no `X-Notes-Viewer`. The token is checked before the body is read. Limits: the
  body at most 8 MB; only m4a/MP4 (`ftyp`), CAF and WAV, by their first bytes (anything else is a 415 before any
  decoding); decoded with `/usr/bin/afconvert` in a fresh temporary folder (30 s at most) to 16 kHz mono, and at most
  2 minutes of it; one recording at a time and at most 20 in 10 minutes (429). The request picks nothing else: the
  companion site fixes the endpoint (`iphone`, or `NOTES_VIEWER_SHORTCUT_ENDPOINT`) and passes the notes folder as
  `expect`, and Dispatch (`POST /v1/web/iphone/recording`) checks it as for a typed prompt (a web endpoint, not muted,
  with the agent permission, its talk action the notes folder's agent), refuses it while a page has that endpoint's
  session, and feeds it to the endpoint's pipeline as a held talk button (the voice gate off). So
  it reaches the same agent as the text box, sent from iPhone. The answer is plain text: what the agent said on
  the iPhone endpoint (`GET /v1/web/iphone/said`: the text of speech sent to that endpoint, kept 10 minutes) and its
  written reply after that prompt, read from the notes agent's current session as `GET /api/agent` reads it. It waits
  up to 55 s (`NOTES_VIEWER_SHORTCUT_WAIT`) and then answers with what is there; `?wait=<seconds>` waits less, and
  `?wait=0` answers (202, "Sent: …") as soon as the prompt is sent. The Shortcut uses `?wait=0` and then opens
  the companion site's `/#/agent` in Safari, which needs Safari's own `nv_auth` cookie: the URL it opens carries no
  token. Each request is logged with the client
  address, the body's size, the time, the status and the lengths of what was heard and replied, not the text. The
  signed Shortcut holds the token, so it is a secret like the token file: `make shortcut` writes it to
  `~/.config/dispatch/iphone/Dispatch.shortcut` (mode 600, outside the repo; `NOTES_VIEWER_SHORTCUT` moves it), and
  `GET /download/dispatch.shortcut` serves that one fixed file, token-gated like the APK (cookie or `?token=`, not
  the Bearer header).
- **From the Mac itself**: some of the app is only for the Mac the companion site runs on (Dispatch.app's window, or a
  browser there), on top of the token. A request is from the Mac (`Handler._local`) only if its client address is
  loopback, its `Host` is `127.0.0.1`, `::1` or `localhost`, and it carries none of `Forwarded`, `X-Forwarded-For`,
  `X-Forwarded-Host`, `X-Real-Ip`, `Cf-Connecting-Ip`, `Cf-Ray`, `True-Client-Ip` or `Via`. The tunnel's connector runs
  on the Mac too, so its requests come from loopback; it names the public host and adds Cloudflare's headers, which is
  why the host and the headers count and not the address alone. Anything else gets 403 `only from the Mac itself`. The
  page served to such a request has `<body class="on-mac">`, which only shows the menu entries; the server checks
  every request itself. What it covers:
  - **Any agent on the Agent page**: `GET /api/agents` lists every agent (the notes agent alone anywhere else), and
    `?dir=<directory>` on `/api/agent`, `/api/voice/workers` and `/api/voice/workers/<id>` picks one other than the
    notes agent. `POST /api/voice/desk-prompt` with exactly `{"directory", "text"}` types to it, from the Mac's own
    endpoint as Dispatch's own page did (Dispatch checks the directory is an agent's).
  - **The Mac's tabs** (Transcripts, Activity, Status, Settings; `static/desk.js`, which was Dispatch's own
    page, ui.html): `/api/desk/<path>` relays to the service's `<path>` (`notes_viewer/desk.py`), and only for the
    method and path pairs in `desk.ROUTES`, each `{segment}` one percent-encoded segment that may not be, or decode
    to, `.`, `..`, or anything with `/` or `\`. Any other path is a 404 that never reaches the service. The token is
    dropped from the query. A write (POST, DELETE) also needs `X-Notes-Viewer: 1`, a body of at most 64 KB, and is
    logged with its method and path. `GET /api/desk/events` relays the service's event stream. DELETE is answered on
    `/api/desk/` only (405 elsewhere); PUT, PATCH and OPTIONS are refused.

  Why the Mac and not the token alone: these change what the service listens for and where speech goes (wake phrases,
  endpoints, voices), restart it, play audio in the house, read every transcript and the log, and show the phone
  setup link, which holds the token itself. The token reaches phones and the iPhone Shortcut and works from anywhere
  through the tunnel, so a leaked token would hand all of that out; on the Mac it is what the service's own page
  (127.0.0.1:8881, loopback only, no login) already allowed. The phone keeps its own narrower controls under
  `/api/voice` (the service on or off, an endpoint's mute and devices, the schedule's cancel), which work anywhere.
- **Files from agents** (`agent_files.py`, `/api/agent-files...`): the one way to a file outside the notes folder. The server works out a list, and
  a request can only name something on it (by its path from the home folder, compared as text, so `..`, an encoded or an absolute path is
  just not on the list). There is no folder listing. GET and HEAD only, with the token.
  - **What gets on it**: a file that the notes agent, or a worker reporting to it, made or changed with Claude Code's Write or Edit (the call
    must have succeeded; their sub-agents' count too), or named in a reply. From the sessions of the last 30 days, at most 500 files. Prompts, tool output,
    web pages, shell commands, and fenced or quoted blocks in a reply count for nothing. From the Mac itself `?dir=` gives another agent's list, for an agent Dispatch knows.
  - **What never does**, whoever touched it: anything outside the home folder; a hidden file or folder (so `.ssh`, `.env`, `.git`, `~/.config`,
    `~/.claude`); `~/Library` (keychains, messages, mail, browsers, logs); names that say secret, token, password, credentials, key files and the like;
    databases and mailboxes; Dispatch's own files wherever a setting puts them; a file or folder shut to other users (mode 600 or 700, but for
    macOS's own Documents, Desktop and such); a browser's profile or a password store; dependencies, caches and temporary files; symlinks to
    any of these, hard links, pipes and devices; and kinds the page can't show (archives, programs). A text of up to 20 MB is read whole each time and refused if it
    has a private key, a known kind of access token or this site's token in it.
  - **When it is served** all of that is checked again on the open file itself (`O_NOFOLLOW`, `fstat`, `F_GETPATH`), so a file or folder swapped
    after it was listed is refused, and a text is sent from the bytes that were checked.
  - **Headers**: HTML has a note's sandbox (no cookie, no `/api`), and only the one file: what it links to beside it doesn't load. Everything else but a PDF
    has `sandbox; default-src 'none'`, so an SVG runs no script. `nosniff` as everywhere. The service worker keeps none of it.
  - **Thumbnails** (`thumbs.py`, `/api/agent-files/thumb`, in a web page's card) load though nobody opened the file, so they may do less. The checks are those for
    opening it, and it must be HTML of at most 4 MB, not in Documents, Desktop or Downloads. The CSP is `sandbox` with nothing allowed (no script, form, popup or navigation, no
    cookie) and `default-src 'none'`: only styles, pictures and fonts inside the file. A CSP doesn't stop a `<link>` from opening a connection
    (`preconnect`) or `http-equiv` from refreshing to another page, so both are taken out of the bytes. A note's goes on to its pass (below) with `?thumb=1`, and may also load
    pictures, styles and fonts from this site, as that pass allows.
  - **Previews** (`previews.py`, `/api/agent-files/preview`, on the Artifacts tab) load by themselves too. The checks are those for opening the file, and it must not be in Documents,
    Desktop or Downloads; a text or web page is at most 4 MB and is read whole for secrets before its start is sent. Pictures and PDFs (at most 40 MB) go through macOS's `sips` in a
    process of its own, from a private copy, and only the JPEG it makes is sent; an SVG (at most 512 KB) is sent as it is, for an `<img>`, where it runs and loads nothing. The page puts a Markdown preview
    through DOMPurify with a short list of tags and no links, pictures, styles or addresses. `/api/preview` is the same for the notes folder, by the rules under Paths; the service worker keeps
    the notes' ones and none of the others. HTML is never in an answer, only its title and whether it has a thumbnail.
  - **Other devices** get the same list. The `notes` `agent_files_everywhere` setting (Settings, Companion and phone) off, anything outside the notes folder is a 403 but from
    the Mac itself. It is read for each request; a value that isn't `true` is off, and only the Mac can change it.
  - **3D models** (`.stl`), like pictures, PDFs and audio, are sent without being read for secrets, up to 300 MB. They are only ever sent as a download; the page's
    own script reads the numbers in them and draws those, so nothing in one is shown as text or run.
  - **Known limits**: an agent that is tricked into naming an ordinary file puts it on the list, for whoever has the token. A secret in plain words, in a
    picture or in an ordinary-looking file isn't recognised. Nothing in Documents, Desktop or Downloads is read before it is opened (macOS may then ask),
    so one that holds a key can be listed, and is refused when opened.
- **The camera page** (`ar/`, `/ar` and `/api/ar/...`): behind the token, and a POST also needs `X-Notes-Viewer: 1`; both are checked before a body is read (JSON of at most
  16 KB). **Whoever has the token can use the panels' controls and change what guests may do.** A QR code only gives an id, and only when it is exactly our
  address; any other code's text is shown and never opened.
  - **Actions** are looked up on the server: a role, a code, one of that panel's own things (by a key that works on no other panel) and one of the services in
    `house.CALLS`. There is no other way to Home Assistant, and its token is never in an answer.
  - **Locks**: lock and unlock only, never open (unlatch), for the owner, and only for a lock that its panel in `panels.json` names under `unlock`, which no page can add. An unlock takes two
    requests: `POST /api/ar/unlock` gives a random word, and `/api/ar/act` takes it once, within 8 seconds, for that lock on that panel. Both need the token and `X-Notes-Viewer: 1`, so
    another site can't send them. The lock's state has to be fresh and right for it. Each request is logged, without the word. **Whoever holds the token, from wherever the site is reached, can unlock the door.**
  - **No camera frame leaves the phone**, on this site or the guest one: the codes are found on the phone, only their ids are sent, and no route takes a picture.
    `POST /api/ar/camera` puts how the frames come (sizes, angles, the browser's name) in the site's log, as numbers and short names.
- **The guest site** (`ar/guest.py`) is not a part of the companion site: its own listener, https with its own certificate, on one LAN address of this Mac, off by default.
  **Anyone on the home network who has seen a code can use what guests may**: that is its purpose. Never proxy or forward it.
  - Before TLS: only clients of `subnets`, and none of `refuse` (the machine with the public proxy and the VPN, whose clients would seem to be at home). A proxy on this Mac
    comes from 127.0.0.1, which isn't in `subnets`.
  - Each request: both switches on, no forwarding header, the exact Host, a rate limit by address. A POST: the exact Origin, JSON, at most 1 KB.
  - It serves the page, its files, the state of named codes and their actions. No list, no notes, no picture upload, no owner's script, no cookie. A code that doesn't exist, is
    off or is hidden from guests gets the same answer. Ids have 59 random bits, and misses are limited.
  - A guest never sees a panel with a lock on it, and lock, unlock and open are refused before anything is looked up, whatever the settings file says.
  - Roles are in `ar/store.py` (`ROLES`), with what each can never have, whatever the settings file says. A panel that says nothing about guests is hidden from them.
  - **Known limits**: a code's id can be photographed and used later from the home network; replace it in Set up. Phones on the home network aren't told apart. The Owner link
    names the companion site's address.
- **Paths** in the notes folder are resolved after symlinks and must stay inside the notes folder. A component that starts with a dot is
  refused.
- **The Mac's window** (`window_links.py`) opens a link to another site in the browser only when it was clicked, and only web and mail addresses: an HTML
  note can't open one by itself. The site's public address is on the page (`data-site`), which only a request with the token gets.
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
