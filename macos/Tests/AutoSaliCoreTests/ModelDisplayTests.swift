import Foundation
import XCTest

@testable import AutoSaliCore

final class ModelDisplayTests: XCTestCase {
  func testModelScopePreservesQueryAndIsExplicit() throws {
    let query = DemoObserveQuery(sessionId: "run", kind: .order, before: 31)
    let scoped = query.forDisplayedModel()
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
    XCTAssertTrue(try signals("0.2.1", "short", target).isEmpty)
    XCTAssertTrue(try signals("0.2.2", "long", target).isEmpty)
    XCTAssertTrue(try signals("0.2.2", "short", target + 900_000).isEmpty)
  }
}
