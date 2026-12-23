"""Draws the app icon (1024 px PNG): a waveform on a blue gradient. Run with the project's .venv python (AppKit).

Usage: make_icon.py OUT.png
"""
import sys

from AppKit import (NSBitmapImageRep, NSCalibratedRGBColorSpace, NSColor, NSGradient, NSGraphicsContext, NSImage,
                    NSImageSymbolConfiguration, NSMakeRect, NSPNGFileType, NSBezierPath)

SIZE = 1024


def main(out):
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, SIZE, SIZE, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0)
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    rect = NSMakeRect(0, 0, SIZE, SIZE)
    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 230, 230).addClip()
    NSGradient.alloc().initWithStartingColor_endingColor_(
        NSColor.colorWithSRGBRed_green_blue_alpha_(0.12, 0.42, 0.95, 1),
        NSColor.colorWithSRGBRed_green_blue_alpha_(0.45, 0.18, 0.85, 1)).drawInRect_angle_(rect, -60)
    symbol = NSImage.imageWithSystemSymbolName_accessibilityDescription_("waveform", None)
    if symbol is not None:
        cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_scale_(560, 0.3, 3)
        cfg = cfg.configurationByApplyingConfiguration_(
            NSImageSymbolConfiguration.configurationWithPaletteColors_([NSColor.whiteColor()]))
        img = symbol.imageWithSymbolConfiguration_(cfg)
        w, h = img.size().width, img.size().height
        img.drawInRect_fromRect_operation_fraction_(NSMakeRect((SIZE - w) / 2, (SIZE - h) / 2, w, h),
                                                    NSMakeRect(0, 0, 0, 0), 2, 1.0)
    NSGraphicsContext.restoreGraphicsState()
    data = rep.representationUsingType_properties_(NSPNGFileType, None)
    data.writeToFile_atomically_(out, True)


if __name__ == "__main__":
    main(sys.argv[1])
