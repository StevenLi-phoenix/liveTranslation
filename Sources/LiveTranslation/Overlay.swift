import AppKit
import LiveCore

/// 盖在目标窗口正上方的透明层，鼠标键盘全部穿透。
@MainActor final class Overlay {
    let panel: NSPanel, root = CALayer(), picture = CALayer()
    private var layers: [Int: CALayer] = [:]
    private let badge = CATextLayer()
    private let bar = CALayer()
    /// 首次编译识别模型的进度（0...1），nil 表示已就绪。
    var progress: Double? { didSet {
        guard oldValue != progress else { return }
        CATransaction.begin(); CATransaction.setDisableActions(true)
        badge.isHidden = progress == nil
        bar.frame = CGRect(x: 0, y: 17, width: 160 * (progress ?? 0), height: 3)
        CATransaction.commit()
    } }
    var hidden = false { didSet { root.opacity = hidden ? 0 : 1 } }

    init() {
        panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isOpaque = false; panel.backgroundColor = .clear; panel.hasShadow = false
        panel.ignoresMouseEvents = true; panel.hidesOnDeactivate = false; panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle, .stationary]
        panel.sharingType = .readOnly
        let v = NSView(); v.wantsLayer = true
        panel.contentView = v
        root.isGeometryFlipped = true
        picture.contentsGravity = .resize; picture.zPosition = -1; picture.isHidden = true
        root.addSublayer(picture)
        v.layer!.addSublayer(root)
        badge.string = "首次启动，正在准备…"; badge.fontSize = 13; badge.alignmentMode = .center; badge.contentsScale = 2
        badge.foregroundColor = .white; badge.backgroundColor = CGColor(gray: 0, alpha: 0.75); badge.cornerRadius = 6
        badge.isHidden = true; badge.zPosition = 1
        badge.masksToBounds = true; bar.backgroundColor = CGColor(red: 0.35, green: 0.75, blue: 1, alpha: 1)
        badge.addSublayer(bar)
        root.addSublayer(badge)
    }
    func follow(_ t: Target) {
        let top = NSScreen.screens.first?.frame.maxY ?? 0
        let r = NSRect(x: t.frame.minX, y: top - t.frame.maxY, width: t.frame.width, height: t.frame.height)
        if panel.frame != r { panel.setFrame(r, display: false); CATransaction.begin(); CATransaction.setDisableActions(true); root.frame = CGRect(origin: .zero, size: r.size); picture.frame = root.bounds; badge.frame = CGRect(x: r.width / 2 - 80, y: 40, width: 160, height: 20); CATransaction.commit() }
        // 紧贴目标窗口上方：别的窗口盖过来时，译文也一起被盖住
        if panel.level.rawValue != t.layer { panel.level = NSWindow.Level(t.layer) }
        panel.order(.above, relativeTo: Int(t.id))
    }
    /// points：一个屏幕点对应多少抓帧像素。
    /// frame：同步显示时一起上屏的那一帧；nil 表示直接叠在真实窗口上。
    func show(_ stickers: [Sticker], points: CGFloat, frame: Frame? = nil) {
        CATransaction.begin(); CATransaction.setDisableActions(true)
        picture.isHidden = frame == nil
        picture.contents = frame.flatMap { CVPixelBufferGetIOSurface($0.buffer)?.takeUnretainedValue() }
        var gone = Set(layers.keys)
        for s in stickers {
            gone.remove(s.id)
            let l = layers[s.id] ?? { let n = CALayer(); n.contentsGravity = .resize; root.addSublayer(n); layers[s.id] = n
                let f = CABasicAnimation(keyPath: "opacity"); f.fromValue = 0; f.duration = 0.12; n.add(f, forKey: "in"); return n }()
            if l.contents == nil || (l.contents as! CGImage) !== s.image { l.contents = s.image }
            let c = s.transform.apply(s.box.mid)
            l.bounds = CGRect(x: 0, y: 0, width: s.box.width / points, height: s.box.height / points)
            l.position = CGPoint(x: c.x / points, y: c.y / points)
            l.setAffineTransform(CGAffineTransform(a: s.transform.a, b: s.transform.b, c: -s.transform.b, d: s.transform.a, tx: 0, ty: 0))
        }
        for i in gone { layers.removeValue(forKey: i)?.removeFromSuperlayer() }
        CATransaction.commit()
    }
    func close() { show([], points: 1); panel.orderOut(nil) }
}
