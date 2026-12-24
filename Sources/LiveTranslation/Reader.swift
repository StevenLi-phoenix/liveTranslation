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
            let b = o.boundingBox.toImageCoordinates(size, origin: .upperLeft)
            guard b.height >= 9 else { return nil }
            return OCRLine(c.string, b, c.confidence)
        }
    }
}
