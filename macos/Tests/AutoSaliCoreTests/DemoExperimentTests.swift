import Foundation
import XCTest

@testable import AutoSaliCore

final class DemoExperimentTests: XCTestCase {
  private let now = 1_800_000_000_000
  private let revision = String(repeating: "a", count: 32)
  private let contract = "b4835bc5f08b8855868b263d948e78871d8294c3edcc3cdb2d6ce4aa8caeea28"
  private func sample(_ changes: [String: Any] = [:]) throws -> DemoSessionStatus {
    var fields: [String: Any] = [
      "state": "paused", "source": "okx_demo", "environment": "demo", "verified": true,
      "configured": true, "sessionId": "test", "canStart": true, "canObserve": true,
      "revision": revision, "verifiedAt": now, "lastAccountAt": now, "canExperiment": true,
      "orderAccess": false, "hasPosition": false, "pending": false, "contract": contract,
      "account": [
        "source": "okx_demo", "equity": "50", "available": "50", "upl": "0",
        "openOrders": 0, "stops": 0, "positions": [],
      ] as [String: Any],
    ]
    fields.merge(changes) { _, new in new }
    return try JSONDecoder().decode(
      DemoSessionStatus.self, from: JSONSerialization.data(withJSONObject: fields)
    ).checked()
  }

  func testExportBoundToStartedRunEvenAfterEnding() throws {
    XCTAssertNil(try sample().runExportID)
    for phase in ["running", "paused", "finishing", "ended"] {
      let status = try sample([
        "state": phase, "startedAt": now, "canStart": false, "canObserve": false,
      ])
      XCTAssertEqual(status.runExportID, "test")
    }
    XCTAssertNil(
      try sample(["source": "fixture", "account": NSNull(), "canObserve": false, "startedAt": now])
        .runExportID)
  }

  func testExplicitOptInAndOneShotRequest() throws {
    var controls = DemoSessionControls()
    controls.receive(try sample(), at: now)
    XCTAssertEqual(controls.mode.action, .monitor)
    XCTAssertFalse(controls.allows(.experiment, at: now, modelReady: true))
    controls.mode = .experiment
    XCTAssertFalse(controls.allows(.experiment, at: now, modelReady: false))
    XCTAssertFalse(controls.allows(.monitor, at: now, modelReady: true))
    XCTAssertFalse(controls.allows(.start, at: now, modelReady: true))
    controls.prepare(.experiment, at: now, modelReady: true)
    let approval = try XCTUnwrap(controls.confirming)
    controls.confirming = nil
    let request = try XCTUnwrap(controls.confirm(approval, at: now, modelReady: true))
    XCTAssertThrowsError(try request.encode())
    XCTAssertThrowsError(try request.encode(revision: "bad"))
    let fields = try XCTUnwrap(
      JSONSerialization.jsonObject(with: request.encode(revision: revision)) as? [String: Any])
    XCTAssertEqual(Set(fields.keys), ["op", "contract", "model", "revision", "confirmed"])
    XCTAssertEqual(fields["op"] as? String, "demoExperiment")
    XCTAssertEqual(fields["contract"] as? String, contract)
    XCTAssertEqual(fields["model"] as? String, "ProvMO 0.1")
    XCTAssertEqual(fields["revision"] as? String, revision)
    XCTAssertEqual(fields["confirmed"] as? Bool, true)
    XCTAssertNil(controls.confirm(approval, at: now, modelReady: true))
    controls.receive(try sample(), at: now + 1)
    XCTAssertFalse(controls.allows(.experiment, at: now + 1, modelReady: true))
  }

  func testDeniesStaleUnsafeAndMissingEvidence() throws {
    var controls = DemoSessionControls()
    controls.receive(try sample(), at: now)
    controls.mode = .experiment
    XCTAssertFalse(controls.allows(.experiment, at: now + 20_000, modelReady: true))
    let invalid: [[String: Any]] = [
      ["startedAt": now], ["contract": "unknown"], ["environment": NSNull()],
      ["revision": NSNull()],
      ["canExperiment": false], ["canExperiment": NSNull()], ["pending": true],
      ["hasPosition": true], ["pending": NSNull()], ["orderAccess": NSNull()],
      ["lastAccountAt": now - 20_000], ["lastAccountAt": now + 1],
      ["source": "fixture", "account": NSNull(), "canObserve": false, "model": "测试夹具"],
      ["verified": false, "canStart": false, "canObserve": false, "account": NSNull()],
      ["state": "finishing", "canObserve": false, "canStart": false],
      [
        "account": [
          "source": "okx_demo", "equity": "1", "available": "1", "upl": "0", "openOrders": 1,
          "stops": 0, "positions": [],
        ] as [String: Any]
      ],
    ]
    for change in invalid {
      controls.receive(try sample(change), at: now)
      controls.mode = .experiment
      controls.prepare(.experiment, at: now, modelReady: true)
      XCTAssertNil(controls.confirming, String(describing: change.keys))
    }
    XCTAssertThrowsError(try sample(["environment": "live"]))
    XCTAssertThrowsError(try sample(["orderAccess": true]))
  }

  func testInvalidateConfirmationOnChangeOrDisconnect() throws {
    var controls = DemoSessionControls()
    for change: [String: Any] in [
      ["revision": String(repeating: "b", count: 32)], ["contract": "wrong"], ["pending": true],
      ["sessionId": "another"],
    ] {
      controls.receive(try sample(), at: now)
      controls.mode = .experiment
      controls.prepare(.experiment, at: now, modelReady: true)
      let proposal = try XCTUnwrap(controls.confirming)
      controls.receive(try sample(change), at: now)
      controls.receive(try sample(), at: now)
      XCTAssertNil(controls.confirm(proposal, at: now, modelReady: true))
    }
    controls.mode = .experiment
    controls.prepare(.experiment, at: now, modelReady: true)
    let proposal = try XCTUnwrap(controls.confirming)
    controls.mode = .history
    XCTAssertNil(controls.confirm(proposal, at: now, modelReady: true))
    controls.mode = .experiment
    controls.receive(nil, at: now)
    XCTAssertEqual(controls.mode, .monitor)
  }

  func testSeparatesPredictionSourcesAndSanitizesMessages() throws {
    let decisions: [[String: Any]] = [
      [
        "predictionKind": "historical_replay", "dataSource": "provmo_holdout24",
        "generatedAt": now - 1, "probabilityUp": "0.9",
      ],
      [
        "predictionKind": "prospective", "dataSource": "provmo_holdout24", "generatedAt": now - 1,
        "probabilityUp": "0.1",
      ],
      [
        "predictionKind": "prospective", "dataSource": "okx_public_history_candles_1H",
        "generatedAt": now, "probabilityUp": "0.501", "side": "buy",
      ],
    ]
    let run = try sample([
      "experiment": true, "state": "running", "canStart": false, "decisions": decisions,
      "experimentStatus": "等待条件。",
    ])
    XCTAssertEqual(run.title, "运行中 · 官方模拟实验")
    XCTAssertEqual(run.modelAt, now)
    XCTAssertEqual(run.probability, "0.501")
    XCTAssertEqual(run.signalDirection, "做多")
    XCTAssertEqual(run.currentExperimentMessage, "等待条件。")
    for state in ["paused", "finishing", "ended", "blocked"] {
      let stale = try sample([
        "state": state, "experiment": true, "experimentStatus": "等待条件。", "canStart": false,
        "canObserve": false,
      ])
      XCTAssertNil(stale.currentExperimentMessage)
    }
    XCTAssertEqual(try sample(["decisions": decisions]).probability, "0.9")
    XCTAssertNil(
      try sample(["experiment": true, "decisions": decisions, "contract": "other"]).probability)
    XCTAssertNotEqual(try sample(["experimentStatus": "debug 123"]).experimentMessage, "debug 123")
  }
}
