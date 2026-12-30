import Foundation
import XCTest
@testable import AutoSaliCore

final class SnapshotConnectionTests: XCTestCase {
  private let time = 1_800_000_000_000

  private func packet(_ changes: [String: Any] = [:], at: Int? = nil, orderAccess: Bool = false) throws -> Data {
    let rows = (1...39).map { ["instId": "X\($0)-USDT-SWAP", "phase": "loading"] }
    var demo: [String: Any] = [
      "source": "okx_demo", "state": "running", "sessionId": "synthetic", "verified": true,
      "configured": true, "observedAt": time, "verifiedAt": time, "lastAccountAt": time,
      "pending": false, "hasPosition": false, "reviewRequired": false, "environment": "demo",
      "account": ["source": "okx_demo", "equity": "100", "available": "100", "upl": "0",
        "positions": [], "openOrders": 0, "stops": 0] as [String: Any],
      "model": DemoSessionStatus.fifteenName, "horizonSeconds": 900, "threeMinute": true,
      "threeContract": DemoSessionStatus.exploreContract, "orderAccess": false,
      "fifteenDigest": String(repeating: "f", count: 64), "fifteenTarget": time,
      "fifteenScanned": 45, "fifteenEligible": 39, "fifteenLoaded": 39, "fifteenReady": 0,
      "fifteenWarm": 10, "fifteenPredicted": 0, "fifteenRows": rows,
    ]
    demo.merge(changes) { _, new in new }
    let snapshot: [String: Any] = [
      "schema": 1, "at": at ?? time, "mode": "offline", "orderAccess": orderAccess,
      "accountVerified": false, "marketAt": 0, "marketOnline": false, "marks": [:],
      "cooldown": 0, "studies": [], "positions": [], "pending": [], "versions": [],
      "events": [], "alerts": [], "timeline": [], "comparisons": [], "demo": demo,
    ]
    return try JSONSerialization.data(withJSONObject: ["ok": true, "data": snapshot] as [String: Any])
  }

  func testOnlyFreshCheckedSnapshotResumesAfterMalformedOrTimedOutRead() throws {
    let source = try packet()
    var calls = 0
    var state = SnapshotConnection()
    func refresh(_ response: Result<Data, ClientError>, now: Int) throws {
      do {
        let value = try Client.readSnapshot { request in
          calls += 1
          XCTAssertEqual(try JSONSerialization.jsonObject(with: request) as? [String: String], ["op": "snapshot"])
          return try response.get()
        }
        state.receive(value, at: now)
      } catch let issue as SnapshotIssue {
        state.disconnect(issue)
      }
    }
    try refresh(.success(source), now: time)
    XCTAssertTrue(state.connected)
    XCTAssertEqual(state.demo.status?.fifteenRows?.count, 39)
    XCTAssertTrue(state.demo.status?.canPause == true)
    state.demo.prepare(.end, at: time, modelReady: false)
    let proposal = try XCTUnwrap(state.demo.confirming)
    try refresh(.failure(.timeout), now: time + 1)
    XCTAssertFalse(state.connected)
    XCTAssertEqual(state.issue, .timeout)
    XCTAssertEqual(state.snapshot?.demo?.state, .running)
    XCTAssertNil(state.demo.status)
    XCTAssertNil(state.demo.confirming)
    XCTAssertEqual(state.refreshSeconds(urgent: false, visible: false), 2)
    try refresh(.success(packet(["fifteenRows": [["instId": 0]]])), now: time + 2)
    XCTAssertEqual(state.issue, .marketFormat)
    XCTAssertFalse(state.connected)
    try refresh(.success(packet(["fifteenWarm": 40])), now: time + 3)
    XCTAssertEqual(state.issue, .session)
    XCTAssertEqual(state.snapshot?.demo?.fifteenWarm, 10)
    try refresh(.success(packet(orderAccess: true)), now: time + 4)
    XCTAssertEqual(state.issue, .validation)
    try refresh(.success(source), now: time + 20_000)
    XCTAssertEqual(state.issue, .stale)
    XCTAssertFalse(state.connected)
    try refresh(.success(packet(at: time + 21_000)), now: time + 21_001)
    XCTAssertEqual(calls, 7)
    XCTAssertTrue(state.connected)
    XCTAssertNil(state.issue)
    XCTAssertTrue(state.demo.status?.canPause == true)
    XCTAssertNil(state.demo.confirm(proposal, at: time + 21_001, modelReady: false))
    XCTAssertEqual(state.refreshSeconds(urgent: true, visible: false), 1)
  }

  func testFifteenReadRecoveryAllowsOnlyEmptyLegacyScanFields() throws {
    let empty: [String: Any] = [
      "threePoints": [], "scanRows": [], "scanQueued": [], "scanWaiting": [],
      "publicFilters": [String: String](),
    ]
    let snapshot = try Client.readSnapshot { _ in try packet(empty) }
    XCTAssertEqual(snapshot.demo?.horizonSeconds, 900)
    XCTAssertEqual(snapshot.demo?.fifteenRows?.count, 39)
    let incompatible: [[String: Any]] = [
      ["scanWaiting": ["BTC-USDT-SWAP"]], ["nextThreeAt": time],
      ["publicFilters": ["BTC-USDT-SWAP": "stale"]], ["scanQueued": ["BTC-USDT-SWAP"]],
    ]
    for field in incompatible {
      let mix = empty.merging(field) { _, new in new }
      XCTAssertThrowsError(try Client.readSnapshot { _ in try packet(mix) }) {
        XCTAssertEqual($0 as? SnapshotIssue, .session)
      }
    }
    XCTAssertThrowsError(try Client.readSnapshot { _ in try packet(["threePoints": [1]]) })
  }

  func testWindowRejectionAndUntrustedDiagnostics() throws {
    func issue(_ data: Data) -> SnapshotIssue? {
      do { _ = try Client.readSnapshot { _ in data } }
      catch { return error as? SnapshotIssue }
      return nil
    }
    let window = try JSONSerialization.data(withJSONObject: ["ok": false, "message": SnapshotIssue.window.rawValue] as [String: Any])
    XCTAssertEqual(issue(window), .window)
    var state = SnapshotConnection()
    state.disconnect(.window)
    state.disconnect(.timeout)
    XCTAssertTrue(state.replacedWindow)
    XCTAssertEqual(state.issue, .window)
    state.receive(try Client.readSnapshot { _ in try packet() }, at: time)
    XCTAssertFalse(state.replacedWindow)
    XCTAssertNil(state.issue)
    XCTAssertEqual(issue(Data(#"{"ok":false,"message":"private"}"#.utf8)), .rejected)
    XCTAssertEqual(issue(Data(#"{"ok":true}"#.utf8)), .format)
    XCTAssertEqual(issue(Data(#"{"ok":tru"#.utf8)), .format)
    XCTAssertEqual(issue(try packet(["account": "private"])), .accountFormat)
    XCTAssertEqual(issue(try packet(["verified": "private"])), .sessionFormat)
    XCTAssertThrowsError(try Client.readSnapshot { _ in throw ClientError.mismatch }) {
      XCTAssertEqual($0 as? SnapshotIssue, .identity)
    }
  }
}
