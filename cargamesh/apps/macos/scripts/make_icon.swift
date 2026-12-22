// Renders the CargaMesh CRM app icon (1024×1024, macOS template: 824 pt rounded square + shadow) and every size
// the asset catalog needs. Run: `make macos-icon` (or `swift scripts/make_icon.swift <AppIcon.appiconset dir>`).
// Drawn with plain paths — no SF Symbols (their license excludes app icons).
import AppKit

let S: CGFloat = 1024

func color(_ hex: UInt32, _ a: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
            blue: CGFloat(hex & 0xFF) / 255, alpha: a)
}

func poly(_ ctx: CGContext, _ pts: [CGPoint], _ fill: CGColor) {
    ctx.beginPath()
    ctx.addLines(between: pts)
    ctx.closePath()
    ctx.setFillColor(fill)
    ctx.fillPath()
}

func render() -> CGImage {
    let ctx = CGContext(data: nil, width: Int(S), height: Int(S), bitsPerComponent: 8, bytesPerRow: 0,
                        space: CGColorSpace(name: CGColorSpace.sRGB)!,
                        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.setAllowsAntialiasing(true)
    ctx.interpolationQuality = .high

    // Base: rounded square with the standard macOS drop shadow.
    let body = CGRect(x: 100, y: 100, width: 824, height: 824)
    let shape = CGPath(roundedRect: body, cornerWidth: 185, cornerHeight: 185, transform: nil)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 28, color: color(0x000000, 0.35))
    ctx.addPath(shape)
    ctx.setFillColor(color(0x0B3D91))
    ctx.fillPath()
    ctx.restoreGState()

    // Sky → Caribbean sea gradient.
    ctx.saveGState()
    ctx.addPath(shape)
    ctx.clip()
    let grad = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB)!,
                          colors: [color(0x0A2F7A), color(0x0E6BA8), color(0x12B5B0)] as CFArray,
                          locations: [0, 0.55, 1])!
    ctx.drawLinearGradient(grad, start: CGPoint(x: 160, y: 924), end: CGPoint(x: 864, y: 100), options: [])
    // soft top highlight
    let hl = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB)!,
                        colors: [color(0xFFFFFF, 0.18), color(0xFFFFFF, 0)] as CFArray, locations: [0, 1])!
    ctx.drawLinearGradient(hl, start: CGPoint(x: 512, y: 924), end: CGPoint(x: 512, y: 620), options: [])

    // Flight route: dashed arc from Miami (origin dot) toward the package.
    let start = CGPoint(x: 220, y: 690), end = CGPoint(x: 735, y: 745)
    ctx.beginPath()
    ctx.move(to: start)
    ctx.addQuadCurve(to: end, control: CGPoint(x: 420, y: 905))
    ctx.setStrokeColor(color(0xFFFFFF, 0.85))
    ctx.setLineWidth(14)
    ctx.setLineCap(.round)
    ctx.setLineDash(phase: 0, lengths: [2, 34])
    ctx.strokePath()
    ctx.setLineDash(phase: 0, lengths: [])
    ctx.setFillColor(color(0xFFFFFF))
    ctx.fillEllipse(in: CGRect(x: start.x - 26, y: start.y - 26, width: 52, height: 52))
    ctx.setFillColor(color(0x12B5B0))
    ctx.fillEllipse(in: CGRect(x: start.x - 11, y: start.y - 11, width: 22, height: 22))

    // Airplane at the end of the route, heading down-right toward the box.
    ctx.saveGState()
    ctx.translateBy(x: end.x + 10, y: end.y - 4)
    ctx.rotate(by: -0.42)
    ctx.scaleBy(x: 1.15, y: 1.15)
    ctx.setShadow(offset: CGSize(width: 0, height: -4), blur: 10, color: color(0x000000, 0.25))
    let white = color(0xFFFFFF)
    ctx.addPath(CGPath(roundedRect: CGRect(x: -72, y: -12, width: 150, height: 24), cornerWidth: 12, cornerHeight: 12, transform: nil))
    ctx.setFillColor(white)
    ctx.fillPath()
    for s: CGFloat in [1, -1] {
        poly(ctx, [CGPoint(x: 22, y: 6 * s), CGPoint(x: -22, y: 74 * s), CGPoint(x: -44, y: 74 * s), CGPoint(x: -18, y: 6 * s)], white)
        poly(ctx, [CGPoint(x: -50, y: 6 * s), CGPoint(x: -70, y: 34 * s), CGPoint(x: -84, y: 34 * s), CGPoint(x: -72, y: 6 * s)], white)
    }
    ctx.restoreGState()

    // Isometric shipping box.
    let A = CGPoint(x: 512, y: 640), B = CGPoint(x: 752, y: 520), C = CGPoint(x: 512, y: 400), D = CGPoint(x: 272, y: 520)
    let drop: CGFloat = 235
    let Cb = CGPoint(x: C.x, y: C.y - drop), Db = CGPoint(x: D.x, y: D.y - drop), Bb = CGPoint(x: B.x, y: B.y - drop)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -14), blur: 30, color: color(0x03204F, 0.45))
    poly(ctx, [A, B, Bb, Cb, Db, D], color(0xC27A2C))
    ctx.restoreGState()
    poly(ctx, [D, C, Cb, Db], color(0xE29A45))   // left face (lit)
    poly(ctx, [C, B, Bb, Cb], color(0xB86E24))   // right face (shade)
    poly(ctx, [A, B, C, D], color(0xF7C980))     // top
    // packing tape across the top and down the left face
    func mix(_ p: CGPoint, _ q: CGPoint, _ t: CGFloat) -> CGPoint { CGPoint(x: p.x + (q.x - p.x) * t, y: p.y + (q.y - p.y) * t) }
    let w: CGFloat = 0.11
    poly(ctx, [mix(D, A, 0.5 - w), mix(C, B, 0.5 - w), mix(C, B, 0.5 + w), mix(D, A, 0.5 + w)], color(0xFBE3B5))
    poly(ctx, [mix(D, C, 0.5 - w), mix(D, C, 0.5 + w), mix(Db, Cb, 0.5 + w), mix(Db, Cb, 0.5 - w)], color(0xF3C27A))
    // edge highlight
    ctx.beginPath()
    ctx.addLines(between: [D, C, B])
    ctx.setStrokeColor(color(0xFFFFFF, 0.35))
    ctx.setLineWidth(4)
    ctx.setLineJoin(.round)
    ctx.strokePath()
    // shipping label on the right face
    let lbl = [mix(mix(C, Cb, 0.30), mix(B, Bb, 0.30), 0.22), mix(mix(C, Cb, 0.30), mix(B, Bb, 0.30), 0.72),
               mix(mix(C, Cb, 0.72), mix(B, Bb, 0.72), 0.72), mix(mix(C, Cb, 0.72), mix(B, Bb, 0.72), 0.22)]
    poly(ctx, lbl, color(0xFFFFFF, 0.92))
    for k in 0..<3 {
        let t = 0.42 + CGFloat(k) * 0.1
        ctx.beginPath()
        ctx.move(to: mix(mix(C, Cb, t), mix(B, Bb, t), 0.30))
        ctx.addLine(to: mix(mix(C, Cb, t), mix(B, Bb, t), k == 0 ? 0.64 : 0.54))
        ctx.setStrokeColor(color(0x0E6BA8, 0.85))
        ctx.setLineWidth(7)
        ctx.strokePath()
    }
    ctx.restoreGState()
    return ctx.makeImage()!
}

func write(_ image: CGImage, size: Int, to url: URL) {
    let ctx = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0,
                        space: CGColorSpace(name: CGColorSpace.sRGB)!,
                        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.interpolationQuality = .high
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: size, height: size))
    let rep = NSBitmapImageRep(cgImage: ctx.makeImage()!)
    try! rep.representation(using: .png, properties: [:])!.write(to: url)
}

let dir = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "AppIcon.appiconset")
try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
let master = render()
var images: [[String: String]] = []
for pt in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let name = "icon_\(pt)x\(pt)\(scale == 2 ? "@2x" : "").png"
        write(master, size: pt * scale, to: dir.appendingPathComponent(name))
        images.append(["idiom": "mac", "size": "\(pt)x\(pt)", "scale": "\(scale)x", "filename": name])
    }
}
let contents: [String: Any] = ["images": images, "info": ["author": "xcode", "version": 1]]
try JSONSerialization.data(withJSONObject: contents, options: [.prettyPrinted, .sortedKeys])
    .write(to: dir.appendingPathComponent("Contents.json"))
print("wrote \(images.count) icon sizes to \(dir.path)")
