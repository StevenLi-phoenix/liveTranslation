import Foundation
#if canImport(CoreGraphics)
import CoreGraphics
#endif

/// QTS 查询的形状输入，与 tools/export_qts.py 的 shape_inputs 一一对应。
public struct QueryShape: Equatable, Sendable {
    public var pad, use, pw, sw: [Float]
    public var pos: [Float]  // length × 4
    public init(ink: [Bool], length: Int, maxLen: Int) {
        pad = .init(repeating: -1e4, count: length)
        use = .init(repeating: 0, count: length)
        pw = use; sw = use
        pos = .init(repeating: 0, count: length * 4)
        let n = ink.count
        for i in 0..<min(n, length) {
            pad[i] = 0
            use[i] = ink[i] ? 1 : 0
            pw[i] = Float(i + 1) / Float(n)
            sw[i] = Float(n - i) / Float(n)
            pos[i * 4] = Float(i) / Float(maxLen)
            pos[i * 4 + 1] = n > 1 ? Float(i) / Float(n - 1) : 0.5
            pos[i * 4 + 2] = i == 0 ? 1 : 0
            pos[i * 4 + 3] = i == n - 1 ? 1 : 0
        }
    }
}

public struct Spot: Sendable { public var quad: Quad; public var score: Double
    public init(quad: Quad, score: Double) { self.quad = quad; self.score = score } }

/// qts.model.decode.decode_query 的移植：阈值化 → 连通域 → 近处格子投票出四角 → 沿上下边拟合直线修正。
public enum QTSDecode {
    static let binLogit = Float(log(0.3 / 0.7)), minScore = 0.3, stride = 4.0

    /// value(channel, y, x)：0 为匹配 logit，1...12 为 signed-log 偏移。
    public static func decode(width w: Int, height h: Int, value: (Int, Int, Int) -> Float) -> [Spot] {
        var live = [Bool](repeating: false, count: w * h)
        var any = false
        for y in 0..<h { for x in 0..<w where value(0, y, x) > binLogit { live[y * w + x] = true; any = true } }
        guard any else { return [] }
        var out: [Spot] = []
        for start in 0..<(w * h) where live[start] {
            var cells = [start], i = 0
            live[start] = false
            while i < cells.count {
                let (cy, cx) = (cells[i] / w, cells[i] % w)
                for ny in max(0, cy - 1)...min(h - 1, cy + 1) { for nx in max(0, cx - 1)...min(w - 1, cx + 1) where live[ny * w + nx] {
                    live[ny * w + nx] = false
                    cells.append(ny * w + nx)
                } }
                i += 1
            }
            if let s = component(cells, w, value) { out.append(s) }
        }
        return out.sorted { $0.score > $1.score }
    }

    static func component(_ cells: [Int], _ w: Int, _ value: (Int, Int, Int) -> Float) -> Spot? {
        let m = cells.count
        let prob = cells.map { 1 / (1 + exp(-Double(value(0, $0 / w, $0 % w)))) }
        let core = max(1, Int((0.5 * Double(m)).rounded(.up)))
        let score = prob.sorted(by: >).prefix(core).reduce(0, +) / Double(core)
        guard score >= minScore else { return nil }
        // votes[m][6]：四角 + 上边 + 下边
        var votes = [[CGPoint]](), dist = [[Double]](), heights = [Double]()
        for c in cells {
            let (y, x) = (c / w, c % w)
            var v = [CGPoint](), d = [Double](), off = [(Double, Double)]()
            for k in 0..<6 {
                let dx = expand(value(1 + 2 * k, y, x)), dy = expand(value(2 + 2 * k, y, x))
                off.append((dx, dy))
                d.append(hypot(dx, dy))
                v.append(CGPoint(x: (Double(x) + 0.5) * stride + dx, y: (Double(y) + 0.5) * stride + dy))
            }
            votes.append(v); dist.append(d)
            heights.append(hypot(off[4].0 - off[5].0, off[4].1 - off[5].1))
        }
        let height = median(heights), href = max(height, stride)
        let take = max(1, Int((0.25 * Double(m)).rounded(.up)))
        var corner = [CGPoint]()
        for c in 0..<4 {
            let order = (0..<m).sorted { dist[$0][c] < dist[$1][c] }
            let within = order.prefix { dist[$0][c] < 3 * href }.count
            var near = Array(order.prefix(min(take, max(within, min(8, m)))))
            if near.count >= 3 {
                let mx = median(near.map { votes[$0][c].x }), my = median(near.map { votes[$0][c].y })
                let ok = near.filter { hypot(votes[$0][c].x - mx, votes[$0][c].y - my) <= 0.3 * href }
                if !ok.isEmpty { near = ok }
            }
            corner.append(mean(near.map { (votes[$0][c], prob[$0]) }))
        }
        let length = (distance(corner[0], corner[1]) + distance(corner[3], corner[2])) / 2
        for (edge, a, b) in [(4, 0, 1), (5, 3, 2)] {
            let pts = (0..<m).map { (votes[$0][edge], prob[$0]) }
            let c0 = mean(pts)
            var dir: CGPoint
            if m >= 6, length > 2.5 * max(height, 1) {
                var (sxx, sxy, syy) = (0.0, 0.0, 0.0)
                for (p, k) in pts { let dx = p.x - c0.x, dy = p.y - c0.y; sxx += k * dx * dx; sxy += k * dx * dy; syy += k * dy * dy }
                let t = 0.5 * atan2(2 * sxy, sxx - syy)
                dir = CGPoint(x: cos(t), y: sin(t))
            } else {
                let n = distance(corner[a], corner[b])
                guard n > 1e-6 else { continue }
                dir = CGPoint(x: (corner[b].x - corner[a].x) / n, y: (corner[b].y - corner[a].y) / n)
            }
            for k in [a, b] {
                let t = (corner[k].x - c0.x) * dir.x + (corner[k].y - c0.y) * dir.y
                corner[k] = CGPoint(x: c0.x + t * dir.x, y: c0.y + t * dir.y)
            }
        }
        return Spot(quad: Quad(corner[0], corner[1], corner[2], corner[3]), score: score)
    }

    static func expand(_ v: Float) -> Double { let x = Double(v); return (x < 0 ? -4 : 4) * expm1(min(abs(x), 7.5)) }
    static func median(_ v: [Double]) -> Double {
        let s = v.sorted(), n = s.count
        return n % 2 == 1 ? s[n / 2] : (s[n / 2 - 1] + s[n / 2]) / 2
    }
    static func mean(_ v: [(CGPoint, Double)]) -> CGPoint {
        let w = v.reduce(0) { $0 + $1.1 }
        return CGPoint(x: v.reduce(0) { $0 + $1.0.x * $1.1 } / w, y: v.reduce(0) { $0 + $1.0.y * $1.1 } / w)
    }
}
