#if os(macOS)
  import AutoSaliCore
  import SwiftUI

  /// 仅横幅左侧可拖窗。切换到研究页后仍能看到后台会话，并可立即请求暂停。
  @MainActor struct DemoSessionRibbon: View {
    @EnvironmentObject var model: ConsoleModel

    var body: some View {
      HStack(spacing: 14) {
        HStack(spacing: 12) {
          Label("欧易模拟盘", systemImage: "checkmark.shield")
            .fontWeight(.semibold).foregroundStyle(Style.teal)
          Text("虚拟资金").foregroundStyle(.secondary)
          Divider().frame(height: 14)
          Text(model.demoStatus?.title ?? "会话待核实").fontWeight(.medium)
          if model.demoStatus?.source == .fixture {
            Tag(name: "离线测试", tint: Style.violet)
          }
          Spacer(minLength: 0)
        }
        .overlay { WindowDragHandle().accessibilityHidden(true) }
        .help("拖动此处移动窗口")
        if model.page != .demoSession {
          if model.demoStatus?.canPause == true {
            Button("暂停会话") { model.pauseDemo() }.disabled(model.disabled)
          }
          Button("管理会话") { model.page = .demoSession }
        }
      }.font(.body).frame(minHeight: 26)
        .padding(.horizontal, 24).padding(.vertical, 8)
        .background(Style.teal.opacity(0.09))
    }
  }

  @MainActor struct DemoSessionPage: View {
    @EnvironmentObject var model: ConsoleModel
    @ObservedObject var desk: ReleaseDesk
    private var status: DemoSessionStatus? { model.demoStatus }
    private var configured: Bool { status?.configured == true }
    private var ready: Bool {
      model.demo.allows(.start, at: model.now, modelReady: model.modelReady)
    }
    private var resuming: Bool { status?.state == .paused && status?.sessionId != nil }

    var body: some View {
      VStack(alignment: .leading, spacing: 16) {
        session
        LazyVGrid(
          columns: [GridItem(.adaptive(minimum: 340), spacing: 16)], alignment: .leading,
          spacing: 16
        ) {
          connection
          selection
        }
        Panel("如何核对数据") {
          Label("模拟盘观察只展示会话记录，委托受理、实际成交和持仓核对各有独立回执。", systemImage: "list.bullet.rectangle")
          Label("公开行情和旧版只读专户供查看。离线演练和研究回放不会产生模拟盘回执。", systemImage: "clock.arrow.circlepath")
        }.foregroundStyle(.secondary)
      }
      .fixedSize(horizontal: false, vertical: true)
      .onAppear {
        // 回到会话页时须重新核实本机模型，不沿用上次检查成功的副本。
        if !desk.busy {
          desk.info = nil
          desk.refresh()
        }
      }
      .sheet(isPresented: $model.demo.configuring) {
        DemoSessionSetup(replacing: configured, submit: model.configureDemo)
      }
      .onDisappear {
        model.demo.configuring = false
        model.demo.cancel()
      }
    }

    private var session: some View {
      Panel("模拟交易会话") {
        HStack {
          Text(status?.title ?? "等待后台核实").font(.title2.weight(.semibold))
          Spacer()
          if let name = status?.model {
            Tag(name: name, tint: Style.violet)
          }
        }
        if let status {
          VStack(alignment: .leading, spacing: 4) {
            Text(
              status.source.title + " · 本机同步 " + DemoSessionStatus.eventTime(model.demo.snapshotAt))
            if let stamp = status.lastAccountAt, stamp > 0 {
              Text("上次专户回执 " + DemoSessionStatus.eventTime(stamp))
            }
          }.font(.callout.monospacedDigit()).foregroundStyle(.secondary)
        }
        if let text = model.demoProgress {
          HStack {
            ProgressView().controlSize(.small)
            Text(text)
          }
        } else if let issue = model.demo.fault ?? status?.problem {
          Label(issue.guidance, systemImage: "exclamationmark.triangle.fill")
            .foregroundStyle(Style.loss)
        } else {
          Text(guidance).foregroundStyle(.secondary)
        }
        HStack(spacing: 10) {
          if status?.canPause == true {
            Button("暂停会话") { model.pauseDemo() }
              .buttonStyle(.borderedProminent).accessibilityIdentifier("demo.pause")
          } else {
            Button(resuming ? "继续模拟会话…" : "开始模拟会话…") { prepare(.start) }
              .buttonStyle(.borderedProminent).disabled(!ready)
              .accessibilityIdentifier("demo.start")
          }
          Button("结束会话…") { prepare(.end) }.disabled(status?.canEnd != true)
            .accessibilityIdentifier("demo.end")
          Spacer()
          Button("模拟盘观察") { model.page = .demoObserve }
        }.controlSize(.large).disabled(model.busy)
      }
    }

    private var guidance: String {
      guard let status else {
        return model.connected
          ? "未取得最新模拟盘状态。请刷新，并检查应用与后台版本。"
          : "会话默认暂停。请连接本机后台以核实状态，断开窗口无法确认交易所的委托结果。"
      }
      if status.source == .fixture { return "当前为离线测试数据，所有模拟盘操作已停用。" }
      if status.processing { return "本机后台正在核验，请等待结果，无需重复提交。" }
      if status.unresolved {
        return "还有待核实委托或持仓。暂停仅停止新增，结案前请在「模拟盘观察」核对回执、余仓和保护。"
      }
      if status.researchOnly {
        return "仅核对欧易模拟专户，展示 ProvMO 0.1 的历史研究结果。当前模型没有模拟委托权限。"
      }
      if status.state == .running {
        return "请在「模拟盘观察」查看决策和回执。暂停仅停止新增委托，未决委托和持仓仍需核对。"
      }
      if status.state == .blocked { return "会话受限，请先核对未决委托、实际仓位、保护及风险记录。" }
      if status.configured == nil { return "后台尚未报告凭据状态。请核对本机版本并刷新。" }
      if !configured { return "先设置模拟 API，再选择已核实的模型。验证通过后仍需手动启动。" }
      if !status.verified { return "已保存凭据。请先验证模拟专户身份、权限及连接。" }
      if !model.modelReady { return "请在 ProvMO 页面安装并核对本机冻结模型。" }
      if !model.demo.selected { return "请选择本次会话的模型。模型选择不会改变已安装的版本。" }
      if !ready { return "启动条件尚未满足。请核对模拟专户、模型用途和后台检查结果。" }
      return "可以启动模拟专户核对和历史复算。ProvMO 0.1 的研究预测不会触发委托。"
    }

    private var connection: some View {
      Panel("1   模拟盘 API", "欧易全球站 · 独立标准模拟子账户") {
        Label(connectionTitle, systemImage: configured ? "key.fill" : "key")
          .fontWeight(.medium)
        if let stamp = status?.verifiedAt, stamp > 0 {
          Text("上次核验 " + DemoSessionStatus.eventTime(stamp))
            .foregroundStyle(.secondary).font(.callout.monospacedDigit())
        }
        Text("凭据只保存在这台 Mac 的钥匙串。验证只读，不发起委托。")
          .foregroundStyle(.secondary)
        HStack {
          if configured {
            Button("验证连接") { model.verifyDemo() }
              .disabled(status?.canVerify != true)
            Button("更换…") { model.demo.configuring = true }
              .disabled(status?.canEdit != true)
            Button("删除…", role: .destructive) { prepare(.delete) }
              .disabled(status?.canEdit != true)
          } else {
            Button("设置模拟盘 API…") { model.demo.configuring = true }
              .buttonStyle(.borderedProminent).disabled(status?.canEdit != true)
              .accessibilityIdentifier("demo.configure")
          }
        }.disabled(model.disabled)
      }
    }

    private var connectionTitle: String {
      guard let status else { return "配置待核实" }
      if status.source == .fixture { return "离线测试" }
      if status.state == .checking { return "正在验证" }
      if status.configured == nil { return "配置待核实" }
      if !configured { return "尚未配置" }
      if status.verified && status.source == .official && model.demo.fault == nil
        && status.problem == nil
      {
        return "模拟专户已验证"
      }
      return "已保存 · 待验证"
    }

    private var selection: some View {
      Panel("2   选择模型", "使用已核实的本机版本") {
        HStack {
          Text("本机版本").foregroundStyle(.secondary)
          Spacer()
          Text(version).fontWeight(.medium)
        }
        Picker("会话模型", selection: $model.demo.selected) {
          Text("请选择模型").tag(false)
          Text(DemoSessionStatus.modelName + " · 冻结研究版").tag(true)
        }.disabled(!model.modelReady || model.disabled || status == nil || status?.canPause == true)
        Text("ProvMO 0.1 仅供历史研究，未证明盈利优势。研究输出不触发委托。")
          .foregroundStyle(.secondary)
        Button("查看模型与版本") { model.page = .provmo }
      }
    }

    private var version: String {
      if desk.busy { return "正在核对…" }
      if desk.info?.damaged == true { return "校验未通过" }
      guard desk.info != nil else { return "未核实" }
      return desk.current.map { "ProvMO " + $0.manifest.version } ?? "未安装"
    }

    private func prepare(_ action: DemoSessionControls.Action) {
      model.demo.prepare(action, at: model.now, modelReady: model.modelReady)
    }
  }

  @MainActor extension ConsoleView {
    func demoConfirmation(_ proposal: DemoSessionControls.Confirmation) -> Alert {
      let title: String
      let detail: String
      let button: String
      switch proposal.action {
      case .start:
        let resuming = model.demoStatus?.state == .paused && model.demoStatus?.sessionId != nil
        title = resuming ? "继续欧易模拟会话？" : "启动欧易模拟会话？"
        detail = "将核对已验证的欧易模拟专户和虚拟资金。ProvMO 0.1 仅供历史研究，其预测不会触发委托。"
        button = resuming ? "确认继续" : "确认启动"
      case .end:
        title = "结束本次模拟会话？"
        detail = "结束请求不会证明挂单已撤销或持仓已平。请在「模拟盘观察」核对未决委托、成交和剩余仓位。"
        button = "确认结束"
      case .delete:
        title = "从本机删除模拟盘凭据？"
        detail = "只移除本机模拟交易钥匙串条目。不会撤销欧易 API、取消委托或删除历史记录。"
        button = "从本机删除"
      }
      return Alert(
        title: Text(title), message: Text(detail),
        primaryButton: .destructive(Text(button)) { model.confirmDemo(proposal) },
        secondaryButton: .cancel(Text("取消")) { model.demo.cancel() })
    }
  }
#endif
