import AutoSaliCore
import Foundation

/// 仅联调隔离目录。两轮发布用同一进程和同一个已编译的客户端。
@main struct ComponentCheck {
  static func main() async throws {
    let root = URL(fileURLWithPath: CommandLine.arguments[1])
    let models = UpdateClient(root: root)
    let strategies = StrategyClient(root: root)
    let check = UpdateRequest(op: "checkComponents", channel: .model)
    let status = UpdateRequest(op: "status", channel: .model)
    func send(_ request: UpdateRequest) async throws -> UpdateReply {
      let result = try await models.run(request) { _ in }
      guard result.ok == true, result.state?.components != nil,
        result.nextStep(after: request) == nil else {
        throw ClientError.rejected(result.message ?? "更新应答异常")
      }
      return result
    }
    func choose(_ state: ModelCatalog, _ version: String, _ op: String) async throws -> ModelCatalog {
      guard let row = state.rows.first(where: { $0.version == version }),
        var request = state.request(for: row), !request.confirmed, request.op == op
      else { throw ClientError.mismatch }
      request.confirmed = true
      let reply = try await send(request)
      guard let updated = reply.state?.components, updated.token != state.token,
        updated.rows.contains(where: { $0.version == version && $0.installed }),
        updated.selected == (op == "installComponent" ? state.selected : row.digest)
      else { throw ClientError.mismatch }
      return updated
    }

    if CommandLine.arguments.contains("--legacy") {
      var unified = UpdateRequest(op: "installUnified", channel: .model)
      unified.confirmed = true
      let original = try await send(unified)
      guard original.state?.unifiedReady == true, original.state?.model == nil else {
        throw ClientError.mismatch
      }
      let legacy = try await send(check)
      guard let offer = legacy.offer, let state = legacy.state, offer.canInstallSimulation(on: state)
      else { throw ClientError.mismatch }
      var install = UpdateRequest(op: "installSimulation", channel: .model)
      install.offer = offer
      install.confirmed = true
      guard try await send(install).state?.simulationReady == true else { throw ClientError.mismatch }
      print("原双周期 0.1 → 签名主线无新目录 → 固定 0.2 已通过")
    }

    var profiles = try await strategies.run(.check)
    for edition in [StrategyEdition.previous, .current] {
      guard let row = profiles.options(edition).first(where: { $0.rule.id == "balanced" })
      else { throw ClientError.mismatch }
      let saved = try await strategies.run(profiles.confirmation(.install, row: row))
      guard let ready = saved.rows.first(where: { $0.digest == row.digest && $0.installed })
      else { throw ClientError.mismatch }
      profiles = try await strategies.run(saved.confirmation(.select, row: ready))
    }
    guard profiles.choice?.rule.edition == .current, profiles.componentRevision == nil
    else { throw ClientError.mismatch }
    print("历史签名目录 · 0.3 和 0.4 已安装，当前偏好为 0.4")

    for (index, versions) in [("8.2.1", "8.7.1"), ("9.0.0", "8.9.0")].enumerated() {
      try Data(String(index + 1).utf8).write(to: root.appendingPathComponent("revision"))
      guard let catalog = try await send(check).state?.components,
        let first = catalog.rows.first, first.version == versions.0,
        first.horizons.sorted() == [180, 86400], !first.legacy else { throw ClientError.mismatch }
      if index == 1 {
        guard first.runtime == "standardized-linear-ppm.v1", first.lookbacks == [61,25],
          first.inputs?.first == ["simpleReturn.60","ethReturn.30"], first.outputs?.last == ["pUp"]
        else { throw ClientError.mismatch }
      }
      let installed = try await choose(catalog, versions.0, "installComponent")
      let selected = try await choose(installed, versions.0, "selectComponent")
      guard selected.current?.version == versions.0 else { throw ClientError.mismatch }

      let offered = try await strategies.run(.check)
      if index == 0 && offered.selected != profiles.selected { throw ClientError.mismatch }
      guard offered.componentRevision == index + 1, offered.versions.first == versions.1, offered.options(.current).count == 4,
        offered.options(.previous).count == 4, let row = offered.options(version: versions.1).first,
        row.rule.maxPositions == 4, row.rule.parameters, row.rule.exits
      else { throw ClientError.mismatch }
      let saved = try await strategies.run(offered.confirmation(.install, row: row))
      guard saved.selected == offered.selected, let target = saved.options(version: versions.1).first
      else { throw ClientError.mismatch }
      let next = try await strategies.run(saved.confirmation(.select, row: target))
      guard next.choice?.digest == row.digest else { throw ClientError.mismatch }
      print("第 \(index + 1) 轮核验通过 · 模型 \(versions.0) · 策略 \(versions.1)")
    }
    try Data("offline".utf8).write(to: root.appendingPathComponent("revision"))
    guard let installed = try await send(status).state?.components,
      let original = try await strategies.run(.status).options(version: "8.7.1").first
    else { throw ClientError.mismatch }
    let state = try await strategies.run(.status)
    let old = try await strategies.run(state.confirmation(.rollback, row: original))
    guard old.choice?.digest == original.digest else { throw ClientError.mismatch }
    var legacy = old
    for edition in [StrategyEdition.current, .previous] {
      guard let target = legacy.options(edition).first(where: { $0.installed })
      else { throw ClientError.mismatch }
      legacy = try await strategies.run(legacy.confirmation(.select, row: target))
      guard legacy.choice?.rule.edition == edition else { throw ClientError.mismatch }
    }
    print("断网切回策略 0.4 和 0.3 通过")
    let prior = try await choose(installed, "8.2.1", "rollbackComponent")
    if CommandLine.arguments.contains("--legacy") {
      let simulation = try await choose(prior, "0.2", "selectComponent")
      _ = try await choose(simulation, "0.1", "selectComponent")
      guard try await send(status).state?.installedModel == "0.1" else { throw ClientError.mismatch }
    }
    print("断网回退及重载通过，无会话、账户或委托请求")
  }
}
