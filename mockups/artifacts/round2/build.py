"""Puts round one's ../src/common.* and round two's src/ together: d, e, f, g.html (each one file, nothing loaded) and index.html.
   /tmp/pw/bin/python mockups/artifacts/round2/build.py --shots   also takes the screenshots (Playwright's own Chromium)."""
import json, sys
from pathlib import Path
H = Path(__file__).resolve().parent
S, ONE = H / "src", H.parent / "src"
r = lambda n: (S / n).read_text()
NAMES = {"d": "Gallery", "e": "Filmstrip", "f": "Scroll", "g": "Folders"}
SIZES = {"phone": (402, 874), "fold": (951, 640), "desktop": (1440, 900)}
pages = {}
for k, name in NAMES.items():
    css = (ONE / "common.css").read_text() + r("kit.css") + r(k + ".css")
    js = (ONE / "common.js").read_text() + r("kit.js") + r(k + ".js")
    pages[k] = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                f'<title>Artifacts {k.upper()}: {name}</title><style>{css}</style></head><body><script>{js}</script></body></html>')
    (H / f"{k}.html").write_text(pages[k])
(H / "index.html").write_text(r("index.html").replace("/*PAGES*/", json.dumps(pages, ensure_ascii=False).replace("</", "<\\/")))
if "--shots" in sys.argv:
    from playwright.sync_api import sync_playwright
    out = H / "shots"; out.mkdir(exist_ok=True)
    jobs = [(k, "", "") for k in NAMES] + [(k, "open", "&open=ragu") for k in NAMES] + [("d", "schedule", "&part=sched"), ("g", "folder", "&fol=garden"), ("f", "list", "&sheet=1")]
    with sync_playwright() as p:
        b = p.chromium.launch()
        for size, (w, h) in SIZES.items():
            for theme in ("light", "dark"):
                for k, tag, q in jobs:
                    if tag == "list" and size != "phone": continue
                    pg = b.new_page(viewport={"width": w, "height": h}, device_scale_factor=2 if size != "desktop" else 1.5)
                    pg.on("pageerror", lambda e, k=k: print("ERROR", k, e))
                    pg.goto(f"file://{H}/{k}.html?fast=1&theme={theme}{q}"); pg.wait_for_timeout(450)
                    pg.screenshot(path=out / f"{k}{'-' + tag if tag else ''}-{size}-{theme}.png")
                    o = pg.evaluate("document.documentElement.scrollWidth - innerWidth")
                    if o > 0: print("sideways", k, size, o)
                    pg.close()
        for w, h, t, th in ((1900, 2050, "index-wide", "light"), (1900, 2050, "index-wide-dark", "dark"), (402, 4400, "index-phone", "light")):
            pg = b.new_page(viewport={"width": w, "height": h}, color_scheme=th)
            pg.on("pageerror", lambda e: print("ERROR index", e))
            pg.goto(f"file://{H}/index.html"); pg.wait_for_timeout(1500)
            pg.screenshot(path=out / f"{t}.png", full_page=True)
            pg.close()
        b.close()
