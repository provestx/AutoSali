import AutoSaliCore
import Foundation
import XCTest

final class DemoObservationTests: XCTestCase {
  private var fill: [String: Any] {
    [
      "id": 9, "at": 109, "originAt": 105, "source": "fixture", "kind": "fill",
      "symbol": "BTC-USDT-SWAP", "orderId": "201", "tradeId": "301", "quantity": "0.1",
      "price": "101", "title": "买入成交", "detail": "成交价 101",
      "facts": [["label": "本机委托号", "value": "demoClient"]],
    ]
  }

  private var view: [String: Any] {
    [
      "schema": 1, "mode": "demo", "at": 200,
      "sessions": [
        ["id": "s1", "startedAt": 100, "lastAt": 110, "source": "fixture", "status": "已暂停"]
      ],
      "sessionId": "s1", "events": [fill], "more": false,
      "curve": [
        ["at": 100, "equity": "100.000000000000000002", "holdings": ["BTC-USDT-SWAP": "-0.1"]],
        ["at": 102, "equity": "99.9", "upl": "-0.1"],
        ["at": 104, "equity": "100", "holdings": [String: String]()],
      ],
      "positions": [], "positionsAt": 104,
    ]
  }

  private func decode(_ edits: [String: Any] = [:], query: DemoObserveQuery = .init()) throws
    -> DemoObservation
  {
    let raw = try JSONSerialization.data(withJSONObject: view.merging(edits) { _, new in new })
    return try JSONDecoder().decode(DemoObservation.self, from: raw).checked(for: query)
  }

  func testReadOnlyQueryAndServerFilter() async throws {
    let response = try JSONSerialization.data(withJSONObject: ["ok": true, "observation": view])
    let query = DemoObserveQuery(sessionId: "s1", kind: .fill, before: 10)
    let result = try await query.load { request in
      XCTAssertEqual(request.last, 10)
      let body = try XCTUnwrap(JSONSerialization.jsonObject(with: request) as? [String: Any])
      XCTAssertEqual(Set(body.keys), ["op", "kind", "sessionId", "before"])
      XCTAssertEqual(body["op"] as? String, "demoObserve")
      XCTAssertEqual(body["kind"] as? String, "fill")
      XCTAssertEqual(body["sessionId"] as? String, "s1")
      XCTAssertEqual(body["before"] as? Int, 10)
      return response
    }
    XCTAssertEqual(result.session?.source, .fixture)
    let first = try XCTUnwrap(result.events.first)
    XCTAssertTrue(first.matches("btc"))
    XCTAssertTrue(first.matches("DEMOCLIENT"))
    XCTAssertTrue(first.matches("301"))
    XCTAssertFalse(first.matches("ETH"))
  }

  func testUnverifiedEvidenceAndCrossSessionDataAreRejected() throws {
    XCTAssertThrowsError(try decode(["mode": "live"]))
    XCTAssertThrowsError(try decode(["schema": 2]))
    XCTAssertThrowsError(try decode(["sessionId": "s2"]))
    XCTAssertThrowsError(try decode(query: .init(sessionId: "s2")))
    XCTAssertThrowsError(try decode(query: .init(kind: .order)))
    XCTAssertThrowsError(try decode(query: .init(sessionId: "s1", before: 9)))
    XCTAssertThrowsError(try decode(["events": [fill, fill]]))
    for patch in [
      ["source": "okx_demo"], ["source": "local"], ["source": "live"], ["tradeId": "0"],
      ["quantity": "0"], ["price": "NaN"], ["price": "23.4x"],
    ] {
      let invalid = fill.merging(patch) { _, value in value }
      XCTAssertThrowsError(try decode(["events": [invalid]]))
    }
  }

  func testEmptyAndNoPositionsAreDifferentFromFlat() throws {
    let empty = try decode([
      "sessionId": NSNull(), "sessions": [], "positionsAt": NSNull(), "positions": NSNull(),
      "events": [], "curve": [],
    ])
    XCTAssertNil(empty.session)
    XCTAssertNil(empty.positions)
    XCTAssertTrue(empty.series(.equity).isEmpty)
    XCTAssertTrue(empty.series(.unrealized).isEmpty)
    XCTAssertEqual(try decode().positions?.count, 0)
    XCTAssertThrowsError(try decode(["positions": NSNull()]))
  }

  func testChartPreservesExactAmountsAndBreaksAtMissingSnapshots() throws {
    let data = try decode()
    XCTAssertEqual(data.series(.equity).first?.exact, "100.000000000000000002")
    XCTAssertEqual(data.series(.unrealized).map(\.exact), ["-0.1"])
    XCTAssertEqual(data.symbols, ["BTC-USDT-SWAP"])
    let holdings = data.series(.position, symbol: "BTC-USDT-SWAP")
    XCTAssertEqual(holdings.map(\.exact), ["-0.1", "0"])
    XCTAssertEqual(holdings.map(\.segment), [0, 1])
    XCTAssertThrowsError(try decode(["curve": [["at": 101, "equity": "NaN"]]]))
    XCTAssertThrowsError(try decode(["curve": [["at": 103], ["at": 103]]]))
  }

  func testBadQueriesNeverReachTransport() async {
    for input in [
      DemoObserveQuery(before: 4), .init(sessionId: "../"), .init(sessionId: "s1", before: -1),
    ] {
      do {
        _ = try await input.load { _ in
          XCTFail("无效请求不应进入通信层")
          return Data()
        }
        XCTFail("无效请求未拒绝")
      } catch ClientError.mismatch {
      } catch {
        XCTFail("拒绝类型异常")
      }
    }
  }
}
