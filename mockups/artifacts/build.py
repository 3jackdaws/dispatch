"""Puts src/ together: a.html, b.html, c.html (each one file, nothing loaded) and index.html with all three in it.
   /tmp/pw/bin/python mockups/artifacts/build.py --shots   also takes the screenshots (Playwright's own Chromium)."""
import json, sys
from pathlib import Path
H = Path(__file__).resolve().parent
S = H / "src"
r = lambda n: (S / n).read_text()
NAMES = {"a": "Switch", "b": "Board", "c": "Timeline"}
SIZES = {"phone": (402, 874), "fold": (951, 640), "desktop": (1440, 900)}
pages = {}
for k, name in NAMES.items():
    pages[k] = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                f'<title>Artifacts {k.upper()}: {name}</title><style>{r("common.css")}{r(k + ".css")}</style></head><body><script>{r("common.js")}{r(k + ".js")}</script></body></html>')
    (H / f"{k}.html").write_text(pages[k])
(H / "index.html").write_text(r("index.html").replace("/*PAGES*/", json.dumps(pages, ensure_ascii=False).replace("</", "<\\/")))
if "--shots" in sys.argv:
    from playwright.sync_api import sync_playwright
    out = H / "shots"; out.mkdir(exist_ok=True)
    jobs = [(k, "", "") for k in NAMES] + [("a", "schedule", "&part=sched"), ("c", "folders", "&filter=folders")]
    with sync_playwright() as p:
        b = p.chromium.launch()
        for size, (w, h) in SIZES.items():
            for theme in ("light", "dark"):
                for k, tag, q in jobs:
                    pg = b.new_page(viewport={"width": w, "height": h}, device_scale_factor=2 if size != "desktop" else 1.5)
                    pg.on("pageerror", lambda e, k=k: print("ERROR", k, e))
                    pg.goto(f"file://{H}/{k}.html?theme={theme}{q}")
                    pg.screenshot(path=out / f"{k}{'-' + tag if tag else ''}-{size}-{theme}.png")
                    o = pg.evaluate("document.documentElement.scrollWidth - innerWidth")
                    if o > 0: print("sideways", k, size, o)
                    pg.close()
        for w, h, t, th in ((1680, 1100, "index-wide", "light"), (1680, 1100, "index-wide-dark", "dark"), (402, 874, "index-phone", "light")):
            pg = b.new_page(viewport={"width": w, "height": h}, color_scheme=th)
            pg.on("pageerror", lambda e: print("ERROR index", e))
            pg.goto(f"file://{H}/index.html"); pg.wait_for_timeout(1200)
            pg.screenshot(path=out / f"{t}.png", full_page=True)
            pg.close()
        b.close()
