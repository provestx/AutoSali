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
    @Published var selected = 0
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
          as? String ?? "0.6.0") : (current?.manifest.version ?? "未安装")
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
      case "installUnified":
        title = "安装 ProvMO 0.1 双周期？"
        detail = "通过已有私仓只读授权，自动下载并核对固定候选 r1。保留原版 Daily，切换 24 小时与 180 秒无需下载。不会启动会话。"
      case "withdrawUnified":
        title = "停用双周期候选？"
        detail = "停用 180 秒预测，24 小时仅使用已核实的原版 Daily。如无旧版则两者都停用。本地副本可离线恢复。"
      case "install":
        let restart = info?.desktop == true ? "退出后重新打开 AutoSali 即可。" : "请自行启动新版。"
        let policy = isApp ? "自动备份数据库，安装到新目录，保留原版。" + restart : "仅切换本机离线研究模型，无需重启，不改变策略。"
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
      case "stop":
        title = "停止本机后台"
        detail = "关闭本机管理、公开行情、守护和数据库服务。应用仍保留，更新中心可以继续使用。"
      default:
        title = "备份本机数据库"
        detail = "保存到私有备份目录并核对账本。备份不含钥匙串或历史日包。"
      }
      approval = Approval(title: title, detail: detail, request: request)
    }

    func send(_ action: UpdateRequest) {
      guard !busy else { return }
      progress = "正在核对本机状态"
      if action.op == "check" { offers[action.channel] = nil }
      let module: OperationsAudit.Module = action.channel == .software ? .software : .model
      let audit = OperationsAudit.Action(rawValue: action.op)
      if let audit { OperationsLog.note(module, audit, .started, version: action.offer?.version) }
      Task {
        defer { progress = nil }
        do {
          let reply = try await UpdateClient().run(action) { text in
            await self.showProgress(text)
          }
          if let state = reply.state { info = state }
          if let audit {
            let installed = action.channel == .software
              ? reply.state?.installed : (reply.state?.unifiedBuild ?? reply.state?.model?.manifest.version)
            let version = reply.offer?.version ?? action.offer?.version ?? installed
            OperationsLog.note(module, audit, reply.ok == true ? .succeeded : .failed, version: version)
            if reply.state?.damaged == true || reply.state?.unifiedDamaged == true {
              OperationsLog.note(.model, .verification, .failed)
            }
          }
          if let value = reply.offer { offers[action.channel] = value }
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
          if info?.damaged == true && reply.ok == true {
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
          outcome = "未能完成本机核对。请从完整安装目录启动，并检查权限与磁盘空间。"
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
    private var title: String { software ? "AutoSali" : "Daily 历史资料" }
    private var offer: Offer? { desk.offers[channel] }
    var body: some View {
      VStack(alignment: .leading, spacing: 16) {
        Panel(
          software ? "软件更新" : "模型更新",
          software ? "核对兼容性并备份。新版安装在相邻目录，原目录保留。" : "历史资料与双周期候选单独校验。安装不启动策略。"
        ) {
          HStack {
            if software {
              AutoSaliLogo(size: 42)
            } else {
              Image(systemName: "cube.transparent.fill").font(.title).foregroundStyle(Style.violet)
            }
            VStack(alignment: .leading, spacing: 4) {
              Text(title + "  " + desk.currentVersion(channel)).font(.title3.weight(.semibold))
              Text(software ? "provestx/AutoSali · main" : "provestx/ProvMO · main").font(
                .caption
              ).foregroundStyle(.secondary)
            }
            Spacer()
            Button("检查版本") { desk.send(UpdateRequest(op: "check", channel: channel)) }
              .buttonStyle(.borderedProminent).controlSize(.large)
          }
          Label(software
            ? "确认后自动下载变更文件，核对完整包，并用本机工具准备兼容版本。"
            : "确认后核对模型包来源与 SHA-256，再安装到本机。", systemImage: "checkmark.shield")
            .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
          if !software {
            HStack {
              Text("ProvMO 0.1 · 24 小时 / 180 秒 · 实验 r1")
              Spacer()
              if desk.info?.unifiedReady == true {
                Tag(name: "已核验")
              } else {
                Button("安装双周期…") { desk.prepare(.model, "installUnified") }
              }
              if desk.info?.unifiedReady == true || desk.info?.unifiedDamaged == true {
                Button("停用双周期…") { desk.prepare(.model, "withdrawUnified") }
              }
            }.disabled(console.demoStatus?.startedAt != nil && console.demoStatus?.state != .ended)
            DisclosureGroup("私有仓库授权") {
              VStack(alignment: .leading, spacing: 8) {
                Text("优先读取 Mac 钥匙串中的 ProvMO 专用凭据。没有专用条目时，使用本机已登录的 GitHub CLI。")
                Text("验证会下载并校验完整模型，不安装。转为私有后请再验证一次。")
                Button("验证下载权限") {
                  desk.send(UpdateRequest(op: "verifyAccess", channel: .model))
                }
              }.font(.caption).frame(maxWidth: .infinity, alignment: .leading)
            }
          }
          if let offer {
            let pending = software && desk.info?.pendingSoftware == true
            let newer = desk.info.map { offer.canInstall(channel, on: $0) } ?? false
            HStack {
              VStack(alignment: .leading, spacing: 5) {
                Text((newer ? "发现新版  " : "仓库版本  ") + offer.version).fontWeight(.medium)
                if software && newer, let summary = desk.info?.softwareSummary {
                  Text(summary).font(.caption).fixedSize(horizontal: false, vertical: true)
                } else if let bytes = offer.bytes {
                  Text("安装包 " + String(bytes) + " 字节").font(.caption)
                }
                Text(offer.commit).font(.caption.monospaced()).textSelection(.enabled)
                  .foregroundStyle(.secondary)
              }
              Spacer()
              if newer {
                Button("重新确认安装…") {
                  desk.prepare(channel, "install")
                }.buttonStyle(.borderedProminent)
              } else {
                Tag(
                  name: pending
                    ? "已安装，待启动" : "无需更新")
              }
            }
          }
          DisclosureGroup("离线安装本机 ZIP") {
            VStack(alignment: .leading, spacing: 8) {
              Text(software ? "自动匹配上次检查版本时核实的发布摘要。" : "自动匹配上次核实的发布摘要。ProvMO 0.1 可直接离线导入。")
                .font(.caption).foregroundStyle(.secondary)
              Button(software ? "选择软件包…" : "导入模型包…") { desk.selectFile(channel) }
            }
          }
          Divider()
          if software {
            softwareActions
          } else {
            HStack {
              if desk.info?.canRevertModel == true {
                Text("仅切换离线副本，保留已下载文件。").foregroundStyle(.secondary)
                Spacer()
                Button(desk.revertLabel + "…") { desk.prepare(.model, "revert") }
              } else {
                Text("没有可恢复的上一份模型。").foregroundStyle(.secondary)
              }
            }
          }
        }.disabled(desk.busy)
        if let text = desk.progress {
          HStack {
            ProgressView().controlSize(.small)
            Text(text).foregroundStyle(.secondary)
            Spacer()
          }
        } else if let message = desk.outcome {
          Label(
            message,
            systemImage: desk.failed ? "exclamationmark.triangle.fill" : "checkmark.circle.fill"
          )
          .foregroundStyle(desk.failed ? Style.amber : Style.teal).fixedSize(
            horizontal: false, vertical: true
          ).textSelection(.enabled)
        }
        Panel(software ? "软件维护日志" : "模型变更记录") {
          let events = desk.info?.events.filter { $0.channel == channel } ?? []
          if events.isEmpty { Text("暂无操作记录").foregroundStyle(.secondary) }
          ForEach(Array(events.prefix(10).enumerated()), id: \.offset) { pair in
            HStack(alignment: .top) {
              Text(Style.date(pair.element.at)).font(.caption).monospacedDigit().foregroundStyle(
                .secondary)
              Text(pair.element.text).fixedSize(horizontal: false, vertical: true)
            }
          }
        }
      }
      .alert(item: $desk.approval) { item in
        Alert(
          title: Text(item.title), message: Text(item.detail),
          primaryButton: .default(Text(item.request.offer == nil ? "确认" : "确认下载安装")) {
            var request = item.request
            request.confirmed = true
            desk.send(request)
          }, secondaryButton: .cancel(Text("取消")))
      }
      .onChange(of: desk.info?.running) { _, running in
        if running == false && console.connected { Task { await console.refresh() } }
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
      if let path = desk.info?.installedPath, let installed = desk.info?.installed {
        HStack {
          Text("已安装  " + installed).monospacedDigit()
          Spacer()
          if desk.info?.desktop == true {
            if installed != desk.currentVersion(.software) {
              Text("退出后重新打开 AutoSali 即可切换版本。").foregroundStyle(.secondary)
            }
          } else {
            Button("在访达中显示启动文件") {
              NSWorkspace.shared.activateFileViewerSelecting([
                URL(fileURLWithPath: path).appendingPathComponent("start.command")
              ])
            }
          }
        }
      }
    }
  }

  struct UpdateCenter: View {
    @ObservedObject var desk: ReleaseDesk
    @EnvironmentObject var console: ConsoleModel
    var body: some View {
      Heading(title: "更新中心", detail: "软件与模型分别管理。所有下载和切换都需要你确认。")
      UpdateControls(desk: desk, channel: .software).onAppear { desk.refresh() }
      Panel("ProvMO · 离线研究", "模型可单独升级，无需重装 AutoSali。") {
        Text(desk.current.map { "本机版本  " + $0.manifest.version } ?? "未安装已校验的模型")
          .foregroundStyle(.secondary)
        Button("管理模型版本") {
          desk.selected = 3
          console.page = .provmo
        }
      }
    }
  }
#endif
