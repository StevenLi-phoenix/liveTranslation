import AVFoundation
import CoreGraphics
import Foundation
import LiveCore

/// 离线模式：视频进，贴好译文的视频出。时间轴按视频时间走，OCR 结果照真实延迟迟到，和实时效果一致。
enum Render {
    static func run(input: URL, output: URL, start: Double, duration: Double, crop: CGRect?, options: Engine.Options, fps: Double, dump: URL?, latency: Double) async throws {
        let engine = Engine(spotter: try Spotter(models: Paths.models))
        engine.options = options
        await engine.warmUp()
        print("预热 \(engine.warmth)")
        let asset = AVURLAsset(url: input), track = try await asset.loadTracks(withMediaType: .video)[0], size = try await track.load(.naturalSize)
        let reader = try AVAssetReader(asset: asset)
        reader.timeRange = CMTimeRange(start: CMTime(seconds: start, preferredTimescale: 600), duration: CMTime(seconds: duration, preferredTimescale: 600))
        let out = AVAssetReaderTrackOutput(track: track, outputSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA])
        reader.add(out); reader.startReading()
        let area = crop ?? CGRect(origin: .zero, size: size), W = Int(area.width) & ~1, H = Int(area.height) & ~1
        try? FileManager.default.removeItem(at: output)
        let writer = try AVAssetWriter(outputURL: output, fileType: .mp4)
        let win = AVAssetWriterInput(mediaType: .video, outputSettings: [AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: W, AVVideoHeightKey: H])
        let attrs: [String: Any] = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H, kCVPixelBufferCGImageCompatibilityKey as String: true, kCVPixelBufferCGBitmapContextCompatibilityKey as String: true]
        let ad = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: win, sourcePixelBufferAttributes: attrs)
        writer.add(win); writer.startWriting(); writer.startSession(atSourceTime: .zero)
        var pending: (Frame, [Paragraph], Double)?, n = 0, spotMs = [Double](), ocrMs = [Double](), lastSpot = 0, rows: [[String: Any]] = []
        func context(_ b: CVPixelBuffer) -> CGContext {
            CGContext(data: CVPixelBufferGetBaseAddress(b), width: W, height: H, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(b), space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
        }
        while let sb = out.copyNextSampleBuffer(), let src = CMSampleBufferGetImageBuffer(sb) {
            let t = CMSampleBufferGetPresentationTimeStamp(sb).seconds - start
            guard t >= Double(n) / fps - 1e-3 else { continue }
            var a: CVPixelBuffer?, b: CVPixelBuffer?
            CVPixelBufferCreate(nil, W, H, kCVPixelFormatType_32BGRA, attrs as CFDictionary, &a); CVPixelBufferCreate(nil, W, H, kCVPixelFormatType_32BGRA, attrs as CFDictionary, &b)
            CVPixelBufferLockBaseAddress(src, .readOnly); CVPixelBufferLockBaseAddress(a!, []); CVPixelBufferLockBaseAddress(b!, [])
            let ss = CVPixelBufferGetBytesPerRow(src), ds = CVPixelBufferGetBytesPerRow(a!), sp = CVPixelBufferGetBaseAddress(src)!
            for y in 0..<H { for d in [a!, b!] { memcpy(CVPixelBufferGetBaseAddress(d)! + y * ds, sp + (y + Int(area.minY)) * ss + Int(area.minX) * 4, W * 4) } }
            CVPixelBufferUnlockBaseAddress(src, .readOnly); CVPixelBufferUnlockBaseAddress(a!, [])
            let f = Frame(buffer: a!, time: t)
            if let p = pending, t >= p.2 { engine.ingest(p.1, from: p.0); pending = nil; await engine.translatePending() }
            if pending == nil, engine.shouldRead(f) { let p = await engine.read(f); ocrMs.append(engine.stats.ocrMs); pending = (f, p, t + engine.stats.ocrMs / 1000) }
            engine.track(f)
            if engine.stats.spot != lastSpot { lastSpot = engine.stats.spot; spotMs.append(engine.stats.spotMs) }
            rows.append(["t": t, "blocks": engine.tracker.blocks.filter { $0.visible && $0.translation != nil }.map { b in let q = b.predicted(at: t, known: t - latency).apply(Quad(b.paragraph.rect)).center; return ["text": b.text, "x": q.x, "y": q.y] as [String: Any] }])
            let g = context(b!)
            g.translateBy(x: 0, y: CGFloat(H)); g.scaleBy(x: 1, y: -1)
            for s in engine.stickers(scale: 2, at: t, known: t - latency) {
                g.saveGState()
                g.concatenate(CGAffineTransform(a: s.transform.a, b: s.transform.b, c: -s.transform.b, d: s.transform.a, tx: s.transform.tx, ty: s.transform.ty))
                g.translateBy(x: s.box.minX, y: s.box.maxY); g.scaleBy(x: 1, y: -1)
                g.draw(s.image, in: CGRect(origin: .zero, size: s.box.size))
                g.restoreGState()
            }
            CVPixelBufferUnlockBaseAddress(b!, [])
            while !win.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(5)) }
            ad.append(b!, withPresentationTime: CMTime(value: CMTimeValue(n), timescale: CMTimeScale(fps)))
            n += 1
        }
        if let dump { try JSONSerialization.data(withJSONObject: rows).write(to: dump) }
        win.markAsFinished(); await writer.finishWriting()
        func mid(_ v: [Double]) -> Int { v.isEmpty ? 0 : Int(v.sorted()[v.count / 2]) }
        print("帧 \(n)｜OCR \(ocrMs.count) 次，中位 \(mid(ocrMs)) ms｜QTS \(spotMs.count) 次，中位 \(mid(spotMs)) ms｜LLM \(engine.stats.llmError ?? (options.llm.ready ? "正常" : "未启用"))")
        for b in engine.tracker.blocks { print("  \(b.text)  →  \(b.translation ?? "-")") }
        if writer.status != .completed { throw writer.error ?? URLError(.unknown) }
    }
}
