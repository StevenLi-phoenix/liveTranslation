import Accelerate
import CoreVideo
import Foundation
import LiveCore
import Vision

/// 系统 OCR。整窗口识别一次约 100～200 ms，只在画面变化后跑。
struct Reader {
    /// 1080p 及以下的画面字小，原尺寸和放大 1.5 倍各有漏认，两种交替用、由跟踪器取并集。
    static func wantsZoom(_ size: CGSize) -> Bool { min(size.width, size.height) < 1300 }

    func read(_ f: Frame, zoomed: Bool = false) async throws -> [OCRLine] {
        guard zoomed, let big = Self.scale(f, 1.5) else { return try await recognize(f).map { refine($0, f) } }
        return try await recognize(big).map { l in
            var o = l
            o.rect = CGRect(x: l.rect.minX / 1.5, y: l.rect.minY / 1.5, width: l.rect.width / 1.5, height: l.rect.height / 1.5)
            return refine(o, f)
        }
    }

    private static func scale(_ f: Frame, _ k: Double) -> Frame? {
        var out: CVPixelBuffer?
        let w = Int(Double(f.width) * k), h = Int(Double(f.height) * k)
        guard CVPixelBufferCreate(nil, w, h, kCVPixelFormatType_32BGRA, [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &out) == kCVReturnSuccess, let out else { return nil }
        CVPixelBufferLockBaseAddress(f.buffer, .readOnly); CVPixelBufferLockBaseAddress(out, [])
        defer { CVPixelBufferUnlockBaseAddress(f.buffer, .readOnly); CVPixelBufferUnlockBaseAddress(out, []) }
        var a = vImage_Buffer(data: CVPixelBufferGetBaseAddress(f.buffer), height: vImagePixelCount(f.height), width: vImagePixelCount(f.width), rowBytes: CVPixelBufferGetBytesPerRow(f.buffer))
        var b = vImage_Buffer(data: CVPixelBufferGetBaseAddress(out), height: vImagePixelCount(h), width: vImagePixelCount(w), rowBytes: CVPixelBufferGetBytesPerRow(out))
        guard vImageScale_ARGB8888(&a, &b, nil, vImage_Flags(kvImageHighQualityResampling)) == kvImageNoError else { return nil }
        return Frame(buffer: out, time: f.time)
    }

    private func recognize(_ f: Frame) async throws -> [OCRLine] {
        let auto = try await run(f, languages: [])
        // 自动模式每行只按一种语言认，中英混排的行会把汉字认成乱码（仓库 → @ÆR）。
        // 画面里有中文时再按中文优先认一遍，只在它认出了汉字而自动模式没认出的行上采用；其余行自动模式的英文更准。
        let all = auto.map(\.text).joined().unicodeScalars
        guard all.contains(where: TextTools.isHan), !all.contains(where: { TextTools.isKana($0) || TextTools.isHangul($0) }) else { return auto }
        return Layout.preferHan(auto, over: try await run(f, languages: ["zh-Hans", "en-US"]))
    }

    /// 量出字色；把行首图标、手柄按键和行尾数量角标从这一行里剥掉，画面上保留原样。
    private func refine(_ l: OCRLine, _ f: Frame) -> OCRLine {
        var o = l
        if l.angle == 0 {
            let plain = Layout.stripMarker(l)
            if plain.marked { o = plain; snap(&o, trailing: false, within: l.rect, f) }
            for last in [false, true] {
                let words = o.text.split(separator: " ")
                guard words.count > 1, let w = last ? words.last : words.first, w.count <= 2 else { continue }
                let before = o.rect
                let unit = o.rect.width / CGFloat(o.text.count), cut = unit * (CGFloat(w.count) + 0.5)
                var cell = o.rect, rest = o.rect
                cell.size.width = unit * CGFloat(w.count); rest.size.width -= cut
                if last { cell.origin.x = o.rect.maxX - cell.width } else { rest.origin.x += cut }
                // 角标和按键是实心底，主色和整行的底色差得很远
                let d = Painter.fill(cell, in: f) - Painter.fill(rest, in: f)
                guard (d * d).sum() > 60 * 60 else { continue }
                o.text = (last ? words.dropLast() : words.dropFirst()).joined(separator: " ")
                o.rect = rest
                if !last { o.marked = true }
                snap(&o, trailing: last, within: before, f)
            }
        }
        o.tint = Painter.palette(Paragraph(lines: [o]), in: f).foreground
        return o
    }

    /// 按字数估的切口不准：在图标和文字之间（不能越过图标到它外侧）找最宽的一段空白，把边界贴到文字那一侧。
    private func snap(_ l: inout OCRLine, trailing: Bool, within full: CGRect, _ f: Frame) {
        let h = l.rect.height, x = trailing ? l.rect.maxX : l.rect.minX, bg = Painter.fill(l.rect, in: f)
        guard let gap = Painter.blank(from: max(x - 1.3 * h, full.minX + 0.3 * h), to: min(x + 1.3 * h, full.maxX - 0.3 * h), y: l.rect, background: bg, in: f), gap.upperBound - gap.lowerBound >= 0.15 * h else { return }
        if trailing { l.rect.size.width = max(h, gap.lowerBound - l.rect.minX) }
        else { let right = l.rect.maxX; l.rect.origin.x = gap.upperBound; l.rect.size.width = max(h, right - gap.upperBound) }
    }

    private func run(_ f: Frame, languages: [String]) async throws -> [OCRLine] {
        var r = RecognizeTextRequest()
        r.recognitionLevel = .accurate
        r.usesLanguageCorrection = true
        r.automaticallyDetectsLanguage = languages.isEmpty
        if !languages.isEmpty { r.recognitionLanguages = languages.map { Locale.Language(identifier: $0) } }
        let size = f.size
        return try await r.perform(on: f.buffer).compactMap { o in
            guard let c = o.topCandidates(1).first, c.confidence >= (languages.isEmpty ? 0.4 : 0.3) else { return nil }
            let q = Quad(o.topLeft.toImageCoordinates(size, origin: .upperLeft), o.topRight.toImageCoordinates(size, origin: .upperLeft),
                         o.bottomRight.toImageCoordinates(size, origin: .upperLeft), o.bottomLeft.toImageCoordinates(size, origin: .upperLeft))
            guard q.height >= 9 else { return nil }
            let a = atan2(q.tr.y - q.tl.y + q.br.y - q.bl.y, q.tr.x - q.tl.x + q.br.x - q.bl.x)
            return OCRLine(c.string, CGRect(x: q.center.x - q.width / 2, y: q.center.y - q.height / 2, width: q.width, height: q.height), c.confidence, angle: a)
        }
    }
}
