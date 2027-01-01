import Foundation

/// 独立于离线 Snapshot。只能查询本机已落账的事件，不能通过查询传入交易参数。
public struct DemoObserveQuery: Encodable, Hashable, Sendable {
  private let op = "demoObserve"
  public let sessionId: String?
  public let kind: DemoObservation.Kind?
  public let before: Int?
  public let decisionId: String?
  public let timeline: Bool?
  public let export: DemoResearch.Cursor?
  public let dayStart: Int?
  public private(set) var modelScope: String?

  public func forModel(_ version: String?) -> Self {
    var query = self
    query.modelScope = version.map { "ProvMO " + $0 }
    return query
  }

  public init(
    sessionId: String? = nil, kind: DemoObservation.Kind? = nil, before: Int? = nil,
    decisionId: String? = nil, export: DemoResearch.Cursor? = nil, timeline: Bool = false,
    dayStart: Int? = nil
  ) {
    self.sessionId = sessionId
    self.kind = kind
    self.before = before
    self.decisionId = decisionId
    self.timeline = timeline ? true : nil
    self.export = export
    self.dayStart = dayStart
  }

  public func load(_ exchange: @escaping @Sendable (Data) throws -> Data) async throws
    -> DemoObservation
  {
    struct Envelope: Decodable {
      let ok: Bool
      let message: String?
      let observation: DemoObservation?
    }
    guard sessionId.map(DemoObservation.validID) ?? true,
      before.map({ $0 > 0 && sessionId != nil }) ?? true,
      decisionId.map({ DemoObservation.validID($0) && sessionId != nil }) ?? true,
      timeline == nil || (kind == nil && export == nil),
      dayStart == nil || (export != nil && sessionId == nil && (dayStart ?? 0) > 0),
      export == nil || ((sessionId != nil || dayStart != nil) && kind == nil && before == nil && decisionId == nil)
    else { throw ClientError.mismatch }
    return try await Task.detached(priority: .utility) {
      var body = try JSONEncoder().encode(self)
      body.append(10)
      let reply = try JSONDecoder().decode(Envelope.self, from: exchange(body))
      if !reply.ok, export != nil { throw DemoResearch.Failure(reply: reply.message) }
      guard reply.ok, let result = reply.observation else { throw ClientError.unavailable }
      return try result.checked(for: self)
    }.value
  }
}

public struct DemoObservation: Decodable, Sendable {
  public enum Source: String, Decodable, Sendable {
    case official = "okx_demo"
    case fixture, local

    public var title: String {
      switch self {
      case .official: return "欧易模拟盘回执"
      case .fixture: return "离线测试数据"
      case .local: return "本机记录"
      }
    }
  }

  public enum Kind: String, Codable, CaseIterable, Sendable {
    case decision, order, fill, account, risk, session

    public var title: String {
      switch self {
      case .decision: return "信号与决策"
      case .order: return "委托"
      case .fill: return "成交"
      case .account: return "资金与持仓"
      case .risk: return "风险与异常"
      case .session: return "会话"
      }
    }
  }

  public struct Session: Decodable, Identifiable, Sendable {
    public let id, status: String
    public let source: Source
    public let startedAt, lastAt: Int
    public let model: String?
  }

  public struct Event: Decodable, Identifiable, Sendable {
    public struct Fact: Decodable, Sendable {
      public let label, value: String
      public var isHeadline: Bool {
        ["模型上涨概率", "预测性质", "规则结果", "市场标签"].contains(label)
      }
    }
    public let id, at: Int
    public let originAt: Int?
    public let source: Source
    public let kind: Kind
    public let symbol, decisionId, clientId, orderId, tradeId, quantity, price: String?
    public let title, detail: String
    public let facts: [Fact]

    public var tradeSummary: String {
      let labels: Set<String> = ["生成时间","模型上涨概率","预计收益（基点）","冻结策略","本场币种上限",
        "入场阈值","持仓决策","开仓决策","本机提交","回执时间","成交时间","reduceOnly","完成时间","原因","本轮新开"]
      return facts.filter { labels.contains($0.label) }.map { $0.label + " " + $0.value }
        .joined(separator: "   ·   ")
    }

    public func matches(_ text: String) -> Bool {
      let term = text.trimmingCharacters(in: .whitespacesAndNewlines)
      let values = [title, detail, symbol, decisionId, clientId, orderId, tradeId].compactMap { $0 }
      return term.isEmpty || values.contains { $0.localizedCaseInsensitiveContains(term) }
        || facts.contains { $0.value.localizedCaseInsensitiveContains(term) }
    }
  }

  public struct Position: Decodable, Identifiable, Sendable {
    public let symbol, net: String
    public let average, mark, upl: String?
    public let currentNet, sessionNet, currentGross, exitEstimate, exitImpactEstimate, stressExitNet, unrealized: String?
    public let realizedPnl, fee, fundingFee: String?
    public let updatedAt: Int?
    public var id: String { symbol }
  }

  public struct Balance: Decodable, Identifiable, Sendable {
    public let at: Int
    public let equity, available, upl: String?
    public let balanceAt, openOrders, stops: Int?
    public let realizedPnl, fees, fundingFee: String?
    public let holdings: [String: String]?
    public var id: Int { at }
    public var date: Date { Date(timeIntervalSince1970: Double(at) / 1000) }
  }

  public let quarantinedSessions: Int?
  public let schema, at: Int
  public let mode: String
  public let sessions: [Session]
  public let sessionId: String?
  public let curve: [Balance]
  public let positions: [Position]?
  public struct CoinResult: Decodable, Sendable, Equatable, Identifiable {
    public let symbol: String
    public let sessionNet, grossRealized, actualFees, actualFunding, netRealized: String?
    public let exitEstimate, exitImpactEstimate, stressExitNet, unrealized: String?
    public var id: String { symbol }
  }
  public let symbolTotals: [CoinResult]?
  public let positionsAt: Int?
  public let positionLimit, occupiedSlots: Int?
  public var capacityText: String {
    guard let positions, let limit = positionLimit, let occupied = occupiedSlots,
      (1...5).contains(limit), occupied >= positions.count, occupied <= limit else {
      return "组合余量未知 · 以已核实的账户快照为准"
    }
    let reserved = occupied - positions.count
    return "上限 \(limit) 币   ·   已持 \(positions.count)   ·   在途占位 \(reserved)   ·   空槽 \(limit - occupied)"
  }
  public let decision: Event?
  public let events: [Event]
  public let more: Bool
  public let export: DemoResearch.Page?
  public var session: Session? { sessions.first { $0.id == sessionId } }

  fileprivate static func validID(_ id: String) -> Bool {
    id.range(of: #"\A[a-zA-Z0-9_-]{1,64}\z"#, options: .regularExpression) != nil
  }

  public func checked(for query: DemoObserveQuery) throws -> Self {
    func amount(_ value: String?) -> Bool {
      guard let value else { return true }
      return value.range(of: #"\A-?[0-9]{1,32}(?:\.[0-9]{1,32})?\z"#, options: .regularExpression)
        != nil
    }
    if let start = query.dayStart {
      guard schema == 1, mode == "demo", start > 0, start <= at, sessions.isEmpty,
        sessionId == nil, events.isEmpty, decision == nil, curve.isEmpty, positions == nil,
        positionsAt == nil, !more, export?.dayStart == start || export == nil
      else { throw ClientError.mismatch }
      return self
    }
    guard schema == 1, mode == "demo", at > 0, (query.export == nil) == (export == nil),
      export?.dayStart == nil,
      sessions.count <= 100, events.count <= 40, curve.count <= 240,
      Set(sessions.map(\.id)).count == sessions.count,
      sessions.allSatisfy({
        (query.modelScope == nil || $0.model == query.modelScope) && Self.validID($0.id) && $0.startedAt > 0 && $0.lastAt >= $0.startedAt && $0.lastAt <= at
      }), sessionId == (query.sessionId ?? sessions.first?.id)
    else { throw ClientError.mismatch }
    guard let session else {
      guard sessionId == nil, sessions.isEmpty, events.isEmpty, decision == nil, curve.isEmpty,
        positions == nil, positionsAt == nil, !more
      else { throw ClientError.mismatch }
      return self
    }
    func valid(_ event: Event) -> Bool {
      guard event.id > 0, (session.startedAt...session.lastAt).contains(event.at),
        event.source == session.source || (event.source == .local && session.source == .official),
        event.source != .local || event.kind != .account,
        event.originAt.map({ $0 > 0 && $0 - (event.kind == .decision ? 3_600_000 : 0) <= at })
          ?? true
      else { return false }
      if event.source == .official && ![Kind.account, .order, .fill, .risk].contains(event.kind) {
        return false
      }
      if event.kind == .fill {
        guard event.source != .local, event.symbol != nil, event.orderId != nil,
          event.tradeId != nil, event.tradeId != "0", event.originAt != nil,
          let size = event.quantity, let price = event.price
        else { return false }
        return amount(size) && amount(price) && (Double(size) ?? 0) > 0 && (Double(price) ?? 0) > 0
      }
      return true
    }
    if let totals = symbolTotals {
      guard Set(totals.map(\.symbol)).count == totals.count else { throw ClientError.mismatch }
      for coin in totals {
        guard coin.symbol.range(of: #"\A[A-Z0-9]{1,40}-USDT-SWAP\z"#, options:.regularExpression) != nil,
          [coin.sessionNet,coin.grossRealized,coin.actualFees,coin.actualFunding,coin.netRealized,coin.exitEstimate,coin.exitImpactEstimate,coin.stressExitNet,coin.unrealized].allSatisfy(amount)
        else { throw ClientError.mismatch }
      }
    }
    let trading = query.timeline == true
    let ordered = zip(events, events.dropFirst()).allSatisfy { left, right in
      if trading && left.at != right.at { return left.at > right.at }
      return left.id > right.id
    }
    guard session.source != .local || (positions == nil && curve.isEmpty),
      (positions == nil) == (positionsAt == nil),
      positionsAt.map({ $0 == curve.last?.at }) ?? true,
      Set((positions ?? []).map(\.symbol)).count == (positions ?? []).count,
      (positions ?? []).allSatisfy({
        [$0.net, $0.average, $0.mark, $0.upl, $0.currentNet, $0.sessionNet, $0.currentGross, $0.exitEstimate, $0.exitImpactEstimate, $0.stressExitNet, $0.unrealized, $0.realizedPnl, $0.fee, $0.fundingFee].allSatisfy(
          amount)
      }),
      zip(curve, curve.dropFirst()).allSatisfy({ $0.at < $1.at }),
      curve.allSatisfy({ sample in
        (session.startedAt...session.lastAt).contains(sample.at)
          && [
            sample.equity, sample.available, sample.upl, sample.realizedPnl, sample.fees,
            sample.fundingFee,
          ].allSatisfy(amount)
          && (sample.holdings?.values.allSatisfy { amount($0) } ?? true)
      }),
      decision.map({ $0.kind == .decision && valid($0) }) ?? true,
      ordered, Set(events.map(\.id)).count == events.count,
      events.allSatisfy({ event in
        valid(event) && (query.kind == nil || query.kind == event.kind)
          && (query.decisionId == nil || query.decisionId == event.decisionId)
          && (trading ? (event.kind != .account && event.kind != .session) : (query.before.map { event.id < $0 } ?? true))
      }), !more || !events.isEmpty
    else { throw ClientError.mismatch }
    return self
  }
}

extension DemoObservation {
  public enum Measure: String, CaseIterable, Sendable {
    case equity = "权益"
    case unrealized = "浮动盈亏"
    case position = "净持仓"
    public var unit: String { self == .position ? "张" : "USDT" }
  }

  public struct Point: Identifiable, Sendable {
    public let id, segment: Int
    public let date: Date
    public let exact: String
    public let y: Double
  }

  public var symbols: [String] {
    Set(curve.flatMap { $0.holdings.map { Array($0.keys) } ?? [] }).sorted()
  }

  /// 只给图表坐标使用浮点数，读数保留账本十进制原文。缺测断线，有明确空仓快照才归零。
  public func series(_ measure: Measure, symbol: String? = nil) -> [Point] {
    var segment = 0
    var last: Int?
    return curve.compactMap { sample in
      if let last, sample.at - last >= 20_000 { segment += 1 }
      last = sample.at
      let raw: String?
      switch measure {
      case .equity: raw = sample.equity
      case .unrealized: raw = sample.upl
      case .position:
        guard let symbol else { return nil }
        raw = sample.holdings.map { $0[symbol] ?? "0" }
      }
      guard let raw, let y = Double(raw), y.isFinite else {
        segment += 1
        return nil
      }
      return Point(id: sample.at, segment: segment, date: sample.date, exact: raw, y: y)
    }
  }
}
