// Draws the app icon in every size of the asset catalog: swift scripts/make_icon.swift <AppIcon.appiconset>
// Plain paths only (the license of SF Symbols does not allow app icons).
import AppKit

func color(_ hex: UInt32, _ a: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat((hex >> 16) & 255) / 255, green: CGFloat((hex >> 8) & 255) / 255, blue: CGFloat(hex & 255) / 255, alpha: a)
}

func draw(_ size: Int) -> CGImage {
    let space = CGColorSpace(name: CGColorSpace.sRGB)!
    let c = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    c.scaleBy(x: CGFloat(size) / 1024, y: CGFloat(size) / 1024)
    func box(_ r: CGRect, _ radius: CGFloat, _ fill: CGColor) {
        c.addPath(CGPath(roundedRect: r, cornerWidth: radius, cornerHeight: radius, transform: nil))
        c.setFillColor(fill)
        c.fillPath()
    }
    let body = CGRect(x: 100, y: 100, width: 824, height: 824)
    c.saveGState()
    c.setShadow(offset: CGSize(width: 0, height: -10), blur: 28, color: color(0, 0.35))
    box(body, 185, color(0x2B2F77))
    c.restoreGState()
    c.saveGState()
    c.addPath(CGPath(roundedRect: body, cornerWidth: 185, cornerHeight: 185, transform: nil))
    c.clip()
    let g = CGGradient(colorsSpace: space, colors: [color(0x4B4FC4), color(0x232661)] as CFArray, locations: [0, 1])!
    c.drawLinearGradient(g, start: CGPoint(x: 512, y: 924), end: CGPoint(x: 512, y: 100), options: [])
    c.restoreGState()
    // Three board columns; the last card is done.
    for (i, cards) in [[0.55, 0.55, 0.55], [0.75, 0.75], [1.0]].enumerated() {
        let x = 212 + CGFloat(i) * 208
        for (j, alpha) in cards.enumerated() {
            box(CGRect(x: x, y: 640 - CGFloat(j) * 158, width: 184, height: 134), 30, color(i == 2 ? 0x34D399 : 0xFFFFFF, alpha))
        }
    }
    c.setStrokeColor(color(0xFFFFFF))
    c.setLineWidth(24)
    c.setLineCap(.round)
    c.setLineJoin(.round)
    c.addLines(between: [CGPoint(x: 678, y: 706), CGPoint(x: 709, y: 675), CGPoint(x: 766, y: 736)])
    c.strokePath()
    return c.makeImage()!
}

let out = URL(filePath: CommandLine.arguments[1])
var images: [[String: String]] = []
for pt in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let name = "icon_\(pt)@\(scale)x.png"
        let png = NSBitmapImageRep(cgImage: draw(pt * scale)).representation(using: .png, properties: [:])!
        try png.write(to: out.appending(path: name))
        images.append(["idiom": "mac", "size": "\(pt)x\(pt)", "scale": "\(scale)x", "filename": name])
    }
}
let json: [String: Any] = ["images": images, "info": ["author": "xcode", "version": 1]]
try JSONSerialization.data(withJSONObject: json, options: [.prettyPrinted, .sortedKeys]).write(to: out.appending(path: "Contents.json"))
