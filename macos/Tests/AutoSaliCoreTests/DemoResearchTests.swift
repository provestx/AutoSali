import AutoSaliCore
import Foundation
import XCTest

final class DemoResearchTests: XCTestCase {
  private static func page(
    _ first: Bool, session: String = "s1", source: String = "fixture", extra: String = "",
    shadow: Bool = false
  ) throws
    -> DemoObservation
  {
    let tag = String(repeating: "a", count: 64)
    let kind = first ? "decision" : "session"
    let line =
      #"{"schema":"autosali.provmo.v1","sessionId":"\#(tag)","kind":"\#(kind)","source":"\#(source)","independent":false,"a13Eligible":false\#(extra)}"#
    var block: [String: Any] = [
      "schema": "autosali.provmo.v1", "sessionId": tag, "at": 110, "through": 9,
      "sha256": first
        ? "0a9d1b67cbaa96f2928c9cd5341048d9a6f52e766baf1d80584a0460c5b91d40"
        : "29892dbe5d3740ff70c59611d92691e6726758e72c05ae2a7dd523037414a9b8",
      "lines": [line],
    ]
    if shadow {
      block["lines"] = [#"{"schema":"autosali.provmo.v1","sessionId":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","kind":"risk","source":"fixture","independent":false,"a13Eligible":false,"trainingEligible":false,"predictionKind":"hourly_shadow","labelStatus":"excluded","inputCloses":["100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100","100"],"probabilityUp":"0.6","horizonMs":86400000,"cadenceMs":180000}"#]
      block["sha256"] = "154258ea697fe00812db3aaff494664873a84bc39c4c41a0a885fbf7e614c9c6"
    }
    if first { block["before"] = 9 }
    let raw: [String: Any] = [
      "schema": 1, "mode": "demo", "at": 120,
      "sessions": [
        ["id": session, "startedAt": 100, "lastAt": 109, "source": "fixture", "status": "已暂停"]
      ],
      "sessionId": session, "events": [], "curve": [], "more": false, "export": block,
    ]
    return try JSONDecoder().decode(
      DemoObservation.self, from: JSONSerialization.data(withJSONObject: raw))
  }

  private func directory() throws -> URL {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
    addTeardownBlock { try FileManager.default.removeItem(at: root) }
    return root
  }

  func testPaginatedExportUsesNoPathOrTradingFieldsAndEndsWithManifest() async throws {
    let dir = try directory()
    let file = dir.appendingPathComponent("导出.jsonl")
    let session = try XCTUnwrap(Self.page(true).session)
    let summary = try await DemoResearch.save(session: session, to: file) { query in
      let request = try JSONEncoder().encode(query)
      let fields = try XCTUnwrap(JSONSerialization.jsonObject(with: request) as? [String: Any])
      XCTAssertEqual(Set(fields.keys), ["op", "sessionId", "export"])
      XCTAssertEqual(fields["op"] as? String, "demoObserve")
      let cursor = try XCTUnwrap(fields["export"] as? [String: Int])
      if !cursor.isEmpty { XCTAssertEqual(cursor, ["at": 110, "through": 9, "before": 9]) }
      return try Self.page(cursor.isEmpty)
    }
    XCTAssertEqual(summary.count, 2)
    XCTAssertEqual(summary.fills, 0)
    let bytes = try Data(contentsOf: file)
    let lines = bytes.split(separator: 10)
    XCTAssertEqual(lines.count, 3)
    let manifest = try XCTUnwrap(
      JSONSerialization.jsonObject(with: Data(lines[2])) as? [String: Any])
    XCTAssertEqual(manifest["kind"] as? String, "manifest")
    XCTAssertEqual(manifest["independent"] as? Bool, false)
    XCTAssertEqual(manifest["a13Eligible"] as? Bool, false)
    XCTAssertTrue((manifest["a13Exclusions"] as? [String])?.contains("unsupported_venue") == true)
    XCTAssertEqual(manifest["counts"] as? [String: Int], ["decision": 1, "session": 1])
    XCTAssertEqual((manifest["blocks"] as? [[String: Any]])?.count, 2)
    let attributes = try FileManager.default.attributesOfItem(atPath: file.path)
    XCTAssertEqual((attributes[.posixPermissions] as? NSNumber)?.intValue, 0o600)
    do {
      _ = try await DemoResearch.save(session: session, to: file) { _ in try Self.page(false) }
      XCTFail("拒绝覆盖现有导出")
    } catch {}
    XCTAssertEqual(try Data(contentsOf: file), bytes)
    XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: dir.path), ["导出.jsonl"])
  }

  func testShadowExportPreservesExclusionAndNoOfficialLabels() async throws {
    let file = try directory().appendingPathComponent("shadow.jsonl")
    let session = try XCTUnwrap(Self.page(false, shadow: true).session)
    let summary = try await DemoResearch.save(session: session, to: file) { _ in
      try Self.page(false, shadow: true)
    }
    XCTAssertEqual(summary.labels, 0)
    XCTAssertEqual(summary.fills, 0)
    let result = try String(contentsOf: file, encoding: .utf8)
    XCTAssertTrue(result.contains(#""trainingEligible":false"#))
    XCTAssertTrue(result.contains(#""predictionKind":"hourly_shadow""#))
  }

  func testA13FilenameRejectedBeforeLoadingAnyRecords() async throws {
    let dir = try directory()
    let session = try XCTUnwrap(Self.page(true).session)
    for name in ["redacted-simulation.jsonl", "REDACTED-SIMULATION.JSONL"] {
      do {
        _ = try await DemoResearch.save(session: session, to: dir.appendingPathComponent(name)) {
          _ in
          XCTFail("不应尝试伪装为 A13 接收文件")
          return try Self.page(false)
        }
        XCTFail("不得写入 A13 专用文件名")
      } catch ClientError.mismatch {}
    }
    XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath: dir.path).isEmpty)
  }

  func testBadCursorFailureOrCrossSessionNeverLeavesPartialFile() async throws {
    let dir = try directory()
    let session = try XCTUnwrap(Self.page(true).session)
    for choice in 0...5 {
      do {
        _ = try await DemoResearch.save(
          session: session, to: dir.appendingPathComponent("test.jsonl")
        ) { query in
          let obj = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(query)) as? [String: Any])
          if (obj["export"] as? [String: Int])?.isEmpty == true { return try Self.page(true) }
          switch choice {
          case 0: throw ClientError.unavailable
          case 1: return try Self.page(true)
          case 2: return try Self.page(false, session: "s2")
          case 3: return try Self.page(false, source: "okx_demo")
          case 4: return try Self.page(false, extra: #","uid":"notForExport""#)
          default: return try Self.page(false, extra: #","reason":{"account":"hidden"}"#)
          }
        }
        XCTFail("不应生成文件")
      } catch {}
      XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath: dir.path).isEmpty)
    }
  }
}
