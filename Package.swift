// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "LiveTranslation",
    platforms: [.macOS(.v26)],
    targets: [
        // 只依赖 Foundation：排版、跟踪、QTS 解码、翻译提示与缓存。移植其他平台时整块复用。
        .target(name: "LiveCore", swiftSettings: [.unsafeFlags(["-Ounchecked"], .when(configuration: .release))]),
        .executableTarget(name: "LiveTranslation", dependencies: ["LiveCore"]),
        .testTarget(name: "LiveCoreTests", dependencies: ["LiveCore"]),
    ],
    swiftLanguageModes: [.v5]
)
