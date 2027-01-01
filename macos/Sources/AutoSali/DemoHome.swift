#if os(macOS)
  import AutoSaliCore
  import Foundation
  import SwiftUI

  /// 只接收同一个官方会话的已核实快照，不从研究曲线或旧版账户补值。
  @MainActor struct DemoHome: View, Equatable {
    let status: DemoSessionStatus
    let account: DemoSessionStatus.Balance

    var body: some View {
      VStack(alignment: .leading, spacing: 14) {
        ViewThatFits(in: .horizontal) {
          metrics(columns: 4).frame(minWidth: 720, idealWidth: 720, maxWidth: .infinity)
          metrics(columns: 2)
        }
        if account.projectionVersion == 2 || account.reconciliationIssue != nil {
          accounting
        }
        if status.pairName != nil {
          FifteenScanSummary(status: status)
        }
        DemoEquity(status: status).equatable().id(status.sessionId)
        if status.threeMinute == true {
          if let book = status.portfolio {
            PortfolioPanel(book: book, account: account, status: status)
          } else {
            DemoHoldings(status: status, account: account)
          }
        }
      }.transaction { transaction in
        transaction.disablesAnimations = true
        transaction.animation = nil
      }
    }

    private var accounting: some View {
      Panel("本场资金核对 · USDT", "策略账面净额含未实现盈亏。退出压力情景另扣标记名义的 5 bp 手续费及 20 bp 冲击，仅为估算。") {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 155), alignment: .leading)]) {
          Metric(name: "已实现净额", value: Style.pnl(account.netRealized), caption: "含已核对费用")
          Metric(name: "未实现", value: Style.pnl(account.unrealized), caption: "本场持仓")
          Metric(name: "账面净额", value: Style.pnl(account.sessionNet), caption: "未扣未来退出费")
          Metric(name: "退出后估算", value: Style.pnl(account.stressExitNet), caption: "压力情景")
        }
        if let issue = account.reconciliationIssue {
          Label(issue, systemImage: "exclamationmark.triangle").foregroundStyle(Style.amber)
        }
        Text("退出费估算 \(Style.pnl(account.exitEstimate)) · 冲击估算 \(Style.pnl(account.exitImpactEstimate)) · 权益变化扣净转入及账面净额后差异 \(Style.pnl(account.attributionGap)) USDT")
        if let stamp = account.billsThrough {
          Text("账单核对至 " + DemoSessionStatus.eventTime(stamp)).font(.caption)
        }
      }
    }

    private func direction(_ raw: String?) -> String {
      guard let raw, let n = Double(raw) else { return "待核实" }
      return n > 0 ? "增加" : n < 0 ? "减少" : "持平"
    }

    private func metrics(columns: Int) -> some View {
      LazyVGrid(
        columns: Array(
          repeating: GridItem(.flexible(), spacing: 16, alignment: .leading), count: columns),
        alignment: .leading, spacing: 10
      ) {
        Metric(name: "USDT 权益", value: account.equity, caption: "虚拟 USDT").fundCard()
        Metric(name: "可用资金", value: account.available, caption: "虚拟 USDT").fundCard()
        Metric(
          name: "启动后 USDT 变化", value: status.change?.amount ?? "—",
          caption: status.change.map {
            direction($0.amount) + " · " + Style.decimal($0.percent) + "%"
          }
            ?? (status.startedAt == nil ? "尚未启动" : "等待第二次快照"),
          tint: tint(status.change?.amount)
        ).fundCard()
        Metric(name: "持仓毛浮动盈亏", value: account.upl, caption: profitCaption, tint: tint(account.upl))
          .fundCard()
      }
    }

    private var profitCaption: String {
      guard let n = Double(account.upl) else { return "待核实" }
      return n > 0 ? "浮盈 · USDT" : n < 0 ? "浮亏 · USDT" : "持平 · USDT"
    }

    private func tint(_ value: String?) -> Color {
      guard let value, let n = Double(value), n != 0 else { return .primary }
      return n > 0 ? Style.teal : Style.loss
    }
  }

  extension View {
    fileprivate func fundCard() -> some View {
      padding(.horizontal, 15).padding(.vertical, 11).panelSurface()
    }
  }

  @MainActor private struct PortfolioPanel: View {
    typealias Leg = DemoSessionStatus.Portfolio.Leg
    @AppStorage("demo.showPortfolioDetails") private var showDetails = false
    let book: DemoSessionStatus.Portfolio
    let account: DemoSessionStatus.Balance
    let status: DemoSessionStatus

    private func position(_ item: Leg) -> DemoSessionStatus.Position? {
      account.positions?.first { $0.instId == item.instId }
    }
    private var legs: [Leg] { status.riskOrderedLegs }
    private var foreign: [DemoSessionStatus.Position] {
      let known = Set(book.items.map(\.instId))
      return (account.positions ?? []).filter { !known.contains($0.instId) }
        .sorted { $0.instId < $1.instId }
    }

    var body: some View {
      Panel("组合持仓   ·   \(book.items.count) / \(book.limit) 席") {
        if status.horizonSeconds != 900 {
          Text("预测及标签 · " + status.featureSource + "   /   委托及成交 · 官方模拟盘")
            .font(.caption).foregroundStyle(.secondary)
        }
        if status.horizonSeconds != 900, let distribution = account.distribution {
          Text(distribution + "   ·   空席 \(max(0,book.limit - book.items.count))")
            .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
        }
        if !book.verified {
          if book.independentReview == true && status.reviewRequired != true && status.verified && foreign.isEmpty {
            Label("正在确认原委托，已保留对应的持仓额度和预算", systemImage: "clock").foregroundStyle(Style.amber)
          } else if book.checkingReceipt == true && status.reviewRequired != true && status.verified && foreign.isEmpty {
            Label("委托回执核验中 · 该席预占，核实后继续", systemImage: "clock")
              .foregroundStyle(Color.accentColor)
          } else {
            Label(book.verificationMessage, systemImage: "exclamationmark.triangle")
              .foregroundStyle(Style.loss)
          }
        } else if let note = book.budgetMessage {
          Label(note, systemImage: book.urgentBudget ? "exclamationmark.triangle" : "info.circle")
            .foregroundStyle(book.urgentBudget ? Style.loss : Style.amber)
            .font(.callout.monospacedDigit())
        } else if book.items.count == book.limit && status.state == .running {
          Label("本场 \(book.limit) 个持仓名额已满，空出后再评估新仓", systemImage: "checkmark.circle")
        }
        if book.items.isEmpty && foreign.isEmpty {
          Label(account.positions == nil ? "持仓明细待核实" : "当前空仓", systemImage: "tray")
            .font(.headline)
        } else {
          ViewThatFits(in: .horizontal) {
            // 宽窄布局只看容器宽度，避免浮盈亏位数变化使整张表反复折叠。
            table.frame(minWidth: 1080, idealWidth: 1080, maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .leading) { ForEach(legs) { item in compact(item) } }
          }
          ForEach(foreign) { p in
            Text("\(p.instId) · 未认领 · 净仓 \(p.pos) 张 · 净盈亏待核实 · 毛浮动 \(Style.pnl(p.upl)) USDT")
              .foregroundStyle(Style.loss)
          }
        }
        if let note = status.experimentMessage,
          status.horizonSeconds != 900 || status.state == .finishing,
          status.state == .running || status.state == .finishing
        {
          Text(note).font(.callout).fixedSize(horizontal: false, vertical: true)
        }
        if status.horizonSeconds == 900, let up = account.predictedLong, let other = account.predictedShort {
          Text("本场模型方向 · 判涨 \(up) · 非涨 \(other) · 与策略方向及成交分开统计").font(.callout)
        }
        if status.horizonSeconds == 900, let long = account.openedLong, let short = account.openedShort {
          HStack(spacing: 18) {
            Label("本场成交开仓 \(long + short) 笔", systemImage: "checkmark.circle")
            Text("多 \(long)   空 \(short)").foregroundStyle(.secondary)
            Spacer()
            Text("减仓 \(account.closedOrders ?? 0) 笔")
          }.font(.callout.monospacedDigit())
        }
        Divider()
        if !legs.isEmpty || status.horizonSeconds != 900 { limits }
        DisclosureGroup("预算与委托明细", isExpanded: $showDetails) {
          VStack(alignment: .leading, spacing: 10) {
            if legs.isEmpty && status.horizonSeconds == 900 { limits }
            if let plan = status.frozenPair {
              Text(plan.budget)
              Text("每 15 分钟重新评估，预计收益须覆盖手续费、滑点和资金费。")
              if let terms = status.intentPolicy?.rule.exitSummary { Text(terms) }
            } else {
              if status.horizonSeconds == 900, let note = status.fifteenReview?.summary { Text(note) }
              Text(status.targetSummary(status.budgetChoice, slots: book.limit, targetBps: status.intentPolicy?.rule.targetBps))
            }
            if let detail = book.cashDetail { Text(detail) }
            Text(status.utilization ?? "名义使用率待仓位核实")
            ForEach(legs) { item in
              if let progress = item.receiptProgress {
                Text(progress).foregroundStyle(item.receiptReserved == true ? Style.amber : Color.secondary)
              }
              if status.reviewSha256 != nil, let count = item.extensions, let opened = item.firstOpenedAt {
                Text("\(item.instId) · 北京 \(DemoSessionStatus.beijingTime(opened)) 开仓回执 · 已续持 \(count) 次")
              }
              if let note = item.sizing { Text(item.instId + " · " + note) }
              if let caps = item.capsSummary {
                DisclosureGroup(item.instId + " · 各项张数上限") { Text(caps).textSelection(.enabled) }
              }
            }
            if let order = status.recentOrder { Text(order).font(.callout) }
          }
          .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
          .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 6)
        }
        .accessibilityIdentifier("demo.portfolio.details")
      }.accessibilityIdentifier("demo.portfolio")
    }

    private var limits: some View {
      LazyVGrid(columns: [GridItem(.adaptive(minimum: 192), alignment: .leading)], alignment: .leading) {
        budget("名义预占", book.gross, book.grossLimit)
        budget("保证金预占", book.reservedMargin, book.cashPool ?? book.grossLimit)
        budget("常规风险", book.riskNormal, book.normalLimit)
        budget("备用止损风险", book.riskBackup, book.backupLimit)
      }
    }

    private func budget(_ name: String, _ value: String, _ limit: String) -> some View {
      VStack(alignment: .leading, spacing: 3) {
        Text(name + " / 上限（USDT）").font(.callout).foregroundStyle(.secondary)
        let pair = (Double(value).map(Style.money) ?? "—") + " / " + (Double(limit).map(Style.money) ?? "—")
        Text(pair).lineLimit(1).minimumScaleFactor(0.8).help(value + " / " + limit + " USDT")
          .font(.callout.weight(.medium).monospacedDigit())
        if let used = Double(value), let cap = Double(limit), used.isFinite, cap.isFinite,
          used >= 0, cap > 0 {
          ProgressView(value: min(used, cap), total: cap)
            .tint(used > cap ? Style.loss : Style.teal)
            .accessibilityLabel(name)
        }
      }.accessibilityElement(children: .combine)
    }

    private func direction(_ item: Leg) -> some View {
      let p = position(item)
      let short = p?.pos.hasPrefix("-") ?? (item.direction == "short")
      return Tag(
        name: (short ? "空" : "多") + (p == nil ? "向待核" : ""), tint: short ? Style.loss : Style.teal)
    }

    private func pnl(_ item: Leg) -> some View {
      let raw = position(item)?.currentNet
      let value = raw.flatMap { Double($0) } ?? 0
      let label = value > 0 ? "净盈 " : value < 0 ? "净亏 " : "净额 "
      let amount = label + Style.pnl(raw)
      return Text(amount).lineLimit(1).minimumScaleFactor(0.8).help(amount).foregroundStyle(
        value > 0 ? Style.teal : value < 0 ? Style.loss : Color.primary)
    }

    private func protection(_ item: Leg) -> some View {
      VStack(alignment: .leading, spacing: 2) {
        if status.urgentSymbols[item.instId] != nil {
          Text("保护或退出待核").foregroundStyle(Style.loss)
        } else if item.receiptReserved == true {
          Text("保护匹配 · 明细待齐").foregroundStyle(Style.amber)
        } else if book.checkingReceipt == true && item.report == "accepted" && !item.covered && status.reviewRequired != true {
          Text("成交与保护待核").foregroundStyle(Style.amber)
        } else {
          Text(item.covered ? "备用止损已核实" : "备用止损待核实")
            .foregroundStyle(item.covered ? Style.teal : Style.loss)
        }
        Text(item.normalPx + " / " + item.backupPx).font(.caption)
      }
    }
    private var table: some View {
      Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 9) {
        GridRow {
          Text("合约")
          Text("方向")
          Text("净张数")
          Text("名义 / 占用（USDT）")
          Text("当前仓净盈亏（USDT）")
          Text("止损 / 备用止损")
          Text(status.rolling ? "复评 · 北京" : "到期 · 北京")
          Text("最近回执")
        }.font(.caption.weight(.medium)).foregroundStyle(.secondary)
        ForEach(legs) { item in
          GridRow {
            Text(item.instId).bold()
            direction(item)
            Text(position(item)?.pos ?? "待核").frame(width: 82, alignment: .leading)
            VStack(alignment: .leading, spacing: 2) {
              Text(item.notional ?? "未知").help(item.notional ?? "未知")
              Text(item.margin ?? "未知").help(item.margin ?? "未知")
            }.lineLimit(1).minimumScaleFactor(0.8).frame(width: 132, alignment: .leading)
            pnl(item).frame(width: 122, alignment: .leading)
            protection(item)
            Text(DemoSessionStatus.beijingTime(item.exitAt))
            Text(item.receipt ?? "待核实")
          }
        }
      }.monospacedDigit().textSelection(.enabled)
    }
    private func compact(_ item: Leg) -> some View {
      let notional = item.notional ?? "未知"
      let margin = item.margin ?? "未知"
      let deadline = status.rolling ? "复评" : "到期"
      let time = DemoSessionStatus.beijingTime(item.exitAt)
      return VStack(alignment: .leading, spacing: 5) {
        HStack {
          Text(item.instId).bold()
          direction(item)
          Text((position(item)?.pos ?? "待核") + " 张")
          Spacer()
          pnl(item)
        }
        Text(verbatim: "名义 \(notional) · 占用 \(margin) USDT")
        HStack {
          protection(item)
          Spacer()
          Text(verbatim: "\(deadline) \(time) 北京时间")
        }
        Text(item.receipt ?? "回执待核实").fontWeight(.medium)
        Divider()
      }.monospacedDigit()
    }
  }

  @MainActor private struct ScanCountdown: View, Equatable {
    let next, offset: Int
    var body: some View {
      HStack {
        TimelineView(.periodic(from: .now, by: 1)) { context in
          let seconds = max(0, Int(ceil((Double(next) - Double(offset)) / 1000 - context.date.timeIntervalSince1970)))
          Text(seconds > 0 ? String(format: "%02d:%02d", seconds / 60, seconds % 60) : "核对中")
            .font(.title.bold().monospacedDigit()).foregroundStyle(Style.teal)
            .lineLimit(1).minimumScaleFactor(0.8).frame(width: 82, alignment: .leading)
        }
        Text("下次评估 · " + DemoSessionStatus.beijingTime(next)).font(.callout.monospacedDigit())
      }.accessibilityElement(children: .combine)
    }
  }

  @MainActor struct FifteenScanSummary: View {
    let status: DemoSessionStatus

    var body: some View {
      Panel("行情与评估", (status.pairName ?? "ProvMO") + " · 每 15 分钟评估一次") {
        ViewThatFits(in: .horizontal) {
          HStack { title; Spacer(); countdown.fixedSize() }
          VStack(alignment: .leading, spacing: 8) { title; countdown }
        }
        if let target = status.nextTargetAt {
          Text("当前准备 · " + DemoSessionStatus.eventTime(target)).font(.callout)
        }
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 195), spacing: 10)],
                  alignment: .leading, spacing: 10) {
          ForEach(status.marketSteps) { step in
            VStack(alignment: .leading, spacing: 6) {
              Text(step.id).font(.caption).foregroundStyle(.secondary)
              Text(step.value).font(.callout.weight(.medium).monospacedDigit())
                .fixedSize(horizontal: false, vertical: true)
              if let fraction = step.fraction {
                ProgressView(value: fraction).tint(Style.teal)
              }
            }
            .padding(10).frame(maxWidth: .infinity, minHeight: 78, alignment: .topLeading)
            .background(Color.secondary.opacity(0.07), in: RoundedRectangle(cornerRadius: 9))
            .accessibilityElement(children: .combine)
          }
        }
        if let target = status.pairHistoryTarget, target != status.nextTargetAt {
          Text("后台预热 · " + DemoSessionStatus.eventTime(target))
          if let total = status.pairHistoryPool, total > 0 {
            if let n = status.pairHistoryReady, (0...total).contains(n) {
              Text("历史行情 \(n) / \(total)")
            }
            if let n = status.pairFeesReady, (0...total).contains(n) {
              Text("结算记录 \(n) / \(total)")
            }
          }
        }
        if let cached = status.pairCachedMinutes, cached > 0 {
          Label("已复用 \(cached) 条分钟线", systemImage: "checkmark.circle")
            .font(.callout.monospacedDigit()).foregroundStyle(Style.teal)
        }
        if let live = status.pairMature, let total = status.pairWarmCount {
          Text("风险基准 · 实时 \(live) 个周期 · 历史 \(total - live) 个周期")
            .font(.callout.monospacedDigit()).foregroundStyle(.secondary)
        }
        Divider()
        Text("委托与回执").fontWeight(.medium)
        Text(status.recentOrder ?? (status.pending == true ? "等待确认委托结果" : "等待委托记录"))
          .font(.callout.monospacedDigit()).fixedSize(horizontal: false, vertical: true)
        if status.pairValuation == false && status.pairWarmCount == 96 {
          Text("正在核对连续行情，暂不开仓。").foregroundStyle(Style.amber)
        }
        if let message = status.experimentMessage {
          Text(message).fixedSize(horizontal: false, vertical: true)
        }
        if status.hasPosition == true || status.pending == true || !status.urgentSymbols.isEmpty {
          Label("已有持仓或待确认的委托，请查看「持仓与收尾」。", systemImage: "shield")
            .foregroundStyle(status.urgentSymbols.isEmpty ? Style.amber : Style.loss)
        }
        previousResult
      }.accessibilityIdentifier("demo.fifteen.scan")
    }

    @ViewBuilder private var previousResult: some View {
      if let skipped = status.pairSkippedTarget, skipped != status.nextTargetAt,
        let reason = status.pairSkippedReason {
        Divider()
        Text("上一轮未记录预测 · " + DemoSessionStatus.eventTime(skipped))
        Text(reason).font(.callout).foregroundStyle(Style.amber)
      }
      if let last = status.pairLastRound, last.targetMs != status.nextTargetAt {
        Divider()
        Text("最近一次评估 · " + DemoSessionStatus.eventTime(last.targetMs)).fontWeight(.medium)
        Text("实收 \(last.mature) 格 · 历史已备 \(last.history) 格 · 其中取用 \(last.historyUsed) 格")
        Text((last.valuation ? "估值已就绪" : "估值未就绪") +
          (last.issued ? " · 预测已签发" : " · 预测未签发") + "。仅为该轮记录。")
          .font(.callout).foregroundStyle(.secondary)
      }
      if let target = status.pairDecisionTarget, target != status.nextTargetAt, let reason = status.pairDecisionReason {
        Text("最近决策 · " + DemoSessionStatus.eventTime(target) + " · " + reason)
      }
      if let target = status.pairScreenTarget, let counts = status.pairScreenCounts {
        DisclosureGroup("筛选统计 · " + DemoSessionStatus.eventTime(target)) {
          ForEach(counts.keys.sorted(), id: \.self) { key in
            Text(key + "  " + String(counts[key] ?? 0)).monospacedDigit()
          }
        }
      }
    }

    private var title: some View {
      Text(status.fifteenHeadline).font(.title3.weight(.semibold)).foregroundStyle(Style.ink)
    }

    @ViewBuilder private var countdown: some View {
      if status.state == .running, let next = status.nextTargetAt {
        ScanCountdown(next: next, offset: status.serverOffsetMs ?? 0)
      }
    }
  }

  @MainActor struct DemoHoldings: View {
    let status: DemoSessionStatus
    let account: DemoSessionStatus.Balance

    var body: some View {
      Panel("持仓与保护", "逐仓净持仓 · 正数为多仓，负数为空头") {
        if let positions = account.positions {
          if positions.isEmpty {
            Text(status.hasPosition == true ? "实际空仓，已有仓位记录待核实" : "当前无持仓").foregroundStyle(
              .secondary)
          } else {
            Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 9) {
              GridRow {
                Text("合约")
                Text("数量（张）").gridColumnAlignment(.trailing)
                Text("当前仓净盈亏（USDT）").gridColumnAlignment(.trailing)
              }.font(.callout.weight(.medium)).foregroundStyle(.secondary)
              ForEach(positions) { p in
                GridRow {
                  Text(p.instId + (p.pos.hasPrefix("-") ? " · 空" : " · 多"))
                  Text(p.pos)
                  Text(Style.pnl(p.currentNet)).foregroundStyle((p.currentNet ?? "").hasPrefix("-") ? Style.loss : Color.primary)
                }.monospacedDigit().textSelection(.enabled)
              }
            }
            Text(
              status.protection?.verified == true
                ? "已核对保护"
                : ((status.experiment == true || status.threeMinute == true)
                  ? "请核对保护和退出回执" : "保护和退出条件待核实 · 不会自动平仓")
            )
            .font(.callout).foregroundStyle(.secondary)
          }
        } else {
          Text("持仓明细待核实").foregroundStyle(.secondary)
        }
      }
    }
  }
#endif
