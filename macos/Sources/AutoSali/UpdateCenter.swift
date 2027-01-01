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

    // 两个模型页面共用一次核验结果，不持有更新任务、选版或交易权限。
    @Published private(set) var flow: FlowCheck?
    @Published private(set) var flowProgress: String?
    @Published private(set) var flowIssue: String?
    @Published private(set) var flowAt = 0
    @Published var confirmOperators = false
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
          as? String ?? "0.6.14") : (current?.manifest.version ?? "未安装")
    }
    func refresh() {
      #if !AUTOSALI_MAC_CHECK
        if !busy { send(UpdateRequest(op: "status", channel: .software)) }
      #endif
    }
    func requestFlow(installing item: FlowCheck? = nil) {
      guard flowProgress == nil else { return }
      if let item {
        guard confirmOperators, item == flow, !item.operators else { return }
      }
      confirmOperators = false
      flow = nil
      flowIssue = nil
      flowProgress = item == nil ? "正在核验签名、配对原件与本机算子…" : "正在复核同一版本并安装配对模型与算子…"
      Task {
        defer { flowProgress = nil }
        do {
          let result: FlowCheck
          if let item {
            result = try await Client().installFlowOperators(confirmed: item)
          } else {
            result = try await Client().checkFlow()
          }
          flowAt = Int(Date.now.timeIntervalSince1970 * 1000)
          flow = result
        } catch ClientError.rejected(let hint) {
          flowIssue = hint
        } catch {
          flowIssue = "未收到可核实的结果。请检查后台连接并重新核验。"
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
        detail = "关闭本机管理、公开行情、守护和数据库服务。本机保护也将停止。有活动场次时须先完成收尾并核清未决委托。"
      default:
        title = "备份本机数据库"
        detail = "保存到私有备份目录并核对账本。备份不含钥匙串或历史日包。"
      }
      approval = Approval(title: title, detail: detail, request: request)
    }

    func prepareComponent(_ row: ModelCatalog.Row) {
      guard let request = info?.components?.request(for: row) else { return }
      let install = request.op == "installComponent"
      let verb = install ? "下载安装" : request.op == "rollbackComponent" ? "回退至" : "选择"
      let policy = install ? "复核签名目录和全部时效的已知向量。仅保存到本机，选择需另行确认。"
        : "离线复验完整副本。已有采集继续使用原快照，模拟策略和持仓不变。"
      let period = row.observation.map { "研究观察周期 " + ModelCatalog.Row.period($0) + "。"} ?? ""
      approval = Approval(title: verb + " ProvMO " + row.version + "？",
        detail: period + policy + "\nSHA-256 " + row.digest, request: request)
    }

    func send(_ action: UpdateRequest, allowPrompt: Bool = true) {
      guard !busy else { return }
      lastChannel = action.channel
      outcome = nil
      progress = "正在核对本机状态"
      if ["checkSimulation", "checkComponents", "checkModels"].contains(action.op) {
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
              ? reply.state?.installed : reply.state?.installedModel
            let version = reply.offer?.version ?? action.offer?.version ?? installed
            OperationsLog.note(module, audit, reply.ok == true ? .succeeded : .failed, version: version)
            if reply.state?.damaged == true || reply.state?.unifiedDamaged == true
              || reply.state?.simulationDamaged == true
            {
              OperationsLog.note(.model, .verification, .failed)
            }
          }
          if ["checkSimulation", "checkComponents", "checkModels"].contains(action.op) {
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
        if !software {
          ModePicker().disabled(!console.connected || console.replacedWindow || desk.busy)
          flowPanel
        }
        Group {
          if software { softwarePanel } else { modelPanel }
        }.disabled(desk.busy || (software && console.replacedWindow))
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
      Panel("配对模型", "核验与安装不改变当前会话。配对模拟须在会话页选择版本并单独确认。") {
        HStack {
          Button("核验配对模型") { desk.requestFlow() }
            .disabled(!console.connected || console.replacedWindow || desk.flowProgress != nil)
            .accessibilityIdentifier("model.flow.check")
          if let progress = desk.flowProgress {
            ProgressView().controlSize(.small)
            Text(progress + " 最多等待 120 秒。").foregroundStyle(.secondary)
          } else if !console.connected {
            Text(console.replacedWindow ? SnapshotIssue.window.rawValue : "请等待本机后台重连。")
              .foregroundStyle(Style.amber)
          }
          Spacer()
        }
        if let issue = desk.flowIssue {
          Label(issue, systemImage: "exclamationmark.triangle").foregroundStyle(Style.amber)
            .fixedSize(horizontal: false, vertical: true)
        }
        if let flow = desk.flow {
          Label("上次核验 · " + Style.date(desk.flowAt), systemImage: "clock")
            .font(.caption).foregroundStyle(.secondary)
          Text("ProvMO " + flow.version + " 原件及签名已核验 · 签名策略 " + flow.strategy + " 已匹配")
          if flow.operators {
            Label("配对模型、策略与算子已安装，未切换交易会话", systemImage: "checkmark.circle")
              .foregroundStyle(Style.teal)
            Button("前往会话选择配对版本") {
              console.demo.mode = .pair
              console.page = .demoSession
            }.disabled(!console.connected || console.replacedWindow || console.demoStatus?.startedAt != nil)
          } else {
            installOperators(flow)
          }
          DisclosureGroup("核验依据") {
            VStack(alignment: .leading, spacing: 5) {
              Text("ProvMO 提交 " + flow.commit)
              Text("清单 SHA-256 " + flow.manifest)
            }.font(.caption.monospaced()).textSelection(.enabled)
          }
        }
      }
    }

    private func installOperators(_ flow: FlowCheck) -> some View {
      VStack(alignment: .leading, spacing: 7) {
        Label("本机尚未安装配对模型与算子", systemImage: "shippingbox")
          .foregroundStyle(Style.amber)
        if desk.confirmOperators {
          Text("将下载并核验模型、策略和宿主指定的算子，写入本机独立目录，随后载入检查。不会启用交易。")
          Text("~/Library/Application Support/AutoSali/ 下的 Operators 和 PairModels")
            .font(.caption.monospaced()).textSelection(.enabled)
          HStack {
            Button("取消") { desk.confirmOperators = false }
            Button("确认安装") { desk.requestFlow(installing: flow) }
              .disabled(!console.connected || console.replacedWindow)
              .accessibilityIdentifier("model.flow.confirm")
          }
        } else {
          Button("安装配对模型与算子") { desk.confirmOperators = true }
            .disabled(!console.connected || console.replacedWindow)
            .accessibilityIdentifier("model.flow.install")
        }
      }
    }

    private var modelPanel: some View {
      let active = console.demoStatus?.startedAt != nil && console.demoStatus?.state != .ended
      return Panel("ProvMO 模型", "按周期选择。安装和选择分开确认。") {
        HStack(spacing: 12) {
          Text("3 分钟  ·  15 分钟  ·  24 小时").font(.callout).foregroundStyle(.secondary)
          Spacer()
          Button("检查版本") {
            desk.send(UpdateRequest(op: "checkModels", channel: .model), allowPrompt: false)
          }.buttonStyle(.borderedProminent).controlSize(.large)
            .accessibilityIdentifier("model.check")
        }
        deploymentRow(active: active)
          .onChange(of: console.demoStatus?.resident?.digest) { _, digest in
            if digest != desk.info?.deployment?.installed?.digest { desk.refresh() }
          }
        if let catalog = desk.info?.components {
          if let revision = catalog.revision {
            Text("模型目录第 \(revision) 版 · 组件协议 " + catalog.protocol)
              .font(.callout).foregroundStyle(.secondary)
          }
          if let issue = catalog.issue {
            Label(issue, systemImage: "exclamationmark.triangle").foregroundStyle(Style.amber)
          }
          if let row = catalog.current, let selected = row.observation {
            observationPicker(catalog, row, selected, active)
          }
          if let request = catalog.withdrawal {
            Button("停用研究对照…") {
              desk.approval = Approval(title: "停用研究对照？",
                detail: "保留本机副本、原有基础模型和历史记录，不影响已有会话。", request: request)
            }.disabled(active)
          }
          ForEach(catalog.rows) { row in
            modelRow(row, catalog: catalog, active: active)
          }
        }
        if let offer = desk.simulationOffer, let info = desk.info,
          offer.canInstallSimulation(on: info)
        {
          Button("确认安装 ProvMO " + offer.version + "…") { desk.prepare(.model, "installSimulation") }
            .disabled(active)
        }
        if active {
          Text("正在运行的会话使用启动时的权重和策略。").foregroundStyle(.secondary)
        }
        Text("不同周期可同时选择。只读观察不启用交易，模拟场次单独确认。")
          .foregroundStyle(.secondary).font(.callout)
        Divider()
        replayPanel
        DisclosureGroup("旧版恢复与授权") {
          VStack(alignment: .leading, spacing: 8) {
            Text("通过本机只读授权核对 ProvMO 签名来源。0.2 增加 BTC 180 秒对照，完整保留 0.1。")
            Button("仅检查通用目录") {
              desk.send(UpdateRequest(op: "checkComponents", channel: .model), allowPrompt: !active)
            }
            Button("核对原版 0.2") {
              desk.send(UpdateRequest(op: "checkSimulation", channel: .model), allowPrompt: !active)
            }
            if desk.info?.simulationReady == true || desk.info?.simulationDamaged == true {
              Button("回退至 0.1…") { desk.prepare(.model, "rollbackSimulation") }.disabled(active)
            } else if desk.info?.unifiedReady == true {
              Button("停用双时效…") { desk.prepare(.model, "withdrawUnified") }.disabled(active)
            } else {
              Button("恢复 0.1 双周期…") { desk.prepare(.model, "installUnified") }.disabled(active)
            }
          }.font(.callout).padding(.top, 6)
        }
      }
    }

    private func deploymentWindow(_ item: DemoDeployment.Package) -> String {
      let start = DemoSessionStatus.beijingTime(item.first)
      let last = DemoDeployment.lastTarget(before: item.until) ?? 0
      let end = DemoSessionStatus.beijingTime(last)
      let prefix = item.prerelease ? "预发布 · " : ""
      return "\(prefix)\(item.build) · 北京 \(start) 至 \(end)（最后起点）"
    }

    private func deploymentRow(active: Bool) -> some View {
      let catalog = desk.info?.deployment
      let current = catalog?.installed
      let item = current ?? catalog?.saved ?? catalog?.available ?? catalog?.previous
      return VStack(alignment: .leading, spacing: 7) {
        Divider()
        HStack {
          Text("ProvMO " + (item?.version ?? "15M")).fontWeight(.medium)
          if catalog?.damaged == true { Tag(name: "需修复", tint: Style.amber) }
          else if catalog?.expired == true { Tag(name: "等待新权重", tint: Style.amber) }
          else if current != nil { Tag(name: "已选择") }
          else if catalog?.saved != nil || catalog?.previous != nil { Tag(name: "已核验") }
          if catalog?.following == true { Tag(name: "自动接续", tint: Style.violet) }
          Spacer()
          if let catalog {
            if let saved = catalog.saved, let select = catalog.selection {
              Button("选择 " + saved.build + "…") {
                desk.approval = Approval(title: "选择 15 分钟模型？",
                  detail: deploymentWindow(saved) + "。启动匿名预热与观察。保留 3 分钟和 24 小时选择，不开启交易。", request: select)
              }.disabled(active).accessibilityIdentifier("model.deployment.select")
            }
            if let action = catalog.storage, let next = catalog.available {
              Button(current == nil ? "安装…" : "安装 " + next.build + "…") {
                desk.approval = Approval(title: "安装 15 分钟预测包？",
                  detail: deploymentWindow(next) + "\n校验签名和内置样例。安装后另行选择。\nSHA-256 " + next.digest, request: action)
              }.disabled(active).accessibilityIdentifier("model.deployment.install")
            }
            if current == nil, let back = catalog.rollback {
              Button("选择…") {
                desk.approval = Approval(title: "恢复 15 分钟预测？", detail: "离线复核已保存权重和有效期。", request: back)
              }.disabled(active)
            }
            if let action = catalog.subscription {
              Button(catalog.following == true ? "固定版本…" : "开启自动接续…") {
                desk.approval = Approval(title: catalog.following == true ? "固定当前权重？" : "到期自动接续签名权重？",
                  detail: catalog.following == true ? "停止自动检查和衔接。到期后不再发布新预测。" :
                    "使用已授权的 ProvMO 仓库只读访问，提前验证允许接续的新权重。仅用于后台观察和新场次。运行中会话不会自动更换权重，过期不再开仓。", request: action)
              }.accessibilityIdentifier("model.deployment.follow")
            }
          }
        }
        HStack {
          Text("15 分钟").foregroundStyle(.secondary)
          if let data = console.demoStatus?.resident, data.digest == current?.digest, current != nil {
            Text(data.message).foregroundStyle(Style.teal)
            if let count = data.eligible { Text("历史 \(data.warm ?? 0)/\(count)").monospacedDigit() }
          }
          if let current { Text(deploymentWindow(current)).foregroundStyle(.secondary) }
        }.font(.callout)
        if let current {
          let usable = catalog?.usable(at: console.now, offset: console.demoStatus?.serverOffsetMs ?? 0)
          Text((usable == nil ? "下一格不可用 · " : "下一格权重可用 · ") + current.coverage)
            .font(.caption).foregroundStyle(usable == nil ? Style.amber : .secondary)
        }
        if let run = console.demoStatus, let digest = run.fifteenDigest, run.state != .ended {
          Text("本场冻结 " + String(digest.prefix(12)) + " · 订阅及换版只影响观察与下个新场次。").font(.caption)
        }
        if let saved = catalog?.saved, saved.digest != current?.digest {
          Text("已下载未选择 · " + deploymentWindow(saved)).font(.callout)
        }
        if let next = catalog?.staged {
          Text("已核验下一份权重 · " + deploymentWindow(next)).font(.callout)
        }
        if let text = catalog?.renewalStatus, catalog?.following == true {
          Text(text).font(.caption).foregroundStyle(.secondary)
        }
        if let item {
          DisclosureGroup("来源与兼容性") {
            VStack(alignment: .leading, spacing: 6) {
              Text(deploymentWindow(item))
              Text(item.coverage + " · 仅限 OKX 官方模拟盘")
              Text("私有仓库 provestx/ProvMO · " + String(item.commit.prefix(12)))
              Text("SHA-256 " + item.digest)
              HStack {
                if current != nil, let back = catalog?.rollback, let previous = catalog?.previous {
                  Button("回退到 " + previous.build + "…") {
                    desk.approval = Approval(title: "回退上一份权重？", detail: "复核原包，关闭自动接续。", request: back)
                  }.disabled(active)
                }
                if let action = catalog?.removal {
                  Button("停用此周期…") {
                    desk.approval = Approval(title: "停用 15 分钟模型？",
                      detail: "停止常驻观察和权重接续，保留历史及其他周期。", request: action)
                  }.disabled(active)
                }
              }
            }.textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
          }.font(.caption).foregroundStyle(.secondary)
        } else {
          Text("检查版本后可安装签名权重").font(.caption).foregroundStyle(.secondary)
        }
      }
    }

    private func replayControls(_ study: HistoricalPackage) -> some View {
      HStack {
        if let request = study.replay() {
          Button("复算内置样例") { desk.send(request) }
          Button("选择历史输入 JSON…") {
            let panel = NSOpenPanel()
            panel.allowedContentTypes = [.json]
            panel.allowsMultipleSelection = false
            if panel.runModal() == .OK, let file = panel.url?.path,
               let action = study.replay(file: file) { desk.send(action) }
          }
        }
        if let request = study.revert {
          Button("回退历史包…") {
            desk.approval = Approval(title: "回退历史包？",
              detail: "恢复前一份历史资料。首次下载后回退会退出复算，不影响原模型。", request: request)
          }
        }
      }
    }

    private func replaySummary(_ study: HistoricalPackage, _ version: String) -> String {
      let span = (study.first ?? "") + " 至 " + (study.last ?? "")
      let count = study.verified ?? 0
      return "ProvMO \(version) · \(span) UTC · 已通过 \(count) 组样例"
    }

    @ViewBuilder private func replayPrediction(_ x: HistoricalPackage.Prediction) -> some View {
      let date = Date(timeIntervalSince1970: Double(x.targetStartMs) / 1000).formatted()
      let direction = x.decisionUp ? "判涨" : "判跌"
      let result = String(format: "上涨概率 %.2f%% · 预测收益 %.3f bp · 5%% / 50%% / 95%% 分位 %.3f / %.3f / %.3f bp",
        x.probabilityUp * 100, x.returnBps, x.q05Bps, x.q50Bps, x.q95Bps)
      Text("离线复算 · \(date) · \(direction)")
      Text(result).monospacedDigit().textSelection(.enabled)
    }

    private var replayActions: some View {
      HStack {
        Text("15 分钟历史复算").font(.headline)
        Spacer()
        Button("检查历史包") {
          desk.send(UpdateRequest(op: "checkReplay", channel: .model))
        }.accessibilityIdentifier("model.replay.check")
        if let study = desk.info?.historical, let request = study.download,
           let offer = study.available {
          Button("下载 " + offer.version + " 历史包…") {
            desk.approval = Approval(title: "下载离线历史包？",
              detail: "仅缓存签名发行中的历史数据并复算样例，不用于当前行情或委托。\nSHA-256 " + (offer.digest ?? ""),
              request: request)
          }.accessibilityIdentifier("model.replay.import")
        }
      }
    }

    private var replayPanel: some View {
      VStack(alignment: .leading, spacing: 8) {
        replayActions
        Text("只读历史资料。不会切换模型、策略或会话。").foregroundStyle(.secondary)
        if let study = desk.info?.historical, let offer = study.offer {
          if study.damaged == true {
            Label("历史包校验失败，请重新下载。", systemImage: "exclamationmark.triangle")
          } else {
            Text(replaySummary(study, offer.version))
            if let x = study.example { replayPrediction(x) }
          }
          replayControls(study)
        }
      }.font(.callout)
    }

    private func observationPicker(
      _ catalog: ModelCatalog, _ row: ModelCatalog.Row, _ selected: Int, _ active: Bool
    ) -> some View {
      HStack {
        Text("下次研究观察")
        ForEach(row.observationHorizons ?? [], id: \.self) { seconds in
          let name = ModelCatalog.Row.period(seconds)
          if seconds == selected {
            Tag(name: name)
          } else if let request = catalog.changingObservation(to: seconds) {
            Button(name + "…") {
              desk.approval = Approval(title: "下次研究观察改为" + name + "？",
                detail: "仅改变以后启动的研究采集。当前快照、已发预测、待到期标签和模拟策略保持不变。",
                request: request)
            }.disabled(active).accessibilityIdentifier("model.observation.\(seconds)")
          }
        }
      }
    }

    private func modelRow(_ row: ModelCatalog.Row, catalog: ModelCatalog, active: Bool) -> some View {
      VStack(alignment: .leading, spacing: 7) {
        Divider()
        HStack {
          Text("ProvMO " + row.version).fontWeight(.medium)
          if row.damaged {
            Tag(name: "需修复", tint: Style.amber)
          } else if catalog.selected == row.digest && row.installed {
            Tag(name: "已选择")
          } else if row.installed {
            Tag(name: "已核验")
          }
          Spacer()
          if let action = catalog.request(for: row) {
            let verb = action.op == "installComponent" ? "安装" : action.op == "rollbackComponent" ? "回退" : "选择"
            Button(verb + "…") { desk.prepareComponent(row) }
              .disabled(active).accessibilityIdentifier("model." + row.version)
          } else if row.legacy && !row.installed && row.version == "0.1" {
            Button("安装双周期…") { desk.prepare(.model, "installUnified") }.disabled(active)
          } else if row.legacy && !row.installed {
            Button("检查旧版") {
              desk.send(UpdateRequest(op: "checkSimulation", channel: .model), allowPrompt: !active)
            }
          }
        }
        if !row.horizons.isEmpty {
          Text(row.periodSummary).font(.callout).foregroundStyle(.secondary)
        }
        if let reason = row.reason {
          Label("不兼容 · " + reason, systemImage: "exclamationmark.circle").foregroundStyle(Style.amber)
        }
        DisclosureGroup("来源与兼容性") {
          VStack(alignment: .leading, spacing: 4) {
            Text("私有仓库 provestx/ProvMO · " + String(row.commit.prefix(12)))
            Text("SHA-256 " + row.digest)
            if let runtime = row.runtime, let lower = row.minProtocol, let upper = row.beforeProtocol {
              Text(verbatim: "组件协议 ≥ \(lower) 且 < \(upper) · \(runtime)")
            }
            if let summary = row.horizonSummary {
              Text(verbatim: summary)
            }
          }.textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
        }.font(.caption).foregroundStyle(.secondary)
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
    @StateObject private var library = StrategyDesk()
    var body: some View {
      Heading(title: "更新中心", detail: "软件、模型和策略分别检查。选择策略只影响下次确认。")
      UpdateControls(desk: desk, channel: .software).onAppear { desk.refresh() }
      UpdateControls(desk: desk, channel: .model)
      StrategyLibraryView(desk: library).onAppear { library.refresh() }
    }
  }
#endif
