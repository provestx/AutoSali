import Foundation
import XCTest

@testable import AutoSaliCore

final class ModelDisplayTests: XCTestCase {
  func testModelScopePreservesQueryAndIsExplicit() throws {
    let query = DemoObserveQuery(sessionId: "run", kind: .order, before: 31)
    let scoped = query.forModel("0.2.2")
    XCTAssertNil(query.modelScope)
    XCTAssertEqual(scoped.modelScope, "ProvMO 0.2.2")
    XCTAssertEqual(scoped.sessionId, query.sessionId)
    XCTAssertEqual(scoped.kind, query.kind)
    XCTAssertEqual(scoped.before, query.before)
    let raw = try JSONSerialization.jsonObject(with: JSONEncoder().encode(scoped)) as? [String: Any]
    XCTAssertEqual(raw?["modelScope"] as? String, "ProvMO 0.2.2")
  }

  func testSignalsRequireMatchingVersionTimeAndOppositeSides() throws {
    let target = 1_800_000_000_000
    func signals(_ version: String, _ second: String, _ time: Int) throws -> [String] {
      let rows: [[String: Any]] = [
        ["instId": "BTC-USDT-SWAP", "side": "long", "targetStart": target,
          "decisionId": String(repeating: "a", count: 32)],
        ["instId": "ETH-USDT-SWAP", "side": second, "targetStart": time,
          "decisionId": String(repeating: "b", count: 32)],
      ]
      let snapshot: [String: Any] = [
        "source": "okx_demo", "state": "running", "verified": true,
        "pairVersion": version, "pairSignals": rows,
      ]
      let data = try JSONSerialization.data(withJSONObject: snapshot)
      let status = try JSONDecoder().decode(DemoSessionStatus.self, from: data)
      return status.registeredSignals.map(\.side)
    }
    XCTAssertEqual(try signals("0.2.2", "short", target), ["long", "short"])
    XCTAssertEqual(try signals("0.2.3", "short", target), ["long", "short"])
    XCTAssertTrue(try signals("invalid", "short", target).isEmpty)
    XCTAssertTrue(try signals("0.2.2", "long", target).isEmpty)
    XCTAssertTrue(try signals("0.2.2", "short", target + 900_000).isEmpty)
  }

  func testRoundHistoryIsNotNewReadiness() throws {
    let snapshot: [String: Any] = [
      "source": "okx_demo", "state": "running", "verified": true,
      "pairVersion": "0.2.2", "pairHistorical": true, "pairMature": 0,
      "pairHistory": 0, "pairWarmKnown": false, "pairValuation": false,
      "pairLastRound": ["targetMs": 1800000000000, "mature": 0, "history": 96,
                        "historyUsed": 96, "valuation": true, "issued": true] as [String: Any],
      "pairScreenTarget": 1800000000000, "pairScreenCounts": ["合约总数": 44],
    ]
    let data = try JSONSerialization.data(withJSONObject: snapshot)
    let status = try JSONDecoder().decode(DemoSessionStatus.self, from: data)
    XCTAssertNil(status.pairWarmCount)
    XCTAssertEqual(status.pairLastRound?.historyUsed, 96)
    XCTAssertEqual(status.pairLastRound?.valuation, true)
    XCTAssertEqual(status.pairValuation, false)
    XCTAssertEqual(status.pairScreenCounts?["合约总数"], 44)
  }

  func testIndependentFlowVersionsAndRollback() async throws {
    let raw = try JSONSerialization.data(withJSONObject: [
      "ok": true, "flow": ["version": "0.2.3", "commit": String(repeating: "a", count: 40),
        "manifest": String(repeating: "b", count: 64), "strategy": "example 1.0.0",
        "operators": true] as [String: Any]
    ] as [String: Any])
    let checked = try await FlowCheck.load(installing: nil, lookup: .before("0.2.4")) { request in
      let query = try JSONSerialization.jsonObject(with: request) as? [String: String]
      XCTAssertEqual(query, ["op": "checkFlow", "lookup": "before", "version": "0.2.4"])
      return raw
    }
    XCTAssertEqual(checked.name, "ProvMO 0.2.3")
    do {
      _ = try await FlowCheck.load(installing: nil, lookup: .selected("0.2.2")) { _ in raw }
      XCTFail("不能静默更换已选模型")
    } catch ClientError.mismatch {}
  }
}

extension ModelDisplayTests {
  func testMarketStepsBeforeHistoryAndAcrossRounds() throws {
    let target = 1_800_000_000_000
    var snapshot: [String: Any] = [
      "source": "okx_demo", "state": "running", "verified": true, "pairVersion": "0.2.2",
      "nextTargetAt": target, "pairWarmKnown": false, "pairPool": 279, "pairReady": 176,
      "pairValuation": false, "pairHistorical": true, "pairMature": 0, "pairHistory": 0,
      "pairDecisionTarget": target - 900000, "pairDecisionReason": "上一轮无合格组合"
    ]
    func status() throws -> DemoSessionStatus {
      try JSONDecoder().decode(DemoSessionStatus.self, from: JSONSerialization.data(withJSONObject: snapshot))
    }
    let early = try status().marketSteps
    XCTAssertEqual(early.map(\.value), ["279 个", "176 / 279"] + Array(repeating: "等待", count: 8))
    XCTAssertEqual(early[1].fraction, 176.0 / 279)
    snapshot.merge(["pairHistoryPool": 279, "pairHistoryReady": 200, "pairFeesReady": 74,
      "pairHistoryTarget": target - 900000, "pairIssuedAt": target - 900000,
      "pairTailReady": 280]) { _, b in b }
    let stale = try status().marketSteps
    XCTAssertTrue(stale.dropFirst(2).allSatisfy { $0.value == "等待" && $0.fraction == nil })
    snapshot.merge(["pairHistoryTarget": target, "pairWarmKnown": true, "pairHistory": 96,
      "pairCurrentFeesReady": 270, "pairTailReady": 279, "pairValuation": true, "pairRecordedAt": target, "pairIssuedAt": target,
      "pairDecisionTarget": target, "pairDecisionReason": "无合格组合",
      "orders": [["instId": "BTC-USDT-SWAP", "state": "accepted", "at": target,
        "side": "buy", "sz": "2", "accFillSz": "0"]]] as [String: Any]) { _, b in b }
    let done = try status()
    XCTAssertEqual(done.marketSteps.dropFirst(2).map(\.value),
      ["270 / 279", "200 / 279", "74 / 279", "96 / 96", "已就绪", "279 / 279", "已签发", "无合格组合"])
    XCTAssertTrue(done.recentOrder?.contains("已受理") == true)
    XCTAssertFalse(done.recentOrder?.contains("已成交") == true)
  }
}

extension ModelDisplayTests {
  func testBoundedChoiceCannotUseCashOrMultipleSeats() throws {
    let pin = String(repeating: "b", count: 64)
    var choice = ModuleChoice(module: pin, policy: pin, engine: "directional.v1", grant: pin,
      protocol: "1.0.0", budget: "strategy.default")
    choice.bounded = BoundedOffer(pin: pin, deficitBps: 60, targetBps: 400)
    var plan = PairPlan(version: "0.2.2", manifest: pin, strategy: "example", seats: 1, module: choice)
    XCTAssertTrue(plan.valid)
    XCTAssertTrue(plan.budget.contains("负 60"))
    XCTAssertEqual(try JSONDecoder().decode(ModuleChoice.self, from: JSONEncoder().encode(choice)), choice)
    plan = PairPlan(version: "0.2.2", manifest: pin, strategy: "example", seats: 2, module: choice)
    XCTAssertFalse(plan.valid)
    choice.bounded?.maxSeats = 5
    XCTAssertFalse(choice.valid)
    choice.bounded?.grossBps = 1600
    plan.module = choice
    XCTAssertTrue(plan.valid)
    XCTAssertTrue(plan.budget.contains("8.00%"))
    XCTAssertTrue(choice.bounded!.summary.contains("16.00%"))
    XCTAssertTrue(choice.bounded!.summary.contains("1 倍逐仓"))
    choice.bounded?.existingIsolatedLeverage = [1, 2, 3]
    XCTAssertFalse(choice.valid)
    choice.bounded = BoundedOffer(pin: pin, deficitBps: 60, targetBps: 80)
    choice.bounded?.maxSeats = 5
    choice.bounded?.grossBps = 400
    choice.bounded?.existingIsolatedLeverage = [1, 2, 3]
    XCTAssertTrue(choice.valid)
    XCTAssertTrue(choice.bounded!.summary.contains("4.00%"))
    XCTAssertTrue(choice.bounded!.summary.contains("0.80%"))
    XCTAssertTrue(choice.bounded!.summary.contains("1、2、3 倍逐仓"))
    XCTAssertEqual(try JSONDecoder().decode(ModuleChoice.self, from: JSONEncoder().encode(choice)), choice)
    for levels in [[], [1, 1], [3, 1], [0], [4]] {
      choice.bounded?.existingIsolatedLeverage = levels
      XCTAssertFalse(choice.valid)
    }
    choice.bounded?.existingIsolatedLeverage = nil
    choice.budget = DemoSessionStatus.cashContract
    XCTAssertFalse(choice.valid)
  }

  func testLocalDisplayOnly() async throws {
    let raw = try JSONSerialization.data(withJSONObject: [
      "ok": true, "flow": ["version": "0.2.2", "commit": "",
        "manifest": String(repeating: "b", count: 64), "strategy": "example 1.0.0",
        "operators": true] as [String: Any]
    ] as [String: Any])
    let local = try await FlowCheck.load(installing: nil, lookup: .local("0.2.2")) { request in
      let query = try JSONSerialization.jsonObject(with: request) as? [String: String]
      XCTAssertEqual(query, ["op": "checkFlow", "lookup": "local", "version": "0.2.2"])
      return raw
    }
    XCTAssertEqual(local.name, "ProvMO 0.2.2")
    for lookup in [FlowCheck.Lookup.selected("0.2.2"), .local("0.2.3")] {
      do {
        _ = try await FlowCheck.load(installing: nil, lookup: lookup) { _ in raw }
        XCTFail("本机展示数据不能用于切换或替代已选版本")
      } catch ClientError.mismatch {}
    }
  }
}
