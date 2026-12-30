import AutoSaliCore
import Foundation
import XCTest
#if os(macOS)
  import CryptoKit
#endif

final class DemoFifteenExportTests: XCTestCase {
  private static let tag = String(repeating: "a", count: 64)
  private static let start = 1_704_038_400_000

  private func directory() throws -> URL {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
    addTeardownBlock { try FileManager.default.removeItem(at: root) }
    return root
  }

  private static func page(_ first: Bool, total: Int = 2, edits: [String: Any] = [:]) throws -> DemoObservation {
    var event: [String:Any] = [
      "schema":"autosali.provmo.v1", "sessionId":tag, "eventId":first ? tag : String(repeating:"b", count:64),
      "source":"local", "recordedAt":start + 910000, "independent":false, "a13Eligible":false,
      "horizon_seconds":900, "experimentSha256":DemoSessionStatus.fifteenContract,
      "intentRecordDigest":tag, "intentDigest":tag, "modelDigest":tag, "intentLimit":5,
      "reviewSha256":DemoSessionStatus.FifteenReview.dynamic.rawValue, "notionalPercent":0,
      "instId":"BTC-USDT-SWAP", "decisionId":tag,
    ]
    if first {
      event.merge(["kind":"forecast", "predictionKind":"fifteen_minute_label", "targetStart":start,
        "targetEnd":start + 900000, "availableAt":start + 905000, "actualUp":false, "actualBps":"-5.6"]) { _, v in v }
    } else {
      event.merge(["kind":"risk", "reviewCode":"renew"]) { _, v in v }
    }
    event.merge(edits) { _, v in v }
    let bytes = try JSONSerialization.data(withJSONObject:event, options:[.sortedKeys])
    #if os(macOS)
      let hash = SHA256.hash(data: bytes + Data([10])).map { String(format:"%02x", $0) }.joined()
    #else
      // 与主程序一样，Linux 测试仅覆盖摘要格式。实际摘要在 macOS 上核对。
      let hash = tag
    #endif
    var block: [String:Any] = [
      "schema":"autosali.provmo.v1", "sessionId":tag, "at":start + 920000,
      "through":42, "sha256":hash, "lines":[String(decoding:bytes, as: UTF8.self)],
    ]
    if first { block["before"] = 41; block["recordedCount"] = total }
    let data: [String:Any] = [
      "schema":1, "mode":"demo", "at":start + 920000, "sessionId":"ended",
      "sessions":[["id":"ended", "startedAt":start - 30000, "lastAt":start + 910000,
        "source":"okx_demo", "status":"已结案"] as [String:Any]],
      "events":[], "curve":[], "more":false, "export":block,
    ]
    return try JSONDecoder().decode(DemoObservation.self, from: JSONSerialization.data(withJSONObject:data))
  }

  private static func first(_ query: DemoObserveQuery) throws -> Bool {
    let body = try JSONSerialization.jsonObject(with:JSONEncoder().encode(query)) as? [String:Any]
    return try XCTUnwrap(body?["export"] as? [String:Int]).isEmpty
  }

  func testClosedFifteenSessionExportsRenewalAndMatureLabel() async throws {
    let session = try XCTUnwrap(Self.page(true).session)
    let file = try directory().appendingPathComponent("closed.jsonl")
    let result = try await DemoResearch.save(session:session, to:file) { query in
      try Self.page(Self.first(query))
    }
    XCTAssertEqual(result.count, 2)
    XCTAssertEqual(result.labels, 1)
    let lines = try Data(contentsOf:file).split(separator:10)
    XCTAssertEqual(lines.count, 3)
    let manifest = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(lines[2])) as? [String: Any])
    XCTAssertEqual(manifest["recordedCount"] as? Int, 2)
    XCTAssertEqual(manifest["fifteenMinuteMature"] as? Int, 1)
    XCTAssertEqual(manifest["labelRule"] as? String, "close[t+900s] > close[t]")
    XCTAssertEqual(manifest["through"] as? Int, 42)

    // 由 tests/test_fifteen_research.py 的隔离套接字生成。只消费显式指定的合成响应。
    if let path = ProcessInfo.processInfo.environment["AUTOSALI_SYNTHETIC_EXPORT_PAGES"], !path.isEmpty {
      try await replaySyntheticPages(URL(fileURLWithPath:path, isDirectory:true))
    }
  }

  func testMissingOrRepeatedEventAndCrossHorizonFailCleanly() async throws {
    let session = try XCTUnwrap(Self.page(true).session)
    let dir = try directory()
    for mode in 0...5 {
      do {
        _ = try await DemoResearch.save(session:session, to:dir.appendingPathComponent("bad.jsonl")) { query in
          if try Self.first(query) { return try Self.page(true, total: mode == 0 ? 3 : 2) }
          switch mode {
          case 1: return try Self.page(false, edits:["eventId":Self.tag])
          case 2: return try Self.page(false, edits:["reviewSha256":DemoSessionStatus.dynamicReview])
          case 3: return try Self.page(false, edits:["intentLimit":6])
          case 4: return try Self.page(false, edits:["strategyLimit":5])
          case 5: return try Self.page(false, edits:["extensions":10])
          default: return try Self.page(false)
          }
        }
        XCTFail("缺页、重号和不兼容的续持契约均不得写入")
      } catch {}
      XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath:dir.path).isEmpty)
    }
  }

  func testDeniedSecondPageMapsOnlyFixedErrorsAndLeavesNoOutput() async throws {
    let session = try XCTUnwrap(Self.page(true).session)
    let dir = try directory()
    for reason in ["续持契约异常", "十五分钟意图或续持契约异常", "续持契约异常 /private/untrusted"] {
      do {
        _ = try await DemoResearch.save(session:session, to:dir.appendingPathComponent("reject.jsonl")) { query in
          if try Self.first(query) { return try Self.page(true) }
          return try await query.load { _ in
            try JSONSerialization.data(withJSONObject:["ok":false,"message":reason])
          }
        }
        XCTFail("后台拒绝时不能继续写入")
      } catch {
        let message = DemoResearch.failureMessage(error)
        XCTAssertEqual(message.contains("契约不兼容"), !reason.contains("/"))
        XCTAssertFalse(message.contains("/private"))
        XCTAssertFalse(message.contains(reason))
      }
      XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath:dir.path).isEmpty)
    }
  }

  func testDestinationAppearingMidExportIsPreserved() async throws {
    let session = try XCTUnwrap(Self.page(true).session)
    let dir = try directory()
    let file = dir.appendingPathComponent("existing.jsonl")
    do {
      _ = try await DemoResearch.save(session:session, to:file) { query in
        if try Self.first(query) { return try Self.page(true) }
        try Data("original".utf8).write(to:file)
        return try Self.page(false)
      }
      XCTFail("不得覆盖导出开始后出现的文件")
    } catch {
      XCTAssertTrue(DemoResearch.failureMessage(error).contains("同名文件"))
    }
    XCTAssertEqual(try Data(contentsOf:file), Data("original".utf8))
    XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath:dir.path), ["existing.jsonl"])
  }
}

extension DemoFifteenExportTests {
  private struct Envelope: Decodable {
    let observation: DemoObservation
  }

  private struct Payload: Decodable {
    struct Block: Decodable {
      let dayStart, before: Int?
      let lines: [String]
    }
    struct Observation: Decodable { let export: Block }
    let observation: Observation
  }

  private func replaySyntheticPages(_ root: URL) async throws {
    let out = try directory()
    for name in ["session", "day", "forecast"] {
      let folder = root.appendingPathComponent(name)
      let files = try FileManager.default.contentsOfDirectory(at:folder, includingPropertiesForKeys:nil)
        .filter { $0.pathExtension == "json" }.sorted { $0.path < $1.path }
      XCTAssertFalse(files.isEmpty)
      if name != "forecast" { XCTAssertGreaterThan(files.count, 1) }
      let raw = try files.map { try Data(contentsOf:$0) }
      let first = try JSONDecoder().decode(Envelope.self, from:XCTUnwrap(raw.first)).observation
      let pages = try raw.map { try JSONDecoder().decode(Payload.self, from:$0).observation.export }
      let load: @Sendable (DemoObserveQuery) async throws -> DemoObservation = { query in
        try await query.load { request in
          let body = try JSONSerialization.jsonObject(with:request) as? [String:Any]
          let cursor = try XCTUnwrap(body?["export"] as? [String:Int])
          guard let before = cursor["before"] else { return try XCTUnwrap(raw.first) }
          let index = try XCTUnwrap(pages.firstIndex { $0.before == before }) + 1
          guard raw.indices.contains(index) else { throw ClientError.mismatch }
          return raw[index]
        }
      }
      let file = out.appendingPathComponent(name + ".jsonl")
      let result: DemoResearch.Summary
      if let start = pages.first?.dayStart {
        let date = Date(timeIntervalSince1970:Double(start) / 1000)
        result = try await DemoResearch.saveDay(date, to:file, load:load)
      } else {
        result = try await DemoResearch.save(session:XCTUnwrap(first.session), to:file, load:load)
      }
      let lines = try String(contentsOf:file, encoding:.utf8).split(separator:"\n").map(String.init)
      let expected = pages.flatMap(\.lines)
      XCTAssertEqual(result.count, expected.count)
      XCTAssertEqual(result.labels, name == "session" ? 0 : 1)
      XCTAssertTrue(Array(lines.dropLast()) == expected)
      let manifest = try JSONSerialization.jsonObject(with:Data(XCTUnwrap(lines.last).utf8)) as? [String:Any]
      XCTAssertEqual(manifest?["recordedCount"] as? Int, expected.count)
      XCTAssertEqual((manifest?["blocks"] as? [[String:Any]])?.count, files.count)
      print("合成后台响应 \(name) · \(files.count) 页 · \(result.count) 条 · 到期标签 \(result.labels) 条")
    }
  }
}
