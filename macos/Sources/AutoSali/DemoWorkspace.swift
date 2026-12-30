#if os(macOS)
  import AutoSaliCore
  import Foundation
  import SwiftUI

  @MainActor struct ScannerPage: View {
    private final class Filters: ObservableObject {
      @Published var kind = DemoSessionStatus.SignalFilter.all
      @Published var fifteenKind = DemoSessionStatus.SignalFilter.all
      @Published var search = ""
    }

    @EnvironmentObject private var model: ConsoleModel
    @StateObject private var filters = Filters()

    var body: some View {
      VStack(alignment: .leading, spacing: 14) {
        Heading(title: "信号筛选", detail: "北京时间 · 展示本场模拟信号，成交以模拟回执为准")
        if let data = model.demoStatus?.resident, data.phase != "session" {
          Panel("15 分钟 · 后台观察", "匿名公开行情 · 不启用策略或下单") {
            HStack {
              Tag(name: data.message, tint: data.phase == "invalid" || data.phase == "expired" ? Style.amber : Style.teal)
              if let eligible = data.eligible { Text("历史已齐 \(data.warm ?? 0) / \(eligible)").monospacedDigit() }
              Spacer()
              if let target = data.target { Text("下一目标 " + DemoSessionStatus.beijingTime(target)) }
            }
            if let last = data.latest {
              FilterField(prompt: "搜索最近观察合约", text: $filters.search)
              let matches = last.rows.filter { filters.search.isEmpty || $0.instId.localizedCaseInsensitiveContains(filters.search) }
              Text("匹配 \(matches.count) / 已返回 \(last.rows.count) 个合约").font(.caption)
              DisclosureGroup("最近一次 · " + DemoSessionStatus.beijingTime(last.target) + " · \(last.count) 个预测") {
                ForEach(matches) { row in
                  HStack {
                    Text(row.instId)
                    Text(row.mode == "native" ? "原生" : "实验外推").foregroundStyle(.secondary)
                    Spacer()
                    Text(row.up ? "判涨" : "非涨")
                    Text("上涨概率 " + DemoNumber.probability(row.probability) + " · 预期 " + DemoNumber.bps(row.mean)).monospacedDigit()
                  }
                }
              }
            }
          }
        }
        if let status = model.demoStatus, status.source == .official, status.threeMinute == true {
          if !status.verified || status.state != .running {
            Label("上次记录 · 当前没有已核实的运行中扫描", systemImage: "clock").foregroundStyle(Style.amber)
          }
          if status.horizonSeconds == 900 {
            FifteenScanSummary(status: status)
            if status.pairManifest != nil && status.fifteenRows == nil {
              Text("本轮没有逐币信号明细。请在「持仓与收尾」核对各腿的保护和回执。")
                .foregroundStyle(.secondary)
            } else if status.fifteenPreview != true { fifteenResults(status) }
          } else {
            ScanSummary(status: status)
            if let scan = status.threeScan {
              results(status, scan)
            } else if let message = status.experimentMessage {
              Text(message).foregroundStyle(.secondary)
            }
          }
        } else if model.demoStatus?.resident == nil {
          Panel("还没有可核实的扫描") {
            Text("在模拟盘会话选择 180 秒或 900 秒并启动。历史判断可在模拟盘观察中按场次查看。")
            HStack {
              Button("模拟盘会话") { model.page = .demoSession }
              Button("查看历史判断") { model.page = .demoObserve }
            }
          }
        }
      }.accessibilityIdentifier("demo.screener")
    }

    private func fifteenResults(_ status: DemoSessionStatus) -> some View {
      let rows = status.filteredFifteen(filters.fifteenKind, search: filters.search)
      let count = status.fifteenRows?.count ?? 0
      let kinds: [DemoSessionStatus.SignalFilter] = [.all, .long, .short, .flat, .gap]
      return Panel("本轮合约", "900 秒 · 逐币核验") {
        if let plan = status.intentPolicy { Text(plan.rule.thresholds).font(.callout) }
        Text("筛选依据是策略意图。模型方向分、独立上涨概率和预测收益各自显示。对照成本按策略与价差计算，实际成交另核费用与深度。")
          .font(.callout).foregroundStyle(.secondary)
        Picker("信号", selection: $filters.fifteenKind) {
          ForEach(kinds, id: \.self) { item in
            let label = item == .gap ? "未核实" : item.rawValue
            Text(label + " " + String(status.filteredFifteen(item).count)).tag(item)
          }
        }.pickerStyle(.segmented).labelsHidden().accessibilityIdentifier("demo.fifteen.filter")
        HStack {
          FilterField(prompt: "搜索合约，如 ETH", text: $filters.search)
          Text("显示 \(rows.count) / \(count)").monospacedDigit().foregroundStyle(.secondary)
          Button("委托与成交") { model.page = .executions }
        }
        if count < (status.fifteenEligible ?? 0) {
          Text("仅展示前 \(count) 个合约，筛选统计限于已展示的合约。").font(.caption)
        }
        if rows.isEmpty {
          Text(count == 0 ? "本轮尚无候选合约。" : "没有匹配的合约。").foregroundStyle(.secondary)
        }
        LazyVStack(alignment: .leading, spacing: 10) {
          ForEach(rows) { row in
            Divider()
            FifteenSignalRow(row: row)
            if let id = row.decisionId, let session = status.sessionId {
              Button("追踪 " + row.instId + " 的决策与回执") {
                model.traceDecision(session: session, id: id, symbol: row.instId)
              }.buttonStyle(.link)
            }
          }
        }
      }
    }

    private func results(_ status: DemoSessionStatus, _ scan: DemoSessionStatus.MarketScan) -> some View {
      let rows = status.filteredSignals(filters.kind, search: filters.search)
      let loaded = status.scanRows?.count ?? status.threePoints?.count ?? 0
      let waiting = Set(status.scanWaiting ?? [])
      return Panel("本轮合约 · " + status.featureSource, scan.summary) {
        if let strategy = status.strategy { Text(strategy.label + "  ·  " + strategy.rule.thresholds).font(.callout) }
        if !waiting.isEmpty {
          Label("等待前笔核清或新快照 · " + waiting.sorted().joined(separator: "、"), systemImage: "clock")
            .foregroundStyle(Color.accentColor)
        }
        if let names = status.scanQueued, !names.isEmpty {
          DisclosureGroup(status.scanQueueLabel + " · " + String(scan.scanRemaining)) {
            Text(names.joined(separator: "、")).font(.callout).textSelection(.enabled)
            if scan.scanRemaining > names.count { Text("仅显示前 \(names.count) 个合约。") }
          }
        }
        Picker("信号", selection: $filters.kind) {
          ForEach(DemoSessionStatus.SignalFilter.allCases, id: \.self) { item in
            Text(item.rawValue + " " + String(status.filteredSignals(item).count)).tag(item)
          }
        }.pickerStyle(.segmented).labelsHidden().accessibilityIdentifier("demo.filter")
        HStack {
          FilterField(prompt: "搜索合约，如 ETH", text: $filters.search)
          Text("显示 \(rows.count) / \(loaded)").monospacedDigit().foregroundStyle(.secondary)
          Button("委托与成交") { model.page = .executions }
        }
        if loaded < scan.scanVisited {
          Text("这里列出 \(loaded) 个已扫合约，其余记录可在模拟盘观察查看。").font(.callout)
        }
        if rows.isEmpty {
          Text(loaded == 0 ? "本轮尚无筛选结果。" : "没有匹配的合约。").foregroundStyle(.secondary)
        }
        LazyVStack(alignment: .leading, spacing: 10) {
          ForEach(rows) { point in
            Divider()
            SignalRow(point: point, waiting: waiting.contains(point.instId))
          }
        }
      }
    }
  }

  private struct FifteenSignalRow: View {
    let row: DemoSessionStatus.FifteenRow

    var body: some View {
      ViewThatFits(in: .horizontal) {
        HStack(spacing: 14) { identity; Spacer(minLength: 0); forecast }.fixedSize(horizontal: true, vertical: false)
        VStack(alignment: .leading, spacing: 4) { identity; forecast }
      }.monospacedDigit()
    }

    private var identity: some View {
      HStack(spacing: 12) {
        Text(row.instId).bold().textSelection(.enabled)
        Tag(name: row.label, tint: row.phase == "gap" ? Style.amber : Color.accentColor)
      }
    }

    @ViewBuilder private var forecast: some View {
      VStack(alignment: .leading, spacing: 4) {
        if let mode = row.mode {
          Text(mode == "native" ? "原生" : "实验外推 · 未验证").foregroundStyle(.secondary)
        }
        if let up = row.decisionUp {
          let score = row.decisionScore.map { DemoNumber.formatted($0 * 100, digits: 3) + "%" } ?? "待核实"
          let direction = up ? "判涨" : "非涨"
          let probability = DemoNumber.probability(row.probabilityUp)
          Text(verbatim: "方向分 \(score) · \(direction) · 上涨概率 \(probability)")
        } else if let p = row.probabilityUp {
          Text("上涨概率 " + DemoNumber.probability(p))
        }
        if let mean = row.expectedReturnBps {
          Text("预计 " + DemoNumber.bps(mean) + " · 策略对照成本 " + DemoNumber.bps(row.estimatedCostBps))
            .help("预测原值 " + mean + " bp")
        }
        if let low = row.q05Bps, let mid = row.q50Bps, let high = row.q95Bps {
          let range = [low, mid, high].map { DemoNumber.formatted($0, digits: 3) }.joined(separator: " / ")
          Text("5% / 50% / 95% 分位 " + range + " bp").font(.callout)
        }
        if let reason = row.reason { Text(reason).font(.callout).fixedSize(horizontal: false, vertical: true) }
        if let at = row.firstReadyAt { Text("首次就绪 " + DemoSessionStatus.eventTime(at)).font(.caption) }
      }.textSelection(.enabled)
    }
  }

  private struct SignalRow: View {
    let point: DemoSessionStatus.ThreePoint
    let waiting: Bool

    var body: some View {
      let up = point.probabilityUp.flatMap { Double($0) }.map(Style.percent) ?? "—"
      let bp = DemoNumber.bps(point.expectedReturnBps)
      return VStack(alignment: .leading, spacing: 5) {
        HStack(spacing: 12) {
          Text(String(point.instId.dropLast(10))).bold().lineLimit(1).frame(width: 84, alignment: .leading).help(point.instId)
          Tag(name: point.reused == true ? "沿用" : point.targetName, tint: point.targetTint)
          Text("上涨 " + up)
          Text("预期 " + bp)
          Spacer(minLength: 0)
          Text(DemoSessionStatus.beijingTime(point.assessedAt)).foregroundStyle(.secondary)
        }.monospacedDigit()
        HStack(alignment: .top, spacing: 12) {
          Text(point.modelDomain == "unverified_extrapolation" ? "外推未验" : "原域")
            .frame(width: 84, alignment: .leading).foregroundStyle(.secondary)
          Text(point.explanation ?? point.shortReason)
            .foregroundStyle(waiting ? Color.accentColor : Color.primary)
            .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
        }.font(.callout)
      }
    }
  }

  @MainActor struct ResumeExitButton: View {
    @EnvironmentObject private var model: ConsoleModel
    let status: DemoSessionStatus
    var body: some View {
      Button("仅恢复原仓收尾…") { model.demo.prepareExits(at: model.now) }
        .buttonStyle(.borderedProminent)
        .disabled(model.disabled || !model.demo.canPrepareExits(at: model.now))
        .help(model.demo.exitBlocker(at: model.now) ?? "按原场时效只减仓，不新增")
        .accessibilityIdentifier("demo.resumeExits")
    }
  }

  @MainActor struct DemoRiskBanner: View {
    @EnvironmentObject private var model: ConsoleModel
    let status: DemoSessionStatus
    var body: some View {
      let warnings = status.urgentSymbols
      VStack(alignment: .leading, spacing: 6) {
        ForEach(warnings.keys.sorted(), id: \.self) { symbol in
          Label(symbol + " · " + (warnings[symbol] ?? "保护待核实"), systemImage: "exclamationmark.triangle.fill")
            .fontWeight(.semibold).foregroundStyle(Style.loss)
        }
        if (status.inFlightCount ?? 0) > 0 || (status.unknownCount ?? 0) > 0 || status.pending == true {
          Label("在途 \(status.inFlightCount.map(String.init) ?? "待核") 笔 · 其中结果未知 \(status.unknownCount.map(String.init) ?? "待核") 笔。暂停后仍可能成交，须按原号核对。", systemImage: "clock.badge.exclamationmark")
            .foregroundStyle(Style.amber)
        }
        if !warnings.isEmpty {
          Text("请立即核对模拟盘净仓、有效保护及原单。回执未知时勿重复操作。")
        }
        if let issue = model.demo.exitBlocker(at: model.now) {
          Label(issue, systemImage: "lock").foregroundStyle(Style.amber)
        }
        if let expiry = status.expiryNotice { Label(expiry, systemImage: "clock").foregroundStyle(Style.amber) }
      }.fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
    }
  }

  @MainActor struct ProtectionPage: View {
    @EnvironmentObject private var model: ConsoleModel

    var body: some View {
      VStack(alignment: .leading, spacing: 14) {
        Heading(title: "持仓与收尾", detail: "仅限欧易官方模拟盘 · 时间均为北京时间")
        if let status = model.demoStatus, status.source == .official {
          DemoRiskBanner(status: status)
          controls(status)
          if status.verified, let account = status.account {
            counts(status, account)
            if let book = status.portfolio {
              portfolio(status, account, book)
            } else {
              DemoHoldings(status: status, account: account)
            }
          } else if status.state != .ended {
            Text("当前账户快照未核实，无法确认仓位或挂单数量。").foregroundStyle(Style.amber)
          }
        } else {
          Panel("尚无可核实的模拟账户") {
            if model.demoStatus?.canVerify == true {
              Button("只读复核原账户") { model.verifyDemo() }.disabled(model.disabled)
            }
            Button("查看会话与连接状态") { model.page = .demoSession }
          }
        }
      }.accessibilityIdentifier("demo.protection")
      .onDisappear { model.demo.cancel() }
    }

    private func prepare(_ action: DemoSessionControls.Action) {
      model.demo.prepare(action, at: model.now, modelReady: model.modelReady)
    }

    private func controls(_ status: DemoSessionStatus) -> some View {
      Panel(status.title) {
        if let total = status.finishCount, total > 0, let remaining = status.finishRemaining {
          ProgressView(value: Double(total - remaining.count), total: Double(total))
            .tint(Style.teal).accessibilityLabel("已核清的币种")
        }
        Text(status.closeGuidance).fontWeight(.medium).monospacedDigit().fixedSize(horizontal: false, vertical: true)
        if let fault = status.fault, fault.faultRecovered == nil, status.state != .ended {
          Text(fault.summary).foregroundStyle(fault.critical(blocked: status.state == .blocked) ? Style.loss : Style.amber)
        }
        if let note = model.demoProgress { Text(note).foregroundStyle(.secondary) }
        if let problem = model.demo.fault { Text(problem.guidance).foregroundStyle(Style.amber) }
        HStack {
          if status.permitsRetirement {
            Button("核对手动平仓并结案…") { prepare(.retire) }.buttonStyle(.borderedProminent)
          } else if status.permitsRecovery {
            Button(status.finishing == true ? "复核并继续收尾…" : "复核并恢复原会话…") { prepare(.recover) }
              .buttonStyle(.borderedProminent)
          } else if status.resumeExits == true {
            ResumeExitButton(status: status)
          } else if status.canVerify && !status.verified && status.state != .ended {
            Button("只读复核原账户") { model.verifyDemo() }
          }
          if status.canEnd {
            Button(status.endLabel) { prepare(.end) }.buttonStyle(.borderedProminent).tint(Style.loss)
          }
          Button("核对委托与成交") { model.page = .executions }
          Button("查看会话") { model.page = .demoSession }
        }.disabled(model.disabled)
      }
    }

    private func counts(_ status: DemoSessionStatus, _ account: DemoSessionStatus.Balance) -> some View {
      let time = status.lastAccountAt.map(DemoSessionStatus.eventTime) ?? "待核实"
      return Panel("专户快照", "上次核对 " + time + " · 策略单数量不能证明逐仓保护有效") {
        HStack {
          Metric(name: "净持仓", value: account.positions.map { String($0.count) } ?? "—", caption: "币种")
          Metric(name: "普通挂单", value: String(account.openOrders), caption: "笔")
          Metric(name: "策略单", value: String(account.stops), caption: "含保护单")
        }
        Text("读取跨度 \(status.accountReadMs.map(String.init) ?? "—") ms · 校时偏差 \(status.serverOffsetMs.map(String.init) ?? "—") ms · 时钟不确定度 \(status.clockUncertaintyMs.map(String.init) ?? "—") ms")
          .font(.callout.monospacedDigit())
        if let at = account.balanceAt { Text("交易所余额最后变更 " + DemoSessionStatus.eventTime(at)).font(.caption) }
        Text("读取时间与交易所最后变更时间分开记录。静止仓位的变更时间不能说明当前读取是否及时。").font(.caption)
        if let order = status.recentOrder { Text(order).font(.callout.monospacedDigit()) }
      }
    }

    private func portfolio(_ status: DemoSessionStatus, _ account: DemoSessionStatus.Balance,
                           _ book: DemoSessionStatus.Portfolio) -> some View {
      let names = Set(book.items.map(\.instId))
      let other = (account.positions ?? []).filter { !names.contains($0.instId) }
      return Panel("逐币核对 · \(book.items.count) / \(book.limit) 席", "在途委托预占席位。退出只处理原场次可核实的合约仓位。") {
        if !book.verified {
          if book.independentReview == true && other.isEmpty && status.reviewRequired != true {
            Text("原单明细待齐，预留对应预算，其他币可独立复核。").foregroundStyle(Style.amber)
          } else if book.checkingReceipt == true && other.isEmpty && status.reviewRequired != true {
            Text("委托回执核验中，相关席位已预占。").foregroundStyle(Color.accentColor)
          } else {
            Text(book.verificationMessage).foregroundStyle(Style.loss)
          }
        } else if let detail = book.budgetMessage {
          Text(detail).foregroundStyle(book.urgentBudget ? Style.loss : Style.amber)
        }
        if book.items.isEmpty && other.isEmpty {
          Text(account.positions == nil ? "持仓待核实。" : "当前快照为空仓。")
        }
        ForEach(status.riskOrderedLegs) { leg in
          Divider()
          ProtectionRow(leg: leg, position: account.positions?.first { $0.instId == leg.instId }, equity: account.equity, warning: status.urgentSymbols[leg.instId])
        }
        ForEach(other) { position in
          Text(position.instId + " · 账本外仓位 " + position.pos + " 张 · 不自动处理").foregroundStyle(Style.loss)
        }
        if let cash = book.cashDetail { Text(cash).font(.callout).foregroundStyle(.secondary) }
      }
    }
  }

  private struct ProtectionRow: View {
    let leg: DemoSessionStatus.Portfolio.Leg
    let position: DemoSessionStatus.Position?
    let equity: String
    let warning: String?

    var body: some View {
      VStack(alignment: .leading, spacing: 6) {
        HStack {
          Text(leg.instId).font(.headline)
          Tag(name: leg.direction == "long" ? "多" : "空", tint: leg.direction == "long" ? Style.teal : Style.loss)
          if warning != nil { Tag(name: "立即核查", tint: Style.loss) }
          else { Tag(name: leg.covered ? "保护已核实" : "保护待核实", tint: leg.covered ? Style.teal : Style.amber) }
          Spacer()
          Text("净仓 " + (position?.pos ?? "—") + " 张")
        }
        if let at = position?.uTime { Text("持仓最后变更 " + DemoSessionStatus.eventTime(at)).font(.caption) }
        if let warning { Text(warning).foregroundStyle(Style.loss) }
        if let amount = leg.notional, let n = Double(amount), let e = Double(equity), e > 0 {
          let share = Style.percent(n / e)
          Text(verbatim: "实际名义 \(amount) USDT · 占权益 \(share) · 保证金预占 \(leg.reservedMargin) USDT")
        }
        if let sizing = leg.sizing { Text(sizing) }
        if let caps = leg.capsSummary { Text("各项上限（张） · " + caps).font(.callout) }
        Text(leg.receipt ?? "回执待核实").fontWeight(.medium)
        if let detail = leg.receiptProgress { Text(detail).foregroundStyle(Style.amber) }
        Text("本机保护价（USDT） \(leg.normalPx)  ·  模拟盘兜底价（USDT） \(leg.backupPx)  ·  当前仓净盈亏 \(Style.pnl(position?.currentNet)) USDT")
          .foregroundStyle(.secondary)
        Text("复评或退出时点 " + DemoSessionStatus.beijingTime(leg.exitAt)).font(.callout)
      }.monospacedDigit().textSelection(.enabled)
    }
  }
#endif
