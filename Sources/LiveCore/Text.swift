import Foundation
#if canImport(CoreGraphics)
import CoreGraphics
#endif

public enum TextTools {
    static let confusable: [Character: Character] = ["0": "O", "5": "S", "8": "B", "1": "I", "2": "Z", "6": "G"]

    /// OCR 抖动不该算“文字变了”：统一大小写、去标点、合并易混字符。
    public static func normalize(_ s: String) -> [Character] {
        s.uppercased().compactMap { $0.isLetter || $0.isNumber ? (confusable[$0] ?? $0) : nil }
    }

    /// 0...1，基于编辑距离。
    public static func similarity(_ a: String, _ b: String) -> Double {
        let x = normalize(a), y = normalize(b)
        if x == y { return 1 }
        if x.isEmpty || y.isEmpty { return 0 }
        var row = Array(0...y.count)
        for i in 1...x.count {
            var prev = row[0]
            row[0] = i
            for j in 1...y.count {
                let cur = row[j]
                row[j] = min(row[j] + 1, row[j - 1] + 1, prev + (x[i - 1] == y[j - 1] ? 0 : 1))
                prev = cur
            }
        }
        return 1 - Double(row[y.count]) / Double(max(x.count, y.count))
    }

    public static func numbers(_ s: String) -> [String] { s.matches(of: #/[0-9]+/#).map { String($0.output) } }
    /// 金币、弹药、倒计时：只差一位数字也是新内容。0 认成 O 这类易混字符仍算抖动。
    public static func numbersChanged(_ a: String, _ b: String) -> Bool { numbers(a) != numbers(b) && normalize(a) != normalize(b) }
    /// 只有数字不同的句子归为同一个样式。
    public static func numberForm(_ s: String) -> String { s.replacing(#/[0-9]+/#, with: "0") }
    /// 同一句话只变了数字：把新数字填进旧译文，不必再请求一次。数字对不上号时返回 nil。
    public static func renumber(_ source: String, _ translation: String, _ new: String) -> String? {
        let a = numbers(source), b = numbers(new), v = numbers(translation)
        guard !a.isEmpty, numberForm(source) == numberForm(new), a.sorted() == v.sorted(), a == v || Set(a).count == a.count else { return nil }
        var order = (a == v ? b : v.map { b[a.firstIndex(of: $0)!] }).makeIterator()
        return translation.replacing(#/[0-9]+/#) { _ in order.next()! }
    }

    public static func isHan(_ u: Unicode.Scalar) -> Bool { (0x4E00...0x9FFF).contains(u.value) || (0x3400...0x4DBF).contains(u.value) }
    public static func isKana(_ u: Unicode.Scalar) -> Bool { (0x3040...0x30FF).contains(u.value) }
    public static func isHangul(_ u: Unicode.Scalar) -> Bool { (0xAC00...0xD7A3).contains(u.value) }
    public static func isCJK(_ c: Character) -> Bool { c.unicodeScalars.contains { isHan($0) || isKana($0) || isHangul($0) } }

    /// 粗判语种：假名→ja，谚文→ko，汉字→zh，西里尔→ru，其余按拉丁处理。
    public static func language(_ s: String) -> String {
        var han = 0, kana = 0, hangul = 0, cyr = 0, latin = 0
        for u in s.unicodeScalars where u.properties.isAlphabetic {
            if isKana(u) { kana += 1 } else if isHangul(u) { hangul += 1 } else if isHan(u) { han += 1 }
            else if (0x400...0x4FF).contains(u.value) { cyr += 1 } else { latin += 1 }
        }
        if kana > 0, kana + han >= latin { return "ja" }
        if hangul > 0, hangul >= latin { return "ko" }
        if han > 0, han * 2 >= latin { return "zh" }
        return cyr > latin ? "ru" : "en"
    }

    /// 命令、代码、路径串。宁可放过也不误伤：要求符号多、密度高，并且带有自然语言里不会出现的符号。
    public static func looksLikeCode(_ s: String) -> Bool {
        let ink = s.filter { !$0.isWhitespace }.count
        let marks = s.filter { "{}()[];=<>|&$`\\/_~\"'“”（）".contains($0) }.count
        return marks >= 4 && Double(marks) > 0.1 * Double(ink) && s.contains { ";=|&${}~`_<>".contains($0) }
    }

    /// 译文没有带来新信息（原样返回，或只是把 OCR 错字改了改）：贴上去只会比原画面差。
    public static func isRedundant(_ translation: String, of source: String) -> Bool {
        func han(_ t: String) -> Int { t.unicodeScalars.filter(isHan).count }
        return similarity(translation, source) > 0.85 && abs(han(translation) - han(source)) <= max(2, han(source) / 5)
    }

    /// 数字、单字符、代码、已经是目标语言的文字都不翻。
    public static func needsTranslation(_ s: String, target: String) -> Bool {
        let letters = s.filter(\.isLetter)
        guard letters.count >= 2 || letters.contains(where: isCJK) else { return false }
        guard letters.count * 3 >= s.filter({ !$0.isWhitespace }).count else { return false }
        guard !looksLikeCode(s) else { return false }
        let lang = language(s)
        return !target.hasPrefix(lang)
    }

    /// 给 QTS 的查询串：不超过 maxLen，西文在词边界截断。太短的串会到处误匹配，返回 nil。
    public static func spotQuery(_ s: String, maxLen: Int) -> String? {
        let t = s.trimmingCharacters(in: .whitespaces)
        // 组合字符按标量计，和模型按码位渲染字形一致
        guard t.unicodeScalars.count == t.count else { return nil }
        var q = t
        if t.count > maxLen {
            q = String(t.prefix(maxLen))
            if !isCJK(t[t.index(t.startIndex, offsetBy: maxLen)]), let sp = q.lastIndex(of: " "), q.distance(from: q.startIndex, to: sp) >= maxLen / 2 { q = String(q[..<sp]) }
        }
        let ink = q.filter { !$0.isWhitespace }.count
        return ink >= (q.contains(where: isCJK) ? 3 : 4) ? q : nil
    }
}
