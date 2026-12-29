import Foundation
import XCTest

@testable import AutoSaliCore

final class ComponentTests: XCTestCase {
  // 与 Python 发行工具的规范 JSON 逐字节核对，仅编码启动提案，不连接或运行会话。
  private let fixture = #"{"beforeProtocol":"2.0.0","comparisonBps":10,"engine":"autosali.direction.3m.v4","floorBps":3,"horizonSeconds":180,"id":"balanced-7","longProbBps":5333,"maxPositions":4,"minProtocol":"1.0.0","modelCapability":"demo.probability-return.180.v1","risk":"isolated-net-no-add-reduce-only.v1","schema":"autosali.parameters.v1","shortProbBps":4667,"stopLossBps":35,"takeProfitBps":77,"version":"8.7.1"}"#
  private let digest = "6c35c5369f24761ef4102a6dd9fecc360db55449e2f6e1654497808f67145380"

  private func pick(_ body: String) throws -> RunStrategy {
    let raw = #"{"rule":\#(body),"digest":"\#(digest)","limit":4}"#
    return try JSONDecoder().decode(RunStrategy.self, from: Data(raw.utf8))
  }

  func testHorizonSummaryKeepsInputAndOutputOrder() throws {
    func summary(_ fields: [String: Any]) throws -> String? {
      var row: [String: Any] = [
        "version": "9.0.0", "digest": digest, "commit": String(repeating: "a", count: 40),
        "bytes": 128, "installed": false, "damaged": false, "legacy": false,
        "horizons": [180, 86400], "lookbacks": [61, 25],
        "inputs": [["收盘", "成交量"], ["收盘"]], "outputs": [["概率", "均值"], ["概率"]],
      ]
      row.merge(fields) { _, new in new }
      let data = try JSONSerialization.data(withJSONObject: row)
      return try JSONDecoder().decode(ModelCatalog.Row.self, from: data).horizonSummary
    }
    XCTAssertEqual(try summary([:]), "180 秒 · 取 61 根 · 收盘、成交量 → 概率、均值\n24 小时 · 取 25 根 · 收盘 → 概率")
    XCTAssertNil(try summary(["lookbacks": [61]]))
    XCTAssertNil(try summary(["inputs": NSNull()]))
    XCTAssertNil(try summary(["outputs": [["概率"]]]))
    XCTAssertTrue(try XCTUnwrap(summary(["horizons": [300, 180]])).hasPrefix("300 秒"))
  }

  func testCanonicalBytesAndConfirmation() throws {
    let plan = try pick(fixture)
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
    var canonical = try encoder.encode(plan.rule)
    canonical.append(10)
    XCTAssertEqual(canonical, Data((fixture + "\n").utf8))
    XCTAssertEqual(canonical.count, 395)
    XCTAssertTrue(plan.valid)
    let revision = String(repeating: "a", count: 32)
    let request = try DemoSessionRequest.catalog(plan).encode(revision: revision)
    let obj = try XCTUnwrap(JSONSerialization.jsonObject(with: request) as? [String: Any])
    XCTAssertEqual(obj["strategyProtocol"] as? String, StrategyRule.parameterSchema)
    XCTAssertEqual(obj["strategySha256"] as? String, digest)
    XCTAssertEqual(obj["contract"] as? String, DemoSessionStatus.parameterContract)
    XCTAssertEqual(obj["strategyLimit"] as? Int, 4)
    for capacity in [0, 5] {
      XCTAssertThrowsError(try DemoSessionRequest.catalog(plan.selecting(capacity)).encode(revision: revision))
    }
    for (old, new) in [("1.0.0", "1.0.2"), ("reduce-only", "unapproved"), ("180", "900"),
                       ("stopLossBps\":35", "stopLossBps\":61"), ("8.7.1", "8.07.1")] {
      XCTAssertFalse(try pick(fixture.replacingOccurrences(of: old, with: new)).valid)
    }
    #if canImport(CryptoKit)
      XCTAssertFalse(try pick(fixture.replacingOccurrences(of: "8.7.1", with: "8.7.2")).valid)
    #endif
  }

  func testObservationRequiresMatchingHostCapabilitiesAndFrozenSelection() throws {
    let token = String(repeating: "a", count: 64)
    let row: [String: Any] = [
      "version": "9.1.0", "digest": digest, "commit": String(repeating: "b", count: 40),
      "schema": "provmo.heads.v2", "minProtocol": "1.1.0", "beforeProtocol": "2.0.0",
      "bytes": 256, "installed": true, "damaged": false, "legacy": false,
      "horizons": [900, 300, 180], "observationHorizons": [900, 180], "observation": 900,
      "offlineHorizons": [300], "lookbacks": [4, 4, 4],
      "inputs": [["c"], ["c"], ["c"]], "outputs": [["pUp"], ["pUp"], ["pUp"]],
    ]
    func read(_ changes: [String: Any] = [:]) throws -> ModelCatalog {
      let value: [String: Any] = [
        "token": token, "protocol": "1.1.0", "selected": digest, "componentSelected": digest,
        "rows": [row.merging(changes) { _, new in new }],
        "capabilities": ["observation": [180, 900], "offline": [300, 1800], "hourly": [86400]],
      ]
      return try JSONDecoder().decode(ModelCatalog.self,
        from: JSONSerialization.data(withJSONObject: value))
    }
    let catalog = try read()
    XCTAssertEqual(catalog.current?.periodSummary, "15 分钟 · 5 分钟（离线） · 3 分钟")
    let request = try XCTUnwrap(catalog.changingObservation(to: 180))
    XCTAssertEqual(request.horizonSeconds, 180)
    XCTAssertEqual(request.token, token)
    XCTAssertFalse(request.confirmed)
    XCTAssertNil(catalog.changingObservation(to: 900))
    XCTAssertNil(catalog.changingObservation(to: 300))
    XCTAssertNil(try read(["horizons": [900, 180, 180]]).changingObservation(to: 180))
    XCTAssertNil(try read(["minProtocol": "1.2.0"]).changingObservation(to: 180))
    XCTAssertNil(try read(["observationHorizons": [900, 300, 180]]).changingObservation(to: 300))
    XCTAssertNil(try read(["damaged": true]).changingObservation(to: 180))
    XCTAssertNil(try read(["schema": "unknown"]).changingObservation(to: 180))
  }

  func testModelRequestBindsBothHeadsAndBlocksUnknownRequirements() throws {
    let key = String(repeating: "1", count: 64)
    let token = String(repeating: "2", count: 64)
    let commit = String(repeating: "3", count: 40)
    let raw = #"""
      {"token":"\#(token)","protocol":"1.0.0","rows":[
      {"version":"9.1.2","digest":"\#(key)","commit":"\#(commit)","bytes":128,
       "legacy":false,"installed":false,"damaged":false,"horizons":[86400,180]}]}
      """#
    func decode(_ value: String) throws -> UpdateRequest? {
      let catalog = try JSONDecoder().decode(ModelCatalog.self, from: Data(value.utf8))
      return catalog.request(for: try XCTUnwrap(catalog.rows.first))
    }
    let request = try XCTUnwrap(decode(raw))
    XCTAssertEqual(request.op, "installComponent")
    XCTAssertEqual(request.token, token)
    XCTAssertEqual(request.digest, key)
    XCTAssertFalse(request.confirmed)
    XCTAssertNil(try decode(raw.replacingOccurrences(of: "86400,180", with: "180")))
    XCTAssertNil(try decode(raw.replacingOccurrences(of: #""bytes":128"#,
      with: #""bytes":128,"reason":"缺少运行时""#)))
  }
}
