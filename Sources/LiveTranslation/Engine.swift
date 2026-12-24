import CoreGraphics
import CoreVideo
import Foundation
import LiveCore

struct Sticker { let id: Int, image: CGImage, box: CGRect, transform: Similarity }

/// 把四件事按各自的节奏串起来：OCR 读、QTS 盯、离线初稿、LLM 精修。
final class Engine: @unchecked Sendable {
    struct Options { var target = "zh-Hans", app = "", llm = LLMConfig(), glossary: [String: String] = [:] }
    final class Look { var print: [UInt8] = [], spotted = -1.0, revision = -1, palette: Palette?, imageKey = "", image: CGImage? }
    struct Stats { var ocr = 0, ocrMs = 0.0, spot = 0, spotMs = 0.0, llmError: String? }

    let tracker = Tracker()
    let spotter: Spotter?
    var options = Options() { didSet { if oldValue.llm != options.llm { stats.llmError = nil } } }
    var stats = Stats()
    var onChange: (() -> Void)?
    private let lock = NSRecursiveLock(), reader = Reader(), offline = OfflineTranslator()
    static let cache = TranslationCache(url: Paths.support.appending(path: "cache.jsonl"))
    private var context: [String] = [], lastRead: [UInt8] = [], lastReadAt = -10.0, lost = false, previous: Frame?

    init(spotter: Spotter?) { self.spotter = spotter }
    private func look(_ b: Block) -> Look { if let l = b.userInfo as? Look { return l }; let l = Look(); b.userInfo = l; return l }

    /// 系统第一次为本程序装载 OCR 模型可能要几十秒，放在启动时做掉。
    func warmUp() async {
        warmStarted = now()
        async let upgraded: Void? = spotter?.upgrade(models: Paths.models)
        let t = now(), text = Paragraph(lines: [OCRLine("Press any key to start", CGRect(x: 40, y: 40, width: 420, height: 34))])
        guard let img = Painter.image(text.lines[0].text, text, Palette(background: SIMD3(0, 0, 0), foreground: SIMD3(255, 255, 255)), scale: 1) else { return }
        var pb: CVPixelBuffer?
        CVPixelBufferCreate(nil, 640, 360, kCVPixelFormatType_32BGRA, [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &pb)
        guard let pb else { return }
        CVPixelBufferLockBaseAddress(pb, [])
        let g = CGContext(data: CVPixelBufferGetBaseAddress(pb), width: 640, height: 360, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(pb), space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
        g?.setFillColor(CGColor(gray: 0, alpha: 1)); g?.fill(CGRect(x: 0, y: 0, width: 640, height: 360))
        g?.draw(img, in: CGRect(x: 40, y: 280, width: img.width, height: img.height))
        CVPixelBufferUnlockBaseAddress(pb, [])
        let f = Frame(buffer: pb, time: 0)
        let lines = (try? await reader.read(f)) ?? []
        let t1 = now()
        let spots = (try? spotter?.spot(["Press any key to start"], in: f, region: CGRect(x: 0, y: 0, width: 640, height: 360))) ?? []
        let t2 = now()
        _ = await offline.translate(["Hello"], target: options.target)
        log.info("预热：OCR \(Int((t1 - t) * 1000)) ms（\(lines.map(\.text).joined(separator: "/"), privacy: .public)），QTS \(Int((t2 - t1) * 1000)) ms（\(spots.first?.count ?? 0) 处），离线翻译 \(Int((now() - t2) * 1000)) ms")
        _ = await upgraded
        if !lines.isEmpty { Warmth.done = true }
        warmth = String(format: "OCR %.1fs · QTS %.1fs（%d 处）· 离线翻译 %.1fs", t1 - t, t2 - t1, spots.first?.count ?? 0, now() - t2)
    }
    private(set) var warmth = "", warmStarted = 0.0

    // MARK: 读
    /// 画面有变化才值得再读一次。
    func shouldRead(_ f: Frame) -> Bool {
        lock.withLock {
            guard f.time - lastReadAt >= 0.25 else { return false }
            if lost || lastRead.isEmpty || f.time - lastReadAt > 3 { return true }
            let p = global(f)
            return p.count != lastRead.count || zip(p, lastRead).lazy.filter { abs(Int($0) - Int($1)) > 24 }.prefix(3).count == 3
        }
    }
    private func global(_ f: Frame) -> [UInt8] {
        (0..<12).flatMap { r in f.fingerprint(CGRect(x: 0, y: Double(r) / 12 * Double(f.height), width: Double(f.width), height: Double(f.height) / 12)) }
    }
    func read(_ f: Frame) async -> [Paragraph] {
        lock.withLock { lastReadAt = f.time; lastRead = global(f); lost = false }
        let t = now()
        do {
            let p = Layout.paragraphs(try await reader.read(f))
            lock.withLock { stats.ocr += 1; stats.ocrMs = (now() - t) * 1000 }
            return p
        } catch { log.error("OCR 失败：\(error.localizedDescription, privacy: .public)"); return [] }
    }
    func ingest(_ p: [Paragraph], from f: Frame) {
        lock.withLock {
            tracker.ingest(p, capturedAt: f.time, frame: f.size)
            for b in tracker.blocks {
                let l = look(b)
                if l.revision != b.revision || l.palette == nil { l.palette = Painter.palette(b.paragraph, in: f); l.revision = b.revision; l.print = [] }
            }
        }
        calibrate(f)
    }
    private func calibrate(_ f: Frame) {
        guard let spotter else { return }
        let todo = lock.withLock { tracker.blocks.filter { tracker.needsCalibration($0) && $0.visible && TextTools.needsTranslation($0.text, target: options.target) }
            .compactMap { b in b.spotQuery(maxLen: spotter.meta.length).map { (b, $0, region([b], f)) } } }
        // 太多就先管最先出现的，剩下的由下一次 OCR 补
        for i in stride(from: 0, to: min(todo.count, spotter.meta.k * 3), by: spotter.meta.k) {
            let part = Array(todo[i..<min(i + spotter.meta.k, todo.count)])
            guard let r = try? spotter.spot(part.map(\.1), in: f, region: part.reduce(.null) { $0.union($1.2) }) else { return }
            lock.withLock { for ((b, _, _), s) in zip(part, r) { tracker.calibrate(b, spots: s, capturedAt: f.time) } }
        }
    }
    private func region(_ blocks: [Block], _ f: Frame) -> CGRect {
        blocks.reduce(CGRect.null) { let m = max(5 * $1.lineHeight, 90); return $0.union($1.quad.bounds.insetBy(dx: -m, dy: -m)) }.intersection(CGRect(origin: .zero, size: f.size)).integral
    }

    // MARK: 盯
    /// 只有所在区域像素变了的文字才查；静止界面零推理。
    func track(_ f: Frame) {
        lock.lock()
        var dirty: [Block] = []
        for b in tracker.blocks {
            let l = look(b), p = f.fingerprint(b.quad.bounds), d = difference(p, l.print)
            if l.print.isEmpty || d > 3 || !b.visible { dirty.append(b) }
            else { b.hold(at: f.time) }
            if l.print.isEmpty { l.print = p }
        }
        guard let spotter else { lock.unlock(); return }
        var picked: [(Block, String)] = []
        // 正在动的优先，每帧都量；剩下的名额轮流给静止的
        let moving = Set(dirty.filter { $0.isMoving(at: f.time) }.map(\.id))
        for b in dirty.sorted(by: { (moving.contains($0.id) ? 0 : 1, look($0).spotted) < (moving.contains($1.id) ? 0 : 1, look($1).spotted) }) where TextTools.needsTranslation(b.text, target: options.target) {
            if let q = b.spotQuery(maxLen: spotter.meta.length) { if picked.count < spotter.meta.k { picked.append((b, q)) } }
            else if difference(f.fingerprint(b.quad.bounds), look(b).print) > 25 { tracker.hide(b); lost = true }
        }
        let region = region(picked.map(\.0), f)
        lock.unlock()
        guard !picked.isEmpty, !region.isNull, region.width > 8, region.height > 8 else { return }
        do {
            let spots = try spotter.spot(picked.map(\.1), in: f, region: region)
            lock.withLock {
                for ((b, _), s) in zip(picked, spots) {
                    let was = b.visible
                    let area = b.quad.bounds, prior = previous
                    tracker.observe(b, spots: s, at: f.time) { guess in
                        // 上一次观测必须正好是上一帧，否则位移对不上
                        guard let prior, prior.size == f.size, b.lastObserved == prior.time else { return nil }
                        return register(prior, f, area, around: guess)
                    }
                    if was, !b.visible { lost = true }
                    let l = look(b)
                    l.spotted = f.time
                    if b.visible { l.print = f.fingerprint(b.quad.bounds) }
                }
                previous = f
                stats.spot += 1; stats.spotMs = spotter.lastMs
            }
        } catch { log.error("QTS 失败：\(error.localizedDescription, privacy: .public)") }
    }

    // MARK: 译
    /// draft 在初稿就绪时先回调一次，精修完成后再回调。
    func translatePending() async {
        let (jobs, opt, ctx) = lock.withLock { () -> ([(id: Int, rev: Int, text: String)], Options, [String]) in
            let p = tracker.takePending(target: options.target).map { (id: $0.block.id, rev: $0.revision, text: $0.text) }
            let c = Array(context.suffix(12))
            context = Array((context + p.map(\.text)).suffix(40))
            return (p, options, c)
        }
        guard !jobs.isEmpty else { return }
        let fine = "\(opt.llm.model)|\(opt.app)"
        func apply(_ j: (id: Int, rev: Int, text: String), _ s: String, _ refined: Bool) { lock.withLock { tracker.apply(s, to: j.id, revision: j.rev, refined: refined) } }
        var rest: [(id: Int, rev: Int, text: String)] = []
        for j in jobs {
            if let g = opt.glossary[j.text] { apply(j, g, true) }
            else if opt.llm.ready, let hit = Self.cache[TranslationCache.key(j.text, engine: fine, target: opt.target)] { apply(j, hit, true) }
            else { rest.append(j) }
        }
        onChange?()
        guard !rest.isEmpty else { return }
        let todo = rest
        async let refined: [String?] = {
            guard opt.llm.ready else { return todo.map { _ in nil } }
            do {
                let r = try await LLMTranslator(config: opt.llm).translate(todo.map(\.text), context: ctx, target: opt.target, app: opt.app, glossary: opt.glossary)
                self.lock.withLock { self.stats.llmError = nil }
                return r
            } catch { self.lock.withLock { self.stats.llmError = error.localizedDescription }; log.error("LLM：\(error.localizedDescription, privacy: .public)"); return todo.map { _ in nil } }
        }()
        for (j, s) in zip(todo, await offline.translate(todo.map(\.text), target: opt.target)) { if let s { apply(j, s, false) } }
        onChange?()
        for (j, s) in zip(todo, await refined) { if let s { apply(j, s, true); Self.cache.set(TranslationCache.key(j.text, engine: fine, target: opt.target), s) } }
        onChange?()
    }

    // MARK: 贴
    /// 有译文的文字正在移动：该切到同步显示。
    func isMoving(at t: Double) -> Bool { lock.withLock { tracker.blocks.contains { $0.visible && $0.translation != nil && $0.isMoving(at: t) } } }
    func stickers(scale: CGFloat, at time: Double, known: Double = .infinity) -> [Sticker] {
        lock.withLock {
            tracker.blocks.compactMap { b -> Sticker? in
                guard b.visible, let t = b.translation, t != b.text else { return nil }
                let l = look(b)
                guard let c = l.palette else { return nil }
                let k = "\(t)|\(b.paragraph.rect)|\(b.revision)|\(scale)"
                if l.imageKey != k { l.image = Painter.image(t, b.paragraph, c, scale: scale); l.imageKey = k }
                return l.image.map { Sticker(id: b.id, image: $0, box: Painter.box(b.paragraph), transform: b.pose(at: time, known: known)) }
            }
        }
    }
    func reset() { lock.withLock { tracker.reset(); context = []; lastRead = []; lastReadAt = -10; previous = nil } }
}
