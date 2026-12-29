import Foundation
#if canImport(CryptoKit)
  import CryptoKit
#endif

/// 仅历史包使用随软件登记的两代摘要。
public enum StrategyEdition: String, CaseIterable, Sendable {
  case current = "0.4"
  case previous = "0.3"

  public var title: String { (self == .current ? "当次 " : "上次 ") + rawValue }
  public var version: String { rawValue + ".0" }

  func digest(_ id: String) -> String? {
    switch (self, id) {
    case (.current, "conservative"): return "31b45c1fef48d1bff0996053f6c9e6f0286a1f4497ab6b7fbcc299a611e1822e"
    case (.current, "balanced"): return "752dc4e53242d26c72d4c785a73e124978771842e50bcdaaf44caabd12cd604a"
    case (.current, "explore"): return "0d2606d7064382c1c4792db579eb47ee5c9ab69e02986c48852bc64a249d1ad9"
    case (.current, "aggressive"): return "8237ab10fe5a6eb41e154f0e9a6edcafb65123d4c9bb2ef3430ead0c2cbbd09a"
    case (.previous, "conservative"): return "c00d14fd8792036cfcfba6c71507b1788ce2727c442b41139cca3660db230624"
    case (.previous, "balanced"): return "32f0bdc3c257a6ae1addfcb5b76342109bd346528739f46e882c0f204686febd"
    case (.previous, "explore"): return "c820a85cfd5ef1a00f5de55b51b073885758445b7d0f19b0815893bebee0c31d"
    case (.previous, "aggressive"): return "03bac110f2017f59e1668ec97c6c2278f3f2e65e6ee30767664a7a9e1fdd0518"
    default: return nil
    }
  }
}

public struct RunStrategy: Decodable, Sendable, Equatable {
  public let rule: StrategyRule
  public let digest: String
  public private(set) var limit: Int?
  public var capacity: Int { limit ?? 1 }
  public var fingerprint: String { "策略摘要 " + String(digest.prefix(12)) }
  public var allocation: String { "\(label) · 最多 \(capacity) 币" }
  func selecting(_ positions: Int) -> Self {
    var chosen = self
    if rule.multi { chosen.limit = positions }
    return chosen
  }
  public init(_ entry: StrategyEntry) {
    rule = entry.rule
    digest = entry.digest
    limit = rule.multi ? 1 : nil
  }
  public var label: String { rule.title + " · " + rule.displayVersion }
  static func fivePreset(_ id: String) -> (digest: String, long: Int, floor: Int)? {
    switch id {
    case "conservative": return ("63b244cca22a92f5d4a004cd82a1f9d24230fc7d80452d7357a5ec98c2855ad6", 5500, 10)
    case "balanced": return ("896e41ce0bd0f6e579901ef5d3084da9c266a117bc8351bc0805ef406d2f763d", 5400, 5)
    case "explore": return ("0d1e3607b83d1ae5e406824de8d3ee8335f3c65611c9fe4623cb34281a613182", 5200, 0)
    case "aggressive": return ("d802b853c27c78054644ddd391ebc5302f658af5d4d3cdc0331c19fb01a2bb8b", 5050, 0)
    default: return nil
    }
  }
  static func exitPreset(_ id: String) -> (digest: String, profit: Int, loss: Int)? {
    switch id {
    case "conservative": return ("9fae6eecf0b3e44d077562122a8f37ef1a3f185ccb432bd45f514dc9f1e9d25e", 60, 30)
    case "balanced": return ("e0f4e89e0246d6c06a768e33e11675a5792bc5a6c7b6761af5e820e76b076fc3", 80, 40)
    case "explore": return ("7208495820c3afb2d55ddb3dfb513d8481396c30f9a19f0c4f53788d21554872", 100, 50)
    case "aggressive": return ("9322110c9d495bb26f033b54491bd5895832a09afe99881025420aeb4c91d8d5", 120, 60)
    default: return nil
    }
  }
  // 导出、回执和启动分别使用相同的版本、兼容区间和摘要。
  static func matchesProfile(id: String, version: String?, minApp: String?, maxApp: String?,
    digest: String, exits: Bool) -> Bool
  {
    let edition: StrategyEdition = exits ? .current : .previous
    if version == edition.version {
      return minApp == "0.6.0" && maxApp == "0.7.0" && digest == edition.digest(id)
    }
    return version == (exits ? "4.0.0" : "3.0.0")
      && minApp == (exits ? "0.5.28" : "0.5.16") && maxApp == "0.6.0"
      && digest == (exits ? exitPreset(id)?.digest : fivePreset(id)?.digest)
  }

  var valid: Bool {
    if rule.intent {
      guard let limit, rule.validIntent(digest: digest) else { return false }
      return (1...rule.maxPositions).contains(limit)
    }
    if rule.hasIntentFields { return false }
    if rule.parameters {
      guard let limit, rule.validParameters(digest: digest) else { return false }
      return (1...rule.maxPositions).contains(limit)
    }
    guard rule.minApp != nil, rule.maxAppExclusive != nil, rule.minProtocol == nil,
      rule.beforeProtocol == nil, rule.risk == nil, rule.modelCapability == nil else { return false }
    if rule.edition != nil && !rule.five { return false }
    if !rule.exits && (rule.takeProfitBps != nil || rule.stopLossBps != nil || rule.version == "4.0.0") {
      return false
    }
    if rule.five {
      guard let limit, (1...5).contains(limit),
        Self.matchesProfile(id: rule.id, version: rule.version, minApp: rule.minApp,
          maxApp: rule.maxAppExclusive, digest: digest, exits: rule.exits),
        rule.schema == (rule.exits ? "autosali.strategy.v4" : "autosali.strategy.v3"),
        rule.horizonSeconds == 180,
        rule.comparisonBps == 10, let expected = Self.fivePreset(rule.id)
      else { return false }
      if rule.exits {
        guard let plan = Self.exitPreset(rule.id),
          rule.takeProfitBps == plan.profit, rule.stopLossBps == plan.loss else { return false }
      }
      return rule.longProbBps == expected.long
        && rule.shortProbBps == 10000 - expected.long && rule.floorBps == expected.floor
        && rule.longPercent == nil && rule.shortPercent == nil
    }
    guard let long = rule.longPercent, rule.longProbBps == nil, rule.shortProbBps == nil else { return false }
    if rule.multi {
      guard let limit, (1...3).contains(limit), rule.version == "2.0.0",
        rule.minApp == "0.5.14", rule.maxAppExclusive == "0.6.0" else { return false }
      let required: (String, Int, Int)
      switch rule.id {
      case "conservative":
        required = ("970b97057d959bb384a1bb7bacf7597e3f43f006ae5ed716beab72bb92a556f5",55,10)
      case "balanced":
        required = ("a25751857351f9387b6b63b252d703a2ce6f7827b0e5e206d2065b48fd9d962c",54,5)
      case "explore":
        required = ("604c3aaf44cfe3abc8630ab276c3db08ebfa0791fca7007a8a88dd3f550591e8",52,0)
      default: return false
      }
      guard digest == required.0, rule.longPercent == required.1, rule.floorBps == required.2 else { return false }
    } else if rule.engine != "autosali.direction.3m.v1" || rule.maxPositions != 1 || limit != nil {
      return false
    }
    return rule.horizonSeconds == 180
      && rule.comparisonBps == 10 && (0...10).contains(rule.floorBps)
      && (51...65).contains(long) && rule.shortPercent == 100 - long
      && rule.id.range(
        of: #"\A(conservative|(balanced|explore)(-[1-9][0-9]{0,2})?)\z"#,
        options: .regularExpression) != nil
      && rule.version.range(of: #"\A[0-9]+\.[0-9]+\.[0-9]+\z"#, options: .regularExpression) != nil
      && digest.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil
  }
}

public struct StrategyRule: Codable, Sendable, Equatable {
  public let id, version, engine: String
  public let minApp, maxAppExclusive, minProtocol, beforeProtocol, risk, modelCapability: String?
  public static let parameterSchema = "autosali.parameters.v1"
  public var parameters: Bool { schema == Self.parameterSchema }

  public let universe: String?
  public let horizons: [Int]?
  public let symbols: [String]?
  public let validFromMs, validUntilMs, targetBps, tailBps, rebalanceEvery: Int?
  public let allowExtrapolation, coverCosts: Bool?
  public var intent: Bool { schema == "autosali.intent.v1" }
  var hasIntentFields: Bool {
    universe != nil || horizons != nil || symbols != nil || validFromMs != nil || validUntilMs != nil
      || targetBps != nil || tailBps != nil || rebalanceEvery != nil || allowExtrapolation != nil || coverCosts != nil
  }
  public func supports(_ seconds: Int, at target: Int) -> Bool {
    intent && horizons?.contains(seconds) == true && (validFromMs ?? Int.max) <= target && target < (validUntilMs ?? 0)
  }
  func validIntent(digest: String) -> Bool {
    guard intent, componentVersion(minProtocol) == [1, 2, 0],
      let upper = componentVersion(beforeProtocol), [1, 2, 0].lexicographicallyPrecedes(upper),
      componentVersion(version) != nil, minApp == nil, maxAppExclusive == nil,
      id.range(of: #"\A[a-z][a-z0-9-]{0,39}\z"#, options: .regularExpression) != nil,
      ["direction-mean.v1", "probability-mean.v1"].contains(engine),
      modelCapability == "provmo.forecast.v1", risk == "isolated-net-no-add-reduce-only.v1",
      let first = validFromMs, let until = validUntilMs, 0 < first, first < until, until < 253402300800000,
      let horizons, (1...8).contains(horizons.count), Set(horizons).count == horizons.count,
      horizons.contains(horizonSeconds), horizons.allSatisfy({ (60...86400).contains($0) && $0 % 60 == 0 }),
      let symbols, symbols.count <= 1024, Set(symbols).count == symbols.count,
      symbols.allSatisfy({ $0.range(of: #"\A[A-Z0-9]{1,32}-USDT-SWAP\z"#, options: .regularExpression) != nil }),
      universe == (symbols.isEmpty ? "okx-demo-linear-usdt-swaps" : "declared-symbols"),
      allowExtrapolation != nil, coverCosts != nil, (1...24).contains(rebalanceEvery ?? 0),
      (1...10000).contains(targetBps ?? 0), (1...500).contains(tailBps ?? 0),
      (1...5).contains(maxPositions), comparisonBps == 10, (0...100).contains(floorBps),
      longPercent == nil, shortPercent == nil, let long = longProbBps, let short = shortProbBps,
      (5000...9900).contains(long), (100...5000).contains(short), short <= 10000 - long,
      (1...60).contains(stopLossBps ?? 0), (1...120).contains(takeProfitBps ?? 0),
      validHex(digest, count: 64) else { return false }
    return matchesDigest(digest)
  }

  func validParameters(digest: String) -> Bool {
    let reader = [1, 0, 0]
    guard parameters, let lower = componentVersion(minProtocol),
      let upper = componentVersion(beforeProtocol),
      !reader.lexicographicallyPrecedes(lower), reader.lexicographicallyPrecedes(upper),
      componentVersion(version) != nil, minApp == nil, maxAppExclusive == nil,
      id.range(of: #"\A[a-z][a-z0-9-]{0,39}\z"#,
        options: .regularExpression) != nil,
      engine == "autosali.direction.3m.v4", risk == "isolated-net-no-add-reduce-only.v1",
      modelCapability == "demo.probability-return.180.v1", horizonSeconds == 180,
      (1...5).contains(maxPositions), comparisonBps == 10, (0...10).contains(floorBps),
      longPercent == nil, shortPercent == nil, let long = longProbBps,
      (5050...6500).contains(long), shortProbBps == 10000 - long,
      (1...60).contains(stopLossBps ?? 0), (1...120).contains(takeProfitBps ?? 0),
      validHex(digest, count: 64) else { return false }
    return matchesDigest(digest)
  }

  private func matchesDigest(_ digest: String) -> Bool {
    #if canImport(CryptoKit)
      let encoder = JSONEncoder()
      encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
      guard var bytes = try? encoder.encode(self) else { return false }
      bytes.append(10)
      return SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined() == digest
    #else
      // Linux 协议验收由本地 Python 入口复核完整摘要。
      return true
    #endif
  }
  public let schema: String?
  public let longPercent, shortPercent, longProbBps, shortProbBps: Int?
  public let horizonSeconds, floorBps, comparisonBps, maxPositions: Int
  public let takeProfitBps, stopLossBps: Int?
  public var edition: StrategyEdition? { (parameters || intent) ? nil : StrategyEdition.allCases.first { $0.version == version } }
  public var displayVersion: String {
    if parameters || intent { return version }
    if let edition { return edition.rawValue }
    switch version {
    case "4.0.0": return "0.4"
    case "3.0.0": return "0.3"
    case "2.0.0": return "0.2"
    case "1.0.0": return "0.1"
    default: return version
    }
  }
  public var exits: Bool { engine == "autosali.direction.3m.v4" && (parameters || maxPositions == 5) }
  public var five: Bool { exits || engine == "autosali.direction.3m.v3" && maxPositions == 5 }
  public var exitSummary: String? {
    guard exits || intent, let profit = takeProfitBps, let loss = stopLossBps else { return nil }
    func rate(_ bps: Int) -> String {
      NSDecimalNumber(decimal: Decimal(bps) / 100).stringValue + "%"
    }
    return "止盈 " + rate(profit) + " · 止损 " + rate(loss) + " · 按成交均价与标记价计算"
  }

  public var multi: Bool { intent || five || engine == "autosali.direction.3m.v2" && maxPositions == 3 }
  public var scope: String {
    if intent {
      let source = universe == "okx-demo-linear-usdt-swaps" ? "开放候选" : "限定合约"
      let periods = (horizons ?? []).map { ModelCatalog.Row.period($0) }.joined(separator: "、")
      return "\(periods) · \(source) · 最多 \(maxPositions) 席"
    }
    return parameters ? "组合 · 最多 \(maxPositions) 币" : five ? "五币组合 · 可选 1–5 币" : multi ? "组合 · 可选 1–3 币" : "旧版 · 限 1 币" }

  public var title: String {
    if intent && !["conservative", "balanced", "explore", "aggressive"].contains(id) {
      return id == "direction-mean" ? "方向与收益对照" : "意图策略 · " + id
    }
    if parameters { return "参数策略 · " + id }
    let parts = id.split(separator: "-")
    let name: String
    switch parts.first {
    case "conservative": name = "保守对照"
    case "aggressive": name = "激进探索"
    case "balanced": name = "均衡实验"
    default: name = "探索实验"
    }
    return parts.count == 2 ? name + " " + parts[1] : name
  }

  private func percent(_ points: Int?, _ old: Int?) -> String {
    if let points { return NSDecimalNumber(decimal: Decimal(points) / 100).stringValue }
    return old.map(String.init) ?? "—"
  }
  private var voteName: String { engine == "direction-mean.v1" ? "判向分数" : "上涨概率" }
  public var longSignal: String {
    "\(voteName) ≥ \(percent(longProbBps, longPercent))% 且收益 > \(floorBps) bp"
  }
  public var shortSignal: String {
    let negative = floorBps == 0 ? "0" : "−\(floorBps)"
    return "\(voteName) ≤ \(percent(shortProbBps, shortPercent))% 且收益 < \(negative) bp"
  }
  public var thresholds: String {
    var signal = "多头 \(longSignal)\n空头 \(shortSignal)"
    if intent {
      signal += "\n不利尾部上限 \(tailBps ?? 0) bp · 每 \(rebalanceEvery ?? 1) 格复核"
      signal += coverCosts == true ? " · 要求覆盖成本" : " · 成本对照"
      signal += "\n策略单币名义上限 " + percent(targetBps, nil) + "%"
      signal += allowExtrapolation == true ? " · 允许未验证外推" : " · 仅原生"
    }
    return exitSummary.map { signal + "\n" + $0 } ?? signal
  }
}

public struct StrategyEntry: Decodable, Sendable, Identifiable, Equatable {
  public let sourceDigest: String?
  var selectable: Bool {
    if rule.parameters || rule.intent {
      return compatible && sourceDigest == nil && validHex(commit ?? "", count: 40)
        && (1...4096).contains(bytes) && RunStrategy(self).valid
    }
    guard compatible, rule.edition != nil, RunStrategy(self).valid, let sourceDigest else { return false }
    return sourceDigest == (rule.exits ? RunStrategy.exitPreset(rule.id)?.digest : RunStrategy.fivePreset(rule.id)?.digest)
  }
  public let rule: StrategyRule
  public let digest: String
  public let installed, compatible, newerAvailable: Bool
  public let commit: String?
  public let bytes: Int
  public var id: String { digest }
  public var label: String { "\(rule.title) · \(rule.displayVersion)" }
  public var source: String {
    if let commit { return "GitHub · provestx/AutoSali · " + commit.prefix(10) }
    return "内置 · 原 3M 费用对照"
  }
}

public struct StrategyState: Decodable, Sendable {
  public let app, token: String
  public struct Unsupported: Decodable, Sendable, Identifiable {
    public let id, version, digest, reason: String
  }
  public let unsupported: [Unsupported]?
  public let revision, componentRevision: Int?
  public var versions: [String] {
    Set(rows.filter { $0.selectable }.map { $0.rule.version }).sorted {
      (componentVersion($1) ?? []).lexicographicallyPrecedes(componentVersion($0) ?? [])
    }
  }
  public func options(version: String) -> [StrategyEntry] {
    let choices = rows.filter { $0.rule.version == version && $0.selectable }
    return choices.filter { $0.rule.engine != "direction-mean.v1" }
      + choices.filter { $0.rule.engine == "direction-mean.v1" }
  }
  public let selected, previous: String?
  public let rows: [StrategyEntry]

  public func options(_ edition: StrategyEdition) -> [StrategyEntry] {
    rows.filter { $0.rule.edition == edition && $0.selectable }
  }
  public var choice: StrategyEntry? {
    rows.first { $0.digest == selected && $0.installed && $0.selectable }
  }
  public var available: Int { rows.filter { !$0.installed && $0.selectable }.count }

  public func confirmation(_ action: StrategyRequest.Action, row: StrategyEntry) throws
    -> StrategyRequest
  {
    guard let item = rows.first(where: { $0 == row }), item.selectable else {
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
        guard data.count <= 256 * 1024 else { throw ClientError.oversized }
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
