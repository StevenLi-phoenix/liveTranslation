import Foundation
#if canImport(CoreGraphics)
import CoreGraphics
#endif

public final class Block {
    public let id: Int
    public internal(set) var paragraph: Paragraph      // 坐标系：锚定那一刻的画面
    public internal(set) var transform = Similarity.identity  // 锚定坐标 → 当前画面
    public internal(set) var visible = true
    public internal(set) var text: String
    public internal(set) var revision = 0               // 文字每变一次 +1，丢弃过期译文用
    public internal(set) var translation: String?
    public internal(set) var refined = false
    var stable = true, requested = -1
    var reference: Quad?, ocrMisses = 0, spotMisses = 0
    var locked = false  // 当前位置来自 QTS 实测，而不是推算
    var history: [(t: Double, m: Similarity)] = []
    public var userInfo: Any?

    init(id: Int, paragraph: Paragraph, t: Double) {
        (self.id, self.paragraph, text) = (id, paragraph, paragraph.text)
        transform = paragraph.pose
        history = [(t, transform)]
    }
    public var lastObserved: Double { history.last?.t ?? -1 }
    public var quad: Quad { transform.apply(Quad(paragraph.rect)) }
    public var lineHeight: CGFloat { paragraph.lineHeight * transform.scale }
    /// 最长的一行最不容易误匹配。
    public func spotQuery(maxLen: Int) -> String? {
        paragraph.lines.max { $0.text.count < $1.text.count }.flatMap { TextTools.spotQuery($0.text, maxLen: maxLen) }
    }
    func transform(at t: Double) -> Similarity { history.last { $0.t <= t + 1e-6 }?.m ?? history.first?.m ?? transform }
    /// t 时刻的姿态。这一帧量过就直接用，否则在两侧观测之间插值（同步显示走这条，没有猜测成分）；
    /// t 晚于最后一次观测时按最近的平均速度外推。known：只用这个时刻之前的观测（评测时模拟延迟）。
    public func pose(at t: Double, known: Double = .infinity) -> Similarity {
        let h = history.filter { $0.t <= known }
        guard let last = h.last else { return transform }
        let c = paragraph.rect.mid
        if t < last.t {
            guard t > h[0].t else { return h[0].m }
            // 这一帧本身量过就用它自己的值：源画面可能一顿一顿，按时间平滑反而对不上
            let k = h.firstIndex { $0.t >= t }!
            return abs(h[k].t - t) < 1e-6 ? h[k].m : Self.fit([h[k - 1], h[k]], c, t)
        }
        let recent = h.filter { last.t - $0.t <= 0.2 }
        guard recent.count >= 3, last.t - recent[0].t >= 0.06, t - last.t < 0.3, distance(recent[0].m.apply(c), last.m.apply(c)) > 0.15 * lineHeight else { return last.m }
        return Self.fit(recent, c, min(t, last.t + 0.12))
    }
    /// 对中心点、尺寸、角度分别做一次线性回归，取 t 处的值。
    private static func fit(_ h: [(t: Double, m: Similarity)], _ c: CGPoint, _ t: Double) -> Similarity {
        let n = Double(h.count), mt = h.reduce(0) { $0 + $1.t } / n, vt = h.reduce(0) { $0 + ($1.t - mt) * ($1.t - mt) }
        func line(_ f: (Similarity) -> CGFloat) -> CGFloat {
            let mean = h.reduce(0) { $0 + f($1.m) } / n
            return vt < 1e-9 ? mean : mean + h.reduce(0) { $0 + ($1.t - mt) * (f($1.m) - mean) } / vt * (t - mt)
        }
        let a = line(\.a), b = line(\.b), x = line { $0.apply(c).x }, y = line { $0.apply(c).y }
        return Similarity(a: a, b: b, tx: x - a * c.x + b * c.y, ty: y - b * c.x - a * c.y)
    }
    /// 最近 0.25 秒内是否真的在动。
    public func isMoving(at t: Double) -> Bool {
        let h = history.filter { t - $0.t <= 0.25 }, c = paragraph.rect.mid
        guard let f = h.first, let l = h.last, h.count >= 2 else { return false }
        return distance(f.m.apply(c), l.m.apply(c)) > max(0.12 * lineHeight, 2)
    }
    /// 像素没变，说明 t 时刻它还在原处。没有这一笔，刚起步时插值会提前移动。
    public func hold(at t: Double) { move(transform, t) }
    func move(_ m: Similarity, _ t: Double) {
        transform = m
        history.append((t, m))
        if history.count > 120 { history.removeFirst(60) }
    }
}

/// OCR 低频“读”，QTS 高频“盯”。OCR 结果总是迟到的，所以按抓帧时刻的位置匹配，再补上这段时间的位移。
public final class Tracker {
    public private(set) var blocks: [Block] = []
    private var nextID = 0
    public init() {}

    // 权重沿用 ocrDyns：IoU .35、中心 .20、尺寸 .10、文字 .25；运动项在实时场景由 QTS 直接给位置，折成常数。
    static let accept = 0.55, ocrMissLimit = 2, spotMissLimit = 2

    static func score(_ p: Paragraph, _ b: Block, _ predicted: CGRect, _ diagonal: CGFloat) -> Double {
        let r = p.bounds, d = distance(r.mid, predicted.mid), diag = hypot(predicted.width, predicted.height)
        let text = TextTools.similarity(p.text, b.text)
        let i = iou(r, predicted)
        // 文字几乎一致且位移合理：就是同一段在动，不受重叠约束
        if text >= 0.9, d < 0.3 * diagonal, r.height / max(predicted.height, 1) > 0.6, r.height / max(predicted.height, 1) < 1.7 { return 0.6 + 0.4 * (1 - d / diagonal) }
        let growing = b.text.count >= 3 && p.text.hasPrefix(b.text.prefix(max(3, b.text.count * 3 / 4)))
        if growing, distance(r.origin, predicted.origin) < p.lineHeight { return 0.9 }
        if d > 0.25 * max(diag, 1) || (i == 0 && text < 0.6) { return 0 }
        let center = 1 - min(1, d / max(0.5 * (hypot(r.width, r.height) + diag), 1))
        let size = 1 - min(1, abs(log(max(r.width, 1) / max(predicted.width, 1))) + abs(log(max(r.height, 1) / max(predicted.height, 1))))
        return 0.35 * i + 0.20 * center + 0.10 * size + 0.25 * text + 0.05
    }

    public func ingest(_ paragraphs: [Paragraph], capturedAt t0: Double, frame: CGSize) {
        let diagonal = hypot(frame.width, frame.height)
        var pairs: [(Double, Int, Int)] = []
        let predicted = blocks.map { $0.transform(at: t0).apply(Quad($0.paragraph.rect)).bounds }
        for (i, p) in paragraphs.enumerated() { for (j, b) in blocks.enumerated() {
            let s = Self.score(p, b, predicted[j], diagonal)
            if s >= Self.accept { pairs.append((s, i, j)) }
        } }
        var usedP = Set<Int>(), usedB = Set<Int>()
        for (_, i, j) in pairs.sorted(by: { $0.0 > $1.0 }) where !usedP.contains(i) && !usedB.contains(j) {
            usedP.insert(i); usedB.insert(j)
            confirm(blocks[j], paragraphs[i], predicted[j], t0)
        }
        for (j, b) in blocks.enumerated() where !usedB.contains(j) { b.ocrMisses += 1; b.stable = true }
        blocks.removeAll { $0.ocrMisses >= Self.ocrMissLimit || (!$0.visible && $0.ocrMisses > 0) }
        for (i, p) in paragraphs.enumerated() where !usedP.contains(i) {
            blocks.append(Block(id: nextID, paragraph: p, t: t0))
            nextID += 1
        }
    }

    private func confirm(_ b: Block, _ p: Paragraph, _ predicted: CGRect, _ t0: Double) {
        b.ocrMisses = 0; b.spotMisses = 0; b.visible = true
        let old = b.text, new = p.text, sim = TextTools.similarity(old, new)
        // 0.85 以内视为 OCR 抖动，保留旧文字；但逐字打出的对白必须跟进
        let n0 = TextTools.normalize(old), n1 = TextTools.normalize(new)
        let grew = n1.count > n0.count + 1 || (n1.count > n0.count && n1.starts(with: n0))
        let changed = sim < 0.85 || grew
        let r = p.bounds, h = p.lineHeight
        // QTS 正盯着时它比 OCR 准：只有明显对不上才重新锚定，否则移动中的译文会反复换行
        let slack: CGFloat = b.reference != nil ? 0.7 : 0.2
        let still = distance(r.mid, predicted.mid) < slack * h && abs(r.height - predicted.height) < slack * h && abs(r.width - predicted.width) < max(2.5 * slack * h, 0.05 * predicted.width)
        if changed || !still {
            let start = p.pose, moved = start.then(b.transform(at: t0).inverse.then(b.transform))
            let latest = max(b.history.last?.t ?? t0, t0 + 1e-3)  // moved 对应最后一次观测的时刻，写错会算出离谱的速度
            b.paragraph = p
            b.transform = moved
            b.history = [(t0, start), (latest, moved)]
            b.reference = nil; b.locked = false
        }
        if changed {
            b.text = new
            b.revision += 1
            b.refined = false
            b.stable = !(grew && sim > 0.3)
            // 逐字打出时先露出原文，停稳再贴；只差一两个字母的补全保留旧译文，免得闪
            if grew ? n1.count > n0.count + 2 : sim < 0.5 { b.translation = nil }
        } else { b.stable = true }
    }

    /// 在 OCR 那一帧上量出参考框：之后每帧都和它比，识别延迟不会变成位置偏差。
    public func calibrate(_ b: Block, spots: [Spot], capturedAt t0: Double) {
        let m = b.transform(at: t0), line = m.apply(Quad(b.paragraph.lines.max { $0.text.count < $1.text.count }!.rect))
        guard b.reference == nil, let s = spots.min(by: { distance($0.quad.tl, line.tl) < distance($1.quad.tl, line.tl) }), distance(s.quad.tl, line.tl) < 1.5 * b.lineHeight else { return }
        b.reference = m.inverse.apply(s.quad)
    }
    public func needsCalibration(_ b: Block) -> Bool { b.reference == nil }

    /// QTS 在 t 时刻看到（或没看到）这段文字。
    /// refine：给出 QTS 估计的中心位移（相对上一次观测），返回像素配准得到的精确位移；配不上返回 nil。
    public func observe(_ b: Block, spots: [Spot], at t: Double, refine: ((CGPoint) -> CGPoint?)? = nil) {
        let base = b.transform
        let expected = b.reference.map { base.apply($0) } ?? base.apply(Quad(b.paragraph.lines.max { $0.text.count < $1.text.count }!.rect))
        let reach = max(8 * b.lineHeight, 160)
        // 有参考时比中心；没有参考时查询可能只覆盖行首，比左上角
        func off(_ q: Quad) -> CGFloat { b.reference == nil ? distance(q.tl, expected.tl) : distance(q.center, expected.center) }
        guard let best = spots.filter({ off($0.quad) < reach }).min(by: { off($0.quad) < off($1.quad) }) else {
            b.spotMisses += 1; b.locked = false
            if b.spotMisses >= Self.spotMissLimit { b.visible = false }
            return
        }
        b.spotMisses = 0; b.visible = true
        guard let ref = b.reference else { b.reference = base.inverse.apply(best.quad); return }
        var m = Similarity.fit(ref, best.quad)
        guard m.scale > 0.4, m.scale < 2.5 else { return }
        let h = b.lineHeight, moved = distance(m.apply(ref.center), expected.center)
        let ds = abs(m.scale / base.scale - 1), da = abs(m.angle - base.angle)
        // 静止的字钉死，不跟着检测噪声晃
        if moved < 0.08 * h, ds < 0.03, da < 0.015, !b.isMoving(at: t) { b.hold(at: t); return }
        // 位置直接用这一帧的测量值，保证和画面对得上。
        // 尺寸和角度的噪声会让字号“呼吸”：偏差小时慢慢靠拢，偏差大（真的在缩放、旋转）时立即跟上。
        let k = min(1, max(0.08, max(ds / 0.05, da / 0.03)))
        let scale = base.scale + (m.scale - base.scale) * k, angle = base.angle + (m.angle - base.angle) * k
        let a = scale * cos(angle), sn = scale * sin(angle), c = ref.center
        var q = best.quad.center
        // 像素配准逐帧极稳但会慢慢漂，QTS 不漂但每帧有约半像素噪声：以配准为主，每帧向 QTS 靠拢一点
        let from = expected.center
        if b.locked, let d = refine?(CGPoint(x: q.x - from.x, y: q.y - from.y)) {
            let p = CGPoint(x: from.x + d.x, y: from.y + d.y), gap = distance(p, q), limit = max(0.15 * h, 3)
            // 差得越多越相信 QTS，超过上限直接对准
            let g = min(1, max(0.1, (gap / limit) * (gap / limit)))
            q = CGPoint(x: p.x + (q.x - p.x) * g, y: p.y + (q.y - p.y) * g)
        }
        b.locked = true
        m = Similarity(a: a, b: sn, tx: q.x - a * c.x + sn * c.y, ty: q.y - sn * c.x - a * c.y)
        b.move(m, t)
    }

    public func hide(_ b: Block) { b.visible = false }

    /// 需要翻译的段；逐字打出的对白等停稳再送，不为半句话花钱。
    public func takePending(target: String) -> [(block: Block, revision: Int, text: String)] {
        blocks.filter { $0.requested != $0.revision && $0.stable && TextTools.needsTranslation($0.text, target: target) }
            .map { $0.requested = $0.revision; return ($0, $0.revision, $0.text) }
    }

    public func apply(_ translation: String, to id: Int, revision: Int, refined: Bool) {
        guard let b = blocks.first(where: { $0.id == id }), b.revision == revision, refined || !b.refined else { return }
        b.translation = translation
        b.refined = refined
    }
    public func reset() { blocks = [] }
}
