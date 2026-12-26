import AutoSaliCore
import Foundation

/// XCTest 和独立验收程序共用这些检查，常规应用不依赖此模块。
package enum ContractCheck: String, CaseIterable, Sendable {
  case archivedReview = "冻结快照"
  case invalidRiskParameters = "风险参数拒绝"
  case confirmation = "二次确认协议"
  case dangerousSnapshot = "危险快照拒绝"
  case socket = "本机只读通信"

  package static var socketConfigured: Bool {
    let environment = ProcessInfo.processInfo.environment
    guard let directory = environment["AUTOSALI_HOME"] ?? environment["AUTOOKX_HOME"] else {
      return false
    }
    return !directory.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
  }

  package func run() async throws {
    switch self {
    case .archivedReview:
      let snapshot = try Snapshot.archived()
      try expect(!snapshot.orderAccess && !snapshot.accountVerified, "快照权限异常")
      try expect(snapshot.studies.map(\.cases.count) == [9, 9], "研究区间或组合数不符")
      for study in snapshot.studies {
        try expect(study.ranks.count == 30, "评分数量不符")
        for experiment in study.cases {
          guard let curve = experiment.curve, let initial = curve.first, let final = curve.last
          else { throw CheckFailure("权益曲线为空") }
          try expect(initial.value == 10000, "初始权益不符")
          try expect(abs(final.value - 10000 * (1 + experiment.net)) <= 0.00001, "期末权益不符")
        }
      }
    case .invalidRiskParameters:
      var parameters = Parameters()
      parameters.capBps = 90
      try expectRejection { try Request.run(parameters, grid: false).encode() }
    case .confirmation:
      let body =
        try JSONSerialization.jsonObject(with: Request.confirm("test").encode()) as? [String: Any]
      try expect(body?["confirmed"] as? Bool == true, "缺少确认标记")
      try expect(body?["action"] == nil, "确认请求不应重复指定操作")
      try expect(body?["op"] as? String == "confirm", "确认请求类型不符")
    case .dangerousSnapshot:
      try checkSnapshotValidation()
    case .socket:
      try expect(Self.socketConfigured, "未设置 AUTOSALI_HOME")
      let reply = try await Client().request(.snapshot)
      try expect(
        reply.ok && reply.data?.mode == "offline" && reply.data?.orderAccess == false,
        "未收到禁用下单的离线快照")
    }
  }

  private func checkSnapshotValidation() throws {
    let base: [String: Any] = [
      "schema": 1, "mode": "offline", "orderAccess": false, "accountVerified": false,
      "at": 123, "marketAt": 0, "marketOnline": false, "marks": [String: String](), "studies": [],
      "positions": [], "pending": [],
      "versions": [], "events": [], "alerts": [], "level": 0, "cooldown": 0, "timeline": [],
      "comparisons": [],
    ]
    let account: [String: Any] = [
      "mode": "demo-readonly", "receivedAt": 123, "balanceAt": 120,
      "equity": "120.07", "available": "100", "positions": [], "orders": [], "instruments": 30,
      "pendingReview": false,
    ]
    func decode(_ update: [String: Any]) throws -> Snapshot {
      let data = try JSONSerialization.data(
        withJSONObject: base.merging(update, uniquingKeysWith: { _, new in new }))
      return try JSONDecoder().decode(Snapshot.self, from: data).checked()
    }
    try expectRejection { try decode(["orderAccess": true]) }
    try expectRejection { try decode(["mode": "live"]) }
    try expectRejection { try decode(["accountVerified": true]) }
    try expectRejection { try decode(["account": account, "accountVerified": true]) }
    let verified = try decode([
      "account": account, "accountVerified": true, "accountRequested": true,
    ])
    try expect(verified.account?.equity == "120.07", "只读权益不符")
  }

  private func expect(_ condition: Bool, _ reason: String) throws {
    guard condition else { throw CheckFailure(reason) }
  }

  private func expectRejection<T>(_ operation: () throws -> T) throws {
    do {
      _ = try operation()
    } catch ClientError.mismatch {
      return
    }
    throw CheckFailure("未拒绝无效输入")
  }
}

package struct CheckFailure: LocalizedError {
  package let reason: String
  init(_ reason: String) { self.reason = reason }
  package var errorDescription: String? { reason }
}
