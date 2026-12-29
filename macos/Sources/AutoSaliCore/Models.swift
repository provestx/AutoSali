import Foundation

public struct Parameters: Codable, Equatable, Sendable {
  public var group = "B2"
  public var score = 75
  public var capBps = 20
  public var adds = 0
  public var refresh = 24
  public var confirmations = 1
  public var length = 72
  public var penalty = 10

  public init() {}
  public static let groups = ["A1", "A2", "A3", "B1", "B2", "B3", "C1", "C2", "C3"]
  public var valid: Bool {
    Self.groups.contains(group) && [70, 75, 80].contains(score)
      && [10, 20, 30, 50].contains(capBps) && [0, 1, 2, 4].contains(adds)
      && [6, 24, 168].contains(refresh) && [1, 2].contains(confirmations)
      && [72, 168].contains(length) && [10, 20].contains(penalty)
  }
}

public struct Version: Decodable, Identifiable, Sendable {
  public let id, at: Int
  public let parent: Int?
  public let kind: String
  public let params: Parameters
  public var title: String {
    switch kind {
    case "draft": return "研究草稿"
    case "rollback": return "离线回滚"
    case "publish": return "离线版本"
    default: return "待核实"
    }
  }
}

public struct Message: Decodable, Sendable {
  public let at: Int
  public let detail: String
  public var elapsed: String {
    guard at >= 0 else { return "—" }
    return String(
      format: "+%02ld:%02ld:%02ld.%03ld",
      at / 3_600_000, (at / 60_000) % 60, (at / 1_000) % 60, at % 1_000)
  }
}

public struct EquityPoint: Decodable, Identifiable, Sendable {
  public let at: Int
  public let value: Double
  public var id: Int { at }
  public var date: Date { Date(timeIntervalSince1970: Double(at) / 1000) }
}

public struct Record: Decodable, Identifiable, Sendable {
  public let at: Int
  public let symbol, side, reason, qty, price, remaining, fee, id: String
}

public struct Experiment: Decodable, Identifiable, Sendable {
  public let id: String
  public let net, drawdown, fees, turnover, normal, backup: Double
  public let trades, partial, over: Int
  public let locked: Bool
  public let curve: [EquityPoint]?
  public let orders: [Record]?
  public let events: [Message]?
}

public struct Ranking: Decodable, Identifiable, Sendable {
  public let symbol, close: String
  public let long, short: Double
  public let side: Int
  public var id: String { symbol }
}

public struct Study: Decodable, Identifiable, Sendable {
  public let period: String
  public let start, end: Int
  public let cases: [Experiment]
  public let ranks: [Ranking]
  public var id: String { period }
  public var identicalLimitResults: Bool {
    guard cases.count == Parameters.groups.count,
      Set(cases.map(\.id)) == Set(Parameters.groups), let first = cases.first
    else { return false }
    return cases.allSatisfy {
      $0.over == 0 && $0.net == first.net && $0.drawdown == first.drawdown
        && $0.trades == first.trades && $0.partial == first.partial && $0.locked == first.locked
    }
  }
}

public struct Holding: Decodable, Identifiable, Sendable {
  public let symbol, side, qty, price, stop, backup, added: String
  public let version: Int
  public let protected: Bool
  public var id: String { symbol }
}

public struct Pending: Decodable, Identifiable, Sendable {
  public let symbol, qty, id: String
  public let reduce: Bool
}

public struct AccountPosition: Decodable, Sendable {
  public let symbol, net, average: String
}
public struct AccountOrder: Decodable, Sendable {
  public let symbol, qty, side, kind: String
  public let reduce: Bool
}
public struct Account: Decodable, Sendable {
  public let mode, equity, available: String
  public let receivedAt, balanceAt, instruments: Int
  public let positions: [AccountPosition]
  public let orders: [AccountOrder]
  public let pendingReview: Bool
}

public struct Snapshot: Decodable, Sendable {
  public let schema, at, marketAt, cooldown: Int
  /// 旧后台和随包离线快照没有该字段。旧只读专户不能替代模拟会话。
  public let demo: DemoSessionStatus?
  public let board: Observation?
  public let checks: [CheckItem]?
  public let drill: Drill?
  public let researchAvailable: Bool?
  public let account: Account?
  public let accountRequested: Bool?
  public let mode: String
  public let orderAccess, accountVerified, marketOnline: Bool
  public let marks: [String: String]
  public let studies: [Study]
  public let positions: [Holding]
  public let pending: [Pending]
  public let versions: [Version]
  public let events, alerts, timeline: [Message]
  public let level, jobId: Int?
  public let jobState: String?
  public let comparisons: [Experiment]

  public func checked() throws -> Snapshot {
    guard schema == 1, mode == "offline", !orderAccess, accountVerified == (account != nil),
      account == nil || (accountRequested == true && account?.mode == "demo-readonly"),
      positions.count <= 5, Set(positions.map(\.symbol)).count == positions.count,
      (0...3).contains(level ?? 0), versions.allSatisfy({ $0.params.valid }),
      studies.allSatisfy({ study in
        study.ranks.count <= 30 && Set(study.ranks.map(\.symbol)).count == study.ranks.count
          && study.cases.allSatisfy { Parameters.groups.contains($0.id) }
      })
    else { throw ClientError.mismatch }
    try validateObservations()
    _ = try demo?.checked()
    return self
  }

  public static func archived() throws -> Snapshot {
    guard
      let path = Bundle.main.url(forResource: "review", withExtension: "json")
        ?? Bundle.module.url(forResource: "review", withExtension: "json")
    else {
      throw ClientError.unavailable
    }
    return try JSONDecoder().decode(Snapshot.self, from: Data(contentsOf: path)).checked()
  }
}

public enum Action: String, Encodable, Sendable {
  case publish, rollback, emergency, settle, exercise, recover, lock
}

public enum Request: Sendable {
  case snapshot, drill
  case save(Parameters)
  case run(Parameters, grid: Bool)
  case prepare(Action, version: Int?)
  case confirm(String)

  public func encode() throws -> Data {
    struct Body: Encodable {
      var op: String
      var params: Parameters?
      var action: Action?
      var ref: Int?
      var token: String?
      var confirmed: Bool?
      var grid: Bool?
    }
    let body: Body
    switch self {
    case .snapshot: body = Body(op: "snapshot")
    case .drill: body = Body(op: "drill")
    case .save(let p): body = Body(op: "save", params: p)
    case .run(let p, let grid): body = Body(op: "run", params: p, grid: grid)
    case .prepare(let action, let version): body = Body(op: "prepare", action: action, ref: version)
    case .confirm(let token): body = Body(op: "confirm", token: token, confirmed: true)
    }
    guard body.params?.valid != false else { throw ClientError.mismatch }
    var data = try JSONEncoder().encode(body)
    data.append(10)
    return data
  }
}

public struct Reply: Decodable, Sendable {
  public let ok: Bool
  public let data: Snapshot?
  public let message, token, detail: String?
}

/// 独立应用随包复制品牌资源，SwiftPM 调试构建使用模块资源。
public enum Brand {
  public static var logoURL: URL? {
    Bundle.main.url(forResource: "AutoSali", withExtension: "png")
      ?? Bundle.module.url(forResource: "AutoSali", withExtension: "png")
  }
}
