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

    if FileManager.default.fileExists(atPath: root.appendingPathComponent("historical").path) {
      let marker = root.appendingPathComponent("revision")
      try Data("replay".utf8).write(to: marker)
      let before = try await send(status).state?.installedModel
      let listing = try await send(UpdateRequest(op: "checkReplay", channel: .model))
      guard var install = listing.state?.historical?.download, !install.confirmed
      else { throw ClientError.mismatch }
      install.confirmed = true
      let cached = try await send(install)
      guard let study = cached.state?.historical, study.verified == 8,
        study.first == "2026-05", study.last == "2026-07", let request = study.replay(),
        var back = study.revert, cached.state?.installedModel == before
      else { throw ClientError.mismatch }
      try Data("offline".utf8).write(to: marker)
      guard try await send(request).state?.historical?.example?.decisionSource == "H-B-LGB-cost-W24"
      else { throw ClientError.mismatch }
      back.confirmed = true
      let restored = try await send(back)
      guard restored.state?.historical?.offer == nil, restored.state?.installedModel == before
      else { throw ClientError.mismatch }
      try Data("legacy".utf8).write(to: marker)
      print("历史发布源 → 0.2.1 独立下载 → 8/8 → 断网复算与回退，原模型未变")
    }

    if FileManager.default.fileExists(atPath: root.appendingPathComponent("deployment").path) {
      let marker = root.appendingPathComponent("revision")
      try Data("deployment".utf8).write(to: marker)
      let before = try await send(status).state?.installedModel
      let listing = try await send(UpdateRequest(op: "checkDeployment", channel: .model))
      guard var action = listing.state?.deployment?.installation, !action.confirmed
      else { throw ClientError.mismatch }
      action.confirmed = true
      let installed = try await send(action)
      guard let catalog = installed.state?.deployment, var back = catalog.removal,
        let item = catalog.usable(at: 1798555500000),
        item.digest == [2: "da1a44dded156a531c9e6f7133a6d438c7d47f8a4f8f1ecfc03abc2bc07c6b98",
                        3: "4e5dae647d370ed9ee55d1b439bb3ae42f1192ac29080beb5a85cf97e567c669",
                        4: "9b4085cbbd1a98f50d7069dba556258fa5e9fe6085c399491c61ee61a303bb3c"][item.revision],
        installed.state?.installedModel == before else { throw ClientError.mismatch }
      try Data("offline".utf8).write(to: marker)
      guard try await send(status).state?.deployment?.installed?.digest == item.digest
      else { throw ClientError.mismatch }
      back.confirmed = true
      let restored = try await send(back)
      guard restored.state?.deployment?.installed == nil, restored.state?.installedModel == before
      else { throw ClientError.mismatch }
      guard var rollback = restored.state?.deployment?.rollback else { throw ClientError.mismatch }
      rollback.confirmed = true
      guard try await send(rollback).state?.deployment?.installed?.digest == item.digest
      else { throw ClientError.mismatch }
      print("签名部署 \(item.build) → 安装 → 断网重载 → 停用与恢复，原版选择保持不变")
      try Data("legacy".utf8).write(to: marker)
      if CommandLine.arguments.contains("--deployment-only") { return }
    }

    if FileManager.default.fileExists(atPath: root.appendingPathComponent("official").path) {
      let marker = root.appendingPathComponent("revision")
      try Data("official".utf8).write(to: marker)
      var profiles = try await strategies.run(.check)
      let rows = profiles.rows.filter { $0.rule.intent && $0.rule.horizons == [900] }
      guard rows.contains(where: { $0.digest == "05d793443616577d7d34144a8c62e2d6e1428869923fefd914d701b5bb0bda73" }) else { throw ClientError.mismatch }
      for row in rows {
        let previous = profiles.selected
        let saved = try await strategies.run(profiles.confirmation(.install, row: row))
        guard let plan = saved.rows.first(where: { $0.digest == row.digest && $0.installed }),
          plan.rule.maxPositions == 5, saved.selected == previous else { throw ClientError.mismatch }
        profiles = try await strategies.run(saved.confirmation(.select, row: plan))
        guard profiles.choice?.digest == row.digest, profiles.previous == previous,
          profiles.choice?.rule.title == row.rule.title else { throw ClientError.mismatch }
        print("逐项安装并选择 \(plan.rule.title) · \(plan.rule.version) · \(plan.digest.prefix(12))")
      }
      try Data("offline".utf8).write(to: marker)
      let local = try await strategies.run(.status)
      guard local.choice?.digest == profiles.selected, local.choice != nil else { throw ClientError.mismatch }
      if let prior = local.rows.first(where: { $0.digest == local.previous }) {
        let restored = try await strategies.run(local.confirmation(.rollback, row: prior))
        guard restored.choice?.digest == prior.digest else { throw ClientError.mismatch }
      } else if rows.count > 1 { throw ClientError.mismatch }
      print("900 秒策略 \(rows.count) 项 · 断网读取选择及可用回退")
      return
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
    for (rev, version) in [("3", "9.1.0"), ("4", "9.1.1")] {
      try Data(rev.utf8).write(to: root.appendingPathComponent("revision"))
      guard let catalog = try await send(check).state?.components else { throw ClientError.mismatch }
      let saved = try await choose(catalog, version, "installComponent")
      let selected = try await choose(saved, version, "selectComponent")
      guard selected.current?.observation == 900,
        selected.changingObservation(to: 300) == nil,
        selected.changingObservation(to: 1800) == nil else { throw ClientError.mismatch }
      if rev == "3" {
        guard var request = selected.changingObservation(to: 180), !request.confirmed
        else { throw ClientError.mismatch }
        request.confirmed = true
        guard let changed = try await send(request).state?.components,
          changed.current?.observation == 180, changed.previous == selected.previous
        else { throw ClientError.mismatch }
      } else if selected.changingObservation(to: 180) != nil { throw ClientError.mismatch }
      print("同一客户端装入合成模型 \(version)，900 秒观察能力已核验")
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
    let restored = try await choose(installed, "9.1.0", "rollbackComponent")
    guard restored.current?.observation == 180 else { throw ClientError.mismatch }
    let prior = try await choose(restored, "8.2.1", "selectComponent")
    if CommandLine.arguments.contains("--legacy") {
      let simulation = try await choose(prior, "0.2", "selectComponent")
      _ = try await choose(simulation, "0.1", "selectComponent")
      guard try await send(status).state?.installedModel == "0.1" else { throw ClientError.mismatch }
    }
    print("断网回退及重载通过，无会话、账户或委托请求")
    let marker = root.appendingPathComponent("revision")
    for (rev, version, seconds) in [("5","43.0.1",900), ("6","43.0.2",1260)] {
      try Data(rev.utf8).write(to: marker)
      guard let catalog = try await send(check).state?.components else { throw ClientError.mismatch }
      let saved = try await choose(catalog, version, "installComponent")
      let pick = try await choose(saved, version, "selectComponent")
      guard pick.current?.offlineHorizons == [seconds], pick.current?.observationHorizons == [] else { throw ClientError.mismatch }
      let offers = try await strategies.run(.check)
      guard let row = offers.options(version: version).first, row.rule.intent,
        row.rule.supports(seconds, at: 1798555500000), row.rule.maxPositions == 5 else { throw ClientError.mismatch }
      let updated = try await strategies.run(offers.confirmation(.install, row: row))
      guard let target = updated.options(version: version).first, updated.selected == offers.selected else { throw ClientError.mismatch }
      let next = try await strategies.run(updated.confirmation(.select, row: target))
      guard next.choice?.digest == row.digest else { throw ClientError.mismatch }
      print("同一客户端 · 已独立安装和选择 \(version) 预测及意图 · \(seconds) 秒")
    }
    try Data("offline".utf8).write(to: marker)
    let last = try await strategies.run(.status)
    guard let priorRule = last.options(version: "43.0.1").first,
      let lastModel = try await send(status).state?.components else { throw ClientError.mismatch }
    let resume = try await strategies.run(last.confirmation(.rollback, row: priorRule))
    guard resume.choice?.digest == priorRule.digest else { throw ClientError.mismatch }
    _ = try await choose(lastModel, "43.0.1", "rollbackComponent")
    print("断网回退至上一份策略和预测包通过")
  }
}
