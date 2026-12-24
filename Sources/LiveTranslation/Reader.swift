import Foundation
import LiveCore
import Vision

/// 系统 OCR。整窗口识别一次约 100 ms，只在画面变化后跑。
struct Reader {
    func read(_ f: Frame) async throws -> [OCRLine] {
        let auto = try await run(f, languages: [])
        // 自动模式每行只按一种语言认，中英混排的行会把汉字认成乱码（仓库 → @ÆR）。
        // 画面里有中文时再按中文优先认一遍，只在它认出了汉字而自动模式没认出的行上采用；其余行自动模式的英文更准。
        let all = auto.map(\.text).joined().unicodeScalars
        guard all.contains(where: TextTools.isHan), !all.contains(where: { TextTools.isKana($0) || TextTools.isHangul($0) }) else { return auto }
        return Layout.preferHan(auto, over: try await run(f, languages: ["zh-Hans", "en-US"]))
    }

    private func run(_ f: Frame, languages: [String]) async throws -> [OCRLine] {
        var r = RecognizeTextRequest()
        r.recognitionLevel = .accurate
        r.usesLanguageCorrection = true
        r.automaticallyDetectsLanguage = languages.isEmpty
        if !languages.isEmpty { r.recognitionLanguages = languages.map { Locale.Language(identifier: $0) } }
        let size = f.size
        return try await r.perform(on: f.buffer).compactMap { o in
            guard let c = o.topCandidates(1).first, c.confidence >= (languages.isEmpty ? 0.4 : 0.3) else { return nil }
            let q = Quad(o.topLeft.toImageCoordinates(size, origin: .upperLeft), o.topRight.toImageCoordinates(size, origin: .upperLeft),
                         o.bottomRight.toImageCoordinates(size, origin: .upperLeft), o.bottomLeft.toImageCoordinates(size, origin: .upperLeft))
            guard q.height >= 9 else { return nil }
            let a = atan2(q.tr.y - q.tl.y + q.br.y - q.bl.y, q.tr.x - q.tl.x + q.br.x - q.bl.x)
            return OCRLine(c.string, CGRect(x: q.center.x - q.width / 2, y: q.center.y - q.height / 2, width: q.width, height: q.height), c.confidence, angle: a)
        }
    }
}
