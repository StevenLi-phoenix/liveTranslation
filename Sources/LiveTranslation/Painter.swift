import AppKit
import CoreText
import LiveCore

/// 一段文字的原配色。译文用同样的底色和字色盖上去，看起来像原生界面。
struct Palette { var background: SIMD3<Float>, foreground: SIMD3<Float>, uniform: Bool }

enum Painter {
    static func palette(_ p: Paragraph, in f: Frame) -> Palette {
        let bounds = CGRect(origin: .zero, size: f.size), h = p.lineHeight
        return f.withPixels { px, stride in
            func at(_ x: CGFloat, _ y: CGFloat) -> SIMD3<Float> {
                let q = px + min(max(Int(y), 0), f.height - 1) * stride + min(max(Int(x), 0), f.width - 1) * 4
                return SIMD3(Float(q[2]), Float(q[1]), Float(q[0]))
            }
            func med(_ v: [SIMD3<Float>]) -> SIMD3<Float> { SIMD3(v.map(\.x).sorted()[v.count / 2], v.map(\.y).sorted()[v.count / 2], v.map(\.z).sorted()[v.count / 2]) }
            func gap(_ a: SIMD3<Float>, _ b: SIMD3<Float>) -> Float { let d = a - b; return (d * d).sum().squareRoot() }
            var ring = [SIMD3<Float>](), inner = [SIMD3<Float>]()
            for l in p.lines {
                let r = l.rect.insetBy(dx: -h * 0.15, dy: -h * 0.12).intersection(bounds)
                for i in 0..<40 { let x = r.minX + r.width * (CGFloat(i) + 0.5) / 40; ring.append(at(x, r.minY)); ring.append(at(x, r.maxY - 1)) }
                for j in 0..<14 { for i in 0..<90 { inner.append(at(l.rect.minX + l.rect.width * (CGFloat(i) + 0.5) / 90, l.rect.minY + l.rect.height * (CGFloat(j) + 0.5) / 14)) } }
            }
            let bg = med(ring), spread = ring.map { gap($0, bg) }.sorted()[ring.count * 8 / 10]
            // 与底色差距最大的一成像素就是笔画
            let ink = med(Array(inner.sorted { gap($0, bg) > gap($1, bg) }.prefix(max(8, inner.count / 14))))
            let lum = { (c: SIMD3<Float>) in (c * SIMD3(0.299, 0.587, 0.114)).sum() }
            let fg = abs(lum(ink) - lum(bg)) > 70 ? ink : (lum(bg) > 128 ? SIMD3<Float>(20, 20, 20) : SIMD3<Float>(245, 245, 245))
            return Palette(background: bg, foreground: fg, uniform: spread < 28)
        }
    }

    static func box(_ p: Paragraph) -> CGRect { p.rect.insetBy(dx: -p.lineHeight * 0.18, dy: -p.lineHeight * 0.14) }

    /// 画成一张透明图，尺寸 = box(p) × scale。
    static func image(_ text: String, _ p: Paragraph, _ c: Palette, scale: CGFloat) -> CGImage? {
        let box = box(p), w = Int((box.width * scale).rounded(.up)), h = Int((box.height * scale).rounded(.up))
        guard w > 2, h > 2, let g = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        func color(_ v: SIMD3<Float>, _ a: CGFloat) -> CGColor { CGColor(srgbRed: CGFloat(v.x) / 255, green: CGFloat(v.y) / 255, blue: CGFloat(v.z) / 255, alpha: a) }
        let full = CGRect(x: 0, y: 0, width: w, height: h), lh = p.lineHeight * scale, r = min(lh * 0.22, CGFloat(h) / 2, CGFloat(w) / 2)
        g.addPath(CGPath(roundedRect: full, cornerWidth: r, cornerHeight: r, transform: nil))
        g.setFillColor(color(c.background, c.uniform ? 1 : 0.94)); g.fillPath()

        let area = full.insetBy(dx: lh * 0.12, dy: 0)
        func setter(_ size: CGFloat) -> (CTFramesetter, CGSize) {
            let st = NSMutableParagraphStyle()
            st.alignment = p.isCentered ? .center : .left
            st.lineHeightMultiple = 1
            let s = NSAttributedString(string: text, attributes: [.font: NSFont.systemFont(ofSize: size, weight: .medium), .foregroundColor: NSColor(cgColor: color(c.foreground, 1))!, .paragraphStyle: st])
            let f = CTFramesetterCreateWithAttributedString(s)
            return (f, CTFramesetterSuggestFrameSizeWithConstraints(f, CFRange(), nil, CGSize(width: area.width, height: .greatestFiniteMagnitude), nil))
        }
        // 字号从原文行高起步往下找，直到整段放得进原来的框
        var size = lh * 0.86, fit = setter(size)
        while size > 6, fit.1.height > area.height || fit.1.width > area.width + 1 { size *= 0.94; fit = setter(size) }
        let used = min(fit.1.height + 2, area.height)
        let path = CGPath(rect: CGRect(x: area.minX, y: (CGFloat(h) - used) / 2, width: area.width, height: used), transform: nil)
        CTFrameDraw(CTFramesetterCreateFrame(fit.0, CFRange(), path, nil), g)
        return g.makeImage()
    }
}
