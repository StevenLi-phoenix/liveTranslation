import AppKit
import LiveCore

/// 一次实时翻译：跟着最前面的窗口走，直到用户关掉。
@MainActor final class Session {
    private let engine: Engine, overlay = Overlay()
    private var capture: Capture?, target: Target?, timer: Timer?, switching = false
    private let work = DispatchQueue(label: "track", qos: .userInteractive)
    private let gate = NSLock()
    nonisolated(unsafe) private var latest: Frame?, busy = false, reading = false, generation = 0
    var onError: ((String) -> Void)?
    var app: String { target?.app ?? "" }

    init(engine: Engine) { self.engine = engine }
    func peek(_ on: Bool) { overlay.hidden = on }

    func start() {
        engine.reset()
        engine.onChange = { [weak self] in DispatchQueue.main.async { self?.draw() } }
        timer = Timer.scheduledTimer(withTimeInterval: 1 / 30, repeats: true) { [weak self] _ in MainActor.assumeIsolated { self?.tick() } }
        tick()
    }
    func stop() {
        timer?.invalidate(); timer = nil
        capture?.stop(); capture = nil; target = nil
        gate.withLock { generation += 1; latest = nil }
        overlay.close(); engine.reset()
    }

    private var scale: CGFloat {
        guard let t = target else { return 2 }
        let top = NSScreen.screens.first?.frame.maxY ?? 0, c = CGPoint(x: t.frame.midX, y: top - t.frame.midY)
        return NSScreen.screens.first { $0.frame.contains(c) }?.backingScaleFactor ?? 2
    }
    private func tick() {
        if let f = Windows.front(), f.id != target?.id, !switching { attach(f); return }
        guard let t = target else { return }
        guard let n = Windows.find(t.id) else { overlay.close(); return }
        if n.frame.size != t.frame.size { capture?.resize(n.frame.size, scale: scale); engine.reset() }
        target = n
        overlay.follow(n)
    }
    private func attach(_ t: Target) {
        switching = true
        capture?.stop(); overlay.close(); engine.reset()
        engine.options.app = t.app
        target = t
        let c = Capture(), g = gate.withLock { generation += 1; latest = nil; return generation }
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
    nonisolated private func receive(_ f: Frame, _ g: Int) {
        let go = gate.withLock { () -> Bool in
            guard g == generation else { return false }
            latest = f
            if busy { return false }
            busy = true
            return true
        }
        if go { work.async { self.drain(g) } }
        readIfNeeded(f, g)
    }
    nonisolated private func drain(_ g: Int) {
        while let f = gate.withLock({ () -> Frame? in let f = g == generation ? latest : nil; latest = nil; if f == nil { busy = false }; return f }) {
            engine.track(f)
            DispatchQueue.main.async { self.draw() }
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
    private func draw() { if target != nil, timer != nil { overlay.show(engine.stickers(scale: 1), points: scale) } }
}
