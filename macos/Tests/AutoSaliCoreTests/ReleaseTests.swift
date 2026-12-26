import AutoSaliCore
import Foundation
import XCTest

final class ReleaseTests: XCTestCase {
  func testModelOfferRoundTripAndVersionComparison() throws {
    let data = Data(
      """
      {"version":"0.10","commit":"abc","bytes":120,"digest":"zip",
       "manifestSha256":"manifest","modelSha256":"model"}
      """.utf8)
    let decoder = JSONDecoder()
    decoder.keyDecodingStrategy = .convertFromSnakeCase
    let offer = try decoder.decode(Offer.self, from: data)
    XCTAssertTrue(offer.newer(than: "0.9.5"))
    XCTAssertFalse(offer.newer(than: "0.10.0"))
    var install = UpdateRequest(op: "install", channel: .model)
    install.offer = offer
    let dict = try XCTUnwrap(
      JSONSerialization.jsonObject(with: JSONEncoder().encode(install)) as? [String: Any])
    XCTAssertEqual(dict["confirmed"] as? Bool, false)
    XCTAssertEqual(
      dict["offer"] as? NSDictionary, try JSONSerialization.jsonObject(with: data) as? NSDictionary)
  }

  func testEmptyAndDamagedModelStates() throws {
    for damaged in [true, false] {
      let data = Data(
        """
        {"software":"0.5.0","events":[],"running":false,"canRevertModel":false,"damaged":\(damaged)}
        """.utf8)
      let status = try JSONDecoder().decode(UpdateStatus.self, from: data)
      XCTAssertNil(status.model)
      XCTAssertEqual(status.damaged, damaged)
      XCTAssertFalse(status.canRevertModel)
    }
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
