#if os(macOS)
  import AppKit
  import AutoSaliCore
  import Combine
  import SwiftUI
  import UniformTypeIdentifiers

  @MainActor enum OperationsLog {
    #if AUTOSALI_MAC_CHECK || STRATEGY_WINDOW
      static let journal = OperationsAudit(root: nil)
    #else
      static let journal = OperationsAudit(root: Client.location())
    #endif

    static func note(
      _ module: OperationsAudit.Module, _ action: OperationsAudit.Action, _ result: OperationsAudit.Result,
      version: String? = nil
    ) {
      journal.record(module, action, result, version: version)
    }

    static func command(_ request: DemoSessionRequest) -> OperationsAudit.Action {
      switch request {
      case .configure: return .configure
      case .verify, .recover: return .verify
      case .delete: return .delete
      case .monitor: return .monitor
      case .pause: return .pause
      case .pair(_, let finish, _), .fifteen(_, let finish): return finish ? .end : .start
      case .end, .resumeNow, .finishNow, .retire: return .end
      default: return .start
      }
    }

    struct Monitor {
      private var connected: Bool?
      private var lastBeat = Date.distantPast
      private var market, verified: Bool?
      private var phase: DemoSessionStatus.Phase?
      private var diagnostic: RunDiagnostic?

      @MainActor mutating func sample(_ snapshot: Snapshot?) {
        let available = snapshot != nil
        if connected != available {
          let up: OperationsAudit.Result = connected == false ? .recovered : .available
          OperationsLog.note(.backend, .connection, available ? up : .unavailable)
          connected = available
          lastBeat = Date()
        } else if Date().timeIntervalSince(lastBeat) >= 300 {
          OperationsLog.note(.backend, .heartbeat, available ? .available : .unavailable)
          lastBeat = Date()
        }
        guard let snapshot else { return }
        if market != snapshot.marketOnline {
          let up: OperationsAudit.Result = market == false ? .recovered : .available
          OperationsLog.note(.market, .connection, snapshot.marketOnline ? up : .unavailable)
          market = snapshot.marketOnline
        }
        guard let status = snapshot.demo, status.source != .fixture else { return }
        if phase != status.state {
          OperationsLog.journal.record(.session, .phase, .observed, phase: status.state)
          phase = status.state
        }
        if verified != status.verified {
          OperationsLog.note(.account, .verification, status.verified ? .succeeded : .unknown)
          verified = status.verified
        }
        if let d = status.fault, diagnostic != d {
          let result: OperationsAudit.Result
          if d.faultRecovered != nil { result = .recovered }
          else if d.interruptedRead && (status.recoveryChecks != nil || status.readOnlyChecks != nil) { result = .retrying }
          else if status.state == .blocked || d.faultPending { result = .blocked }
          else if d.faultRetryAt != nil || status.state == .recovering || status.recoveryChecks != nil { result = .retrying }
          else { result = .failed }
          let module: OperationsAudit.Module
          if d.faultKind == "database" || d.faultStage == "database" { module = .database }
          else if d.faultStage == "market" { module = .market }
          else if ["account", "connect", "bills"].contains(d.faultStage) { module = .account }
          else { module = .diagnostic }
          OperationsLog.journal.record(module, .incident, result, phase: status.state, diagnostic: d)
        }
        diagnostic = status.fault
      }
    }
  }

  @MainActor struct OperationsExport: View {
    private final class Filter: ObservableObject {
      @Published var all = true
      @Published var date = Date()
      @Published var writing = false
      @Published var notice = ""
      @Published var lastWrite: Int?
      @Published var failures = 0
    }
    @StateObject private var filter = Filter()

    var body: some View {
      Panel("运维日志", "仅含管理窗口观察到的启动、后台状态、更新维护、故障与恢复。与交易记录分开，排除原始日志、账户身份和凭据。") {
        HStack {
          Picker("范围", selection: $filter.all) {
            Text("全部可用").tag(true)
            Text("指定日期").tag(false)
          }.pickerStyle(.segmented).frame(width: 200)
          if !filter.all {
            DatePicker("北京", selection: $filter.date, in: ...Date(), displayedComponents: .date)
              .environment(\.timeZone, ShanghaiClock.zone)
              .environment(\.calendar, Calendar(identifier: .gregorian))
          }
          Spacer()
          Button("导出运维日志…") { save() }
            .accessibilityIdentifier("logs.operations.export")
        }.disabled(filter.writing)
        Text("从本版开始按北京时间滚动保留近 30 天，每日最多约 8 MiB。旧版、窗口关闭、采样间隔和写入失败均可能有缺口。只保存到本地，不上传。")
          .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        Text("本次打开后最近写入 " + (filter.lastWrite.map(DemoSessionStatus.eventTime) ?? "尚未确认") +
          " · 写入或轮转失败 " + String(filter.failures) + " 次")
          .font(.caption.monospacedDigit()).foregroundStyle(filter.failures > 0 ? Style.amber : Color.secondary)
        if !filter.notice.isEmpty { Text(filter.notice).textSelection(.enabled) }
      }
      .task {
        while !Task.isCancelled {
          let status = await OperationsLog.journal.writeStatus()
          filter.lastWrite = status.last
          filter.failures = status.failures
          do { try await Task.sleep(for: .seconds(10)) } catch { break }
        }
      }
      .onChange(of: filter.all) { _, _ in filter.notice = "" }
      .onChange(of: filter.date) { _, _ in filter.notice = "" }
    }

    private func save() {
      guard !filter.writing else { return }
      let day = filter.all ? nil : filter.date
      let panel = NSSavePanel()
      panel.title = "导出运维日志"
      panel.message = "仅导出可分享的结构化运维记录。请选择本地非同步目录和新文件名。"
      let stamp = ShanghaiClock.filename(Int(Date().timeIntervalSince1970 * 1000))
      panel.nameFieldStringValue = "AutoSali-运维-北京-\(stamp).jsonl"
      if let type = UTType(filenameExtension: "jsonl") { panel.allowedContentTypes = [type] }
      guard panel.runModal() == .OK, let file = panel.url else { return }
      filter.writing = true
      filter.notice = "正在核对本机运维记录…"
      Task {
        defer { filter.writing = false }
        do {
          let result = try await OperationsLog.journal.export(day: day, to: file)
          var text = result.count > 0
            ? "已保存 \(result.dates) 天共 \(result.count) 条记录。末行附范围与覆盖说明。"
            : "所选范围无可用记录，未生成文件。"
          if result.skipped > 0 { text += " 已跳过 \(result.skipped) 条异常记录。" }
          if result.failedWrites > 0 { text += " 本次启动后写入失败 \(result.failedWrites) 次。" }
          filter.notice = text
        } catch {
          filter.notice = "未生成新文件。请检查近 30 天日期、目录权限、磁盘空间及文件名是否重复。"
        }
      }
    }
  }
#endif
