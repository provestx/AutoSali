import AutoSaliCore
import Foundation
import XCTest

final class ReleaseTests: XCTestCase {
  func testModelEvidence() throws {
    let m = try ProvMO.reference()
    XCTAssertEqual(m.weights.count, 6)
    XCTAssertEqual(m.manifest.version, "0.1")
    XCTAssertEqual(m.evaluation.blocks.count, 20)
    XCTAssertEqual(m.evaluation.calibration.compactMap(\.mean).count, 4)
    XCTAssertEqual(m.evaluation.candidate.errorCount, 1503)
    XCTAssertGreaterThan(try XCTUnwrap(m.manifest.evaluation["holdout24"]).delta, 0)
    XCTAssertGreaterThan(try XCTUnwrap(m.manifest.evaluation["forward26"]).delta, 0)
    XCTAssertEqual(try Data(contentsOf: XCTUnwrap(ProvMO.source)).count, 1089)
  }

  func testLegacyHomeAndConflicts() throws {
    let file = FileManager.default
    let root = file.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try file.createDirectory(at: root, withIntermediateDirectories: false)
    defer { try? file.removeItem(at: root) }
    XCTAssertEqual(Client.location(home: root, environment: [:])?.lastPathComponent, ".autosali")
    try file.createDirectory(
      at: root.appendingPathComponent(".autookx"), withIntermediateDirectories: false)
    XCTAssertEqual(Client.location(home: root, environment: [:])?.lastPathComponent, ".autookx")
    try file.createDirectory(
      at: root.appendingPathComponent(".autosali"), withIntermediateDirectories: false)
    XCTAssertNil(Client.location(home: root, environment: [:]))
    XCTAssertNil(
      Client.location(home: root, environment: ["AUTOSALI_HOME": "/a", "AUTOOKX_HOME": "/b"]))
  }
}
