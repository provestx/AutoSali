import Foundation

public enum Channel: String, Codable, Sendable { case software, model }
public struct Offer: Codable, Sendable {
  public let version, commit: String
  public let digest, manifestSha256, modelSha256: String?
  public let bytes: Int?
  fileprivate static func numbers(_ v: String) -> [Int] {
    let parts = v.split(separator: ".").compactMap { Int($0) }
    return Array((parts + [0, 0, 0]).prefix(3))
  }
  public func newer(than current: String) -> Bool {
    Self.numbers(current).lexicographicallyPrecedes(Self.numbers(version))
  }

  public func canInstallSimulation(on state: UpdateStatus) -> Bool {
    guard !state.simulationReady, version == "0.2", commit.count == 40,
      let digest, digest.count == 64, (bytes ?? 0) > 0,
      manifestSha256?.count == 64, modelSha256?.count == 64
    else { return false }
    return [commit, digest, manifestSha256 ?? "", modelSha256 ?? ""].allSatisfy { value in
      value.allSatisfy { "0123456789abcdef".contains($0) }
    }
  }

  /// 仅在后台已核实发布信息且确有可安装版本时弹出一次确认。
  public func canInstall(_ channel: Channel, on state: UpdateStatus) -> Bool {
    guard let digest, digest.count == 64,
      digest.allSatisfy({ "0123456789abcdef".contains($0) }), (bytes ?? 0) > 0
    else { return false }
    switch channel {
    case .software:
      guard !state.pendingSoftware else { return false }
      return newer(than: state.software)
    case .model:
      guard let current = state.model else { return true }
      return newer(than: current.manifest.version)
    }
  }
}
public struct UpdateRequest: Encodable, Sendable {
  public let op: String
  public let channel: Channel
  public var file, digest, sample, target, token: String?
  public var horizonSeconds: Int?
  public var restart: Bool?
  public var offer: Offer?
  public var confirmed = false
  public init(op: String, channel: Channel) {
    self.op = op
    self.channel = channel
  }
}

public struct UpdateStatus: Decodable, Sendable {
  public struct Entry: Decodable, Sendable {
    public let at: Int
    public let channel: Channel
    public let text: String
  }
  public let software: String
  public let installed, installedPath, previousSoftware, modelPath: String?
  public let softwareSummary: String?
  public let components: ModelCatalog?
  public let historical: HistoricalPackage?
  public let deployment: DemoDeployment?
  public let simulationBuild: String?
  public let simulationDamaged: Bool?
  public var simulationReady: Bool {
    unifiedReady && simulationBuild == "0.2-simulation-r1" && simulationDamaged != true
  }
  public var installedModel: String {
    if let components, components.selected != nil { return components.current?.version ?? "需修复" }
    if simulationReady { return "0.2" }
    if unifiedReady { return "0.1" }
    return "未安装"
  }
  public let unifiedBuild: String?
  public let unifiedDamaged: Bool?
  public var unifiedReady: Bool { unifiedBuild == "0.1-unified-r1" && unifiedDamaged != true }
  public let model, previousModel: ProvMO?
  public let events: [Entry]
  public let running, canRevertModel: Bool
  public let damaged, legacy, desktop, canActivate: Bool?
  public var pendingSoftware: Bool {
    guard let installed else { return false }
    return Offer.numbers(software).lexicographicallyPrecedes(Offer.numbers(installed))
  }
}

public struct UpdateReply: Decodable, Sendable {
  public let ok: Bool?
  public let retryable: Bool?
  public let step, message: String?
  public let state: UpdateStatus?
  public let offer: Offer?

  public func nextStep(after request: UpdateRequest) -> UpdateRequest? {
    guard ok == true, request.op == "install", request.channel == .software,
      request.confirmed, request.restart == true,
      let state, state.pendingSoftware, state.canActivate == true, let version = state.installed,
      request.offer == nil || request.offer?.version == version
    else { return nil }
    var next = UpdateRequest(op: "activate", channel: .software)
    next.target = version
    next.confirmed = true
    return next
  }

  public func canRetryDownload(_ request: UpdateRequest) -> Bool {
    guard ok == false, retryable == true, request.channel == .software,
      request.op == "install", request.file == nil, request.confirmed,
      let state, let offer = request.offer else { return false }
    return offer.canInstall(.software, on: state)
  }
}

/// 只调用已安装的本地 Python。命令固定，系统路径和用户数据以结构化输入传入。
public struct UpdateClient: Sendable {
  public let root: URL
  public init(root: URL? = nil) {
    var folder = Bundle.main.bundleURL
    for _ in 0..<4 { folder.deleteLastPathComponent() }
    self.root = root ?? folder
  }
  public func run(_ request: UpdateRequest, progress: @escaping @Sendable (String) async -> Void)
    async throws -> UpdateReply
  {
    try await Task.detached(priority: .userInitiated) {
      let python = root.appendingPathComponent(".venv/bin/python")
      let fm = FileManager.default
      guard fm.isExecutableFile(atPath: python.path),
        fm.fileExists(atPath: root.appendingPathComponent("src/autosali/updates/__main__.py").path),
        let home = Client.location()
      else { throw ClientError.unavailable }
      let process = Process()
      let input = Pipe()
      let output = Pipe()
      process.currentDirectoryURL = root
      process.executableURL = python
      process.arguments = ["-I", "-m", "autosali.updates"]
      var environment = ProcessInfo.processInfo.environment.filter {
        ["USER", "LOGNAME", "HOME", "TMPDIR", "LANG", "XDG_RUNTIME_DIR"].contains($0.key)
      }
      if ["check", "checkSimulation", "installSimulation"].contains(request.op)
        || (request.op == "install" && request.file == nil)
      {
        let network = ["HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR"]
        for (key, value) in ProcessInfo.processInfo.environment
        where network.contains(key.uppercased()) {
          environment[key] = value
        }
      }
      environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
      environment["AUTOSALI_ENV"] = "demo"
      environment["AUTOSALI_HOME"] = home.path
      process.environment = environment
      process.standardInput = input
      process.standardOutput = output
      process.standardError = FileHandle.nullDevice
      let data = try JSONEncoder().encode(request)
      guard data.count < 16384 else { throw ClientError.oversized }
      try process.run()
      defer { if process.isRunning { process.terminate() } }
      try input.fileHandleForWriting.write(contentsOf: data)
      try input.fileHandleForWriting.close()
      var buffer = Data()
      var result: UpdateReply?
      while true {
        let chunk = output.fileHandleForReading.availableData
        if chunk.isEmpty { break }
        buffer.append(chunk)
        guard buffer.count <= 8 * 1024 * 1024 else { throw ClientError.oversized }
        while let index = buffer.firstIndex(of: 10) {
          let line = buffer.prefix(upTo: index)
          let decoder = JSONDecoder()
          decoder.keyDecodingStrategy = .convertFromSnakeCase
          let message = try decoder.decode(UpdateReply.self, from: line)
          if let label = message.step { await progress(label) } else { result = message }
          buffer.removeSubrange(...index)
        }
      }
      process.waitUntilExit()
      guard let reply = result, reply.ok != nil, buffer.isEmpty,
        (process.terminationStatus == 0) == (reply.ok == true)
      else { throw ClientError.mismatch }
      _ = try reply.state?.model?.checked()
      _ = try reply.state?.previousModel?.checked()
      return reply
    }.value
  }
}

/// 独立历史资料，无活动模型选择权或会话权限。
public struct HistoricalPackage: Decodable, Sendable {
  public struct Prediction: Decodable, Sendable {
    public let probabilityUp, returnBps, q05Bps, q50Bps, q95Bps: Double
    public let decisionUp: Bool
    public let targetStartMs: Int64
    public let decisionSource, meanSource: String
  }
  public let available, offer: Offer?
  public let first, last: String?
  public let verified: Int?
  public let damaged: Bool?
  public let example: Prediction?

  public var download: UpdateRequest? {
    guard let available, let digest = available.digest, digest.count == 64,
      available.commit.count == 40, offer?.digest != digest || damaged == true
    else { return nil }
    var action = UpdateRequest(op: "importReplay", channel: .model)
    action.digest = digest
    action.target = available.commit
    return action
  }

  public func replay(file: String? = nil) -> UpdateRequest? {
    guard let digest = offer?.digest, damaged != true else { return nil }
    var action = UpdateRequest(op: "runReplay", channel: .model)
    action.digest = digest
    action.file = file
    return action
  }

  public var revert: UpdateRequest? {
    guard let digest = offer?.digest else { return nil }
    var action = UpdateRequest(op: "revertReplay", channel: .model)
    action.digest = digest
    return action
  }
}

public struct DemoDeployment: Decodable, Sendable {
  public struct Package: Decodable, Sendable {
    public let version, commit, digest, build: String
    public let schema: String?
    public var coverage: String {
      switch schema {
      case "provmo.simulation.bcd.index.v4", "provmo.simulation.bcd.index.v5": return "开放候选 · BTC 原生，其他合约仅限实验外推"
      case "provmo.simulation.bcd.index.v3": return "仅限签名名单，非 BTC 为实验外推"
      default: return "仅 BTC 原生"
      }
    }
    public let first, until, revision: Int
    public let prerelease: Bool
    public var valid: Bool {
      revision >= 2 && first < until && first % 900000 == 0 && until % 900000 == 0
        && digest.range(of: #"\A[a-f0-9]{64}\z"#, options: .regularExpression) != nil
        && commit.range(of: #"\A[a-f0-9]{40}\z"#, options: .regularExpression) != nil
    }
  }
  public let available, installed, previous, staged, saved: Package?
  public let expired, damaged, following: Bool?
  public let renewalStatus: String?
  public var storage: UpdateRequest? {
    guard let available, available.valid, available.digest != saved?.digest,
      available.digest != staged?.digest, available.digest != installed?.digest || damaged == true else { return nil }
    var request = UpdateRequest(op: "storeDeployment", channel: .model)
    request.digest = available.digest
    request.target = available.commit
    return request
  }
  public var selection: UpdateRequest? {
    guard let saved, saved.valid, saved.digest != installed?.digest else { return nil }
    var request = UpdateRequest(op: "selectDeployment", channel: .model)
    request.digest = saved.digest
    request.target = saved.commit
    return request
  }
  public var subscription: UpdateRequest? {
    guard let installed, installed.valid, damaged != true,
      ["provmo.simulation.bcd.index.v4","provmo.simulation.bcd.index.v5"].contains(installed.schema ?? "") else { return nil }
    var request = UpdateRequest(op: following == true ? "pinDeployment" : "followDeployment", channel: .model)
    request.digest = installed.digest
    return request
  }
  public func usable(at now: Int) -> Package? {
    guard let installed, installed.valid, expired != true, damaged != true,
      now > 0, now < installed.until - 900_000 else { return nil }
    var next = now - now % 900000 + 900000
    if next % 86400000 > 84600000 { next += 900000 }
    guard next >= installed.first && next < installed.until else { return nil }
    return installed
  }
  public var installation: UpdateRequest? {
    guard let available, available.valid, available.digest != installed?.digest || damaged == true
    else { return nil }
    var request = UpdateRequest(op: "installDeployment", channel: .model)
    request.digest = available.digest
    request.target = available.commit
    return request
  }
  public var rollback: UpdateRequest? {
    guard let previous, previous.valid, previous.digest != installed?.digest else { return nil }
    var request = UpdateRequest(op: "rollbackDeployment", channel: .model)
    request.digest = previous.digest
    request.target = previous.commit
    return request
  }
  public var removal: UpdateRequest? {
    guard let installed else { return nil }
    var request = UpdateRequest(op: "revertDeployment", channel: .model)
    request.digest = installed.digest
    return request
  }
}
