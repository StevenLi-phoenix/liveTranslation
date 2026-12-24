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
                let fx: CGFloat = (CGFloat(i) + 0.5) / 30, fy: CGFloat = (CGFloat(j) + 0.5) / 8
                let x: Int = min(Int(r.minX + fx * r.width), width - 1), y: Int = min(Int(r.minY + fy * r.height), height - 1)
                let q = p + (y * stride + x * 4)
                let b = Int(q[0]) * 29, g = Int(q[1]) * 150, red = Int(q[2]) * 77
                out.append(UInt8((b + g + red) >> 8))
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

/// 前后两帧同一块区域的亚像素位移。先在 guess 周围 ±36 像素粗搜，再在最优点附近细搜。
/// 平坦、被遮挡或变了内容时返回 nil。
func register(_ a: Frame, _ b: Frame, _ area: CGRect, around guess: CGPoint) -> CGPoint? {
    let gx = Int(guess.x.rounded()), gy = Int(guess.y.rounded()), W = a.width, H = a.height, step = 3, N = 12, R = 3, reach = step * N + R + 1
    let sa = CVPixelBufferGetBytesPerRow(a.buffer), sb = CVPixelBufferGetBytesPerRow(b.buffer)
    // 两帧里都要完整落在画面内；靠边时裁掉够不着的部分
    let x0 = max(Int(area.minX), 0, reach - gx), x1 = min(Int(area.maxX), W - 1, W - 1 - reach - gx)
    let y0 = max(Int(area.minY), 0, reach - gy), y1 = min(Int(area.maxY), H - 1, H - 1 - reach - gy)
    guard x1 - x0 > 24, y1 - y0 > 8 else { return nil }
    return a.withPixels { pa, _ in b.withPixels { pb, _ in
        // 绿通道近似亮度
        func samples(_ nx: Int, _ ny: Int) -> (v: [Int32], k: [Int]) {
            let sx = max(1, (x1 - x0) / nx), sy = max(1, (y1 - y0) / ny)
            var v = [Int32](), k = [Int]()
            for y in stride(from: y0, to: y1, by: sy) { for x in stride(from: x0, to: x1, by: sx) { v.append(Int32(pa[y * sa + x * 4 + 1])); k.append((y + gy) * sb + (x + gx) * 4 + 1) } }
            return (v, k)
        }
        func cost(_ s: (v: [Int32], k: [Int]), _ dx: Int, _ dy: Int, limit: Int = .max) -> Int {
            let off = dy * sb + dx * 4, n = s.v.count
            var sum = 0
            s.v.withUnsafeBufferPointer { v in s.k.withUnsafeBufferPointer { k in
                var i = 0
                while i < n {
                    let e = min(i + 64, n)
                    while i < e { let d = v[i] - Int32(pb[k[i] + off]); sum += Int(d &* d); i += 1 }
                    if sum > limit { return }  // 已经不可能更好
                }
            } }
            return sum
        }
        let fine = samples(130, 26)
        let mean = fine.v.reduce(0) { $0 + Int($1) } / fine.v.count, energy = fine.v.reduce(0) { $0 + (Int($1) - mean) * (Int($1) - mean) }
        guard energy > fine.v.count * 60 else { return nil }
        var bx = 0, by = 0
        // 匀速时 guess 已经够准，直接细搜；对不上才粗搜
        if cost(fine, 0, 0) * 5 > energy {
            let coarse = samples(60, 14)
            var best = Int.max
            for j in -N...N { for i in -N...N { let c = cost(coarse, i * step, j * step, limit: best); if c < best { best = c; bx = i * step; by = j * step } } }
        }
        for _ in 0..<3 {  // 细搜命中边界就挪过去再搜
            var best = Int.max, ox = 0, oy = 0
            for j in -R...R { for i in -R...R where abs(bx + i) < reach && abs(by + j) < reach { let c = cost(fine, bx + i, by + j, limit: best); if c < best { best = c; ox = i; oy = j } } }
            bx += ox; by += oy
            if abs(ox) < R, abs(oy) < R {
                guard best * 4 < energy else { return nil }
                func sub(_ l: Int, _ r: Int) -> Double { let d = Double(l - 2 * best + r); return d < 1 ? 0 : 0.5 * Double(l - r) / d }
                return CGPoint(x: Double(gx + bx) + sub(cost(fine, bx - 1, by), cost(fine, bx + 1, by)), y: Double(gy + by) + sub(cost(fine, bx, by - 1), cost(fine, bx, by + 1)))
            }
        }
        return nil
    } }
}
