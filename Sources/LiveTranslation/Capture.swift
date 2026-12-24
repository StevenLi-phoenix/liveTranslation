import AppKit
import CoreMedia
import ScreenCaptureKit

struct Target: Equatable { let id: CGWindowID, pid: pid_t, app: String, frame: CGRect, layer: Int }

enum Windows {
    /// 最前面那个普通窗口（跳过自己、菜单栏、小浮窗）。坐标原点在主屏左上角。
    static func front(of pid: pid_t? = nil) -> Target? {
        guard let app = NSWorkspace.shared.frontmostApplication?.processIdentifier, app != getpid(), pid == nil || pid == app else { return nil }
        return list(.optionOnScreenOnly).first { $0.pid == app && $0.frame.width > 200 && $0.frame.height > 150 }
    }
    /// 指定进程的主窗口，不要求它在最前面（自动化录制用）。
    static func main(of pid: pid_t) -> Target? { list(.optionOnScreenOnly).first { $0.pid == pid && $0.frame.width > 200 && $0.frame.height > 150 } }
    static func find(_ id: CGWindowID) -> Target? { list([.optionIncludingWindow], id).first }
    private static func list(_ o: CGWindowListOption, _ id: CGWindowID = kCGNullWindowID) -> [Target] {
        (CGWindowListCopyWindowInfo([o, .excludeDesktopElements], id) as? [[String: Any]] ?? []).compactMap { w in
            guard let n = w[kCGWindowNumber as String] as? CGWindowID, let p = w[kCGWindowOwnerPID as String] as? pid_t, let b = w[kCGWindowBounds as String] as? NSDictionary,
                  let r = CGRect(dictionaryRepresentation: b), (w[kCGWindowIsOnscreen as String] as? Bool) == true, (w[kCGWindowAlpha as String] as? Double ?? 1) > 0 else { return nil }
            return Target(id: n, pid: p, app: w[kCGWindowOwnerName as String] as? String ?? "", frame: r, layer: w[kCGWindowLayer as String] as? Int ?? 0)
        }
    }
}

/// 只抓目标窗口本身，浮层和其他窗口不会混进画面。
final class Capture: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    private var stream: SCStream?
    private let queue = DispatchQueue(label: "capture", qos: .userInteractive)
    var onFrame: ((Frame) -> Void)?, onStop: ((Error) -> Void)?
    private(set) var pixels = CGSize.zero

    static func config(_ size: CGSize, _ scale: CGFloat) -> SCStreamConfiguration {
        let c = SCStreamConfiguration()
        c.width = Int(size.width * scale); c.height = Int(size.height * scale)
        c.pixelFormat = kCVPixelFormatType_32BGRA
        c.minimumFrameInterval = CMTime(value: 1, timescale: 60)
        c.showsCursor = false; c.ignoreShadowsSingleWindow = true; c.queueDepth = 6
        c.colorSpaceName = CGColorSpace.sRGB
        return c
    }
    func start(_ t: Target, scale: CGFloat) async throws {
        let all = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        guard let w = all.windows.first(where: { $0.windowID == t.id }) else { throw NSError(domain: "Capture", code: 1, userInfo: [NSLocalizedDescriptionKey: "窗口已关闭"]) }
        let s = SCStream(filter: SCContentFilter(desktopIndependentWindow: w), configuration: Self.config(t.frame.size, scale), delegate: self)
        try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        try await s.startCapture()
        stream = s
    }
    func resize(_ size: CGSize, scale: CGFloat) { let s = stream; Task { try? await s?.updateConfiguration(Self.config(size, scale)) } }
    func stop() { let s = stream; stream = nil; onFrame = nil; onStop = nil; Task { try? await s?.stopCapture() } }

    func stream(_ s: SCStream, didOutputSampleBuffer b: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, let i = CMSampleBufferGetImageBuffer(b),
              let a = (CMSampleBufferGetSampleAttachmentsArray(b, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first,
              let st = a[.status] as? Int, st == SCFrameStatus.complete.rawValue else { return }
        onFrame?(Frame(buffer: i, time: CMSampleBufferGetPresentationTimeStamp(b).seconds))
    }
    func stream(_ s: SCStream, didStopWithError e: Error) { onStop?(e) }
}
