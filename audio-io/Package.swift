// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "audio-io",
    platforms: [.macOS(.v15)],  // Synchronization.Atomic; Core Audio process taps need 14.2
    targets: [
        .target(name: "AudioIO"),
        .executableTarget(
            name: "noirate-io",
            dependencies: ["AudioIO"],
            exclude: ["Info.plist"],
            linkerSettings: [
                // Embeds the usage descriptions macOS shows in its permission prompts.
                .unsafeFlags([
                    "-Xlinker", "-sectcreate", "-Xlinker", "__TEXT", "-Xlinker", "__info_plist",
                    "-Xlinker", "Sources/noirate-io/Info.plist",
                ])
            ]
        ),
        .testTarget(name: "AudioIOTests", dependencies: ["AudioIO"]),
        // The menu bar app that starts the tool at login. See "Starting by itself" in DESIGN.md.
        .target(name: "AppCore"),
        .executableTarget(name: "NoirateApp", dependencies: ["AppCore"], exclude: ["Info.plist"]),
        .testTarget(name: "AppCoreTests", dependencies: ["AppCore"]),
    ],
    swiftLanguageModes: [.v5]
)
