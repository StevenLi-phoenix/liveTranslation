import AppKit
import LiveCore

let args = CommandLine.arguments
func value(_ k: String) -> String? { args.firstIndex(of: k).flatMap { $0 + 1 < args.count ? args[$0 + 1] : nil } }

if let input = value("--render") {
    // 图片：LiveTranslation --render in.png --out out.png
    // 视频：LiveTranslation --render in.mp4 --out out.mp4 [--start s] [--duration s] [--crop x,y,w,h] [--fps n] [--app 名称] [--llm-base URL --llm-model M --llm-key-env 变量名]
    var o = Engine.Options()
    o.app = value("--app") ?? ""
    o.target = value("--target") ?? "zh-Hans"
    if let b = value("--llm-base"), let m = value("--llm-model"), let e = value("--llm-key-env") { o.llm = LLMConfig(base: b, model: m, key: ProcessInfo.processInfo.environment[e] ?? "") }
    let c = value("--crop")?.split(separator: ",").compactMap { Double($0) } ?? []
    let opt = o
    let still = ["png", "jpg", "jpeg", "heic", "webp", "tiff"].contains(URL(filePath: input).pathExtension.lowercased())
    Task {
        do {
            if still { try await Render.image(input: URL(filePath: input), output: URL(filePath: value("--out") ?? "out.png"), options: opt); exit(0) }
            try await Render.run(input: URL(filePath: input), output: URL(filePath: value("--out") ?? "out.mp4"), start: Double(value("--start") ?? "0")!, duration: Double(value("--duration") ?? "10")!,
                                 crop: c.count == 4 ? CGRect(x: c[0], y: c[1], width: c[2], height: c[3]) : nil, options: opt, fps: Double(value("--fps") ?? "30")!, dump: value("--dump").map { URL(filePath: $0) }, latency: Double(value("--latency") ?? "0")!)
            exit(0)
        } catch { print("失败：\(error)"); exit(1) }
    }
    dispatchMain()
}

if args.contains("--warm") {
    // 打包后跑一次：让系统提前编译好模型，用户第一次打开就是热的
    Task {
        let t = now(), e = Engine(spotter: try? Spotter(models: Paths.models)), loaded = now() - t
        await e.warmUp()
        print(String(format: "启动 %.1fs｜", loaded) + e.warmth + String(format: "｜共 %.1fs", now() - t))
        exit(0)
    }
    dispatchMain()
}

if let env = value("--store-key") {
    // 从环境变量存进钥匙串，值不经过命令行参数
    guard let k = ProcessInfo.processInfo.environment[env], !k.isEmpty else { print("环境变量 \(env) 为空"); exit(1) }
    if let b = value("--llm-base") { UserDefaults.standard.set(b, forKey: "llmBase") }
    if let m = value("--llm-model") { UserDefaults.standard.set(m, forKey: "llmModel") }
    let ok = Keychain.write(k)
    print(ok ? "已存入钥匙串" : "写入钥匙串失败")
    exit(ok ? 0 : 1)
}

let delegate = MainActor.assumeIsolated { AppDelegate() }
NSApplication.shared.delegate = delegate
NSApplication.shared.setActivationPolicy(.accessory)
NSApplication.shared.run()
