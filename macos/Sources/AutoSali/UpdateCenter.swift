#if os(macOS)
  import AppKit
  import AutoSaliCore
  import Combine
  import SwiftUI
  import UniformTypeIdentifiers

  struct Approval: Identifiable {
    let id = UUID()
    let title: String
    let detail: String
    var request: UpdateRequest
  }

  @MainActor final class ReleaseDesk: ObservableObject {
    @Published var info: UpdateStatus?
    @Published var offers: [Channel: Offer] = [:]
    @Published var approval: Approval?
    @Published var progress: String?
    @Published var outcome: String?
    @Published var failed = false
    @Published var lastChannel: Channel?

    // 两个模型页面共用本机安装信息，不持有更新任务、选版或交易权限。
    @Published private(set) var flow: FlowCheck?
    @Published private(set) var flowProgress: String?
    @Published private(set) var flowIssue: String?
    @Published private(set) var loadingInstalled = false
    var modelBusy: Bool { loadingInstalled || flowProgress != nil }
    @Published var confirmOperators = false
    @Published private(set) var flowNotice: String?
    var busy: Bool { progress != nil }
    var current: ProvMO? { info?.model }
    var previous: ProvMO? { info?.previousModel }
    var revertLabel: String {
      if current == nil, let previous { return "恢复 ProvMO " + previous.manifest.version }
      if let previous { return "回退到 ProvMO " + previous.manifest.version }
      return "撤销首次导入"
    }
    func currentVersion(_ channel: Channel) -> String {
      channel == .software
        ? (info?.software ?? Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString")
          as? String ?? "开发版") : (current?.manifest.version ?? "未安装")
    }
    func refresh() {
      #if !AUTOSALI_MAC_CHECK
        if !busy { send(UpdateRequest(op: "status", channel: .software)) }
      #endif
    }
    @Published private(set) var candidate: FlowCheck?
    private let preference = "verifiedProvMOVersion"

    func version(for status: DemoSessionStatus?) -> String? {
      if let status, status.state != .ended, status.startedAt != nil { return status.pairVersion }
      return flow?.version
    }

    func name(for status: DemoSessionStatus?) -> String {
      version(for: status).map { "ProvMO " + $0 } ?? "ProvMO"
    }

    private func select(_ result: FlowCheck) {
      guard result.operators else { return }
      flow = result
      candidate = nil
      UserDefaults.standard.set(result.version, forKey: preference)
    }

    // 只读取已安装版本，不覆盖待确认的安装或回退，也不选择新版本。
    func loadInstalledIfNeeded() {
      #if !AUTOSALI_MAC_CHECK
        guard flow == nil, candidate == nil, flowProgress == nil, !loadingInstalled else { return }
        loadingInstalled = true
        flowIssue = nil
        Task {
          defer { loadingInstalled = false }
          do {
            let saved = UserDefaults.standard.string(forKey: preference)
            let lookup: FlowCheck.Lookup = .local(saved ?? "")
            select(try await Client().checkFlow(lookup: lookup))
          } catch ClientError.rejected(let hint) {
            flowIssue = hint
          } catch {
            flowIssue = "无法载入模型，请检查后台连接。"
          }
        }
      #endif
    }

    func requestFlow(installing item: FlowCheck? = nil, latest: Bool = false, previous: Bool = false) {
      guard !modelBusy, item != nil || latest || (previous && flow != nil) else { return }
      if let item {
        guard confirmOperators, item == candidate else { return }
      }
      confirmOperators = false
      candidate = nil
      flowIssue = nil
      flowNotice = nil
      flowProgress = item == nil ? "正在查找版本…" : (item?.operators == true ? "正在切换…" : "正在安装…")
      Task {
        defer { flowProgress = nil }
        do {
          let result: FlowCheck
          if let item {
            if item.operators {
              result = try await Client().checkFlow(lookup: .selected(item.version))
              guard result == item else { throw ClientError.mismatch }
            } else {
              result = try await Client().installFlowOperators(confirmed: item)
            }
            select(result)
          } else if previous, let active = flow {
            candidate = try await Client().checkFlow(lookup: .before(active.version))
          } else {
            result = try await Client().checkFlow()
            if result.operators, result.manifest == flow?.manifest {
              flowNotice = "已是最新版本。"
            } else { candidate = result }
          }
        } catch ClientError.rejected(let hint) {
          flowIssue = hint
        } catch {
          flowIssue = "操作未完成，请检查后台连接并重试。"
        }
      }
    }

    func locatePrevious() {
      let chooser = NSOpenPanel()
      chooser.canChooseDirectories = true
      chooser.canChooseFiles = false
      chooser.allowsMultipleSelection = false
      chooser.prompt = "核对旧版目录"
      chooser.begin { response in
        if response == .OK, let url = chooser.url { self.prepare(.software, "locate", file: url) }
      }
    }
    func selectFile(_ channel: Channel) {
      let chooser = NSOpenPanel()
      chooser.canChooseDirectories = false
      chooser.allowsMultipleSelection = false
      chooser.allowedContentTypes = [.zip]
      chooser.prompt = "选择并核对"
      chooser.begin { response in
        if response == .OK, let url = chooser.url { self.prepare(channel, "install", file: url) }
      }
    }

    func prepare(_ channel: Channel, _ op: String, file: URL? = nil) {
      var request = UpdateRequest(op: op, channel: channel)
      let isApp = channel == .software
      let name = isApp ? "AutoSali" : "ProvMO"
      let title: String
      let detail: String
      switch op {
      case "install":
        request.restart = isApp ? true : nil
        let restart = "空闲时自动切换，看到新窗口后才关闭旧窗口。会话或研究进行中可稍后继续。"
        let policy = isApp ? "自动备份并安装到应用专用目录，保留原版。" + restart : "仅切换本机离线研究模型，无需重启，不改变策略。"
        if let file {
          request.file = file.path
          title = "核对并安装本机 " + name
          detail = file.lastPathComponent + "\n将核对 ZIP 的 SHA-256 和兼容性。" + policy
        } else {
          guard let info, let offer = offers[channel], offer.canInstall(channel, on: info) else {
            return
          }
          request.offer = offer
          title = "安装 " + name + " " + offer.version + "？"
          let summary = isApp ? (info.softwareSummary.map { $0 + "\n" } ?? "") : ""
          detail = summary + "确认后将复核 GitHub 发布来源、完整包 SHA-256 和兼容性。\n" + policy
        }
      case "locate":
        request.file = file?.path
        title = "核对 0.3.0 目录"
        detail = "只读取原始版本的清单及文件。核对通过后才会登记回退位置。"
      case "revert":
        title = isApp ? "回退 " + name : revertLabel
        detail = isApp ? "将核对上一版本以及数据库结构，备份后恢复兼容标记。不会覆盖现有数据。" : "仅切换本机研究副本。撤销首次导入后，仍可从这里离线恢复。"
      case "activate":
        request.target = info?.installed
        title = "继续切换到 " + (request.target ?? "新版") + "？"
        detail = "安装包已就绪，无需重复下载。核实后台空闲后会自动重新打开。"
      case "stop":
        title = "停止本机后台"
        detail = "关闭本机管理、公开行情、守护和数据库服务。本机保护也将停止。有活动场次时须先完成收尾并核清未决委托。"
      default:
        title = "备份本机数据库"
        detail = "保存到私有备份目录并核对账本。备份不含钥匙串或历史日包。"
      }
      approval = Approval(title: title, detail: detail, request: request)
    }

    func send(_ action: UpdateRequest) {
      guard !busy else { return }
      lastChannel = action.channel
      outcome = nil
      progress = "正在核对本机状态"
      if action.op == "check" { offers[action.channel] = nil }
      let module: OperationsAudit.Module = action.channel == .software ? .software : .model
      let audit = OperationsAudit.Action(rawValue: action.op)
      if let audit { OperationsLog.note(module, audit, .started, version: action.offer?.version) }
      Task {
        var continuation: UpdateRequest?
        defer {
          progress = nil
          if let continuation { send(continuation) }
        }
        do {
          let reply = try await UpdateClient().run(action) { text in
            await self.showProgress(text)
          }
          if let state = reply.state { info = state }
          continuation = reply.nextStep(after: action)
          if action.op == "activate", action.confirmed, action.channel == .software,
            reply.ok == true, let target = action.target, target == reply.state?.installed
          {
            OperationsLog.note(.software, .launch, .succeeded, version: target)
            NSApp.terminate(nil)
            return
          }
          if let audit {
            let installed = action.channel == .software
              ? reply.state?.installed : reply.state?.installedModel
            let version = reply.offer?.version ?? action.offer?.version ?? installed
            OperationsLog.note(module, audit, reply.ok == true ? .succeeded : .failed, version: version)
            if reply.state?.damaged == true || reply.state?.unifiedDamaged == true
              || reply.state?.simulationDamaged == true
            {
              OperationsLog.note(.model, .verification, .failed)
            }
          }
          if let value = reply.offer { offers[action.channel] = value }
          if action.op != "status" || reply.ok != true {
            failed = reply.ok != true
            outcome = reply.message
          }
          if reply.ok == true && ["install", "revert"].contains(action.op) {
            offers[action.channel] = nil
          }
          if action.op == "install" && reply.ok != true && action.file == nil {
            offers[action.channel] = reply.canRetryDownload(action) ? action.offer : nil
          }
          if action.op == "predict" && info?.damaged == true && reply.ok == true {
            failed = true
            outcome = "模型副本校验异常，已停止显示异常数据。请重新下载完整包或恢复可用副本。"
          }
          if action.op == "check", reply.ok == true, let offer = reply.offer,
            let state = reply.state,
            offer.canInstall(action.channel, on: state)
          {
            prepare(action.channel, "install")
          }
        } catch {
          if let audit { OperationsLog.note(module, audit, .unknown) }
          failed = true
          outcome = action.op == "activate"
            ? "未确认新窗口已打开。若已安装，可继续切换，无需重复下载。"
            : "未能完成本机核对，请稍后重试。"
        }
      }
    }
    private func showProgress(_ value: String) { progress = value }
  }

  struct UpdateControls: View {
    @ObservedObject var desk: ReleaseDesk
    let channel: Channel
    @EnvironmentObject var console: ConsoleModel
    private var software: Bool { channel == .software }
    private var pending: Bool { desk.info?.pendingSoftware == true }
    private var confirmLabel: String {
      guard let request = desk.approval?.request else { return "确认" }
      if request.restart == true { return "安装并重新打开" }
      if request.op == "activate" { return "继续切换" }
      return "确认"
    }

    var body: some View {
      VStack(alignment: .leading, spacing: 16) {
        if software {
          softwarePanel.disabled(desk.busy || console.replacedWindow)
        } else {
          flowPanel
            .onChange(of: console.connected && !console.replacedWindow, initial: true) { _, connected in
              if connected { desk.loadInstalledIfNeeded() }
            }
        }
        if software && desk.lastChannel == channel {
          if let text = desk.progress {
            HStack {
              ProgressView().controlSize(.small)
              Text(text).foregroundStyle(.secondary)
              Spacer()
            }
          } else if let message = desk.outcome {
            Label(message, systemImage: desk.failed ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
              .foregroundStyle(desk.failed ? Style.amber : Style.teal)
              .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
          }
        }
        let events = desk.info?.events.filter { $0.channel == channel } ?? []
        if software && !events.isEmpty {
          DisclosureGroup("软件维护记录") {
            ForEach(Array(events.prefix(10).enumerated()), id: \.offset) { pair in
              HStack(alignment: .top) {
                Text(Style.date(pair.element.at)).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                Text(pair.element.text).fixedSize(horizontal: false, vertical: true)
                Spacer()
              }.padding(.top, 6)
            }
          }
        }
      }
      .alert(item: Binding<Approval?>(
        get: { desk.approval?.request.channel == channel ? desk.approval : nil },
        set: { if desk.approval?.request.channel == channel { desk.approval = $0 } }
      )) { item in
        Alert(
          title: Text(item.title), message: Text(item.detail),
          primaryButton: .default(Text(confirmLabel)) {
            guard !software || !console.replacedWindow else { return }
            var request = item.request
            request.confirmed = true
            desk.send(request)
          }, secondaryButton: .cancel(Text("取消")))
      }
      .onChange(of: desk.info?.running) { _, running in
        if running == false && console.connected { Task { await console.refresh() } }
      }
    }

    private var unfinishedSession: Bool {
      guard let status = console.demoStatus, status.source == .official, status.state != .ended else { return false }
      return status.startedAt != nil || status.unresolved || status.finishing == true
    }

    private var softwarePanel: some View {
      Panel("软件更新", "自动备份并保留原版。新版就绪后，窗口会自动切换。") {
        HStack(spacing: 14) {
          AutoSaliLogo(size: 44)
          VStack(alignment: .leading, spacing: 5) {
            Text("AutoSali  " + desk.currentVersion(.software)).font(.title3.weight(.semibold))
            if pending, let installed = desk.info?.installed {
              Text("已安装 " + installed + " · 等待切换").foregroundStyle(Style.amber)
            } else {
              Text("当前运行版本").font(.callout).foregroundStyle(.secondary)
            }
          }
          Spacer()
          if pending {
            if desk.info?.canActivate == true {
              Button("继续切换") { desk.prepare(.software, "activate") }
                .buttonStyle(.borderedProminent).controlSize(.large)
            } else if let path = desk.info?.installedPath {
              Button("定位已安装版本") {
                NSWorkspace.shared.activateFileViewerSelecting([
                  URL(fileURLWithPath: path).appendingPathComponent("start.command")
                ])
              }
            }
          } else {
            Button("检查版本") { desk.send(UpdateRequest(op: "check", channel: .software)) }
              .buttonStyle(.borderedProminent).controlSize(.large)
          }
        }
        if !console.connected && desk.info?.running == true {
          Label("维护服务检测到后台进程，窗口尚未核实会话。请先重连并核对模拟专户。", systemImage: "exclamationmark.triangle")
            .foregroundStyle(Style.amber)
        }
        if unfinishedSession {
          Label("关闭窗口后后台仍可能继续运行。请先在「持仓与收尾」核清余仓和委托，结束本场后再停止后台或切换软件。", systemImage: "lock")
            .foregroundStyle(Style.amber)
        }
        if pending {
          Label(desk.info?.canActivate == true
            ? "无需再次下载。核实会话已结束、研究与维护任务已完成后，点「继续切换」。"
            : "无需再次下载。请先核实会话已结束，待研究与维护完成后从已安装版本的原入口打开。", systemImage: "clock")
            .font(.callout).foregroundStyle(.secondary)
        } else if let offer = desk.offers[.software], let info = desk.info {
          if offer.canInstall(.software, on: info) {
            HStack {
              Text("可更新至 " + offer.version).fontWeight(.semibold)
              Spacer()
              Button("安装并重新打开…") { desk.prepare(.software, "install") }
            }
            if let summary = info.softwareSummary { Text(summary).font(.callout) }
          } else {
            Label("已是最新版本", systemImage: "checkmark.seal.fill").foregroundStyle(Style.teal)
          }
          DisclosureGroup("发布信息") {
            Text(offer.commit).font(.caption.monospaced()).textSelection(.enabled)
          }
        }
        Divider()
        softwareActions
        DisclosureGroup("从本机 ZIP 安装") {
          Button("选择已核验的软件包…") { desk.selectFile(.software) }.disabled(pending)
        }
      }
    }

    private var flowPanel: some View {
      Panel(desk.name(for: console.demoStatus), "每 15 分钟评估一次。安装不会启动模拟交易。") {
        HStack {
          Button("检查更新") { desk.requestFlow(latest: true) }
            .disabled(!console.connected || console.replacedWindow || desk.modelBusy)
          if desk.flow != nil {
            Button("回退…") { desk.requestFlow(previous: true) }
              .disabled(!console.connected || console.replacedWindow || unfinishedSession || desk.modelBusy)
          }
          if let progress = desk.flowProgress {
            ProgressView().controlSize(.small)
            Text(progress).foregroundStyle(.secondary)
          } else if !console.connected {
            Text(console.replacedWindow ? SnapshotIssue.window.rawValue : "请等待本机后台重连。")
              .foregroundStyle(Style.amber)
          }
          Spacer()
        }
        if let notice = desk.flowNotice { Text(notice).foregroundStyle(Style.teal) }
        if let issue = desk.flowIssue {
          Label(issue, systemImage: "exclamationmark.triangle").foregroundStyle(Style.amber)
            .fixedSize(horizontal: false, vertical: true)
        }
        if let candidate = desk.candidate {
          installOperators(candidate).disabled(unfinishedSession || desk.modelBusy)
        }
        if unfinishedSession {
          Text("当前会话继续使用启动时的模型。请在结束后切换版本。").font(.callout)
        } else if let flow = desk.flow {
          if flow.operators {
            Label("已安装", systemImage: "checkmark.circle")
              .foregroundStyle(Style.teal)
            Button("前往模拟盘会话") {
              console.demo.mode = .pair
              console.demo.pairSelection = flow
              console.page = .demoSession
            }.disabled(!console.connected || console.replacedWindow || unfinishedSession)
          }
          DisclosureGroup("版本详情") {
            VStack(alignment: .leading, spacing: 5) {
              Text("策略 " + flow.strategy)
              if !flow.commit.isEmpty { Text("ProvMO 提交 " + flow.commit) }
              Text("清单 SHA-256 " + flow.manifest)
            }.font(.caption.monospaced()).textSelection(.enabled)
          }
        }
      }
    }

    private func installOperators(_ flow: FlowCheck) -> some View {
      VStack(alignment: .leading, spacing: 7) {
        Label(flow.name + " · " + flow.strategy, systemImage: "shippingbox")
          .foregroundStyle(Style.amber)
        if desk.confirmOperators {
          Text(flow.operators ? "下次会话将使用此版本。" : "将安装模型、策略和运行组件。")
          HStack {
            Button("取消") { desk.confirmOperators = false }
            Button(flow.operators ? "确认切换" : "确认安装") { desk.requestFlow(installing: flow) }
              .disabled(!console.connected || console.replacedWindow)
              .accessibilityIdentifier("model.flow.confirm")
          }
        } else {
          Button(flow.operators ? "使用此版本" : "安装模型") { desk.confirmOperators = true }
            .disabled(!console.connected || console.replacedWindow)
            .accessibilityIdentifier("model.flow.install")
        }
      }
    }

    @ViewBuilder private var softwareActions: some View {
      HStack {
        Button("备份数据…") { desk.prepare(.software, "backup") }
        Button("查看备份") {
          if let home = Client.location() {
            NSWorkspace.shared.open(home.appendingPathComponent("backups"))
          }
        }
        Spacer()
        if desk.info?.running == true {
          Button("停止后台…") { desk.prepare(.software, "stop") }
            .disabled(unfinishedSession)
            .help("后台将复核是否仍有未结案场次。关闭窗口不会代为平仓。")
        }
        Button("回退软件…") { desk.prepare(.software, "revert") }
          .disabled(desk.info?.previousSoftware == nil || desk.info?.running == true)
      }
      if desk.info?.legacy == true && desk.info?.previousSoftware == nil {
        Button("指定原始 0.3.0 目录…") { desk.locatePrevious() }
      }
      if let previous = desk.info?.previousSoftware {
        Text("上一版  " + previous + "  ·  回退前请先停止后台。").font(.caption).foregroundStyle(.secondary)
      }
    }
  }

  @MainActor struct UpdateCenter: View {
    @ObservedObject var desk: ReleaseDesk
    var body: some View {
      Heading(title: "更新中心", detail: "更新不会改变当前会话的模型和策略。")
      UpdateControls(desk: desk, channel: .software).onAppear { desk.refresh() }
      UpdateControls(desk: desk, channel: .model)
      ModelStrategy(desk: desk)
    }
  }
#endif
