import Foundation
#if canImport(CoreGraphics)
import CoreGraphics
#endif
import Testing
@testable import LiveCore

func line(_ s: String, _ x: Double, _ y: Double, _ w: Double, _ h: Double = 20) -> OCRLine { OCRLine(s, CGRect(x: x, y: y, width: w, height: h)) }
let screen = CGSize(width: 1280, height: 720)

@Suite struct LayoutTests {
    @Test func subtitleBecomesOneSentence() {
        let p = Layout.paragraphs([line("Many years ago, people", 100, 100, 300), line("fought fierce battles to", 90, 124, 320), line("win this land.", 150, 148, 200)])
        #expect(p.map(\.text) == ["Many years ago, people fought fierce battles to win this land."])
    }
    @Test func menuStaysSeparate() {
        #expect(Layout.paragraphs([line("New Game", 100, 100, 120), line("Continue", 100, 130, 110), line("Settings", 100, 160, 110)]).count == 3)
    }
    @Test func splitLineIsRejoined() {
        #expect(Layout.paragraphs([line("is optional", 208, 101, 100), line("But efficiency", 100, 100, 100)]).map(\.text) == ["But efficiency is optional"])
    }
    @Test func terminalLinesStaySeparate() {
        // 上方有一行更宽的，说明这一列还能写到更右边
        let p = Layout.paragraphs([line("git add projects/-Users-me-Codes-api/memory 2>/dev/null; git commit -qm memory; ls /tmp | head -1", 160, -26, 1600), line("9c18d92 memory: post publishes with api/workers/blog", 150, 0, 630), line("ls: cannot access '/tmp/api-issues': No such file or directory", 150, 26, 750), line("n8 asleep", 150, 52, 108)])
        #expect(p.count == 4)
    }
    @Test func mixedLineTakesHanReading() {
        let auto = [line("post @ÆR deploy key", 0, 0, 200), line("ls: cannot access", 0, 30, 170), line("已关闭", 0, 60, 60)]
        let zh = [line("post 仓库只读 deploy key", 0, 1, 202), line("Ls： cannot access", 0, 30, 170), line("己关闭", 0, 60, 60)]
        #expect(Set(Layout.preferHan(auto, over: zh).map(\.text)) == ["post 仓库只读 deploy key", "ls: cannot access", "已关闭"])
    }
    @Test func rightAlignedGameLabels() {
        func t(_ l: OCRLine, _ c: SIMD3<Float>) -> OCRLine { var o = l; o.tint = c; return o }
        let red = SIMD3<Float>(255, 80, 80), teal = SIMD3<Float>(60, 120, 110)
        let p = Layout.paragraphs([t(line("CIRCULATORY", 424, 482, 135, 22), red), t(line("SYSTEM", 478, 514, 81, 22), red), t(line("NO CYBERWARE TO INSTALL", 313, 553, 246, 18), teal)])
        #expect(p.map(\.text) == ["CIRCULATORY SYSTEM", "NO CYBERWARE TO INSTALL"])
        #expect(p.allSatisfy { $0.alignment == .trailing })
    }
    @Test func nearlyFlushTitlesJoin() {
        #expect(Layout.paragraphs([line("NERVOUS", 573, 715, 100, 25), line("SYSTEM", 583, 749, 90, 23)]).map(\.text) == ["NERVOUS SYSTEM"])
        #expect(Layout.paragraphs([line("Continue", 100, 100, 110), line("Settings", 100, 130, 110), line("Quit", 100, 160, 60)]).count == 3)
    }
    @Test func formLabelStaysApartFromField() {
        var a = line("Display in map:", 328, 312, 96, 18), b = line("Loop", 434, 312, 32, 18)
        #expect(Layout.paragraphs([a, b]).count == 2)
        a = line("Technical", 328, 312, 60, 18); b = line("maneuvers", 393, 312, 60, 18)
        #expect(Layout.paragraphs([a, b]).count == 1)
        a.ground = SIMD3(230, 230, 230); b.ground = SIMD3(255, 226, 120)
        #expect(Layout.paragraphs([a, b]).count == 2)
    }
    @Test func widerGapEndsParagraph() {
        let p = Layout.paragraphs([line("Some call these decks battleships. When it comes", 0, 0, 330, 18), line("to system security and fortified anti-theft", 0, 20, 280, 18), line("protocols, it's a foolproof piece of machinery.", 0, 40, 300, 18), line("a weight row below", 0, 74, 140, 18)])
        #expect(p.count == 2)
    }
    @Test func farHudValueIsNotJoined() { #expect(Layout.paragraphs([line("Speed", 0, 0, 60), line("120", 300, 0, 40)]).count == 2) }
}

@Suite struct TextTests {
    @Test func ocrConfusables() { #expect(TextTools.similarity("SETTINGS", "SETTING5") == 1) }
    @Test func skipsTargetLanguageAndNumbers() {
        #expect(!TextTools.needsTranslation("开始游戏", target: "zh-Hans"))
        #expect(!TextTools.needsTranslation("12:45 / 60", target: "zh-Hans"))
        #expect(TextTools.needsTranslation("冒険の書をつくる", target: "zh-Hans"))
        #expect(TextTools.needsTranslation("New Game", target: "zh-Hans"))
    }
    @Test func codeIsLeftAlone() {
        for c in ["s=open(p).read(); assert s.count(a)==1,(p,a)", "cd ~/.claude; git log --oneline -1 2>&1 | tail -1", "sub('blog_project_blog.md','post')"] { #expect(!TextTools.needsTranslation(c, target: "zh-Hans"), "\(c)") }
        for c in ["ls: cannot access '/tmp/api-issues': No such file or directory", "bypass permissions on (shift+tab to cycle)", "Press [E] to open", "HP: 120/300 (Poisoned)", "Shell cwd was reset to /Users/me/Codes/api"] { #expect(TextTools.needsTranslation(c, target: "zh-Hans"), "\(c)") }
        #expect(TextTools.isRedundant("sub'blog_project.md", of: "sUbC'blog_project.md") && !TextTools.isRedundant("设置", of: "Settings"))
    }
    @Test func iconsStayOnScreen() {
        let p = Layout.paragraphs([line("• Baked for 1m", 100, 0, 140)])
        #expect(p[0].text == "Baked for 1m" && p[0].rect.minX == 120)
    }
    @Test func queryCutsAtWord() {
        #expect(TextTools.spotQuery("Take this rusted key. Beyond the cellar", maxLen: 24) == "Take this rusted key.")
        #expect(TextTools.spotQuery("OK", maxLen: 24) == nil)
    }
}

@Suite struct GeometryTests {
    @Test func fitRecoversTransform() {
        let q = Quad(CGRect(x: 10, y: 20, width: 200, height: 30)), m = Similarity(a: 1.2 * cos(0.3), b: 1.2 * sin(0.3), tx: 40, ty: -7)
        let f = Similarity.fit(q, m.apply(q))
        #expect(abs(f.scale - 1.2) < 1e-9 && abs(f.angle - 0.3) < 1e-9 && abs(f.tx - 40) < 1e-6)
        #expect(distance(m.then(m.inverse).apply(q.tl), q.tl) < 1e-9)
    }
}

@Suite struct TrackerTests {
    let hello = line("Careful out there, traveler", 100, 100, 260)
    func moved(_ dx: Double) -> OCRLine { line(hello.text, 100 + dx, 100, 260) }

    @Test func jitterDoesNotMoveOrRetranslate() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        #expect(t.takePending(target: "zh-Hans").count == 1)
        t.ingest(Layout.paragraphs([line("Careful out there, travcler", 102, 101, 262)]), capturedAt: 0.3, frame: screen)
        #expect(t.blocks.count == 1 && t.blocks[0].quad.tl == CGPoint(x: 100, y: 100))
        #expect(t.takePending(target: "zh-Hans").isEmpty)
    }
    @Test func lateOCRKeepsSpotterMotion() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        let b = t.blocks[0]
        t.observe(b, spots: [Spot(quad: Quad(hello.rect), score: 1)], at: 0.01)
        t.observe(b, spots: [Spot(quad: Quad(moved(50).rect), score: 1)], at: 0.1)
        t.observe(b, spots: [Spot(quad: Quad(moved(120).rect), score: 1)], at: 0.2)
        t.ingest(Layout.paragraphs([moved(50)]), capturedAt: 0.1, frame: screen)  // 0.1 时刻的画面，现在才识别完
        #expect(t.blocks.count == 1 && abs(t.blocks[0].quad.tl.x - 220) < 1)
    }
    @Test func extrapolatesMotionButNotStillText() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        let b = t.blocks[0]
        for i in 0...5 { t.observe(b, spots: [Spot(quad: Quad(moved(Double(i) * 10).rect), score: 1)], at: 0.01 + Double(i) / 30) }
        let x = b.pose(at: 0.01 + 7.0 / 30).apply(CGPoint(x: 100, y: 100)).x  // 速度 300 px/s，再过两帧应到 +70
        #expect(abs(x - 170) < 4)
        #expect(abs(b.pose(at: 0.01 + 2.5 / 30).apply(CGPoint(x: 100, y: 100)).x - 125) < 0.5 && b.isMoving(at: 0.2))  // 两次观测之间走插值
        #expect(b.pose(at: 5) == b.transform && !b.isMoving(at: 5))  // 很久没有新观测就不外推
    }
    @Test func registrationSuppressesSpotterNoise() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        let b = t.blocks[0], noise = [0.8, -0.9, 0.7, -0.6, 0.9, -0.8, 0.5, -0.7]
        t.observe(b, spots: [Spot(quad: Quad(hello.rect), score: 1)], at: 0.01)
        var worst = 0.0
        for i in 1...40 {
            let truth = Double(i) * 5
t.advance(b, by: CGPoint(x: 5, y: 0), at: 0.01 + Double(i) / 30)
            t.observe(b, spots: [Spot(quad: Quad(moved(truth + noise[i % 8]).rect), score: 1)], at: 0.01 + Double(i) / 30)
            worst = max(worst, abs(b.quad.tl.x - 100 - truth))
        }
        #expect(worst < 0.4)
    }
    @Test func regroupedTextReplacesOldBlockAtOnce() {
        let t = Tracker(), a = line("Fresh potions and enchanted", 100, 100, 260), b = line("scrolls! Half price before sunset.", 100, 124, 300)
        t.ingest(Layout.paragraphs([a, b]), capturedAt: 0, frame: screen)
        #expect(t.blocks.count == 1)
        t.ingest([Paragraph(lines: [a]), Paragraph(lines: [b])], capturedAt: 0.3, frame: screen)
        let r = t.blocks.map(\.quad.bounds)
        #expect(t.blocks.count == 2 && r[0].intersection(r[1]).isNull)
    }
    @Test func fragmentsDoNotReplaceUnchangedBlock() {
        let t = Tracker(), whole = Paragraph(lines: [line("CIRCULATORY", 100, 100, 135), line("SYSTEM", 154, 130, 81)])
        t.ingest([whole], capturedAt: 0, frame: screen)
        t.ingest([Paragraph(lines: [whole.lines[0]]), Paragraph(lines: [whole.lines[1]])], capturedAt: 0.3, frame: screen, unchanged: [0])
        t.ingest([], capturedAt: 0.6, frame: screen, unchanged: [0])
        #expect(t.blocks.map(\.text) == ["CIRCULATORY SYSTEM"])
    }
    @Test func reanchoringBumpsEpoch() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        let e = t.blocks[0].epoch
        t.ingest(Layout.paragraphs([line("Completely different words", 100, 100, 260)]), capturedAt: 0.3, frame: screen)
        #expect(t.blocks.count == 1 && (t.blocks[0].epoch > e || t.blocks[0].text != hello.text))
    }
    @Test func disappearsWhenSpotterLosesIt() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        t.observe(t.blocks[0], spots: [], at: 0.1)
        #expect(t.blocks[0].visible)
        t.observe(t.blocks[0], spots: [], at: 0.2)
        #expect(!t.blocks[0].visible)
    }
    @Test func partlyCoveredTextDoesNotShift() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        let b = t.blocks[0]
        #expect(t.observe(b, spots: [Spot(quad: Quad(hello.rect), score: 1)], at: 0.1))
        #expect(t.observe(b, spots: [Spot(quad: Quad(CGRect(x: 180, y: 100, width: 180, height: 20)), score: 1)], at: 0.2))
        #expect(b.visible && abs(b.quad.tl.x - 100) < 1e-6 && abs(b.transform.scale - 1) < 1e-6)
    }
    @Test func observeReportsWhetherTextWasSeen() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        #expect(t.observe(t.blocks[0], spots: [Spot(quad: Quad(hello.rect), score: 1)], at: 0.1))
        #expect(!t.observe(t.blocks[0], spots: [], at: 0.2))
    }
    @Test func changedNumberUpdatesTranslationInPlace() {
        let t = Tracker()
        func feed(_ s: String, _ at: Double) { t.ingest(Layout.paragraphs([line("Gold remaining: \(s) coins", 100, 100, 260)]), capturedAt: at, frame: screen) }
        feed("120", 0)
        let p = t.takePending(target: "zh-Hans")[0]
        t.apply("初稿 120", to: p.block.id, revision: p.revision, refined: false)
        feed("121", 0.3)
        #expect(t.blocks[0].translation == "初稿 121")
        t.apply("剩余金币 120 枚", to: p.block.id, revision: p.revision, refined: true)  // 精修回来时数字已经变了
        #expect(t.blocks[0].translation == "剩余金币 121 枚")
        for (i, (seen, shown)) in [("12I", "121"), ("950", "950"), ("1,000", "1,000"), ("7", "7"), ("1500", "1500")].enumerated() {
            feed(seen, 0.6 + Double(i))
            #expect(t.blocks[0].translation == "剩余金币 \(shown) 枚")
            #expect(t.takePending(target: "zh-Hans").isEmpty)
        }
    }
    @Test func typewriterWaitsUntilStable() {
        let t = Tracker()
        func feed(_ s: String, _ at: Double) { t.ingest(Layout.paragraphs([line(s, 100, 100, Double(s.count) * 10)]), capturedAt: at, frame: screen) }
        feed("Take this", 0); _ = t.takePending(target: "zh-Hans")
        feed("Take this rusted", 0.2)
        #expect(t.takePending(target: "zh-Hans").isEmpty)
        feed("Take this rusted key.", 0.4); feed("Take this rusted key.", 0.6)
        #expect(t.takePending(target: "zh-Hans").map(\.text) == ["Take this rusted key."])
        #expect(t.blocks.count == 1)
    }
    @Test func staleTranslationIsDropped() {
        let t = Tracker()
        t.ingest(Layout.paragraphs([hello]), capturedAt: 0, frame: screen)
        t.apply("精修", to: 0, revision: 0, refined: true)
        t.apply("初稿", to: 0, revision: 0, refined: false)
        t.apply("过期", to: 0, revision: 7, refined: true)
        #expect(t.blocks[0].translation == "精修")
    }
}

@Suite struct TranslationTests {
    @Test func parseToleratesFencesAndGaps() {
        #expect(Prompt.parse("```json\n{\"1\":\"你好\",\"3\":5}\n```", items: ["Hello", "x", "y"]) == ["你好", nil, nil])
        #expect(Prompt.parse("抱歉", items: ["a"]) == [nil])
    }
    @Test func glossaryChangesOnlyAffectedKeys() {
        func key(_ s: String, _ g: [String: String]) -> String { TranslationCache.key(s, engine: "m|app", target: "zh-Hans", glossary: g) }
        #expect(key("Eve  is here", [:]) == "\(Prompt.version)|m|app|zh-Hans|Eve is here")
        #expect(key("Eve is here", ["eve": "伊芙"]) != key("Eve is here", [:]))
        #expect(key("Eve is here", ["Eve": "伊芙"]) != key("Eve is here", ["Eve": "夏娃"]))
        #expect(key("Settings", ["Eve": "伊芙"]) == key("Settings", [:]))
    }
    @Test func cachePersists() throws {
        let u = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        TranslationCache(url: u).set("k", "值")
        #expect(TranslationCache(url: u)["k"] == "值")
        try FileManager.default.removeItem(at: u)
    }
}

@Suite struct DecodeTests {
    @Test func votesRecoverBox() {
        // 合成一个 20×4 格的匹配区，偏移指向真实四角
        let box = CGRect(x: 40, y: 40, width: 80, height: 16), q = Quad(box).points
        func enc(_ v: Double) -> Float { Float((v < 0 ? -1 : 1) * log1p(abs(v) / 4)) }
        let s = QTSDecode.decode(width: 40, height: 30) { c, y, x in
            let p = CGPoint(x: (Double(x) + 0.5) * 4, y: (Double(y) + 0.5) * 4)
            if c == 0 { return box.contains(p) ? 4 : -6 }
            let k = (c - 1) / 2, t = k < 4 ? q[k] : CGPoint(x: p.x, y: k == 4 ? box.minY : box.maxY)
            return (c - 1) % 2 == 0 ? enc(t.x - p.x) : enc(t.y - p.y)
        }
        #expect(s.count == 1 && zip(s[0].quad.points, q).allSatisfy { distance($0, $1) < 0.01 })
    }
}

/// 与 Windows / Linux 版共用的用例：同样的输入，两边必须给出同样的结果。
@Suite struct SharedCases {
    static let root = try! JSONSerialization.jsonObject(with: Data(contentsOf: URL(filePath: #filePath).deletingLastPathComponent().appending(path: "../../fixtures/core_cases.json"))) as! [String: Any]
    static func color(_ v: Any?) -> SIMD3<Float>? { (v as? [Double]).map { SIMD3(Float($0[0]), Float($0[1]), Float($0[2])) } }

    @Test func layout() {
        for c in Self.root["layout"] as! [[String: Any]] {
            let name = c["name"] as! String
            let lines = (c["lines"] as! [[String: Any]]).map { d -> OCRLine in
                let r = d["rect"] as! [Double]
                var l = OCRLine(d["text"] as! String, CGRect(x: r[0], y: r[1], width: r[2], height: r[3]))
                l.tint = Self.color(d["tint"]); l.ground = Self.color(d["ground"])
                return l
            }
            let p = Layout.paragraphs(lines)
            if let n = c["count"] as? Int { #expect(p.count == n, "\(name)") }
            if let e = c["expect"] as? [String] { #expect(p.map(\.text) == e, "\(name)") }
            if let a = c["align"] as? [String] { #expect(p.map { "\($0.alignment)" } == a, "\(name)") }
            if let x = c["x"] as? [Double] { #expect(p.map { Double($0.rect.minX) } == x, "\(name)") }
        }
    }
    @Test func text() {
        let t = Self.root["text"] as! [String: [[Any]]]
        for c in t["similarity"]! { #expect(abs(TextTools.similarity(c[0] as! String, c[1] as! String) - (c[2] as! NSNumber).doubleValue) < 0.01, "\(c)") }
        for c in t["needs"]! { #expect(TextTools.needsTranslation(c[0] as! String, target: c[1] as! String) == (c[2] as! Bool), "\(c)") }
        for c in t["query"]! { #expect(TextTools.spotQuery(c[0] as! String, maxLen: c[1] as! Int) == c[2] as? String, "\(c)") }
        for c in t["redundant"]! { #expect(TextTools.isRedundant(c[0] as! String, of: c[1] as! String) == (c[2] as! Bool), "\(c)") }
        for c in t["language"]! { #expect(TextTools.language(c[0] as! String) == c[1] as! String, "\(c)") }
        for c in t["renumber"]! { #expect(TextTools.renumber(c[0] as! String, c[1] as! String, c[2] as! String) == c[3] as? String, "\(c)") }
    }
}
