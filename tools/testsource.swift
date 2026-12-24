// 按显示器刷新率重绘的测试窗口：两个移动对话框 + 旋转标题 + 菜单。右下角小条每帧变色，用来数真实上屏帧数。
import AppKit
final class V: NSView {
    var t0 = CACurrentMediaTime(), n = 0
    override var isFlipped: Bool { true }
    @objc func tick() { n += 1; needsDisplay = true }
    override func draw(_ r: NSRect) {
        let t = CACurrentMediaTime() - t0, g = NSGraphicsContext.current!.cgContext
        NSColor(red: 0.16, green: 0.2, blue: 0.18, alpha: 1).setFill(); bounds.fill()
        for i in 0..<60 { NSColor(hue: Double(i) / 60, saturation: 0.5, brightness: 0.3, alpha: 1).setFill(); NSRect(x: Double(i * 137 % 1300) - 60 + 40 * sin(t * 0.5), y: Double(i * 71 % 720), width: 50, height: 34).fill() }
        func text(_ s: String, _ x: Double, _ y: Double, _ z: Double, _ c: NSColor, bold: Bool = false) { (s as NSString).draw(at: NSPoint(x: x, y: y), withAttributes: [.font: bold ? NSFont.boldSystemFont(ofSize: z) : NSFont.systemFont(ofSize: z), .foregroundColor: c]) }
        for (a, l1, l2, x, y) in [("CITY GUARD", "Halt! The northern bridge is", "closed until the storm passes.", 200 + 170 * sin(t * 1.1), 150 + 50 * sin(t * 1.7)), ("MERCHANT", "Fresh potions and enchanted", "scrolls! Half price before sunset.", 760 - 200 * sin(t * 0.8), 330 + 70 * cos(t * 1.3))] {
            let p = NSBezierPath(roundedRect: NSRect(x: x, y: y, width: 330, height: 96), xRadius: 10, yRadius: 10)
            NSColor(red: 20/255, green: 26/255, blue: 44/255, alpha: 1).setFill(); p.fill(); NSColor(red: 70/255, green: 90/255, blue: 140/255, alpha: 1).setStroke(); p.stroke()
            text(a, x + 14, y + 10, 15, NSColor(red: 0.35, green: 0.75, blue: 1, alpha: 1), bold: true); text(l1, x + 14, y + 34, 19, .white); text(l2, x + 14, y + 60, 19, .white)
        }
        for (i, m) in ["New Game", "Continue", "Settings", "Quit to Desktop"].enumerated() { text(m, 60, 400 + Double(i) * 40, 26, NSColor(red: 1, green: 0.87, blue: 0.47, alpha: 1), bold: true) }
        g.saveGState(); g.translateBy(x: 760, y: 70); g.rotate(by: 0.12 * sin(t * 1.2)); let s = 0.85 + 0.2 * sin(t); g.scaleBy(x: s, y: s); text("Dragon Slain! Quest Complete", -290, -24, 40, NSColor(red: 1, green: 0.95, blue: 0.8, alpha: 1), bold: true); g.restoreGState()
        // 帧号的格雷码式条码：8 位，每位 16×16
        for b in 0..<8 { ((n >> b) & 1 == 1 ? NSColor.white : .black).setFill(); NSRect(x: 1140 + b * 16, y: 700, width: 16, height: 16).fill() }
    }
}
let app = NSApplication.shared; app.setActivationPolicy(.regular)
let w = NSWindow(contentRect: NSRect(x: 120, y: NSScreen.screens[0].frame.height - 120 - 720, width: 1280, height: 720), styleMask: [.borderless], backing: .buffered, defer: false)
let v = V(); v.wantsLayer = true; w.contentView = v; w.makeKeyAndOrderFront(nil); app.activate()
let l = v.displayLink(target: v, selector: #selector(V.tick)); l.preferredFrameRateRange = CAFrameRateRange(minimum: 60, maximum: 60, preferred: 60); l.add(to: .main, forMode: .common)
app.run()
