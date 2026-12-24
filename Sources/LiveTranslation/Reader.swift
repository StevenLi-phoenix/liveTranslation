import Foundation
import LiveCore
import Vision

/// 系统 OCR。整窗口识别一次约 150 ms，只在画面变化后跑。
struct Reader {
    var languages: [Locale.Language] = []
    func read(_ f: Frame) async throws -> [OCRLine] {
        var r = RecognizeTextRequest()
        r.recognitionLevel = .accurate
        r.usesLanguageCorrection = true
        if languages.isEmpty { r.automaticallyDetectsLanguage = true } else { r.recognitionLanguages = languages }
        let size = f.size
        return try await r.perform(on: f.buffer).compactMap { o in
            guard let c = o.topCandidates(1).first, c.confidence >= 0.4 else { return nil }
            let q = Quad(o.topLeft.toImageCoordinates(size, origin: .upperLeft), o.topRight.toImageCoordinates(size, origin: .upperLeft),
                         o.bottomRight.toImageCoordinates(size, origin: .upperLeft), o.bottomLeft.toImageCoordinates(size, origin: .upperLeft))
            guard q.height >= 9 else { return nil }
            let a = atan2(q.tr.y - q.tl.y + q.br.y - q.bl.y, q.tr.x - q.tl.x + q.br.x - q.bl.x)
            return OCRLine(c.string, CGRect(x: q.center.x - q.width / 2, y: q.center.y - q.height / 2, width: q.width, height: q.height), c.confidence, angle: a)
        }
    }
}
