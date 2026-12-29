"""What was heard: the main speech model's text of a spoken prompt, and on request the backup model's of the same audio, side by
side, for the agent it went to.

A spoken prompt to Claude comes with "heard <id> · unchecked" in its hook context (pipeline.heard_tail, prompt_meta): one model
wrote it, and it can invent words from noise. When the prompt is marked or odd, or acting on it is risky, the agent asks for a
second opinion, and drops the prompt if it wasn't really said.

  dispatch heard <id>                    that prompt, and whether a second opinion can be had
  dispatch heard <id> --second           have the backup model hear its audio too, and show both
  dispatch heard [-e endpoint] [-n 5]    the latest prompts, sent or dropped by Dispatch (--all: every voice session)
  dispatch heard ignore <id> [reason]    mark it dropped by the agent (the Transcripts tab shows it)

Stdlib only (the service's API through schedule.call); bin/dispatch runs it with the system Python.
"""
import argparse
import json
import os
import sys
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from dispatch.schedule import _error, call  # noqa: E402

SECOND_SEC = 200  # longer than the service waits for the backup model (voice/speech.py, REQUEST_SEC)


def pct(agreement):
    return "unchecked" if agreement is None else f"{round(agreement * 100)}% agree"


def voices(found):
    """Each phrase's speaker match, in order: "Ian 0.52, other voice (closest Ian) 0.12, Ian 0.48 (1.2 s cut)"."""
    out = []
    for v in found:
        name = v["voice"] if v.get("enrolled") else f"other voice (closest {v['voice']})"
        out.append(f"{name} {v['score']}" + (f" ({v['cut']} s cut)" if v.get("cut") else ""))
    return ", ".join(out)


def haiku(found):
    """Claude Haiku's check of a prompt (judge.py): "first sentence false (0.41 s), whole prompt more (0.38 s)"."""
    def one(a):
        return f"{a.get('verdict') or a.get('error') or 'no answer'} ({a.get('s')} s{', too late' if a.get('late') else ''})"
    old = "" if found.get("heard_by") == "main" else " (with a second model's text)"
    return f"first sentence {one(found['sentence'])}, whole prompt {one(found['full'])}{old}"


def second(h):
    """The line about a second opinion on a prompt that has none: how to ask for one, or why it can't be had."""
    s = h.get("second") or {}
    if s.get("available"):
        return f"  second opinion: none yet. {s['model']} can hear the audio too: dispatch heard {h['id']} --second"
    return f"  second opinion: can't be had: {s['why']}" if s.get("why") else None


def describe(h):
    """One prompt as lines of text: a heading, both texts, the sentences that agree least, and what was sent."""
    names = h.get("models") or {}
    main, other = names.get("main") or "Canary", names.get("second") or "Parakeet"
    wide = max(len(main), len(other) if h.get("parakeet") is not None else 0, 8) + 2
    when = time.strftime("%a %H:%M:%S", time.localtime(h["ts"]))
    checked = "typed, no check" if h.get("typed") else "one model heard it" if not h["checked"] else \
        f"{h['checked']} of {h['parts']} phrase{'s' if h['parts'] != 1 else ''} checked"
    outcome = "dropped by Dispatch" if h.get("dropped") else h["outcome"]
    head = f"{h.get('id') or '-'}  {h['endpoint_name']}  {when}  {outcome}  {pct(h.get('agreement'))}  ({checked})"
    lines = [head, f"  {main + ':':{wide}}{h['canary'] or '(nothing)'}"]
    if h.get("parakeet") is not None:
        lines.append(f"  {other + ':':{wide}}{h['parakeet'] or '(nothing)'}")
    elif line := second(h):
        lines.append(line)
    if h.get("silent"):
        lines.append(f"  {other} heard nothing in {h['silent']} phrase{'s' if h['silent'] != 1 else ''} {main} wrote")
    for w in h.get("weak") or []:
        lines.append(f"  weak:     \"{w['canary']}\" / \"{w['parakeet']}\" ({pct(w['agreement'])})")
    if h.get("voices"):
        lines.append(f"  voices:   {voices(h['voices'])}")
    if h.get("prompt"):
        lines.append(f"  {'not sent:' if h.get('dropped') else 'sent:    '} {h['prompt']}")
    if h.get("dropped"):
        lines.append(f"  dropped:  {h['dropped']}")
    if h.get("haiku"):
        would = " -> would have dropped it" if h["haiku"].get("would_drop") and not h.get("dropped") else ""
        lines.append(f"  Haiku:    {haiku(h['haiku'])}{would}")
    if h.get("ignored"):
        lines.append(f"  ignored by the agent{': ' + h['ignored']['reason'] if h['ignored'].get('reason') else ''}")
    return "\n".join(lines)


def cli(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["ignore"]:
        p = argparse.ArgumentParser(prog="dispatch heard ignore",
                                    description="Mark a prompt as dropped: it wasn't really said.")
        p.add_argument("id")
        p.add_argument("reason", nargs="*", help="why, e.g. false wake")
        a = p.parse_args(argv[1:])
        status, body = call("POST", f"/v1/transcripts/heard/{urllib.parse.quote(a.id, safe='')}/ignore",
                            {"reason": " ".join(a.reason)})
        if not 200 <= status < 300:
            sys.exit(f"dispatch: {_error(body)}")
        print(f"ignored {a.id}")
        return 0
    p = argparse.ArgumentParser(prog="dispatch heard", description="What was heard in a spoken prompt: by its id (the "
                                "heard <id> in its context), or the latest. --second has another speech model hear it too.")
    p.add_argument("id", nargs="?", help="the prompt's id")
    p.add_argument("--second", action="store_true", help="have the backup speech model transcribe the same audio, and show both "
                   "texts (needs the id; a few seconds, up to a minute when the model has to load)")
    p.add_argument("--endpoint", "-e", help="the endpoint (room) by name or id (default: all)")
    p.add_argument("-n", "--limit", type=int, default=1, help="how many of the latest (default 1)")
    p.add_argument("--all", action="store_true", help="every voice session, not just the prompts sent or dropped")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    if a.second:
        if not a.id:
            p.error("--second needs the prompt's id")
        status, body = call("POST", f"/v1/transcripts/heard/{urllib.parse.quote(a.id, safe='')}/second", {}, timeout=SECOND_SEC)
        if status == 404 and body.get("detail") == "Not Found":
            sys.exit("dispatch: the running service can't do this yet: rebuild it (make app in Dispatch's folder)")
        if not 200 <= status < 300:
            sys.exit(f"dispatch: no second opinion: {_error(body)}")
        print(json.dumps(body, indent=2, ensure_ascii=False) if a.json else describe(body["heard"]) + (
            f"\n  note:     {body['note']}" if body.get("note") else ""))
        return 0
    q = {"limit": a.limit, "all": int(a.all)}
    if a.id:
        q["id"] = a.id
    if a.endpoint:
        q["endpoint"] = a.endpoint
    status, body = call("GET", "/v1/transcripts/heard?" + urllib.parse.urlencode(q))
    if status == 404 and body.get("detail") == "Not Found":
        sys.exit("dispatch: the running service has no heard route yet: restart it (make restart in Dispatch's folder)")
    if not 200 <= status < 300:
        sys.exit(f"dispatch: {_error(body)}")
    if a.json:
        print(json.dumps(body, indent=2, ensure_ascii=False))
        return 0
    print("\n\n".join(describe(h) for h in body["heard"]) or "nothing heard")
    return 0


if __name__ == "__main__":
    sys.exit(cli())
