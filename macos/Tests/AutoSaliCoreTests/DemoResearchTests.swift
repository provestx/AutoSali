import AutoSaliCore
import Foundation
import XCTest

final class DemoResearchTests: XCTestCase {
  private static func page(
    _ first: Bool, session: String = "s1", source: String = "fixture", extra: String = ""
  ) throws
    -> DemoObservation
  {
    let tag = String(repeating: "a", count: 64)
    let kind = first ? "decision" : "session"
    let line =
      #"{"schema":"autosali.provmo.v1","sessionId":"\#(tag)","kind":"\#(kind)","source":"\#(source)"\#(extra)}"#
    var block: [String: Any] = [
      "schema": "autosali.provmo.v1", "sessionId": tag, "at": 110, "through": 9,
      "sha256": first
        ? "d52b5a6eacf7b251245afdf4af4be856acd204b7f4736e52ad54688e28fe509a"
        : "ef38e6245cd702e7123d87b91a3bb2e31994356b499e4aa050fc4dc3a91dc252",
      "lines": [line],
    ]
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
