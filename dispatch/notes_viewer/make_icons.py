"""Make the app icons as PNGs from the icon's SVG (app/icon/): python -m dispatch.notes_viewer.make_icons.

Opaque full-bleed squares (iOS and the launchers mask the corners themselves): the companion site's home-screen and favicon
icons, and the background of the Android app's adaptive icon (app/icon/glass.svg, the glass alone; its well and bars
are a vector, android/app/src/main/res/drawable/ic_launcher_foreground.xml). The SVGs use blur and grain, which
QuickLook's renderer (WebKit) draws, so they are rendered with qlmanage and scaled with sips: macOS only.
"""
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ICON = ROOT / "app" / "icon"
OUT = Path(__file__).resolve().parent / "static" / "icons"
ANDROID = ROOT / "android" / "app" / "src" / "main" / "res" / "drawable-nodpi"


def render(svg, out, size):
    """svg rendered as a size x size PNG at out (QuickLook draws it at 1024, sips scales it down)."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["qlmanage", "-t", "-s", "1024", "-o", tmp, str(svg)], check=True, capture_output=True)
        big = Path(tmp) / (svg.name + ".png")
        if not big.exists():
            raise SystemExit(f"qlmanage drew nothing for {svg}")
        subprocess.run(["sips", "-z", str(size), str(size), str(big), "--out", str(out)], check=True,
                       capture_output=True)
    print("wrote", out)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in (("icon-192.png", 192), ("icon-512.png", 512), ("apple-touch-icon.png", 180)):
        render(ICON / "dispatch.svg", OUT / name, size)
    ANDROID.mkdir(parents=True, exist_ok=True)
    # 108 dp at xxxhdpi
    render(ICON / "glass.svg", ANDROID / "ic_launcher_background.png", 432)


if __name__ == "__main__":
    main()
