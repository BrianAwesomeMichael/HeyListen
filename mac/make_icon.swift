// Draws HeyListen's app icon (a teal "H" on a dark rounded square, matching the tray icon)
// as PNGs for an .iconset. Usage: swift make_icon.swift <out.iconset>
import AppKit

let out = URL(fileURLWithPath: CommandLine.arguments[1])
try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)

func draw(_ px: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let s = CGFloat(px)
    let inset = s * 0.1
    let rect = NSRect(x: inset, y: inset, width: s - 2 * inset, height: s - 2 * inset)
    NSColor(red: 0x14 / 255.0, green: 0x16 / 255.0, blue: 0x1A / 255.0, alpha: 1).setFill()
    NSBezierPath(roundedRect: rect, xRadius: rect.width * 0.225, yRadius: rect.width * 0.225).fill()
    let dot = rect.insetBy(dx: rect.width * 0.14, dy: rect.width * 0.14)
    NSColor(red: 0x5E / 255.0, green: 0xC8 / 255.0, blue: 0xB8 / 255.0, alpha: 1).setFill()
    NSBezierPath(ovalIn: dot).fill()
    let font = NSFont.systemFont(ofSize: dot.width * 0.55, weight: .bold)
    let attrs: [NSAttributedString.Key: Any] = [
        .font: font, .foregroundColor: NSColor(red: 0x0B / 255.0, green: 0x1F / 255.0, blue: 0x1C / 255.0, alpha: 1)]
    let text = NSAttributedString(string: "H", attributes: attrs)
    let size = text.size()
    text.draw(at: NSPoint(x: dot.midX - size.width / 2, y: dot.midY - size.height / 2))
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

for base in [16, 32, 128, 256, 512] {
    try! draw(base).write(to: out.appendingPathComponent("icon_\(base)x\(base).png"))
    try! draw(base * 2).write(to: out.appendingPathComponent("icon_\(base)x\(base)@2x.png"))
}
