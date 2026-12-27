import Foundation

/// 本机后台的模拟盘专用状态。严禁从离线快照、行情连接或研究曲线推断账户状态。
public struct DemoSessionStatus: Decodable, Equatable, Sendable {
  public enum Phase: String, Decodable, Sendable {
    case idle, paused, running, blocked, ended, checking, starting, stopping, recovering
    case researchOnly = "research_only"

    public var title: String {
      switch self {
      case .idle: return "未启动"
      case .checking: return "验证中"
      case .starting: return "启动中"
      case .recovering: return "对账中"
      case .researchOnly: return "仅研究 · 未启用委托"
      case .stopping: return "结束中"
      case .paused: return "已暂停"
      case .running: return "运行中"
      case .blocked: return "待核实"
      case .ended: return "已结束"
      }
    }
  }

  public static let modelName = "ProvMO 0.1"

  /// 与观察页同用 UTC。保留原始毫秒，避免秒的小数部分经浮点转换偏差 1 毫秒。
  public static func eventTime(_ ms: Int) -> String {
    guard ms > 0, ms < 253_402_300_800_000 else { return "时间待核实" }
    return Date(timeIntervalSince1970: Double(ms / 1000)).ISO8601Format()
      .replacingOccurrences(of: "T", with: " ")
      .replacingOccurrences(of: "Z", with: String(format: ".%03d UTC", ms % 1000))
  }

  /// 与当前运行层独立核对同一份冻结包，不能仅凭显示名称选中其他副本。
  public static func accepts(_ card: ProvMO?) -> Bool {
    guard let card else { return false }
    return card.manifest.name == "ProvMO" && card.manifest.version == "0.1"
      && card.manifest.scope == "offline_history_only"
      && card.digest == "c0ea6557c02bf0d3df59c063fa5b51e6088e4b23ef7f6cd6923c452339fbd8c6"
  }
  public enum Source: String, Decodable, Sendable {
    case official = "okx_demo"
    case fixture, local

    public var title: String {
      switch self {
      case .official: return "欧易官方模拟盘"
      case .fixture: return "离线测试数据"
      case .local: return "本机状态"
      }
    }
  }

  public let source: Source
  public let state: Phase
  public let verified: Bool
  public let configured, canStart: Bool?
  public let verifiedAt, observedAt, lastAccountAt: Int?
  public let pending, hasPosition: Bool?
  public let sessionId, model: String?
  private let kind, code, environment, reason: String?
  private struct Decision: Decodable, Equatable, Sendable {
    let result, reason: String?
  }
  private let decisions: [Decision]?

  /// 运行层把未获执行许可的研究会话投影为 blocked。不能用已经过期的研究原因盖住新故障。
  public var researchOnly: Bool {
    if state == .researchOnly { return true }
    return state == .blocked && reason != nil && decisions?.first?.result == "research_only"
      && reason == decisions?.first?.reason && !unresolved
  }

  public var title: String { researchOnly ? Phase.researchOnly.title : state.title }

  public var problem: DemoSessionFault? {
    guard kind?.isEmpty == false || (code?.isEmpty == false && code != "0") else { return nil }
    return DemoSessionFault(kind: kind, code: code)
  }

  public var unresolved: Bool { pending == true || hasPosition == true }
  public var processing: Bool { [.checking, .starting, .stopping, .recovering].contains(state) }

  public var canEdit: Bool {
    guard source != .fixture, configured != nil, !unresolved else { return false }
    return (sessionId == nil && [.idle, .paused, .blocked].contains(state)) || state == .ended
  }

  public var canPause: Bool {
    source != .fixture && (researchOnly || [.running, .starting, .recovering].contains(state))
  }

  public var canEnd: Bool {
    source != .fixture && sessionId != nil && !processing && state != .ended && !unresolved
  }

  public var canVerify: Bool {
    source != .fixture && configured == true && !processing && !canPause
  }

  public func checked() throws -> Self {
    guard
      environment == nil || environment == "demo",
      !verified || (configured != false && (verifiedAt ?? 0) > 0),
      canStart != true || (verified && [.paused, .idle, .ended].contains(state)),
      ![.running, .researchOnly].contains(state) || (configured != false && sessionId != nil),
      sessionId.map({
        $0.range(of: #"\A[a-zA-Z0-9_-]{1,64}\z"#, options: .regularExpression) != nil
      }) ?? true,
      model == nil || model == Self.modelName || (source == .fixture && model == "测试夹具")
    else { throw ClientError.mismatch }
    return self
  }
}

/// 错误仅取已知类别或欧易代码，不回显后台正文、请求头、账户标识或系统路径。
public enum DemoSessionFault: Error, Sendable, Equatable {
  case environment, clock, passphrase, network, permissions, identity, auth, keychain, model
  case conflict, unknown, missing, limited, timeout

  public init(kind: String?, code: String?) {
    switch code {
    case "50101": self = .environment
    case "50102", "50112", "50036": self = .clock
    case "50105": self = .passphrase
    case "50110", "50121": self = .network
    case "50111", "50113", "50114", "50119": self = .auth
    case "50120", "50123", "50030": self = .permissions
    case "50011", "50061": self = .limited
    case "50004": self = .timeout
    default:
      switch kind {
      case "environment": self = .environment
      case "clock": self = .clock
      case "permission": self = .permissions
      case "account", "balance", "identity": self = .identity
      case "authentication", "auth": self = .auth
      case "ip", "network": self = .network
      case "keychain": self = .keychain
      case "missing": self = .missing
      case "rate_limit": self = .limited
      case "timeout": self = .timeout
      case "model": self = .model
      case "conflict": self = .conflict
      default: self = .unknown
      }
    }
  }

  public var guidance: String {
    switch self {
    case .missing: return "尚无可用凭据。请设置独立的欧易模拟交易 API。"
    case .limited: return "欧易暂时限频。请稍后刷新核对，不要重复提交操作。"
    case .timeout: return "欧易应答超时，结果待核实。请核对会话状态与模拟盘回执，勿重复提交。"
    case .environment: return "环境不匹配。请从欧易「模拟交易」重新创建专户 API，连接不会切换到实盘。"
    case .clock: return "签名时间不符。请在 Mac 的「系统设置 → 通用 → 日期与时间」开启自动校时，再验证连接。"
    case .passphrase: return "口令不符。请核对创建这组模拟 API 时设置的 Passphrase。"
    case .network: return "连接受限。请检查网络和模拟 API 的 IP 白名单，再验证连接。"
    case .permissions: return "权限不符。请只授予模拟 API 读取和交易权限，关闭提币。"
    case .identity: return "专户核验未通过。请核对标准模拟子账户 UID、USDT 余额及单向持仓设置。"
    case .auth: return "认证未通过。请将同一组模拟 API 的三项凭据重新填入，并核对有效期。"
    case .keychain: return "无法访问本机钥匙串。请解锁登录钥匙串，并核对 AutoSali 的访问权限。"
    case .model: return "模型尚未核实。请在 ProvMO 页面检查本机版本与完整性。"
    case .conflict: return "会话状态已变化。请刷新并核对现有会话、委托和持仓。"
    case .unknown: return "结果待核实。请刷新会话并在「模拟盘观察」核对委托和持仓，勿重复提交。"
    }
  }
}

public enum DemoSessionRequest: Sendable {
  case configure(DemoSessionInput)
  case verify, delete, start, pause, end

  func encode() throws -> Data {
    struct Body: Encodable {
      let op: String
      var uid, key, secret, passphrase, model: String?
      var confirmed: Bool?
    }
    let body: Body
    switch self {
    case .configure(let input):
      guard input.issue == nil else { throw ClientError.mismatch }
      body = Body(
        op: "demoConfigure", uid: input.uid, key: input.key, secret: input.secret,
        passphrase: input.passphrase, confirmed: true)
    case .verify: body = Body(op: "demoVerify")
    case .delete: body = Body(op: "demoDelete", confirmed: true)
    case .start: body = Body(op: "demoStart", model: DemoSessionStatus.modelName, confirmed: true)
    case .pause: body = Body(op: "demoPause")
    case .end: body = Body(op: "demoEnd", confirmed: true)
    }
    var data = try JSONEncoder().encode(body)
    guard data.count < 8192 else { throw ClientError.oversized }
    data.append(10)
    return data
  }

  func send(_ exchange: @escaping @Sendable (Data) throws -> Data) async throws {
    struct Envelope: Decodable {
      let ok: Bool
      let kind, code: String?
    }
    try await Task.detached(priority: .userInitiated) {
      var request = try self.encode()
      defer { request.resetBytes(in: 0..<request.count) }
      let result = try JSONDecoder().decode(Envelope.self, from: exchange(request))
      guard result.ok else { throw DemoSessionFault(kind: result.kind, code: result.code) }
    }.value
  }
}

/// 只在本轮本机快照有效且用户主动选择冻结模型时开放启动。后台仍须再次核验。
public struct DemoSessionControls: Sendable {
  public enum Action: String, Identifiable, Sendable {
    case start, end, delete
    public var id: Self { self }
  }

  public struct Confirmation: Identifiable, Sendable {
    public let id = UUID()
    public let action: Action
    fileprivate let at: Int
    fileprivate let status: DemoSessionStatus
  }

  public var selected = false
  public var confirming: Confirmation?
  private var approvalID: UUID?
  public var configuring = false
  public var fault: DemoSessionFault?
  public private(set) var status: DemoSessionStatus?
  public private(set) var snapshotAt = 0

  public init() {}

  public mutating func receive(_ value: DemoSessionStatus?, at ms: Int) {
    if value?.state != status?.state || value?.sessionId != status?.sessionId
      || value?.configured != status?.configured || value?.verifiedAt != status?.verifiedAt
      || value?.verified != status?.verified || value?.source != status?.source
    {
      cancel()
      configuring = false
    }
    if value == nil { selected = false }
    status = value
    snapshotAt = ms
  }

  public func current(at now: Int) -> DemoSessionStatus? {
    guard snapshotAt > 0, now >= snapshotAt, now - snapshotAt < 20_000 else { return nil }
    return status
  }

  public func allows(_ action: Action, at now: Int, modelReady: Bool) -> Bool {
    guard let status = current(at: now) else { return false }
    switch action {
    case .start:
      return status.source == .official && status.verified && status.configured == true
        && status.canStart == true && !status.unresolved && selected
        && modelReady && status.problem == nil && fault == nil
    case .end: return status.canEnd
    case .delete: return status.canEdit && status.configured == true
    }
  }

  public mutating func cancel() {
    confirming = nil
    approvalID = nil
  }

  public mutating func prepare(_ action: Action, at now: Int, modelReady: Bool) {
    guard let status, allows(action, at: now, modelReady: modelReady) else {
      cancel()
      return
    }
    confirming = Confirmation(action: action, at: now, status: status)
    approvalID = confirming?.id
  }

  /// 不能将旧账户、旧时点或上个会话的同意沿用到新会话。
  public mutating func confirm(_ proposal: Confirmation, at now: Int, modelReady: Bool)
    -> DemoSessionRequest?
  {
    guard approvalID == proposal.id else { return nil }
    defer { cancel() }
    guard let status, now >= proposal.at, now - proposal.at < 60_000,
      status.sessionId == proposal.status.sessionId, status.state == proposal.status.state,
      status.source == proposal.status.source, status.verifiedAt == proposal.status.verifiedAt,
      allows(proposal.action, at: now, modelReady: modelReady)
    else { return nil }
    switch proposal.action {
    case .start: return .start
    case .end: return .end
    case .delete: return .delete
    }
  }
}
