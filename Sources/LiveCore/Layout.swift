import Foundation
#if canImport(CoreGraphics)
import CoreGraphics
#endif

public struct OCRLine: Equatable, Sendable {
    public var text: String
    public var rect: CGRect
    public var confidence: Float
    /// 弧度。rect 是绕自身中心转正之后的框，所以 rect.height 始终是真实字高。
    public var angle: CGFloat
    /// 行首有图标或列表符号（已从文字和框里剥掉，画面上保留原样）。
    public var marked = false
    /// 字色（RGB 0...255）。不同颜色的字几乎不会是同一句话。
    public var tint: SIMD3<Float>?
    /// 底色。标签和它旁边的输入框底色不同，不能连成一句。
    public var ground: SIMD3<Float>?
    public init(_ text: String, _ rect: CGRect, _ confidence: Float = 1, angle: CGFloat = 0) { (self.text, self.rect, self.confidence, self.angle) = (text, rect, confidence, abs(angle) < 0.03 || abs(sin(angle)) * rect.width < 0.35 * rect.height ? 0 : angle) }  // 短词的角度多是噪声
}

/// 一段完整的话。翻译以段为单位，换行不会把句子切碎。
public struct Paragraph: Equatable, Sendable {
    public enum Alignment: Sendable { case leading, center, trailing }
    public var lines: [OCRLine]
    public var alignment = Alignment.leading
    /// 底板向上下多盖的高度，已避开相邻的文字。
    public var pad: CGFloat = 0
    public init(lines: [OCRLine]) { self.lines = lines }
    public var rect: CGRect { lines.dropFirst().reduce(lines[0].rect) { $0.union($1.rect) } }
    /// 转正的框 → 画面。
    public var pose: Similarity {
        let t = lines[0].angle, c = rect.mid
        return t == 0 ? .identity : Similarity(a: cos(t), b: sin(t), tx: c.x - cos(t) * c.x + sin(t) * c.y, ty: c.y - sin(t) * c.x - cos(t) * c.y)
    }
    public var bounds: CGRect { pose.apply(Quad(rect)).bounds }
    public var lineHeight: CGFloat { lines.map(\.rect.height).sorted()[lines.count / 2] }
    public var text: String {
        lines.dropFirst().reduce(lines[0].text) { acc, l in
            if acc.hasSuffix("-"), let f = l.text.first, f.isLowercase { return String(acc.dropLast()) + l.text }
            let glue = (acc.last.map(TextTools.isCJK) ?? false) && (l.text.first.map(TextTools.isCJK) ?? false)
                && TextTools.language(acc) != "ko"
            return acc + (glue ? "" : " ") + l.text
        }
    }
}

public enum Layout {
    // 前四个阈值来自 ocrDyns 在 9798 条真实轨迹上的测量：同行基线偏差 <=0.06 行高，跨行 >=0.95。
    static let maxBaselineDrift: CGFloat = 0.35
    static let maxHorizontalGap: CGFloat = 0.6
    static let maxHorizontalOverlap: CGFloat = 0.35
    static let minHeightRatio: CGFloat = 0.65
    static let paragraphHeightRatio: CGFloat = 0.72
    static let paragraphGap: ClosedRange<CGFloat> = -0.35...0.95

    /// 两遍识别按位置对齐。alt 里认出汉字而 base 对应行没有汉字时，整行换成 alt 的。
    public static func preferHan(_ base: [OCRLine], over alt: [OCRLine]) -> [OCRLine] {
        func han(_ s: String) -> Int { s.unicodeScalars.filter(TextTools.isHan).count }
        func same(_ a: CGRect, _ b: CGRect) -> Bool {
            let i = a.intersection(b)
            return !i.isNull && i.height > 0.5 * min(a.height, b.height) && i.width > 0.5 * min(a.width, b.width)
        }
        var out = base
        for l in alt where han(l.text) >= 2 {
            let hit = out.indices.filter { same(out[$0].rect, l.rect) }
            if hit.isEmpty { if l.confidence >= 0.4 { out.append(l) }; continue }
            guard hit.allSatisfy({ han(out[$0].text) == 0 }) else { continue }
            for i in hit.reversed() { out.remove(at: i) }
            out.append(l)
        }
        return out
    }

    static func sameLine(_ a: CGRect, _ b: CGRect) -> Bool {
        let h = max(a.height, b.height)
        guard h > 0, min(a.height, b.height) / h >= minHeightRatio, abs(a.midY - b.midY) <= maxBaselineDrift * h else { return false }
        guard max(b.minX - a.maxX, a.minX - b.maxX) <= maxHorizontalGap * h else { return false }
        let overlap = min(a.maxX, b.maxX) - max(a.minX, b.minX)
        return max(0, overlap) / max(min(a.width, b.width), 1) <= maxHorizontalOverlap
    }

    public static func mergeLines(_ input: [OCRLine]) -> [OCRLine] {
        var out: [OCRLine] = []
        for l in input.sorted(by: { $0.rect.minX < $1.rect.minX }) {
            if let i = out.firstIndex(where: { a in
                guard a.angle == 0, l.angle == 0, sameLine(a.rect, l.rect), !(a.text.last.map { ":：".contains($0) } ?? false) else { return false }
                if let x = a.ground, let y = l.ground { let d = x - y; if (d * d).sum() > 35 * 35 { return false } }
                return true
            }) {
                let glue = (out[i].text.last.map(TextTools.isCJK) ?? false) && (l.text.first.map(TextTools.isCJK) ?? false)
                out[i].text += (glue ? "" : " ") + l.text
                out[i].rect = out[i].rect.union(l.rect)
                out[i].confidence = min(out[i].confidence, l.confidence)
            } else { out.append(l) }
        }
        return out
    }

    /// edge：这一列文字的右边界。
    /// 下一行是不是上一行折下来的。竖排菜单（New Game / Continue / Settings）必须保持独立。
    static func continues(_ para: Paragraph, _ next: OCRLine, edge: CGFloat) -> Bool {
        let prev = para.lines.last!
        guard prev.angle == 0, next.angle == 0 else { return false }
        let hp = prev.rect.height, hn = next.rect.height, h = max(hp, hn)
        guard min(hp, hn) / h >= paragraphHeightRatio, paragraphGap.contains((next.rect.minY - prev.rect.maxY) / h) else { return false }
        let right = abs(prev.rect.maxX - next.rect.maxX) < 0.4 * h
        guard abs(prev.rect.minX - next.rect.minX) < h || abs(prev.rect.midX - next.rect.midX) < h || right else { return false }
        if let a = prev.tint, let b = next.tint { let d = a - b; if (d * d).sum() > 95 * 95 { return false } }
        // 段内行距是均匀的，突然变大就是另起一段
        if para.lines.count >= 2 {
            let pitch = para.lines[para.lines.count - 1].rect.midY - para.lines[para.lines.count - 2].rect.midY
            if next.rect.midY - prev.rect.midY > 1.3 * pitch { return false }
        }
        guard let last = prev.text.last, let first = next.text.first(where: { !$0.isWhitespace }) else { return false }
        if "-•·*▶►".contains(first) || ":：".contains(last) { return false }
        // 纯数字行、换了文字系统的行都是另一项内容
        if next.text.filter(\.isLetter).count < 2 || (TextTools.language(prev.text) != TextTools.language(next.text) && TextTools.language(next.text) == "zh") { return false }
        if let a = prev.ground, let b = next.ground { let d = a - b; if (d * d).sum() > 45 * 45 { return false } }
        if next.marked || TextTools.looksLikeCode(prev.text) || TextTools.looksLikeCode(next.text) { return false }
        // 右对齐、紧挨着的两行短标题（CIRCULATORY / SYSTEM）：放不下才折的，整体是一个词组
        let words = { (l: OCRLine) in l.text.split(separator: " ").count }
        if right, abs(prev.rect.minX - next.rect.minX) > 0.5 * h, para.lines.count == 1, min(hp, hn) / h > 0.8, (next.rect.minY - prev.rect.maxY) / h < 0.7, words(prev) <= 2, words(next) == 1, next.text.filter(\.isLetter).count >= 3 { return true }
        // 折行的定义：下一行的第一个词在上一行放不下。放得下却换了行，说明是两条独立的内容（日志、列表）
        let unit = prev.rect.width / CGFloat(max(prev.text.count, 1))
        let word = unit * CGFloat(TextTools.isCJK(first) ? 1 : next.text.prefix { !$0.isWhitespace }.count + 1)
        if prev.rect.width + word < next.rect.width * 0.98 { return false }
        if abs(prev.rect.minX - next.rect.minX) < h, prev.rect.maxX + word < edge - h { return false }
        let cjk = TextTools.isCJK(last)
        if first.isLowercase || ",，、;".contains(last) { return true }
        let long = cjk ? prev.text.count >= 8 : prev.text.split(separator: " ").count >= 4
        let wrapped = prev.rect.width >= next.rect.width * 0.75
        return long && wrapped
    }

    /// 剥掉行首的图标和列表符号：它们不需要翻译，盖掉反而丢了原来的样子。
    public static func stripMarker(_ l: OCRLine) -> OCRLine {
        let t = l.text, icons = "•·●○◐◑◉◦▪▶►▸✳✻✽＊*※☆★"
        var n = t.prefix { icons.contains($0) || $0.isWhitespace }.count
        if n == 0, let f = t.first, "-–—>+".contains(f), t.dropFirst().first == " " { n = 2 }
        guard n > 0, n < t.count, t.prefix(n).contains(where: { !$0.isWhitespace }) else { return l }
        var o = l
        let cut = l.rect.width * CGFloat(n) / CGFloat(t.count)
        o.text = String(t.dropFirst(n))
        o.rect = CGRect(x: l.rect.minX + cut, y: l.rect.minY, width: l.rect.width - cut, height: l.rect.height)
        o.marked = true
        return o
    }

    public static func paragraphs(_ input: [OCRLine]) -> [Paragraph] {
        let lines = mergeLines(input).map(stripMarker).sorted { ($0.rect.minY, $0.rect.minX) < ($1.rect.minY, $1.rect.minX) }
        // 左边对齐、上下相连的一串行算一列，列里最靠右的位置就是右边界
        var column = [Int](), edges = [CGFloat]()
        for (i, l) in lines.enumerated() {
            if let j = (0..<i).last(where: { let p = lines[$0].rect; return abs(p.minX - l.rect.minX) < l.rect.height && l.rect.minY - p.maxY < l.rect.height }) {
                column.append(column[j]); edges[column[j]] = max(edges[column[j]], l.rect.maxX)
            } else { column.append(edges.count); edges.append(l.rect.maxX) }
        }
        var out: [Paragraph] = []
        for (i, l) in lines.enumerated() {
            if let k = out.lastIndex(where: { continues($0, l, edge: edges[column[i]]) }) { out[k].lines.append(l) } else { out.append(Paragraph(lines: [l])) }
        }
        for i in out.indices { out[i].alignment = alignment(out[i], among: out) }
        out = joinTitles(out)
        for i in out.indices { out[i].pad = pad(out[i], among: out) }
        return out
    }

    /// 右对齐的一列里，同色同高、紧挨着的单词标题（NERVOUS / SYSTEM）是一个词组折成两行。
    /// 左对齐的不动：那多半是菜单。
    static func joinTitles(_ input: [Paragraph]) -> [Paragraph] {
        var out = input, i = 0
        while i < out.count {
            let a = out[i], ra = a.rect
            let next = out.indices.first { j in
                guard j != i, a.lines.count == 1, out[j].lines.count == 1 else { return false }
                let b = out[j], rb = b.rect, h = max(ra.height, rb.height), gap = (rb.minY - ra.maxY) / h
                let flush = abs(ra.maxX - rb.maxX) < 0.25 * h && abs(ra.minX - rb.minX) > 0.2 * h
                guard flush || b.alignment == .trailing || a.alignment == .trailing else { return false }
                guard gap > -0.3, gap < 0.75, min(ra.height, rb.height) / h > 0.65, abs(ra.maxX - rb.maxX) < 0.7 * h else { return false }
                guard !a.text.contains(" "), !b.text.contains(" "), a.text.filter(\.isLetter).count >= 3, b.text.filter(\.isLetter).count >= 3 else { return false }
                if let x = a.lines[0].tint, let y = b.lines[0].tint { let d = x - y; if (d * d).sum() > 95 * 95 { return false } }
                return true
            }
            if let j = next {
                out[i].lines += out[j].lines; out[i].alignment = .trailing
                out.remove(at: j)
                if j < i { i -= 1 }
            }
            i += 1
        }
        return out
    }

    /// 单行看不出对齐方式，要看上下邻居和谁对得齐。
    static func alignment(_ p: Paragraph, among all: [Paragraph]) -> Paragraph.Alignment {
        let r = p.rect, h = p.lineHeight
        var rects = p.lines.map(\.rect)
        if rects.count == 1 {
            for q in all.map(\.rect) where q != r && q.minX < r.maxX && q.maxX > r.minX {
                let d: CGFloat = max(q.minY - r.maxY, r.minY - q.maxY)
                if d < 2.5 * h { rects.append(q) }
            }
        }
        guard rects.count > 1 else { return .leading }
        func off(_ f: (CGRect) -> CGFloat) -> CGFloat { rects.dropFirst().map { abs(f($0) - f(rects[0])) }.min()! }
        let l = off(\.minX), c = off(\.midX), t = off(\.maxX), best = min(l, c, t)
        guard best < 0.7 * h, l > best + 0.4 * h else { return .leading }
        return t <= c ? .trailing : .center
    }
    static func pad(_ p: Paragraph, among all: [Paragraph]) -> CGFloat {
        let r = p.rect
        var gap = CGFloat.infinity
        for q in all.map(\.rect) where q != r && q.minX < r.maxX && q.maxX > r.minX {
            let d: CGFloat = max(q.minY - r.maxY, r.minY - q.maxY)
            if d > -0.5 * p.lineHeight { gap = min(gap, d) }
        }
        return max(0, min(0.16 * p.lineHeight, gap / 2))
    }
}
