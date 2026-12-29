import AutoSaliContracts
import AutoSaliCore
import XCTest

final class ContractTests: XCTestCase {
  func testPackagedBrandIsAvailable() throws {
    let url = try XCTUnwrap(Brand.logoURL)
    let bytes = try Data(contentsOf: url)
    XCTAssertEqual(url.lastPathComponent, "AutoSali.png")
    XCTAssertEqual(Array(bytes.prefix(8)), [137, 80, 78, 71, 13, 10, 26, 10])
  }

  func testArchivedReview() async throws {
    try await ContractCheck.archivedReview.run()
  }

  func testInvalidRiskParameters() async throws {
    try await ContractCheck.invalidRiskParameters.run()
  }

  func testConfirmation() async throws {
    try await ContractCheck.confirmation.run()
  }

  // 与应用一样只导入公开接口，避免 @testable 掩盖跨模块访问错误。
  func testThreeMinuteConfirmationUsesFrozenPolicy() throws {
    let now = 1_800_000_000_000
    for policy in [DemoSessionStatus.trialReview, DemoSessionStatus.dynamicReview] {
      let snapshot: [String: Any] = [
        "source": "okx_demo", "environment": "demo", "state": "paused", "configured": true,
        "verified": true, "verifiedAt": now, "observedAt": now, "startedAt": now - 180_000,
        "sessionId": "demo", "revision": String(repeating: "d", count: 32),
        "threeMinute": true, "threeContract": DemoSessionStatus.exploreContract,
        "reviewSha256": policy, "model": DemoSessionStatus.threeName, "canThree": true,
        "canStart": false, "pending": false, "hasPosition": false, "orderAccess": false,
        "lastAccountAt": now, "account": ["source": "okx_demo", "equity": "100",
          "available": "100", "upl": "0", "openOrders": 0, "stops": 0, "positions": []],
      ]
      let data = try JSONSerialization.data(withJSONObject: snapshot)
      let state = try JSONDecoder().decode(DemoSessionStatus.self, from: data).checked()
      var controls = DemoSessionControls()
      controls.receive(state, at: now)
      controls.mode = .three
      controls.prepare(.three, at: now, modelReady: false)
      let proposal = try XCTUnwrap(controls.confirming)
      XCTAssertEqual(proposal.usesPreviousTrial, policy == DemoSessionStatus.trialReview)
    }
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
