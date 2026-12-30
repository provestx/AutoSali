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
        if status.horizonSeconds == 900 {
          FifteenScanSummary(status: status)
        }
        DemoEquity(status: status).equatable().id(status.sessionId)
        if status.threeMinute == true {
          if let book = status.portfolio {
            PortfolioPanel(book: book, account: account, status: status)
          } else {
            DemoHoldings(status: status, account: account)
          }
          if status.horizonSeconds != 900 {
          ViewThatFits(in: .horizontal) {
            HStack(alignment: .top, spacing: 14) {
              ScanSummary(status: status).frame(minWidth: 350, idealWidth: 390, maxWidth: 480)
              CandidatePanel(status: status).frame(minWidth: 445)
            }.frame(minWidth: 835, idealWidth: 835, maxWidth: .infinity)
            VStack(spacing: 12) {
              ScanSummary(status: status)
              CandidatePanel(status: status)
            }
          }
          }
        } else if status.startedAt != nil {
          Panel("研究信号") {
            if status.experiment == true, status.matchesExperiment, status.state == .running {
              Text("北京时间 · 每 3 分钟评估 · ProvMO 0.1 预测 24 小时")
              if let point = status.assessment {
                Text(
                  "本轮 " + DemoSessionStatus.beijingTime(point.assessedAt)
                    + "   ·   下次 " + DemoSessionStatus.beijingTime(point.nextAt))
                if let price = point.markPx { Text("BTC 标记价格 " + price + " USDT") }
                if let signal = point.signal, let stamp = point.generatedAt,
                  let t = point.targetStart, let end = point.targetEnd
                {
                  Text(signal).fontWeight(.semibold).foregroundStyle(.primary)
                  Text(
                    (point.reused == true ? "沿用预测 " : "模型生成 ")
                      + DemoSessionStatus.beijingTime(stamp) + " · 25 根已确认小时线")
                  Text(
                    "目标 " + DemoSessionStatus.beijingTime(t) + " 至 "
                      + DemoSessionStatus.beijingTime(end))
                }
                Text(point.explanation).fixedSize(horizontal: false, vertical: true)
              } else {
                Text("正在核对标记价格和最近完整小时线…")
              }
              if let at = status.nextTargetAt {
                Text("日频委托复核起点 " + DemoSessionStatus.beijingTime(at))
              }
            } else if let at = status.modelAt, let probability = status.probability,
              let p = Decimal(string: probability, locale: Locale(identifier: "en_US_POSIX"))
            {
              let percent = NSDecimalNumber(decimal: p * 100).stringValue
              Text(
                (status.experiment == true ? "最近前瞻预测 " : "最近历史复算 ")
                  + DemoSessionStatus.eventTime(at) + "   ·   24 小时上涨概率 " + percent + "%")
              if let direction = status.signalDirection {
                Text("本次信号 · " + direction + "   ·   实际委托和成交请核对模拟盘回执")
              }
            } else {
              Text(status.experiment == true ? "本次实验尚无前瞻预测" : "模型尚未产出预测 · 仅记录专户状态")
            }
          }.font(.callout.monospacedDigit()).foregroundStyle(.secondary)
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
            Label("原委托明细待齐 · 已预留席位及预算，其他币可独立复核", systemImage: "clock").foregroundStyle(Style.amber)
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
          Label("本场 \(book.limit) 席已满 · 继续逐币管理，空出席位后再评估新仓", systemImage: "checkmark.circle")
        }
        if status.horizonSeconds != 900 && status.rolling {
          if status.reviewSha256 == DemoSessionStatus.dynamicReview {
            Text("动态换仓 · 每 180 秒复评 · 空席可补新币 · 同币等新信号并核算成本").font(.callout)
          } else if status.reviewSha256 == DemoSessionStatus.trialReview {
            Text("探索试仓 · 每 180 秒复评 · 本场同币平仓冷却六分钟 · 最多十窗").font(.callout)
          } else {
            Text(status.reviewSha256 == DemoSessionStatus.reviewContract ? "严格成本筛选 · 每 180 秒复评 · 转弱最多缓冲两轮 · 总计最多十窗" : "每 180 秒复评 · 同向合格续持 · 最多十窗").font(.callout)
          }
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
              Text("每 900 秒按原组复评。费用、滑点和资金费须覆盖。")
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
        budget("兜底风险", book.riskBackup, book.backupLimit)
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
          Text(item.covered ? "兜底已核实" : "兜底待核实")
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
          Text("止损 / 兜底")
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

    private var outcome: DemoSessionStatus.FifteenOutcome? { status.fifteenOutcome }
    private var eligible: Int { status.fifteenEligible ?? 0 }
    private var warm: Int { status.fifteenWarm ?? status.fifteenReady ?? 0 }
    private var ready: Int { status.fifteenReady ?? 0 }
    private var headline: String { status.fifteenHeadline }

    @ViewBuilder private var coverage: some View {
      if let target = status.fifteenTarget {
        Text("本格目标 " + DemoSessionStatus.eventTime(target)).fontWeight(.medium)
      }
      if let pair = status.frozenPair {
        Text("ProvMO " + pair.version + " · " + pair.strategy + " · 最多 \(pair.seats) 席")
        let live = status.pairMature.map { "\($0) 格" } ?? "待核实"
        let history = status.pairHistorical == true
          ? status.pairHistory.map { "\($0) 格" } ?? "待核实" : "未启用"
        Text("实收成熟观测 \(live) · 公开历史复算 \(history)")
          .font(.callout.monospacedDigit())
        if let n = status.pairWarmCount, status.state == .running {
          ProgressView(value: Double(n), total: 96).tint(Style.teal)
            .accessibilityLabel("预热合计 \(n) / 96")
          if status.pairHistorical == true {
            Text("历史复算仅用于预热。新增委托仍需当前信号、账户和风险核验通过。")
              .font(.callout).foregroundStyle(.secondary)
          }
        }
      } else if status.fifteenPreview != true {
        Text("清单 \(status.fifteenScanned ?? 0) · 候选 \(eligible) · 历史已齐 \(warm) · 就绪 \(ready) · 未核实 \(status.fifteenFailed ?? 0) · 下轮续读 \(status.fifteenDeferred ?? 0)")
        if let ms = status.fifteenBudgetMs, let pages = status.fifteenPagesRemaining {
          Text("快照距冻结 \(ms) ms · 待补 \(pages) 页 · 缓存命中 \(status.fifteenCacheHits ?? 0) · 下载 \(status.fifteenFetched ?? 0) · 重取 \(status.fifteenRefetched ?? 0) · 失效 \(status.fifteenCacheInvalid ?? 0)")
            .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
        }
      }
    }
    var body: some View {
      Panel(status.pairVersion == nil ? "15 分钟模拟" : "900 秒配对模拟") {
        if status.hasPosition == true || status.pending == true || !status.urgentSymbols.isEmpty {
          Label("原仓及在途占席 · 保护与回执请在「持仓与收尾」逐币核对", systemImage: "shield")
            .foregroundStyle(status.urgentSymbols.isEmpty ? Style.amber : Style.loss)
        }
        ViewThatFits(in: .horizontal) {
          HStack(spacing: 16) { title.fixedSize(); Spacer(); countdown.fixedSize() }
          VStack(alignment: .leading, spacing: 8) { title; countdown }
        }
        coverage
        if status.warmingFifteen == true && eligible > 0 {
          HStack {
            Text(warm == eligible ? "等待末段收盘" : "历史预热")
            ProgressView(value: Double(warm), total: Double(eligible)).tint(Style.teal)
            Text("\(warm) / \(eligible)").monospacedDigit()
          }.font(.callout)
        }
        if let text = status.experimentMessage,
          text != outcome?.missingForecast, text != outcome?.registrationWarning,
          text != "标记价格偏离预测基准超过二十基点。", text != "标记价格偏离超限，尚未提交，稍后重新核价。",
          (eligible == 0 && status.warmingFifteen != true) || !text.hasPrefix("已扫描市场") {
          Text(text).fixedSize(horizontal: false, vertical: true).font(.callout).foregroundStyle(.secondary)
        }
        if let result = outcome {
          Divider()
          FifteenAssessment(result: result, currentTarget: status.fifteenTarget, queue: status.fifteenQueue)
            .id(result.target)
        }
        DisclosureGroup("行情、策略与预测详情") {
          VStack(alignment: .leading, spacing: 8) {
            if let plan = status.intentPolicy { Text(plan.allocation + " · " + plan.fingerprint) }
            if let at = status.fifteenScannedAt {
              Text("清单 " + DemoSessionStatus.beijingTime(at) + " · 扫描 \(status.fifteenScanned ?? 0) · 候选 \(eligible)")
              Text("已读取 \(status.fifteenLoaded ?? 0) · 缓存 \(status.fifteenReused ?? 0) · 历史已齐 \(warm) · 下轮续读 \(status.fifteenDeferred ?? 0)")
              Text("当前清单 · 输入就绪 \(ready) · 尚未核实 \(status.fifteenFailed ?? 0)")
            }
            Text("预测基于匿名公开行情，成交以官方模拟盘回执为准。区间和方向命中不代表扣费后盈利，多币外推可能同向出错。")
            if let count = status.fifteenDueCount { Text("待到期或补核标签 \(count) 个 · 缺失不能按零收益计") }
            recent
          }.font(.callout.monospacedDigit()).padding(.top, 6)
        }
      }.accessibilityIdentifier("demo.fifteen.scan")
    }

    private var title: some View {
      Label(headline, systemImage: status.hasPosition == true ? "shield" : "waveform.path.ecg")
        .font(.title3.weight(.semibold)).foregroundStyle(Style.ink)
    }
    @ViewBuilder private var countdown: some View {
      if status.state == .running, let next = (status.pairVersion == nil ? status.nextFifteenAt : status.nextTargetAt) {
        ScanCountdown(next: next, offset: status.serverOffsetMs ?? 0)
      }
    }

    @ViewBuilder private var recent: some View {
      if let point = status.fifteenPoint {
        Divider()
        Text("最近预测 · " + point.instId + (point.mode == "extrapolated" ? " · 实验外推，未原生训练" : " · 原生")
          + (point.costCovered ? " · 预测绝对值覆盖策略对照成本" : " · 未覆盖策略对照成本"))
        let timing = DemoSessionStatus.beijingTime(point.targetStart) + (point.decisionUp ? " · 判涨" : " · 非涨")
        let forecast = "上涨概率 " + DemoNumber.probability(point.probabilityUp) + " · 预测收益 " + DemoNumber.bps(point.expectedReturnBps)
        Text(timing + " · " + forecast).help("预测原值 " + point.expectedReturnBps + " bp")
        let quantiles = [point.q05Bps, point.q50Bps, point.q95Bps].map { DemoNumber.formatted($0, digits: 3) }
        Text("5% / 50% / 95% 分位  " + quantiles.joined(separator: " / ") + " bp")
        Text("区间来源 " + point.quantileSources.joined(separator: "、")).foregroundStyle(.secondary)
      }
      if let label = status.fifteenLabel {
        let symbol = label.instId ?? "BTC-USDT-SWAP"
        let time = DemoSessionStatus.beijingTime(label.targetStart)
        let actual = DemoNumber.formatted(label.actualBps, digits: 3, signed: true)
        Text(verbatim: "\(symbol) · \(time) · 已到期标的收益 \(actual) bp")
      }
    }
  }

  /// 只显示对应目标的冻结证据。新格的清单、回读进度和倒计时留在上方。
  private struct FifteenAssessment: View {
    let result: DemoSessionStatus.FifteenOutcome
    let currentTarget: Int?
    let queue: Int?

    var body: some View {
      VStack(alignment: .leading, spacing: 8) {
        Text(result.heading(currentTarget: currentTarget)).font(.headline.monospacedDigit())
        if let reason = result.missingForecast {
          Label("有效预测 0 · " + reason, systemImage: "exclamationmark.triangle")
            .foregroundStyle(Style.amber).fontWeight(.medium)
            .accessibilityIdentifier("demo.fifteen.missed")
          diagnostics
        } else {
          Text(result.registrationSummary).font(.callout.monospacedDigit())
          if let warning = result.registrationWarning {
            Label(warning, systemImage: "exclamationmark.triangle").foregroundStyle(Style.amber)
              .accessibilityIdentifier("demo.fifteen.registrationIssue")
          }
          if result.late == true {
            Label("该目标已错过落账截止，禁止新增。", systemImage: "clock").foregroundStyle(Style.amber)
          }
          if result.registered != 0 && result.late != true { screening }
          DisclosureGroup("展开本次采集与签发诊断") { diagnostics }
            .accessibilityIdentifier("demo.fifteen.diagnostics")
        }
      }.fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
    }

    private var diagnostics: some View {
      VStack(alignment: .leading, spacing: 4) {
        ForEach(result.diagnostics, id: \.self) { line in Text(line) }
        Text("预测使用冻结行情。登记意图还须有合格报价，成交以模拟盘回执为准。")
          .foregroundStyle(.secondary)
      }.frame(maxWidth: .infinity, alignment: .leading).font(.callout.monospacedDigit())
    }

    @ViewBuilder private var screening: some View {
      LazyVGrid(columns: [GridItem(.adaptive(minimum: 117), spacing: 8)], spacing: 8) {
        count("信号未达标", result.signal, Style.ink)
        count("尾部风险筛除", result.tail, Style.amber)
        if result.unverified > 0 { count("未核实", result.unverified, Style.amber) }
        if result.other > 0 { count("原仓复评", result.other, Style.violet) }
        count("开仓候选", result.entered, Style.teal)
        count("价格超限", result.price, result.price == 0 ? Style.ink : Style.amber)
      }
      if let longs = result.longCount, let shorts = result.shortCount {
        Text("意图多 / 空 \(longs) / \(shorts) · 其中外推 \(result.longTransfer ?? 0) / \(result.shortTransfer ?? 0) · 等待空席 \(result.standby ?? 0)")
          .font(.callout.monospacedDigit())
        if let covered = result.coveredSignals {
          Text("按策略判向，预测均值覆盖对照成本 \(covered) 个。相同方向的外推币可能共同亏损。仅在空席核清后补位。")
            .font(.caption).foregroundStyle(.secondary)
        }
      }
      if result.price > 0 {
        let rechecking = result.target == currentTarget && (result.rechecking ?? 0) > 0 && (queue ?? 0) > 0
        let detail = rechecking ? "该目标仍在重新核价。" : ""
        Label("\(result.price) 个合约标记价偏离预测基准超过 0.2%，未提交。\(detail)",
          systemImage: "shield.lefthalf.filled").font(.callout).foregroundStyle(Style.amber)
      }
    }

    private func count(_ name: String, _ value: Int, _ tint: Color) -> some View {
      VStack(alignment: .leading, spacing: 5) {
        Text(name).font(.callout).foregroundStyle(.secondary)
        Text(String(value)).font(.title2.bold().monospacedDigit()).foregroundStyle(tint)
      }.frame(maxWidth: .infinity, alignment: .leading)
        .padding(12).background(Style.inset, in: RoundedRectangle(cornerRadius: 10))
        .accessibilityElement(children: .combine)
    }
  }

  @MainActor struct ScanSummary: View {
    let status: DemoSessionStatus
    var body: some View {
      Panel("市场扫描") {
        if let next = status.nextThreeAt, status.state == .running {
          ScanCountdown(next: next, offset: status.serverOffsetMs ?? 0).equatable()
        }
        if let scan = status.threeScan {
          scanCounts(scan)
          scanDetails(scan)
        } else {
          Text(status.state == .running ? "等待当前市场清单与行情" : "尚无扫描记录")
        }
      }.accessibilityIdentifier("demo.scan")
    }

    private func scanCounts(_ scan: DemoSessionStatus.MarketScan) -> some View {
      let pending = scan.scanDone == nil ? "待扫" : "未覆盖"
      let gapColor: Color = scan.gaps > 0 ? Style.amber : .primary
      return HStack(spacing: 22) {
        number("覆盖", "\(scan.scanVisited)/\(scan.scanEligible)", .primary)
        number("有效", String(scan.scanPredicted), Style.teal)
        number("缺数", String(scan.gaps), gapColor)
        number(pending, String(scan.scanRemaining), .primary)
      }
    }

    @ViewBuilder private func scanDetails(_ scan: DemoSessionStatus.MarketScan) -> some View {
      if scan.scanEligible > 0 {
        ProgressView(value: Double(scan.scanVisited), total: Double(scan.scanEligible))
          .accessibilityLabel("本轮扫描进度").tint(Style.teal)
      }
      if let n = scan.scanPublicExcluded, n > 0 {
        DisclosureGroup("公开合约筛除 · \(n) 币") {
          ForEach(status.publicDetails, id: \.self) { line in
            Text(line).font(.caption).textSelection(.enabled)
          }
        }
      }
      Text(scan.gapSummary ?? "暂无缺数分类").fontWeight(.medium).monospacedDigit()
      Text(scanPeriod(scan)).font(.callout.monospacedDigit()).foregroundStyle(.secondary)
    }

    private func scanPeriod(_ scan: DemoSessionStatus.MarketScan) -> String {
      let start = DemoSessionStatus.beijingTime(scan.scanAt)
      if let end = scan.scanDone {
        let finish = DemoSessionStatus.beijingTime(end).suffix(8)
        return "本轮 \(start) 至 \(finish)"
      }
      let state = status.state == .running ? "扫描中" : "已中断"
      return "本轮 \(start) · \(state)"
    }

    private func number(_ name: String, _ value: String, _ color: Color) -> some View {
      VStack(alignment: .leading, spacing: 3) {
        Text(name).font(.callout).foregroundStyle(.secondary)
        Text(value).font(.title2.bold().monospacedDigit()).foregroundStyle(color)
      }.accessibilityElement(children: .combine)
    }
  }

  @MainActor private struct CandidatePanel: View {
    @EnvironmentObject var model: ConsoleModel
    let status: DemoSessionStatus
    var body: some View {
      Panel("主要候选", status.strategy?.rule.thresholds ?? "多 ≥ 55%   ·   空 ≤ 45%   ·   预期收益须同向") {
        if let points = status.threePoints, !points.isEmpty {
          Grid(alignment: .leading, horizontalSpacing: 13, verticalSpacing: 8) {
            GridRow {
              Text("合约")
              Text("上涨概率")
              Text("预期 bp")
              Text("目标")
              Text("依据 / 进度")
            }.font(.caption.weight(.medium)).foregroundStyle(.secondary)
            ForEach(points) { point in
              GridRow {
                VStack(alignment: .leading, spacing: 2) {
                  Text(String(point.instId.dropLast(10))).bold()
                  Text(point.modelDomain == "unverified_extrapolation" ? "外推未验" : "原域")
                    .font(.caption).foregroundStyle(.secondary)
                }.help(point.instId)
                Text(point.probabilityUp.flatMap { Double($0) }.map(Style.percent) ?? "—")
                Text(
                  point.expectedReturnBps.flatMap { Double($0) }.map { String(format: "%+.3f", $0) }
                    ?? "—")
                Tag(name: point.targetName, tint: point.targetTint)
                Text(point.shortReason).font(.callout).fixedSize(horizontal: false, vertical: true)
                  .help(point.explanation ?? point.signal)
              }
            }
          }.monospacedDigit()
        } else {
          Text("本轮尚无可展示的候选").foregroundStyle(.secondary)
        }
        Button("查看本轮筛选与落选原因") { model.page = .scanner }.buttonStyle(.link)
      }.accessibilityIdentifier("demo.candidates")
    }
  }

  extension DemoSessionStatus.ThreePoint {
    var targetName: String {
      switch side {
      case "long": return "做多"
      case "short": return "做空"
      case "flat": return "空仓"
      default: return "跳过"
      }
    }
    var targetTint: Color {
      side == "long" ? Style.teal : side == "short" ? Style.loss : .secondary
    }
    var shortReason: String {
      if reused == true { return "已有预测，不重发" }
      if let reason, explanation != nil { return reason }
      return probabilityUp == nil ? "输入待核实" : "等待复核"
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
