import Foundation
import LiveCore
import Security
import Translation

/// 系统离线翻译：不联网、不要 key，先把初稿贴上去。
actor OfflineTranslator {
    private var sessions: [String: TranslationSession] = [:]
    private var missing: Set<String> = []
    func translate(_ texts: [String], target: String) async -> [String?] {
        var out = [String?](repeating: nil, count: texts.count)
        for (lang, idx) in Dictionary(grouping: texts.indices, by: { TextTools.language(texts[$0]) }) {
            let key = lang + ">" + target
            if missing.contains(key) { continue }
            let from = Locale.Language(identifier: lang == "zh" ? "zh-Hans" : lang), to = Locale.Language(identifier: target)
            if sessions[key] == nil {
                guard await LanguageAvailability().status(from: from, to: to) == .installed else {
                    log.warning("离线语言包未安装：\(key, privacy: .public)")
                    missing.insert(key); continue
                }
                sessions[key] = TranslationSession(installedSource: from, target: to)
            }
            do {
                let r = try await sessions[key]!.translations(from: idx.map { .init(sourceText: texts[$0]) })
                for (i, x) in zip(idx, r) { out[i] = x.targetText }
            } catch { log.error("离线翻译失败 \(key, privacy: .public)：\(error.localizedDescription, privacy: .public)"); sessions[key] = nil }
        }
        return out
    }
}

struct LLMConfig: Equatable { var base = "", model = "", key = ""; var ready: Bool { !base.isEmpty && !model.isEmpty && !key.isEmpty } }

/// 任意 OpenAI 兼容接口。带同屏上下文整批翻译，替换初稿。
struct LLMTranslator {
    let config: LLMConfig
    func translate(_ texts: [String], context: [String], target: String, app: String, glossary: [String: String]) async throws -> [String?] {
        guard let url = URL(string: config.base.trimmingCharacters(in: ["/"]) + "/chat/completions") else { throw URLError(.badURL) }
        var r = URLRequest(url: url, timeoutInterval: 20)
        r.httpMethod = "POST"
        r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        r.setValue("Bearer " + config.key, forHTTPHeaderField: "Authorization")
        r.httpBody = try JSONSerialization.data(withJSONObject: ["model": config.model, "temperature": 0.3, "max_tokens": 4000, "messages": [
            ["role": "system", "content": Prompt.system(target: target, app: app, glossary: glossary)],
            ["role": "user", "content": Prompt.user(texts, context: context)]]] as [String: Any])
        let t = now(), (d, resp) = try await URLSession.shared.data(for: r), code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        Self.archive(d)
        log.info("LLM \(texts.count) 条 HTTP \(code) \(Int((now() - t) * 1000)) ms")
        guard code == 200 else { throw NSError(domain: "LLM", code: code, userInfo: [NSLocalizedDescriptionKey: "翻译服务返回 \(code)"]) }
        let o = try JSONSerialization.jsonObject(with: d) as? [String: Any]
        let s = ((o?["choices"] as? [[String: Any]])?.first?["message"] as? [String: Any])?["content"] as? String ?? ""
        return Prompt.parse(s, items: texts)
    }
    /// 原始响应先落盘再解析，只留最近 200 份。
    private static func archive(_ d: Data) {
        let dir = Paths.support.appending(path: "raw"), fm = FileManager.default
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        try? d.write(to: dir.appending(path: String(format: "%.3f.json", Date().timeIntervalSince1970)))
        if let all = try? fm.contentsOfDirectory(atPath: dir.path).sorted(), all.count > 200 { for f in all.prefix(all.count - 200) { try? fm.removeItem(at: dir.appending(path: f)) } }
    }
}

enum Keychain {
    private static let base: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "LiveTranslation", kSecAttrAccount as String: "llm"]
    static func read() -> String {
        var q = base, out: CFTypeRef?
        q[kSecReturnData as String] = true
        return SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess ? String(data: out as! Data, encoding: .utf8) ?? "" : ""
    }
    @discardableResult static func write(_ s: String) -> Bool {
        SecItemDelete(base as CFDictionary)
        if s.isEmpty { return true }
        var q = base
        q[kSecValueData as String] = Data(s.utf8)
        return SecItemAdd(q as CFDictionary, nil) == errSecSuccess
    }
}
