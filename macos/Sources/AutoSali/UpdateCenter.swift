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
    @Published var hashes: [Channel: String] = [:]
    @Published var approval: Approval?
    @Published var progress: String?
    @Published var outcome: String?
    @Published var failed = false
    @Published var selected = 0
    @Published var offset = 0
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
          as? String ?? "0.5.0") : (current?.manifest.version ?? "未安装")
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
      case "install":
        let digest = (hashes[channel] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
          .lowercased()
        let candidate = file?.lastPathComponent ?? (name + " " + (offers[channel]?.version ?? ""))
        guard
          (digest.isEmpty && !isApp && (file != nil || offers[channel]?.version == "0.1"))
            || digest.range(of: "^[a-f0-9]{64}$", options: .regularExpression) != nil
        else {
          failed = true
          outcome = "请输入可信交付清单中的完整 SHA-256，再确认安装。"
          return
        }
        request.digest = digest
        request.file = file?.path
        request.offer = file == nil ? offers[channel] : nil
        title = isApp ? "核对并安装 AutoSali" : "核对并导入 ProvMO"
        let policy = isApp ? "核对摘要和兼容性后先备份数据库，再安装到新目录。不会自动运行。" : "仅导入离线数据。不会启用策略或改动软件。"
        detail =
          candidate + "\n" + (digest.isEmpty ? "只接受与固定 SHA-256 匹配的 0.1 包。" : digest) + "\n" + policy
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
      Task {
        defer { progress = nil }
        do {
          let reply = try await UpdateClient().run(action) { text in
            await self.showProgress(text)
          }
          if let state = reply.state { info = state }
          if let value = reply.offer { offers[action.channel] = value }
          if action.op != "status" || reply.ok != true {
            failed = reply.ok != true
            outcome = reply.message
          }
          if reply.ok == true && ["install", "revert"].contains(action.op) {
            offset = 0
            hashes[action.channel] = nil
            offers[action.channel] = nil
          }
          if action.op == "install" && reply.ok != true && action.file == nil {
            offers[action.channel] = nil
          }
          if info?.damaged == true && reply.ok == true {
            failed = true
            outcome = "模型副本校验异常，已停止显示异常数据。请重新下载完整包或恢复可用副本。"
          }
        } catch {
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
    private var title: String { software ? "AutoSali" : "ProvMO" }
    private var offer: Offer? { desk.offers[channel] }
    private var hash: Binding<String> {
      Binding(get: { desk.hashes[channel] ?? "" }, set: { desk.hashes[channel] = $0 })
    }

    var body: some View {
      VStack(alignment: .leading, spacing: 16) {
        Panel(
          software ? "软件更新" : "模型更新",
          software ? "核对兼容性并备份。新版安装在相邻目录，原目录保留。" : "独立的纯数据包。只切换研究页面显示的版本，不参与下单。"
        ) {
          HStack {
            Image(systemName: software ? "shippingbox.fill" : "cube.transparent.fill")
              .font(.title).foregroundStyle(software ? Style.teal : Style.violet)
            VStack(alignment: .leading, spacing: 4) {
              Text(title + "  " + desk.currentVersion(channel)).font(.title3.weight(.semibold))
              Text(software ? "provestx/AutoSali · main" : "provestx/ProvMO · main").font(
                .caption
              ).foregroundStyle(.secondary)
            }
            Spacer()
            Button("检查版本") { desk.send(UpdateRequest(op: "check", channel: channel)) }
            Button(software ? "选择软件包…" : "导入模型包…") { desk.selectFile(channel) }
          }
          if let offer {
            let installed = software ? desk.info?.installed : nil
            let newer =
              (software || desk.current != nil)
              && offer.newer(than: desk.currentVersion(channel)) && installed != offer.version
            HStack {
              VStack(alignment: .leading, spacing: 5) {
                Text((newer ? "发现新版  " : "仓库版本  ") + offer.version).fontWeight(.medium)
                if let bytes = offer.bytes {
                  Text("模型包 " + String(bytes) + " 字节").font(.caption)
                }
                Text(offer.commit).font(.caption.monospaced()).textSelection(.enabled)
                  .foregroundStyle(.secondary)
              }
              Spacer()
              if newer || (!software && desk.info?.model == nil) {
                Button(software ? "下载并安装…" : "下载并导入…") {
                  desk.prepare(channel, "install")
                }.buttonStyle(.borderedProminent)
              } else {
                Tag(
                  name: installed == offer.version && offer.version != desk.currentVersion(channel)
                    ? "已安装，待启动" : "无需更新")
              }
            }
          }
          TextField("可信发布说明中的 SHA-256", text: hash)
            .textFieldStyle(.roundedBorder).font(.system(.callout, design: .monospaced))
          Text(
            software ? "请独立核对版本包的 64 位摘要。不要使用未知来源提供的校验值。" : "ProvMO 0.1 已内置可信摘要，留空即可。其他版本需独立核对摘要。"
          )
          .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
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
          primaryButton: .default(Text("确认")) {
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
          Button("在访达中显示启动文件") {
            NSWorkspace.shared.activateFileViewerSelecting([
              URL(fileURLWithPath: path).appendingPathComponent("start.command")
            ])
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
