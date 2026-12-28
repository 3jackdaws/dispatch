"""Enrolled voices: once a prompt has started, speech in a voice that isn't enrolled doesn't keep it open (speaker.py).

  dispatch voices                            the enrolled voices, the settings and the check's latency
  dispatch voices enroll <name> [-e Office] [-s 12]
                                             record a voice: talk normally after the chime until the second one
  dispatch voices enroll <name> --wake [-n 5]
                                             record the wake word: say it n times, pausing between, until the chime
  dispatch voices test [-e Office] [-s 4] [--wake]
                                             say something (or the wake word): whose voice it matches, and how closely
  dispatch voices remove <name> [<id>]       forget a voice, or one of its enrollments (the ids `dispatch voices` shows)

Stdlib only (the service's API through schedule.call); bin/dispatch runs it with the system Python.
"""
import argparse
import os
import sys
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from dispatch.schedule import _error, call  # noqa: E402

SAY = ("Talk normally, as you would to Dispatch, about anything: what you did today, or read something out. "
       "Pauses don't count.")


def ok(status, body):
    if status == 404 and body.get("detail") == "Not Found":
        sys.exit("dispatch: the running service has no voices yet: rebuild it (make app in Dispatch's folder)")
    if not 200 <= status < 300:
        sys.exit(f"dispatch: {_error(body)}")
    return body


def describe(v):
    lat = v.get("latency")
    lines = [f"voice check: {'on' if v['check'] else 'off'}, threshold {v['threshold']}, "
             f"wake phrase {'must be' if v['wake'] else 'need not be'} in an enrolled voice "
             f"(wake-word threshold {v.get('wake_threshold')})"]
    if v.get("ready") and not v.get("loaded"):
        lines.append("the speaker model didn't load: prompts end on silence alone")
    elif lat:
        lines.append(f"a check takes {lat['median_ms']} ms (95%: {lat['p95_ms']} ms, over {lat['n']})")
    for x in v["voices"]:
        lines.append(f"  {x['name']}: {x.get('seconds') or '?'} s recorded, {x['samples']} sample(s)")
        for e in x.get("enrollments") or []:
            added = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["added"])) if e.get("added") else "?"
            where = " on " + " / ".join(w for w in (e.get("endpoint"), e.get("mic")) if w) if e.get("endpoint") else ""
            fit = "" if e.get("fit") is None else f", matches the others {e['fit']}"
            kind = "wake word, " if e.get("kind") == "wake" else ""
            lines.append(f"    {e['id']}. {added}{where}: {kind}{e.get('seconds') or '?'} s, {e['samples']} sample(s){fit}")
            if e.get("text"):
                lines.append(f"       \"{e['text']}\"")
    if not v["voices"]:
        lines.append("  no voice enrolled: the check is off until one is (dispatch voices enroll <name>)")
    return "\n".join(lines)


def enroll(name, endpoint, seconds, poll=1.0, out=print, wake=0):
    """wake: record the wake word that many times instead of `seconds` of speech."""
    body = {"name": name, "seconds": seconds, **({"kind": "wake", "count": wake} if wake else {})}
    if endpoint:
        body["endpoint"] = endpoint
    e = ok(*call("POST", "/v1/voices/enroll", body))["enrollment"]
    if wake:
        out(f"Recording {e['name']}'s wake word on {e['endpoint']}: after the chime, say it {wake} times as you would to "
            "wake Dispatch, with a second's pause after each, until the second chime.")
    else:
        out(f"Recording {e['name']} on {e['endpoint']}: after the chime, {SAY} About {seconds:g} s of speech, until "
            "the second chime.")
    e = wait(poll)
    if e.get("state") != "done":
        sys.exit(f"dispatch: enrolling {name} failed: {e.get('error')}")
    out(f"Enrolled {e['name']}{'’s wake word' if wake else ''}: {e['heard']} s of speech, {e['samples']} sample(s).")
    if e.get("text"):
        out(f"Heard: \"{e['text']}\"")
    return 0


def wait(poll):
    """The latest enrollment once it's no longer recording; Ctrl-C cancels it."""
    try:
        while True:
            time.sleep(poll)
            e = ok(*call("GET", "/v1/voices"))["enrollment"] or {}
            if e.get("state") != "recording":
                return e
    except KeyboardInterrupt:
        call("POST", "/v1/voices/enroll/cancel", {})
        sys.exit("cancelled")


def test(endpoint, seconds, poll=1.0, out=print, wake=False):
    body = {"seconds": seconds, **({"endpoint": endpoint} if endpoint else {}), **({"kind": "wake"} if wake else {})}
    e = ok(*call("POST", "/v1/voices/test", body))["enrollment"]
    out(f"Listening on {e['endpoint']}: after the chime, " + ("say the wake word once, then pause." if wake else
                                                             f"say something ({seconds:g} s of speech), until the "
                                                             "second chime."))
    e = wait(poll)
    if e.get("state") != "done":
        sys.exit(f"dispatch: trying the voice failed: {e.get('error')}")
    verdict = "an enrolled voice" if e.get("enrolled") else "not an enrolled voice (it would be left out of a prompt)"
    by = " (by the wake-word samples)" if e.get("kind") == "wake" else ""
    limit = f", threshold {e['threshold']}" if e.get("threshold") is not None else ""
    out(f"Heard: \"{e.get('text') or ''}\"\nClosest: {e.get('voice')}, similarity {e.get('score')}{by}{limit}: "
        f"{verdict}.")
    return 0


def cli(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["enroll"]:
        p = argparse.ArgumentParser(prog="dispatch voices enroll", description="Record a voice to enroll (or add to "
                                    "one): speech in other voices doesn't keep a prompt open.")
        p.add_argument("name")
        p.add_argument("--endpoint", "-e", help="the endpoint (room) whose microphone records (default: the first)")
        p.add_argument("--seconds", "-s", type=float, default=12, help="seconds of speech to record, 5 to 30 (12)")
        p.add_argument("--wake", action="store_true", help="record the wake word instead, said --times times")
        p.add_argument("--times", "-n", type=int, default=5, help="with --wake: how many times to say it, 3 to 10 (5)")
        a = p.parse_args(argv[1:])
        return enroll(a.name, a.endpoint, a.seconds, wake=a.times if a.wake else 0)
    if argv[:1] in (["test"], ["try"]):
        p = argparse.ArgumentParser(prog="dispatch voices test", description="Say something: whose enrolled voice it "
                                    "matches, and how closely. Enrolls nothing.")
        p.add_argument("--endpoint", "-e", help="the endpoint (room) whose microphone listens (default: the first)")
        p.add_argument("--seconds", "-s", type=float, default=4, help="seconds of speech, 2 to 30 (4)")
        p.add_argument("--wake", action="store_true", help="say the wake word once: judged as wake phrases are")
        a = p.parse_args(argv[1:])
        return test(a.endpoint, a.seconds, wake=a.wake)
    if argv[:1] in (["remove"], ["rm"], ["forget"]):
        p = argparse.ArgumentParser(prog="dispatch voices remove", description="Forget an enrolled voice, or one of "
                                    "its enrollments.")
        p.add_argument("name")
        p.add_argument("enrollment", nargs="?", help="the enrollment's id (dispatch voices lists them)")
        a = p.parse_args(argv[1:])
        path = f"/v1/voices/{urllib.parse.quote(a.name, safe='')}"
        if a.enrollment:
            path += f"/enrollments/{urllib.parse.quote(a.enrollment, safe='')}"
        ok(*call("DELETE", path))
        print(f"forgot {a.name}'s enrollment {a.enrollment}" if a.enrollment else f"forgot {a.name}")
        return 0
    p = argparse.ArgumentParser(prog="dispatch voices", description="The enrolled voices (enroll, remove: see -h).")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    v = ok(*call("GET", "/v1/voices"))
    if a.json:
        import json
        print(json.dumps(v, indent=2))
    else:
        print(describe(v))
    return 0


if __name__ == "__main__":
    sys.exit(cli())
