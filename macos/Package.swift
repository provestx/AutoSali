// swift-tools-version: 5.10
import PackageDescription

let package = Package(
  name: "AutoOKX",
  platforms: [.macOS(.v14)],
  products: [
    .executable(name: "AutoOKX", targets: ["AutoOKX"]),
    .executable(name: "AutoOKXCheck", targets: ["AutoOKXCheck"]),
  ],
  targets: [
    .target(name: "AutoOKXCore", resources: [.process("Resources")]),
    .executableTarget(name: "AutoOKX", dependencies: ["AutoOKXCore"]),
    .target(name: "AutoOKXContracts", dependencies: ["AutoOKXCore"]),
    .executableTarget(name: "AutoOKXCheck", dependencies: ["AutoOKXContracts"]),
    .executableTarget(name: "AutoOKXLinkCheck", dependencies: ["AutoOKXCore"]),
    .testTarget(name: "AutoOKXCoreTests", dependencies: ["AutoOKXContracts", "AutoOKXCore"]),
  ]
)
