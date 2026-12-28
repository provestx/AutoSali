import AutoSaliCore
import Foundation
import XCTest

final class OperationsAuditTests: XCTestCase {
  // 北京 2024-01-01 00:00:01。只使用 0700 临时目录和合成字段。
  private let now = Date(timeIntervalSince1970: 1_704_038_401)
  private func root() throws -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: false,
      attributes: [.posixPermissions: 0o700])
    addTeardownBlock { try FileManager.default.removeItem(at: url) }
    return url
  }

  private func fault(recovered: Bool) throws -> RunDiagnostic {
    var fields: [String: Any] = [
      "faultStage": "account", "faultKind": "balance", "faultCheck": "time_usdt_ahead",
      "faultCount": 3, "faultHTTP": 200, "faultEndpoint": "BALANCE", "faultCode": "50102",
      "faultFirst": 1704038399000, "faultLast": 1704038400000, "faultPending": false,
      "faultRequestId": String(repeating: "a", count: 32),
      "uid": "never-share", "secret": "/Users/never-share",
    ]
    if recovered { fields["faultRecovered"] = 1704038401000 }
    return try JSONDecoder().decode(RunDiagnostic.self, from: JSONSerialization.data(withJSONObject: fields))
  }

  func testRetentionAcrossRestartsDaysAndStrictProjection() async throws {
    let dir = try root()
    let journal = OperationsAudit(root: dir)
    let empty = dir.appendingPathComponent("empty.jsonl")
    let zero = try await journal.export(day: nil, to: empty, now: now.addingTimeInterval(-32 * 86400))
    XCTAssertEqual(zero.count, 0)
    XCTAssertFalse(FileManager.default.fileExists(atPath: empty.path))
    journal.record(.software, .backup, .started, now: now.addingTimeInterval(-31 * 86400))
    journal.record(.software, .install, .succeeded, version: "0.5.18", now: now.addingTimeInterval(-2))
    journal.record(.diagnostic, .incident, .failed, diagnostic: try fault(recovered: false),
      now: now.addingTimeInterval(-2))
    journal.record(.diagnostic, .incident, .recovered, diagnostic: try fault(recovered: true), now: now)
    journal.record(.model, .installUnified, .failed, version: "/Users/never-share", now: now)
    journal.record(.strategy, .select, .succeeded, version: "3.0.0", now: now)
    let file = dir.appendingPathComponent("ops.jsonl")
    let saved = try await journal.export(day: nil, to: file, now: now)
    XCTAssertEqual(saved.count, 5)
    XCTAssertEqual(saved.dates, 2)
    let folder = dir.appendingPathComponent("operations")
    let log = folder.appendingPathComponent("2024-01-01.jsonl")
    XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: folder.path).count, 2)
    for item in [file, folder, log] {
      let attrs = try FileManager.default.attributesOfItem(atPath: item.path)
      XCTAssertEqual((attrs[.posixPermissions] as? NSNumber)?.intValue, item == folder ? 0o700 : 0o600)
      if item != folder {
        let text = try String(contentsOf: item, encoding: .utf8)
        XCTAssertFalse(text.contains("never-share"))
        XCTAssertFalse(text.contains("faultRequestId"))
        XCTAssertFalse(text.contains(String(repeating: "a", count: 32)))
        XCTAssertTrue(text.contains("time_usdt_ahead"))
        XCTAssertTrue(text.contains("50102"))
      }
    }
    let raw = try Data(contentsOf: log)
    // 插入伪造的额外键、无效动作和旧格式记录，导出必须重新投影。
    var altered = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(raw.split(separator:10)[0])) as? [String: Any])
    altered["secret"] = "never-share"
    altered["beijing"] = "never-share"
    var append = try JSONSerialization.data(withJSONObject: altered) + Data([10])
    altered["action"] = "never-share"
    append += try JSONSerialization.data(withJSONObject: altered) + Data("\nbad\n".utf8)
    try (raw + append).write(to: log)
    let other = OperationsAudit(root: dir)
    let day = dir.appendingPathComponent("day.jsonl")
    let result = try await other.export(day: now, to: day, now: now)
    XCTAssertEqual(result.count, 4)
    XCTAssertEqual(result.skipped, 2)
    let text = try String(contentsOf: day, encoding: .utf8)
    XCTAssertFalse(text.contains("never-share"))
    XCTAssertTrue(text.contains("2024-01-01 00:00:01"))
    XCTAssertTrue(text.contains(#""complete":false"#))
    XCTAssertTrue(text.contains(#""skipped":2"#))
    XCTAssertFalse(text.contains("0.5.18"))
  }

  func testRefusesUnsafeFilesNoOverwrite() async throws {
    let dir = try root()
    let file = dir.appendingPathComponent("saved.jsonl")
    try Data("existing".utf8).write(to: file)
    let journal = OperationsAudit(root: dir)
    journal.record(.application, .launch, .observed, now: now)
    do {
      _ = try await journal.export(day: nil, to: file, now: now)
      XCTFail("不得覆盖文件")
    } catch {}
    let log = dir.appendingPathComponent("operations/2024-01-01.jsonl")
    try FileManager.default.removeItem(at: log)
    try FileManager.default.createSymbolicLink(at: log, withDestinationURL: file)
    journal.record(.market, .connection, .available, now: now)
    let output = dir.appendingPathComponent("other.jsonl")
    do {
      _ = try await journal.export(day: nil, to: output, now: now)
      XCTFail("不得跟随符号链接")
    } catch {}
    XCTAssertFalse(FileManager.default.fileExists(atPath: output.path))
    XCTAssertEqual(try Data(contentsOf: file), Data("existing".utf8))
    XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: dir.path).count, 2)
  }

  func testDailyLimitStopsAppendingButKeepsEarlierEventsExportable() async throws {
    let dir = try root()
    let journal = OperationsAudit(root: dir)
    journal.record(.backend, .connection, .available, now: now)
    _ = try await journal.export(day: nil, to: dir.appendingPathComponent("first.jsonl"), now: now)
    let log = dir.appendingPathComponent("operations/2024-01-01.jsonl")
    let handle = try FileHandle(forWritingTo: log)
    try handle.truncate(atOffset: 8_388_608)
    try handle.close()
    journal.record(.market, .connection, .available, now: now)
    let summary = try await journal.export(day: nil, to: dir.appendingPathComponent("full.jsonl"), now: now)
    XCTAssertEqual(summary.count, 1)
    XCTAssertEqual(summary.failedWrites, 1)
    XCTAssertEqual(summary.skipped, 1)
  }
}
