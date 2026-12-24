import AppKit
import Carbon.HIToolbox
import LiveCore
import SwiftUI

/// 全局快捷键，按下和松开都能收到，用来做“按住看原文”。
@MainActor final class HotKeys {
    static let shared = HotKeys()
    private var actions: [UInt32: (Bool) -> Void] = [:], installed = false
    func add(_ code: Int, _ mods: Int, _ f: @escaping (Bool) -> Void) {
        if !installed {
            installed = true
            var specs = [EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)), EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased))]
            InstallEventHandler(GetApplicationEventTarget(), { _, e, _ in
                var id = EventHotKeyID()
                GetEventParameter(e, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil, MemoryLayout<EventHotKeyID>.size, nil, &id)
                let down = GetEventKind(e) == UInt32(kEventHotKeyPressed)
                MainActor.assumeIsolated { HotKeys.shared.actions[id.id]?(down) }
                return noErr
            }, 2, &specs, nil, nil)
        }
        let n = UInt32(actions.count + 1)
        actions[n] = f
        var ref: EventHotKeyRef?
        let s = RegisterEventHotKey(UInt32(code), UInt32(mods), EventHotKeyID(signature: 0x4C495645, id: n), GetApplicationEventTarget(), 0, &ref)
        if s != noErr { log.error("快捷键注册失败 \(s)") }
    }
}

@MainActor @Observable final class Model {
    var running = false
    var warming = true
    var problem: String?
    var target = UserDefaults.standard.string(forKey: "target") ?? "zh-Hans" { didSet { UserDefaults.standard.set(target, forKey: "target"); push() } }
    var base = UserDefaults.standard.string(forKey: "llmBase") ?? "" { didSet { UserDefaults.standard.set(base, forKey: "llmBase"); push() } }
    var llm = UserDefaults.standard.string(forKey: "llmModel") ?? "" { didSet { UserDefaults.standard.set(llm, forKey: "llmModel"); push() } }
    var refine = UserDefaults.standard.object(forKey: "refine") as? Bool ?? true { didSet { UserDefaults.standard.set(refine, forKey: "refine"); push() } }
    var glossary = UserDefaults.standard.string(forKey: "glossary") ?? "" { didSet { UserDefaults.standard.set(glossary, forKey: "glossary"); push() } }
    var sync = UserDefaults.standard.object(forKey: "sync") as? Bool ?? true { didSet { UserDefaults.standard.set(sync, forKey: "sync"); session.syncEnabled = sync } }
    var key = Keychain.read()
    @ObservationIgnored let engine: Engine
    @ObservationIgnored lazy var session = Session(engine: engine)
    @ObservationIgnored var onState: (() -> Void)?

    init() {
        var s: Spotter?
        do { s = try Spotter(models: Paths.models) } catch { log.error("QTS 模型加载失败：\(error.localizedDescription, privacy: .public)") }
        engine = Engine(spotter: s)
        if s == nil { problem = "跟踪模型缺失，移动文字将不跟随" }
        push()
        Task { await engine.warmUp(); warming = false; onState?() }
    }
    func saveKey() { Keychain.write(key); push() }
    func push() {
        engine.options.target = target
        engine.options.llm = refine ? LLMConfig(base: base, model: llm, key: key) : LLMConfig()
        engine.options.glossary = Dictionary(glossary.split(separator: "\n").compactMap { l in
            let p = l.split(separator: "=", maxSplits: 1).map { $0.trimmingCharacters(in: .whitespaces) }
            return p.count == 2 && !p[0].isEmpty ? (p[0], p[1]) : nil
        }, uniquingKeysWith: { $1 })
    }
    func toggle(pid: pid_t? = nil) {
        if running { session.stop(); running = false; onState?(); return }
        guard CGPreflightScreenCaptureAccess() || CGRequestScreenCaptureAccess() else { problem = "需要屏幕录制权限"; onState?(); return }
        problem = nil
        session.onError = { [weak self] in self?.problem = $0; self?.onState?() }
        session.syncEnabled = sync
        session.start(pid: pid); running = true; onState?()
    }
}

struct SettingsView: View {
    @Bindable var model: Model
    @State private var saved = false
    static let targets = [("zh-Hans", "简体中文"), ("zh-Hant", "繁體中文"), ("en", "English"), ("ja", "日本語"), ("ko", "한국어")]
    var body: some View {
        Form {
            Picker("译成", selection: $model.target) { ForEach(Self.targets, id: \.0) { Text($0.1).tag($0.0) } }
            Section { Toggle("移动文字防抖", isOn: $model.sync) } footer: { Text("文字移动时画面延后约 0.05 秒，译文与画面同步。动作游戏可关闭。") }
            Section {
                Toggle("AI 精修", isOn: $model.refine)
                if model.refine {
                    TextField("接口地址", text: $model.base, prompt: Text("https://…/v1"))
                    TextField("模型", text: $model.llm)
                    SecureField("API Key", text: $model.key).onSubmit { model.saveKey(); saved = true }
                    Button(saved ? "已保存" : "保存 Key") { model.saveKey(); saved = true }.onChange(of: model.key) { saved = false }
                }
            } footer: { if model.refine { Text("屏幕上的文字会发送到该接口。关闭后全部在本机翻译。") } }
            Section("固定译法") { TextEditor(text: $model.glossary).font(.body.monospaced()).frame(height: 90) .overlay(alignment: .topLeading) { if model.glossary.isEmpty { Text("Eve = 伊芙").foregroundStyle(.tertiary).padding(.leading, 5).allowsHitTesting(false) } } }
            Section { LabeledContent("译文缓存", value: "\(Engine.cache.count) 条"); Button("清空缓存") { Engine.cache.clear() } }
        }.formStyle(.grouped).frame(width: 420, height: 600)
    }
}

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let model = Model()
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    private var window: NSWindow?

    func applicationDidFinishLaunching(_ n: Notification) {
        let m = NSMenu(); m.delegate = self; item.menu = m
        model.onState = { [weak self] in self?.icon() }
        icon()
        HotKeys.shared.add(kVK_ANSI_T, optionKey | shiftKey) { [weak self] down in if down { self?.model.toggle() } }
        HotKeys.shared.add(kVK_ANSI_Grave, optionKey) { [weak self] down in self?.model.session.peek(down) }
        automation()
        if CommandLine.arguments.contains("--settings") { settings() }
    }
    /// 自动化：--start-pid 只认这个进程；--app-name 游戏名（播放录像时进程名没有意义）；--record 文件 --seconds 秒数，录完退出。
    private func automation() {
        let a = CommandLine.arguments
        func arg(_ k: String) -> String? { a.firstIndex(of: k).flatMap { $0 + 1 < a.count ? a[$0 + 1] : nil } }
        guard let p = arg("--start-pid").flatMap({ pid_t($0) }) else { return }
        model.session.appName = arg("--app-name")
        model.toggle(pid: p)
        guard let out = arg("--record"), let sec = arg("--seconds").flatMap({ Double($0) }) else { return }
        Task {
            while model.warming || model.session.current == nil { try? await Task.sleep(for: .milliseconds(30)) }
            guard let t = model.session.current else { return }
            do { try await Recorder().record(pid: p, area: t.frame, scale: 2, to: URL(filePath: out), seconds: sec) } catch { log.error("录制失败：\(error.localizedDescription, privacy: .public)") }
            NSApp.terminate(nil)
        }
    }
    private func icon() {
        let name = model.problem != nil ? "exclamationmark.bubble" : model.running ? "character.bubble.fill" : "character.bubble"
        item.button?.appearsDisabled = model.warming
        item.button?.image = NSImage(systemSymbolName: name, accessibilityDescription: model.running ? "实时翻译：开" : "实时翻译：关")
    }
    func menuNeedsUpdate(_ m: NSMenu) {
        m.removeAllItems()
        func add(_ t: String, _ a: Selector?, _ k: String = "", _ mods: NSEvent.ModifierFlags = []) { let i = NSMenuItem(title: t, action: a, keyEquivalent: k); i.keyEquivalentModifierMask = mods; i.target = self; m.addItem(i) }
        if let p = model.problem ?? model.engine.stats.llmError { add(p, p.contains("权限") ? #selector(privacy) : nil); m.addItem(.separator()) }
        if model.warming { add("正在准备识别模型…", nil) }
        add(model.running ? "停止翻译" : "翻译当前窗口", #selector(toggle), "t", [.option, .shift])
        if model.running { add("按住显示原文", nil, "`", .option) }
        m.addItem(.separator())
        add("设置…", #selector(settings), ",", .command)
        add("退出", #selector(quit), "q", .command)
    }
    @objc private func toggle() { model.toggle() }
    @objc private func quit() { NSApp.terminate(nil) }
    @objc private func privacy() { NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!) }
    @objc private func settings() {
        if window == nil {
            window = NSWindow(contentViewController: NSHostingController(rootView: SettingsView(model: model)))
            window!.title = "实时翻译"; window!.styleMask = [.titled, .closable]; window!.isReleasedWhenClosed = false; window!.center()
        }
        NSApp.activate(); window!.makeKeyAndOrderFront(nil)
    }
}
