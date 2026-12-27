"""Draws the Mac app icon (1024 px PNG) from app/icon/dispatch.svg, in the macOS shape: the full-bleed icon as an
824 px rounded body on Apple's grid, with a shadow under it and the glass slab's bright hairline at its edge. Run with
the project's .venv python (AppKit). QuickLook (qlmanage) renders the SVG, since it uses blur and grain; it draws on
white, so the shape and its transparent margin are drawn here.

Usage: make_icon.py OUT.png
"""
import subprocess
import sys
import tempfile
from pathlib import Path

from AppKit import (NSBezierPath, NSBitmapImageRep, NSCalibratedRGBColorSpace, NSColor, NSColorSpace, NSGraphicsContext, NSImage,
                    NSMakeRect, NSMakeSize, NSPNGFileType, NSShadow)

SVG = Path(__file__).resolve().parent / "icon" / "dispatch.svg"
SIZE = 1024
BODY = 824            # Apple's icon grid: the body, centred, with a 100 px margin for the shadow
RADIUS = 185          # the body's corner radius
GROUND = (0.06, 0.075, 0.07)


def main(out):
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["qlmanage", "-t", "-s", str(SIZE), "-o", tmp, str(SVG)], check=True, capture_output=True)
        art = NSImage.alloc().initWithContentsOfFile_(str(Path(tmp) / (SVG.name + ".png")))
    if art is None:
        raise SystemExit(f"qlmanage drew nothing for {SVG}")
    art.setSize_(NSMakeSize(SIZE, SIZE))

    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, SIZE, SIZE, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
    ).bitmapImageRepByRetaggingWithColorSpace_(NSColorSpace.sRGBColorSpace())  # sRGB, as the SVG's colours are
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    m = (SIZE - BODY) / 2
    body = NSMakeRect(m, m, BODY, BODY)
    shape = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(body, RADIUS, RADIUS)

    # the shadow, cast by the body's shape
    NSGraphicsContext.saveGraphicsState()
    shadow = NSShadow.alloc().init()
    shadow.setShadowOffset_((0, -12))
    shadow.setShadowBlurRadius_(28)
    shadow.setShadowColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(0, 0, 0, 0.35))
    shadow.set()
    NSColor.colorWithSRGBRed_green_blue_alpha_(*GROUND, 1).set()
    shape.fill()
    NSGraphicsContext.restoreGraphicsState()

    # the icon, clipped to the body
    NSGraphicsContext.saveGraphicsState()
    shape.addClip()
    art.drawInRect_fromRect_operation_fraction_(body, NSMakeRect(0, 0, 0, 0), 2, 1.0)
    NSGraphicsContext.restoreGraphicsState()

    # the slab's bright hairline, just inside the edge
    inset = 3.5
    rim = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(m + inset, m + inset, BODY - 2 * inset, BODY - 2 * inset), RADIUS - inset, RADIUS - inset)
    rim.setLineWidth_(6.5)
    NSColor.colorWithSRGBRed_green_blue_alpha_(1, 1, 1, 0.24).set()
    rim.stroke()

    NSGraphicsContext.restoreGraphicsState()
    data = rep.representationUsingType_properties_(NSPNGFileType, None)
    data.writeToFile_atomically_(out, True)


if __name__ == "__main__":
    main(sys.argv[1])
