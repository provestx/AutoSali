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
