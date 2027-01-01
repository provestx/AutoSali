#if os(macOS)
  import AutoSaliCore
  import Foundation
  import SwiftUI

  @MainActor struct ScannerPage: View {
    private final class Filters: ObservableObject {
      @Published var side = "all"
      @Published var search = ""
    }

    @EnvironmentObject private var model: ConsoleModel
    @StateObject private var filters = Filters()

    var body: some View {
      VStack(alignment: .leading, spacing: 14) {
        Heading(title: "信号筛选", detail: "北京时间 · 展示本场模拟信号，成交以模拟回执为准")
        if let status = model.demoStatus, status.source == .official,
          status.pairVersion == FlowCheck.displayedVersion {
          if !status.verified || status.state != .running {
            Label("上次记录 · 当前没有已核实的运行中扫描", systemImage: "clock").foregroundStyle(Style.amber)
          }
          FifteenScanSummary(status: status)
          signals(status)
        } else {
          Panel("暂无信号") {
            Text("启动 " + FlowCheck.displayedName + " 模拟交易后，可在这里查看每轮评估结果。")
            HStack {
              Button("模拟盘会话") { model.page = .demoSession }
              Button("查看历史判断") { model.page = .demoObserve }
            }
          }
        }
      }.accessibilityIdentifier("demo.screener")
    }

    private func signals(_ status: DemoSessionStatus) -> some View {
      let rows = status.registeredSignals
      let matches = rows.filter {
        (filters.side == "all" || $0.side == filters.side)
          && (filters.search.isEmpty || $0.instId.localizedCaseInsensitiveContains(filters.search))
      }
      return Panel("最近一次交易计划", "计划不代表成交。实际结果请查看委托与成交。") {
        if let first = rows.first {
          Text(DemoSessionStatus.eventTime(first.targetStart)).font(.callout.monospacedDigit())
          HStack {
            Picker("方向", selection: $filters.side) {
              Text("全部").tag("all")
              Text("做多").tag("long")
              Text("做空").tag("short")
            }.pickerStyle(.segmented).labelsHidden().frame(maxWidth: 220)
            FilterField(prompt: "搜索合约", text: $filters.search)
          }
          if matches.isEmpty { Text("没有匹配的合约。").foregroundStyle(.secondary) }
          ForEach(matches) { row in
            Divider()
            HStack {
              Text(row.instId).fontWeight(.medium).textSelection(.enabled)
              Tag(name: row.side == "long" ? "做多" : "做空",
                tint: row.side == "long" ? Style.teal : Style.violet)
              Spacer()
              if let session = status.sessionId {
                Button("查看回执") {
                  model.traceDecision(session: session, id: row.decisionId, symbol: row.instId)
                }.buttonStyle(.link)
              }
            }
          }
        } else {
          Text("本次会话暂无交易计划。").foregroundStyle(.secondary)
        }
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
