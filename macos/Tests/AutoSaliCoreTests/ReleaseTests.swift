import AutoSaliCore
import Foundation
import XCTest

final class ReleaseTests: XCTestCase {
  func testSimulationUpgradeWithoutStandaloneDailyAndOfflineRollback() throws {
    let digest = String(repeating: "a", count: 64)
    let commit = String(repeating: "b", count: 40)
    let decoder = JSONDecoder()
    decoder.keyDecodingStrategy = .convertFromSnakeCase
    func reply(_ fields: String) throws -> UpdateReply {
      try decoder.decode(UpdateReply.self, from: Data("""
        {"ok":true,"offer":{"version":"0.2","commit":"\(commit)","bytes":428842,
        "manifestSha256":"\(digest)","modelSha256":"\(digest)","digest":"\(digest)"},
        "state":{"software":"0.6.3","events":[],"running":false,"canRevertModel":false,
        "unifiedBuild":"0.1-unified-r1"\(fields)}}
        """.utf8))
    }
    let old = try reply("")
    let state = try XCTUnwrap(old.state)
    let offer = try XCTUnwrap(old.offer)
    XCTAssertNil(state.model)
    XCTAssertTrue(state.unifiedReady)
    XCTAssertEqual(state.installedModel, "0.1")
    XCTAssertTrue(offer.canInstallSimulation(on: state))
    var request = UpdateRequest(op: "installSimulation", channel: .model)
    request.confirmed = true
    request.offer = offer
    let encoded = try JSONEncoder().encode(request)
    let object = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
    XCTAssertEqual(Set(object.keys), ["confirmed", "channel", "op", "offer"])
    XCTAssertEqual((object["offer"] as? [String: Any])?["digest"] as? String, digest)
    let updated = try XCTUnwrap(reply(#","simulationBuild":"0.2-simulation-r1""#).state)
    XCTAssertTrue(updated.simulationReady)
    XCTAssertEqual(updated.installedModel, "0.2")
    XCTAssertFalse(offer.canInstallSimulation(on: updated))
    let damaged = try XCTUnwrap(reply(#","simulationDamaged":true"#).state)
    XCTAssertEqual(damaged.installedModel, "0.1")
    XCTAssertTrue(offer.canInstallSimulation(on: damaged))
  }

  func testOnlyConfirmedPreparedSoftwareCanChainIntoActivation() throws {
    func result(_ version: String, enabled: Bool = true, ok: Bool = true) throws -> UpdateReply {
      let payload = Data("""
        {"ok":\(ok),"state":{"software":"0.6.2","installed":"\(version)","canActivate":\(enabled),
        "events":[],"running":true,"canRevertModel":false}}
        """.utf8)
      return try JSONDecoder().decode(UpdateReply.self, from: payload)
    }
    var request = UpdateRequest(op: "install", channel: .software)
    let state = try result("0.6.3")
    XCTAssertNil(state.nextStep(after: request))
    request.confirmed = true
    XCTAssertNil(state.nextStep(after: request))
    request.restart = true
    let restart = try XCTUnwrap(state.nextStep(after: request))
    XCTAssertEqual(restart.op, "activate")
    XCTAssertEqual(restart.target, "0.6.3")
    XCTAssertTrue(restart.confirmed)
    XCTAssertNil(state.nextStep(after: restart))
    XCTAssertNil(try result("0.6.3", ok: false).nextStep(after: request))
    XCTAssertNil(try result("0.6.3", enabled: false).nextStep(after: request))
    XCTAssertNil(try result("0.6.2").nextStep(after: request))
    request.offer = try JSONDecoder().decode(Offer.self, from: Data(
      #"{"version":"0.6.4","commit":"new"}"#.utf8))
    XCTAssertNil(state.nextStep(after: request))
    var model = UpdateRequest(op: "install", channel: .model)
    model.confirmed = true
    model.restart = true
    XCTAssertNil(state.nextStep(after: model))
  }

  func testWindowReadinessOnlyWritesFreshLocalToken() throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let run = root.appendingPathComponent("run")
    try fm.createDirectory(at: run, withIntermediateDirectories: true)
    defer { try? fm.removeItem(at: root) }
    let client = Client(directory: root)
    client.windowReady(arguments: ["--autosali-window=../bad"])
    XCTAssertTrue(try fm.contentsOfDirectory(atPath: run.path).isEmpty)
    let token = UUID().uuidString.lowercased()
    let file = run.appendingPathComponent("window-" + token)
    client.windowReady(arguments: ["--autosali-window=" + token])
    XCTAssertEqual(try Data(contentsOf: file), Data("ready".utf8))
    try Data("preserve".utf8).write(to: file)
    client.windowReady(arguments: ["--autosali-window=" + token])
    XCTAssertEqual(try Data(contentsOf: file), Data("preserve".utf8))
  }

  func testOnlyInterruptedConfirmedSoftwareDownloadKeepsOffer() throws {
    let decoder = JSONDecoder()
    func reply(_ retry: String, installed: String = "null") throws -> UpdateReply {
      let data = Data(
        """
        {"ok":false,"retryable":\(retry),"state":{"software":"0.5.2","installed":\(installed),
          "events":[],"running":false,"canRevertModel":false,"softwareSummary":"复用 156 个文件"}}
        """.utf8)
      return try decoder.decode(UpdateReply.self, from: data)
    }
    let interrupted = try reply("true")
    XCTAssertEqual(interrupted.state?.softwareSummary, "复用 156 个文件")
    let payload = Data(
      """
      {"version":"0.5.3","commit":"release","bytes":120,"digest":"\(String(repeating: "a", count: 64))"}
      """.utf8)
    var request = UpdateRequest(op: "install", channel: .software)
    request.offer = try decoder.decode(Offer.self, from: payload)
    XCTAssertFalse(interrupted.canRetryDownload(request))
    request.confirmed = true
    XCTAssertTrue(interrupted.canRetryDownload(request))
    XCTAssertFalse(try reply("false").canRetryDownload(request))
    XCTAssertFalse(try reply("true", installed: "\"0.5.3\"").canRetryDownload(request))
    request.file = "/fixture.zip"
    XCTAssertFalse(interrupted.canRetryDownload(request))
  }

  func testOfferRequiresValidDigestNewerVersionAndNoPendingInstall() throws {
    func state(_ installed: String = "null") throws -> UpdateStatus {
      let data = Data(
        """
        {"software":"0.5.2","installed":\(installed),"events":[],"running":false,"canRevertModel":false}
        """.utf8)
      return try JSONDecoder().decode(UpdateStatus.self, from: data)
    }
    func offer(_ version: String, _ digest: String = String(repeating: "a", count: 64)) throws
      -> Offer
    {
      let data = Data(
        """
        {"version":"\(version)","commit":"release","bytes":120,"digest":"\(digest)"}
        """.utf8)
      return try JSONDecoder().decode(Offer.self, from: data)
    }
    let next = try offer("0.5.3")
    XCTAssertTrue(try next.canInstall(.software, on: state()))
    XCTAssertTrue(try next.canInstall(.software, on: state("\"0.5.0\"")))
    XCTAssertFalse(try next.canInstall(.software, on: state("\"0.5.3\"")))
    XCTAssertFalse(try offer("0.5.2").canInstall(.software, on: state()))
    XCTAssertFalse(try offer("0.5.3", "invalid").canInstall(.software, on: state()))
    XCTAssertTrue(try offer("0.1").canInstall(.model, on: state()))
    var action = UpdateRequest(op: "install", channel: .software)
    action.offer = next
    XCTAssertFalse(action.confirmed)
    action.confirmed = true
    let json = try XCTUnwrap(
      JSONSerialization.jsonObject(with: JSONEncoder().encode(action)) as? [String: Any])
    XCTAssertNil(json["digest"])
    XCTAssertEqual((json["offer"] as? [String: Any])?["digest"] as? String, next.digest)
  }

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
        {"software":"0.5.2","events":[],"running":false,"canRevertModel":false,"damaged":\(damaged)}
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
