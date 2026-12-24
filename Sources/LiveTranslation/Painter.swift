import AppKit
import CoreText
import LiveCore
import simd

/// 一段文字的原配色。译文用同样的底色和字色盖上去，看起来像原生界面。
struct Palette { var background: SIMD3<Float>, foreground: SIMD3<Float>, weight = NSFont.Weight.medium
    /// 从左到右几段的底色。游戏界面多是渐变，整块纯色会很显眼。
    var shades: [SIMD3<Float>] = []
}

enum Painter {
    static func palette(_ p: Paragraph, in f: Frame) -> Palette {
        let pose = p.pose, h = p.lineHeight
        return f.withPixels { px, stride in
            func at(_ x: CGFloat, _ y: CGFloat) -> SIMD3<Float> {
                let s = pose.apply(CGPoint(x: x, y: y)), (x, y) = (s.x, s.y)
                let q = px + min(max(Int(y), 0), f.height - 1) * stride + min(max(Int(x), 0), f.width - 1) * 4
                return SIMD3(Float(q[2]), Float(q[1]), Float(q[0]))
            }
            func med(_ v: [SIMD3<Float>]) -> SIMD3<Float> { SIMD3(v.map(\.x).sorted()[v.count / 2], v.map(\.y).sorted()[v.count / 2], v.map(\.z).sorted()[v.count / 2]) }
            func gap(_ a: SIMD3<Float>, _ b: SIMD3<Float>) -> Float { let d = a - b; return (d * d).sum().squareRoot() }
            var ring = [SIMD3<Float>](), columns = [[SIMD3<Float>]](repeating: [], count: 8), inner = [SIMD3<Float>]()
            for l in p.lines {
                let r = l.rect.insetBy(dx: -h * 0.15, dy: -h * 0.12)
                for i in 0..<40 { let x = r.minX + r.width * (CGFloat(i) + 0.5) / 40; 
                    let k = min(7, max(0, Int((x - p.rect.minX) / max(p.rect.width, 1) * 8)))
                    for y in [r.minY, r.maxY - 1] { let v = at(x, y); ring.append(v); columns[k].append(v) } }
                for j in 0..<14 { for i in 0..<90 { inner.append(at(l.rect.minX + l.rect.width * (CGFloat(i) + 0.5) / 90, l.rect.minY + l.rect.height * (CGFloat(j) + 0.5) / 14)) } }
            }
            let bg = med(ring)
            // 与底色差距最大的一成像素就是笔画
            let ink = med(Array(inner.sorted { gap($0, bg) > gap($1, bg) }.prefix(max(8, inner.count / 14))))
            let lum = { (c: SIMD3<Float>) in (c * SIMD3(0.299, 0.587, 0.114)).sum() }
            // 对比太低时沿原色方向拉开，保住色相和“暗淡”的层次；实在认不出字色才用黑白
            var fg = ink
            let contrast = gap(ink, bg)
            if contrast < 14 { fg = lum(bg) > 128 ? SIMD3(20, 20, 20) : SIMD3(245, 245, 245) }
            else if contrast < 75 { fg = simd_clamp(bg + (ink - bg) * (75 / contrast), SIMD3(repeating: 0), SIMD3(repeating: 255)) }
            // 某一段的底色离群太远，多半是压到了旁边的图标，用整体底色代替
            let shades = columns.map { c -> SIMD3<Float> in guard c.count >= 2 else { return bg }; let m = med(c); return gap(m, bg) < 45 ? m : bg }
            // 笔画像素占比估字重，让译文和旁边的原字粗细一致
            let half = gap(ink, bg) / 2, cover = half < 20 ? 0.2 : Double(inner.filter { gap($0, bg) > half }.count) / Double(inner.count)
            return Palette(background: bg, foreground: fg, weight: cover < 0.17 ? .regular : cover < 0.235 ? .medium : .bold, shades: shades)
        }
    }

    /// 一小块区域的主色（按 32 级量化后的众数）：角标是实心底，普通文字则是背景占多数。
    static func fill(_ r: CGRect, in f: Frame) -> SIMD3<Float> {
        f.withPixels { px, stride in
            var bins: [Int: (n: Int, sum: SIMD3<Float>)] = [:]
            for j in 0..<16 { for i in 0..<24 {
                let x = min(max(Int(r.minX + r.width * (CGFloat(i) + 0.5) / 24), 0), f.width - 1), y = min(max(Int(r.minY + r.height * (CGFloat(j) + 0.5) / 16), 0), f.height - 1)
                let q = px + y * stride + x * 4, k = Int(q[2] >> 5) << 6 | Int(q[1] >> 5) << 3 | Int(q[0] >> 5)
                var e = bins[k] ?? (0, .zero); e.n += 1; e.sum += SIMD3(Float(q[2]), Float(q[1]), Float(q[0])); bins[k] = e
            } }
            let top = bins.values.max { $0.n < $1.n }!
            return top.sum / Float(top.n)
        }
    }

    /// 识别框左端粘着一个异色小图标时，返回文字真正开始的位置。
    static func iconEdge(_ r: CGRect, text: SIMD3<Float>, background: SIMD3<Float>, in f: Frame) -> CGFloat? {
        let h = r.height, x0 = max(0, Int(r.minX)), x1 = min(f.width - 1, Int(r.minX + min(1.6 * h, r.width * 0.4)))
        guard x1 - x0 > 4 else { return nil }
        return f.withPixels { px, stride in
            func column(_ x: Int) -> (ink: Int, color: SIMD3<Float>) {
                var n = 0, sum = SIMD3<Float>.zero
                for j in 0..<14 {
                    let v = min(max(Int(r.minY + h * (CGFloat(j) + 0.5) / 14), 0), f.height - 1), q = px + v * stride + x * 4
                    let c = SIMD3(Float(q[2]), Float(q[1]), Float(q[0])), d = c - background
                    if (d * d).sum() > 45 * 45 { n += 1; sum += c }
                }
                return (n, sum)
            }
            var n = 0, sum = SIMD3<Float>.zero, x = x0
            while x <= x1 { let c = column(x); if c.ink == 0 && n > 0 { break }; n += c.ink; sum += c.color; x += 1 }
            guard n > 6, x < x1 else { return nil }
            // 图标的颜色和正文差得远才算；同色的第一个字母不能剥
            let a = sum / Float(n), hue = a - text, ground = a - background
            guard (hue * hue).sum() > 95 * 95, (ground * ground).sum() > 70 * 70, simd_distance(simd_normalize(a - background), simd_normalize(text - background)) > 0.6 else { return nil }
            while x <= x1, column(x).ink == 0 { x += 1 }
            return x <= x1 ? CGFloat(x) - 1 : nil
        }
    }

    /// 横向 a...b 之间最宽的一段空白（整列都接近底色）。
    static func blank(from a: CGFloat, to b: CGFloat, y: CGRect, background: SIMD3<Float>, in f: Frame) -> ClosedRange<CGFloat>? {
        let x0 = max(0, Int(a)), x1 = min(f.width - 1, Int(b))
        guard x1 > x0 else { return nil }
        return f.withPixels { px, stride in
            var best = 0..<0, start = x0
            func close(_ end: Int) { if end - start > best.count { best = start..<end } }
            for x in x0...x1 {
                let busy = (0..<12).contains { j in
                    let v = min(max(Int(y.minY + y.height * (CGFloat(j) + 0.5) / 12), 0), f.height - 1), q = px + v * stride + x * 4
                    let d = SIMD3(Float(q[2]), Float(q[1]), Float(q[0])) - background
                    return (d * d).sum() > 45 * 45
                }
                if busy { close(x); start = x + 1 }
            }
            close(x1 + 1)
            return best.isEmpty ? nil : CGFloat(best.lowerBound)...CGFloat(best.upperBound)
        }
    }

    static func box(_ p: Paragraph) -> CGRect { p.rect.insetBy(dx: -p.lineHeight * 0.18, dy: -p.pad) }

    /// 画成一张透明图，尺寸 = box(p) × scale。
    static func image(_ text: String, _ p: Paragraph, _ c: Palette, scale: CGFloat) -> CGImage? {
        let box = box(p), w = Int((box.width * scale).rounded(.up)), h = Int((box.height * scale).rounded(.up))
        guard w > 2, h > 2, let g = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        func color(_ v: SIMD3<Float>, _ a: CGFloat) -> CGColor { CGColor(srgbRed: CGFloat(v.x) / 255, green: CGFloat(v.y) / 255, blue: CGFloat(v.z) / 255, alpha: a) }
        let full = CGRect(x: 0, y: 0, width: w, height: h), lh = p.lineHeight * scale, r = min(lh * 0.22, CGFloat(h) / 2, CGFloat(w) / 2)
        g.addPath(CGPath(roundedRect: full, cornerWidth: r, cornerHeight: r, transform: nil))
        if c.shades.count > 1, let grad = CGGradient(colorsSpace: g.colorSpace, colors: c.shades.map { color($0, 1) } as CFArray, locations: nil) {
            g.saveGState(); g.clip()
            g.drawLinearGradient(grad, start: .zero, end: CGPoint(x: w, y: 0), options: [])
            g.restoreGState()
        } else { g.setFillColor(color(c.background, 1)); g.fillPath() }

        let area = full.insetBy(dx: lh * 0.12, dy: 0)
        func setter(_ size: CGFloat) -> (CTFramesetter, CGSize) {
            let st = NSMutableParagraphStyle()
            st.alignment = p.alignment == .center ? .center : p.alignment == .trailing ? .right : .left
            st.lineHeightMultiple = 1
            let s = NSAttributedString(string: text, attributes: [.font: NSFont.systemFont(ofSize: size, weight: c.weight), .foregroundColor: NSColor(cgColor: color(c.foreground, 1))!, .paragraphStyle: st])
            let f = CTFramesetterCreateWithAttributedString(s)
            return (f, CTFramesetterSuggestFrameSizeWithConstraints(f, CFRange(), nil, CGSize(width: area.width, height: .greatestFiniteMagnitude), nil))
        }
        // 字号从原文行高起步往下找，直到整段放得进原来的框
        // 中文字体行框上下各有约 0.2 字高的空白，允许这部分伸出框外
        var size = lh * 0.88, fit = setter(size)
        while size > 6, fit.1.height - size * 0.42 > area.height || fit.1.width > area.width + 1 { size *= 0.94; fit = setter(size) }
        // 末行只剩一两个字很难看：缩一点点能少一行就缩
        func rows(_ f: CTFramesetter) -> [Int] {
            let fr = CTFramesetterCreateFrame(f, CFRange(), CGPath(rect: CGRect(x: 0, y: 0, width: area.width, height: 1e5), transform: nil), nil)
            return (CTFrameGetLines(fr) as! [CTLine]).map { CTLineGetStringRange($0).length }
        }
        let first = rows(fit.0)
        if first.count > 1, first.last! <= 2 {
            var s = size
            while s > size * 0.72 { s *= 0.96; let t = setter(s); if rows(t.0).count < first.count { size = s; fit = t; break } }
        }
        let used = fit.1.height + 2
        let path = CGPath(rect: CGRect(x: area.minX, y: (CGFloat(h) - used) / 2, width: area.width, height: used), transform: nil)
        CTFrameDraw(CTFramesetterCreateFrame(fit.0, CFRange(), path, nil), g)
        return g.makeImage()
    }
}
