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
    @Published var simulationOffer: Offer?
    @Published var approval: Approval?
    @Published var progress: String?
    @Published var outcome: String?
    @Published var failed = false
    @Published var selected = 0
    @Published var lastChannel: Channel?
    @Published var offset = 0
    @Published var sampleID = ""
    @Published var split = "holdout24"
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
          as? String ?? "0.6.2") : (current?.manifest.version ?? "未安装")
    }
    func refresh() {
      #if !AUTOSALI_MAC_CHECK
        if !busy { send(UpdateRequest(op: "status", channel: .software)) }
      #endif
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
      case "installSimulation":
        guard let info, let offer = simulationOffer, offer.canInstallSimulation(on: info) else { return }
        request.offer = offer
        title = "安装 ProvMO 0.2？"
        detail = "自动下载并核验 180 秒研究模型，保留 0.1 双周期和离线回退。0.2 仅记录 BTC 对照预测，不改变模拟委托，不启动会话。"
      case "rollbackSimulation":
        title = "回退至 ProvMO 0.1？"
        detail = "核对并切回本机 0.1 双周期，停止记录 0.2 对照预测。保留已下载的模型包。"
      case "installUnified":
        title = "安装 ProvMO 0.1？"
        detail = "核对本机缓存，缺少时通过已有授权获取。一次安装支持 24 小时和 180 秒，不启动会话。"
      case "withdrawUnified":
        title = "停用 ProvMO 0.1？"
        detail = "两个预测时效一起停用，保留已核验的本地副本和历史数据。"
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
        detail = "关闭本机管理、公开行情、守护和数据库服务。应用仍保留，更新中心可以继续使用。"
      default:
        title = "备份本机数据库"
        detail = "保存到私有备份目录并核对账本。备份不含钥匙串或历史日包。"
      }
      approval = Approval(title: title, detail: detail, request: request)
    }

    func send(_ action: UpdateRequest, allowPrompt: Bool = true) {
      guard !busy else { return }
      lastChannel = action.channel
      outcome = nil
      progress = "正在核对本机状态"
      if action.op == "checkSimulation" {
        simulationOffer = nil
        offers[.model] = nil
      }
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
              ? reply.state?.installed : (reply.state?.simulationBuild ?? reply.state?.unifiedBuild ?? reply.state?.model?.manifest.version)
            let version = reply.offer?.version ?? action.offer?.version ?? installed
            OperationsLog.note(module, audit, reply.ok == true ? .succeeded : .failed, version: version)
            if reply.state?.damaged == true || reply.state?.unifiedDamaged == true
              || reply.state?.simulationDamaged == true
            {
              OperationsLog.note(.model, .verification, .failed)
            }
          }
          if action.op == "checkSimulation" {
            if reply.ok == true, let state = reply.state, let offer = reply.offer,
              offer.canInstallSimulation(on: state)
            {
              simulationOffer = offer
              if allowPrompt { prepare(.model, "installSimulation") }
            }
          } else if let value = reply.offer { offers[action.channel] = value }
          if ["installSimulation", "rollbackSimulation", "withdrawUnified"].contains(action.op) {
            simulationOffer = nil
          }
          if action.op != "status" || reply.ok != true {
            failed = reply.ok != true
            outcome = reply.message
          }
          if reply.ok == true && ["install", "revert"].contains(action.op) {
            offset = 0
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
      if request.op == "installSimulation" { return "确认下载安装" }
      if request.restart == true { return "安装并重新打开" }
      if request.op == "activate" { return "继续切换" }
      return "确认"
    }

    var body: some View {
      VStack(alignment: .leading, spacing: 16) {
        Group {
          if software { softwarePanel } else { modelPanel }
        }.disabled(desk.busy)
        if desk.lastChannel == channel {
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
        if !events.isEmpty {
          DisclosureGroup(software ? "软件维护记录" : "模型维护记录") {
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
      .alert(item: $desk.approval) { item in
        Alert(
          title: Text(item.title), message: Text(item.detail),
          primaryButton: .default(Text(confirmLabel)) {
            var request = item.request
            request.confirmed = true
            desk.send(request)
          }, secondaryButton: .cancel(Text("取消")))
      }
      .onChange(of: desk.info?.running) { _, running in
        if running == false && console.connected { Task { await console.refresh() } }
      }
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
        if pending {
          Label("无需再次下载。请先结束模拟会话，等待研究和维护任务完成。", systemImage: "clock")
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

    private var modelPanel: some View {
      let sessionActive = console.demoStatus?.startedAt != nil && console.demoStatus?.state != .ended
      let installed = desk.info?.installedModel ?? "正在核对"
      return Panel("ProvMO  " + installed, "0.6.2 兼容构建 r1 · 24 小时和 180 秒。更新不启动会话。") {
        HStack(spacing: 12) {
          Tag(name: "24 小时")
          Tag(name: "180 秒")
          if desk.info?.simulationDamaged == true || desk.info?.unifiedDamaged == true {
            Tag(name: "需修复", tint: Style.amber)
          } else if desk.info?.unifiedReady == true {
            Label("已核验", systemImage: "checkmark.seal.fill").foregroundStyle(Style.teal)
          }
          Spacer()
          if desk.info?.simulationReady == true || desk.info?.simulationDamaged == true {
            Button("回退至 0.1…") { desk.prepare(.model, "rollbackSimulation") }
              .disabled(sessionActive)
          } else if desk.info?.unifiedReady == true {
            Button("停用…") { desk.prepare(.model, "withdrawUnified") }
              .disabled(sessionActive)
          }
          Button("检查版本") {
            desk.send(UpdateRequest(op: "checkSimulation", channel: .model), allowPrompt: !sessionActive)
          }
            .buttonStyle(.borderedProminent).controlSize(.large)
        }
        if let offer = desk.simulationOffer, let info = desk.info,
          offer.canInstallSimulation(on: info)
        {
          HStack {
            Text("可更新至 ProvMO " + offer.version).fontWeight(.medium)
            Spacer()
            Button("确认安装…") { desk.prepare(.model, "installSimulation") }
              .disabled(sessionActive)
          }
        }
        if sessionActive {
          Text("可检查版本。请先结束模拟会话，核对持仓和未决事项后再切换模型。")
            .foregroundStyle(.secondary)
        }
        Text(desk.info?.simulationReady == true
          ? "0.2 仅记录 BTC 180 秒对照预测。模拟策略继续使用 0.1，切换预测时效无需下载。"
          : "检查版本后可安装 0.2。保留 0.1 双周期对照和离线回退，不改变模拟委托。")
          .foregroundStyle(.secondary).font(.callout)
        DisclosureGroup("安装与授权说明") {
          Text("通过钥匙串中的 ProvMO 专用凭据或本机 GitHub CLI 只读授权下载。确认后自动核对版本和 SHA-256。")
            .fixedSize(horizontal: false, vertical: true).font(.callout)
          if desk.info?.simulationReady != true && desk.info?.unifiedReady != true {
            Button("恢复 0.1 双周期…") { desk.prepare(.model, "installUnified") }
              .disabled(sessionActive)
          }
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

  struct UpdateCenter: View {
    @ObservedObject var desk: ReleaseDesk
    @EnvironmentObject var console: ConsoleModel
    var body: some View {
      Heading(title: "更新中心", detail: "检查版本、安装和重开在这里完成。")
      UpdateControls(desk: desk, channel: .software).onAppear { desk.refresh() }
      Panel("ProvMO  " + (desk.info?.installedModel ?? "正在核对"), "24 小时和 180 秒共用一个模型包。") {
        HStack {
          Text(desk.info?.simulationReady == true ? "0.2 研究对照已就绪" : (desk.info?.unifiedReady == true ? "0.1 已就绪" : "待核验"))
            .foregroundStyle(.secondary)
          Spacer()
          Button("管理 ProvMO") { console.page = .provmo }
        }
      }
    }
  }
#endif
