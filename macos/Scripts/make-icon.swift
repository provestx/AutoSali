// 启动器、原生应用与窗口共用 AutoSali 标志。
import AppKit
import Foundation

guard CommandLine.arguments.count == 3,
  let logo = NSImage(contentsOfFile: CommandLine.arguments[2]), logo.isValid
else { fatalError("缺少 AutoSali 图标资源") }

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
    NSColor(srgbRed: 0.995, green: 0.989, blue: 0.98, alpha: 1).setFill()
    background.fill()
    context.imageInterpolation = .high
    logo.draw(in: background.bounds, from: .zero, operation: .sourceOver, fraction: 1)
    if px <= 64 {
      // 小图标补足不到一个像素的细线，保留图形的内外轮廓。
      for x in [-0.28, 0.28] {
        let shift = CGFloat(x) * 1024 / CGFloat(px)
        logo.draw(in: background.bounds.offsetBy(dx: shift, dy: 0),
          from: .zero, operation: .sourceOver, fraction: 0.85)
      }
    }
    NSColor(srgbRed: 0.27, green: 0.16, blue: 0.08, alpha: 0.12).setStroke()
    background.lineWidth = 1.5
    background.stroke()
    NSGraphicsContext.restoreGraphicsState()
    let name = "icon_\(side)x\(side)" + (scale == 2 ? "@2x" : "") + ".png"
    try bitmap.representation(using: .png, properties: [:])!.write(
      to: folder.appendingPathComponent(name))
  }
}
