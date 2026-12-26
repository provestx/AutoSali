// swift-tools-version: 5.10
import PackageDescription

let package = Package(
  name: "AutoSali",
  platforms: [.macOS(.v14)],
  products: [
    .executable(name: "AutoSali", targets: ["AutoSali"]),
    .executable(name: "AutoSaliCheck", targets: ["AutoSaliCheck"]),
  ],
  targets: [
    .target(name: "AutoSaliCore", resources: [.process("Resources")]),
    .executableTarget(name: "AutoSali", dependencies: ["AutoSaliCore"]),
    .target(name: "AutoSaliContracts", dependencies: ["AutoSaliCore"]),
    .executableTarget(name: "AutoSaliCheck", dependencies: ["AutoSaliContracts"]),
    .executableTarget(name: "AutoSaliLinkCheck", dependencies: ["AutoSaliCore"]),
    .testTarget(name: "AutoSaliCoreTests", dependencies: ["AutoSaliContracts", "AutoSaliCore"]),
  ]
)
