import AVFoundation
import ScreenCaptureKit

/// 实机录屏：只收目标程序和译文浮层两者的画面，其他窗口即使盖在上面也不会录进去。
final class Recorder: NSObject, SCRecordingOutputDelegate, SCStreamDelegate, @unchecked Sendable {
    private var stream: SCStream?, done: CheckedContinuation<Void, Never>?

    func record(pid: pid_t, area: CGRect, scale: CGFloat, to url: URL, seconds: Double) async throws {
        let all = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        let apps = all.applications.filter { $0.processID == pid || $0.processID == getpid() }
        guard let display = all.displays.first(where: { $0.frame.intersects(area) }), apps.contains(where: { $0.processID == pid }) else { throw CocoaError(.fileNoSuchFile) }
        let c = SCStreamConfiguration()
        c.sourceRect = area.offsetBy(dx: -display.frame.minX, dy: -display.frame.minY)
        c.width = Int(area.width * scale); c.height = Int(area.height * scale)
        c.minimumFrameInterval = CMTime(value: 1, timescale: 60)
        c.showsCursor = false; c.queueDepth = 8; c.colorSpaceName = CGColorSpace.sRGB
        let s = SCStream(filter: SCContentFilter(display: display, including: apps, exceptingWindows: []), configuration: c, delegate: self)
        let r = SCRecordingOutputConfiguration()
        r.outputURL = url; r.outputFileType = .mov; r.videoCodecType = .hevc
        try? FileManager.default.removeItem(at: url)
        try s.addRecordingOutput(SCRecordingOutput(configuration: r, delegate: self))
        try await s.startCapture()
        stream = s
        log.info("录制开始 \(url.lastPathComponent, privacy: .public) \(c.width)x\(c.height)")
        try await Task.sleep(for: .seconds(seconds))
        await withCheckedContinuation { k in done = k; Task { try? await s.stopCapture() } }
        log.info("录制完成 \(url.lastPathComponent, privacy: .public)")
    }
    func recordingOutputDidFinishRecording(_ o: SCRecordingOutput) { done?.resume(); done = nil }
    func recordingOutput(_ o: SCRecordingOutput, didFailWithError e: Error) { log.error("录制失败：\(e.localizedDescription, privacy: .public)"); done?.resume(); done = nil }
}
