"""What a prompt in a Claude Code transcript says, for the pages that show the conversation: the wrapping Claude Code
puts around pasted text taken off, and a worker's report or a scheduled request told from what the user wrote.

Dispatch pastes its prompts into the session (agent.Agent.type), and Claude Code writes pasted text into the transcript as

  <pasted_content id="9c5a">
  ...
  </pasted_content id="9c5a">

A terminal hands a long paste over in pieces of 1022 bytes, and each long piece gets a block of its own, cut anywhere, even in
a word; a short last piece comes after them as plain text. So a block that is a whole piece long goes on in what follows it,
and a shorter one is a paste's end: what follows it was pasted or typed apart.

Only read from transcripts, never written or sent. Stdlib only, like its readers (voice/agent.py, notes_viewer/agent_view.py).
"""
import re

PIECE = 1022  # bytes the terminal hands over at once
SLACK = 3  # a character cut at the end of a piece may be moved to the next one

BLOCK = re.compile(r'<pasted_content id="([^"\n]*)">\n(.*?)\n?</pasted_content(?: id="\1")?>', re.S)

# a worker's report as the supervisor pastes it into the session (work.report_text):
# [from X] [worker <id> "<title>" done|failed[ (follow-up)]] <result> (Task: ... Full result: dispatch work show <id>)
REPORT = re.compile(r'(?:\[from [^\]]*\]\s*)?\[worker ([\w-]+)(?: "(.*?)")? (done|failed)( \(follow-up\))?\]\s*(.*)', re.S)
# a scheduled request (dispatch schedule) as the agent words one for itself
SCHEDULED = re.compile(r"(?:\[from [^\]]*\]\s*)?Scheduled by ([^:\n]{1,60}):\s*(\S.*)", re.S)


def pastes(raw):
    """A prompt's text as its separate pastes and typed parts, in order, the tags gone and each paste's pieces joined."""
    raw = str(raw or "")
    out, at, goes_on = [], 0, False

    def add(text, more):
        nonlocal goes_on
        if goes_on:
            out[-1] += text
        elif text.strip():
            out.append(text)
        else:
            return
        goes_on = more

    for m in BLOCK.finditer(raw):
        between = raw[at:m.start()]
        if between.strip("\n"):  # its line breaks next to a tag are the wrapping's, two at most
            add(re.sub(r"\n{1,2}\Z", "", re.sub(r"\A\n{1,2}", "", between) if at else between), False)
        add(m[2], len(m[2].encode("utf-8", "replace")) >= PIECE - SLACK)
        at = m.end()
    rest = raw[at:]
    if rest.strip("\n"):
        add(re.sub(r"\A\n{1,2}", "", rest) if at else rest, False)
    return [p.strip() for p in out if p.strip()]


def _report(text):
    """({id, title, status ("done", "failed" or "follow-up"), result} of the report text starts with, its own text, what comes after it), or None. Its end is where it says how to see its
    full result, so words typed onto the end of it are not taken for a part of it."""
    m = REPORT.match(text)
    if not m:
        return None
    wid, title, status, follow_up, rest = m.groups()
    ends = [e.end() for e in re.finditer(r"Full result: [^\n)]*\)", rest)]
    if not ends:
        return None
    # a report can quote another one's end: the first with nothing or another report after it, else the last
    end = next((e for e in ends if not rest[e:].strip() or REPORT.match(rest[e:].lstrip())), ends[-1])
    whole, after = rest[:end], rest[end:]
    tail = whole.rfind(" (Task: ")
    return ({"id": wid, "title": title or "",
             "status": "failed" if status == "failed" else "follow-up" if follow_up else "done",
             "result": (whole[:tail] if tail >= 0 else whole).strip()},
            text[:len(text) - len(after)], after.strip())


def split(raw):
    """A prompt -> what the conversation shows of it, in order: [{"text"}], a worker's report with its "report" and a
    scheduled request with its "scheduled" ({by, request}). Mostly one; words sent together with a report are one of their own. Reports
    and scheduled requests are only looked for at the start: after the user's own words, one is a quote."""
    out, rest = [], pastes(raw)
    while rest:
        text = rest[0]
        found = _report(text)
        if found:
            report, own, after = found
            out.append({"text": own.strip(), "report": report})
            rest = ([after] if after else []) + rest[1:]
            continue
        m = SCHEDULED.match(text)
        if not m:
            break
        out.append({"text": text, "scheduled": {"by": m[1].strip(), "request": m[2].strip()}})
        rest = rest[1:]
    if rest:
        out.append({"text": "\n\n".join(rest)})
    return out


def brief(part):
    """One line for a small place, such as a title: "Worker report: Count the errors", "Scheduled request: ...", or the
    prompt's first line."""
    if part.get("report"):
        return f"Worker report: {part['report']['title'] or part['report']['id']}"
    if part.get("scheduled"):
        return "Scheduled request: " + " ".join(part["scheduled"]["request"].split())
    return part["text"].splitlines()[0]
