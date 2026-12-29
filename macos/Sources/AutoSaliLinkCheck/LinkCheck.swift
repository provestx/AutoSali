import AutoSaliCore
import Foundation

// 仅由 verify_link.py 在临时目录生成的一次性服务中运行。
@main
struct LinkCheck {
  static func main() async throws {
    let fixture = CommandLine.arguments.count == 3 && CommandLine.arguments.last == "--fixture"
    guard CommandLine.arguments.count == 2 || fixture else { throw ClientError.mismatch }
    let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
    guard directory.lastPathComponent.hasPrefix("link-"),
      FileManager.default.fileExists(atPath: directory.appendingPathComponent("test-only").path)
    else { throw ClientError.mismatch }
    let client = Client(directory: directory)
    if fixture {
      let observation = try await client.demoObserve(DemoObserveQuery())
      guard let session = observation.session, session.source == .fixture,
        observation.curve.last?.available == "8500", observation.positions?.isEmpty == true
      else { throw ClientError.mismatch }
      for kind in [DemoObservation.Kind.order, .fill, .risk] {
        let page = try await client.demoObserve(DemoObserveQuery(sessionId: session.id, kind: kind))
        guard page.events.count == (kind == .risk ? 1 : 2),
          page.events.allSatisfy({ $0.kind == kind && $0.source == .fixture })
        else { throw ClientError.mismatch }
        if kind == .fill {
          guard let event = page.events.first, let decision = event.decisionId,
            let stamp = event.originAt, stamp < event.at, event.quantity == "1"
          else { throw ClientError.mismatch }
          let trace = try await client.demoObserve(DemoObserveQuery(sessionId: session.id, decisionId: decision))
          guard trace.events.count == 4, trace.events.allSatisfy({ $0.decisionId == decision }) else {
            throw ClientError.mismatch
          }
        }
      }
      print("已核对委托、逐笔成交与风控筛选，关联追踪区分成交和记录时间")
      let summary = try await DemoResearch.save(
        session: session, to: directory.appendingPathComponent("fixture.jsonl")
      ) { try await client.demoObserve($0) }
      guard summary.fills == 2, summary.labels == 0, summary.count == observation.events.count
      else { throw ClientError.mismatch }
      print("已核对模拟盘观察、账户夹具及本机脱敏导出")
      return
    }
    func state() async throws -> Snapshot {
      guard let data = try await client.request(.snapshot).data,
        !data.orderAccess, data.accountRequested == false, data.checks?.count == 7
      else { throw ClientError.mismatch }
      return data
    }
    func confirm(_ action: Action, _ version: Int? = nil) async throws {
      guard let token = try await client.request(.prepare(action, version: version)).token
      else { throw ClientError.mismatch }
      _ = try await client.request(.confirm(token))
      do {
        _ = try await client.request(.confirm(token))
        throw ClientError.mismatch
      } catch ClientError.rejected {
        return
      }
    }
    let before = try await state()
    guard let demo = before.demo, demo.source == .local, demo.state == .idle,
      demo.configured == false, demo.canStart == false, !demo.verified, demo.orderAccess == false,
      let revision = demo.revision, revision.count == 32,
      try await client.demoObserve(DemoObserveQuery()).sessions.isEmpty
    else { throw ClientError.mismatch }
    do {
      try await client.demoSession(.start, revision: revision)
      throw ClientError.mismatch
    } catch DemoSessionFault.conflict {}
    print("已核对专户默认状态、观察空态和未配置拒绝启动")
    guard before.versions.isEmpty && before.positions.isEmpty && before.drill == nil
    else { throw ClientError.mismatch }
    _ = try await client.request(.save(Parameters()))
    guard let draft = try await state().versions.first, draft.kind == "draft"
    else { throw ClientError.mismatch }
    try await confirm(.publish, draft.id)
    guard let published = try await state().versions.first, published.kind == "publish"
    else { throw ClientError.mismatch }
    try await confirm(.rollback, published.id)
    guard try await state().versions.first?.kind == "rollback" else { throw ClientError.mismatch }
    print("已核对草稿、发布、回滚和一次性确认")
    _ = try await client.request(.drill)
    guard try await state().drill?.complete == true else { throw ClientError.mismatch }
    try await confirm(.exercise)
    guard let holding = try await state().positions.first, holding.qty == "60", holding.protected
    else { throw ClientError.mismatch }
    try await confirm(.emergency)
    guard let intent = try await state().pending.first, intent.qty == "60", intent.reduce
    else { throw ClientError.mismatch }
    try await confirm(.settle)
    let after = try await state()
    guard after.pending.isEmpty, after.positions.isEmpty else { throw ClientError.mismatch }
    print("已核对双向演练、持仓保护、只减仓和零仓结案")
    guard Client.location()?.standardizedFileURL.path == directory.standardizedFileURL.path else {
      throw ClientError.mismatch
    }
    let helper = UpdateClient(root: URL(fileURLWithPath: FileManager.default.currentDirectoryPath))
    func check(_ req: UpdateRequest) async throws -> UpdateStatus {
      let result = try await helper.run(req) { label in print(label) }
      guard result.ok == true, let info = result.state else {
        print(result.message ?? "维护请求错误")
        throw ClientError.mismatch
      }
      return info
    }
    var backup = UpdateRequest(op: "backup", channel: .software)
    backup.confirmed = true
    let status = try await check(backup)
    guard status.running && !status.events.isEmpty else { throw ClientError.mismatch }
    let zip = ProcessInfo.processInfo.environment["AUTOSALI_CHECK_PACKAGE"]
    let github = ProcessInfo.processInfo.environment["AUTOSALI_CHECK_GITHUB"] == "1"
    if zip != nil || github {
      guard status.model == nil else { throw ClientError.mismatch }
      var install = UpdateRequest(op: "install", channel: .model)
      if github {
        for channel in [Channel.software, .model] {
          let result = try await helper.run(UpdateRequest(op: "check", channel: channel)) {
            print($0)
          }
          guard result.ok == true, let offer = result.offer,
            offer.digest?.count == 64, (offer.bytes ?? 0) > 0
          else {
            print(result.message ?? "版本检查失败")
            throw ClientError.mismatch
          }
          print(channel.rawValue, offer.version, offer.commit)
          if channel == .model {
            guard offer.canInstall(.model, on: status) else { throw ClientError.mismatch }
            install.offer = offer
          }
        }
      } else {
        install.file = zip
      }
      install.confirmed = true
      let state = try await check(install)
      if let offer = install.offer, offer.canInstall(.model, on: state) {
        throw ClientError.mismatch
      }
      guard let card = state.model, card.manifest.version == "0.1",
        card.weights.count == 6, card.evaluation.blocks.count == 20,
        card.evaluation.calibration.compactMap(\.mean).count == 4,
        card.evaluation.candidate.errorCount == 1503,
        card.replay.count == 2800, card.replay.brier == 0.258810405625,
        card.replay.sampleId == "BTC-USDT-SWAP@2024-09-01",
        card.replay.probability == 0.479415122105,
        card.manifest.files["model.json"]?.sha256
          == "2205ac66739b58f21deadb44be8f6fc4ee16c6ab7dced2653ffaaaae0fcfa923"
      else { throw ClientError.mismatch }
      var predict = UpdateRequest(op: "predict", channel: .model)
      predict.digest = card.digest
      predict.sample = "ETH-USDT-SWAP@2024-09-01"
      let replay = try await check(predict)
      guard replay.model?.replay.sampleId == predict.sample else { throw ClientError.mismatch }
      var invalid = install
      invalid.digest = String(repeating: "0", count: 64)
      let rejected = try await helper.run(invalid) { _ in }
      guard rejected.ok == false, rejected.state?.model?.digest == card.digest
      else { throw ClientError.mismatch }
      var revert = UpdateRequest(op: "revert", channel: .model)
      revert.confirmed = true
      let reset = try await check(revert)
      guard reset.model == nil && reset.previousModel?.digest == card.digest else {
        throw ClientError.mismatch
      }
      let restored = try await check(revert)
      guard restored.model?.digest == card.digest else { throw ClientError.mismatch }
      print("已核对更新进程、真实模型导入、历史推理、坏摘要拒绝、撤销及离线恢复")
    }
  }
}
