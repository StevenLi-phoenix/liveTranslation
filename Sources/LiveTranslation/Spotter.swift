import Accelerate
import CoreGraphics
import CoreML
import CoreVideo
import Foundation
import LiveCore

/// QTS：给一帧画面和若干字符串，返回每个字符串此刻的四角。查询是模型输入，换词不用重新编译。
final class Spotter {
    struct Meta: Decodable { let k, length, max_len, tok_dim: Int; let size: [Int] }
    struct Encoded { let tok: [Float], q: [Float], shape: QueryShape }
    let meta: Meta
    private var net: MLModel
    private let encoder: MLModel
    private let glyphs: Data, codepoints: [UInt32]
    private var cache: [String: Encoded] = [:]
    private var canvas: CGContext
    private let image, tok, q, pad, use, pos, pw, sw: MLMultiArray
    private let feed: MLDictionaryFeatureProvider
    private(set) var lastMs = 0.0
    private let lock = NSLock()

    init(models: URL) throws {
        meta = try JSONDecoder().decode(Meta.self, from: Data(contentsOf: models.appending(path: "meta.json")))
        let url = models.appending(path: "Spotter.mlmodelc"), cold = !Warmth.done
        net = try Self.load(url, cold ? .cpuAndGPU : .cpuAndNeuralEngine)
        let e = MLModelConfiguration(); e.computeUnits = .cpuOnly
        encoder = try MLModel(contentsOf: models.appending(path: "QueryEncoder.mlmodelc"), configuration: e)
        glyphs = try Data(contentsOf: models.appending(path: "glyphs.bin"), options: .mappedIfSafe)
        let n = Int(glyphs.withUnsafeBytes { $0.loadUnaligned(fromByteOffset: 4, as: UInt32.self) })
        codepoints = glyphs.withUnsafeBytes { b in (0..<n).map { b.loadUnaligned(fromByteOffset: 8 + $0 * 4, as: UInt32.self) } }
        let (w, h, K, L) = (meta.size[0], meta.size[1], meta.k as NSNumber, meta.length as NSNumber)
        canvas = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                           bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
        canvas.interpolationQuality = .medium
        func arr(_ s: [NSNumber]) throws -> MLMultiArray { try MLMultiArray(shape: s, dataType: .float16) }
        image = try arr([1, 3, h as NSNumber, w as NSNumber])
        tok = try arr([1, K, L, meta.tok_dim as NSNumber]); q = try arr([1, K, meta.tok_dim as NSNumber])
        pad = try arr([1, K, L]); use = try arr([1, K, L]); pos = try arr([1, K, L, 4]); pw = try arr([1, K, L]); sw = try arr([1, K, L])
        feed = try MLDictionaryFeatureProvider(dictionary: ["image": image, "tok": tok, "q": q, "pad": pad, "use": use, "pos": pos, "pw": pw, "sw": sw])
    }

    private static func load(_ url: URL, _ units: MLComputeUnits) throws -> MLModel {
        let c = MLModelConfiguration(); c.computeUnits = units
        return try MLModel(contentsOf: url, configuration: c)
    }
    /// 神经引擎版首次加载要编译约 10 秒，GPU 版不到 1 秒。冷启动先用 GPU，这里编好再换上。
    func upgrade(models: URL) async {
        guard !Warmth.done else { return }
        let t = now()
        guard let m = try? await Task.detached(priority: .userInitiated, operation: { try Self.load(models.appending(path: "Spotter.mlmodelc"), .cpuAndNeuralEngine) }).value else { return }
        lock.withLock { net = m }
        log.info("QTS 已换到神经引擎，编译 \(Int((now() - t) * 1000)) ms")
    }

    private func glyph(_ u: UInt32) -> Int? {
        var lo = 0, hi = codepoints.count
        while lo < hi { let m = (lo + hi) / 2; if codepoints[m] < u { lo = m + 1 } else { hi = m } }
        return lo < codepoints.count && codepoints[lo] == u ? 8 + codepoints.count * 4 + lo * 1024 : nil
    }

    func encode(_ s: String) throws -> Encoded? {
        if let e = cache[s] { return e }
        let us = Array(s.unicodeScalars), n = us.count, L = meta.length
        guard n > 0, n <= L else { return nil }
        let g = try MLMultiArray(shape: [L as NSNumber, 1, 32, 32], dataType: .float32), mask = try MLMultiArray(shape: [1, L as NSNumber], dataType: .float32)
        let back = try MLMultiArray(shape: [1, L as NSNumber], dataType: .int32), qlen = try MLMultiArray(shape: [1], dataType: .int32)
        let gp = g.dataPointer.assumingMemoryBound(to: Float.self)
        memset(gp, 0, L * 1024 * 4)
        var ink = [Bool]()
        for i in 0..<L {
            mask[i] = i < n ? 1 : 0
            back[i] = max(n - 1 - i, 0) as NSNumber
            guard i < n else { continue }
            ink.append(!us[i].properties.isWhitespace)
            guard ink[i] else { continue }
            guard let off = glyph(us[i].value) else { return nil }
            glyphs.withUnsafeBytes { b in for j in 0..<1024 { gp[i * 1024 + j] = Float(b[off + j]) / 255 } }
        }
        qlen[0] = n as NSNumber
        let o = try encoder.prediction(from: MLDictionaryFeatureProvider(dictionary: ["glyphs": g, "mask": mask, "back": back, "qlen": qlen]))
        func floats(_ k: String) -> [Float] { MLShapedArray<Float>(o.featureValue(for: k)!.multiArrayValue!).scalars.map { $0 } }
        let e = Encoded(tok: floats("tok"), q: floats("q"), shape: QueryShape(ink: ink, length: L, maxLen: meta.max_len))
        if cache.count > 2000 { cache.removeAll() }
        cache[s] = e
        return e
    }

    /// region：只看画面的这一块。小区域按原分辨率送进网络，4K 窗口里的小字也看得清。
    func spot(_ queries: [String], in frame: Frame, region: CGRect) throws -> [[Spot]] {
        lock.lock(); defer { lock.unlock() }
        let t0 = now(), (W, H, K, L, D) = (meta.size[0], meta.size[1], meta.k, meta.length, meta.tok_dim)
        let scale = min(1, min(CGFloat(W) / region.width, CGFloat(H) / region.height))
        CVPixelBufferLockBaseAddress(frame.buffer, .readOnly)
        let src = CGContext(data: CVPixelBufferGetBaseAddress(frame.buffer), width: frame.width, height: frame.height, bitsPerComponent: 8,
                            bytesPerRow: CVPixelBufferGetBytesPerRow(frame.buffer), space: canvas.colorSpace!,
                            bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)?.makeImage()
        CVPixelBufferUnlockBaseAddress(frame.buffer, .readOnly)
        canvas.setFillColor(CGColor(gray: 0, alpha: 1)); canvas.fill(CGRect(x: 0, y: 0, width: W, height: H))
        if let crop = src?.cropping(to: region) {
            let (w, h) = (region.width * scale, region.height * scale)
            canvas.draw(crop, in: CGRect(x: 0, y: CGFloat(H) - h, width: w, height: h))
        }
        let px = canvas.data!.assumingMemoryBound(to: UInt8.self), n = W * H
        let ip = image.dataPointer.assumingMemoryBound(to: Float16.self)
        for c in 0..<3 { let d = ip + c * n, s = px + (2 - c); for i in 0..<n { d[i] = Float16(s[i &* 4]) } }

        func put(_ a: MLMultiArray, _ k: Int, _ v: [Float]) { let p = a.dataPointer.assumingMemoryBound(to: Float16.self) + k * v.count; for i in 0..<v.count { p[i] = Float16(v[i]) } }
        var valid = [Bool]()
        for k in 0..<K {
            // 空槽重复第一条，输出直接忽略
            let e = try (k < queries.count ? encode(queries[k]) : nil)
            valid.append(e != nil)
            guard let x = try e ?? encode("Settings") else { continue }
            put(tok, k, x.tok); put(q, k, x.q); put(pad, k, x.shape.pad); put(use, k, x.shape.use); put(pos, k, x.shape.pos); put(pw, k, x.shape.pw); put(sw, k, x.shape.sw)
        }
        precondition(tok.count == K * L * D)
        let out = try net.prediction(from: feed).featureValue(for: "out")!.multiArrayValue!
        let st = out.strides.map(\.intValue), base = out.dataPointer.assumingMemoryBound(to: Float16.self)
        let used = (Int((region.width * scale / 4).rounded(.up)), Int((region.height * scale / 4).rounded(.up)))
        let res = queries.indices.map { k -> [Spot] in
            guard k < K, valid[k] else { return [] }
            return QTSDecode.decode(width: min(used.0, W / 4), height: min(used.1, H / 4)) { c, y, x in Float(base[(k * 13 + c) * st[1] + y * st[2] + x * st[3]]) }
                .map { s in
                    let m = Similarity(a: 1 / scale, b: 0, tx: region.minX, ty: region.minY)
                    return Spot(quad: m.apply(s.quad), score: s.score)
                }
        }
        lastMs = (now() - t0) * 1000
        return res
    }
}
