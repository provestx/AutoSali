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
          Text(official ? "虚拟资金" : "委托已停用").foregroundStyle(.secondary)
          Divider().frame(height: 14)
          Text(model.demoStatus?.title ?? "会话待核实").fontWeight(.medium)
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
    private var action: DemoSessionControls.Action {
      model.demo.mode.action
    }
    private var ready: Bool {
      (action != .three || status?.resumeExits == true
        || (desk.info?.unifiedReady == true && !desk.busy))
        && model.demo.allows(action, at: model.now, modelReady: model.modelReady)
    }
    private var resuming: Bool { status?.state == .paused && status?.startedAt != nil }

    var body: some View {
      VStack(alignment: .leading, spacing: 16) {
        session
        if status?.reviewRequired == true, status?.state != .ended {
          Label("新增已锁定。请复核原委托和余仓，空仓后重新确认。", systemImage: "lock.fill").foregroundStyle(Style.loss)
        }
        if let status, status.finishing == true || status.resumeExits == true || status.pending == true {
          Button("逐币查看持仓、保护与收尾进度") { model.page = .safety }.buttonStyle(.link)
        }
        if let status, let report = status.fault { diagnostic(report, status: status) }
        if action == .three || status?.threeMinute == true {
          DisclosureGroup("策略中心 · " + (model.demo.nextStrategy?.label ?? "选择下次策略")) {
            StrategyLibraryView { model.demo.nextStrategy = $0 }
          }.accessibilityIdentifier("strategy.center")
        }
        if let status, let account = status.account, status.verified, status.source == .official {
          DemoHome(status: status, account: account).equatable()
          if status.threeMinute == true {
            DemoEquity(status: status).equatable()
          } else {
            LazyVGrid(
              columns: [GridItem(.adaptive(minimum: 380), spacing: 16, alignment: .topLeading)],
              alignment: .leading, spacing: 16
            ) {
              DemoEquity(status: status).equatable()
              DemoHoldings(status: status, account: account)
            }
          }
        }
        if let status { audit(status) }
        if status?.startedAt != nil && status?.state != .ended {
          DisclosureGroup("连接与模型信息") { setup }
        } else {
          setup
        }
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

    private var setup: some View {
      VStack(alignment: .leading, spacing: 14) {
        LazyVGrid(
          columns: [GridItem(.adaptive(minimum: 340), spacing: 16)], alignment: .leading,
          spacing: 16
        ) {
          connection
          selection
        }
        Panel("如何核对数据") {
          Label("权益和浮动盈亏来自专户快照，包含账户内其他活动。不能据此计算模型收益。", systemImage: "list.bullet.rectangle")
          Label("公开行情和旧版只读专户供查看。离线演练和研究回放不会产生模拟盘回执。", systemImage: "clock.arrow.circlepath")
        }.foregroundStyle(.secondary)
      }
    }

    private var budgetPicker: some View {
      VStack(alignment: .leading, spacing: 4) {
        Picker("资金预算", selection: $model.demo.notionalPercent) {
          ForEach(DemoSessionStatus.percentages, id: \.self) { value in
            Text(value == 0 ? "最小张数" : "\(value)%").tag(value)
          }
          Text("满仓探索").tag(DemoSessionStatus.fullBudgetChoice)
        }.pickerStyle(.segmented).frame(maxWidth: 650).accessibilityIdentifier("demo.notionalPercent")
        let slots = model.demo.useCatalog ? model.demo.positionLimit : 3
        if let status {
          Text(status.targetSummary(model.demo.notionalPercent, slots: slots))
            .font(.callout.monospacedDigit())
        }
        if model.demo.notionalPercent == DemoSessionStatus.fullBudgetChoice {
          Text(DemoSessionStatus.fullLimits).font(.callout).foregroundStyle(Style.amber)
        }
        Text("按最大币种数均分，不补空位。受盘口、可用 USDT 和风控限制。")
          .font(.caption).foregroundStyle(.secondary)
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
            Text(status.finishing == true ? "核清后仅继续收尾，不新增。" : "核清原单、成交、仓位和保护后继续原会话。").font(.caption)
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
      DisclosureGroup("资金明细与时间记录") {
        VStack(alignment: .leading, spacing: 6) {
          Text(value.source.title + " · 本机同步 " + DemoSessionStatus.eventTime(model.demo.snapshotAt))
          if let offset = value.serverOffsetMs, let uncertainty = value.clockUncertaintyMs {
            Text("最近校时 · 欧易相对本机 \(offset) ms · 采样不确定度 ±\(uncertainty) ms")
          }
          if let stamp = value.lastAccountAt {
            Text("上次专户回执 " + DemoSessionStatus.eventTime(stamp))
          }
          if let account = value.account {
            Text(
              "挂单 \(account.openOrders) · 策略单 \(account.stops) · "
                + (value.pending == true ? "委托待核实" : "无未决委托"))
          }
          if let change = value.change {
            Text("权益变化从 " + DemoSessionStatus.eventTime(change.since) + " 的首笔快照计算，包含转入转出及费用。")
          }
          Text(
            "净转入 " + (value.bills?.transfers ?? "未知") + " · 交易费 "
              + (value.bills?.tradingFees ?? "未知") + " · 资金费 " + (value.bills?.funding ?? "未知")
              + " USDT")
          if let at = value.bills?.through {
            Text("账单截至 " + DemoSessionStatus.eventTime(at) + "，支出为负。")
          }
          if let scan = value.threeScan { Text(scan.summary) }
          ForEach(value.threePoints ?? []) { point in
            if let note = point.explanation { Text(point.instId + " · " + note) }
          }
          ForEach(value.portfolio?.items ?? []) { item in
            Text(
              item.instId + " · 常规 / 兜底风险 " + item.riskNormal + " / " + item.riskBackup + " USDT")
          }
        }.font(.callout.monospacedDigit()).textSelection(.enabled).frame(
          maxWidth: .infinity, alignment: .leading)
      }.accessibilityIdentifier("demo.audit")
    }

    private var session: some View {
      VStack(alignment: .leading, spacing: 8) {
        ViewThatFits(in: .horizontal) {
          HStack(spacing: 14) {
            identity
            Spacer()
            actions
          }.frame(minWidth: 820)
          VStack(alignment: .leading, spacing: 9) {
            identity
            actions
          }
        }
        HStack {
          DemoDayExport(load: { try await Client().demoObserve($0) })
          ProvMOExport()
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
        if status?.canPause != true && (status?.state != .finishing || status?.resumeExits == true) {
          Picker("运行模式", selection: $model.demo.mode) {
            ForEach(DemoSessionControls.Mode.allCases, id: \.self) { mode in
              Text(mode.rawValue).tag(mode)
            }
          }.pickerStyle(.menu).frame(maxWidth: 350, alignment: .leading)
            .disabled(model.disabled || status?.processing == true)
            .accessibilityIdentifier("demo.mode")
          if (action == .three || action == .experiment) && status?.resumeExits != true {
            if desk.info?.unifiedReady == true {
              Text("ProvMO 0.1 · 双周期 r1 · 已在本机核验").foregroundStyle(.secondary)
            } else {
              HStack {
                Button("一键安装 ProvMO 0.1 双周期") {
                  var request = UpdateRequest(op: "installUnified", channel: .model)
                  request.confirmed = true
                  desk.send(request)
                }.disabled(desk.busy || (status?.startedAt != nil && status?.state != .ended))
                Text("使用已有私仓授权 · 24 小时 / 180 秒 · 纯数据候选 r1")
              }
              if let text = desk.progress {
                Text(text)
              } else if desk.failed, let text = desk.outcome {
                Text(text).foregroundStyle(Style.loss)
              }
            }
          }
        }
        if status?.threeMinute == true
          || (action == .three && status?.canPause != true && status?.experiment != true)
        {
          if status?.state != .running && status?.startedAt == nil {
            Toggle("用 OKX 匿名公开行情预测 · 实验", isOn: $model.demo.publicInput)
              .accessibilityIdentifier("demo.publicInput")
            Text(model.demo.publicInput ? "仅匿名读取同合约已收盘分钟线。偏离模拟标记价超过 20 基点不新增，断流不换源。委托、深度和回执仍限官方模拟盘。" : "预测与执行均使用 OKX 模拟盘。稀疏合约可能缺少有效分钟线。")
              .font(.callout).foregroundStyle(.secondary)
            Toggle("连续持仓 · 每 180 秒复评", isOn: $model.demo.rolling)
              .accessibilityIdentifier("demo.rolling")
            if model.demo.rolling {
              Toggle("成本感知 · 抑制频繁换仓", isOn: $model.demo.costAware)
                .accessibilityIdentifier("demo.costAware")
              if model.demo.costAware {
                Toggle("严格成本筛选 · 每次开仓都须覆盖预计费用", isOn: $model.demo.strictCost)
                  .accessibilityIdentifier("demo.strictCost")
              }
            }
            let terms = model.demo.strictCost ? DemoSessionStatus.costTerms : DemoSessionStatus.dynamicTerms
            Text(model.demo.rolling ? (model.demo.costAware ? terms : "仅同向达标续持，最多 10 个窗口。") : "每个预测窗口到期只减仓退出。")
              .font(.callout).foregroundStyle(.secondary)
            budgetPicker
            Toggle(
              "使用策略库 · " + (model.demo.nextStrategy?.label ?? "请先在策略中心选择"),
              isOn: $model.demo.useCatalog
            )
            .accessibilityIdentifier("strategy.use")
            if model.demo.useCatalog {
              if let pick = model.demo.nextStrategy {
                Text(pick.fingerprint).font(.caption.monospaced()).help(pick.digest)
                  .accessibilityIdentifier("strategy.previewDigest")
                Text(pick.rule.thresholds).foregroundStyle(.secondary)
                if pick.rule.multi {
                  Picker("本场最多持有", selection: $model.demo.positionLimit) {
                    Text("1 币").tag(1)
                    Text("2 币").tag(2)
                    Text("3 币").tag(3)
                    if pick.rule.five {
                      Text("4 币").tag(4)
                      Text("5 币").tag(5)
                    }
                  }.pickerStyle(.segmented).frame(maxWidth: 360)
                    .accessibilityIdentifier("strategy.limit")
                  Text("确认后本场最多 \(model.demo.positionLimit) 币 · 切换策略后请核对各自上限").bold()
                  Text("逐币核验，按确认的预算执行。未证明优势，可保持空仓。")
                    .font(.callout).foregroundStyle(.secondary)
                } else {
                  Text("旧版限 1 币。在策略中心检查新策略，安装并选择五币策略后可选 1–5 币。")
                    .foregroundStyle(.secondary)
                }
              } else {
                Text("请在策略中心选择已安装的规则。").foregroundStyle(.secondary)
              }
            } else {
              Text("组合探索 v3 · 55/45 · 收益同向 · 最多三仓 · 10 bp 对照").foregroundStyle(.secondary)
            }
          }
        } else if status?.experiment == true {
          Label(
            status?.matchesExperiment == true
              ? "ProvMO 0.1 · 官方模拟实验 · 仅虚拟资金" : "实验契约或模拟环境待核实",
            systemImage: "flask"
          )
          .font(.headline).foregroundStyle(Style.violet)
          if let message = status?.currentExperimentMessage {
            Text("最近实验记录 · " + message).fontWeight(.medium).fixedSize(
              horizontal: false, vertical: true)
          }
        } else if action == .experiment && status?.canPause != true {
          Label("Daily 模拟委托须核验实验契约并单独确认。", systemImage: "flask")
            .font(.callout).foregroundStyle(Style.violet)
        } else {
          Label("专户观察和历史复算均不提交委托", systemImage: "lock")
            .font(.callout).foregroundStyle(.secondary)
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
          Text(guidance).foregroundStyle(.secondary)
        }
      }.padding(14).background(
        Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
    }

    private var identity: some View {
      VStack(alignment: .leading, spacing: 4) {
        HStack(spacing: 10) {
          Text(status?.title ?? "等待后台核实").font(.title2.weight(.semibold))
          if status?.threeMinute == true {
            Tag(name: "ProvMO 0.1 · 180 秒", tint: Style.violet)
            Tag(name: status?.strategy?.allocation ?? "组合 v3 · 55/45")
          } else if let name = status?.model {
            Tag(name: name + " · 24 小时", tint: Style.violet)
          }
        }
        if let frozen = status?.strategy {
          Text(frozen.fingerprint).font(.caption.monospaced()).help(frozen.digest)
            .accessibilityIdentifier("strategy.runDigest")
        }
        if let start = status?.startedAt {
          Text(
            "北京 " + DemoSessionStatus.beijingTime(start) + " 启动"
              + (status?.threeMinute == true ? " · 10 bp 对照 · 未证明优势" : "")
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
        } else if status?.canPause == true {
          Button("暂停会话") { model.pauseDemo() }
            .buttonStyle(.borderedProminent).accessibilityIdentifier("demo.pause")
        } else {
          Button(
            action == .three && status?.resumeExits == true
              ? "纳管原场次余仓并收尾…"
              : action == .experiment
                ? (resuming ? "继续模拟实验…" : "启动模拟实验…") : (resuming ? "继续…" : "启动…")
          ) {
            prepare(action)
          }
          .buttonStyle(.borderedProminent).disabled(!ready)
          .accessibilityIdentifier("demo.start")
        }
        Button(status?.state == .finishing ? "收尾中" : "结束…") { prepare(.end) }
          .buttonStyle(.borderedProminent).tint(Style.loss).disabled(status?.canEnd != true)
          .accessibilityIdentifier("demo.end")
        DemoRunExport(status: status, load: { try await Client().demoObserve($0) })
          .id(status?.runExportID)
        Button("模拟盘观察") { model.page = .demoObserve }
      }.controlSize(.regular).disabled(model.busy)
    }

    private var guidance: String {
      guard let status else {
        return model.connected
          ? "未取得最新模拟盘状态。请刷新，并检查应用与后台版本。"
          : "会话默认暂停。请连接本机后台以核实状态，断开窗口无法确认交易所的委托结果。"
      }
      if status.source == .fixture { return "当前为离线测试数据，所有模拟盘操作已停用。" }
      if status.processing { return "本机后台正在核验，请等待结果，无需重复提交。" }
      if status.permitsRetirement {
        return status.retireIssue ?? "账户已空，原只减仓请求仍查无回执。若本人已在欧易模拟盘手动平仓，可只读核对并结案。"
      }
      if status.permitsRecovery {
        if status.fault?.faultCheck?.hasPrefix("algo_") == true {
          return "原策略与预算已冻结。确认后复核两次，保护不符或已到复评时刻仍暂停，不补发。"
        }
        return status.finishing == true ? "只复核原仓与收尾条件，不能恢复新增。" : "保持本场策略和预算，重新核实前不提交。"
      }
      if status.recoveryChecks != nil { return "暂缓提交，正在按原编号只读复核，不重发委托。" }
      if status.state == .finishing {
        if status.resumeExits == true { return "执行已暂停。核实原专户后，选择 180 秒并确认恢复收尾。" }
        if status.finishImmediate == true && status.verified {
          return "停止新增，逐币核对原单、成交、保护和净仓。仅退出核实的原仓，所有待办核清后结束。"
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
      if status.state == .ended { return "本次会话已结束。记录保存在「模拟盘观察」。再次启动前请验证连接。" }
      if status.threeMinute == true {
        if status.state == .blocked { return "已阻止新增，请核对专户、原委托和连接状态。" }
        if status.resumeExits == true {
          return "原执行授权已停，本机不主动止盈止损。请核对模拟盘保护与余仓。收尾仅减仓，不能恢复新增。"
        }
        if status.unresolved { return "请核对委托、持仓与保护。暂停时不会主动发出退出委托。请勿重复提交。" }
        if status.state == .running, let strategy = status.strategy {
          return strategy.allocation + " · 本场策略与上限已冻结。"
        }
        if status.state == .running { return "全市场分批评估，不同币可同时多空，最多三个币种，单币不加仓。暂停停止策略，结束停止新增并核对余仓。" }
        if status.state == .paused { return "选择 3M 模拟探索继续，或结束后重新验证再切换模式。" }
      }
      if status.experiment == true && status.state != .paused {
        if !status.matchesExperiment { return "实验契约不匹配，请暂停并核对本机版本和专户。" }
        if !status.verified || status.state == .blocked {
          return "实验受限，请核对专户原委托、持仓与保护。勿重复提交。"
        }
        if status.pending == true { return "正在核对原委托与逐笔成交，未确认前不重复提交。" }
        if status.hasPosition == true { return "持续核对已有仓位和保护状态。请在「模拟盘观察」查看回执。" }
        return "请在「模拟盘观察」查看预测、方向与回执。没有合格信号时保持等待。"
      }
      if status.experiment == true && status.state == .paused && !status.unresolved
        && action != .experiment
      {
        return "保留原实验记录。选择「官方模拟实验」并确认后继续，或结束本次会话。"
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
        return "当前仅观察专户。要运行模拟实验，请先结束本次观察，重新验证专户后选择「官方模拟实验」并确认。"
      }
      if status.researchOnly {
        return "已记录历史样本复算。此模式不执行自动模拟委托。"
      }
      if status.state == .running {
        return "请在「模拟盘观察」查看决策和回执。暂停仅停止新增委托，未决委托和持仓仍需核对。"
      }
      if status.state == .blocked { return "会话受限，请先核对未决委托、实际仓位、保护及风险记录。" }
      if status.configured == nil { return "后台尚未报告凭据状态。请核对本机版本并刷新。" }
      if !configured { return "先设置模拟盘 API。验证通过后自动监测专户，模型需单独确认。" }
      if !status.verified { return "已保存凭据。请先验证模拟专户身份、权限及连接。" }
      if action == .monitor { return "启动后记录专户变化。Daily 与 3M 模拟委托需另行确认。" }
      if action == .three {
        if status.startedAt != nil { return "请先结束当前会话，再验证同一模拟账户。" }
        return "请先核验双周期 r1。每 180 秒分批扫描，BTC、ETH 以外为未验证外推。"
      }
      if !model.modelReady { return "请在 ProvMO 页面安装并核对 0.1。未核准前可选择「仅观察专户」。" }
      if action == .experiment {
        if !status.matchesExperiment { return "未核实实验契约，请检查应用和本机后台版本并重新验证专户。" }
        if status.startedAt != nil && status.experiment != true {
          return "请先结束当前会话，再验证专户并选择官方模拟实验。"
        }
        if !ready { return "实验尚未就绪，请刷新并核对专户、挂单、持仓及保护状态。" }
        return "立即回读行情，随后每 3 分钟评估。Daily 预测 24 小时，3M 需另选。"
      }
      if !ready { return "启动条件尚未满足。请核对模拟专户、模型用途和后台检查结果。" }
      return "启动后持续记录专户变化，另行复算历史样本。暂停研究后仍会刷新专户。"
    }

    private var connection: some View {
      Panel("1   模拟盘 API", "欧易全球站 · 模拟账户") {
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
      Panel("2   模型与用途", "按所选运行模式验证本机版本") {
        HStack {
          Text("本机版本").foregroundStyle(.secondary)
          Spacer()
          Text(version).fontWeight(.medium)
        }
        Text("ProvMO 0.1 原包保留历史用途。官方模拟实验须另验专用契约并由你主动确认。")
          .foregroundStyle(.secondary)
        Button("查看模型与版本") { model.page = .provmo }
      }
    }

    private var version: String {
      if desk.busy { return "正在核对…" }
      if desk.info?.unifiedReady == true { return "ProvMO 0.1 · 双周期 r1" }
      if desk.info?.damaged == true || desk.info?.unifiedDamaged == true { return "校验未通过" }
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
      case .monitor:
        title = "启动专户观察？"
        detail = "立即记录虚拟权益、持仓和未决事项。当前仅观察专户，不调用模型或提交委托。"
        button = "启动观察"
      case .start:
        let resuming = model.demoStatus?.state == .paused && model.demoStatus?.model != nil
        title = resuming ? "继续研究观察？" : "启动专户观察和历史复算？"
        detail = "核对模拟专户后，使用 ProvMO 0.1 复算历史数据。不会提交委托。暂停研究后仍会刷新专户。"
        button = resuming ? "确认继续" : "确认启动"
      case .three:
        if proposal.exitsOnly {
          title = "只恢复原模拟组合收尾？"
          let scope: String
          if let frozen = proposal.exitStrategy {
            scope = "\(frozen.allocation) · \(frozen.fingerprint)。"
          } else {
            scope = ""
          }
          detail = scope + "仅纳管原账本、数量、均价和保护归属可核对的余仓，立即并行只减仓，不等到期。未决币只查原单，不重发。未认领仓位和币种余额仅观察，不再开仓。"
          button = "恢复收尾"
          break
        }
        let rule: String
        if let strategy = proposal.strategy {
          let digest = String(strategy.digest.prefix(12))
          let threshold = strategy.rule.thresholds
          rule = "\(strategy.label) · \(threshold) · 摘要 \(digest) · 最多 \(strategy.capacity) 个币种，每币单向净仓"
        } else {
          rule = "组合 v3 · 上涨概率至少 55% 且预计收益为正做多，至多 45% 且收益为负做空，否则空仓。最多三个币种，可同时持有不同币的多仓和空仓"
        }
        let feed = proposal.publicInput
          ? "预测和标签使用匿名公开成交线。只读，不连真实账户。模拟标记价偏离参考价超过 20 基点时不新增。"
          : "预测和标签使用官方模拟行情。"
        let trialTerms = proposal.usesPreviousTrial ? DemoSessionStatus.trialTerms : DemoSessionStatus.dynamicTerms
        let terms = proposal.strictCost ? DemoSessionStatus.costTerms : trialTerms
        let review = proposal.rolling && proposal.costAware ? terms : proposal.rolling
          ? "每 180 秒按原策略复评，同向且风险、费用、盘口与保护合格才续持，最多十个窗口。反向、缺数或超时只减仓退出，核实平仓后再等新信号。"
          : "目标到期只减仓退出。"
        let full = proposal.notionalPercent == DemoSessionStatus.fullBudgetChoice
        let limits = full ? DemoSessionStatus.fullLimits : "名义总额与保证金预占各限权益的 25%，多空不抵扣"
        title = full ? "确认启动满仓探索？仅限模拟资金" : "确认启动三分钟模拟探索？"
        detail = """
          仅限本人 OKX 官方模拟盘虚拟资金。ProvMO 0.1 的 180 秒实验头仅提供预测，本次授权以下规则。
          立即读取 31 根完整分钟线，每 180 秒评估一次。目标从最近收盘整分钟起算 180 秒，中途启动时剩余时间更短。
          \(feed) 按模拟盘口最多 100 档、入场限价 5 基点和退出侧 20 基点核对深度。
          分批扫描合格 USDT 永续。BTC、ETH 为原域，其他币种未经验证，同意用外推结果尝试模拟交易。10 bp 费用对照，预计收益可能低于成本，尚未证明优势。
          \(rule)。\(limits)。\(proposal.budget)。逐仓 IOC，沿用 1–10 倍杠杆，不加仓。名义超限暂停新增，超出幅度大于 0.5% 时按币只减仓，损失与资金限制不放宽。约 1% 本机止损和约 2% 模拟盘兜底。\(review)暂停或断网须自行核对余仓。
          我确认本人非商业使用，所在地区和数据用途获准，同意本机另记 BTC、ETH 匿名公开现货与永续行情、影子预测及模拟反馈，不自动上传。
          """
        button = "确认含外推的全市场探索"
      case .experiment:
        title = "启动 ProvMO 0.1 官方模拟实验？"
        detail = """
          仅限欧易模拟专户虚拟资金。启动即记录专户，不强制成交。
          启动立即回读 25 根已确认小时线，每 3 分钟评估。ProvMO 0.1 预测 24 小时，小时输入相同沿用原预测。滚动结果仅供观察。
          仅北京时间 07:00 至 08:00 生成的合格日频信号可进入模拟委托。上涨概率高于 50% 做多，低于 50% 做空，相等观望。
          北京时间 08:00 后 5 分钟内只尝试一次 BTC-USDT-SWAP 最小张数逐仓 IOC。沿用 1–10 倍杠杆，不加仓，核验失败跳过。
          本机约 1% 止损，交易所约 2% 标记价兜底止损。目标期结束或保护不足时仅减本会话余仓。结束键停止新增，继续监测退出，不强制清仓。暂停或断网须自行核对专户。
          我确认本人非商业使用，所在地区允许，接受 OKX 数据用途限制和未经验证的实验风险。无盈利承诺。
          """
        button = "接受并启动模拟实验"
      case .retire:
        title = "已在欧易模拟盘手动平仓？"
        detail = "确认本人已手动平仓。只读复核原号、独立平仓记录、逐笔成交及专户空仓。核清后仅结束本机场次，原请求保留未知，不发单、不撤单、不恢复交易。"
        button = "确认手动平仓并只读核对"
      case .recover:
        title = proposal.exitsOnly ? "复核并继续原场收尾？" : "复核并恢复原模拟会话？"
        detail = "仅限原 OKX 模拟账户。连续两次核对身份、原委托、成交、仓位、保护与预算。不重发原单。"
          + (proposal.exitsOnly ? "核清后仅继续收尾，不再开仓。" : "核清后按原策略和预算继续，可能产生新的模拟委托。")
        button = proposal.exitsOnly ? "确认复核并收尾" : "确认复核并恢复"
      case .end:
        title = "结束本次模拟会话？"
        detail =
          proposal.immediateFinish
          ? "停止新增。对原账本、数量、均价和保护已核实的模拟仓位立即并行只减仓，不等到期。未决币隔离核对，不重发。确认空仓且无挂单、保护或未决事项后结束。"
          : model.demoStatus?.experiment == true
          ? "停止新增，继续监测本会话退出条件并同步回执。结束操作不强制平仓，确认无仓及无未决事项后才结束。"
          : "立即停止新增，继续核对持仓、保护及未决回执。确认空仓且无待处理事项后结束。不会代为撤单或平仓。"
        button = proposal.immediateFinish ? "确认立即只减仓收尾" : "开始收尾"
      case .delete:
        title = "从本机删除模拟盘凭据？"
        detail = "只移除本机模拟交易钥匙串条目。不会撤销欧易 API、取消委托或删除历史记录。"
        button = "从本机删除"
      }
      return Alert(
        title: Text(title), message: Text(detail),
        primaryButton: proposal.action == .delete || proposal.action == .experiment
          || proposal.action == .three || proposal.action == .recover
          ? .destructive(Text(button)) { model.confirmDemo(proposal) }
          : .default(Text(button)) { model.confirmDemo(proposal) },
        secondaryButton: .cancel(Text("取消")) { model.demo.cancel() })
    }
  }
#endif
