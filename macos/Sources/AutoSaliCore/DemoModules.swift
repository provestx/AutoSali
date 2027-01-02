import Foundation

public struct ExplorationOffer: Codable, Equatable, Sendable {
  public let pin: String
  public let grossBps, symbolBps, deficitBps, adds, maintainBps, stopBps, takeBps: Int
  var valid: Bool {
    validHex(pin, count: 64) && (1...10000).contains(grossBps)
      && [0, 1, 2, 4].contains(adds) && maintainBps > 0 && maintainBps <= grossBps
      && (1...60).contains(stopBps) && (1...120).contains(takeBps)
      && (1...2500).contains(symbolBps) && (0...10000).contains(deficitBps)
  }
  public var summary: String {
    let gross = String(format: "%.2f", Double(grossBps) / 100)
    let symbol = String(format: "%.2f", Double(symbolBps) / 100)
    let target = String(format: "%.2f", Double(maintainBps) / 100)
    let stop = String(format: "%.2f", Double(stopBps) / 100)
    let take = String(format: "%.2f", Double(takeBps) / 100)
    return "仅限官方模拟盘。优先保留原仓，同向最多加仓 \(adds) 次。每轮开始时保证金占用达到 \(target)% 就不再补仓。止损 \(stop)%，止盈 \(take)%。组合名义上限 \(gross)%，每币最高 \(symbol)%。扣除预计成本后最多允许负 \(deficitBps) 个基点，实际亏损可能更大。"
  }
}

public struct BoundedOffer: Codable, Sendable, Equatable {
  public let pin: String
  public let deficitBps, targetBps: Int
  public var existingIsolatedLeverage: [Int]? = nil
  public var maxSeats: Int? = nil
  public var grossBps: Int? = nil
  public var limit: Int { maxSeats ?? 1 }
  var valid: Bool {
    guard validHex(pin, count: 64), (0...10000).contains(deficitBps), (1...400).contains(targetBps)
    else { return false }
    if let levels = existingIsolatedLeverage {
      guard levels == [1] || (targetBps <= 80 && (grossBps ?? 400) <= 400 && deficitBps <= 60) else { return false }
      guard !levels.isEmpty, levels == Set(levels).sorted(), levels.allSatisfy({ (1...3).contains($0) }) else { return false }
    }
    if let maxSeats, let grossBps {
      return (2...5).contains(maxSeats) && (targetBps...10000).contains(grossBps)
    }
    return maxSeats == nil && grossBps == nil
  }
  public var summary: String { summary(seats: limit) }
  public func summary(seats: Int) -> String {
    let cap = String(format: "%.2f", Double(targetBps) / 100)
    let total = min(grossBps ?? targetBps, min(seats, limit) * targetBps)
    let gross = String(format: "%.2f", Double(total) / 100)
    let levels = (existingIsolatedLeverage ?? [1]).map { String($0) }.joined(separator: "、")
    return "仅限模拟盘，沿用已有的 \(levels) 倍逐仓，不调整杠杆。杠杆影响保证金，不放大名义金额。每币名义金额最多占权益的 \(cap)%，合计最多 \(gross)%。有合格信号即可逐币开仓，不必用满 \(seats) 席。扣费后预计收益最低可至负 \(deficitBps) 个基点，实际亏损可能更大。每 15 分钟复评，信号和保护仍符合条件就继续持有，不加仓。"
  }
}

public struct ModuleChoice: Codable, Sendable, Equatable {
  public let module, policy, engine, grant: String
  public let `protocol`: String
  public var budget: String
  public var explore: ExplorationOffer? = nil
  public var bounded: BoundedOffer? = nil
  public var directional: Bool { engine == "directional.v1" }
  public var cash: Bool { budget == DemoSessionStatus.cashContract }
  var valid: Bool {
    self.protocol == "1.0.0" && (directional || engine == "relative.v1")
      && (budget == "strategy.default" || (directional && cash))
      && (bounded == nil || (directional && !cash && bounded?.valid == true))
      && (explore == nil || (cash && explore?.valid == true))
      && [module, policy, grant].allSatisfy { validHex($0, count: 64) }
  }
}

public struct DemoModules: Decodable, Sendable {
  public struct Option: Decodable, Sendable, Equatable, Identifiable {
    public let label: String
    public let choice: ModuleChoice
    public let limit, bps: Int
    public let cash: Bool
    public var explore: ExplorationOffer? = nil
    public var id: String { choice.module }
    public var minimum: Int { choice.directional ? 1 : 2 }
  }
  public let selectionIssue: String?
  public let generation: Int
  public let active, prior: String
  public let canRollback: Bool
  public let options: [Option]
  struct Request: Encodable, Sendable {
    let op = "demoModules"
    let version, manifest, action: String
    let generation: Int?
    let key: String?
    let confirmed: Bool?
  }
  struct Reply: Decodable {
    let ok: Bool
    let modules: DemoModules?
    let message: String?
  }
  static func load(_ request: Request, exchange: @escaping @Sendable (Data) throws -> Data)
    async throws -> DemoModules
  {
    try await Task.detached(priority: .utility) {
      var bytes = try JSONEncoder().encode(request)
      bytes.append(10)
      let reply = try JSONDecoder().decode(Reply.self, from: exchange(bytes))
      let known = [
        "正在核验其他组件，请稍后重新检查",
        "后台正在处理请求或已关闭，请稍后再试",
        "场次正在收尾或等待复核，请先完成核对",
        "当前场次已启动或尚未结束，请结束后再切换策略",
        "专户状态未核实或已过期，请重新验证模拟账户",
        "尚未确认空仓，请核对专户持仓",
        "尚未确认无挂单和保护单，请核对专户委托",
        "有未决回执或未清记录，请先核对",
        "未确认仅在监测专户，请核对模拟会话状态",
        "来源、窗口或场次已变化，请刷新",
        "策略已撤销或不兼容",
        "选择已改变或无法回退",
        "本机策略原件不符",
        "目录倒退或撤销记录变化",
        "禁止同版本更换模块原件",
        "模拟授权不匹配或已撤销",
        "请先安装 ProvMO 和运行组件",
        "模型版本已变化",
        "请重新确认策略选择",
        "仅限本机官方模拟管理窗口",
        "窗口与当前后台不匹配，请从原入口重新打开",
        "策略检查超时，请检查网络后重试",
        "无法读写本机策略库，请检查磁盘和目录权限",
        "策略目录或模型原件核验失败，请重新检查",
        "正式策略目录尚未签发独立模块",
        "模型发行方尚未授权独立策略",
        "没有此模型的唯一模拟授权",
      ]
      guard reply.ok, let p = reply.modules else {
        throw ClientError.rejected(known.first(where: { $0 == reply.message }) ?? "策略请求失败，请重新检查。")
      }
      guard p.selectionIssue.map({ known.contains($0) }) ?? true,
        p.generation >= 0, p.options.count <= 128,
        [p.active,p.prior].allSatisfy({ $0.isEmpty || validHex($0, count: 64) }),
        Set(p.options.map(\.id)).count == p.options.count,
        p.options.allSatisfy({ $0.choice.valid && !$0.choice.cash && (!$0.cash || $0.choice.directional)
          && ($0.explore == nil || ($0.cash && $0.explore?.valid == true))
          && ($0.choice.bounded == nil || (!$0.cash && $0.limit == $0.choice.bounded?.limit && $0.choice.bounded?.targetBps == $0.bps))
          && ($0.minimum...5).contains($0.limit) && (1...400).contains($0.bps)
          && $0.label.range(of: #"\A[a-z][a-z0-9-]{0,39} [0-9]+\.[0-9]+\.[0-9]+\z"#, options: .regularExpression) != nil }),
        request.confirmed == nil || (p.active == request.key && p.generation == (request.generation ?? -1) + 1)
      else { throw ClientError.mismatch }
      return p
    }.value
  }
}


/// 仅在同一模型下展示上次结果。失败或场次变化后必须重新核验。
public struct ModuleCatalog: Sendable {
  public private(set) var library: DemoModules?
  public private(set) var requestID: UUID?
  public private(set) var changingSelection = false
  public private(set) var failure: String?
  private var revision: String?

  public init() {}
  public mutating func begin(revision: String?, changingSelection: Bool = false) -> UUID {
    self.changingSelection = changingSelection
    let id = UUID()
    requestID = id
    self.revision = revision
    return id
  }
  public mutating func finish(_ id: UUID, result: Result<DemoModules, Error>) {
    guard id == requestID else { return }
    requestID = nil
    changingSelection = false
    switch result {
    case .success(let value):
      library = value
      failure = nil
    case .failure(let error):
      failure = error.localizedDescription
    }
  }
  public func issue(at current: String?) -> String? {
    if requestID != nil { return changingSelection ? "正在切换策略…" : "正在检查策略目录…" }
    if let failure {
      return library == nil ? failure : failure + " 当前显示上次结果，仅供查看，请重新检查。"
    }
    guard let library else { return nil }
    if current == nil || revision != current {
      return "场次状态已变化，当前显示上次结果，请重新检查策略目录。"
    }
    return library.selectionIssue
  }
}
