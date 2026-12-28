import AutoSaliCore
import Foundation
import XCTest

final class DemoDayTests: XCTestCase {
  private static let start = 1_704_038_400_000
  private static let day = Date(timeIntervalSince1970: 1_704_038_401)

  private static func response(_ query: DemoObserveQuery, total: Int) async throws -> DemoObservation {
    try await query.load { request in
      let body = try XCTUnwrap(JSONSerialization.jsonObject(with: request) as? [String: Any])
      XCTAssertEqual(Set(body.keys), ["op", "dayStart", "export"])
      XCTAssertEqual(body["dayStart"] as? Int, start)
      let cursor = try XCTUnwrap(body["export"] as? [String: Int])
      let first = cursor.isEmpty
      if !first { XCTAssertEqual(cursor, ["through": 10, "before": 10, "at": start + 500]) }
      let tag = String(repeating: first ? "a" : "b", count: 64)
      let line = #"{"schema":"autosali.provmo.v1","sessionId":"\#(tag)","eventId":"\#(tag)","recordedAt":1704038400123,"kind":"session","source":"local","independent":false,"a13Eligible":false}"#
      var page: [String: Any] = [
        "schema": "autosali.provmo.v1", "sessionId": String(repeating: "d", count: 64),
        "sha256": first ? "7115def49ccf89b687185680e166331d237cc3703b0b2f130069b4a3efc89635"
          : "1a14c0d71978fc48d2e034cf503bcaa01a147f42983b85e182602a6beae36691",
        "lines": [line], "through": 10, "at": start + 500, "dayStart": start,
        "dayEnd": start + 86_400_000, "duplicates": 0,
      ]
      if first { page["before"] = 10; page["recordedCount"] = total }
      var result: [String: Any] = [
        "schema": 1, "mode": "demo", "at": start + 1000, "sessions": [], "events": [],
        "curve": [], "more": false,
      ]
      if total > 0 { result["export"] = page }
      return try JSONSerialization.data(withJSONObject: ["ok": true, "observation": result])
    }
  }

  func testShanghaiDayCrossSessionAndNoPartialFile() async throws {
    XCTAssertEqual(try DemoResearch.dayBounds(Self.day).start, Self.start)
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
    defer { try? FileManager.default.removeItem(at: dir) }
    let file = dir.appendingPathComponent("day.jsonl")
    let empty = try await DemoResearch.saveDay(Self.day, to: file) { try await Self.response($0, total: 0) }
    XCTAssertEqual(empty.count, 0)
    XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
    do {
      _ = try await DemoResearch.saveDay(Self.day, to: file) { try await Self.response($0, total: 3) }
      XCTFail("缺页不得生成成品")
    } catch {}
    XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath: dir.path).isEmpty)
    let result = try await DemoResearch.saveDay(Self.day, to: file) { try await Self.response($0, total: 2) }
    XCTAssertEqual(result.sessions, 2)
    XCTAssertEqual(result.count, 2)
    let lines = try Data(contentsOf: file).split(separator: 10)
    XCTAssertEqual(lines.count, 3)
    let meta = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(lines[2])) as? [String: Any])
    XCTAssertEqual(meta["through"] as? Int, 10)
    XCTAssertEqual(meta["cutoffUtcMs"] as? Int, Self.start + 500)
    XCTAssertEqual(meta["timeZone"] as? String, "Asia/Shanghai")
    XCTAssertEqual(meta["completeness"] as? String, "recorded_to_cutoff")
    XCTAssertNil(meta["sessionId"])
  }
}
