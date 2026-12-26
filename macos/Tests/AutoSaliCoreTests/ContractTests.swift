import AutoSaliContracts
import AutoSaliCore
import XCTest

final class ContractTests: XCTestCase {
  func testArchivedReview() async throws {
    try await ContractCheck.archivedReview.run()
  }

  func testInvalidRiskParameters() async throws {
    try await ContractCheck.invalidRiskParameters.run()
  }

  func testConfirmation() async throws {
    try await ContractCheck.confirmation.run()
  }

  func testRejectDangerousSnapshot() async throws {
    try await ContractCheck.dangerousSnapshot.run()
  }

  func testSocketWhenConfigured() async throws {
    guard ContractCheck.socketConfigured else {
      throw XCTSkip("需要启动本机只读管理服务并显式设置 AUTOSALI_HOME")
    }
    try await ContractCheck.socket.run()
  }
}

final class PresentationTests: XCTestCase {
  func testRelativeEventsKeepMillisecondPrecision() throws {
    let timeline = try Snapshot.archived().timeline
    XCTAssertEqual(timeline.first(where: { $0.at == 120 })?.elapsed, "+00:00:00.120")
    XCTAssertEqual(timeline.first(where: { $0.at == 150 })?.elapsed, "+00:00:00.150")
    XCTAssertEqual(timeline.last?.elapsed, "+06:10:00.000")
  }

  func testLimitNoteDependsOnVisibleStudy() throws {
    let studies = try Snapshot.archived().studies
    XCTAssertEqual(studies.first(where: { $0.period == "前段" })?.identicalLimitResults, false)
    XCTAssertEqual(studies.first(where: { $0.period == "保留期" })?.identicalLimitResults, true)
  }
}
