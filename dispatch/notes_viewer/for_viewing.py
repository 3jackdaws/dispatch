"""Which of the files the agents work on are shown on the Artifacts tab: those an agent made for the user to look at. Rules on
what the transcripts tell (agent_files.py) and on the file's path; no model. It decides nothing about what may be opened.

A file from outside the notes folder is shown when
- an agent made it, not only changed it (agent_files.to_look_at has how that is known),
- an agent pointed to it in a reply: named it, or linked to its page on the companion site,
- it is of a kind one looks at: a web page, a PDF, a picture, a 3D model, audio, a document or a table, and
- its name and folders don't say that it is a part of a project, a test or a screenshot (`is_part`).
Of what belongs together one entry is enough (`sets`): the index page for the pages and all else in its folder and below, and a
report for the pictures and sounds there.
"""
import os
import re

WORDS = re.compile(r"[a-z]+|\d+")
LOOKED_AT = {"html", "pdf", "image", "model", "audio", "markdown"}
TEXTS = {".txt", ".rtf", ".csv", ".tsv"}  # of the text kind, what isn't code or configuration

# folders with a project's own pages, documents and material, and with what tests and builds leave
PROJECT_DIRS = {"static", "public", "src", "lib", "app", "www", "dist", "build", "out", "target", "assets", "icons", "templates", "template",
                "partials", "components", "docs", "doc", "skills", "scripts", "test", "tests", "__tests__", "spec", "fixtures", "testdata", "e2e",
                "coverage", "htmlcov"}
PROJECT_NAMES = re.compile(r"^(skill|claude|agents|memory|changelog|changes|contributing|code_of_conduct|security|license|licence|notice|authors|"
                           r"requirements.*|constraints|robots|cmakelists)\.\w+$|^(test|debug)[._-]|[._-](test|spec|log)\.\w+$", re.I)
README = re.compile(r"^readme\b", re.I)
SHOTS = {"shot", "shots", "screenshot", "screenshots"}  # a word of a picture's name or of one of its folders
INDEX = re.compile(r"^index\.html?$", re.I)
LATER_S = 3600  # what was made this long after an index or a report was last written isn't a part of it


def _words(name):
    return set(WORDS.findall(name.lower()))


def is_part(rel: str, kind: str, in_project=lambda: False) -> bool:
    """Whether the file at rel (from the home folder) is a project's own, a test's or a screenshot, or of no kind one looks at.
    in_project: whether it is in a git repository, asked for a README only: elsewhere that is often the report itself."""
    *folders, name = rel.split("/")
    if kind not in LOOKED_AT and not (kind == "text" and os.path.splitext(name)[1].lower() in TEXTS):
        return True
    if PROJECT_DIRS.intersection(f.lower() for f in folders) or PROJECT_NAMES.search(name):
        return True
    if kind == "image" and any(SHOTS & _words(p) for p in (*folders, name)):
        return True
    return bool(README.match(name)) and in_project()


def sets(entries) -> list:
    """entries without the parts of another: [{real, path, kind, at, mtime, born, pointed}], newest first; only those pointed to, and
    an index that stands for one that was. A folder right in the home folder, such as ~/Desktop, is no set."""
    def holds(lead, e):
        folder = os.path.dirname(lead["path"])
        return lead is not e and "/" in folder and e["path"].startswith(folder + "/") and e["born"] <= lead["mtime"] + LATER_S

    def nearest(leads, e):
        return max((x for x in leads if holds(x, e)), key=lambda x: x["path"].count("/"), default=None)

    indexes = [e for e in entries if INDEX.match(e["name"])]
    shown = {}
    for e in entries:
        if e["pointed"]:
            lead = e if INDEX.match(e["name"]) else nearest(indexes, e) or e
            old = shown.get(lead["real"])
            shown[lead["real"]] = {**lead, "at": max(lead["at"], e["at"], old["at"] if old else 0)}
    reports = [e for e in shown.values() if e["kind"] in ("html", "markdown")]
    return sorted((e for e in shown.values() if e["kind"] not in ("image", "audio") or not nearest(reports, e)), key=lambda e: -e["at"])
