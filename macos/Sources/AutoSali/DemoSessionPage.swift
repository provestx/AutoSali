#if os(macOS)
  import AutoSaliCore
  import AppKit
  import SwiftUI

  /// 仅横幅左侧可拖窗。切换到研究页后仍能看到后台会话，并可立即请求暂停。
  @MainActor struct DemoSessionRibbon: View {
    @EnvironmentObject var model: ConsoleModel
    private var official: Bool {
      model.demoStatus?.source == .official && model.demoStatus?.verified == true
    }

    var body: some View {
      HStack(spacing: 14) {
        HStack(spacing: 12) {
          Label(
            official ? "欧易官方模拟盘" : model.demoStatus?.source == .fixture ? "离线测试数据" : "模拟专户未核实",
            systemImage: official ? "checkmark.shield" : "info.circle"
          ).fontWeight(.semibold).foregroundStyle(official ? Style.teal : Style.violet)
          Text(official ? "虚拟资金" : "执行状态待核实").foregroundStyle(.secondary)
          Divider().frame(height: 14)
          Text(model.demoStatus?.title ?? "会话待核实").fontWeight(.medium)
          Spacer(minLength: 0)
        }
        .overlay { WindowDragHandle().accessibilityHidden(true) }
        .help("拖动此处移动窗口")
        if let status = model.demoStatus, !status.urgentSymbols.isEmpty {
          Button("保护待核 · 查看") { model.page = .safety }.tint(Style.loss).buttonStyle(.borderedProminent)
        }
        if model.page != .demoSession {
          if model.demoStatus?.canPause == true {
            Button("暂停会话") { model.pauseDemo() }.disabled(model.disabled)
          }
          Button("管理会话") { model.page = .demoSession }
        }
      }.font(.body).frame(minHeight: 26)
        .padding(.horizontal, 24).padding(.vertical, 8)
        .background((official ? Style.teal : Style.violet).opacity(0.075))
    }
  }

  @MainActor struct DemoSessionPage: View {
    @EnvironmentObject var model: ConsoleModel
    @ObservedObject var desk: ReleaseDesk
    let scrollToTop: () -> Void
    @StateObject private var strategyPanel = StrategyPanelState()
    private var status: DemoSessionStatus? { model.demoStatus }
    private var selectedDeployment: DemoDeployment.Package? {
      desk.info?.deployment?.usable(at: model.now, offset: status?.serverOffsetMs ?? 0)
    }
    private var configured: Bool { status?.configured == true }
    private var action: DemoSessionControls.Action {
      model.demo.mode.action
    }
    private var ready: Bool {
      guard model.demo.mode == .monitor || model.demo.mode == sessionMode else { return false }
      if model.demo.mode == .pair {
        if status?.startedAt == nil {
          guard let item = desk.flow, item.operators, model.demo.pairSelection == item else { return false }
        }
        return model.demo.allows(action, at: model.now, modelReady: false)
      }
      if model.demo.mode == .fifteen && action == .three {
        if selectedDeployment == nil || model.demo.deployment != selectedDeployment { return false }
        return !desk.busy && model.demo.allows(action, at: model.now, modelReady: model.modelReady)
      }
      return (action != .three || status?.resumeExits == true
        || (desk.info?.unifiedReady == true && !desk.busy))
        && model.demo.allows(action, at: model.now, modelReady: model.modelReady)
    }
    private var resuming: Bool { status?.state == .paused && status?.startedAt != nil }

    var body: some View {
      VStack(alignment: .leading, spacing: 16) {
        HStack(spacing: 14) {
          Heading(title: "模拟盘会话", detail: "OKX 全球站  /  虚拟资金  /  北京时间")
          Button("策略详情") { strategyPanel.expanded.toggle() }
            .keyboardShortcut("s", modifiers: [.command, .shift])
            .accessibilityIdentifier("strategy.center")
        }.id("session.top")
        session
        if let status { DemoRiskBanner(status: status) }
        if let status, status.source == .official, status.state == .running, status.pairName != nil {
          ObserverPanel().id(status.startedAt)
        }
        if status?.reviewRequired == true, status?.state != .ended {
          Label("新增已锁定。请复核原委托和余仓，空仓后重新确认。", systemImage: "lock.fill").foregroundStyle(Style.loss)
        }
        if let status, status.finishing == true || status.resumeExits == true || status.pending == true {
          Button("查看各合约的持仓、保护和收尾进度") { model.page = .safety }.buttonStyle(.link)
        }
        if let status, let report = status.fault { diagnostic(report, status: status) }
        if strategyPanel.expanded {
          ModelStrategy(desk: desk)
            .transition(.opacity)
        }
        if canChooseMode { modePanel }
        if !hasSession { setup }
        if let status, let account = status.account, status.verified, status.source == .official {
          DemoHome(status: status, account: account).equatable()
          if status.threeMinute != true {
            DemoHoldings(status: status, account: account)
          }
        }
        if let status { audit(status).quietGroup() }
        if hasSession {
          DisclosureGroup("连接与模型信息") { setup.padding(.top, 8) }.quietGroup()
        }
        exports
      }
      .fixedSize(horizontal: false, vertical: true)
      .onChange(of: status?.resident?.digest) { _, value in
        if sessionMode == .fifteen, value != desk.info?.deployment?.installed?.digest { desk.refresh() }
      }
      .onChange(of: model.connected && !model.replacedWindow && !hasSession, initial: true) { _, ready in
        if ready { desk.loadInstalledIfNeeded() }
      }
      .onChange(of: desk.flow, initial: true) { _, item in
        if item != model.demo.pairSelection { model.demo.pairSelection = item }
      }
      .onChange(of: selectedDeployment, initial: true) { _, package in
        model.demo.deployment = package
      }
      .onChange(of: strategyPanel.expanded) { _, _ in scrollToTop() }
      .onChange(of: sessionMode, initial: true) { _, mode in
        // 仅恢复旧会话时需要旧版部署信息。
        if mode != .pair && mode != .monitor && !desk.busy {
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

    private var hasSession: Bool {
      status?.startedAt != nil && status?.state != .ended
    }

    private var canChooseMode: Bool {
      status?.canPause != true && status?.state != .finishing && status?.resumeExits != true
    }

    private var setup: some View {
      PairedColumns(minimum: 318) {
        connection
        selection
      }
    }

    private var exports: some View {
      Panel("会话记录", "按日期导出全部会话，或单独导出本场") {
        DemoDayExport(load: { try await Client().demoObserve($0) })
        if status?.runExportID != nil {
          DemoRunExport(status: status, load: { try await Client().demoObserve($0) })
            .id(status?.runExportID)
          Text("账户权益包含其他活动，不能直接当作模型收益。")
            .font(.callout).foregroundStyle(.secondary)
        }
      }
    }

    // 旧会话只能继续原模式，不能用它创建新会话。
    private var sessionMode: DemoSessionControls.Mode {
      guard hasSession, let status else { return .pair }
      if status.pairVersion != nil { return .pair }
      if status.horizonSeconds == 900 { return .fifteen }
      if status.threeMinute == true { return .three }
      if status.experiment == true { return .experiment }
      if status.researchOnly { return .history }
      return .monitor
    }

    private var modePanel: some View {
      Panel("运行模式") {
        Picker("运行模式", selection: $model.demo.mode) {
          Text("仅观察专户").tag(DemoSessionControls.Mode.monitor)
          if sessionMode != .monitor {
            Text(hasSession ? "继续原会话" : desk.name(for: status) + " 模拟交易").tag(sessionMode)
          }
        }
        .pickerStyle(.segmented).labelsHidden().controlSize(.large)
        .disabled(model.disabled || status?.processing == true)
        .accessibilityIdentifier("demo.mode")
        if model.demo.mode == .pair {
          pairSettings
        } else if !hasSession {
          Label("只记录账户变化，不提交委托。", systemImage: "lock")
            .font(.callout).foregroundStyle(.secondary)
        }
      }
    }

    @ViewBuilder private var pairSettings: some View {
      if hasSession {
        if let pair = status?.frozenPair {
          Text(pair.sessionLabel + " · 最多 \(pair.seats) 席")
          Text(pair.budget).font(.callout)
        } else {
          Text("请先结束当前会话，再验证账户。").foregroundStyle(Style.amber)
        }
      } else {
        if let item = desk.flow, item.operators {
          Label(item.name + " · 已安装", systemImage: "checkmark.circle")
            .foregroundStyle(Style.teal)
          if model.demo.pairSelection == item {
            ModulePicker(item: item).id(item.manifest)
          }
          if let pair = model.demo.selectedPair {
            Picker("最多持仓数", selection: $model.demo.pairSeats) {
              ForEach(pair.minimum...(model.demo.moduleOption?.limit ?? 5), id: \.self) { n in Text("\(n) 席").tag(n) }
            }.pickerStyle(.segmented).frame(maxWidth: 420)
              .disabled(model.disabled || status?.processing == true)
              .accessibilityIdentifier("demo.pair.seats")
            Text(pair.budget)
          }
        } else if let progress = desk.flowProgress {
          HStack { ProgressView().controlSize(.small); Text(progress) }
        } else if !desk.loadingInstalled {
          if let issue = desk.flowIssue { Text(issue).foregroundStyle(Style.amber) }
          Button("检查更新或安装") { model.page = .provmo }
        }
        Text("每 15 分钟评估一次，确认启动后才会提交模拟委托。")
        Text(PairPlan.warmup).font(.callout).foregroundStyle(.secondary)
        if model.demo.selectedPair != nil {
          Button("核对并启动…") { prepare(action) }.disabled(!ready || model.busy)
        }
      }
    }

    private func diagnostic(_ report: RunDiagnostic, status: DemoSessionStatus) -> some View {
      let recovered = report.faultRecovered != nil
      let blocked = status.state == .blocked || !status.verified
      let critical = status.recoveryChecks == nil && report.critical(blocked: blocked)
      let heading = report.notice(ended: status.state == .ended)
      let icon = critical ? "exclamationmark.triangle.fill" : "info.circle"
      return DisclosureGroup {
        VStack(alignment: .leading, spacing: 4) {
          Text(report.summary)
          Text(report.timeline).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
          if recovered && status.state == .paused { Text("执行仍暂停，继续前须重新确认。") }
        }.textSelection(.enabled)
      } label: {
        VStack(alignment: .leading, spacing: 4) {
          if report.interruptedRead, let count = status.recoveryChecks ?? status.readOnlyChecks {
            Label(report.readStatus + " · 只读复核 " + String(count) + "/2 · 暂缓提交", systemImage: "wifi.exclamationmark")
              .font(.callout.monospacedDigit()).foregroundStyle(Style.amber)
            Text(report.summary + " · 连续 " + String(report.faultCount) + " 次").font(.callout)
            if let stamp = status.lastAccountAt {
              Text("最近有效快照 " + DemoSessionStatus.eventTime(stamp)).font(.caption.monospacedDigit())
            }
            Text(status.readOnlyChecks != nil ? "只恢复读取，执行仍暂停，未决单不会重发。"
              : status.finishing == true ? "核实后只继续收尾，未决单不会重发。" : "连续两次核实后才继续原场次，未决单不会重发。")
              .font(.caption)
          } else if let count = status.recoveryChecks {
            Label("自动复核中 · \(count)/2 · 暂缓提交", systemImage: icon)
              .font(.callout.monospacedDigit()).foregroundStyle(Style.amber)
            Text(report.summary).font(.callout)
            Text(status.finishing == true ? "核对完成后仅继续收尾，不新增。" : "确认原委托、成交、仓位和保护后继续原会话。").font(.caption)
          } else if status.permitsRecovery {
            Label(report.summary, systemImage: "exclamationmark.circle").foregroundStyle(Style.amber)
            Text("自动复核已超时，执行暂停。请检查网络及模拟盘保护单，再确认复核。").font(.callout)
          } else if report.interruptedRead {
            Label(report.summary, systemImage: "wifi.exclamationmark").foregroundStyle(Style.amber)
            Text(status.verified ? "本次读取未完成，等待下一次核实。" : "暂未取得有效快照。请检查连接并复核，勿重复提交。").font(.caption)
          } else if critical {
            Label(heading, systemImage: icon).foregroundStyle(Style.loss)
            Text(report.faultPending ? "回执未决，请核对原委托，勿重发。" : "请核对模拟专户、持仓和保护状态后再继续。")
              .font(.callout).foregroundStyle(Style.loss)
          } else if recovered {
            Label(heading, systemImage: "checkmark.circle").font(.caption).foregroundStyle(.secondary)
          } else {
            Label(heading, systemImage: icon).font(.callout).foregroundStyle(Style.amber)
          }
        }
      }.accessibilityIdentifier("demo.diagnostic")
    }

    private func audit(_ value: DemoSessionStatus) -> some View {
      let lines = auditLines(value)
      return DisclosureGroup("资金明细与时间记录") {
        VStack(alignment: .leading, spacing: 6) {
          ForEach(lines.indices, id: \.self) { index in
            Text(verbatim: lines[index])
          }
        }.font(.callout.monospacedDigit()).textSelection(.enabled).frame(
          maxWidth: .infinity, alignment: .leading)
      }.accessibilityIdentifier("demo.audit")
    }

    private func auditLines(_ value: DemoSessionStatus) -> [String] {
      let synced = DemoSessionStatus.eventTime(model.demo.snapshotAt)
      var lines = ["\(value.source.title) · 本机同步 \(synced)"]
      if let digest = value.fifteenDigest { lines.append("模型校验码 " + digest) }
      if let offset = value.serverOffsetMs, let uncertainty = value.clockUncertaintyMs {
        lines.append("最近校时 · 欧易相对本机 \(offset) ms · 采样不确定度 ±\(uncertainty) ms")
      }
      if let stamp = value.lastAccountAt {
        lines.append("上次专户回执 \(DemoSessionStatus.eventTime(stamp))")
      }
      if let account = value.account {
        let pending = value.pending == true ? "委托待核实" : "无未决委托"
        lines.append("挂单 \(account.openOrders) · 策略单 \(account.stops) · \(pending)")
      }
      if let change = value.change {
        lines.append("权益变化从 \(DemoSessionStatus.eventTime(change.since)) 的首笔快照计算，包含转入转出及费用。")
      }
      let transfers = value.bills?.transfers ?? "未知"
      let fees = value.bills?.tradingFees ?? "未知"
      let funding = value.bills?.funding ?? "未知"
      lines.append("净转入 \(transfers) · 交易费 \(fees) · 资金费 \(funding) USDT")
      if let at = value.bills?.through {
        lines.append("账单截至 \(DemoSessionStatus.eventTime(at))，支出为负。")
      }
      for item in value.portfolio?.items ?? [] {
        lines.append("\(item.instId) · 常规 / 备用止损风险 \(item.riskNormal) / \(item.riskBackup) USDT")
      }
      return lines
    }

    private var session: some View {
      VStack(alignment: .leading, spacing: 12) {
        ViewThatFits(in: .horizontal) {
          HStack(spacing: 14) { identity; Spacer(minLength: 8); actions }
          VStack(alignment: .leading, spacing: 12) { identity; actions }
        }
        if let status, status.finishing == true || status.state == .finishing {
          VStack(alignment: .leading, spacing: 5) {
            Label(status.finishSummary, systemImage: "clock.arrow.circlepath").font(.headline)
            if let at = status.lastAccountAt {
              Text("最近账户快照 " + DemoSessionStatus.eventTime(at)).font(.caption.monospacedDigit())
            }
            if let at = status.verifiedAt {
              Text("最近身份核验 " + DemoSessionStatus.eventTime(at)).font(.caption.monospacedDigit())
            }
            if status.canVerify {
              Button("只读复核原账户") { model.verifyDemo() }.disabled(model.disabled)
            }
          }.accessibilityIdentifier("demo.finishing")
        }
        if status?.experiment == true && status?.threeMinute != true {
          Label(status?.matchesExperiment == true
            ? "官方模拟实验 · 仅虚拟资金" : "实验契约或模拟环境待核实",
            systemImage: "flask").font(.headline).foregroundStyle(Style.violet)
          if let message = status?.currentExperimentMessage {
            Text("最近实验记录 · " + message).fixedSize(horizontal: false, vertical: true)
          }
        }
        if let text = model.demoProgress {
          HStack {
            ProgressView().controlSize(.small)
            Text(text)
          }
        } else if status?.permitsRetirement == true {
          Label(guidance, systemImage: "doc.text.magnifyingglass")
            .foregroundStyle(Style.amber).fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("demo.retire.detail")
        } else if let issue = model.demo.fault ?? status?.problem {
          let interrupted = status?.fault?.interruptedRead == true || issue == .timeout || issue == .limited
          Label(issue.guidance, systemImage: interrupted ? "wifi.exclamationmark" : "exclamationmark.triangle.fill")
            .foregroundStyle(interrupted ? Style.amber : Style.loss)
        } else if status?.state != .running && status?.state != .finishing {
          Label(guidance, systemImage: "info.circle").font(.callout).foregroundStyle(.secondary)
            .lineSpacing(3).fixedSize(horizontal: false, vertical: true)
        }
      }.padding(18).frame(maxWidth: .infinity, alignment: .leading).panelSurface()
    }

    private var identity: some View {
      VStack(alignment: .leading, spacing: 4) {
        HStack(spacing: 10) {
          Text(status?.title ?? "等待后台核实").font(.title2.weight(.semibold))
          if let name = status?.pairName {
            Tag(name: name, tint: Style.violet)
          } else if status?.model != nil {
            Tag(name: "原会话", tint: Style.violet)
          }
        }
        if let frozen = status?.strategy {
          Text(frozen.fingerprint).font(.caption.monospaced()).help(frozen.digest)
            .accessibilityIdentifier("strategy.runDigest")
        }
        if let start = status?.startedAt {
          Text(
            "北京 " + DemoSessionStatus.beijingTime(start) + " 启动"
              + (status?.threeMinute == true ? " · 仅模拟交易" : "")
          )
          .font(.callout.monospacedDigit()).foregroundStyle(.secondary)
        }
      }
    }

    private var actions: some View {
      HStack(spacing: 10) {
        if status?.permitsRetirement == true {
          Button("核对手动平仓并结案…") { prepare(.retire) }
            .buttonStyle(.borderedProminent).accessibilityIdentifier("demo.retire")
        } else if status?.permitsRecovery == true {
          Button(status?.finishing == true ? "复核并继续收尾…" : "复核并恢复原会话…") { prepare(.recover) }
            .buttonStyle(.borderedProminent).accessibilityIdentifier("demo.recover")
        } else if let status, status.resumeExits == true {
          ResumeExitButton(status: status)
        } else if status?.canPause == true {
          Button("暂停会话") { model.pauseDemo() }
            .buttonStyle(.borderedProminent).accessibilityIdentifier("demo.pause")
        } else {
          Button(
            model.demo.mode == .pair ? (resuming ? "继续模拟交易…" : "启动模拟交易…") :
              action == .experiment ? (resuming ? "继续模拟实验…" : "启动模拟实验…") : (resuming ? "继续…" : "启动…")
          ) {
            prepare(action)
          }
          .buttonStyle(.borderedProminent).disabled(!ready).help(ready ? "核对本次运行范围" : guidance)
          .accessibilityIdentifier("demo.start")
        }
        Button(status?.endLabel ?? "结束…") { prepare(.end) }
          .buttonStyle(.bordered).foregroundStyle(Style.loss).disabled(status?.canEnd != true)
          .accessibilityIdentifier("demo.end")
        Button("模拟盘观察") { model.page = .demoObserve }
      }.controlSize(.large).disabled(model.busy)
    }

    private var guidance: String {
      guard let status else {
        return model.connected
          ? "未取得最新模拟盘状态。请刷新，并检查应用与后台版本。"
          : "会话状态未核实，后台可能仍在运行。关闭窗口不会代为平仓，请核对模拟专户。"
      }
      if status.source == .fixture { return "当前为离线测试数据，所有模拟盘操作已停用。" }
      if status.processing { return "本机后台正在核验，请等待结果，无需重复提交。" }
      if status.permitsRetirement {
        return status.retireIssue ?? "账户已空，原只减仓请求被拒或仍查无回执。若本人已在欧易模拟盘手动平仓，可只读核对并结案。"
      }
      if status.permitsRecovery {
        if status.fault?.faultCheck?.hasPrefix("algo_") == true {
          return "继续沿用原策略和预算。确认后会再次检查仓位保护，异常或超时将保持暂停。"
        }
        return status.finishing == true ? "只复核原仓与收尾条件，不能恢复新增。" : "保持本场策略和预算，重新核实前不提交。"
      }
      if status.recoveryChecks != nil { return "暂缓提交，正在按原编号只读复核，不重发委托。" }
      if status.resumeExits == true { return status.finishSummary }
      if status.state == .finishing {
        if status.finishImmediate == true && status.verified {
          return "停止开仓，逐一核对委托、成交、保护和持仓。仅平掉本场已核实的仓位，处理完后结束。"
        }
        if status.verified
          && (status.threeMinute == true || (status.experiment == true && status.matchesExperiment))
        {
          return "收尾中 · 停止新增，继续按实验退出条件监测本会话余仓并核对回执。无未决事项后结束。"
        }
        return status.verified
          ? "收尾中 · 持续核对剩余持仓、挂单及保护状态。确认空仓且没有未决事项后自动结束。不会代为平仓。"
          : "收尾尚未完成。请验证原专户，核实挂单与持仓。"
      }
      if status.state == .ended { return "会话已结束。再次启动前请验证连接。" }
      if status.pairVersion != nil && status.state == .paused {
        return "确认继续后，将沿用原模型和持仓上限。"
      }
      if status.horizonSeconds == 900 {
        if status.state == .blocked { return "已暂停开仓，请检查委托、持仓和保护状态。" }
        if status.state == .paused { return "选择「继续原会话」并确认，或结束当前会话。" }
        return "每 15 分钟评估一次。暂停后请核对未完成的委托和持仓。"
      }
      if status.threeMinute == true {
        if status.state == .blocked { return "已阻止新增，请核对专户、原委托和连接状态。" }
        if status.resumeExits == true {
          return "原执行授权已停，本机不主动止盈止损。请核对模拟盘保护与余仓。收尾仅减仓，不能恢复新增。"
        }
        if status.unresolved { return "请核对委托、持仓与保护。暂停时不会主动发出退出委托。请勿重复提交。" }
        if status.state == .running, let strategy = status.strategy {
          return strategy.allocation + " · 本场策略和持仓上限已确定。"
        }
        if status.state == .running { return "全市场分批评估，不同币可同时多空，最多三个币种，单币不加仓。暂停停止策略，结束停止新增并核对余仓。" }
        if status.state == .paused { return "选择「继续原会话」，或结束后重新验证再切换模式。" }
      }
      if status.experiment == true && status.state != .paused {
        if !status.matchesExperiment { return "实验契约不匹配，请暂停并核对本机版本和专户。" }
        if !status.verified || status.state == .blocked {
          return "实验受限，请核对专户原委托、持仓与保护。勿重复提交。"
        }
        if status.pending == true { return "正在核对原委托与逐笔成交，未确认前不重复提交。" }
        if status.hasPosition == true { return "请在「持仓与收尾」检查仓位和保护状态。" }
        return "原会话仍在运行。结束后才可切换模型。"
      }
      if status.experiment == true && status.state == .paused && !status.unresolved
        && action != .experiment
      {
        return "保留原实验记录。选择「继续原会话」并确认，或结束本次会话。"
      }
      if status.experiment == true && status.state == .paused && status.unresolved {
        return "实验已暂停。请在欧易模拟盘核对持仓、保护、挂单及未决回执。"
      }
      if status.unresolved {
        return status.verified
          ? "专户有委托或持仓。仅观察并核对，退出规则未获验证，不会接管或撤销。"
          : "上次有未决记录。请验证原专户，核对委托、持仓及保护。"
      }
      if status.state == .observing {
        return "当前只记录账户变化。要启动模拟交易，请先结束观察，再验证账户。"
      }
      if status.researchOnly {
        return "已记录历史样本复算。此模式不执行自动模拟委托。"
      }
      if status.state == .running {
        return "请在「模拟盘观察」查看决策和回执。暂停仅停止新增委托，未决委托和持仓仍需核对。"
      }
      if status.state == .blocked { return "会话受限，请先核对未决委托、实际仓位、保护及风险记录。" }
      if status.configured == nil { return "后台尚未报告凭据状态。请核对本机版本并刷新。" }
      if !configured { return "先设置模拟盘 API。验证通过后自动监测专户。确认启动后才会提交模拟委托。" }
      if !status.verified { return "已保存凭据。请先验证模拟专户身份、权限及连接。" }
      if action == .monitor { return "启动后记录专户变化。不提交委托。" }
      if model.demo.mode == .pair {
        guard let pair = model.demo.selectedPair else {
          if desk.loadingInstalled { return "每 15 分钟评估一次。" }
          return desk.flow == nil ? "请前往 ProvMO 查看安装状态。" : "请查看下方策略状态。"
        }
        return "已选" + pair.sessionLabel + "。确认启动后才会提交模拟委托。"
      }
      if action == .three && model.demo.mode == .fifteen {
        return "请检查原会话的账户和持仓。"
      }
      if action == .three {
        if status.startedAt != nil { return "请先结束当前会话，再验证同一模拟账户。" }
        if desk.info?.unifiedReady != true { return "无法验证原会话的模型。" }
        if !ready { return "请核对专户、未决委托和持仓后刷新。" }
        return "继续前请核对原会话的设置。"
      }
      if !model.modelReady { return "无法验证原会话的模型，请检查本机安装。" }
      if action == .experiment {
        if !status.matchesExperiment { return "未核实实验契约，请检查应用和本机后台版本并重新验证专户。" }
        if status.startedAt != nil && status.experiment != true {
          return "请先结束当前会话，再验证专户并选择官方模拟实验。"
        }
        if !ready { return "实验尚未就绪，请刷新并核对专户、挂单、持仓及保护状态。" }
        return "确认后按原会话的设置继续。"
      }
      if !ready { return "启动条件尚未满足。请核对模拟专户、模型用途和后台检查结果。" }
      return "启动后持续记录专户变化，另行复算历史样本。暂停研究后仍会刷新专户。"
    }

    private var connection: some View {
      Panel("模拟盘 API") {
        Label(connectionTitle, systemImage: configured ? "key.fill" : "key")
          .fontWeight(.medium)
        if let stamp = status?.verifiedAt, stamp > 0 {
          Text("上次核验 " + DemoSessionStatus.eventTime(stamp))
            .foregroundStyle(.secondary).font(.callout.monospacedDigit())
        }
        Text("凭据只保存在这台 Mac 的钥匙串。验证只读，不发起委托。")
          .foregroundStyle(.secondary)
        if status?.sessionId != nil && status?.state != .ended {
          Text("更换或删除前请先结束会话。").foregroundStyle(.secondary)
        }
        HStack {
          if configured {
            Button("验证连接") { model.verifyDemo() }
              .buttonStyle(.borderedProminent).disabled(status?.canVerify != true)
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
      Panel("模型") {
        if hasSession {
          Text(status?.pairName ?? "沿用原会话设置")
        } else {
          Text(desk.name(for: status)).fontWeight(.medium)
          Text(desk.flow == nil ? (desk.flowProgress ?? desk.flowIssue ?? "等待载入") : "已安装")
            .foregroundStyle(.secondary)
        }
        Button("查看 ProvMO") { model.page = .provmo }
      }
    }

    private func prepare(_ action: DemoSessionControls.Action) {
      model.demo.prepare(action, at: model.now, modelReady: model.modelReady)
    }
  }

  @MainActor private final class CaptureState: ObservableObject {
    @Published var status: ObserverStatus?
    @Published var busy = false
    @Published var failed = false

    func refresh(toggle: ObserverStatus? = nil) async {
      guard !busy else { return }
      busy = true
      defer { busy = false }
      do {
        status = try await Client().observer(toggling: toggle)
        failed = false
      } catch { failed = true }
    }
  }

  @MainActor private struct ObserverPanel: View {
    @StateObject private var capture = CaptureState()

    var body: some View {
      VStack(alignment: .leading, spacing: 6) {
        if let status = capture.status {
          HStack {
            Label(status.enabled ? "正在采集公开行情" : "行情采集已暂停", systemImage: "waveform.path")
            Spacer()
            Button(status.enabled ? "暂停采集" : "继续采集") {
              Task { await capture.refresh(toggle: status) }
            }.disabled(capture.busy || capture.failed)
          }
          Text("本次已保存 \(status.samples) 组 · 等待写入 \(status.pending) 组 · 缺测 \(status.missing) 组")
            .monospacedDigit()
          if status.errors + status.dropped > 0 {
            Text("采集异常 \(status.errors) 组 · 队列丢弃 \(status.dropped) 组").foregroundStyle(Style.amber)
          }
          if status.enabled && !status.clock { Text("等待交易所校时").foregroundStyle(Style.amber) }
          Text("仅采集，暂无预测。数据保存在本机，不参与下单。").foregroundStyle(.secondary)
        }
        if capture.failed { Text("暂时无法读取采集状态").foregroundStyle(Style.amber) }
      }.font(.callout)
        .task {
          while !Task.isCancelled {
            await capture.refresh()
            do { try await Task.sleep(for: .seconds(5)) } catch { return }
          }
        }
    }
  }
#endif
