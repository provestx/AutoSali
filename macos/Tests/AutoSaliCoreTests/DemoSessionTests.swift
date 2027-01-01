import Foundation
import XCTest

@testable import AutoSaliCore

final class DemoSessionTests: XCTestCase {
  private let time = 1_800_000_000_000

  private func fifteenStrategyFixture() throws -> RunStrategy {
    try JSONDecoder().decode(RunStrategy.self, from: Data(#"{"rule":{"allowExtrapolation":true,"beforeProtocol":"2.0.0","comparisonBps":10,"coverCosts":false,"engine":"direction-mean.v1","floorBps":0,"horizonSeconds":900,"horizons":[900],"id":"example-only","longProbBps":5000,"maxPositions":5,"minProtocol":"1.2.0","modelCapability":"provmo.forecast.v1","rebalanceEvery":1,"risk":"isolated-net-no-add-reduce-only.v1","schema":"autosali.intent.v1","shortProbBps":5000,"stopLossBps":30,"symbols":[],"tailBps":100,"takeProfitBps":60,"targetBps":400,"universe":"okx-demo-linear-usdt-swaps","validFromMs":1796083200000,"validUntilMs":1806537600000,"version":"43.0.1"},"limit":1,"digest":"47ab8274c8cce7b8953c5258dec541a5a1b4ab2704921b1886ea50f5305faaf1"}"#.utf8))
  }

  func testFifteenConsentExpiresAtExchangeTargetWithoutLockingFreshConsent() throws {
    // 弹窗时交易所距目标还有一秒，点确认先于下一次后台快照。
    let offset = 500
    let opened = time - 1000 - offset
    let boundary = time - offset
    let value = try status([
      "account":["source":"okx_demo", "equity":"1000", "available":"1000", "upl":"0",
        "openOrders":0, "stops":0, "positions":[]] as [String:Any],
      "lastAccountAt":opened + offset, "serverOffsetMs":offset, "verifiedAt":opened,
      "observedAt":opened, "orderAccess":false, "environment":"demo", "sessionId":"fifteen",
      "revision":String(repeating:"d",count:32), "pending":false, "hasPosition":false,
      "threeContract":DemoSessionStatus.exploreContract, "canFifteen":true, "canThree":false,
    ])
    var controls = DemoSessionControls()
    controls.receive(value, at:opened)
    controls.mode = .fifteen
    controls.deployment = DemoDeployment.Package(version:"test", commit:String(repeating:"f",count:40),
      digest:String(repeating:"a",count:64), build:"test", schema:nil, first:time,
      until:time + 3_600_000, revision:4, prerelease:false)
    controls.nextStrategy = try fifteenStrategyFixture()
    controls.prepare(.three, at:opened, modelReady:false)
    let old = try XCTUnwrap(controls.confirming)
    XCTAssertEqual(old.nextTarget, time)
    XCTAssertEqual(old.remainingSeconds(at:boundary - 1), 1)
    XCTAssertEqual(old.remainingSeconds(at:boundary), 0)
    XCTAssertNil(controls.confirm(old, at:boundary, modelReady:false))
    XCTAssertNil(controls.confirming)

    // 未构造请求不得消费当前 revision。下一格必须重新授权，成功后同版仍只允许一次。
    controls.receive(value, at:boundary)
    XCTAssertTrue(controls.allows(.three, at:boundary, modelReady:false))
    controls.prepare(.three, at:boundary, modelReady:false)
    let current = try XCTUnwrap(controls.confirming)
    XCTAssertEqual(current.nextTarget, time + 900000)
    XCTAssertEqual(current.remainingSeconds(at:boundary), 60)
    XCTAssertNil(controls.confirm(old, at:boundary, modelReady:false))
    XCTAssertNotNil(controls.confirm(current, at:boundary, modelReady:false))
    controls.receive(value, at:boundary)
    XCTAssertFalse(controls.allows(.three, at:boundary, modelReady:false))
    XCTAssertNil(controls.confirm(current, at:boundary, modelReady:false))
  }

  func testFifteenRequiresFreshIndependentConsent() throws {
    let revision = String(repeating:"d",count:32), digest = String(repeating:"a",count:64)
    let funds: [String: Any] = ["source":"okx_demo","equity":"1000","available":"1000",
      "upl":"0","openOrders":0,"stops":0,"positions":[]]
    let value = try status(["account":funds,"lastAccountAt":time,"orderAccess":false,
      "environment":"demo","sessionId":"fifteen","revision":revision,"pending":false,
      "hasPosition":false,"threeContract":DemoSessionStatus.exploreContract,
      "canFifteen":true,"canThree":false])
    var controls = DemoSessionControls()
    controls.receive(value, at: time)
    controls.mode = .fifteen
    XCTAssertFalse(controls.allows(.three, at:time, modelReady:true))
    controls.deployment = DemoDeployment.Package(version: "test", commit: String(repeating: "f", count: 40),
      digest: digest, build: "test", schema: nil, first: time, until: time + 3_600_000, revision: 4, prerelease: false)
    XCTAssertFalse(controls.allows(.three, at: time, modelReady: true))
    let plan = try fifteenStrategyFixture()
    controls.nextStrategy = plan
    controls.positionLimit = 5
    controls.prepare(.three,at:time,modelReady:false)
    let superseded = try XCTUnwrap(controls.confirming)
    controls.positionLimit = 3
    XCTAssertNil(controls.confirm(superseded,at:time,modelReady:false))
    controls.prepare(.three,at:time,modelReady:false)
    XCTAssertEqual(controls.confirming?.fifteenReview, .dynamic)
    controls.notionalPercent = DemoSessionStatus.fullBudgetChoice
    XCTAssertNil(controls.confirming)
    controls.mode = .three
    XCTAssertEqual(controls.notionalPercent, 0)
    controls.notionalPercent = 15
    controls.mode = .fifteen
    XCTAssertEqual(controls.notionalPercent, DemoSessionStatus.fullBudgetChoice)
    controls.strictCost = true
    controls.prepare(.three,at:time,modelReady:false)
    XCTAssertEqual(controls.confirming?.fifteenReview, .strict)
    controls.costAware = false
    controls.prepare(.three,at:time,modelReady:false)
    XCTAssertEqual(controls.confirming?.fifteenReview, .hold)
    controls.rolling = false
    controls.prepare(.three,at:time,modelReady:false)
    XCTAssertEqual(controls.confirming?.fifteenReview, .single)
    controls.rolling = true
    controls.costAware = true
    controls.strictCost = false
    controls.prepare(.three,at:time,modelReady:false)
    let first = try XCTUnwrap(controls.confirming)
    let request = try XCTUnwrap(controls.confirm(first,at:time,modelReady:false))
    let body = try JSONSerialization.jsonObject(with:request.encode(revision:revision)) as? [String:Any]
    XCTAssertEqual(body?["op"] as? String,"demoFifteen")
    XCTAssertEqual(body?["modelDigest"] as? String,digest)
    XCTAssertEqual(body?["contract"] as? String,DemoSessionStatus.fifteenContract)
    XCTAssertNil(body?["strategyId"])
    XCTAssertEqual(body?["strategySha256"] as? String,plan.digest)
    XCTAssertEqual(body?["strategyLimit"] as? Int,3)
    XCTAssertEqual(body?["reviewSha256"] as? String, DemoSessionStatus.FifteenReview.dynamic.rawValue)
    XCTAssertEqual(body?["fullBudget"] as? Bool, true)
    XCTAssertEqual(body?["sizingSha256"] as? String, DemoSessionStatus.cashContract)
    XCTAssertNil(body?["notionalPercent"])
    XCTAssertTrue(first.budget.contains("40.00 USDT"))
    XCTAssertNil(controls.confirm(first,at:time,modelReady:false))
    var snapshot: [String:Any] = [
      "model": DemoSessionStatus.fifteenName, "threeMinute": true, "horizonSeconds": 900,
      "environment": "demo", "orderAccess": false, "account": funds, "lastAccountAt": time,
      "threeContract": DemoSessionStatus.exploreContract, "fifteenDigest": digest,
      "intentPolicy": ["rule": try JSONSerialization.jsonObject(with: JSONEncoder().encode(plan.rule)), "digest": plan.digest, "limit": 1] as [String:Any],
      "reviewSha256": DemoSessionStatus.FifteenReview.dynamic.rawValue,
      "fifteenScanned": 32, "fifteenEligible": 3, "fifteenRows": [
        ["instId":"BTC-USDT-SWAP", "phase":"ready", "side":"short", "action":"enter",
         "probabilityUp":"0.4", "expectedReturnBps":"-2.5"],
        ["instId":"ETH-USDT-SWAP", "phase":"gap"], ["instId":"SOL-USDT-SWAP", "phase":"queued"]]]
    let scan = try status(snapshot)
    XCTAssertEqual(scan.filteredFifteen(.short, search:" btc ").first?.label, "做空候选")
    XCTAssertEqual(scan.filteredFifteen(.gap).map { $0.instId }, ["ETH-USDT-SWAP"])
    XCTAssertTrue(scan.filteredFifteen(.flat).isEmpty)
    snapshot["fifteenLoaded"] = 2
    snapshot["fifteenWarm"] = 2
    snapshot["fifteenReused"] = 1
    snapshot["fifteenDeferred"] = 1
    snapshot["fifteenRows"] = [
      ["instId":"BTC-USDT-SWAP", "phase":"ready"],
      ["instId":"ETH-USDT-SWAP", "phase":"loading", "warm":true],
      ["instId":"SOL-USDT-SWAP", "phase":"queued", "deferred":true]]
    let pending = try status(snapshot)
    XCTAssertEqual(pending.fifteenRows?.map { $0.label }, ["输入就绪", "等待末段", "下轮续读"])
    XCTAssertTrue(pending.filteredFifteen(.gap).isEmpty)
    snapshot["fifteenDeferred"] = 2
    XCTAssertThrowsError(try status(snapshot))
    snapshot["fifteenDeferred"] = 1
    snapshot["reviewSha256"] = DemoSessionStatus.dynamicReview
    XCTAssertThrowsError(try status(snapshot))
  }

  func testShanghaiDisplaysExactMillisecondsAndMarksMissingTimes() {
    XCTAssertEqual(DemoSessionStatus.eventTime(time + 123), "2027-01-15 16:00:00.123 北京时间")
    XCTAssertEqual(DemoSessionStatus.eventTime(time + 1), "2027-01-15 16:00:00.001 北京时间")
    XCTAssertEqual(DemoSessionStatus.eventTime(0), "时间待核实")
    XCTAssertEqual(DemoSessionStatus.eventTime(.max), "时间待核实")
  }

  func testShanghaiYearBoundaryAndDailyAnchor() {
    XCTAssertEqual(ShanghaiClock.instant("2026-12-31T16:00:00Z"), "2027-01-01 00:00:00")
    XCTAssertEqual(ShanghaiClock.instant("2026-12-31T00:00:00.123Z"), "2026-12-31 08:00:00")
    XCTAssertEqual(ShanghaiClock.instant("2027-01-01T00:00:00+08:00"), "2027-01-01 00:00:00")
    XCTAssertEqual(ShanghaiClock.event(1_798_732_800_001), "2027-01-01 00:00:00.001")
  }

  func testInstalledStrategyStartsDespiteDirectoryState() throws {
    let revision = String(repeating: "b", count: 32)
    let account: [String: Any] = ["source": "okx_demo", "equity": "1000", "available": "1000",
      "upl": "0", "openOrders": 0, "stops": 0, "positions": []]
    let fields: [String: Any] = ["account": account, "canObserve": true, "canFifteen": true,
      "model": NSNull(), "sessionId": "monitor", "pending": false, "hasPosition": false,
      "orderAccess": false, "environment": "demo", "revision": revision, "lastAccountAt": time,
      "threeContract": DemoSessionStatus.exploreContract]
    let monitor = try status(fields)
    let pin = String(repeating: "a", count: 64)
    let choice = ModuleChoice(module: pin, policy: pin, engine: "directional.v1", grant: pin,
      protocol: "1.0.0", budget: "strategy.default")
    let option = DemoModules.Option(label: "example 0.1.1", choice: choice, limit: 5, bps: 400, cash: true)
    let installed = DemoModules(selectionIssue: nil, generation: 1, active: pin, prior: "", canRollback: true,
      options: [option])
    var form = DemoSessionControls()
    form.receive(monitor, at: time)
    form.mode = .pair
    form.pairSelection = FlowCheck(version: "0.2.2", commit: String(pin.prefix(40)),
      strategy: "pair-net 0.1.0", manifest: pin, operators: true)
    let install = form.moduleCatalog.begin(revision: revision, changingSelection: true)
    XCTAssertFalse(form.allows(.three, at: time, modelReady: false))
    form.finishModules(install, result: .success(installed))
    XCTAssertEqual(form.moduleOption, option)
    let model = form.pairSelection
    form = DemoSessionControls()
    form.receive(monitor, at: time)
    form.mode = .pair
    form.pairSelection = model
    XCTAssertNil(form.selectedPair)
    let restore = form.moduleCatalog.begin(revision: revision)
    form.finishModules(restore, result: .success(installed))
    XCTAssertEqual(form.selectedPair?.module, choice)
    XCTAssertFalse(form.moduleCash)
    var revoked = form
    let reload = revoked.moduleCatalog.begin(revision: revision)
    let missing = DemoModules(selectionIssue: nil, generation: 1, active: pin, prior: "",
      canRollback: true, options: [])
    revoked.finishModules(reload, result: .success(missing))
    XCTAssertNil(revoked.selectedPair)
    XCTAssertFalse(revoked.allows(.three, at: time, modelReady: false))
    let rollback = revoked.moduleCatalog.begin(revision: revision, changingSelection: true)
    let original = DemoModules(selectionIssue: nil, generation: 2, active: "", prior: pin,
      canRollback: true, options: [option])
    revoked.finishModules(rollback, result: .success(original))
    XCTAssertEqual(revoked.selectedPair?.strategy, "pair-net 0.1.0")
    form.pairSeats = 1
    let current = try status(fields.merging(["revision": String(repeating: "c", count: 32)]) { _, new in new })
    form.receive(current, at: time)
    XCTAssertNotNil(form.moduleCatalog.issue(at: current.revision))
    XCTAssertTrue(form.allows(.three, at: time, modelReady: false))
    let refresh = form.moduleCatalog.begin(revision: current.revision)
    XCTAssertTrue(form.canChooseModuleCash)
    XCTAssertTrue(form.allows(.three, at: time, modelReady: false))
    form.finishModules(refresh, result: .failure(ClientError.timeout))
    XCTAssertTrue(form.canChooseModuleCash)
    for cash in [false, true] {
      var controls = form
      controls.moduleCash = cash
      controls.prepare(.three, at: time, modelReady: false)
      let proposal = try XCTUnwrap(controls.confirming)
      let request = try XCTUnwrap(controls.confirm(proposal, at: time, modelReady: false))
      let data = try request.encode(revision: current.revision)
      let body = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
      let picked = try XCTUnwrap(body["moduleChoice"] as? [String: String])
      XCTAssertEqual(body["op"] as? String, "demoPair")
      XCTAssertEqual(picked["module"], pin)
      XCTAssertEqual(picked["budget"], cash ? DemoSessionStatus.cashContract : choice.budget)
      XCTAssertFalse(controls.allows(.three, at: time, modelReady: false))
    }
    XCTAssertFalse(form.allows(.three, at: time + 20_000, modelReady: false))
    form.receive(try status(fields.merging(["pending": true]) { _, new in new }), at: time)
    XCTAssertFalse(form.allows(.three, at: time, modelReady: false))
  }

  private func status(_ changes: [String: Any] = [:]) throws -> DemoSessionStatus {
    let values: [String: Any] = [
      "source": "okx_demo", "state": "paused", "configured": true, "verified": true,
      "verifiedAt": time, "observedAt": time, "canStart": true, "model": "ProvMO 0.1",
    ]
    let data = try JSONSerialization.data(withJSONObject: values.merging(changes) { _, new in new })
    return try JSONDecoder().decode(DemoSessionStatus.self, from: data).checked()
  }

  func testResidentIsReadOnlyAndOutcomeCountsAreBounded() throws {
    let digest = String(repeating: "a", count: 64)
    var data: [String: Any] = ["digest": digest, "phase": "loading", "eligible": 8, "warm": 6, "ready": 3]
    XCTAssertEqual(try status(["resident":data]).resident?.message, "正在预热行情")
    data["warm"] = 9
    XCTAssertThrowsError(try status(["resident":data]))
    var outcome: [String:Any] = [
      "target":1796084100000, "predicted":8, "entered":2, "signal":3, "tail":2,
      "unverified":1, "other":0, "checked":1, "rejected":1, "price":1, "rechecking":1,
      "lastSymbol":"SOL-USDT-SWAP"]
    var snapshot: [String:Any] = [
      "model":DemoSessionStatus.fifteenName, "horizonSeconds":900, "threeMinute":true,
      "threeContract":DemoSessionStatus.exploreContract, "environment":"demo",
      "orderAccess":false, "fifteenDigest":digest, "fifteenOutcome":outcome]
    XCTAssertEqual(try status(snapshot).fifteenOutcome?.predicted, 8)
    outcome["price"] = 3
    snapshot["fifteenOutcome"] = outcome
    XCTAssertThrowsError(try status(snapshot))
  }

  func testAssessmentPreservesRealHorizon() throws {
    XCTAssertEqual(DemoSessionStatus.beijingTime(time), "01-15 16:00:00")
    var point: [String: Any] = [
      "model": "ProvMO 0.1", "assessedAt": time, "nextAt": time + 180000,
      "cadenceMs": 180000, "barMs": 3600000, "inputCount": 25, "horizonMs": 86400000,
      "trainingEligible": false, "generatedAt": time, "probabilityUp": "0.51234",
      "inputEndExclusive": time, "targetStart": time + 3600000,
      "targetEnd": time + 90000000, "status": "shadow",
    ]
    let snapshot = try status(["experiment": true, "assessment": point])
    XCTAssertTrue(snapshot.assessment?.signal?.contains("24 小时") == true)
    XCTAssertNil(snapshot.signalDirection)
    point["horizonMs"] = 180000
    XCTAssertThrowsError(try status(["experiment": true, "assessment": point]))
  }

  func testAccountOriginAndRevisionAreBoundToFreshConsent() throws {
    let revision = String(repeating: "c", count: 32)
    let funds: [String: Any] = [
      "source": "okx_demo", "equity": "10000.30", "available": "8400", "upl": "-0.16",
      "openOrders": 0, "stops": 0,
    ]
    let value: [String: Any] = [
      "account": funds, "lastAccountAt": time, "orderAccess": false, "revision": revision,
      "sessionId": "test-only",
    ]
    let observed = try status(value)
    XCTAssertEqual(observed.account?.upl, "-0.16")
    for changes: [String: Any] in [
      ["source": "local"], ["source": "fixture"], ["lastAccountAt": 0],
      ["revision": "broken"], ["orderAccess": true],
      ["account": funds.merging(["upl": "NaN"]) { _, new in new }],
      ["account": funds.merging(["openOrders": -1]) { _, new in new }],
    ] {
      XCTAssertThrowsError(try status(value.merging(changes) { _, new in new }))
    }
    var controls = DemoSessionControls()
    controls.selected = true
    controls.receive(observed, at: time)
    controls.prepare(.start, at: time, modelReady: true)
    let consent = try XCTUnwrap(controls.confirming)
    let next = value.merging(["revision": String(repeating: "a", count: 32)]) { _, new in new }
    controls.receive(try status(next), at: time)
    XCTAssertNil(controls.confirm(consent, at: time, modelReady: true))
    let body = try DemoSessionRequest.start.encode(revision: revision)
    let object = try JSONSerialization.jsonObject(with: body) as? [String: Any]
    XCTAssertEqual(object?["revision"] as? String, revision)
    XCTAssertNil(object?["orderAccess"])
  }

  func testOldSnapshotDoesNotUnlockDemoOrOverrideOfflineRestrictions() throws {
    let archive = try Snapshot.archived()
    XCTAssertNil(archive.demo)
    XCTAssertFalse(archive.orderAccess)
    var controls = DemoSessionControls()
    controls.receive(archive.demo, at: time)
    XCTAssertNil(controls.current(at: time))
    XCTAssertFalse(controls.allows(.start, at: time, modelReady: true))
    for changes: [String: Any] in [
      ["source": "live"], ["environment": "live"], ["state": "other"],
      ["model": "research-candidate"],
      ["configured": false], ["verified": false], ["verifiedAt": 0],
      ["state": "running"], ["sessionId": "untrusted/value"],
    ] {
      XCTAssertThrowsError(try status(changes))
    }
  }

  func testStartRequiresOfficialSourceCurrentStateChoiceAndOneTimeConsent() throws {
    var controls = DemoSessionControls()
    controls.receive(try status(), at: time)
    controls.prepare(.start, at: time, modelReady: true)
    XCTAssertNil(controls.confirming)
    controls.selected = true
    XCTAssertFalse(controls.allows(.start, at: time, modelReady: false))
    XCTAssertFalse(controls.allows(.start, at: time - 1, modelReady: true))
    XCTAssertFalse(controls.allows(.start, at: time + 20_000, modelReady: true))
    for changes: [String: Any] in [
      ["source": "fixture"], ["source": "local"], ["canStart": false],
      ["kind": "environment"], ["code": "50101"],
    ] {
      controls.receive(try status(changes), at: time)
      controls.prepare(.start, at: time, modelReady: true)
      XCTAssertNil(controls.confirming)
    }
    controls.receive(try status(), at: time)
    controls.prepare(.start, at: time, modelReady: true)
    let consent = try XCTUnwrap(controls.confirming)
    // SwiftUI 收起确认框时可在执行按钮回调前先写 nil。
    controls.confirming = nil
    let once = try XCTUnwrap(controls.confirm(consent, at: time, modelReady: true))
    guard case .start = once else { return XCTFail("未取得开始会话动作") }
    XCTAssertNil(controls.confirm(consent, at: time, modelReady: true))
  }

  func testDisconnectCancelTimeoutAndReverificationInvalidateApproval() throws {
    var controls = DemoSessionControls()
    controls.selected = true
    let ready = try status()
    controls.receive(ready, at: time)
    controls.prepare(.start, at: time, modelReady: true)
    var proposal = try XCTUnwrap(controls.confirming)
    controls.cancel()
    XCTAssertNil(controls.confirm(proposal, at: time, modelReady: true))
    controls.prepare(.start, at: time, modelReady: true)
    proposal = try XCTUnwrap(controls.confirming)
    controls.receive(ready, at: time + 60_000)
    XCTAssertNil(controls.confirm(proposal, at: time + 60_000, modelReady: true))
    controls.prepare(.start, at: time + 60_000, modelReady: true)
    proposal = try XCTUnwrap(controls.confirming)
    controls.receive(try status(["verifiedAt": time + 60_000]), at: time + 60_000)
    XCTAssertNil(controls.confirm(proposal, at: time + 60_000, modelReady: true))
    controls.configuring = true
    controls.prepare(.start, at: time + 60_000, modelReady: true)
    proposal = try XCTUnwrap(controls.confirming)
    controls.receive(nil, at: 0)
    XCTAssertFalse(controls.configuring)
    XCTAssertFalse(controls.selected)
    XCTAssertNil(controls.confirm(proposal, at: time + 60_000, modelReady: true))
    XCTAssertNil(controls.confirming)
  }

  func testRunningAndPausedSessionsKeepCredentialsAndUnsettledState() throws {
    var controls = DemoSessionControls()
    let active = try status(["state": "running", "sessionId": "active-1", "canStart": false])
    controls.receive(active, at: time)
    XCTAssertTrue(active.canPause)
    XCTAssertFalse(active.canEdit)
    XCTAssertFalse(active.canVerify)
    XCTAssertFalse(controls.allows(.delete, at: time, modelReady: true))
    controls.prepare(.end, at: time, modelReady: false)
    let proposal = try XCTUnwrap(controls.confirming)
    let paused = try status(["sessionId": "active-1"])
    controls.receive(paused, at: time)
    XCTAssertFalse(paused.canEdit)
    XCTAssertFalse(paused.canPause)
    XCTAssertTrue(paused.canEnd)
    XCTAssertNil(controls.confirm(proposal, at: time, modelReady: true))
    controls.receive(try status(["state": "ended"]), at: time)
    XCTAssertTrue(controls.allows(.delete, at: time, modelReady: false))
  }

  func testResearchRecoveryAndUnsettledStatesCannotMasqueradeAsTrading() throws {
    var controls = DemoSessionControls()
    controls.selected = true
    let initial = try status([
      "configured": NSNull(), "canStart": NSNull(), "source": "local", "verified": false,
      "verifiedAt": NSNull(), "model": NSNull(), "pending": false, "hasPosition": false,
    ])
    controls.receive(initial, at: time)
    XCTAssertFalse(initial.canEdit)
    XCTAssertFalse(controls.allows(.start, at: time, modelReady: true))
    for phase in ["research_only", "recovering"] {
      let value = try status(["state": phase, "sessionId": "session", "canStart": false])
      controls.receive(value, at: time)
      XCTAssertTrue(value.canPause)
      XCTAssertFalse(value.canEdit)
      XCTAssertFalse(value.canVerify)
      XCTAssertFalse(controls.allows(.start, at: time, modelReady: true))
      XCTAssertEqual(value.canEnd, phase == "research_only")
    }
    let research: [String: Any] = [
      "state": "blocked", "reason": "historical", "canStart": false, "sessionId": "readonly",
      "decisions": [["result": "research_only", "reason": "historical"]],
    ]
    let readOnly = try status(research)
    XCTAssertTrue(readOnly.researchOnly && readOnly.canPause)
    let laterFault = try status(research.merging(["reason": "new issue"]) { _, new in new })
    XCTAssertFalse(laterFault.researchOnly)
    for field in ["pending", "hasPosition"] {
      let value = try status(["state": "paused", "sessionId": "session", field: true])
      controls.receive(value, at: time)
      XCTAssertFalse(value.canEdit)
      for action: DemoSessionControls.Action in [.start, .end, .delete] {
        XCTAssertFalse(controls.allows(action, at: time, modelReady: true))
      }
    }
    let fixture = try status(["source": "fixture", "model": "测试夹具", "sessionId": "mock"])
    XCTAssertFalse(fixture.canEdit || fixture.canVerify || fixture.canPause || fixture.canEnd)
  }

  func testDashboardAndFinishPreserveOutstandingObservation() throws {
    let funds: [String: Any] = [
      "source": "okx_demo", "equity": "9970.90", "available": "9500", "upl": "-2.1",
      "openOrders": 1, "stops": 0,
      "positions": [
        ["instId": "BTC-USDT-SWAP", "pos": "1", "upl": "0.2"],
        ["instId": "ETH-USDT-SWAP", "pos": "-3", "upl": "-2.3"],
      ],
    ]
    let common: [String: Any] = [
      "account": funds, "lastAccountAt": time, "sessionId": "test", "orderAccess": false,
      "hasPosition": true, "pending": true, "canStart": false, "model": NSNull(),
    ]
    func view(_ changes: [String: Any]) throws -> DemoSessionStatus {
      try status(common.merging(changes) { _, new in new })
    }
    var controls = DemoSessionControls()
    let ready = try view(["canObserve": true])
    controls.receive(ready, at: time)
    XCTAssertFalse(controls.allows(.start, at: time, modelReady: true))
    controls.prepare(.monitor, at: time, modelReady: false)
    let approval = try XCTUnwrap(controls.confirming)
    guard case .monitor = controls.confirm(approval, at: time, modelReady: false) else {
      return XCTFail("缺少已确认的观察请求")
    }
    XCTAssertNil(controls.confirm(approval, at: time, modelReady: false))
    let points: [[String: Any]] = [
      ["at": time - 50_000, "equity": "10000"], ["at": time - 49_000, "equity": "9990"],
      ["at": time, "equity": "9970.90"],
    ]
    let active = try view([
      "state": "observing", "startedAt": time - 50_000, "series": points,
      "change": ["since": time - 50_000, "amount": "-29.10", "percent": "-0.291000"]
        as [String: Any],
    ])
    XCTAssertEqual(active.trend.map(\.segment), [0, 0, 1])
    XCTAssertEqual(active.account?.positions?.last?.pos, "-3")
    XCTAssertEqual(active.change?.percent, "-0.291000")
    XCTAssertNil(active.bills)
    XCTAssertTrue(active.canEnd && active.canPause)
    XCTAssertThrowsError(try view(["series": points.reversed().map { $0 }]))
    XCTAssertThrowsError(
      try view([
        "bills": [
          "source": "fixture", "through": time, "funding": "0", "transfers": "0",
          "tradingFees": "0",
        ] as [String: Any]
      ]))
    let finishing = try view(["state": "finishing", "finishing": true])
    XCTAssertTrue(finishing.unresolved)
    XCTAssertFalse(
      finishing.canEdit || finishing.canEnd || finishing.canPause || finishing.canVerify)
    XCTAssertEqual(finishing.title, "收尾中")
  }

  func testOnlyConfigureCanContainPrivateFieldsAndEveryCommandFitsLocalTransport() throws {
    var input = DemoSessionInput()
    XCTAssertThrowsError(try DemoSessionRequest.configure(input).encode())
    input.uid = "42"
    input.key = String(repeating: "/", count: 512)
    input.secret = String(repeating: "\\", count: 512)
    input.passphrase = String(repeating: "\"", count: 512)
    input.acknowledged = true
    let requests: [(DemoSessionRequest, String, Set<String>)] = [
      (.configure(input), "demoConfigure", ["uid", "key", "secret", "passphrase", "confirmed"]),
      (.verify, "demoVerify", []), (.delete, "demoDelete", ["confirmed"]),
      (.start, "demoStart", ["model", "confirmed"]), (.pause, "demoPause", []),
      (.monitor, "demoMonitor", ["confirmed"]),
      (.end, "demoEnd", ["confirmed"]),
    ]
    for (command, op, fields) in requests {
      let data = try command.encode()
      XCTAssertLessThan(data.count, 8192)
      XCTAssertEqual(data.last, 10)
      let values = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
      XCTAssertEqual(Set(values.keys), fields.union(["op"]))
      XCTAssertEqual(values["op"] as? String, op)
      if fields.contains("confirmed") { XCTAssertEqual(values["confirmed"] as? Bool, true) }
      if fields.contains("model") { XCTAssertEqual(values["model"] as? String, "ProvMO 0.1") }
    }
  }

  func testRejectionsOnlyProvideLocalRemediation() async throws {
    for (kind, code, expected) in [
      ("", "50101", DemoSessionFault.environment), ("", "50110", .network),
      ("", "50105", .passphrase), ("", "50102", .clock), ("permission", "", .permissions),
      ("", "50011", .limited), ("", "50004", .timeout), ("timeout", "", .timeout),
      ("account_uid", "", .accountUID),
      ("account_type", "", .accountType),
      ("account_mode", "", .accountMode),
      ("position_mode", "", .positionMode),
      ("auto_loan", "", .autoLoan),
      ("copy_role", "", .copyRole),
      ("asset_currency", "", .assetCurrency),
      ("asset_time", "", .assetTime),
      ("asset_debt", "", .assetDebt),
      ("asset_busy", "", .assetBusy),
      ("asset_unverified", "", .assetUnverified),
      ("usdt_missing", "", .usdtMissing),
      ("usdt_equity", "", .usdtEquity),
      ("usdt_available", "", .usdtAvailable),
      ("balance", "", .balanceData),
      ("keychain", "", .keychain), ("account", "", .identity), ("unexpected", "", .unknown),
    ] {
      do {
        try await DemoSessionRequest.verify.send { _ in
          let result: [String: Any] = [
            "ok": false, "kind": kind, "code": code, "message": "fixture-private",
          ]
          return try JSONSerialization.data(withJSONObject: result)
        }
        XCTFail("模拟盘拒绝被误判成成功")
      } catch let issue as DemoSessionFault {
        XCTAssertEqual(issue, expected)
        XCTAssertFalse(issue.guidance.contains("fixture-private"))
      }
    }
  }
}

extension DemoSessionTests {
  func testIndependentThreeMinuteConsentAndClock() throws {
    let rev = String(repeating: "d", count: 32)
    let funds: [String: Any] = [
      "source": "okx_demo", "equity": "100", "available": "100", "upl": "0",
      "openOrders": 0, "stops": 0, "positions": [],
    ]
    var values: [String: Any] = [
      "threeContract": DemoSessionStatus.exploreContract, "canThree": true,
      "sessionId": "demo", "revision": rev, "pending": false, "hasPosition": false,
      "orderAccess": false, "environment": "demo", "account": funds, "lastAccountAt": time,
    ]
    for offset in [4276, -4276] {
      let adjusted = try status(values.merging([
        "serverOffsetMs": offset, "clockUncertaintyMs": 375, "lastAccountAt": time + offset
      ]) { _, value in value })
      XCTAssertTrue(adjusted.permitsThree(at: time))
      XCTAssertFalse(adjusted.permitsThree(at: time - 1))
      XCTAssertFalse(adjusted.permitsThree(at: time + 20_000))
    }
    var controls = DemoSessionControls()
    controls.receive(try status(values), at: time)
    XCTAssertFalse(controls.allows(.three, at: time, modelReady: true))
    controls.mode = .three
    controls.prepare(.three, at: time, modelReady: false)
    let rolling = try XCTUnwrap(controls.confirming)
    XCTAssertTrue(rolling.rolling)
    XCTAssertTrue(rolling.costAware)
    XCTAssertFalse(rolling.strictCost)
    XCTAssertEqual(DemoSessionStatus.dynamicReview, "034880c415fc37fa950060d6fc6351e57dc21aa6c1e8d91fcb2190810e2cdf44")
    let oldTrial = DemoSessionRequest.configuredThree(nil, 0, true, false, true, false, previousTrial: true)
    let oldData = try oldTrial.encode(revision: rev)
    let oldBody = try XCTUnwrap(JSONSerialization.jsonObject(with: oldData) as? [String: Any])
    XCTAssertEqual(oldBody["reviewSha256"] as? String, DemoSessionStatus.trialReview)
    XCTAssertEqual(DemoSessionStatus.trialReview, "d3a19c2cb31e04d83ece3067ec8e091bd8b59f92c0978ac942d8675ad4716897")
    var strict = controls
    strict.strictCost = true
    XCTAssertNil(strict.confirm(rolling, at: time, modelReady: false))
    strict.prepare(.three, at: time, modelReady: false)
    let strictChoice = try XCTUnwrap(strict.confirming)
    let strictRequest = try XCTUnwrap(strict.confirm(strictChoice, at: time, modelReady: false))
    let strictData = try strictRequest.encode(revision: rev)
    let strictBody = try XCTUnwrap(JSONSerialization.jsonObject(with: strictData) as? [String: Any])
    XCTAssertEqual(strictBody["reviewSha256"] as? String, DemoSessionStatus.reviewContract)
    var legacy = controls
    legacy.costAware = false
    XCTAssertNil(legacy.confirm(rolling, at: time, modelReady: false))
    legacy.prepare(.three, at: time, modelReady: false)
    let consentV1 = try XCTUnwrap(legacy.confirming)
    let requestV1 = try XCTUnwrap(legacy.confirm(consentV1, at: time, modelReady: false))
    let v1 = try XCTUnwrap(JSONSerialization.jsonObject(with: requestV1.encode(revision: rev)) as? [String: Any])
    XCTAssertEqual(v1["reviewSha256"] as? String, DemoSessionStatus.legacyReview)
    XCTAssertNotEqual(DemoSessionStatus.legacyReview, DemoSessionStatus.reviewContract)
    XCTAssertEqual(DemoSessionStatus.reviewContract, "47efb2cdd4f22ac95c3d7d443b6b07fb52c2e1b9704417eebe4f5355585032e9")
    var fixed = controls
    fixed.rolling = false
    XCTAssertNil(fixed.confirm(rolling, at: time, modelReady: false))
    let continual = try XCTUnwrap(controls.confirm(rolling, at: time, modelReady: false))
    let options = try XCTUnwrap(JSONSerialization.jsonObject(with: continual.encode(revision: rev)) as? [String: Any])
    XCTAssertEqual(options["reviewSha256"] as? String, DemoSessionStatus.dynamicReview)
    controls = fixed
    var sizing = controls
    sizing.notionalPercent = 15
    sizing.prepare(.three, at: time, modelReady: false)
    let stale = try XCTUnwrap(sizing.confirming)
    sizing.notionalPercent = 10
    XCTAssertNil(sizing.confirm(stale, at: time, modelReady: false))
    sizing.prepare(.three, at: time, modelReady: false)
    let consent = try XCTUnwrap(sizing.confirming)
    XCTAssertTrue(consent.budget.contains("10%"))
    let sized = try XCTUnwrap(sizing.confirm(consent, at: time, modelReady: false))
    let fields = try XCTUnwrap(JSONSerialization.jsonObject(with: sized.encode(revision: rev)) as? [String: Any])
    XCTAssertEqual(fields["notionalPercent"] as? Int, 10)
    XCTAssertEqual(fields["sizingSha256"] as? String, DemoSessionStatus.sizingContract)
    sizing = controls
    sizing.notionalPercent = DemoSessionStatus.fullBudgetChoice
    sizing.prepare(.three, at: time, modelReady: false)
    let full = try XCTUnwrap(sizing.confirming)
    XCTAssertTrue(full.budget.contains("满仓探索"))
    let cash = try XCTUnwrap(sizing.confirm(full, at: time, modelReady: false))
    let envelope = try XCTUnwrap(JSONSerialization.jsonObject(with: cash.encode(revision: rev)) as? [String: Any])
    XCTAssertNil(envelope["notionalPercent"])
    XCTAssertEqual(envelope["fullBudget"] as? Bool, true)
    XCTAssertEqual(envelope["sizingSha256"] as? String, DemoSessionStatus.cashContract)
    XCTAssertThrowsError(try DemoSessionRequest.sized(nil, 26).encode(revision: rev))
    XCTAssertFalse(controls.allows(.three, at: time + 20_000, modelReady: true))
    controls.prepare(.three, at: time, modelReady: false)
    let proposal = try XCTUnwrap(controls.confirming)
    let request = try XCTUnwrap(controls.confirm(proposal, at: time, modelReady: false))
    let body = try XCTUnwrap(JSONSerialization.jsonObject(with: request.encode(revision: rev)) as? [String: Any])
    XCTAssertEqual(body["contract"] as? String, DemoSessionStatus.exploreContract)
    XCTAssertEqual(body["op"] as? String, "demoThree")
    XCTAssertNil(controls.confirm(proposal, at: time, modelReady: false))
    values["state"] = "running"
    values["canStart"] = false
    values["canThree"] = false
    values["threeMinute"] = true
    values["model"] = DemoSessionStatus.threeName
    values["nextThreeAt"] = time + 180000
    values["threePoints"] = ["BTC-USDT-SWAP", "ETH-USDT-SWAP"].map { symbol -> [String: Any] in
      ["instId": symbol, "assessedAt": time, "nextAt": time + 180000,
       "targetStart": time, "targetEnd": time + 180000, "generatedAt": time + 8,
       "receivedAt": time + 5, "probabilityUp": "0.56", "expectedReturnBps": "0.42", "side": "long"]
    }
    let running = try status(values)
    XCTAssertTrue(running.threePoints?.first?.signal.contains("做多") == true)
    XCTAssertTrue(running.canPause && running.canEnd)
    var scan = ["scanAt":time, "scanTotal":39, "scanUnsupported":1, "scanEligible":35,
      "scanVisited":10, "scanPredicted":8, "scanRemaining":25, "scanRefused":1,
      "scanQuoteExcluded":2, "scanReused":1]
    values["threeScan"] = scan
    var alt: [String: Any] = ["instId": "SOL-USDT-SWAP", "assessedAt": time+3, "nextAt":time+180003,
      "targetStart": time, "targetEnd": time+180000, "generatedAt": time+8, "receivedAt": time+5,
      "probabilityUp":"0.40", "expectedReturnBps":"-0.2", "side":"short",
      "reason":"单侧费率超过五基点，未提交。"]
    values["threePoints"] = [alt]
    XCTAssertThrowsError(try status(values))
    alt["modelDomain"] = "unverified_extrapolation"
    values["threePoints"] = [alt]
    values["orders"] = [["instId":"SOL-USDT-SWAP", "at":time, "state":"filled",
      "reduceOnly":true,"side":"buy","accFillSz":"1","sz":"1"]]
    var expanded = values
    var long = alt
    long["instId"] = "XRP-USDT-SWAP"
    long["side"] = "long"
    long["probabilityUp"] = "0.60"
    long["expectedReturnBps"] = "0.2"
    var previous = alt
    previous["instId"] = "OP-USDT-SWAP"
    previous["reused"] = true
    let missing: [String: Any] = ["instId":"DOT-USDT-SWAP", "modelDomain":"unverified_extrapolation",
      "assessedAt":time, "nextAt": time+180000, "gapReason":"unconfirmed"]
    expanded["scanRows"] = [alt, long, previous, missing]
    expanded["scanQueued"] = ["BTC-USDT-SWAP"]
    expanded["scanWaiting"] = ["XRP-USDT-SWAP"]
    let workspace = try status(expanded)
    XCTAssertEqual(workspace.filteredSignals(.all).count, 4)
    XCTAssertEqual(workspace.filteredSignals(.long, search: " xrp ").count, 1)
    XCTAssertEqual(workspace.filteredSignals(.short).count, 1)
    XCTAssertEqual(workspace.filteredSignals(.flat).count, 0)
    XCTAssertEqual(workspace.filteredSignals(.gap).first?.instId, "DOT-USDT-SWAP")
    XCTAssertEqual(workspace.filteredSignals(.reused).first?.instId, "OP-USDT-SWAP")
    XCTAssertEqual(workspace.scanQueueLabel, "待扫描")
    expanded["scanQueued"] = ["SOL-USDT-SWAP"]
    XCTAssertThrowsError(try status(expanded))
    expanded["scanQueued"] = ["BTC-USDT-SWAP"]
    expanded["scanRows"] = [alt, alt]
    XCTAssertThrowsError(try status(expanded))
    let scanView = try status(values)
    XCTAssertEqual(scanView.filteredSignals(.short).count, 1)
    XCTAssertEqual(scanView.threeScan?.gaps, 1)
    XCTAssertTrue(scanView.threeScan?.progress.contains("待扫描 25") == true)
    XCTAssertTrue(scanView.threePoints?.first?.signal.contains("未验证外推 做空") == true)
    XCTAssertTrue(scanView.threePoints?.first?.explanation?.contains("费率") == true)
    XCTAssertTrue(scanView.recentOrder?.contains("只减仓 · 已成交") == true)
    scan["scanRemaining"] = 27
    values["threeScan"] = scan
    XCTAssertThrowsError(try status(values))
    values["threeScan"] = nil
    values["threeContract"] = DemoSessionStatus.oldExploreContract
    XCTAssertThrowsError(try status(values))
    values["threeContract"] = DemoSessionStatus.experimentContract
    XCTAssertThrowsError(try status(values))
  }
}

extension DemoSessionTests {
  func testMixedPortfolioAndExitOnlyRecovery() throws {
    let legs: [[String: Any]] = ["BTC-USDT-SWAP", "ETH-USDT-SWAP"].map { name in
      ["instId": name, "direction": name.hasPrefix("BTC") ? "long" : "short", "covered": true,
       "reducing": false, "report": "canceled", "filled": "1", "quantity": "2",
       "normalPx": "100", "backupPx": "98", "exitAt": time + 180000, "reservedMargin":"1.5",
       "riskNormal":"0.1", "riskBackup":"0.2", "gross":"3", "notional":"1.5", "margin":"0.75"]
    }
    var book: [String: Any] = ["limit":3, "verified":true, "items":legs, "riskNormal":"0.2",
      "riskBackup":"0.4", "gross":"6", "reservedMargin":"3", "grossLimit":"25",
      "normalLimit":"2.5", "backupLimit":"5"]
    let account: [String: Any] = ["source":"okx_demo", "equity":"100", "available":"98.5",
      "upl":"0", "openOrders":0, "stops":2, "positions":[
        ["instId":"BTC-USDT-SWAP","pos":"1","upl":"1"], ["instId":"ETH-USDT-SWAP","pos":"-1","upl":"-1"]]]
    var scan: [String: Any] = ["scanAt":time, "scanTotal":158, "scanUnsupported":0,
      "scanEligible":49, "scanVisited":49, "scanPredicted":6, "scanRemaining":0, "scanRefused":0,
      "scanQuoteExcluded":37, "scanReused":0, "scanGaps":["zero_volume":43]]
    var values: [String: Any] = [
      "threeContract": DemoSessionStatus.exploreContract, "canThree":true, "startedAt":time,
      "model": DemoSessionStatus.threeName, "environment":"demo", "orderAccess":false,
      "sessionId":"demo", "revision":String(repeating:"d",count:32), "pending":false,
      "hasPosition":true, "resumeExits":true, "threeMinute":true, "portfolio":book,
      "account":account, "lastAccountAt":time, "canStart":false, "threeScan":scan, "nextThreeAt":time+180000]
    var withPool = values
    withPool["fullBudget"] = true
    withPool["sizingSha256"] = DemoSessionStatus.cashContract
    withPool["notionalPercent"] = 0
    var pool = book
    pool["cashPool"] = "100"
    var cashLegs = legs
    cashLegs[0]["plannedMargin"] = "1.5"
    cashLegs[0]["leverage"] = 2
    cashLegs[0]["plannedNotional"] = "3"
    cashLegs[0]["targetQty"] = "8"
    cashLegs[0]["plannedQty"] = "2"
    cashLegs[0]["sizeReason"] = "exposure"
    pool["items"] = cashLegs
    pool["cashReserve"] = "0.024"
    pool["cashRemaining"] = "96.982"
    pool["usedMargin"] = "1.5"
    pool["exitReserve"] = "0.018"
    withPool["portfolio"] = pool
    withPool["publicFilters"] = ["LIT-USDT-SWAP":"public_face", "MET-USDT-SWAP":"public_missing"]
    var filtered = scan
    filtered["scanPublicExcluded"] = 2
    withPool["threeScan"] = filtered
    let cash = try status(withPool)
    XCTAssertTrue(cash.publicDetails.joined().contains("面值不符 · LIT"))
    XCTAssertEqual(cash.threeScan?.excluded, 70)
    XCTAssertEqual(cash.budgetChoice, DemoSessionStatus.fullBudgetChoice)
    XCTAssertTrue(cash.targetSummary(cash.budgetChoice,slots:5).contains("20.00"))
    XCTAssertTrue(cash.portfolio?.items.first?.sizing?.contains("保证金 1.50") == true)
    XCTAssertTrue(cash.portfolio?.cashDetail?.contains("费用与滑点预留 0.024") == true)
    XCTAssertTrue(cash.portfolio?.cashDetail?.contains("已占保证金 1.5") == true)
    XCTAssertNil(cash.portfolio?.budgetMessage)
    pool["budgetState"] = "drift"
    pool["grossExcess"] = "1.234566"
    withPool["portfolio"] = pool
    let drift = try XCTUnwrap(try status(withPool).portfolio)
    XCTAssertTrue(drift.verified)
    XCTAssertFalse(drift.urgentBudget)
    XCTAssertTrue(drift.budgetMessage?.contains("1.2346 USDT") == true)
    for code in ["gross_cap","risk_cap","available","margin_cap"] {
      pool["budgetState"] = code
      withPool["portfolio"] = pool
      let risk = try XCTUnwrap(try status(withPool).portfolio)
      XCTAssertTrue(risk.urgentBudget)
      XCTAssertNotNil(risk.budgetMessage)
    }
    pool["verified"] = false
    pool["verificationIssue"] = "protection_count"
    withPool["portfolio"] = pool
    let invalid = try XCTUnwrap(try status(withPool).portfolio)
    XCTAssertTrue(invalid.verificationMessage.contains("保护"))
    XCTAssertNil(invalid.budgetMessage)
    withPool["notionalPercent"] = 25
    XCTAssertThrowsError(try status(withPool))
    let paused = try status(values)
    XCTAssertTrue(paused.permitsThree(at: time))
    XCTAssertFalse(paused.canEnd)
    XCTAssertEqual(paused.threeScan?.gapSummary, "31 分钟窗口含零量分钟 43")
    XCTAssertEqual(paused.portfolio?.items.last?.direction, "short")
    XCTAssertTrue(paused.portfolio?.items.first?.receipt?.contains("成交 1/2") == true)
    var controls = DemoSessionControls()
    var shortcut = DemoSessionControls()
    shortcut.receive(paused, at: time)
    shortcut.prepareExits(at: time + 20000)
    XCTAssertNil(shortcut.confirming)
    shortcut.prepareExits(at: time)
    let prompt = try XCTUnwrap(shortcut.confirming)
    XCTAssertTrue(prompt.exitsOnly)
    let exit = try XCTUnwrap(shortcut.confirm(prompt, at: time, modelReady: false))
    let payload = try XCTUnwrap(JSONSerialization.jsonObject(with: exit.encode(revision: paused.revision)) as? [String: Any])
    XCTAssertEqual(payload["finishNow"] as? Bool, true)
    XCTAssertNil(shortcut.confirm(prompt, at: time, modelReady: false))
    controls.receive(paused, at: time)
    controls.mode = .three
    controls.prepare(.three, at: time, modelReady: false)
    XCTAssertTrue(try XCTUnwrap(controls.confirming).exitsOnly)
    let consent = try XCTUnwrap(controls.confirming)
    let resuming = try XCTUnwrap(controls.confirm(consent, at: time, modelReady: false))
    let request = try XCTUnwrap(JSONSerialization.jsonObject(with: resuming.encode(revision: paused.revision)) as? [String: Any])
    XCTAssertEqual(request["op"] as? String, "demoThree")
    XCTAssertEqual(request["finishNow"] as? Bool, true)
    XCTAssertNil(controls.confirm(consent, at: time, modelReady: false))
    var activeFinish = values
    activeFinish["resumeExits"] = false
    activeFinish["state"] = "running"
    shortcut.receive(try status(activeFinish), at: time)
    shortcut.prepareExits(at: time)
    XCTAssertNil(shortcut.confirming)
    controls.receive(try status(activeFinish), at: time)
    controls.prepare(.end, at: time, modelReady: false)
    let finish = try XCTUnwrap(controls.confirm(try XCTUnwrap(controls.confirming), at: time, modelReady: false))
    let command = try XCTUnwrap(JSONSerialization.jsonObject(with: finish.encode(revision: paused.revision)) as? [String: Any])
    XCTAssertEqual(command["op"] as? String, "demoEnd")
    XCTAssertEqual(command["finishNow"] as? Bool, true)
    values["state"] = "finishing"
    values["finishing"] = true
    values["finishStep"] = "position"
    values["finishCount"] = 4
    values["finishElapsedMs"] = 1375
    values["finishRemaining"] = ["BTC-USDT-SWAP"]
    values["finishIsolated"] = ["BTC-USDT-SWAP"]
    XCTAssertTrue(try status(values).finishSummary.contains("已核清 3/4"))
    XCTAssertTrue(try status(values).finishSummary.contains("隔离 BTC-USDT-SWAP"))
    let closing = try status(values)
    XCTAssertTrue(closing.permitsThree(at: time))
    XCTAssertFalse(closing.canEnd)
    values["resumeExits"] = false
    XCTAssertFalse(try status(values).permitsThree(at: time))
    scan["scanGaps"] = ["zero_volume":42]
    values["threeScan"] = scan
    XCTAssertThrowsError(try status(values))
    scan["scanGaps"] = ["bar_rollover":40,"bar_skew":1,"bar_anchor":1,"unconfirmed":1]
    values["threeScan"] = scan
    XCTAssertTrue(try status(values).threeScan?.gapSummary?.contains("跨分钟过期 40") == true)
    var checking = legs
    checking[0]["receiptReserved"] = true
    checking[0]["receiptDiagnostic"] = ["faultStage":"receipt", "faultKind":"validation",
      "faultEndpoint":"LOCAL", "faultPending":true, "faultCheck":"receipt_total",
      "faultFirst":time, "faultLast":time, "faultCount":2, "faultRequestId":String(repeating:"a",count:32)]
    book["items"] = checking
    book["independentReview"] = true
    values["portfolio"] = book
    let active = try status(values)
    XCTAssertTrue(active.portfolio?.independentReview == true)
    XCTAssertTrue(active.portfolio?.items.first?.receiptProgress?.contains("accFillSz") == true)
    values["threeScan"] = nil
    book["items"] = legs + legs
    values["portfolio"] = book
    XCTAssertThrowsError(try status(values))
  }
}

extension DemoSessionTests {
  func testFaultAndCatalogConsent() throws {
    let rev = String(repeating: "f", count: 32)
    var fault: [String: Any] = [
      "faultKind":"rate_limit","faultStage":"account","faultRequestId":rev,"faultHTTP":429,
      "faultFirst":time-500,"faultLast":time,"faultCount":2,"faultEndpoint":"POSITIONS",
      "faultCode":"50011","faultPending":false,"faultRecovered":time
    ]
    let report = try XCTUnwrap(status(["fault":fault]).fault)
    XCTAssertTrue(report.summary.contains("限频") && report.summary.contains("account/positions"))
    XCTAssertTrue(report.summary.contains("429") && report.summary.contains("50011"))
    XCTAssertTrue(report.timeline.contains("只读恢复"))
    var drop = fault
    drop["faultEndpoint"] = "ALGOS"
    drop["faultStage"] = "account"
    drop["faultKind"] = "network"
    drop["faultPending"] = true
    drop.removeValue(forKey:"faultRecovered")
    drop.removeValue(forKey:"faultCode")
    let reconnect = try status(["fault":drop, "verified":false, "canStart":false, "readOnlyChecks":1])
    XCTAssertTrue(reconnect.title.contains("只读复核"))
    XCTAssertFalse(try XCTUnwrap(reconnect.fault).critical(blocked:true))
    for hard in ["account","authentication","permission","ip","environment"] {
      drop["faultKind"] = hard
      XCTAssertTrue(try XCTUnwrap(status(["fault":drop]).fault).critical(blocked:true))
    }
    drop["faultKind"] = "network"
    drop["faultStage"] = "submit"
    drop["faultEndpoint"] = "PLACE"
    XCTAssertTrue(try XCTUnwrap(status(["fault":drop]).fault).critical(blocked:false))
    var clock = fault
    clock["faultKind"] = "clock"
    clock["faultEndpoint"] = "TIME"
    clock["faultHTTP"] = 200
    clock["faultCheck"] = "clock_rtt"
    clock["faultRttMs"] = 2200
    clock["faultOffsetMs"] = -16
    let sample = try XCTUnwrap(status(["fault":clock]).fault)
    XCTAssertTrue(sample.summary.contains("往返 2200 ms") && sample.summary.contains("偏差 -16 ms"))
    var bill = fault
    bill["faultStage"] = "bills"
    bill["faultKind"] = "validation"
    bill["faultEndpoint"] = "BILLS"
    bill["faultHTTP"] = 200
    bill.removeValue(forKey: "faultCode")
    bill["faultCheck"] = "bill_fee"
    bill["faultBillType"] = "2"
    bill["faultBillSubType"] = "3"
    let detail = try XCTUnwrap(status(["fault":bill]).fault)
    XCTAssertTrue(detail.summary.contains("data[].fee") && detail.summary.contains("subType 3"))
    XCTAssertTrue(detail.summary.contains("bill_fee") && detail.summary.contains("HTTP 200"))
    XCTAssertTrue(detail.notice(ended:false).contains("已恢复"))
    bill.removeValue(forKey: "faultRecovered")
    bill["faultRetryAt"] = time + 10000
    let warning = try XCTUnwrap(status(["fault":bill]).fault)
    XCTAssertFalse(warning.critical(blocked:false))
    XCTAssertTrue(warning.notice(ended:false).contains("自动重试"))
    XCTAssertFalse(warning.notice(ended:true).contains("自动重试"))
    bill["faultPending"] = true
    XCTAssertTrue(try XCTUnwrap(status(["fault":bill]).fault).critical(blocked:false))
    bill["faultPending"] = false
    bill["faultKind"] = "permission"
    bill.removeValue(forKey:"faultRetryAt")
    XCTAssertTrue(try XCTUnwrap(status(["fault":bill]).fault).critical(blocked:true))
    bill["faultBillType"] = "private-response"
    XCTAssertThrowsError(try status(["fault":bill]))
    fault["faultEndpoint"] = "private-response"
    XCTAssertThrowsError(try status(["fault":fault]))
    let rule: [String:Any] = ["id":"explore","version":"1.0.0","engine":"autosali.direction.3m.v1",
      "minApp":"0.5.11","maxAppExclusive":"0.6.0","horizonSeconds":180,"longPercent":52,
      "shortPercent":48,"floorBps":0,"comparisonBps":10,"maxPositions":1]
    let pick: [String:Any] = ["rule":rule,"digest":rev+rev]
    let strategy = try JSONDecoder().decode(RunStrategy.self, from:JSONSerialization.data(withJSONObject:pick))
    let funds: [String:Any] = ["source":"okx_demo","equity":"100","available":"90","upl":"0",
      "openOrders":0,"stops":0,"positions":[]]
    let view = try status(["threeContract":DemoSessionStatus.exploreContract,"canThree":true,
      "sessionId":"sample","revision":rev,"pending":false,"hasPosition":false,"orderAccess":false,
      "environment":"demo","account":funds,"lastAccountAt":time])
    var buttons=DemoSessionControls()
    buttons.receive(view,at:time)
    buttons.mode = .three
    buttons.useCatalog=true
    XCTAssertFalse(buttons.allows(.three,at:time,modelReady:true))
    buttons.nextStrategy=strategy
    buttons.prepare(.three,at:time,modelReady:true)
    XCTAssertTrue(strategy.valid)
    XCTAssertNil(buttons.confirming, "旧策略可回查，但不能用于新场次")
  }
}

extension DemoSessionTests {
  func testV2SelectionAndConsent() throws {
    let revision = String(repeating: "a", count: 32)
    try verifyChoice("explore", 52, 0, "604c3aaf44cfe3abc8630ab276c3db08ebfa0791fca7007a8a88dd3f550591e8", revision)
    try verifyChoice("balanced", 54, 5, "a25751857351f9387b6b63b252d703a2ce6f7827b0e5e206d2065b48fd9d962c", revision)
    try verifyChoice("conservative", 55, 10, "970b97057d959bb384a1bb7bacf7597e3f43f006ae5ed716beab72bb92a556f5", revision)
  }

  func testFiveStrategyConsentAndOrigin() throws {
    let revision = String(repeating: "a", count: 32)
    try verifyChoice("conservative", 5500, 10, "63b244cca22a92f5d4a004cd82a1f9d24230fc7d80452d7357a5ec98c2855ad6", revision, five: true)
    try verifyChoice("balanced", 5400, 5, "896e41ce0bd0f6e579901ef5d3084da9c266a117bc8351bc0805ef406d2f763d", revision, five: true)
    try verifyChoice("explore", 5200, 0, "0d1e3607b83d1ae5e406824de8d3ee8335f3c65611c9fe4623cb34281a613182", revision, five: true)
    try verifyChoice("aggressive", 5050, 0, "d802b853c27c78054644ddd391ebc5302f658af5d4d3cdc0331c19fb01a2bb8b", revision, five: true)
    let holdings = [["instId":"ETH-USDT-SWAP","pos":"-2","upl":"4","origin":"restored","notionalUsd":"20"]]
    var funds: [String: Any] = [
      "source":"okx_demo","equity":"100","available":"99","upl":"4","openOrders":0,"stops":1,
      "positions":holdings,"assetOverview":["totalEq":"125","currencies":[["ccy":"USDT","eq":"100"],["ccy":"OKB","cashBal":"2","eqUsd":"25"]]]
    ]
    let result = try status(["account":funds,"lastAccountAt":time,"hasPosition":true,"canStart":false])
    XCTAssertEqual(result.account?.assetOverview?.currencies.last?.ccy, "OKB")
    XCTAssertEqual(result.account?.positions?.first?.ownership, "原场次余仓")
    funds["assetOverview"] = ["currencies":[["ccy":"USDT"],["ccy":"USDT"]]]
    XCTAssertThrowsError(try status(["account":funds,"lastAccountAt":time]))
  }

  func testExitPlans() throws {
    let revision = String(repeating: "a", count: 32)
    for (id, p, floor) in [("conservative",5500,10),("balanced",5400,5),("explore",5200,0),("aggressive",5050,0)] {
      let plan = try XCTUnwrap(RunStrategy.exitPreset(id))
      try verifyChoice(id, p, floor, plan.digest, revision, five: true, exits: true)
    }
  }

  func testCurrentAndPreviousProfiles() throws {
    XCTAssertEqual(StrategyEdition.allCases.map(\.title), ["当次 0.4", "上次 0.3"])
    for edition in StrategyEdition.allCases {
      for id in ["conservative", "balanced", "explore", "aggressive"] {
        let plan = try XCTUnwrap(RunStrategy.fivePreset(id))
        let digest = try XCTUnwrap(edition.digest(id))
        try verifyChoice(id, plan.long, plan.floor, digest, String(repeating: "a", count: 32),
          five: true, exits: edition == .current, edition: edition)
      }
    }
  }

  private func verifyChoice(_ name: String, _ p: Int, _ floor: Int, _ digest: String, _ revision: String, five: Bool = false, exits: Bool = false, edition: StrategyEdition? = nil) throws {
    let maximum = five ? 5 : 3
    let version = edition?.version ?? (exits ? "4.0.0" : five ? "3.0.0" : "2.0.0")
    var rule: [String: Any] = five ? [
      "id": name, "version": version, "engine": "autosali.direction.3m.v3", "schema": "autosali.strategy.v3",
      "minApp":"0.5.16","maxAppExclusive":"0.6.0","horizonSeconds":180,"comparisonBps":10,
      "longProbBps": p, "shortProbBps": 10000-p, "floorBps": floor, "maxPositions": maximum
    ] : [
      "id": name, "version": "2.0.0", "engine": "autosali.direction.3m.v2",
      "minApp": "0.5.14", "maxAppExclusive": "0.6.0", "horizonSeconds": 180,
      "longPercent": p, "shortPercent": 100 - p, "floorBps": floor, "comparisonBps": 10, "maxPositions": 3
    ]
    if exits {
      let levels = try XCTUnwrap(RunStrategy.exitPreset(name))
      rule["engine"] = "autosali.direction.3m.v4"
      rule["schema"] = "autosali.strategy.v4"
      rule["minApp"] = "0.5.28"
      rule["takeProfitBps"] = levels.profit
      rule["stopLossBps"] = levels.loss
    }
    if edition != nil {
      rule["minApp"] = "0.6.0"
      rule["maxAppExclusive"] = "0.7.0"
    }
    let row: [String: Any] = [
      "digest": digest, "rule": rule, "installed": true, "compatible": true,
      "newerAvailable": false, "bytes": 252
    ]
    let entry = try JSONDecoder().decode(StrategyEntry.self, from: JSONSerialization.data(withJSONObject: row))
    XCTAssertFalse(entry.selectable, "无来源时只能回查")
    if edition != nil {
      var sourced = row
      sourced["sourceDigest"] = exits ? RunStrategy.exitPreset(name)?.digest : RunStrategy.fivePreset(name)?.digest
      let matched = try JSONDecoder().decode(StrategyEntry.self, from: JSONSerialization.data(withJSONObject: sourced))
      XCTAssertTrue(matched.selectable)
      sourced["sourceDigest"] = digest
      let wrong = try JSONDecoder().decode(StrategyEntry.self, from: JSONSerialization.data(withJSONObject: sourced))
      XCTAssertFalse(wrong.selectable)
    }
    let plan = RunStrategy(entry)
    XCTAssertTrue(plan.valid)
    XCTAssertFalse(plan.selecting(maximum+1).valid)
    if exits {
      XCTAssertTrue(plan.rule.thresholds.contains("止盈") && plan.rule.thresholds.contains("止损"))
      var forged = row
      rule["stopLossBps"] = 99
      forged["rule"] = rule
      let altered = try JSONDecoder().decode(StrategyEntry.self, from: JSONSerialization.data(withJSONObject: forged))
      XCTAssertFalse(RunStrategy(altered).valid)
    }
    if name == "aggressive" {
      XCTAssertTrue(plan.rule.thresholds.contains("50.5%") && plan.rule.thresholds.contains("49.5%"))
    }
    let funds: [String: Any] = [
      "source": "okx_demo", "equity": "100", "available": "99", "upl": "0",
      "openOrders": 0, "stops": 0, "positions": []
    ]
    let view = try status([
      "threeContract": DemoSessionStatus.exploreContract, "canThree": true, "sessionId": "sample",
      "revision": revision, "pending": false, "hasPosition": false, "orderAccess": false,
      "environment": "demo", "account": funds, "lastAccountAt": time
    ])
    for limit in 1...maximum {
      var controls = DemoSessionControls()
      controls.receive(view, at: time)
      controls.mode = .three
      controls.useCatalog = true
      controls.nextStrategy = plan
      XCTAssertEqual(controls.positionLimit, maximum == 5 ? 5 : 1)
      guard let edition else {
        XCTAssertFalse(controls.allows(.three, at: time, modelReady: true))
        continue
      }
      XCTAssertTrue(plan.label.hasSuffix(edition.rawValue))
      controls.positionLimit = limit % maximum + 1
      controls.prepare(.three, at: time, modelReady: true)
      let prior = try XCTUnwrap(controls.confirming)
      controls.positionLimit = limit
      if maximum == 5 {
        controls.nextStrategy = nil
        controls.receive(nil, at: time)
        controls.receive(view, at: time)
        controls.mode = .three
        controls.nextStrategy = plan
        controls.notionalPercent = 25
        controls.publicInput = true
        XCTAssertEqual(controls.positionLimit, limit)
      }
      XCTAssertNil(controls.confirm(prior, at: time, modelReady: true))
      controls.prepare(.three, at: time, modelReady: true)
      let proposal = try XCTUnwrap(controls.confirming)
      XCTAssertEqual(proposal.remainingSeconds(at: time), 60)
      XCTAssertEqual(proposal.remainingSeconds(at: time+59999), 1)
      XCTAssertEqual(proposal.remainingSeconds(at: time+60000), 0)
      XCTAssertEqual(proposal.remainingSeconds(at: time-1), 0)
      XCTAssertEqual(proposal.strategy?.capacity, limit)
      if maximum == 5 {
        XCTAssertTrue(proposal.publicInput)
        XCTAssertEqual(proposal.notionalPercent, 25)
      }
      XCTAssertEqual(proposal.strategy?.allocation, plan.label + " · 最多 \(limit) 币")
      XCTAssertEqual(proposal.strategy?.fingerprint, "策略摘要 " + String(digest.prefix(12)))
      XCTAssertEqual(proposal.strategy?.rule.version, version)
      let cmd = try XCTUnwrap(controls.confirm(proposal, at: time, modelReady: true))
      let body = try XCTUnwrap(JSONSerialization.jsonObject(with: cmd.encode(revision: revision)) as? [String: Any])
      if maximum == 5 {
        XCTAssertEqual(body["featureSha256"] as? String, DemoSessionStatus.publicContract)
        XCTAssertEqual(body["reviewSha256"] as? String, DemoSessionStatus.dynamicReview)
        XCTAssertEqual(body["notionalPercent"] as? Int, 25)
      }
      XCTAssertEqual(body["strategyVersion"] as? String, version)
      XCTAssertEqual(body["strategyId"] as? String, name)
      XCTAssertEqual(body["strategyLimit"] as? Int, limit)
      XCTAssertEqual(body["strategySha256"] as? String, digest)
      XCTAssertEqual(body["contract"] as? String, exits ? DemoSessionStatus.exitContract : five ? DemoSessionStatus.fiveContract : DemoSessionStatus.multiContract)
      XCTAssertNil(controls.confirm(proposal, at: time, modelReady: true))
    }
  }
}

extension DemoSessionTests {
  func testReadHoldReauthorization() throws {
    let revision = String(repeating: "c", count: 32)
    var fault: [String: Any] = [
      "faultKind":"network", "faultStage":"account", "faultRequestId":revision, "faultHTTP":200,
      "faultFirst":time-2000, "faultLast":time, "faultCount":3, "faultEndpoint":"ALGOS",
      "faultCode":"51290", "faultCheck":"engine_upgrade", "faultPending":true
    ]
    var values: [String: Any] = [
      "fault":fault, "revision":revision, "sessionId":"demo", "state":"blocked",
      "orderAccess":false, "verified":false, "canStart":false, "threeMinute":true, "canRecover":true,
      "environment":"demo", "threeContract":DemoSessionStatus.exploreContract,
      "model":DemoSessionStatus.threeName, "startedAt":time-10000, "pending":true
    ]
    var protected = values
    var sample = fault
    sample["faultKind"] = "validation"
    sample["faultCode"] = nil
    sample["faultPending"] = false
    sample["faultCheck"] = "algo_utime"
    protected["fault"] = sample
    protected["pending"] = false
    let check = try status(protected)
    XCTAssertTrue(check.permitsRecovery)
    XCTAssertTrue(check.fault?.summary.contains("保护单 uTime") == true)
    XCTAssertFalse(check.canVerify)
    let original = try status(values)
    XCTAssertTrue(original.permitsRecovery)
    XCTAssertFalse(original.canVerify)
    XCTAssertTrue(original.fault?.summary.contains("引擎升级") == true)
    XCTAssertTrue(original.fault?.summary.contains("OKX 51290") == true)
    var controls = DemoSessionControls()
    controls.receive(original, at: time)
    controls.prepare(.recover, at: time, modelReady: false)
    let proposal = try XCTUnwrap(controls.confirming)
    XCTAssertFalse(proposal.exitsOnly)
    let request = try XCTUnwrap(controls.confirm(proposal, at: time, modelReady: false))
    XCTAssertThrowsError(try request.encode())
    let data = try request.encode(revision: revision)
    let payload = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    XCTAssertEqual(payload["op"] as? String, "demoRecover")
    XCTAssertEqual(payload["confirmed"] as? Bool, true)
    XCTAssertEqual(payload["revision"] as? String, revision)
    XCTAssertNil(controls.confirm(proposal, at: time, modelReady: false))
    fault["faultCode"] = "51054"
    fault["faultKind"] = "timeout"
    fault["faultCheck"] = nil
    values["fault"] = fault
    values["state"] = "finishing"
    values["finishing"] = true
    values["revision"] = String(repeating: "a", count: 32)
    let closing = try status(values)
    XCTAssertTrue(closing.fault?.summary.contains("请求超时") == true)
    controls.receive(closing, at: time)
    controls.prepare(.recover, at: time, modelReady: false)
    XCTAssertTrue(try XCTUnwrap(controls.confirming).exitsOnly)
    fault["faultKind"] = "rejected"
    values["fault"] = fault
    XCTAssertTrue(try status(values).fault?.summary.contains("请求超时") == true)
    fault["faultCode"] = "51290"
    values["fault"] = fault
    XCTAssertTrue(try status(values).fault?.summary.contains("引擎升级") == true)
    values["reviewRequired"] = true
    XCTAssertFalse(try status(values).permitsRecovery)
    values["reviewRequired"] = false
    values["canRecover"] = false
    values["recoveryChecks"] = 1
    XCTAssertFalse(try status(values).canVerify)
    XCTAssertTrue(try status(values).title.contains("收尾"))
  }
}

extension DemoSessionTests {
  func testExternalCloseRequiresFreshReadOnlyConfirmation() throws {
    let revision = String(repeating: "d", count: 32)
    let values: [String: Any] = [
      "revision": revision, "sessionId": "local", "orderAccess": false,
      "threeContract": DemoSessionStatus.exploreContract, "environment": "demo",
      "state": "finishing", "finishing": true, "canStart": false, "canRetire": true,
      "threeMinute": true, "model": DemoSessionStatus.threeName, "pending": true,
      "finishCount": 4, "finishRemaining": ["CRV-USDT-SWAP"], "finishElapsedMs": 80000,
      "finishIsolated": ["CRV-USDT-SWAP"], "retireIssue": "逐笔合计少于原仓数量。"
    ]
    let state = try status(values)
    var controls = DemoSessionControls()
    controls.receive(state, at: time)
    XCTAssertEqual(state.retireIssue, "逐笔合计少于原仓数量。")
    controls.prepare(.retire, at: time, modelReady: false)
    let proposal = try XCTUnwrap(controls.confirming)
    let command = try XCTUnwrap(controls.confirm(proposal, at: time, modelReady: false))
    let data = try command.encode(revision: revision)
    let payload = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    var many = values
    let symbols = ["CRV", "BTC", "SOL", "ETH", "OP"].map { $0 + "-USDT-SWAP" }
    many["finishRemaining"] = symbols
    many["finishCount"] = 5
    var group = DemoSessionControls()
    group.receive(try status(many), at: time)
    group.prepare(.retire, at: time, modelReady: false)
    let groupConsent = try XCTUnwrap(group.confirming)
    XCTAssertTrue(groupConsent.exitScope.contains("OP-USDT-SWAP"))
    group.receive(state, at: time)
    XCTAssertNil(group.confirm(groupConsent, at:time, modelReady:false))
    many["canRetire"] = false
    XCTAssertFalse(try status(many).permitsRetirement)
    XCTAssertEqual(payload["op"] as? String, "demoRetire")
    XCTAssertEqual(Set(payload.keys), ["op", "confirmed", "revision"])
    XCTAssertNil(controls.confirm(proposal, at: time, modelReady: false))
  }
}

extension DemoSessionTests {
  private var runningFifteen: [String: Any] {
    [
      "source":"okx_demo", "state":"running", "threeMinute":true, "environment":"demo",
      "sessionId":"session", "canStart":false, "startedAt":time - 60000, "orderAccess":false,
      "revision":String(repeating:"a", count:32), "model":DemoSessionStatus.fifteenName,
      "threeContract":DemoSessionStatus.exploreContract, "canThree":false, "horizonSeconds":900,
      "fifteenDigest":String(repeating:"a", count:64), "fifteenFirst":time - 900000, "fifteenUntil":time,
    ]
  }

  func testExpiredFifteenExitsUseFrozenDigestAndNeverOpen() throws {
    var data = runningFifteen
    let leg: [String:Any] = [
      "instId":"BTC-USDT-SWAP", "direction":"long", "covered":false, "report":"accepted",
      "reducing":true, "filled":"1", "quantity":"2", "normalPx":"100", "backupPx":"98",
      "exitAt":time, "reservedMargin":"1.5", "riskNormal":"0.1", "riskBackup":"0.2",
      "gross":"3", "protectionAlert":"原仓保护未核实。"
    ]
    data["portfolio"] = ["items":[leg], "verified":false, "limit":1, "riskNormal":"0.1",
      "riskBackup":"0.2", "gross":"3", "reservedMargin":"1.5", "grossLimit":"25",
      "normalLimit":"2.5", "backupLimit":"5"] as [String:Any]
    data["account"] = ["source":"okx_demo", "equity":"100", "available":"98.5", "upl":"0",
      "openOrders":0, "stops":0, "positions":[["instId":"BTC-USDT-SWAP","pos":"1","upl":"1"]]] as [String:Any]
    data["state"] = "paused"
    data["canFifteen"] = true
    data["resumeExits"] = true
    data["hasPosition"] = true
    data["lastAccountAt"] = time
    data["protectionAlerts"] = ["BTC-USDT-SWAP":"原仓保护未核实。"]
    let paused = try status(data)
    XCTAssertEqual(paused.urgentSymbols.count, 1)
    XCTAssertTrue(paused.riskNotices.keys.contains("expiry"))
    XCTAssertFalse(paused.riskNotices.values.joined().contains("BTC"))
    var controls = DemoSessionControls()
    controls.receive(paused, at: time)
    XCTAssertNil(controls.deployment)
    XCTAssertTrue(controls.canPrepareExits(at: time))
    XCTAssertFalse(controls.canPrepareExits(at: time + 20000))
    controls.prepareExits(at: time)
    let proposal = try XCTUnwrap(controls.confirming)
    XCTAssertTrue(proposal.exitsOnly)
    let request = try XCTUnwrap(controls.confirm(proposal, at: time, modelReady: false))
    let body = try XCTUnwrap(JSONSerialization.jsonObject(with: request.encode(revision: paused.revision)) as? [String:Any])
    XCTAssertEqual(body["op"] as? String, "demoFifteen")
    XCTAssertEqual(body["finishNow"] as? Bool, true)
    XCTAssertEqual(body["modelDigest"] as? String, paused.fifteenDigest)
    XCTAssertNil(body["strategySha256"])
    XCTAssertNil(controls.confirm(proposal, at: time, modelReady: false))
    data["state"] = "finishing"
    data["finishing"] = true
    data["revision"] = String(repeating:"b", count:32)
    controls.receive(try status(data), at: time)
    XCTAssertTrue(controls.canPrepareExits(at: time))
    data["canFifteen"] = false
    controls.receive(try status(data), at: time)
    XCTAssertNotNil(controls.exitBlocker(at: time))
    XCTAssertFalse(controls.canPrepareExits(at: time))
    data["verified"] = false
    for key in ["account","portfolio","resumeExits"] { data[key] = nil }
    let interrupted = try status(data)
    controls.receive(interrupted, at: time)
    XCTAssertEqual(interrupted.urgentSymbols.count, 1)
    XCTAssertFalse(controls.canPrepareExits(at: time))
  }

  func testFullPoolSearchSeparatesPreviousOutcomeFromNewWarmup() throws {
    var data = runningFifteen
    var rows: [[String: Any]] = (0..<300).map { ["instId":"TEST\($0)-USDT-SWAP","phase":"queued"] }
    rows[298] = ["instId":"TEST298-USDT-SWAP","phase":"ready","side":"flat","action":"skip",
      "decisionId":"abc-298","mode":"extrapolated","decisionUp":true,"probabilityUp":"0.49",
      "decisionScore":0.55,"expectedReturnBps":"0.0004","estimatedCostBps":"11.2"]
    data["fifteenRows"] = rows
    data["fifteenScanned"] = 310
    data["fifteenEligible"] = 300
    data["fifteenTarget"] = time + 900000
    data["warmingFifteen"] = true
    data["fifteenOutcome"] = ["target":time,"predicted":30,"entered":0,"signal":30,"tail":0,
      "unverified":0,"other":0,"checked":0,"price":0,"rejected":0]
    let current = try status(data)
    XCTAssertEqual(current.filteredFifteen(.flat, search:" test298 ").first?.decisionId, "abc-298")
    XCTAssertTrue(current.fifteenHeadline.contains("预热"))
    data["warmingFifteen"] = false
    data["fifteenTarget"] = time
    XCTAssertTrue(try status(data).fifteenHeadline.contains("无开仓候选"))
    rows[299] = rows[0]
    data["fifteenRows"] = rows
    XCTAssertThrowsError(try status(data))
  }

  func testDeploymentWindowAndTinyValues() throws {
    let midnightUTC = 1_798_761_600_000
    XCTAssertEqual(DemoDeployment.nextTarget(at: midnightUTC - 1_800_000), midnightUTC)
    XCTAssertEqual(DemoDeployment.lastTarget(before: midnightUTC), midnightUTC - 1_800_000)
    XCTAssertEqual(DemoDeployment.nextTarget(at: midnightUTC - 100, offset: 150), midnightUTC + 900000)
    XCTAssertNil(DemoDeployment.nextTarget(at: .max))
    XCTAssertEqual(DemoNumber.bps("0.0004"), "+0.0004 bp")
    XCTAssertEqual(DemoNumber.bps("-0.0004"), "−0.0004 bp")
    XCTAssertEqual(DemoNumber.bps("-0.000"), "0.000 bp")
    XCTAssertEqual(DemoNumber.probability(nil), "待核实")
    XCTAssertEqual(DemoNumber.bps("NaN"), "待核实 bp")
  }

  func testNumericBusinessCodeAndSuffixAreBounded() throws {
    for code in ["1", "50102", "50102_1", "9_1234", "123456", "50011_x", "123_12345"] {
      let fault: [String:Any] = ["faultStage":"receipt","faultKind":"validation","faultCode":code,
        "faultPending":true,"faultCount":1,"faultFirst":time,"faultLast":time,
        "faultEndpoint":"LOCAL","faultRequestId":String(repeating:"a",count:32)]
      if ["1","50102","50102_1","9_1234"].contains(code) {
        XCTAssertTrue(try XCTUnwrap(status(["fault":fault]).fault).summary.contains(code))
      } else {
        XCTAssertThrowsError(try status(["fault":fault]))
      }
    }
  }
}

extension DemoSessionTests {
  private var emptyAssessment: [String: Any] {
    ["target":time, "predicted":0, "entered":0, "signal":0, "tail":0,
     "unverified":0, "other":0, "checked":0, "price":0, "rejected":0]
  }

  func testZeroForecastKeepsOriginalCollectionAcrossNextScan() throws {
    var data = runningFifteen
    let reason = "本格缺少经确认的 BTC 或 ETH 参考行情，未能冻结模型输入。"
    let assessment = emptyAssessment.merging([
      "marketCount":39, "frozenCount":0, "quotedCount":0, "quoteAttempts":3, "inferredCount":0,
      "issueLeftMs":4580, "issueMs":18, "missedReason":reason, "registered":0,
      "referenceBlocked":38, "pageFailures":1, "referenceFailures":1,
    ] as [String:Any]) { _, value in value }
    data["fifteenOutcome"] = assessment
    data["fifteenTarget"] = time
    data["fifteenEligible"] = 39
    data["experimentStatus"] = reason
    data["warmingFifteen"] = true
    let first = try status(data)
    XCTAssertEqual(first.experimentMessage, reason)
    XCTAssertEqual(first.fifteenHeadline, "本格未产生有效预测")
    data["fifteenTarget"] = time + 900000
    data["fifteenEligible"] = 300
    data["fifteenPredicted"] = 0
    data["fifteenWarm"] = 120
    data["experimentStatus"] = "已扫描市场，正在分批回读各币本月已确认分钟线。"
    data["fifteenReady"] = 35
    let next = try status(data)
    let summary = try XCTUnwrap(next.fifteenOutcome)
    XCTAssertEqual(summary, first.fifteenOutcome)
    XCTAssertTrue(next.fifteenHeadline.contains("120 / 300"))
    XCTAssertEqual(summary.missingForecast, reason)
    XCTAssertNil(summary.registrationWarning)
    XCTAssertEqual(summary.heading(currentTarget: next.fifteenTarget), "最近评估 · " + DemoSessionStatus.eventTime(time))
    let details = summary.diagnostics.joined()
    XCTAssertTrue(details.contains("参考合约失败 1 · 受影响合约 38 · 分页读取失败 1 个合约"))
    for metric in ["候选 39", "冻结行情 0", "其中报价合格 0", "报价刷新次数 3", "剩余 4580 ms", "推理非空返回 0", "签发耗时 18 ms"] {
      XCTAssertTrue(details.contains(metric), metric)
    }
    XCTAssertFalse(details.contains("300"))
    XCTAssertFalse(details.contains("筛除"))
  }

  func testQuotedCountDoesNotControlForecastOrImplyFiltering() throws {
    var data = runningFifteen
    data["fifteenTarget"] = time
    let issue = "39 个合约已有预测，但冻结前缺少有效模拟报价，未登记交易意图。"
    data["experimentStatus"] = issue
    data["fifteenScanned"] = 39
    data["fifteenEligible"] = 39
    data["fifteenPredicted"] = 39
    data["fifteenRows"] = [["instId":"BTC-USDT-SWAP","phase":"ready",
      "reason":"冻结前缺有效模拟报价，仅核验预测，不登记意图"]]
    var assessment = emptyAssessment.merging([
      "marketCount":39, "frozenCount":39, "quotedCount":0, "quoteAttempts":2,
      "inferredCount":39, "predicted":39, "registered":0, "unverified":39, "registrationIssue":issue,
      "missedReason":"旧原因", "issueLeftMs":4900, "issueMs":190, "commitMs":55,
    ] as [String:Any]) { _, value in value }
    data["fifteenOutcome"] = assessment
    let current = try status(data)
    XCTAssertEqual(current.experimentMessage, issue)
    XCTAssertEqual(current.fifteenRows?.first?.label, "输入就绪")
    XCTAssertNil(current.fifteenRows?.first?.action)
    XCTAssertTrue(current.fifteenHeadline.contains("已有预测"))
    let unregistered = try XCTUnwrap(current.fifteenOutcome)
    XCTAssertNil(unregistered.missingForecast)
    XCTAssertEqual(unregistered.registrationWarning, issue)
    XCTAssertTrue(unregistered.diagnostics.joined().contains("落账耗时 55 ms"))
    XCTAssertTrue(unregistered.registrationSummary.contains("有效预测 39 · 登记意图 0"))
    assessment["registered"] = 30
    assessment["unverified"] = 9
    assessment["signal"] = 30
    let partial = "9 个合约已有预测，但冻结前缺少有效模拟报价，未登记交易意图。"
    assessment["registrationIssue"] = partial
    assessment["quotedCount"] = 30
    data["fifteenOutcome"] = assessment
    XCTAssertEqual(try status(data).fifteenOutcome?.registrationWarning, partial)
    assessment["registered"] = 39
    assessment["unverified"] = 0
    assessment["signal"] = 39
    assessment["quotedCount"] = 39
    data["fifteenOutcome"] = assessment
    XCTAssertNil(try status(data).fifteenOutcome?.registrationWarning)
    assessment["registered"] = 40
    data["fifteenOutcome"] = assessment
    XCTAssertThrowsError(try status(data))
  }

  func testLateForecastAndLateIntentBothSurviveValidation() throws {
    var data = runningFifteen
    data["fifteenTarget"] = time
    var assessment = emptyAssessment.merging([
      "predicted":39, "registered":0, "unverified":39, "late":true,
    ] as [String:Any]) { _, value in value }
    data["fifteenOutcome"] = assessment
    XCTAssertTrue(try status(data).fifteenHeadline.contains("迟到"))
    assessment["unverified"] = 0
    assessment["signal"] = 34
    assessment["entered"] = 5
    data["fifteenOutcome"] = assessment
    let late = try status(data)
    XCTAssertTrue(late.fifteenHeadline.contains("迟到"))
    XCTAssertNil(late.fifteenOutcome?.registrationWarning)
    XCTAssertNil(late.fifteenOutcome?.missingForecast)
  }

  func testMissingDiagnosticsRemainUnknownAndInvalidCountersFailValidation() throws {
    var data = runningFifteen
    data["fifteenOutcome"] = emptyAssessment
    let legacy = try XCTUnwrap(status(data).fifteenOutcome)
    XCTAssertTrue(legacy.missingForecast?.contains("未记录") == true)
    XCTAssertTrue(legacy.diagnostics.joined().contains("候选 未记录"))
    data["fifteenOutcome"] = emptyAssessment.merging(["missedReason":"debug 123"]) { _, value in value }
    XCTAssertTrue(try status(data).fifteenOutcome?.missingForecast?.contains("未记录") == true)
    for field in ["frozenCount","quotedCount","issueLeftMs","inferredCount","quoteAttempts","marketCount",
      "referenceBlocked","referenceFailures","pageFailures","registered","issueMs","commitMs"] {
      data["fifteenOutcome"] = emptyAssessment.merging([field:-1]) { _, value in value }
      XCTAssertThrowsError(try status(data), field)
    }
  }
}
