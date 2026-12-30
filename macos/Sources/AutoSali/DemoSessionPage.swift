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
    @StateObject private var library = StrategyDesk()
    private var status: DemoSessionStatus? { model.demoStatus }
    private var selectedDeployment: DemoDeployment.Package? {
      desk.info?.deployment?.usable(at: model.now, offset: status?.serverOffsetMs ?? 0)
    }
    private var configured: Bool { status?.configured == true }
    private var action: DemoSessionControls.Action {
      model.demo.mode.action
    }
    private var ready: Bool {
      if model.demo.mode == .pair {
        if status?.startedAt == nil {
          guard let item = desk.flow, item.operators, model.demo.pairSelection == item else { return false }
        }
        return model.demo.allows(action, at: model.now, modelReady: false)
      }
      if model.demo.mode == .fifteen && action == .three {
        if selectedDeployment == nil || model.demo.deployment != selectedDeployment { return false }
        if status?.startedAt == nil && (library.busy || library.state?.choice?.digest != model.demo.nextStrategy?.digest) { return false }
        return !desk.busy && model.demo.allows(action, at: model.now, modelReady: model.modelReady)
      }
      if action == .three && status?.startedAt == nil && status?.resumeExits != true && model.demo.useCatalog {
        guard !library.busy, let pick = library.state?.choice, pick.digest == model.demo.nextStrategy?.digest
        else { return false }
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
          StrategyButton(desk: library)
        }.id("session.top")
        session
        if let status { DemoRiskBanner(status: status) }
        if status?.reviewRequired == true, status?.state != .ended {
          Label("新增已锁定。请复核原委托和余仓，空仓后重新确认。", systemImage: "lock.fill").foregroundStyle(Style.loss)
        }
        if let status, status.finishing == true || status.resumeExits == true || status.pending == true {
          Button("逐币查看持仓、保护与收尾进度") { model.page = .safety }.buttonStyle(.link)
        }
        if let status, let report = status.fault { diagnostic(report, status: status) }
        if library.expanded {
          StrategyLibraryView(desk: library)
            .transition(.opacity)
        }
        if canChooseMode { modePanel }
        if !hasSession { setup }
        if canChooseMode && status?.startedAt == nil {
          if model.demo.mode == .three { explorationSettings }
          if model.demo.mode == .fifteen { fifteenSettings }
        }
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
        if value != desk.info?.deployment?.installed?.digest { desk.refresh() }
      }
      .onChange(of: desk.flow, initial: true) { _, item in
        if item != model.demo.pairSelection { model.demo.pairSelection = nil }
      }
      .onChange(of: selectedDeployment, initial: true) { _, package in
        model.demo.deployment = package
      }
      .onChange(of: library.expanded) { _, _ in scrollToTop() }
      .onChange(of: library.state?.token, initial: true) { _, _ in
        model.demo.nextStrategy = library.state?.choice.map { RunStrategy($0) }
      }
      .onAppear {
        library.refresh()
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
      Panel("记录与导出") {
        ViewThatFits(in: .horizontal) {
          HStack(alignment: .top, spacing: 18) {
            runExport.frame(minWidth: 184, idealWidth: 270, maxWidth: .infinity, alignment: .leading)
            dayExport
            researchExport
          }
          VStack(alignment: .leading, spacing: 14) {
            runExport
            HStack(alignment: .top, spacing: 24) { dayExport; researchExport }
          }
        }
        DisclosureGroup("如何核对数据") {
          VStack(alignment: .leading, spacing: 8) {
            Label("权益和浮动盈亏来自专户快照，包含账户内其他活动，不能据此计算模型收益。", systemImage: "list.bullet.rectangle")
            Label("公开行情和旧版只读专户供查看。离线演练和研究回放不会产生模拟盘回执。", systemImage: "clock.arrow.circlepath")
          }.font(.callout).foregroundStyle(.secondary).quietGroup()
        }
      }
    }

    private var runExport: some View {
      DemoRunExport(status: status, load: { try await Client().demoObserve($0) })
        .id(status?.runExportID)
    }

    private var dayExport: some View {
      VStack(alignment: .leading, spacing: 6) {
        DemoDayExport(load: { try await Client().demoObserve($0) })
        Text("北京时间 · 全部场次 · JSONL").font(.caption).foregroundStyle(.secondary)
      }
    }

    private var researchExport: some View {
      VStack(alignment: .leading, spacing: 6) {
        ProvMOExport()
        Text("UTC 日期 · 不含订单 · ZIP").font(.caption).foregroundStyle(.secondary)
      }
    }

    private var modePanel: some View {
      Panel("运行模式") {
        Picker("运行模式", selection: Binding(
          get: { [.three, .fifteen, .pair].contains(model.demo.mode) ? DemoSessionControls.Mode.experiment : model.demo.mode },
          set: { model.demo.mode = $0 }
        )) {
          Text("仅观察专户").tag(DemoSessionControls.Mode.monitor)
          Text("ProvMO 模拟实验").tag(DemoSessionControls.Mode.experiment)
          if desk.current != nil || model.demo.mode == .history {
            Text("历史复算").tag(DemoSessionControls.Mode.history)
          }
        }
        .pickerStyle(.segmented).labelsHidden().controlSize(.large)
        .disabled(model.disabled || status?.processing == true)
        .accessibilityIdentifier("demo.mode")
        if [.experiment, .three, .fifteen, .pair].contains(model.demo.mode) {
          HStack(spacing: 16) {
            Text("预测时效").fontWeight(.medium)
            Picker("预测时效", selection: $model.demo.mode) {
              Text("24 小时").tag(DemoSessionControls.Mode.experiment)
              Text("180 秒").tag(DemoSessionControls.Mode.three)
              Text("900 秒 · 单币").tag(DemoSessionControls.Mode.fifteen)
              Text("900 秒 · 配对").tag(DemoSessionControls.Mode.pair)
            }.pickerStyle(.segmented).labelsHidden().controlSize(.large).frame(maxWidth: 520)
              .accessibilityIdentifier("demo.horizon")
              .disabled(model.disabled || status?.processing == true)
            Spacer(minLength: 0)
          }
          if model.demo.mode == .pair {
            pairSettings
          } else if model.demo.mode == .fifteen {
            if let package = selectedDeployment {
              Text(package.build + " · " + package.coverage)
              if let last = DemoDeployment.lastTarget(before: package.until) {
                Text("模型最后目标 " + DemoSessionStatus.eventTime(last)).font(.caption.monospacedDigit())
              }
              if let plan = model.demo.nextStrategy, let next = DemoDeployment.nextTarget(at: model.now, offset: status?.serverOffsetMs ?? 0),
                 !plan.rule.supports(900, at: next) {
                Label("已选策略未覆盖下一个 900 秒目标，请核对时效和版本。", systemImage: "clock").foregroundStyle(Style.amber)
              }
            } else if status?.resumeExits != true {
              Label("请在更新中心安装并选择有效的 15 分钟模型。", systemImage: "info.circle")
                .foregroundStyle(Style.amber)
            }
            if let plan = status?.intentPolicy {
              Text("本场已冻结 · " + plan.allocation + " · " + DemoSessionStatus.targetLabel(status?.budgetChoice ?? 0))
            }
          } else if status?.resumeExits != true { experimentModel }
        } else if !hasSession {
          Label(action == .start ? "使用本机 ProvMO 0.1 复算历史样本，不提交委托。" : "只记录专户变化，不调用模型或提交委托。",
            systemImage: "lock").font(.callout).foregroundStyle(.secondary)
        }
      }
    }

    @ViewBuilder private var pairSettings: some View {
      if hasSession {
        if let pair = status?.frozenPair {
          Text("原场配对 · ProvMO " + pair.version + " · " + pair.strategy + " · 最多 \(pair.seats) 席")
          Text(pair.budget).font(.callout)
        } else {
          Text("请先结束原场，再核验专户并选择配对模型。").foregroundStyle(Style.amber)
        }
      } else {
        if let item = desk.flow, item.operators {
          HStack {
            Text("已安装 · ProvMO " + item.version + " · " + item.strategy).fontWeight(.medium)
            Spacer()
            if model.demo.pairSelection == item {
              Label("已选本场版本", systemImage: "checkmark.circle").foregroundStyle(Style.teal)
              Button("取消选择") { model.demo.pairSelection = nil }
            } else {
              Button("选择此版本") { model.demo.pairSelection = item }
                .disabled(model.disabled || status?.processing == true)
                .accessibilityIdentifier("demo.pair.select")
            }
          }
          Text("清单 SHA-256 " + item.manifest).font(.caption.monospaced()).textSelection(.enabled)
          if let pair = model.demo.selectedPair {
            Picker("本场总席位", selection: $model.demo.pairSeats) {
              ForEach(2...5, id: \.self) { n in Text("\(n) 席").tag(n) }
            }.pickerStyle(.segmented).frame(maxWidth: 420)
              .disabled(model.disabled || status?.processing == true)
              .accessibilityIdentifier("demo.pair.seats")
            Text(pair.budget)
          }
        } else if let progress = desk.flowProgress {
          HStack { ProgressView().controlSize(.small); Text(progress) }
        } else {
          if let issue = desk.flowIssue { Text(issue).foregroundStyle(Style.amber) }
          if desk.flow == nil {
            Button("核验已安装的配对版本") { desk.requestFlow() }
              .disabled(!model.connected || model.replacedWindow)
          } else {
            Text("请先安装配对模型、策略和算子。").foregroundStyle(Style.amber)
          }
          Button("前往更新中心") { model.page = .updates }
        }
        Text("从合格币池动态配对，每 900 秒复评。选择版本不会启动交易，须回到上方核对并确认。")
        Text(PairPlan.warmup).font(.callout).foregroundStyle(.secondary)
        if model.demo.selectedPair != nil {
          Button("返回会话操作", action: scrollToTop).buttonStyle(.link)
        }
      }
    }

    @ViewBuilder private var experimentModel: some View {
      if desk.info?.unifiedReady == true {
        Label(desk.info?.simulationReady == true
          ? "ProvMO 0.1 双周期 · 0.2 仅做 BTC 研究对照" : "ProvMO 0.1 已核验 · 切换时效无需下载", systemImage: "checkmark.seal.fill")
          .foregroundStyle(Style.teal)
      } else {
        HStack {
          Button("安装 ProvMO 0.1") {
            var request = UpdateRequest(op: "installUnified", channel: .model)
            request.confirmed = true
            desk.send(request)
          }.disabled(desk.busy || hasSession)
          Text("一次安装支持 24 小时和 180 秒")
            .font(.callout).foregroundStyle(.secondary)
        }
        if let text = desk.progress { Text(text) }
        else if desk.failed, let text = desk.outcome { Text(text).foregroundStyle(Style.loss) }
      }
      if action == .experiment {
        Label("24 小时模拟委托须核验实验契约并单独确认。", systemImage: "flask")
          .font(.callout).foregroundStyle(Style.violet)
      }
    }

    private var fifteenSettings: some View {
      VStack(alignment: .leading, spacing: 16) {
        Panel("策略与资金") {
          if let plan = model.demo.nextStrategy, plan.rule.intent, plan.rule.horizons?.contains(900) == true {
            HStack {
              Text(plan.label).font(.headline)
              Text(plan.fingerprint).font(.caption.monospaced()).help(plan.digest)
              Spacer()
              Button("切换策略") { library.expanded = true; scrollToTop() }
            }
            Text(plan.rule.thresholds).font(.callout).fixedSize(horizontal: false, vertical: true)
            if let until = plan.rule.validUntilMs {
              Text("策略有效至北京 " + DemoSessionStatus.beijingTime(until) + "，须同时满足模型有效期。")
                .font(.caption).foregroundStyle(.secondary)
            }
            Picker("本场最多持有", selection: $model.demo.positionLimit) {
              ForEach(1...plan.rule.maxPositions, id: \.self) { n in Text("\(n) 席").tag(n) }
            }.pickerStyle(.segmented).frame(maxWidth: 420).accessibilityIdentifier("demo.intent.limit")
            Divider()
            budgetPicker
          } else {
            Label("15 分钟模拟探索需要支持 900 秒的策略。", systemImage: "slider.horizontal.3")
            Button("打开策略中心，安装并选择档位") { library.expanded = true; scrollToTop() }
          }
        }
        Panel("行情与持仓") {
          Label("启动即扫描 · 按整刻钟预测", systemImage: "clock")
          if !(model.demo.rolling && model.demo.costAware && model.demo.strictCost) {
            Label("未启用逐次严格成本筛选，首次入场的预计收益可能低于实际成本。", systemImage: "info.circle")
              .foregroundStyle(Style.amber)
          }
          Text("席位限制同时持有的币数。空席才递补，合格原仓不会因别币排名高而被主动替换。多币可能同向亏损。")
          Text("逐币回读已确认的公开分钟线。缺数、已过截止或回执迟到时跳过，不补单。委托与保护仅限官方模拟专户。")
            .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
          Divider()
          reviewOptions
        }
        HStack {
          Spacer()
          Button(action: scrollToTop) { Label("返回会话操作", systemImage: "arrow.up.to.line") }.buttonStyle(.link)
        }
      }.disabled(model.disabled || status?.processing == true)
    }

    @ViewBuilder private var reviewOptions: some View {
      Toggle(model.demo.mode == .fifteen ? "连续持仓 · 每 900 秒复评" : "连续持仓 · 每 180 秒复评", isOn: $model.demo.rolling)
        .accessibilityIdentifier("demo.rolling")
      if model.demo.rolling {
        VStack(alignment: .leading, spacing: 10) {
          Toggle("成本感知 · 抑制频繁换仓", isOn: $model.demo.costAware)
            .accessibilityIdentifier("demo.costAware")
          if model.demo.costAware {
            Toggle("严格成本筛选 · 每次开仓都须覆盖预计费用", isOn: $model.demo.strictCost)
              .accessibilityIdentifier("demo.strictCost")
            DisclosureGroup(model.demo.strictCost ? "严格筛选 · 可能整场空仓" : "动态换仓 · 首次试仓可能低于成本") {
              Text(model.demo.strictCost ? DemoSessionStatus.costTerms : DemoSessionStatus.dynamicTerms)
                .lineSpacing(3).fixedSize(horizontal: false, vertical: true).padding(.top, 4)
            }.font(.callout).foregroundStyle(.secondary)
          } else {
            Text("仅同向达标续持，最多 10 个窗口。").font(.callout).foregroundStyle(.secondary)
          }
        }.quietGroup()
      } else {
        Text("每个预测窗口到期只减仓退出。").font(.callout).foregroundStyle(.secondary)
      }
    }

    private var explorationSettings: some View {
      VStack(alignment: .leading, spacing: 16) {
        Panel("策略与资金") {
          HStack {
            Toggle("使用策略库", isOn: $model.demo.useCatalog)
              .fontWeight(.semibold).accessibilityIdentifier("strategy.use")
            Spacer()
            if let pick = model.demo.nextStrategy, !pick.rule.intent {
              Text(pick.label).fontWeight(.medium)
              Text(pick.fingerprint).font(.caption.monospaced()).help(pick.digest)
                .accessibilityIdentifier("strategy.previewDigest")
            } else {
              Text("请先在策略中心选择").foregroundStyle(.secondary)
            }
          }
          if model.demo.useCatalog {
            if let pick = model.demo.nextStrategy, !pick.rule.intent {
              StrategyConditions(rule: pick.rule).quietGroup()
              Picker("本场最多持有", selection: $model.demo.positionLimit) {
                ForEach(1...pick.rule.maxPositions, id: \.self) { n in Text("\(n) 币").tag(n) }
              }.pickerStyle(.segmented).frame(maxWidth: 420)
                .accessibilityIdentifier("strategy.limit")
              Text("确认后本场最多 \(model.demo.positionLimit) 币。逐币核验，可保持空仓。")
                .font(.callout).foregroundStyle(.secondary)
            } else {
              HStack {
                Label("请先安装并选择策略，或关闭「使用策略库」。",
                  systemImage: "exclamationmark.circle").foregroundStyle(Style.amber)
                Button("打开策略中心") {
                  if library.expanded { scrollToTop() }
                  else {
                    library.expanded = true
                    library.refresh()
                  }
                }
              }
            }
          } else {
            Label("内置组合 · 55/45 · 收益同向 · 最多三仓 · 10 bp 对照", systemImage: "square.stack")
              .font(.callout).foregroundStyle(.secondary)
          }
          Divider()
          budgetPicker
        }
        Panel("行情与持仓") {
          Toggle("用 OKX 匿名公开行情预测 · 实验", isOn: $model.demo.publicInput)
            .accessibilityIdentifier("demo.publicInput")
          Text(model.demo.publicInput
            ? "仅匿名读取同合约已收盘分钟线。偏离模拟标记价超过 20 基点不新增，断流不换源。委托、深度和回执仍限官方模拟盘。"
            : "预测与执行均使用 OKX 模拟盘。稀疏合约可能缺少有效分钟线。")
            .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
          Divider()
          reviewOptions
        }
        HStack {
          Spacer()
          Button(action: scrollToTop) {
            Label("返回会话操作", systemImage: "arrow.up.to.line")
          }.buttonStyle(.link)
        }
      }.disabled(model.disabled || status?.processing == true)
    }

    private var budgetPicker: some View {
      VStack(alignment: .leading, spacing: 8) {
        Picker("资金预算", selection: $model.demo.notionalPercent) {
          ForEach(DemoSessionStatus.percentages, id: \.self) { value in
            Text(value == 0 ? "最小张数" : "\(value)%").tag(value)
          }
          Text("满仓探索").tag(DemoSessionStatus.fullBudgetChoice)
        }.pickerStyle(.segmented).frame(maxWidth: 650).accessibilityIdentifier("demo.notionalPercent")
        let usePlan = model.demo.mode == .fifteen || model.demo.useCatalog
        let slots = usePlan ? model.demo.positionLimit : 3
        let cap = model.demo.mode == .fifteen ? model.demo.nextStrategy?.rule.targetBps : nil
        if let status, !usePlan || model.demo.nextStrategy != nil {
          Text(status.targetSummary(model.demo.notionalPercent, slots: slots, targetBps: cap))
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
      if let scan = value.threeScan { lines.append(scan.summary) }
      for point in value.threePoints ?? [] {
        if let note = point.explanation { lines.append("\(point.instId) · \(note)") }
      }
      for item in value.portfolio?.items ?? [] {
        lines.append("\(item.instId) · 常规 / 兜底风险 \(item.riskNormal) / \(item.riskBackup) USDT")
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
            ? "ProvMO 0.1 · 官方模拟实验 · 仅虚拟资金" : "实验契约或模拟环境待核实",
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
          if status?.horizonSeconds == 900 {
            Tag(name: status?.pairVersion.map { "配对 " + $0 + " · 900 秒" } ?? "ProvMO · 15 分钟", tint: Style.violet)
            if let plan = status?.intentPolicy { Tag(name: plan.allocation) }
          } else if status?.threeMinute == true {
            Tag(name: "ProvMO 0.1 · 180 秒", tint: Style.violet)
            Tag(name: status?.strategy?.allocation ?? "内置组合 · 55/45")
          } else if let name = status?.model {
            Tag(name: name + " · 24 小时", tint: Style.violet)
          }
        }
        if let frozen = status?.strategy {
          Text(frozen.fingerprint).font(.caption.monospaced()).help(frozen.digest)
            .accessibilityIdentifier("strategy.runDigest")
        }
        if let digest = status?.fifteenDigest {
          Text((status?.pairVersion == nil ? "本场冻结模型 " : "本场配对清单 ") + String(digest.prefix(12))).font(.caption.monospaced()).help(digest)
          if status?.pairVersion == nil, let until = status?.fifteenUntil, let last = DemoDeployment.lastTarget(before: until) {
            Text("模型最后目标 " + DemoSessionStatus.eventTime(last)).font(.caption.monospacedDigit())
          }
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
        } else if let status, status.resumeExits == true {
          ResumeExitButton(status: status)
        } else if status?.canPause == true {
          Button("暂停会话") { model.pauseDemo() }
            .buttonStyle(.borderedProminent).accessibilityIdentifier("demo.pause")
        } else {
          Button(
            model.demo.mode == .pair ? (resuming ? "继续配对模拟…" : "启动配对模拟…") :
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
          return "原策略与预算已冻结。确认后复核两次，保护不符或已到复评时刻仍暂停，不补发。"
        }
        return status.finishing == true ? "只复核原仓与收尾条件，不能恢复新增。" : "保持本场策略和预算，重新核实前不提交。"
      }
      if status.recoveryChecks != nil { return "暂缓提交，正在按原编号只读复核，不重发委托。" }
      if status.resumeExits == true { return status.finishSummary }
      if status.state == .finishing {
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
      if status.pairVersion != nil && status.state == .paused {
        return "选择「900 秒 · 配对」并确认后，仅按原场版本和席位继续。"
      }
      if status.horizonSeconds == 900 {
        return status.experimentMessage ?? "15 分钟独立模拟探索，同向且风险核验通过时续持。"
      }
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
        if status.state == .paused { return "选择「180 秒」继续，或结束后重新验证再切换模式。" }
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
        return "保留原实验记录。选择「24 小时」并确认后继续，或结束本次会话。"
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
        return "当前仅观察专户。要运行模拟实验，请先结束本次观察，重新验证专户后选择「24 小时」并确认。"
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
      if action == .monitor { return "启动后记录专户变化。各时效的模拟委托均需另行确认。" }
      if model.demo.mode == .pair {
        guard let pair = model.demo.selectedPair else { return "请在下方核验并选择已安装的配对版本。" }
        return "已选 ProvMO " + pair.version + " · " + pair.strategy + "。确认启动后才允许官方模拟委托。"
      }
      if action == .three && model.demo.mode == .fifteen {
        return "请核对模拟部署、900 秒意图策略、专户和席位。按合约独立核验，允许空仓。"
      }
      if action == .three {
        if status.startedAt != nil { return "请先结束当前会话，再验证同一模拟账户。" }
        if model.demo.useCatalog && library.busy { return "正在核实本机策略，请稍候。" }
        if model.demo.useCatalog && model.demo.nextStrategy == nil {
          return "请先在策略中心选择已安装的策略。"
        }
        if desk.info?.unifiedReady != true { return "请先核验 ProvMO 0.1。" }
        if !ready { return "请核对专户、未决委托和持仓后刷新。" }
        return "每 180 秒分批扫描，BTC、ETH 以外为未验证外推。启动前须核对本场配置。"
      }
      if !model.modelReady { return "请在 ProvMO 页面安装并核对 0.1。未核准前可选择「仅观察专户」。" }
      if action == .experiment {
        if !status.matchesExperiment { return "未核实实验契约，请检查应用和本机后台版本并重新验证专户。" }
        if status.startedAt != nil && status.experiment != true {
          return "请先结束当前会话，再验证专户并选择官方模拟实验。"
        }
        if !ready { return "实验尚未就绪，请刷新并核对专户、挂单、持仓及保护状态。" }
        return "立即回读行情，随后每 3 分钟评估。当前预测时效为 24 小时。"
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
      Panel("模型与用途") {
        HStack {
          Text("本机版本").foregroundStyle(.secondary)
          Spacer()
          Text(version).fontWeight(.medium)
        }
        Text(model.demo.mode == .pair ? "配对场使用对应的签名策略。切换选择不影响原场。" : model.demo.mode == .fifteen ? "15 分钟模型可在后台观察。开启模拟交易须另选兼容策略并确认。" : "一个模型支持 24 小时和 180 秒预测。选择时效不会启动会话。")
          .foregroundStyle(.secondary)
        Button("查看 ProvMO") { model.page = .provmo }
      }
    }

    private var version: String {
      if model.demo.mode == .pair {
        return status?.pairVersion ?? (desk.flow?.operators == true ? desk.flow?.version ?? "未核实" : "未核实")
      }
      if desk.busy { return "正在核对…" }
      if model.demo.mode == .fifteen { return selectedDeployment?.build ?? "未核实" }
      if desk.info?.unifiedReady == true { return "ProvMO 0.1" }
      if desk.info?.damaged == true || desk.info?.unifiedDamaged == true { return "校验未通过" }
      guard desk.info != nil else { return "未核实" }
      return "未安装"
    }

    private func prepare(_ action: DemoSessionControls.Action) {
      model.demo.prepare(action, at: model.now, modelReady: model.modelReady)
    }
  }

#endif
