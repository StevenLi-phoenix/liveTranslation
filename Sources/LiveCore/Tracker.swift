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
    var stable = true, requested = -1, source = ""  // source：送去翻译的那份原文
    var reference: Quad?, ocrMisses = 0, spotMisses = 0
    /// 每次重新锚定 +1。异步结果带着出发时的编号回来，对不上就作废：那时找的可能是另一行字。
    public internal(set) var epoch = 0
    var locked = false, corrected = -1.0  // 位置是否经 QTS 确认过、最近一次确认的时刻
    var zoom: CGFloat = 0, spin: CGFloat = 0   // 每秒的对数缩放与弧度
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
    /// 逐条修正轨迹。weight 给出每个时刻该承担的比例。
    func amend(anchor c: CGPoint, weight: (Double) -> Double, fix: (Double) -> (CGFloat, CGFloat, CGFloat, CGFloat)) {
        for i in history.indices {
            let w = weight(history[i].t)
            guard w > 0 else { continue }
            let (dx, dy, s, a) = fix(w), m = history[i].m, p = m.apply(c)
            history[i].m = Similarity(scale: m.scale * s, angle: m.angle + a, moving: c, to: CGPoint(x: p.x + dx, y: p.y + dy))
        }
        transform = history.last!.m
    }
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

    /// unchanged：所在区域像素自上次确认后没变的段落。
    public func ingest(_ input: [Paragraph], capturedAt t0: Double, frame: CGSize, unchanged: Set<Int> = []) {
        // 画面没变时，已有的完整段落不会被它自己的碎片顶掉（两次识别的分行常常不同）
        let kept = blocks.filter { unchanged.contains($0.id) }.map { (rect: $0.transform(at: t0).apply(Quad($0.paragraph.rect)).bounds, text: String(TextTools.normalize($0.text))) }
        let paragraphs = input.filter { p in
            let t = String(TextTools.normalize(p.text))
            return !kept.contains { k in k.text.count > t.count && k.rect.insetBy(dx: -p.lineHeight / 2, dy: -p.lineHeight / 2).contains(p.bounds.mid) && k.text.contains(t) }
        }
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
            confirm(blocks[j], paragraphs[i], predicted[j], t0, frame)
        }
        for (j, b) in blocks.enumerated() where !usedB.contains(j) {
            // 像素没变就还在原处，这一次没认出来不算消失
            if !unchanged.contains(b.id) { b.ocrMisses += 1 }
            b.stable = true
        }
        // 旧段落没再出现，而原地已经是新认出的文字：立刻让位，否则两份译文叠在一起
        let fresh = paragraphs.map(\.bounds)
        let replaced = Set(blocks.indices.filter { j in
            guard !usedB.contains(j) else { return false }
            let r = predicted[j], area = max(r.width * r.height, 1)
            return fresh.reduce(0) { let i = $1.intersection(r); return $0 + (i.isNull ? 0 : i.width * i.height) } > 0.4 * area
        }.map { blocks[$0].id })
        blocks.removeAll { replaced.contains($0.id) || $0.ocrMisses >= Self.ocrMissLimit || (!$0.visible && $0.ocrMisses > 0) }
        for (i, p) in paragraphs.enumerated() where !usedP.contains(i) {
            blocks.append(Block(id: nextID, paragraph: p, t: t0))
            nextID += 1
        }
    }

    private func confirm(_ b: Block, _ p: Paragraph, _ predicted: CGRect, _ t0: Double, _ frame: CGSize) {
        b.ocrMisses = 0; b.spotMisses = 0; b.visible = true
        let old = b.text, new = p.text, sim = TextTools.similarity(old, new)
        // 0.85 以内视为 OCR 抖动，保留旧文字；但逐字打出的对白必须跟进
        let n0 = TextTools.normalize(old), n1 = TextTools.normalize(new)
        let grew = n1.count > n0.count + 1 || (n1.count > n0.count && n1.starts(with: n0))
        // 金币、倒计时：长句里只变几位数字也在 0.85 以内。直接把新数字填进译文，不为它再请求一次
        let ticked = b.translation.flatMap { TextTools.renumber(old, $0, new) }
        let changed = ticked == nil && (sim < 0.85 || grew)
        let r = p.bounds, h = p.lineHeight
        // QTS 盯得住就以它为准：OCR 框会抖、被屏幕边缘切掉一截时还会变窄，跟着它重排会让译文跳动
        let clipped = r.minX < h || r.minY < h || r.maxX > frame.width - h || r.maxY > frame.height - h
        let agrees = distance(r.mid, predicted.mid) < 0.6 * h && b.paragraph.lines.count == p.lines.count
        let still = b.locked && (agrees || clipped) || (distance(r.mid, predicted.mid) < 0.2 * h && abs(r.height - predicted.height) < 0.2 * h && abs(r.width - predicted.width) < max(0.5 * h, 0.05 * predicted.width))
        if changed || ticked != nil || !still {
            let start = p.pose, back = b.transform(at: t0).inverse
            let later = b.history.filter { $0.t > t0 }.map { (t: $0.t, m: start.then(back.then($0.m))) }
            b.paragraph = p
            b.history = [(t0, start)] + later
            b.transform = b.history.last!.m
            b.zoom = 0; b.spin = 0
            b.reference = nil; b.locked = false; b.epoch += 1
        }
        if changed {
            b.text = new
            b.revision += 1
            b.refined = false
            b.stable = !(grew && sim > 0.3)
            // 逐字打出时先露出原文，停稳再贴；只差一两个字母的补全保留旧译文，免得闪
            if grew ? n1.count > n0.count + 2 : sim < 0.5 { b.translation = nil }
        } else {
            b.stable = true
            if let ticked { b.text = new; b.translation = ticked }
        }
    }

    /// 在 OCR 那一帧上量出参考框：之后每帧都和它比，识别延迟不会变成位置偏差。
    public func calibrate(_ b: Block, spots: [Spot], capturedAt t0: Double) {
        let m = b.transform(at: t0), line = m.apply(Quad(b.paragraph.lines.max { $0.text.count < $1.text.count }!.rect))
        guard b.reference == nil, let s = spots.min(by: { distance($0.quad.tl, line.tl) < distance($1.quad.tl, line.tl) }), distance(s.quad.tl, line.tl) < 1.5 * b.lineHeight else { return }
        b.reference = m.inverse.apply(s.quad)
        b.locked = true; b.corrected = t0
    }
    public func needsCalibration(_ b: Block) -> Bool { b.reference == nil }

    /// 逐帧跟踪：delta 是像素配准量出的位移，nil 表示没配上（先停在原处，等 QTS 纠正）。
    public func advance(_ b: Block, by delta: CGPoint?, at t: Double) {
        guard let d = delta else { b.hold(at: t); return }
        // 静止的字钉死，不跟着背景纹理爬
        if hypot(d.x, d.y) < 0.25, !b.isMoving(at: t) { b.hold(at: t); return }
        let m = b.transform, c = b.paragraph.rect.mid, p = m.apply(c), dt = min(max(t - b.lastObserved, 0), 0.1)
        b.move(Similarity(scale: m.scale * exp(b.zoom * dt), angle: m.angle + b.spin * dt, moving: c, to: CGPoint(x: p.x + d.x, y: p.y + d.y)), t)
    }

    /// QTS 在 t 时刻的画面里看到（或没看到）这段文字。结果总是晚到，所以回头修正 t 前后的轨迹。
    /// 返回这一次是否真的看到了。没看到时调用方不能把当前画面记成“已确认”。
    @discardableResult public func observe(_ b: Block, spots: [Spot], at t: Double) -> Bool {
        if b.lastObserved < t { b.hold(at: t) }
        let base = b.transform(at: t), h = b.lineHeight
        let expected = b.reference.map { base.apply($0) } ?? base.apply(Quad(b.paragraph.lines.max { $0.text.count < $1.text.count }!.rect))
        let reach = max(8 * h, 160)
        // 有参考时比中心；没有参考时查询可能只覆盖行首，比左上角
        func off(_ q: Quad) -> CGFloat { b.reference == nil ? distance(q.tl, expected.tl) : distance(q.center, expected.center) }
        guard let best = spots.filter({ off($0.quad) < reach }).min(by: { off($0.quad) < off($1.quad) }) else {
            b.spotMisses += 1; b.locked = false
            if b.spotMisses >= Self.spotMissLimit { b.visible = false }
            return false
        }
        b.spotMisses = 0; b.visible = true
        guard let ref = b.reference else { b.reference = base.inverse.apply(best.quad); b.locked = true; b.corrected = t; return true }
        // 宽和高变得不成比例：字被挡住一截，只框到了剩下的部分。字确实在，但这个框不能用来纠偏
        let shape = (best.quad.width / max(ref.width, 1)) / max(best.quad.height / max(ref.height, 1), 1e-3)
        guard shape > 0.85, shape < 1.18 else { return b.locked }
        let m = Similarity.fit(ref, best.quad)
        guard m.scale > 0.4, m.scale < 2.5 else { return false }
        let gap = distance(best.quad.center, expected.center), ds = m.scale / base.scale - 1, da = m.angle - base.angle
        defer { b.locked = true; b.corrected = t }
        if b.locked, gap < 0.08 * h, abs(ds) < 0.03, abs(da) < 0.015, !b.isMoving(at: t) { b.zoom = 0; b.spin = 0; return true }
        // 配准逐帧极稳但会慢慢漂，QTS 不漂但每次有约半像素噪声：小偏差慢慢靠拢，大偏差直接对准
        let limit = max(0.15 * h, 3), g = b.locked ? min(1, max(0.12, (gap / limit) * (gap / limit))) : 1
        let k = b.locked ? min(1, max(0.1, max(abs(ds) / 0.05, abs(da) / 0.03))) : 1
        // 正在缩放、旋转时记下速率，两次 QTS 之间由 advance 接着转
        let dt = t - b.corrected
        if b.locked, dt > 0.01, dt < 0.3 { b.zoom = 0.7 * b.zoom + log(1 + ds * k) / dt * 0.5; b.spin = 0.7 * b.spin + da * k / dt * 0.5 } else { b.zoom = 0; b.spin = 0 }
        let fix = (x: (best.quad.center.x - expected.center.x) * g, y: (best.quad.center.y - expected.center.y) * g, s: 1 + ds * k, a: da * k)
        // 上次纠正之后的帧按比例分摊，还没上屏的轨迹因此是连续的
        b.amend(anchor: ref.center) { at in at >= t ? 1 : (b.locked ? max(0, (at - b.corrected) / max(t - b.corrected, 1e-6)) : 0) } fix: { f in (fix.x * f, fix.y * f, 1 + (fix.s - 1) * f, fix.a * f) }
        return true
    }

    public func hide(_ b: Block) { b.visible = false }

    /// 需要翻译的段；逐字打出的对白等停稳再送，不为半句话花钱。
    public func takePending(target: String) -> [(block: Block, revision: Int, text: String)] {
        blocks.filter { $0.requested != $0.revision && $0.stable && TextTools.needsTranslation($0.text, target: target) }
            .map { $0.requested = $0.revision; $0.source = $0.text; return ($0, $0.revision, $0.text) }
    }

    public func apply(_ translation: String, to id: Int, revision: Int, refined: Bool) {
        guard let b = blocks.first(where: { $0.id == id }), b.revision == revision, refined || !b.refined else { return }
        b.translation = TextTools.renumber(b.source, translation, b.text) ?? translation  // 请求途中数字可能又变了
        b.refined = refined
    }
    public func reset() { blocks = [] }
}
