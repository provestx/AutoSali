import Foundation
import XCTest

@testable import AutoSaliCore

final class DemoEquityTests: XCTestCase {
  private let now = 1_800_000_000_000
  private let day = 86_400_000

  private func status(_ rows: [(Int, String)], sid: String = "s", source: String = "okx_demo")
    throws -> DemoSessionStatus
  {
    let last = try XCTUnwrap(rows.last)
    let payload: [String: Any] = [
      "source": source, "state": "observing", "verified": true, "sessionId": sid,
      "startedAt": now - day,
      "lastAccountAt": last.0, "verifiedAt": last.0,
      "account": [
        "source": source, "equity": last.1, "available": "100", "upl": "0",
        "openOrders": 0, "stops": 0,
      ] as [String: Any],
      "series": rows.map { ["at": $0.0, "equity": $0.1] as [String: Any] },
    ]
    return try JSONDecoder().decode(
      DemoSessionStatus.self, from: JSONSerialization.data(withJSONObject: payload)
    ).checked()
  }

  private var recent: [(Int, String)] {
    (0..<240).map { (now - 5000 * (239 - $0), "100.03") }
  }

  func testWindowsUseActualDatesAndShowSinglePointsWithoutInventingChange() throws {
    let timeline = try status(recent)
    XCTAssertEqual(DemoEquityPeriod.allCases.map(\.rawValue), [1, 5, 15, 60, 360, 1440])
    for (period, count) in [(DemoEquityPeriod.minute, 13), (.five, 61), (.fifteen, 181)] {
      let window = DemoEquityWindow(status: timeline, period: period)
      XCTAssertNil(window.query)
      XCTAssertEqual(window.points.count, count)
      XCTAssertEqual(window.points.first?.id, now - period.rawValue * 60_000)
      XCTAssertEqual(window.change, 0)
    }
    let irregular = try status([(now - 60_001, "20"), (now - 60_000, "100.1"), (now, "100.03")])
    let window = DemoEquityWindow(status: irregular, period: .minute)
    XCTAssertEqual(window.change, Decimal(string: "-0.07"))
    XCTAssertEqual(window.points.map(\.segment), [0, 1])
    let instant = Date(timeIntervalSince1970: Double(now) / 1000)
    XCTAssertEqual(window.nearest(instant.addingTimeInterval(-2))?.id, now)
    XCTAssertNil(window.nearest(instant.addingTimeInterval(-61)))
    let only = DemoEquityWindow(status: try status([(now, "10")]), period: .day)
    XCTAssertEqual(only.points.count, 1)
    XCTAssertNil(only.change)
    let fixture = DemoEquityWindow(status: try status(recent, source: "fixture"), period: .day)
    XCTAssertTrue(fixture.points.isEmpty)
    XCTAssertNil(fixture.query)
  }

  private func reply(_ extra: [String: Any] = [:]) throws -> Data {
    var info: [String: Any] = [
      "sessionId": "s", "source": "okx_demo", "minutes": 1440,
      "startedAt": now - day, "through": now, "sampleCount": 17280,
      "points": [
        ["at": now - day, "equity": "99.01", "segment": 0],
        ["at": now - day + 600_000, "equity": "99.02", "segment": 0],
        ["at": now, "equity": "100.03", "segment": 1],
      ] as [[String: Any]],
    ]
    info.merge(extra) { _, new in new }
    return try JSONSerialization.data(withJSONObject: ["ok": true, "history": info])
  }

  func testOneReadForLongWindowAndLiveUpdatesWithExactOverlap() async throws {
    let timeline = try status(recent)
    let query = try XCTUnwrap(DemoEquityWindow(status: timeline, period: .day).query)
    let response = try reply()
    let history = try await query.load { data in
      XCTAssertEqual(data.last, 10)
      let body = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
      XCTAssertEqual(Set(body.keys), ["op", "sessionId", "startedAt", "through", "minutes"])
      XCTAssertEqual(body["op"] as? String, "demoEquity")
      XCTAssertEqual(body["minutes"] as? Int, 1440)
      return response
    }
    let chart = DemoEquityWindow(status: timeline, period: .day, history: history)
    XCTAssertNil(chart.query)
    XCTAssertTrue(chart.sampled)
    XCTAssertEqual(chart.points.map(\.segment), [0, 0, 1])
    XCTAssertEqual(chart.change, Decimal(string: "1.02"))
    let next = try status(
      Array(recent.dropFirst(2)) + [(now + 5000, "101"), (now + 25_000, "102")])
    let updated = DemoEquityWindow(status: next, period: .day, history: history)
    XCTAssertNil(updated.query)
    XCTAssertEqual(updated.points.map(\.id), [now - day + 600_000, now, now + 5000, now + 25_000])
    XCTAssertEqual(updated.points.map(\.segment), [0, 1, 1, 2])
    XCTAssertEqual(updated.change, Decimal(string: "2.98"))
    for other in [
      try status(recent, sid: "other"), try status(recent.map { ($0.0 + 1_200_000, $0.1) }),
    ] {
      let stale = DemoEquityWindow(status: other, period: .day, history: history)
      XCTAssertNotNil(stale.query)
      XCTAssertFalse(stale.sampled)
      XCTAssertEqual(stale.points.count, 240)
    }
    XCTAssertNotNil(DemoEquityWindow(status: timeline, period: .hour, history: history).query)
    XCTAssertEqual(
      DemoEquityWindow(status: timeline, period: .minute, history: history).points.count, 13)
  }

  func testRejectedResponsesNeverBecomeHistory() async throws {
    let query = try XCTUnwrap(DemoEquityWindow(status: status(recent), period: .day).query)
    for bad: [String: Any] in [
      ["source": "fixture"], ["sessionId": "other"], ["minutes": 60],
      ["through": now + 1], ["startedAt": now - day - 1], ["sampleCount": 2],
      ["points": [["at": now, "equity": "999", "segment": 0]]],
      ["points": [["at": now, "equity": "100.03", "segment": 1]]],
    ] {
      let invalid = try reply(bad)
      do {
        _ = try await query.load { _ in invalid }
        XCTFail("接收了不属于当前时段的历史")
      } catch ClientError.mismatch {}
    }
  }
}
