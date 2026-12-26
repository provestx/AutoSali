import AutoSaliCore
import Foundation
import XCTest

final class ReadinessTests: XCTestCase {
  func testDrillHasNoOrderArguments() throws {
    let body = try JSONSerialization.jsonObject(with: Request.drill.encode()) as? [String: String]
    XCTAssertEqual(body, ["op": "drill"])
  }

  func testOfflineSnapshotAndInvalidObservation() throws {
    let archive = try Snapshot.archived()
    XCTAssertNil(archive.board)
    let raw: [String: Any] = [
      "schema": 1, "mode": "offline", "orderAccess": false, "accountVerified": false,
      "at": 7_200_000, "marketAt": 7_200_000, "marketOnline": true, "marks": [String: String](),
      "studies": [], "positions": [],
      "pending": [], "versions": [], "events": [], "alerts": [], "level": 0, "cooldown": 0,
      "timeline": [], "comparisons": [],
    ]
    func decode(_ update: [String: Any]) throws -> Snapshot {
      let data = try JSONSerialization.data(
        withJSONObject: raw.merging(update, uniquingKeysWith: { _, new in new }))
      return try JSONDecoder().decode(Snapshot.self, from: data).checked()
    }
    XCTAssertEqual(try decode([:]).study("前段", fallback: archive)?.cases.count, 9)
    XCTAssertThrowsError(
      try decode(["board": ["closeAt": 7_200_000, "selectedAt": 7_200_000, "ranks": []]]))
    XCTAssertThrowsError(try decode(["drill": ["at": 7_200_000, "complete": true, "legs": []]]))
    let board = try JSONDecoder().decode(
      Observation.self, from: Data(#"{"closeAt":7200000,"selectedAt":7200000,"ranks":[]}"#.utf8))
    XCTAssertTrue(board.current(at: 7_200_001, marketAt: 7_200_000))
    XCTAssertFalse(board.current(at: 7_230_000, marketAt: 7_200_000))
    XCTAssertFalse(board.current(at: 10_800_000, marketAt: 10_800_000))
    XCTAssertFalse(board.current(at: 7_200_000, marketAt: 7_200_001))
  }
}
