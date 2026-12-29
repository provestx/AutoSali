#if os(macOS)
  import AutoSaliCore
  import Foundation
  import SwiftUI

  @MainActor struct ScannerPage: View {
    private final class Filters: ObservableObject {
      @Published var kind = DemoSessionStatus.SignalFilter.all
      @Published var search = ""
    }

    @EnvironmentObject private var model: ConsoleModel
    @StateObject private var filters = Filters()

    var body: some View {
      VStack(alignment: .leading, spacing: 14) {
        Heading(title: "信号筛选", detail: "180 秒预测 · 北京时间 · 方向是模型目标，成交以模拟回执为准")
        if let status = model.demoStatus, status.source == .official, status.threeMinute == true {
          ScanSummary(status: status)
          if let scan = status.threeScan {
            if !status.verified || status.state != .running {
              Label("上次记录 · 当前没有已核实的运行中扫描", systemImage: "clock").foregroundStyle(Style.amber)
            }
            results(status, scan)
          } else if let message = status.experimentMessage {
            Text(message).foregroundStyle(.secondary)
          }
        } else {
          Panel("还没有可核实的 180 秒扫描") {
            Text("在模拟盘会话选择 180 秒并启动。历史判断可在模拟盘观察中按场次查看。")
            HStack {
              Button("模拟盘会话") { model.page = .demoSession }
              Button("查看历史判断") { model.page = .demoObserve }
            }
          }
        }
      }.accessibilityIdentifier("demo.screener")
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
          TextField("搜索合约，如 ETH", text: $filters.search).textFieldStyle(.roundedBorder)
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

  private struct SignalRow: View {
    let point: DemoSessionStatus.ThreePoint
    let waiting: Bool

    var body: some View {
      let up = point.probabilityUp.flatMap { Double($0) }.map(Style.percent) ?? "—"
      let bp = point.expectedReturnBps.flatMap { Double($0) }.map { String(format: "%+.3f", $0) } ?? "—"
      return VStack(alignment: .leading, spacing: 5) {
        HStack(spacing: 12) {
          Text(String(point.instId.dropLast(10))).bold().lineLimit(1).frame(width: 84, alignment: .leading).help(point.instId)
          Tag(name: point.reused == true ? "沿用" : point.targetName, tint: point.targetTint)
          Text("上涨 " + up)
          Text("预期 " + bp + " bp")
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

  @MainActor struct ProtectionPage: View {
    @EnvironmentObject private var model: ConsoleModel

    var body: some View {
      VStack(alignment: .leading, spacing: 14) {
        Heading(title: "持仓与收尾", detail: "仅限欧易官方模拟盘 · 时间均为北京时间")
        if let status = model.demoStatus, status.source == .official {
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
          } else if status.resumeExits == true && status.verified && status.canThree == true {
            Button("仅恢复原仓收尾…") { model.demo.prepareExits(at: model.now) }
              .buttonStyle(.borderedProminent).disabled(!model.demo.canPrepareExits(at: model.now))
          } else if status.canVerify && !status.verified && status.state != .ended {
            Button("只读复核原账户") { model.verifyDemo() }
          }
          if status.canEnd {
            Button("结束并收尾…") { prepare(.end) }.buttonStyle(.borderedProminent).tint(Style.loss)
          }
          Button("核对委托与成交") { model.page = .executions }
          Button("查看会话") { model.page = .demoSession }
        }.disabled(model.disabled)
      }
    }

    private func counts(_ status: DemoSessionStatus, _ account: DemoSessionStatus.Balance) -> some View {
      let time = status.lastAccountAt.map(DemoSessionStatus.beijingTime) ?? "待核实"
      return Panel("专户快照", "上次核对 " + time + " · 策略单数量不能证明逐仓保护有效") {
        HStack {
          Metric(name: "净持仓", value: account.positions.map { String($0.count) } ?? "—", caption: "币种")
          Metric(name: "普通挂单", value: String(account.openOrders), caption: "笔")
          Metric(name: "策略单", value: String(account.stops), caption: "含保护单")
        }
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
        ForEach(book.items.sorted { $0.instId < $1.instId }) { leg in
          Divider()
          ProtectionRow(leg: leg, position: account.positions?.first { $0.instId == leg.instId })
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

    var body: some View {
      VStack(alignment: .leading, spacing: 6) {
        HStack {
          Text(leg.instId).font(.headline)
          Tag(name: leg.direction == "long" ? "多" : "空", tint: leg.direction == "long" ? Style.teal : Style.loss)
          Tag(name: leg.covered ? "保护已核实" : "保护待核实", tint: leg.covered ? Style.teal : Style.amber)
          Spacer()
          Text("净仓 " + (position?.pos ?? "—") + " 张")
        }
        Text(leg.receipt ?? "回执待核实").fontWeight(.medium)
        if let detail = leg.receiptProgress { Text(detail).foregroundStyle(Style.amber) }
        Text("常规保护价 \(leg.normalPx)  ·  兜底保护价 \(leg.backupPx)  ·  当前仓净盈亏 \(Style.pnl(position?.currentNet)) USDT")
          .foregroundStyle(.secondary)
        Text("复评或退出时点 " + DemoSessionStatus.beijingTime(leg.exitAt)).font(.callout)
      }.monospacedDigit().textSelection(.enabled)
    }
  }
#endif
