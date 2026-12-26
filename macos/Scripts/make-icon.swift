// 由 AppKit 直接绘制本机应用图标，无外部图像依赖。
import AppKit
import Foundation

let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
for side in [16, 32, 128, 256, 512] {
  for scale in [1, 2] {
    let px = side * scale
    let bitmap = NSBitmapImageRep(
      bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px,
      bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
      colorSpaceName: .deviceRGB,
      bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    let context = NSGraphicsContext(bitmapImageRep: bitmap)!
    NSGraphicsContext.current = context
    context.cgContext.scaleBy(x: CGFloat(px) / 1024, y: CGFloat(px) / 1024)
    let background = NSBezierPath(
      roundedRect: NSRect(x: 78, y: 78, width: 868, height: 868), xRadius: 196, yRadius: 196)
    let dark = NSColor(srgbRed: 0.028, green: 0.094, blue: 0.145, alpha: 1)
    let light = NSColor(srgbRed: 0.07, green: 0.32, blue: 0.36, alpha: 1)
    NSGradient(starting: light, ending: dark)!.draw(in: background, angle: -65)
    let mint = NSColor(srgbRed: 0.36, green: 0.95, blue: 0.78, alpha: 1)
    let line = NSBezierPath()
    line.lineJoinStyle = .round
    line.lineCapStyle = .round
    line.lineWidth = 72
    line.move(to: NSPoint(x: 220, y: 435))
    for (x, y) in [(350, 435), (465, 715), (605, 317), (693, 505), (804, 505)] {
      line.line(to: NSPoint(x: CGFloat(x), y: CGFloat(y)))
    }
    mint.setStroke()
    line.stroke()
    NSColor.white.setFill()
    NSBezierPath(ovalIn: NSRect(x: 752, y: 453, width: 104, height: 104)).fill()
    NSGraphicsContext.restoreGraphicsState()
    let name = "icon_\(side)x\(side)" + (scale == 2 ? "@2x" : "") + ".png"
    try bitmap.representation(using: .png, properties: [:])!.write(
      to: folder.appendingPathComponent(name))
  }
}
