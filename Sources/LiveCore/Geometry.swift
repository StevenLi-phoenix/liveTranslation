import Foundation
#if canImport(CoreGraphics)
import CoreGraphics
#endif

/// 四角按阅读方向：左上、右上、右下、左下。
public struct Quad: Equatable, Sendable {
    public var tl, tr, br, bl: CGPoint
    public init(_ tl: CGPoint, _ tr: CGPoint, _ br: CGPoint, _ bl: CGPoint) { (self.tl, self.tr, self.br, self.bl) = (tl, tr, br, bl) }
    public init(_ r: CGRect) {
        self.init(CGPoint(x: r.minX, y: r.minY), CGPoint(x: r.maxX, y: r.minY), CGPoint(x: r.maxX, y: r.maxY), CGPoint(x: r.minX, y: r.maxY))
    }
    public var points: [CGPoint] { [tl, tr, br, bl] }
    public var center: CGPoint { CGPoint(x: (tl.x + tr.x + br.x + bl.x) / 4, y: (tl.y + tr.y + br.y + bl.y) / 4) }
    public var height: CGFloat { (hypot(bl.x - tl.x, bl.y - tl.y) + hypot(br.x - tr.x, br.y - tr.y)) / 2 }
    public var width: CGFloat { (hypot(tr.x - tl.x, tr.y - tl.y) + hypot(br.x - bl.x, br.y - bl.y)) / 2 }
    public var bounds: CGRect {
        let xs = points.map(\.x), ys = points.map(\.y)
        return CGRect(x: xs.min()!, y: ys.min()!, width: xs.max()! - xs.min()!, height: ys.max()! - ys.min()!)
    }
}

/// 相似变换：x' = a·x − b·y + tx，y' = b·x + a·y + ty。
public struct Similarity: Equatable, Sendable {
    public var a, b, tx, ty: CGFloat
    public init(a: CGFloat = 1, b: CGFloat = 0, tx: CGFloat = 0, ty: CGFloat = 0) { (self.a, self.b, self.tx, self.ty) = (a, b, tx, ty) }
    public static let identity = Similarity()
    public var scale: CGFloat { hypot(a, b) }
    public var angle: CGFloat { atan2(b, a) }
    public func apply(_ p: CGPoint) -> CGPoint { CGPoint(x: a * p.x - b * p.y + tx, y: b * p.x + a * p.y + ty) }
    public func apply(_ q: Quad) -> Quad { Quad(apply(q.tl), apply(q.tr), apply(q.br), apply(q.bl)) }

    /// 四角对四角的最小二乘。单角误差被平均掉，比直接用检测框稳。
    public static func fit(_ from: Quad, _ to: Quad) -> Similarity {
        let c0 = from.center, c1 = to.center
        var num = (re: CGFloat(0), im: CGFloat(0)), den: CGFloat = 0
        for (p, q) in zip(from.points, to.points) {
            let (px, py, qx, qy) = (p.x - c0.x, p.y - c0.y, q.x - c1.x, q.y - c1.y)
            num.re += px * qx + py * qy
            num.im += px * qy - py * qx
            den += px * px + py * py
        }
        guard den > 1e-6 else { return Similarity(tx: c1.x - c0.x, ty: c1.y - c0.y) }
        let a = num.re / den, b = num.im / den
        return Similarity(a: a, b: b, tx: c1.x - a * c0.x + b * c0.y, ty: c1.y - b * c0.x - a * c0.y)
    }
}

public func iou(_ a: CGRect, _ b: CGRect) -> CGFloat {
    let i = a.intersection(b)
    guard !i.isNull else { return 0 }
    let inter = i.width * i.height
    return inter / max(a.width * a.height + b.width * b.height - inter, 1e-6)
}

public func distance(_ a: CGPoint, _ b: CGPoint) -> CGFloat { hypot(a.x - b.x, a.y - b.y) }
public extension CGRect { var mid: CGPoint { CGPoint(x: midX, y: midY) } }

public extension Similarity {
    var inverse: Similarity {
        let d = max(a * a + b * b, 1e-9), ia = a / d, ib = -b / d
        return Similarity(a: ia, b: ib, tx: -(ia * tx - ib * ty), ty: -(ib * tx + ia * ty))
    }
    /// 先做 self，再做 next。
    func then(_ n: Similarity) -> Similarity {
        let t = n.apply(CGPoint(x: tx, y: ty))
        return Similarity(a: n.a * a - n.b * b, b: n.b * a + n.a * b, tx: t.x, ty: t.y)
    }
}

public extension Similarity {
    /// 指定缩放和角度，并把点 c 放到 p。
    init(scale: CGFloat, angle: CGFloat, moving c: CGPoint, to p: CGPoint) {
        let a = scale * cos(angle), b = scale * sin(angle)
        self.init(a: a, b: b, tx: p.x - a * c.x + b * c.y, ty: p.y - b * c.x - a * c.y)
    }
}
