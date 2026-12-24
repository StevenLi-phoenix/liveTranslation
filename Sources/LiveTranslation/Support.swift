import CoreML
import CoreVideo
import Foundation
import OSLog

let log = Logger(subsystem: "local.livetranslation", category: "engine")
func now() -> Double { ProcessInfo.processInfo.systemUptime }

/// 一帧 BGRA 画面。
struct Frame: @unchecked Sendable {
    let buffer: CVPixelBuffer, time: Double
    var width: Int { CVPixelBufferGetWidth(buffer) }
    var height: Int { CVPixelBufferGetHeight(buffer) }
    var size: CGSize { CGSize(width: width, height: height) }
    func withPixels<T>(_ body: (UnsafePointer<UInt8>, Int) -> T) -> T {
        CVPixelBufferLockBaseAddress(buffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        return body(CVPixelBufferGetBaseAddress(buffer)!.assumingMemoryBound(to: UInt8.self), CVPixelBufferGetBytesPerRow(buffer))
    }
    /// 区域的稀疏亮度指纹，用来判断“这块变没变”。约 200 个点，微秒级。
    func fingerprint(_ r: CGRect) -> [UInt8] {
        let r = r.intersection(CGRect(origin: .zero, size: size))
        guard r.width >= 4, r.height >= 4 else { return [] }
        return withPixels { p, stride in
            var out = [UInt8](); out.reserveCapacity(240)
            for j in 0..<8 { for i in 0..<30 {
                let x = Int(r.minX + (CGFloat(i) + 0.5) / 30 * r.width), y = Int(r.minY + (CGFloat(j) + 0.5) / 8 * r.height)
                let q = p + min(y, height - 1) * stride + min(x, width - 1) * 4
                out.append(UInt8((Int(q[0]) * 29 + Int(q[1]) * 150 + Int(q[2]) * 77) >> 8))
            } }
            return out
        }
    }
}

func difference(_ a: [UInt8], _ b: [UInt8]) -> Double {
    guard a.count == b.count, !a.isEmpty else { return 255 }
    return Double(zip(a, b).reduce(0) { $0 + abs(Int($1.0) - Int($1.1)) }) / Double(a.count)
}

/// 系统按 app 身份、系统版本和模型文件的位置缓存编译结果；三者都没变才算热的。
enum Warmth {
    /// 首次编译 OCR 模型的典型耗时，用来画进度。
    static let expected = 27.0
    private static let build: String = {
        let m = Paths.models.appending(path: "Spotter.mlmodelc"), d = (try? m.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate
        return "\(ProcessInfo.processInfo.operatingSystemVersionString)|\(m.path)|\(d?.timeIntervalSince1970 ?? 0)"
    }()
    static var done: Bool {
        get { UserDefaults.standard.string(forKey: "warmedFor") == build }
        set { UserDefaults.standard.set(newValue ? build : nil, forKey: "warmedFor") }
    }
}

enum Paths {
    static let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appending(path: "LiveTranslation")
    /// 打包后在 Resources 里；开发时从可执行文件逐级向上找仓库的 Models。
    static let models: URL = {
        var dirs = [Bundle.main.resourceURL].compactMap { $0 }, d = URL(filePath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        for _ in 0..<7 { d = d.deletingLastPathComponent(); dirs.append(d) }
        return dirs.map { $0.appending(path: "Models") }.first { FileManager.default.fileExists(atPath: $0.appending(path: "meta.json").path) } ?? dirs[0].appending(path: "Models")
    }()
}

/// 抓屏缓冲由系统循环使用，压着不还会断流；需要留存的帧先拷进自己的池子。
final class FramePool: @unchecked Sendable {
    private var pool: CVPixelBufferPool?, size = CGSize.zero
    func copy(_ f: Frame) -> Frame? {
        if pool == nil || size != f.size {
            size = f.size
            let a = [kCVPixelBufferPixelFormatTypeKey: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey: f.width, kCVPixelBufferHeightKey: f.height, kCVPixelBufferIOSurfacePropertiesKey: [:]] as [CFString: Any]
            CVPixelBufferPoolCreate(nil, nil, a as CFDictionary, &pool)
        }
        var out: CVPixelBuffer?
        guard let pool, CVPixelBufferPoolCreatePixelBuffer(nil, pool, &out) == kCVReturnSuccess, let out else { return nil }
        CVPixelBufferLockBaseAddress(f.buffer, .readOnly); CVPixelBufferLockBaseAddress(out, [])
        defer { CVPixelBufferUnlockBaseAddress(f.buffer, .readOnly); CVPixelBufferUnlockBaseAddress(out, []) }
        let s = CVPixelBufferGetBytesPerRow(f.buffer), d = CVPixelBufferGetBytesPerRow(out), a = CVPixelBufferGetBaseAddress(f.buffer)!, b = CVPixelBufferGetBaseAddress(out)!
        if s == d { memcpy(b, a, s * f.height) } else { for y in 0..<f.height { memcpy(b + y * d, a + y * s, min(s, d)) } }
        CVBufferPropagateAttachments(f.buffer, out)
        return Frame(buffer: out, time: f.time)
    }
}

/// 前后两帧同一块区域的亚像素位移。guess 是粗略位移，只在它周围 ±7 像素搜索。
func register(_ a: Frame, _ b: Frame, _ area: CGRect, around guess: CGPoint) -> CGPoint? {
    let R = 7, gx = Int(guess.x.rounded()), gy = Int(guess.y.rounded()), W = a.width, H = a.height
    // 两帧里都要完整落在画面内
    let x0 = max(Int(area.minX), R + 1 - gx, 0), x1 = min(Int(area.maxX), W - R - 2 - gx, W - 1)
    let y0 = max(Int(area.minY), R + 1 - gy, 0), y1 = min(Int(area.maxY), H - R - 2 - gy, H - 1)
    guard x1 - x0 > 24, y1 - y0 > 8 else { return nil }
    let sx = max(1, (x1 - x0) / 130), sy = max(1, (y1 - y0) / 26), n = 2 * R + 1
    return a.withPixels { pa, sa in b.withPixels { pb, sb in
        // 绿通道近似亮度
        var pts = [(Int, Int)](); pts.reserveCapacity(4000)
        for y in stride(from: y0, to: y1, by: sy) { for x in stride(from: x0, to: x1, by: sx) { pts.append((Int(pa[y * sa + x * 4 + 1]), (y + gy) * sb + (x + gx) * 4 + 1)) } }
        let mean = pts.reduce(0) { $0 + $1.0 } / pts.count, energy = pts.reduce(0) { $0 + ($1.0 - mean) * ($1.0 - mean) }
        guard energy > pts.count * 60 else { return nil }  // 太平，没有可配准的纹理
        var cost = [Int](repeating: 0, count: n * n), best = 0
        for j in 0..<n { for i in 0..<n {
            let off = (j - R) * sb + (i - R) * 4
            var s = 0
            for (v, k) in pts { let d = v - Int(pb[k + off]); s += d * d }
            cost[j * n + i] = s
            if s < cost[best] { best = j * n + i }
        } }
        let bi = best % n, bj = best / n
        guard bi > 0, bi < n - 1, bj > 0, bj < n - 1, cost[best] * 4 < energy else { return nil }
        func sub(_ l: Int, _ c: Int, _ r: Int) -> Double { let d = Double(l - 2 * c + r); return d < 1 ? 0 : 0.5 * Double(l - r) / d }
        return CGPoint(x: Double(gx + bi - R) + sub(cost[best - 1], cost[best], cost[best + 1]), y: Double(gy + bj - R) + sub(cost[best - n], cost[best], cost[best + n]))
    } }
}
