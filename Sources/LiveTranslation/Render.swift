import AVFoundation
import CoreGraphics
import Foundation
import ImageIO
import LiveCore

/// 离线模式：视频进，贴好译文的视频出。时间轴按视频时间走，OCR 结果照真实延迟迟到，和实时效果一致。
enum Render {
    /// 单张图片：识别、翻译、贴字一次，输出 PNG，并列出每段的原文与译文。
    static func image(input: URL, output: URL, options: Engine.Options) async throws {
        guard let src = CGImageSourceCreateWithURL(input as CFURL, nil), let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { throw CocoaError(.fileReadCorruptFile) }
        let W = img.width, H = img.height, engine = Engine(spotter: try? Spotter(models: Paths.models))
        engine.options = options
        var pb: CVPixelBuffer?
        CVPixelBufferCreate(nil, W, H, kCVPixelFormatType_32BGRA, [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &pb)
        guard let pb else { throw CocoaError(.fileReadUnknown) }
        CVPixelBufferLockBaseAddress(pb, [])
        let g = CGContext(data: CVPixelBufferGetBaseAddress(pb), width: W, height: H, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(pb), space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
        g.setFillColor(CGColor(gray: 0, alpha: 1)); g.fill(CGRect(x: 0, y: 0, width: W, height: H))
        g.draw(img, in: CGRect(x: 0, y: 0, width: W, height: H))
        CVPixelBufferUnlockBaseAddress(pb, [])
        let f = Frame(buffer: pb, time: 0)
        for _ in 0..<(Reader.wantsZoom(f.size) ? 2 : 1) { engine.ingest(await engine.read(f), from: f); engine.spot(f) }
        let p = engine.tracker.blocks
        await engine.translatePending()
        let stickers = engine.stickers(scale: 1, at: 0)
        g.translateBy(x: 0, y: CGFloat(H)); g.scaleBy(x: 1, y: -1)
        for s in stickers {
            g.saveGState()
            g.concatenate(CGAffineTransform(a: s.transform.a, b: s.transform.b, c: -s.transform.b, d: s.transform.a, tx: s.transform.tx, ty: s.transform.ty))
            g.translateBy(x: s.box.minX, y: s.box.maxY); g.scaleBy(x: 1, y: -1)
            g.draw(s.image, in: CGRect(origin: .zero, size: s.box.size))
            g.restoreGState()
        }
        guard let out = g.makeImage(), let d = CGImageDestinationCreateWithURL(output as CFURL, "public.png" as CFString, 1, nil) else { throw CocoaError(.fileWriteUnknown) }
        CGImageDestinationAddImage(d, out, nil)
        guard CGImageDestinationFinalize(d) else { throw CocoaError(.fileWriteUnknown) }
        print("\(W)x\(H)｜OCR \(Int(engine.stats.ocrMs)) ms｜\(p.count) 段，贴 \(stickers.count) 段｜LLM \(engine.stats.llmError ?? (options.llm.ready ? "正常" : "未启用"))")
        for b in engine.tracker.blocks { print("[\(b.paragraph.lines.count) 行] \(b.text)\n    → \(b.translation.map { TextTools.isRedundant($0, of: b.text) ? "（保留原文）" : $0 } ?? "（不译）")") }
    }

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
        var pending: (Frame, [Paragraph], Double)?, n = 0, spotMs = [Double](), ocrMs = [Double](), lastSpot = 0, rows: [[String: Any]] = [], held: [(CVPixelBuffer, Double)] = []
        let delay = latency > 0 ? 0 : Session.delay
        func context(_ b: CVPixelBuffer) -> CGContext {
            CGContext(data: CVPixelBufferGetBaseAddress(b), width: W, height: H, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(b), space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
        }
        var written = 0
        func emit(_ b: CVPixelBuffer, _ t: Double, known: Double) async throws {
            rows.append(["t": t, "blocks": engine.tracker.blocks.filter { $0.visible && $0.translation != nil }.map { b in let q = b.pose(at: t, known: known).apply(Quad(b.paragraph.rect)).center; return ["text": b.text, "x": q.x, "y": q.y] as [String: Any] }])
            CVPixelBufferLockBaseAddress(b, [])
            let g = context(b)
            g.translateBy(x: 0, y: CGFloat(H)); g.scaleBy(x: 1, y: -1)
            for s in engine.stickers(scale: 2, at: t, known: known) {
                g.saveGState()
                g.concatenate(CGAffineTransform(a: s.transform.a, b: s.transform.b, c: -s.transform.b, d: s.transform.a, tx: s.transform.tx, ty: s.transform.ty))
                g.translateBy(x: s.box.minX, y: s.box.maxY); g.scaleBy(x: 1, y: -1)
                g.draw(s.image, in: CGRect(origin: .zero, size: s.box.size))
                g.restoreGState()
            }
            CVPixelBufferUnlockBaseAddress(b, [])
            while !win.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(5)) }
            ad.append(b, withPresentationTime: CMTime(value: CMTimeValue(written), timescale: CMTimeScale(fps)))
            written += 1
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
            engine.flow(f)
            if n % 2 == 0 { engine.spot(f) }  // 实时约 25 次/秒
            if engine.stats.spot != lastSpot { lastSpot = engine.stats.spot; spotMs.append(engine.stats.spotMs) }
            CVPixelBufferUnlockBaseAddress(b!, [])
            held.append((b!, t))
            while let (b, at) = held.first, at <= t - delay + 1e-6 { held.removeFirst(); try await emit(b, at, known: latency > 0 ? t - latency : .infinity) }
            n += 1
        }
        for (b, at) in held { try await emit(b, at, known: .infinity) }
        if let dump { try JSONSerialization.data(withJSONObject: rows).write(to: dump) }
        win.markAsFinished(); await writer.finishWriting()
        func mid(_ v: [Double]) -> Int { v.isEmpty ? 0 : Int(v.sorted()[v.count / 2]) }
        print("帧 \(n)｜OCR \(ocrMs.count) 次，中位 \(mid(ocrMs)) ms｜QTS \(spotMs.count) 次，中位 \(mid(spotMs)) ms｜LLM \(engine.stats.llmError ?? (options.llm.ready ? "正常" : "未启用"))")
        for b in engine.tracker.blocks { print("  \(b.text)  →  \(b.translation ?? "-")") }
        if writer.status != .completed { throw writer.error ?? URLError(.unknown) }
    }
}
