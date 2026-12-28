import Foundation
import XCTest
import AutoSaliCore

final class ProvMOArchiveTests: XCTestCase {
  func testUTCDay() {
    let day = Date(timeIntervalSince1970: 1_735_689_600)
    XCTAssertEqual(ProvMOArchive.utcDay(day), "2025-01-01")
    XCTAssertEqual(ProvMOArchive.utcDay(day.addingTimeInterval(-0.001)), "2024-12-31")
  }
  func testNoImplicitExport() async {
    do {
      _ = try await ProvMOArchive.save(Date(), to: URL(fileURLWithPath: "/"), home: nil)
      XCTFail("未核实本机目录")
    } catch {}
  }
}
