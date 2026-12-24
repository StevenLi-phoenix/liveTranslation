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

enum Paths {
    static let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appending(path: "LiveTranslation")
    /// 打包后在 Resources 里；开发时从可执行文件逐级向上找仓库的 Models。
    static let models: URL = {
        var dirs = [Bundle.main.resourceURL].compactMap { $0 }, d = URL(filePath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        for _ in 0..<7 { d = d.deletingLastPathComponent(); dirs.append(d) }
        return dirs.map { $0.appending(path: "Models") }.first { FileManager.default.fileExists(atPath: $0.appending(path: "meta.json").path) } ?? dirs[0].appending(path: "Models")
    }()
}
