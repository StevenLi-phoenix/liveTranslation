import AppKit
import LiveCore

/// 一次实时翻译：锁定开启时的那个 app。切到别的 app 不会跟过去，免得把无关窗口的内容发出去。
///
/// 两种显示方式自动切换：
/// - 文字静止：译文直接叠在真实窗口上，画面零延迟。
/// - 文字在动：浮层显示 `delay` 秒前抓到的那一帧，译文按这一帧的跟踪结果画在上面一起上屏，不会相对抖动。
///   逐帧跟踪靠像素配准（毫秒级），QTS 异步纠偏，所以帧率跟着抓屏走，不受 QTS 限制。
@MainActor final class Session: NSObject {
    nonisolated static let delay = 0.05, linger = 0.6
    private let engine: Engine, overlay = Overlay()
    private var capture: Capture?, target: Target?, link: CADisplayLink?, switching = false, pid: pid_t?, ticks = 0, pinned = false
    var appName: String?
    var current: Target? { target }
    private var syncUntil = 0.0, shown: Frame?, painted = 0, paintedSince = 0.0
    private let work = DispatchQueue(label: "track", qos: .userInteractive)
    private let spotWork = DispatchQueue(label: "spot", qos: .userInteractive)
    private let gate = NSLock()
    nonisolated(unsafe) private var toSpot: Frame?, spotting = false
    nonisolated(unsafe) private var latest: Frame?, last: Frame?, queue: [Frame] = [], busy = false, reading = false, generation = 0
    var onError: ((String) -> Void)?
    var syncEnabled = true

    init(engine: Engine) { self.engine = engine }
    func peek(_ on: Bool) { overlay.hidden = on }

    func start(pid only: pid_t? = nil) {
        engine.reset()
        pid = only; pinned = only != nil; ticks = 0; syncUntil = 0
        link = NSScreen.main?.displayLink(target: self, selector: #selector(frameTick))
        link?.add(to: .main, forMode: .common)
    }
    func stop() {
        link?.invalidate(); link = nil
        capture?.stop(); capture = nil; target = nil; shown = nil
        gate.withLock { generation += 1; latest = nil; last = nil; queue = [] }
        overlay.close(); engine.reset()
    }

    private var scale: CGFloat {
        guard let t = target else { return 2 }
        let top = NSScreen.screens.first?.frame.maxY ?? 0, c = CGPoint(x: t.frame.midX, y: top - t.frame.midY)
        return NSScreen.screens.first { $0.frame.contains(c) }?.backingScaleFactor ?? 2
    }
    @objc private func frameTick() {
        ticks += 1
        draw()
        // 同一个 app 换了窗口才换目标；每秒查几次就够
        if target == nil || ticks % 20 == 0, !switching, let f = pinned ? Windows.main(of: pid!) : Windows.front(of: pid), f.id != target?.id { pid = f.pid; attach(f); return }
        // 画面不变时系统不送帧。识别进行中画面刚好停下，最后一帧就漏读了，这里补上
        if ticks % 8 == 0 {
            let (f, g) = gate.withLock { (last, generation) }
            if let f, now() - f.time > 0.1 { readIfNeeded(Frame(buffer: f.buffer, time: now()), g) }
        }
        guard ticks % 2 == 0, let t = target else { return }
        guard let n = Windows.find(t.id) else { overlay.close(); return }
        if n.frame.size != t.frame.size { capture?.resize(n.frame.size, scale: scale); engine.reset(); syncUntil = 0; gate.withLock { queue = [] } }
        target = n
        overlay.follow(n)
        // 只在真的要等时才出现；渐近到 95%，不会提前走满
        let waited = now() - engine.warmStarted
        overlay.progress = engine.warmth.isEmpty && waited > 0.8 ? 0.95 * (1 - exp(-2.2 * waited / Warmth.expected)) : nil
    }
    private func attach(_ t: Target) {
        switching = true
        capture?.stop(); overlay.close(); engine.reset()
        engine.options.app = appName ?? t.app
        target = t; shown = nil; syncUntil = 0
        let c = Capture(), g = gate.withLock { generation += 1; latest = nil; last = nil; queue = []; return generation }
        c.onFrame = { [weak self] f in self?.receive(f, g) }
        c.onStop = { [weak self] e in DispatchQueue.main.async { guard let self, self.capture === c else { return }; log.error("抓屏中断：\(e.localizedDescription, privacy: .public)"); self.capture = nil; self.target = nil } }
        capture = c
        log.info("目标窗口：\(t.app, privacy: .public) \(Int(t.frame.width))x\(Int(t.frame.height))")
        Task {
            do { try await c.start(t, scale: scale) } catch { onError?(error.localizedDescription) }
            switching = false
        }
    }

    /// 只处理最新一帧，来不及的直接丢，延迟不会累积。
    nonisolated private func receive(_ raw: Frame, _ g: Int) {
        guard let f = pool.copy(raw) else { return }
        let go = gate.withLock { () -> Bool in
            guard g == generation else { return false }
            latest = f; last = f
            if busy { return false }
            busy = true
            return true
        }
        if go { work.async { self.drain(g) } }
        readIfNeeded(f, g)
    }
    private let pool = FramePool()
    nonisolated private func drain(_ g: Int) {
        while let f = gate.withLock({ () -> Frame? in let f = g == generation ? latest : nil; latest = nil; if f == nil { busy = false }; return f }) {
            engine.flow(f)
            // 跟踪过的帧才排队上屏；QTS 空闲就把最新一帧交给它
            let spot = gate.withLock { () -> Bool in
                guard g == generation else { return false }
                queue.append(f); if queue.count > 9 { queue.removeFirst() }
                toSpot = f
                if spotting { return false }
                spotting = true
                return true
            }
            if spot { spotWork.async { self.drainSpot(g) } }
        }
    }
    nonisolated private func drainSpot(_ g: Int) {
        while let f = gate.withLock({ () -> Frame? in let f = g == generation ? toSpot : nil; toSpot = nil; if f == nil { spotting = false }; return f }) {
            // 画面停了但还有图块没看完，就接着看这一帧
            while engine.spot(f), gate.withLock({ toSpot == nil && g == generation }) {}
        }
    }
    nonisolated private func readIfNeeded(_ f: Frame, _ g: Int) {
        guard engine.shouldRead(f), gate.withLock({ if reading { return false }; reading = true; return true }) else { return }
        Task.detached(priority: .userInitiated) {
            let p = await self.engine.read(f)
            let ok = self.gate.withLock { self.reading = false; return g == self.generation }
            guard ok else { return }
            self.engine.ingest(p, from: f)
            await self.engine.translatePending()
        }
    }

    private func draw() {
        guard target != nil, link != nil else { return }
        let t = now()
        if syncEnabled, engine.isMoving(at: t) {
            if t >= syncUntil { log.info("同步显示：开") }
            syncUntil = t + Self.linger
        }
        guard t < syncUntil else { shown = nil; overlay.show(engine.stickers(scale: 1, at: t), points: scale); return }
        // 到点的帧里取最新的一张；没有新帧就继续显示上一张
        let due = gate.withLock { () -> Frame? in
            guard let i = queue.lastIndex(where: { $0.time <= t - Self.delay }) else { return nil }
            let f = queue[i]
            queue.removeFirst(i)
            return f
        }
        if let due, due.time != shown?.time {
            shown = due; painted += 1
            if t - paintedSince >= 2 {
                if t - paintedSince < 3 { log.info("同步显示 \(Double(self.painted) / (t - self.paintedSince), format: .fixed(precision: 1)) fps｜配准峰值 \(self.engine.stats.flowMs, format: .fixed(precision: 1)) ms｜QTS \(self.engine.stats.spotMs, format: .fixed(precision: 0)) ms") }
                painted = 0; paintedSince = t
            }
        }
        guard let f = shown else { overlay.show(engine.stickers(scale: 1, at: t), points: scale); return }
        overlay.show(engine.stickers(scale: 1, at: f.time), points: scale, frame: f)
    }
}
