import CoreGraphics
import CoreVideo
import Foundation
import LiveCore

struct Sticker { let id: Int, image: CGImage, box: CGRect, transform: Similarity }

/// 把四件事按各自的节奏串起来：OCR 读、QTS 盯、离线初稿、LLM 精修。
final class Engine: @unchecked Sendable {
    struct Options { var target = "zh-Hans", app = "", llm = LLMConfig(), glossary: [String: String] = [:] }
    final class Look { var print: [UInt8] = [], spotted = -1.0, revision = -1, palette: Palette?, imageKey = "", image: CGImage?, velocity = CGPoint.zero, unsure = false }
    struct Stats { var flow = 0, flowMs = 0.0, ocr = 0, ocrMs = 0.0, spot = 0, spotMs = 0.0, llmError: String? }

    let tracker = Tracker()
    let spotter: Spotter?
    var options = Options() { didSet { if oldValue.llm != options.llm { stats.llmError = nil } } }
    var stats = Stats()
    var onChange: (() -> Void)?
    private let lock = NSRecursiveLock(), reader = Reader(), offline = OfflineTranslator()
    static let cache = TranslationCache(url: Paths.support.appending(path: "cache.jsonl"))
    private var forms: [String: (source: String, done: String)] = [:]  // 句子样式 → 最近一次的原文与译文，只变数字时套用
    private var context: [(text: String, done: String?)] = [], lastRead: [UInt8] = [], lastReadAt = -10.0, lost = false, zoomNext = false, settled = true, previous: Frame?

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
            // 小字画面静止时再用另一种尺寸补认一遍
            if lost || lastRead.isEmpty || !settled || f.time - lastReadAt > 3 { return true }
            let p = global(f)
            return p.count != lastRead.count || zip(p, lastRead).lazy.filter { abs(Int($0) - Int($1)) > 24 }.prefix(3).count == 3
        }
    }
    private func global(_ f: Frame) -> [UInt8] {
        (0..<12).flatMap { r in f.fingerprint(CGRect(x: 0, y: Double(r) / 12 * Double(f.height), width: Double(f.width), height: Double(f.height) / 12)) }
    }
    func read(_ f: Frame) async -> [Paragraph] {
        let zoomed = lock.withLock { () -> Bool in
            let g = global(f), same = g == lastRead, z = zoomNext && Reader.wantsZoom(f.size)
            lastReadAt = f.time; lastRead = g; lost = false
            settled = !Reader.wantsZoom(f.size) || (same && z)
            zoomNext.toggle()
            return z
        }
        let t = now()
        do {
            let p = Layout.paragraphs(try await reader.read(f, zoomed: zoomed))
            lock.withLock { stats.ocr += 1; stats.ocrMs = (now() - t) * 1000 }
            return p
        } catch { log.error("OCR 失败：\(error.localizedDescription, privacy: .public)"); return [] }
    }
    func ingest(_ p: [Paragraph], from f: Frame) {
        lock.withLock {
            let unchanged = Set(tracker.blocks.filter { b in
                let l = look(b)
                return b.visible && !l.print.isEmpty && difference(f.fingerprint(b.pose(at: f.time).apply(Quad(b.paragraph.rect)).bounds), l.print) < 2
            }.map(\.id))
            tracker.ingest(p, capturedAt: f.time, frame: f.size, unchanged: unchanged)
            for b in tracker.blocks {
                let l = look(b)
                if l.revision != b.revision || l.palette == nil { l.palette = Painter.palette(b.paragraph, in: f); l.revision = b.revision; l.print = [] }
            }
        }
        calibrate(f)
    }
    private func calibrate(_ f: Frame) {
        guard let spotter else { return }
        let todo = lock.withLock {
            tiles(tracker.blocks.filter { tracker.needsCalibration($0) && $0.visible && TextTools.needsTranslation($0.text, target: options.target) }
                .compactMap { b in b.spotQuery(maxLen: spotter.meta.length).map { (b, $0) } }, f, spotter).map { ($0.items, $0.region, $0.items.map(\.0.epoch)) }
        }
        // 太多就先管最先出现的，剩下的由下一次 OCR 补
        for (items, region, epochs) in todo.prefix(8) {
            guard let r = try? spotter.spot(items.map(\.1), in: f, region: region) else { return }
            lock.withLock { for (((b, _), s), e) in zip(zip(items, r), epochs) where b.epoch == e { tracker.calibrate(b, spots: s, capturedAt: f.time) } }
        }
    }

    // MARK: 盯
    /// 每帧都跑：像素没变的文字零开销，变了的用前后帧配准出位移。毫秒级，跟得上抓屏。
    func flow(_ f: Frame) {
        lock.lock(); defer { lock.unlock() }
        let t0 = now(), prior = previous.flatMap { $0.size == f.size ? $0 : nil }
        previous = f
        for b in tracker.blocks {
            let l = look(b), area = b.quad.bounds
            guard b.visible, let prior, b.lastObserved <= prior.time + 1e-6, TextTools.needsTranslation(b.text, target: options.target) else { continue }
            guard difference(f.fingerprint(area), prior.fingerprint(area)) > 0.6 else { tracker.advance(b, by: .zero, at: f.time); continue }
            let d = register(prior, f, area, around: l.velocity)
            l.velocity = d ?? .zero
            if d == nil { l.unsure = true }
            tracker.advance(b, by: d, at: f.time)
        }
        stats.flow += 1; stats.flowMs = max(stats.flowMs * 0.95, (now() - t0) * 1000)
    }

    /// 图块流：每次只看最急需的一小块画面（约 8 ms），算完立即纠偏，再拿最新一帧看下一块。
    /// 纠正像素配准的漂移，判断字还在不在。返回这一帧里是否还有没看完的。
    @discardableResult func spot(_ f: Frame) -> Bool {
        guard let spotter else { return false }
        lock.lock()
        var due: [(b: Block, q: String, urgency: Double)] = []
        for b in tracker.blocks where TextTools.needsTranslation(b.text, target: options.target) {
            let l = look(b), age = f.time - l.spotted, moving = b.isMoving(at: f.time)
            // 动的每 30 ms 纠一次就够，背景在变而字没动的 120 ms；像素没变的不查
            guard age >= (moving || l.unsure ? 0.03 : 0.12) else { continue }
            let p = f.fingerprint(b.quad.bounds)
            guard l.print.isEmpty || l.unsure || !b.visible || difference(p, l.print) > 3 else { continue }
            if let q = b.spotQuery(maxLen: spotter.meta.length) { due.append((b, q, min(age, 5) * (moving || l.unsure ? 4 : 1))) }
            else if !l.print.isEmpty, difference(p, l.print) > 25 { tracker.hide(b); lost = true }
            else if l.print.isEmpty { l.print = p }
        }
        due.sort { $0.urgency > $1.urgency }
        guard let first = tiles(due.map { ($0.b, $0.q) }, f, spotter).first else { lock.unlock(); return false }
        let epochs = first.items.map(\.0.epoch), more = first.items.count < due.count
        lock.unlock()
        do {
            let spots = try spotter.spot(first.items.map(\.1), in: f, region: first.region)
            lock.withLock {
                for (((b, _), s), epoch) in zip(zip(first.items, spots), epochs) where b.epoch == epoch {
                    let l = look(b)
                    let seen = tracker.observe(b, spots: s, at: f.time)
                    if !seen { lost = true }
                    // 没看到就保持“存疑”，马上再查一次；旧画面的指纹也不能更新，否则翻页后的旧译文会一直留着
                    l.spotted = f.time; l.unsure = !seen && b.visible
                    if seen { l.print = f.fingerprint(b.pose(at: f.time).apply(Quad(b.paragraph.rect)).bounds) }
                }
                stats.spot += 1; stats.spotMs = spotter.lastMs
            }
        } catch { log.error("QTS 失败：\(error.localizedDescription, privacy: .public)") }
        return more
    }

    /// 按顺序把文字装进图块：字缩到约 22 px 高时一块装得下的归一块，字号差太多的分开。
    private func tiles(_ items: [(Block, String)], _ f: Frame, _ spotter: Spotter) -> [(items: [(Block, String)], region: CGRect)] {
        let full = CGRect(origin: .zero, size: f.size), W = CGFloat(spotter.meta.size[0]), H = CGFloat(spotter.meta.size[1])
        var out: [(items: [(Block, String)], region: CGRect, h: CGFloat)] = []
        for (b, q) in items {
            let h = b.lineHeight, m = max((b.visible && !look(b).unsure ? 1.5 : 4) * h, 36)
            let r = b.quad.bounds.insetBy(dx: -m, dy: -m).intersection(full)
            guard !r.isNull, r.width > 8, r.height > 8 else { continue }
            if let i = out.firstIndex(where: { t in
                let u = t.region.union(r), s = min(1, 22 / min(h, t.h))
                return t.items.count < spotter.meta.k && max(h, t.h) < 2 * min(h, t.h) && u.width * s <= W && u.height * s <= H
            }) { out[i].items.append((b, q)); out[i].region = out[i].region.union(r); out[i].h = min(out[i].h, h) }
            else { out.append(([(b, q)], r, h)) }
        }
        return out.map { ($0.items, $0.region.integral.intersection(full)) }
    }

    // MARK: 译
    /// draft 在初稿就绪时先回调一次，精修完成后再回调。
    func translatePending() async {
        let (jobs, opt, ctx) = lock.withLock { () -> ([(id: Int, rev: Int, text: String)], Options, [String]) in
            let p = tracker.takePending(target: options.target).map { (id: $0.block.id, rev: $0.revision, text: $0.text) }
            // 已有译文的带上译文，前后两批的译名才会一致
            let c = context.suffix(16).map { c in c.done.map { "\(c.text) => \($0)" } ?? c.text }
            context = Array((context + p.map { ($0.text, nil) }).suffix(60))
            return (p, options, Array(c))
        }
        guard !jobs.isEmpty else { return }
        let fine = "\(opt.llm.model)|\(opt.app)"
        func apply(_ j: (id: Int, rev: Int, text: String), _ s: String, _ refined: Bool) { lock.withLock {
            tracker.apply(s, to: j.id, revision: j.rev, refined: refined)
            if refined, let i = context.lastIndex(where: { $0.text == j.text }) { context[i].done = s }
        } }
        var rest: [(id: Int, rev: Int, text: String)] = []
        for j in jobs {
            if let g = opt.glossary[j.text] { apply(j, g, true) }
            else if opt.llm.ready, let hit = Self.cache[TranslationCache.key(j.text, engine: fine, target: opt.target)] { apply(j, hit, true) }
            else if opt.llm.ready, let known = lock.withLock({ forms[TranslationCache.key(TextTools.numberForm(j.text), engine: fine, target: opt.target)] }), let s = TextTools.renumber(known.source, known.done, j.text) { apply(j, s, true) }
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
        for (j, s) in zip(todo, await refined) { if let s {
            apply(j, s, true); Self.cache.set(TranslationCache.key(j.text, engine: fine, target: opt.target), s)
            if !TextTools.numbers(j.text).isEmpty { lock.withLock { forms[TranslationCache.key(TextTools.numberForm(j.text), engine: fine, target: opt.target)] = (j.text, s) } }
        } }
        onChange?()
    }

    // MARK: 贴
    /// 有译文的文字正在移动：该切到同步显示。
    func isMoving(at t: Double) -> Bool { lock.withLock { tracker.blocks.contains { $0.visible && $0.translation != nil && $0.isMoving(at: t) } } }
    func stickers(scale: CGFloat, at time: Double, known: Double = .infinity) -> [Sticker] {
        lock.withLock {
            tracker.blocks.compactMap { b -> Sticker? in
                guard b.visible, let t = b.translation, !TextTools.isRedundant(t, of: b.text) else { return nil }
                let l = look(b)
                guard let c = l.palette else { return nil }
                let k = "\(t)|\(b.paragraph.rect)|\(b.revision)|\(scale)"
                if l.imageKey != k { l.image = Painter.image(t, b.paragraph, c, scale: scale); l.imageKey = k }
                return l.image.map { Sticker(id: b.id, image: $0, box: Painter.box(b.paragraph), transform: b.pose(at: time, known: known)) }
            }
        }
    }
    func reset() { lock.withLock { tracker.reset(); context = []; lastRead = []; lastReadAt = -10; previous = nil; zoomNext = false; settled = true } }
}
