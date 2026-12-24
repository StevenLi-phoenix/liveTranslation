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
    public init(_ text: String, _ rect: CGRect, _ confidence: Float = 1, angle: CGFloat = 0) { (self.text, self.rect, self.confidence, self.angle) = (text, rect, confidence, abs(angle) < 0.03 ? 0 : angle) }
}

/// 一段完整的话。翻译以段为单位，换行不会把句子切碎。
public struct Paragraph: Equatable, Sendable {
    public var lines: [OCRLine]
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
    /// 中心对齐还是左对齐，决定译文怎么排。
    public var isCentered: Bool {
        guard lines.count > 1 else { return false }
        let ls = lines.map(\.rect.minX), cs = lines.map(\.rect.midX)
        return (cs.max()! - cs.min()!) < (ls.max()! - ls.min()!) * 0.5
    }
}

public enum Layout {
    // 前四个阈值来自 ocrDyns 在 9798 条真实轨迹上的测量：同行基线偏差 <=0.06 行高，跨行 >=0.95。
    static let maxBaselineDrift: CGFloat = 0.35
    static let maxHorizontalGap: CGFloat = 0.6
    static let maxHorizontalOverlap: CGFloat = 0.35
    static let minHeightRatio: CGFloat = 0.5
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
            if let i = out.firstIndex(where: { $0.angle == 0 && l.angle == 0 && sameLine($0.rect, l.rect) }) {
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
    static func continues(_ prev: OCRLine, _ next: OCRLine, edge: CGFloat) -> Bool {
        guard prev.angle == 0, next.angle == 0 else { return false }
        let hp = prev.rect.height, hn = next.rect.height, h = max(hp, hn)
        guard min(hp, hn) / h >= paragraphHeightRatio, paragraphGap.contains((next.rect.minY - prev.rect.maxY) / h) else { return false }
        guard abs(prev.rect.minX - next.rect.minX) < h || abs(prev.rect.midX - next.rect.midX) < h else { return false }
        guard let last = prev.text.last, let first = next.text.first(where: { !$0.isWhitespace }) else { return false }
        if "-•·*▶►".contains(first) || ":：".contains(last) { return false }
        if next.marked || TextTools.looksLikeCode(prev.text) || TextTools.looksLikeCode(next.text) { return false }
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
    static func stripMarker(_ l: OCRLine) -> OCRLine {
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
            if let k = out.lastIndex(where: { continues($0.lines.last!, l, edge: edges[column[i]]) }) { out[k].lines.append(l) } else { out.append(Paragraph(lines: [l])) }
        }
        return out
    }
}
