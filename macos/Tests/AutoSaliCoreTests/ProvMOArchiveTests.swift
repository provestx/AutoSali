import Foundation
import XCTest
import AutoSaliCore

final class ProvMOArchiveTests: XCTestCase {
  func testUTCDay() {
    let day = Date(timeIntervalSince1970: 1_735_689_600)
    XCTAssertEqual(ProvMOArchive.utcDay(day), "2025-01-01")
    XCTAssertEqual(ProvMOArchive.utcDay(day.addingTimeInterval(-0.001)), "2024-12-31")
  }
  func testClockReportAndLegacy() throws {
    var payload: [String: Any] = ["revision": 1, "samples": 3, "pending": 0,
                                  "cutoff": 1, "quotes": 5, "validQuotes": 3]
    func decode() throws -> ProvMOArchive.Report {
      try JSONDecoder().decode(ProvMOArchive.Report.self, from: JSONSerialization.data(withJSONObject: payload))
    }
    XCTAssertNil(try decode().clock)
    var counts = ["recorded": 3, "distinctTargets": 2, "unobserved": 957, "onTime": 1, "late": 1,
                  "skipped": 1, "failed": 0, "unsealed": 0, "invalidClock": 0, "mature": 2,
                  "missing": 0, "pending": 0, "completePairs": 1, "pairedInputs": 1]
    payload["clock"] = counts
    XCTAssertEqual(try decode().clock?.consistent, true)
    counts["completePairs"] = 2
    payload["clock"] = counts
    XCTAssertEqual(try decode().clock?.consistent, false)
  }

  func testNoImplicitExport() async {
    do {
      _ = try await ProvMOArchive.save(Date(), to: URL(fileURLWithPath: "/"), home: nil)
      XCTFail("未核实本机目录")
    } catch {}
  }
}
