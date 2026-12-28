import Foundation

public struct RunStrategy: Decodable, Sendable, Equatable {
  public let rule: StrategyRule
  public let digest: String
  public init(_ entry: StrategyEntry) {
    rule = entry.rule
    digest = entry.digest
  }
  public var label: String { rule.title + " · " + rule.version }
  var valid: Bool {
    rule.engine == "autosali.direction.3m.v1" && rule.horizonSeconds == 180
      && rule.maxPositions == 1
      && rule.comparisonBps == 10 && (0...10).contains(rule.floorBps)
      && (51...65).contains(rule.longPercent) && rule.shortPercent == 100 - rule.longPercent
      && rule.id.range(
        of: #"\A(conservative|(balanced|explore)(-[1-9][0-9]{0,2})?)\z"#,
        options: .regularExpression) != nil
      && rule.version.range(of: #"\A[0-9]+\.[0-9]+\.[0-9]+\z"#, options: .regularExpression) != nil
      && digest.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil
  }
}

public struct StrategyRule: Decodable, Sendable, Equatable {
  public let id, version, engine, minApp, maxAppExclusive: String
  public let horizonSeconds, longPercent, shortPercent, floorBps, comparisonBps, maxPositions: Int

  public var title: String {
    if id == "conservative" { return "保守对照" }
    let parts = id.split(separator: "-")
    let name = parts.first == "balanced" ? "均衡实验" : "探索实验"
    return parts.count == 2 ? name + " " + parts[1] : name
  }

  public var thresholds: String {
    let negative = floorBps == 0 ? "0" : "−\(floorBps)"
    return
      "多头 ≥ \(longPercent)% 且收益 > \(floorBps) bp  ·  空头 ≤ \(shortPercent)% 且收益 < \(negative) bp"
  }
}

public struct StrategyEntry: Decodable, Sendable, Identifiable {
  public let rule: StrategyRule
  public let digest: String
  public let installed, compatible, newerAvailable: Bool
  public let commit: String?
  public let bytes: Int
  public var id: String { digest }
  public var label: String { "\(rule.title) · \(rule.version)" }
  public var source: String {
    if let commit { return "GitHub · provestx/AutoSali · " + commit.prefix(10) }
    return "内置 · 原 3M 费用对照"
  }
}

public struct StrategyState: Decodable, Sendable {
  public let app, token: String
  public let revision: Int?
  public let selected, previous: String?
  public let rows: [StrategyEntry]

  public var choice: StrategyEntry? { rows.first { $0.digest == selected } }
  public var available: Int { rows.filter { !$0.installed && $0.compatible }.count }

  public func confirmation(_ action: StrategyRequest.Action, row: StrategyEntry) throws
    -> StrategyRequest
  {
    guard let item = rows.first(where: { $0.id == row.id }), item.compatible else {
      throw ClientError.mismatch
    }
    switch action {
    case .install where !item.installed: break
    case .select where item.installed && item.digest != selected: break
    case .rollback where item.installed && item.digest == previous: break
    default: throw ClientError.mismatch
    }
    return StrategyRequest(op: action, digest: item.digest, token: token, confirmed: true)
  }
}

public struct StrategyRequest: Encodable, Sendable {
  public enum Action: String, Encodable, Sendable { case status, check, install, select, rollback }
  public let op: Action
  fileprivate let digest, token: String?
  fileprivate let confirmed: Bool?
  public static let status = Self(op: .status, digest: nil, token: nil, confirmed: nil)
  public static let check = Self(op: .check, digest: nil, token: nil, confirmed: nil)
}

/// 固定本机程序。-B 避免热更新在软件目录生成字节码，不转送账户、代理或密钥变量。
public struct StrategyClient: Sendable {
  private let root: URL
  private let home: URL?

  public init(root: URL? = nil, home: URL? = Client.location()) {
    self.root = UpdateClient(root: root).root
    self.home = home
  }

  public func run(_ request: StrategyRequest) async throws -> StrategyState {
    try await Task.detached(priority: .userInitiated) {
      let executable = root.appendingPathComponent(".venv/bin/python")
      guard let home, FileManager.default.isExecutableFile(atPath: executable.path),
        FileManager.default.fileExists(
          atPath: root.appendingPathComponent("src/autosali/strategies/__main__.py").path)
      else { throw ClientError.rejected("请从完整安装的 AutoSali 打开策略库。") }
      let process = Process()
      let input = Pipe()
      let output = Pipe()
      process.currentDirectoryURL = root
      process.executableURL = executable
      process.arguments = ["-I", "-B", "-m", "autosali.strategies"]
      process.environment = [
        "AUTOSALI_ENV": "demo", "AUTOSALI_HOME": home.path,
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
      ]
      process.standardInput = input
      process.standardOutput = output
      process.standardError = FileHandle.nullDevice
      let payload = try JSONEncoder().encode(request)
      guard payload.count <= 2048 else { throw ClientError.oversized }
      try process.run()
      defer { if process.isRunning { process.terminate() } }
      try input.fileHandleForWriting.write(contentsOf: payload)
      try input.fileHandleForWriting.close()
      var data = Data()
      while true {
        let more = output.fileHandleForReading.availableData
        if more.isEmpty { break }
        data.append(more)
        guard data.count <= 65536 else { throw ClientError.oversized }
      }
      process.waitUntilExit()
      let result = try JSONDecoder().decode(Response.self, from: data)
      guard (process.terminationStatus == 0) == result.ok else { throw ClientError.mismatch }
      guard result.ok, let state = result.state else {
        throw ClientError.rejected(result.message ?? "未能核实本机策略库。")
      }
      return state
    }.value
  }

  private struct Response: Decodable {
    let ok: Bool
    let state: StrategyState?
    let message: String?
  }
}
